from __future__ import annotations

import contextvars
import inspect
import sys
from abc import abstractmethod
from contextlib import nullcontext, suppress
from dataclasses import dataclass
from types import TracebackType
from typing import TYPE_CHECKING, Any, Generic, Self, TypeVar, cast

import agents
from agents import (
    AgentSpanData,
    CustomSpanData,
    FunctionSpanData,
    GenerationSpanData,
    GuardrailSpanData,
    HandoffSpanData,
    MCPListToolsSpanData,
    ModelSettings,
    Span,
    SpanData,
    SpeechGroupSpanData,
    SpeechSpanData,
    Trace,
    TranscriptionSpanData,
)
from agents.models.openai_responses import OpenAIResponsesModel
from agents.tracing import ResponseSpanData, TaskSpanData, TurnSpanData, response_span
from agents.tracing.scope import Scope
from agents.tracing.spans import NoOpSpan, SpanError, TSpanData
from agents.tracing.traces import NoOpTrace
from opentelemetry.trace import NonRecordingSpan, use_span

from logfire._internal.exporters.processor_wrapper import guess_system
from logfire._internal.formatter import logfire_format
from logfire._internal.integrations.llm_providers.openai import (
    get_openai_usage_attributes,
    inputs_to_events,
    responses_finish_reasons,
    responses_output_events,
)
from logfire._internal.integrations.llm_providers.semconv import (
    CACHE_READ_INPUT_TOKENS,
    REASONING_OUTPUT_TOKENS,
    REQUEST_FREQUENCY_PENALTY,
    REQUEST_MAX_TOKENS,
    REQUEST_PRESENCE_PENALTY,
    REQUEST_TEMPERATURE,
    REQUEST_TOP_P,
    RESPONSE_FINISH_REASONS,
    RESPONSE_ID,
    provider_attrs,
)
from logfire._internal.scrubbing import NOOP_SCRUBBER
from logfire._internal.utils import handle_internal_errors, log_internal_error, truncate_string

if TYPE_CHECKING:  # pragma: no cover
    from agents.tracing import TraceProvider
    from openai.types.responses import Response

    from logfire import Logfire, LogfireSpan


