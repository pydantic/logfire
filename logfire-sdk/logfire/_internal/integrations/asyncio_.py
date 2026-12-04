from __future__ import annotations

from contextlib import AbstractContextManager, ExitStack, contextmanager, nullcontext
from functools import partial
from types import CodeType, CoroutineType
from typing import TYPE_CHECKING, Any, cast
from weakref import ReferenceType, WeakKeyDictionary, ref

from ..async_ import log_slow_callbacks
from ..utils import handle_internal_errors

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from types import ModuleType

    from opentelemetry.instrumentation.asyncio import AsyncioInstrumentor

    from ..main import Logfire

    _ThreadWorker = Callable[..., Any]


def instrument_asyncio(
    logfire_instance: Logfire,
    slow_duration: float,
    **kwargs: Any,
) -> AbstractContextManager[None]:
    try:
        import opentelemetry.instrumentation.asyncio as otel_asyncio
    except ModuleNotFoundError as exc:
        if exc.name not in {'opentelemetry.instrumentation', 'opentelemetry.instrumentation.asyncio'}:
            raise
        raise RuntimeError(
            '`logfire.instrument_asyncio()` requires `opentelemetry-instrumentation-asyncio`. '
            "Install it with `pip install 'logfire[asyncio]'`."
        ) from exc

    instrumentor = otel_asyncio.AsyncioInstrumentor()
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

    with ExitStack() as patches:
        instrumentor.trace_coroutine = trace_coroutine
        patches.callback(delattr, instrumentor, 'trace_coroutine')
        _patch_to_thread_name_lookup(otel_asyncio, instrumentor, patches)
        instrumentor.instrument(**kwargs)
        restore_patches = patches.pop_all()

    slow_callbacks = log_slow_callbacks(logfire_instance, slow_duration, get_coroutine_source=get_coroutine_source)

    @contextmanager
    def cleanup() -> Generator[None, None, None]:
        try:
            with slow_callbacks:
                yield
        finally:
            restore_patches.close()
            if instrumentor.is_instrumented_by_opentelemetry:
                instrumentor.uninstrument()

    return cleanup()


def _patch_to_thread_name_lookup(
    otel_asyncio: ModuleType, instrumentor: AsyncioInstrumentor, patches: ExitStack
) -> None:
    original_get_func_name = getattr(otel_asyncio, '_get_func_name', None)
    if original_get_func_name is None:  # pragma: no cover
        # Older OpenTelemetry releases look up the name inline in trace_to_thread.
        original_trace_to_thread = cast('Callable[[_ThreadWorker], _ThreadWorker]', instrumentor.trace_to_thread)

        def trace_to_thread(func: _ThreadWorker) -> _ThreadWorker:
            with handle_internal_errors:
                try:
                    return original_trace_to_thread(func)
                except AttributeError as exc:
                    if exc.name != '__name__':
                        raise
            return func

        instrumentor.trace_to_thread = trace_to_thread
        patches.callback(delattr, instrumentor, 'trace_to_thread')
        return

    setattr(otel_asyncio, '_get_func_name', _get_func_name)
    patches.callback(setattr, otel_asyncio, '_get_func_name', original_get_func_name)


@handle_internal_errors
def _get_func_name(func: object) -> str | None:
    name: str | None = getattr(func, '__name__', None)
    while name is None and isinstance(func, partial):
        func = func.func
        name = getattr(func, '__name__', None)
    return name
