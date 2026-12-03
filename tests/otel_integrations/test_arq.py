from __future__ import annotations

import asyncio
import contextvars
import functools
import json
from collections.abc import Iterator
from typing import Any, cast

import pytest
from arq import Retry
from arq.connections import RedisSettings, create_pool
from arq.worker import Worker, func
from inline_snapshot import snapshot
from opentelemetry import baggage, context, trace
from opentelemetry.propagate import get_global_textmap, set_global_textmap
from opentelemetry.propagators.composite import CompositePropagator
from redis.asyncio.connection import ConnectionPool
from testcontainers.redis import RedisContainer

import logfire
from logfire.testing import TestExporter


@pytest.fixture(scope='module')
def redis_settings() -> Iterator[RedisSettings]:
    with RedisContainer('redis:7') as redis:
        yield RedisSettings(host=redis.get_container_host_ip(), port=int(redis.get_exposed_port(6379)))


@pytest.mark.anyio
async def test_arq_snapshot(redis_settings: RedisSettings, exporter: TestExporter) -> None:
    async def hello(ctx: dict[str, Any], *, value: int) -> int:
        return value + 1

    redis = await create_pool(redis_settings)
    worker = Worker([func(hello, name='hello')], redis_pool=redis, burst=True, handle_signals=False)
    logfire.instrument_arq(redis)
    logfire.instrument_arq(worker)
    try:
        job = await redis.enqueue_job(function='hello', value=7, _job_id='snapshot')
        assert job is not None
        await asyncio.create_task(worker.async_run(), context=contextvars.Context())
        assert await job.result(timeout=1) == 8
    finally:
        await cast(ConnectionPool, redis.connection_pool).disconnect()
    assert exporter.exported_spans_as_dict() == snapshot(
        [
            {
                'name': 'send arq',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_arq.py',
                    'code.function': 'test_arq_snapshot',
                    'code.lineno': 123,
                    'messaging.system.name': 'arq',
                    'messaging.operation.type': 'send',
                    'logfire.msg_template': 'send arq',
                    'logfire.span_type': 'span',
                    'logfire.msg': 'send arq',
                    'arq.job.name': 'hello',
                    'messaging.message.id': 'snapshot',
                    'logfire.json_schema': '{"type":"object","properties":{"messaging.system.name":{},"messaging.operation.type":{},"arq.job.name":{},"messaging.message.id":{}}}',
                },
            },
            {
                'name': 'process arq',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': True},
                'start_time': 3000000000,
                'end_time': 4000000000,
                'attributes': {
                    'code.filepath': 'test_arq.py',
                    'code.lineno': 123,
                    'code.function': 'hello',
                    'logfire.msg_template': 'process arq',
                    'logfire.span_type': 'span',
                    'logfire.msg': 'process arq',
                    'messaging.system.name': 'arq',
                    'messaging.operation.type': 'process',
                    'arq.job.name': 'hello',
                    'messaging.message.id': 'snapshot',
                    'logfire.json_schema': '{"type":"object","properties":{"messaging.system.name":{},"messaging.operation.type":{},"arq.job.name":{},"messaging.message.id":{}}}',
                },
            },
        ]
    )


