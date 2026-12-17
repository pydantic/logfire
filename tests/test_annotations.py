import pytest
from inline_snapshot import snapshot
from opentelemetry.trace import get_current_span

import logfire
from logfire._internal.exporters.test import TestExporter, TestLogExporter
from logfire.experimental.annotations import get_traceparent, raw_annotate_span, record_feedback, record_score


def test_get_traceparent(exporter: TestExporter):
    with logfire.span('hi') as span:
        traceparent = get_traceparent(span)
        assert (
            traceparent
            == get_traceparent(get_current_span())
            == snapshot('00-00000000000000000000000000000001-0000000000000001-01')
        )

    raw_annotate_span(traceparent, 'my_span_name', 'my_message', {'key': 'value'})

    record_feedback(
        traceparent,
        'factuality',
        0.1,
        comment='the mock agent lied',
        extra={'agent_name': 'mock'},
    )

    record_feedback(
        traceparent,
        'rudeness',
        'very',
    )

    assert exporter.exported_spans_as_dict(_include_pending_spans=True) == snapshot(
        [
            {
                'name': 'hi',
                'context': {'trace_id': 1, 'span_id': 2, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 1000000000,
                'end_time': 1000000000,
                'attributes': {
                    'code.filepath': 'test_annotations.py',
                    'code.function': 'test_get_traceparent',
                    'code.lineno': 123,
                    'logfire.msg_template': 'hi',
                    'logfire.msg': 'hi',
                    'logfire.span_type': 'pending_span',
                    'logfire.pending_parent_id': '0000000000000000',
                },
            },
            {
                'name': 'hi',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_annotations.py',
                    'code.function': 'test_get_traceparent',
                    'code.lineno': 123,
                    'logfire.msg_template': 'hi',
                    'logfire.msg': 'hi',
                    'logfire.span_type': 'span',
                },
            },
            {
                'name': 'my_span_name',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': True},
                'start_time': 3000000000,
                'end_time': 3000000000,
                'attributes': {
                    'logfire.span_type': 'annotation',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'my_span_name',
                    'logfire.msg': 'my_message',
                    'code.filepath': 'test_annotations.py',
                    'code.function': 'test_get_traceparent',
                    'code.lineno': 123,
                    'key': 'value',
                    'logfire.json_schema': '{"type":"object","properties":{"key":{},"logfire.span_type":{}}}',
                },
            },
            {
                'name': 'feedback: factuality',
                'context': {'trace_id': 1, 'span_id': 4, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': True},
                'start_time': 4000000000,
                'end_time': 4000000000,
                'attributes': {
                    'logfire.span_type': 'annotation',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'feedback: factuality',
                    'logfire.msg': 'feedback: factuality = 0.1',
                    'code.filepath': 'test_annotations.py',
                    'code.function': 'test_get_traceparent',
                    'code.lineno': 123,
                    'logfire.feedback.name': 'factuality',
                    'factuality': 0.1,
                    'logfire.feedback.comment': 'the mock agent lied',
                    'agent_name': 'mock',
                    'logfire.json_schema': '{"type":"object","properties":{"logfire.feedback.name":{},"factuality":{},"agent_name":{},"logfire.feedback.comment":{},"logfire.span_type":{}}}',
                },
            },
            {
                'name': 'feedback: rudeness',
                'context': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': True},
                'start_time': 5000000000,
                'end_time': 5000000000,
                'attributes': {
                    'logfire.span_type': 'annotation',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'feedback: rudeness',
                    'logfire.msg': "feedback: rudeness = 'very'",
                    'code.filepath': 'test_annotations.py',
                    'code.function': 'test_get_traceparent',
                    'code.lineno': 123,
                    'logfire.feedback.name': 'rudeness',
                    'rudeness': 'very',
                    'logfire.json_schema': '{"type":"object","properties":{"logfire.feedback.name":{},"rudeness":{},"logfire.span_type":{}}}',
                },
            },
        ]
    )


def test_record_score(logs_exporter: TestLogExporter):
    with logfire.span('agent run') as span:
        traceparent = get_traceparent(span)

    record_score(
        traceparent,
        name='human_review',
        value=1,
        label='approved',
        explanation='Sent as drafted',
        target='support_agent',
        evaluator_version='v2',
        extra={'reviewer.role': 'senior', 'gen_ai.evaluation.target': 'should_not_override'},
    )
    record_score(traceparent, 'accuracy', True, target='support_agent', agent_name='custom_agent')
    record_score(traceparent, 'concise', False, target='support_agent', agent_name='')
    record_score(traceparent, 'tone', 'helpful', target='support_agent')
    record_score(traceparent, 'clarity', label='clear', target='support_agent')
    record_score(traceparent, 'confidence', 0.85, target='support_agent')

    assert [log.log_record.event_name for log in logs_exporter.get_finished_logs()] == [
        'gen_ai.evaluation.result',
    ] * 6
    assert logs_exporter.exported_logs_as_dicts(include_instrumentation_scope=True) == snapshot(
        [
            {
                'body': 'evaluation: human_review=1 (approved)',
                'severity_number': 9,
                'severity_text': None,
                'attributes': {
                    'reviewer.role': 'senior',
                    'gen_ai.evaluation.target': 'support_agent',
                    'gen_ai.evaluation.name': 'human_review',
                    'gen_ai.evaluation.score.value': 1.0,
                    'gen_ai.evaluation.score.label': 'approved',
                    'gen_ai.evaluation.explanation': 'Sent as drafted',
                    'gen_ai.agent.name': 'support_agent',
                    'gen_ai.evaluation.evaluator.version': 'v2',
                },
                'timestamp': 3000000000,
                'observed_timestamp': 4000000000,
                'trace_id': 1,
                'span_id': 1,
                'trace_flags': 1,
                'instrumentation_scope': 'logfire.feedback',
            },
            {
                'body': 'evaluation: accuracy=True',
                'severity_number': 9,
                'severity_text': None,
                'attributes': {
                    'gen_ai.evaluation.name': 'accuracy',
                    'gen_ai.evaluation.target': 'support_agent',
                    'gen_ai.evaluation.score.value': 1.0,
                    'gen_ai.evaluation.score.label': 'pass',
                    'gen_ai.agent.name': 'custom_agent',
                },
                'timestamp': 5000000000,
                'observed_timestamp': 6000000000,
                'trace_id': 1,
                'span_id': 1,
                'trace_flags': 1,
                'instrumentation_scope': 'logfire.feedback',
            },
            {
                'body': 'evaluation: concise=False',
                'severity_number': 9,
                'severity_text': None,
                'attributes': {
                    'gen_ai.evaluation.name': 'concise',
                    'gen_ai.evaluation.target': 'support_agent',
                    'gen_ai.evaluation.score.value': 0.0,
                    'gen_ai.evaluation.score.label': 'fail',
                },
                'timestamp': 7000000000,
                'observed_timestamp': 8000000000,
                'trace_id': 1,
                'span_id': 1,
                'trace_flags': 1,
                'instrumentation_scope': 'logfire.feedback',
            },
            {
                'body': "evaluation: tone='helpful'",
                'severity_number': 9,
                'severity_text': None,
                'attributes': {
                    'gen_ai.evaluation.name': 'tone',
                    'gen_ai.evaluation.target': 'support_agent',
                    'gen_ai.evaluation.score.label': 'helpful',
                    'gen_ai.agent.name': 'support_agent',
                },
                'timestamp': 9000000000,
                'observed_timestamp': 10000000000,
                'trace_id': 1,
                'span_id': 1,
                'trace_flags': 1,
                'instrumentation_scope': 'logfire.feedback',
            },
            {
                'body': "evaluation: clarity='clear'",
                'severity_number': 9,
                'severity_text': None,
                'attributes': {
                    'gen_ai.evaluation.name': 'clarity',
                    'gen_ai.evaluation.target': 'support_agent',
                    'gen_ai.evaluation.score.label': 'clear',
                    'gen_ai.agent.name': 'support_agent',
                },
                'timestamp': 11000000000,
                'observed_timestamp': 12000000000,
                'trace_id': 1,
                'span_id': 1,
                'trace_flags': 1,
                'instrumentation_scope': 'logfire.feedback',
            },
            {
                'body': 'evaluation: confidence=0.85',
                'severity_number': 9,
                'severity_text': None,
                'attributes': {
                    'gen_ai.evaluation.name': 'confidence',
                    'gen_ai.evaluation.target': 'support_agent',
                    'gen_ai.evaluation.score.value': 0.85,
                    'gen_ai.agent.name': 'support_agent',
                },
                'timestamp': 13000000000,
                'observed_timestamp': 14000000000,
                'trace_id': 1,
                'span_id': 1,
                'trace_flags': 1,
                'instrumentation_scope': 'logfire.feedback',
            },
        ]
    )


def test_record_score_validation() -> None:
    with pytest.raises(ValueError, match='At least one of `value` or `label`'):
        record_score('', 'human_review', target='support_agent')

    with pytest.raises(ValueError, match='Cannot specify both a string `value` and `label`'):
        record_score('', 'human_review', 'approved', label='also_set', target='support_agent')


def test_record_score_bool_explicit_label(logs_exporter: TestLogExporter) -> None:
    with logfire.span('agent run') as span:
        traceparent = get_traceparent(span)

    record_score(traceparent, 'decision', True, label='accepted', target='support_agent')
    [record] = [log.log_record for log in logs_exporter.get_finished_logs()]
    assert record.event_name == 'gen_ai.evaluation.result'
    assert dict(record.attributes or {}) == snapshot(
        {
            'gen_ai.evaluation.name': 'decision',
            'gen_ai.evaluation.target': 'support_agent',
            'gen_ai.evaluation.score.value': 1.0,
            'gen_ai.evaluation.score.label': 'accepted',
            'gen_ai.agent.name': 'support_agent',
        }
    )


def test_record_score_omits_agent_name_overrides_extra(logs_exporter: TestLogExporter) -> None:
    with logfire.span('agent run') as span:
        traceparent = get_traceparent(span)

    record_score(
        traceparent,
        'concise',
        False,
        target='support_agent',
        agent_name='',
        extra={'gen_ai.agent.name': 'should_not_remain', 'reviewer.role': 'ops'},
    )
    [record] = [log.log_record for log in logs_exporter.get_finished_logs()]
    assert dict(record.attributes or {}) == {
        'reviewer.role': 'ops',
        'gen_ai.evaluation.name': 'concise',
        'gen_ai.evaluation.target': 'support_agent',
        'gen_ai.evaluation.score.value': 0.0,
        'gen_ai.evaluation.score.label': 'fail',
    }
