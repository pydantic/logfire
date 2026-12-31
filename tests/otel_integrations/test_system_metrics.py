from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import psutil
import pytest
from inline_snapshot import snapshot
from opentelemetry.instrumentation.system_metrics import SystemMetricsInstrumentor
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

import logfire
from logfire._internal.integrations.system_metrics import cpu_busy_fraction, get_base_config
from tests.test_metrics import get_collected_metrics


def get_collected_metric_names(metrics_reader: InMemoryMetricReader) -> list[str]:
    try:
        return sorted(
            {
                metric['name']
                for metric in get_collected_metrics(metrics_reader)
                if metric['name'] != 'system.network.connections'
            }
        )
    finally:
        SystemMetricsInstrumentor().uninstrument()


def process_disk_io_supported() -> bool:
    io_counters = getattr(psutil.Process(), 'io_counters', None)
    if io_counters is None:
        return False
    try:
        io_counters()
    except (AttributeError, NotImplementedError, PermissionError):
        return False
    return True


def test_default_system_metrics_collection(metrics_reader: InMemoryMetricReader) -> None:
    logfire.instrument_system_metrics()
    assert get_collected_metric_names(metrics_reader) == snapshot(
        [
            'process.cpu.utilization',
            'system.cpu.load_average.1m',
            'system.cpu.simple_utilization',
            'system.memory.utilization',
            'system.process.count',
            'system.swap.utilization',
        ]
    )


def test_all_system_metrics_collection(metrics_reader: InMemoryMetricReader) -> None:
    logfire.instrument_system_metrics(base='full')
    collected_metric_names = get_collected_metric_names(metrics_reader)
    if process_disk_io_supported():
        collected_metric_names.pop(collected_metric_names.index('process.disk.io'))

    assert collected_metric_names == snapshot(
        [
            'cpython.gc.collected_objects',
            'cpython.gc.collections',
            'cpython.gc.uncollectable_objects',
            'process.context_switches',
            'process.cpu.core_utilization',
            'process.cpu.time',
            'process.cpu.utilization',
            'process.memory.usage',
            'process.memory.virtual',
            'process.open_file_descriptor.count',
            'process.runtime.cpython.gc_count',
            'process.thread.count',
            'system.cpu.load_average.1m',
            'system.cpu.simple_utilization',
            'system.cpu.time',
            'system.cpu.utilization',
            'system.disk.io',
            'system.disk.operations',
            'system.disk.time',
            'system.memory.usage',
            'system.memory.utilization',
            'system.network.dropped_packets',
            'system.network.errors',
            'system.network.io',
            'system.network.packets',
            'system.process.count',
            'system.swap.usage',
            'system.swap.utilization',
            'system.thread_count',
        ]
    )


def test_measure_process_runtime_cpu_utilization(metrics_reader: InMemoryMetricReader) -> None:
    # This metric is now deprecated by OTEL, but there isn't a strong reason to stop allowing it when requested
    logfire.instrument_system_metrics({'process.runtime.cpu.utilization': None}, base=None)  # type: ignore
    assert get_collected_metric_names(metrics_reader) == ['process.runtime.cpython.cpu.utilization']


