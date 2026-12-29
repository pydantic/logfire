from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from io import StringIO
from pathlib import Path
from threading import Event, get_ident
from typing import Any, cast
from uuid import UUID

import pytest
from dirty_equals import IsJson, IsPartialDict
from inline_snapshot import snapshot
from opentelemetry.sdk.environment_variables import OTEL_RESOURCE_ATTRIBUTES
from opentelemetry.sdk.trace import ConcurrentMultiSpanProcessor, Event as SpanEvent, ReadableSpan, Span, SpanProcessor
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
from opentelemetry.sdk.util.instrumentation import InstrumentationScope
from opentelemetry.trace import Status, StatusCode, get_tracer
from opentelemetry.trace.propagation import get_current_span
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic_core import PydanticCustomError

import logfire
from logfire._internal import utils
from logfire._internal.exporters import processor_wrapper
from logfire._internal.exporters.logs import MainLogProcessorWrapper
from logfire._internal.exporters.processor_wrapper import (
    MainSpanProcessorWrapper,
    ScrubbingSpanProcessor,
    SpanProcessorGroup,
)
from logfire._internal.otel_logs import LogRecord, ReadWriteLogRecord, SimpleLogRecordProcessor, get_logger
from logfire._internal.scrubbing import DEFAULT_PATTERNS, NoopScrubber, Scrubber
from logfire._internal.utils import ReadableSpanDict
from logfire.sampling import TailSamplingSpanInfo
from logfire.testing import TestExporter, TestLogExporter
from logfire.types import ExceptionCallbackHelper, StringValue


def test_span_processor_group_flushes_after_failure():
    flushed: list[bool] = []

    class FlushProcessor(SpanProcessor):
        def __init__(self, result: bool):
            self.result = result

        def force_flush(self, timeout_millis: int = 30000) -> bool:
            flushed.append(self.result)
            return self.result

    group = SpanProcessorGroup()
    group.add_span_processor(FlushProcessor(False))
    group.add_span_processor(FlushProcessor(True))

    assert not group.force_flush(timeout_millis=0)
    assert flushed == []
    assert not group.force_flush()
    assert flushed == [False, True]


@pytest.mark.parametrize('include_attributes', [False, True])
@pytest.mark.parametrize('concurrent', [False, True])
def test_scrubbing_thread_depends_on_console_attributes(
    config_kwargs: dict[str, Any], include_attributes: bool, concurrent: bool, monkeypatch: pytest.MonkeyPatch
):
    from opentelemetry.context import Context

    caller = get_ident()
    scrubbed = Event()
    threads: list[int] = []

    class StartProcessor(SpanProcessor):
        def on_start(self, span: Span, parent_context: Context | None = None) -> None:
            assert get_ident() == caller
            span.set_attribute('password', 'sensitive')

    # OTel 1.39's default implementation returns None for start-only processors.
    def noop_force_flush(processor: StartProcessor, timeout_millis: int) -> None:
        pass

    monkeypatch.setattr(StartProcessor, 'force_flush', noop_force_flush)

    def callback(match: logfire.ScrubMatch) -> str:
        threads.append(get_ident())
        scrubbed.set()
        return '[masked]'

    exporters = [TestExporter(), TestExporter()]
    processors: list[SpanProcessor] = [BatchSpanProcessor(e) for e in exporters]
    if concurrent:
        group = ConcurrentMultiSpanProcessor()
        for processor in processors:
            group.add_span_processor(processor)
        processors = [group]
    output = StringIO()
    config_kwargs.update(
        additional_span_processors=[StartProcessor(), *processors],
        console=logfire.ConsoleOptions(verbose=False, include_attributes=include_attributes, output=output),
        scrubbing=logfire.ScrubbingOptions(callback=callback),
    )
    logfire.configure(**config_kwargs)
    logfire.info('test record', password='initial')

    assert scrubbed.wait(timeout=5)
    assert logfire.force_flush()
    assert len(threads) == 1
    assert (threads[0] == caller) is include_attributes
    assert 'test record' in output.getvalue()
    assert ('[masked]' in output.getvalue()) is include_attributes
    for exporter in exporters:
        (span,) = exporter.exported_spans
        assert span.attributes is not None
        assert span.attributes['password'] == '[masked]'


@pytest.mark.parametrize('tail_sampling', [False, True])
def test_background_scrubbing_flushes_pending_and_completed_spans(config_kwargs: dict[str, Any], tail_sampling: bool):
    exporter = TestExporter()
    config_kwargs['additional_span_processors'] = [BatchSpanProcessor(exporter, schedule_delay_millis=60_000)]
    sampling = logfire.SamplingOptions(tail=lambda _: 1.0) if tail_sampling else None
    logfire.configure(**config_kwargs, sampling=sampling)

    with logfire.span('test span', password='sensitive'):
        assert logfire.force_flush()
        (pending,) = exporter.exported_spans
        assert pending.attributes is not None
        assert pending.attributes['logfire.span_type'] == 'pending_span'
        assert pending.attributes['password'] == "[Scrubbed due to 'password']"

    logfire.shutdown()
    _, completed = exporter.exported_spans
    assert completed.attributes is not None
    assert completed.attributes['logfire.span_type'] == 'span'
    assert completed.attributes['password'] == "[Scrubbed due to 'password']"


@pytest.mark.parametrize('concurrent', [False, True])
def test_custom_end_processor_keeps_scrubbing_synchronous(config_kwargs: dict[str, Any], concurrent: bool):
    caller = get_ident()
    exporter = TestExporter()
    synchronous: SpanProcessor = SimpleSpanProcessor(exporter)
    if concurrent:
        group = ConcurrentMultiSpanProcessor()
        group.add_span_processor(synchronous)
        synchronous = group
    threads: list[int] = []

    def callback(match: logfire.ScrubMatch) -> None:
        threads.append(get_ident())

    config_kwargs['additional_span_processors'] = [BatchSpanProcessor(TestExporter()), synchronous]
    logfire.configure(**config_kwargs, scrubbing=logfire.ScrubbingOptions(callback=callback))
    logfire.info('test record', password='sensitive')

    assert threads == [caller]
    (span,) = exporter.exported_spans
    assert span.attributes is not None
    assert span.attributes['password'] == "[Scrubbed due to 'password']"


def test_scrubbing_after_tail_sampling(config_kwargs: dict[str, Any]):
    exported: list[ReadableSpan] = []
    scrubbed_values: list[Any] = []

    class DeferredProcessor(SpanProcessor):
        tail_sampling_defer_on_start = True

        def on_end(self, span: ReadableSpan) -> None:
            exported.append(span)

    def sample(info: TailSamplingSpanInfo) -> float:
        if info.event == 'end' and info.span.attributes and info.span.attributes.get('password') == 'keep':
            return 1.0
        return 0.0

    def callback(match: logfire.ScrubMatch) -> None:
        scrubbed_values.append(match.value)

    config_kwargs['additional_span_processors'].append(DeferredProcessor())
    logfire.configure(
        **config_kwargs,
        sampling=logfire.SamplingOptions(tail=sample),
        scrubbing=logfire.ScrubbingOptions(callback=callback),
    )
    logfire.info('discarded', password='discard')
    logfire.info('kept', password='keep')

    assert scrubbed_values == ['keep']
    (span,) = exported
    assert span.attributes is not None
    assert span.attributes['password'] == "[Scrubbed due to 'password']"


DEFAULT_PATTERN_EXAMPLES = {
    'password': 'has_password_value',
    'passwd': 'has_passwd_value',
    'mysql_pwd': 'has_mysql_pwd_value',
    'secret': 'has_secret_value',
    r'auth(?!ors?\b)': 'has_authorization_value',
    'credential': 'has_credential_value',
    'private[._ -]?key': 'has_private-key_value',
    'passphrase': 'has_passphrase_value',
    '(?:signing|hmac)[._ -]?key': 'has_signing_key_value',
    'api[._ -]?key': 'has_api.key_value',
    'session': 'has_session_value',
    'cookie': 'has_cookie_value',
    'social[._ -]?security': 'has_social security_value',
    'credit[._ -]?card': 'has_credit_card_value',
    'logfire[._ -]?token': 'has_logfire-token_value',
    r'(?:access|refresh|bearer|(?:\b|_)id)[._ -]?token': 'has_access_token_value',
    'security[._ -]?token': 'has_security_token_value',
    r'pylf_v\d+_': 'has_pylf_v12_token',
    r'(?:\b|_)csrf(?:\b|_)': 'has csrf value',
    r'(?:\b|_)xsrf(?:\b|_)': 'has xsrf value',
    r'(?:\b|_)jwt(?:\b|_)': 'has jwt value',
    r'(?:\b|_)ssn(?:\b|_)': 'has ssn value',
}


def test_optimized_default_patterns_match_naive_pattern():
    """The optimized prefilter must not change which default pattern matches first."""
    assert DEFAULT_PATTERN_EXAMPLES.keys() == set(DEFAULT_PATTERNS)
    naive_pattern = re.compile('|'.join(DEFAULT_PATTERNS), re.IGNORECASE | re.DOTALL)

    for value in [*DEFAULT_PATTERN_EXAMPLES.values(), 'has \u017fecret value', 'has credent\u0131al value']:
        expected = naive_pattern.search(value)
        assert expected is not None

        scrub_matches: list[logfire.ScrubMatch] = []

        def callback(match: logfire.ScrubMatch):
            scrub_matches.append(match)
            return match.value

        result, scrubbed_notes = Scrubber(None, callback).scrub_value(('attributes', 'value'), value)

        assert result == value
        assert scrubbed_notes == []
        assert len(scrub_matches) == 1
        actual = scrub_matches[0].pattern_match
        assert (actual.span(), actual.group(0)) == (expected.span(), expected.group(0))


@pytest.mark.parametrize(
    ('extra_pattern', 'value', 'expected_match'),
    [
        ('custom', 'custom before password', 'custom'),
        ('pass', 'passwords', 'password'),
        (r'\d+', '123 before password', '123'),
    ],
)
def test_optimized_default_patterns_preserve_extra_pattern_order(extra_pattern: str, value: str, expected_match: str):
    matches: list[str] = []

    def callback(match: logfire.ScrubMatch):
        matches.append(match.pattern_match.group(0))
        return match.value

    result, scrubbed_notes = Scrubber([extra_pattern], callback).scrub_value(('attributes', 'value'), value)

    assert result == value
    assert scrubbed_notes == []
    assert matches[0] == expected_match


def test_callback_whitelists_string_match_but_scrubs_later_value_match():
    matches: list[str] = []

    def callback(match: logfire.ScrubMatch):
        matched = match.pattern_match.group(0)
        matches.append(matched)
        if matched == 'password':
            return match.value

    result, notes = Scrubber(None, callback).scrub_value(('attributes', 'value'), 'password allowed; secret=hunter2')

    assert result == "[Scrubbed due to 'secret']"
    assert matches == ['password', 'secret']
    assert notes == [{'path': ('attributes', 'value'), 'matched_substring': 'secret'}]


def test_callback_whitelists_key_match_but_scrubs_later_key_match():
    def callback(match: logfire.ScrubMatch):
        if match.pattern_match.group(0) == 'password':
            return match.value

    result, notes = Scrubber(None, callback).scrub_value(('attributes',), {'password_secret': 'hunter2'})

    assert result == {'password_secret': "[Scrubbed due to 'secret']"}
    assert notes == [{'path': ('attributes', 'password_secret'), 'matched_substring': 'secret'}]


def test_callback_whitelists_key_with_scalar_value_but_scrubs_later_key_match():
    def callback(match: logfire.ScrubMatch):
        if match.pattern_match.group(0) == 'password':
            return match.value

    result, notes = Scrubber(None, callback).scrub_value(('attributes',), {'password_secret': 1234})

    assert result == {'password_secret': "[Scrubbed due to 'secret']"}
    assert notes == [{'path': ('attributes', 'password_secret'), 'matched_substring': 'secret'}]


def test_callback_equal_value_with_different_type_is_final():
    def callback(match: logfire.ScrubMatch):
        return True

    result, notes = Scrubber(None, callback).scrub_value(('attributes',), {'password_secret': 1})

    assert result == {'password_secret': True}
    assert notes == []


def test_callback_value_with_ambiguous_equality_is_final():
    class IncomparableStr(str):
        def __eq__(self, other: object) -> bool:
            raise RuntimeError('cannot compare')

    replacement = IncomparableStr('allowed')
    matches: list[str] = []

    def callback(match: logfire.ScrubMatch):
        matches.append(match.pattern_match.group(0))
        if match.path == ('attributes', 'password_secret'):
            return replacement

    result, notes = Scrubber(None, callback).scrub_value(
        ('attributes',), {'password_secret': IncomparableStr('allowed')}
    )

    assert result['password_secret'] is replacement
    assert matches == ['password']
    assert notes == []


@pytest.mark.parametrize(
    'value', [b'password=hunter2', bytearray(b'password=hunter2'), memoryview(b'password=hunter2')]
)
def test_callback_whitelisted_key_scrubs_binary_value(value: bytes | bytearray | memoryview):
    def callback(match: logfire.ScrubMatch):
        if match.pattern_match.string == 'password_hint':
            return match.value

    result, notes = Scrubber(None, callback).scrub_value(('attributes',), {'password_hint': value})

    assert result == {'password_hint': "[Scrubbed due to 'password']"}
    assert notes == [{'path': ('attributes', 'password_hint'), 'matched_substring': 'password'}]


def test_callback_whitelists_key_but_scrubs_string_value():
    def callback(match: logfire.ScrubMatch):
        if match.pattern_match.string == 'password_hint':
            return match.value

    result, notes = Scrubber(None, callback).scrub_value(('attributes',), {'password_hint': 'secret=hunter2'})

    assert result == {'password_hint': "[Scrubbed due to 'secret']"}
    assert notes == [{'path': ('attributes', 'password_hint'), 'matched_substring': 'secret'}]


def test_callback_receives_scrubbed_string_before_key_match():
    def callback(match: logfire.ScrubMatch):
        if match.pattern_match.string == 'password_hint':
            assert match.value == "[Scrubbed due to 'secret']"
            return match.value

    result, notes = Scrubber(None, callback).scrub_value(('attributes',), {'password_hint': 'secret=hunter2'})

    assert result == {'password_hint': "[Scrubbed due to 'secret']"}
    assert notes == [{'path': ('attributes', 'password_hint'), 'matched_substring': 'secret'}]


def test_callback_whitelists_overlapping_later_start():
    matches: list[str] = []

    def callback(match: logfire.ScrubMatch):
        matched = match.pattern_match.group(0)
        matches.append(matched)
        if matched != 'secret':
            return match.value

    result, notes = Scrubber(['assword'], callback).scrub_value(('attributes', 'value'), 'password secret=hunter2')

    assert result == "[Scrubbed due to 'secret']"
    assert matches == ['password', 'assword', 'secret']
    assert notes == [{'path': ('attributes', 'value'), 'matched_substring': 'secret'}]


@pytest.mark.parametrize('in_key', [False, True])
@pytest.mark.parametrize('value', ['plain', 42, {'nested': 'plain'}])
def test_callback_checks_custom_pattern_at_same_start(in_key: bool, value: Any):
    seen: list[str] = []

    def callback(match: logfire.ScrubMatch):
        matched = match.pattern_match.group()
        seen.append(matched)
        return match.value if matched == 'password' else '[redacted]'

    text = 'password=hunter2'
    input_value = {text: value} if in_key else text
    result, notes = Scrubber([r'password=\w+'], callback).scrub_value(('attributes',), input_value)

    assert result == ({text: '[redacted]'} if in_key else '[redacted]')
    assert notes == []
    assert seen == ['password', text]


