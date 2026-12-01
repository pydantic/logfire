from __future__ import annotations

import logging
from collections.abc import Callable, Generator
from contextlib import contextmanager
from threading import Event, Lock
from typing import Any, TypeVar

from logfire.integrations.valkey import RequestHook, RequestHookContext, ResponseHook, ResponseHookContext

try:
    from valkey import Valkey, exceptions
    from valkey.asyncio import Valkey as AsyncValkey
    from valkey.exceptions import ResponseError
except ModuleNotFoundError as exc:
    if exc.name != 'valkey':
        raise
    raise RuntimeError(
        '`logfire.instrument_valkey()` requires the `valkey` package.\n'
        'You can install this with:\n'
        "    pip install 'logfire[valkey]'"
    ) from exc

from opentelemetry.trace import Span, SpanKind, StatusCode, Tracer
from opentelemetry.util.types import AttributeValue
from wrapt import FunctionWrapper

from logfire._internal.constants import ATTRIBUTES_MESSAGE_KEY, ATTRIBUTES_MESSAGE_TEMPLATE_KEY
from logfire._internal.utils import is_instrumentation_suppressed, log_internal_error, truncate_string

_logger = logging.getLogger(__name__)

_METHOD = 'execute_command'
_MAX_QUERY_TEXT_LENGTH = 2048

# valkey-py strips these prefixes while constructing the corresponding exception classes.
_ERROR_CODES: dict[type[exceptions.ValkeyError], str] = {
    exceptions.NoScriptError: 'NOSCRIPT',
    exceptions.BusyLoadingError: 'LOADING',
    exceptions.OutOfMemoryError: 'OOM',
    exceptions.ExecAbortError: 'EXECABORT',
    exceptions.ReadOnlyError: 'READONLY',
    exceptions.NoPermissionError: 'NOPERM',
    exceptions.ModuleError: 'ERR',
    exceptions.AuthenticationWrongNumberOfArgsError: 'ERR',
    exceptions.ClusterDownError: 'CLUSTERDOWN',
    exceptions.ClusterCrossSlotError: 'CROSSSLOT',
    exceptions.MasterDownError: 'MASTERDOWN',
    exceptions.TryAgainError: 'TRYAGAIN',
    exceptions.MovedError: 'MOVED',
    exceptions.AskError: 'ASK',
}
_KNOWN_ERROR_PREFIXES = set(_ERROR_CODES.values()) | {'WRONGTYPE', 'BUSY', 'NOREPLICAS'}

_lock = Lock()
_active_installation: Event | None = None
_originals: list[tuple[type[Valkey] | type[AsyncValkey], Any, Any]] = []


def instrument_valkey(
    *,
    capture_statement: bool,
    request_hook: RequestHook | None,
    response_hook: ResponseHook | None,
    tracer: Tracer,
) -> None:
    """Instrument the `valkey` module so that spans are automatically created for each operation.

    See the `Logfire.instrument_valkey` method for details.
    """
    global _active_installation
    with _lock:
        if _active_installation is not None:
            return

        installation = Event()
        patches: list[tuple[type[Valkey] | type[AsyncValkey], Any, Any]] = []
        for cls, wrapper in (
            (Valkey, _traced_sync_wrapper(tracer, capture_statement, request_hook, response_hook)),
            (AsyncValkey, _traced_async_wrapper(tracer, capture_statement, request_hook, response_hook)),
        ):
            original = vars(cls)[_METHOD]
            patched = FunctionWrapper(original, wrapper, enabled=installation.is_set)
            patches.append((cls, original, patched))

        for cls, _, patched in patches:
            setattr(cls, _METHOD, patched)
        _originals.extend(patches)
        installation.set()
        _active_installation = installation


def uninstrument_valkey() -> None:
    """Remove Valkey instrumentation applied by `instrument_valkey`."""
    global _active_installation
    with _lock:
        if _active_installation is None:
            return
        _active_installation.clear()
        while _originals:
            cls, original, patched = _originals.pop()
            if vars(cls).get(_METHOD) is patched:
                setattr(cls, _METHOD, original)
        _active_installation = None


def _arg_to_str(arg: Any) -> str:
    if isinstance(arg, (bytes, bytearray)):
        return bytes(arg).decode('utf-8', errors='replace')
    return str(arg)


def _command_tokens(args: tuple[Any, ...]) -> list[str]:
    if not args:
        return []
    first = args[0]
    if isinstance(first, bytes):
        first = bytes.decode(first, errors='replace')
    elif isinstance(first, bytearray):
        first = bytearray.decode(first, errors='replace')
    return str.split(first) if isinstance(first, str) else []


def _span_name(tokens: list[str]) -> str:
    if tokens and len(tokens[0]) <= 32 and tokens[0].isascii() and tokens[0].isprintable():
        return tokens[0].upper()
    return 'valkey'