def test_simple_cpu_utilization_in_metric_reader_threads(
    metrics_reader: InMemoryMetricReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each metric reader collects in its own thread and should measure since its own previous collection."""
    real_cpu_times = psutil.cpu_times()

    def set_cpu_times(user: float, idle: float) -> None:
        fields = {**dict.fromkeys(real_cpu_times._fields, 0.0), 'user': user, 'idle': idle}
        monkeypatch.setattr(psutil, 'cpu_times', lambda: real_cpu_times._replace(**fields))

    def collect() -> float:
        [metric] = get_collected_metrics(metrics_reader)
        assert metric['name'] == 'system.cpu.simple_utilization'
        [data_point] = metric['data']['data_points']
        return data_point['value']

    set_cpu_times(user=0, idle=0)
    logfire.instrument_system_metrics({'system.cpu.simple_utilization': None}, base=None)
    try:
        with ThreadPoolExecutor(1) as reader1, ThreadPoolExecutor(1) as reader2:
            set_cpu_times(user=1, idle=3)
            assert [reader.submit(collect).result() for reader in (reader1, reader2)] == [0.25, 0.25]
            set_cpu_times(user=4, idle=4)
            assert [reader.submit(collect).result() for reader in (reader1, reader2)] == [0.75, 0.75]
    finally:
        SystemMetricsInstrumentor().uninstrument()


def test_cpu_busy_fraction() -> None:
    before = {'user': 10.0, 'nice': 0.0, 'system': 5.0, 'idle': 80.0, 'iowait': 5.0, 'guest': 1.0, 'guest_nice': 0.0}
    after = {'user': 14.0, 'nice': 1.0, 'system': 6.0, 'idle': 87.0, 'iowait': 7.0, 'guest': 3.0, 'guest_nice': 1.0}
    # Busy: 4 user + 1 nice + 1 system. Idle: 7 idle + 2 iowait. Guest time is already in user and nice.
    assert cpu_busy_fraction(before, after) == 6 / 15
    assert cpu_busy_fraction(after, after) == 0


def test_system_cpu_load_average_1m(metrics_reader: InMemoryMetricReader) -> None:
    """Load average isn't in upstream `SystemMetricsInstrumentor` — Logfire emits it."""
    logfire.instrument_system_metrics({'system.cpu.load_average.1m': None}, base=None)
    assert get_collected_metric_names(metrics_reader) == ['system.cpu.load_average.1m']


def test_system_process_count(metrics_reader: InMemoryMetricReader) -> None:
    """Process count isn't in upstream `SystemMetricsInstrumentor` — Logfire emits it."""
    logfire.instrument_system_metrics({'system.process.count': None}, base=None)
    assert get_collected_metric_names(metrics_reader) == ['system.process.count']


def test_custom_system_metrics_collection(metrics_reader: InMemoryMetricReader) -> None:
    logfire.instrument_system_metrics(
        {
            'system.memory.utilization': ['available'],
            'process.cpu.core_utilization': None,
            'process.cpu.utilization': None,
        },
        base=None,
    )
    assert get_collected_metric_names(metrics_reader) == snapshot(
        [
            'process.cpu.core_utilization',
            'process.cpu.utilization',
            'system.memory.utilization',
        ]
    )


def test_basic_base():
    assert get_base_config('basic') == {
        'process.cpu.utilization': None,
        'system.cpu.simple_utilization': None,
        'system.memory.utilization': ['available'],
        'system.swap.utilization': ['used'],
        'system.cpu.load_average.1m': None,
        'system.process.count': None,
    }, 'Docs need to be updated if this test fails'


def test_full_base():
    config = get_base_config('full')
    config.pop('system.network.connections', None)
    assert config == {
        'system.cpu.simple_utilization': None,
        'system.cpu.time': ['idle', 'user', 'system', 'irq', 'softirq', 'nice', 'iowait', 'steal', 'interrupt', 'dpc'],
        'system.cpu.utilization': [
            'idle',
            'user',
            'system',
            'irq',
            'softirq',
            'nice',
            'iowait',
            'steal',
            'interrupt',
            'dpc',
        ],
        'system.memory.usage': [
            'available',
            'used',
            'free',
            'active',
            'inactive',
            'buffers',
            'cached',
            'shared',
            'wired',
            'slab',
            'total',
        ],
        'system.memory.utilization': [
            'available',
            'used',
            'free',
            'active',
            'inactive',
            'buffers',
            'cached',
            'shared',
            'wired',
            'slab',
        ],
        'system.swap.usage': ['used', 'free'],
        'system.swap.utilization': ['used'],
        'system.disk.io': ['read', 'write'],
        'system.disk.operations': ['read', 'write'],
        'system.disk.time': ['read', 'write'],
        'system.network.dropped.packets': ['transmit', 'receive'],
        'system.network.packets': ['transmit', 'receive'],
        'system.network.errors': ['transmit', 'receive'],
        'system.network.io': ['transmit', 'receive'],
        'system.thread_count': None,
        'process.runtime.gc_count': None,
        'process.open_file_descriptor.count': None,
        'process.memory.usage': None,
        'process.memory.virtual': None,
        'process.cpu.time': ['user', 'system'],
        # There's no reason for OTel to give a value here, so the docs say `None`
        'process.cpu.utilization': None,
        'process.cpu.core_utilization': None,
        'process.disk.io': ['read', 'write'],
        'process.thread.count': None,
        'process.context_switches': ['involuntary', 'voluntary'],
        'cpython.gc.collected_objects': None,
        'cpython.gc.collections': None,
        'cpython.gc.uncollectable_objects': None,
        'system.cpu.load_average.1m': None,
        'system.process.count': None,
    }, 'Docs and the MetricName type need to be updated if this test fails'


def test_empty_base():
    assert get_base_config(None) == {}


def test_invalid_base():
    with pytest.raises(ValueError):
        get_base_config('invalid')  # type: ignore