class LogfireTraceProviderWrapper:
    def __init__(self, wrapped: TraceProvider, logfire_instance: Logfire):
        self.wrapped = wrapped
        self.logfire_instance = logfire_instance.with_settings(custom_scope_suffix='openai_agents')

    def create_trace(
        self,
        name: str,
        trace_id: str | None = None,
        disabled: bool = False,
        **kwargs: Any,
    ) -> Trace:
        trace: Trace | None = None
        try:
            trace = self.wrapped.create_trace(name, trace_id=trace_id, disabled=disabled, **kwargs)
            if isinstance(trace, NoOpTrace):
                return trace
            helper = LogfireSpanHelper(
                self.logfire_instance.span('OpenAI Agents trace: {name}', name=name, agent_trace_id=trace_id, **kwargs)
            )
            return LogfireTraceWrapper(trace, helper)
        except Exception:  # pragma: no cover
            log_internal_error()
            return trace or NoOpTrace()

    def create_span(
        self,
        span_data: TSpanData,
        span_id: str | None = None,
        parent: Trace | Span[Any] | None = None,
        disabled: bool = False,
    ) -> Span[TSpanData]:
        span: Span[TSpanData] | None = None
        try:
            span = self.wrapped.create_span(span_data, span_id, parent, disabled)
            if isinstance(span, NoOpSpan):
                return span

            extra_attributes: dict[str, Any] = {}
            openai_cost_provider_url: str | None = None
            if isinstance(span_data, AgentSpanData):
                msg_template = 'Agent run: {name!r}'
            elif isinstance(span_data, FunctionSpanData):
                msg_template = 'Function: {name}'
            elif isinstance(span_data, GenerationSpanData):
                msg_template = 'Chat completion with {gen_ai.request.model!r}'
            elif isinstance(span_data, ResponseSpanData):
                msg_template = 'Responses API'
                extra_attributes, openai_cost_provider_url = get_magic_response_attributes()
                if 'gen_ai.request.model' in extra_attributes:  # pragma: no branch
                    msg_template += ' with {gen_ai.request.model!r}'
            elif isinstance(span_data, GuardrailSpanData):
                msg_template = 'Guardrail {name!r} {triggered=}'
            elif isinstance(span_data, HandoffSpanData):
                msg_template = 'Handoff: {from_agent} → {to_agent}'
            elif isinstance(span_data, CustomSpanData):
                msg_template = 'Custom span: {name}'
            elif isinstance(span_data, SpeechGroupSpanData):
                msg_template = 'Text → Speech group'
            elif isinstance(span_data, SpeechSpanData):
                msg_template = 'Text → Speech'
            elif isinstance(span_data, TranscriptionSpanData):
                msg_template = 'Speech → Text with {gen_ai.request.model!r}'
            elif isinstance(span_data, MCPListToolsSpanData):
                msg_template = 'MCP: list tools from server {server}'
            elif isinstance(span_data, TaskSpanData):
                # For newer span types, inline low cardinality attribute values in the message template
                # (which becomes the span name) so that they render nicely in other OTel platforms.
                msg_template = f'Task: {span_data.name}'
            elif isinstance(span_data, TurnSpanData):
                msg_template = f'Turn {{turn}} for agent {span_data.agent_name}'
            else:
                msg_template = 'OpenAI agents: {type} span'

            logfire_span = self.logfire_instance.span(
                msg_template,
                **attributes_from_span_data(span_data, msg_template),
                **extra_attributes,
                _tags=['LLM'] * isinstance(span_data, GenerationSpanData),
            )
            helper = LogfireSpanHelper(logfire_span, parent, openai_cost_provider_url)
            return LogfireSpanWrapper(span, helper)
        except Exception:  # pragma: no cover
            log_internal_error()
            return span or NoOpSpan(span_data)

    def __getattr__(self, item: Any) -> Any:
        return getattr(self.wrapped, item)

    @classmethod
    def install(cls, logfire_instance: Logfire) -> None:
        try:
            from agents.tracing import get_trace_provider, set_trace_provider
        except ImportError:  # pragma: no cover
            # Handle older versions of agents where these functions are not available
            name = 'GLOBAL_TRACE_PROVIDER'
            original = getattr(agents.tracing, name)
            if isinstance(original, cls):
                return
            wrapper = cls(original, logfire_instance)
            for module_name, mod in sys.modules.items():
                if module_name.startswith('agents'):
                    try:
                        if getattr(mod, name, None) is original:
                            setattr(mod, name, wrapper)
                    except Exception:  # pragma: no cover
                        pass
        else:
            original = get_trace_provider()
            if isinstance(original, cls):
                return
            wrapper = cls(original, logfire_instance)
            set_trace_provider(wrapper)  # pyright: ignore[reportArgumentType]


@dataclass
class LogfireSpanHelper:
    span: LogfireSpan
    parent: Trace | Span[Any] | None = None
    openai_cost_provider_url: str | None = None

    def start(self, mark_as_current: bool):
        cm = nullcontext()
        if isinstance(self.parent, LogfireWrapperBase) and (
            span_context := self.parent.span_helper.span.get_span_context()
        ):
            cm = use_span(NonRecordingSpan(span_context))
        with cm:
            self.span._start()  # pyright: ignore[reportPrivateUsage]
        if mark_as_current:
            self.span._attach()  # pyright: ignore[reportPrivateUsage]

    def end(self, reset_current: bool):
        self.span._end()  # pyright: ignore[reportPrivateUsage]
        self.maybe_detach(reset_current)

    def maybe_detach(self, reset_current: bool):
        if reset_current:
            self.span._detach()  # pyright: ignore[reportPrivateUsage]

    def __enter__(self):
        self.start(True)

    def __exit__(self, exc_type: type[BaseException], exc_val: BaseException, exc_tb: TracebackType):
        self.span.__exit__(exc_type, exc_val, exc_tb)
        self.maybe_detach(exc_type is not GeneratorExit)


