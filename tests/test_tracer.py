from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any, cast

from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor, TracerProvider as SDKTracerProvider
from opentelemetry.trace import NoOpTracerProvider

from logfire._internal.config import GLOBAL_CONFIG
from logfire._internal.tracer import ProxyTracerProvider


class _RecordingProcessor(SpanProcessor):
    def __init__(self) -> None:
        self.ended_spans: list[ReadableSpan] = []

    def on_end(self, span: ReadableSpan) -> None:
        self.ended_spans.append(span)


def _returns_within(action: Callable[[], object], seconds: float = 5.0) -> bool:
    """Run `action` in a thread and report whether it finished before `seconds`."""
    thread = threading.Thread(target=action, daemon=True)
    thread.start()
    thread.join(seconds)
    return not thread.is_alive()


def test_force_flush_does_not_deadlock_when_an_exporter_reads_the_resource() -> None:
    # An exporter may read `get_tracer_provider().resource` while it exports, which is
    # `ProxyTracerProvider.resource` and takes the proxy lock. The flush runs the exporter,
    # so it must not hold that lock (https://github.com/pydantic/logfire/issues/2789).
    proxy = ProxyTracerProvider(SDKTracerProvider(), GLOBAL_CONFIG)

    class ResourceReadingProvider(SDKTracerProvider):
        def force_flush(self, timeout_millis: int = 30000) -> bool:
            proxy.resource
            return True

    proxy.set_provider(ResourceReadingProvider())

    assert _returns_within(proxy.force_flush)


def test_shutdown_does_not_deadlock_when_an_exporter_reads_the_resource() -> None:
    proxy = ProxyTracerProvider(SDKTracerProvider(), GLOBAL_CONFIG)

    class ResourceReadingProvider(SDKTracerProvider):
        def shutdown(self) -> None:
            proxy.resource

    proxy.set_provider(ResourceReadingProvider())

    assert _returns_within(proxy.shutdown)


def test_shutdown_waits_for_an_in_flight_flush() -> None:
    # Releasing the lock must not let shutdown run against a provider that is still flushing.
    proxy = ProxyTracerProvider(SDKTracerProvider(), GLOBAL_CONFIG)
    flush_started = threading.Event()
    release_flush = threading.Event()
    shutdown_started = threading.Event()

    class SlowProvider(SDKTracerProvider):
        def force_flush(self, timeout_millis: int = 30000) -> bool:
            flush_started.set()
            release_flush.wait(5)
            return True

        def shutdown(self) -> None:
            shutdown_started.set()

    proxy.set_provider(SlowProvider())
    flush_thread = threading.Thread(target=proxy.force_flush, daemon=True)
    flush_thread.start()
    assert flush_started.wait(2)

    operation_lock = proxy.operation_lock
    shutdown_attempted = threading.Event()

    class NotifyingLock:
        def __enter__(self) -> None:
            shutdown_attempted.set()
            operation_lock.acquire()

        def __exit__(self, *args: object) -> None:
            operation_lock.release()

    proxy.operation_lock = cast(Any, NotifyingLock())
    shutdown_thread = threading.Thread(target=proxy.shutdown, daemon=True)
    shutdown_thread.start()

    # Wait until shutdown actually tries to take the operation lock. A version without
    # serialization never sets this event, so the test fails instead of passing by luck.
    assert shutdown_attempted.wait(2)
    assert not shutdown_started.is_set()

    release_flush.set()
    flush_thread.join(5)
    shutdown_thread.join(5)
    assert shutdown_started.is_set()


