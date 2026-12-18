import logging

import pytest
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


@pytest.mark.parametrize('use_span', [False, True])
def test_template_format_failure_preserves_attributes(exporter: TestExporter, use_span: bool):
    name = 'Alice'
    total = None
    message = t'{name} paid {total:.2f}'
    with pytest.warns(FormattingFailedWarning, match='Error formatting field {total}'):
        if use_span:
            with logfire.span(message):
                pass
        else:
            logfire.info(message)

    [record] = exporter.exported_spans_as_dict(parse_json_attributes=True)
    attributes = record['attributes']
    assert record['name'] == attributes['logfire.msg_template'] == attributes['logfire.msg'] == '{name} paid {total}'
    assert attributes['name'] == 'Alice'
    assert attributes['total'] == 'null'