def test_callback_checks_custom_patterns_at_same_start_with_original_context():
    seen: list[str] = []

    def callback(match: logfire.ScrubMatch):
        seen.append(match.pattern_match.group())
        return (' ' + match.value)[1:] if match.pattern_match.group() == 'foo' else '[redacted]'

    result, notes = Scrubber([r'foo', r'(?<= )foo=bar'], callback).scrub_value(('attributes', 'value'), 'a foo=bar!')

    assert result == '[redacted]'
    assert notes == []
    assert seen == ['foo', 'foo=bar']


def test_callback_changed_same_start_result_is_final():
    seen: list[str] = []

    def callback(match: logfire.ScrubMatch):
        seen.append(match.pattern_match.group())
        return 'replacement secret=visible'

    result, notes = Scrubber([r'password=\w+'], callback).scrub_value(('attributes', 'value'), 'password=hunter2')

    assert result == 'replacement secret=visible'
    assert notes == []
    assert seen == ['password']


def test_callback_whitelists_same_start_zero_width_then_checks_later_match():
    seen: list[tuple[int, int]] = []

    def callback(match: logfire.ScrubMatch):
        seen.append(match.pattern_match.span())
        return match.value if match.pattern_match.group() == '' else '[redacted]'

    result, notes = Scrubber([r'(?=x)', r'x', r'(?=y)', r'y'], callback).scrub_value(('attributes', 'value'), 'xy')

    assert result == '[redacted]'
    assert notes == []
    assert seen == [(0, 0), (0, 1)]


def test_callback_same_start_matches_count_toward_limit():
    patterns = [r'(?=x)'] * 100
    result, notes = Scrubber(patterns, lambda match: match.value).scrub_value(('attributes', 'value'), 'x')

    assert result == '[Scrubbed due to too many allowed matches]'
    assert notes == []


def test_non_whitelisted_match_skips_individual_patterns(monkeypatch: pytest.MonkeyPatch):
    scrubber = Scrubber([r'password=\w+'])

    class NoIteration:
        def __iter__(self):
            raise AssertionError('individual rules should not be searched')

    monkeypatch.setattr(scrubber, '_individual_patterns', NoIteration())
    result, notes = scrubber.scrub_value(('attributes', 'value'), 'password=hunter2')

    assert result == "[Scrubbed due to 'password']"
    assert notes == [{'path': ('attributes', 'value'), 'matched_substring': 'password'}]


def test_callback_whitelists_zero_width_match_at_end():
    matches: list[tuple[int, int]] = []

    def callback(match: logfire.ScrubMatch):
        matches.append(match.pattern_match.span())
        return match.value

    result, notes = Scrubber(['$'], callback).scrub_value(('attributes', 'value'), 'plain')

    assert result == 'plain'
    assert notes == []
    assert matches == [(5, 5)]


def test_callback_whitelists_zero_width_match_before_later_secret():
    def callback(match: logfire.ScrubMatch):
        if match.pattern_match.group(0) == '':
            return match.value

    result, notes = Scrubber([r'(?=x)'], callback).scrub_value(('attributes', 'value'), 'x secret=hunter2')

    assert result == "[Scrubbed due to 'secret']"
    assert notes == [{'path': ('attributes', 'value'), 'matched_substring': 'secret'}]


def test_callback_whitelists_zero_width_key_match_at_end():
    result, notes = Scrubber(['$'], lambda match: match.value).scrub_value(('attributes',), {'plain': 'value'})

    assert result == {'plain': 'value'}
    assert notes == []


def test_callback_changed_string_is_final():
    def callback(match: logfire.ScrubMatch):
        return 'replacement secret=visible'

    result, notes = Scrubber(None, callback).scrub_value(('attributes', 'value'), 'password and secret=hunter2')

    assert result == 'replacement secret=visible'
    assert notes == []


@pytest.mark.parametrize('in_key', [False, True])
def test_callback_allowed_matches_have_a_limit(in_key: bool):
    value = '1' * 40_000 + ' suffix'
    data = {value: 'plain'} if in_key else {'plain': value}

    result, notes = Scrubber([r'\d+'], lambda match: match.value).scrub_value(('attributes',), data)

    assert result == {value if in_key else 'plain': '[Scrubbed due to too many allowed matches]'}
    assert notes == []


def test_callback_equal_string_copy_does_not_rewrite_json():
    def callback(match: logfire.ScrubMatch):
        if match.path == ('attributes', 'data', 'password_hint'):
            return (' ' + match.value)[1:]

    original = '{"password_hint":"allowed","amount":1e400}'
    assert Scrubber(None, callback).scrub_value(('attributes', 'data'), original) == (original, [])


def test_default_pattern_start_chars_cover_each_pattern():
    """The prefilter must still find each default pattern's own first match.

    Compare against that pattern in isolation, not the combined leftmost match,
    so a new pattern cannot be silently disabled if its example also contains
    an earlier default match, e.g. adding `token` with `has_secret_token_value`.
    """
    assert DEFAULT_PATTERN_EXAMPLES.keys() == set(DEFAULT_PATTERNS)
    isolated_examples = [
        *DEFAULT_PATTERN_EXAMPLES.items(),
        (r'(?:\b|_)csrf(?:\b|_)', 'has_csrf_value'),
        (r'(?:\b|_)xsrf(?:\b|_)', 'has_xsrf_value'),
        (r'(?:\b|_)jwt(?:\b|_)', 'has_jwt_value'),
        (r'(?:\b|_)ssn(?:\b|_)', 'has_ssn_value'),
        (r'(?:access|refresh|bearer|(?:\b|_)id)[._ -]?token', 'has refresh-token value'),
        (r'(?:access|refresh|bearer|(?:\b|_)id)[._ -]?token', 'has bearer token value'),
        (r'(?:access|refresh|bearer|(?:\b|_)id)[._ -]?token', 'has_id_token_value'),
        (r'(?:access|refresh|bearer|(?:\b|_)id)[._ -]?token', 'has idtoken value'),
        (r'(?:access|refresh|bearer|(?:\b|_)id)[._ -]?token', 'has access.token value'),
        ('(?:signing|hmac)[._ -]?key', 'has hmac-key value'),
        ('security[._ -]?token', 'has x-amz-security-token value'),
        ('secret', 'has \u017fecret value'),
        ('credential', 'has credent\u0131al value'),
    ]

    def make_callback(bucket: list[logfire.ScrubMatch]):
        def callback(match: logfire.ScrubMatch):
            bucket.append(match)
            return match.value

        return callback

    for pattern, value in isolated_examples:
        expected = re.compile(pattern, re.IGNORECASE | re.DOTALL).search(value)
        assert expected is not None, pattern

        scrub_matches: list[logfire.ScrubMatch] = []
        result, scrubbed_notes = Scrubber(None, make_callback(scrub_matches)).scrub_value(
            ('attributes', 'value'), value
        )

        assert result == value
        assert scrubbed_notes == []
        assert len(scrub_matches) == 1, (pattern, value)
        actual = scrub_matches[0].pattern_match
        assert (actual.span(), actual.group(0)) == (expected.span(), expected.group(0))


def test_scrub_attribute(exporter: TestExporter):
    logfire.info(
        'Password: {user_password}',
        user_password=['hunter2'],
        mode='password',
        modes='passwords',
        Author='Alice1',
        authors='Alice2',
        authr='Alice3',
        authorization='Alice4',
    )
    # We redact:
    # - The `user_password` attribute.
    # - The `modes` attribute.
    # - `authr` and `authorization` because they contain 'auth' but don't look like 'author(s)'.
    # Things intentionally not redacted even though they contain "password":
    # - The `mode` attribute, because the value 'password' is a full match.
    # - 'Author' and 'authors': special cases in the regex that looks for 'auth'.
    # - logfire.msg_template
    # - The span name, which is the same as msg_template and shouldn't contain data.
    # - logfire.json_schema
    # - code.filepath (contains 'secret' - this test filename is itself part of the test)
    # - logfire.msg: while `{user_password}` is obviously sensitive, the user clearly explicitly wanted it to be logged.
    assert exporter.exported_spans_as_dict() == snapshot(
        [
            {
                'name': 'Password: {user_password}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 1000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'Password: {user_password}',
                    'logfire.msg': "Password: ['hunter2']",
                    'code.filepath': 'test_secret_scrubbing.py',
                    'code.function': 'test_scrub_attribute',
                    'code.lineno': 123,
                    'user_password': "[Scrubbed due to 'password']",
                    'mode': 'password',
                    'modes': "[Scrubbed due to 'password']",
                    'Author': 'Alice1',
                    'authors': 'Alice2',
                    'authr': "[Scrubbed due to 'auth']",
                    'authorization': "[Scrubbed due to 'auth']",
                    'logfire.json_schema': '{"type":"object","properties":{"user_password":{"type":"array"},"mode":{},"modes":{},"Author":{},"authors":{},"authr":{},"authorization":{}}}',
                    'logfire.scrubbed': IsJson(
                        [
                            {'path': ['attributes', 'user_password'], 'matched_substring': 'password'},
                            {'path': ['attributes', 'modes'], 'matched_substring': 'password'},
                            {'path': ['attributes', 'authr'], 'matched_substring': 'auth'},
                            {'path': ['attributes', 'authorization'], 'matched_substring': 'auth'},
                        ]
                    ),
                },
            }
        ]
    )


@pytest.mark.parametrize('replacement', ['[email]', ''])
@pytest.mark.parametrize('body', ['fallback', 'alice@example.com'])
def test_log_message_transforms_before_console_and_export(
    logs_exporter: TestLogExporter, config_kwargs: dict[str, Any], replacement: str, body: str
):
    output = StringIO()
    calls: list[str] = []

    def transform(value: StringValue) -> str:
        if value.path == ('attributes', 'logfire.msg'):
            calls.append(value.value)
            return replacement
        return value.value.replace('alice@example.com', '[email]')

    config_kwargs.update(
        console=logfire.ConsoleOptions(output=output),
        scrubbing=logfire.ScrubbingOptions(transform_string=transform),
    )
    logfire.configure(**config_kwargs)
    get_logger(__name__).emit(LogRecord(body=body, attributes={'logfire.msg': 'alice@example.com'}))

    assert calls == ['alice@example.com']
    (log,) = logs_exporter.exported_logs_as_dicts()
    assert log['attributes']['logfire.msg'] == replacement
    assert log['body'] == body.replace('alice@example.com', '[email]')
    assert (replacement or '<empty message>') in output.getvalue()
    assert 'alice@example.com' not in output.getvalue()
    assert 'fallback' not in output.getvalue()


def test_log_message_transform_with_plain_attributes(logs_exporter: TestLogExporter):
    record = ReadWriteLogRecord(log_record=LogRecord())
    record.log_record.attributes = {'logfire.msg': 'alice@example.com'}
    processor = MainLogProcessorWrapper(
        SimpleLogRecordProcessor(logs_exporter),
        Scrubber(None, transform_string=lambda value: value.value.replace('alice@example.com', '[email]')),
    )

    processor.on_emit(record)

    (log,) = logs_exporter.exported_logs_as_dicts()
    assert log['attributes']['logfire.msg'] == '[email]'


def test_otel_log_event_name_transforms_before_console_and_export(
    logs_exporter: TestLogExporter, config_kwargs: dict[str, Any]
) -> None:
    output = StringIO()
    seen: list[StringValue] = []

    def transform(value: StringValue) -> str:
        seen.append(value)
        return value.value.replace('alice@example.com', '[email]')

    config_kwargs.update(
        console=logfire.ConsoleOptions(output=output),
        scrubbing=logfire.ScrubbingOptions(transform_string=transform),
    )
    logfire.configure(**config_kwargs)
    get_logger(__name__).emit(
        LogRecord(
            event_name='alice@example.com',
            body='hello',
            attributes={'event.name': 'alice@example.com'},
        )
    )

    (record,) = logs_exporter.get_finished_logs()
    assert record.log_record.event_name == '[email]'
    assert record.log_record.attributes is not None
    assert record.log_record.attributes['event.name'] == '[email]'
    assert '[email]: hello' in output.getvalue()
    assert 'alice@example.com' not in output.getvalue()
    assert [value.path for value in seen if value.value == 'alice@example.com'] == [
        ('attributes', 'event.name'),
        ('otel_log_event_name',),
    ]


def test_otel_log_event_name_transform_failure_preserves_input(
    logs_exporter: TestLogExporter, config_kwargs: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    errors: list[str] = []
    monkeypatch.setattr(utils, 'log_internal_error', lambda: errors.append('transform failed'))

    def transform(value: StringValue) -> str:
        if value.path == ('otel_log_event_name',):
            raise ValueError('transform failed')
        return value.value

    logfire.configure(**config_kwargs, scrubbing=logfire.ScrubbingOptions(transform_string=transform))
    get_logger(__name__).emit(LogRecord(event_name='alice@example.com', body='hello'))

    (record,) = logs_exporter.get_finished_logs()
    assert record.log_record.event_name == 'alice@example.com'
    assert record.log_record.body == 'hello'
    assert errors == ['transform failed']


def test_scrub_log_event_attribute(logs_exporter: TestLogExporter):
    get_logger(__name__).emit(
        LogRecord(
            attributes={
                'event.name': 'Password: {user_password}',
                'user_password': ['hunter2'],
                'mode': 'password',
                'modes': 'passwords',
                'Author': 'Alice1',
                'authors': 'Alice2',
                'authr': 'Alice3',
                'authorization': 'Alice4',
            },
        )
    )
    # We redact:
    # - The `user_password` attribute.
    # - The `modes` attribute.
    # - `authr` and `authorization` because they contain 'auth' but don't look like 'author(s)'.
    # Things intentionally not redacted even though they contain "password":
    # - The `mode` attribute, because the value 'password' is a full match.
    # - 'Author' and 'authors': special cases in the regex that looks for 'auth'.
    # - event.name
    assert logs_exporter.exported_logs_as_dicts() == snapshot(
        [
            {
                'body': None,
                'severity_number': None,
                'severity_text': None,
                'attributes': {
                    'user_password': ("[Scrubbed due to 'password']",),
                    'mode': 'password',
                    'modes': "[Scrubbed due to 'password']",
                    'Author': 'Alice1',
                    'authors': 'Alice2',
                    'authr': "[Scrubbed due to 'auth']",
                    'authorization': "[Scrubbed due to 'auth']",
                    'event.name': 'Password: {user_password}',
                    'logfire.scrubbed': IsJson(
                        snapshot(
                            [
                                {'path': ['attributes', 'user_password'], 'matched_substring': 'password'},
                                {'path': ['attributes', 'modes'], 'matched_substring': 'password'},
                                {'path': ['attributes', 'authr'], 'matched_substring': 'auth'},
                                {'path': ['attributes', 'authorization'], 'matched_substring': 'auth'},
                            ]
                        )
                    ),
                },
                'timestamp': 1000000000,
                'observed_timestamp': 2000000000,
                'trace_id': 0,
                'span_id': 0,
                'trace_flags': 0,
            }
        ]
    )


def test_scrub_message(exporter: TestExporter):
    logfire.info('User: {user}', user=[{'name': 'John', 'password': 'hunter2'}])
    # Only the sensitive part of the `user` attribute is redacted.
    # The full formatted value is redacted from the message,
    # because the formatting code only sees the full `str(user)`.
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'User: {user}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 1000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'User: {user}',
                    'logfire.msg': "User: [Scrubbed due to 'password']",
                    'code.filepath': 'test_secret_scrubbing.py',
                    'code.function': 'test_scrub_message',
                    'code.lineno': 123,
                    'user': [{'name': 'John', 'password': "[Scrubbed due to 'password']"}],
                    'logfire.scrubbed': [
                        {'path': ['message', 'user'], 'matched_substring': 'password'},
                        {'path': ['attributes', 'user', 0, 'password'], 'matched_substring': 'password'},
                    ],
                    'logfire.json_schema': {'type': 'object', 'properties': {'user': {'type': 'array'}}},
                },
            }
        ]
    )


