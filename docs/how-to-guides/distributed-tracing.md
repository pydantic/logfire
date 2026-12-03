---
title: "Logfire Distributed Tracing: Trace Across Services"
description: Master Logfire distributed tracing. Automatically propagate context across services using the traceparent header to connect every related span into one view.
---
**Logfire** builds on OpenTelemetry, which keeps track of *context* to determine the parent trace/span of a new span/log and whether it should be included by sampling. *Context propagation* is when this context is serialized and sent to another process, so that tracing can be distributed across services while allowing the full tree of spans to be cleanly reconstructed and viewed together.

## Manual Context Propagation

**Logfire** provides a thin wrapper around the OpenTelemetry context propagation API to make manual distributed tracing easier. You shouldn't usually need to do this yourself, but it demonstrates the concept nicely. Here's an example:

```python
import logfire

logfire.configure()

with logfire.span('parent'):
    ctx = logfire.get_context()

# Attach the context in another execution environment
with logfire.attach_context(ctx):
    logfire.info('child')  # This log will be a child of the parent span.
```

`ctx` will look something like this:

```python
{'traceparent': '00-d1b9e555b056907ee20b0daebf62282c-7dcd821387246e1c-01'}
```

This contains 4 fields:

- `00` is a version number which you can ignore.
- `d1b9e555b056907ee20b0daebf62282c` is the `trace_id`.
- `7dcd821387246e1c` is the `span_id` of the parent span, i.e. the `parent_span_id` of the child log.
- `01` is the `trace_flags` field and indicates that the trace should be included by sampling.

See the [API reference](../reference/api/propagate.md) for more details about these functions.

## Integrations

OpenTelemetry instrumentation libraries (which **Logfire** uses for its integrations) handle context propagation automatically, even across different programming languages. For example:

- Instrumented HTTP clients such as [`requests`](../integrations/http-clients/requests.md) and [`httpx`](../integrations/http-clients/httpx.md) will automatically set the `traceparent` header when making requests.
- Instrumented web servers such as [`flask`](../integrations/web-frameworks/flask.md) and [`fastapi`](../integrations/web-frameworks/fastapi.md) will automatically extract the `traceparent` header and use it to set the context for server spans.
- The [Boto3 integration](../integrations/boto3.md#trace-context-propagation) sends trace context with AWS requests by default using the `X-Amzn-Trace-Id` header rather than `traceparent`. This lets AWS services connect their work to the caller's trace.
- The [`celery` integration](../integrations/event-streams/celery.md) will automatically propagate the context to child tasks. Note that `logfire.instrument_celery()` must be called in **both** the worker processes and the application that enqueues tasks.

## Thread and Pool executors

**Logfire** automatically patches [`ThreadPoolExecutor`][concurrent.futures.ThreadPoolExecutor] and [`ProcessPoolExecutor`][concurrent.futures.ProcessPoolExecutor] to propagate context to child threads and processes. This means that logs and spans created in child threads and processes will be correctly associated with the parent span. Here's an example to demonstrate:

```python
from concurrent.futures import ThreadPoolExecutor

import logfire

logfire.configure()


@logfire.instrument('Doubling {x}')
def double(x: int):
    return x * 2


with logfire.span('Doubling everything') as span:
    executor = ThreadPoolExecutor()
    results = list(executor.map(double, range(3)))
    span.set_attribute('results', results)
```

!!! note "`ProcessPoolExecutor` and exception_callback"
    When using [`ProcessPoolExecutor`][concurrent.futures.ProcessPoolExecutor], the configuration is serialized and sent to child processes. If this fails because of something unpicklable (e.g. a function defined in another function passed as a callback) then a warning is emitted and no configuration is passed on. If possible, try to define callbacks at the module level. If the configuration still can't be serialized, you will have to call `logfire.configure` at the start of child processes.

## Unintentional Distributed Tracing

Because instrumented web servers automatically extract the `traceparent` header by default, your spans can accidentally pick up the wrong context from an externally instrumented client, or from your cloud provider such as Google Cloud Run. This can lead to:

- Spans missing their parent.
- Spans being mysteriously grouped together.
- Spans missing entirely because the original trace was excluded by sampling.

By default, **Logfire** warns you when incoming context is extracted, e.g. when server instrumentation finds a `traceparent` or `baggage` header. You can deal with this by setting the [`distributed_tracing` argument of `logfire.configure()`][logfire.configure(distributed_tracing)] or by setting the `LOGFIRE_DISTRIBUTED_TRACING` environment variable:

- Setting to `False` will prevent all incoming context from being extracted, including trace context and [baggage](../reference/advanced/baggage.md). This is recommended for web services exposed to the public internet. You can still attach/inject context to propagate to other services and create distributed traces with the web service as the root.
- Setting to `True` implies that the context propagation is intentional and will silence the warning.

This setting controls incoming context only. It does not disable outgoing trace headers, including
`traceparent` from HTTP client integrations and `X-Amzn-Trace-Id` from Botocore. With
`distributed_tracing=False`, your service starts its own trace and can still pass that context to
services it calls.

The `distributed_tracing` configuration (including the warning by default) only applies when the raw OpenTelemetry API is used to extract context, as this is typically done by third-party libraries. By default, [`logfire.attach_context`][logfire.attach_context] assumes that context propagation is intended by the application. If you are writing a library, use `attach_context(context, third_party=True)` to respect the `distributed_tracing` configuration.
