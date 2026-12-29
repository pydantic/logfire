from __future__ import annotations

from collections.abc import Callable

import pytest
from opentelemetry.sdk.metrics import Counter, Histogram
from opentelemetry.sdk.metrics.export import (
    AggregationTemporality,
    ConsoleMetricExporter,
    PeriodicExportingMetricReader,
)
from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation

from logfire._internal.exporters.api_key_gate import ApiKeyGatedMetricExporter, ApiKeyWriteAccess
from logfire._internal.exporters.quiet_metrics import QuietMetricExporter
from logfire._internal.exporters.wrapper import WrapperMetricExporter


def _quiet(exporter: ConsoleMetricExporter) -> WrapperMetricExporter:
    return QuietMetricExporter(exporter)


def _api_key_gated(exporter: ConsoleMetricExporter) -> WrapperMetricExporter:
    return ApiKeyGatedMetricExporter(exporter, ApiKeyWriteAccess())


@pytest.mark.parametrize('wrap', [pytest.param(_quiet, id='quiet'), pytest.param(_api_key_gated, id='api-key-gated')])
def test_wrapper_preserves_preferred_temporality(
    wrap: Callable[[ConsoleMetricExporter], WrapperMetricExporter],
):
    aggregation = ExplicitBucketHistogramAggregation([1.0, 2.0])
    inner = ConsoleMetricExporter(
        preferred_temporality={Counter: AggregationTemporality.DELTA},
        preferred_aggregation={Histogram: aggregation},
    )
    outer = wrap(inner)

    assert outer._preferred_temporality == inner._preferred_temporality  # type: ignore
    assert outer._preferred_aggregation == inner._preferred_aggregation  # type: ignore

    reader = PeriodicExportingMetricReader(outer, export_interval_millis=float('inf'))
    assert reader._preferred_temporality == inner._preferred_temporality  # type: ignore
    assert any(value is aggregation for value in reader._instrument_class_aggregation.values())  # type: ignore


def test_wrapper_explicit_preferences_override_wrapped_exporter():
    inner_agg = ExplicitBucketHistogramAggregation([1.0, 2.0])
    override_agg = ExplicitBucketHistogramAggregation([5.0, 10.0])
    inner = ConsoleMetricExporter(
        preferred_temporality={Counter: AggregationTemporality.DELTA},
        preferred_aggregation={Histogram: inner_agg},
    )
    outer = WrapperMetricExporter(
        inner,
        preferred_temporality={Counter: AggregationTemporality.CUMULATIVE},
        preferred_aggregation={Histogram: override_agg},
    )

    assert outer._preferred_temporality[Counter] == AggregationTemporality.CUMULATIVE  # type: ignore
    assert outer._preferred_aggregation[Histogram] is override_agg  # type: ignore
