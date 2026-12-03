---
title: Trace ARQ background jobs
description: Follow jobs from enqueueing through execution in an ARQ worker.
integration: logfire
---

# ARQ

See when an [ARQ](https://arq-docs.helpmanual.io/) job is enqueued, how long its task runs, and whether
the task raises an exception. Each operation appears as a span, a timed unit of work.

{{ before_you_start() }}

{{ install_logfire() }}

## Instrument a pool and worker

Pass a Redis pool or worker to [`logfire.instrument_arq()`][logfire.Logfire.instrument_arq].
Instrumentation changes that object in place. Instrument each producer pool and each worker before
using them.

Start Redis for this example with Docker.

```bash
docker run --rm -p 127.0.0.1:6379:6379 redis:7
```

```py hl_lines="8 18-19" skip-run="true" skip-reason="external-connection"
import asyncio

from arq.connections import create_pool
from arq.worker import Worker

import logfire

logfire.configure(distributed_tracing=True)


async def greet(ctx, name):
    return f'Hello, {name}!'


async def main():
    redis = await create_pool()
    worker = Worker([greet], redis_pool=redis, burst=True, handle_signals=False)
    logfire.instrument_arq(redis)
    logfire.instrument_arq(worker)
    job = await redis.enqueue_job('greet', 'World')
    await worker.async_run()
    print(await job.result(timeout=5))


if __name__ == '__main__':
    asyncio.run(main())
```

In separate producer and worker processes, configure Logfire in both processes. The worker accepts
incoming trace context by default with a warning. Set `distributed_tracing=True` to accept it
explicitly without the warning, or `False` to start a new trace.

## What is captured

The integration records enqueue and task execution spans, registered task names, job IDs, and
exception details. Arguments, return values, and metrics are omitted. Retried attempts and
cancellation do not mark task spans as errors. If the worker sets `retry_jobs=False`, a task
that raises `Retry` fails and its span records the error. Failures that happen before ARQ calls the task,
such as an expired job, are outside the task span.

Repeated instrumentation retains the first Logfire configuration. Other pools and workers remain
independent. Instrumenting a worker does not instrument its producer pool automatically. Do not
combine this integration with another ARQ instrumentor.

Trace context travels in an additional field in ARQ's default serialized job envelope. Task
arguments remain unchanged, and standard uninstrumented ARQ workers can read these jobs.
Custom serializers receive their original input unchanged and create spans, but do not inject
cross-process trace context. Custom deserializers must accept the additional envelope field if
they consume jobs from producers using default instrumented serialization.

## Verify

The example prints `Hello, World!`. In the [Live view](../../guides/web-ui/live.md), find
`send arq` and `process arq` in the same trace. Their job IDs match. Task names appear in the
span attributes.

## Troubleshooting

- **No spans.** Configure Logfire before instrumenting and instrument the actual pool and worker
  objects your application uses.
- **Separate traces.** Check that the worker does not set `distributed_tracing=False`. Custom producer serializers
  do not propagate trace context.
- **Redis connection refused.** Check that Redis is running at the address used by your pool.
