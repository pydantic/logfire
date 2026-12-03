from __future__ import annotations

from contextlib import AbstractContextManager, contextmanager, nullcontext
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
    slow_callbacks = log_slow_callbacks(logfire_instance, slow_duration)

    @contextmanager
    def cleanup() -> Generator[None, None, None]:
        try:
            with slow_callbacks:
                yield
        finally:
            if instrumentor.is_instrumented_by_opentelemetry:
                instrumentor.uninstrument()

    return cleanup()
