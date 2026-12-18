from inline_snapshot import snapshot

import logfire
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
