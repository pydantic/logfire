from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from opentelemetry._logs import LogRecord, SeverityNumber
from opentelemetry.trace import Span, set_span_in_context
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

import logfire
from logfire._internal.constants import ATTRIBUTES_MESSAGE_KEY, ATTRIBUTES_SPAN_TYPE_KEY
from logfire.propagate import attach_context
from logfire.version import VERSION

TRACEPARENT_PROPAGATOR = TraceContextTextMapPropagator()
TRACEPARENT_NAME = 'traceparent'
assert TRACEPARENT_NAME in TRACEPARENT_PROPAGATOR.fields

feedback_logfire = logfire.with_settings(custom_scope_suffix='feedback')
_feedback_logger = feedback_logfire.config.get_logger_provider().get_logger(
    feedback_logfire._otel_scope,  # pyright: ignore[reportPrivateUsage]
    VERSION,
)

_EVALUATION_RESULT_EVENT_NAME = 'gen_ai.evaluation.result'


def get_traceparent(span: Span | logfire.LogfireSpan) -> str:
    """Get a string representing the span context to use for annotating spans."""
    real_span: Span
    if isinstance(span, Span):
        real_span = span
    else:
        real_span = span._span  # pyright: ignore[reportAssignmentType, reportPrivateUsage]
        assert real_span
    context = set_span_in_context(real_span)
    carrier: dict[str, Any] = {}
    TRACEPARENT_PROPAGATOR.inject(carrier, context)
    return carrier.get(TRACEPARENT_NAME, '')


def raw_annotate_span(traceparent: str, span_name: str, message: str, attributes: dict[str, Any]) -> None:
    """Create a span of kind 'annotation' as a child of the span with the given traceparent."""
    with attach_context({TRACEPARENT_NAME: traceparent}, propagator=TRACEPARENT_PROPAGATOR):
        feedback_logfire.info(
            span_name,
            **attributes,  # pyright: ignore[reportArgumentType]
            **{
                ATTRIBUTES_MESSAGE_KEY: message,
                ATTRIBUTES_SPAN_TYPE_KEY: 'annotation',
            },
        )


def record_feedback(
    traceparent: str,
    name: str,
    value: int | float | bool | str,
    comment: str | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    """Attach feedback to a span.

    This is a more structured version of `raw_annotate_span`
    with special attributes recognized by the Logfire UI.

    Args:
        traceparent: The traceparent string.
        name: The name of the evaluation.
        value: The value of the evaluation.
            Numbers are interpreted as scores, strings as labels, and booleans as assertions.
        comment: An optional reason for the evaluation.
        extra: Optional additional attributes to include in the span.
    """
    attributes: dict[str, Any] = {'logfire.feedback.name': name, name: value}

    if extra:
        assert name not in extra  # TODO check better
        attributes.update(extra)

    if comment:
        attributes['logfire.feedback.comment'] = comment

    raw_annotate_span(
        traceparent,
        f'feedback: {name}',
        f'feedback: {name} = {value!r}',
        attributes,
    )


def record_score(
    traceparent: str,
    name: str,
    value: int | float | bool | str | None = None,
    *,
    label: str | None = None,
    explanation: str | None = None,
    target: str,
    agent_name: str | None = None,
    evaluator_version: str | None = None,
    extra: Mapping[str, Any] | None = None,
) -> None:
    """Record an evaluation score on an existing span as a `gen_ai.evaluation.result` log event.

    Args:
        traceparent: The traceparent string identifying the parent span.
        name: The evaluation name (`gen_ai.evaluation.name`).
        value: Optional score value. Booleans set `gen_ai.evaluation.score.value` to `1.0`/`0.0`
            and default `gen_ai.evaluation.score.label` to `'pass'`/`'fail'`. Numbers set
            `gen_ai.evaluation.score.value`. Strings set `gen_ai.evaluation.score.label`.
        label: Optional categorical score label (`gen_ai.evaluation.score.label`).
        explanation: Optional human-readable explanation (`gen_ai.evaluation.explanation`).
        target: Name of the evaluated agent or function (`gen_ai.evaluation.target`).
        agent_name: Agent name (`gen_ai.agent.name`), defaulting to `target`. Pass `''` to omit.
        evaluator_version: Optional evaluator version (`gen_ai.evaluation.evaluator.version`).
        extra: Optional additional attributes to include on the log event.
    """
    if isinstance(value, str):
        if label is not None:
            raise ValueError('Cannot specify both a string `value` and `label`.')
        score_value: float | None = None
        score_label: str | None = value
    elif isinstance(value, bool):
        score_value = 1.0 if value else 0.0
        score_label = ('pass' if value else 'fail') if label is None else label
    else:
        score_value = float(value) if value is not None else None
        score_label = label

    if score_value is None and score_label is None:
        raise ValueError('At least one of `value` or `label` must be provided.')

    attributes: dict[str, Any] = dict(extra) if extra else {}
    attributes['gen_ai.evaluation.name'] = name
    attributes['gen_ai.evaluation.target'] = target
    if score_value is not None:
        attributes['gen_ai.evaluation.score.value'] = score_value
    if score_label is not None:
        attributes['gen_ai.evaluation.score.label'] = score_label
    if explanation is not None:
        attributes['gen_ai.evaluation.explanation'] = explanation
    effective_agent_name = target if agent_name is None else agent_name
    if effective_agent_name:
        attributes['gen_ai.agent.name'] = effective_agent_name
    else:
        attributes.pop('gen_ai.agent.name', None)
    if evaluator_version is not None:
        attributes['gen_ai.evaluation.evaluator.version'] = evaluator_version

    if isinstance(value, bool):
        display = 'True' if value else 'False'
    elif score_value is None:
        display = repr(score_label)
    else:
        score_str = format(score_value, 'g')
        display = score_str if score_label is None else f'{score_str} ({score_label})'

    with attach_context({TRACEPARENT_NAME: traceparent}, propagator=TRACEPARENT_PROPAGATOR):
        _feedback_logger.emit(
            LogRecord(
                event_name=_EVALUATION_RESULT_EVENT_NAME,
                severity_number=SeverityNumber.INFO,
                body=f'evaluation: {name}={display}',
                attributes=attributes,
            )
        )