@pytest.mark.anyio
@pytest.mark.parametrize('producer,consumer', [(True, True), (True, False), (False, True)])
async def test_arq_json_and_mixed_workers(
    redis_settings: RedisSettings, exporter: TestExporter, producer: bool, consumer: bool
) -> None:
    received: list[tuple[int, str]] = []
    serialized: list[dict[str, Any]] = []

    def serialize(data: dict[str, Any]) -> bytes:
        assert set(data) <= {'f', 'a', 'k', 't', 'et', 's', 'r', 'st', 'ft', 'q', 'id'}
        serialized.append(data)
        return json.dumps(data).encode()

    def deserialize(data: bytes) -> dict[str, Any]:
        return json.loads(data)

    async def hello(ctx: dict[str, Any], value: int, **kwargs: Any) -> None:
        assert kwargs == {'_carrier': 'application-owned'}
        received.append((value, str(baggage.get_baggage('example'))))

    redis = await create_pool(redis_settings, job_serializer=serialize, job_deserializer=deserialize)
    worker = Worker(
        [func(hello, name='hello')],
        redis_pool=redis,
        burst=True,
        handle_signals=False,
        keep_result=0,
        job_serializer=serialize,
        job_deserializer=deserialize,
    )
    original = worker.functions['hello']
    if producer:
        logfire.instrument_arq(redis)
        logfire.instrument_arq(redis)
    if consumer:
        logfire.instrument_arq(worker)
        logfire.instrument_arq(worker)
        assert worker.functions['hello'] is not original
        assert original.coroutine is hello
    token = context.attach(baggage.set_baggage('example', 'propagated'))
    try:
        job = await redis.enqueue_job('hello', 3, _carrier='application-owned', _job_id='mixed')
        assert job is not None
        assert await redis.enqueue_job('hello', 4, _job_id='mixed') is None
    finally:
        context.detach(token)
    try:
        await asyncio.create_task(worker.async_run(), context=contextvars.Context())
        assert worker.jobs_complete == 1
        assert received == [(3, 'None')]
        assert serialized[0]['k'] == {'_carrier': 'application-owned'}
        assert len(
            [
                s
                for s in exporter.exported_spans
                if s.kind == trace.SpanKind.PRODUCER and (s.attributes or {}).get('logfire.span_type') != 'pending_span'
            ]
        ) == (2 if producer else 0)
        assert len(
            [
                s
                for s in exporter.exported_spans
                if s.kind == trace.SpanKind.CONSUMER and (s.attributes or {}).get('logfire.span_type') != 'pending_span'
            ]
        ) == (1 if consumer else 0)
        assert all(s.status.status_code != trace.StatusCode.ERROR for s in exporter.exported_spans)
    finally:
        await cast(ConnectionPool, redis.connection_pool).disconnect()


@pytest.mark.anyio
@pytest.mark.parametrize('retry,retry_jobs', [(False, True), (True, True), (True, False)])
async def test_arq_exceptions(
    redis_settings: RedisSettings, exporter: TestExporter, retry: bool, retry_jobs: bool
) -> None:
    async def fails(ctx: dict[str, Any]) -> None:
        if retry:
            raise Retry(defer=0)
        raise ValueError('application failure')

    redis = await create_pool(redis_settings)
    worker = Worker(
        [func(fails, name='fails')],
        redis_pool=redis,
        burst=True,
        max_tries=1,
        handle_signals=False,
        retry_jobs=retry_jobs,
    )
    logfire.instrument_arq(worker)
    try:
        await redis.enqueue_job('fails')
        await worker.async_run()
        spans = [
            s
            for s in exporter.exported_spans
            if s.kind == trace.SpanKind.CONSUMER and (s.attributes or {}).get('logfire.span_type') != 'pending_span'
        ]
        assert len(spans) == 1
        assert (spans[0].status.status_code == trace.StatusCode.ERROR) is not (retry and retry_jobs)
        assert bool(spans[0].events) is not (retry and retry_jobs)
        assert worker.jobs_failed == 1
    finally:
        await cast(ConnectionPool, redis.connection_pool).disconnect()


def test_arq_invalid_object() -> None:
    with pytest.raises(TypeError, match='ArqRedis'):
        logfire.instrument_arq(object())  # pyright: ignore[reportArgumentType]


