from __future__ import annotations

import faulthandler
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from opentelemetry import metrics
from opentelemetry.metrics import Observation
from opentelemetry.sdk.metrics.export import (
    InMemoryMetricReader,
    MetricExporter,
    MetricExportResult,
    MetricsData,
    PeriodicExportingMetricReader,
    Sum,
)

import logfire
from logfire._internal.metrics import ProxyMeterProvider


class RecordingExporter(MetricExporter):
    def __init__(self) -> None:
        super().__init__()
        self.closed = False
        self.events: list[tuple[str, bool]] = []
        self.exported = threading.Event()

    def export(self, metrics_data: MetricsData, timeout_millis: float = 10_000, **kwargs: Any) -> MetricExportResult:
        self.events.append(('export', self.closed))
        self.exported.set()
        return MetricExportResult.SUCCESS

    def force_flush(self, timeout_millis: float = 10_000) -> bool:
        return True

    def shutdown(self, timeout_millis: float = 30_000, **kwargs: Any) -> None:
        self.closed = True
        self.events.append(('shutdown', self.closed))


class ControlledReader(PeriodicExportingMetricReader):
    flush_started: threading.Event | None = None
    resume_flush: threading.Event | None = None

    def force_flush(self, timeout_millis: float = 10_000) -> bool:
        if self.flush_started is not None:
            self.flush_started.set()
        if self.resume_flush is not None:
            _wait(self.resume_flush)
        return super().force_flush(timeout_millis)


def _wait(event: threading.Event) -> None:
    assert event.wait(2), 'metric lifecycle event was not reached'


def _start(action: Any) -> tuple[threading.Thread, list[BaseException]]:
    errors: list[BaseException] = []

    def run() -> None:
        try:
            action()
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, errors


def _join(worker: tuple[threading.Thread, list[BaseException]]) -> None:
    thread, errors = worker
    thread.join(2)
    assert not thread.is_alive(), 'metric lifecycle worker did not finish'
    assert not errors, errors


def _configure(reader: Any) -> None:
    logfire.configure(
        send_to_logfire=False,
        console=False,
        inspect_arguments=False,
        metrics=logfire.MetricsOptions(additional_readers=[reader]),
    )


def _lookup_case() -> None:
    reader = InMemoryMetricReader()
    _configure(reader)
    lookup = logfire.with_settings(custom_scope_suffix='callback_lookup')
    retained: list[object] = []

    def callback(options: Any) -> list[Observation]:
        retained.append(lookup.metric_counter('lookup_counter'))
        return [Observation(7)]

    retained.append(logfire.metric_gauge_callback('callback_gauge', callbacks=[callback]))
    assert logfire.force_flush()
    assert logfire.force_flush()
    assert reader.get_metrics_data() is not None
    assert retained
    logfire.shutdown(flush=False)


def _cross_flush_case() -> None:
    reader = ControlledReader(RecordingExporter(), export_interval_millis=float('inf'))
    _configure(reader)
    lookup = logfire.with_settings(custom_scope_suffix='collector_lookup')
    entered = threading.Event()
    allow_lookup = threading.Event()
    returned = threading.Event()
    reader.flush_started = threading.Event()
    retained: list[object] = []

    def callback(options: Any) -> list[Observation]:
        entered.set()
        _wait(allow_lookup)
        retained.append(lookup.metric_counter('lookup_counter'))
        returned.set()
        return [Observation(1)]

    retained.append(logfire.metric_gauge_callback('queue', callbacks=[callback]))
    collecting = _start(reader.collect)
    try:
        _wait(entered)
        flushing = _start(logfire.force_flush)
        _wait(reader.flush_started)
        allow_lookup.set()
        _join(collecting)
        _join(flushing)
        assert returned.is_set()
    finally:
        allow_lookup.set()
    logfire.shutdown(flush=False)


