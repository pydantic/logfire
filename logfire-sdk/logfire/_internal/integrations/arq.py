from __future__ import annotations

import asyncio
import copy
import functools
import pickle
from contextlib import ExitStack
from contextvars import ContextVar
from threading import Lock
from types import CodeType
from typing import TYPE_CHECKING, Any, cast

from opentelemetry.context import Context, attach, detach
from opentelemetry.propagate import extract, inject
from opentelemetry.trace import SpanKind

from ..stack_info import get_code_object_info
from ..utils import handle_internal_errors, is_instrumentation_suppressed

if TYPE_CHECKING:
    from ..main import Logfire

_METADATA = '__logfire_trace_context__'
_install_lock = Lock()
_job_context: ContextVar[list[Context] | None] = ContextVar('logfire_arq_job_context', default=None)


def instrument_arq(logfire_instance: Logfire, obj: Any) -> None:
    from arq import ArqRedis, Retry, Worker
    from arq.worker import RetryJob

    if not isinstance(obj, (ArqRedis, Worker)):
        raise TypeError('Expected an arq.ArqRedis pool or arq.Worker')
    with _install_lock:
        if getattr(obj, '_logfire_instrumented', False):
            return
        logfire_instance = logfire_instance.with_settings(custom_scope_suffix='arq')

        if isinstance(obj, ArqRedis):
            serializer = pickle.dumps if obj.job_serializer is None else obj.job_serializer
            enqueue = obj.enqueue_job

            @functools.wraps(serializer)
            def serialize(data: dict[str, Any]) -> bytes:
                enriched = data
                with handle_internal_errors:
                    if serializer is pickle.dumps and not is_instrumentation_suppressed() and _METADATA not in data:
                        carrier: dict[str, str] = {}
                        inject(carrier)
                        if carrier:
                            enriched = {**data, _METADATA: carrier}
                return serializer(enriched)

            @functools.wraps(enqueue)
            async def enqueue_job(*args: Any, **kwargs: Any) -> Any:
                if is_instrumentation_suppressed():
                    return await enqueue(*args, **kwargs)
                name = kwargs.get('function', args[0] if args else '')
                attributes: dict[str, Any] = {'messaging.system.name': 'arq', 'messaging.operation.type': 'send'}
                with logfire_instance.span(
                    'send arq',
                    _span_kind=SpanKind.PRODUCER,
                    **attributes,
                ) as span:
                    with handle_internal_errors:
                        span.set_attribute('arq.job.name', name)
                    result = await enqueue(*args, **kwargs)
                    if result is not None:
                        with handle_internal_errors:
                            span.set_attribute('messaging.message.id', result.job_id)
                    return result

            obj.job_serializer = serialize
            obj.enqueue_job = enqueue_job
        else:
            deserialize = pickle.loads if obj.job_deserializer is None else obj.job_deserializer
            run_job = obj.run_job
            functions = {}
            for name, function in obj.functions.items():
                cloned = copy.copy(function)
                coroutine = function.coroutine

                def wrap(coroutine: Any, name: str) -> Any:
                    code = getattr(coroutine, '__code__', None)
                    code_attributes: dict[str, Any] = (
                        dict(get_code_object_info(code)) if isinstance(code, CodeType) else {}
                    )

                    @functools.wraps(coroutine)
                    async def run(ctx: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
                        if is_instrumentation_suppressed():
                            return await coroutine(ctx, *args, **kwargs)
                        carrier = _job_context.get()
                        with ExitStack() as stack:
                            with handle_internal_errors:
                                token = attach(carrier[0] if carrier else Context())
                                stack.callback(detach, token)
                            span = stack.enter_context(
                                logfire_instance.span(
                                    'process arq',
                                    _span_kind=SpanKind.CONSUMER,
                                    **code_attributes,
                                )
                            )
                            with handle_internal_errors:
                                span.set_attribute('messaging.system.name', 'arq')
                                span.set_attribute('messaging.operation.type', 'process')
                                span.set_attribute('arq.job.name', name)
                                span.set_attribute('messaging.message.id', ctx['job_id'])
                            try:
                                return await coroutine(ctx, *args, **kwargs)
                            except (Retry, RetryJob):
                                if obj.retry_jobs:
                                    stack.close()
                                raise
                            except asyncio.CancelledError:
                                stack.close()
                                raise

                    return run

                cloned.coroutine = wrap(coroutine, name)
                functions[name] = cloned

            @functools.wraps(deserialize)
            def deserialize_job(data: bytes) -> Any:
                result = deserialize(data)
                with handle_internal_errors:
                    contexts = _job_context.get()
                    if contexts is not None and not contexts:
                        # Freeze the first payload even if extracting its context fails.
                        contexts.append(Context())
                        if isinstance(result, dict):
                            metadata: Any = cast('dict[str, Any]', result).get(_METADATA)
                            if isinstance(metadata, dict) and all(
                                isinstance(k, str) and isinstance(v, str)
                                for k, v in cast('dict[Any, Any]', metadata).items()
                            ):
                                contexts[0] = extract(cast('dict[str, str]', metadata), context=Context())
                return cast(Any, result)

            @functools.wraps(run_job)
            async def run_job_with_context(*args: Any, **kwargs: Any) -> Any:
                if is_instrumentation_suppressed():
                    return await run_job(*args, **kwargs)
                token = _job_context.set([])
                try:
                    return await run_job(*args, **kwargs)
                finally:
                    _job_context.reset(token)

            obj.functions = functions
            obj.job_deserializer = deserialize_job
            obj.run_job = run_job_with_context
        setattr(obj, '_logfire_instrumented', True)