@pytest.mark.anyio
async def test_arq_concurrent_contexts(redis_settings: RedisSettings, exporter: TestExporter) -> None:
    seen: dict[int, Any] = {}
    ready = asyncio.Event()

    async def hello(ctx: dict[str, Any], value: int) -> None:
        seen[value] = baggage.get_baggage('job')
        if len(seen) == 2:
            ready.set()
        await asyncio.wait_for(ready.wait(), 5)
        assert baggage.get_baggage('job') == seen[value]

    async def inspect_queue(ctx: dict[str, Any]) -> None:
        # Queue inspection decodes other jobs using the same instrumented deserializer.
        await ctx['redis'].queued_jobs()

    redis = await create_pool(redis_settings)
    worker = Worker(
        [func(hello, name='hello')],
        redis_settings=redis_settings,
        burst=True,
        handle_signals=False,
        on_job_start=inspect_queue,
    )
    logfire.instrument_arq(redis)
    logfire.instrument_arq(worker)
    try:
        for value in (1, 2):
            token = context.attach(baggage.set_baggage('job', str(value)))
            try:
                await redis.enqueue_job('hello', value)
            finally:
                context.detach(token)
        await asyncio.create_task(worker.async_run(), context=contextvars.Context())
        assert seen == {1: '1', 2: '2'}
        assert worker.jobs_complete == 2
        assert baggage.get_baggage('job') is None
    finally:
        await cast(ConnectionPool, redis.connection_pool).disconnect()
        await cast(ConnectionPool, worker.pool.connection_pool).disconnect()


@pytest.mark.anyio
async def test_arq_deserializer_outside_job() -> None:
    import pickle

    async def hello(ctx: dict[str, Any]) -> None:
        pass

    worker = Worker([hello], handle_signals=False)
    logfire.instrument_arq(worker)
    assert worker.job_deserializer is not None
    assert worker.job_deserializer(pickle.dumps({'application': 'data'})) == {'application': 'data'}


@pytest.mark.anyio
@pytest.mark.parametrize('metadata', [None, 'invalid', {'traceparent': 3}, {3: 'invalid'}, {}])
async def test_arq_malformed_metadata(redis_settings: RedisSettings, exporter: TestExporter, metadata: Any) -> None:
    import pickle

    async def hello(ctx: dict[str, Any]) -> int:
        return 42

    redis = await create_pool(redis_settings)
    worker = Worker([func(hello, name='hello')], redis_pool=redis, burst=True, handle_signals=False)
    logfire.instrument_arq(worker)
    try:
        job = await redis.enqueue_job('hello')
        assert job is not None
        raw = await redis.get(f'arq:job:{job.job_id}')
        assert raw is not None
        data = pickle.loads(raw)
        data['__logfire_trace_context__'] = metadata
        await redis.set(f'arq:job:{job.job_id}', pickle.dumps(data))
        await worker.async_run()
        assert await job.result(timeout=1) == 42
        [span] = exporter.exported_spans_as_dict()
        assert span['parent'] is None
    finally:
        await cast(ConnectionPool, redis.connection_pool).disconnect()


@pytest.mark.anyio
async def test_arq_cancelled_attempt(redis_settings: RedisSettings, exporter: TestExporter) -> None:
    async def cancelled(ctx: dict[str, Any]) -> None:
        raise asyncio.CancelledError()

    redis = await create_pool(redis_settings)
    worker = Worker(
        [func(cancelled, name='cancelled')],
        redis_pool=redis,
        burst=True,
        handle_signals=False,
        max_tries=1,
    )
    logfire.instrument_arq(worker)
    try:
        await redis.enqueue_job('cancelled')
        await worker.async_run()
        assert worker.jobs_retried == 1
        assert worker.jobs_failed == 1  # ARQ eventually exhausts the single permitted attempt.
        [span] = exporter.exported_spans_as_dict()
        assert span['name'] == 'process arq'
        assert 'events' not in span
        completed = [
            s for s in exporter.exported_spans if (s.attributes or {}).get('logfire.span_type') != 'pending_span'
        ]
        assert all(s.status.status_code != trace.StatusCode.ERROR for s in completed)
    finally:
        await cast(ConnectionPool, redis.connection_pool).disconnect()


