"""Tests for managed variables."""
# pyright: reportPrivateUsage=false

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import subprocess
import sys
import threading
import time
import unittest.mock
import warnings
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

import pytest
import requests_mock as requests_mock_module
from inline_snapshot import snapshot
from opentelemetry.sdk.trace.sampling import Decision, Sampler, SamplingResult
from pydantic import BaseModel, Field, RootModel, ValidationError, field_validator
from requests import Session

import logfire
from logfire._internal.config import LocalVariablesOptions, LogfireConfig, VariablesOptions
from logfire.experimental.feature_flags import feature_context, flag as create_flag
from logfire.testing import TestExporter
from logfire.variables.abstract import NoOpVariableProvider, ResolvedVariable, VariableProvider
from logfire.variables.config import (
    KeyIsNotPresent,
    KeyIsPresent,
    LabeledValue,
    LabelRef,
    Rollout,
    RolloutOverride,
    ValueDoesNotEqual,
    ValueDoesNotMatchRegex,
    ValueEquals,
    ValueIsIn,
    ValueIsNotIn,
    ValueMatchesRegex,
    VariableConfig,
    VariablesConfig,
)
from logfire.variables.local import LocalVariableProvider
from logfire.variables.remote import _CONSECUTIVE_FAILURES_BEFORE_ERROR, LogfireRemoteVariableProvider
from logfire.variables.variable import (
    Variable,
    _declaration_schema_without_defaults,
    is_resolve_function,
    targeting_context,
)

# =============================================================================
# Test Condition Classes
# =============================================================================


@pytest.mark.parametrize(
    'keyword', ['$defs', 'definitions', 'properties', 'patternProperties', 'dependentSchemas', 'dependencies']
)
def test_declaration_schema_preserves_named_defaults(keyword: str):
    schema = {keyword: {'default': {'default': 'opaque-928413', 'type': 'string'}}}
    assert _declaration_schema_without_defaults(schema) == {keyword: {'default': {'type': 'string'}}}
    assert schema[keyword]['default']['default'] == 'opaque-928413'


@pytest.mark.parametrize(
    'keyword',
    [
        'allOf',
        'anyOf',
        'oneOf',
        'prefixItems',
        'items',
        'additionalItems',
        'contains',
        'additionalProperties',
        'unevaluatedProperties',
        'unevaluatedItems',
        'propertyNames',
        'not',
        'if',
        'then',
        'else',
        'contentSchema',
    ],
)
def test_declaration_schema_removes_nested_defaults(keyword: str):
    child = {'default': 'opaque-928413', 'type': 'string'}
    if keyword in ('allOf', 'anyOf', 'oneOf', 'prefixItems', 'items'):
        schema = {keyword: [True, child]}
        expected = {keyword: [True, {'type': 'string'}]}
    else:
        schema = {keyword: child}
        expected = {keyword: {'type': 'string'}}
    assert _declaration_schema_without_defaults(schema) == expected
    assert child['default'] == 'opaque-928413'


@pytest.mark.parametrize('keyword', ['const', 'enum', 'examples', 'discriminator', 'dependentRequired'])
def test_declaration_schema_preserves_non_schema_metadata(keyword: str):
    schema = {keyword: {'default': 'literal-value'}}
    assert _declaration_schema_without_defaults(schema) == schema


@pytest.mark.skipif(not hasattr(os, 'fork'), reason='requires POSIX fork')
@pytest.mark.parametrize('stopped', [False, True])
def test_real_fork_resets_provider_locks_without_resurrecting_shutdown(stopped: bool) -> None:
    """An isolated child must survive locks held by threads that vanished at fork."""
    result = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).with_name('feature_flags_fork_probe.py')),
            *(['--stopped'] if stopped else []),
        ],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    'name,key,weights,expected',
    [
        ('checkout', '', {'a': 0.5, 'b': 0.5}, 'b'),
        ('checkout', 'user-123', {'zero': 0.0, 'a': 0.1, 'b': 0.2}, None),
        ('other_checkout', 'user-123', {'a': 0.1, 'b': 0.2, 'c': 0.3}, 'b'),
        ('checkout', '用户', {'a': 0.5, 'b': 0.5000000005}, 'a'),
        ('checkout', "quote'key", {'a': 0.5, 'b': 0.5}, 'a'),
        ('checkout', 'back\\\\slash', {'zero': 0.0, 'a': 0.1, 'b': 0.2}, None),
        ('_checkout1', 'a:b', {'a': 0.1, 'b': 0.2, 'c': 0.3}, None),
        ('checkout', '🙂', {'a': 0.5, 'b': 0.5000000005}, 'b'),
        ('checkout', '0', {'a': 0.5, 'b': 0.5}, 'a'),
        ('checkout', 'team', {'zero': 0.0, 'a': 0.1, 'b': 0.2}, None),
        ('checkout', 'default', {'a': 0.1, 'b': 0.2, 'c': 0.3}, None),
        ('checkout', 'last', {'a': 0.5, 'b': 0.5000000005}, 'a'),
    ],
)
def test_assignment_compatibility_vectors(name: str, key: str, weights: dict[str, float], expected: str | None) -> None:
    """Pin existing assignments across Python versions, not an idealized rational selector.

    Expected values were independently calculated from Random(repr(name)+':'+repr(key))
    and cumulative binary-float intervals, without calling SDK assignment methods.
    Treat changes as assignment migrations, not snapshots to automatically regenerate.
    """
    config = VariableConfig(
        name=name,
        labels={label: LabeledValue(version=1, serialized_value='true') for label in weights},
        rollout=Rollout(labels=weights),
        overrides=[],
    )
    assert config.resolve_label(key) == expected


@pytest.mark.parametrize('force_second', [False, True])
def test_concurrent_refresh_preserves_forced_read_after_write(
    force_second: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A forced refresh waits then fetches again; an ordinary recent poll may coalesce."""
    first_started, release_first, second_contended = threading.Event(), threading.Event(), threading.Event()
    validators: list[str | None] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            validators.append(self.headers.get('If-None-Match'))
            number = len(validators)
            if number == 1:
                first_started.set()
                assert release_first.wait(5)
            payload = json.dumps(
                {
                    'variables': {
                        'flag': {
                            'name': 'flag',
                            'labels': {'live': {'version': number, 'serialized_value': str(number)}},
                            'rollout': {'labels': {'live': 1}},
                            'overrides': [],
                        }
                    }
                }
            ).encode()
            self.send_response(200)
            self.send_header('Content-Length', str(len(payload)))
            self.send_header('ETag', str(number))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    provider = LogfireRemoteVariableProvider(
        base_url=f'http://127.0.0.1:{server.server_port}',
        token='test',
        options=VariablesOptions(block_before_first_resolve=False, polling_interval=60),
    )

    refresh_lock = provider._refresh_lock

    class ContentionProbe:
        def __enter__(self) -> None:
            if not refresh_lock.acquire(blocking=False):
                second_contended.set()
                refresh_lock.acquire()

        def __exit__(self, *exc: Any) -> None:
            refresh_lock.release()

    first = threading.Thread(target=provider.refresh, kwargs={'force': True})
    second = threading.Thread(target=provider.refresh, kwargs={'force': force_second})
    try:
        first.start()
        assert first_started.wait(3)
        # The first request already holds the real mutex. Observe actual contention,
        # rather than merely observing that the second thread was scheduled.
        monkeypatch.setattr(provider, '_refresh_lock', ContentionProbe())
        second.start()
        assert second_contended.wait(3)
        release_first.set()
        first.join(5)
        second.join(5)
        assert not first.is_alive() and not second.is_alive()
        assert validators == ([None, '1'] if force_second else [None])
        result = provider.get_serialized_value('flag')
        assert (result.value, result.version) == (('2', 2) if force_second else ('1', 1))
    finally:
        release_first.set()
        first.join(5)
        if second.ident is not None:
            second.join(5)
        provider.shutdown()
        server.shutdown()
        server.server_close()
        server_thread.join(3)


@pytest.mark.parametrize('response_kind', ['success', 'http_error', 'invalid_config'])
@pytest.mark.parametrize('by_label', [False, True])
@pytest.mark.parametrize('background_fetch', [False, True])
@pytest.mark.parametrize('force_recovery', [False, True])
def test_concurrent_initial_reads_share_failed_and_successful_attempts(
    response_kind: str,
    by_label: bool,
    background_fetch: bool,
    force_recovery: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    readers = 4
    barrier = threading.Barrier(readers + background_fetch)
    mutex = threading.Lock()

    class ConcurrentLock:
        def __enter__(self) -> None:
            barrier.wait(timeout=5)
            mutex.acquire()

        def __exit__(self, *_args: object) -> None:
            mutex.release()

    config: dict[str, Any] = {
        'variables': {
            'test_var': {
                'name': 'test_var',
                'labels': {'enabled': {'version': 1, 'serialized_value': 'true'}},
                'rollout': {'labels': {'enabled': 1.0}},
                'overrides': [],
            }
        }
    }
    with requests_mock_module.Mocker() as request_mocker:
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            json={} if response_kind == 'invalid_config' else config,
            status_code=503 if response_kind == 'http_error' else 200,
        )
        provider = LogfireRemoteVariableProvider(
            base_url=REMOTE_BASE_URL,
            token=REMOTE_TOKEN,
            options=VariablesOptions(block_before_first_resolve=True),
        )
        monkeypatch.setattr(provider, '_refresh_lock', ConcurrentLock())

        def resolve() -> str | None:
            if by_label:
                return provider.get_serialized_value_for_label('test_var', 'enabled').value
            return provider.get_serialized_value('test_var').value

        try:
            with warnings.catch_warnings():
                warnings.simplefilter('ignore', RuntimeWarning)
                with ThreadPoolExecutor(max_workers=readers + background_fetch) as pool:
                    pending = [pool.submit(resolve) for _ in range(readers)]
                    if background_fetch:
                        pending.append(pool.submit(provider.refresh))
                    values = [future.result(timeout=10) for future in pending[:readers]]
                    for future in pending[readers:]:
                        future.result(timeout=10)
            assert request_mocker.call_count == 1
            assert values == ['true' if response_kind == 'success' else None] * readers
            assert provider._has_attempted_fetch

            # Initial failures do not turn into a freshness timestamp or prevent recovery.
            monkeypatch.setattr(provider, '_refresh_lock', mutex)
            request_mocker.get('http://localhost:8000/v1/variables/', json=config)
            provider.refresh(force=force_recovery)
            # An ordinary poll retries failures immediately, but respects a successful fetch's TTL.
            assert request_mocker.call_count == (1 if response_kind == 'success' and not force_recovery else 2)
            assert resolve() == 'true'
        finally:
            provider.shutdown()


def test_refresh_cannot_publish_snapshot_after_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop during validation: neither config nor ETag may be published afterward."""
    validated, release = threading.Event(), threading.Event()
    provider = LogfireRemoteVariableProvider(
        base_url='http://localhost:8000', token='test', options=VariablesOptions(block_before_first_resolve=False)
    )
    with requests_mock_module.Mocker() as mocker:
        mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}}, headers={'ETag': 'old'})
        provider.refresh(force=True)
        original = provider.get_all_variables_config()
        validate = VariablesConfig.model_validate

        def blocked_validate(value: Any) -> VariablesConfig:
            config = validate(value)
            validated.set()
            assert release.wait(5)
            return config

        monkeypatch.setattr(VariablesConfig, 'model_validate', blocked_validate)
        mocker.get(
            'http://localhost:8000/v1/variables/',
            json={'variables': {'new_flag': {'name': 'new_flag', 'rollout': {}, 'overrides': []}}},
            headers={'ETag': 'new'},
        )
        thread = threading.Thread(target=provider.refresh, kwargs={'force': True})
        thread.start()
        try:
            assert validated.wait(5)
            provider.shutdown()
        finally:
            release.set()
            thread.join(5)
        assert not thread.is_alive()
        assert provider.get_evaluation_state() == 'not_ready'
        assert provider.get_all_variables_config() is original
        assert provider._etag == 'old'


@pytest.mark.parametrize('invalid_response', [False, True])
def test_cached_resolution_during_blocked_refresh(invalid_response: bool) -> None:
    """Callers keep the old snapshot while HTTP is blocked; invalid bodies never replace it."""
    entered, release = threading.Event(), threading.Event()
    provider = LogfireRemoteVariableProvider(
        base_url='http://localhost:8000', token='test', options=VariablesOptions(block_before_first_resolve=False)
    )

    def body(value: bool) -> dict[str, Any]:
        return {
            'variables': {
                'flag': {
                    'name': 'flag',
                    'labels': {
                        'live': {'version': 1 if value else 2, 'serialized_value': 'true' if value else 'false'}
                    },
                    'rollout': {'labels': {'live': 1}},
                    'overrides': [],
                }
            }
        }

    def response(request: Any, context: Any) -> dict[str, Any]:
        entered.set()
        assert release.wait(5)
        return {'variables': []} if invalid_response else body(False)

    with requests_mock_module.Mocker() as mocker:
        mocker.get('http://localhost:8000/v1/variables/', json=body(True), headers={'ETag': 'old'})
        provider.refresh(force=True)
        mocker.get('http://localhost:8000/v1/variables/', json=response, headers={'ETag': 'new'})
        with unittest.mock.patch.object(provider, '_log_error'):
            worker = threading.Thread(target=provider.refresh, kwargs={'force': True})
            worker.start()
            try:
                assert entered.wait(5)
                for _ in range(20):
                    result = provider.get_serialized_value('flag')
                    assert (result.value, result.version) == ('true', 1)
                    assert provider.get_evaluation_state() == 'ready'
                assert provider._etag == 'old'
            finally:
                release.set()
                worker.join(5)
        assert not worker.is_alive()
        result = provider.get_serialized_value('flag')
        assert (result.value, result.version) == (('true', 1) if invalid_response else ('false', 2))
        assert provider.get_evaluation_state() == ('stale' if invalid_response else 'ready')
        assert provider._etag == ('old' if invalid_response else 'new')
        provider.shutdown()


class TestValueEquals:
    def test_matches_when_equal(self):
        condition = ValueEquals(attribute='plan', value='enterprise')
        assert condition.matches({'plan': 'enterprise'}) is True

    def test_no_match_when_different(self):
        condition = ValueEquals(attribute='plan', value='enterprise')
        assert condition.matches({'plan': 'free'}) is False

    def test_no_match_when_missing(self):
        condition = ValueEquals(attribute='plan', value='enterprise')
        assert condition.matches({}) is False

    def test_kind_discriminator(self):
        condition = ValueEquals(attribute='plan', value='enterprise')
        assert condition.kind == 'value-equals'


class TestValueDoesNotEqual:
    def test_matches_when_different(self):
        condition = ValueDoesNotEqual(attribute='plan', value='enterprise')
        assert condition.matches({'plan': 'free'}) is True

    def test_no_match_when_equal(self):
        condition = ValueDoesNotEqual(attribute='plan', value='enterprise')
        assert condition.matches({'plan': 'enterprise'}) is False

    def test_matches_when_missing(self):
        # When missing, uses object() sentinel which won't equal any value
        condition = ValueDoesNotEqual(attribute='plan', value='enterprise')
        assert condition.matches({}) is True

    def test_kind_discriminator(self):
        condition = ValueDoesNotEqual(attribute='plan', value='enterprise')
        assert condition.kind == 'value-does-not-equal'


class TestValueIsIn:
    def test_matches_when_in_list(self):
        condition = ValueIsIn(attribute='country', values=['US', 'UK', 'CA'])
        assert condition.matches({'country': 'US'}) is True

    def test_no_match_when_not_in_list(self):
        condition = ValueIsIn(attribute='country', values=['US', 'UK', 'CA'])
        assert condition.matches({'country': 'DE'}) is False

    def test_no_match_when_missing(self):
        condition = ValueIsIn(attribute='country', values=['US', 'UK', 'CA'])
        assert condition.matches({}) is False

    def test_kind_discriminator(self):
        condition = ValueIsIn(attribute='country', values=['US', 'UK'])
        assert condition.kind == 'value-is-in'


class TestValueIsNotIn:
    def test_matches_when_not_in_list(self):
        condition = ValueIsNotIn(attribute='country', values=['blocked', 'restricted'])
        assert condition.matches({'country': 'US'}) is True

    def test_no_match_when_in_list(self):
        condition = ValueIsNotIn(attribute='country', values=['blocked', 'restricted'])
        assert condition.matches({'country': 'blocked'}) is False

    def test_matches_when_missing(self):
        # When missing, uses object() sentinel which won't be in the list
        condition = ValueIsNotIn(attribute='country', values=['blocked', 'restricted'])
        assert condition.matches({}) is True

    def test_kind_discriminator(self):
        condition = ValueIsNotIn(attribute='country', values=['blocked'])
        assert condition.kind == 'value-is-not-in'


class TestValueMatchesRegex:
    def test_matches_regex(self):
        condition = ValueMatchesRegex(attribute='email', pattern=r'@example\.com$')
        assert condition.matches({'email': 'user@example.com'}) is True

    def test_no_match_regex(self):
        condition = ValueMatchesRegex(attribute='email', pattern=r'@example\.com$')
        assert condition.matches({'email': 'user@other.com'}) is False

    def test_no_match_when_missing(self):
        condition = ValueMatchesRegex(attribute='email', pattern=r'@example\.com$')
        assert condition.matches({}) is False

    def test_no_match_when_not_string(self):
        condition = ValueMatchesRegex(attribute='email', pattern=r'@example\.com$')
        assert condition.matches({'email': 123}) is False

    def test_kind_discriminator(self):
        condition = ValueMatchesRegex(attribute='email', pattern=r'.*')
        assert condition.kind == 'value-matches-regex'


class TestValueDoesNotMatchRegex:
    def test_matches_when_no_match(self):
        """Condition matches (returns True) when the value does NOT match the regex pattern."""
        condition = ValueDoesNotMatchRegex(attribute='email', pattern=r'@blocked\.com$')
        # user@other.com does NOT match @blocked.com$, so condition returns True
        assert condition.matches({'email': 'user@other.com'}) is True

    def test_no_match_when_pattern_matches(self):
        """Condition does not match (returns False) when the value DOES match the regex pattern."""
        condition = ValueDoesNotMatchRegex(attribute='email', pattern=r'@blocked\.com$')
        # user@blocked.com DOES match @blocked.com$, so condition returns False
        assert condition.matches({'email': 'user@blocked.com'}) is False

    def test_match_when_missing(self):
        """Missing attributes cannot match the pattern, so they satisfy 'does not match'."""
        condition = ValueDoesNotMatchRegex(attribute='email', pattern=r'.*')
        assert condition.matches({}) is True

    def test_match_when_not_string(self):
        """Non-string values cannot match the pattern, so they satisfy 'does not match'."""
        condition = ValueDoesNotMatchRegex(attribute='email', pattern=r'.*')
        assert condition.matches({'email': 123}) is True

    def test_kind_discriminator(self):
        condition = ValueDoesNotMatchRegex(attribute='email', pattern=r'.*')
        assert condition.kind == 'value-does-not-match-regex'


class TestKeyIsPresent:
    def test_matches_when_present(self):
        condition = KeyIsPresent(attribute='custom_prompt')
        assert condition.matches({'custom_prompt': 'value'}) is True

    def test_matches_when_present_with_none(self):
        condition = KeyIsPresent(attribute='custom_prompt')
        assert condition.matches({'custom_prompt': None}) is True

    def test_no_match_when_missing(self):
        condition = KeyIsPresent(attribute='custom_prompt')
        assert condition.matches({}) is False

    def test_kind_discriminator(self):
        condition = KeyIsPresent(attribute='key')
        assert condition.kind == 'key-is-present'


class TestKeyIsNotPresent:
    def test_matches_when_missing(self):
        condition = KeyIsNotPresent(attribute='deprecated_flag')
        assert condition.matches({}) is True

    def test_no_match_when_present(self):
        condition = KeyIsNotPresent(attribute='deprecated_flag')
        assert condition.matches({'deprecated_flag': True}) is False

    def test_kind_discriminator(self):
        condition = KeyIsNotPresent(attribute='key')
        assert condition.kind == 'key-is-not-present'


# =============================================================================
# Test Rollout
# =============================================================================


class TestRollout:
    def test_select_label_deterministic_with_seed(self):
        rollout = Rollout(labels={'v1': 0.5, 'v2': 0.5})
        # With a seed, the result should be deterministic
        result1 = rollout.select_label('user123')
        result2 = rollout.select_label('user123')
        assert result1 == result2

    def test_select_label_different_seeds_can_differ(self):
        rollout = Rollout(labels={'v1': 0.5, 'v2': 0.5})
        # Different seeds may produce different results
        results = {rollout.select_label(f'user{i}') for i in range(100)}
        # With 50/50 split, we should see both labels
        assert results == {'v1', 'v2'}

    def test_select_label_ignores_label_order(self):
        rollout = Rollout(labels={'prod': 0.5, 'canary': 0.5})
        reordered = Rollout(labels={'canary': 0.5, 'prod': 0.5})
        seeds = [f'user{i}' for i in range(100)]
        assert [rollout.select_label(seed) for seed in seeds] == [reordered.select_label(seed) for seed in seeds]

    def test_select_label_can_return_none(self):
        rollout = Rollout(labels={'v1': 0.3})  # 70% chance of None
        results = {rollout.select_label(f'user{i}') for i in range(100)}
        # Should include None in results
        assert None in results
        assert 'v1' in results

    def test_select_label_full_probability(self):
        rollout = Rollout(labels={'v1': 1.0})
        for i in range(10):
            assert rollout.select_label(f'user{i}') == 'v1'

    def test_select_label_without_seed(self):
        rollout = Rollout(labels={'v1': 0.5, 'v2': 0.5})
        # Without seed, still works but isn't deterministic
        result = rollout.select_label(None)
        assert result in {'v1', 'v2'}

    def test_validation_sum_exceeds_one(self):
        # Note: Validation only runs when using TypeAdapter (not direct instantiation)
        with pytest.raises(ValidationError, match='Label proportions must not sum to more than 1'):
            VariableConfig.model_validate({'rollout': {'labels': {'v1': 0.6, 'v2': 0.6}}})


# =============================================================================
# Test RolloutOverride
# =============================================================================


class TestRolloutOverride:
    def test_single_condition_override_applies_when_matched(self):
        """Test that override applies when single condition matches."""
        config = VariableConfig(
            name='test_var',
            labels={
                'default': LabeledValue(version=1, serialized_value='"default_value"'),
                'premium': LabeledValue(version=1, serialized_value='"premium_value"'),
            },
            rollout=Rollout(labels={'default': 1.0}),
            overrides=[
                RolloutOverride(
                    conditions=[ValueEquals(attribute='plan', value='enterprise')],
                    rollout=Rollout(labels={'premium': 1.0}),
                ),
            ],
        )

        # Without matching attribute, default rollout applies
        label = config.resolve_label(targeting_key='user1')
        assert label == 'default'

        # With matching attribute, override applies
        label = config.resolve_label(targeting_key='user1', attributes={'plan': 'enterprise'})
        assert label == 'premium'

        # With non-matching attribute, default rollout applies
        label = config.resolve_label(targeting_key='user1', attributes={'plan': 'free'})
        assert label == 'default'

    def test_multiple_conditions_require_all_to_match(self):
        """Test that all conditions must match for an override to apply (AND logic)."""
        config = VariableConfig(
            name='test_var',
            labels={
                'default': LabeledValue(version=1, serialized_value='"default_value"'),
                'premium': LabeledValue(version=1, serialized_value='"premium_value"'),
            },
            rollout=Rollout(labels={'default': 1.0}),
            overrides=[
                RolloutOverride(
                    conditions=[
                        ValueEquals(attribute='plan', value='enterprise'),
                        ValueIsIn(attribute='country', values=['US', 'UK']),
                    ],
                    rollout=Rollout(labels={'premium': 1.0}),
                ),
            ],
        )

        # Both conditions match -> override applies
        label = config.resolve_label(
            targeting_key='user1',
            attributes={'plan': 'enterprise', 'country': 'US'},
        )
        assert label == 'premium'

        # Only first condition matches -> override does not apply
        label = config.resolve_label(
            targeting_key='user1',
            attributes={'plan': 'enterprise', 'country': 'DE'},
        )
        assert label == 'default'

        # Only second condition matches -> override does not apply
        label = config.resolve_label(
            targeting_key='user1',
            attributes={'plan': 'free', 'country': 'UK'},
        )
        assert label == 'default'

        # Neither condition matches -> override does not apply
        label = config.resolve_label(
            targeting_key='user1',
            attributes={'plan': 'free', 'country': 'DE'},
        )
        assert label == 'default'

        # No attributes -> override does not apply
        label = config.resolve_label(targeting_key='user1')
        assert label == 'default'


# =============================================================================
# Test VariableConfig
# =============================================================================


class TestVariableConfig:
    @pytest.fixture
    def simple_config(self) -> VariableConfig:
        return VariableConfig(
            name='test_var',
            labels={
                'default': LabeledValue(version=1, serialized_value='"default value"'),
                'experimental': LabeledValue(version=1, serialized_value='"experimental value"'),
            },
            rollout=Rollout(labels={'default': 0.8, 'experimental': 0.2}),
            overrides=[],
        )

    @pytest.fixture
    def config_with_overrides(self) -> VariableConfig:
        return VariableConfig(
            name='test_var',
            labels={
                'default': LabeledValue(version=1, serialized_value='"default value"'),
                'premium': LabeledValue(version=1, serialized_value='"premium value"'),
            },
            rollout=Rollout(labels={'default': 1.0}),
            overrides=[
                RolloutOverride(
                    conditions=[ValueEquals(attribute='plan', value='enterprise')],
                    rollout=Rollout(labels={'premium': 1.0}),
                ),
            ],
        )

    def test_resolve_label_basic(self, simple_config: VariableConfig):
        # Deterministic selection with targeting_key
        label = simple_config.resolve_label(targeting_key='user123')
        assert label in {'default', 'experimental'}

    def test_resolve_label_with_override(self, config_with_overrides: VariableConfig):
        # Without matching attributes, uses default rollout
        label = config_with_overrides.resolve_label(targeting_key='user1')
        assert label == 'default'

        # With matching attributes, uses override rollout
        label = config_with_overrides.resolve_label(
            targeting_key='user1',
            attributes={'plan': 'enterprise'},
        )
        assert label == 'premium'

    def test_resolve_label_can_return_none(self):
        config = VariableConfig(
            name='test_var',
            labels={'v1': LabeledValue(version=1, serialized_value='"value"')},
            rollout=Rollout(labels={'v1': 0.5}),  # 50% chance of None
            overrides=[],
        )
        # Try many times to get None
        results = [config.resolve_label(targeting_key=f'user{i}') for i in range(100)]
        assert None in results

    def test_requires_targeting_key_only_for_multiple_outcomes(self):
        config = VariableConfig(
            name='test_var',
            labels={
                'enabled': LabeledValue(version=1, serialized_value='true'),
                'disabled': LabeledValue(version=1, serialized_value='false'),
            },
            rollout=Rollout(labels={'enabled': 1.0}),
            overrides=[
                RolloutOverride(
                    conditions=[ValueEquals(attribute='plan', value='free')],
                    rollout=Rollout(labels={'enabled': 0.5, 'disabled': 0.5}),
                )
            ],
        )

        assert config.requires_targeting_key() is False
        assert config.requires_targeting_key({'plan': 'team'}) is False
        assert config.requires_targeting_key({'plan': 'free'}) is True

        config.rollout = Rollout(labels={'enabled': 0.9999999995})
        assert config.requires_targeting_key() is True

    def test_validation_invalid_label_key(self):
        with pytest.raises(ValidationError, match="Label 'correct_key' present in `rollout.labels` is not present"):
            VariableConfig.model_validate(
                {
                    'name': 'test',
                    'labels': {
                        'wrong_key': {'version': 1, 'serialized_value': '"value"'},
                    },
                    'rollout': {'labels': {'correct_key': 1.0}},
                    'overrides': [],
                }
            )

    def test_validation_rollout_references_missing_label(self):
        with pytest.raises(ValidationError, match="Label 'missing' present in `rollout.labels` is not present"):
            VariableConfig.model_validate(
                {
                    'name': 'test',
                    'labels': {
                        'v1': {'version': 1, 'serialized_value': '"value"'},
                    },
                    'rollout': {'labels': {'missing': 1.0}},
                    'overrides': [],
                }
            )

    def test_validation_override_references_missing_label(self):
        with pytest.raises(ValidationError, match="Label 'missing' present in `overrides"):
            VariableConfig.model_validate(
                {
                    'name': 'test',
                    'labels': {
                        'v1': {'version': 1, 'serialized_value': '"value"'},
                    },
                    'rollout': {'labels': {'v1': 1.0}},
                    'overrides': [
                        {
                            'conditions': [],
                            'rollout': {'labels': {'missing': 1.0}},
                        }
                    ],
                }
            )


# =============================================================================
# Test VariablesConfig
# =============================================================================


