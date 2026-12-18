---
title: "Logfire Configuration Guide & Environment Variables"
description: "Overview of configuring Pydantic Logfire: Programmatically, by using environment variables or by using a configuration file."
---
You can use the following ways to configure Logfire:

1. Programmatically via [`logfire.configure()`][logfire.configure]
2. Using [environment variables](#using-environment-variables)
3. Using a [configuration file](#using-a-configuration-file-pyprojecttoml) (`pyproject.toml`)

The order of precedence is as above.

## Programmatically via `configure`

For more details, please refer to our [API documentation][logfire.configure].

!!! note "Set up your project before running your application"

    `logfire.configure()` no longer creates or selects a project interactively.
    Existing project credentials and tokens continue to work. In a fresh checkout
    or credential directory, run `uvx logfire-cli wizard` for guided setup, or run
    `uvx logfire-cli auth` followed by `uvx logfire-cli init` from the project directory.
    Use `init --data-dir` if your application passes a custom `data_dir` to `configure()`.
    For a non-default [region](data-regions.md) or [self-hosted instance](self-hosted/overview.md),
    pass the same `--region` or `--base-url` to both `auth` and `init`.

    CLI sign-in alone does not configure the SDK. The CLI keeps your account login
    in the OS credential store; `init` saves the project's write token locally.
    For deployed applications, set `LOGFIRE_TOKEN` to a
    [write token](../how-to-guides/create-write-tokens.md) instead.
    If no write token or project credentials are found, `logfire.configure()` sends
    telemetry with `LOGFIRE_API_KEY`, also with `send_to_logfire='if-token-present'`.
    This works only when the project API key has the `project:write_otlp` (Send telemetry)
    scope. Otherwise Logfire warns once and drops the telemetry for that key.
    With `send_to_logfire=False`, Logfire sends no telemetry.

### Find where Python spends CPU time

CPU profiling is **experimental and off by default**. It estimates which Python functions use the most CPU time
across all threads in this process, including code outside the operations you trace. Profiles stand alone.
Logfire doesn't link samples to individual spans (the operations in a trace).

!!! warning "Check permissions and data exposure before enabling profiling"

    A child process reads your application's memory. On Linux with Yama, a security module that restricts
    debugger access, Logfire replaces the process's existing debugger permission (`PR_SET_PTRACER`).
    This can prevent a crash reporter from attaching. Stopping profiling clears the permission without
    restoring the previous one. Leave profiling off if another tool needs it.

    Logfire sends file names, function names, line numbers, thread IDs, sample counts, and resource attributes
    (details about your service and host) to **only the first configured project**. Profiles exclude local
    variables and argument values. Logfire's filters for hiding sensitive values do not apply to profiles.

Use Python 3.15 or later and set up your project as described above. Install the `profiling` extra to get
compatible OpenTelemetry packages.

{{ install_logfire(extras=['profiling']) }}

Enable profiling in one Logfire instance per process. Each instance you enable starts its own profiler,
even with `local=True`. Configure worker processes separately.

```python hl_lines="3" skip-run="true" skip-reason="Requires Python 3.15, project credentials, and permission to attach"
import logfire

logfire.configure(advanced=logfire.AdvancedOptions(profiling=True))
```

Logfire samples 1,000 times per second in 60-second intervals. It sends a profile after each interval
that contains samples. Empty intervals can delay the first profile. Sampling pauses while Logfire
processes and sends each profile.

Test under representative load. Many distinct or deep call stacks can increase CPU, memory, and temporary
disk usage, and the server can reject a large profile.

If the profiler can't attach, Logfire warns and stops sampling. Check your environment's permissions before
retrying.

When [Logfire Fleet](../guides/web-ui/fleet/index.md) manages your application's settings remotely,
Logfire disables profiling because Fleet can't apply its policies to profiles. If Fleet fails to start,
Logfire can send profiles without those policies.

`logfire.force_flush()` leaves a capture in progress. Calling `shutdown()` on the instance asks the profiler
to stop and discard any incomplete capture. If `shutdown()` times out, it returns `False` and the profiler
may still be running. Call `shutdown()` again to wait for it to finish.

## Using environment variables

You can use the following environment variables to configure **Logfire**:

{{ env_var_table }}

Some parameters also accept an alternative environment variable, used only if the primary one above is not set:

| Primary variable | Alias |
|---|---|
| `LOGFIRE_SERVICE_NAME` | `OTEL_SERVICE_NAME` |
| `LOGFIRE_SERVICE_VERSION` | `OTEL_SERVICE_VERSION` |
| `LOGFIRE_TRACE_SAMPLE_RATE` | `OTEL_TRACES_SAMPLER_ARG` |
| `LOGFIRE_CONSOLE_SHOW_PROJECT_LINK` | `LOGFIRE_SHOW_SUMMARY` |

In addition, `LOGFIRE_CONFIG_DIR` sets the directory containing the [configuration file](#using-a-configuration-file-pyprojecttoml) (defaults to the current directory).

When using environment variables, you still need to call [`logfire.configure()`][logfire.configure],
but you can leave out the arguments.

## Using a configuration file (`pyproject.toml`)

You can use the `pyproject.toml` to configure **Logfire**.

Here's an example:

```toml
[tool.logfire]
project_name = "My Project"
console_colors = "never"
```

The keys are the same as the parameters of [`logfire.configure()`][logfire.configure].