@pytest.mark.parametrize('count', [40, 60])
def test_scrubbed_notes_are_limited_across_message_and_attributes(exporter: TestExporter, count: int):
    fields = {f'field_{i}': f'password={i}' for i in range(count)}
    logfire.info(' '.join(f'{{{key}}}' for key in fields), **cast(Any, fields))

    (span,) = exporter.exported_spans_as_dict(parse_json_attributes=True)
    attributes = span['attributes']
    assert len(attributes['logfire.scrubbed']) == 50
    message_notes = [{'path': ['message', key], 'matched_substring': 'password'} for key in fields]
    attribute_notes = [{'path': ['attributes', key], 'matched_substring': 'password'} for key in fields]
    assert attributes['logfire.scrubbed'] == (message_notes + attribute_notes)[:50]
    assert all(attributes[key] == "[Scrubbed due to 'password']" for key in fields)


def test_scrubbed_notes_are_limited_on_log_records(logs_exporter: TestLogExporter):
    body = {f'password_{i}': f'value_{i}' for i in range(60)}
    get_logger(__name__).emit(LogRecord(body=body))

    (log,) = logs_exporter.exported_logs_as_dicts(parse_json_attributes=True)
    assert len(log['attributes']['logfire.scrubbed']) == 50
    assert log['attributes']['logfire.scrubbed'] == [
        {'path': ['log_body', key], 'matched_substring': 'password'} for key in list(body)[:50]
    ]
    assert all(log['body'][key] == "[Scrubbed due to 'password']" for key in body)


@pytest.mark.parametrize('existing', [1, '1', 'null', '{}', 'not json'])
def test_invalid_existing_scrubbed_notes_do_not_disable_scrubbing(
    exporter: TestExporter, logs_exporter: TestLogExporter, existing: int | str
):
    logfire.info('example', **cast(Any, {'logfire.scrubbed': existing, 'password': 'hunter2'}))
    get_logger(__name__).emit(LogRecord(attributes={'logfire.scrubbed': existing, 'password': 'hunter2'}))

    (span,) = exporter.exported_spans_as_dict(parse_json_attributes=True)
    attributes = span['attributes']
    assert attributes['password'] == "[Scrubbed due to 'password']"
    assert attributes['logfire.scrubbed'] == [{'path': ['attributes', 'password'], 'matched_substring': 'password'}]
    (log,) = logs_exporter.exported_logs_as_dicts(parse_json_attributes=True)
    assert log['attributes']['password'] == "[Scrubbed due to 'password']"
    assert log['attributes']['logfire.scrubbed'] == [
        {'path': ['attributes', 'password'], 'matched_substring': 'password'}
    ]


@pytest.mark.parametrize('error_type', [TypeError, ValueError, RecursionError])
def test_existing_scrubbed_notes_parse_errors_do_not_disable_scrubbing(
    exporter: TestExporter, logs_exporter: TestLogExporter, monkeypatch: pytest.MonkeyPatch, error_type: type[Exception]
):
    original_loads = json.loads

    def fail_for_scrubbed(value: Any, *args: Any, **kwargs: Any) -> Any:
        if value == 'opaque':
            raise error_type('cannot decode scrubbed notes')
        return original_loads(value, *args, **kwargs)

    monkeypatch.setattr(json, 'loads', fail_for_scrubbed)
    logfire.info('example', **cast(Any, {'logfire.scrubbed': 'opaque', 'password': 'hunter2'}))
    get_logger(__name__).emit(LogRecord(attributes={'logfire.scrubbed': 'opaque', 'password': 'hunter2'}))

    (span,) = exporter.exported_spans_as_dict(parse_json_attributes=True)
    attributes = span['attributes']
    assert attributes['password'] == "[Scrubbed due to 'password']"
    assert attributes['logfire.scrubbed'] == [{'path': ['attributes', 'password'], 'matched_substring': 'password'}]
    (log,) = logs_exporter.exported_logs_as_dicts(parse_json_attributes=True)
    assert log['attributes']['password'] == "[Scrubbed due to 'password']"
    assert log['attributes']['logfire.scrubbed'] == [
        {'path': ['attributes', 'password'], 'matched_substring': 'password'}
    ]


@pytest.mark.parametrize('count', [40, 60])
def test_existing_scrubbed_notes_are_limited_without_new_matches(
    exporter: TestExporter, logs_exporter: TestLogExporter, count: int
):
    notes = [{'path': ['attributes', f'field_{i}'], 'matched_substring': 'reason'} for i in range(count)]
    existing = json.dumps(notes)
    logfire.info('example', **cast(Any, {'logfire.scrubbed': existing}))
    get_logger(__name__).emit(LogRecord(body='example', attributes={'logfire.scrubbed': existing}))

    (span,) = exporter.exported_spans_as_dict(parse_json_attributes=True)
    (log,) = logs_exporter.exported_logs_as_dicts(parse_json_attributes=True)
    assert span['attributes']['logfire.scrubbed'] == notes[:50]
    assert log['attributes']['logfire.scrubbed'] == notes[:50]


@pytest.mark.parametrize(
    ('value', 'expected', 'expected_notes'),
    [
        pytest.param(b'\x00\x01ab', b'\x00\x01ab', [], id='plain'),
        pytest.param(b'password=hunter2', "[Scrubbed due to 'password']", ['password'], id='secret'),
        pytest.param(b'\x00\xff\xfe', b'\x00\xff\xfe', [], id='not-utf8'),
    ],
)
def test_scrub_binary_values(value: bytes, expected: bytes | str, expected_notes: list[str]):
    """Binary values stay binary, and text hidden in them is still scrubbed."""
    result, scrubbed_notes = Scrubber(None).scrub_value(('attributes', 'payload'), value)

    assert result == expected
    assert [note['matched_substring'] for note in scrubbed_notes] == expected_notes


def test_transform_string_before_pattern_callback_and_inside_json():
    seen: list[StringValue] = []
    matches: list[logfire.ScrubMatch] = []

    def transform(value: StringValue) -> str:
        seen.append(value)
        return value.value.replace('alice@example.com', '[email]')

    def callback(match: logfire.ScrubMatch):
        matches.append(match)
        if match.path == ('attributes', 'password_hint'):
            assert match.value == '[email]'
            return match.value

    result, notes = Scrubber(None, callback, transform).scrub_value(
        ('attributes',), {'password_hint': 'alice@example.com', 'data': '{ "contact": "alice@example.com" }'}
    )

    assert result == {'password_hint': '[email]', 'data': '{"contact":"[email]"}'}
    assert notes == []
    assert [(value.path, value.value) for value in seen] == [
        (('attributes', 'password_hint'), 'alice@example.com'),
        (('attributes', 'data', 'contact'), 'alice@example.com'),
    ]
    assert [(match.path, match.value) for match in matches] == [(('attributes', 'password_hint'), '[email]')]


def test_transform_string_in_safe_key_skips_all_nested_patterns():
    def transform(value: StringValue) -> str:
        return value.value.replace('alice@example.com', '[email]')

    original = {'do_not_scrub': {'password': 'secret=alice@example.com', 'data': '{"secret":"alice@example.com"}'}}
    result, notes = Scrubber(None, transform_string=transform).scrub_value(('attributes',), original)

    assert result == {'do_not_scrub': {'password': 'secret=[email]', 'data': '{"secret":"[email]"}'}}
    assert notes == []
    result_without_transform, notes_without_transform = Scrubber(None).scrub_value(('attributes',), original)
    assert result_without_transform == original
    assert result_without_transform['do_not_scrub'] is original['do_not_scrub']
    assert notes_without_transform == []


@pytest.mark.parametrize(
    'key',
    [
        'pydantic_ai.all_messages',
        'gen_ai.input.messages',
        'gen_ai.output.messages',
        'gen_ai.system_instructions',
    ],
)
def test_gen_ai_content_matches_nested_keys_but_not_string_values(key: str):
    value = json.dumps({'content': 'The URL contains /auth', 'arguments': {'password': 'hunter2'}})

    result, notes = Scrubber(None).scrub_value(('attributes',), {key: value})

    assert json.loads(result[key]) == {
        'content': 'The URL contains /auth',
        'arguments': {'password': "[Scrubbed due to 'password']"},
    }
    assert notes == [{'path': ('attributes', key, 'arguments', 'password'), 'matched_substring': 'password'}]


def test_pydantic_ai_message_source_authority(exporter: TestExporter):
    parts = [
        {'type': 'text', 'capability_kind': 'report', 'source_kind': kind, 'source_authority': authority}
        for kind, authority in [('operator', 'operator'), ('user', 'user'), ('model', 'none')]
    ]
    messages = [{'role': 'user', 'parts': parts}]
    attributes: dict[str, Any] = {'pydantic_ai.all_messages': messages}
    logfire.info('agent run', **attributes)

    span = exporter.exported_spans_as_dict(parse_json_attributes=True)[-1]
    assert span['attributes']['pydantic_ai.all_messages'] == messages
    assert 'logfire.scrubbed' not in span['attributes']


def test_pydantic_ai_source_authority_only_preserves_known_message_values():
    key = 'pydantic_ai.all_messages'
    parts = [
        {'type': 'text', 'source_authority': 'none', 'authorization': 'Bearer abc'},
        {'type': 'text', 'source_authority': 'unexpected'},
        {'type': 'text', 'source_authority': {'token': 'private'}},
        {'type': 'tool_call', 'source_authority': 'operator', 'arguments': {'source_authority': 'user'}},
    ]
    attrs = {key: json.dumps([{'parts': parts}]), 'source_authority': 'operator'}

    result, notes = Scrubber(None).scrub_value(('attributes',), attrs)

    redacted = "[Scrubbed due to 'auth']"
    assert json.loads(result[key])[0]['parts'] == [
        {'type': 'text', 'source_authority': 'none', 'authorization': redacted},
        {'type': 'text', 'source_authority': redacted},
        {'type': 'text', 'source_authority': redacted},
        {'type': 'tool_call', 'source_authority': redacted, 'arguments': {'source_authority': redacted}},
    ]
    assert result['source_authority'] == redacted
    assert len(notes) == 6


def test_pydantic_ai_source_authority_checks_the_transformed_value():
    key = 'pydantic_ai.all_messages'
    messages = [{'parts': [{'type': 'text', 'source_authority': 'user'}]}]
    scrubber = Scrubber(None, transform_string=lambda item: 'other' if item.value == 'user' else item.value)

    result, _ = scrubber.scrub_value(('attributes',), {key: messages})

    assert result[key][0]['parts'][0]['source_authority'] == "[Scrubbed due to 'auth']"


@pytest.mark.parametrize(
    ('pattern', 'expected'), [('source_authority', "[Scrubbed due to 'source_authority']"), ('unrelated', 'operator')]
)
def test_custom_pattern_can_scrub_pydantic_ai_source_authority(pattern: str, expected: str):
    key = 'pydantic_ai.all_messages'
    messages = [{'parts': [{'type': 'text', 'source_authority': 'operator'}]}]

    result, _ = Scrubber([pattern]).scrub_value(('attributes',), {key: messages})

    assert result[key][0]['parts'][0]['source_authority'] == expected


@pytest.mark.parametrize(('replacement', 'expected'), [(None, "[Scrubbed due to 'auth']"), ('masked', 'masked')])
def test_pydantic_ai_source_authority_respects_callback(replacement: str | None, expected: str):
    key = 'pydantic_ai.all_messages'
    messages = [{'parts': [{'type': 'text', 'source_authority': 'user'}]}]
    scrubber = Scrubber(None, callback=lambda match: replacement)

    result, _ = scrubber.scrub_value(('attributes',), {key: messages})

    assert result[key][0]['parts'][0]['source_authority'] == expected


def test_custom_pattern_can_match_gen_ai_attribute_name():
    result, notes = Scrubber([r'gen_ai[.]input[.]messages']).scrub_value(
        ('attributes',), {'gen_ai.input.messages': '{"content":"ordinary text"}'}
    )

    assert result == {'gen_ai.input.messages': "[Scrubbed due to 'gen_ai.input.messages']"}
    assert notes == [{'path': ('attributes', 'gen_ai.input.messages'), 'matched_substring': 'gen_ai.input.messages'}]


@pytest.mark.parametrize('scope_name', ['logfire.openai', 'logfire.anthropic'])
def test_llm_scopes_scrub_legacy_request_without_scrubbing_definitions(scope_name: str):
    request = {
        'messages': [{'content': 'The URL contains /auth', 'arguments': {'password': 'hunter2'}}],
        'tools': [{'parameters': {'properties': {'password': {'description': 'alice@example.com'}}}}],
        'functions': [{'parameters': {'properties': {'password': {'description': 'alice@example.com'}}}}],
        'response_format': {'json_schema': {'properties': {'password': {'description': 'alice@example.com'}}}},
    }
    span = cast(
        ReadableSpanDict,
        {
            'name': 'test',
            'status': Status(),
            'instrumentation_scope': InstrumentationScope(scope_name),
            'attributes': {'request_data': json.dumps(request), 'ordinary': 'auth=bearer'},
            'events': [],
            'links': [],
        },
    )
    scrubber = Scrubber(None, transform_string=lambda value: value.value.replace('alice@example.com', '[email]'))

    scrubber.scrub_span(span)

    request_data = span['attributes']['request_data']
    assert isinstance(request_data, str)
    assert json.loads(request_data) == {
        'messages': [{'content': 'The URL contains /auth', 'arguments': {'password': "[Scrubbed due to 'password']"}}],
        'tools': [{'parameters': {'properties': {'password': {'description': '[email]'}}}}],
        'functions': [{'parameters': {'properties': {'password': {'description': '[email]'}}}}],
        'response_format': {'json_schema': {'properties': {'password': {'description': '[email]'}}}},
    }
    assert span['attributes']['ordinary'] == "[Scrubbed due to 'auth']"


def test_legacy_openai_events_and_response_data_match_nested_keys():
    span = cast(
        ReadableSpanDict,
        {
            'name': 'test',
            'status': Status(),
            'instrumentation_scope': InstrumentationScope('logfire.openai'),
            'attributes': {
                'events': json.dumps([{'content': 'The URL contains /auth', 'arguments': {'password': 'hunter2'}}]),
                'response_data': json.dumps({'content': 'auth is a route', 'result': {'secret': 'hunter2'}}),
            },
            'events': [],
            'links': [],
        },
    )

    Scrubber(None).scrub_span(span)

    events = span['attributes']['events']
    response_data = span['attributes']['response_data']
    assert isinstance(events, str)
    assert isinstance(response_data, str)
    assert json.loads(events) == [
        {'content': 'The URL contains /auth', 'arguments': {'password': "[Scrubbed due to 'password']"}}
    ]
    assert json.loads(response_data) == {
        'content': 'auth is a route',
        'result': {'secret': "[Scrubbed due to 'secret']"},
    }