class TestVariablesConfig:
    def test_basic_config(self):
        config = VariablesConfig(
            variables={
                'my_var': VariableConfig(
                    name='my_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"value"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                ),
            }
        )
        assert 'my_var' in config.variables

    def test_validation_invalid_variable_key(self):
        with pytest.raises(ValidationError, match='invalid lookup key'):
            VariablesConfig.model_validate(
                {
                    'variables': {
                        'wrong_key': {
                            'name': 'correct_name',
                            'labels': {'v1': {'version': 1, 'serialized_value': '"value"'}},
                            'rollout': {'labels': {'v1': 1.0}},
                            'overrides': [],
                        }
                    }
                }
            )

    def test_validate_python(self):
        config = VariablesConfig.model_validate(
            {
                'variables': {
                    'my_var': {
                        'name': 'my_var',
                        'labels': {'v1': {'version': 1, 'serialized_value': '"value"'}},
                        'rollout': {'labels': {'v1': 1.0}},
                        'overrides': [],
                    }
                }
            }
        )
        assert isinstance(config, VariablesConfig)
        assert 'my_var' in config.variables

    def test_get_validation_errors_no_errors(self, config_kwargs: dict[str, Any]):
        """Test that get_validation_errors returns empty dict when all labels are valid."""
        lf = logfire.configure(**config_kwargs)
        config = VariablesConfig(
            variables={
                'valid_var': VariableConfig(
                    name='valid_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"valid_string"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                ),
            }
        )
        var = lf.var(name='valid_var', default='default', type=str)
        errors = config.get_validation_errors([var])
        assert errors == {}

    def test_get_validation_errors_missing_config(self, config_kwargs: dict[str, Any]):
        """Test that get_validation_errors reports missing variable configs."""
        lf = logfire.configure(**config_kwargs)
        config = VariablesConfig(variables={})
        var = lf.var(name='missing_var', default='default', type=str)
        errors = config.get_validation_errors([var])
        assert 'missing_var' in errors
        assert None in errors['missing_var']
        assert 'No config for variable' in str(errors['missing_var'][None])

    def test_get_validation_errors_invalid_type(self, config_kwargs: dict[str, Any]):
        """Test that get_validation_errors reports type validation errors."""
        lf = logfire.configure(**config_kwargs)
        config = VariablesConfig(
            variables={
                'my_var': VariableConfig(
                    name='my_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"not_an_int"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                ),
            }
        )
        var = lf.var(name='my_var', default=0, type=int)
        errors = config.get_validation_errors([var])
        assert 'my_var' in errors
        assert 'v1' in errors['my_var']

    def test_from_variables(self, config_kwargs: dict[str, Any]):
        """Test that from_variables creates minimal configs from Variable instances."""
        lf = logfire.configure(**config_kwargs)
        var1 = lf.var(name='str_var', default='hello', type=str, description='A string variable')
        var2 = lf.var(name='int_var', default=42, type=int)

        config = VariablesConfig.from_variables([var1, var2])

        # Check that configs were created for both variables
        assert 'str_var' in config.variables
        assert 'int_var' in config.variables

        # Check that the configs have the right structure
        str_config = config.variables['str_var']
        assert str_config.name == 'str_var'
        assert str_config.description == 'A string variable'
        assert str_config.labels == {}  # No labels created
        assert str_config.rollout.labels == {}  # Empty rollout
        assert str_config.json_schema is not None
        assert str_config.example == '"hello"'  # Default value as example

        int_config = config.variables['int_var']
        assert int_config.name == 'int_var'
        assert int_config.example == '42'

    def test_from_variables_with_function_default(self, config_kwargs: dict[str, Any]):
        """Test that from_variables handles function defaults (no example)."""
        lf = logfire.configure(**config_kwargs)

        def resolve_default(targeting_key: str | None, attributes: Mapping[str, Any] | None) -> str:
            return 'computed'  # pragma: no cover

        var = lf.var(name='fn_var', default=resolve_default, type=str)

        config = VariablesConfig.from_variables([var])

        fn_config = config.variables['fn_var']
        assert fn_config.example is None  # No example for function defaults

    def test_merge_basic(self):
        """Test that merge combines two configs with other taking precedence."""
        config1 = VariablesConfig(
            variables={
                'var_a': VariableConfig(
                    name='var_a',
                    labels={'v1': LabeledValue(version=1, serialized_value='"value_a1"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                ),
                'var_b': VariableConfig(
                    name='var_b',
                    labels={'v1': LabeledValue(version=1, serialized_value='"value_b1"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                ),
            }
        )
        config2 = VariablesConfig(
            variables={
                'var_b': VariableConfig(
                    name='var_b',
                    labels={'v2': LabeledValue(version=1, serialized_value='"value_b2"')},
                    rollout=Rollout(labels={'v2': 1.0}),
                    overrides=[],
                ),
                'var_c': VariableConfig(
                    name='var_c',
                    labels={'v1': LabeledValue(version=1, serialized_value='"value_c1"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                ),
            }
        )

        merged = config1.merge(config2)

        # Should have all three variables
        assert len(merged.variables) == 3
        assert 'var_a' in merged.variables
        assert 'var_b' in merged.variables
        assert 'var_c' in merged.variables

        # var_b should be from config2 (overwritten)
        assert 'v2' in merged.variables['var_b'].labels
        assert 'v1' not in merged.variables['var_b'].labels


# =============================================================================
# Test NoOpVariableProvider
# =============================================================================


class TestNoOpVariableProvider:
    def test_returns_none(self):
        provider = NoOpVariableProvider()
        result = provider.get_serialized_value('any_variable')
        assert result.value is None
        assert result.reason == 'no_provider'

    def test_with_targeting_key_and_attributes(self):
        provider = NoOpVariableProvider()
        result = provider.get_serialized_value(
            'any_variable',
            targeting_key='user123',
            attributes={'plan': 'enterprise'},
        )
        assert result.value is None

    def test_refresh_does_nothing(self):
        provider = NoOpVariableProvider()
        provider.refresh()  # Should not raise
        provider.refresh(force=True)  # Should not raise

    def test_shutdown_does_nothing(self):
        provider = NoOpVariableProvider()
        provider.shutdown()  # Should not raise


# =============================================================================
# Test ResolvedVariable
# =============================================================================


class TestResolvedVariable:
    def test_basic_details(self):
        details = ResolvedVariable(name='test_var', value='test', reason='resolved')
        assert details.name == 'test_var'
        assert details.value == 'test'
        assert details.label is None
        assert details.exception is None

    def test_with_label(self):
        details = ResolvedVariable(name='test_var', value='test', label='v1', reason='resolved')
        assert details.label == 'v1'

    def test_with_exception(self):
        error = ValueError('test error')
        details = ResolvedVariable(name='test_var', value='default', exception=error, reason='validation_error')
        assert details.exception is error

    def test_context_manager_sets_baggage(self, config_kwargs: dict[str, Any]):
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='context_test_var', default='default', type=str)
        details = var.get()

        # Before entering context, check that baggage is not set
        baggage_before = logfire.get_baggage()
        assert 'logfire.variables.context_test_var' not in baggage_before

        # Inside context, baggage should be set
        with details:
            baggage_inside = logfire.get_baggage()
            assert 'logfire.variables.context_test_var' in baggage_inside
            # Value should be '<code_default>' since no label was selected (no config)
            assert baggage_inside['logfire.variables.context_test_var'] == '<code_default>'

        # After exiting context, baggage should be unset
        baggage_after = logfire.get_baggage()
        assert 'logfire.variables.context_test_var' not in baggage_after

    def test_context_manager_sets_label_in_baggage(self, config_kwargs: dict[str, Any]):
        variables_config = VariablesConfig(
            variables={
                'cm_var': VariableConfig(
                    name='cm_var',
                    labels={
                        'my_label': LabeledValue(version=1, serialized_value='"labeled_value"'),
                    },
                    rollout=Rollout(labels={'my_label': 1.0}),
                    overrides=[],
                ),
            }
        )
        config_kwargs['variables'] = LocalVariablesOptions(config=variables_config)
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='cm_var', default='default', type=str)
        details = var.get()

        assert details.label == 'my_label'

        with details:
            baggage = logfire.get_baggage()
            assert baggage['logfire.variables.cm_var'] == 'my_label'
            # Version is propagated alongside the label so downstream spans can
            # be filtered/grouped by `(label, version)`.
            assert baggage['logfire.variables.cm_var.version'] == '1'

    def test_context_manager_omits_version_for_code_default(self):
        """Code-default resolutions have version=None and should not emit a version baggage entry."""
        var = logfire.var(name='no_version_var', default='default', type=str)
        details = var.get()

        assert details.label is None
        assert details.version is None

        with details:
            baggage = logfire.get_baggage()
            assert baggage == snapshot({'logfire.variables.no_version_var': '<code_default>'})

    def test_latest_ref_without_version_reports_code_default_metadata(self, config_kwargs: dict[str, Any]):
        """A 100% latest rollout falls back to the code default until the first version exists."""
        config_kwargs['variables'] = LocalVariablesOptions(
            config=VariablesConfig(
                variables={
                    'latest_before_v1': VariableConfig(
                        name='latest_before_v1',
                        labels={'latest': LabelRef(ref='latest')},
                        rollout=Rollout(labels={'latest': 1.0}),
                        overrides=[],
                    ),
                }
            )
        )
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='latest_before_v1', default='default', type=str)
        details = var.get()

        assert details.value == 'default'
        assert details.reason == 'code_default'
        assert details.label is None
        assert details.version is None

        with details:
            baggage = logfire.get_baggage()
            assert baggage == snapshot({'logfire.variables.latest_before_v1': '<code_default>'})

    def test_context_manager_returns_self(self, config_kwargs: dict[str, Any]):
        lf = logfire.configure(**config_kwargs)
        var = lf.var(name='cm_return_test', default='default', type=str)
        details = var.get()

        with details as entered_details:
            assert entered_details is details

    def test_context_manager_nested(self, config_kwargs: dict[str, Any]):
        variables_config = VariablesConfig(
            variables={
                'var_a': VariableConfig(
                    name='var_a',
                    labels={'a1': LabeledValue(version=1, serialized_value='"value_a"')},
                    rollout=Rollout(labels={'a1': 1.0}),
                    overrides=[],
                ),
                'var_b': VariableConfig(
                    name='var_b',
                    labels={'b1': LabeledValue(version=1, serialized_value='"value_b"')},
                    rollout=Rollout(labels={'b1': 1.0}),
                    overrides=[],
                ),
            }
        )
        config_kwargs['variables'] = LocalVariablesOptions(config=variables_config)
        lf = logfire.configure(**config_kwargs)

        var_a = lf.var(name='var_a', default='default_a', type=str)
        var_b = lf.var(name='var_b', default='default_b', type=str)

        details_a = var_a.get()
        details_b = var_b.get()

        with details_a:
            baggage = logfire.get_baggage()
            assert 'logfire.variables.var_a' in baggage
            assert 'logfire.variables.var_b' not in baggage

            with details_b:
                baggage = logfire.get_baggage()
                assert 'logfire.variables.var_a' in baggage
                assert 'logfire.variables.var_b' in baggage

            baggage = logfire.get_baggage()
            assert 'logfire.variables.var_a' in baggage
            assert 'logfire.variables.var_b' not in baggage

    def test_context_manager_with_exception(self, config_kwargs: dict[str, Any]):
        lf = logfire.configure(**config_kwargs)
        var = lf.var(name='exc_test_var', default='default', type=str)
        details = var.get()

        # Ensure the context manager properly cleans up even when an exception is raised
        try:
            with details:
                baggage = logfire.get_baggage()
                assert 'logfire.variables.exc_test_var' in baggage
                raise ValueError('test exception')
        except ValueError:
            pass

        # Baggage should be cleaned up
        baggage = logfire.get_baggage()
        assert 'logfire.variables.exc_test_var' not in baggage


# =============================================================================
# Test LocalVariableProvider
# =============================================================================


class TestLocalVariableProvider:
    @pytest.fixture
    def simple_config(self) -> VariablesConfig:
        return VariablesConfig(
            variables={
                'test_var': VariableConfig(
                    name='test_var',
                    labels={
                        'default': LabeledValue(version=1, serialized_value='"default_value"'),
                        'premium': LabeledValue(version=1, serialized_value='"premium_value"'),
                    },
                    rollout=Rollout(labels={'default': 1.0}),
                    overrides=[
                        RolloutOverride(
                            conditions=[ValueEquals(attribute='plan', value='enterprise')],
                            rollout=Rollout(labels={'premium': 1.0}),
                        ),
                    ],
                ),
            }
        )

    def test_get_serialized_value_basic(self, simple_config: VariablesConfig):
        provider = LocalVariableProvider(simple_config)
        result = provider.get_serialized_value('test_var')
        assert result.value == '"default_value"'
        assert result.label == 'default'
        assert result.reason == 'resolved'

    def test_get_serialized_value_with_override(self, simple_config: VariablesConfig):
        provider = LocalVariableProvider(simple_config)
        result = provider.get_serialized_value(
            'test_var',
            attributes={'plan': 'enterprise'},
        )
        assert result.value == '"premium_value"'
        assert result.label == 'premium'

    def test_get_serialized_value_unrecognized(self, simple_config: VariablesConfig):
        provider = LocalVariableProvider(simple_config)
        result = provider.get_serialized_value('unknown_var')
        assert result.value is None
        assert result.reason == 'unrecognized_variable'

    def test_rollout_returns_none(self):
        config = VariablesConfig(
            variables={
                'partial_var': VariableConfig(
                    name='partial_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"value"')},
                    rollout=Rollout(labels={'v1': 0.0}),  # 0% chance
                    overrides=[],
                ),
            }
        )
        provider = LocalVariableProvider(config)
        result = provider.get_serialized_value('partial_var')
        assert result.value is None
        assert result.reason == 'resolved'

    def test_get_all_variables_config_returns_isolated_snapshot(self, simple_config: VariablesConfig):
        """get_all_variables_config() returns a deep-copied snapshot under the lock.

        Regression test: it used to return the live `self._config`, so a concurrent
        create/update/delete mutating `variables` in place could raise
        "dictionary changed size during iteration" in the push/validation walkers.
        """
        provider = LocalVariableProvider(simple_config)
        snapshot = provider.get_all_variables_config()
        assert set(snapshot.variables) == {'test_var'}
        provider.create_variable(
            VariableConfig(
                name='added',
                labels={'default': LabeledValue(version=1, serialized_value='"v"')},
                rollout=Rollout(labels={'default': 1.0}),
                overrides=[],
            )
        )
        # The previously-returned snapshot is unaffected by the later write...
        assert set(snapshot.variables) == {'test_var'}
        # ...while a fresh snapshot reflects it.
        assert set(provider.get_all_variables_config().variables) == {'test_var', 'added'}


# =============================================================================
# Test LogfireRemoteVariableProvider (using requests-mock)
# =============================================================================


REMOTE_BASE_URL = 'http://localhost:8000/'
REMOTE_TOKEN = 'pylf_v1_us_test_token'
REGION_API_KEY = 'pylf_v2_stagingeu_9f9ba85a-b759-4181-9527-d812e03f9f7f_0kYhc414Ys2FNDRdt5vFB05xFx5NjVcbcBMy4Kp6PH0W'


@pytest.mark.filterwarnings('ignore::pytest.PytestUnhandledThreadExceptionWarning')
class TestLogfireRemoteVariableProvider:
    def test_get_serialized_value_basic(self) -> None:
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            json={
                'variables': {
                    'test_var': {
                        'name': 'test_var',
                        'labels': {
                            'default': {
                                'version': 1,
                                'serialized_value': '"remote_value"',
                                'description': None,
                            }
                        },
                        'rollout': {'labels': {'default': 1.0}},
                        'overrides': [],
                        'json_schema': {'type': 'string'},
                    }
                }
            },
        )
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=True,
                    polling_interval=timedelta(seconds=60),
                ),
            )
            try:
                result = provider.get_serialized_value('test_var')
                assert result.value == '"remote_value"'
                assert result.label == 'default'
            finally:
                provider.shutdown()

    def test_network_failure_marks_attempted_fetch(self) -> None:
        """A failed fetch still marks `_has_attempted_fetch`, so resolves don't block on every call.

        Regression test: the HTTP-failure path used to `return` before setting the flag, so with
        `block_before_first_resolve` every `get_serialized_value` issued a fresh blocking refresh
        while the server was unreachable.
        """
        from requests.exceptions import ConnectionError as RequestsConnectionError

        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', exc=RequestsConnectionError('boom'))
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=True,
                    polling_interval=timedelta(seconds=60),
                ),
            )
            try:
                # First resolve triggers a blocking refresh that fails (logged as a RuntimeWarning
                # since no logfire instance is bound) — but the attempt must still be recorded.
                with pytest.warns(RuntimeWarning, match='Error retrieving variables'):
                    result = provider.get_serialized_value('test_var')
                assert result.value is None
                assert provider._has_attempted_fetch is True
                assert request_mocker.call_count == 1
                # A second resolve must NOT issue another blocking refresh now that we've attempted once.
                provider.get_serialized_value('test_var')
                assert request_mocker.call_count == 1
            finally:
                provider.shutdown()

    def test_get_serialized_value_missing_config_no_block(self) -> None:
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            json={'variables': {}},
        )
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=False,
                    polling_interval=timedelta(seconds=60),
                ),
            )
            try:
                # Without blocking, config might not be fetched yet
                result = provider.get_serialized_value('test_var')
                # Should return missing_config if not fetched
                assert result.reason in ('missing_config', 'resolved', 'unrecognized_variable')
            finally:
                provider.shutdown()

    def test_unrecognized_variable(self) -> None:
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            json={
                'variables': {
                    'other_var': {
                        'name': 'other_var',
                        'labels': {
                            'default': {
                                'version': 1,
                                'serialized_value': '"value"',
                            }
                        },
                        'rollout': {'labels': {'default': 1.0}},
                        'overrides': [],
                    }
                }
            },
        )
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=True,
                    polling_interval=timedelta(seconds=60),
                ),
            )
            try:
                result = provider.get_serialized_value('nonexistent_var')
                assert result.value is None
                assert result.reason == 'unrecognized_variable'
            finally:
                provider.shutdown()

    def test_shutdown_idempotent(self) -> None:
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            json={'variables': {}},
        )
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=False,
                    polling_interval=timedelta(seconds=60),
                ),
            )
            provider.shutdown()
            provider.shutdown()  # Should not raise

    def test_shutdown_passes_timeout_to_thread_joins(self) -> None:
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            json={'variables': {}},
        )
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=False,
                    polling_interval=timedelta(seconds=60),
                ),
            )
            # Replace threads with mocks so we can inspect join() calls
            mock_worker = unittest.mock.MagicMock()
            mock_sse = unittest.mock.MagicMock()
            provider._worker_thread = mock_worker
            provider._sse_thread = mock_sse

            provider.shutdown(timeout_millis=10000)

            # 70% of 10000ms = 7000ms = 7.0s for worker
            mock_worker.join.assert_called_once_with(timeout=7.0)
            # 30% of 10000ms = 3000ms = 3.0s for SSE
            mock_sse.join.assert_called_once_with(timeout=3.0)

    def test_at_fork_reinit_does_not_restart_after_shutdown(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import logfire.variables.remote as remote_module

        provider = LogfireRemoteVariableProvider(
            base_url=REMOTE_BASE_URL,
            token=REMOTE_TOKEN,
            options=VariablesOptions(
                block_before_first_resolve=False,
                polling_interval=timedelta(seconds=60),
            ),
        )
        provider._started = True
        provider._shutdown = True
        mock_thread_cls = unittest.mock.MagicMock()
        mock_start_sse = unittest.mock.MagicMock()
        monkeypatch.setattr(remote_module.threading, 'Thread', mock_thread_cls)
        monkeypatch.setattr(provider, '_start_sse_listener', mock_start_sse)

        provider._at_fork_reinit()

        assert provider._shutdown is True
        mock_thread_cls.assert_not_called()
        mock_start_sse.assert_not_called()

    def test_at_fork_reinit_replaces_the_inherited_http_session(self, monkeypatch: pytest.MonkeyPatch) -> None:
        provider = LogfireRemoteVariableProvider(
            base_url=REMOTE_BASE_URL,
            token=REMOTE_TOKEN,
            options=VariablesOptions(
                block_before_first_resolve=False,
                polling_interval=timedelta(seconds=60),
            ),
        )
        inherited_session = provider._session
        close_inherited_session = unittest.mock.MagicMock(wraps=inherited_session.close)
        replacement_session = cast(Session, unittest.mock.MagicMock())
        monkeypatch.setattr(inherited_session, 'close', close_inherited_session)
        monkeypatch.setattr(provider, '_new_session', lambda: replacement_session)

        provider._at_fork_reinit()

        assert provider._session is replacement_session
        close_inherited_session.assert_not_called()

    def test_at_fork_handler_is_registered_before_start(self, monkeypatch: pytest.MonkeyPatch) -> None:
        callbacks: list[Callable[[], None]] = []

        def register_at_fork(*, after_in_child: Callable[[], None]) -> None:
            callbacks.append(after_in_child)

        monkeypatch.setattr(os, 'register_at_fork', register_at_fork)
        provider = LogfireRemoteVariableProvider(
            base_url=REMOTE_BASE_URL,
            token=REMOTE_TOKEN,
            options=VariablesOptions(
                block_before_first_resolve=False,
                polling_interval=timedelta(seconds=60),
            ),
        )
        inherited_session = provider._session
        replacement_session = cast(Session, unittest.mock.MagicMock())
        monkeypatch.setattr(provider, '_new_session', lambda: replacement_session)

        assert len(callbacks) == 1
        callbacks[0]()

        assert provider._session is replacement_session
        assert provider._session is not inherited_session

    def test_lazy_fork_reinitialization_rearms_for_a_grandchild(self, monkeypatch: pytest.MonkeyPatch) -> None:
        provider = LogfireRemoteVariableProvider(
            base_url=REMOTE_BASE_URL,
            token=REMOTE_TOKEN,
            options=VariablesOptions(
                block_before_first_resolve=False,
                polling_interval=timedelta(seconds=60),
            ),
        )
        sessions = [cast(Session, unittest.mock.MagicMock()), cast(Session, unittest.mock.MagicMock())]
        provider._pid = 1
        monkeypatch.setattr(os, 'getpid', lambda: 2)
        monkeypatch.setattr(provider, '_new_session', lambda: sessions.pop(0))

        provider.get_serialized_value('flag')
        child_session = provider._session
        assert provider._pid == 2
        monkeypatch.setattr(os, 'getpid', lambda: 3)
        provider.get_serialized_value('flag')

        assert provider._session is not child_session
        assert provider._pid == 3

    def test_shutdown_closes_active_sse_response_before_joining_threads(self) -> None:
        provider = LogfireRemoteVariableProvider(
            base_url=REMOTE_BASE_URL,
            token=REMOTE_TOKEN,
            options=VariablesOptions(
                block_before_first_resolve=False,
                polling_interval=timedelta(seconds=60),
            ),
        )
        response = unittest.mock.MagicMock()
        response_closed = threading.Event()
        response.close.side_effect = response_closed.set
        worker = unittest.mock.MagicMock()
        sse = unittest.mock.MagicMock()
        provider._sse_response = response
        provider._worker_thread = worker
        provider._sse_thread = sse

        provider.shutdown(timeout_millis=100)

        assert response_closed.wait(timeout=1)
        response.close.assert_called_once_with()
        worker.join.assert_called_once()
        sse.join.assert_called_once()
        assert provider.get_evaluation_state() == 'not_ready'

    def test_shutdown_deadline_is_not_blocked_by_a_real_idle_sse_stream(self) -> None:
        stream_started = threading.Event()
        release_stream = threading.Event()

        class IdleSSEHandler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def do_GET(self) -> None:
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.end_headers()
                self.wfile.flush()
                stream_started.set()
                release_stream.wait(timeout=5)
                with contextlib.suppress(OSError):
                    self.wfile.write(b': done\n\n')
                    self.wfile.flush()

            def log_message(self, format: str, *args: Any) -> None:
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), IdleSSEHandler)
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        session = Session()
        provider = LogfireRemoteVariableProvider(
            base_url=REMOTE_BASE_URL,
            token=REMOTE_TOKEN,
            options=VariablesOptions(
                block_before_first_resolve=False,
                polling_interval=timedelta(seconds=60),
            ),
        )
        try:
            response = session.get(
                f'http://127.0.0.1:{server.server_port}/events',
                stream=True,
                timeout=(1, None),
            )
            assert stream_started.wait(timeout=1)
            reader_started = threading.Event()

            def read_stream() -> None:
                reader_started.set()
                list(response.iter_lines(decode_unicode=True))

            reader = threading.Thread(
                target=read_stream,
                daemon=True,
            )
            provider._sse_response = response
            provider._sse_thread = reader
            reader.start()
            assert reader_started.wait(timeout=1)
            time.sleep(0.05)

            started_at = time.monotonic()
            provider.shutdown(timeout_millis=50)
            elapsed = time.monotonic() - started_at

            assert elapsed < 0.5
            assert provider.get_evaluation_state() == 'not_ready'
        finally:
            release_stream.set()
            server.shutdown()
            server.server_close()
            session.close()

    def test_shutdown_accepts_an_infinite_timeout(self) -> None:
        provider = LogfireRemoteVariableProvider(
            base_url=REMOTE_BASE_URL,
            token=REMOTE_TOKEN,
            options=VariablesOptions(
                block_before_first_resolve=False,
                polling_interval=timedelta(seconds=60),
            ),
        )

        provider.shutdown(timeout_millis=float('inf'))

        assert provider._shutdown_complete.is_set()

    def test_sse_response_arriving_after_shutdown_closes_outside_the_lock(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        provider = LogfireRemoteVariableProvider(
            base_url=REMOTE_BASE_URL,
            token=REMOTE_TOKEN,
            options=VariablesOptions(block_before_first_resolve=False),
        )
        response = unittest.mock.MagicMock(status_code=200)
        close_started = threading.Event()
        release_close = threading.Event()

        def close() -> None:
            close_started.set()
            assert release_close.wait(timeout=2)

        response.close.side_effect = close
        session = unittest.mock.MagicMock()
        session.__enter__.return_value = session

        def get(*args: Any, **kwargs: Any) -> Any:
            assert kwargs['timeout'] == (10, 60)
            provider.shutdown(timeout_millis=0)
            return response

        session.get.side_effect = get
        monkeypatch.setattr('logfire.variables.remote.Session', lambda: session)
        listener = threading.Thread(target=provider._sse_listener_loop, daemon=True)
        try:
            listener.start()
            assert close_started.wait(timeout=1)
            assert provider._sse_response_lock.acquire(timeout=0.1)
            provider._sse_response_lock.release()
            listener.join(timeout=0.1)
            assert not listener.is_alive()
            provider.shutdown(timeout_millis=0)
        finally:
            release_close.set()

    def test_sse_connection_waits_only_a_bounded_time_for_headers(self, monkeypatch: pytest.MonkeyPatch) -> None:
        request_started = threading.Event()
        release_request = threading.Event()

        class DelayedHeaders(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                request_started.set()
                release_request.wait(timeout=2)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), DelayedHeaders)
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        provider = LogfireRemoteVariableProvider(
            base_url=f'http://127.0.0.1:{server.server_port}',
            token=REMOTE_TOKEN,
            options=VariablesOptions(block_before_first_resolve=False),
        )
        session = Session()
        original_get = session.get

        def get(*args: Any, **kwargs: Any) -> Any:
            assert kwargs['timeout'] == (10, 60)
            kwargs['timeout'] = (0.1, 0.1)
            return original_get(*args, **kwargs)

        monkeypatch.setattr(session, 'get', get)
        monkeypatch.setattr('logfire.variables.remote.Session', lambda: session)
        listener = threading.Thread(target=provider._sse_listener_loop, daemon=True)
        try:
            listener.start()
            assert request_started.wait(timeout=1)
            provider.shutdown(timeout_millis=0)
            listener.join(timeout=1)
            assert not listener.is_alive()
        finally:
            release_request.set()
            server.shutdown()
            server.server_close()
            session.close()

    def test_shutdown_timeout_accepts_nan(self) -> None:
        assert LogfireRemoteVariableProvider._normalize_timeout_seconds(float('nan')) == 0

    def test_deferred_cleanup_thread_failure_preserves_shutdown_deadline(self, monkeypatch: pytest.MonkeyPatch) -> None:
        provider = LogfireRemoteVariableProvider(
            base_url=REMOTE_BASE_URL,
            token=REMOTE_TOKEN,
            options=VariablesOptions(block_before_first_resolve=False),
        )
        provider._session_lock.acquire()
        try:
            with monkeypatch.context() as failed_start:
                failed_start.setattr(
                    threading, 'Thread', unittest.mock.MagicMock(side_effect=RuntimeError('no threads'))
                )
                provider.shutdown(timeout_millis=0)
                assert provider._shutdown_timeout_exceeded
                assert not provider._shutdown_complete.is_set()
        finally:
            provider._session_lock.release()
        with unittest.mock.patch.object(provider._session, 'close', wraps=provider._session.close) as close:
            provider.shutdown(timeout_millis=0)
            close.assert_called_once_with()
        assert provider._shutdown_complete.is_set()

    def test_sse_close_failure_keeps_a_newer_response(self, monkeypatch: pytest.MonkeyPatch) -> None:
        provider = LogfireRemoteVariableProvider(
            base_url=REMOTE_BASE_URL,
            token=REMOTE_TOKEN,
            options=VariablesOptions(block_before_first_resolve=False),
        )
        old_response = unittest.mock.MagicMock()
        new_response = unittest.mock.MagicMock()
        provider._sse_response = old_response

        def fail_start(**kwargs: Any) -> Any:
            provider._sse_response = new_response
            raise RuntimeError('no threads')

        monkeypatch.setattr(threading, 'Thread', fail_start)
        provider._request_sse_close()
        assert provider._sse_response is new_response
        provider._session.close()

    def test_shutdown_timeout_clamps_an_oversized_integer(self) -> None:
        assert LogfireRemoteVariableProvider._normalize_timeout_seconds(10**1000) == threading.TIMEOUT_MAX

    def test_sse_close_is_retained_and_retried_when_thread_start_fails(self, monkeypatch: pytest.MonkeyPatch) -> None:
        provider = LogfireRemoteVariableProvider(
            base_url=REMOTE_BASE_URL,
            token=REMOTE_TOKEN,
            options=VariablesOptions(
                block_before_first_resolve=False,
                polling_interval=timedelta(seconds=60),
            ),
        )
        response = unittest.mock.MagicMock()
        provider._sse_response = response
        real_thread = threading.Thread
        monkeypatch.setattr(threading, 'Thread', unittest.mock.MagicMock(side_effect=RuntimeError('unavailable')))

        provider._request_sse_close()

        assert provider._sse_response is response
        response.close.assert_not_called()

        monkeypatch.setattr(threading, 'Thread', real_thread)
        provider._request_sse_close()
        deadline = time.monotonic() + 1
        while response.close.call_count == 0 and time.monotonic() < deadline:
            time.sleep(0.001)
        response.close.assert_called_once_with()

    def test_in_flight_refresh_cannot_resurrect_a_shutdown_provider(self, monkeypatch: pytest.MonkeyPatch) -> None:
        provider = LogfireRemoteVariableProvider(
            base_url=REMOTE_BASE_URL,
            token=REMOTE_TOKEN,
            options=VariablesOptions(
                block_before_first_resolve=False,
                polling_interval=timedelta(seconds=60),
            ),
        )
        fetch_started = threading.Event()
        finish_fetch = threading.Event()
        response = unittest.mock.MagicMock(status_code=200, headers={})
        response.json.return_value = {
            'variables': {
                'checkout': {
                    'name': 'checkout',
                    'labels': {'enabled': {'version': 1, 'serialized_value': 'true'}},
                    'rollout': {'labels': {'enabled': 1.0}},
                    'overrides': [],
                }
            }
        }

        def get(*args: Any, **kwargs: Any) -> Any:
            fetch_started.set()
            assert finish_fetch.wait(timeout=1)
            return response

        monkeypatch.setattr(provider._session, 'get', get)
        refresh = threading.Thread(target=provider.refresh, kwargs={'force': True})
        refresh.start()
        assert fetch_started.wait(timeout=1)

        provider.shutdown(timeout_millis=10)
        finish_fetch.set()
        refresh.join(timeout=1)

        assert not refresh.is_alive()
        assert provider.get_evaluation_state() == 'not_ready'

    def test_shutdown_failure_in_one_component_does_not_skip_the_rest(self, monkeypatch: pytest.MonkeyPatch) -> None:
        provider = LogfireRemoteVariableProvider(
            base_url=REMOTE_BASE_URL,
            token=REMOTE_TOKEN,
            options=VariablesOptions(
                block_before_first_resolve=False,
                polling_interval=timedelta(seconds=60),
            ),
        )
        response = unittest.mock.MagicMock()
        response.close.side_effect = RuntimeError('response close failed')
        worker = unittest.mock.MagicMock()
        worker.join.side_effect = RuntimeError('worker join failed')
        sse = unittest.mock.MagicMock()
        close_session = unittest.mock.MagicMock(wraps=provider._session.close)
        monkeypatch.setattr(provider._session, 'close', close_session)
        provider._sse_response = response
        provider._worker_thread = worker
        provider._sse_thread = sse

        provider.shutdown(timeout_millis=100)

        response.close.assert_called_once_with()
        worker.join.assert_called_once()
        sse.join.assert_called_once()
        close_session.assert_called_once_with()
        assert provider._shutdown_complete.is_set()

    def test_concurrent_shutdown_waits_for_the_owner_to_finish(self, monkeypatch: pytest.MonkeyPatch) -> None:
        provider = LogfireRemoteVariableProvider(
            base_url=REMOTE_BASE_URL,
            token=REMOTE_TOKEN,
            options=VariablesOptions(
                block_before_first_resolve=False,
                polling_interval=timedelta(seconds=60),
            ),
        )
        close_started = threading.Event()
        allow_close = threading.Event()

        def blocking_close() -> None:
            close_started.set()
            assert allow_close.wait(timeout=1)

        monkeypatch.setattr(provider._session, 'close', blocking_close)
        first = threading.Thread(target=provider.shutdown, kwargs={'timeout_millis': 1000})
        second = threading.Thread(target=provider.shutdown, kwargs={'timeout_millis': 1000})

        first.start()
        assert close_started.wait(timeout=1)
        second.start()
        second.join(timeout=0.05)
        assert second.is_alive(), 'A concurrent shutdown must wait for resource cleanup to complete'

        allow_close.set()
        first.join(timeout=1)
        second.join(timeout=1)
        assert not first.is_alive()
        assert not second.is_alive()

    def test_shutdown_defers_session_close_when_a_request_owns_the_lock(self, monkeypatch: pytest.MonkeyPatch) -> None:
        provider = LogfireRemoteVariableProvider(
            base_url=REMOTE_BASE_URL,
            token=REMOTE_TOKEN,
            options=VariablesOptions(
                block_before_first_resolve=False,
                polling_interval=timedelta(seconds=60),
            ),
        )
        close_session = unittest.mock.MagicMock(wraps=provider._session.close)
        monkeypatch.setattr(provider._session, 'close', close_session)
        provider._session_lock.acquire()
        shutdown = threading.Thread(target=provider.shutdown, kwargs={'timeout_millis': 10})

        shutdown.start()
        shutdown.join(timeout=0.2)
        assert not shutdown.is_alive(), 'Shutdown must respect its timeout even while a request is in flight'
        assert provider._shutdown_timeout_exceeded is True
        assert not provider._shutdown_complete.is_set()
        close_session.assert_not_called()

        provider._session_lock.release()
        assert provider._shutdown_complete.wait(timeout=1)
        close_session.assert_called_once_with()

    def test_refresh_with_force(self) -> None:
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            json={'variables': {}},
        )
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=False,
                    polling_interval=timedelta(seconds=60),
                ),
            )
            try:
                provider.refresh(force=True)
                result = provider.get_serialized_value('test_var')
                assert result.reason == 'unrecognized_variable'
            finally:
                provider.shutdown()

    def test_rollout_returns_none_label(self) -> None:
        """Test case where rollout returns None (no label selected)."""
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            json={
                'variables': {
                    'partial_var': {
                        'name': 'partial_var',
                        'labels': {
                            'v1': {
                                'version': 1,
                                'serialized_value': '"value"',
                            }
                        },
                        # 0% rollout means no label is ever selected
                        'rollout': {'labels': {'v1': 0.0}},
                        'overrides': [],
                    }
                }
            },
        )
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=True,
                    polling_interval=timedelta(seconds=60),
                ),
            )
            try:
                result = provider.get_serialized_value('partial_var')
                assert result.value is None
                assert result.reason == 'resolved'
            finally:
                provider.shutdown()

    def test_get_serialized_value_for_label_blocks_on_first_call(self) -> None:
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            json={
                'variables': {
                    'test_var': {
                        'name': 'test_var',
                        'labels': {
                            'production': {
                                'version': 1,
                                'serialized_value': '"prod_value"',
                                'description': None,
                            }
                        },
                        'rollout': {'labels': {'production': 1.0}},
                        'overrides': [],
                        'json_schema': {'type': 'string'},
                    }
                }
            },
        )
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=True,
                    polling_interval=timedelta(seconds=60),
                ),
            )
            try:
                result = provider.get_serialized_value_for_label('test_var', 'production')
                assert result.value == '"prod_value"'
                assert result.label == 'production'
            finally:
                provider.shutdown()

    def test_get_serialized_value_for_label_no_block(self) -> None:
        """When block_before_first_resolve=False, get_serialized_value_for_label skips blocking."""
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            json={
                'variables': {
                    'test_var': {
                        'name': 'test_var',
                        'labels': {
                            'production': {
                                'version': 1,
                                'serialized_value': '"prod_value"',
                                'description': None,
                            }
                        },
                        'rollout': {'labels': {'production': 1.0}},
                        'overrides': [],
                        'json_schema': {'type': 'string'},
                    }
                }
            },
        )
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=False,
                    polling_interval=timedelta(seconds=60),
                ),
            )
            try:
                # With block_before_first_resolve=False, calling before any fetch returns unrecognized
                # since no config has been fetched yet
                result = provider.get_serialized_value_for_label('test_var', 'production')
                assert result.value is None
                assert result.reason == 'unrecognized_variable'
            finally:
                provider.shutdown()


@pytest.mark.filterwarnings('ignore::pytest.PytestUnhandledThreadExceptionWarning')
class TestLogfireRemoteVariableProviderTimeout:
    def test_refresh_passes_timeout_default(self) -> None:
        """refresh() should pass the default timeout=(10, 10) to Session.get."""
        request_mocker = requests_mock_module.Mocker()
        adapter = request_mocker.get(
            'http://localhost:8000/v1/variables/',
            json={'variables': {}},
        )
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=False,
                    polling_interval=timedelta(seconds=60),
                ),
            )
            try:
                provider.refresh(force=True)
                assert adapter.call_count == 1
                assert adapter.last_request is not None
                # Verify the timeout was passed by checking the provider's stored value
                assert provider._timeout == (10, 10)
            finally:
                provider.shutdown()

    def test_refresh_passes_custom_timeout(self) -> None:
        """refresh() should pass a custom timeout to Session.get."""
        request_mocker = requests_mock_module.Mocker()
        adapter = request_mocker.get(
            'http://localhost:8000/v1/variables/',
            json={'variables': {}},
        )
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=False,
                    polling_interval=timedelta(seconds=60),
                    timeout=(5, 15),
                ),
            )
            try:
                provider.refresh(force=True)
                assert adapter.call_count == 1
                assert provider._timeout == (5, 15)
            finally:
                provider.shutdown()

    def test_refresh_timeout_passed_to_session_get(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Verify that the timeout kwarg is actually forwarded to Session.get."""
        captured_kwargs: dict[str, Any] = {}
        original_get = Session.get

        def patched_get(self: Any, url: Any, **kwargs: Any) -> Any:
            captured_kwargs.update(kwargs)
            return original_get(self, url, **kwargs)

        request_mocker = requests_mock_module.Mocker()
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            json={'variables': {}},
        )
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=False,
                    polling_interval=timedelta(seconds=60),
                    timeout=(3, 7),
                ),
            )
            try:
                monkeypatch.setattr(Session, 'get', patched_get)
                provider.refresh(force=True)
                assert captured_kwargs['timeout'] == (3, 7)
            finally:
                provider.shutdown()

    def test_blocking_first_resolve_uses_timeout(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The first-resolve blocking path should also use the timeout."""
        captured_kwargs: dict[str, Any] = {}
        original_get = Session.get

        def patched_get(self: Any, url: Any, **kwargs: Any) -> Any:
            captured_kwargs.update(kwargs)
            return original_get(self, url, **kwargs)

        request_mocker = requests_mock_module.Mocker()
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            json={'variables': {}},
        )
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=True,
                    polling_interval=timedelta(seconds=60),
                    timeout=(2, 5),
                ),
            )
            try:
                monkeypatch.setattr(Session, 'get', patched_get)
                # get_serialized_value triggers blocking refresh on first call
                provider.get_serialized_value('some_var')
                assert captured_kwargs['timeout'] == (2, 5)
            finally:
                provider.shutdown()


