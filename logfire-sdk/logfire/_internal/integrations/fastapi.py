from __future__ import annotations

import dataclasses
import inspect
from collections.abc import Awaitable, Callable, Generator, Iterable
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, datetime
from functools import lru_cache, wraps
from typing import Any, cast
from weakref import WeakKeyDictionary

import fastapi
import fastapi.routing
from fastapi import BackgroundTasks, FastAPI
from fastapi.routing import APIRoute, APIWebSocketRoute, Mount
from fastapi.security import SecurityScopes
from opentelemetry import context as context_api, trace as trace_api
from opentelemetry.trace import Span, SpanContext
from starlette.background import BackgroundTask
from starlette.middleware.errors import ServerErrorMiddleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocket

from ..constants import ONE_SECOND_IN_NANOSECONDS
from ..main import Logfire, NoopSpan, set_user_attributes_on_raw_span
from ..stack_info import StackInfo, get_code_object_info
from ..utils import handle_internal_errors, maybe_capture_server_headers

try:
    from opentelemetry.instrumentation.asgi import OpenTelemetryMiddleware, ServerRequestHook
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    from .asgi import tweak_asgi_spans_tracer_provider
except ImportError:
    raise RuntimeError(
        'The `logfire.instrument_fastapi()` method requires the `opentelemetry-instrumentation-fastapi` package.\n'
        'You can install this with:\n'
        "    pip install 'logfire[fastapi]'"
    )


def find_mounted_apps(app: FastAPI) -> list[FastAPI]:
    """Fetch all sub-apps mounted to a FastAPI app, including nested sub-apps."""
    mounted_apps: list[FastAPI] = []
    for route in app.routes:
        if isinstance(route, Mount):
            _app: Any = route.app
            if isinstance(_app, FastAPI):
                mounted_apps.append(_app)
                mounted_apps += find_mounted_apps(_app)
    return mounted_apps


def instrument_fastapi(
    logfire_instance: Logfire,
    # Only the CLI omits app, before application code imports FastAPI.
    app: FastAPI | None = None,
    *,
    capture_headers: bool = False,
    request_attributes_mapper: Callable[
        [
            Request | WebSocket,
            dict[str, Any],
        ],
        dict[str, Any] | None,
    ]
    | None = None,
    excluded_urls: str | Iterable[str] | None = None,
    record_send_receive: bool = False,
    extra_spans: bool = False,
    **opentelemetry_kwargs: Any,
) -> AbstractContextManager[None]:
    """Instrument a FastAPI app so that spans and logs are automatically created for each request.

    See `Logfire.instrument_fastapi` for more details.
    """
    # Prevent FastAPI from creating its own OTel spans for the same request, which would be confusing and redundant.
    # We also set fastapi.telemetry in the request scope which mostly works and is more efficient than this,
    # but it doesn't cover all cases.
    logfire_instance.suppress_scopes('fastapi')

    registry = patch_fastapi()
    if registry.global_instrumentation is not None or (app is None and registry.per_app):
        raise ValueError(
            'Global FastAPI instrumentation cannot be combined with logfire.instrument_fastapi(app). '
            'Run your application with `logfire run --exclude fastapi ...` to use app-specific instrumentation instead. '
            'If you need both global and app-specific instrumentation, please open an issue at '
            'https://github.com/pydantic/logfire/issues.'
        )
    if app is not None and app in registry.per_app:
        raise ValueError('This app has already been instrumented.')

    if not isinstance(excluded_urls, (str, type(None))):
        # FastAPIInstrumentor expects a comma-separated string, not a list.
        excluded_urls = ','.join(excluded_urls)

    maybe_capture_server_headers(capture_headers)
    opentelemetry_kwargs = {
        'excluded_urls': excluded_urls,
        'server_request_hook': _server_request_hook(opentelemetry_kwargs.pop('server_request_hook', None), app),
        'tracer_provider': tweak_asgi_spans_tracer_provider(logfire_instance, record_send_receive),
        'meter_provider': logfire_instance.config.get_meter_provider(),
        **opentelemetry_kwargs,
    }
    if app is None:
        FastAPIInstrumentor().instrument(**opentelemetry_kwargs)

        class OncePerRequestFastAPI(fastapi.FastAPI):
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                super().__init__(*args, **kwargs)
                instrumented_build_middleware_stack = self.build_middleware_stack

                def build_middleware_stack() -> ASGIApp:
                    stack = instrumented_build_middleware_stack()
                    if (
                        isinstance(stack, ServerErrorMiddleware)
                        and isinstance(stack.app, OpenTelemetryMiddleware)
                        and callable(getattr(stack.app, 'app', None))
                    ):
                        stack.app = OncePerRequest(stack.app)
                    return stack

                self.build_middleware_stack = build_middleware_stack

        fastapi.FastAPI = OncePerRequestFastAPI
        registry.global_instrumentation = FastAPIInstrumentation(
            logfire_instance,
            request_attributes_mapper or _default_request_attributes_mapper,
            extra_spans=extra_spans,
        )

        @contextmanager
        def uninstrument_global() -> Generator[None, None, None]:
            try:
                yield
            finally:
                registry.global_instrumentation = None
                FastAPIInstrumentor().uninstrument()

        return uninstrument_global()

    FastAPIInstrumentor.instrument_app(app, **opentelemetry_kwargs)

    mounted_apps = find_mounted_apps(app)
    mounted_apps.append(app)

    for _app in mounted_apps:
        registry.per_app[_app] = FastAPIInstrumentation(
            logfire_instance,
            request_attributes_mapper or _default_request_attributes_mapper,
            extra_spans=extra_spans,
        )

    @contextmanager
    def uninstrument_context():
        # The user isn't required (or even expected) to use this context manager,
        # which is why the instrumenting and patching has already happened before this point.
        # It exists mostly for tests, and just in case users want it.
        try:
            yield
        finally:
            for _app in mounted_apps:
                registry.per_app.pop(_app, None)
                FastAPIInstrumentor.uninstrument_app(_app)

    return uninstrument_context()