@pytest.mark.anyio
@pytest.mark.parametrize('propagate_context', [True, False])
async def test_arq_default_producer_with_plain_worker(
    redis_settings: RedisSettings, exporter: TestExporter, propagate_context: bool
) -> None:
    import pickle

    async def hello(ctx: dict[str, Any], value: int, **kwargs: Any) -> int:
        assert kwargs == {'_carrier': 'application-owned'}
        return value + 1

    redis = await create_pool(redis_settings)
    logfire.instrument_arq(redis)
    worker = Worker(
        [func(hello, name='hello')],
        redis_settings=redis_settings,
        burst=True,
        handle_signals=False,
    )
    propagator = get_global_textmap()
    try:
        if not propagate_context:
            set_global_textmap(CompositePropagator([]))
        job = await redis.enqueue_job('hello', 7, _carrier='application-owned')
        assert job is not None
        raw = await redis.get(f'arq:job:{job.job_id}')
        assert raw is not None
        envelope = pickle.loads(raw)
        assert ('__logfire_trace_context__' in envelope) is propagate_context
        assert envelope['k'] == {'_carrier': 'application-owned'}
        await asyncio.create_task(worker.async_run(), context=contextvars.Context())
        assert await job.result(timeout=1) == 8
        [span] = exporter.exported_spans_as_dict()
        assert span['name'] == 'send arq'
    finally:
        set_global_textmap(propagator)
        await cast(ConnectionPool, redis.connection_pool).disconnect()
        await cast(ConnectionPool, worker.pool.connection_pool).disconnect()


@pytest.mark.anyio
async def test_arq_invalid_job_envelope(redis_settings: RedisSettings, exporter: TestExporter) -> None:
    import pickle

    from arq.jobs import SerializationError

    async def hello(ctx: dict[str, Any]) -> None:
        pytest.fail('ARQ must reject the invalid envelope before calling the task')

    redis = await create_pool(redis_settings)
    worker = Worker([func(hello, name='hello')], redis_pool=redis, burst=True, handle_signals=False)
    logfire.instrument_arq(worker)
    try:
        job = await redis.enqueue_job('hello')
        assert job is not None
        await redis.set(f'arq:job:{job.job_id}', pickle.dumps(['invalid job']))
        await worker.async_run()
        with pytest.raises(SerializationError):
            await job.result(timeout=1)
        assert worker.jobs_failed == 1
        assert exporter.exported_spans_as_dict() == []
    finally:
        await cast(ConnectionPool, redis.connection_pool).disconnect()


@pytest.mark.anyio
@pytest.mark.parametrize('partial_task', [False, True])
async def test_arq_local_configuration_and_unselected_worker(
    redis_settings: RedisSettings, exporter: TestExporter, config_kwargs: dict[str, Any], partial_task: bool
) -> None:
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor

    local_exporter = TestExporter()
    local_kwargs: dict[str, Any] = {
        **config_kwargs,
        'additional_span_processors': [SimpleSpanProcessor(local_exporter)],
    }
    local = logfire.configure(local=True, **local_kwargs).with_tags('jobs')

    async def hello(ctx: dict[str, Any]) -> int:
        return 42

    registration = func(functools.partial(hello) if partial_task else hello, name='hello')
    redis = await create_pool(redis_settings)
    selected = Worker([registration], redis_pool=redis, burst=True, handle_signals=False)
    unselected = Worker([registration], redis_pool=redis, burst=True, handle_signals=False)
    local.instrument_arq(selected)
    try:
        first = await redis.enqueue_job('hello')
        assert first is not None
        await selected.async_run()
        assert await first.result(timeout=1) == 42
        second = await redis.enqueue_job('hello')
        assert second is not None
        await unselected.async_run()
        assert await second.result(timeout=1) == 42
        [span] = local_exporter.exported_spans_as_dict(include_instrumentation_scope=True)
        assert span['name'] == 'process arq'
        assert span['attributes']['logfire.tags'] == ('jobs',)
        assert span['instrumentation_scope'] == 'logfire.arq'
        sampled_out = Worker([registration], redis_pool=redis, burst=True, handle_signals=False)
        local.with_trace_sample_rate(0).instrument_arq(sampled_out)
        await redis.enqueue_job('hello')
        await sampled_out.async_run()
        assert len(local_exporter.exported_spans_as_dict()) == 1
        assert exporter.exported_spans_as_dict() == []
    finally:
        await cast(ConnectionPool, redis.connection_pool).disconnect()