@pytest.mark.parametrize('key', ['gen_ai.tool.call.arguments', 'gen_ai.tool.call.result'])
def test_standalone_gen_ai_tool_payloads_still_match_string_values(key: str):
    result, notes = Scrubber(None).scrub_value(('attributes',), {key: '{"stdout":"password=hunter2"}'})

    assert json.loads(result[key]) == {'stdout': "[Scrubbed due to 'password']"}
    assert notes == [{'path': ('attributes', key, 'stdout'), 'matched_substring': 'password'}]


def test_gen_ai_definition_keeps_schema_keys_and_transforms_values():
    def transform(value: StringValue) -> str:
        return value.value.replace('alice@example.com', '[email]')

    value = {
        'gen_ai.tool.definitions': json.dumps(
            [{'parameters': {'properties': {'password': {'description': 'alice@example.com'}}}}]
        ),
        'gen_ai.input.messages': json.dumps({'content': 'alice@example.com and /auth'}),
    }

    result, notes = Scrubber(None, transform_string=transform).scrub_value(('attributes',), value)

    assert json.loads(result['gen_ai.tool.definitions']) == [
        {'parameters': {'properties': {'password': {'description': '[email]'}}}}
    ]
    assert json.loads(result['gen_ai.input.messages']) == {'content': '[email] and /auth'}
    assert notes == []


def test_semconv_input_messages_scrub_nested_authorization(exporter: TestExporter):
    attributes: dict[str, Any] = {'gen_ai.input.messages': {'authorization': 'foo'}}
    logfire.info('hi', **attributes)

    span = exporter.exported_spans_as_dict(parse_json_attributes=True)[-1]
    assert span['attributes']['gen_ai.input.messages'] == {'authorization': "[Scrubbed due to 'auth']"}


@pytest.mark.parametrize(
    'path',
    [
        ('attributes',),
        ('attributes', 'payload'),
        ('attributes', 'payload', 'attributes'),
        ('otel_events', 0, 'attributes'),
        ('links', 0, 'attributes'),
        ('log_body',),
        ('message',),
    ],
)
def test_transform_string_control_keys_only_skip_root_attributes(path: tuple[str | int, ...]):
    original = {key: 'alice@example.com' for key in Scrubber.NO_TRANSFORM_KEYS}
    result, notes = Scrubber(
        None, transform_string=lambda item: item.value.replace('alice@example.com', '[email]')
    ).scrub_value(path, original)

    assert result == (original if path == ('attributes',) else dict.fromkeys(original, '[email]'))
    assert notes == []


def test_transform_string_nested_control_keys_in_span_and_log(
    exporter: TestExporter, logs_exporter: TestLogExporter, config_kwargs: dict[str, Any]
):
    logfire.configure(
        **config_kwargs,
        scrubbing=logfire.ScrubbingOptions(
            transform_string=lambda item: item.value.replace('alice@example.com', '[email]')
        ),
    )
    payload = {'logfire.msg': 'alice@example.com', 'code.filepath': 'alice@example.com'}
    logfire.info('example', payload=payload)
    get_logger(__name__).emit(LogRecord(body=payload, attributes={'payload': json.dumps(payload)}))

    expected = dict.fromkeys(payload, '[email]')
    (span,) = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert span['attributes']['payload'] == expected
    (record,) = logs_exporter.exported_logs_as_dicts(parse_json_attributes=True)
    assert record['body'] == expected
    assert record['attributes']['payload'] == expected


def test_transform_string_skips_control_attributes():
    seen: list[tuple[str | int, ...]] = []

    def transform(value: StringValue) -> str:
        seen.append(value.path)
        return value.value.replace('alice@example.com', '[email]')

    original = {
        'logfire.span_type': 'span',
        'logfire.json_schema': '{"description":"alice@example.com"}',
        'logfire.scrubbed': '[{"matched_substring":"alice@example.com"}]',
        'code.filepath': 'alice@example.com',
        'code.function': 'alice@example.com',
        'code.lineno': 42,
        'payload': {'contact': 'alice@example.com'},
    }
    result, notes = Scrubber(None, transform_string=transform).scrub_value(('attributes',), original)

    assert result == {
        **original,
        'logfire.json_schema': '{"description":"[email]"}',
        'logfire.scrubbed': '[{"matched_substring":"[email]"}]',
        'payload': {'contact': '[email]'},
    }
    assert seen == [
        ('attributes', 'logfire.json_schema', 'description'),
        ('attributes', 'logfire.scrubbed', 0, 'matched_substring'),
        ('attributes', 'payload', 'contact'),
    ]
    assert notes == []


def test_internal_exception_in_transform_string_keeps_value_and_continues_pattern_search(
    caplog: pytest.LogCaptureFixture,
):
    def transform(value: StringValue) -> str:
        raise ValueError('transform failed')

    result, notes = Scrubber(None, transform_string=transform).scrub_value(
        ('attributes',), {'plain': 'alice@example.com', 'password': 'hunter2', 'do_not_scrub': 'secret=hunter2'}
    )

    assert result == {
        'plain': 'alice@example.com',
        'password': "[Scrubbed due to 'password']",
        'do_not_scrub': 'secret=hunter2',
    }
    assert notes == [{'path': ('attributes', 'password'), 'matched_substring': 'password'}]
    assert 'transform failed' in caplog.text


@pytest.mark.parametrize('invalid_result', [None, 42])
def test_non_string_transform_result_keeps_value_and_scrubs_other_values(invalid_result: Any):
    def transform(value: StringValue) -> str:
        if value.value == 'alice@example.com':
            return cast(str, invalid_result)
        return value.value

    result, notes = Scrubber(None, transform_string=transform).scrub_value(
        ('attributes',),
        {'contact': 'alice@example.com', 'password_contact': 'alice@example.com', 'password': 'hunter2'},
    )

    assert result == {
        'contact': invalid_result,
        'password_contact': "[Scrubbed due to 'password']",
        'password': "[Scrubbed due to 'password']",
    }
    assert notes == [
        {'path': ('attributes', 'password_contact'), 'matched_substring': 'password'},
        {'path': ('attributes', 'password'), 'matched_substring': 'password'},
    ]


def test_non_string_transform_result_does_not_expose_other_span_attributes(
    exporter: TestExporter, config_kwargs: dict[str, Any]
):
    def transform(value: StringValue) -> str:
        return cast(str, 42) if value.value == 'alice@example.com' else value.value

    logfire.configure(**config_kwargs, scrubbing=logfire.ScrubbingOptions(transform_string=transform))
    logfire.info('Example', contact='alice@example.com', password='hunter2')

    (span,) = exporter.exported_spans_as_dict()
    assert span['attributes']['contact'] == 42
    assert span['attributes']['password'] == "[Scrubbed due to 'password']"


def test_transform_string_writes_attributes_without_scrubbed_note(
    exporter: TestExporter, config_kwargs: dict[str, Any]
):
    logfire.configure(
        **config_kwargs,
        scrubbing=logfire.ScrubbingOptions(
            transform_string=lambda value: value.value.replace('alice@example.com', '[email]')
        ),
    )
    logfire.info('Example', contact='alice@example.com')

    (span,) = exporter.exported_spans_as_dict()
    assert span['attributes']['contact'] == '[email]'
    assert 'logfire.scrubbed' not in span['attributes']


def test_whole_message_is_transformed_before_console(exporter: TestExporter, config_kwargs: dict[str, Any]):
    seen: list[StringValue] = []
    output = StringIO()

    def transform(value: StringValue) -> str:
        seen.append(value)
        return value.value.replace('alice@example.com', '[email]')

    config_kwargs.update(
        console=logfire.ConsoleOptions(output=output),
        scrubbing=logfire.ScrubbingOptions(transform_string=transform),
    )
    logfire.configure(**config_kwargs)
    logfire.info('alice@example.com')

    assert 'alice@example.com' not in output.getvalue()
    assert '[email]' in output.getvalue()
    (span,) = exporter.exported_spans_as_dict()
    assert span['attributes']['logfire.msg'] == '[email]'
    message_values = [value.value for value in seen if value.path == ('attributes', 'logfire.msg')]
    assert message_values == ['alice@example.com']


def test_missing_message_defaults_to_span_name_before_console_transform(
    exporter: TestExporter, config_kwargs: dict[str, Any]
):
    from opentelemetry import trace

    output = StringIO()
    config_kwargs.update(
        console=logfire.ConsoleOptions(output=output),
        scrubbing=logfire.ScrubbingOptions(
            transform_string=lambda value: value.value.replace('alice@example.com', '[email]')
        ),
    )
    logfire.configure(**config_kwargs)
    with trace.get_tracer('test').start_as_current_span('alice@example.com', attributes={'logfire.msg': ''}):
        pass

    assert '[email]' in output.getvalue()
    (span,) = exporter.exported_spans_as_dict()
    assert span['attributes']['logfire.msg'] == '[email]'
    assert span['name'] == '[email]'


def test_empty_transformed_message_does_not_expose_span_name(exporter: TestExporter, config_kwargs: dict[str, Any]):
    from opentelemetry import trace

    output = StringIO()
    config_kwargs.update(
        console=logfire.ConsoleOptions(output=output),
        scrubbing=logfire.ScrubbingOptions(
            transform_string=lambda value: '' if value.path == ('attributes', 'logfire.msg') else value.value
        ),
    )
    logfire.configure(**config_kwargs)
    with trace.get_tracer('test').start_as_current_span(
        'alice@example.com', attributes={'logfire.msg': 'alice@example.com'}
    ):
        pass

    assert 'alice@example.com' not in output.getvalue()
    assert '<empty message>' in output.getvalue()
    (span,) = exporter.exported_spans_as_dict()
    assert span['attributes']['logfire.msg'] == ''


def test_empty_span_message_displays_placeholder(config_kwargs: dict[str, Any]):
    from opentelemetry import trace

    output = StringIO()
    config_kwargs['console'] = logfire.ConsoleOptions(output=output)
    logfire.configure(**config_kwargs)
    with trace.get_tracer('test').start_as_current_span('operation', attributes={'logfire.msg': ''}):
        pass

    assert '<empty message>' in output.getvalue()
    assert 'operation' not in output.getvalue()


@pytest.mark.parametrize('scope_name', ['logfire.openai', 'logfire.anthropic'])
def test_legacy_llm_message_is_transformed_early(scope_name: str):
    spans: list[ReadableSpan] = []

    class RecordingProcessor(SpanProcessor):
        def on_end(self, span: ReadableSpan) -> None:
            spans.append(span)

    processor = MainSpanProcessorWrapper(
        RecordingProcessor(),
        Scrubber(None, transform_string=lambda value: value.value.replace('alice@example.com', '[email]')),
    )
    processor.on_end(
        ReadableSpan(
            name='call',
            attributes={'logfire.msg': 'alice@example.com'},
            instrumentation_scope=InstrumentationScope(scope_name),
        )
    )

    assert spans[0].attributes == {'logfire.msg': '[email]'}


def test_absent_message_defaults_to_span_name_before_transform():
    spans: list[ReadableSpan] = []

    class RecordingProcessor(SpanProcessor):
        def on_end(self, span: ReadableSpan) -> None:
            spans.append(span)

    processor = MainSpanProcessorWrapper(
        RecordingProcessor(),
        Scrubber(None, transform_string=lambda value: value.value.replace('alice@example.com', '[email]')),
    )
    processor.on_end(ReadableSpan(name='alice@example.com', attributes={}))

    assert spans[0].attributes == {'logfire.msg': '[email]'}


@pytest.mark.parametrize('background', [False, True])
def test_console_tags_are_transformed_before_background_scrubbing(
    exporter: TestExporter, config_kwargs: dict[str, Any], background: bool
):
    output = StringIO()
    seen: list[StringValue] = []
    caller = get_ident()
    threads: list[tuple[tuple[str | int, ...], int]] = []

    def transform(value: StringValue) -> str:
        seen.append(value)
        threads.append((value.path, get_ident()))
        return value.value.replace('alice@example.com', '[email]')

    processor: SpanProcessor = BatchSpanProcessor(exporter) if background else SimpleSpanProcessor(exporter)
    config_kwargs.update(
        console=logfire.ConsoleOptions(output=output, colors='never', include_timestamps=False),
        additional_span_processors=[processor],
    )
    logfire.configure(**config_kwargs, scrubbing=logfire.ScrubbingOptions(transform_string=transform))
    logfire.with_tags('alice@example.com').info('hello')

    assert logfire.force_flush()
    assert 'alice@example.com' not in output.getvalue()
    assert '[email]' in output.getvalue()
    exported_attributes = exporter.exported_spans[-1].attributes
    assert exported_attributes is not None
    assert exported_attributes['logfire.tags'] == ('[email]',)
    assert (('attributes', 'logfire.tags', 0), caller) in threads
    assert StringValue(('attributes', 'logfire.tags', 0), 'alice@example.com') in seen


@pytest.mark.parametrize('background', [False, True])
def test_console_exception_is_transformed_before_background_scrubbing(
    exporter: TestExporter, config_kwargs: dict[str, Any], background: bool
):
    output = StringIO()
    seen: list[StringValue] = []

    def transform(value: StringValue) -> str:
        seen.append(value)
        return value.value.replace('alice@example.com', '[email]')

    processor: SpanProcessor = BatchSpanProcessor(exporter) if background else SimpleSpanProcessor(exporter)
    config_kwargs.update(
        console=logfire.ConsoleOptions(output=output, colors='never', include_timestamps=False),
        additional_span_processors=[processor],
    )
    logfire.configure(**config_kwargs, scrubbing=logfire.ScrubbingOptions(transform_string=transform))
    try:
        raise ValueError('alice@example.com')
    except ValueError:
        logfire.exception('failed')

    assert logfire.force_flush()
    assert 'alice@example.com' not in output.getvalue()
    assert '[email]' in output.getvalue()
    event = exporter.exported_spans[-1].events[-1]
    assert event.name == 'exception'
    assert event.attributes is not None
    assert event.attributes['exception.message'] == '[email]'
    for key in ('exception.type', 'exception.message', 'exception.stacktrace'):
        assert any(value.path == ('otel_events', 0, 'attributes', key) for value in seen)


def test_early_console_transform_only_visits_printed_fields():
    spans: list[ReadableSpan] = []
    seen: list[tuple[str | int, ...]] = []

    class RecordingProcessor(SpanProcessor):
        def on_end(self, span: ReadableSpan) -> None:
            spans.append(span)

    def transform(value: StringValue) -> str:
        seen.append(value.path)
        return value.value.replace('alice@example.com', '[email]')

    processor = MainSpanProcessorWrapper(RecordingProcessor(), Scrubber(None, transform_string=transform))
    processor.on_end(
        ReadableSpan(
            name='hello',
            attributes={'logfire.tags': ('alice@example.com',), 'unrelated': 'alice@example.com'},
            events=[
                SpanEvent('other', {'value': 'alice@example.com'}),
                SpanEvent(
                    'exception',
                    {
                        'exception.type': 'ValueError',
                        'exception.message': 'alice@example.com',
                        'exception.stacktrace': 'alice@example.com',
                        'other': 'alice@example.com',
                    },
                ),
                SpanEvent('exception', {'exception.message': 'alice@example.com'}),
            ],
        )
    )

    assert seen == [
        ('attributes', 'logfire.msg'),
        ('attributes', 'logfire.tags', 0),
        ('otel_events', 1, 'attributes', 'exception.type'),
        ('otel_events', 1, 'attributes', 'exception.message'),
        ('otel_events', 1, 'attributes', 'exception.stacktrace'),
    ]
    assert spans[0].attributes is not None
    assert spans[0].attributes['unrelated'] == 'alice@example.com'
    assert spans[0].events[0].attributes is not None
    assert spans[0].events[0].attributes['value'] == 'alice@example.com'
    assert spans[0].events[1].attributes is not None
    assert spans[0].events[1].attributes['other'] == 'alice@example.com'
    assert spans[0].events[2].attributes is not None
    assert spans[0].events[2].attributes['exception.message'] == 'alice@example.com'


