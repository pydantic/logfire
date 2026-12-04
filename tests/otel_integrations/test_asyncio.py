from __future__ import annotations

import asyncio
import sys
from asyncio.events import Handle
from collections.abc import Callable
from contextvars import ContextVar
from functools import partial
from typing import Any

import opentelemetry.instrumentation.asyncio as otel_asyncio
import pytest
from dirty_equals import IsFloat
from inline_snapshot import snapshot
from opentelemetry.instrumentation.asyncio import AsyncioInstrumentor
from opentelemetry.sdk.metrics.export import ExponentialHistogram, InMemoryMetricReader, Sum
from opentelemetry.sdk.metrics.view import SumAggregation, View
from opentelemetry.trace import StatusCode

import logfire
from logfire.testing import TestExporter, TimeGenerator


def test_instrument_asyncio(monkeypatch: pytest.MonkeyPatch, exporter: TestExporter) -> None:
    monkeypatch.setenv('OTEL_PYTHON_ASYNCIO_COROUTINE_NAMES_TO_TRACE', 'work')
    original_run = Handle._run
    original_create_task = asyncio.create_task

    async def work() -> int:
        return 42

    async def main() -> None:
        with logfire.span('parent'):
            assert await asyncio.create_task(work()) == 42

    with logfire.instrument_asyncio(slow_duration=100):
        assert Handle._run is not original_run
        patched_run = Handle._run
        with logfire.instrument_asyncio(slow_duration=200):
            assert Handle._run is patched_run
        asyncio.run(main())

    assert Handle._run is original_run
    assert asyncio.create_task is original_create_task
    assert 'trace_coroutine' not in vars(AsyncioInstrumentor())
    assert exporter.exported_spans_as_dict(parse_json_attributes=True, include_instrumentation_scope=True) == snapshot(
        [
            {
                'name': 'asyncio coro-work',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 5000000000,
                'end_time': 6000000000,
                'instrumentation_scope': 'opentelemetry.instrumentation.asyncio',
                'attributes': {'logfire.span_type': 'span', 'logfire.msg': 'asyncio coro-work'},
            },
            {
                'name': 'parent',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 2000000000,
                'end_time': 9000000000,
                'instrumentation_scope': 'logfire',
                'attributes': {
                    'code.filepath': 'test_asyncio.py',
                    'code.function': 'main',
                    'code.lineno': 123,
                    'logfire.msg_template': 'parent',
                    'logfire.msg': 'parent',
                    'logfire.span_type': 'span',
                    'logfire.metrics': {
                        'asyncio.process.duration': {
                            'details': [
                                {
                                    'attributes': {'name': 'work', 'state': 'finished', 'type': 'coroutine'},
                                    'total': IsFloat(ge=0),
                                },
                            ],
                            'total': IsFloat(ge=0),
                        },
                        'asyncio.process.created': {
                            'details': [
                                {'attributes': {'name': 'work', 'state': 'finished', 'type': 'coroutine'}, 'total': 1},
                            ],
                            'total': 1,
                        },
                    },
                },
            },
        ]
    )

    with logfire.instrument_asyncio(slow_duration=100):
        assert Handle._run is not original_run
        assert asyncio.create_task is not original_create_task


def test_asyncio_to_thread_partial_callable_instance(
    monkeypatch: pytest.MonkeyPatch, exporter: TestExporter, metrics_reader: InMemoryMetricReader
) -> None:
    monkeypatch.setenv('OTEL_PYTHON_ASYNCIO_TO_THREAD_FUNCTION_NAMES_TO_TRACE', 'named_work')
    worker_context: ContextVar[str] = ContextVar('worker_context')
    worker_error = AttributeError('worker failed', name='__name__')
    original_to_thread = asyncio.to_thread
    original_get_func_name = getattr(otel_asyncio, '_get_func_name', None)

    class Work:
        def __call__(self, value: int, *, offset: int = 0) -> tuple[int, str]:
            if offset < 0:
                raise worker_error
            return value + offset, worker_context.get()

    def named_work() -> int:
        return 42

    async def main() -> None:
        worker_context.set('caller context')
        work = partial(Work(), 42)
        assert await asyncio.to_thread(work) == (42, 'caller context')
        assert await asyncio.to_thread(work, offset=1) == (43, 'caller context')
        with pytest.raises(AttributeError, match='worker failed') as exc:
            await asyncio.to_thread(work, offset=-1)
        assert exc.value is worker_error
        assert await asyncio.to_thread(named_work) == 42

    with logfire.instrument_asyncio(slow_duration=100):
        asyncio.run(main())

    assert asyncio.to_thread is original_to_thread
    assert getattr(otel_asyncio, '_get_func_name', None) is original_get_func_name
    assert [span['name'] for span in exporter.exported_spans_as_dict()] == ['asyncio to_thread-named_work']
    data = metrics_reader.get_metrics_data()
    assert data is not None
    duration = next(
        metric.data
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        if scope.scope.name == 'opentelemetry.instrumentation.asyncio'
        for metric in scope.metrics
        if metric.name == 'asyncio.process.duration'
    )
    assert isinstance(duration, ExponentialHistogram)
    counts: dict[tuple[str | None, str], int] = {}
    for point in duration.data_points:
        attributes = point.attributes
        assert attributes and attributes['type'] == 'to_thread'
        name, state = attributes.get('name'), attributes['state']
        assert name is None or isinstance(name, str)
        assert isinstance(state, str)
        counts[name, state] = point.count
    expected_counts: dict[tuple[str | None, str], int] = {('named_work', 'finished'): 1}
    if original_get_func_name is not None:
        expected_counts.update({(None, 'finished'): 2, (None, 'exception'): 1})
    assert counts == expected_counts