@pytest.mark.filterwarnings('ignore::pytest.PytestUnhandledThreadExceptionWarning')
class TestLogfireRemoteVariableProviderErrors:
    def test_handles_unexpected_response(self) -> None:
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            status_code=500,
            json={'error': 'Internal Server Error'},
        )
        with warnings.catch_warnings(), request_mocker:
            warnings.simplefilter('ignore', RuntimeWarning)
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=True,
                    polling_interval=timedelta(seconds=60),
                ),
            )
            try:
                # The mock returns an error, so config should not be set
                result = provider.get_serialized_value('test_var')
                assert result.reason == 'missing_config'
            finally:
                provider.shutdown()

    def test_handles_validation_error(self) -> None:
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            json={'invalid_field': 'this is not valid VariablesConfig data'},
        )
        with warnings.catch_warnings(), request_mocker:
            warnings.simplefilter('ignore', RuntimeWarning)
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=True,
                    polling_interval=timedelta(seconds=60),
                ),
            )
            try:
                # The mock returns invalid data, so validation error happens
                result = provider.get_serialized_value('test_var')
                assert result.reason == 'missing_config'
            finally:
                provider.shutdown()

    def _provider_with_mock_logfire(
        self, request_mocker: requests_mock_module.Mocker
    ) -> tuple[LogfireRemoteVariableProvider, unittest.mock.MagicMock]:
        """Create an unstarted provider with a mocked logfire instance for log-level assertions."""
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
        provider = LogfireRemoteVariableProvider(
            base_url=REMOTE_BASE_URL,
            token=REMOTE_TOKEN,
            options=VariablesOptions(
                block_before_first_resolve=False,
                polling_interval=timedelta(seconds=60),
            ),
        )
        mock_logfire = unittest.mock.MagicMock(spec=logfire.Logfire)
        provider._logfire = mock_logfire
        return provider, mock_logfire

    def test_transient_failure_with_cached_config_logs_warning(self) -> None:
        """A transient failure after a successful fetch logs a warning, not an error.

        Stale values keep being served and the next poll retries, so a single 503/timeout
        must not produce an error-level exception record.
        """
        request_mocker = requests_mock_module.Mocker()
        with request_mocker:
            provider, mock_logfire = self._provider_with_mock_logfire(request_mocker)
            try:
                provider.refresh(force=True)
                assert provider._config is not None

                request_mocker.get(
                    'http://localhost:8000/v1/variables/', status_code=503, text='upstream connect error'
                )
                provider.refresh(force=True)

                mock_logfire.warn.assert_called_once()
                assert mock_logfire.warn.call_args[1]['message'] == 'Error retrieving variables'
                # The exception isn't recorded on the span (that would count towards error rates),
                # so the type has to be carried as a plain attribute instead.
                assert '_exc_info' not in mock_logfire.warn.call_args[1]
                assert mock_logfire.warn.call_args[1]['error_type'] == 'UnexpectedResponse'
                mock_logfire.error.assert_not_called()
                assert provider._config is not None
            finally:
                provider.shutdown()

    def test_transient_failure_escalates_after_consecutive_failures(self) -> None:
        """Sustained transient failures escalate to error level once the threshold is reached."""
        request_mocker = requests_mock_module.Mocker()
        with request_mocker:
            provider, mock_logfire = self._provider_with_mock_logfire(request_mocker)
            try:
                provider.refresh(force=True)
                assert provider._config is not None

                request_mocker.get('http://localhost:8000/v1/variables/', status_code=503, text='unavailable')
                for _ in range(_CONSECUTIVE_FAILURES_BEFORE_ERROR - 1):
                    provider.refresh(force=True)
                assert mock_logfire.warn.call_count == _CONSECUTIVE_FAILURES_BEFORE_ERROR - 1
                mock_logfire.error.assert_not_called()

                provider.refresh(force=True)
                mock_logfire.error.assert_called_once()
                assert mock_logfire.error.call_args[1]['message'] == 'Error retrieving variables'
            finally:
                provider.shutdown()

    def test_auth_failure_logs_error_despite_cached_config(self) -> None:
        """A 401/403 is a misconfiguration that won't self-heal, so it logs an error immediately."""
        request_mocker = requests_mock_module.Mocker()
        with request_mocker:
            provider, mock_logfire = self._provider_with_mock_logfire(request_mocker)
            try:
                provider.refresh(force=True)
                assert provider._config is not None

                request_mocker.get(
                    'http://localhost:8000/v1/variables/',
                    status_code=401,
                    json={'detail': 'Could not validate credentials'},
                )
                provider.refresh(force=True)

                mock_logfire.error.assert_called_once()
                mock_logfire.warn.assert_not_called()
            finally:
                provider.shutdown()

    def test_transient_failure_warns_without_logfire_instance(self) -> None:
        """With no logfire instance bound, transient failures fall back to a RuntimeWarning."""
        from requests.exceptions import ConnectionError as RequestsConnectionError

        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=False,
                    polling_interval=timedelta(seconds=60),
                ),
            )
            try:
                provider.refresh(force=True)
                assert provider._config is not None

                request_mocker.get('http://localhost:8000/v1/variables/', exc=RequestsConnectionError('boom'))
                with pytest.warns(RuntimeWarning, match='Error retrieving variables'):
                    provider.refresh(force=True)
                assert provider._consecutive_refresh_failures == 1
            finally:
                provider.shutdown()

    def test_transient_failure_without_cached_config_logs_error(self) -> None:
        """A failure before any config has been fetched logs an error: the app runs on code defaults."""
        request_mocker = requests_mock_module.Mocker()
        with request_mocker:
            provider, mock_logfire = self._provider_with_mock_logfire(request_mocker)
            try:
                request_mocker.get('http://localhost:8000/v1/variables/', status_code=503, text='unavailable')
                provider.refresh(force=True)

                mock_logfire.error.assert_called_once()
                mock_logfire.warn.assert_not_called()
            finally:
                provider.shutdown()

    def test_successful_refresh_resets_failure_counter(self) -> None:
        """A successful fetch resets the consecutive-failure counter, so later blips warn again."""
        request_mocker = requests_mock_module.Mocker()
        with request_mocker:
            provider, mock_logfire = self._provider_with_mock_logfire(request_mocker)
            try:
                provider.refresh(force=True)
                assert provider._config is not None

                request_mocker.get('http://localhost:8000/v1/variables/', status_code=503, text='unavailable')
                for _ in range(_CONSECUTIVE_FAILURES_BEFORE_ERROR - 1):
                    provider.refresh(force=True)
                assert provider._consecutive_refresh_failures == _CONSECUTIVE_FAILURES_BEFORE_ERROR - 1

                # Recover, then fail once more: the counter restarted, so this is a warning again
                request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
                provider.refresh(force=True)
                assert provider._consecutive_refresh_failures == 0

                request_mocker.get('http://localhost:8000/v1/variables/', status_code=503, text='unavailable')
                provider.refresh(force=True)
                assert provider._consecutive_refresh_failures == 1
                mock_logfire.error.assert_not_called()
            finally:
                provider.shutdown()


# =============================================================================
# Test LogfireRemoteVariableProvider instrumentation suppression
# =============================================================================


class TestLogfireRemoteVariableProviderInstrumentation:
    """The provider's own API traffic must not show up in the user's telemetry."""

    @contextlib.contextmanager
    def _instrumented_mocker(self):
        """A `requests_mock` mocker with `logfire.instrument_requests()` applied on top of it.

        `requests_mock` patches `Session.send`, so it has to be started *before* instrumenting
        (and stopped after uninstrumenting), otherwise it replaces the instrumented method.
        """
        from opentelemetry.instrumentation.requests import RequestsInstrumentor

        with requests_mock_module.Mocker() as request_mocker:
            logfire.instrument_requests()
            try:
                yield request_mocker
            finally:
                RequestsInstrumentor().uninstrument()

    def test_api_requests_are_not_instrumented(self, exporter: TestExporter) -> None:
        """Users who instrument `requests` shouldn't get a span for every poll and write."""
        with self._instrumented_mocker() as request_mocker:
            request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
            request_mocker.post('http://localhost:8000/v1/variables/', json={'name': 'new_var'})
            request_mocker.put('http://localhost:8000/v1/variables/new_var/', json={'name': 'new_var'})
            request_mocker.delete('http://localhost:8000/v1/variables/new_var/', json={})
            request_mocker.get('http://localhost:8000/v1/variable-types/', json=[])

            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=False, polling_interval=timedelta(seconds=60)),
            )
            try:
                config = VariableConfig(
                    name='new_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"value"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                    description='Test variable',
                )
                provider.refresh(force=True)
                provider.create_variable(config)
                provider.update_variable('new_var', config)
                provider.delete_variable('new_var')
                provider.list_variable_types()
            finally:
                provider.shutdown()

        assert exporter.exported_spans_as_dict() == []

    def test_user_requests_are_still_instrumented(self, exporter: TestExporter) -> None:
        """Suppression is scoped to the provider's own requests, not left on for the caller."""
        with self._instrumented_mocker() as request_mocker:
            request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
            request_mocker.get('https://example.com/', text='hello')

            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=False, polling_interval=timedelta(seconds=60)),
            )
            try:
                provider.refresh(force=True)
                Session().get('https://example.com/')
            finally:
                provider.shutdown()

        span_urls = {span['attributes'].get('http.url') for span in exporter.exported_spans_as_dict()}
        assert span_urls == {'https://example.com/'}


# =============================================================================
# Test LogfireRemoteVariableProvider start() method
# =============================================================================


@pytest.mark.filterwarnings('ignore::pytest.PytestUnhandledThreadExceptionWarning')
class TestLogfireRemoteVariableProviderStart:
    """Tests for the start() method of LogfireRemoteVariableProvider."""

    def test_start_called_twice_is_noop(self) -> None:
        """Calling start() twice should be a no-op (early return)."""
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            json={'variables': {}},
        )
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=False,
                    polling_interval=timedelta(seconds=60),
                ),
            )
            try:
                # First start
                provider.start(None)
                assert provider._started is True
                worker_thread = provider._worker_thread

                # Second start should be a no-op
                provider.start(None)
                assert provider._worker_thread is worker_thread  # Same thread
            finally:
                provider.shutdown()

    def test_partial_start_failure_before_polling_closes_session(self, monkeypatch: pytest.MonkeyPatch) -> None:
        provider = LogfireRemoteVariableProvider(
            base_url=REMOTE_BASE_URL,
            token=REMOTE_TOKEN,
            options=VariablesOptions(
                block_before_first_resolve=False,
                polling_interval=timedelta(seconds=60),
            ),
        )
        session = provider._session
        close_session = unittest.mock.MagicMock(wraps=session.close)
        monkeypatch.setattr(provider, '_start_sse_listener', unittest.mock.MagicMock(side_effect=RuntimeError('boom')))
        monkeypatch.setattr(session, 'close', close_session)

        with pytest.raises(RuntimeError, match='boom'):
            provider.start(None)

        assert provider._worker_thread is None
        assert provider.get_evaluation_state() == 'fatal'
        assert provider._shutdown_complete.is_set()
        close_session.assert_called_once_with()

    @pytest.mark.parametrize('interrupted_at', ['lifecycle_lock', 'logfire_settings'])
    def test_interrupted_start_does_not_clean_up_before_claiming_startup(
        self, monkeypatch: pytest.MonkeyPatch, interrupted_at: str
    ) -> None:
        provider = LogfireRemoteVariableProvider(
            base_url=REMOTE_BASE_URL,
            token=REMOTE_TOKEN,
            options=VariablesOptions(block_before_first_resolve=False),
        )
        close_session = unittest.mock.MagicMock(wraps=provider._session.close)
        monkeypatch.setattr(provider._session, 'close', close_session)
        interrupt = KeyboardInterrupt('interrupted before startup')
        with monkeypatch.context() as interruption:
            if interrupted_at == 'lifecycle_lock':
                lock = unittest.mock.MagicMock()
                lock.__enter__.side_effect = [interrupt, None]
                interruption.setattr(provider, '_lifecycle_lock', lock)
            else:
                interruption.setattr(
                    logfire.DEFAULT_LOGFIRE_INSTANCE, 'with_settings', unittest.mock.Mock(side_effect=interrupt)
                )

            with pytest.raises(KeyboardInterrupt, match='interrupted before startup'):
                provider.start(logfire.DEFAULT_LOGFIRE_INSTANCE)

        assert not provider._started
        assert not provider._shutdown
        assert provider.get_evaluation_state() == 'not_ready'
        assert not provider._shutdown_complete.is_set()
        close_session.assert_not_called()
        provider.shutdown(timeout_millis=0)
        close_session.assert_called_once_with()

    @pytest.mark.timeout(3)
    def test_concurrent_shutdown_does_not_wait_for_failed_startup_cleanup(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        provider = LogfireRemoteVariableProvider(
            base_url=REMOTE_BASE_URL,
            token=REMOTE_TOKEN,
            options=VariablesOptions(block_before_first_resolve=False),
        )
        cleanup_started = threading.Event()
        allow_cleanup = threading.Event()
        startup_errors: list[BaseException] = []

        def blocking_join(timeout: float) -> None:
            cleanup_started.set()
            assert allow_cleanup.wait(timeout=1)

        def start() -> None:
            try:
                provider.start(None)
            except BaseException as exc:
                startup_errors.append(exc)

        sse = unittest.mock.MagicMock()
        sse.join.side_effect = blocking_join
        provider._sse_thread = sse
        close_session = unittest.mock.MagicMock(wraps=provider._session.close)
        starter = threading.Thread(target=start)
        shutdown = threading.Thread(target=provider.shutdown, kwargs={'timeout_millis': 0})
        monkeypatch.setattr(provider, '_start_sse_listener', lambda: None)
        monkeypatch.setattr(provider._session, 'close', close_session)
        monkeypatch.setattr(threading, 'Thread', unittest.mock.MagicMock(side_effect=RuntimeError('cannot start')))

        try:
            starter.start()
            assert cleanup_started.wait(timeout=1)
            shutdown.start()
            shutdown.join(timeout=0.5)
            assert not shutdown.is_alive(), 'A zero-budget shutdown must not wait for startup rollback'
            assert starter.is_alive()
            assert provider.get_evaluation_state() == 'fatal'
            assert not provider._shutdown_complete.is_set()
            close_session.assert_not_called()
        finally:
            allow_cleanup.set()
            starter.join(timeout=1)
            if shutdown.ident is not None:
                shutdown.join(timeout=1)

        assert not starter.is_alive()
        assert not shutdown.is_alive()
        assert len(startup_errors) == 1
        assert str(startup_errors[0]) == 'cannot start'
        assert provider.get_evaluation_state() == 'fatal'
        assert provider._shutdown_complete.is_set()
        close_session.assert_called_once_with()

    @pytest.mark.timeout(3)
    @pytest.mark.parametrize('cleanup_thread_fails', [False, True])
    def test_partial_start_failure_defers_session_close_while_request_owns_lock(
        self, monkeypatch: pytest.MonkeyPatch, cleanup_thread_fails: bool
    ) -> None:
        provider = LogfireRemoteVariableProvider(
            base_url=REMOTE_BASE_URL,
            token=REMOTE_TOKEN,
            options=VariablesOptions(
                block_before_first_resolve=False,
                polling_interval=timedelta(seconds=60),
                timeout=(0.01, 0.01),
            ),
        )
        close_session = unittest.mock.MagicMock(wraps=provider._session.close)
        monkeypatch.setattr(provider, '_start_sse_listener', unittest.mock.MagicMock(side_effect=RuntimeError('boom')))
        monkeypatch.setattr(provider._session, 'close', close_session)
        if cleanup_thread_fails:
            monkeypatch.setattr(
                threading, 'Thread', unittest.mock.MagicMock(side_effect=RuntimeError('no cleanup threads'))
            )
        provider._session_lock.acquire()

        try:
            with pytest.raises(RuntimeError, match='boom'):
                provider.start(None)
            assert not provider._shutdown_complete.is_set()
            close_session.assert_not_called()
        finally:
            provider._session_lock.release()
        if cleanup_thread_fails:
            provider.shutdown(timeout_millis=0)
        assert provider._shutdown_complete.wait(timeout=1)
        close_session.assert_called_once_with()

    def test_partial_start_failure_still_cleans_up_when_threads_cannot_join(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        provider = LogfireRemoteVariableProvider(
            base_url=REMOTE_BASE_URL,
            token=REMOTE_TOKEN,
            options=VariablesOptions(block_before_first_resolve=False),
        )
        worker = unittest.mock.MagicMock()
        worker.start.side_effect = RuntimeError('cannot start')
        worker.join.side_effect = RuntimeError('not started')
        sse = unittest.mock.MagicMock()
        sse.join.side_effect = RuntimeError('cannot join')
        provider._sse_thread = sse
        monkeypatch.setattr(provider, '_start_sse_listener', lambda: None)

        def new_thread(**kwargs: Any) -> Any:
            return worker

        monkeypatch.setattr(threading, 'Thread', new_thread)
        with pytest.raises(RuntimeError, match='cannot start'):
            provider.start(None)
        assert provider._shutdown_complete.is_set()
        assert provider.get_evaluation_state() == 'fatal'

    def test_start_with_logfire_instance(self, config_kwargs: dict[str, Any]) -> None:
        """start() with a logfire instance should set up error logging via logfire."""
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            json={'variables': {}},
        )
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=False,
                    polling_interval=timedelta(seconds=60),
                ),
            )
            try:
                # Create a logfire instance
                lf = logfire.configure(**config_kwargs)

                # Start with the logfire instance
                provider.start(lf)

                # Verify logfire instance is set
                assert provider._logfire is not None
                assert provider._started is True
            finally:
                provider.shutdown()

    def test_error_logged_via_logfire_when_instrumented(self, config_kwargs: dict[str, Any]) -> None:
        """When started with a logfire instance, _log_error should call logfire.error()."""
        from unittest.mock import MagicMock

        request_mocker = requests_mock_module.Mocker()
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            json={'variables': {}},
        )
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=False,
                    polling_interval=timedelta(seconds=60),
                ),
            )
            try:
                # Create a logfire instance and start the provider
                lf = logfire.configure(**config_kwargs)
                provider.start(lf)

                # Mock the logfire error method
                mock_error = MagicMock()
                provider._logfire.error = mock_error  # type: ignore

                # Directly call _log_error to test the logfire.error path
                test_exc = ValueError('Test error')
                provider._log_error('Test message', test_exc)

                # Verify logfire.error was called
                mock_error.assert_called_once()
                call_args = mock_error.call_args
                assert call_args[0][0] == '{message}: {error}'
                assert call_args[1]['message'] == 'Test message'
                assert call_args[1]['error'] == 'Test error'
                assert call_args[1]['_exc_info'] is test_exc
            finally:
                provider.shutdown()

    def test_refresh_skips_when_recently_fetched(self) -> None:
        """refresh() should skip if we've fetched recently and force=False."""
        request_mocker = requests_mock_module.Mocker()
        adapter = request_mocker.get(
            'http://localhost:8000/v1/variables/',
            json={'variables': {}},
        )
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=False,
                    polling_interval=timedelta(seconds=60),  # Long polling interval
                ),
            )
            try:
                assert adapter.call_count == 0
                provider.start(None)
                # Starting should result in a call in a background thread, so we need to wait for it
                start_time = time.time()
                while adapter.call_count < 1:
                    if time.time() - start_time > 5:  # pragma: no cover
                        raise AssertionError(f'Timed out waiting for call_count to reach 1, got {adapter.call_count}')
                    # Need the below or it can be flaky
                    time.sleep(0.01)  # pragma: no cover
                assert adapter.call_count == 1

                # First refresh should make a request
                provider.refresh(force=True)
                assert adapter.call_count == 2

                # Second refresh without force should skip (recently fetched)
                provider.refresh(force=False)
                assert adapter.call_count == 2  # No additional request

                # Third refresh with force should make a request
                provider.refresh(force=True)
                assert adapter.call_count == 3
            finally:
                provider.shutdown()


# =============================================================================
# Test API Key Support
# =============================================================================