class OncePerRequest:
    """Run only the outermost FastAPI OpenTelemetry middleware for each ASGI request.

    This way mounted apps don't start duplicate spans for the same request,
    and they don't trace requests that were excluded by their outer app.
    """

    def __init__(self, app: OpenTelemetryMiddleware) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get('logfire.fastapi.once_per_request'):
            # The outer app already started the request span. Skip this app's OTel
            # middleware, but still run its error handling, routing, and endpoint.
            await self.app.app(scope, receive, send)  # pyright: ignore[reportUnknownMemberType]
        else:
            # Claim the request before OpenTelemetry checks excluded URLs. A nested
            # app must not trace a request excluded by its outer app.
            scope['logfire.fastapi.once_per_request'] = True
            await self.app(scope, receive, send)


@dataclasses.dataclass
class _FastAPIRegistry:
    """Track Logfire instrumentation settings for FastAPI apps."""

    global_instrumentation: FastAPIInstrumentation | None = None
    per_app: WeakKeyDictionary[FastAPI, FastAPIInstrumentation] = dataclasses.field(
        default_factory=lambda: WeakKeyDictionary[FastAPI, FastAPIInstrumentation]()
    )

    def get_instrumentation(self, request: Request | WebSocket) -> FastAPIInstrumentation | None:
        """Get instrumentation for the app that started the request span, the routed app, or the global setup.

        The instrumented app that started the request span takes precedence over the routed app
        because a sub-app can be mounted in several instrumented apps with different settings.
        """
        instrumentation = None
        if (app := request.scope.get(LOGFIRE_APP_SCOPE_KEY)) is not None:
            instrumentation = self.per_app.get(app)
        if instrumentation is None:
            instrumentation = self.per_app.get(request.app)
        return instrumentation or self.global_instrumentation


