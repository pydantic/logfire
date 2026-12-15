---
title: "Instrument HTTPX: see every outgoing request your app makes"
description: "Add a few lines to your HTTPX code and see every outgoing HTTP request in Logfire: the URL, status, how long it took, and any errors."
integration: otel
---
# HTTPX

See every HTTP request your app makes with [HTTPX][httpx]: the URL, the response status, how long it
took, and any errors, as a **span** (one unit of work with a name, a start, and a duration) in
Logfire. Related spans link together into a **trace** (the full journey of one request), so a slow
outgoing call shows up right next to the code that triggered it.

This works with both the synchronous `Client` and the asynchronous `AsyncClient`. If you use
[HTTPX2](httpx2.md) instead, or alongside HTTPX, the same `logfire.instrument_httpx()` call covers
both when `opentelemetry-instrumentation-httpx` is version 0.65b0 or newer. With an earlier version,
Logfire instruments HTTPX and warns that it skipped HTTPX2.

## What you'll capture

- Each request as a span, with its URL, method, response status, and duration
- Any errors that occurred during the request
- Optionally, request and response headers and bodies (off by default: see below)

{{ before_you_start() }}

## Installation

Install `logfire` with the `httpx` extra:

{{ install_logfire(extras=['httpx']) }}

The extra installs the OpenTelemetry integration that collects request data. It does not install
`httpx`; keep the client library you use as an application dependency.

## Usage

Add two lines to your app: `logfire.configure()` to connect to your project, and
[`logfire.instrument_httpx()`][logfire.Logfire.instrument_httpx] to record every request. With no
client argument, Logfire instruments every installed client library. Pass a client instance to
instrument only that client.

=== "Instrument all clients"

    ```py title="main.py" hl_lines="8" skip-run="true" skip-reason="external-connection"
    import asyncio

    import httpx

    import logfire

    logfire.configure()
    logfire.instrument_httpx()

    url = 'https://httpbin.org/get'

    with httpx.Client() as client:
        client.get(url)


    async def main():
        async with httpx.AsyncClient() as client:
            await client.get(url)


    asyncio.run(main())
    ```

=== "Instrument one client"

    ```py title="main.py" hl_lines="12 18" skip-run="true" skip-reason="external-connection"
    import asyncio

    import httpx

    import logfire

    logfire.configure()

    url = 'https://httpbin.org/get'

    with httpx.Client() as client:
        logfire.instrument_httpx(client)
        client.get(url)


    async def main():
        async with httpx.AsyncClient() as client:
            logfire.instrument_httpx(client)
            await client.get(url)


    asyncio.run(main())
    ```

Run it with `python main.py`.

## Verify it worked

