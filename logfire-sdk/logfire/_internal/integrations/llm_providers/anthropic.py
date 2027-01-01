from __future__ import annotations

import contextlib
import json
from collections.abc import Callable, Iterable
from inspect import signature
from typing import TYPE_CHECKING, Any, Literal, cast

import anthropic
from anthropic._utils import is_given
from anthropic.lib.bedrock import AnthropicBedrock, AsyncAnthropicBedrock
from anthropic.types import Message, TextBlock, TextDelta, ToolUseBlock
from anthropic.types.beta import BetaMessage, BetaTextBlock, BetaTextDelta, BetaToolUseBlock

from logfire._internal.utils import handle_internal_errors

from .semconv import (
    INPUT_MESSAGES,
    OPERATION_NAME,
    OUTPUT_MESSAGES,
    REQUEST_MAX_TOKENS,
    REQUEST_MODEL,
    REQUEST_STOP_SEQUENCES,
    REQUEST_TEMPERATURE,
    REQUEST_TOP_K,
    REQUEST_TOP_P,
    RESPONSE_FINISH_REASONS,
    RESPONSE_ID,
    RESPONSE_MODEL,
    SYSTEM_INSTRUCTIONS,
    TOOL_DEFINITIONS,
    BlobPart,
    ChatMessage,
    FilePart,
    InputMessages,
    MessagePart,
    NormalizedSemconvVersion,
    OutputMessage,
    SystemInstructions,
    TextPart,
    ToolCallPart,
    ToolCallResponsePart,
    UriPart,
    provider_attrs,
)
from .types import EndpointConfig, StreamState
from .usage import get_usage_attributes

if TYPE_CHECKING:
    from anthropic._models import FinalRequestOptions

    from ...main import LogfireSpan

__all__ = (
    'get_endpoint_config',
    'on_response',
    'is_async_client',
)


def _extract_request_parameters(json_data: dict[str, Any], span_data: dict[str, Any]) -> None:
    """Extract request parameters from json_data and add to span_data."""
    if (max_tokens := json_data.get('max_tokens')) is not None:
        span_data[REQUEST_MAX_TOKENS] = max_tokens

    if (temperature := json_data.get('temperature')) is not None:
        span_data[REQUEST_TEMPERATURE] = temperature

    if (top_p := json_data.get('top_p')) is not None:
        span_data[REQUEST_TOP_P] = top_p

    if (top_k := json_data.get('top_k')) is not None:
        span_data[REQUEST_TOP_K] = top_k

    if (stop_sequences := json_data.get('stop_sequences')) is not None:
        span_data[REQUEST_STOP_SEQUENCES] = json.dumps(stop_sequences)

    if (tools := json_data.get('tools')) is not None:
        span_data[TOOL_DEFINITIONS] = json.dumps(tools)


def _versioned_stream_cls(
    base_cls: type[StreamState], versions: frozenset[NormalizedSemconvVersion]
) -> type[StreamState]:
    """Create a version-aware stream state subclass."""

    class VersionedStreamState(base_cls):
        _versions = versions

    return VersionedStreamState


def get_endpoint_config(
    options: FinalRequestOptions,
    *,
    version: NormalizedSemconvVersion | frozenset[NormalizedSemconvVersion] = 2,
) -> EndpointConfig:
    """Returns the endpoint config for Anthropic or Bedrock depending on the url."""
    versions: frozenset[NormalizedSemconvVersion] = version if isinstance(version, frozenset) else frozenset({version})
    url = options.url
    raw_json_data = options.json_data
    if not isinstance(raw_json_data, dict):  # pragma: no cover
        # Ensure that `{request_data[model]!r}` doesn't raise an error, just a warning about `model` missing.
        raw_json_data = {}
    # Recent SDKs remove omitted parameters inside request(), after our hook runs.
    json_data = {key: value for key, value in cast('dict[str, Any]', raw_json_data).items() if is_given(value)}
    model = json_data.get('model')
    request_data = json_data if 1 in versions else {'model': model}

    common_attrs = {'request_data': request_data, **provider_attrs('anthropic')}
    if model:  # pragma: no branch
        common_attrs[REQUEST_MODEL] = model

    if url in ('/v1/messages', '/v1/messages?beta=true'):
        span_data: dict[str, Any] = {**common_attrs, OPERATION_NAME: 'chat'}
        _extract_request_parameters(json_data, span_data)

        if 2 in versions:
            # Convert messages to semantic convention format
            messages: Iterable[dict[str, Any]] = json_data.get('messages', [])
            system: str | list[dict[str, Any]] | None = json_data.get('system')
            if messages or system:
                # The Anthropic SDK accepts `messages` as any iterable. Materialize a
                # generator (or any non-list iterable) into a list and store it back on
                # the request options, so recording the input here doesn't consume the
                # generator before the SDK serializes the request body (which would
                # otherwise send an empty request).
                if not isinstance(messages, list):
                    messages = list(messages)
                    # Write back to `options.json_data` (not the filtered copy above),
                    # so the SDK serializes the materialized list instead of the now
                    # consumed generator.
                    cast('dict[str, Any]', raw_json_data)['messages'] = messages
                    json_data['messages'] = messages
                input_messages, system_instructions = convert_messages_to_semconv(messages, system)
                span_data[INPUT_MESSAGES] = input_messages
                if system_instructions:
                    span_data[SYSTEM_INSTRUCTIONS] = system_instructions

        return EndpointConfig(
            message_template='Message with {request_data[model]!r}',
            span_data=span_data,
            stream_state_cls=_versioned_stream_cls(AnthropicMessageStreamState, versions),
        )
    else:
        return EndpointConfig(
            message_template='Anthropic API call to {url!r}',
            span_data={'url': url, **common_attrs},
        )


