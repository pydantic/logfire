from __future__ import annotations

from contextlib import AbstractContextManager, contextmanager, nullcontext
from types import CoroutineType
from typing import TYPE_CHECKING, Any

from ..async_ import log_slow_callbacks

if TYPE_CHECKING:
    from collections.abc import Generator

    from ..main import Logfire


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

    instrumentor.instrument(**kwargs)

    trace_coroutine_code = getattr(getattr(AsyncioInstrumentor, 'trace_coroutine', None), '__code__', None)

    def unwrap_task_coroutine(coro: CoroutineType[Any, Any, Any]) -> CoroutineType[Any, Any, Any] | None:
        if coro.cr_code is not trace_coroutine_code:
            return None

        # OpenTelemetry keeps the application coroutine in its wrapper's frame.
        # Get it before the callback runs, as completing the wrapper clears the frame.
        wrapped = getattr(coro.cr_frame, 'f_locals', {}).get('coro')
        if isinstance(wrapped, CoroutineType):  # pragma: no branch
            return wrapped  # pyright: ignore[reportUnknownVariableType]

    slow_callbacks = log_slow_callbacks(logfire_instance, slow_duration, unwrap_task_coroutine=unwrap_task_coroutine)

    @contextmanager
    def cleanup() -> Generator[None, None, None]:
        try:
            with slow_callbacks:
                yield
        finally:
            if instrumentor.is_instrumented_by_opentelemetry:
                instrumentor.uninstrument()

    return cleanup()