@pytest.mark.parametrize('include_counter', [False, True])
def test_asyncio_metrics_without_spans(
    monkeypatch: pytest.MonkeyPatch,
    exporter: TestExporter,
    metrics_reader: InMemoryMetricReader,
    config_kwargs: dict[str, Any],
    include_counter: bool,
) -> None:
    if include_counter:
        metrics_reader = InMemoryMetricReader()
        logfire.configure(
            **config_kwargs,
            metrics=logfire.MetricsOptions(
                additional_readers=[metrics_reader],
                views=[
                    *logfire.MetricsOptions.DEFAULT_VIEWS,
                    View(
                        meter_name='opentelemetry.instrumentation.asyncio',
                        instrument_name='asyncio.process.created',
                        aggregation=SumAggregation(),
                    ),
                ],
            ),
        )
    monkeypatch.delenv('OTEL_PYTHON_ASYNCIO_COROUTINE_NAMES_TO_TRACE', raising=False)

    async def work() -> None:
        raise ValueError('failed')

    async def main() -> None:
        with pytest.raises(ValueError, match='failed'):
            await asyncio.create_task(work())

    with logfire.instrument_asyncio(slow_duration=100):
        asyncio.run(main())

    assert exporter.exported_spans_as_dict() == []
    data = metrics_reader.get_metrics_data()
    assert data is not None
    scope = next(
        scope
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        if scope.scope.name == 'opentelemetry.instrumentation.asyncio'
    )
    metrics = {metric.name: metric for metric in scope.metrics}
    duration = metrics['asyncio.process.duration']
    assert duration.unit == 's'
    assert isinstance(duration.data, ExponentialHistogram)
    [point] = duration.data.data_points
    assert point.attributes == {'type': 'coroutine', 'name': 'work', 'state': 'exception'}
    assert point.count == 1

    if include_counter:
        counter = metrics['asyncio.process.created']
        assert isinstance(counter.data, Sum)
        [counter_point] = counter.data.data_points
        assert counter_point.attributes == point.attributes
        assert counter_point.value == 1
    else:
        assert 'asyncio.process.created' not in metrics


@pytest.mark.parametrize('suspend', [False, True])
def test_slow_asyncio_warning_names_original_coroutine(
    exporter: TestExporter, time_generator: TimeGenerator, suspend: bool
) -> None:
    async def work() -> None:
        time_generator()
        if suspend:
            await asyncio.sleep(0)

    async def main() -> None:
        with logfire.instrument_asyncio(slow_duration=2):
            await asyncio.create_task(work(), name='instrumented')
            await asyncio.get_running_loop().create_task(work(), name='direct')

    asyncio.run(main())

    messages = [span['attributes']['logfire.msg'] for span in exporter.exported_spans_as_dict()]
    assert messages == [
        f'Async task instrumented ({work.__qualname__}) blocked for 2.000 seconds',
        f'Async task direct ({work.__qualname__}) blocked for 2.000 seconds',
    ]


def test_asyncio_error_and_cancellation(monkeypatch: pytest.MonkeyPatch, exporter: TestExporter) -> None:
    monkeypatch.setenv('OTEL_PYTHON_ASYNCIO_COROUTINE_NAMES_TO_TRACE', 'fail,wait')

    async def fail() -> None:
        raise ValueError('failed')

    async def wait(started: asyncio.Event) -> None:
        started.set()
        await asyncio.Future[None]()

    async def main() -> None:
        with pytest.raises(ValueError, match='failed'):
            await asyncio.create_task(fail())
        started = asyncio.Event()
        task = asyncio.create_task(wait(started))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    with logfire.instrument_asyncio(slow_duration=100):
        asyncio.run(main())

    failed, cancelled = [
        span for span in exporter.exported_spans if (span.attributes or {}).get('logfire.span_type') == 'span'
    ]
    assert failed.name == 'asyncio coro-fail'
    assert failed.status.status_code is StatusCode.ERROR
    [event] = failed.events
    assert event.attributes is not None
    assert event.attributes['exception.message'] == 'failed'
    assert cancelled.name == 'asyncio coro-wait'
    assert cancelled.status.status_code is StatusCode.UNSET
    assert not cancelled.events


