import logging
from typing import TypedDict
from unittest.mock import patch

import pytest
import structlog
from inline_snapshot import snapshot
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans

import logfire
from logfire._internal.formatter import FormattingFailedWarning
from logfire.integrations.logging import LogfireLoggingHandler
from logfire.testing import TestExporter
from logfire.types import MessageTemplate


def test_stored_template(exporter: TestExporter):
    total = 12.345
    message: MessageTemplate = t'Order total: {total:.2f}'
    total = 99
    logfire.info(message)

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Order total: {total}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 1000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'Order total: {total}',
                    'logfire.msg': 'Order total: 12.35',
                    'code.filepath': 'test_t_strings.py',
                    'code.function': 'test_stored_template',
                    'code.lineno': 123,
                    'total': 12.345,
                    'logfire.json_schema': {'type': 'object', 'properties': {'total': {}}},
                },
            }
        ]
    )


def test_template_span(exporter: TestExporter):
    name = 'Alice'
    with logfire.span(t'Hello {name!r}'):
        pass

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Hello {name}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_t_strings.py',
                    'code.function': 'test_template_span',
                    'code.lineno': 123,
                    'name': 'Alice',
                    'logfire.msg_template': 'Hello {name}',
                    'logfire.msg': "Hello 'Alice'",
                    'logfire.json_schema': {'type': 'object', 'properties': {'name': {}}},
                    'logfire.span_type': 'span',
                },
            }
        ]
    )


@pytest.mark.parametrize('use_handler', [False, True])
def test_template_with_supplied_message(exporter: TestExporter, use_handler: bool):
    payload = {'password': 'DEMO_VALUE'}
    if use_handler:
        logger = logging.Logger('test')
        logger.addHandler(LogfireLoggingHandler())
        logger.info(t'Payload {payload}')
    else:
        logfire.log('info', t'Payload {payload}', attributes={'logfire.msg': 'override'})

    encoded = encode_spans(exporter.exported_spans)
    assert b'DEMO_VALUE' not in encoded.SerializeToString()
    [span] = encoded.resource_spans[0].scope_spans[0].spans
    attributes = {attr.key: attr.value.string_value for attr in span.attributes}
    assert span.name == attributes['logfire.msg_template'] == 'Payload {payload}'
    if use_handler:
        assert attributes['logfire.msg'] == "Payload [Scrubbed due to 'password']"
    else:
        assert attributes['logfire.msg'] == 'override'


def test_structlog_template(exporter: TestExporter):
    logger = structlog.wrap_logger(structlog.ReturnLogger(), processors=[logfire.StructlogProcessor()])
    payload = {'password': 'DEMO_VALUE'}
    logger.info(t'Payload {payload}', order_id=42)

    [record] = exporter.exported_spans_as_dict(parse_json_attributes=True)
    attributes = record['attributes']
    assert record['name'] == attributes['logfire.msg_template'] == 'Payload {payload}'
    assert attributes['logfire.msg'] == "Payload [Scrubbed due to 'password']"
    assert attributes['payload'] == {'password': "[Scrubbed due to 'password']"}
    assert attributes['order_id'] == 42
    assert b'DEMO_VALUE' not in encode_spans(exporter.exported_spans).SerializeToString()


class BadRepr(int):
    def __repr__(self) -> str:
        raise ValueError('bad repr')


@pytest.mark.parametrize('use_span', [False, True])
@pytest.mark.parametrize('conversion_error', [False, True])
def test_template_field_failure(exporter: TestExporter, use_span: bool, conversion_error: bool):
    name, currency = 'Alice', 'USD'
    if conversion_error:
        total = BadRepr(42)
        message = t'{name} paid {total!r} {currency}'
        operation = 'converting'
    else:
        total = None
        message = t'{name} paid {total:.2f} {currency}'
        operation = 'formatting'

    with pytest.warns(FormattingFailedWarning, match=f'Error {operation} field {{total}}'):
        if use_span:
            with logfire.span(message):
                pass
        else:
            logfire.info(message)

    [record] = exporter.exported_spans_as_dict(parse_json_attributes=True)
    attributes = record['attributes']
    assert record['name'] == attributes['logfire.msg_template'] == '{name} paid {total} {currency}'
    assert attributes['logfire.msg'] == 'Alice paid {total} USD'
    assert attributes['name'] == 'Alice'
    assert attributes['total'] == (42 if conversion_error else 'null')
    assert attributes['currency'] == 'USD'


def test_template_scrubbing_after_field_failure(exporter: TestExporter):
    total = None
    payload = {'password': 'DEMO_VALUE'}
    with pytest.warns(FormattingFailedWarning, match='Error formatting field {total}'):
        logfire.info(t'{total:.2f} {payload}')
    [record] = exporter.exported_spans_as_dict()
    assert record['attributes']['logfire.msg'] == "{total} [Scrubbed due to 'password']"
    assert b'DEMO_VALUE' not in encode_spans(exporter.exported_spans).SerializeToString()


def test_internal_exception_template_fallback(exporter: TestExporter, caplog: pytest.LogCaptureFixture):
    name = 'Alice'
    with patch('logfire._internal.t_strings.template_chunks', side_effect=RuntimeError):
        logfire.info(t'Hello {name}')

    assert 'Caught an internal error in Logfire' in caplog.text
    [record] = exporter.exported_spans_as_dict()
    assert record['name'] == record['attributes']['logfire.msg'] == 'Hello {name}'
    assert record['attributes']['name'] == 'Alice'


@pytest.mark.parametrize('use_span', [False, True])
def test_explicit_attribute_precedence(exporter: TestExporter, use_span: bool):
    name = 'Alice'
    if use_span:
        with logfire.span(t'Hello {name}', name='Bob'):
            pass
        with logfire.span(f'Hello {name}', name='Bob'):
            pass
    else:
        logfire.info(t'Hello {name}', name='Bob')
        logfire.info(f'Hello {name}', name='Bob')

    template, fstring = exporter.exported_spans_as_dict()
    assert template['attributes']['logfire.msg'] == 'Hello Alice'
    assert fstring['attributes']['logfire.msg'] == 'Hello Bob'
    assert template['attributes']['name'] == fstring['attributes']['name'] == 'Bob'


StepAttributes = TypedDict('StepAttributes', {'next(steps)': list[int]}, total=False)


@pytest.mark.parametrize('use_span', [False, True])
@pytest.mark.parametrize('override', [False, True])
def test_repeated_expression(exporter: TestExporter, use_span: bool, override: bool):
    steps = iter([1, 2])
    attributes: StepAttributes = {'next(steps)': [3, 4]} if override else {}
    if use_span:
        with logfire.span(t'From {next(steps)} to {next(steps)}', **attributes):
            pass
    else:
        logfire.info(t'From {next(steps)} to {next(steps)}', **attributes)

    [record] = exporter.exported_spans_as_dict(parse_json_attributes=True)
    attrs = record['attributes']
    assert record['name'] == 'From {next(steps)} to {next(steps)}'
    assert attrs['logfire.msg'] == 'From 1 to 2'
    assert attrs['next(steps)'] == ([3, 4] if override else 2)
    assert attrs['logfire.json_schema']['properties']['next(steps)'] == ({'type': 'array'} if override else {})