def _periodic_shutdown_case() -> None:
    exporter = RecordingExporter()
    reader = ControlledReader(exporter, export_interval_millis=60_000)
    _configure(reader)
    lookup = logfire.with_settings(custom_scope_suffix='shutdown_lookup')
    retained: list[object] = []

    def callback(options: Any) -> list[Observation]:
        exporter.events.append(('callback_started', exporter.closed))
        retained.append(lookup.metric_counter('lookup_counter'))
        exporter.events.append(('callback_returned', exporter.closed))
        return [Observation(1)]

    retained.append(logfire.metric_gauge_callback('queue', callbacks=[callback]))
    assert logfire.shutdown(timeout_millis=1000, flush=False)
    _wait(exporter.exported)
    assert exporter.events == [
        ('callback_started', False),
        ('callback_returned', False),
        ('export', False),
        ('shutdown', True),
    ]


def _configure_gap_case() -> None:
    reader = ControlledReader(RecordingExporter(), export_interval_millis=float('inf'))
    _configure(reader)
    proxy = metrics.get_meter_provider()
    assert isinstance(proxy, ProxyMeterProvider)
    counter = logfire.metric_counter('retained_counter')
    new_reader = InMemoryMetricReader()
    shutdown_returned = threading.Event()
    allow_setter = threading.Event()
    setter_attempted = threading.Event()
    setter_returned = threading.Event()
    release_flush = threading.Event()
    reader.flush_started = threading.Event()
    reader.resume_flush = release_flush
    old_shutdown = proxy.shutdown
    old_setter = proxy.set_meter_provider

    def shutdown(timeout_millis: float = 30_000) -> None:
        old_shutdown(timeout_millis)
        shutdown_returned.set()
        _wait(allow_setter)

    def setter(provider: Any) -> None:
        setter_attempted.set()
        old_setter(provider)
        setter_returned.set()

    with patch.object(proxy, 'shutdown', shutdown), patch.object(proxy, 'set_meter_provider', setter):
        configuring = _start(lambda: _configure(new_reader))
        try:
            _wait(shutdown_returned)
            # Existing configure leaves a gap here. A flush on the already
            # shut-down old provider is baseline behavior, not this repair's scope.
            flushing = _start(logfire.force_flush)
            _wait(reader.flush_started)
            allow_setter.set()
            _wait(setter_attempted)
            assert not setter_returned.wait(0.2), 'provider published before the old flush finished'
        finally:
            allow_setter.set()
            release_flush.set()
        _join(flushing)
        _join(configuring)
    assert setter_returned.is_set()
    counter.add(3)
    data = new_reader.get_metrics_data()
    assert data is not None
    assert [
        point.value
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
        if metric.name == 'retained_counter' and isinstance(metric.data, Sum)
        for point in metric.data.data_points
    ] == [3]
    logfire.shutdown(flush=False)


@pytest.mark.parametrize('case', ['lookup', 'cross_flush', 'periodic_shutdown', 'configure_gap'])
def test_metric_lifecycle_callbacks(case: str) -> None:
    # A broken lock cycle cannot be unwound by Event cleanup or daemon threads:
    # configured SDK providers also register shutdown handlers at interpreter exit.
    environment = {**os.environ, 'PYTHONPATH': os.pathsep.join(sys.path), 'PYTHONDONTWRITEBYTECODE': '1'}
    result = subprocess.run(
        [sys.executable, '-B', str(Path(__file__).resolve()), case],
        capture_output=True,
        text=True,
        timeout=8,
        env=environment,
    )
    assert result.returncode == 0, result.stdout + result.stderr


if __name__ == '__main__':
    faulthandler.dump_traceback_later(4)
    {
        'lookup': _lookup_case,
        'cross_flush': _cross_flush_case,
        'periodic_shutdown': _periodic_shutdown_case,
        'configure_gap': _configure_gap_case,
    }[sys.argv[1]]()
    faulthandler.cancel_dump_traceback_later()