class _TracedBackgroundTasks(BackgroundTasks):
    """Run a FastAPI background-task batch in a new trace linked to its request."""

    def __init__(self, tasks: BackgroundTasks, logfire_instance: Logfire, request_context: SpanContext) -> None:
        super().__init__()
        self.tasks = tasks.tasks
        self.original_tasks = tasks
        self.logfire_instance = logfire_instance
        self.request_context = request_context

    async def __call__(self) -> None:
        if not self.original_tasks.tasks:
            return await self.original_tasks()

        # Keep baggage, suppression, and FastAPI's own telemetry context so its
        # background-operation spans become children of this new trace.
        token = context_api.attach(trace_api.set_span_in_context(trace_api.INVALID_SPAN))
        try:
            with self.logfire_instance.span('FastAPI background tasks', _links=[(self.request_context, None)]):
                return await self.original_tasks()
        finally:
            context_api.detach(token)


@lru_cache  # only patch once
def patch_fastapi() -> _FastAPIRegistry:
    """Globally monkeypatch fastapi functions and return their instrumentation registry."""
    registry = _FastAPIRegistry()

    original_solve_dependencies = fastapi.routing.solve_dependencies  # pyright: ignore[reportPrivateImportUsage]

    @wraps(original_solve_dependencies)
    async def patched_solve_dependencies(*, request: Request | WebSocket | None, **kwargs: Any) -> Any:
        original = original_solve_dependencies(request=request, **kwargs)
        # FastAPI also resolves lifespan dependencies before there is a request.
        if request is None:
            return await original
        if instrumentation := registry.get_instrumentation(request):
            return await instrumentation.solve_dependencies(request, original)
        else:
            return await original  # pragma: no cover

    # `solve_dependencies` is actually defined in `fastapi.dependencies.utils`,
    # but it's imported into `fastapi.routing`, which is where we need to patch it.
    # It also calls itself recursively, but for now we don't want to intercept those calls,
    # so we don't patch it back into the original module.
    fastapi.routing.solve_dependencies = patched_solve_dependencies  # pyright: ignore[reportPrivateImportUsage]

    original_run_endpoint_function = fastapi.routing.run_endpoint_function

    @wraps(original_run_endpoint_function)
    async def patched_run_endpoint_function(*, dependant: Any, values: dict[str, Any], **kwargs: Any) -> Any:
        if isinstance(values, _InstrumentedValues):
            request = values.request
            if instrumentation := registry.get_instrumentation(request):  # pragma: no branch
                return await instrumentation.run_endpoint_function(
                    original_run_endpoint_function, request, dependant, values, **kwargs
                )
        return await original_run_endpoint_function(dependant=dependant, values=values, **kwargs)  # pragma: no cover

    fastapi.routing.run_endpoint_function = patched_run_endpoint_function

    return registry


