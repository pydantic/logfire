---
title: "Trace Valkey commands with Logfire"
description: "See which commands your Python Valkey clients ran, how long they took, and which ones failed."
integration: logfire
---
# Valkey

See commands run through the synchronous `valkey.Valkey` and asynchronous `valkey.asyncio.Valkey`
clients as **spans** (units of work with a name, a start, and a duration). Each span records which
command ran, how long it took, and whether it failed. Related spans link into a **trace** (the full
journey of one request, made of nested spans), so a slow lookup shows up right next to the code that
triggered it.

[Valkey](https://valkey.io/) is an open source fork of Redis. Its Python client
([`valkey-py`](https://valkey-py.readthedocs.io/en/stable/)) is API-compatible with `redis-py`,
but the OpenTelemetry Redis instrumentation only patches the `redis` package. Valkey clients need
their own integration.

## What you'll capture

- Each command a synchronous or asynchronous client runs, with its duration
- The exception type, message, and traceback when a command fails
- The server address, plus the port when it isn't the default
- The command name, with arguments replaced by `?`
- Stored function names for `FCALL` and `FCALL_RO`, and script identifiers for `EVALSHA` and `EVALSHA_RO`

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
- **Your write token is set.** In local development, run `uvx logfire-cli auth` and then
  `uvx logfire-cli init` from your application's directory; in production, set the `LOGFIRE_TOKEN`
  environment variable. See [Getting Started](../../index.md).
- **You actually ran a command.** Spans appear only after a command executes.
- **You're using the `valkey` package, not `redis`.** Use `instrument_valkey()` for `valkey-py` and
  [`instrument_redis()`](./redis.md) for `redis-py`.

## Advanced

### Capturing the command

By default, Logfire replaces each argument with `?` in the span message and the `db.query.text`
attribute. To record the full command, including its arguments, in a separate `db.valkey.command`
attribute, pass `capture_statement=True`:

```py skip-run="true" skip-reason="external-connection"
import logfire

logfire.configure()
logfire.instrument_valkey(capture_statement=True)
```

!!! warning "Captured commands are sent to Logfire"
    Captured arguments leave your application. Turn capture on only when your command arguments are
    safe to send. When enabled, Logfire's [scrubbing](../../how-to-guides/scrubbing.md) attempts to
    hide sensitive values in this attribute before sending it, but it may miss them. Commands that
    can carry credentials (`ACL`, `AUTH`, `CONFIG`, `HELLO`, `MIGRATE`, and `SENTINEL`) always have their
    arguments hidden.

The redacted command text and the captured command are limited to 2,048 characters.

### Adding attributes with hooks

Pass `request_hook` to add attributes before a command runs, or `response_hook` to inspect its
successful result. Each hook receives one context object with the current span and Valkey client.
The request context also contains the command's `args` and `kwargs`; the response context contains
the parsed `response`.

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
synchronous and asynchronous clients. If a command fails, Logfire skips the response hook. Logfire
logs exceptions raised by a hook and lets the command continue.

### Supported operations

The integration records commands from `valkey.Valkey` and `valkey.asyncio.Valkey`, including clients
created before you call `instrument_valkey()`. Pipelines, cluster clients, and publish/subscribe
operations are outside its scope. See the [Valkey client documentation](https://valkey-py.readthedocs.io/en/stable/connections.html#valkey.Valkey)
for connection options.

### Configuration

The first `instrument_valkey()` call sets the options for the whole process. Later calls leave those
settings in place. `logfire run` enables the integration with the default options when it finds the
`valkey` package. To set custom options from your application, exclude the integration from
`logfire run` and call `logfire.instrument_valkey()` yourself:

```bash
logfire run --exclude valkey main.py
```

## Reference

Most attribute names follow the
[proposed Valkey semantic conventions](https://github.com/open-telemetry/semantic-conventions/pull/4128),
which are still under review. The `db.namespace` attribute is the client's configured database
index. The Logfire-specific `db.valkey.args_length` attribute counts the command and its arguments,
including words split from a compound command string. Opt-in command capture uses the
Logfire-specific `db.valkey.command` attribute.

Failed commands record the exception class in `error.type`, or the server's
[Valkey error prefix](https://valkey.io/topics/protocol/#simple-errors) when Logfire can identify it.
Identified prefixes are also recorded in `db.response.status_code`. Failed commands record exceptions
normally, including their messages and tracebacks. Valkey error messages can contain command
arguments, even when `capture_statement` is `False`.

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