def _command_attributes(
    client: Valkey | AsyncValkey,
    args: tuple[Any, ...],
    tokens: list[str],
    command: str,
) -> dict[str, AttributeValue]:
    # The unpublished Valkey proposal also identifies these as sampling-relevant attributes:
    # https://github.com/open-telemetry/semantic-conventions/pull/4128
    arg_count = len(args) + max(0, len(tokens) - 1)
    display_arg_count = min(arg_count, _MAX_QUERY_TEXT_LENGTH // 2)
    display = (
        ' '.join([command] + ['?'] * (display_arg_count - 1))
        if tokens and command != 'valkey'
        else ' '.join(['?'] * display_arg_count)
    )
    if display_arg_count < arg_count:
        display += ' ...'
    display = truncate_string(display, max_length=_MAX_QUERY_TEXT_LENGTH)
    attributes: dict[str, AttributeValue] = {
        'db.system.name': 'valkey',
        'db.query.text': display,
        'db.valkey.args_length': arg_count,
        ATTRIBUTES_MESSAGE_TEMPLATE_KEY: '{db.query.text}',
        ATTRIBUTES_MESSAGE_KEY: display,
    }
    if command != 'valkey':
        attributes['db.operation.name'] = tokens[0]
    try:
        pool = getattr(client, 'connection_pool', None)
        connection_kwargs: dict[str, Any] = getattr(pool, 'connection_kwargs', {})
        address = connection_kwargs.get('host', connection_kwargs.get('path'))
        if address is not None:
            attributes['server.address'] = address
            port = connection_kwargs.get('port')
            if port is not None and port != 6379:
                attributes['server.port'] = port
        db = connection_kwargs.get('db')
        if db is not None:
            attributes['db.namespace'] = str(db)
        if command in {'FCALL', 'FCALL_RO', 'EVALSHA', 'EVALSHA_RO'}:
            procedure = tokens[1:2] or args[1:2]
            if procedure:
                attributes['db.stored_procedure.name'] = _arg_to_str(procedure[0])
    except Exception:
        log_internal_error()
    return attributes


def _capture_statement(span: Span, args: tuple[Any, ...], command: str, capture_statement: bool) -> None:
    # These commands can carry credentials without recognizable secret names.
    if (
        not capture_statement
        or not span.is_recording()
        or command in {'ACL', 'AUTH', 'CONFIG', 'HELLO', 'MIGRATE', 'valkey'}
    ):
        return
    try:
        parts: list[str] = []
        length = 0
        for arg in args:
            part = _arg_to_str(arg)[: _MAX_QUERY_TEXT_LENGTH + 1]
            parts.append(part)
            length += len(part) + 1
            if length > _MAX_QUERY_TEXT_LENGTH + 1:
                break
        statement = truncate_string(' '.join(parts), max_length=_MAX_QUERY_TEXT_LENGTH)
        span.set_attribute('db.valkey.command', statement)
    except Exception:
        log_internal_error()


T = TypeVar('T')


def _execute_hook(hook: Callable[[T], None], context: T) -> None:
    try:
        hook(context)
    except Exception:
        _logger.warning('Exception raised by hook %r', hook, exc_info=True)


def _response_error_code(error: exceptions.ValkeyError) -> str | None:
    if code := _ERROR_CODES.get(type(error)):
        return code
    if error.args and isinstance(error.args[0], str):
        # Only capture known protocol prefixes, never arbitrary words from an error message.
        prefix = str.partition(error.args[0], ' ')[0]
        if prefix in _KNOWN_ERROR_PREFIXES:
            return prefix
    return None


@contextmanager
def _command_span(tracer: Tracer, command: str, attributes: dict[str, AttributeValue]) -> Generator[Span, None, None]:
    with tracer.start_as_current_span(
        command,
        kind=SpanKind.CLIENT,
        attributes=attributes,
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        try:
            yield span
        except (
            ResponseError,
            exceptions.BusyLoadingError,
            exceptions.AuthenticationError,
            exceptions.AuthorizationError,
        ) as exc:
            # Valkey can include raw command arguments in server error messages.
            span.set_status(StatusCode.ERROR)
            code = _response_error_code(exc)
            if code is not None:
                span.set_attribute('db.response.status_code', code)
            span.set_attribute('error.type', code or type(exc).__qualname__)
            span.add_event('exception', {'exception.type': type(exc).__qualname__})
            raise
        except Exception as exc:
            span.set_status(StatusCode.ERROR)
            span.set_attribute('error.type', type(exc).__qualname__)
            span.record_exception(exc, escaped=True)
            raise


def _traced_sync_wrapper(
    tracer: Tracer,
    capture_statement: bool,
    request_hook: RequestHook | None,
    response_hook: ResponseHook | None,
):
    def wrapper(wrapped: Any, instance: Valkey, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
        if is_instrumentation_suppressed():
            return wrapped(*args, **kwargs)
        tokens = _command_tokens(args)
        command = _span_name(tokens)
        attributes = _command_attributes(instance, args, tokens, command)
        with _command_span(tracer, command, attributes) as span:
            _capture_statement(span, args, command, capture_statement)
            if request_hook is not None:
                _execute_hook(request_hook, RequestHookContext(span, instance, args, kwargs.copy()))
            response = wrapped(*args, **kwargs)
            if response_hook is not None:
                _execute_hook(response_hook, ResponseHookContext(span, instance, response))
            return response

    return wrapper


def _traced_async_wrapper(
    tracer: Tracer,
    capture_statement: bool,
    request_hook: RequestHook | None,
    response_hook: ResponseHook | None,
):
    async def wrapper(wrapped: Any, instance: AsyncValkey, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
        if is_instrumentation_suppressed():
            return await wrapped(*args, **kwargs)
        tokens = _command_tokens(args)
        command = _span_name(tokens)
        attributes = _command_attributes(instance, args, tokens, command)
        with _command_span(tracer, command, attributes) as span:
            _capture_statement(span, args, command, capture_statement)
            if request_hook is not None:
                _execute_hook(request_hook, RequestHookContext(span, instance, args, kwargs.copy()))
            response = await wrapped(*args, **kwargs)
            if response_hook is not None:
                _execute_hook(response_hook, ResponseHookContext(span, instance, response))
            return response

    return wrapper