class FastAPIInstrumentation:
    def __init__(
        self,
        logfire_instance: Logfire,
        request_attributes_mapper: Callable[
            [
                Request | WebSocket,
                dict[str, Any],
            ],
            dict[str, Any] | None,
        ],
        extra_spans: bool,
    ):
        self.logfire_instance = logfire_instance.with_settings(custom_scope_suffix='fastapi')
        self.timestamp_generator = self.logfire_instance.config.advanced.ns_timestamp_generator
        self.request_attributes_mapper = request_attributes_mapper
        self.extra_spans = extra_spans

    def wrap_background_tasks(
        self, background: BackgroundTask | None, request_context: SpanContext
    ) -> BackgroundTask | None:
        if isinstance(background, BackgroundTasks) and not isinstance(background, _TracedBackgroundTasks):
            return _TracedBackgroundTasks(background, self.logfire_instance, request_context)
        return background

    def wrap_solved_background_tasks(self, result: Any, request_context: SpanContext) -> Any:
        background = cast(BackgroundTask | None, result[2] if isinstance(result, tuple) else result.background_tasks)
        wrapped = self.wrap_background_tasks(background, request_context)
        if wrapped is background:
            return cast(Any, result)
        if isinstance(result, tuple):  # pragma: no cover
            return cast(Any, (*result[:2], wrapped, *result[3:]))
        return dataclasses.replace(result, background_tasks=wrapped)

    @contextmanager
    def pseudo_span(self, namespace: str, root_span: Span):
        """Record start and end timestamps in the root span, and possibly exceptions."""

        def set_timestamp(attribute_name: str):
            dt = datetime.fromtimestamp(self.timestamp_generator() / ONE_SECOND_IN_NANOSECONDS, tz=UTC)
            value = dt.strftime('%Y-%m-%dT%H:%M:%S.%fZ')
            root_span.set_attribute(f'fastapi.{namespace}.{attribute_name}', value)

        set_timestamp('start_timestamp')
        try:
            try:
                yield
            finally:
                # Record the end timestamp before recording exceptions.
                set_timestamp('end_timestamp')
        except Exception as exc:
            root_span.record_exception(exc, attributes={'recorded_by_logfire_fastapi': True})
            raise

    async def solve_dependencies(self, request: Request | WebSocket, original: Awaitable[Any]) -> Any:
        root_span = request.scope.get(LOGFIRE_SPAN_SCOPE_KEY)
        if not root_span or not root_span.get_span_context().is_valid:
            return await original

        if not root_span.is_recording():
            result = await original
            if isinstance(request, Request):
                result = self.wrap_solved_background_tasks(result, root_span.get_span_context())
                values = cast(dict[str, Any], result[0] if isinstance(result, tuple) else result.values)
                instrumented_values = _InstrumentedValues(values)
                instrumented_values.request = request
                if isinstance(result, tuple):  # pragma: no cover
                    result = (instrumented_values, *result[1:])
                else:
                    result = dataclasses.replace(result, values=instrumented_values)
            return result

        with self.logfire_instance.span('FastAPI arguments') if self.extra_spans else NoopSpan() as span:
            with handle_internal_errors:
                if isinstance(request, Request):  # pragma: no branch
                    span.set_attribute('http.method', request.method)
                route: APIRoute | APIWebSocketRoute | None = request.scope.get('route')
                if route:  # pragma: no branch
                    span.set_attribute('http.route', route.path)
                    fastapi_route_attributes: dict[str, Any] = {'fastapi.route.name': route.name}
                    if isinstance(route, APIRoute):  # pragma: no branch
                        fastapi_route_attributes['fastapi.route.operation_id'] = route.operation_id
                    set_user_attributes_on_raw_span(root_span, fastapi_route_attributes)
                    span.set_attributes(fastapi_route_attributes)

            with self.pseudo_span('arguments', root_span):
                result: Any = await original

            if isinstance(request, Request):
                result = self.wrap_solved_background_tasks(result, root_span.get_span_context())

            with handle_internal_errors:
                solved_values: dict[str, Any]
                solved_errors: list[Any]

                if isinstance(result, tuple):  # pragma: no cover
                    solved_values = result[0]  # pyright: ignore[reportUnknownVariableType]
                    solved_errors = result[1]  # pyright: ignore[reportUnknownVariableType]

                    def solved_with_new_values(new_values: dict[str, Any]) -> Any:
                        return new_values, *result[1:]
                else:
                    solved_values = result.values
                    solved_errors = result.errors

                    def solved_with_new_values(new_values: dict[str, Any]) -> Any:
                        return dataclasses.replace(result, values=new_values)

                attributes: dict[str, Any] | None = {
                    # Shallow copy these so that the user can safely modify them, but we don't tell them that.
                    # We do explicitly tell them that the contents should not be modified.
                    # Making a deep copy could be very expensive and maybe even impossible.
                    'values': {
                        k: v
                        for k, v in solved_values.items()  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
                        if not isinstance(v, (Request, WebSocket, BackgroundTasks, SecurityScopes, Response))
                    },
                    'errors': solved_errors.copy(),  # pyright: ignore[reportUnknownMemberType]
                }

                # Set the current app on `values` so that `patched_run_endpoint_function` can check it.
                if isinstance(request, Request):  # pragma: no branch
                    instrumented_values = _InstrumentedValues(solved_values)
                    instrumented_values.request = request
                    result: Any = solved_with_new_values(instrumented_values)

                attributes = self.request_attributes_mapper(request, attributes)
                if not attributes:
                    # The user can return None to indicate that they don't want to log anything.
                    # We don't document it, but returning `False`, `{}` etc. seems like it should also work.
                    # We can't drop the span since it's already been created,
                    # but we can set the level to debug so that it's hidden by default.
                    span.set_level('debug')
                    return result  # pyright: ignore[reportUnknownVariableType]

                # request_attributes_mapper may have removed the errors, so we need .get() here.
                if attributes.get('errors'):
                    # Errors should imply a 422 response. 4xx errors are warnings, not errors.
                    span.set_level('warn')

                span.set_attributes(attributes)
                for key in ('values', 'errors'):
                    if key in attributes:  # pragma: no branch
                        attributes['fastapi.arguments.' + key] = attributes.pop(key)
                set_user_attributes_on_raw_span(root_span, attributes)

        return result  # pyright: ignore[reportUnknownVariableType]

    async def run_endpoint_function(
        self,
        original_run_endpoint_function: Any,
        request: Request,
        dependant: Any,
        values: dict[str, Any],
        **kwargs: Any,
    ) -> Any:
        original = original_run_endpoint_function(dependant=dependant, values=values, **kwargs)
        root_span = request.scope.get(LOGFIRE_SPAN_SCOPE_KEY)
        if not root_span or not root_span.get_span_context().is_valid:  # pragma: no cover
            return await original

        if not root_span.is_recording():
            result = await original
            if isinstance(result, Response):
                result.background = self.wrap_background_tasks(result.background, root_span.get_span_context())
            return result

        if self.extra_spans:
            callback = inspect.unwrap(dependant.call)
            code = getattr(callback, '__code__', None)
            stack_info: StackInfo = get_code_object_info(code) if code else {}
            extra_span = self.logfire_instance.span(
                '{method} {http.route} ({code.function})',
                method=request.method,
                # Using `http.route` prevents it from being scrubbed if it contains a word like 'secret'.
                # We don't use `http.method` because some dashboards do things like count spans with
                # both `http.method` and `http.route`.
                **{'http.route': request.scope['route'].path},
                **stack_info,
            )
        else:
            extra_span = NoopSpan()
        with extra_span, self.pseudo_span('endpoint_function', root_span):
            result = await original
            if isinstance(result, Response):
                result.background = self.wrap_background_tasks(result.background, root_span.get_span_context())
            return result