T = TypeVar('T', Trace, Span[TSpanData])  # pyright: ignore[reportGeneralTypeIssues]


@dataclass
class LogfireWrapperBase(Generic[T]):
    wrapped: T
    span_helper: LogfireSpanHelper
    token: contextvars.Token[T | None] | None = None

    def start(self, mark_as_current: bool = False) -> None:
        self.span_helper.start(mark_as_current)
        if mark_as_current:
            self.attach()
        return self.wrapped.start()

    def finish(self, reset_current: bool = False) -> None:
        self.on_ending()
        self.span_helper.end(reset_current)
        if reset_current:
            self.detach()
        return self.wrapped.finish()

    def __enter__(self) -> Self:
        self.span_helper.__enter__()
        self.wrapped.start()
        self.attach()
        return self

    def __exit__(self, exc_type: type[BaseException], exc_val: BaseException, exc_tb: TracebackType) -> None:
        self.on_ending()
        self.span_helper.__exit__(exc_type, exc_val, exc_tb)
        try:
            self.wrapped.finish()
        finally:
            if exc_type is GeneratorExit:
                # A generator closed from the context that advanced it must still reset the current trace/span.
                # One finalized from another context can't: a token can only be reset in the context that created it.
                with suppress(ValueError):
                    self.detach()
            else:
                self.detach()

    @abstractmethod
    def on_ending(self): ...

    @abstractmethod
    def attach(self): ...

    @abstractmethod
    def detach(self): ...

    def __getattr__(self, item: str):
        return getattr(self.wrapped, item)


@dataclass
class LogfireTraceWrapper(LogfireWrapperBase[Trace], Trace):
    @handle_internal_errors
    def on_ending(self):
        logfire_span = self.span_helper.span
        if not logfire_span.is_recording():
            return
        new_attrs = dict(agent_trace_id=self.trace_id)
        if group_id := getattr(self, 'group_id', None):
            new_attrs['group_id'] = group_id
        logfire_span.set_attributes(new_attrs)

    def attach(self):
        self.token = Scope.set_current_trace(self)

    def detach(self):
        if self.token:  # pragma: no branch
            Scope.reset_current_trace(self.token)
            self.token = None

    @property
    def trace_id(self) -> str:
        return self.wrapped.trace_id

    @property
    def name(self) -> str:
        return self.wrapped.name

    @property
    def tracing_api_key(self) -> str | None:
        return self.wrapped.tracing_api_key

    def export(self) -> dict[str, Any] | None:
        return self.wrapped.export()