def test_early_console_transform_stops_at_empty_first_exception():
    seen: list[tuple[str | int, ...]] = []

    class RecordingProcessor(SpanProcessor):
        def on_end(self, span: ReadableSpan) -> None:
            pass

    def transform(value: StringValue) -> str:
        seen.append(value.path)
        return value.value

    processor = MainSpanProcessorWrapper(RecordingProcessor(), Scrubber(None, transform_string=transform))
    processor.on_end(
        ReadableSpan(
            name='hello',
            events=[
                SpanEvent('exception', {}),
                SpanEvent('exception', {'exception.message': 'alice@example.com'}),
            ],
        )
    )

    assert seen == [('attributes', 'logfire.msg')]


def test_early_console_transform_leaves_unchanged_fields_alone():
    spans: list[ReadableSpan] = []

    class RecordingProcessor(SpanProcessor):
        def on_end(self, span: ReadableSpan) -> None:
            spans.append(span)

    processor = MainSpanProcessorWrapper(
        RecordingProcessor(), Scrubber(None, transform_string=lambda value: value.value)
    )
    tags = ('ordinary',)
    event = SpanEvent('exception', {'exception.type': 123, 'exception.message': 'ordinary'})
    processor.on_end(ReadableSpan(name='hello', attributes={'logfire.tags': tags}, events=[event]))

    assert spans[0].attributes is not None
    assert spans[0].attributes['logfire.tags'] is tags
    assert spans[0].events[0] is event


def test_early_console_tag_transform_uses_safe_key_scrubbing_for_json():
    spans: list[ReadableSpan] = []
    seen: list[StringValue] = []

    class RecordingProcessor(SpanProcessor):
        def on_end(self, span: ReadableSpan) -> None:
            spans.append(span)

    def transform(value: StringValue) -> str:
        seen.append(value)
        return value.value.replace('alice@example.com', '[email]')

    processor = MainSpanProcessorWrapper(RecordingProcessor(), Scrubber(None, transform_string=transform))
    processor.on_end(ReadableSpan(name='hello', attributes={'logfire.tags': ('{"contact":"alice@example.com"}',)}))

    assert spans[0].attributes is not None
    assert spans[0].attributes['logfire.tags'] == ('{"contact":"[email]"}',)
    assert StringValue(('attributes', 'logfire.tags', 0, 'contact'), 'alice@example.com') in seen


def test_console_exception_json_uses_nested_transform_path(exporter: TestExporter, config_kwargs: dict[str, Any]):
    output = StringIO()
    seen: list[StringValue] = []

    def transform(value: StringValue) -> str:
        seen.append(value)
        return '[email]' if value.path[-1] == 'contact' else value.value

    config_kwargs.update(
        console=logfire.ConsoleOptions(output=output, colors='never', include_timestamps=False),
        additional_span_processors=[BatchSpanProcessor(exporter)],
    )
    logfire.configure(**config_kwargs, scrubbing=logfire.ScrubbingOptions(transform_string=transform))
    try:
        raise ValueError('{"contact":"alice@example.com"}')
    except ValueError:
        logfire.exception('failed')

    assert logfire.force_flush()
    assert '│ ValueError: {"contact":"[email]"}' in output.getvalue()
    assert StringValue(('otel_events', 0, 'attributes', 'exception.message', 'contact'), 'alice@example.com') in seen


def test_early_console_transform_continues_after_callback_error(monkeypatch: pytest.MonkeyPatch):
    spans: list[ReadableSpan] = []
    monkeypatch.setattr(utils, 'log_internal_error', lambda: None)

    class RecordingProcessor(SpanProcessor):
        def on_end(self, span: ReadableSpan) -> None:
            spans.append(span)

    def transform(value: StringValue) -> str:
        if value.path == ('attributes', 'logfire.tags', 0):
            raise ValueError('transform failed')
        return value.value.replace('alice@example.com', '[email]')

    processor = MainSpanProcessorWrapper(RecordingProcessor(), Scrubber(None, transform_string=transform))
    processor.on_end(
        ReadableSpan(name='hello', attributes={'logfire.tags': ('alice@example.com', 'alice@example.com')})
    )

    assert spans[0].attributes is not None
    assert spans[0].attributes['logfire.tags'] == ('alice@example.com', '[email]')


def test_noop_scrubber_keeps_console_fields_unmodified():
    spans: list[ReadableSpan] = []

    class RecordingProcessor(SpanProcessor):
        def on_end(self, span: ReadableSpan) -> None:
            spans.append(span)

    original = ReadableSpan(
        name='hello',
        attributes={'logfire.tags': ('alice@example.com',)},
        events=[SpanEvent('exception', {'exception.message': 'alice@example.com'})],
    )
    MainSpanProcessorWrapper(RecordingProcessor(), NoopScrubber()).on_end(original)

    assert spans[0].attributes == original.attributes
    assert spans[0].events == original.events


def test_whole_message_is_not_transformed_again_during_export(exporter: TestExporter, config_kwargs: dict[str, Any]):
    message_calls = 0

    def transform(value: StringValue) -> str:
        nonlocal message_calls
        if value.path == ('attributes', 'logfire.msg'):
            message_calls += 1
            return value.value + 'z' * 5000
        return value.value

    logfire.configure(**config_kwargs, scrubbing=logfire.ScrubbingOptions(transform_string=transform))
    logfire.info('hello')

    (span,) = exporter.exported_spans_as_dict()
    assert span['attributes']['logfire.msg'] == 'hello' + 'z' * 5000
    assert message_calls == 1


@pytest.mark.parametrize(
    ('failing_step', 'expected_message'),
    [('normalization', '[email]'), ('message_transform', 'alice@example.com')],
)
def test_message_handling_after_main_processor_errors(
    monkeypatch: pytest.MonkeyPatch, failing_step: str, expected_message: str
):
    spans: list[ReadableSpan] = []
    monkeypatch.setattr(utils, 'log_internal_error', lambda: None)

    class RecordingProcessor(SpanProcessor):
        def on_end(self, span: ReadableSpan) -> None:
            spans.append(span)

    def fail(*_args: Any) -> None:
        raise ValueError('processing failed')

    scrubber = Scrubber(None, transform_string=lambda value: value.value.replace('alice@example.com', '[email]'))
    processor = MainSpanProcessorWrapper(ScrubbingSpanProcessor(RecordingProcessor(), scrubber), scrubber)
    if failing_step == 'normalization':
        monkeypatch.setattr(processor_wrapper, '_transform_langchain_span', fail)
    else:
        monkeypatch.setattr(scrubber, 'transform_message', fail)

    processor.on_end(ReadableSpan(name='call', attributes={'logfire.msg': 'alice@example.com'}))

    assert spans[0].attributes == {'logfire.msg': expected_message}


def test_console_fields_still_transform_after_message_error(monkeypatch: pytest.MonkeyPatch):
    spans: list[ReadableSpan] = []
    monkeypatch.setattr(utils, 'log_internal_error', lambda: None)

    class RecordingProcessor(SpanProcessor):
        def on_end(self, span: ReadableSpan) -> None:
            spans.append(span)

    def fail(*_args: Any) -> None:
        raise ValueError('message transform failed')

    scrubber = Scrubber(None, transform_string=lambda value: value.value.replace('alice@example.com', '[email]'))
    processor = MainSpanProcessorWrapper(RecordingProcessor(), scrubber)
    monkeypatch.setattr(scrubber, 'transform_message', fail)
    processor.on_end(ReadableSpan(name='hello', attributes={'logfire.tags': ('alice@example.com',)}))

    assert spans[0].attributes == {'logfire.tags': ('[email]',)}


def test_safe_key_formatted_value_is_transformed_end_to_end(exporter: TestExporter, config_kwargs: dict[str, Any]):
    seen: list[StringValue] = []

    def transform(value: StringValue) -> str:
        seen.append(value)
        return value.value.replace('alice@example.com', '[email]')

    logfire.configure(**config_kwargs, scrubbing=logfire.ScrubbingOptions(transform_string=transform))
    logfire.info('{do_not_scrub}', do_not_scrub='password=alice@example.com')

    (span,) = exporter.exported_spans_as_dict()
    assert span['attributes']['logfire.msg'] == 'password=[email]'
    assert 'logfire.scrubbed' not in span['attributes']
    assert StringValue(('message', 'do_not_scrub'), 'password=alice@example.com') in seen


def test_transform_string_covers_span_metadata_without_pattern_scrubbing(
    exporter: TestExporter, config_kwargs: dict[str, Any]
):
    seen: list[StringValue] = []
    matches: list[logfire.ScrubMatch] = []

    def transform(value: StringValue) -> str:
        if value.path[0] != 'attributes':
            seen.append(value)
        return value.value.replace('alice@example.com', '[email]')

    def callback(match: logfire.ScrubMatch) -> None:
        matches.append(match)

    logfire.configure(
        **config_kwargs, scrubbing=logfire.ScrubbingOptions(callback=callback, transform_string=transform)
    )
    with logfire.span('secret alice@example.com'):
        span = get_current_span()
        span.set_status(StatusCode.ERROR, 'secret alice@example.com')
        span.add_event('secret alice@example.com')

    span = exporter.exported_spans[-1]
    assert span.name == 'secret [email]'
    assert span.status.description == 'secret [email]'
    assert [event.name for event in span.events] == ['secret [email]']
    assert seen == snapshot(
        [
            # span_name also gets transformed for the pending span, which doesn't have the status or event.
            StringValue(path=('span_name',), value='secret alice@example.com'),
            StringValue(path=('span_name',), value='secret alice@example.com'),
            StringValue(path=('otel_status_message',), value='secret alice@example.com'),
            StringValue(path=('otel_events', 0, 'name'), value='secret alice@example.com'),
        ]
    )
    assert 'logfire.scrubbed' not in (span.attributes or {})


@pytest.mark.parametrize('error_type', [ValueError, RecursionError])
def test_scrub_json_that_cannot_be_parsed(monkeypatch: pytest.MonkeyPatch, error_type: type[Exception]):
    """A parse error must redact the text instead of aborting scrubbing of the whole span."""

    def raise_decode_error(*args: Any, **kwargs: Any):
        raise error_type('cannot decode JSON')

    monkeypatch.setattr(json, 'loads', raise_decode_error)

    result, scrubbed_notes = Scrubber(None).scrub_value(('attributes', 'payload'), b'["password"]')

    assert result == "[Scrubbed due to 'password']"
    assert [note['matched_substring'] for note in scrubbed_notes] == ['password']


def test_scrub_json_that_cannot_be_written_back(monkeypatch: pytest.MonkeyPatch):
    """A value that parses but cannot be walked or serialised is redacted as plain text."""

    def raise_recursion_error(*args: Any, **kwargs: Any):
        raise RecursionError('maximum recursion depth exceeded')

    monkeypatch.setattr(json, 'dumps', raise_recursion_error)

    result, scrubbed_notes = Scrubber(None).scrub_value(('attributes', 'payload'), b'["password=hunter2"]')

    assert result == "[Scrubbed due to 'password']"
    assert scrubbed_notes == snapshot(
        [
            {'path': ('attributes', 'payload', 0), 'matched_substring': 'password'},
            {'path': ('attributes', 'payload'), 'matched_substring': 'password'},
        ]
    )


def test_scrub_json_containers_without_a_raw_pattern_match(exporter: TestExporter):
    logfire.info('Example', data=r'{"pass\u0077ord":"hunter2"}', unchanged='{"amount":1e400}')

    (span,) = exporter.exported_spans_as_dict()
    assert json.loads(span['attributes']['data']) == {'password': "[Scrubbed due to 'password']"}
    assert span['attributes']['unchanged'] == '{"amount":1e400}'


def test_scrub_deeply_nested_json_strings():
    def nested_json(levels: int, text: str) -> str:
        for _ in range(levels):
            text = '["' + text.replace('\\', r'\u005c').replace('"', r'\u0022') + '"]'
        return text

    def decode(value: str, levels: int) -> str:
        for _ in range(levels):
            (value,) = json.loads(value)
        return value

    scrubber = Scrubber(None)
    path = ('attributes', 'payload')

    shallow, notes = scrubber.scrub_value(path, nested_json(4, 'password=hunter2'))
    assert decode(shallow, 4) == "[Scrubbed due to 'password']"
    assert notes == [{'path': (*path, 0, 0, 0, 0), 'matched_substring': 'password'}]

    for levels in (5, 50):
        value = nested_json(levels, 'password=hunter2')
        result, notes = scrubber.scrub_value(path, value)
        assert decode(result, 4) == '[Scrubbed due to deeply nested JSON]'
        assert len(result) < len(value)
        assert notes == [{'path': (*path, *(0 for _ in range(levels))), 'matched_substring': 'password'}]

        unchanged = nested_json(levels, 'hunter2')
        assert scrubber.scrub_value(path, unchanged) == (unchanged, [])

    escaped = nested_json(5, r'{"pass\u0077ord":"hunter2"}')
    result, notes = scrubber.scrub_value(path, escaped)
    assert decode(result, 4) == '[Scrubbed due to deeply nested JSON]'
    assert notes == [{'path': (*path, 0, 0, 0, 0, 0, 'password'), 'matched_substring': 'password'}]


def test_internal_exception_in_scrubbing_callback_does_not_export_secrets(
    exporter: TestExporter, config_kwargs: dict[str, Any], caplog: pytest.LogCaptureFixture
):
    def callback(match: logfire.ScrubMatch):
        if match.path == ('attributes', 'password'):
            raise RuntimeError('key callback failed')
        if match.path == ('attributes', 'data', 'password'):
            raise ValueError('JSON callback failed')

    logfire.configure(**config_kwargs, scrubbing=logfire.ScrubbingOptions(callback=callback))
    logfire.info('Example', password='hunter2', data=r'{"pass\u0077ord":"hunter2"}', other='secret=hunter2')

    (span,) = exporter.exported_spans_as_dict()
    attributes = span['attributes']
    assert attributes['password'] == "[Scrubbed due to 'password']"
    assert json.loads(attributes['data']) == {'password': "[Scrubbed due to 'password']"}
    assert attributes['other'] == "[Scrubbed due to 'secret']"
    assert [record.exc_info[0] for record in caplog.records if record.exc_info] == [RuntimeError, ValueError]


@pytest.mark.parametrize('copy_container', [False, True])
@pytest.mark.parametrize('container', [{'password': 'hunter2'}, [{'password': 'hunter2'}]])
def test_callback_whitelists_container_key_but_scrubs_contents(container: Any, copy_container: bool):
    def callback(match: logfire.ScrubMatch):
        if match.path == ('attributes', 'password_hint'):
            return match.value.copy() if copy_container else match.value

    result, notes = Scrubber(None, callback).scrub_value(('attributes',), {'password_hint': container})

    expected = {'password': "[Scrubbed due to 'password']"}
    assert result == {'password_hint': [expected] if isinstance(container, list) else expected}
    expected_path = (
        ('attributes', 'password_hint', 0, 'password')
        if isinstance(container, list)
        else ('attributes', 'password_hint', 'password')
    )
    assert notes == [{'path': expected_path, 'matched_substring': 'password'}]