def _convert_content_part_or_parts(content: object) -> list[MessagePart]:
    if not content:
        return []

    if isinstance(content, list):
        return [_convert_content_part(part) for part in cast(list[Any], content)]
    else:
        return [_convert_content_part(content)]


def _convert_content_part(part: object) -> MessagePart:  # pragma: no cover
    """Convert a single Anthropic content part to semconv format."""
    if isinstance(part, anthropic.BaseModel):
        # Content blocks of an earlier response sent back as-is, e.g. `{'role': 'assistant', 'content': message.content}`.
        part = part.model_dump()
    if not isinstance(part, dict):
        return TextPart(type='text', content=str(part))

    part = cast('dict[str, Any]', part)
    part_type = part.get('type', 'text')
    if part_type == 'text':
        return TextPart(type='text', content=part.get('text', ''))
    elif part_type in ('image', 'document'):
        modality: Literal['image', 'document'] = 'image' if part_type == 'image' else 'document'
        source = part.get('source', {})
        source_type = source.get('type')
        if source_type == 'base64':
            blob_part = BlobPart(
                type='blob',
                modality=modality,
                content=source.get('data', ''),
            )
            if (media_type := source.get('media_type')) is not None:
                blob_part['mime_type'] = media_type
            return blob_part
        elif source_type == 'url':
            return UriPart(type='uri', uri=source.get('url', ''), modality=modality)
        elif source_type == 'file':
            return FilePart(type='file', file_id=source.get('file_id', ''), modality=modality)
        else:
            return {'type': part_type, **part}
    elif part_type == 'tool_use':
        return make_tool_call_part(
            tool_call_id=part.get('id', ''),
            name=part.get('name', ''),
            arguments=part.get('input'),
        )
    elif part_type in ('server_tool_use', 'mcp_tool_use'):
        return make_tool_call_part(
            tool_call_id=part.get('id', ''),
            name=part.get('name', ''),
            arguments=part.get('input'),
        )
    elif part_type.endswith('_tool_result') and part_type != 'tool_result' and 'tool_use_id' in part:
        # Results of server-side tools such as `web_search_tool_result` or `web_fetch_tool_result`
        return ToolCallResponsePart(type='tool_call_response', id=part['tool_use_id'], response=part.get('content'))
    elif part_type == 'tool_result':  # pragma: no cover
        result_content = part.get('content')
        if isinstance(result_content, list):
            response: str | list[MessagePart] = _convert_content_part_or_parts(cast(list[Any], result_content))
        else:
            response = str(result_content) if result_content else ''
        return ToolCallResponsePart(
            type='tool_call_response',
            id=part.get('tool_use_id', ''),
            response=response,
        )
    else:  # pragma: no cover
        # Return as generic dict for unknown types
        return {**part, 'type': part_type}


def make_tool_call_part(
    tool_call_id: str,
    name: str,
    arguments: Any,
) -> ToolCallPart:
    """Helper function to create a ToolCallPart."""
    if isinstance(arguments, str):  # pragma: no cover
        with contextlib.suppress(json.JSONDecodeError):
            arguments = json.loads(arguments)
    return ToolCallPart(
        type='tool_call',
        id=tool_call_id,
        name=name,
        arguments=arguments,
    )