@pytest.mark.filterwarnings('ignore::pytest.PytestUnhandledThreadExceptionWarning')
class TestApiKeySupport:
    def test_api_key_region_configures_provider_base_url(self, config_kwargs: dict[str, Any]) -> None:
        config_kwargs.update(api_key=REGION_API_KEY, variables=VariablesOptions())

        with unittest.mock.patch.object(LogfireRemoteVariableProvider, 'start'):
            logfire.configure(**config_kwargs)
            provider = logfire.DEFAULT_LOGFIRE_INSTANCE.config.get_variable_provider()

            assert isinstance(provider, LogfireRemoteVariableProvider)
            assert provider._base_url == 'https://logfire-eu.pydantic.info'

    def test_api_key_in_config(self) -> None:
        """Test that api_key can be passed to LogfireRemoteVariableProvider."""
        api_key = 'test_api_key_12345'
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            json={
                'variables': {
                    'test_var': {
                        'name': 'test_var',
                        'labels': {
                            'default': {
                                'version': 1,
                                'serialized_value': '"api_key_value"',
                                'description': None,
                            }
                        },
                        'rollout': {'labels': {'default': 1.0}},
                        'overrides': [],
                        'json_schema': {'type': 'string'},
                    }
                }
            },
        )
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url='http://localhost:8000/',
                token=api_key,
                options=VariablesOptions(
                    block_before_first_resolve=True,
                    polling_interval=timedelta(seconds=60),
                ),
            )
            try:
                result = provider.get_serialized_value('test_var')
                assert result.value == '"api_key_value"'
                assert result.label == 'default'
                # Verify that the api_key was used in the request header
                assert request_mocker.last_request is not None
                assert request_mocker.last_request.headers['Authorization'] == f'bearer {api_key}'
            finally:
                provider.shutdown()

    def test_api_key_from_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Test that api_key can be loaded from LOGFIRE_API_KEY environment variable."""
        from logfire._internal.config_params import ParamManager

        api_key = 'env_api_key_67890'
        monkeypatch.setenv('LOGFIRE_API_KEY', api_key)

        param_manager = ParamManager.create()
        loaded_key = param_manager.load_param('api_key')
        assert loaded_key == api_key


# =============================================================================
# Test Variable
# =============================================================================


class TestFeatureFlag:
    @pytest.fixture
    def feature_flags_config(self) -> VariablesConfig:
        return VariablesConfig(
            variables={
                'new_checkout': VariableConfig(
                    name='new_checkout',
                    labels={
                        'enabled': LabeledValue(version=3, serialized_value='true'),
                        'disabled': LabeledValue(version=2, serialized_value='false'),
                    },
                    rollout=Rollout(labels={'enabled': 0.9, 'disabled': 0.1}),
                    overrides=[
                        RolloutOverride(
                            conditions=[ValueEquals(attribute='plan', value='free')],
                            rollout=Rollout(labels={'enabled': 0.5, 'disabled': 0.5}),
                        )
                    ],
                )
            }
        )

    def test_code_default_and_override(self, config_kwargs: dict[str, Any]):
        config_kwargs['variables'] = LocalVariablesOptions(config=VariablesConfig(variables={}))
        logfire.configure(**config_kwargs)
        flag = create_flag('new_checkout', default=False, description='Enable the redesigned checkout.')

        # The provider has loaded configuration without this flag, so a typo in its name shows up.
        assert flag.value() is False
        missing = flag.details()
        assert (missing.reason, missing.error_code) == ('error', 'flag_not_found')
        assert missing.error_message == "Feature flag 'new_checkout' is not configured in Logfire."
        with flag.override(True):
            assert flag.value() is True
            assert flag.details().reason == 'context_override'

    def test_invalid_managed_value_keeps_boolean_contract(self, config_kwargs: dict[str, Any]):
        config = VariablesConfig(
            variables={
                'new_checkout': VariableConfig(
                    name='new_checkout',
                    labels={'invalid': LabeledValue(version=1, serialized_value='null')},
                    rollout=Rollout(labels={'invalid': 1.0}),
                    overrides=[],
                )
            }
        )
        config_kwargs['variables'] = LocalVariablesOptions(config=config)
        logfire.configure(**config_kwargs)
        flag = create_flag('new_checkout', default=False)

        with pytest.warns(RuntimeWarning, match='value failed validation'):
            details = flag.details(targeting_key='user-123')

        assert details.value is False
        assert details.reason == 'error'
        assert details.error_code == 'type_mismatch'
        assert details.error_message == 'Configured value did not match the declared flag type: value (bool_type).'

    def test_evaluate_with_feature_context(self, config_kwargs: dict[str, Any], feature_flags_config: VariablesConfig):
        config_kwargs['variables'] = LocalVariablesOptions(config=feature_flags_config)
        logfire.configure(**config_kwargs)
        flag = create_flag('new_checkout', default=False)

        with feature_context('user-123', attributes={'plan': 'free', 'region': 'us'}):
            details = flag.details()
            assert details.value is False
            assert details.variant == 'disabled'

            # Invocation attributes take precedence over request-local attributes.
            assert flag.value(attributes={'plan': 'team'}) is True

            with feature_context('user-456', attributes={'region': 'eu'}):
                assert flag.value() is True

            # Leaving the nested context restores the outer key and attributes.
            assert flag.value() is False

        # Leaving the outer context restores the base rollout and does not retain plan='free'.
        assert flag.details(targeting_key='user-123').variant == 'enabled'

    @pytest.mark.anyio
    async def test_feature_context_is_isolated_between_tasks(self, config_kwargs: dict[str, Any]):
        config = VariablesConfig(
            variables={
                'new_checkout': VariableConfig(
                    name='new_checkout',
                    labels={
                        'enabled': LabeledValue(version=1, serialized_value='true'),
                        'disabled': LabeledValue(version=1, serialized_value='false'),
                    },
                    rollout=Rollout(labels={'disabled': 1.0}),
                    overrides=[
                        RolloutOverride(
                            conditions=[ValueEquals(attribute='plan', value='team')],
                            rollout=Rollout(labels={'enabled': 1.0}),
                        )
                    ],
                )
            }
        )
        config_kwargs['variables'] = LocalVariablesOptions(config=config)
        logfire.configure(**config_kwargs)
        flag = create_flag('new_checkout', default=False)

        async def evaluate(targeting_key: str, plan: str) -> tuple[bool, str | None]:
            with feature_context(targeting_key, attributes={'plan': plan}):
                await asyncio.sleep(0)
                details = flag.details()
                return details.value, details.variant

        team, free = await asyncio.gather(evaluate('team-user', 'team'), evaluate('free-user', 'free'))

        assert team == (True, 'enabled')
        assert free == (False, 'disabled')

    def test_evaluation_and_declaration_telemetry(
        self,
        config_kwargs: dict[str, Any],
        feature_flags_config: VariablesConfig,
        exporter: TestExporter,
    ):
        feature_flags_config.variables['new_checkout'].overrides[0].rollout = Rollout(labels={'disabled': 1.0})
        config_kwargs['variables'] = LocalVariablesOptions(config=feature_flags_config, instrument=True)
        logfire.configure(**config_kwargs)
        flag = create_flag('new_checkout', default=False, description='Enable the redesigned checkout.')
        exporter.clear()

        with feature_context('user-123', attributes={'plan': 'free'}):
            details = flag.details()

        evaluation_span = next(
            span
            for span in exporter.exported_spans
            if span.name == 'feature_flag.evaluation'
            and (span.attributes or {}).get('logfire.span_type') != 'pending_span'
        )
        attrs = dict(evaluation_span.attributes or {})
        assert attrs['feature_flag.key'] == 'new_checkout'
        assert attrs['feature_flag.provider.name'] == 'logfire'
        assert attrs['feature_flag.result.value'] is False
        assert attrs['feature_flag.result.variant'] == 'disabled'
        assert attrs['feature_flag.result.reason'] == 'targeting_match'
        assert attrs['logfire.feature_flag.resolution_reason'] == 'resolved'
        assert attrs['logfire.feature_flag.value_version'] == 2
        assert 'feature_flag.version' not in attrs
        assert 'error.type' not in attrs
        assert 'targeting_key' not in attrs
        assert 'attributes' not in attrs
        assert details.value is False

        declaration_span = next(
            span
            for span in exporter.exported_spans
            if span.name == 'Declare variable new_checkout'
            and (span.attributes or {}).get('logfire.span_type') != 'pending_span'
        )
        declaration_attrs = dict(declaration_span.attributes or {})
        assert declaration_attrs['logfire.variable.kind'] == 'feature_flag'
        assert declaration_attrs['logfire.variable.schema'] == '{"type":"boolean"}'
        assert declaration_attrs['logfire.variable.code_default'] == 'false'

    def test_explicit_targeting_key_takes_precedence(
        self,
        config_kwargs: dict[str, Any],
        feature_flags_config: VariablesConfig,
    ):
        config_kwargs['variables'] = LocalVariablesOptions(config=feature_flags_config)
        logfire.configure(**config_kwargs)
        flag = create_flag('new_checkout', default=False)

        with feature_context('user-12'):
            details = flag.details(targeting_key='user-123')

        config = feature_flags_config.variables['new_checkout']
        assert config.resolve_label('user-12') == 'disabled'
        expected_label = config.resolve_label('user-123')
        assert expected_label == 'enabled'
        assert details.variant == expected_label

    def test_validates_default_name_and_duplicate(self, config_kwargs: dict[str, Any]):
        logfire.configure(**config_kwargs)

        with pytest.raises(ValidationError):
            create_flag('new_checkout', type=bool, default=cast(Any, 'false'))
        with pytest.raises(ValueError, match='Invalid variable name'):
            create_flag('new_checkout\n', default=False)

        create_flag('duplicate', default=False)
        with pytest.raises(ValueError, match='already been registered'):
            create_flag('duplicate', default=cast(Any, 'false'))

    def test_shares_the_variable_registry(self, config_kwargs: dict[str, Any]):
        logfire.configure(**config_kwargs)
        flag = create_flag('new_checkout', default=False)

        registered = logfire.variables_get()
        assert len(registered) == 1
        assert registered[0].name == flag.name
        assert registered[0] is not flag  # The managed variable is a private compatibility adapter.
        with pytest.raises(ValueError, match='already been registered'):
            logfire.var('new_checkout', default=False)

    def test_registry_adapter_preserves_explicit_label_selection(
        self,
        config_kwargs: dict[str, Any],
        feature_flags_config: VariablesConfig,
    ):
        config_kwargs['variables'] = LocalVariablesOptions(config=feature_flags_config)
        logfire.configure(**config_kwargs)
        create_flag('new_checkout', default=False)

        registered = logfire.variables_get()
        assert len(registered) == 1
        provider = logfire.DEFAULT_LOGFIRE_INSTANCE.config.get_variable_provider()
        with (
            warnings.catch_warnings(record=True) as caught,
            unittest.mock.patch.object(
                provider,
                'get_serialized_value_for_label',
                wraps=provider.get_serialized_value_for_label,
            ) as get_serialized_value_for_label,
        ):
            warnings.simplefilter('always')
            result = cast(Variable[Any], registered[0]).get(label='disabled')
            assert result.value is False
            assert result.label == 'disabled'
        assert caught == []
        get_serialized_value_for_label.assert_called_once_with('new_checkout', 'disabled')

        with pytest.warns(RuntimeWarning, match='no stable targeting key'):
            assert isinstance(cast(Variable[Any], registered[0]).get(label='missing').value, bool)

    def test_warns_when_percentage_rollout_has_no_stable_targeting_key(self, config_kwargs: dict[str, Any]):
        config = VariablesConfig(
            variables={
                'new_checkout': VariableConfig(
                    name='new_checkout',
                    labels={'enabled': LabeledValue(version=1, serialized_value='true')},
                    rollout=Rollout(labels={'enabled': 0.5}),
                    overrides=[],
                )
            }
        )
        config_kwargs['variables'] = LocalVariablesOptions(config=config)
        logfire.configure(**config_kwargs)
        flag = create_flag('new_checkout', default=False)

        with pytest.warns(RuntimeWarning, match='no stable targeting key'):
            flag.value()
        with logfire.span('request'), pytest.warns(RuntimeWarning, match='no stable targeting key'):
            flag.value()
        with warnings.catch_warnings():
            warnings.simplefilter('error')
            assert isinstance(flag.value(), bool)
            flag.value(targeting_key='user-123')
            with feature_context('user-456'):
                flag.value()

    def test_baggage_targets_feature_flags_and_explicit_attributes_win(
        self, config_kwargs: dict[str, Any], feature_flags_config: VariablesConfig
    ):
        config_kwargs['variables'] = LocalVariablesOptions(config=feature_flags_config)
        logfire.configure(**config_kwargs)
        flag = create_flag('new_checkout', default=False)

        # user-123 resolves differently for the base rollout and the free-plan override.
        assert flag.details(targeting_key='user-123').variant == 'enabled'
        with logfire.set_baggage(plan='free'):
            # Baggage set higher up the call stack in this service targets the flag.
            assert flag.details(targeting_key='user-123').variant == 'disabled'
            # An attribute passed explicitly takes precedence over baggage.
            assert flag.details(targeting_key='user-123', attributes={'plan': 'team'}).variant == 'enabled'
            with feature_context('user-123', attributes={'plan': 'team'}):
                assert flag.details().variant == 'enabled'

    def test_baggage_can_be_excluded_from_feature_flag_targeting(
        self, config_kwargs: dict[str, Any], feature_flags_config: VariablesConfig
    ):
        config_kwargs['variables'] = LocalVariablesOptions(
            config=feature_flags_config, include_baggage_in_context=False
        )
        logfire.configure(**config_kwargs)
        flag = create_flag('new_checkout', default=False)

        with logfire.set_baggage(plan='free'):
            assert flag.details(targeting_key='user-123').variant == 'enabled'

    def test_resource_attributes_can_be_excluded_from_feature_flag_targeting(
        self,
        config_kwargs: dict[str, Any],
        feature_flags_config: VariablesConfig,
        monkeypatch: pytest.MonkeyPatch,
    ):
        monkeypatch.setenv('OTEL_RESOURCE_ATTRIBUTES', 'plan=free')
        config_kwargs['variables'] = LocalVariablesOptions(
            config=feature_flags_config,
            include_resource_attributes_in_context=False,
        )
        logfire.configure(**config_kwargs)
        flag = create_flag('new_checkout', default=False)

        # The resource attribute would select the free-plan override if the opt-out were ignored.
        assert flag.details(targeting_key='user-123').variant == 'enabled'
        assert flag.details(targeting_key='user-123', attributes={'plan': 'free'}).variant == 'disabled'


class TestVariable:
    @pytest.fixture
    def variables_config(self) -> VariablesConfig:
        return VariablesConfig(
            variables={
                'string_var': VariableConfig(
                    name='string_var',
                    labels={
                        'default': LabeledValue(version=1, serialized_value='"hello"'),
                        'alt': LabeledValue(version=1, serialized_value='"world"'),
                    },
                    rollout=Rollout(labels={'default': 1.0}),
                    overrides=[
                        RolloutOverride(
                            conditions=[ValueEquals(attribute='use_alt', value=True)],
                            rollout=Rollout(labels={'alt': 1.0}),
                        ),
                    ],
                ),
                'int_var': VariableConfig(
                    name='int_var',
                    labels={'default': LabeledValue(version=1, serialized_value='42')},
                    rollout=Rollout(labels={'default': 1.0}),
                    overrides=[],
                ),
                'model_var': VariableConfig(
                    name='model_var',
                    labels={
                        'default': LabeledValue(
                            version=1,
                            serialized_value='{"name": "test", "value": 123}',
                        )
                    },
                    rollout=Rollout(labels={'default': 1.0}),
                    overrides=[],
                ),
                'invalid_var': VariableConfig(
                    name='invalid_var',
                    labels={'default': LabeledValue(version=1, serialized_value='"not_an_int"')},
                    rollout=Rollout(labels={'default': 1.0}),
                    overrides=[],
                ),
            }
        )

    def test_get_string_variable(self, config_kwargs: dict[str, Any], variables_config: VariablesConfig):
        config_kwargs['variables'] = LocalVariablesOptions(config=variables_config)
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='string_var', default='default_value', type=str)
        details = var.get()
        assert details.value == 'hello'

    def test_get_int_variable(self, config_kwargs: dict[str, Any], variables_config: VariablesConfig):
        config_kwargs['variables'] = LocalVariablesOptions(config=variables_config)
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='int_var', default=0, type=int)
        details = var.get()
        assert details.value == 42

    def test_get_model_variable(self, config_kwargs: dict[str, Any], variables_config: VariablesConfig):
        class MyModel(BaseModel):
            name: str
            value: int

        config_kwargs['variables'] = LocalVariablesOptions(config=variables_config)
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='model_var', default=MyModel(name='default', value=0), type=MyModel)
        details = var.get()
        assert details.value.name == 'test'
        assert details.value.value == 123

    def test_get_with_attributes(self, config_kwargs: dict[str, Any], variables_config: VariablesConfig):
        config_kwargs['variables'] = LocalVariablesOptions(config=variables_config)
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='string_var', default='default_value', type=str)

        # Without override condition
        assert var.get().value == 'hello'

        # With override condition
        assert var.get(attributes={'use_alt': True}).value == 'world'

    def test_get_details(self, config_kwargs: dict[str, Any], variables_config: VariablesConfig):
        config_kwargs['variables'] = LocalVariablesOptions(config=variables_config)
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='string_var', default='default_value', type=str)
        details = var.get()
        assert details.value == 'hello'
        assert details.label == 'default'
        assert details.exception is None

    def test_get_details_with_validation_error(self, config_kwargs: dict[str, Any], variables_config: VariablesConfig):
        config_kwargs['variables'] = LocalVariablesOptions(config=variables_config)
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='invalid_var', default=999, type=int)
        with pytest.warns(RuntimeWarning, match='value failed validation'):
            details = var.get()
        # Falls back to default when validation fails
        assert details.value == 999
        assert details.exception is not None
        assert details.reason == 'validation_error'
        assert details.label == 'default'
        assert details.version == 1

    def test_get_uses_default_when_no_config(self, config_kwargs: dict[str, Any]):
        config_kwargs['variables'] = LocalVariablesOptions(config=VariablesConfig(variables={}))
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='unconfigured', default='my_default', type=str)
        result = var.get()
        assert result.value == 'my_default'
        assert result.reason == 'code_default'

    def test_invalid_code_default_reports_validation_error_on_every_resolve(self, config_kwargs: dict[str, Any]):
        """Invalid sentinel defaults must report validation failures so upgrade guidance matches repeated resolves."""
        config_kwargs['variables'] = LocalVariablesOptions(config=VariablesConfig(variables={}))
        lf = logfire.configure(**config_kwargs)

        class Settings(BaseModel):
            retries: int = Field(gt=0)

        default = Settings.model_construct(retries=0)
        var = lf.var(name='invalid_code_default', default=default, type=Settings)

        for _attempt in range(2):
            with pytest.warns(RuntimeWarning, match='value failed validation'):
                result = var.get()
            assert result.value is default
            assert result.reason == 'validation_error'
            assert isinstance(result.exception, ValidationError)

    def test_get_calls_function_default_once_when_no_config(self, config_kwargs: dict[str, Any]):
        config_kwargs['variables'] = LocalVariablesOptions(config=VariablesConfig(variables={}))
        lf = logfire.configure(**config_kwargs)
        calls = 0

        def default(targeting_key: str | None, attributes: Mapping[str, Any] | None) -> str:
            nonlocal calls
            calls += 1
            return 'my_default'

        var = lf.var(name='unconfigured', default=default, type=str)
        result = var.get()
        assert result.value == 'my_default'
        assert result.reason == 'code_default'
        assert calls == 1

    def test_get_preserves_metadata_with_deserialization_type_error(self, config_kwargs: dict[str, Any]):
        class TypeErrorModel(BaseModel):
            value: int

            @field_validator('value')
            @classmethod
            def fail_for_one(cls, value: int) -> int:
                if value == 1:
                    raise TypeError('validator exploded')
                return value

        config_kwargs['variables'] = LocalVariablesOptions(
            config=VariablesConfig(
                variables={
                    'type_error_var': VariableConfig(
                        name='type_error_var',
                        labels={'default': LabeledValue(version=1, serialized_value='{"value": 1}')},
                        rollout=Rollout(labels={'default': 1.0}),
                        overrides=[],
                    )
                }
            )
        )
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='type_error_var', default=TypeErrorModel(value=0), type=TypeErrorModel)
        with pytest.warns(RuntimeWarning, match='value failed validation'):
            result = var.get()
        assert result.value == TypeErrorModel(value=0)
        assert isinstance(result.exception, TypeError)
        # A validator raising TypeError is still a deserialization failure, so the reason
        # matches the "value failed validation" warning (rather than splitting on whether
        # pydantic wrapped the error into a ValidationError).
        assert result.reason == 'validation_error'
        assert result.label == 'default'
        assert result.version == 1

    def test_get_preserves_provider_exception_when_using_code_default(
        self, config_kwargs: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ):
        config_kwargs['variables'] = LocalVariablesOptions(config=VariablesConfig(variables={}))
        lf = logfire.configure(**config_kwargs)
        provider_error = RuntimeError('missing')

        def missing_get(
            variable_name: str, targeting_key: str | None = None, attributes: Mapping[str, Any] | None = None
        ) -> ResolvedVariable[str | None]:
            return ResolvedVariable(
                name=variable_name, value=None, exception=provider_error, reason='unrecognized_variable'
            )

        monkeypatch.setattr(lf.config._variable_provider, 'get_serialized_value', missing_get)

        var = lf.var(name='unconfigured', default='my_default', type=str)
        result = var.get()
        assert result.value == 'my_default'
        assert result.reason == 'code_default'
        assert result.exception is provider_error

    def test_get_warns_when_default_function_fails(
        self, config_kwargs: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ):
        config_kwargs['variables'] = LocalVariablesOptions(config=VariablesConfig(variables={}))
        lf = logfire.configure(**config_kwargs)
        provider_error = RuntimeError('missing')

        def failing_get(
            variable_name: str, targeting_key: str | None = None, attributes: Mapping[str, Any] | None = None
        ) -> ResolvedVariable[str | None]:
            raise provider_error

        def bad_default(targeting_key: str | None, attributes: Mapping[str, Any] | None) -> str:
            raise RuntimeError('default failed')

        monkeypatch.setattr(lf.config._variable_provider, 'get_serialized_value', failing_get)

        var = lf.var(name='unconfigured', default=bad_default, type=str)
        with pytest.warns(RuntimeWarning) as warnings:
            result = var.get()
        assert result.value is None
        assert result.reason == 'other_error'
        assert result.exception is provider_error
        messages = [str(warning.message) for warning in warnings]
        assert any('code default raised' in message and 'default failed' in message for message in messages)
        assert not any('returning None: missing' in message for message in messages)

    def test_get_warns_when_missing_config_default_function_fails(self, config_kwargs: dict[str, Any]):
        config_kwargs['variables'] = LocalVariablesOptions(config=VariablesConfig(variables={}))
        lf = logfire.configure(**config_kwargs)

        def bad_default(targeting_key: str | None, attributes: Mapping[str, Any] | None) -> str:
            raise RuntimeError('default failed')

        var = lf.var(name='unconfigured', default=bad_default, type=str)
        with pytest.warns(RuntimeWarning, match='code default raised'):
            result = var.get()
        assert result.value is None
        assert result.reason == 'other_error'
        assert isinstance(result.exception, RuntimeError)

    def test_get_calls_failing_default_once_on_validation_error(self, config_kwargs: dict[str, Any]):
        config_kwargs['variables'] = LocalVariablesOptions(
            config=VariablesConfig(
                variables={
                    'invalid_var': VariableConfig(
                        name='invalid_var',
                        labels={'default': LabeledValue(version=1, serialized_value='"bad"')},
                        rollout=Rollout(labels={'default': 1.0}),
                        overrides=[],
                    )
                }
            )
        )
        lf = logfire.configure(**config_kwargs)
        calls = 0

        def bad_default(targeting_key: str | None, attributes: Mapping[str, Any] | None) -> int:
            nonlocal calls
            calls += 1
            raise RuntimeError('default failed')

        var = lf.var(name='invalid_var', default=bad_default, type=int)
        with pytest.warns(RuntimeWarning) as warnings:
            result = var.get()

        assert calls == 1
        assert result.value is None
        assert result.reason == 'other_error'
        assert isinstance(result.exception, RuntimeError)
        messages = [str(warning.message) for warning in warnings]
        assert any('value failed validation' in message for message in messages)
        assert any('code default raised' in message and 'default failed' in message for message in messages)

    def test_override_context_manager(self, config_kwargs: dict[str, Any], variables_config: VariablesConfig):
        config_kwargs['variables'] = LocalVariablesOptions(config=variables_config)
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='string_var', default='default_value', type=str)

        assert var.get().value == 'hello'

        with var.override('overridden'):
            assert var.get().value == 'overridden'

        assert var.get().value == 'hello'

    def test_override_nested(self, config_kwargs: dict[str, Any], variables_config: VariablesConfig):
        config_kwargs['variables'] = LocalVariablesOptions(config=variables_config)
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='string_var', default='default_value', type=str)

        with var.override('outer'):
            assert var.get().value == 'outer'
            with var.override('inner'):
                assert var.get().value == 'inner'
            assert var.get().value == 'outer'

    def test_override_unserializable_value_returned_typed(
        self, config_kwargs: dict[str, Any], variables_config: VariablesConfig
    ):
        """Top-level overrides return the user's typed Python value, even when it isn't JSON-serializable.

        Regression for #1951 r3287492856 / r3289439477 — the SDK previously
        round-tripped overrides through `dump_json`/`validate_json`, silently
        dropping unserializable values back to the provider / code default
        and leaving callers unaware. Pre-#1951 behaviour was to return the
        typed object verbatim; this restores that for the no-composition
        case while still serializing when composition / template rendering
        needs a string.
        """
        config_kwargs['variables'] = LocalVariablesOptions(config=variables_config)
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='string_var', default='default_value', type=object)
        sentinel = object()
        with var.override(sentinel):
            result = var.get()
            assert result.value is sentinel
            assert result.reason == 'context_override'

    def test_override_with_function(self, config_kwargs: dict[str, Any], variables_config: VariablesConfig):
        config_kwargs['variables'] = LocalVariablesOptions(config=variables_config)
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='string_var', default='default_value', type=str)

        def resolve_fn(targeting_key: str | None, attributes: Mapping[str, Any] | None) -> str:
            if attributes and attributes.get('mode') == 'creative':
                return 'creative_value'
            return 'default_fn_value'

        with var.override(resolve_fn):
            assert var.get().value == 'default_fn_value'
            assert var.get(attributes={'mode': 'creative'}).value == 'creative_value'

    def test_default_as_function(self, config_kwargs: dict[str, Any]):
        config_kwargs['variables'] = LocalVariablesOptions(config=VariablesConfig(variables={}))
        lf = logfire.configure(**config_kwargs)

        def resolve_default(targeting_key: str | None, attributes: Mapping[str, Any] | None) -> str:
            if targeting_key:
                return f'default_for_{targeting_key}'
            return 'generic_default'

        var = lf.var(name='with_fn_default', default=resolve_default, type=str)
        assert var.get().value == 'generic_default'
        assert var.get(targeting_key='user123').value == 'default_for_user123'

    def test_refresh_sync(self, config_kwargs: dict[str, Any], variables_config: VariablesConfig):
        config_kwargs['variables'] = LocalVariablesOptions(config=variables_config)
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='string_var', default='default_value', type=str)
        var.refresh_sync()  # Should not raise

    @pytest.mark.anyio
    async def test_refresh_async(self, config_kwargs: dict[str, Any], variables_config: VariablesConfig):
        config_kwargs['variables'] = LocalVariablesOptions(config=variables_config)
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='string_var', default='default_value', type=str)
        await var.refresh()  # Should not raise

    def test_get_creates_span_when_instrumented(
        self, config_kwargs: dict[str, Any], variables_config: VariablesConfig, exporter: TestExporter
    ):
        """Test that var.get() creates a span when instrument=True."""
        config_kwargs['variables'] = LocalVariablesOptions(config=variables_config, instrument=True)
        logfire.configure(**config_kwargs)

        var = logfire.var(
            name='string_var', default='default_value', type=str, description='Controls the greeting shown to users.'
        )
        exporter.clear()  # Clear any spans from configure

        details = var.get()

        # Verify the variable was resolved correctly
        assert details.value == 'hello'
        assert details.label == 'default'

        # Verify a "Resolve variable string_var" span was created
        spans = exporter.exported_spans
        resolve_spans = [s for s in spans if s.name == 'Resolve variable string_var']
        assert len(resolve_spans) >= 1
        span = resolve_spans[-1]  # Get the most recent one
        # Verify span attributes
        attrs = dict(span.attributes or {})
        assert attrs.get('name') == 'string_var'
        # Value is JSON serialized for OTel-safe span attributes
        assert attrs.get('value') == '"hello"'
        assert attrs.get('label') == 'default'
        assert 'logfire.variable.declaration' not in attrs

        declaration_spans = [
            s
            for s in spans
            if s.name == 'Declare variable string_var'
            and (s.attributes or {}).get('logfire.span_type') != 'pending_span'
        ]
        completed_span_names = [
            s.name for s in spans if (s.attributes or {}).get('logfire.span_type') != 'pending_span'
        ]
        assert completed_span_names.index('Declare variable string_var') < completed_span_names.index(
            'Resolve variable string_var'
        )
        assert len({s.context.span_id for s in declaration_spans if s.context}) == 1
        declaration_attrs = dict(declaration_spans[0].attributes or {})
        assert declaration_attrs.get('logfire.variable.declaration') is True
        assert declaration_attrs.get('logfire.variable.declaration_version') == 1
        assert declaration_attrs.get('logfire.variable.name') == 'string_var'
        assert declaration_attrs.get('logfire.variable.description') == 'Controls the greeting shown to users.'
        assert declaration_attrs.get('logfire.variable.schema') == '{"type":"string"}'
        assert declaration_attrs.get('logfire.variable.schema_size_bytes') == 17
        assert declaration_attrs.get('logfire.variable.code_default') == '"default_value"'
        assert declaration_attrs.get('logfire.variable.code_default_size_bytes') == 15

        var.get()
        repeated_declarations = [
            s
            for s in exporter.exported_spans
            if s.name == 'Declare variable string_var'
            and (s.attributes or {}).get('logfire.span_type') != 'pending_span'
        ]
        assert len({s.context.span_id for s in repeated_declarations if s.context}) == 1

    def test_declaration_retries_after_unsampled_resolution(
        self,
        config_kwargs: dict[str, Any],
        variables_config: VariablesConfig,
        exporter: TestExporter,
    ):
        config_kwargs.update(
            variables=LocalVariablesOptions(config=variables_config, instrument=True),
            sampling=logfire.SamplingOptions(head=0),
        )
        logfire.configure(**config_kwargs)
        var = logfire.var(name='string_var', default='default_value', type=str)

        var.get()

        assert exporter.exported_spans == []
        assert var._declaration_span_pid is None

        config_kwargs.pop('sampling')
        logfire.configure(**config_kwargs)
        var.get()

        assert var._declaration_span_pid == os.getpid()
        declarations = [
            span
            for span in exporter.exported_spans
            if span.name == 'Declare variable string_var'
            and (span.attributes or {}).get('logfire.span_type') != 'pending_span'
        ]
        assert len({span.context.span_id for span in declarations if span.context}) == 1

    def test_declaration_retries_when_only_child_span_is_unsampled(
        self, config_kwargs: dict[str, Any], variables_config: VariablesConfig, exporter: TestExporter
    ):
        class DropDeclarationsSampler(Sampler):
            def should_sample(
                self,
                parent_context: Any,
                trace_id: int,
                name: str,
                kind: Any = None,
                attributes: Any = None,
                links: Any = None,
                trace_state: Any = None,
            ) -> SamplingResult:
                decision = Decision.DROP if name.startswith('Declare variable ') else Decision.RECORD_AND_SAMPLE
                return SamplingResult(decision)

            def get_description(self) -> str:
                return 'DropDeclarationsSampler'

        config_kwargs.update(
            variables=LocalVariablesOptions(config=variables_config, instrument=True),
            sampling=logfire.SamplingOptions(head=DropDeclarationsSampler()),
        )
        logfire.configure(**config_kwargs)
        var = logfire.var(name='string_var', default='default_value', type=str)

        var.get()

        assert var._declaration_span_pid is None
        assert not any(span.name == 'Declare variable string_var' for span in exporter.exported_spans)

        config_kwargs.pop('sampling')
        logfire.configure(**config_kwargs)
        var.get()

        declarations = [
            span
            for span in exporter.exported_spans
            if span.name == 'Declare variable string_var'
            and (span.attributes or {}).get('logfire.span_type') != 'pending_span'
        ]
        assert len({span.context.span_id for span in declarations if span.context}) == 1

    def test_declaration_is_thread_safe(
        self,
        config_kwargs: dict[str, Any],
        variables_config: VariablesConfig,
        exporter: TestExporter,
        monkeypatch: pytest.MonkeyPatch,
    ):
        config_kwargs['variables'] = LocalVariablesOptions(config=variables_config, instrument=True)
        logfire.configure(**config_kwargs)
        var = logfire.var(name='string_var', default='default_value', type=str)
        barrier = threading.Barrier(2, timeout=10)
        declaration_attributes = unittest.mock.Mock(wraps=var._declaration_attributes)
        monkeypatch.setattr(var, '_declaration_attributes', declaration_attributes)

        class RecordingSpan:
            def is_recording(self) -> bool:
                barrier.wait()
                return True

        threads = [threading.Thread(target=var._emit_declaration_once, args=(RecordingSpan(),)) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        declaration_attributes.assert_called_once_with()

    def test_declaration_schema_generation_can_resolve_the_same_variable(
        self,
        config_kwargs: dict[str, Any],
        variables_config: VariablesConfig,
        exporter: TestExporter,
        monkeypatch: pytest.MonkeyPatch,
    ):
        config_kwargs['variables'] = LocalVariablesOptions(config=variables_config, instrument=True)
        logfire.configure(**config_kwargs)
        var = logfire.var(name='string_var', default='default_value', type=str)
        original_json_schema = var.type_adapter.json_schema

        def reentrant_json_schema() -> dict[str, Any]:
            assert var.get().value == 'hello'
            return original_json_schema()

        monkeypatch.setattr(var.type_adapter, 'json_schema', reentrant_json_schema)

        assert var.get().value == 'hello'

        declarations = [
            span
            for span in exporter.exported_spans
            if (span.attributes or {}).get('logfire.variable.declaration') is True
            and (span.attributes or {}).get('logfire.span_type') != 'pending_span'
        ]
        assert len({span.context.span_id for span in declarations if span.context}) == 1

    def test_declaration_metadata_failure_does_not_break_or_repeat(
        self,
        config_kwargs: dict[str, Any],
        variables_config: VariablesConfig,
        exporter: TestExporter,
        monkeypatch: pytest.MonkeyPatch,
    ):
        config_kwargs['variables'] = LocalVariablesOptions(config=variables_config, instrument=True)
        logfire.configure(**config_kwargs)
        var = logfire.var(name='string_var', default='default_value', type=str)
        declaration_attributes = unittest.mock.Mock(side_effect=RuntimeError('broken metadata'))
        monkeypatch.setattr(var, '_declaration_attributes', declaration_attributes)
        exporter.clear()

        assert var.get().value == 'hello'
        assert var.get().value == 'hello'

        declaration_attributes.assert_called_once_with()
        assert not any((span.attributes or {}).get('logfire.variable.declaration') for span in exporter.exported_spans)

    def test_declaration_is_emitted_again_after_fork(
        self,
        config_kwargs: dict[str, Any],
        variables_config: VariablesConfig,
        exporter: TestExporter,
        monkeypatch: pytest.MonkeyPatch,
    ):
        config_kwargs['variables'] = LocalVariablesOptions(config=variables_config, instrument=True)
        logfire.configure(**config_kwargs)
        var = logfire.var(name='string_var', default='default_value', type=str)

        var.get()
        parent_pid = var._declaration_span_pid
        monkeypatch.setattr('logfire.variables.variable.os.getpid', lambda: parent_pid + 1)  # type: ignore[operator]
        var.get()

        declarations = [
            span
            for span in exporter.exported_spans
            if (span.attributes or {}).get('logfire.variable.declaration') is True
            and (span.attributes or {}).get('logfire.span_type') != 'pending_span'
        ]
        assert len({span.context.span_id for span in declarations if span.context}) == 2

    def test_declaration_handles_dynamic_and_bounded_metadata(
        self,
        config_kwargs: dict[str, Any],
        exporter: TestExporter,
        monkeypatch: pytest.MonkeyPatch,
    ):
        config_kwargs['variables'] = LocalVariablesOptions(config=VariablesConfig(variables={}), instrument=True)
        logfire.configure(**config_kwargs)

        def dynamic_default(_targeting_key: str | None, _attributes: Mapping[str, Any] | None) -> str:
            return 'computed'

        dynamic = logfire.var(name='dynamic_var', type=str, default=dynamic_default)
        dynamic.get()
        dynamic_span = next(
            span
            for span in exporter.exported_spans
            if span.name == 'Declare variable dynamic_var'
            and (span.attributes or {}).get('logfire.span_type') != 'pending_span'
        )
        assert (dynamic_span.attributes or {}).get('logfire.variable.code_default_status') == 'dynamic'
        assert 'logfire.variable.code_default' not in (dynamic_span.attributes or {})

        large = logfire.var(name='large_var', type=str, default='x' * (64 * 1024), description='d' * 600)
        monkeypatch.setattr(large.type_adapter, 'json_schema', lambda: {'description': 's' * (64 * 1024)})
        large.get()
        large_span = next(
            span
            for span in exporter.exported_spans
            if span.name == 'Declare variable large_var'
            and (span.attributes or {}).get('logfire.span_type') != 'pending_span'
        )
        large_attrs = dict(large_span.attributes or {})
        assert large_attrs['logfire.variable.description'] == 'd' * 500
        assert large_attrs['logfire.variable.schema_status'] == 'too_large'
        assert large_attrs['logfire.variable.schema_preview'] == '{"description":"' + 's' * 1008
        schema_size = large_attrs['logfire.variable.schema_size_bytes']
        assert isinstance(schema_size, int) and schema_size > 64 * 1024
        assert large_attrs['logfire.variable.code_default_status'] == 'too_large'
        assert large_attrs['logfire.variable.code_default_preview'] == '"' + 'x' * 1023
        default_size = large_attrs['logfire.variable.code_default_size_bytes']
        assert isinstance(default_size, int) and default_size > 64 * 1024
        assert 'logfire.variable.schema' not in large_attrs
        assert 'logfire.variable.code_default' not in large_attrs

    def test_declaration_handles_unavailable_schema_and_default(
        self,
        config_kwargs: dict[str, Any],
        exporter: TestExporter,
        monkeypatch: pytest.MonkeyPatch,
    ):
        config_kwargs['variables'] = LocalVariablesOptions(config=VariablesConfig(variables={}), instrument=True)
        logfire.configure(**config_kwargs)
        var = logfire.var(name='unavailable_var', type=object, default=object())
        monkeypatch.setattr(var.type_adapter, 'json_schema', unittest.mock.Mock(side_effect=ValueError('no schema')))
        monkeypatch.setattr(var, '_get_serialized_default', unittest.mock.Mock(side_effect=KeyError('no default')))

        var.get()

        declaration_span = next(
            span
            for span in exporter.exported_spans
            if span.name == 'Declare variable unavailable_var'
            and (span.attributes or {}).get('logfire.span_type') != 'pending_span'
        )
        attrs = dict(declaration_span.attributes or {})
        assert attrs['logfire.variable.schema_status'] == 'unavailable'
        assert attrs['logfire.variable.code_default_status'] == 'unavailable'

    def test_template_declaration_failure_does_not_break_resolution(
        self, config_kwargs: dict[str, Any], exporter: TestExporter, monkeypatch: pytest.MonkeyPatch
    ):
        class GreetingInputs(BaseModel):
            user_name: str

        config_kwargs['variables'] = LocalVariablesOptions(config=VariablesConfig(variables={}), instrument=True)
        logfire.configure(**config_kwargs)
        greeting = logfire.template_var(
            name='greeting', type=str, default='Hello {{user_name}}', inputs_type=GreetingInputs
        )
        monkeypatch.setattr(
            'logfire.variables.variable.get_template_inputs_schema',
            unittest.mock.Mock(side_effect=ValueError('bad schema')),
        )

        assert greeting.get(GreetingInputs(user_name='Alice')).value == 'Hello Alice'

        declaration_span = next(
            span
            for span in exporter.exported_spans
            if span.name == 'Declare variable greeting'
            and (span.attributes or {}).get('logfire.span_type') != 'pending_span'
        )
        attrs = dict(declaration_span.attributes or {})
        assert attrs['logfire.variable.template_inputs_schema_status'] == 'unavailable'

    def test_declaration_code_default_is_scrubbed(self, config_kwargs: dict[str, Any], exporter: TestExporter):
        config_kwargs['variables'] = LocalVariablesOptions(config=VariablesConfig(variables={}), instrument=True)
        logfire.configure(**config_kwargs)
        nested_secret = logfire.var(name='credentials', default={'password': 'not-for-telemetry'})
        opaque_secret = logfire.var(name='api_key', default='opaque-value-123')
        safe_key_secret = logfire.var(name='agent_session_id', default='opaque-session-456')

        nested_secret.get()
        opaque_secret.get()
        safe_key_secret.get()

        declaration_spans = [
            span
            for span in exporter.exported_spans
            if (span.attributes or {}).get('logfire.variable.declaration') is True
            and (span.attributes or {}).get('logfire.span_type') != 'pending_span'
        ]
        assert 'not-for-telemetry' not in str(declaration_spans)
        assert 'opaque-value-123' not in str(declaration_spans)
        assert 'opaque-session-456' not in str(declaration_spans)
        nested_attrs = dict(
            next(span.attributes or {} for span in declaration_spans if span.name == 'Declare variable credentials')
        )
        opaque_attrs = dict(
            next(span.attributes or {} for span in declaration_spans if span.name == 'Declare variable api_key')
        )
        safe_key_attrs = dict(
            next(
                span.attributes or {} for span in declaration_spans if span.name == 'Declare variable agent_session_id'
            )
        )
        assert nested_attrs['logfire.variable.code_default_status'] == 'scrubbed'
        assert opaque_attrs['logfire.variable.code_default_status'] == 'scrubbed'
        assert safe_key_attrs['logfire.variable.code_default_status'] == 'scrubbed'
        assert 'logfire.variable.code_default' not in nested_attrs
        assert 'logfire.variable.code_default' not in opaque_attrs
        assert 'logfire.variable.code_default' not in safe_key_attrs

    @pytest.mark.parametrize('native_flag', [False, True])
    @pytest.mark.parametrize('nested', [False, True])
    def test_declaration_schemas_omit_defaults(
        self, config_kwargs: dict[str, Any], exporter: TestExporter, native_flag: bool, nested: bool
    ):
        class Token(RootModel[str]):
            root: str = 'opaque-928413'

        class Credentials(BaseModel):
            token: Token = Field(default_factory=Token)

        config_kwargs['variables'] = LocalVariablesOptions(config=VariablesConfig(variables={}), instrument=True)
        logfire.configure(**config_kwargs)
        default = Credentials() if nested else Token()
        if native_flag:
            assert create_flag('api_key', default=default).value() == default
        else:
            assert logfire.var(name='api_key', type=type(default), default=default).get().value == default

        declarations = [
            span for span in exporter.exported_spans if (span.attributes or {}).get('logfire.variable.declaration')
        ]
        assert declarations
        assert 'opaque-928413' not in str(declarations)
        serialized_schema = (declarations[-1].attributes or {})['logfire.variable.schema']
        assert isinstance(serialized_schema, str)
        schema = json.loads(serialized_schema)
        if nested:
            assert schema['$defs']['Token'] == {'title': 'Token', 'type': 'string'}
        else:
            assert schema == {'title': 'Token', 'type': 'string'}

    def test_template_declaration_schema_omits_input_defaults(
        self, config_kwargs: dict[str, Any], exporter: TestExporter
    ):
        class Token(RootModel[str]):
            root: str = 'opaque-928413'

        class GreetingInputs(BaseModel):
            user_name: str = 'Alice'
            token: Token = Field(default_factory=Token)

        config_kwargs['variables'] = LocalVariablesOptions(config=VariablesConfig(variables={}), instrument=True)
        logfire.configure(**config_kwargs)
        greeting = logfire.template_var(
            name='greeting', type=str, default='Hello {{user_name}}', inputs_type=GreetingInputs
        )
        assert greeting.get(GreetingInputs()).value == 'Hello Alice'

        declarations = [
            span for span in exporter.exported_spans if (span.attributes or {}).get('logfire.variable.declaration')
        ]
        assert declarations
        assert 'opaque-928413' not in str(declarations)
        serialized_schema = (declarations[-1].attributes or {})['logfire.variable.template_inputs_schema']
        assert isinstance(serialized_schema, str)
        schema = json.loads(serialized_schema)
        assert schema['$defs']['Token'] == {'title': 'Token', 'type': 'string'}
        assert schema['properties']['user_name'] == {'title': 'User Name', 'type': 'string'}
        # Configuration generation is not telemetry and keeps its original defaults.
        config_schema = greeting.to_config().template_inputs_schema
        assert config_schema is not None
        assert config_schema['properties']['user_name']['default'] == 'Alice'

    def test_declaration_handles_unexpected_scrubber_output(
        self, config_kwargs: dict[str, Any], exporter: TestExporter, monkeypatch: pytest.MonkeyPatch
    ):
        config_kwargs['variables'] = LocalVariablesOptions(config=VariablesConfig(variables={}), instrument=True)
        logfire.configure(**config_kwargs)
        var = logfire.var(name='string_var', default='default_value', type=str)

        def unexpected_scrubber_output(_path: Any, value: dict[str, Any]) -> tuple[dict[str, Any], list[Any]]:
            return {next(iter(value)): 123}, []

        monkeypatch.setattr(
            var.logfire_instance.config.scrubber,
            'scrub_value',
            unexpected_scrubber_output,
        )

        var.get()

        declaration_span = next(
            span
            for span in exporter.exported_spans
            if span.name == 'Declare variable string_var'
            and (span.attributes or {}).get('logfire.span_type') != 'pending_span'
        )
        assert (declaration_span.attributes or {})['logfire.variable.code_default_status'] == 'unavailable'

    def test_template_declaration_includes_inputs_schema(self, config_kwargs: dict[str, Any], exporter: TestExporter):
        class GreetingInputs(BaseModel):
            user_name: str

        config_kwargs['variables'] = LocalVariablesOptions(config=VariablesConfig(variables={}), instrument=True)
        logfire.configure(**config_kwargs)
        greeting = logfire.template_var(
            name='greeting', type=str, default='Hello {{user_name}}', inputs_type=GreetingInputs
        )

        assert greeting.get(GreetingInputs(user_name='Alice')).value == 'Hello Alice'

        declaration_span = next(
            span
            for span in exporter.exported_spans
            if span.name == 'Declare variable greeting'
            and (span.attributes or {}).get('logfire.span_type') != 'pending_span'
        )
        attrs = dict(declaration_span.attributes or {})
        assert attrs['logfire.variable.template_inputs_schema'] == (
            '{"properties":{"user_name":{"title":"User Name","type":"string"}},'
            '"required":["user_name"],"title":"GreetingInputs","type":"object"}'
        )

    def test_get_records_exception_on_span_when_validation_error(
        self, config_kwargs: dict[str, Any], variables_config: VariablesConfig, exporter: TestExporter
    ):
        """Test that validation errors are recorded on the span when instrument=True."""
        config_kwargs['variables'] = LocalVariablesOptions(config=variables_config, instrument=True)
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='invalid_var', default=999, type=int)
        exporter.clear()  # Clear any spans from configure

        details = var.get()

        # Verify fallback to default
        assert details.value == 999
        assert details.exception is not None

        # Verify the span was created and has the exception recorded
        spans = exporter.exported_spans
        resolve_spans = [s for s in spans if s.name == 'Resolve variable invalid_var']
        assert len(resolve_spans) >= 1
        span = resolve_spans[-1]  # Get the most recent one
        # Check that an exception event was recorded
        events = span.events or []
        exception_events = [e for e in events if e.name == 'exception']
        assert len(exception_events) == 1

    def test_get_no_span_when_not_instrumented(
        self, config_kwargs: dict[str, Any], variables_config: VariablesConfig, exporter: TestExporter
    ):
        """Test that var.get() does NOT create a span when instrument=False."""
        config_kwargs['variables'] = LocalVariablesOptions(config=variables_config, instrument=False)
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='string_var', default='default_value', type=str)
        exporter.clear()  # Clear any spans from configure

        details = var.get()

        # Verify the variable was resolved correctly
        assert details.value == 'hello'
        assert details.label == 'default'

        # Verify NO "Resolve variable" span was created
        spans = exporter.exported_spans
        resolve_spans = [s for s in spans if s.name.startswith('Resolve variable')]
        assert len(resolve_spans) == 0


class TestVariableRenderPipeline:
    @pytest.fixture
    def variables_config(self) -> VariablesConfig:
        return VariablesConfig(
            variables={
                'string_var': VariableConfig(
                    name='string_var',
                    labels={'default': LabeledValue(version=1, serialized_value='"hello"')},
                    rollout=Rollout(labels={'default': 1.0}),
                    overrides=[],
                ),
                'int_var': VariableConfig(
                    name='int_var',
                    labels={'default': LabeledValue(version=1, serialized_value='42')},
                    rollout=Rollout(labels={'default': 1.0}),
                    overrides=[],
                ),
            }
        )

    def test_plain_variable_has_no_template_inputs_schema(self, config_kwargs: dict[str, Any]):
        from logfire.variables.variable import get_template_inputs_schema

        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='plain_var', default='default', type=str)

        assert not hasattr(var, 'get_template_inputs_schema')
        assert get_template_inputs_schema(var) is None

    def test_render_fn_applies_to_provider_value(
        self, config_kwargs: dict[str, Any], variables_config: VariablesConfig
    ):
        config_kwargs['variables'] = LocalVariablesOptions(config=variables_config)
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='string_var', default='default_value', type=str)
        result = var._get_result_and_record_span(None, None, None, render_fn=lambda _: '"rendered"')

        assert result.value == 'rendered'
        assert result.reason == 'resolved'

    def test_render_fn_applies_to_context_override(
        self, config_kwargs: dict[str, Any], variables_config: VariablesConfig
    ):
        config_kwargs['variables'] = LocalVariablesOptions(config=variables_config)
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='string_var', default='default_value', type=str)

        with var.override('overridden'):
            result = var._get_result_and_record_span(None, None, None, render_fn=lambda _: '"rendered"')

        assert result.value == 'rendered'
        assert result.reason == 'context_override'

        int_var = lf.var(name='int_var', default=0, type=int)

        with int_var.override(1):
            with pytest.warns(RuntimeWarning, match='value failed validation'):
                invalid = int_var._get_result_and_record_span(None, None, None, render_fn=lambda _: '"not_an_int"')

        assert invalid.value == 0
        assert invalid.reason == 'validation_error'
        assert isinstance(invalid.exception, ValidationError)

        class TypeErrorModel(BaseModel):
            value: int

            @field_validator('value')
            @classmethod
            def fail_for_one(cls, value: int) -> int:
                if value == 1:
                    raise TypeError('validator exploded')
                return value

        type_error_var = lf.var(name='type_error_var', default=TypeErrorModel(value=0), type=TypeErrorModel)

        with type_error_var.override(TypeErrorModel(value=0)):
            with pytest.warns(RuntimeWarning, match='value failed validation'):
                type_error_result = type_error_var._get_result_and_record_span(
                    None, None, None, render_fn=lambda _: '{"value": 1}'
                )

        assert type_error_result.value == TypeErrorModel(value=0)
        assert type_error_result.reason == 'validation_error'
        assert isinstance(type_error_result.exception, TypeError)

    def test_render_fn_applies_to_code_default(self, config_kwargs: dict[str, Any]):
        config_kwargs['variables'] = LocalVariablesOptions(config=VariablesConfig(variables={}))
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='unconfigured', default='my_default', type=str)
        result = var._get_result_and_record_span(None, None, None, render_fn=lambda _: '"rendered_default"')

        assert result.value == 'rendered_default'
        assert result.reason == 'code_default'

        invalid_var = lf.var(name='unconfigured_int', default=0, type=int)
        with pytest.warns(RuntimeWarning, match='value failed validation'):
            invalid = invalid_var._get_result_and_record_span(None, None, None, render_fn=lambda _: '"not_an_int"')

        assert invalid.value == 0
        assert invalid.reason == 'validation_error'
        assert isinstance(invalid.exception, ValidationError)

    def test_render_fn_preserves_provider_exception_when_using_code_default(
        self, config_kwargs: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ):
        config_kwargs['variables'] = LocalVariablesOptions(config=VariablesConfig(variables={}))
        lf = logfire.configure(**config_kwargs)
        provider_error = RuntimeError('missing')

        def missing_get(
            variable_name: str, targeting_key: str | None = None, attributes: Mapping[str, Any] | None = None
        ) -> ResolvedVariable[str | None]:
            return ResolvedVariable(
                name=variable_name, value=None, exception=provider_error, reason='unrecognized_variable'
            )

        monkeypatch.setattr(lf.config._variable_provider, 'get_serialized_value', missing_get)

        var = lf.var(name='unconfigured', default='my_default', type=str)
        result = var._get_result_and_record_span(None, None, None, render_fn=lambda _: '"rendered_default"')
        assert result.value == 'rendered_default'
        assert result.reason == 'code_default'
        assert result.exception is provider_error

    def test_render_fn_reports_default_function_failure(self, config_kwargs: dict[str, Any]):
        config_kwargs['variables'] = LocalVariablesOptions(config=VariablesConfig(variables={}))
        lf = logfire.configure(**config_kwargs)

        default_error = RuntimeError('default failed')

        def bad_default(targeting_key: str | None, attributes: Mapping[str, Any] | None) -> str:
            raise default_error

        var = lf.var(name='unconfigured', default=bad_default, type=str)

        with pytest.warns(RuntimeWarning, match='could not be resolved and its code default raised'):
            result = var._get_result_and_record_span(None, None, None, render_fn=lambda value: value)

        assert result.reason == 'other_error'
        assert result.exception is default_error


# =============================================================================
# Test targeting_context
# =============================================================================


class TestTargetingContext:
    """Tests for the targeting_context context manager."""

    @pytest.fixture
    def rollout_config(self) -> VariablesConfig:
        """Config with deterministic rollout based on targeting_key."""
        return VariablesConfig(
            variables={
                'var_a': VariableConfig(
                    name='var_a',
                    labels={
                        'v1': LabeledValue(version=1, serialized_value='"value_1"'),
                        'v2': LabeledValue(version=1, serialized_value='"value_2"'),
                    },
                    # 50/50 split - targeting_key determines which label
                    rollout=Rollout(labels={'v1': 0.5, 'v2': 0.5}),
                    overrides=[],
                ),
                'var_b': VariableConfig(
                    name='var_b',
                    labels={
                        'v1': LabeledValue(version=1, serialized_value='"b_value_1"'),
                        'v2': LabeledValue(version=1, serialized_value='"b_value_2"'),
                    },
                    rollout=Rollout(labels={'v1': 0.5, 'v2': 0.5}),
                    overrides=[],
                ),
            }
        )

    def test_targeting_context_default_for_all_variables(
        self, config_kwargs: dict[str, Any], rollout_config: VariablesConfig
    ):
        """targeting_context without variables sets targeting for all variables."""
        from logfire.variables.variable import targeting_context

        config_kwargs['variables'] = LocalVariablesOptions(config=rollout_config)
        lf = logfire.configure(**config_kwargs)

        var_a = lf.var(name='var_a', default='default', type=str)
        var_b = lf.var(name='var_b', default='default', type=str)

        # Without targeting_context, each call may get different results (trace-based or random)
        # With targeting_context, both variables use the same targeting_key
        with targeting_context('user123'):
            result_a = var_a.get()
            result_b = var_b.get()

        # Verify targeting_key was used (results should be consistent for same key)
        with targeting_context('user123'):
            assert var_a.get().value == result_a.value
            assert var_b.get().value == result_b.value

    def test_targeting_context_provides_attributes(
        self, config_kwargs: dict[str, Any], rollout_config: VariablesConfig
    ):
        """Context attributes participate in targeting and invocation attributes win."""
        from logfire.variables.variable import targeting_context

        rollout_config.variables['var_a'].overrides = [
            RolloutOverride(
                conditions=[ValueEquals(attribute='plan', value='team')],
                rollout=Rollout(labels={'v2': 1.0}),
            ),
            RolloutOverride(
                conditions=[ValueEquals(attribute='plan', value='free')],
                rollout=Rollout(labels={'v1': 1.0}),
            ),
        ]
        config_kwargs['variables'] = LocalVariablesOptions(config=rollout_config)
        variable = logfire.configure(**config_kwargs).var(name='var_a', default='default', type=str)

        with targeting_context('account-123', attributes={'plan': 'team'}):
            assert variable.get().label == 'v2'
            assert variable.get(attributes={'plan': 'free'}).label == 'v1'

    def test_targeting_context_for_specific_variables(
        self, config_kwargs: dict[str, Any], rollout_config: VariablesConfig
    ):
        """targeting_context with variables list only affects those variables."""
        from logfire.variables.variable import targeting_context

        config_kwargs['variables'] = LocalVariablesOptions(config=rollout_config)
        lf = logfire.configure(**config_kwargs)

        var_a = lf.var(name='var_a', default='default', type=str)

        # Set targeting only for var_a
        with targeting_context('user123', variables=[var_a]):
            # var_a should use the targeting_key
            result_a_1 = var_a.get()
            result_a_2 = var_a.get()
            # Should be consistent
            assert result_a_1.value == result_a_2.value

    def test_targeting_context_nested_specific_wins_over_default(
        self, config_kwargs: dict[str, Any], rollout_config: VariablesConfig
    ):
        """Variable-specific targeting wins over default, regardless of nesting order."""
        from logfire.variables.variable import targeting_context

        config_kwargs['variables'] = LocalVariablesOptions(config=rollout_config)
        lf = logfire.configure(**config_kwargs)

        var_a = lf.var(name='var_a', default='default', type=str)
        var_b = lf.var(name='var_b', default='default', type=str)

        # Get expected results for each targeting_key
        with targeting_context('user_default'):
            expected_b_default = var_b.get().value
        with targeting_context('org456'):
            expected_specific = var_a.get().value

        # Nested: default first, then specific
        with targeting_context('user_default'):
            with targeting_context('org456', variables=[var_a]):
                # var_a uses specific targeting (org456)
                assert var_a.get().value == expected_specific
                # var_b uses default targeting (user_default)
                assert var_b.get().value == expected_b_default

    def test_targeting_context_reverse_nesting_order(
        self, config_kwargs: dict[str, Any], rollout_config: VariablesConfig
    ):
        """Specific targeting wins even when set before default in nesting."""
        from logfire.variables.variable import targeting_context

        config_kwargs['variables'] = LocalVariablesOptions(config=rollout_config)
        lf = logfire.configure(**config_kwargs)

        var_a = lf.var(name='var_a', default='default', type=str)
        var_b = lf.var(name='var_b', default='default', type=str)

        # Get expected results
        with targeting_context('org456'):
            expected_specific = var_a.get().value
        with targeting_context('user_default'):
            expected_default = var_b.get().value

        # Reverse nesting: specific first, then default
        with targeting_context('org456', variables=[var_a]):
            with targeting_context('user_default'):
                # var_a still uses specific targeting (org456)
                assert var_a.get().value == expected_specific
                # var_b uses default targeting (user_default)
                assert var_b.get().value == expected_default

    def test_targeting_context_call_site_wins(self, config_kwargs: dict[str, Any], rollout_config: VariablesConfig):
        """Call-site targeting_key overrides contextvar targeting."""
        from logfire.variables.variable import targeting_context

        config_kwargs['variables'] = LocalVariablesOptions(config=rollout_config)
        lf = logfire.configure(**config_kwargs)

        var_a = lf.var(name='var_a', default='default', type=str)

        # Get expected result for call-site key
        result_for_explicit = var_a.get(targeting_key='explicit_key').value

        with targeting_context('context_key'):
            # Call-site targeting_key should win
            assert var_a.get(targeting_key='explicit_key').value == result_for_explicit

    def test_targeting_context_multiple_specific_variables(
        self, config_kwargs: dict[str, Any], rollout_config: VariablesConfig
    ):
        """Multiple variables can have specific targeting set."""
        from logfire.variables.variable import targeting_context

        config_kwargs['variables'] = LocalVariablesOptions(config=rollout_config)
        lf = logfire.configure(**config_kwargs)

        var_a = lf.var(name='var_a', default='default', type=str)
        var_b = lf.var(name='var_b', default='default', type=str)

        # Get expected results
        with targeting_context('key_for_both'):
            expected_a = var_a.get().value
            expected_b = var_b.get().value

        # Set same targeting for both variables explicitly
        with targeting_context('key_for_both', variables=[var_a, var_b]):
            assert var_a.get().value == expected_a
            assert var_b.get().value == expected_b

    def test_targeting_context_different_keys_for_different_variables(
        self, config_kwargs: dict[str, Any], rollout_config: VariablesConfig
    ):
        """Different variables can have different targeting keys."""
        from logfire.variables.variable import targeting_context

        config_kwargs['variables'] = LocalVariablesOptions(config=rollout_config)
        lf = logfire.configure(**config_kwargs)

        var_a = lf.var(name='var_a', default='default', type=str)
        var_b = lf.var(name='var_b', default='default', type=str)

        # Get expected results
        with targeting_context('key_a'):
            expected_a = var_a.get().value
        with targeting_context('key_b'):
            expected_b = var_b.get().value

        # Nest specific contexts for different variables
        with targeting_context('key_a', variables=[var_a]):
            with targeting_context('key_b', variables=[var_b]):
                assert var_a.get().value == expected_a
                assert var_b.get().value == expected_b

    def test_targeting_context_resets_after_exit(self, config_kwargs: dict[str, Any], rollout_config: VariablesConfig):
        """Targeting context is properly reset after exiting the context manager."""
        from logfire.variables.variable import _get_contextvar_targeting_key, targeting_context

        config_kwargs['variables'] = LocalVariablesOptions(config=rollout_config)
        logfire.configure(**config_kwargs)

        # No context set initially
        assert _get_contextvar_targeting_key('var_a') is None

        with targeting_context('user123'):
            assert _get_contextvar_targeting_key('var_a') == 'user123'

        # Context is reset after exit
        assert _get_contextvar_targeting_key('var_a') is None

    def test_targeting_context_specific_resets_after_exit(
        self, config_kwargs: dict[str, Any], rollout_config: VariablesConfig
    ):
        """Variable-specific targeting is properly reset after exiting."""
        from logfire.variables.variable import _get_contextvar_targeting_key, targeting_context

        config_kwargs['variables'] = LocalVariablesOptions(config=rollout_config)
        lf = logfire.configure(**config_kwargs)
        var_a = lf.var(name='var_a', default='default', type=str)

        with targeting_context('default_key'):
            assert _get_contextvar_targeting_key('var_a') == 'default_key'

            with targeting_context('specific_key', variables=[var_a]):
                assert _get_contextvar_targeting_key('var_a') == 'specific_key'
                # Other variables still get default
                assert _get_contextvar_targeting_key('var_b') == 'default_key'

            # After exiting specific context, var_a goes back to default
            assert _get_contextvar_targeting_key('var_a') == 'default_key'

        # After exiting all contexts
        assert _get_contextvar_targeting_key('var_a') is None


# =============================================================================
# Test Variable with Baggage and Resource Attributes
# =============================================================================


class TestVariableContextEnrichment:
    @pytest.fixture
    def config_with_targeting(self) -> VariablesConfig:
        return VariablesConfig(
            variables={
                'targeted_var': VariableConfig(
                    name='targeted_var',
                    labels={
                        'default': LabeledValue(version=1, serialized_value='"default"'),
                        'premium': LabeledValue(version=1, serialized_value='"premium"'),
                    },
                    rollout=Rollout(labels={'default': 1.0}),
                    overrides=[
                        RolloutOverride(
                            conditions=[ValueEquals(attribute='plan', value='enterprise')],
                            rollout=Rollout(labels={'premium': 1.0}),
                        ),
                    ],
                ),
            }
        )

    def test_baggage_included_in_resolution(
        self, config_kwargs: dict[str, Any], config_with_targeting: VariablesConfig
    ):
        config_kwargs['variables'] = LocalVariablesOptions(
            config=config_with_targeting,
            include_baggage_in_context=True,
        )
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='targeted_var', default='fallback', type=str)

        # Without baggage
        assert var.get().value == 'default'

        # With baggage
        with logfire.set_baggage(plan='enterprise'):
            assert var.get().value == 'premium'

    def test_baggage_can_be_disabled(self, config_kwargs: dict[str, Any], config_with_targeting: VariablesConfig):
        config_kwargs['variables'] = LocalVariablesOptions(
            config=config_with_targeting,
            include_baggage_in_context=False,
        )
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='targeted_var', default='fallback', type=str)

        # With baggage but disabled
        with logfire.set_baggage(plan='enterprise'):
            # Should NOT match override since baggage is disabled
            assert var.get().value == 'default'

    def test_resource_attributes_can_be_disabled(
        self, config_kwargs: dict[str, Any], config_with_targeting: VariablesConfig
    ):
        config_kwargs['variables'] = LocalVariablesOptions(
            config=config_with_targeting,
            include_resource_attributes_in_context=False,
        )
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='targeted_var', default='fallback', type=str)
        # Just verify it works with this setting
        assert var.get().value == 'default'


# =============================================================================
# Test is_resolve_function
# =============================================================================


class TestIsResolveFunction:
    def test_valid_resolve_function(self):
        def valid_fn(targeting_key: str | None, attributes: Mapping[str, Any] | None) -> str:
            return 'value'  # pragma: no cover

        assert is_resolve_function(valid_fn) is True

    def test_different_param_names(self):
        """A callable with 2 positional params should be detected regardless of parameter names."""

        def fn_with_different_names(key: str | None, attrs: Mapping[str, Any] | None) -> str:
            return 'value'  # pragma: no cover

        assert is_resolve_function(fn_with_different_names) is True

    def test_wrong_param_count(self):
        def wrong_count(targeting_key: str | None) -> str:
            return 'value'  # pragma: no cover

        assert is_resolve_function(wrong_count) is False

    def test_not_callable(self):
        assert is_resolve_function('not a function') is False
        assert is_resolve_function(42) is False


# =============================================================================
# Test __init__.py lazy imports
# =============================================================================


class TestLazyImports:
    def test_all_exports_accessible(self):
        from logfire import variables

        # All items in __all__ should be accessible
        for name in variables.__all__:
            assert hasattr(variables, name)
            getattr(variables, name)  # Should not raise

    def test_attribute_error_for_unknown(self):
        from logfire import variables

        with pytest.raises(AttributeError, match="has no attribute 'NonExistent'"):
            variables.NonExistent


# =============================================================================
# Test Integration with logfire.var()
# =============================================================================


class TestLogfireVarIntegration:
    def test_var_with_implicit_type(self, config_kwargs: dict[str, Any]):
        config_kwargs['variables'] = LocalVariablesOptions(
            config=VariablesConfig(
                variables={
                    'default_var': VariableConfig(
                        name='default_var',
                        labels={'v1': LabeledValue(version=1, serialized_value='"string_value"')},
                        rollout=Rollout(labels={'v1': 1.0}),
                        overrides=[],
                    ),
                }
            )
        )
        lf = logfire.configure(**config_kwargs)

        # not specifying type of default uses the type of the default
        var = lf.var(name='default_var', default='default')
        assert var.get().value == 'string_value'

    def test_exception_handling_in_get_details(self, config_kwargs: dict[str, Any]):
        # Use a local provider, then monkeypatch it to raise an exception
        config_kwargs['variables'] = LocalVariablesOptions(config=VariablesConfig(variables={}))
        lf = logfire.configure(**config_kwargs)

        # Monkeypatch the provider to raise during get_serialized_value
        original = lf.config._variable_provider.get_serialized_value

        def failing_get(*args: Any, **kwargs: Any) -> ResolvedVariable[str | None]:
            raise IndexError('Provider failed!')

        lf.config._variable_provider.get_serialized_value = failing_get

        var = lf.var(name='failing_var', default='fallback', type=str)
        details = var.get()
        assert details.value == 'fallback'
        assert details.reason == 'other_error'
        assert isinstance(details.exception, IndexError)

        # Restore original
        lf.config._variable_provider.get_serialized_value = original

    def test_variables_build_config(self, config_kwargs: dict[str, Any]):
        """Test that variables_build_config on a Logfire instance delegates to VariablesConfig.from_variables."""
        lf = logfire.configure(**config_kwargs)

        var1 = lf.var(name='build_test_a', default=42, type=int)
        var2 = lf.var(name='build_test_b', default='hello', type=str)

        config = lf.variables_build_config(variables=[var1, var2])

        assert set(config.variables.keys()) == {'build_test_a', 'build_test_b'}
        assert config.variables['build_test_a'].example == '42'
        assert config.variables['build_test_b'].example == '"hello"'
        assert config.variables['build_test_a'].json_schema == {'type': 'integer'}
        assert config.variables['build_test_b'].json_schema == {'type': 'string'}


# =============================================================================
# Test LocalVariableProvider Write Operations
# =============================================================================


class TestLocalVariableProviderWriteOperations:
    @pytest.fixture
    def empty_config(self) -> VariablesConfig:
        return VariablesConfig(variables={})

    @pytest.fixture
    def config_with_var(self) -> VariablesConfig:
        return VariablesConfig(
            variables={
                'existing_var': VariableConfig(
                    name='existing_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"value"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                ),
            }
        )

    def test_get_variable_config_existing(self, config_with_var: VariablesConfig):
        provider = LocalVariableProvider(config_with_var)
        result = provider.get_variable_config('existing_var')
        assert result is not None
        assert result.name == 'existing_var'

    def test_get_variable_config_missing(self, config_with_var: VariablesConfig):
        provider = LocalVariableProvider(config_with_var)
        result = provider.get_variable_config('nonexistent')
        assert result is None

    def test_get_all_variables_config(self, config_with_var: VariablesConfig):
        provider = LocalVariableProvider(config_with_var)
        result = provider.get_all_variables_config()
        assert 'existing_var' in result.variables

    def test_create_variable_success(self, empty_config: VariablesConfig):
        provider = LocalVariableProvider(empty_config)
        new_config = VariableConfig(
            name='new_var',
            labels={'v1': LabeledValue(version=1, serialized_value='"new_value"')},
            rollout=Rollout(labels={'v1': 1.0}),
            overrides=[],
        )
        result = provider.create_variable(new_config)
        assert result.name == 'new_var'
        assert 'new_var' in provider._config.variables

    def test_create_variable_already_exists(self, config_with_var: VariablesConfig):
        from logfire.variables.abstract import VariableAlreadyExistsError

        provider = LocalVariableProvider(config_with_var)
        duplicate_config = VariableConfig(
            name='existing_var',
            labels={'v1': LabeledValue(version=1, serialized_value='"value"')},
            rollout=Rollout(labels={'v1': 1.0}),
            overrides=[],
        )
        with pytest.raises(VariableAlreadyExistsError, match="Variable 'existing_var' already exists"):
            provider.create_variable(duplicate_config)

    def test_update_variable_success(self, config_with_var: VariablesConfig):
        provider = LocalVariableProvider(config_with_var)
        updated_config = VariableConfig(
            name='existing_var',
            labels={'v2': LabeledValue(version=1, serialized_value='"updated_value"')},
            rollout=Rollout(labels={'v2': 1.0}),
            overrides=[],
        )
        result = provider.update_variable('existing_var', updated_config)
        v2 = result.labels['v2']
        assert isinstance(v2, LabeledValue)
        assert v2.serialized_value == '"updated_value"'

    def test_update_variable_not_found(self, empty_config: VariablesConfig):
        from logfire.variables.abstract import VariableNotFoundError

        provider = LocalVariableProvider(empty_config)
        new_config = VariableConfig(
            name='nonexistent',
            labels={'v1': LabeledValue(version=1, serialized_value='"value"')},
            rollout=Rollout(labels={'v1': 1.0}),
            overrides=[],
        )
        with pytest.raises(VariableNotFoundError, match="Variable 'nonexistent' not found"):
            provider.update_variable('nonexistent', new_config)

    def test_delete_variable_success(self, config_with_var: VariablesConfig):
        provider = LocalVariableProvider(config_with_var)
        provider.delete_variable('existing_var')
        assert 'existing_var' not in provider._config.variables

    def test_delete_variable_not_found(self, empty_config: VariablesConfig):
        from logfire.variables.abstract import VariableNotFoundError

        provider = LocalVariableProvider(empty_config)
        with pytest.raises(VariableNotFoundError, match="Variable 'nonexistent' not found"):
            provider.delete_variable('nonexistent')


# =============================================================================
# Test LogfireRemoteVariableProvider Write Operations
# =============================================================================


@pytest.mark.filterwarnings('ignore::pytest.PytestUnhandledThreadExceptionWarning')
class TestLogfireRemoteVariableProviderWriteOperations:
    def test_get_variable_config_existing(self) -> None:
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            json={
                'variables': {
                    'my_var': {
                        'name': 'my_var',
                        'labels': {'v1': {'version': 1, 'serialized_value': '"value"'}},
                        'rollout': {'labels': {'v1': 1.0}},
                        'overrides': [],
                    }
                }
            },
        )
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=True, polling_interval=timedelta(seconds=60)),
            )
            try:
                provider.refresh(force=True)
                result = provider.get_variable_config('my_var')
                assert result is not None
                assert result.name == 'my_var'
            finally:
                provider.shutdown()

    def test_get_variable_config_missing_when_no_config(self) -> None:
        request_mocker = requests_mock_module.Mocker()
        # First call to get variables returns empty, so _config stays None
        request_mocker.get('http://localhost:8000/v1/variables/', status_code=500)
        with warnings.catch_warnings(), request_mocker:
            warnings.simplefilter('ignore', RuntimeWarning)
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=True, polling_interval=timedelta(seconds=60)),
            )
            try:
                result = provider.get_variable_config('my_var')
                assert result is None
            finally:
                provider.shutdown()

    def test_get_all_variables_config_when_none(self) -> None:
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', status_code=500)
        with warnings.catch_warnings(), request_mocker:
            warnings.simplefilter('ignore', RuntimeWarning)
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=True, polling_interval=timedelta(seconds=60)),
            )
            try:
                result = provider.get_all_variables_config()
                assert result.variables == {}
            finally:
                provider.shutdown()

    def test_get_all_variables_config_with_data(self) -> None:
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            json={
                'variables': {
                    'my_var': {
                        'name': 'my_var',
                        'labels': {'v1': {'version': 1, 'serialized_value': '"value"'}},
                        'rollout': {'labels': {'v1': 1.0}},
                        'overrides': [],
                    }
                }
            },
        )
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=True, polling_interval=timedelta(seconds=60)),
            )
            try:
                provider.refresh(force=True)
                result = provider.get_all_variables_config()
                assert 'my_var' in result.variables
            finally:
                provider.shutdown()

    def test_create_variable_success(self) -> None:
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
        request_mocker.post('http://localhost:8000/v1/variables/', json={'name': 'new_var'})
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=False, polling_interval=timedelta(seconds=60)),
            )
            try:
                config = VariableConfig(
                    name='new_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"value"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                    description='Test variable',
                    json_schema={'type': 'string'},
                )
                result = provider.create_variable(config)
                assert result.name == 'new_var'
            finally:
                provider.shutdown()

    def test_create_variable_with_aliases_and_example(self) -> None:
        """Test creating a variable with aliases and example fields."""
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
        post_adapter = request_mocker.post('http://localhost:8000/v1/variables/', json={'name': 'new_var'})
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=False, polling_interval=timedelta(seconds=60)),
            )
            try:
                config = VariableConfig(
                    name='new_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"value"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                    description='Test variable',
                    json_schema={'type': 'string'},
                    aliases=['old_name', 'legacy_name'],
                    example='"example_value"',
                )
                result = provider.create_variable(config)
                assert result.name == 'new_var'

                # Verify the request body included aliases and example
                assert post_adapter.last_request is not None
                request_body = post_adapter.last_request.json()
                assert request_body['aliases'] == ['old_name', 'legacy_name']
                assert request_body['example'] == '"example_value"'
            finally:
                provider.shutdown()

    def test_create_variable_with_template_inputs_schema(self) -> None:
        """Test creating a template variable sends the template inputs schema."""
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
        post_adapter = request_mocker.post('http://localhost:8000/v1/variables/', json={'name': 'template_var'})
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=False, polling_interval=timedelta(seconds=60)),
            )
            try:
                template_inputs_schema = {
                    'type': 'object',
                    'properties': {'user_name': {'type': 'string'}},
                    'required': ['user_name'],
                }
                config = VariableConfig(
                    name='template_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"Hello {{user_name}}"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                    description='Template variable',
                    json_schema={'type': 'string'},
                    template_inputs_schema=template_inputs_schema,
                )
                result = provider.create_variable(config)
                assert result.name == 'template_var'

                assert post_adapter.last_request is not None
                request_body = post_adapter.last_request.json()
                assert request_body['template_inputs_schema'] == template_inputs_schema
            finally:
                provider.shutdown()

    def test_create_variable_already_exists(self) -> None:
        from logfire.variables.abstract import VariableAlreadyExistsError

        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
        request_mocker.post('http://localhost:8000/v1/variables/', status_code=409, json={'error': 'Conflict'})
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=False, polling_interval=timedelta(seconds=60)),
            )
            try:
                config = VariableConfig(
                    name='existing_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"value"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                )
                with pytest.raises(VariableAlreadyExistsError, match="Variable 'existing_var' already exists"):
                    provider.create_variable(config)
            finally:
                provider.shutdown()

    def test_create_variable_api_error(self) -> None:
        from logfire.variables.abstract import VariableWriteError

        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
        request_mocker.post('http://localhost:8000/v1/variables/', status_code=500, json={'error': 'Server error'})
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=False, polling_interval=timedelta(seconds=60)),
            )
            try:
                config = VariableConfig(
                    name='new_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"value"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                )
                with pytest.raises(VariableWriteError, match='Failed to create variable'):
                    provider.create_variable(config)
            finally:
                provider.shutdown()

    def test_variable_types_network_error_raises_write_error(self) -> None:
        """list/upsert variable types surface network errors as VariableWriteError (D4).

        Regression: these two methods caught only UnexpectedResponse, so a raw
        ConnectionError/Timeout (a RequestException) leaked out, unlike create/update/delete.
        """
        from requests.exceptions import ConnectionError as RequestsConnectionError

        from logfire.variables.abstract import VariableWriteError
        from logfire.variables.config import VariableTypeConfig

        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
        request_mocker.get('http://localhost:8000/v1/variable-types/', exc=RequestsConnectionError('boom'))
        request_mocker.post('http://localhost:8000/v1/variable-types/', exc=RequestsConnectionError('boom'))
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=False, polling_interval=timedelta(seconds=60)),
            )
            try:
                with pytest.raises(VariableWriteError, match='Failed to list variable types'):
                    provider.list_variable_types()
                with pytest.raises(VariableWriteError, match='Failed to upsert variable type'):
                    provider.upsert_variable_type(VariableTypeConfig(name='t', json_schema={'type': 'string'}))
            finally:
                provider.shutdown()

    def test_update_variable_success(self) -> None:
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
        request_mocker.put('http://localhost:8000/v1/variables/my_var/', json={'name': 'my_var'})
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=False, polling_interval=timedelta(seconds=60)),
            )
            try:
                config = VariableConfig(
                    name='my_var',
                    labels={'v2': LabeledValue(version=1, serialized_value='"updated"')},
                    rollout=Rollout(labels={'v2': 1.0}),
                    overrides=[],
                )
                result = provider.update_variable('my_var', config)
                assert result.name == 'my_var'
            finally:
                provider.shutdown()

    def test_update_variable_not_found(self) -> None:
        from logfire.variables.abstract import VariableNotFoundError

        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
        request_mocker.put('http://localhost:8000/v1/variables/nonexistent/', status_code=404)
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=False, polling_interval=timedelta(seconds=60)),
            )
            try:
                config = VariableConfig(
                    name='nonexistent',
                    labels={'v1': LabeledValue(version=1, serialized_value='"value"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                )
                with pytest.raises(VariableNotFoundError, match="Variable 'nonexistent' not found"):
                    provider.update_variable('nonexistent', config)
            finally:
                provider.shutdown()

    def test_update_variable_api_error(self) -> None:
        from logfire.variables.abstract import VariableWriteError

        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
        request_mocker.put('http://localhost:8000/v1/variables/my_var/', status_code=500)
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=False, polling_interval=timedelta(seconds=60)),
            )
            try:
                config = VariableConfig(
                    name='my_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"value"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                )
                with pytest.raises(VariableWriteError, match='Failed to update variable'):
                    provider.update_variable('my_var', config)
            finally:
                provider.shutdown()

    def test_delete_variable_success(self) -> None:
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
        request_mocker.delete('http://localhost:8000/v1/variables/my_var/', status_code=204)
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=False, polling_interval=timedelta(seconds=60)),
            )
            try:
                provider.delete_variable('my_var')  # Should not raise
            finally:
                provider.shutdown()

    def test_delete_variable_not_found(self) -> None:
        from logfire.variables.abstract import VariableNotFoundError

        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
        request_mocker.delete('http://localhost:8000/v1/variables/nonexistent/', status_code=404)
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=False, polling_interval=timedelta(seconds=60)),
            )
            try:
                with pytest.raises(VariableNotFoundError, match="Variable 'nonexistent' not found"):
                    provider.delete_variable('nonexistent')
            finally:
                provider.shutdown()

    def test_delete_variable_api_error(self) -> None:
        from logfire.variables.abstract import VariableWriteError

        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
        request_mocker.delete('http://localhost:8000/v1/variables/my_var/', status_code=500)
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=False, polling_interval=timedelta(seconds=60)),
            )
            try:
                with pytest.raises(VariableWriteError, match='Failed to delete variable'):
                    provider.delete_variable('my_var')
            finally:
                provider.shutdown()

    def test_config_to_api_body_with_overrides(self) -> None:
        """Test _config_to_api_body with various condition types."""
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
        request_mocker.post('http://localhost:8000/v1/variables/', json={'name': 'test_var'})
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=False, polling_interval=timedelta(seconds=60)),
            )
            try:
                config = VariableConfig(
                    name='test_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"value"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[
                        RolloutOverride(
                            conditions=[
                                ValueEquals(attribute='attr1', value='val1'),
                                ValueIsIn(attribute='attr2', values=['a', 'b']),
                                ValueMatchesRegex(attribute='attr3', pattern=r'test.*'),
                            ],
                            rollout=Rollout(labels={'v1': 1.0}),
                        )
                    ],
                    description='Test description',
                    json_schema={'type': 'string'},
                )
                provider.create_variable(config)

                # Find the POST request
                post_request = None
                for req in request_mocker.request_history:  # pragma: no branch
                    if req.method == 'POST':  # pragma: no branch
                        post_request = req
                        break

                assert post_request is not None
                body = post_request.json()
                assert body['name'] == 'test_var'
                assert body['description'] == 'Test description'
                assert body['json_schema'] == {'type': 'string'}
                assert 'overrides' in body
                assert len(body['overrides']) == 1
            finally:
                provider.shutdown()

    def test_config_to_api_body_label_ref_types(self) -> None:
        """Test _config_to_api_body with all LabelRef types (latest, code_default, label-to-label)."""
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
        request_mocker.post('http://localhost:8000/v1/variables/', json={'name': 'ref_var'})
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=False, polling_interval=timedelta(seconds=60)),
            )
            try:
                config = VariableConfig(
                    name='ref_var',
                    labels={
                        'production': LabeledValue(version=1, serialized_value='"prod_val"'),
                        'latest_lbl': LabelRef(ref='latest'),
                        'default_lbl': LabelRef(ref='code_default'),
                        'mirror': LabelRef(ref='production'),
                    },
                    rollout=Rollout(labels={'production': 0.5, 'latest_lbl': 0.5}),
                    overrides=[],
                    description=None,
                    json_schema=None,
                )
                provider.create_variable(config)

                post_request = None
                for req in request_mocker.request_history:  # pragma: no branch
                    if req.method == 'POST':  # pragma: no branch
                        post_request = req
                        break

                assert post_request is not None
                body = post_request.json()
                assert body['labels']['production'] == {
                    'target_type': 'version',
                    'version': 1,
                    'serialized_value': '"prod_val"',
                }
                assert body['labels']['latest_lbl'] == {'target_type': 'latest'}
                assert body['labels']['default_lbl'] == {'target_type': 'code_default'}
                assert body['labels']['mirror'] == {'target_type': 'label', 'target_label': 'production'}
            finally:
                provider.shutdown()

    def test_config_to_api_body_empty_labels(self) -> None:
        """Test _config_to_api_body omits labels key when labels is empty."""
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
        request_mocker.post('http://localhost:8000/v1/variables/', json={'name': 'no_label_var'})
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=False, polling_interval=timedelta(seconds=60)),
            )
            try:
                config = VariableConfig(
                    name='no_label_var',
                    labels={},
                    rollout=Rollout(labels={}),
                    overrides=[],
                    description=None,
                    json_schema=None,
                )
                provider.create_variable(config)

                post_request = None
                for req in request_mocker.request_history:  # pragma: no branch
                    if req.method == 'POST':  # pragma: no branch
                        post_request = req
                        break

                assert post_request is not None
                body = post_request.json()
                assert 'labels' not in body
            finally:
                provider.shutdown()

    def test_config_to_api_body_with_key_conditions(self) -> None:
        """Test _config_to_api_body with KeyIsPresent/KeyIsNotPresent conditions."""
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
        request_mocker.post('http://localhost:8000/v1/variables/', json={'name': 'test_var'})
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=False, polling_interval=timedelta(seconds=60)),
            )
            try:
                config = VariableConfig(
                    name='test_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"value"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[
                        RolloutOverride(
                            conditions=[
                                KeyIsPresent(attribute='must_exist'),
                                KeyIsNotPresent(attribute='must_not_exist'),
                            ],
                            rollout=Rollout(labels={'v1': 1.0}),
                        )
                    ],
                )
                provider.create_variable(config)

                # Find the POST request
                post_request = None
                for req in request_mocker.request_history:  # pragma: no branch
                    if req.method == 'POST':  # pragma: no branch
                        post_request = req
                        break

                assert post_request is not None
                body = post_request.json()
                assert 'overrides' in body
                # Check that key conditions are serialized correctly (no value/values/pattern)
                conditions = body['overrides'][0]['conditions']
                assert len(conditions) == 2
                assert conditions[0]['kind'] == 'key-is-present'
                assert conditions[1]['kind'] == 'key-is-not-present'
            finally:
                provider.shutdown()


# =============================================================================
# Test VariablesConfig Alias Cycle Detection
# =============================================================================


class TestVariablesConfigAliases:
    def test_alias_resolution_success(self):
        """Test that aliases resolve correctly when defined on VariableConfig."""
        config = VariablesConfig(
            variables={
                'new_name': VariableConfig(
                    name='new_name',
                    labels={'v1': LabeledValue(version=1, serialized_value='"value"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                    aliases=['old_name'],  # Aliases are now defined on each variable
                ),
            },
        )
        # Access via alias
        result = config.resolve_serialized_value('old_name')
        assert result.value == '"value"'
        assert result.reason == 'resolved'

    def test_multiple_aliases(self):
        """Test that multiple aliases resolve correctly."""
        config = VariablesConfig(
            variables={
                'actual_name': VariableConfig(
                    name='actual_name',
                    labels={'v1': LabeledValue(version=1, serialized_value='"value"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                    aliases=['alias1', 'alias2', 'alias3'],
                ),
            },
        )
        # Access via any alias
        for alias in ['alias1', 'alias2', 'alias3']:
            result = config.resolve_serialized_value(alias)
            assert result.value == '"value"'
            assert result.reason == 'resolved'

    def test_nonexistent_variable_returns_unrecognized(self):
        """Test that nonexistent variable returns unrecognized."""
        config = VariablesConfig(
            variables={
                'real_var': VariableConfig(
                    name='real_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"value"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                ),
            },
        )
        result = config.resolve_serialized_value('nonexistent')
        assert result.value is None
        assert result.reason == 'unrecognized_variable'

    def test_direct_name_takes_precedence(self):
        """Test that direct variable name takes precedence over alias lookup."""
        config = VariablesConfig(
            variables={
                'var_name': VariableConfig(
                    name='var_name',
                    labels={'v1': LabeledValue(version=1, serialized_value='"direct"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                    aliases=['some_alias'],
                ),
            },
        )
        # Direct name access
        result = config.resolve_serialized_value('var_name')
        assert result.value == '"direct"'


# =============================================================================
# Test Base VariableProvider Write Methods (warnings)
# =============================================================================


class TestBaseVariableProviderWriteMethods:
    def test_get_variable_config_returns_none(self):
        """Test default implementation returns None."""
        provider = NoOpVariableProvider()
        assert provider.get_variable_config('any') is None

    def test_get_all_variables_config_returns_empty(self):
        """Test default implementation returns empty config."""

        class MinimalProvider(VariableProvider):
            def get_serialized_value(
                self, variable_name: str, targeting_key: str | None = None, attributes: Mapping[str, Any] | None = None
            ) -> ResolvedVariable[str | None]:
                return ResolvedVariable(name=variable_name, value=None, reason='no_provider')  # pragma: no cover

        provider = MinimalProvider()
        result = provider.get_all_variables_config()
        assert result.variables == {}

    def test_create_variable_warns(self):
        """Test default create_variable emits warning."""

        class MinimalProvider(VariableProvider):
            def get_serialized_value(
                self, variable_name: str, targeting_key: str | None = None, attributes: Mapping[str, Any] | None = None
            ) -> ResolvedVariable[str | None]:
                return ResolvedVariable(name=variable_name, value=None, reason='no_provider')  # pragma: no cover

        provider = MinimalProvider()
        config = VariableConfig(
            name='test',
            labels={'v1': LabeledValue(version=1, serialized_value='"value"')},
            rollout=Rollout(labels={'v1': 1.0}),
            overrides=[],
        )
        with pytest.warns(UserWarning, match='does not persist variable writes'):
            result = provider.create_variable(config)
        assert result.name == 'test'

    def test_update_variable_warns(self):
        """Test default update_variable emits warning."""

        class MinimalProvider(VariableProvider):
            def get_serialized_value(
                self, variable_name: str, targeting_key: str | None = None, attributes: Mapping[str, Any] | None = None
            ) -> ResolvedVariable[str | None]:
                return ResolvedVariable(name=variable_name, value=None, reason='no_provider')  # pragma: no cover

        provider = MinimalProvider()
        config = VariableConfig(
            name='test',
            labels={'v1': LabeledValue(version=1, serialized_value='"value"')},
            rollout=Rollout(labels={'v1': 1.0}),
            overrides=[],
        )
        with pytest.warns(UserWarning, match='does not persist variable writes'):
            result = provider.update_variable('test', config)
        assert result.name == 'test'

    def test_delete_variable_warns(self):
        """Test default delete_variable emits warning."""

        class MinimalProvider(VariableProvider):
            def get_serialized_value(
                self, variable_name: str, targeting_key: str | None = None, attributes: Mapping[str, Any] | None = None
            ) -> ResolvedVariable[str | None]:
                return ResolvedVariable(name=variable_name, value=None, reason='no_provider')  # pragma: no cover

        provider = MinimalProvider()
        with pytest.warns(UserWarning, match='does not persist variable writes'):
            provider.delete_variable('test')

    def test_batch_update_delegates(self):
        """Test batch_update calls individual methods."""

        class TrackingProvider(VariableProvider):
            def __init__(self):
                self.created: list[str] = []
                self.updated: list[str] = []
                self.deleted: list[str] = []
                self.configs: dict[str, VariableConfig] = {}

            def get_serialized_value(
                self, variable_name: str, targeting_key: str | None = None, attributes: Mapping[str, Any] | None = None
            ) -> ResolvedVariable[str | None]:
                return ResolvedVariable(name=variable_name, value=None, reason='no_provider')  # pragma: no cover

            def get_variable_config(self, name: str) -> VariableConfig | None:
                return self.configs.get(name)

            def create_variable(self, config: VariableConfig) -> VariableConfig:
                self.created.append(config.name)
                self.configs[config.name] = config
                return config

            def update_variable(self, name: str, config: VariableConfig) -> VariableConfig:
                self.updated.append(name)
                self.configs[name] = config
                return config

            def delete_variable(self, name: str) -> None:
                self.deleted.append(name)
                self.configs.pop(name, None)

        provider = TrackingProvider()
        # Pre-create an existing var
        provider.configs['existing'] = VariableConfig(
            name='existing',
            labels={'v1': LabeledValue(version=1, serialized_value='"old"')},
            rollout=Rollout(labels={'v1': 1.0}),
            overrides=[],
        )

        updates: dict[str, VariableConfig | None] = {
            'new_var': VariableConfig(
                name='new_var',
                labels={'v1': LabeledValue(version=1, serialized_value='"new"')},
                rollout=Rollout(labels={'v1': 1.0}),
                overrides=[],
            ),
            'existing': VariableConfig(
                name='existing',
                labels={'v2': LabeledValue(version=1, serialized_value='"updated"')},
                rollout=Rollout(labels={'v2': 1.0}),
                overrides=[],
            ),
            'to_delete': None,
        }
        # Add to_delete to configs first
        provider.configs['to_delete'] = VariableConfig(
            name='to_delete',
            labels={'v1': LabeledValue(version=1, serialized_value='"value"')},
            rollout=Rollout(labels={'v1': 1.0}),
            overrides=[],
        )

        provider.batch_update(updates)

        assert 'new_var' in provider.created
        assert 'existing' in provider.updated
        assert 'to_delete' in provider.deleted


# =============================================================================
# Test NoOpVariableProvider push/validate
# =============================================================================


class TestNoOpVariableProviderPushValidate:
    def test_push_variables_prints_message(self, capsys: pytest.CaptureFixture[str], config_kwargs: dict[str, Any]):
        lf = logfire.configure(**config_kwargs)
        provider = NoOpVariableProvider()
        var = lf.var(name='test', default='default', type=str)
        result = provider.push_variables([var])
        assert result is False
        captured = capsys.readouterr()
        assert 'No variable provider configured' in captured.out

    def test_validate_variables_returns_empty_report(self, config_kwargs: dict[str, Any]):
        lf = logfire.configure(**config_kwargs)
        provider = NoOpVariableProvider()
        var = lf.var(name='test', default='default', type=str)
        result = provider.validate_variables([var])
        # NoOpVariableProvider returns an empty report (is_valid=True, no variables checked)
        assert result.is_valid
        assert result.variables_checked == 0
        assert result.errors == []
        assert result.variables_not_on_server == []


# =============================================================================
# Test push_variables Method
# =============================================================================


class TestPushVariables:
    def test_push_variables_empty_list(self, capsys: pytest.CaptureFixture[str]):
        """Test push_variables with empty variables list."""
        provider = LocalVariableProvider(VariablesConfig(variables={}))
        result = provider.push_variables([])
        assert result is False
        captured = capsys.readouterr()
        assert 'No variables to push' in captured.out

    def test_push_variables_no_changes(self, capsys: pytest.CaptureFixture[str], config_kwargs: dict[str, Any]):
        """Test push_variables when server is up to date."""
        server_config = VariablesConfig(
            variables={
                'my_var': VariableConfig(
                    name='my_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"value"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                    json_schema={'type': 'string'},
                ),
            }
        )
        provider = LocalVariableProvider(server_config)
        lf = logfire.configure(**config_kwargs)
        var = lf.var(name='my_var', default='default', type=str)
        result = provider.push_variables([var])
        assert result is False
        captured = capsys.readouterr()
        assert 'No changes needed' in captured.out

    def test_push_variables_create_new(self, capsys: pytest.CaptureFixture[str], config_kwargs: dict[str, Any]):
        """Test push_variables creating a new variable."""
        provider = LocalVariableProvider(VariablesConfig(variables={}))
        lf = logfire.configure(**config_kwargs)
        var = lf.var(name='new_var', default='default', type=str, description='A new variable for testing')
        result = provider.push_variables([var], yes=True)
        assert result is True
        captured = capsys.readouterr()
        assert 'Variables to CREATE' in captured.out
        assert 'new_var' in captured.out
        assert 'A new variable for testing' in captured.out or 'Description' in captured.out
        assert 'new_var' in provider._config.variables

    def test_push_variables_create_with_function_default(
        self, capsys: pytest.CaptureFixture[str], config_kwargs: dict[str, Any]
    ):
        """Test push_variables with a function default (no default label)."""

        def resolve_fn(targeting_key: str | None, attributes: Mapping[str, Any] | None) -> str:
            return 'computed'  # pragma: no cover

        provider = LocalVariableProvider(VariablesConfig(variables={}))
        lf = logfire.configure(**config_kwargs)
        var = lf.var(name='fn_var', default=resolve_fn, type=str)
        result = provider.push_variables([var], yes=True)
        assert result is True
        captured = capsys.readouterr()
        assert 'No example value' in captured.out

    def test_push_variables_update_schema(self, capsys: pytest.CaptureFixture[str], config_kwargs: dict[str, Any]):
        """Test push_variables updating schema."""
        server_config = VariablesConfig(
            variables={
                'my_var': VariableConfig(
                    name='my_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='123')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                    json_schema={'type': 'integer'},  # Old schema
                ),
            }
        )
        provider = LocalVariableProvider(server_config)
        lf = logfire.configure(**config_kwargs)
        # Now we want it to be a string
        var = lf.var(name='my_var', default='default', type=str)
        result = provider.push_variables([var], yes=True, strict=False)
        assert result is True
        captured = capsys.readouterr()
        assert 'Variables to UPDATE' in captured.out

    def test_push_variables_update_with_incompatible_labels(
        self, capsys: pytest.CaptureFixture[str], config_kwargs: dict[str, Any]
    ):
        """Test push_variables with incompatible labels warning."""
        server_config = VariablesConfig(
            variables={
                'my_var': VariableConfig(
                    name='my_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"not_an_int"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                    json_schema={'type': 'string'},
                ),
            }
        )
        provider = LocalVariableProvider(server_config)
        lf = logfire.configure(**config_kwargs)
        # Changing from string to int - existing label is incompatible
        var = lf.var(name='my_var', default=0, type=int)
        result = provider.push_variables([var], yes=True, strict=False)
        assert result is True
        captured = capsys.readouterr()
        assert 'Warning' in captured.out or 'Incompatible' in captured.out

    def test_push_variables_fails_with_incompatible_by_default(
        self, capsys: pytest.CaptureFixture[str], config_kwargs: dict[str, Any]
    ):
        """Test push_variables fails with incompatible labels by default."""
        server_config = VariablesConfig(
            variables={
                'my_var': VariableConfig(
                    name='my_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"not_an_int"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                    json_schema={'type': 'string'},
                ),
            }
        )
        provider = LocalVariableProvider(server_config)
        lf = logfire.configure(**config_kwargs)
        var = lf.var(name='my_var', default=0, type=int)
        result = provider.push_variables([var])
        assert result is False
        captured = capsys.readouterr()
        # Error message may go to stdout or stderr depending on implementation
        all_output = captured.out + captured.err
        assert 'Error' in all_output or 'strict' in all_output.lower()

    def test_push_variables_both_schema_and_unchanged_incompatible(
        self, capsys: pytest.CaptureFixture[str], config_kwargs: dict[str, Any]
    ):
        """Test push_variables message when both schema-change and unchanged variables have incompatible labels (line 1035)."""
        server_config = VariablesConfig(
            variables={
                'schema_change_var': VariableConfig(
                    name='schema_change_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"not_an_int"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                    json_schema={'type': 'string'},  # Old schema
                ),
                'unchanged_var': VariableConfig(
                    name='unchanged_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"not_an_int"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                    json_schema={'type': 'integer'},  # Same schema as local
                ),
            }
        )
        provider = LocalVariableProvider(server_config)
        lf = logfire.configure(**config_kwargs)
        # schema_change_var: was string, now int → update_schema with incompatible label
        var1 = lf.var(name='schema_change_var', default=0, type=int)
        # unchanged_var: same schema (int) but label value is incompatible
        var2 = lf.var(name='unchanged_var', default=0, type=int)
        result = provider.push_variables([var1, var2], yes=True, strict=False)
        assert result is True
        captured = capsys.readouterr()
        assert 'incompatible with the variable types' in captured.out
        assert 'schema changes will make additional values incompatible' in captured.out

    def test_push_variables_only_unchanged_incompatible(
        self, capsys: pytest.CaptureFixture[str], config_kwargs: dict[str, Any]
    ):
        """Test push_variables message when only unchanged variables have incompatible labels (line 1039)."""
        server_config = VariablesConfig(
            variables={
                'unchanged_var': VariableConfig(
                    name='unchanged_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"not_an_int"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                    json_schema={'type': 'integer'},  # Same schema as local
                ),
            }
        )
        provider = LocalVariableProvider(server_config)
        lf = logfire.configure(**config_kwargs)
        # Create a new var to ensure there are changes (so push proceeds)
        var_new = lf.var(name='new_var', default='hello', type=str)
        var_unchanged = lf.var(name='unchanged_var', default=0, type=int)
        result = provider.push_variables([var_new, var_unchanged], yes=True, strict=False)
        assert result is True
        captured = capsys.readouterr()
        assert 'incompatible with the variable types (schema unchanged)' in captured.out

    def test_push_variables_dry_run(self, capsys: pytest.CaptureFixture[str], config_kwargs: dict[str, Any]):
        """Test push_variables dry run mode."""
        provider = LocalVariableProvider(VariablesConfig(variables={}))
        lf = logfire.configure(**config_kwargs)
        var = lf.var(name='new_var', default='default', type=str)
        result = provider.push_variables([var], dry_run=True)
        assert result is True
        captured = capsys.readouterr()
        assert 'Dry run mode' in captured.out
        # Variable should NOT be created
        assert 'new_var' not in provider._config.variables

    def test_push_variables_orphaned_server_variables(
        self, capsys: pytest.CaptureFixture[str], config_kwargs: dict[str, Any]
    ):
        """Test push_variables shows orphaned server variables."""
        server_config = VariablesConfig(
            variables={
                'orphaned_var': VariableConfig(
                    name='orphaned_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"value"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                ),
            }
        )
        provider = LocalVariableProvider(server_config)
        lf = logfire.configure(**config_kwargs)
        # Push a different variable, orphaned_var is not in local code
        var = lf.var(name='local_var', default='default', type=str)
        result = provider.push_variables([var], yes=True)
        assert result is True
        captured = capsys.readouterr()
        assert 'Server-only variables' in captured.out or 'orphaned_var' in captured.out

    def test_push_variables_description_differences(
        self, capsys: pytest.CaptureFixture[str], config_kwargs: dict[str, Any]
    ):
        """Test push_variables shows description differences."""
        server_config = VariablesConfig(
            variables={
                'my_var': VariableConfig(
                    name='my_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"value"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                    description='Old description',
                    json_schema={'type': 'string'},
                ),
            }
        )
        provider = LocalVariableProvider(server_config)
        lf = logfire.configure(**config_kwargs)
        var = lf.var(name='my_var', default='default', type=str, description='New description')
        provider.push_variables([var], yes=True)
        captured = capsys.readouterr()
        assert 'Description differences' in captured.out or 'description' in captured.out.lower()


# =============================================================================
# Test validate_variables Method
# =============================================================================


class TestValidateVariables:
    def test_validate_variables_empty_list(self):
        """Test validate_variables with empty variables list."""
        provider = LocalVariableProvider(VariablesConfig(variables={}))
        result = provider.validate_variables([])
        assert result.is_valid
        assert result.variables_checked == 0
        assert result.errors == []
        assert result.variables_not_on_server == []

    def test_validate_variables_all_valid(self, config_kwargs: dict[str, Any]):
        """Test validate_variables with all valid labels."""
        server_config = VariablesConfig(
            variables={
                'my_var': VariableConfig(
                    name='my_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"valid_string"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                ),
            }
        )
        provider = LocalVariableProvider(server_config)
        lf = logfire.configure(**config_kwargs)
        var = lf.var(name='my_var', default='default', type=str)
        result = provider.validate_variables([var])
        assert result.is_valid
        assert result.variables_checked == 1
        assert result.errors == []
        assert result.variables_not_on_server == []

    def test_validate_variables_with_errors(self, config_kwargs: dict[str, Any]):
        """Test validate_variables with validation errors."""
        server_config = VariablesConfig(
            variables={
                'my_var': VariableConfig(
                    name='my_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"not_an_int"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                ),
            }
        )
        provider = LocalVariableProvider(server_config)
        lf = logfire.configure(**config_kwargs)
        var = lf.var(name='my_var', default=0, type=int)
        result = provider.validate_variables([var])
        assert not result.is_valid
        assert len(result.errors) == 1
        assert result.errors[0].variable_name == 'my_var'
        assert result.errors[0].label == 'v1'
        # Check that format() produces output about the error
        formatted = result.format(colors=False)
        assert 'my_var' in formatted
        assert 'v1' in formatted

    def test_validate_variables_not_on_server(self, config_kwargs: dict[str, Any]):
        """Test validate_variables with variables not on server."""
        provider = LocalVariableProvider(VariablesConfig(variables={}))
        lf = logfire.configure(**config_kwargs)
        var = lf.var(name='missing_var', default='default', type=str)
        result = provider.validate_variables([var])
        assert not result.is_valid
        assert 'missing_var' in result.variables_not_on_server
        # Check that format() produces output about missing variable
        formatted = result.format(colors=False)
        assert 'missing_var' in formatted
        assert 'Not Found' in formatted or 'not on server' in formatted.lower()

    def test_validate_variables_description_differences(self, config_kwargs: dict[str, Any]):
        """Test validate_variables shows description differences."""
        server_config = VariablesConfig(
            variables={
                'my_var': VariableConfig(
                    name='my_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"value"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                    description='Server description',
                ),
            }
        )
        provider = LocalVariableProvider(server_config)
        lf = logfire.configure(**config_kwargs)
        var = lf.var(name='my_var', default='default', type=str, description='Local description')
        result = provider.validate_variables([var])
        # The variable is valid (labels match) but has description differences
        assert result.is_valid  # No validation errors
        assert len(result.description_differences) == 1
        assert result.description_differences[0].variable_name == 'my_var'
        assert result.description_differences[0].local_description == 'Local description'
        assert result.description_differences[0].server_description == 'Server description'
        # Check that format() produces output about description differences
        formatted = result.format(colors=False)
        assert 'description' in formatted.lower() or 'my_var' in formatted


# =============================================================================
# Test Error Handling in push_variables and validate_variables
# =============================================================================


class TestPushValidateErrorHandling:
    """Test error handling in push_variables and validate_variables methods."""

    def test_push_variables_refresh_error(self, capsys: pytest.CaptureFixture[str], config_kwargs: dict[str, Any]):
        """Test push_variables handles refresh errors gracefully."""

        class FailingRefreshProvider(VariableProvider):
            def get_serialized_value(
                self, variable_name: str, targeting_key: str | None = None, attributes: Mapping[str, Any] | None = None
            ) -> ResolvedVariable[str | None]:
                return ResolvedVariable(name=variable_name, value=None, reason='no_provider')  # pragma: no cover

            def refresh(self, force: bool = False):
                raise RuntimeError('Refresh failed!')

            def get_all_variables_config(self) -> VariablesConfig:
                return VariablesConfig(variables={})

        provider = FailingRefreshProvider()
        lf = logfire.configure(**config_kwargs)
        var = lf.var(name='test_var', default='default', type=str)
        # Should not crash, should print warning
        provider.push_variables([var], yes=True)
        captured = capsys.readouterr()
        # Output may go to stdout or stderr depending on implementation
        all_output = captured.out + captured.err
        assert 'Could not refresh provider' in all_output or 'Warning' in all_output

    def test_push_variables_get_all_config_error(
        self, capsys: pytest.CaptureFixture[str], config_kwargs: dict[str, Any]
    ):
        """Test push_variables handles get_all_variables_config errors."""

        class FailingConfigProvider(VariableProvider):
            def get_serialized_value(
                self, variable_name: str, targeting_key: str | None = None, attributes: Mapping[str, Any] | None = None
            ) -> ResolvedVariable[str | None]:
                return ResolvedVariable(name=variable_name, value=None, reason='no_provider')  # pragma: no cover

            def get_all_variables_config(self) -> VariablesConfig:
                raise RuntimeError('Config fetch failed!')

        provider = FailingConfigProvider()
        lf = logfire.configure(**config_kwargs)
        var = lf.var(name='test_var', default='default', type=str)
        result = provider.push_variables([var])
        assert result is False
        captured = capsys.readouterr()
        # Output may go to stdout or stderr depending on implementation
        all_output = captured.out + captured.err
        assert 'Error fetching current config' in all_output

    def test_push_variables_apply_changes_error(
        self, capsys: pytest.CaptureFixture[str], config_kwargs: dict[str, Any]
    ):
        """Test push_variables handles apply changes errors."""

        class FailingApplyProvider(VariableProvider):
            def get_serialized_value(
                self, variable_name: str, targeting_key: str | None = None, attributes: Mapping[str, Any] | None = None
            ) -> ResolvedVariable[str | None]:
                return ResolvedVariable(name=variable_name, value=None, reason='no_provider')  # pragma: no cover

            def get_all_variables_config(self) -> VariablesConfig:
                return VariablesConfig(variables={})

            def create_variable(self, config: VariableConfig) -> VariableConfig:
                raise RuntimeError('Create failed!')

        provider = FailingApplyProvider()
        lf = logfire.configure(**config_kwargs)
        var = lf.var(name='new_var', default='default', type=str)
        result = provider.push_variables([var], yes=True)
        assert result is False
        captured = capsys.readouterr()
        # Output may go to stdout or stderr depending on implementation
        all_output = captured.out + captured.err
        assert 'Error applying changes' in all_output

    def test_validate_variables_refresh_error(self, config_kwargs: dict[str, Any]):
        """Test validate_variables propagates refresh errors."""

        class FailingRefreshProvider(VariableProvider):
            def get_serialized_value(
                self, variable_name: str, targeting_key: str | None = None, attributes: Mapping[str, Any] | None = None
            ) -> ResolvedVariable[str | None]:
                return ResolvedVariable(name=variable_name, value=None, reason='no_provider')  # pragma: no cover

            def refresh(self, force: bool = False):
                raise RuntimeError('Refresh failed!')

            def get_all_variables_config(self) -> VariablesConfig:
                return VariablesConfig(variables={})  # pragma: no cover

        provider = FailingRefreshProvider()
        lf = logfire.configure(**config_kwargs)
        var = lf.var(name='test_var', default='default', type=str)
        # Exception should propagate for CI automation
        with pytest.raises(RuntimeError, match='Refresh failed'):
            provider.validate_variables([var])

    def test_validate_variables_get_all_config_error(self, config_kwargs: dict[str, Any]):
        """Test validate_variables propagates get_all_variables_config errors."""

        class FailingConfigProvider(VariableProvider):
            def get_serialized_value(
                self, variable_name: str, targeting_key: str | None = None, attributes: Mapping[str, Any] | None = None
            ) -> ResolvedVariable[str | None]:
                return ResolvedVariable(name=variable_name, value=None, reason='no_provider')  # pragma: no cover

            def get_all_variables_config(self) -> VariablesConfig:
                raise RuntimeError('Config fetch failed!')

        provider = FailingConfigProvider()
        lf = logfire.configure(**config_kwargs)
        var = lf.var(name='test_var', default='default', type=str)
        # Exception should propagate for CI automation
        with pytest.raises(RuntimeError, match='Config fetch failed'):
            provider.validate_variables([var])


# =============================================================================
# Test Additional Edge Cases for Coverage
# =============================================================================


class TestAdditionalEdgeCases:
    def test_push_variables_with_compatible_labels(
        self, capsys: pytest.CaptureFixture[str], config_kwargs: dict[str, Any]
    ):
        """Test push_variables when existing labels are compatible with the new schema."""
        # Server has a string variable with string labels
        server_config = VariablesConfig(
            variables={
                'my_var': VariableConfig(
                    name='my_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"compatible_value"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                    json_schema={'type': 'integer'},  # Old schema is integer
                ),
            }
        )
        provider = LocalVariableProvider(server_config)
        lf = logfire.configure(**config_kwargs)
        # Local expects a string - variant is compatible since it's a valid JSON string
        var = lf.var(name='my_var', default='default', type=str)
        result = provider.push_variables([var], yes=True)
        # This should succeed since the variant can deserialize to string
        assert result is True
        captured = capsys.readouterr()
        # The variant '"compatible_value"' should be compatible with type str
        assert 'Variables to UPDATE' in captured.out

    def test_variable_get_with_active_trace(self, config_kwargs: dict[str, Any]):
        """Test that variable.get() uses trace_id as targeting_key when in active span."""
        from opentelemetry import trace

        lf = logfire.configure(**config_kwargs)
        var = lf.var(name='test_var', default='default', type=str)

        # Create a real trace context using the logfire instance
        with lf.span('test_span'):
            current_span = trace.get_current_span()
            trace_id = current_span.get_span_context().trace_id
            # Verify we have an active trace
            assert trace_id != 0

            # Call get() - should use trace_id as targeting_key
            result = var.get()

            # The targeting_key should be set from the trace_id
            # We can't easily verify the exact targeting_key used internally,
            # but we can verify the call succeeded and the span was created
            assert result.value == 'default'  # Falls back to default since no config

    def test_format_validation_report_with_missing_variable(self, config_kwargs: dict[str, Any]):
        """Test validate_variables when variable is not on server."""
        # Create a config that will report "not on server"
        server_config = VariablesConfig(variables={})
        provider = LocalVariableProvider(server_config)
        lf = logfire.configure(**config_kwargs)
        var = lf.var(name='missing_var', default='default', type=str)
        result = provider.validate_variables([var])
        assert not result.is_valid
        assert 'missing_var' in result.variables_not_on_server
        # Test formatting
        formatted = result.format(colors=False)
        assert 'missing_var' in formatted

    def test_format_validation_report_with_many_error_lines(self, config_kwargs: dict[str, Any]):
        """Test validate_variables formatting when error has many lines."""
        # Create a config where variant validation will produce a multi-line error
        server_config = VariablesConfig(
            variables={
                'complex_var': VariableConfig(
                    name='complex_var',
                    labels={
                        'v1': LabeledValue(
                            version=1,
                            # This JSON won't validate against a complex Pydantic model
                            serialized_value='{"invalid": "structure", "with": "many", "fields": "that", "are": "wrong"}',
                        )
                    },
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                ),
            }
        )
        provider = LocalVariableProvider(server_config)
        lf = logfire.configure(**config_kwargs)

        # Create a variable with a complex type that will generate multi-line errors
        class ComplexModel(BaseModel):
            required_field: str
            another_required: int
            yet_another: list[str]
            nested: dict[str, int]

        var = lf.var(
            name='complex_var',
            default=ComplexModel(required_field='x', another_required=1, yet_another=[], nested={}),
            type=ComplexModel,
        )
        result = provider.validate_variables([var])
        assert not result.is_valid
        assert len(result.errors) > 0
        # Check formatting with multi-line error
        formatted = result.format(colors=False)
        assert 'complex_var' in formatted
        assert 'v1' in formatted


class TestVariableToConfig:
    """Tests for Variable.to_config() method."""

    def test_to_config(self, config_kwargs: dict[str, Any]):
        """Test converting a Variable to VariableConfig."""
        lf = logfire.configure(**config_kwargs)
        var = lf.var(name='my_var', type=str, default='hello', description='Test desc')
        config = var.to_config()
        assert config.name == 'my_var'
        assert config.description == 'Test desc'
        assert config.example == '"hello"'
        assert config.labels == {}
        assert config.rollout.labels == {}
        assert config.overrides == []

    def test_to_config_with_function_default(self, config_kwargs: dict[str, Any]):
        """Test to_config when default is a function."""
        lf = logfire.configure(**config_kwargs)

        def my_resolver(targeting_key: str | None, attributes: Mapping[str, Any] | None) -> int:
            return 99  # pragma: no cover

        var = lf.var(name='func_var', type=int, default=my_resolver)
        config = var.to_config()
        assert config.name == 'func_var'
        # Example should be None when default is a function
        assert config.example is None

    def test_to_config_with_unserializable_default(self, config_kwargs: dict[str, Any]):
        """to_config() tolerates a non-serializable default (example=None) instead of raising.

        Resolution already degrades to no example for such a default, so building a config
        (e.g. for variables_push) must not crash where resolution wouldn't.
        """
        lf = logfire.configure(**config_kwargs)
        var = lf.var(name='opaque', type=object, default=object())
        config = var.to_config()
        assert config.name == 'opaque'
        assert config.example is None


# =============================================================================
# Tests for additional coverage
# =============================================================================


class TestIsResolveFunctionEdgeCases:
    """Test edge cases in is_resolve_function."""

    def test_uninspectable_callable(self):
        """Callables that raise ValueError from inspect.signature return False."""

        class Uninspectable:
            def __call__(self) -> None:
                pass  # pragma: no cover

            __signature__: Any = 'not a signature'

        assert is_resolve_function(Uninspectable()) is False

    def test_no_params(self):
        """A callable with no parameters is not a resolve function."""

        def no_args():
            pass  # pragma: no cover

        assert is_resolve_function(no_args) is False

    def test_var_positional(self):
        """A callable with *args counts as a resolve function."""

        def with_args(*args: Any):
            pass  # pragma: no cover

        assert is_resolve_function(with_args) is True

    def test_var_positional_with_required(self):
        """A callable with 3 required args + *args is not a resolve function."""

        def three_required(a: Any, b: Any, c: Any, *args: Any):
            pass  # pragma: no cover

        assert is_resolve_function(three_required) is False

    def test_var_keyword_only(self):
        """**kwargs doesn't count toward positional."""

        def two_pos_with_kwargs(a: Any, b: Any, **kwargs: Any):
            pass  # pragma: no cover

        assert is_resolve_function(two_pos_with_kwargs) is True

    def test_optional_positional(self):
        """A callable with one required and one optional positional param."""

        def one_required_one_optional(a: Any, b: Any = None):
            pass  # pragma: no cover

        assert is_resolve_function(one_required_one_optional) is True

    def test_all_optional(self):
        """A callable with two optional positional params."""

        def both_optional(a: Any = 1, b: Any = 2):
            pass  # pragma: no cover

        assert is_resolve_function(both_optional) is True

    def test_keyword_only_param(self):
        """Keyword-only params don't affect positional count."""

        def with_keyword_only(a: Any, b: Any, *, c: Any):
            pass  # pragma: no cover

        assert is_resolve_function(with_keyword_only) is True


