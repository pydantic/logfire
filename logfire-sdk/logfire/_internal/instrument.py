from __future__ import annotations

import contextlib
import functools
import inspect
import warnings
from collections.abc import AsyncGenerator, Callable, Generator, Iterable, Sequence
from contextlib import AbstractContextManager, asynccontextmanager, contextmanager
from typing import TYPE_CHECKING, Any, LiteralString, TypeVar, cast

from opentelemetry import trace
from opentelemetry.util import types as otel_types
from typing_extensions import ParamSpec

from .constants import (
    ATTRIBUTES_LOG_LEVEL_NUM_KEY,
    ATTRIBUTES_MESSAGE_TEMPLATE_KEY,
    ATTRIBUTES_TAGS_KEY,
    LevelName,
    log_level_attributes,
)
from .stack_info import get_filepath_attribute
from .utils import safe_repr, uniquify_sequence

if TYPE_CHECKING:
    from .main import Logfire


P = ParamSpec('P')
R = TypeVar('R')


@contextmanager
def _cm():  # pragma: no cover
    yield


@asynccontextmanager
async def _acm():  # pragma: no cover
    yield


CONTEXTMANAGER_HELPER_CODE = getattr(_cm, '__code__', None)
ASYNCCONTEXTMANAGER_HELPER_CODE = getattr(_acm, '__code__', None)

GENERATOR_WARNING_MESSAGE = (
    '@logfire.instrument should only be used on generators if they are used as context managers. '
    'See https://logfire.pydantic.dev/docs/guides/advanced/generators/#using-logfireinstrument for more information.'
)


def _call_kind(func: Any) -> str:
    """Return 'generator', 'async_generator', 'coroutine' or 'sync' for what calling `func` gives.

    For a callable object this looks at the `__call__` defined on its type, since the object itself
    isn't a coroutine or generator function even when calling it returns one.
    """
    target: Any = func
    if not (
        inspect.isfunction(func)
        or inspect.ismethod(func)
        or inspect.isbuiltin(func)
        or inspect.isclass(func)
        or inspect.iscoroutinefunction(func)
        or inspect.isgeneratorfunction(func)
        or inspect.isasyncgenfunction(func)
    ):
        # `inspect.isroutine` isn't used above because it's also true for any object whose class defines `__get__`.
        while isinstance(target, functools.partial):
            target = target.func
        if not (
            inspect.isfunction(target)
            or inspect.ismethod(target)
            or inspect.isbuiltin(target)
            or inspect.isclass(target)
            or inspect.iscoroutinefunction(target)
            or inspect.isgeneratorfunction(target)
            or inspect.isasyncgenfunction(target)
        ):
            # Look up `__call__` on the type, since that's what calling the object uses.
            target_type: Any = cast(Any, type(target))
            target = inspect.getattr_static(target_type, '__call__', target)
            if isinstance(target, (staticmethod, classmethod)):
                target = cast(Any, target).__func__
    if inspect.isgeneratorfunction(target):
        return 'generator'
    if inspect.isasyncgenfunction(target):
        return 'async_generator'
    if inspect.iscoroutinefunction(target):
        return 'coroutine'
    return 'sync'


