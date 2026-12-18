from collections.abc import Awaitable as Awaitable, Callable
from logfire import LevelName as LevelName, Logfire as Logfire
from logfire._internal.integrations.llm_providers.semconv import ERROR_TYPE as ERROR_TYPE
from logfire._internal.utils import handle_internal_errors as handle_internal_errors
from logfire.propagate import attach_context as attach_context, get_context as get_context
from typing import Any, Protocol

class _RequestResponder(Protocol):
    """The MCP 1 responder interface used by instrumentation."""
    request: Any
    respond: Callable[..., Awaitable[None]]

def instrument_mcp(logfire_instance: Logfire, propagate_otel_context: bool): ...
