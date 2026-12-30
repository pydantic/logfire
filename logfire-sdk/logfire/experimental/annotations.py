from __future__ import annotations

from typing import Any

from opentelemetry.trace import Span, set_span_in_context
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

import logfire
from logfire._internal.constants import ATTRIBUTES_MESSAGE_KEY, ATTRIBUTES_SPAN_TYPE_KEY
from logfire.propagate import attach_context

TRACEPARENT_PROPAGATOR = TraceContextTextMapPropagator()
TRACEPARENT_NAME = 'traceparent'
assert TRACEPARENT_NAME in TRACEPARENT_PROPAGATOR.fields

feedback_logfire = logfire.with_settings(custom_scope_suffix='feedback')

FEEDBACK_NAME_KEY = 'logfire.feedback.name'
FEEDBACK_COMMENT_KEY = 'logfire.feedback.comment'
RESERVED_ATTRIBUTE_KEYS = frozenset(
    {FEEDBACK_NAME_KEY, FEEDBACK_COMMENT_KEY, ATTRIBUTES_MESSAGE_KEY, ATTRIBUTES_SPAN_TYPE_KEY}
)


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
        name: The name of the evaluation. Cannot be a reserved attribute key.
        value: The value of the evaluation.
            Numbers are interpreted as scores, strings as labels, and booleans as assertions.
        comment: An optional reason for the evaluation.
        extra: Optional additional attributes to include in the span. Reserved attribute keys are ignored.
    """
    if name in RESERVED_ATTRIBUTE_KEYS:
        raise ValueError(f'Invalid feedback name {name!r}: reserved attribute')
    attributes: dict[str, Any] = {FEEDBACK_NAME_KEY: name, name: value}

    if extra:
        assert name not in extra  # TODO check better
        attributes.update({key: val for key, val in extra.items() if key not in RESERVED_ATTRIBUTE_KEYS})

    if comment:
        attributes[FEEDBACK_COMMENT_KEY] = comment

    raw_annotate_span(
        traceparent,
        f'feedback: {name}',
        f'feedback: {name} = {value!r}',
        attributes,
    )
