from __future__ import annotations

import os

from opentelemetry.sdk.environment_variables import OTEL_BSP_MAX_EXPORT_BATCH_SIZE, OTEL_BSP_SCHEDULE_DELAY
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter

from logfire._internal.exporters.wrapper import WrapperSpanProcessor

DEFAULT_MAX_EXPORT_BATCH_SIZE = 512


def batch_processor_sizes(
    max_queue_size: int | None, max_export_batch_size: int | None
) -> tuple[int | None, int | None]:
    """Resolve the `BatchSpanProcessor` size arguments.

    `None` means "use the `OTEL_BSP_*` environment variable, or the OpenTelemetry default".
    `BatchSpanProcessor` rejects a batch size larger than the queue size, so when only a (small) queue size
    is given, shrink the default batch size to fit rather than making `configure` fail.
    """
    if max_queue_size is not None and max_export_batch_size is None:
        default_batch_size = int(os.environ.get(OTEL_BSP_MAX_EXPORT_BATCH_SIZE) or DEFAULT_MAX_EXPORT_BATCH_SIZE)
        max_export_batch_size = min(default_batch_size, max_queue_size)
    return max_queue_size, max_export_batch_size


class DynamicBatchSpanProcessor(WrapperSpanProcessor):
    """A wrapper around a BatchSpanProcessor that dynamically adjusts the schedule delay.

    The initial schedule delay is set to 100ms, and after processing 10 spans, it is set to the value of
    the `OTEL_BSP_SCHEDULE_DELAY` environment variable (default: 500ms).
    This makes the initial experience of the SDK more responsive.
    """

    processor: BatchSpanProcessor  # pyright: ignore[reportIncompatibleVariableOverride]

    def __init__(
        self,
        exporter: SpanExporter,
        *,
        max_queue_size: int | None = None,
        max_export_batch_size: int | None = None,
    ) -> None:
        self.final_delay = float(os.environ.get(OTEL_BSP_SCHEDULE_DELAY) or 500)
        # Start with the configured value immediately if it's less than 100ms.
        initial_delay = min(self.final_delay, 100)
        max_queue_size, max_export_batch_size = batch_processor_sizes(max_queue_size, max_export_batch_size)
        super().__init__(
            BatchSpanProcessor(
                exporter,
                schedule_delay_millis=initial_delay,
                # `None` makes `BatchSpanProcessor` fall back to the `OTEL_BSP_*` environment variables.
                max_queue_size=max_queue_size,
                max_export_batch_size=max_export_batch_size,
            )
        )
        self.num_processed = 0

    def on_end(self, span: ReadableSpan) -> None:
        self.num_processed += 1
        if self.num_processed == 10:
            self.schedule_delay_millis = self.final_delay
        super().on_end(span)

    @property
    def batch_processor(self):
        return self.processor._batch_processor  # pyright: ignore[reportPrivateUsage]

    @property
    def span_exporter(self) -> SpanExporter:
        return self.batch_processor._exporter  # pyright: ignore[reportReturnType, reportPrivateUsage]

    @property
    def schedule_delay_millis(self) -> float:
        return self.batch_processor._schedule_delay * 1000  # pyright: ignore[reportPrivateUsage]

    @schedule_delay_millis.setter
    def schedule_delay_millis(self, value: float):
        self.batch_processor._schedule_delay = value / 1000  # pyright: ignore[reportPrivateUsage]
