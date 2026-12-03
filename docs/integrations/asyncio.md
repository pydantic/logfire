---
title: Find slow asyncio callbacks and measure scheduled work
description: Identify callbacks that block the event loop, measure asyncio operations, and trace selected work.
integration: otel
---
# Asyncio

Find code that keeps the `asyncio` event loop from running other tasks. The event loop is the
scheduler that lets tasks take turns while they wait for things like network responses. You can
also measure how long scheduled operations take and how often they get cancelled.

## What you'll capture

- **Warnings** identify code that keeps other tasks waiting. To get these warnings on their own,
  use [`logfire.log_slow_async_callbacks()`][logfire.Logfire.log_slow_async_callbacks].
- **Metrics** are numbers tracked over time. The integration counts operations and measures their
  durations at supported `asyncio` API calls, including in libraries that use those APIs.
  Metrics are recorded even when span capture is off.
- **Spans** record individual operations with a name, start time, and duration. Enable them for
  selected coroutines, futures, or functions run with `asyncio.to_thread()`.

The [OpenTelemetry Python Contrib asyncio instrumentor][opentelemetry-asyncio] produces these metrics
and spans. It uses OpenTelemetry, the open standard for collecting traces, metrics, and logs.

{{ before_you_start() }}

## Installation

For slow-callback warnings, install Logfire.

{{ install_logfire() }}

For metrics and spans as well, install Logfire with the `asyncio` extra.

{{ install_logfire(extras=['asyncio']) }}

## Usage

### Find what blocks the event loop

A callback is a function the event loop runs when it's ready to do some work. For example, a
function scheduled with `loop.call_soon()` is a callback, and the event loop also uses callbacks
to resume tasks. While a callback is running, other tasks on that loop have to wait.

Logfire times each callback, including the stretch of a task from when it resumes until it yields
or finishes. A slow callback warning can point to synchronous network or file I/O or a long
computation. For example, `time.sleep(0.15)` on the event loop holds it up
for 150 milliseconds. With `await asyncio.sleep(0.15)`, the task pauses and the event loop can
run other work. The time spent waiting contributes to the coroutine duration metric and is
excluded from the slow-callback timer.

[`logfire.instrument_asyncio()`][logfire.Logfire.instrument_asyncio] enables warnings by default
with a threshold of 0.1 seconds. Pass `slow_duration` in seconds to change it. If you only
need these warnings or already install the OpenTelemetry asyncio instrumentor separately, call
[`logfire.log_slow_async_callbacks()`][logfire.Logfire.log_slow_async_callbacks] to enable
the check without the asyncio OpenTelemetry extra. Use one setup call per process to avoid
duplicate warnings.

```py title="slow_callbacks.py" hl_lines="6 7" skip-run="true" skip-reason="external-connection"
import asyncio
import time

import logfire

logfire.configure()
logfire.log_slow_async_callbacks(slow_duration=0.1)


def blocking_callback():
    time.sleep(0.15)


async def main():
    asyncio.get_running_loop().call_soon(blocking_callback)
    await asyncio.sleep(0.15)


asyncio.run(main())
```

In [the Live view](../guides/web-ui/live.md), look for a warning like
`Async callback blocking_callback blocked for 0.150 seconds`.
Open the warning to see its duration and any available source location. For a task, the warning
can include the task name and the chain of coroutines it was awaiting. Use the location to find
the blocking call. If it is synchronous I/O, look for an async API or move the call to a worker
thread with `asyncio.to_thread()`.

### Measure scheduled work

To measure scheduled work, use `logfire.instrument_asyncio()`. In this example,
`create_task()` is the call the instrumentor intercepts.
The task runs the coroutine produced by `do_work()`. A direct `await do_work()` bypasses that
hook and produces no asyncio metric or span of its own.

```py title="main.py" hl_lines="5 6" skip-run="true" skip-reason="external-connection"
import asyncio

import logfire

logfire.configure()
logfire.instrument_asyncio()


async def do_work():
    await asyncio.sleep(0.1)


async def main():
    await asyncio.create_task(do_work())


asyncio.run(main())
```

## Verify

Open [the SQL Workbench](../guides/web-ui/explore.md) in your Logfire project, select a time range
that includes the run, and query the `metrics` table:

```sql
SELECT metric_name, attributes, ROUND(metric_avg(value), 2) AS reading
FROM metrics
WHERE otel_scope_name = 'opentelemetry.instrumentation.asyncio'
ORDER BY recorded_timestamp DESC
LIMIT 10
```

After one run in a fresh project, the result looks like this:

| `metric_name` | `attributes` | `reading` |
| --- | --- | ---: |
| `asyncio.process.duration` | `{"type": "coroutine", "name": "do_work", "state": "finished"}` | 0.1 |

`reading` is the average duration in seconds within that data point, rounded to two decimal places.

## What gets measured

The asyncio instrumentor wraps specific API calls. It measures the coroutine, future, or thread function
passed into the call. When you pass an existing task to `gather()`, its telemetry comes from
the call that created it, if that call was instrumented. A nested direct `await` contributes
to the outer operation's duration.

| Code you call | Work the integration can see |
| --- | --- |
| `asyncio.create_task(coro)`, `group.create_task(coro)` on a `TaskGroup`, or `asyncio.run_coroutine_threadsafe(coro, loop)` | A coroutine scheduled to run as a task |
| `asyncio.gather(coro, ...)`, `asyncio.wait_for(coro, timeout)`, or `asyncio.as_completed([coro, ...])` | Coroutines passed to a helper that waits for asynchronous work |
| `asyncio.ensure_future(future)` or `asyncio.wait([future, ...])` | A future that represents a result that will arrive later |
| `asyncio.to_thread(func)` | A synchronous function run on a worker thread |

Pass the operation as a positional argument as shown. Calls to the event loop's
`loop.create_task()` and `loop.run_in_executor()` directly bypass these hooks.

## Query asyncio metrics

`asyncio.process.duration` is a histogram, or distribution, of elapsed time in seconds.
Coroutine timing starts when the wrapper begins running and includes time spent awaiting.
Future timing runs from when the instrumentor starts observing the future until its completion
callback runs. For `to_thread()`, timing starts when the worker runs the function.

The metric has a `type` (`coroutine`, `future`, or `to_thread`) and a `state` (`finished`,
`cancelled`, `timeout`, or `exception`). A named coroutine or thread function also has a
`name` label. Coroutine names are bare function names, so functions with the same name can
appear in the same group.

### Enable the optional counter

Use `metric_count(value)` to count observations from the duration histogram. If you also need
OpenTelemetry's separate `asyncio.process.created` counter, use the following startup code in
place of the setup in the examples. The view enables the counter and keeps Logfire's other
default metric settings.

```py title="Configure Logfire to export the asyncio counter" hl_lines="9-13" skip-run="true" skip-reason="external-connection"
from opentelemetry.sdk.metrics.view import SumAggregation, View

import logfire

logfire.configure(
    metrics=logfire.MetricsOptions(
        views=[
            *logfire.MetricsOptions.DEFAULT_VIEWS,
            View(
                meter_name='opentelemetry.instrumentation.asyncio',
                instrument_name='asyncio.process.created',
                aggregation=SumAggregation(),
            ),
        ],
    ),
)
logfire.instrument_asyncio()
```

### Generate sample metrics

Run this script in a test project to generate data for the query below. It completes three
quick checks and two cache refreshes, then cancels one more refresh by giving it a shorter
timeout than it needs to finish.

```py title="asyncio_metrics.py" hl_lines="5 6" skip-run="true" skip-reason="external-connection"
import asyncio

import logfire

logfire.configure()
logfire.instrument_asyncio()


async def quick_check():
    await asyncio.sleep(0.01)


async def refresh_cache():
    await asyncio.sleep(0.04)


async def main():
    for _ in range(3):
        await asyncio.create_task(quick_check())
    for _ in range(2):
        await asyncio.create_task(refresh_cache())
    try:
        await asyncio.wait_for(refresh_cache(), timeout=0.01)
    except TimeoutError:
        pass


asyncio.run(main())
```

### Compare coroutine durations and outcomes

Run this query in the SQL Workbench to see how many coroutines finished, were cancelled, or
failed in each five-minute window, and how long they took on average.

```sql
SELECT
    time_bucket('5 minutes', recorded_timestamp) AS bucket,
    attributes->>'name' AS coroutine,
    attributes->>'state' AS state,
    SUM(metric_count(value)) AS observations,
    ROUND(SUM(metric_sum(value)) / NULLIF(SUM(metric_count(value)), 0), 2) AS mean_seconds
FROM metrics
WHERE metric_name = 'asyncio.process.duration'
  AND otel_scope_name = 'opentelemetry.instrumentation.asyncio'
  AND attributes->>'type' = 'coroutine'
GROUP BY bucket, attributes->>'name', attributes->>'state'
ORDER BY bucket, mean_seconds DESC, coroutine, state
```

If the sample falls within one five-minute bucket, expect rows like these. Mean durations
are rounded to two decimal places.