@dataclass
class LogfireSpanWrapper(LogfireWrapperBase[Span[TSpanData]], Span[TSpanData]):
    def attach(self):
        self.token = Scope.set_current_span(self)

    def detach(self):
        if self.token:
            Scope.reset_current_span(self.token)
            self.token = None

    @handle_internal_errors
    def on_ending(self):
        logfire_span = self.span_helper.span
        if not logfire_span.is_recording():
            return
        template = logfire_span.message_template
        assert template
        span_data = self.span_data
        new_attrs = attributes_from_span_data(span_data, template, self.span_helper.openai_cost_provider_url)
        if error := self.error:
            new_attrs['error'] = error
            logfire_span.set_level('error')
        logfire_span.set_attributes(new_attrs)
        message = logfire_format(template, dict(logfire_span.attributes or {}), NOOP_SCRUBBER)
        if error:
            message += f' failed: {error["message"]}'
        elif isinstance(span_data, TranscriptionSpanData) and span_data.output:
            message += f': {truncate_string(span_data.output, max_length=100)}'
        elif isinstance(span_data, (SpeechSpanData, SpeechGroupSpanData)) and span_data.input:
            message += f': {truncate_string(span_data.input, max_length=100)}'

        logfire_span.message = message

    @property
    def trace_id(self) -> str:
        return self.wrapped.trace_id

    @property
    def span_id(self) -> str:
        return self.wrapped.span_id

    @property
    def span_data(self) -> SpanData:
        return self.wrapped.span_data

    @property
    def parent_id(self) -> str | None:
        return self.wrapped.parent_id

    def set_error(self, error: SpanError) -> None:
        _typ, exc, _tb = sys.exc_info()
        if (
            exc
            and error['message'] == 'Error running tool (non-fatal)'
            and (error['data'] or {}).get('error') == str(exc)
        ):
            self.span_helper.span.record_exception(exc)
        return self.wrapped.set_error(error)

    @property
    def error(self) -> SpanError | None:
        return self.wrapped.error

    def export(self) -> dict[str, Any] | None:
        return self.wrapped.export()

    @property
    def started_at(self) -> str | None:
        return self.wrapped.started_at

    @property
    def ended_at(self) -> str | None:
        return self.wrapped.ended_at

    @property
    def tracing_api_key(self) -> str | None:
        return self.wrapped.tracing_api_key


def attributes_from_span_data(
    span_data: SpanData, msg_template: str, openai_cost_provider_url: str | None = None
) -> dict[str, Any]:
    try:
        attributes = span_data.export()
        if '{type}' not in msg_template and attributes.get('type') == span_data.type:
            del attributes['type']
        if isinstance(span_data, GenerationSpanData) and (span_data.model_config or {}).get('model_impl') == 'litellm':
            attributes.update(provider_attrs(guess_system(span_data.model or '', 'litellm')))
        else:
            attributes.update(provider_attrs('openai'))
        if isinstance(attributes.get('model'), str):
            attributes['gen_ai.request.model'] = attributes['gen_ai.response.model'] = attributes.pop('model')
        if isinstance(span_data, ResponseSpanData):
            if span_data.response:
                attributes.update(get_basic_response_attributes(span_data.response))
            else:
                attributes['gen_ai.operation.name'] = 'chat'
            if span_data.input:
                attributes['raw_input'] = span_data.input
            if events := get_response_span_events(span_data):
                attributes['events'] = events
            if (usage := getattr(span_data.response, 'usage', None)) and getattr(usage, 'total_tokens', None):
                attributes.update(get_openai_usage_attributes(span_data.response, openai_cost_provider_url))
            elif span_data.response is None and (usage := span_data.usage) and usage.get('total_tokens'):
                # With `trace_include_sensitive_data=False`, the SDK leaves out the response but still records usage.
                attributes.update(usage_dict_attributes(usage))
        elif isinstance(span_data, GenerationSpanData):
            attributes['gen_ai.operation.name'] = 'chat'
            model_config = span_data.model_config or {}
            attributes.update(
                _request_parameter_attributes(
                    temperature=model_config.get('temperature'),
                    top_p=model_config.get('top_p'),
                    max_tokens=model_config.get('max_tokens'),
                    frequency_penalty=model_config.get('frequency_penalty'),
                    presence_penalty=model_config.get('presence_penalty'),
                )
            )
            attributes['request_data'] = dict(
                messages=list(span_data.input or []) + list(span_data.output or []), model=span_data.model
            )
            if usage := span_data.usage:
                attributes.update(usage_dict_attributes(usage))
        elif isinstance(span_data, TranscriptionSpanData):
            if 'input' in attributes:  # pragma: no branch
                attributes['input'] = {k: v for k, v in attributes['input'].items() if k != 'data'}
        elif isinstance(span_data, SpeechSpanData):
            if 'output' in attributes:  # pragma: no branch
                attributes['output'] = {k: v for k, v in attributes['output'].items() if k != 'data'}
        elif isinstance(span_data, FunctionSpanData):
            attributes['output'] = span_data.output
        elif isinstance(span_data, (TaskSpanData, TurnSpanData)):
            data = attributes.pop('data', None)
            if isinstance(data, dict):  # pragma: no branch
                attributes.update(cast('dict[str, Any]', data))
        return attributes
    except Exception:  # pragma: no cover
        log_internal_error()
        return {}