def instrument(
    logfire: Logfire,
    tags: Sequence[str],
    msg_template: LiteralString | None,
    span_name: str | None,
    extract_args: bool | Iterable[str],
    record_return: bool,
    allow_generator: bool,
    new_trace: bool,
    level: LevelName | int | None = None,
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    from .main import set_user_attributes_on_raw_span

    def decorator(func: Callable[P, R]) -> Callable[P, R]:
        if getattr(func, '__code__', None) in (CONTEXTMANAGER_HELPER_CODE, ASYNCCONTEXTMANAGER_HELPER_CODE):
            warnings.warn(
                '@logfire.instrument should be underneath @contextlib.[async]contextmanager so that it is applied first.',
                stacklevel=2,
            )

        attributes = get_attributes(func, msg_template, tags)
        open_span = get_open_span(logfire, attributes, span_name, extract_args, func, new_trace, level=level)

        kind = _call_kind(func)

        if kind == 'generator':
            if not allow_generator:
                warnings.warn(GENERATOR_WARNING_MESSAGE, stacklevel=2)

            def wrapper(*func_args: P.args, **func_kwargs: P.kwargs):  # pyright: ignore[reportUnknownParameterType, reportRedeclaration]
                with open_span(*func_args, **func_kwargs):
                    return (yield from cast(Generator[Any, Any, Any], func(*func_args, **func_kwargs)))
        elif kind == 'async_generator':
            if not allow_generator:
                warnings.warn(GENERATOR_WARNING_MESSAGE, stacklevel=2)

            async def wrapper(*func_args: P.args, **func_kwargs: P.kwargs) -> AsyncGenerator[Any, Any]:  # pyright: ignore[reportRedeclaration]
                with open_span(*func_args, **func_kwargs):
                    generator = cast(AsyncGenerator[Any, Any], func(*func_args, **func_kwargs))
                    try:
                        value = await generator.__anext__()
                        while True:
                            try:
                                sent = yield value
                            except BaseException as exc:
                                # Context managers must receive body exceptions, including GeneratorExit on close.
                                value = await generator.athrow(exc)
                            else:
                                value = await generator.asend(sent)
                    except StopAsyncIteration:
                        pass

        elif kind == 'coroutine':

            async def wrapper(*func_args: P.args, **func_kwargs: P.kwargs) -> R:  # pyright: ignore[reportRedeclaration]
                with open_span(*func_args, **func_kwargs) as span:
                    result: R = await cast(Any, func(*func_args, **func_kwargs))
                    if record_return:
                        # open_span returns a FastLogfireSpan, so we can't use span.set_attribute for complex types.
                        # This isn't great because it has to parse the JSON schema.
                        # Not sure if making get_open_span return a LogfireSpan when record_return is True
                        # would be faster overall or if it would be worth the added complexity.
                        set_user_attributes_on_raw_span(span._span, {'return': result})
                    return result
        else:
            # Same as the above, but without the async/await
            def wrapper(*func_args: P.args, **func_kwargs: P.kwargs) -> R:
                with open_span(*func_args, **func_kwargs) as span:
                    result = func(*func_args, **func_kwargs)
                    if record_return:
                        set_user_attributes_on_raw_span(span._span, {'return': result})
                    return result

        wrapper = functools.wraps(func)(wrapper)  # pyright: ignore[reportUnknownVariableType, reportAssignmentType]
        return wrapper

    return decorator


def get_open_span(
    logfire: Logfire,
    attributes: dict[str, otel_types.AttributeValue],
    span_name: str | None,
    extract_args: bool | Iterable[str],
    func: Callable[P, R],
    new_trace: bool,
    level: LevelName | int | None = None,
) -> Callable[P, AbstractContextManager[Any]]:
    from .main import NoopSpan

    final_span_name: str = span_name or attributes[ATTRIBUTES_MESSAGE_TEMPLATE_KEY]  # pyright: ignore[reportAssignmentType]

    level_num: int | None = None
    if level is not None:
        level_attrs = log_level_attributes(level)
        level_num = int(level_attrs[ATTRIBUTES_LOG_LEVEL_NUM_KEY])
        attributes = {**attributes, **level_attrs}

    def get_logfire():
        # This avoids having a `logfire` closure variable, which would make the instrumented
        # function unpicklable with cloudpickle.
        # This is only possible when using `logfire.instrument` on the global instance, i.e. on the module,
        # but that's the common case.
        from logfire import DEFAULT_LOGFIRE_INSTANCE

        return DEFAULT_LOGFIRE_INSTANCE

    if get_logfire() != logfire:

        def get_logfire():
            return logfire

    if new_trace:

        def extra_span_kwargs() -> dict[str, Any]:
            prev_context = trace.get_current_span().get_span_context()
            if not prev_context.is_valid:
                return {}
            return {
                'links': [trace.Link(prev_context)],
                'context': trace.set_span_in_context(trace.INVALID_SPAN),
            }
    else:

        def extra_span_kwargs() -> dict[str, Any]:
            return {}

    # This is the fast case for when there are no arguments to extract
    def open_span(*_: P.args, **__: P.kwargs):  # pyright: ignore[reportRedeclaration]
        if level_num is not None and level_num < get_logfire().config.min_level:
            return NoopSpan()
        return get_logfire()._fast_span(final_span_name, attributes, **extra_span_kwargs())  # pyright: ignore[reportPrivateUsage]

    if extract_args is True:
        sig = inspect.signature(func)
        if sig.parameters:  # only extract args if there are any

            def open_span(*func_args: P.args, **func_kwargs: P.kwargs):
                if level_num is not None and level_num < get_logfire().config.min_level:
                    return NoopSpan()
                bound = sig.bind(*func_args, **func_kwargs)
                bound.apply_defaults()
                args_dict = bound.arguments
                return get_logfire()._instrument_span_with_args(  # pyright: ignore[reportPrivateUsage]
                    final_span_name, attributes, args_dict, **extra_span_kwargs()
                )

        return open_span

    if extract_args:  # i.e. extract_args should be an iterable of argument names
        sig = inspect.signature(func)

        if isinstance(extract_args, str):
            extract_args = [extract_args]

        extract_args_final = uniquify_sequence(list(extract_args))
        missing = set(extract_args_final) - set(sig.parameters)
        if missing:
            extract_args_final = [arg for arg in extract_args_final if arg not in missing]
            warnings.warn(
                f'Ignoring missing arguments to extract: {", ".join(sorted(missing))}',
                stacklevel=3,
            )

        if extract_args_final:  # check that there are still arguments to extract

            def open_span(*func_args: P.args, **func_kwargs: P.kwargs):
                if level_num is not None and level_num < get_logfire().config.min_level:
                    return NoopSpan()
                bound = sig.bind(*func_args, **func_kwargs)
                bound.apply_defaults()
                args_dict = bound.arguments

                # This line is the only difference from the extract_args=True case
                args_dict = {k: args_dict[k] for k in extract_args_final}

                return get_logfire()._instrument_span_with_args(  # pyright: ignore[reportPrivateUsage]
                    final_span_name, attributes, args_dict, **extra_span_kwargs()
                )

    return open_span


def get_attributes(
    func: Any, msg_template: str | None, tags: Sequence[str] | None
) -> dict[str, otel_types.AttributeValue]:
    func = inspect.unwrap(func)
    if not inspect.isfunction(func) and hasattr(func, '__call__'):
        func = func.__call__
        func = inspect.unwrap(func)
    func_name = getattr(func, '__qualname__', getattr(func, '__name__', safe_repr(func)))
    if not msg_template:
        try:
            msg_template = f'Calling {inspect.getmodule(func).__name__}.{func_name}'  # pyright: ignore[reportOptionalMemberAccess]
        except Exception:  # pragma: no cover
            msg_template = f'Calling {func_name}'
    attributes: dict[str, otel_types.AttributeValue] = {
        'code.function': func_name,
        ATTRIBUTES_MESSAGE_TEMPLATE_KEY: msg_template,
    }
    with contextlib.suppress(Exception):
        attributes['code.lineno'] = func.__code__.co_firstlineno
    with contextlib.suppress(Exception):
        attributes.update(get_filepath_attribute(inspect.getsourcefile(func)))  # pyright: ignore[reportCallIssue, reportArgumentType]

    if tags:
        attributes[ATTRIBUTES_TAGS_KEY] = uniquify_sequence(tags)

    return attributes