def convert_messages_to_semconv(
    messages: list[dict[str, Any]],
    system: str | list[dict[str, Any]] | None = None,
) -> tuple[InputMessages, SystemInstructions]:
    """Convert Anthropic messages format to OTel Gen AI Semantic Convention format.

    Returns a tuple of (input_messages, system_instructions).
    """
    system_instructions: SystemInstructions = _convert_content_part_or_parts(system)

    input_messages: InputMessages = [
        ChatMessage(
            role=msg.get('role') or 'user',
            parts=_convert_content_part_or_parts(msg.get('content')),
        )
        for msg in messages
    ]

    return input_messages, system_instructions


def _to_jsonable(value: Any) -> Any:
    """Turn the SDK models in a server tool result into plain dicts and lists."""
    if isinstance(value, list):
        return [_to_jsonable(item) for item in cast('list[Any]', value)]
    if hasattr(value, 'model_dump'):
        return value.model_dump()
    return value


def convert_response_to_semconv(message: Message | BetaMessage) -> OutputMessage:
    """Convert an Anthropic response message to OTel Gen AI Semantic Convention format."""
    parts: list[MessagePart] = []

    for block in message.content:
        block_type = getattr(block, 'type', None)
        text = getattr(block, 'text', None)
        if isinstance(block, (TextBlock, BetaTextBlock)) and text is not None:
            parts.append(TextPart(type='text', content=text))
        elif isinstance(block, (ToolUseBlock, BetaToolUseBlock)):
            parts.append(
                make_tool_call_part(
                    tool_call_id=block.id,
                    name=block.name,
                    arguments=block.input,
                )
            )
        elif block_type in ('server_tool_use', 'mcp_tool_use'):
            parts.append(
                make_tool_call_part(
                    tool_call_id=getattr(block, 'id', ''),
                    name=getattr(block, 'name', ''),
                    arguments=getattr(block, 'input', None),
                )
            )
        elif isinstance(block_type, str) and block_type.endswith('_tool_result') and hasattr(block, 'tool_use_id'):
            # Results of server-side tools such as `web_search_tool_result` or `web_fetch_tool_result`
            parts.append(
                ToolCallResponsePart(
                    type='tool_call_response',
                    id=getattr(block, 'tool_use_id', ''),
                    response=_to_jsonable(getattr(block, 'content', None)),
                )
            )
        elif hasattr(block, 'type'):  # pragma: no cover
            # Handle other block types generically
            block_dict = block.model_dump() if hasattr(block, 'model_dump') else dict(block)
            parts.append(block_dict)

    # A refused response has no content blocks; the reason is in `stop_details`.
    if refusal_explanation := _refusal_explanation(message):
        parts.append(TextPart(type='text', content=refusal_explanation))

    result = OutputMessage(
        role=message.role,
        parts=parts,
    )
    if message.stop_reason:
        result['finish_reason'] = message.stop_reason

    return result


def _refusal_explanation(message: Any) -> str | None:
    if getattr(message, 'stop_reason', None) != 'refusal':
        return None
    explanation = getattr(getattr(message, 'stop_details', None), 'explanation', None)
    return explanation if isinstance(explanation, str) and explanation else None


class AnthropicMessageStreamState(StreamState):
    _versions: frozenset[NormalizedSemconvVersion] = frozenset({2})

    def __init__(self):
        self._message: Any = None
        self._chunk_count: int = 0
        self._accumulate_event: Callable[..., Any] | None = None
        self._accumulate_kwargs: dict[str, Any] = {}

    def record_chunk(self, chunk: anthropic.types.MessageStreamEvent) -> None:
        if self._accumulate_event is None:
            if type(chunk).__module__.startswith('anthropic.types.beta'):
                from anthropic.lib.streaming._beta_messages import accumulate_event

                self._accumulate_kwargs['request_headers'] = {}
            else:
                from anthropic.lib.streaming._messages import accumulate_event

            self._accumulate_event = accumulate_event
            # Newer SDKs keep partial tool-call JSON outside the message snapshot.
            if 'json_bufs' in signature(accumulate_event).parameters:
                self._accumulate_kwargs['json_bufs'] = {}
        self._message = self._accumulate_event(event=chunk, current_snapshot=self._message, **self._accumulate_kwargs)
        # The AI Gateway writes its cost on `message_delta`, but the SDK only accumulates the known usage fields.
        if (gateway_usage := getattr(getattr(chunk, 'usage', None), 'logfire_ai_gateway', None)) is not None:
            self._message.usage.logfire_ai_gateway = gateway_usage
        if isinstance(getattr(chunk, 'delta', None), (TextDelta, BetaTextDelta)):
            self._chunk_count += 1

    def get_response_data(self) -> Any:
        if self._message is None:
            return {'combined_chunk_content': '', 'chunk_count': 0}
        texts = [
            text
            for block in self._message.content
            if isinstance(block, (TextBlock, BetaTextBlock)) and (text := getattr(block, 'text', None)) is not None
        ]
        return {'combined_chunk_content': ''.join(texts), 'chunk_count': self._chunk_count}

    def get_attributes(self, span_data: dict[str, Any]) -> dict[str, Any]:
        versions = self._versions
        result = dict(**span_data)
        if 1 in versions:
            result['response_data'] = self.get_response_data()
        if 2 in versions and self._message and (self._message.content or _refusal_explanation(self._message)):
            result[OUTPUT_MESSAGES] = [convert_response_to_semconv(self._message)]
        if self._message is not None:
            result[RESPONSE_ID] = self._message.id
            result[RESPONSE_MODEL] = self._message.model
            if self._message.stop_reason:
                result[RESPONSE_FINISH_REASONS] = [self._message.stop_reason]
            result.update(get_anthropic_usage_attributes(self._message, self.base_url))
        return result