def test_callback_receives_scrubbed_container_before_returning_subset():
    def callback(match: logfire.ScrubMatch):
        if match.path == ('attributes', 'password_hint'):
            assert match.value == {'password': "[Scrubbed due to 'password']", 'keep': 'yes'}
            return {'password': match.value['password']}

    result, notes = Scrubber(None, callback).scrub_value(
        ('attributes',), {'password_hint': {'password': 'hunter2', 'keep': 'yes'}}
    )

    assert result == {'password_hint': {'password': "[Scrubbed due to 'password']"}}
    assert notes == [{'path': ('attributes', 'password_hint', 'password'), 'matched_substring': 'password'}]


def test_replaced_mapping_schema_does_not_keep_mapping_keys(exporter: TestExporter):
    mixed = {
        'tok-active': datetime(2030, 1, 1),
        'tok-revoked': UUID('12345678-1234-5678-1234-567812345678'),
    }
    logfire.info('Example', sessions=mixed, user={'sessions': mixed, 'created': datetime(2030, 1, 1)}, public=mixed)

    (span,) = exporter.exported_spans_as_dict(parse_json_attributes=True)
    attributes = span['attributes']
    assert attributes['sessions'] == "[Scrubbed due to 'session']"
    assert attributes['user']['sessions'] == "[Scrubbed due to 'session']"
    properties = attributes['logfire.json_schema']['properties']
    assert properties['sessions'] == {'type': 'object'}
    assert properties['user']['properties']['sessions'] == {'type': 'object'}
    assert properties['user']['properties']['created'] == {
        'type': 'string',
        'format': 'date-time',
        'x-python-datatype': 'datetime',
    }
    assert set(properties['public']['properties']) == set(mixed)
    assert 'tok-active' not in json.dumps(attributes['logfire.json_schema']['properties']['sessions'])
    assert 'tok-revoked' not in json.dumps(attributes['logfire.json_schema']['properties']['user'])


def test_callback_reduced_mapping_schema_does_not_keep_removed_keys(
    exporter: TestExporter, config_kwargs: dict[str, Any]
):
    def callback(match: logfire.ScrubMatch):
        if match.path == ('attributes', 'sessions'):
            return json.dumps({'count': len(json.loads(match.value))})

    logfire.configure(**config_kwargs, scrubbing=logfire.ScrubbingOptions(callback=callback))
    logfire.info(
        'Example',
        sessions={
            'tok-active': datetime(2030, 1, 1),
            'tok-revoked': UUID('12345678-1234-5678-1234-567812345678'),
        },
    )

    (span,) = exporter.exported_spans_as_dict(parse_json_attributes=True)
    attributes = span['attributes']
    assert attributes['sessions'] == {'count': 2}
    assert attributes['logfire.json_schema']['properties']['sessions'] == {'type': 'object'}
    assert 'tok-' not in json.dumps(attributes)


def test_callback_allowed_mapping_keeps_its_schema(exporter: TestExporter, config_kwargs: dict[str, Any]):
    def callback(match: logfire.ScrubMatch):
        if match.path == ('attributes', 'sessions'):
            return match.value

    logfire.configure(**config_kwargs, scrubbing=logfire.ScrubbingOptions(callback=callback))
    logfire.info(
        'Example',
        sessions={
            'tok-active': datetime(2030, 1, 1),
            'tok-revoked': UUID('12345678-1234-5678-1234-567812345678'),
        },
    )

    (span,) = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert set(span['attributes']['logfire.json_schema']['properties']['sessions']['properties']) == {
        'tok-active',
        'tok-revoked',
    }


def test_value_scrubbed_before_matching_key_also_loses_schema_detail(exporter: TestExporter):
    class Secret(Enum):
        PASSWORD = 'password=hunter2'

    logfire.info('Example', password=Secret.PASSWORD)

    (span,) = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert span['attributes']['password'] == "[Scrubbed due to 'password']"
    assert span['attributes']['logfire.json_schema']['properties']['password'] == {'type': 'string'}
    assert 'hunter2' not in json.dumps(span['attributes'])


def test_replaced_mapping_schema_in_lists_and_shared_mapping_schema(exporter: TestExporter):
    mixed = {'tok-active': datetime(2030, 1, 1), 'tok-revoked': UUID('12345678-1234-5678-1234-567812345678')}
    logfire.info(
        'Example',
        users=[{'sessions': mixed}, {'sessions': mixed, 'created': datetime(2030, 1, 1)}],
        users_by_name={'alice': {'sessions': mixed}, 'bob': {'sessions': mixed}},
    )

    (span,) = exporter.exported_spans_as_dict(parse_json_attributes=True)
    schema = span['attributes']['logfire.json_schema']['properties']
    assert schema['users']['prefixItems'][0]['additionalProperties'] == {'type': 'object'}
    assert schema['users']['prefixItems'][1]['properties']['sessions'] == {'type': 'object'}
    assert schema['users_by_name']['additionalProperties']['additionalProperties'] == {'type': 'object'}
    assert 'tok-' not in json.dumps(schema)


@pytest.mark.parametrize('schema_value', ['not json', '[]', '{"type":"object"}'])
def test_replaced_mapping_keeps_unusable_schema(exporter: TestExporter, schema_value: str):
    get_tracer(__name__).start_span(
        'Example', attributes={'sessions': '{"tok-active":1}', 'logfire.json_schema': schema_value}
    ).end()

    (span,) = exporter.exported_spans_as_dict()
    assert span['attributes']['sessions'] == "[Scrubbed due to 'session']"
    assert span['attributes']['logfire.json_schema'] == schema_value


def test_replaced_mapping_keeps_schema_when_path_is_missing(exporter: TestExporter):
    get_tracer(__name__).start_span(
        'Example',
        attributes={
            'user': '{"sessions":{"tok-active":1}}',
            'logfire.json_schema': '{"type":"object","properties":{"user":{"type":"object","title":"User"}}}',
        },
    ).end()

    (span,) = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert span['attributes']['logfire.json_schema']['properties']['user'] == {'type': 'object', 'title': 'User'}


def test_replaced_mapping_keeps_array_schema_when_prefix_item_is_missing(exporter: TestExporter):
    schema: dict[str, Any] = {'type': 'object', 'properties': {'data': {'type': 'array', 'prefixItems': []}}}
    get_tracer(__name__).start_span(
        'Example',
        attributes={
            'data': '[{"sessions":{"tok-active":1}}]',
            'logfire.json_schema': json.dumps(schema),
        },
    ).end()

    (span,) = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert span['attributes']['logfire.json_schema']['properties']['data'] == {'type': 'array', 'prefixItems': []}


def test_replaced_mapping_keeps_schema_without_type(exporter: TestExporter):
    schema = {'type': 'object', 'properties': {'sessions': {'description': 'keep'}}}
    get_tracer(__name__).start_span(
        'Example',
        attributes={
            'sessions': '{"tok-active":1}',
            'logfire.json_schema': json.dumps(schema),
        },
    ).end()

    (span,) = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert span['attributes']['logfire.json_schema'] == schema


def test_unrepresented_attribute_does_not_prune_other_schema(exporter: TestExporter):
    schema = '{"type":"object","properties":{"created":{"type":"string","format":"date-time"}}}'
    get_tracer(__name__).start_span(
        'Example', attributes={'sessions': '{"tok-active":1}', 'logfire.json_schema': schema}
    ).end()

    (span,) = exporter.exported_spans_as_dict()
    assert span['attributes']['sessions'] == "[Scrubbed due to 'session']"
    assert span['attributes']['logfire.json_schema'] == schema


def test_non_string_child_key_does_not_prevent_parent_redaction():
    result, notes = Scrubber(None).scrub_value(('attributes',), {'credentials': {1: 'enabled'}})

    assert result == {'credentials': "[Scrubbed due to 'credential']"}
    assert notes == [{'path': ('attributes', 'credentials'), 'matched_substring': 'credential'}]


def test_callback_receives_scrubbed_json_attribute(exporter: TestExporter, config_kwargs: dict[str, Any]):
    def callback(match: logfire.ScrubMatch):
        if match.path == ('attributes', 'password_hint'):
            value = json.loads(match.value)
            assert value == {'password': "[Scrubbed due to 'password']", 'keep': 'yes'}
            return json.dumps({'password': value['password']})

    logfire.configure(**config_kwargs, scrubbing=logfire.ScrubbingOptions(callback=callback))
    logfire.info('Example', password_hint={'password': 'hunter2', 'keep': 'yes'})

    (span,) = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert span['attributes']['password_hint'] == {'password': "[Scrubbed due to 'password']"}


def test_callback_equal_container_copy_only_rewrites_json_when_nested_value_changes():
    def callback(match: logfire.ScrubMatch):
        if match.path == ('attributes', 'data', 'password_hint'):
            return match.value.copy()

    scrubber = Scrubber(None, callback)
    unchanged = '{"password_hint":{"amount":1e400}}'
    assert scrubber.scrub_value(('attributes', 'data'), unchanged) == (unchanged, [])

    changed = '{"password_hint":{"password":"hunter2"}}'
    result, notes = scrubber.scrub_value(('attributes', 'data'), changed)
    assert json.loads(result) == {'password_hint': {'password': "[Scrubbed due to 'password']"}}
    assert notes == [{'path': ('attributes', 'data', 'password_hint', 'password'), 'matched_substring': 'password'}]


def test_callback_changed_container_is_final():
    replacement = {'password': 'allowed'}

    def callback(match: logfire.ScrubMatch):
        if match.path == ('attributes', 'password_hint'):
            return replacement

    result, notes = Scrubber(None, callback).scrub_value(('attributes',), {'password_hint': {'password': 'hunter2'}})

    assert result == {'password_hint': replacement}
    assert notes == [{'path': ('attributes', 'password_hint', 'password'), 'matched_substring': 'password'}]


def test_callback_container_with_ambiguous_equality_is_final():
    class IncomparableDict(dict[str, str]):
        def __eq__(self, other: object) -> bool:
            raise RuntimeError('cannot compare')

    replacement = IncomparableDict(password='allowed')

    def callback(match: logfire.ScrubMatch):
        if match.path == ('attributes', 'password_hint'):
            return replacement

    result, notes = Scrubber(None, callback).scrub_value(
        ('attributes',), {'password_hint': IncomparableDict(password='hunter2')}
    )

    assert result['password_hint'] is replacement
    assert notes == [{'path': ('attributes', 'password_hint', 'password'), 'matched_substring': 'password'}]


class PasswordError(Exception):
    pass


def test_scrub_events(exporter: TestExporter):
    def get_password():
        with logfire.span('get_password'):
            get_current_span().add_event('password', {'password': 'hunter2', 'other': 'safe'})
            try:
                raise PasswordError('Password: hunter2')
            except Exception as e:
                get_current_span().record_exception(e, attributes={'exception.stacktrace': 'wrong and secret'})
                raise

    with pytest.raises(PasswordError):
        get_password()

    # We redact:
    # - The `password` event attribute.
    # We don't redact (despite containing "password"):
    # - The event name.
    # - The exception stuff.
    assert exporter.exported_spans_as_dict() == snapshot(
        [
            {
                'name': 'get_password',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 5000000000,
                'attributes': {
                    'code.filepath': 'test_secret_scrubbing.py',
                    'code.function': 'get_password',
                    'code.lineno': 123,
                    'logfire.msg_template': 'get_password',
                    'logfire.msg': 'get_password',
                    'logfire.span_type': 'span',
                    'logfire.level_num': 17,
                    'logfire.exception.fingerprint': '0000000000000000000000000000000000000000000000000000000000000000',
                    'logfire.scrubbed': IsJson(
                        [
                            {
                                'path': ['otel_events', 0, 'attributes', 'password'],
                                'matched_substring': 'password',
                            },
                        ]
                    ),
                },
                'events': [
                    {
                        'name': 'password',
                        'timestamp': 2000000000,
                        'attributes': {
                            'password': "[Scrubbed due to 'password']",
                            'other': 'safe',
                        },
                    },
                    {
                        'name': 'exception',
                        'timestamp': 3000000000,
                        'attributes': {
                            'exception.type': 'tests.test_secret_scrubbing.PasswordError',
                            'exception.message': 'Password: hunter2',
                            'exception.stacktrace': 'wrong and secret',
                            'exception.escaped': 'False',
                        },
                    },
                    {
                        'name': 'exception',
                        'timestamp': 4000000000,
                        'attributes': {
                            'exception.type': 'tests.test_secret_scrubbing.PasswordError',
                            'exception.message': 'Password: hunter2',
                            'exception.stacktrace': 'tests.test_secret_scrubbing.PasswordError: Password: hunter2',
                            'exception.escaped': 'True',
                        },
                    },
                ],
            }
        ]
    )


def test_scrubbing_config(exporter: TestExporter, logs_exporter: TestLogExporter, config_kwargs: dict[str, Any]):
    def callback(match: logfire.ScrubMatch):
        if match.path[-1] == 'my_password':
            return str(match)
        elif match.path[-1] == 'bad_value':
            # OpenTelemetry versions may drop or stringify unsupported objects.
            return match

    config_kwargs['advanced'].log_record_processors = [SimpleLogRecordProcessor(logs_exporter)]
    logfire.configure(
        scrubbing=logfire.ScrubbingOptions(
            extra_patterns=['my_pattern'],
            callback=callback,
        ),
        **config_kwargs,
    )

    # Ignore the version-specific representation of the arbitrary callback object.
    logfire.info('hi', my_password='hunter2', other='matches_my_pattern', bad_value='the_password')

    get_logger(__name__).emit(
        LogRecord(attributes={'my_password': 'hunter2', 'bad_value': 'the_password', 'event.name': 'hi'})
    )

    spans = exporter.exported_spans_as_dict()
    spans[0]['attributes'].pop('bad_value', None)
    assert spans == snapshot(
        [
            {
                'name': 'hi',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 1000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'hi',
                    'logfire.msg': 'hi',
                    'code.filepath': 'test_secret_scrubbing.py',
                    'code.function': 'test_scrubbing_config',
                    'code.lineno': 123,
                    'my_password': (
                        'ScrubMatch('
                        "path=('attributes', 'my_password'), "
                        "value='hunter2', "
                        "pattern_match=<re.Match object; span=(3, 11), match='password'>"
                        ')'
                    ),
                    'other': "[Scrubbed due to 'my_pattern']",
                    'logfire.json_schema': '{"type":"object","properties":{"my_password":{},"other":{},"bad_value":{}}}',
                    'logfire.scrubbed': '[{"path": ["attributes", "other"], "matched_substring": "my_pattern"}]',
                },
            }
        ]
    )

    logs = logs_exporter.exported_logs_as_dicts()
    logs[0]['attributes'].pop('bad_value', None)
    assert logs == snapshot(
        [
            {
                'body': None,
                'severity_number': None,
                'severity_text': None,
                'attributes': {
                    'my_password': (
                        'ScrubMatch('
                        "path=('attributes', 'my_password'), "
                        "value='hunter2', "
                        "pattern_match=<re.Match object; span=(3, 11), match='password'>"
                        ')'
                    ),
                    'event.name': 'hi',
                },
                'timestamp': 2000000000,
                'observed_timestamp': 3000000000,
                'trace_id': 0,
                'span_id': 0,
                'trace_flags': 0,
            }
        ]
    )