class TestVariableGetReprFallback:
    """Test that variable.get() falls back to repr() when dump_json fails."""

    def test_repr_fallback_when_dump_json_fails(self, config_kwargs: dict[str, Any]):
        """When type_adapter.dump_json raises, we fall back to repr()."""
        from unittest.mock import patch

        variables_config = VariablesConfig(
            variables={
                'repr_var': VariableConfig(
                    name='repr_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"hello"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                ),
            }
        )
        config_kwargs['variables'] = LocalVariablesOptions(config=variables_config, instrument=True)
        lf = logfire.configure(**config_kwargs)
        var = lf.var(name='repr_var', default='default', type=str)

        # Patch dump_json to raise an exception
        with patch.object(var.type_adapter, 'dump_json', side_effect=RuntimeError('Cannot serialize')):
            result = var.get()
            # Value should still be resolved correctly
            assert result.value == 'hello'


class TestValidationReportHasErrors:
    """Test the has_errors property of ValidationReport."""

    def test_has_errors_with_errors(self):
        """has_errors returns True when there are validation errors."""
        from logfire.variables.abstract import LabelValidationError, ValidationReport

        report = ValidationReport(
            errors=[LabelValidationError(variable_name='test', label='staging', error=ValueError('bad'))],
            variables_checked=1,
            variables_not_on_server=[],
            description_differences=[],
        )
        assert report.has_errors is True

    def test_has_errors_without_errors(self):
        """has_errors returns False when validation passed."""
        from logfire.variables.abstract import ValidationReport

        report = ValidationReport(
            errors=[],
            variables_checked=1,
            variables_not_on_server=[],
            description_differences=[],
        )
        assert report.has_errors is False

    def test_has_errors_with_variables_not_on_server(self):
        """has_errors returns True when variables are not on the server."""
        from logfire.variables.abstract import ValidationReport

        report = ValidationReport(
            errors=[],
            variables_checked=1,
            variables_not_on_server=['missing'],
            description_differences=[],
        )
        assert report.has_errors is True


class TestGetSerializedValueForVariantUnknown:
    """Test get_serialized_value_for_label when the variable doesn't exist."""

    def test_unknown_variable_returns_unrecognized(self):
        """Default implementation returns unrecognized when variable config is None."""
        provider = NoOpVariableProvider()
        result = provider.get_serialized_value_for_label('nonexistent', 'v1')
        assert result.value is None
        assert result.reason == 'unrecognized_variable'


class TestBaseVariableProviderTypesMethods:
    """Test base VariableProvider methods for variable types."""

    def test_list_variable_types_warns(self):
        """Default list_variable_types emits warning and returns empty dict."""

        class MinimalProvider(VariableProvider):
            def get_serialized_value(
                self, variable_name: str, targeting_key: str | None = None, attributes: Mapping[str, Any] | None = None
            ) -> ResolvedVariable[str | None]:
                return ResolvedVariable(name=variable_name, value=None, reason='no_provider')  # pragma: no cover

        provider = MinimalProvider()
        with pytest.warns(UserWarning, match='does not support variable types'):
            result = provider.list_variable_types()
        assert result == {}

    def test_get_variable_type(self):
        """Default get_variable_type delegates to list_variable_types."""

        class MinimalProvider(VariableProvider):
            def get_serialized_value(
                self, variable_name: str, targeting_key: str | None = None, attributes: Mapping[str, Any] | None = None
            ) -> ResolvedVariable[str | None]:
                return ResolvedVariable(name=variable_name, value=None, reason='no_provider')  # pragma: no cover

        provider = MinimalProvider()
        with pytest.warns(UserWarning, match='does not support variable types'):
            result = provider.get_variable_type('some_type')
        assert result is None

    def test_upsert_variable_type_warns(self):
        """Default upsert_variable_type emits warning and returns config."""
        from logfire.variables.config import VariableTypeConfig

        class MinimalProvider(VariableProvider):
            def get_serialized_value(
                self, variable_name: str, targeting_key: str | None = None, attributes: Mapping[str, Any] | None = None
            ) -> ResolvedVariable[str | None]:
                return ResolvedVariable(name=variable_name, value=None, reason='no_provider')  # pragma: no cover

        provider = MinimalProvider()
        config = VariableTypeConfig(name='test_type', json_schema={'type': 'string'})
        with pytest.warns(UserWarning, match='does not persist variable type writes'):
            result = provider.upsert_variable_type(config)
        assert result.name == 'test_type'


class TestNegativeRolloutWeights:
    """Test that negative rollout weights are rejected."""

    def test_negative_weight_raises_validation_error(self):
        """Negative variant proportions should raise."""
        with pytest.raises(ValidationError, match='Label proportions must not be negative'):
            VariableConfig.model_validate(
                {
                    'name': 'test',
                    'labels': {'v1': {'version': 1, 'serialized_value': '"value"'}},
                    'rollout': {'labels': {'v1': -0.5}},
                    'overrides': [],
                }
            )

    @pytest.mark.parametrize('weight', [float('nan'), float('inf'), -float('inf')])
    def test_flag_nonfinite_weight_raises_validation_error(self, weight: float):
        """Reject weights that the random selector cannot evaluate safely."""
        with pytest.raises(ValidationError, match='Label proportions must be finite'):
            Rollout(labels={'enabled': weight})


def test_flag_long_label_reference_chain() -> None:
    """Valid label chains must not be limited by the Python call stack."""
    config = VariableConfig(
        name='long_chain',
        labels={
            **{f'label_{i}': LabelRef(ref=f'label_{i + 1}') for i in range(1200)},
            'label_1200': LabeledValue(version=2, serialized_value='true'),
        },
        rollout=Rollout(labels={'label_0': 1}),
        overrides=[],
    )
    assert config.resolve_value('subject') == ('true', 'label_0', 2)


def test_flag_selector_keeps_rule_evaluation_lazy(monkeypatch: pytest.MonkeyPatch) -> None:
    """Do not inspect conditions after the first matching rule."""
    evaluated: list[str] = []

    def matches(condition: ValueEquals, attributes: Any) -> bool:
        evaluated.append(condition.attribute)
        return True

    monkeypatch.setattr(ValueEquals, 'matches', matches)
    config = VariableConfig(
        name='lazy_rules',
        rollout=Rollout(),
        overrides=[
            RolloutOverride(conditions=[ValueEquals(attribute=attribute, value=True)], rollout=Rollout())
            for attribute in ('first', 'later')
        ],
    )
    selected, matched = config._select_rollout_with_match({})
    assert matched is True
    assert selected is config.overrides[0].rollout
    assert evaluated == ['first']


class TestGetDefaultTypeName:
    """Test get_default_type_name function."""

    def test_class_type(self):
        from logfire.variables.config import get_default_type_name

        assert get_default_type_name(int) == 'int'

    def test_non_class_type(self):
        from typing import Union

        from logfire.variables.config import get_default_type_name

        # Union types are not `type` instances
        for type_ in (Union[int, str], int | str):  # noqa: UP007
            result = get_default_type_name(type_)
            assert isinstance(result, str)
            assert result  # Should be a non-empty string


class TestGetSourceHint:
    """Test get_source_hint function."""

    def test_class_with_module(self):
        from pydantic import BaseModel

        from logfire.variables.config import get_source_hint

        class MyModel(BaseModel):
            x: int

        hint = get_source_hint(MyModel)
        assert hint is not None
        assert 'MyModel' in hint

    def test_non_class(self):
        from logfire.variables.config import get_source_hint

        assert get_source_hint('not a type') is None


@pytest.mark.filterwarnings('ignore::pytest.PytestUnhandledThreadExceptionWarning')
class TestRemoteProviderForceRefreshEvent:
    """Test the force refresh event (SSE trigger)."""

    def test_force_refresh_via_worker(self):
        """When _force_refresh_event is set, the worker makes a forced fetch."""
        request_mocker = requests_mock_module.Mocker()
        adapter = request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=False,
                    polling_interval=timedelta(seconds=60),  # Long poll so worker won't auto-refresh
                ),
            )
            try:
                # Start the provider to launch the worker thread
                provider.start(None)

                # Wait for initial fetch
                start_time = time.time()
                while adapter.call_count < 1:
                    if time.time() - start_time > 5:  # pragma: no cover
                        raise AssertionError(f'Timed out, call_count={adapter.call_count}')
                    time.sleep(0.01)  # pragma: no cover

                initial_count = adapter.call_count

                # Simulate an SSE event triggering a force refresh
                provider._force_refresh_event.set()
                provider._worker_awaken.set()  # Wake the worker

                # Wait for the forced fetch
                start_time = time.time()
                while adapter.call_count <= initial_count:
                    if time.time() - start_time > 5:  # pragma: no cover
                        raise AssertionError(f'Timed out, call_count={adapter.call_count}')
                    time.sleep(0.01)  # pragma: no cover

                # Force refresh event should have been cleared by the worker
                assert not provider._force_refresh_event.is_set()
                assert adapter.call_count > initial_count
            finally:
                provider.shutdown()