def get_anthropic_usage_attributes(response: Any, base_url: str | None = None) -> dict[str, Any]:
    """Extract usage attributes from an Anthropic response object.

    Works for Message and BetaMessage from non-streaming on_response() and from streaming
    accumulation. Returns an empty dict when usage is None.

    base_url is the client's base URL and identifies who actually served the request:
    an AnthropicBedrock client points at `bedrock-runtime.*.amazonaws.com`, so genai_prices
    resolves it to the `aws` provider and prices the Bedrock model ID (plain, cross-region
    inference profile, or full ARN) under Bedrock's prices rather than Anthropic's.
    The pricing always runs off the token counts extracted here rather than the response
    body, because genai_prices' `aws` extractor expects the Bedrock Converse shape
    (`usage.inputTokens`) while AnthropicBedrock returns the Anthropic Messages shape
    (`usage.input_tokens`).
    """
    usage = getattr(response, 'usage', None)
    if usage is None:
        return {}
    cache_read_tokens = usage.cache_read_input_tokens or 0
    cache_write_tokens = usage.cache_creation_input_tokens or 0
    input_tokens = usage.input_tokens + cache_read_tokens + cache_write_tokens
    output_tokens = usage.output_tokens
    # `output_tokens` already includes the thinking tokens, this is only a breakdown.
    reasoning_tokens = getattr(getattr(usage, 'output_tokens_details', None), 'thinking_tokens', None)

    return get_usage_attributes(
        response,
        usage,
        input_tokens,
        output_tokens,
        provider_id='anthropic',
        provider_url=base_url,
        cache_read_tokens=cache_read_tokens,
        cache_write_tokens=cache_write_tokens,
        reasoning_tokens=reasoning_tokens,
    )


@handle_internal_errors
def on_response(
    response: Any,
    span: LogfireSpan,
    *,
    version: NormalizedSemconvVersion | frozenset[NormalizedSemconvVersion] = 2,
    base_url: str | None = None,
) -> None:
    """Updates the span based on the type of response."""
    versions: frozenset[NormalizedSemconvVersion] = version if isinstance(version, frozenset) else frozenset({version})

    if isinstance(response, (Message, BetaMessage)):
        if 1 in versions:
            message: dict[str, Any] = {'role': 'assistant'}
            for block in response.content:
                if block.type == 'text':
                    message['content'] = block.text
                elif block.type == 'tool_use':
                    message.setdefault('tool_calls', []).append(
                        {
                            'id': block.id,
                            'function': {
                                'arguments': block.model_dump_json(include={'input'}),
                                'name': block.name,
                            },
                        }
                    )
            span.set_attribute('response_data', {'message': message, 'usage': response.usage})

        if 2 in versions:
            output_message = convert_response_to_semconv(response)
            span.set_attribute(OUTPUT_MESSAGES, [output_message])

        # Always set scalar semconv attributes
        span.set_attribute(RESPONSE_MODEL, response.model)
        span.set_attribute(RESPONSE_ID, response.id)

        span.set_attributes(get_anthropic_usage_attributes(response, base_url))

        if response.stop_reason:
            span.set_attribute(RESPONSE_FINISH_REASONS, [response.stop_reason])


def is_async_client(
    client: type[anthropic.Anthropic]
    | type[anthropic.AsyncAnthropic]
    | type[AnthropicBedrock]
    | type[AsyncAnthropicBedrock],
):
    """Returns whether or not the `client` class is async."""
    if issubclass(client, (anthropic.Anthropic, AnthropicBedrock)):
        return False
    assert issubclass(client, (anthropic.AsyncAnthropic, AsyncAnthropicBedrock)), (
        f'Expected Anthropic, AsyncAnthropic, AnthropicBedrock or AsyncAnthropicBedrock type, got: {client}'
    )
    return True
