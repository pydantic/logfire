---
title: "Logfire Onboarding: Adding Auto-Tracing"
description: "Enable Logfire auto-tracing to add tracing without code changes. Filter functions by duration to capture high-overhead performance bottlenecks."
---
# Auto-tracing

The [`logfire.install_auto_tracing()`][logfire.Logfire.install_auto_tracing] method
will trace all function calls in the specified modules.

This works by changing how those modules are imported,
so the function MUST be called before importing the modules you want to trace.

For example, suppose all your code lives in the `app` package, e.g. `app.main`, `app.server`, `app.db`, etc.
Instead of starting your application with `python app/main.py`,
you could create another file outside of the `app` package, e.g:

```py title="main.py" skip="true" skip-reason="intentional-error"
import logfire

logfire.configure()
logfire.install_auto_tracing(modules=['app'], min_duration=0.01)

from app.main import main

main()
```

!!! note
    Generator functions will not be traced for reasons explained [here](../../reference/advanced/generators.md).

## Only tracing functions above a minimum duration

In most situations you don't want to trace every single function call in your application.
The most convenient way to exclude functions from tracing is with the [`min_duration`][logfire.Logfire.install_auto_tracing(min_duration)] argument. For example, the code snippet above will only trace functions that take longer than 0.01 seconds.
This means you automatically get observability for the heavier parts of your application without too much overhead or data. Note that there are some caveats:

- A function will only start being traced after it runs longer than `min_duration` once. This means that:
    - If it runs faster than `min_duration` the first few times, you won't get data about those first calls.
    - The first time that it runs longer than `min_duration`, you also won't get data about that call.
- After a function runs longer than `min_duration` once, it will be traced every time it's called afterwards, regardless of how long it takes.
- Measuring the duration of a function call still adds a small overhead. For tiny functions that are called very frequently, it's best to still use the `@no_auto_trace` decorator to avoid any overhead. Auto-tracing with `min_duration` will still work for other undecorated functions.

If you want to trace all function calls from the beginning, set `min_duration=0`.

## Filtering modules to trace

The `modules` argument can be a list of module names.
Any submodule within a given module will also be traced, e.g. `app.main` and `app.server`.
Other modules whose names start with the same prefix will not be traced, e.g. `apples`.

If one of the strings in the list isn't a valid module name, it will be treated as a regex,
so e.g. `modules=['app.*']` *will* trace `apples` in addition to `app.main` etc.

For even more control, the `modules` argument can be a function which returns `True` for modules that should be traced.
This function will be called with an [`AutoTraceModule`][logfire.AutoTraceModule] object, which has `name` and
`filename` attributes. For example, this should trace all modules that aren't part of the standard library or
third-party packages in a typical Python installation:

```py skip="true" skip-reason="incomplete"
import pathlib

import logfire

PYTHON_LIB_ROOT = str(pathlib.Path(pathlib.__file__).parent)


def should_trace(module: logfire.AutoTraceModule) -> bool:
    return not module.filename.startswith(PYTHON_LIB_ROOT)


logfire.install_auto_tracing(should_trace, min_duration=0)
```

## Excluding functions from tracing

Once you've selected which modules to trace, you probably don't want to trace *every* function in those modules.
To exclude a function from auto-tracing, add the [`no_auto_trace`][logfire.no_auto_trace] decorator to it:

```py skip="true" skip-reason="incomplete"
import logfire

@logfire.no_auto_trace
def my_function():
    # Nested functions will also be excluded
    def inner_function():
        ...

    return other_function()


# This function is *not* excluded from auto-tracing.
# It will still be traced even when called from the excluded `my_function` above.
def other_function():
    ...


# All methods of a decorated class will also be excluded
@no_auto_trace
class MyClass:
    def my_method(self):
        ...
```

The decorator is detected at import time.
Only `@no_auto_trace` or `@logfire.no_auto_trace` are supported.
Renaming/aliasing either the function or module won't work.
Neither will calling this indirectly via another function.

This decorator simply returns the argument unchanged, so there is zero runtime overhead.

## Recording function arguments and return values

By default, auto-tracing only creates spans with function names and source locations.
You can opt in to recording bound function arguments and return values using `extract_args=True` and `record_return=True`
(matching [`@logfire.instrument`](../instrument/manual-tracing.md)):

```py skip="true" skip-reason="incomplete"
import logfire

logfire.install_auto_tracing(
    modules=['app'],
    min_duration=0,
    extract_args=True,
    record_return=True,
)
```

!!! warning
    Both options are opt-in and disabled by default because capturing every argument and return value across entire
    modules can add serialization overhead and volume to your telemetry. While Logfire's scrubber applies automatically
    to span attributes, avoid enabling these on modules that handle sensitive values not matched by your scrubbing rules.

## Next step

**[Add metrics](add-metrics.md)**: record counts, sizes, and gauges to measure your app's behavior over time.