@pytest.mark.filterwarnings('ignore::pytest.PytestUnhandledThreadExceptionWarning')
class TestRemoteProviderConditionExtraFields:
    """Test _condition_extra_fields with various condition types."""

    def test_value_does_not_equal_condition(self):
        """Test ValueDoesNotEqual serialization."""
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
        post_adapter = request_mocker.post('http://localhost:8000/v1/variables/', json={'name': 'test'})
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=False, polling_interval=timedelta(seconds=60)),
            )
            try:
                config = VariableConfig(
                    name='test',
                    labels={'v1': LabeledValue(version=1, serialized_value='"value"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[
                        RolloutOverride(
                            conditions=[
                                ValueDoesNotEqual(attribute='status', value='blocked'),
                                ValueIsNotIn(attribute='region', values=['eu', 'us']),
                                ValueDoesNotMatchRegex(attribute='email', pattern=r'@test\.com$'),
                            ],
                            rollout=Rollout(labels={'v1': 1.0}),
                        )
                    ],
                )
                provider.create_variable(config)

                assert post_adapter.last_request is not None
                body = post_adapter.last_request.json()
                conditions = body['overrides'][0]['conditions']
                assert len(conditions) == 3
                assert conditions[0]['kind'] == 'value-does-not-equal'
                assert conditions[0]['value'] == 'blocked'
                assert conditions[1]['kind'] == 'value-is-not-in'
                assert conditions[1]['values'] == ['eu', 'us']
                assert conditions[2]['kind'] == 'value-does-not-match-regex'
                assert conditions[2]['pattern'] == r'@test\.com$'
            finally:
                provider.shutdown()

    def test_compiled_regex_pattern(self):
        """Test that compiled regex patterns are serialized correctly."""
        import re

        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
        post_adapter = request_mocker.post('http://localhost:8000/v1/variables/', json={'name': 'test'})
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=False, polling_interval=timedelta(seconds=60)),
            )
            try:
                config = VariableConfig(
                    name='test',
                    labels={'v1': LabeledValue(version=1, serialized_value='"value"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[
                        RolloutOverride(
                            conditions=[
                                ValueMatchesRegex(attribute='name', pattern=re.compile(r'^test_\d+')),
                            ],
                            rollout=Rollout(labels={'v1': 1.0}),
                        )
                    ],
                )
                provider.create_variable(config)

                assert post_adapter.last_request is not None
                body = post_adapter.last_request.json()
                conditions = body['overrides'][0]['conditions']
                assert conditions[0]['pattern'] == r'^test_\d+'
            finally:
                provider.shutdown()


@pytest.mark.filterwarnings('ignore::pytest.PytestUnhandledThreadExceptionWarning')
class TestRemoteProviderVariableTypes:
    """Test remote provider variable type operations."""

    def test_list_variable_types(self):
        """Test listing variable types from remote API."""
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
        request_mocker.get(
            'http://localhost:8000/v1/variable-types/',
            json=[
                {
                    'name': 'FeatureConfig',
                    'json_schema': {'type': 'object', 'properties': {'enabled': {'type': 'boolean'}}},
                    'description': 'Feature configuration',
                    'source_hint': 'myapp.config.FeatureConfig',
                },
                {
                    'name': 'SimpleType',
                    'json_schema': {'type': 'string'},
                },
            ],
        )
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=False, polling_interval=timedelta(seconds=60)),
            )
            try:
                types = provider.list_variable_types()
                assert len(types) == 2
                assert 'FeatureConfig' in types
                assert types['FeatureConfig'].description == 'Feature configuration'
                assert types['FeatureConfig'].source_hint == 'myapp.config.FeatureConfig'
                assert 'SimpleType' in types
                assert types['SimpleType'].description is None
            finally:
                provider.shutdown()

    def test_list_variable_types_api_error(self):
        """Test listing variable types when API fails."""
        from logfire.variables.abstract import VariableWriteError

        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
        request_mocker.get('http://localhost:8000/v1/variable-types/', status_code=500)
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=False, polling_interval=timedelta(seconds=60)),
            )
            try:
                with pytest.raises(VariableWriteError, match='Failed to list variable types'):
                    provider.list_variable_types()
            finally:
                provider.shutdown()

    def test_upsert_variable_type(self):
        """Test creating/updating a variable type via remote API."""
        from logfire.variables.config import VariableTypeConfig

        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
        post_adapter = request_mocker.post('http://localhost:8000/v1/variable-types/', json={'name': 'MyType'})
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=False, polling_interval=timedelta(seconds=60)),
            )
            try:
                config = VariableTypeConfig(
                    name='MyType',
                    json_schema={'type': 'object'},
                    description='My type',
                    source_hint='myapp.MyType',
                )
                result = provider.upsert_variable_type(config)
                assert result.name == 'MyType'

                assert post_adapter.last_request is not None
                body = post_adapter.last_request.json()
                assert body['name'] == 'MyType'
                assert body['json_schema'] == {'type': 'object'}
                assert body['description'] == 'My type'
                assert body['source_hint'] == 'myapp.MyType'
            finally:
                provider.shutdown()

    def test_upsert_variable_type_without_source_hint(self):
        """Test upsert without source_hint."""
        from logfire.variables.config import VariableTypeConfig

        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
        post_adapter = request_mocker.post('http://localhost:8000/v1/variable-types/', json={'name': 'MyType'})
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=False, polling_interval=timedelta(seconds=60)),
            )
            try:
                config = VariableTypeConfig(name='MyType', json_schema={'type': 'string'})
                provider.upsert_variable_type(config)

                assert post_adapter.last_request is not None
                body = post_adapter.last_request.json()
                assert 'source_hint' not in body
            finally:
                provider.shutdown()

    def test_upsert_variable_type_api_error(self):
        """Test upsert variable type when API fails."""
        from logfire.variables.abstract import VariableWriteError
        from logfire.variables.config import VariableTypeConfig

        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
        request_mocker.post('http://localhost:8000/v1/variable-types/', status_code=500)
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(block_before_first_resolve=False, polling_interval=timedelta(seconds=60)),
            )
            try:
                config = VariableTypeConfig(name='MyType', json_schema={'type': 'string'})
                with pytest.raises(VariableWriteError, match='Failed to upsert variable type'):
                    provider.upsert_variable_type(config)
            finally:
                provider.shutdown()