def test_dont_scrub_resource(exporter: TestExporter, config_kwargs: dict[str, Any], monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(OTEL_RESOURCE_ATTRIBUTES, 'my_password=hunter2,yours=your_password,other=safe=good')
    logfire.configure(**config_kwargs)
    logfire.info('hi')
    assert dict(exporter.exported_spans[0].resource.attributes) == IsPartialDict(
        {
            'telemetry.sdk.language': 'python',
            'telemetry.sdk.name': 'opentelemetry',
            'my_password': 'hunter2',
            'yours': 'your_password',
            'other': 'safe=good',
        }
    )


def test_disabled_scrubbing_keeps_otel_log_message(logs_exporter: TestLogExporter, config_kwargs: dict[str, Any]):
    config_kwargs['advanced'].log_record_processors = [SimpleLogRecordProcessor(logs_exporter)]
    logfire.configure(**config_kwargs, scrubbing=False)

    get_logger(__name__).emit(LogRecord(attributes={'logfire.msg': 'alice@example.com'}))

    (record,) = logs_exporter.get_finished_logs()
    assert record.log_record.attributes is not None
    assert record.log_record.attributes['logfire.msg'] == 'alice@example.com'


def test_disable_scrubbing(exporter: TestExporter, logs_exporter: TestLogExporter, config_kwargs: dict[str, Any]):
    config_kwargs['advanced'].log_record_processors = [SimpleLogRecordProcessor(logs_exporter)]
    logfire.configure(**config_kwargs, scrubbing=False)

    config = logfire.DEFAULT_LOGFIRE_INSTANCE.config
    assert config.scrubbing is False
    assert isinstance(config.scrubber, NoopScrubber)

    logfire.info('Password: {user_password}', user_password='my secret password')
    get_logger(__name__).emit(
        LogRecord(
            event_name='Password: {user_password}',
            attributes={'user_password': 'my secret password', 'event.name': 'Password: {user_password}'},
        )
    )
    assert logs_exporter.get_finished_logs()[0].log_record.event_name == 'Password: {user_password}'
    assert exporter.exported_spans_as_dict() == snapshot(
        [
            {
                'name': 'Password: {user_password}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 1000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'Password: {user_password}',
                    'logfire.msg': 'Password: my secret password',
                    'code.filepath': 'test_secret_scrubbing.py',
                    'code.function': 'test_disable_scrubbing',
                    'code.lineno': 123,
                    'user_password': 'my secret password',
                    'logfire.json_schema': '{"type":"object","properties":{"user_password":{}}}',
                },
            }
        ]
    )
    assert logs_exporter.exported_logs_as_dicts() == snapshot(
        [
            {
                'body': None,
                'severity_number': None,
                'severity_text': None,
                'attributes': {
                    'user_password': 'my secret password',
                    'event.name': 'Password: {user_password}',
                },
                'timestamp': 2000000000,
                'observed_timestamp': 3000000000,
                'trace_id': 0,
                'span_id': 0,
                'trace_flags': 0,
            }
        ]
    )


def test_do_not_scrub(exporter: TestExporter):
    # do_not_scrub is a safe key to provide a crude workaround, but it only works if the matched value is *inside*
    logfire.info(
        'hi',
        x=[
            {'do_not_scrub': 'not_secret'},  # only this works
            {'not_secret': 'do_not_scrub'},
            {'not_secret': {'do_not_scrub': 'foo'}},
        ],
    )
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'hi',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 1000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'hi',
                    'logfire.msg': 'hi',
                    'code.filepath': 'test_secret_scrubbing.py',
                    'code.function': 'test_do_not_scrub',
                    'code.lineno': 123,
                    'x': [
                        {'do_not_scrub': 'not_secret'},
                        {'not_secret': "[Scrubbed due to 'secret']"},
                        {'not_secret': "[Scrubbed due to 'secret']"},
                    ],
                    'logfire.json_schema': {'type': 'object', 'properties': {'x': {'type': 'array'}}},
                    'logfire.scrubbed': [
                        {'path': ['attributes', 'x', 1, 'not_secret'], 'matched_substring': 'secret'},
                        {'path': ['attributes', 'x', 2, 'not_secret'], 'matched_substring': 'secret'},
                    ],
                },
            }
        ]
    )


def test_fstring_magic_scrubbing(exporter: TestExporter):
    password = 'secret-password'
    name = 'John'
    logfire.info(f'User: {name}, password: {password}', foo=1234)

    assert exporter.exported_spans_as_dict() == snapshot(
        [
            {
                'name': 'User: {name}, password: {password}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 1000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'User: {name}, password: {password}',
                    'logfire.msg': "User: John, password: [Scrubbed due to 'secret']",
                    'code.filepath': 'test_secret_scrubbing.py',
                    'code.function': 'test_fstring_magic_scrubbing',
                    'code.lineno': 123,
                    'foo': 1234,
                    'name': 'John',
                    'password': "[Scrubbed due to 'password']",
                    'logfire.json_schema': '{"type":"object","properties":{"foo":{},"name":{},"password":{}}}',
                    'logfire.scrubbed': IsJson(
                        [
                            {'path': ['message', 'password'], 'matched_substring': 'secret'},
                            {'path': ['attributes', 'password'], 'matched_substring': 'secret'},
                            {'path': ['attributes', 'password'], 'matched_substring': 'password'},
                        ]
                    ),
                },
            }
        ]
    )


def test_word_boundaries(exporter: TestExporter):
    logfire.info(
        'hi',
        x=[
            'abcjwt',
            'abc_jwt',
            'abc-jwt',
            'csrf123',
            'csrf_123',
            'csrf/123',
            '456/csrf/123',
        ],
    )
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'hi',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 1000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'hi',
                    'logfire.msg': 'hi',
                    'code.filepath': 'test_secret_scrubbing.py',
                    'code.function': 'test_word_boundaries',
                    'code.lineno': 123,
                    'x': [
                        'abcjwt',
                        "[Scrubbed due to '_jwt']",
                        "[Scrubbed due to 'jwt']",
                        'csrf123',
                        "[Scrubbed due to 'csrf_']",
                        "[Scrubbed due to 'csrf']",
                        "[Scrubbed due to 'csrf']",
                    ],
                    'logfire.json_schema': {'type': 'object', 'properties': {'x': {'type': 'array'}}},
                    'logfire.scrubbed': [
                        {'path': ['attributes', 'x', 1], 'matched_substring': '_jwt'},
                        {'path': ['attributes', 'x', 2], 'matched_substring': 'jwt'},
                        {'path': ['attributes', 'x', 4], 'matched_substring': 'csrf_'},
                        {'path': ['attributes', 'x', 5], 'matched_substring': 'csrf'},
                        {'path': ['attributes', 'x', 6], 'matched_substring': 'csrf'},
                    ],
                },
            }
        ]
    )


def test_default_patterns_match_docs():
    """The default scrubbing patterns are documented, so the docs must be kept in sync with the code.

    The docs list is generated from `DEFAULT_PATTERNS`. If it has drifted, this test rewrites
    the docs to match (so a local re-run passes) and then fails, like inline-snapshot's fix mode.
    """
    from logfire._internal.scrubbing import DEFAULT_PATTERNS

    docs = Path(__file__).parent.parent / 'docs' / 'how-to-guides' / 'scrubbing.md'
    content = docs.read_text()

    # `repr` of each pattern reproduces exactly how it's written in the docs code block.
    expected_block = '[\n' + ''.join(f'    {pattern!r},\n' for pattern in DEFAULT_PATTERNS) + ']'

    # Match the ```python [...] ``` block that follows the "default scrubbing patterns" sentence.
    match = re.search(
        r'(Here are the default scrubbing patterns:\n+```python\n)(\[.*?\])(\n```)',
        content,
        re.DOTALL,
    )
    assert match, 'Could not find the default scrubbing patterns code block in the docs'

    if match.group(2) != expected_block:
        docs.write_text(content[: match.start(2)] + expected_block + content[match.end(2) :])
        pytest.fail(
            f'The scrubbing patterns documented in {docs} were out of sync with `DEFAULT_PATTERNS` '
            'in logfire-sdk/logfire/_internal/scrubbing.py. The docs have been updated to match; re-run to confirm.'
        )


def test_logfire_token_prefix_scrubbing(exporter: TestExporter):
    logfire.info(
        'hi',
        x=[
            'pylf_v1_abc123xyz',
            'pylf_v2_sometoken',
            'pylf_v10_longerversion',
            'not_pylf_v1_token',
            'pylf_v1_',
        ],
    )
    # pylf_v\d+_ pattern matches Logfire API token prefixes.
    # Tokens like 'pylf_v1_abc123xyz' get scrubbed, but the prefix alone is kept.
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'hi',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 1000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'hi',
                    'logfire.msg': 'hi',
                    'code.filepath': 'test_secret_scrubbing.py',
                    'code.function': 'test_logfire_token_prefix_scrubbing',
                    'code.lineno': 123,
                    'x': [
                        "[Scrubbed due to 'pylf_v1_']",
                        "[Scrubbed due to 'pylf_v2_']",
                        "[Scrubbed due to 'pylf_v10_']",
                        "[Scrubbed due to 'pylf_v1_']",
                        'pylf_v1_',
                    ],
                    'logfire.json_schema': {'type': 'object', 'properties': {'x': {'type': 'array'}}},
                    'logfire.scrubbed': [
                        {'path': ['attributes', 'x', 0], 'matched_substring': 'pylf_v1_'},
                        {'path': ['attributes', 'x', 1], 'matched_substring': 'pylf_v2_'},
                        {'path': ['attributes', 'x', 2], 'matched_substring': 'pylf_v10_'},
                        {'path': ['attributes', 'x', 3], 'matched_substring': 'pylf_v1_'},
                    ],
                },
            }
        ]
    )


def test_oauth_token_names_scrubbed(exporter: TestExporter):
    logfire.info(
        'hi',
        access_token='ya29.a0Af',
        refresh_token='1//0gLk',
        id_token='eyJhbGciOi',
        bearer_token='abc123',
        input_tokens=10,
        max_tokens=100,
        token='kept',
        error='invalid token',
    )
    # A bare `token`, LLM token counts, and prose like 'invalid token' are deliberately not matched.
    attributes = exporter.exported_spans_as_dict()[0]['attributes']
    assert {
        k: attributes[k]
        for k in [
            'access_token',
            'refresh_token',
            'id_token',
            'bearer_token',
            'input_tokens',
            'max_tokens',
            'token',
            'error',
        ]
    } == snapshot(
        {
            'access_token': "[Scrubbed due to 'access_token']",
            'refresh_token': "[Scrubbed due to 'refresh_token']",
            'id_token': "[Scrubbed due to 'id_token']",
            'bearer_token': "[Scrubbed due to 'bearer_token']",
            'input_tokens': 10,
            'max_tokens': 100,
            'token': 'kept',
            'error': 'invalid token',
        }
    )


def test_passphrase_and_signing_keys_scrubbed(exporter: TestExporter):
    logfire.info(
        'hi',
        passphrase='correct horse',
        signing_key='k1',
        hmac_key='k2',
        webhook_hmac_key='k3',
        keyboard_layout='uk',
    )
    attributes = exporter.exported_spans_as_dict()[0]['attributes']
    assert {
        k: attributes[k] for k in ['passphrase', 'signing_key', 'hmac_key', 'webhook_hmac_key', 'keyboard_layout']
    } == snapshot(
        {
            'passphrase': "[Scrubbed due to 'passphrase']",
            'signing_key': "[Scrubbed due to 'signing_key']",
            'hmac_key': "[Scrubbed due to 'hmac_key']",
            'webhook_hmac_key': "[Scrubbed due to 'hmac_key']",
            'keyboard_layout': 'uk',
        }
    )


def test_aws_security_tokens_scrubbed(exporter: TestExporter):
    logfire.info(
        'hi',
        aws_security_token='FwoGZXIvYXdzEA',
        security_token='IQoJb3JpZ2luX2Vj',
        headers={'X-Amz-Security-Token': 'FwoGZXIvYXdzEB'},
        security_level='high',
    )
    attributes = exporter.exported_spans_as_dict(parse_json_attributes=True)[0]['attributes']
    assert {
        k: attributes[k] for k in ['aws_security_token', 'security_token', 'headers', 'security_level']
    } == snapshot(
        {
            'aws_security_token': "[Scrubbed due to 'security_token']",
            'security_token': "[Scrubbed due to 'security_token']",
            'headers': {'X-Amz-Security-Token': "[Scrubbed due to 'Security-Token']"},
            'security_level': 'high',
        }
    )


def test_validation_error_input_scrubbed(exporter: TestExporter, config_kwargs: dict[str, Any]):
    logfire.configure(**config_kwargs, scrubbing=logfire.ScrubbingOptions(extra_patterns=['^pin$']))
    logfire.info(
        'hi',
        errors=[
            {'type': 'string_too_short', 'loc': ['body', 'username'], 'msg': 'short', 'input': 'al'},
            {'type': 'string_too_short', 'loc': ['body', 'password'], 'msg': 'short', 'input': 'hunter2'},
            {
                'type': 'string_too_short',
                'loc': ['body', 'credentials', 'password'],
                'msg': 'short',
                'input': 'hunter2',
            },
            # A parent name counts too, like a parent key.
            {'type': 'string_too_short', 'loc': ['body', 'credentials', 'code'], 'msg': 'short', 'input': '12'},
            # The anchored pattern matches after the `body` prefix, and the list index is skipped.
            {'type': 'string_too_short', 'loc': ['body', 'cards', 0, 'pin'], 'msg': 'short', 'input': '12'},
            # The anchor doesn't match `pinned`.
            {'type': 'bool_parsing', 'loc': ['body', 'pinned'], 'msg': 'invalid', 'input': 'maybe'},
            # A redacted list stays a list.
            {'type': 'too_short', 'loc': ['body', 'passwords'], 'msg': 'short', 'input': ['hunter2']},
        ],
        # The same field names as keys, for comparison.
        keys={
            'username': 'al',
            'password': 'hunter2',
            'credentials': {'code': '12'},
            'pin': '12',
            'pinned': 'maybe',
            'passwords': ['hunter2'],
        },
        # Without a `loc` list, `input` is an ordinary key, e.g. in LLM tool-use blocks.
        tool_call={'name': 'search', 'input': 'hunter2'},
        missing_msg={'loc': ['body', 'password'], 'input': 'hunter2'},
    )

    attributes = exporter.exported_spans_as_dict(parse_json_attributes=True)[0]['attributes']
    assert attributes['errors'] == snapshot(
        [
            {'type': 'string_too_short', 'loc': ['body', 'username'], 'msg': 'short', 'input': 'al'},
            {
                'type': 'string_too_short',
                'loc': ['body', 'password'],
                'msg': 'short',
                'input': "[Scrubbed due to 'password']",
            },
            {
                'type': 'string_too_short',
                'loc': ['body', 'credentials', 'password'],
                'msg': 'short',
                'input': "[Scrubbed due to 'password']",
            },
            {
                'type': 'string_too_short',
                'loc': ['body', 'credentials', 'code'],
                'msg': 'short',
                'input': "[Scrubbed due to 'credential']",
            },
            {
                'type': 'string_too_short',
                'loc': ['body', 'cards', 0, 'pin'],
                'msg': 'short',
                'input': "[Scrubbed due to 'pin']",
            },
            {'type': 'bool_parsing', 'loc': ['body', 'pinned'], 'msg': 'invalid', 'input': 'maybe'},
            {
                'type': 'too_short',
                'loc': ['body', 'passwords'],
                'msg': 'short',
                'input': ["[Scrubbed due to 'password']"],
            },
        ]
    )
    assert attributes['keys'] == snapshot(
        {
            'username': 'al',
            'password': "[Scrubbed due to 'password']",
            'credentials': "[Scrubbed due to 'credential']",
            'pin': "[Scrubbed due to 'pin']",
            'pinned': 'maybe',
            'passwords': ["[Scrubbed due to 'password']"],
        }
    )
    assert attributes['tool_call'] == {'name': 'search', 'input': 'hunter2'}
    assert attributes['missing_msg'] == {'loc': ['body', 'password'], 'input': 'hunter2'}
    assert [
        note
        for note in attributes['logfire.scrubbed']
        if note['path'][:2] == ['attributes', 'errors'] and note['path'][-1] == 'password'
    ] == [
        {'path': ['attributes', 'errors', 1, 'body', 'password'], 'matched_substring': 'password'},
        {'path': ['attributes', 'errors', 2, 'body', 'credentials', 'password'], 'matched_substring': 'password'},
    ]


