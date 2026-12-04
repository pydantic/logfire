from __future__ import annotations

from contextlib import AbstractContextManager, contextmanager, nullcontext
from types import CodeType, CoroutineType
from typing import TYPE_CHECKING, Any, cast
from weakref import ReferenceType, WeakKeyDictionary, ref

from ..async_ import log_slow_callbacks
from ..utils import handle_internal_errors

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from ..main import Logfire

    _ThreadWorker = Callable[..., Any]


def instrument_asyncio(
    logfire_instance: Logfire,
    slow_duration: float,
    **kwargs: Any,
) -> AbstractContextManager[None]:
    try:
        from opentelemetry.instrumentation.asyncio import AsyncioInstrumentor
    except ModuleNotFoundError as exc:
        if exc.name not in {'opentelemetry.instrumentation', 'opentelemetry.instrumentation.asyncio'}:
            raise
        raise RuntimeError(
            '`logfire.instrument_asyncio()` requires `opentelemetry-instrumentation-asyncio`. '
            "Install it with `pip install 'logfire[asyncio]'`."
        ) from exc

    instrumentor = AsyncioInstrumentor()
    if instrumentor.is_instrumented_by_opentelemetry:
        return nullcontext()

    original_trace_coroutine = cast(
        'Callable[[Any], CoroutineType[Any, Any, Any]]',
        instrumentor.trace_coroutine,  # pyright: ignore[reportUnknownMemberType]
    )
    coroutine_sources: WeakKeyDictionary[
        CoroutineType[Any, Any, Any], tuple[ReferenceType[CoroutineType[Any, Any, Any]], CodeType]
    ] = WeakKeyDictionary()

    def trace_coroutine(coro: Any) -> CoroutineType[Any, Any, Any]:
        # If OpenTelemetry can't create its wrapper, asyncio can still schedule the original coroutine.
        wrapper: CoroutineType[Any, Any, Any] = coro
        with handle_internal_errors:
            wrapper = original_trace_coroutine(coro)
            if isinstance(coro, CoroutineType):  # pragma: no branch
                # Keep the source location after the wrapper finishes and releases the application coroutine.
                original = cast('CoroutineType[Any, Any, Any]', coro)
                coroutine_sources[wrapper] = (ref(original), original.cr_code)
        return wrapper

    def get_coroutine_source(coro: CoroutineType[Any, Any, Any]) -> CoroutineType[Any, Any, Any] | CodeType | None:
        if source := coroutine_sources.get(coro):
            original, code = source
            return original() or code

    # Older OpenTelemetry releases use trace_to_thread to prepare the worker.
    to_thread_hook = 'wrap_to_thread_func' if hasattr(instrumentor, 'wrap_to_thread_func') else 'trace_to_thread'
    original_wrap_to_thread = cast('Callable[[_ThreadWorker], _ThreadWorker]', getattr(instrumentor, to_thread_hook))

    def wrap_to_thread(func: _ThreadWorker) -> _ThreadWorker:
        with handle_internal_errors:
            try:
                return original_wrap_to_thread(func)
            except AttributeError as exc:
                # OpenTelemetry can assume the worker (or a partial's target) has a __name__.
                if exc.name != '__name__':
                    raise
        return func

    instrumentor.trace_coroutine = trace_coroutine
    setattr(instrumentor, to_thread_hook, wrap_to_thread)
    try:
        instrumentor.instrument(**kwargs)
    except BaseException:
        del instrumentor.trace_coroutine
        delattr(instrumentor, to_thread_hook)
        raise

    slow_callbacks = log_slow_callbacks(logfire_instance, slow_duration, get_coroutine_source=get_coroutine_source)

    @contextmanager
    def cleanup() -> Generator[None, None, None]:
        try:
            with slow_callbacks:
                yield
        finally:
            del instrumentor.trace_coroutine
            delattr(instrumentor, to_thread_hook)
            if instrumentor.is_instrumented_by_opentelemetry:
                instrumentor.uninstrument()

    return cleanup()