Run your program, then open your project in the
[Logfire web app](https://logfire.pydantic.dev/) and go to the **Live** view. Within a few seconds you
should see a span for the `GET` request. Click it to see the URL, response status, and how long it
took.

## Troubleshooting

Not seeing your requests in Logfire? Check these first:

- **`logfire.configure()` runs before `logfire.instrument_httpx()`.** Configure the connection first,
  then instrument.
- **You instrument the client you actually call.** `instrument_httpx()` with no argument covers every
  installed client library; if you pass a specific client, make sure it's the one making the request.
- **Your write token is set.** In local development, install [uv](https://docs.astral.sh/uv/getting-started/installation/)
  if needed, then run `uvx logfire-cli auth` if needed, then
  `uvx logfire-cli init use` from your application's directory; in
  production, set the `LOGFIRE_TOKEN` environment variable. See [Getting Started](../../index.md).
- **You actually made a request.** Spans appear only after a request completes.

## Advanced

The [`logfire.instrument_httpx()`][logfire.Logfire.instrument_httpx] method accepts several parameters
to control what's captured. The same capture settings and hooks apply to HTTPX and HTTPX2.

### Capture everything

Capture all request and response headers and bodies by setting `capture_all=True`. This sends that
data to Logfire, so avoid it if your requests carry secrets or personally identifiable information
(PII).

```py skip-run="true" skip-reason="external-connection"
import httpx

import logfire

logfire.configure()
logfire.instrument_httpx(capture_all=True)

client = httpx.Client()
client.post('https://httpbin.org/post', json={'key': 'value'})
```

### Capture HTTP headers

By default, Logfire doesn't record HTTP headers. Turn them on with `capture_headers=True`:

```py skip-run="true" skip-reason="external-connection"
import httpx

import logfire

logfire.configure()
logfire.instrument_httpx(capture_headers=True)

client = httpx.Client()
client.get('https://httpbin.org/get')
```

#### Capture only request headers

Instead of capturing both request and response headers, you can use a request hook to capture only the
request headers:

```py skip-run="true" skip-reason="external-connection"
import httpx
from opentelemetry.trace import Span

import logfire
from logfire.integrations.httpx import RequestInfo


def capture_request_headers(span: Span, request: RequestInfo):
    headers = request.headers
    span.set_attributes(
        {f'http.request.header.{header_name}': headers.get_list(header_name) for header_name in headers.keys()}
    )


logfire.configure()
logfire.instrument_httpx(request_hook=capture_request_headers)

client = httpx.Client()
client.get('https://httpbin.org/get')
```

#### Capture only response headers

Similarly, use a response hook to capture only the response headers:

```py skip-run="true" skip-reason="external-connection"
import httpx
from opentelemetry.trace import Span

import logfire
from logfire.integrations.httpx import RequestInfo, ResponseInfo


def capture_response_headers(span: Span, request: RequestInfo, response: ResponseInfo):
    headers = response.headers
    span.set_attributes(
        {f'http.response.header.{header_name}': headers.get_list(header_name) for header_name in headers.keys()}
    )


logfire.configure()
logfire.instrument_httpx(response_hook=capture_response_headers)

client = httpx.Client()
client.get('https://httpbin.org/get')
```

Inside a hook you choose which headers to record on the span. If you also set `capture_headers=True`, though, Logfire records the headers before your hook runs, so a hook can't redact those after the fact; use [scrubbing](../../how-to-guides/scrubbing.md) for that.

### Capture HTTP bodies

By default, Logfire doesn't record HTTP bodies. Turn them on with `capture_request_body` and
`capture_response_body`. As with headers, this sends the body data to Logfire, so avoid it for
requests that carry sensitive data.

```py skip-run="true" skip-reason="external-connection"
import httpx

import logfire

logfire.configure()
logfire.instrument_httpx(
    capture_request_body=True,
    capture_response_body=True,
)

client = httpx.Client()
client.post('https://httpbin.org/post', data='Hello, World!')
```

### Pass trace context without an HTTPX span

If you already have a span for an operation like placing an order, you may want the receiving
service's span to appear directly under it. Pass OpenTelemetry's `NoOpTracerProvider` to
`instrument_httpx` for that client. HTTPX still sends the current span's trace ID and span ID
in the `traceparent` header and continues to record request duration metrics.

This example uses `MockTransport` to simulate an inventory service that reads the incoming
[trace context](../../how-to-guides/distributed-tracing.md).

```py hl_lines="15"
import httpx
from opentelemetry.trace import NoOpTracerProvider

import logfire

logfire.configure()


def inventory(request):
    with logfire.attach_context(request.headers), logfire.span('Check stock'):
        return httpx.Response(200)


with httpx.Client(transport=httpx.MockTransport(inventory)) as client:
    logfire.instrument_httpx(client, tracer_provider=NoOpTracerProvider())
    with logfire.span('Place order'):
        response = client.get('https://inventory.example/stock')
        assert response.request.headers['traceparent'] == logfire.get_context()['traceparent']
```

In the **Live** view, you'll see `Check stock` directly under `Place order`, with no `GET` span
in between. Avoid wrapping the request in `logfire.suppress_instrumentation()` because that also
stops HTTPX from adding the header.

## Reference

- API reference: [`logfire.instrument_httpx()`][logfire.Logfire.instrument_httpx]
- Underlying OpenTelemetry package: [HTTPX instrumentation][opentelemetry-httpx]
- The same call for the successor library: [HTTPX2](httpx2.md)

[httpx]: https://www.python-httpx.org/
[opentelemetry-httpx]: https://opentelemetry-python-contrib.readthedocs.io/en/latest/instrumentation/httpx/httpx.html