@pytest.mark.anyio
async def test_arq_falsey_codec(redis_settings: RedisSettings) -> None:
    class Codec:
        def __bool__(self) -> bool:
            return False

        def __call__(self, data: Any) -> Any:
            return json.loads(data) if isinstance(data, bytes) else json.dumps(data).encode()

    codec = Codec()

    async def hello(ctx: dict[str, Any]) -> int:
        return 42

    redis = await create_pool(redis_settings, job_serializer=codec, job_deserializer=codec)
    worker = Worker(
        [func(hello, name='hello')],
        redis_pool=redis,
        burst=True,
        handle_signals=False,
        job_serializer=codec,
        job_deserializer=codec,
    )
    logfire.instrument_arq(redis)
    logfire.instrument_arq(worker)
    try:
        job = await redis.enqueue_job('hello')
        assert job is not None
        raw = await redis.get(f'arq:job:{job.job_id}')
        assert raw is not None
        assert json.loads(raw)['k'] == {}
        await worker.async_run()
        assert await job.result(timeout=1) == 42
    finally:
        await cast(ConnectionPool, redis.connection_pool).disconnect()


@pytest.mark.anyio
@pytest.mark.parametrize('stage', ['inject', 'extract'])
async def test_internal_exception_arq_propagation(
    redis_settings: RedisSettings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, stage: str
) -> None:
    from logfire._internal.integrations import arq as integration

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError('telemetry failure')

    monkeypatch.setattr(integration, stage, broken)

    async def hello(ctx: dict[str, Any]) -> int:
        return 42

    async def inspect_queue(ctx: dict[str, Any]) -> None:
        await ctx['redis'].queued_jobs()

    redis = await create_pool(redis_settings)
    worker = Worker(
        [func(hello, name='hello')],
        redis_settings=redis_settings,
        burst=True,
        handle_signals=False,
        on_job_start=inspect_queue,
    )
    logfire.instrument_arq(redis)
    logfire.instrument_arq(worker)
    try:
        job = await redis.enqueue_job('hello')
        assert job is not None
        await worker.async_run()
        assert await job.result(timeout=1) == 42
        assert worker.jobs_complete == 1
        errors = [
            record for record in caplog.records if record.message.startswith('Caught an internal error in Logfire')
        ]
        assert len(errors) == 1
        assert 'telemetry failure' in caplog.text
    finally:
        await cast(ConnectionPool, redis.connection_pool).disconnect()
        await cast(ConnectionPool, worker.pool.connection_pool).disconnect()


@pytest.mark.anyio
async def test_arq_suppression(redis_settings: RedisSettings, exporter: TestExporter) -> None:
    import pickle

    async def hello(ctx: dict[str, Any]) -> int:
        return 42

    redis = await create_pool(redis_settings)
    worker = Worker([func(hello, name='hello')], redis_pool=redis, burst=True, handle_signals=False)
    logfire.instrument_arq(redis)
    logfire.instrument_arq(worker)
    try:
        with logfire.suppress_instrumentation():
            job = await redis.enqueue_job('hello')
            assert job is not None
            raw = await redis.get(f'arq:job:{job.job_id}')
            assert raw is not None
            assert '__logfire_trace_context__' not in pickle.loads(raw)
            await worker.async_run()
            assert await job.result(timeout=1) == 42
        assert exporter.exported_spans_as_dict() == []
        job = await redis.enqueue_job('hello')
        assert job is not None
        await worker.async_run()
        assert await job.result(timeout=1) == 42
        assert [s['name'] for s in exporter.exported_spans_as_dict()] == ['send arq', 'process arq']
    finally:
        await cast(ConnectionPool, redis.connection_pool).disconnect()