def usage_dict_attributes(usage: dict[str, Any]) -> dict[str, Any]:
    """Token usage attributes from the usage dict that the Agents SDK records on generation and response spans."""
    attributes: dict[str, Any] = {
        'gen_ai.usage.input_tokens': usage['input_tokens'],
        'gen_ai.usage.output_tokens': usage['output_tokens'],
    }
    details = usage.get('input_tokens_details')
    cached_tokens = cast('dict[str, Any]', details).get('cached_tokens') if isinstance(details, dict) else None
    if isinstance(cached_tokens, int) and cached_tokens:
        attributes[CACHE_READ_INPUT_TOKENS] = cached_tokens
    output_details = usage.get('output_tokens_details')
    reasoning_tokens = (
        cast('dict[str, Any]', output_details).get('reasoning_tokens') if isinstance(output_details, dict) else None
    )
    if isinstance(reasoning_tokens, int) and reasoning_tokens:
        attributes[REASONING_OUTPUT_TOKENS] = reasoning_tokens
    return attributes


def get_basic_response_attributes(response: Response):
    attributes: dict[str, Any] = {
        RESPONSE_ID: response.id,
        'gen_ai.response.model': getattr(response, 'model', None),
        'response': response,
        **provider_attrs('openai'),
        'gen_ai.operation.name': 'chat',
    }
    if finish_reasons := responses_finish_reasons(response):
        attributes[RESPONSE_FINISH_REASONS] = finish_reasons
    return attributes


def _request_parameter_attributes(
    *,
    temperature: Any = None,
    top_p: Any = None,
    max_tokens: Any = None,
    frequency_penalty: Any = None,
    presence_penalty: Any = None,
) -> dict[str, Any]:
    values = {
        REQUEST_TEMPERATURE: temperature,
        REQUEST_TOP_P: top_p,
        REQUEST_MAX_TOKENS: max_tokens,
        REQUEST_FREQUENCY_PENALTY: frequency_penalty,
        REQUEST_PRESENCE_PENALTY: presence_penalty,
    }
    return {key: value for key, value in values.items() if value is not None}


def get_magic_response_attributes() -> tuple[dict[str, Any], str | None]:
    try:
        frame = inspect.currentframe()
        while frame and frame.f_code != response_span.__code__:
            frame = frame.f_back
        if frame:
            frame = frame.f_back
        else:  # pragma: no cover
            return {}, None
        assert frame

        result: dict[str, Any] = {}

        model_settings = frame.f_locals.get('model_settings')
        if isinstance(model_settings, ModelSettings):  # pragma: no branch
            result['model_settings'] = model_settings

        model = frame.f_locals.get('self')
        cost_provider_url: str | None = None
        if isinstance(model, OpenAIResponsesModel):  # pragma: no branch
            result['gen_ai.request.model'] = model.model
            client = getattr(model, '_client', None)
            base_url = getattr(client, 'base_url', None)
            cost_provider_url = str(base_url) if base_url else None
        return result, cost_provider_url
    except Exception:  # pragma: no cover
        log_internal_error()
        return {}, None


def get_response_span_events(span: ResponseSpanData):
    response = span.response
    inputs: str | list[dict[str, Any]] | None = span.input  # pyright: ignore[reportAssignmentType]
    instructions = getattr(response, 'instructions', None)
    events = inputs_to_events(inputs, instructions) or []
    if response:
        events += responses_output_events(response) or []
    return events
