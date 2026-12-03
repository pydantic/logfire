from __future__ import annotations

import copy
import functools
import pickle
from contextlib import ExitStack
from contextvars import ContextVar
from threading import Lock
from typing import TYPE_CHECKING, Any, cast

from opentelemetry.context import Context, attach, detach
from opentelemetry.propagate import extract, inject
from opentelemetry.trace import SpanKind

from ..utils import handle_internal_errors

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
        tracer = logfire_instance.config.get_tracer_provider().get_tracer('logfire.arq')

        if isinstance(obj, ArqRedis):
            serializer = obj.job_serializer or pickle.dumps
            enqueue = obj.enqueue_job

            @functools.wraps(serializer)
            def serialize(data: dict[str, Any]) -> bytes:
                enriched = data
                with handle_internal_errors:
                    carrier: dict[str, str] = {}
                    inject(carrier)
                    if (
                        obj.job_serializer is serialize
                        and serializer is pickle.dumps
                        and carrier
                        and _METADATA not in data
                    ):
                        enriched = {**data, _METADATA: carrier}
                return serializer(enriched)

            @functools.wraps(enqueue)
            async def enqueue_job(*args: Any, **kwargs: Any) -> Any:
                name = kwargs.get('function', args[0] if args else '')
                with tracer.start_as_current_span(
                    'send arq',
                    kind=SpanKind.PRODUCER,
                    attributes={'messaging.system.name': 'arq', 'messaging.operation.type': 'send'},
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
            deserialize = obj.job_deserializer or pickle.loads
            run_job = obj.run_job
            functions = {}
            for name, function in obj.functions.items():
                cloned = copy.copy(function)
                coroutine = function.coroutine

                def wrap(coroutine: Any, name: str) -> Any:
                    @functools.wraps(coroutine)
                    async def run(ctx: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
                        carrier = _job_context.get()
                        with ExitStack() as stack:
                            token = attach(carrier[0] if carrier else Context())
                            stack.callback(detach, token)
                            span = stack.enter_context(
                                tracer.start_as_current_span(
                                    'process arq',
                                    context=carrier[0] if carrier else Context(),
                                    kind=SpanKind.CONSUMER,
                                    record_exception=False,
                                    set_status_on_exception=False,
                                )
                            )
                            with handle_internal_errors:
                                span.set_attribute('messaging.system.name', 'arq')
                                span.set_attribute('messaging.operation.type', 'process')
                                span.set_attribute('arq.job.name', name)
                                span.set_attribute('messaging.message.id', ctx['job_id'])
                            try:
                                return await coroutine(ctx, *args, **kwargs)
                            except Exception as exc:
                                if isinstance(exc, (Retry, RetryJob)) and obj.retry_jobs:
                                    raise
                                with handle_internal_errors:
                                    from opentelemetry.trace import StatusCode

                                    span.record_exception(exc)
                                    span.set_status(StatusCode.ERROR)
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
                        job_context = Context()
                        if isinstance(result, dict):
                            metadata: Any = cast('dict[str, Any]', result).get(_METADATA)
                            if isinstance(metadata, dict) and all(
                                isinstance(k, str) and isinstance(v, str)
                                for k, v in cast('dict[Any, Any]', metadata).items()
                            ):
                                job_context = extract(cast('dict[str, str]', metadata), context=Context())
                        contexts.append(job_context)
                return cast(Any, result)

            @functools.wraps(run_job)
            async def run_job_with_context(*args: Any, **kwargs: Any) -> Any:
                token = _job_context.set([])
                try:
                    return await run_job(*args, **kwargs)
                finally:
                    _job_context.reset(token)

            obj.functions = functions
            obj.job_deserializer = deserialize_job
            obj.run_job = run_job_with_context
        setattr(obj, '_logfire_instrumented', True)
