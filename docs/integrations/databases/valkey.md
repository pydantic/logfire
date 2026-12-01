---
title: "Trace Valkey commands with Logfire"
description: "See which commands your Python Valkey clients ran, how long they took, and which ones failed."
integration: otel
---
# Valkey

See commands your Python clients send to [Valkey][valkey] (which command ran, how long it took, and which
ones failed) as a **span** (one unit of work with a name, a start, and a duration) in Logfire.
Related spans link together into a **trace** (the full journey of one request), so a slow lookup shows
up right next to the code that triggered it.

[Valkey](https://valkey.io/) is an open source fork of Redis. Its Python client
([`valkey-py`](https://valkey-py.readthedocs.io/en/stable/)) is API-compatible with `redis-py`,
but the OpenTelemetry Redis instrumentation only patches the `redis` package, so Valkey commands
need their own instrumentation.

## What you'll capture

- Each command executed by a synchronous or asynchronous Valkey client, with its duration
- Error types and available server error codes. Server error messages are omitted because they can contain command arguments
- The server address and port when the client provides them
- Command names and redacted query text
- Stored function names and script identifiers. Script bodies require command capture.

{{ before_you_start() }}

## Installation

Install Logfire with the `valkey` extra.

{{ install_logfire(extras=['valkey']) }}

## Usage

Add `logfire.configure()` to connect to your project and
[`logfire.instrument_valkey()`][logfire.Logfire.instrument_valkey] to record commands.

The example below connects to a local Valkey server. If you don't have one running, you can start one
with Docker:

```bash
docker run --name valkey -p 127.0.0.1:6379:6379 -d valkey/valkey:latest
```

```py title="main.py" hl_lines="5 6" skip-run="true" skip-reason="external-connection"
import valkey

import logfire

logfire.configure()
logfire.instrument_valkey()

with valkey.Valkey(host='localhost', port=6379) as client:
    client.set('my-key', 'my-value')
    client.get('my-key')
```

Run it with `python main.py`.

## Verify it worked

Run your program, then open your project in the
[Logfire web app](https://logfire.pydantic.dev/) and go to the **Live** view. Within a few seconds you
should see a `SET` span and a `GET` span. The `SET` span displays `SET ? ?`. Click it to see
how long the command took.

## Troubleshooting

Not seeing your commands in Logfire? Check these first:

- **`logfire.configure()` runs before `logfire.instrument_valkey()`.** Configure the connection first,
  then instrument.
- **Your write token is set.** In local development, run `logfire projects use <your-project>`; in
  production, set the `LOGFIRE_TOKEN` environment variable. See [Getting Started](../../index.md).
- **You actually ran a command.** Spans appear only after a command executes.
- **You're using the `valkey` package, not `redis`.** Use `instrument_valkey()` for `valkey-py` and
  [`instrument_redis()`](./redis.md) for `redis-py`.

## Advanced

### Capturing the command

Logfire replaces each argument with `?` in the span message and `db.query.text` attribute. To
include arguments in a separate `db.valkey.command` attribute, pass `capture_statement=True`.
Query text and captured commands are limited to 2,048 characters.

```py skip-run="true" skip-reason="external-connection"
import logfire

logfire.configure()
logfire.instrument_valkey(capture_statement=True)
```

Logfire applies [scrubbing](../../how-to-guides/scrubbing.md), which finds and hides sensitive values
before sending data, to this attribute. Configure scrubbing there to add rules for your application.
Enable capture only when your command arguments are suitable to send to Logfire. Commands that can
carry credentials (`ACL`, `AUTH`, `CONFIG`, `HELLO`, and `MIGRATE`) always have their arguments hidden.

### Adding attributes with hooks

Pass `request_hook` to add attributes before a command runs, or `response_hook` to inspect its
successful result. Both default to `None`, which disables the hook. Each hook receives one context
object with the current span and Valkey client. The request context also contains the command's
`args` and `kwargs`. The response context contains the parsed `response`.

```py title="hooks.py" hl_lines="15 16-19" skip-run="true" skip-reason="external-connection"
import valkey

import logfire
from logfire.integrations.valkey import RequestHookContext, ResponseHookContext


def request_hook(context: RequestHookContext) -> None:
    context.span.set_attribute('cache.name', 'profiles')


def response_hook(context: ResponseHookContext) -> None:
    context.span.set_attribute('cache.hit', context.response is not None)


logfire.configure()
logfire.instrument_valkey(
    request_hook=request_hook,
    response_hook=response_hook,
)

with valkey.Valkey(host='localhost', port=6379) as client:
    client.get('profile:42')
```

The `GET` span now includes `cache.name` and `cache.hit` attributes. Hooks run synchronously for both
synchronous and asynchronous clients. If a command fails, Logfire skips the response hook. It logs
hook exceptions and lets the command continue.

### Supported operations and configuration

The integration records commands from `valkey.Valkey` and `valkey.asyncio.Valkey`, including clients
created before instrumentation. Pipelines, cluster clients, and publish/subscribe operations are
outside its scope. See the [Valkey client documentation](https://valkey-py.readthedocs.io/en/stable/connections.html#valkey.Valkey)
for connection options.

The first `instrument_valkey()` call sets the configuration for the whole process. Later calls
leave those settings in place. `logfire run` enables this integration with the default settings when
it finds the `valkey` package. To set custom options in your application, use
`logfire run --exclude valkey` and call `logfire.instrument_valkey()` in the application.

## Reference

Attribute names follow the [proposed Valkey semantic conventions](https://github.com/open-telemetry/semantic-conventions/pull/4128),
which are still under review. The `db.namespace` attribute uses the client's configured database number.
When a server error code can be recovered, Logfire records it in `db.response.status_code` and
`error.type`. Otherwise, `error.type` contains the exception class name.


::: logfire.Logfire.instrument_valkey
    options:
        heading_level: 4
        show_source: false
        show_root_doc_entry: true
        show_root_heading: true
        show_root_full_path: false

::: logfire.integrations.valkey.RequestHookContext
    options:
        heading_level: 4
        show_root_heading: true
        show_root_full_path: false
        show_source: false
        filters: []

::: logfire.integrations.valkey.ResponseHookContext
    options:
        heading_level: 4
        show_root_heading: true
        show_root_full_path: false
        show_source: false
        filters: []

[valkey]: https://valkey.io/