class TestPushVariableTypes:
    """Test the push_variable_types method on VariableProvider."""

    @staticmethod
    def _make_types_provider(
        existing_types: dict[str, Any] | None = None,
    ) -> VariableProvider:
        """Create a provider that supports variable types for testing push_variable_types."""
        from logfire.variables.config import VariableTypeConfig

        class TypesProvider(VariableProvider):
            def __init__(self) -> None:
                self._types: dict[str, VariableTypeConfig] = {}
                if existing_types:
                    for name, schema in existing_types.items():
                        self._types[name] = VariableTypeConfig(name=name, json_schema=schema)

            def get_serialized_value(
                self, variable_name: str, targeting_key: str | None = None, attributes: Mapping[str, Any] | None = None
            ) -> ResolvedVariable[str | None]:
                return ResolvedVariable(name=variable_name, value=None, reason='no_provider')  # pragma: no cover

            def list_variable_types(self) -> dict[str, VariableTypeConfig]:
                return dict(self._types)

            def upsert_variable_type(self, config: VariableTypeConfig) -> VariableTypeConfig:
                self._types[config.name] = config
                return config

        return TypesProvider()

    def test_push_variable_types_empty(self, capsys: pytest.CaptureFixture[str]):
        """Test pushing empty types list."""
        provider = self._make_types_provider()
        result = provider.push_variable_types([])
        assert result is False
        captured = capsys.readouterr()
        assert 'No types to push' in captured.out

    def test_push_variable_types_create(self, capsys: pytest.CaptureFixture[str]):
        """Test pushing new types."""
        from pydantic import BaseModel

        class FeatureConfig(BaseModel):
            enabled: bool
            max_items: int = 10

        provider = self._make_types_provider()
        result = provider.push_variable_types([FeatureConfig], yes=True)
        assert result is True
        captured = capsys.readouterr()
        assert 'FeatureConfig' in captured.out
        assert 'New types' in captured.out

    def test_push_variable_types_with_explicit_name(self, capsys: pytest.CaptureFixture[str]):
        """Test pushing types with explicit names."""
        from pydantic import BaseModel

        class FeatureConfig(BaseModel):
            enabled: bool

        provider = self._make_types_provider()
        result = provider.push_variable_types([(FeatureConfig, 'my_feature')], yes=True)
        assert result is True
        captured = capsys.readouterr()
        assert 'my_feature' in captured.out

    def test_push_variable_types_no_changes(self, capsys: pytest.CaptureFixture[str]):
        """Test pushing when types are already up to date."""
        from pydantic import BaseModel, TypeAdapter

        class FeatureConfig(BaseModel):
            enabled: bool

        adapter = TypeAdapter(FeatureConfig)
        existing_schema = adapter.json_schema()

        provider = self._make_types_provider(existing_types={'FeatureConfig': existing_schema})

        result = provider.push_variable_types([FeatureConfig])
        assert result is False
        captured = capsys.readouterr()
        assert 'No changes needed' in captured.out

    def test_push_variable_types_schema_update(self, capsys: pytest.CaptureFixture[str]):
        """Test pushing when type schema has changed."""
        from pydantic import BaseModel

        class FeatureConfig(BaseModel):
            enabled: bool
            new_field: str = 'default'

        # Existing schema is different from current
        provider = self._make_types_provider(existing_types={'FeatureConfig': {'type': 'object'}})

        result = provider.push_variable_types([FeatureConfig], yes=True)
        assert result is True
        captured = capsys.readouterr()
        assert 'Schema updates' in captured.out

    def test_push_variable_types_dry_run(self, capsys: pytest.CaptureFixture[str]):
        """Test pushing types in dry run mode."""
        from pydantic import BaseModel

        class FeatureConfig(BaseModel):
            enabled: bool

        provider = self._make_types_provider()
        result = provider.push_variable_types([FeatureConfig], dry_run=True)
        assert result is True
        captured = capsys.readouterr()
        assert 'Dry run mode' in captured.out

    def test_push_variable_types_refresh_error(self, capsys: pytest.CaptureFixture[str]):
        """Test pushing types when refresh fails."""
        from pydantic import BaseModel

        class FeatureConfig(BaseModel):
            enabled: bool

        class FailingRefreshProvider(VariableProvider):
            def get_serialized_value(
                self, variable_name: str, targeting_key: str | None = None, attributes: Mapping[str, Any] | None = None
            ) -> ResolvedVariable[str | None]:
                return ResolvedVariable(name=variable_name, value=None, reason='no_provider')  # pragma: no cover

            def refresh(self, force: bool = False):
                raise RuntimeError('Refresh failed!')

            def list_variable_types(self) -> dict[str, Any]:
                return {}

        provider = FailingRefreshProvider()
        provider.push_variable_types([FeatureConfig], yes=True)
        captured = capsys.readouterr()
        assert 'Could not refresh provider' in captured.out or 'Warning' in captured.out

    def test_push_variable_types_list_error(self, capsys: pytest.CaptureFixture[str]):
        """Test pushing types when listing types fails."""
        from pydantic import BaseModel

        class FeatureConfig(BaseModel):
            enabled: bool

        class FailingListProvider(VariableProvider):
            def get_serialized_value(
                self, variable_name: str, targeting_key: str | None = None, attributes: Mapping[str, Any] | None = None
            ) -> ResolvedVariable[str | None]:
                return ResolvedVariable(name=variable_name, value=None, reason='no_provider')  # pragma: no cover

            def list_variable_types(self) -> dict[str, Any]:
                raise RuntimeError('List failed!')

        provider = FailingListProvider()
        result = provider.push_variable_types([FeatureConfig])
        assert result is False
        captured = capsys.readouterr()
        assert 'Error fetching current types' in captured.out

    def test_push_variable_types_apply_error(self, capsys: pytest.CaptureFixture[str]):
        """Test pushing types when applying changes fails."""
        from pydantic import BaseModel

        class FeatureConfig(BaseModel):
            enabled: bool

        class FailingApplyProvider(VariableProvider):
            def get_serialized_value(
                self, variable_name: str, targeting_key: str | None = None, attributes: Mapping[str, Any] | None = None
            ) -> ResolvedVariable[str | None]:
                return ResolvedVariable(name=variable_name, value=None, reason='no_provider')  # pragma: no cover

            def list_variable_types(self) -> dict[str, Any]:
                return {}

            def upsert_variable_type(self, config: Any) -> Any:
                raise RuntimeError('Upsert failed!')

        provider = FailingApplyProvider()
        result = provider.push_variable_types([FeatureConfig], yes=True)
        assert result is False
        captured = capsys.readouterr()
        assert 'Error applying changes' in captured.out


class TestResolveVariantDeserializationError:
    """Test the error path when deserialization fails for an explicitly requested variant."""

    def test_variant_deserialization_error_falls_back_to_default(self, config_kwargs: dict[str, Any]):
        """When an explicit variant value can't be deserialized, resolve falls back to the default."""
        variables_config = VariablesConfig(
            variables={
                'typed_var': VariableConfig(
                    name='typed_var',
                    json_schema={'type': 'integer'},
                    labels={
                        'bad_variant': LabeledValue(version=1, serialized_value='"not_an_int"'),
                    },
                    rollout=Rollout(labels={'bad_variant': 1.0}),
                    overrides=[],
                )
            }
        )
        config_kwargs['variables'] = LocalVariablesOptions(config=variables_config)
        lf = logfire.configure(**config_kwargs)
        var = lf.var(name='typed_var', default=99, type=int)

        result = var.get(label='bad_variant')
        # Should fall back to default because the variant value is invalid
        assert result.value == 99
        assert result.exception is not None


class TestGetSourceHintNoModule:
    """Test get_source_hint when a type has no module attribute."""

    def test_type_without_module(self):
        """A type with no __module__ should return None."""
        from logfire.variables.config import get_source_hint

        # Create a type-like object without __module__
        t = type('NoModule', (), {})
        # Remove __module__ to simulate edge case
        t.__module__ = ''  # empty module
        assert get_source_hint(t) is None


class TestPushVariableTypesWithUnchangedTypes:
    """Test push_variable_types with a mix of changed and unchanged types to cover loop skip."""

    def test_push_with_unchanged_and_new_types(self, capsys: pytest.CaptureFixture[str]):
        """When pushing multiple types where some are unchanged, unchanged ones are skipped in apply."""
        from pydantic import BaseModel, TypeAdapter

        from logfire.variables.config import VariableTypeConfig

        class ExistingType(BaseModel):
            value: int

        class NewType(BaseModel):
            name: str

        # ExistingType is already on server with same schema
        adapter = TypeAdapter(ExistingType)
        existing_schema = adapter.json_schema()

        class TypesProvider(VariableProvider):
            def __init__(self) -> None:
                self._types: dict[str, VariableTypeConfig] = {
                    'ExistingType': VariableTypeConfig(name='ExistingType', json_schema=existing_schema),
                }
                self.upserted: list[str] = []

            def get_serialized_value(
                self, variable_name: str, targeting_key: str | None = None, attributes: Mapping[str, Any] | None = None
            ) -> ResolvedVariable[str | None]:
                return ResolvedVariable(name=variable_name, value=None, reason='no_provider')  # pragma: no cover

            def list_variable_types(self) -> dict[str, VariableTypeConfig]:
                return dict(self._types)

            def upsert_variable_type(self, config: VariableTypeConfig) -> VariableTypeConfig:
                self.upserted.append(config.name)
                self._types[config.name] = config
                return config

        provider = TypesProvider()
        result = provider.push_variable_types([ExistingType, NewType], yes=True)
        assert result is True
        # Only NewType should be upserted; ExistingType is unchanged
        assert 'NewType' in provider.upserted
        assert 'ExistingType' not in provider.upserted