def test_validation_error_loc_keeps_field_names(exporter: TestExporter):
    logfire.info(
        'x',
        errors=[
            {
                'type': 'string_too_short',
                'loc': ['body', 'new_password', 'x_api_key'],
                'msg': 'short',
                'input': 'ok',
            }
        ],
        ordinary_list=['new_password'],
        incomplete_error={'loc': ['new_password'], 'input': 'ok'},
        invalid_loc={'type': 'string_too_short', 'loc': ['new_password', None], 'msg': 'short', 'input': 'ok'},
    )

    [attributes] = [span['attributes'] for span in exporter.exported_spans_as_dict(parse_json_attributes=True)]
    assert attributes['errors'][0]['loc'] == ['body', 'new_password', 'x_api_key']
    assert attributes['errors'][0]['input'] == "[Scrubbed due to 'api_key']"
    assert attributes['ordinary_list'] == ["[Scrubbed due to 'password']"]
    assert attributes['incomplete_error'] == {
        'loc': ["[Scrubbed due to 'password']"],
        'input': 'ok',
    }
    assert attributes['invalid_loc']['loc'] == ["[Scrubbed due to 'password']", None]


def test_validation_error_loc_transforms_strings(exporter: TestExporter, config_kwargs: dict[str, Any]):
    seen: list[StringValue] = []

    def transform(value: StringValue) -> str:
        seen.append(value)
        return value.value.replace('alice@example.com', '[email]')

    logfire.configure(**config_kwargs, scrubbing=logfire.ScrubbingOptions(transform_string=transform))
    logfire.info(
        'x',
        errors=[
            {
                'type': 'string_too_short',
                'loc': ['body', 'new_password', 'alice@example.com', 0],
                'msg': 'short',
                'input': 'ok',
            }
        ],
    )

    [attributes] = [span['attributes'] for span in exporter.exported_spans_as_dict(parse_json_attributes=True)]
    assert attributes['errors'][0]['loc'] == ['body', 'new_password', '[email]', 0]
    assert StringValue(('attributes', 'errors', 0, 'loc', 2), 'alice@example.com') in seen


def test_validation_error_exception_data_scrubbed(exporter: TestExporter):
    # With `hide_input_in_errors`, the exception message leaves out the input,
    # so `exception.logfire.data` is the only place it could appear.
    class Login(BaseModel):
        model_config = ConfigDict(hide_input_in_errors=True)
        password: str = Field(min_length=12)

    # A variable, so that the value doesn't appear in the source line in the traceback.
    password = 'hunter2'
    with pytest.raises(ValidationError):
        with logfire.span('login'):
            Login(password=password)

    [span] = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert password not in json.dumps(span)
    data = span['attributes']['exception.logfire.data']
    assert span['events'][0]['attributes']['exception.logfire.data'] == data
    assert data == snapshot(
        [
            {
                'type': 'string_too_short',
                'loc': ['password'],
                'msg': 'String should have at least 12 characters',
                'input': "[Scrubbed due to 'password']",
                'ctx': {'min_length': 12},
            }
        ]
    )


def test_validation_error_exception_text_scrubbed(exporter: TestExporter):
    class Login(BaseModel):
        password: str = Field(min_length=12)
        age: int

    password = 'hunter2'
    with pytest.raises(ValidationError) as caught:
        with logfire.span('login'):
            Login.model_validate({'password': password, 'age': 'bad'})

    [span] = exporter.exported_spans_as_dict(parse_json_attributes=True)
    event = span['events'][0]['attributes']
    assert password not in json.dumps(span)
    assert password in str(caught.value)
    assert "[Scrubbed due to 'password']" in event['exception.message']
    assert "input_value='bad'" in event['exception.message']
    raw_span = next(span for span in exporter.exported_spans if span.events)
    assert raw_span.events[0].attributes is not None
    stacktrace = cast(str, raw_span.events[0].attributes['exception.stacktrace'])
    assert "[Scrubbed due to 'password']" in stacktrace
    assert password not in stacktrace
    assert "[Scrubbed due to 'password']" in cast(str, raw_span.status.description)
    assert event['exception.logfire.data'] == span['attributes']['exception.logfire.data']
    assert event['exception.logfire.data'][0]['loc'] == ['password']
    assert event['exception.logfire.data'][0]['input'] == "[Scrubbed due to 'password']"


def test_dataclass_validation_input_scrubbed_from_exception_text(exporter: TestExporter):
    @dataclass
    class LoginInput:
        password: str

    class Login(BaseModel):
        model_config = ConfigDict(from_attributes=True)
        username: str

    password = 'hunter2'
    with pytest.raises(ValidationError):
        with logfire.span('login'):
            Login.model_validate(LoginInput(password))

    [span] = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert password not in json.dumps(span)
    assert "[Scrubbed due to 'password']" in span['events'][0]['attributes']['exception.message']


def test_custom_validation_message_scrubbed_without_input_change(exporter: TestExporter):
    password = 'hunter2'
    error = ValidationError.from_exception_data(
        'Login',
        [
            {
                'type': PydanticCustomError('invalid_login', f'Invalid password: {password}'),
                'loc': ('username',),
                'input': 'alice',
            }
        ],
    )
    with pytest.raises(ValidationError):
        with logfire.span('login'):
            raise error

    [span] = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert password not in json.dumps(span)
    assert "[Scrubbed due to 'password']" in span['events'][0]['attributes']['exception.message']


def test_disabled_scrubbing_preserves_validation_error_text(exporter: TestExporter, config_kwargs: dict[str, Any]):
    logfire.configure(**config_kwargs, scrubbing=False)

    class Login(BaseModel):
        password: str = Field(min_length=12)

    password = 'hunter2'
    with pytest.raises(ValidationError):
        with logfire.span('login'):
            Login(password=password)

    [span] = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert password in span['events'][0]['attributes']['exception.message']


def test_exception_recording_without_pydantic(exporter: TestExporter, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr('logfire._internal.tracer.ValidationError', None)
    with pytest.raises(ValueError):
        with logfire.span('work'):
            raise ValueError('failed')

    [span] = exporter.exported_spans_as_dict()
    assert span['events'][0]['attributes']['exception.message'] == 'failed'


def test_exception_recording_with_pydantic_v1_like_error(exporter: TestExporter, monkeypatch: pytest.MonkeyPatch):
    class V1LikeValidationError(Exception):
        pass

    monkeypatch.setattr('logfire._internal.tracer.ValidationError', V1LikeValidationError)
    with pytest.raises(ValueError):
        with logfire.span('work'):
            raise ValueError('failed')

    [span] = exporter.exported_spans_as_dict()
    assert span['events'][0]['attributes']['exception.message'] == 'failed'


def test_exception_rebuilding_import_failure_preserves_recording(
    exporter: TestExporter, monkeypatch: pytest.MonkeyPatch
):
    import builtins

    monkeypatch.setattr(utils, 'log_internal_error', lambda: None)
    original_import = builtins.__import__

    def fail_validation_error_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == 'validation_errors':
            raise ImportError('pydantic_core unavailable')
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', fail_validation_error_import)
    with pytest.raises(ValueError):
        with logfire.span('work'):
            raise ValueError('failed')

    [span] = exporter.exported_spans_as_dict()
    assert span['events'][0]['attributes']['exception.message'] == 'failed'


def test_exception_rebuilding_failure_preserves_recording(exporter: TestExporter, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(utils, 'log_internal_error', lambda: None)

    def fail(*args: Any) -> BaseException:
        raise ValueError('rebuilding failed')

    monkeypatch.setattr('logfire._internal.validation_errors.replace_validation_errors', fail)

    class Login(BaseModel):
        password: str = Field(min_length=12)

    with pytest.raises(ValidationError):
        with logfire.span('logfire'):
            Login(password='hunter2')
    with pytest.raises(ValidationError):
        with get_tracer('test').start_as_current_span('otel'):
            Login(password='hunter2')

    spans = [span for span in exporter.exported_spans if span.name in ('logfire', 'otel') and span.events]
    assert len(spans) == 2
    for span in spans:
        assert span.events and span.events[0].attributes
        assert 'hunter2' in cast(str, span.events[0].attributes['exception.message'])
        assert span.status.status_code is StatusCode.ERROR


def test_chained_validation_error_text_scrubbed(exporter: TestExporter):
    class Login(BaseModel):
        password: str = Field(min_length=12)

    password = 'hunter2'
    with pytest.raises(RuntimeError) as caught:
        with logfire.span('login'):
            try:
                Login(password=password)
            except ValidationError as error:
                raise RuntimeError('login failed') from error

    raw_span = next(span for span in exporter.exported_spans if span.events)
    assert raw_span.events[0].attributes is not None
    stacktrace = cast(str, raw_span.events[0].attributes['exception.stacktrace'])
    assert password not in stacktrace
    assert "[Scrubbed due to 'password']" in stacktrace
    assert caught.value.__cause__ is not None
    assert password in str(caught.value.__cause__)


def test_otel_context_manager_status_scrubbed(exporter: TestExporter):
    class Login(BaseModel):
        password: str = Field(min_length=12)

    password = 'hunter2'
    with pytest.raises(ValidationError):
        with get_tracer('test').start_as_current_span('login'):
            Login(password=password)

    raw_span = next(span for span in reversed(exporter.exported_spans) if span.name == 'login')
    assert password not in cast(str, raw_span.status.description)
    assert "[Scrubbed due to 'password']" in cast(str, raw_span.status.description)


def test_status_scrubbed_when_exception_event_disabled(exporter: TestExporter, config_kwargs: dict[str, Any]):
    def exception_callback(helper: ExceptionCallbackHelper) -> None:
        helper.no_record_exception()

    config_kwargs['advanced'].exception_callback = exception_callback
    logfire.configure(**config_kwargs)

    class Login(BaseModel):
        password: str = Field(min_length=12)

    password = 'hunter2'
    with pytest.raises(ValidationError):
        with logfire.span('login'):
            Login(password=password)

    raw_span = next(span for span in reversed(exporter.exported_spans) if span.name == 'login')
    assert raw_span.events == ()
    assert password not in cast(str, raw_span.status.description)
    assert "[Scrubbed due to 'password']" in cast(str, raw_span.status.description)


def test_validation_error_input_in_logged_data(exporter: TestExporter):
    class Login(BaseModel):
        password: str = Field(min_length=12)

    with pytest.raises(ValidationError) as caught:
        Login(password='hunter2')

    errors = caught.value.errors()
    logfire.info('bad', errors=errors, response=json.dumps({'detail': errors}))

    [attributes] = [span['attributes'] for span in exporter.exported_spans_as_dict(parse_json_attributes=True)]
    assert attributes['errors'][0]['input'] == "[Scrubbed due to 'password']"
    assert attributes['response']['detail'][0]['input'] == "[Scrubbed due to 'password']"


def test_validation_error_input_callback_checks_later_loc_parts(exporter: TestExporter, config_kwargs: dict[str, Any]):
    matches: list[tuple[Any, ...]] = []

    def callback(match: logfire.ScrubMatch):
        matches.append((match.path, match.pattern_match.string, match.pattern_match.group(0)))
        # Session IDs aren't sensitive here, but passwords are.
        if match.pattern_match.group(0) == 'session':
            return match.value

    logfire.configure(**config_kwargs, scrubbing=logfire.ScrubbingOptions(callback=callback))
    logfire.info(
        'hi',
        errors=[
            {'type': 'string_too_short', 'loc': ['body', 'session', 'password'], 'msg': 'short', 'input': 'hunter2'}
        ],
    )

    attributes = exporter.exported_spans_as_dict(parse_json_attributes=True)[0]['attributes']
    assert attributes['errors'] == snapshot(
        [
            {
                'type': 'string_too_short',
                'loc': ['body', 'session', 'password'],
                'msg': 'short',
                'input': "[Scrubbed due to 'password']",
            }
        ]
    )
    assert matches == snapshot([(('attributes', 'errors', 0, 'body', 'session', 'password'), 'password', 'password')])


def test_validation_error_input_callback_checks_outer_loc_parts(exporter: TestExporter, config_kwargs: dict[str, Any]):
    matches: list[tuple[Any, ...]] = []

    def callback(match: logfire.ScrubMatch):
        if 'loc' not in match.path:
            matches.append((match.path, match.pattern_match.group(0)))
        if match.pattern_match.group(0) == 'password':
            return match.value

    logfire.configure(**config_kwargs, scrubbing=logfire.ScrubbingOptions(callback=callback))
    logfire.info(
        'bad', errors=[{'type': 'too_short', 'loc': ['credentials', 'password'], 'msg': 'short', 'input': 'x'}]
    )

    [attributes] = [span['attributes'] for span in exporter.exported_spans_as_dict(parse_json_attributes=True)]
    assert attributes['errors'][0]['input'] == "[Scrubbed due to 'credential']"
    assert matches == [
        (('attributes', 'errors', 0, 'credentials', 'password'), 'password'),
        (('attributes', 'errors', 0, 'credentials', 'password'), 'credential'),
    ]
    assert attributes['logfire.scrubbed'][-1]['path'] == ['attributes', 'errors', 0, 'credentials', 'password']


@pytest.mark.parametrize(
    'error_type',
    ['missing', 'missing_argument', 'missing_keyword_only_argument', 'missing_positional_only_argument'],
)
def test_missing_validation_error_input_skips_absent_field(exporter: TestExporter, error_type: str):
    logfire.info(
        'bad',
        errors=[
            {
                'type': error_type,
                'loc': ['body', 'password'],
                'msg': 'Field required',
                'input': {'username': 'alice', 'api_key': 'secret'},
            },
            {
                'type': error_type,
                'loc': ['body', 'credit_card', 'expiry'],
                'msg': 'Field required',
                'input': {'number': '1234'},
            },
        ],
    )

    [attributes] = [span['attributes'] for span in exporter.exported_spans_as_dict(parse_json_attributes=True)]
    assert attributes['errors'][0]['input'] == {'username': 'alice', 'api_key': "[Scrubbed due to 'api_key']"}
    assert attributes['errors'][1]['input'] == "[Scrubbed due to 'credit_card']"


@pytest.mark.parametrize('token', ['pylf_v1_us_0123456789abcdef', 'legacy-write-token-0123456789abcdef'])
def test_logfire_credentials_not_in_tracer_repr_or_telemetry(
    exporter: TestExporter, config_kwargs: dict[str, Any], token: str
):
    api_key = 'pylf_v2_us_fedcba9876543210'
    logfire.configure(**config_kwargs, token=token, api_key=api_key)
    tracer = get_tracer('test')

    assert token not in repr(tracer)
    assert api_key not in repr(tracer)

    with pytest.raises(ValueError):
        with logfire.span('hi', tracer=tracer):
            raise ValueError(f'Bad tracer: {tracer}')

    exported = json.dumps(exporter.exported_spans_as_dict(parse_json_attributes=True))
    assert token not in exported
    assert api_key not in exported