| `bucket` (example) | `coroutine` | `state` | `observations` | `mean_seconds` |
| --- | --- | --- | ---: | ---: |
| 14:00 | `refresh_cache` | `finished` | 2 | 0.04 |
| 14:00 | `quick_check` | `finished` | 3 | 0.01 |
| 14:00 | `refresh_cache` | `cancelled` | 1 | 0.01 |

Here, `wait_for()` raises `TimeoutError` in the caller after cancelling the coroutine, so
the coroutine's metric records `cancelled`.

See [Working with metrics](../how-to-guides/write-dashboard-queries.md#working-with-metrics)
for more ways to aggregate metric data.

## Trace selected operations

Use asyncio spans when you need timing or exception details for work scheduled through a
supported API, especially when you can't edit the function. Use
[`@logfire.instrument`][logfire.Logfire.instrument] to trace a specific function you own,
including when it is directly awaited. The decorator can capture selected arguments and puts
the span in context so spans created inside the function become its children.

The instrumentor's span uses the current span as its parent when one exists, while work inside
the coroutine keeps the original context. Successful spans show the operation name and timing.
Failures can add an exception event.

Set the environment variables before calling [`logfire.instrument_asyncio()`][logfire.Logfire.instrument_asyncio].
The settings control spans. The metrics described above are available with the default settings.

| Environment variable | What it enables |
| --- | --- |
| `OTEL_PYTHON_ASYNCIO_COROUTINE_NAMES_TO_TRACE` | A comma-separated list of bare coroutine function names, such as `do_work,refresh_cache`. A shared name selects every matching coroutine passed through a supported API. |
| `OTEL_PYTHON_ASYNCIO_FUTURE_TRACE_ENABLED` | Set to `true` to trace futures observed by supported calls such as `asyncio.ensure_future(future)`. Spans use the name `asyncio future`. |
| `OTEL_PYTHON_ASYNCIO_TO_THREAD_FUNCTION_NAMES_TO_TRACE` | A comma-separated list of bare function names to trace when passed to `asyncio.to_thread()`, such as `blocking_work`. |

This example uses all three settings. It passes a coroutine to `wait_for()`, makes a future
that completes on the event loop, and runs a synchronous function in a worker thread.

```py title="trace_asyncio.py" hl_lines="7-11" skip-run="true" skip-reason="external-connection"
import asyncio
import os
import time

import logfire

logfire.configure()
os.environ['OTEL_PYTHON_ASYNCIO_COROUTINE_NAMES_TO_TRACE'] = 'do_work'
os.environ['OTEL_PYTHON_ASYNCIO_FUTURE_TRACE_ENABLED'] = 'true'
os.environ['OTEL_PYTHON_ASYNCIO_TO_THREAD_FUNCTION_NAMES_TO_TRACE'] = 'blocking_work'
logfire.instrument_asyncio()


async def do_work():
    await asyncio.sleep(0.01)


async def call_future():
    loop = asyncio.get_running_loop()
    future = loop.create_future()
    loop.call_later(0.02, future.set_result, 'ready')
    assert await asyncio.ensure_future(future) == 'ready'


def blocking_work():
    time.sleep(0.03)


async def main():
    # This is traced by OTEL_PYTHON_ASYNCIO_COROUTINE_NAMES_TO_TRACE=do_work
    await asyncio.wait_for(do_work(), timeout=1)

    # This is traced by OTEL_PYTHON_ASYNCIO_FUTURE_TRACE_ENABLED=true
    await call_future()

    # This is traced by OTEL_PYTHON_ASYNCIO_TO_THREAD_FUNCTION_NAMES_TO_TRACE=blocking_work
    await asyncio.to_thread(blocking_work)


asyncio.run(main())
```

In [the Live view](../guides/web-ui/live.md), look for `asyncio coro-do_work`, `asyncio future`, and
`asyncio to_thread-blocking_work` in that order.

## Troubleshooting

- **The metrics query is empty.** Check the project and time range in the SQL Workbench. If you
  adapted the example, check that your coroutine goes through `asyncio.create_task()` or another
  supported call. Metrics can arrive separately from spans and warnings.
- **There are metrics but the expected span is missing.** Check the environment variable and
  the exact bare function name. Pass the coroutine through a supported API such as
  `asyncio.create_task()`. For a directly awaited function you control, use
  [`@logfire.instrument`][logfire.Logfire.instrument].
- **Changes to trace settings have no effect.** The environment is read at installation. An
  existing OpenTelemetry asyncio installation takes precedence, so restart with the desired
  settings and a single installer.

[opentelemetry-asyncio]: https://opentelemetry-python-contrib.readthedocs.io/en/latest/instrumentation/asyncio/asyncio.html