def test_instrument_asyncio_preserves_existing_instrumentation() -> None:
    instrumentor = AsyncioInstrumentor()
    instrumentor.instrument()
    try:
        original_run = Handle._run
        instrumented_create_task = asyncio.create_task
        with logfire.instrument_asyncio():
            assert Handle._run is original_run
        assert asyncio.create_task is instrumented_create_task
    finally:
        instrumentor.uninstrument()


def test_instrument_asyncio_cleanup_after_error() -> None:
    original_run = Handle._run
    instrumentor = AsyncioInstrumentor()
    with logfire.instrument_asyncio():
        instrumentor.uninstrument()
    assert Handle._run is original_run

    with pytest.raises(ValueError, match='failed'), logfire.instrument_asyncio():
        raise ValueError('failed')
    assert Handle._run is original_run
    assert not instrumentor.is_instrumented_by_opentelemetry


def test_instrument_asyncio_restores_hooks_if_setup_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    instrumentor = AsyncioInstrumentor()
    original_run = Handle._run
    original_get_func_name = getattr(otel_asyncio, '_get_func_name', None)

    def fail(**kwargs: Any) -> None:
        assert 'trace_coroutine' in vars(instrumentor)
        if original_get_func_name is None:
            assert 'trace_to_thread' in vars(instrumentor)
        else:
            assert getattr(otel_asyncio, '_get_func_name') is not original_get_func_name
        raise RuntimeError('setup failed')

    monkeypatch.setattr(instrumentor, 'instrument', fail)
    with pytest.raises(RuntimeError, match='setup failed'):
        logfire.instrument_asyncio()

    assert 'trace_coroutine' not in vars(instrumentor)
    assert 'trace_to_thread' not in vars(instrumentor)
    assert getattr(otel_asyncio, '_get_func_name', None) is original_get_func_name
    assert Handle._run is original_run


def test_instrument_asyncio_keeps_coroutine_if_wrapper_creation_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(self: AsyncioInstrumentor, coro: object) -> None:
        raise RuntimeError('wrapper creation failed')

    monkeypatch.setattr(AsyncioInstrumentor, 'trace_coroutine', fail)
    monkeypatch.delenv('PYTEST_CURRENT_TEST')  # Exercise the production internal error handler.

    async def work() -> int:
        return 42

    async def main() -> None:
        assert await asyncio.create_task(work()) == 42

    with logfire.instrument_asyncio(slow_duration=100):
        asyncio.run(main())


@pytest.mark.parametrize('legacy_name_lookup', [False, True])
def test_asyncio_to_thread_keeps_worker_if_name_lookup_fails(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, legacy_name_lookup: bool
) -> None:
    class Work:
        def __call__(self) -> int:
            return 42

    class WorkWithBrokenName(Work):
        @property
        def __name__(self) -> str:
            if legacy_name_lookup:
                raise AttributeError('worker name lookup failed', name='other_attribute')
            raise RuntimeError('worker name lookup failed')

    if legacy_name_lookup:

        def trace_to_thread(self: AsyncioInstrumentor, worker: partial[int]) -> partial[int]:
            _ = worker.func.__name__  # Older OpenTelemetry reads the partial target's name inline.
            return worker

        def wrap_to_thread_func(self: AsyncioInstrumentor, worker: partial[int]) -> Callable[..., int]:
            return self.trace_to_thread(worker)

        monkeypatch.delattr(otel_asyncio, '_get_func_name', raising=False)
        monkeypatch.setattr(AsyncioInstrumentor, 'trace_to_thread', trace_to_thread)
        monkeypatch.setattr(AsyncioInstrumentor, 'wrap_to_thread_func', wrap_to_thread_func, raising=False)

    monkeypatch.delenv('PYTEST_CURRENT_TEST')  # Exercise the production internal error handler.

    with logfire.instrument_asyncio(slow_duration=100):
        assert asyncio.run(asyncio.to_thread(partial(abs, -42))) == 42
        assert asyncio.run(asyncio.to_thread(partial(Work()))) == 42
        assert asyncio.run(asyncio.to_thread(partial(WorkWithBrokenName()))) == 42

    assert 'worker name lookup failed' in caplog.text
    assert 'trace_to_thread' not in vars(AsyncioInstrumentor())


def test_instrument_asyncio_missing_dependency(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, 'opentelemetry.instrumentation.asyncio', None)
    with pytest.raises(RuntimeError, match=r'pip install .*logfire\[asyncio\]'):
        logfire.instrument_asyncio()


def test_instrument_asyncio_transitive_import_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import builtins

    original_import = builtins.__import__

    def import_module(
        name: str,
        globals: dict[str, object] | None = None,
        locals: dict[str, object] | None = None,
        fromlist: tuple[str, ...] = (),
        level: int = 0,
    ) -> object:
        if name == 'opentelemetry.instrumentation.asyncio':
            raise ModuleNotFoundError(name='wrapt')
        return original_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, '__import__', import_module)
    with pytest.raises(ModuleNotFoundError) as exc:
        logfire.instrument_asyncio()
    assert exc.value.name == 'wrapt'