def _default_request_attributes_mapper(
    _request: Request | WebSocket,
    attributes: dict[str, Any],
):
    return attributes  # pragma: no cover


class _InstrumentedValues(dict):  # pyright: ignore[reportMissingTypeArgument]
    request: Request


LOGFIRE_SPAN_SCOPE_KEY = 'logfire.span'
LOGFIRE_APP_SCOPE_KEY = 'logfire.instrumented_app'


def _server_request_hook(user_hook: ServerRequestHook | None, app: FastAPI | None):
    # Add the span to the request scope so that we can access it in `solve_dependencies`.
    # Also call the user's hook if they passed one.
    def hook(span: Span, scope: dict[str, Any]):
        # An explicitly instrumented sub-app runs this hook again for its own span.
        # Keep the outermost app's span and app together, so arguments are recorded
        # with that app's settings on that app's span.
        scope.setdefault(LOGFIRE_SPAN_SCOPE_KEY, span)
        if app is not None:
            # Mounted apps replace scope['app'] before FastAPI resolves dependencies.
            scope.setdefault(LOGFIRE_APP_SCOPE_KEY, app)
        # FastAPI's native telemetry detects legacy OTel on the root app, but not
        # mounted apps. Its scope marker keeps those apps from starting new traces.
        scope.setdefault('fastapi.telemetry', None)
        if user_hook:
            user_hook(span, scope)

    if user_hook is not None:
        hook = wraps(user_hook)(hook)

    return hook
