---
title: Trace asyncio tasks and find slow callbacks
description: Measure asyncio operations and identify callbacks that block the event loop.
integration: otel
---
# Asyncio

See which `asyncio` operations take time and which callbacks hold up the event loop, the
scheduler that runs your asynchronous code. Logfire uses [OpenTelemetry][opentelemetry-asyncio],
the open industry standard for collecting traces, metrics, and logs, to measure selected
`asyncio` APIs.

## What you'll capture

- **Metrics** count supported asyncio operations and measure their duration in seconds. Recordings can include
  the operation name and outcome.
- **Warnings** identify callbacks that hold up the event loop. A warning can include the task or
  callback name and source location.
- **Spans**, records of individual operations with a name, start, and duration, are opt-in. Choose
  which coroutines, futures, or functions passed to `asyncio.to_thread()` to trace.
  Error spans can include exception details.

{{ before_you_start() }}

## Installation

{{ install_logfire(extras=['asyncio']) }}

## Usage

This example selects one coroutine by name to record a span for it.

```py title="main.py" hl_lines="6 7 8" skip-run="true" skip-reason="external-connection"
import asyncio
import os

import logfire

logfire.configure()
os.environ['OTEL_PYTHON_ASYNCIO_COROUTINE_NAMES_TO_TRACE'] = 'do_work'
logfire.instrument_asyncio()


async def do_work():
    await asyncio.sleep(0.1)


async def main():
    await asyncio.create_task(do_work())


asyncio.run(main())
```

## Verify

In your project's **Live** view, look for `asyncio coro-do_work`. The span should last about
0.1 seconds. The integration also records `asyncio.process.duration` in seconds and
`asyncio.process.created` as an operation count. OpenTelemetry collects these metrics
for supported operations even when span capture is off.

## Choose what to trace

Set these environment variables before calling
[`logfire.instrument_asyncio()`][logfire.Logfire.instrument_asyncio]:

| Environment variable | Value |
| --- | --- |
| `OTEL_PYTHON_ASYNCIO_COROUTINE_NAMES_TO_TRACE` | Comma-separated coroutine function names. |
| `OTEL_PYTHON_ASYNCIO_FUTURE_TRACE_ENABLED` | `true` to trace futures, which represent results that may arrive later. |
| `OTEL_PYTHON_ASYNCIO_TO_THREAD_FUNCTION_NAMES_TO_TRACE` | Comma-separated names of functions passed to `asyncio.to_thread()`. |

See the [OpenTelemetry asyncio documentation][opentelemetry-asyncio] for the supported APIs.

## Slow callbacks

The `slow_duration` argument sets the warning threshold in seconds and defaults to `0.1`.
For example, `logfire.instrument_asyncio(slow_duration=0.5)` logs callbacks that occupy
the event loop for at least half a second. Waiting in `await asyncio.sleep(...)` yields
control to the event loop.

Install at application startup. The integration takes effect immediately across the process.
If you use the return value as a context manager, exiting removes the patches installed by that call.
Use this form when you control the process-wide lifetime, such as in a test.

## Troubleshooting

- **Metrics appear without a span.** Check that the environment variable was set before installation
  and that the listed name matches the function passed to a supported `asyncio` API.
- **Changes to the threshold or trace options have no effect.** An active OpenTelemetry asyncio
  installation takes precedence. Restart with the desired settings and a single installer. If you
  manage OpenTelemetry's asyncio instrumentation separately, use
  [`logfire.log_slow_async_callbacks()`][logfire.Logfire.log_slow_async_callbacks] for the slow-callback warnings.

[opentelemetry-asyncio]: https://opentelemetry-python-contrib.readthedocs.io/en/latest/instrumentation/asyncio/asyncio.html