class TestPushVariableTypesWithIncompatibleLabels:
    """Test push_variable_types label compatibility checking (lines 1336-1359)."""

    @staticmethod
    def _make_provider(
        existing_types: dict[str, Any],
        variables: dict[str, VariableConfig],
    ) -> VariableProvider:
        from logfire.variables.config import VariableTypeConfig

        class TypesWithVarsProvider(VariableProvider):
            def __init__(self) -> None:
                self._types: dict[str, VariableTypeConfig] = {}
                for name, schema in existing_types.items():
                    self._types[name] = VariableTypeConfig(name=name, json_schema=schema)
                self._variables_config = VariablesConfig(variables=variables)

            def get_serialized_value(
                self, variable_name: str, targeting_key: str | None = None, attributes: Mapping[str, Any] | None = None
            ) -> ResolvedVariable[str | None]:
                return ResolvedVariable(name=variable_name, value=None, reason='no_provider')  # pragma: no cover

            def get_all_variables_config(self) -> VariablesConfig:
                return self._variables_config

            def list_variable_types(self) -> dict[str, VariableTypeConfig]:
                return dict(self._types)

            def upsert_variable_type(self, config: VariableTypeConfig) -> VariableTypeConfig:
                self._types[config.name] = config
                return config

        return TypesWithVarsProvider()

    def test_push_types_with_incompatible_labels_warning(self, capsys: pytest.CaptureFixture[str]):
        """Test push_variable_types shows incompatible label warnings (lines 1336-1359)."""
        from pydantic import BaseModel

        class FeatureConfig(BaseModel):
            enabled: bool
            max_items: int = 10

        # Existing type has a different schema (old), so this will be an update
        provider = self._make_provider(
            existing_types={'FeatureConfig': {'type': 'object', 'properties': {'enabled': {'type': 'string'}}}},
            variables={
                'my_feature': VariableConfig(
                    name='my_feature',
                    labels={'v1': LabeledValue(version=1, serialized_value='"not_valid"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                    type_name='FeatureConfig',
                ),
                # A variable with a different type_name to cover the `continue` branch (line 1337)
                'other_feature': VariableConfig(
                    name='other_feature',
                    labels={},
                    rollout=Rollout(labels={}),
                    overrides=[],
                    type_name='OtherType',
                ),
                # A variable with matching type_name but compatible labels (covers 1339->1335)
                'compatible_feature': VariableConfig(
                    name='compatible_feature',
                    labels={'v1': LabeledValue(version=1, serialized_value='{"enabled": true}')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                    type_name='FeatureConfig',
                ),
            },
        )
        result = provider.push_variable_types([FeatureConfig], yes=True, strict=False)
        assert result is True
        captured = capsys.readouterr()
        assert 'Label compatibility warnings' in captured.out
        assert 'my_feature' in captured.out
        assert 'incompatible with the new type schema' in captured.out

    def test_push_types_with_incompatible_labels_fails_by_default(self, capsys: pytest.CaptureFixture[str]):
        """Test push_variable_types fails with incompatible labels by default."""
        from pydantic import BaseModel

        class FeatureConfig(BaseModel):
            enabled: bool

        provider = self._make_provider(
            existing_types={'FeatureConfig': {'type': 'object', 'properties': {'enabled': {'type': 'string'}}}},
            variables={
                'my_feature': VariableConfig(
                    name='my_feature',
                    labels={'v1': LabeledValue(version=1, serialized_value='"not_valid"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                    type_name='FeatureConfig',
                ),
            },
        )
        result = provider.push_variable_types([FeatureConfig])
        assert result is False
        captured = capsys.readouterr()
        assert 'Error' in captured.out
        assert 'strict=False' in captured.out

    def test_push_types_compatibility_check_error(self, capsys: pytest.CaptureFixture[str]):
        """Test push_variable_types when get_all_variables_config fails during compatibility check (line 1343-1344)."""
        from pydantic import BaseModel

        from logfire.variables.config import VariableTypeConfig

        class FeatureConfig(BaseModel):
            enabled: bool

        class FailingConfigProvider(VariableProvider):
            def get_serialized_value(
                self, variable_name: str, targeting_key: str | None = None, attributes: Mapping[str, Any] | None = None
            ) -> ResolvedVariable[str | None]:
                return ResolvedVariable(name=variable_name, value=None, reason='no_provider')  # pragma: no cover

            def get_all_variables_config(self) -> VariablesConfig:
                raise RuntimeError('Config fetch failed!')

            def list_variable_types(self) -> dict[str, VariableTypeConfig]:
                return {'FeatureConfig': VariableTypeConfig(name='FeatureConfig', json_schema={'type': 'object'})}

            def upsert_variable_type(self, config: VariableTypeConfig) -> VariableTypeConfig:
                return config

        provider = FailingConfigProvider()
        result = provider.push_variable_types([FeatureConfig], yes=True)
        assert result is True
        captured = capsys.readouterr()
        assert 'Could not check label compatibility' in captured.out


class TestVarResolveFunctionWithoutType:
    """Test that var() raises when default is a resolve function but type is not provided."""

    def test_resolve_function_default_without_type(self, config_kwargs: dict[str, Any]):
        lf = logfire.configure(**config_kwargs)

        def resolver(targeting_key: str | None, attributes: Mapping[str, Any] | None) -> str:
            return 'value'  # pragma: no cover

        with pytest.raises(TypeError, match='`type` must be provided'):
            lf.var(name='my_var', default=resolver)


class TestVarDuplicateName:
    """Test that var() raises when registering a variable with a duplicate name."""

    def test_duplicate_name_raises(self, config_kwargs: dict[str, Any]):
        lf = logfire.configure(**config_kwargs)
        lf.var(name='dup_var', default='hello', type=str)

        with pytest.raises(ValueError, match="A variable with name 'dup_var' has already been registered"):
            lf.var(name='dup_var', default='world', type=str)

    def test_duplicate_name_is_checked_before_constructing_type_adapter(self, config_kwargs: dict[str, Any]):
        class SchemaHookMustNotRun:
            @classmethod
            def __get_pydantic_core_schema__(cls, source_type: Any, handler: Any) -> Any:
                raise AssertionError('duplicate registration constructed a type adapter')

        lf = logfire.configure(**config_kwargs)
        lf.var(name='dup_var', default='hello', type=str)

        with pytest.raises(ValueError, match="A variable with name 'dup_var' has already been registered"):
            lf.var(name='dup_var', default=cast(Any, SchemaHookMustNotRun()))


class TestVarInvalidName:
    """Test that var() raises when registering a variable with an invalid name."""

    @pytest.mark.parametrize('name', ['1bad-name!', 'trailing_newline\n'])
    def test_invalid_name_raises(self, config_kwargs: dict[str, Any], name: str):
        lf = logfire.configure(**config_kwargs)

        with pytest.raises(ValueError, match='Invalid variable name'):
            lf.var(name=name, default='hello', type=str)


class TestVariablesOptionsPollingInterval:
    """Test that VariablesOptions validates polling_interval."""

    def test_too_short_timedelta_raises(self):
        with pytest.raises(ValueError, match='polling_interval must be at least 10 seconds'):
            VariablesOptions(polling_interval=timedelta(seconds=5))

    def test_too_short_float_raises(self):
        with pytest.raises(ValueError, match='polling_interval must be at least 10 seconds'):
            VariablesOptions(polling_interval=0.0)

    def test_valid_interval_accepted(self):
        config = VariablesOptions(polling_interval=timedelta(seconds=10))
        assert config.polling_interval == timedelta(seconds=10)


class TestIsResolveFunctionMultipleKeywordOnly:
    """Test is_resolve_function with multiple keyword-only params (covers 108->97 branch)."""

    def test_multiple_keyword_only_params(self):
        def with_multiple_kw_only(a: Any, b: Any, *, c: Any, d: Any):
            pass  # pragma: no cover

        assert is_resolve_function(with_multiple_kw_only) is True


# =============================================================================
# Additional coverage tests
# =============================================================================


class TestRolloutSelectLabelEmptyLabels:
    """Test Rollout.select_label with empty labels dict."""

    def test_empty_labels_returns_none(self):
        rollout = Rollout(labels={})
        assert rollout.select_label('any_seed') is None
        assert rollout.select_label(None) is None


class TestVariableConfigValidateRefToNonExistentLabel:
    """Test _validate_labels rejects ref to non-existent label."""

    def test_ref_to_nonexistent_label_raises(self):
        with pytest.raises(ValidationError, match="has ref 'nonexistent' which is not present"):
            VariableConfig.model_validate(
                {
                    'name': 'test',
                    'labels': {
                        'v1': {'version': 1, 'ref': 'nonexistent'},
                    },
                    'rollout': {'labels': {}},
                    'overrides': [],
                }
            )


class TestVariableConfigResolveValueCodeDefault:
    """Test resolve_value when labels point to code_default."""

    def test_code_default_ref_returns_none(self):
        config = VariableConfig(
            name='test_var',
            labels={'v1': LabelRef(ref='code_default')},
            rollout=Rollout(labels={'v1': 1.0}),
            overrides=[],
        )
        result = config.resolve_value()
        assert result == (None, 'v1', None)


class TestVariableConfigResolveValueExplicitLabel:
    """Test resolve_value with an explicit label parameter."""

    def test_explicit_label_found(self):
        config = VariableConfig(
            name='test_var',
            labels={
                'v1': LabeledValue(version=1, serialized_value='"value_v1"'),
                'v2': LabeledValue(version=2, serialized_value='"value_v2"'),
            },
            rollout=Rollout(labels={'v1': 1.0}),
            overrides=[],
        )
        serialized, label, version = config.resolve_value(label='v2')
        assert serialized == '"value_v2"'
        assert label == 'v2'
        assert version == 2

    def test_explicit_label_not_found_falls_through(self):
        config = VariableConfig(
            name='test_var',
            labels={
                'v1': LabeledValue(version=1, serialized_value='"value_v1"'),
            },
            rollout=Rollout(labels={'v1': 1.0}),
            overrides=[],
        )
        # Label 'missing' doesn't exist, should fall through to rollout
        serialized, label, _version = config.resolve_value(label='missing')
        assert serialized == '"value_v1"'
        assert label == 'v1'


class TestVariableConfigResolveValueLatestVersionFallback:
    """Test resolve_value returns code default (not latest_version) when no label is selected."""

    def test_code_default_used_when_no_label_selected(self):
        """Empty rollout should return code default, not latest_version."""
        from logfire.variables.config import LatestVersion

        config = VariableConfig(
            name='test_var',
            labels={},
            rollout=Rollout(labels={}),  # No labels in rollout -> code default
            overrides=[],
            latest_version=LatestVersion(version=5, serialized_value='"latest_val"'),
        )
        serialized, label, version = config.resolve_value()
        # Should return None (code default), NOT latest_version
        assert serialized is None
        assert label is None
        assert version is None


class TestVariableConfigFollowRef:
    """Test follow_ref method on VariableConfig."""

    def test_follow_ref_to_latest(self):
        from logfire.variables.config import LatestVersion

        config = VariableConfig(
            name='test_var',
            labels={
                'v1': LabelRef(version=1, ref='latest'),
            },
            rollout=Rollout(labels={}),
            overrides=[],
            latest_version=LatestVersion(version=3, serialized_value='"latest_val"'),
        )
        serialized, version = config.follow_ref(config.labels['v1'])
        assert serialized == '"latest_val"'
        assert version == 3

    def test_follow_ref_to_latest_no_latest_version(self):
        config = VariableConfig(
            name='test_var',
            labels={
                'v1': LabelRef(version=1, ref='latest'),
            },
            rollout=Rollout(labels={}),
            overrides=[],
            latest_version=None,
        )
        serialized, version = config.follow_ref(config.labels['v1'])
        assert serialized is None
        assert version == 1

    def test_follow_ref_chain(self):
        config = VariableConfig(
            name='test_var',
            labels={
                'v1': LabeledValue(version=1, serialized_value='"final_value"'),
                'v2': LabelRef(version=2, ref='v1'),
            },
            rollout=Rollout(labels={}),
            overrides=[],
        )
        serialized, version = config.follow_ref(config.labels['v2'])
        assert serialized == '"final_value"'
        assert version == 1

    def test_follow_ref_cycle_detection(self):
        config = VariableConfig.__new__(VariableConfig)
        # Bypass validation to create a cycle
        object.__setattr__(
            config,
            '__dict__',
            {
                'name': 'test_var',
                'labels': {
                    'a': LabelRef(version=1, ref='b'),
                    'b': LabelRef(version=2, ref='a'),
                },
                'rollout': Rollout(labels={}),
                'overrides': [],
                'latest_version': None,
                'description': None,
                'json_schema': None,
                'aliases': None,
                'example': None,
            },
        )
        serialized, version = config.follow_ref(config.labels['a'])
        assert serialized is None  # Cycle detected, returns None
        assert version == 1

    def test_follow_ref_to_nonexistent_label(self):
        config = VariableConfig.__new__(VariableConfig)
        # Bypass validation to create a ref to missing label
        object.__setattr__(
            config,
            '__dict__',
            {
                'name': 'test_var',
                'labels': {
                    'v1': LabelRef(version=1, ref='missing'),
                },
                'rollout': Rollout(labels={}),
                'overrides': [],
                'latest_version': None,
                'description': None,
                'json_schema': None,
                'aliases': None,
                'example': None,
            },
        )
        serialized, version = config.follow_ref(config.labels['v1'])
        assert serialized is None
        assert version == 1

    def test_follow_ref_to_code_default(self):
        from logfire.variables.config import LatestVersion

        config = VariableConfig(
            name='test_var',
            labels={
                'v1': LabelRef(ref='code_default'),
            },
            rollout=Rollout(labels={}),
            overrides=[],
            latest_version=LatestVersion(version=3, serialized_value='"latest_val"'),
        )
        serialized, version = config.follow_ref(config.labels['v1'])
        assert serialized is None
        assert version is None

    def test_label_ref_without_version(self):
        """LabelRef with version=None (default) parses correctly."""
        config = VariableConfig(
            name='test_var',
            labels={
                'staging': LabeledValue(version=1, serialized_value='"val"'),
                'prod': LabelRef(ref='staging'),
            },
            rollout=Rollout(labels={}),
            overrides=[],
        )
        prod_label = config.labels['prod']
        assert isinstance(prod_label, LabelRef)
        assert prod_label.version is None
        assert prod_label.ref == 'staging'


class TestVariablesConfigResolveSerializedValueCodeDefault:
    """Test resolve_serialized_value when labels point to code_default."""

    def test_code_default_variable_returns_none(self):
        config = VariablesConfig(
            variables={
                'test_var': VariableConfig(
                    name='test_var',
                    labels={'v1': LabelRef(ref='code_default')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                ),
            }
        )
        result = config.resolve_serialized_value('test_var')
        assert result.value is None
        assert result.reason == 'resolved'


class TestFeatureFlagResolveSerializedValueExplicitLabel:
    def test_existing_explicit_label_is_static_even_when_rollout_is_split(self):
        config = VariablesConfig(
            variables={
                'test_var': VariableConfig(
                    name='test_var',
                    labels={
                        'control': LabeledValue(version=1, serialized_value='false'),
                        'treatment': LabeledValue(version=1, serialized_value='true'),
                    },
                    rollout=Rollout(labels={'control': 0.5, 'treatment': 0.5}),
                    overrides=[],
                )
            }
        )

        # This key selects control through the rollout, so the explicit treatment assertion also
        # proves the requested label reaches VariableConfig.resolve_value().
        result = config.resolve_serialized_value('test_var', targeting_key='user-2', label='treatment')

        assert result.name == 'test_var'
        assert result.reason == 'resolved'
        assert result.label == 'treatment'
        assert result.rule_evaluation_reason == 'static'

    def test_missing_explicit_label_keeps_fallback_rollout_reason(self):
        config = VariablesConfig(
            variables={
                'test_var': VariableConfig(
                    name='test_var',
                    labels={
                        'control': LabeledValue(version=1, serialized_value='false'),
                        'treatment': LabeledValue(version=1, serialized_value='true'),
                    },
                    rollout=Rollout(labels={'control': 0.5, 'treatment': 0.5}),
                    overrides=[],
                )
            }
        )

        result = config.resolve_serialized_value('test_var', targeting_key='user-2', label='missing')

        assert result.name == 'test_var'
        assert result.reason == 'resolved'
        assert result.label == 'control'
        assert result.rule_evaluation_reason == 'split'

    def test_unrecognized_flag_preserves_name_and_reason(self):
        result = VariablesConfig(variables={}).resolve_serialized_value('missing_flag')

        assert result.name == 'missing_flag'
        assert result.value is None
        assert result.reason == 'unrecognized_variable'


class TestVariablesConfigValidationErrorsWithLatestVersion:
    """Test get_validation_errors validates latest_version values."""

    def test_invalid_latest_version_value(self, config_kwargs: dict[str, Any]):
        from logfire.variables.config import LatestVersion

        lf = logfire.configure(**config_kwargs)
        var = lf.var(name='typed_var', default=0, type=int)

        config = VariablesConfig(
            variables={
                'typed_var': VariableConfig(
                    name='typed_var',
                    labels={},
                    rollout=Rollout(labels={}),
                    overrides=[],
                    latest_version=LatestVersion(version=1, serialized_value='"not_an_int"'),
                ),
            }
        )
        errors = config.get_validation_errors([var])
        assert 'typed_var' in errors
        assert 'latest' in errors['typed_var']

    def test_valid_latest_version_value(self, config_kwargs: dict[str, Any]):
        from logfire.variables.config import LatestVersion

        lf = logfire.configure(**config_kwargs)
        var = lf.var(name='typed_var2', default=0, type=int)

        config = VariablesConfig(
            variables={
                'typed_var2': VariableConfig(
                    name='typed_var2',
                    labels={},
                    rollout=Rollout(labels={}),
                    overrides=[],
                    latest_version=LatestVersion(version=1, serialized_value='42'),
                ),
            }
        )
        errors = config.get_validation_errors([var])
        assert errors == {}

    def test_ref_only_label_skipped_in_validation(self, config_kwargs: dict[str, Any]):
        lf = logfire.configure(**config_kwargs)
        var = lf.var(name='typed_var3', default=0, type=int)

        config = VariablesConfig(
            variables={
                'typed_var3': VariableConfig(
                    name='typed_var3',
                    labels={
                        'v1': LabeledValue(version=1, serialized_value='42'),
                        'v2': LabelRef(version=2, ref='v1'),
                    },
                    rollout=Rollout(labels={}),
                    overrides=[],
                ),
            }
        )
        errors = config.get_validation_errors([var])
        assert errors == {}  # v1 is valid, v2 is skipped (ref-only)


class TestGetSerializedValueForLabelCodeDefault:
    """Test get_serialized_value_for_label when the label points to code_default."""

    def test_code_default_label_returns_none(self):
        config = VariablesConfig(
            variables={
                'test_var': VariableConfig(
                    name='test_var',
                    labels={'v1': LabelRef(ref='code_default')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                ),
            }
        )
        provider = LocalVariableProvider(config)
        result = provider.get_serialized_value_for_label('test_var', 'v1')
        assert result.value is None
        # A label that refs code_default (which the provider can't supply a value for) is reported
        # as missing_config, not a successful 'resolved'.
        assert result.reason == 'missing_config'


class TestGetSerializedValueForLabelNotFound:
    """Test get_serialized_value_for_label when the label doesn't exist."""

    def test_missing_label_returns_none(self):
        config = VariablesConfig(
            variables={
                'test_var': VariableConfig(
                    name='test_var',
                    labels={'v1': LabeledValue(version=1, serialized_value='"value"')},
                    rollout=Rollout(labels={'v1': 1.0}),
                    overrides=[],
                ),
            }
        )
        provider = LocalVariableProvider(config)
        result = provider.get_serialized_value_for_label('test_var', 'nonexistent')
        assert result.value is None
        # The variable exists but the label doesn't — reported as missing_config, not 'resolved'.
        assert result.reason == 'missing_config'


class TestVariableGetWithExplicitLabel:
    """Test Variable.get() with explicit label parameter."""

    def test_explicit_label_resolves_successfully(self, config_kwargs: dict[str, Any]):
        variables_config = VariablesConfig(
            variables={
                'label_test': VariableConfig(
                    name='label_test',
                    labels={
                        'control': LabeledValue(version=1, serialized_value='"control_value"'),
                        'experiment': LabeledValue(version=2, serialized_value='"experiment_value"'),
                    },
                    rollout=Rollout(labels={'control': 1.0}),
                    overrides=[],
                ),
            }
        )
        config_kwargs['variables'] = LocalVariablesOptions(config=variables_config)
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='label_test', default='default', type=str)
        result = var.get(label='experiment')
        assert result.value == 'experiment_value'
        assert result.label == 'experiment'
        assert result.version == 2
        assert result.reason == 'resolved'

    def test_explicit_label_not_found_falls_through(self, config_kwargs: dict[str, Any]):
        variables_config = VariablesConfig(
            variables={
                'label_test2': VariableConfig(
                    name='label_test2',
                    labels={
                        'control': LabeledValue(version=1, serialized_value='"control_value"'),
                    },
                    rollout=Rollout(labels={'control': 1.0}),
                    overrides=[],
                ),
            }
        )
        config_kwargs['variables'] = LocalVariablesOptions(config=variables_config)
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='label_test2', default='default', type=str)
        # Label 'missing' doesn't exist, falls through to normal resolution
        result = var.get(label='missing')
        assert result.value == 'control_value'
        assert result.label == 'control'

    @staticmethod
    def _ref_config() -> VariablesConfig:
        return VariablesConfig(
            variables={
                'label_ref_test': VariableConfig(
                    name='label_ref_test',
                    labels={
                        'production': LabeledValue(version=1, serialized_value='"from production"'),
                        'canary': LabelRef(ref='code_default'),
                        'next': LabelRef(ref='latest'),
                    },
                    rollout=Rollout(labels={'production': 1.0}),
                    overrides=[],
                ),
            }
        )

    def test_explicit_label_code_default_ref_uses_code_default(self, config_kwargs: dict[str, Any]):
        config_kwargs['variables'] = LocalVariablesOptions(config=self._ref_config())
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='label_ref_test', default='code default', type=str)
        result = var.get(label='canary')
        assert result.value == 'code default'
        assert result.reason == 'code_default'
        assert result.label is None
        assert result.version is None

    def test_explicit_label_latest_ref_without_version_uses_code_default(self, config_kwargs: dict[str, Any]):
        config_kwargs['variables'] = LocalVariablesOptions(config=self._ref_config())
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='label_ref_test', default='code default', type=str)
        result = var.get(label='next')
        assert result.value == 'code default'
        assert result.reason == 'code_default'
        assert result.label is None
        assert result.version is None

    def test_explicit_label_with_version_and_no_label_are_unchanged(self, config_kwargs: dict[str, Any]):
        config_kwargs['variables'] = LocalVariablesOptions(config=self._ref_config())
        lf = logfire.configure(**config_kwargs)

        var = lf.var(name='label_ref_test', default='code default', type=str)
        for result in (var.get(label='production'), var.get(label='missing'), var.get()):
            assert result.value == 'from production'
            assert result.label == 'production'
            assert result.version == 1
            assert result.reason == 'resolved'


# =============================================================================
# Test Lazy Variable Provider Initialization
# =============================================================================


class TestLazyVariableProviderInit:
    """Tests for lazy initialization of the variable provider when LOGFIRE_API_KEY is set."""

    def test_no_lazy_init_before_configure(self) -> None:
        """LOGFIRE_API_KEY alone should not enable remote variables before configure()."""
        config = LogfireConfig()

        with unittest.mock.patch.dict('os.environ', {'LOGFIRE_API_KEY': REMOTE_TOKEN}):
            provider = config.get_variable_provider()

        assert isinstance(provider, NoOpVariableProvider)
        assert isinstance(config._variable_provider, NoOpVariableProvider)

    def test_lazy_init_uses_api_key_region(
        self, config_kwargs: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv('LOGFIRE_API_KEY', REGION_API_KEY)

        with unittest.mock.patch.object(LogfireRemoteVariableProvider, 'start'):
            logfire.configure(**config_kwargs)
            provider = logfire.DEFAULT_LOGFIRE_INSTANCE.config.get_variable_provider()

            assert isinstance(provider, LogfireRemoteVariableProvider)
            assert provider._base_url == 'https://logfire-eu.pydantic.info'

    def test_lazy_init_when_api_key_set(self, config_kwargs: dict[str, Any]) -> None:
        """When LOGFIRE_API_KEY is set but variables= is not passed, get_variable_provider()
        should lazily create a LogfireRemoteVariableProvider."""
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            json={'variables': {}},
        )
        with request_mocker:
            lf = logfire.configure(**config_kwargs)
            config = lf.config

            # Before setting API key, should be NoOpVariableProvider
            assert isinstance(config._variable_provider, NoOpVariableProvider)
            assert config.variables is None

            # Set the API key in the environment
            with unittest.mock.patch.dict('os.environ', {'LOGFIRE_API_KEY': REMOTE_TOKEN}):
                provider = config.get_variable_provider()

            # Should now be a LogfireRemoteVariableProvider
            assert isinstance(provider, LogfireRemoteVariableProvider)
            assert isinstance(config._variable_provider, LogfireRemoteVariableProvider)
            # variables should still be None (unchanged)
            assert config.variables is None

            provider.shutdown()

    def test_no_lazy_init_when_api_key_absent(self, config_kwargs: dict[str, Any]) -> None:
        """When LOGFIRE_API_KEY is not set and variables= is not passed, get_variable_provider()
        should return NoOpVariableProvider."""
        lf = logfire.configure(**config_kwargs)
        config = lf.config

        # Ensure no API key is set
        with unittest.mock.patch.dict('os.environ', {}, clear=False):
            # Remove LOGFIRE_API_KEY if present
            env = dict(os.environ)
            env.pop('LOGFIRE_API_KEY', None)
            with unittest.mock.patch.dict('os.environ', env, clear=True):
                provider = config.get_variable_provider()

        # Should still be NoOpVariableProvider
        assert isinstance(provider, NoOpVariableProvider)

    def test_no_lazy_init_when_variables_explicitly_set(self, config_kwargs: dict[str, Any]) -> None:
        """When variables= is explicitly passed (e.g., LocalVariablesOptions), lazy init should
        not interfere even if LOGFIRE_API_KEY is set."""
        variables_config = VariablesConfig(
            variables={
                'test_var': VariableConfig(
                    name='test_var',
                    labels={},
                    rollout=Rollout(labels={}),
                    overrides=[],
                ),
            }
        )
        config_kwargs['variables'] = LocalVariablesOptions(config=variables_config)
        lf = logfire.configure(**config_kwargs)
        config = lf.config

        # Even with API key set, should not lazily init because variables was explicitly passed
        with unittest.mock.patch.dict('os.environ', {'LOGFIRE_API_KEY': REMOTE_TOKEN}):
            provider = config.get_variable_provider()

        # Should be LocalVariableProvider, not LogfireRemoteVariableProvider
        assert isinstance(provider, LocalVariableProvider)

    def test_lazy_init_is_idempotent(self, config_kwargs: dict[str, Any]) -> None:
        """Calling get_variable_provider() multiple times should return the same provider."""
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            json={'variables': {}},
        )
        with request_mocker:
            lf = logfire.configure(**config_kwargs)
            config = lf.config

            with unittest.mock.patch.dict('os.environ', {'LOGFIRE_API_KEY': REMOTE_TOKEN}):
                provider1 = config.get_variable_provider()
                provider2 = config.get_variable_provider()

            assert provider1 is provider2
            assert isinstance(provider1, LogfireRemoteVariableProvider)

            provider1.shutdown()

    def test_lazy_init_double_check_returns_early(self, config_kwargs: dict[str, Any]) -> None:
        """_lazy_init_variable_provider() returns early if provider is already set (double-check guard)."""
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            json={'variables': {}},
        )
        with request_mocker:
            lf = logfire.configure(**config_kwargs)
            config = lf.config

            # Perform lazy init to set the provider
            with unittest.mock.patch.dict('os.environ', {'LOGFIRE_API_KEY': REMOTE_TOKEN}):
                provider1 = config.get_variable_provider()
            assert isinstance(provider1, LogfireRemoteVariableProvider)

            # Now call _lazy_init_variable_provider() again — should hit the double-check guard
            provider2 = config._lazy_init_variable_provider()
            assert provider2 is provider1

            provider1.shutdown()


class TestConfigVariablesDictDeserialization:
    """Tests for LogfireConfig deserializing variables from a dict (as in executors.py)."""

    def test_variables_dict_with_config_no_variables_key(self) -> None:
        """When variables is a dict with 'config' as a dict that does NOT contain 'variables',
        it should deserialize into VariablesOptions(**config, **variables)."""
        from logfire._internal.config import LogfireConfig

        lf_config = LogfireConfig(variables={'config': {'block_before_first_resolve': False}})  # type: ignore
        assert isinstance(lf_config.variables, VariablesOptions)
        assert lf_config.variables.block_before_first_resolve is False

    def test_variables_dict_with_pydantic_config_preserves_local(self) -> None:
        """When variables is a dict with 'config' as a VariablesConfig Pydantic model
        (as produced by dataclasses.asdict() of LocalVariablesOptions), it should
        deserialize back into LocalVariablesOptions."""
        from logfire._internal.config import LogfireConfig

        variables_config = VariablesConfig(
            variables={
                'test_var': VariableConfig(
                    name='test_var',
                    labels={},
                    rollout=Rollout(labels={}),
                    overrides=[],
                ),
            }
        )
        # Simulate what asdict() produces for LocalVariablesOptions:
        # config is a VariablesConfig instance (not a dict)
        lf_config = LogfireConfig(variables={'config': variables_config, 'instrument': False})  # type: ignore
        assert isinstance(lf_config.variables, LocalVariablesOptions)
        assert lf_config.variables.config is variables_config
        assert lf_config.variables.instrument is False


# =============================================================================
# Test SSE hardening (gaps 1-3)
# =============================================================================


@pytest.mark.filterwarnings('ignore::pytest.PytestUnhandledThreadExceptionWarning')
class TestSSEHardening:
    """Tests for the SSE reconnect and polling improvements (gaps 1-3)."""

    # ---------- Gap 1: reconnect triggers forced refresh ----------

    def test_sse_had_connected_starts_false(self) -> None:
        """Provider starts with _sse_had_connected=False (first connect path)."""
        provider = LogfireRemoteVariableProvider(
            base_url=REMOTE_BASE_URL,
            token=REMOTE_TOKEN,
            options=VariablesOptions(
                block_before_first_resolve=False,
                polling_interval=timedelta(seconds=60),
            ),
        )
        assert provider._sse_had_connected is False
        assert not provider._force_refresh_event.is_set()

    def test_at_fork_reinit_preserves_sse_had_connected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """_at_fork_reinit must NOT reset _sse_had_connected.

        If it did, the child process's next SSE connection would be treated as
        the 'first' connect and the missed-event forced refresh would be skipped.
        This test would have caught the original bug where the flag was reset.
        """
        import logfire.variables.remote as remote_module

        provider = LogfireRemoteVariableProvider(
            base_url=REMOTE_BASE_URL,
            token=REMOTE_TOKEN,
            options=VariablesOptions(
                block_before_first_resolve=False,
                polling_interval=timedelta(seconds=60),
            ),
        )
        provider._started = True
        provider._sse_had_connected = True  # had an SSE connection before the fork

        mock_thread_cls = unittest.mock.MagicMock()
        mock_start_sse = unittest.mock.MagicMock()
        monkeypatch.setattr(remote_module.threading, 'Thread', mock_thread_cls)
        monkeypatch.setattr(provider, '_start_sse_listener', mock_start_sse)

        provider._at_fork_reinit()

        # The flag must survive the fork so _sse_listener triggers a forced refresh on reconnect.
        assert provider._sse_had_connected is True, (
            '_sse_had_connected must not be reset by _at_fork_reinit; '
            'resetting it would silently skip the post-fork missed-event refresh'
        )

    # ---------- Gap 2: keepalive lines reset the reconnect backoff ----------

    def test_keepalive_line_resets_reconnect_backoff(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A `: keepalive` comment line must reset the SSE reconnect backoff to 1s.

        Drives _sse_listener synchronously with a mocked Session:

        1. a non-200 connect waits 1s and doubles the delay to 2s;
        2. a 200 stream that delivers NO data must NOT reset the delay (waits 2s,
           doubles to 4s) -- resetting on a bare 200 would busy-loop against a
           misbehaving endpoint that accepts connections but immediately closes them;
        3. a 200 stream carrying a non-SSE body (an HTML error page from a proxy)
           must NOT reset the delay either (waits 4s, doubles to 8s), otherwise every
           cycle delivers lines and the backoff is pinned at 1s forever;
        4. a 200 stream that delivers only a `: keepalive` comment must reset the
           delay, so the wait after that stream ends is back to 1s (not 8s).
        """
        import logfire.variables.remote as remote_module

        provider = LogfireRemoteVariableProvider(
            base_url=REMOTE_BASE_URL,
            token=REMOTE_TOKEN,
            options=VariablesOptions(
                block_before_first_resolve=False,
                polling_interval=timedelta(seconds=60),
            ),
        )

        recorded_delays: list[float] = []

        def recording_wait(delay: float) -> None:
            recorded_delays.append(delay)
            if len(recorded_delays) >= 4:
                provider._shutdown = True

        monkeypatch.setattr(provider, '_wait_for_reconnect', recording_wait)

        response_non_200 = unittest.mock.MagicMock(status_code=401)
        response_empty_stream = unittest.mock.MagicMock(status_code=200)
        response_empty_stream.iter_lines.return_value = []
        response_html_body = unittest.mock.MagicMock(status_code=200)
        response_html_body.iter_lines.return_value = ['<html>', '<body>502 Bad Gateway</body>', '</html>']
        response_keepalive = unittest.mock.MagicMock(status_code=200)
        response_keepalive.iter_lines.return_value = [': keepalive']

        mock_session = unittest.mock.MagicMock()
        mock_session.__enter__.return_value = mock_session
        mock_session.get.side_effect = [
            response_non_200,
            response_empty_stream,
            response_html_body,
            response_keepalive,
        ]
        monkeypatch.setattr(remote_module, 'Session', unittest.mock.MagicMock(return_value=mock_session))

        provider._sse_listener()

        assert recorded_delays == [1.0, 2.0, 4.0, 1.0], (
            f'Expected [1.0, 2.0, 4.0, 1.0]: only SSE framing resets the backoff, so a dataless '
            f'200 and a non-SSE HTML body keep backing off. Got {recorded_delays}'
        )

    # ---------- Gap 3: poll jitter stays within +/-10% ----------

    def test_worker_jitter_within_bounds(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The worker must call _worker_awaken.wait() with a timeout in [0.9, 1.1] * interval.

        We capture the actual timeout the worker passes to wait() by monkeypatching the
        Event so the recorded value comes from the production _worker code, not a copy of it.
        """
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=False,
                    polling_interval=timedelta(seconds=60),
                ),
            )
            wait_timeouts: list[float] = []

            def capturing_wait(timeout: float | None = None) -> bool:
                if timeout is not None:
                    wait_timeouts.append(timeout)
                # Immediately return False (not awakened) and signal shutdown so
                # the worker exits after one iteration.
                provider._shutdown = True
                return False

            monkeypatch.setattr(provider._worker_awaken, 'wait', capturing_wait)
            try:
                # Run one worker iteration synchronously (the worker calls refresh then wait).
                provider._worker()

                assert len(wait_timeouts) >= 1, 'Worker must call _worker_awaken.wait()'
                base = provider._polling_interval.total_seconds()
                for t in wait_timeouts:
                    assert base * 0.9 <= t <= base * 1.1, (
                        f'Jittered wait {t:.3f}s is outside [{base * 0.9:.3f}, {base * 1.1:.3f}]'
                    )
            finally:
                provider._shutdown = True
                provider.shutdown(timeout_millis=100)

    def test_worker_scheduled_iteration_bypasses_interval_gate(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """An ordinary scheduled worker iteration must call refresh(force=True).

        The worker manages its own timing via the jittered wait, so it must bypass the
        interval gate in refresh(): a jittered wait that lands below the base interval
        (e.g. 54s of a 60s interval) would otherwise be silently skipped by the gate,
        pushing the effective polling interval up to 2x the configured value. The SSE
        force-event path is covered elsewhere; this guards the no-event path.
        """
        provider = LogfireRemoteVariableProvider(
            base_url=REMOTE_BASE_URL,
            token=REMOTE_TOKEN,
            options=VariablesOptions(
                block_before_first_resolve=False,
                polling_interval=timedelta(seconds=60),
            ),
        )

        refresh_force_args: list[bool] = []

        def capturing_refresh(force: bool = False) -> None:
            refresh_force_args.append(force)

        monkeypatch.setattr(provider, 'refresh', capturing_refresh)

        def stopping_wait(timeout: float | None = None) -> bool:
            provider._shutdown = True
            return False

        monkeypatch.setattr(provider._worker_awaken, 'wait', stopping_wait)

        assert not provider._force_refresh_event.is_set()
        try:
            provider._worker()
        finally:
            provider._shutdown = True
            provider.shutdown(timeout_millis=100)

        assert refresh_force_args == [True], (
            'The worker must force-refresh on ordinary scheduled iterations so the '
            'interval gate cannot skip a jittered wait that lands below the base interval'
        )

    # ---------- Gap 4: ETag / conditional GET / 304 handling ----------

    def test_304_keeps_config_and_updates_last_fetched_at(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A 304 response keeps the current config and updates _last_fetched_at without logging."""
        config_data: dict[str, Any] = {
            'variables': {
                'my_var': {
                    'name': 'my_var',
                    'labels': {'v1': {'version': 1, 'serialized_value': '"hello"'}},
                    'rollout': {'labels': {'v1': 1.0}},
                    'overrides': [],
                }
            }
        }

        request_mocker = requests_mock_module.Mocker()
        # First call returns 200 + ETag; second returns 304.
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            [
                {'json': config_data, 'status_code': 200, 'headers': {'ETag': '"abc123"'}},
                {'status_code': 304},
            ],
        )
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=False,
                    polling_interval=timedelta(seconds=60),
                ),
            )
            logged_errors: list[str] = []

            def _capture_log_error(msg: str, exc: Exception) -> None:
                logged_errors.append(msg)

            monkeypatch.setattr(provider, '_log_error', _capture_log_error)

            provider.refresh(force=True)  # 200 -- populates config and ETag
            first_config = provider._config
            assert first_config is not None
            assert provider._last_fetched_at is not None
            # Rewind the recorded timestamp so the strict later-than assertion below can
            # only pass if the 304 path actually refreshed it -- clock granularity could
            # otherwise let an unchanged timestamp slip through a >= comparison.
            rewound_fetched_at = provider._last_fetched_at - timedelta(hours=1)
            provider._last_fetched_at = rewound_fetched_at

            provider.refresh(force=True)  # 304 -- must not replace config or log an error
            assert provider._config is first_config, '304 must leave the cached config object untouched'
            assert provider.get_serialized_value('my_var').value == '"hello"'
            assert not logged_errors, f'Unexpected errors logged on 304: {logged_errors}'
            assert provider._last_fetched_at is not None
            assert provider._last_fetched_at > rewound_fetched_at, '304 must refresh _last_fetched_at'

    def test_if_none_match_sent_when_etag_known(self) -> None:
        """When a previous response set an ETag the next request must include If-None-Match."""
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            [
                {'json': {'variables': {}}, 'status_code': 200, 'headers': {'ETag': '"deadbeef"'}},
                {'json': {'variables': {}}, 'status_code': 200},
            ],
        )
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=False,
                    polling_interval=timedelta(seconds=60),
                ),
            )
            provider.refresh(force=True)  # stores ETag
            provider.refresh(force=True)  # sends If-None-Match

            assert request_mocker.call_count == 2
            second_request = request_mocker.request_history[1]
            assert second_request.headers.get('If-None-Match') == '"deadbeef"'

    def test_304_does_not_trip_error_logging(self) -> None:
        """A 304 response must never cause _log_error to be called (regression guard for PR #2111)."""
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            [
                {'json': {'variables': {}}, 'status_code': 200, 'headers': {'ETag': '"v1"'}},
                {'status_code': 304},
            ],
        )
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=False,
                    polling_interval=timedelta(seconds=60),
                ),
            )
            with warnings.catch_warnings():
                warnings.filterwarnings('error')
                provider.refresh(force=True)  # 200
                provider.refresh(force=True)  # 304 -- must not warn

    def test_304_resets_consecutive_failure_counter(self) -> None:
        """A 304 response must reset _consecutive_refresh_failures like a normal 200 success does."""
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            [
                {'json': {'variables': {}}, 'status_code': 200, 'headers': {'ETag': '"v1"'}},
                {'status_code': 500},  # transient failure -- increments counter
                {'status_code': 304},  # success -- must reset counter
            ],
        )
        with request_mocker, warnings.catch_warnings():
            warnings.simplefilter('ignore', RuntimeWarning)
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=False,
                    polling_interval=timedelta(seconds=60),
                ),
            )
            provider.refresh(force=True)  # 200 -- establishes config
            assert provider._consecutive_refresh_failures == 0
            provider.refresh(force=True)  # 500 -- increments counter
            assert provider._consecutive_refresh_failures == 1
            provider.refresh(force=True)  # 304 -- must reset counter to 0
            assert provider._consecutive_refresh_failures == 0, (
                '304 is a successful round-trip; the failure counter must be reset so a subsequent '
                'transient failure starts from zero and is correctly logged as a warning, not an error.'
            )

    def test_etag_stored_from_200_response(self) -> None:
        """A 200 response with an ETag header must store the ETag on the provider."""
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            json={'variables': {}},
            headers={'ETag': '"deadbeef"'},
        )
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=False,
                    polling_interval=timedelta(seconds=60),
                ),
            )
            assert provider._etag is None
            provider.refresh(force=True)
            assert provider._etag == '"deadbeef"'

    def test_no_etag_header_leaves_etag_none(self) -> None:
        """A 200 response without an ETag header must leave _etag as None."""
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=False,
                    polling_interval=timedelta(seconds=60),
                ),
            )
            provider.refresh(force=True)
            assert provider._etag is None

    def test_200_without_etag_clears_stale_etag(self) -> None:
        """A 200 response without ETag must clear a previously stored ETag (prevents stale validator)."""
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            [
                {'json': {'variables': {}}, 'status_code': 200, 'headers': {'ETag': '"v1"'}},
                {'json': {'variables': {}}, 'status_code': 200},  # no ETag
            ],
        )
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=False,
                    polling_interval=timedelta(seconds=60),
                ),
            )
            provider.refresh(force=True)
            assert provider._etag == '"v1"'
            provider.refresh(force=True)
            assert provider._etag is None  # cleared because 200 had no ETag

    def test_etag_not_stored_after_invalid_200(self) -> None:
        """A malformed 200 must not update _etag (guards against a permanently-stale validator).

        If we stored the ETag before validation and validation failed, every subsequent
        poll would send the stale If-None-Match and receive a 304, permanently locking
        the provider into the outdated config.
        """
        valid_data: dict[str, Any] = {'variables': {}}
        # A body where ``variables`` is a string -- not a dict -- triggers a ValidationError.
        malformed_data: dict[str, Any] = {'variables': 'not-a-dict'}

        request_mocker = requests_mock_module.Mocker()
        request_mocker.get(
            'http://localhost:8000/v1/variables/',
            [
                {'json': valid_data, 'status_code': 200, 'headers': {'ETag': '"v1"'}},
                {'json': malformed_data, 'status_code': 200, 'headers': {'ETag': '"v2"'}},
                {'status_code': 304},
            ],
        )
        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=False,
                    polling_interval=timedelta(seconds=60),
                ),
            )
            provider.refresh(force=True)  # valid 200 -- config and ETag set
            assert provider._etag == '"v1"'

            with warnings.catch_warnings():
                warnings.simplefilter('ignore', RuntimeWarning)
                provider.refresh(force=True)  # malformed 200 -- must NOT update ETag

            assert provider._etag == '"v1"', 'ETag must not change after a malformed 200 response'

            # The 304 should be accepted (ETag "v1" is still valid on the server)
            # and must not log an error.
            with warnings.catch_warnings():
                warnings.filterwarnings('error')
                provider.refresh(force=True)  # 304 -- silent, config unchanged

    # ---------- Gap 5: follow-up refresh after SSE-triggered fetch ----------

    def test_worker_schedules_follow_up_after_forced_refresh(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A forced (SSE-triggered) _worker iteration must set _followup_refresh_at ~2 s ahead."""
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})

        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=False,
                    polling_interval=timedelta(seconds=60),
                ),
            )

            # Simulate SSE wakeup with a forced refresh.
            provider._force_refresh_event.set()

            def patched_wait(timeout: float | None = None) -> bool:
                # Stop the loop after the first wait (follow-up must already be scheduled by now).
                provider._shutdown = True
                return False

            monkeypatch.setattr(provider._worker_awaken, 'wait', patched_wait)

            before = time.monotonic()
            try:
                provider._worker()
            finally:
                provider._shutdown = True
                provider.shutdown(timeout_millis=100)

            after = time.monotonic()
            assert provider._followup_refresh_at is not None
            assert before + 1.9 <= provider._followup_refresh_at <= after + 2.1

    def test_worker_executes_follow_up_refresh_when_timer_elapsed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """When the follow-up timer has elapsed, the worker must call refresh(force=True) once more."""
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})

        call_count = 0
        original_refresh = LogfireRemoteVariableProvider.refresh

        def counting_refresh(self_provider: LogfireRemoteVariableProvider, force: bool = False) -> None:
            nonlocal call_count
            call_count += 1
            original_refresh(self_provider, force=force)

        monkeypatch.setattr(LogfireRemoteVariableProvider, 'refresh', counting_refresh)

        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=False,
                    polling_interval=timedelta(seconds=60),
                ),
            )

            # Pre-set the follow-up timer to a time already elapsed so it fires on the first loop.
            provider._followup_refresh_at = time.monotonic() - 0.1

            wait_calls = 0

            def patched_wait(timeout: float | None = None) -> bool:
                nonlocal wait_calls
                wait_calls += 1
                if wait_calls >= 2:
                    provider._shutdown = True
                return False

            monkeypatch.setattr(provider._worker_awaken, 'wait', patched_wait)

            try:
                provider._worker()
            finally:
                provider._shutdown = True
                provider.shutdown(timeout_millis=100)

        # First loop: top-of-loop refresh (call 1), follow-up timer fires and clears the flag.
        # Second loop: top-of-loop refresh IS the follow-up (call 2).
        # Second wait triggers shutdown before a third refresh.
        # Exactly 2 calls -- a third would mean the old spurious fetch is back.
        assert call_count == 2

    def test_worker_skips_follow_up_refresh_on_shutdown(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """When _shutdown is set before the follow-up fires, the follow-up must not execute."""
        request_mocker = requests_mock_module.Mocker()
        request_mocker.get('http://localhost:8000/v1/variables/', json={'variables': {}})

        call_count = 0
        original_refresh = LogfireRemoteVariableProvider.refresh

        def counting_refresh(self_provider: LogfireRemoteVariableProvider, force: bool = False) -> None:
            nonlocal call_count
            call_count += 1
            original_refresh(self_provider, force=force)

        monkeypatch.setattr(LogfireRemoteVariableProvider, 'refresh', counting_refresh)

        with request_mocker:
            provider = LogfireRemoteVariableProvider(
                base_url=REMOTE_BASE_URL,
                token=REMOTE_TOKEN,
                options=VariablesOptions(
                    block_before_first_resolve=False,
                    polling_interval=timedelta(seconds=60),
                ),
            )

            # Pre-set an elapsed follow-up timer.
            provider._followup_refresh_at = time.monotonic() - 0.1

            def patched_wait(timeout: float | None = None) -> bool:
                # Signal shutdown as soon as the worker sleeps -- before the follow-up check.
                provider._shutdown = True
                return False

            monkeypatch.setattr(provider._worker_awaken, 'wait', patched_wait)

            try:
                provider._worker()
            finally:
                provider._shutdown = True
                provider.shutdown(timeout_millis=100)

        # The worker must break out of the loop (due to shutdown) BEFORE executing the follow-up,
        # so only the single normal refresh at the top of the loop should have been called.
        assert call_count == 1


def test_thread_pools_inherit_variable_overrides_and_targeting_context(config_kwargs: dict[str, Any]):
    config = VariablesConfig(
        variables={
            'pooled': VariableConfig(
                name='pooled',
                labels={'a': LabeledValue(version=1, serialized_value='"a"')},
                rollout=Rollout(labels={'a': 1.0}),
                overrides=[],
            )
        }
    )
    config_kwargs['variables'] = LocalVariablesOptions(config=config)
    logfire.configure(**config_kwargs)
    pooled = logfire.var('pooled', type=str, default='code')
    key_echo = logfire.var('key_echo', type=str, default=lambda targeting_key, attributes: targeting_key or 'no key')

    def value() -> str:
        return pooled.get().value

    async def evaluate() -> None:
        loop = asyncio.get_running_loop()
        with pooled.override('overridden'):
            assert await loop.run_in_executor(None, value) == 'overridden'
            with ThreadPoolExecutor() as executor:
                assert executor.submit(value).result() == 'overridden'
        with targeting_context('account-123'):
            assert await loop.run_in_executor(None, lambda: key_echo.get().value) == 'account-123'
        # A worker thread reuses its context, so the values must not leak into later tasks.
        with ThreadPoolExecutor(max_workers=1) as executor:
            with pooled.override('overridden'):
                executor.submit(value).result()
            assert executor.submit(value).result() == 'a'

            def failing_task() -> None:
                assert value() == 'overridden'
                raise ValueError('worker failed')

            with pooled.override('overridden'):
                with pytest.raises(ValueError, match='worker failed'):
                    executor.submit(failing_task).result()
            assert executor.submit(value).result() == 'a'

    asyncio.run(evaluate())