def test_add_span_processor_waits_for_an_in_flight_flush() -> None:
    proxy = ProxyTracerProvider(SDKTracerProvider(), GLOBAL_CONFIG)
    flush_started = threading.Event()
    release_flush = threading.Event()
    events: list[str] = []

    class SlowProvider(SDKTracerProvider):
        def force_flush(self, timeout_millis: int = 30000) -> bool:
            events.append('flush_start')
            flush_started.set()
            release_flush.wait(5)
            events.append('flush_end')
            return True

        def add_span_processor(self, span_processor: SpanProcessor) -> None:
            events.append('add_span_processor')
            super().add_span_processor(span_processor)

    provider = SlowProvider()
    proxy.set_provider(provider)
    flush_thread = threading.Thread(target=proxy.force_flush, daemon=True)
    flush_thread.start()
    assert flush_started.wait(2)

    operation_lock = proxy.operation_lock
    add_attempted = threading.Event()

    class NotifyingLock:
        def __enter__(self) -> None:
            add_attempted.set()
            operation_lock.acquire()

        def __exit__(self, *args: object) -> None:
            operation_lock.release()

    proxy.operation_lock = cast(Any, NotifyingLock())
    processor = _RecordingProcessor()
    add_thread = threading.Thread(target=proxy.add_span_processor, args=(processor,), daemon=True)
    add_thread.start()

    # A version where `add_span_processor` does not take `operation_lock` never sets this
    # event, so the test fails deterministically instead of passing by timing luck.
    assert add_attempted.wait(2)
    assert events == ['flush_start']

    release_flush.set()
    flush_thread.join(5)
    add_thread.join(5)
    assert events == ['flush_start', 'flush_end', 'add_span_processor']

    with provider.get_tracer('test').start_as_current_span('after_add'):
        pass
    assert len(processor.ended_spans) == 1


def test_add_span_processor_waits_for_an_in_flight_shutdown() -> None:
    proxy = ProxyTracerProvider(SDKTracerProvider(), GLOBAL_CONFIG)
    shutdown_started = threading.Event()
    release_shutdown = threading.Event()
    events: list[str] = []

    class SlowProvider(SDKTracerProvider):
        def shutdown(self) -> None:
            events.append('shutdown_start')
            shutdown_started.set()
            release_shutdown.wait(5)
            events.append('shutdown_end')

        def add_span_processor(self, span_processor: SpanProcessor) -> None:
            events.append('add_span_processor')
            super().add_span_processor(span_processor)

    proxy.set_provider(SlowProvider())
    shutdown_thread = threading.Thread(target=proxy.shutdown, daemon=True)
    shutdown_thread.start()
    assert shutdown_started.wait(2)

    operation_lock = proxy.operation_lock
    add_attempted = threading.Event()

    class NotifyingLock:
        def __enter__(self) -> None:
            add_attempted.set()
            operation_lock.acquire()

        def __exit__(self, *args: object) -> None:
            operation_lock.release()

    proxy.operation_lock = cast(Any, NotifyingLock())
    add_thread = threading.Thread(target=proxy.add_span_processor, args=(_RecordingProcessor(),), daemon=True)
    add_thread.start()

    assert add_attempted.wait(2)
    assert events == ['shutdown_start']

    release_shutdown.set()
    shutdown_thread.join(5)
    add_thread.join(5)
    assert events == ['shutdown_start', 'shutdown_end', 'add_span_processor']


def test_add_span_processor_ignores_non_sdk_provider() -> None:
    proxy = ProxyTracerProvider(NoOpTracerProvider(), GLOBAL_CONFIG)
    processor = _RecordingProcessor()

    assert proxy.add_span_processor(processor) is None
    assert processor.ended_spans == []


def test_add_span_processor_does_not_deadlock_when_the_provider_reads_the_resource() -> None:
    proxy = ProxyTracerProvider(SDKTracerProvider(), GLOBAL_CONFIG)

    class ResourceReadingProvider(SDKTracerProvider):
        def add_span_processor(self, span_processor: SpanProcessor) -> None:
            proxy.resource
            super().add_span_processor(span_processor)

    proxy.set_provider(ResourceReadingProvider())

    assert _returns_within(lambda: proxy.add_span_processor(_RecordingProcessor()))
