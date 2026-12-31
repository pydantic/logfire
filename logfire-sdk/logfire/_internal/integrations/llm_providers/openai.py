from __future__ import annotations

import contextlib
import json
from typing import TYPE_CHECKING, Any, cast

import openai
from openai._legacy_response import LegacyAPIResponse
from openai.lib.streaming.responses import ResponseStreamState
from openai.types.chat.chat_completion import ChatCompletion
from openai.types.chat.chat_completion_chunk import ChatCompletionChunk
from openai.types.chat.chat_completion_message import ChatCompletionMessage
from openai.types.chat.chat_completion_message_function_tool_call import ChatCompletionMessageFunctionToolCall
from openai.types.completion import Completion
from openai.types.create_embedding_response import CreateEmbeddingResponse
from openai.types.images_response import ImagesResponse
from openai.types.responses import Response
from opentelemetry.trace import get_current_span

from logfire import LogfireSpan

from ...utils import handle_internal_errors, log_internal_error
from .semconv import (
    INPUT_MESSAGES,
    OPERATION_NAME,
    OUTPUT_MESSAGES,
    REQUEST_CHOICE_COUNT,
    REQUEST_FREQUENCY_PENALTY,
    REQUEST_MAX_TOKENS,
    REQUEST_MODEL,
    REQUEST_PRESENCE_PENALTY,
    REQUEST_SEED,
    REQUEST_STOP_SEQUENCES,
    REQUEST_TEMPERATURE,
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
    OutputMessages,
    ReasoningPart,
    Role,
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
    from openai._models import FinalRequestOptions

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
    elif (max_completion_tokens := json_data.get('max_completion_tokens')) is not None:
        span_data[REQUEST_MAX_TOKENS] = max_completion_tokens
    elif (max_output_tokens := json_data.get('max_output_tokens')) is not None:
        span_data[REQUEST_MAX_TOKENS] = max_output_tokens

    if (temperature := json_data.get('temperature')) is not None:
        span_data[REQUEST_TEMPERATURE] = temperature

    if (top_p := json_data.get('top_p')) is not None:
        span_data[REQUEST_TOP_P] = top_p

    if (stop := json_data.get('stop')) is not None:
        if isinstance(stop, str):
            span_data[REQUEST_STOP_SEQUENCES] = json.dumps([stop])
        else:
            span_data[REQUEST_STOP_SEQUENCES] = json.dumps(stop)

    if (seed := json_data.get('seed')) is not None:
        span_data[REQUEST_SEED] = seed

    if (frequency_penalty := json_data.get('frequency_penalty')) is not None:
        span_data[REQUEST_FREQUENCY_PENALTY] = frequency_penalty

    if (presence_penalty := json_data.get('presence_penalty')) is not None:
        span_data[REQUEST_PRESENCE_PENALTY] = presence_penalty

    if (tools := json_data.get('tools')) is not None:
        span_data[TOOL_DEFINITIONS] = json.dumps(_without_credentials(tools))


def _extract_choice_count(json_data: dict[str, Any], span_data: dict[str, Any]) -> None:
    if (n := json_data.get('n')) is not None and n != 1:
        span_data[REQUEST_CHOICE_COUNT] = n


def _without_credentials(
    value: Any, *, keep_authorization: bool = False, in_mcp_tool: bool = False, in_hosted_tool: bool = False
) -> Any:
    """Copy request data for telemetry, omitting hosted tool credentials without changing the request."""
    if isinstance(value, (list, tuple)):
        value = cast('list[Any] | tuple[Any, ...]', value)
        items = [
            _without_credentials(
                item, keep_authorization=keep_authorization, in_mcp_tool=in_mcp_tool, in_hosted_tool=in_hosted_tool
            )
            for item in value
        ]
        return items if any(new is not old for new, old in zip(items, value)) else value
    if not isinstance(value, dict):
        return value

    value = cast('dict[str, Any]', value)
    in_mcp_tool = in_mcp_tool or value.get('type') == 'mcp'
    in_hosted_tool = in_hosted_tool or in_mcp_tool or value.get('type') in ('code_interpreter', 'shell')
    removed = ('headers',) if keep_authorization else ('authorization', 'headers')
    if not in_mcp_tool:
        removed = ()
    result = {
        key: _without_credentials(
            item, keep_authorization=keep_authorization, in_mcp_tool=in_mcp_tool, in_hosted_tool=in_hosted_tool
        )
        for key, item in value.items()
        if key not in removed
    }
    network_policy = result.get('network_policy')
    if in_hosted_tool and isinstance(network_policy, dict) and 'domain_secrets' in network_policy:
        network_policy = cast('dict[str, Any]', network_policy)
        result['network_policy'] = {key: item for key, item in network_policy.items() if key != 'domain_secrets'}
    if len(result) == len(value) and all(result[key] is item for key, item in value.items()):
        return value
    return result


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
    """Returns the endpoint config for OpenAI depending on the url."""
    versions: frozenset[NormalizedSemconvVersion] = version if isinstance(version, frozenset) else frozenset({version})
    url = options.url

    raw_json_data = options.json_data
    if not isinstance(raw_json_data, dict):  # pragma: no cover
        # Ensure that `{request_data[model]!r}` doesn't raise an error, just a warning about `model` missing.
        raw_json_data = {}
    json_data = cast('dict[str, Any]', raw_json_data)
    model = json_data.get('model')
    # Legacy request fields and semantic input messages scrub nested authorization keys into markers.
    # Neutral MCP header names can still escape, so remove those from the telemetry copy.
    json_data = cast(
        'dict[str, Any]',
        _without_credentials(json_data, keep_authorization=True, in_hosted_tool=url.startswith('/containers')),
    )
    if 1 in versions and (tools := json_data.get('tools')) is not None:
        safe_tools = _without_credentials(tools)
        if safe_tools is not tools:
            json_data = {**json_data, 'tools': safe_tools}
    request_data = json_data if 1 in versions else {'model': model}

    def common_attrs(operation: str = '') -> dict[str, Any]:
        attrs: dict[str, Any] = {
            'request_data': request_data,
            **provider_attrs('openai'),
        }
        if model:
            attrs[REQUEST_MODEL] = model
        if operation:
            attrs[OPERATION_NAME] = operation
        _extract_request_parameters(json_data, attrs)
        return attrs

    if url == '/chat/completions':
        if is_current_agent_span('Chat completion with {gen_ai.request.model!r}'):
            return EndpointConfig(message_template='', span_data={})

        span_data = common_attrs('chat')
        _extract_choice_count(json_data, span_data)

        if 2 in versions:
            # Convert messages to semantic convention format
            messages: list[dict[str, Any]] = json_data.get('messages', [])
            if messages:
                input_messages = convert_chat_completions_to_semconv(messages)
                span_data[INPUT_MESSAGES] = input_messages

        return EndpointConfig(
            message_template='Chat Completion with {request_data[model]!r}',
            span_data=span_data,
            stream_state_cls=_versioned_stream_cls(OpenaiChatCompletionStreamState, versions),
        )
    elif url == '/responses':
        if is_current_agent_span('Responses API', 'Responses API with {gen_ai.request.model!r}'):
            return EndpointConfig(message_template='', span_data={})

        stream = json_data.get('stream', False)
        span_data = {**common_attrs('chat'), 'request_data': {'model': model, 'stream': stream}}
        if 1 in versions:
            span_data['events'] = inputs_to_events(json_data.get('input'), json_data.get('instructions'))

        if 2 in versions:
            # Convert inputs to semantic convention format
            input_messages_resp, system_instructions = convert_responses_inputs_to_semconv(
                json_data.get('input'), json_data.get('instructions')
            )
            if input_messages_resp:
                span_data[INPUT_MESSAGES] = input_messages_resp
            if system_instructions:
                span_data[SYSTEM_INSTRUCTIONS] = system_instructions

        return EndpointConfig(
            message_template='Responses API with {gen_ai.request.model!r}',
            span_data=span_data,
            stream_state_cls=_versioned_stream_cls(OpenaiResponsesStreamState, versions),
        )
    elif url == '/completions':
        span_data = common_attrs('text_completion')
        _extract_choice_count(json_data, span_data)
        if 2 in versions:
            prompt_messages = convert_completions_prompt_to_semconv(json_data.get('prompt'))
            if prompt_messages:
                span_data[INPUT_MESSAGES] = prompt_messages
        return EndpointConfig(
            message_template='Completion with {request_data[model]!r}',
            span_data=span_data,
            stream_state_cls=_versioned_stream_cls(OpenaiCompletionStreamState, versions),
        )
    elif url == '/embeddings':
        return EndpointConfig(
            message_template='Embedding Creation with {request_data[model]!r}',
            span_data=common_attrs('embeddings'),
        )
    elif url == '/images/generations':
        return EndpointConfig(
            message_template='Image Generation with {request_data[model]!r}',
            span_data=common_attrs('image_generation'),
        )
    else:
        return EndpointConfig(
            message_template='OpenAI API call to {url!r}',
            span_data={'url': url, **common_attrs()},
        )


def _chat_reasoning_part(message: dict[str, Any]) -> ReasoningPart | None:
    for field in ('reasoning', 'reasoning_content'):
        reasoning = message.get(field)
        if isinstance(reasoning, str) and reasoning:
            return ReasoningPart(type='reasoning', content=reasoning)
    return None


def convert_chat_completions_to_semconv(
    messages: list[dict[str, Any]],
) -> InputMessages:
    """Convert OpenAI Chat Completions API messages format to OTel Gen AI Semantic Convention format.

    Returns input_messages.

    Note: For OpenAI Chat Completions API, system messages are part of the chat history
    and should be recorded in gen_ai.input.messages, not gen_ai.system_instructions.
    system_instructions is only used for dedicated instruction parameters (which don't
    exist for chat completions).
    """
    input_messages: InputMessages = []

    for msg in messages:
        role: Role = msg.get('role') or 'user'
        content = msg.get('content')
        tool_call_id = msg.get('tool_call_id')
        tool_calls = msg.get('tool_calls')

        # Build parts based on message type
        parts: list[MessagePart] = []

        if role == 'tool' and tool_call_id:  # pragma: no cover
            # Tool messages: content is the tool response
            parts.append(
                ToolCallResponsePart(
                    type='tool_call_response',
                    id=tool_call_id,
                    response=content,
                )
            )
        else:
            if role == 'assistant' and (reasoning_part := _chat_reasoning_part(msg)) is not None:
                parts.append(reasoning_part)

            # Add content parts
            if content is not None:
                parts.extend(_convert_content_part_or_parts(content))

            # Add tool call parts (for assistant messages with tool calls)
            if tool_calls:  # pragma: no cover
                for tc in tool_calls:
                    if tc.get('type') == 'custom':
                        # Custom tools take a free-form `input` string instead of JSON `arguments`.
                        custom = tc.get('custom', {})
                        parts.append(
                            ToolCallPart(
                                type='tool_call',
                                id=tc.get('id', ''),
                                name=custom.get('name', ''),
                                arguments=custom.get('input'),
                            )
                        )
                        continue
                    function = tc.get('function', {})
                    parts.append(
                        make_tool_call_part(
                            tool_call_id=tc.get('id', ''),
                            name=function.get('name', ''),
                            arguments=function.get('arguments'),
                        )
                    )

            # The legacy `function_call` field has no call id, as on the output side.
            if function_call := msg.get('function_call'):
                parts.append(
                    make_tool_call_part(
                        tool_call_id='',
                        name=function_call.get('name', ''),
                        arguments=function_call.get('arguments'),
                    )
                )

        # Build message structure
        message: ChatMessage = {
            'role': role,
            'parts': parts,
        }
        if name := msg.get('name'):  # pragma: no cover
            message['name'] = name

        # All messages (including system) go to input_messages since they're part of chat history
        input_messages.append(message)

    return input_messages


def _convert_content_part_or_parts(content: object) -> list[MessagePart]:
    if not content:
        return []

    if isinstance(content, list):
        return [_convert_content_part(part) for part in cast(list[Any], content)]
    else:
        return [_convert_content_part(content)]


def _convert_tool_output(output: Any) -> Any:
    """Convert a list of content parts returned by a tool (text, images, files) to semconv parts."""
    if isinstance(output, list):
        return [_convert_content_part(part) for part in cast('list[Any]', output)]
    return output


def _convert_content_part(part: object) -> MessagePart:
    """Convert a single content part to semconv format."""
    if not isinstance(part, dict):  # pragma: no cover
        return TextPart(type='text', content=str(part))

    part = cast('dict[str, Any]', part)
    part_type = part.get('type', 'unknown')
    if part_type in ('text', 'output_text', 'input_text'):
        return TextPart(type='text', content=part.get('text', ''))
    elif part_type == 'refusal':
        return TextPart(type='text', content=part.get('refusal', ''))
    elif part_type in ('image_url', 'input_image'):
        if uri := _media_part_uri(part, 'image_url'):
            return UriPart(type='uri', uri=uri, modality='image')
        if data := part.get('file_data'):
            return BlobPart(type='blob', content=data, modality='image')
        if file_id := _media_part_file_id(part):
            return FilePart(type='file', file_id=file_id, modality='image')
    elif part_type == 'input_audio':  # pragma: no cover
        return BlobPart(
            type='blob',
            content=part.get('input_audio', {}).get('data', ''),
            modality='audio',
        )
    elif part_type == 'input_file':
        if uri := _media_part_uri(part, 'file_url'):
            return UriPart(type='uri', uri=uri, modality='document')
        if data := part.get('file_data'):
            return BlobPart(type='blob', content=data, modality='document')
        if file_id := _media_part_file_id(part):
            return FilePart(type='file', file_id=file_id, modality='document')
    else:  # pragma: no cover
        # Return as generic dict for unknown types
        return {**part, 'type': part_type}

    return {**part, 'type': part_type}


def _media_part_uri(part: dict[str, Any], url_key: str) -> str:
    value = part.get(url_key)
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        value = cast('dict[str, Any]', value)
        url = value.get('url')
        if isinstance(url, str):
            return url
    return ''


def _media_part_file_id(part: dict[str, Any]) -> str:
    file_id = part.get('file_id')
    return file_id if isinstance(file_id, str) else ''


def convert_completions_prompt_to_semconv(prompt: str | list[Any] | None) -> InputMessages:
    """Convert a legacy Completions API prompt to OTel Gen AI Semantic Convention input messages."""
    prompts: list[Any] = [prompt] if isinstance(prompt, str) else prompt if isinstance(prompt, list) else []
    return [
        ChatMessage(role='user', parts=[TextPart(type='text', content=text)])
        for text in prompts
        if isinstance(text, str)
    ]


def convert_responses_inputs_to_semconv(
    inputs: str | list[dict[str, Any]] | None, instructions: str | None
) -> tuple[InputMessages, SystemInstructions]:
    """Convert Responses API inputs to OTel Gen AI Semantic Convention format."""
    input_messages: InputMessages = []
    system_instructions: SystemInstructions = _convert_content_part_or_parts(instructions)
    if inputs:
        if isinstance(inputs, str):
            input_messages.append(ChatMessage(role='user', parts=[TextPart(type='text', content=inputs)]))
        else:
            for inp in inputs:
                role, typ, content = inp.get('role', 'user'), inp.get('type'), inp.get('content')
                if typ in (None, 'message') and content:
                    parts: list[MessagePart] = _convert_content_part_or_parts(content)
                    input_messages.append(ChatMessage(role=role, parts=parts))
                elif typ == 'reasoning':
                    if reasoning_parts := _reasoning_parts(inp):
                        input_messages.append(ChatMessage(role='assistant', parts=reasoning_parts))
                elif typ == 'function_call':
                    input_messages.append(
                        ChatMessage(
                            role='assistant',
                            parts=[
                                make_tool_call_part(
                                    tool_call_id=inp.get('call_id', ''),
                                    name=inp.get('name', ''),
                                    arguments=inp.get('arguments'),
                                )
                            ],
                        )
                    )
                elif typ == 'custom_tool_call':
                    input_messages.append(ChatMessage(role='assistant', parts=[_custom_tool_call_part(inp)]))
                elif typ in ('computer_call', 'apply_patch_call', 'shell_call'):
                    input_messages.append(ChatMessage(role='assistant', parts=[_responses_tool_call_part(inp, typ)]))
                elif typ in (
                    'function_call_output',
                    'custom_tool_call_output',
                    'computer_call_output',
                    'apply_patch_call_output',
                    'shell_call_output',
                ):
                    response = (
                        _convert_tool_output(inp.get('output'))
                        if typ in ('function_call_output', 'custom_tool_call_output')
                        else inp.get('output')
                    )
                    msg: ChatMessage = {
                        'role': 'tool',
                        'parts': [
                            ToolCallResponsePart(
                                type='tool_call_response',
                                id=inp.get('call_id', ''),
                                response=response,
                            )
                        ],
                    }
                    if 'name' in inp:  # pragma: no cover - optional field
                        msg['name'] = inp['name']
                    input_messages.append(msg)
    return input_messages, system_instructions


def is_current_agent_span(*span_names: str):
    current_span = get_current_span()
    return (
        current_span.is_recording()
        and (instrumentation_scope := getattr(current_span, 'instrumentation_scope', None))
        and instrumentation_scope.name == 'logfire.openai_agents'
        and getattr(current_span, 'name', None) in span_names
    )


def convert_openai_response_to_semconv(
    message: ChatCompletionMessage,
    finish_reason: str | None = None,
) -> OutputMessage:
    """Convert an OpenAI ChatCompletionMessage to OTel Gen AI Semantic Convention format."""
    parts: list[MessagePart] = []
    if (reasoning_part := _chat_reasoning_part(message.model_extra or {})) is not None:
        parts.append(reasoning_part)
    parts.extend(_convert_content_part_or_parts(message.content))

    # A refused request carries its text in `refusal` and leaves `content` empty.
    if refusal := getattr(message, 'refusal', None):
        parts.append(TextPart(type='text', content=refusal))

    # An audio response leaves `content` empty: the audio is a blob part, like `input_audio`.
    # Its transcript is not a part of the message, so it is not recorded as a text part.
    if (audio := getattr(message, 'audio', None)) and audio.data:
        parts.append(BlobPart(type='blob', content=audio.data, modality='audio'))

    if message.tool_calls:  # pragma: no cover
        for tc in message.tool_calls:
            if isinstance(tc, ChatCompletionMessageFunctionToolCall):  # pragma: no cover
                parts.append(
                    make_tool_call_part(
                        tool_call_id=tc.id,
                        name=tc.function.name,
                        arguments=tc.function.arguments,
                    )
                )
            elif tc.type == 'custom':
                # A custom tool takes a free-form `input` string instead of JSON `arguments`, so it is not parsed.
                parts.append(
                    ToolCallPart(
                        type='tool_call',
                        id=tc.id,
                        name=tc.custom.name,
                        arguments=tc.custom.input,
                    )
                )

    # The legacy `function_call` field has no call id.
    if function_call := getattr(message, 'function_call', None):
        parts.append(
            make_tool_call_part(
                tool_call_id='',
                name=function_call.name,
                arguments=function_call.arguments,
            )
        )

    result: OutputMessage = {
        'role': message.role,
        'parts': parts,
    }
    if finish_reason:
        result['finish_reason'] = finish_reason

    return result


def _is_responses_caller_tool_call(out: Any, completed_shell_call_ids: set[str]) -> bool:
    typ = getattr(out, 'type', None)
    if typ in ('function_call', 'custom_tool_call', 'computer_call', 'apply_patch_call'):
        return True
    if typ == 'shell_call':
        # A shell_call executed in a hosted OpenAI container (either paired with
        # a shell_call_output item in the same response or configured with a
        # container_reference environment) does not wait on the caller.
        env_type = getattr(getattr(out, 'environment', None), 'type', None)
        call_id = getattr(out, 'call_id', None)
        if env_type == 'container_reference' or (isinstance(call_id, str) and call_id in completed_shell_call_ids):
            return False
        return True
    return False


def responses_finish_reasons(response: Any) -> list[str]:
    """Derive `gen_ai.response.finish_reasons` from a Responses API response, which has no `finish_reason` field.

    The values match the chat completions ones: `stop`, `tool_calls`, `length` and `content_filter`.
    """
    status = getattr(response, 'status', None)
    if status == 'completed':
        completed_shell_call_ids = {
            call_id
            for out in response.output
            if getattr(out, 'type', None) == 'shell_call_output'
            and isinstance(call_id := getattr(out, 'call_id', None), str)
        }
        has_tool_call = any(_is_responses_caller_tool_call(out, completed_shell_call_ids) for out in response.output)
        return ['tool_calls' if has_tool_call else 'stop']
    if status == 'incomplete':
        reason = getattr(getattr(response, 'incomplete_details', None), 'reason', None)
        return ['length' if reason == 'max_output_tokens' else reason] if reason else []
    return []


def _reasoning_parts(item: dict[str, Any]) -> list[MessagePart]:
    """Reasoning summary (or raw reasoning text) of a Responses `reasoning` item, one part per entry."""
    parts: list[MessagePart] = []
    entries = cast('list[Any]', item.get('summary') or []) + cast('list[Any]', item.get('content') or [])
    for entry in entries:
        if isinstance(entry, dict) and (text := cast('dict[str, Any]', entry).get('text')):
            parts.append(ReasoningPart(type='reasoning', content=text))
    return parts


def convert_responses_outputs_to_semconv(response: Response) -> OutputMessages:
    """Convert Responses API outputs to OTel Gen AI Semantic Convention format."""
    output_messages: OutputMessages = []
    # Reasoning comes before the message or tool call it led to, so it joins that assistant message.
    pending_reasoning: list[MessagePart] = []
    for out in response.output:
        out_dict = out.model_dump()
        typ = out_dict.get('type')
        content = out_dict.get('content')

        if typ == 'reasoning':
            pending_reasoning.extend(_reasoning_parts(out_dict))
        elif typ in (None, 'message') and content:
            output_messages.append(
                OutputMessage(
                    role='assistant',
                    parts=[*pending_reasoning, *_convert_content_part_or_parts(content)],
                )
            )
            pending_reasoning = []
        elif typ == 'function_call':  # pragma: no cover - outputs are typically 'message' type
            output_messages.append(
                OutputMessage(
                    role='assistant',
                    parts=[
                        *pending_reasoning,
                        make_tool_call_part(
                            tool_call_id=out_dict.get('call_id', ''),
                            name=out_dict.get('name', ''),
                            arguments=out_dict.get('arguments'),
                        ),
                    ],
                )
            )
            pending_reasoning = []
        elif typ == 'custom_tool_call':
            output_messages.append(
                OutputMessage(
                    role='assistant',
                    parts=[*pending_reasoning, _custom_tool_call_part(out_dict)],
                )
            )
            pending_reasoning = []
        elif typ in ('computer_call', 'apply_patch_call', 'shell_call'):
            output_messages.append(
                OutputMessage(
                    role='assistant',
                    parts=[*pending_reasoning, _responses_tool_call_part(out_dict, typ)],
                )
            )
            pending_reasoning = []
    if pending_reasoning:
        output_messages.append(OutputMessage(role='assistant', parts=pending_reasoning))
    # The semantic conventions require a `finish_reason` on every output message.
    # A response has one for all its output items, as `gen_ai.response.finish_reasons` records.
    if finish_reasons := responses_finish_reasons(response):
        for message in output_messages:
            message['finish_reason'] = finish_reasons[0]
    return output_messages


def _responses_tool_call_part(item: dict[str, Any], item_type: str) -> ToolCallPart:
    """Convert a Responses API built-in tool call (`computer_call`, `apply_patch_call`, `shell_call`) item."""
    if item_type == 'computer_call':
        name = 'computer'
        arguments = item.get('action') if item.get('action') is not None else item.get('actions')
    elif item_type == 'apply_patch_call':
        name = 'apply_patch'
        arguments = item.get('operation')
    else:
        name = 'shell'
        arguments = item.get('action')
    return ToolCallPart(
        type='tool_call',
        id=item.get('call_id', ''),
        name=name,
        arguments=arguments,
    )


def _custom_tool_call_part(item: dict[str, Any]) -> ToolCallPart:
    """Convert a Responses API `custom_tool_call` item to a tool call part.

    A custom tool takes a free-form `input` string instead of JSON `arguments`, so it is not parsed.
    """
    return ToolCallPart(
        type='tool_call',
        id=item.get('call_id', ''),
        name=item.get('name', ''),
        arguments=item.get('input'),
    )


def make_tool_call_part(
    tool_call_id: str,
    name: str,
    arguments: Any,
) -> ToolCallPart:
    """Helper function to create a ToolCallPart."""
    if isinstance(arguments, str):
        with contextlib.suppress(json.JSONDecodeError):
            arguments = json.loads(arguments)
    return ToolCallPart(
        type='tool_call',
        id=tool_call_id,
        name=name,
        arguments=arguments,
    )


def content_from_completions(chunk: Completion | None) -> str | None:
    if chunk and chunk.choices:
        return chunk.choices[0].text
    return None  # pragma: no cover


class OpenaiCompletionStreamState(StreamState):
    _versions: frozenset[NormalizedSemconvVersion] = frozenset({2})

    def __init__(self):
        self._content: list[str] = []

    def record_chunk(self, chunk: Completion) -> None:
        content = content_from_completions(chunk)
        if content:
            self._content.append(content)

    def get_response_data(self) -> Any:
        return {'combined_chunk_content': ''.join(self._content), 'chunk_count': len(self._content)}

    def get_attributes(self, span_data: dict[str, Any]) -> dict[str, Any]:
        versions = self._versions
        result = dict(**span_data)
        if 1 in versions:
            result['response_data'] = self.get_response_data()
        if 2 in versions:
            combined_content = ''.join(self._content)
            if combined_content:
                result[OUTPUT_MESSAGES] = [
                    {
                        'role': 'assistant',
                        'parts': [{'type': 'text', 'content': combined_content}],
                    }
                ]
        return result


class OpenaiResponsesStreamState(StreamState):
    _versions: frozenset[NormalizedSemconvVersion] = frozenset({2})

    def __init__(self):
        self._state = ResponseStreamState(input_tools=openai.omit, text_format=openai.omit)
        self._incomplete_or_failed_response: Response | None = None

    def record_chunk(self, chunk: Any) -> None:
        # ResponseStreamState only keeps the final response from `response.completed`, but a stream
        # can also end with `response.incomplete` (e.g. when `max_output_tokens` is reached) or `response.failed`.
        # Take that response from the events returned here, where newer SDKs fill in a missing `output`,
        # and skip it if `output` is still missing.
        for event in self._state.handle_event(chunk):
            if (event.type == 'response.incomplete' or event.type == 'response.failed') and (
                getattr(event.response, 'output', None) is not None
            ):
                self._incomplete_or_failed_response = event.response

    def get_response_data(self) -> Any:
        response = self._state._completed_response  # pyright: ignore[reportPrivateUsage]

        return response or self._incomplete_or_failed_response

    def get_attributes(self, span_data: dict[str, Any]) -> dict[str, Any]:
        versions = self._versions
        response = self.get_response_data()
        if response:
            if 2 in versions:
                output_messages = convert_responses_outputs_to_semconv(response)
                span_data[OUTPUT_MESSAGES] = output_messages
            if 1 in versions:
                span_data['events'] = (span_data.get('events') or []) + responses_output_events(response)
            response_id = getattr(response, 'id', None)
            if isinstance(response_id, str):
                span_data[RESPONSE_ID] = response_id
            response_model = getattr(response, 'model', None)
            if isinstance(response_model, str):
                span_data[RESPONSE_MODEL] = response_model
            if finish_reasons := responses_finish_reasons(response):
                span_data[RESPONSE_FINISH_REASONS] = finish_reasons
            span_data.update(get_openai_usage_attributes(response, self.base_url))
        return span_data


try:
    # ChatCompletionStreamState only exists in openai>=1.40.0
    from openai.lib.streaming.chat._completions import ChatCompletionStreamState

    class OpenaiChatCompletionStreamState(StreamState):
        _versions: frozenset[NormalizedSemconvVersion] = frozenset({2})

        def __init__(self):
            self._stream_state = ChatCompletionStreamState()

        def record_chunk(self, chunk: ChatCompletionChunk) -> None:
            if getattr(chunk, 'object', None) == '':
                return
            try:
                self._stream_state.handle_chunk(chunk)
            except Exception:
                pass

        def get_response_data(self) -> Any:
            try:
                final_completion = self._stream_state.current_completion_snapshot
            except AssertionError:
                # AssertionError is raised when there is no completion snapshot
                # Return empty content to show an empty Assistant response in the UI
                return {'combined_chunk_content': '', 'chunk_count': 0}
            if final_completion.choices:
                message = final_completion.choices[0].message
                message.role = 'assistant'
            else:
                message = None
            return {'message': message, 'usage': final_completion.usage}

        def get_attributes(self, span_data: dict[str, Any]) -> dict[str, Any]:
            versions = self._versions
            result = dict(**span_data)
            if 1 in versions:
                result['response_data'] = self.get_response_data()
            if 2 in versions:
                try:
                    final_completion = self._stream_state.current_completion_snapshot
                except AssertionError:
                    pass
                else:
                    output_messages: OutputMessages = []
                    for choice in final_completion.choices:
                        output_messages.append(convert_openai_response_to_semconv(choice.message, choice.finish_reason))
                    if output_messages:
                        result[OUTPUT_MESSAGES] = output_messages
            try:
                final_completion = self._stream_state.current_completion_snapshot
            except AssertionError:
                pass
            else:
                result[RESPONSE_ID] = final_completion.id
                if final_completion.model:  # pragma: no branch
                    result[RESPONSE_MODEL] = final_completion.model
                finish_reasons = [choice.finish_reason for choice in final_completion.choices if choice.finish_reason]
                if finish_reasons:
                    result[RESPONSE_FINISH_REASONS] = finish_reasons
                result.update(get_openai_usage_attributes(final_completion, self.base_url))
            return result

except ImportError:  # pragma: no cover
    OpenaiChatCompletionStreamState = OpenaiCompletionStreamState  # pyright: ignore[reportAssignmentType]


def get_openai_usage_attributes(response: Any, base_url: str | None = None) -> dict[str, Any]:
    """Extract usage attributes from any OpenAI response object.

    Works for ChatCompletion, Response, CreateEmbeddingResponse —
    both from non-streaming on_response() and streaming get_attributes().
    Returns an empty dict when usage is None.
    """
    usage = getattr(response, 'usage', None)
    if usage is None:
        return {}
    input_tokens = getattr(usage, 'prompt_tokens', getattr(usage, 'input_tokens', None))
    output_tokens = getattr(usage, 'completion_tokens', getattr(usage, 'output_tokens', None))
    if isinstance(response, Response):
        api_flavor = 'responses'
    elif isinstance(response, CreateEmbeddingResponse):
        api_flavor = 'embeddings'
    else:
        api_flavor = 'chat'
    # Chat completions report cached prompt tokens under `prompt_tokens_details`, the Responses API
    # under `input_tokens_details`. Cache reads are `cached_tokens` and cache writes `cache_write_tokens`.
    details = getattr(usage, 'prompt_tokens_details', None) or getattr(usage, 'input_tokens_details', None)
    output_details = getattr(usage, 'completion_tokens_details', None) or getattr(usage, 'output_tokens_details', None)
    return get_usage_attributes(
        response,
        usage,
        input_tokens,
        output_tokens,
        provider_id='openai',
        api_flavor=api_flavor,
        provider_url=base_url,
        cache_read_tokens=getattr(details, 'cached_tokens', None),
        cache_write_tokens=getattr(details, 'cache_write_tokens', None),
        reasoning_tokens=getattr(output_details, 'reasoning_tokens', None),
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

    if isinstance(response, LegacyAPIResponse):  # pragma: no cover
        on_response(response.parse(), span, version=versions, base_url=base_url)
        return

    if isinstance(response_model := getattr(response, 'model', None), str):
        span.set_attribute(RESPONSE_MODEL, response_model)

    response_id = getattr(response, 'id', None)
    if isinstance(response_id, str):
        span.set_attribute(RESPONSE_ID, response_id)

    usage = getattr(response, 'usage', None)
    span.set_attributes(get_openai_usage_attributes(response, base_url))

    if isinstance(response, ChatCompletion) and response.choices:
        if 1 in versions:
            span.set_attribute(
                'response_data',
                {'message': response.choices[0].message, 'usage': usage},
            )
        if 2 in versions:
            output_messages: OutputMessages = []
            for choice in response.choices:
                output_messages.append(convert_openai_response_to_semconv(choice.message, choice.finish_reason))
            span.set_attribute(OUTPUT_MESSAGES, output_messages)
        finish_reasons: list[str] = []
        for choice in response.choices:
            if choice.finish_reason:  # pragma: no branch
                finish_reasons.append(choice.finish_reason)
        if finish_reasons:  # pragma: no branch
            span.set_attribute(RESPONSE_FINISH_REASONS, finish_reasons)
    elif isinstance(response, Completion) and response.choices:
        first_choice = response.choices[0]
        if 1 in versions:
            span.set_attribute(
                'response_data',
                {'finish_reason': first_choice.finish_reason, 'text': first_choice.text, 'usage': usage},
            )
        if 2 in versions:
            output_messages_completion: list[dict[str, Any]] = []
            for choice in response.choices:
                output_messages_completion.append(
                    {
                        'role': 'assistant',
                        'parts': [{'type': 'text', 'content': choice.text}],
                        'finish_reason': choice.finish_reason,
                    }
                )
            span.set_attribute(OUTPUT_MESSAGES, output_messages_completion)
        finish_reasons_completion: list[str] = []
        for choice in response.choices:
            if choice.finish_reason:  # pragma: no branch
                finish_reasons_completion.append(choice.finish_reason)
        if finish_reasons_completion:  # pragma: no branch
            span.set_attribute(RESPONSE_FINISH_REASONS, finish_reasons_completion)
    elif isinstance(response, CreateEmbeddingResponse):
        if 1 in versions:
            span.set_attribute('response_data', {'usage': usage})
    elif isinstance(response, ImagesResponse):
        if 1 in versions:
            span.set_attribute('response_data', {'images': response.data})
    elif isinstance(response, Response):  # pragma: no branch
        if finish_reasons := responses_finish_reasons(response):
            span.set_attribute(RESPONSE_FINISH_REASONS, finish_reasons)
        if 2 in versions:
            response_output_messages: OutputMessages = convert_responses_outputs_to_semconv(response)
            span.set_attribute(OUTPUT_MESSAGES, response_output_messages)
        if 1 in versions:
            try:
                events = json.loads(span.attributes['events'])  # pyright: ignore[reportArgumentType]
            except Exception:
                pass
            else:
                events += responses_output_events(response)
                span.set_attribute('events', events)


def is_async_client(client: type[openai.OpenAI] | type[openai.AsyncOpenAI]):
    """Returns whether or not the `client` class is async."""
    if issubclass(client, openai.OpenAI):
        return False
    assert issubclass(client, openai.AsyncOpenAI), f'Expected OpenAI or AsyncOpenAI type, got: {client}'
    return True


@handle_internal_errors
def inputs_to_events(inputs: str | list[dict[str, Any]] | None, instructions: str | None):
    """Generate dictionaries in the style of OTel events from the inputs and instructions to the Responses API.

    Note: This function is kept for backward compatibility with openai_agents integration.
    """
    events: list[dict[str, Any]] = []
    tool_call_id_to_name: dict[str, str] = {}
    if instructions:
        events += [
            {
                'event.name': 'gen_ai.system.message',
                'content': instructions,
                'role': 'system',
            }
        ]
    if inputs:
        if isinstance(inputs, str):
            inputs = [{'role': 'user', 'content': inputs}]
        for inp in inputs:
            events += input_to_events(inp, tool_call_id_to_name)
    return events


@handle_internal_errors
def responses_output_events(response: Response):
    """Generate dictionaries in the style of OTel events from the outputs of the Responses API.

    Note: This function is kept for backward compatibility with openai_agents integration.
    """
    events: list[dict[str, Any]] = []
    for out in response.output:
        for message in input_to_events(
            out.model_dump(),
            # Outputs don't have tool call responses, so this isn't needed.
            tool_call_id_to_name={},
        ):
            events.append({**message, 'role': 'assistant'})
    return events


def input_to_events(inp: dict[str, Any], tool_call_id_to_name: dict[str, str]):
    """Generate dictionaries in the style of OTel events from one input to the Responses API.

    `tool_call_id_to_name` is a mapping from tool call IDs to function names.
    It's populated when the input is a tool call and used later to
    provide the function name in the event for tool call responses.

    Note: This function is kept for backward compatibility with openai_agents integration.
    """
    try:
        events: list[dict[str, Any]] = []
        role: str | None = inp.get('role')
        typ = inp.get('type')
        content = inp.get('content')
        if role and typ in (None, 'message') and content:
            event_name = f'gen_ai.{role}.message'
            if isinstance(content, str):
                events.append({'event.name': event_name, 'content': content, 'role': role})
            else:
                for content_item in content:
                    if event := _content_part_to_event(content_item, event_name, role):
                        events.append(event)
                    else:
                        events.append(unknown_event(content_item))  # pragma: no cover
        elif typ == 'function_call':
            tool_call_id_to_name[inp['call_id']] = inp['name']
            events.append(
                {
                    'event.name': 'gen_ai.assistant.message',
                    'role': 'assistant',
                    'tool_calls': [
                        {
                            'id': inp['call_id'],
                            'type': 'function',
                            'function': {'name': inp['name'], 'arguments': inp['arguments']},
                        },
                    ],
                }
            )
        elif typ in ('computer_call', 'apply_patch_call', 'shell_call'):
            part = _responses_tool_call_part(inp, typ)
            call_id = part.get('id', '')
            name = part.get('name', '')
            if call_id:
                tool_call_id_to_name[call_id] = name
            arguments = part.get('arguments')
            events.append(
                {
                    'event.name': 'gen_ai.assistant.message',
                    'role': 'assistant',
                    'tool_calls': [
                        {
                            'id': call_id,
                            'type': 'function',
                            'function': {
                                'name': name,
                                'arguments': arguments if isinstance(arguments, str) else json.dumps(arguments),
                            },
                        },
                    ],
                }
            )
        elif typ in (
            'function_call_output',
            'computer_call_output',
            'apply_patch_call_output',
            'shell_call_output',
        ):
            call_id = inp.get('call_id', '')
            default_name = 'unknown' if typ == 'function_call_output' else typ.removesuffix('_call_output')
            events.append(
                {
                    'event.name': 'gen_ai.tool.message',
                    'role': 'tool',
                    'id': call_id,
                    'content': inp.get('output'),
                    'name': tool_call_id_to_name.get(call_id, inp.get('name', default_name)),
                }
            )
        else:
            events.append(unknown_event(inp))
        return events
    except Exception:  # pragma: no cover
        log_internal_error()
        return [unknown_event(inp)]


def unknown_event(inp: dict[str, Any]):
    return {
        'event.name': 'gen_ai.unknown',
        'role': inp.get('role') or 'unknown',
        'content': f'{inp.get("type")}\n\nSee JSON for details',
        'data': inp,
    }


def _content_part_to_event(content_item: Any, event_name: str, role: str) -> dict[str, Any] | None:
    if not isinstance(content_item, dict):  # pragma: no cover
        return None

    content_item = cast('dict[str, Any]', content_item)
    content_type = content_item.get('type')
    if content_type in ('output_text', 'input_text'):
        return {'event.name': event_name, 'content': content_item.get('text', ''), 'role': role}
    if content_type in ('image_url', 'input_image'):
        if uri := _media_part_uri(content_item, 'image_url'):
            return {'event.name': event_name, 'content': uri, 'role': role}
        if content_item.get('file_data') is not None:
            return {'event.name': event_name, 'content': '[file_data]', 'role': role}
        if file_id := _media_part_file_id(content_item):
            return {'event.name': event_name, 'content': file_id, 'role': role}
    if content_type == 'input_file':
        if uri := _media_part_uri(content_item, 'file_url'):
            return {'event.name': event_name, 'content': uri, 'role': role}
        if file_id := _media_part_file_id(content_item):
            return {'event.name': event_name, 'content': file_id, 'role': role}
        if isinstance(filename := content_item.get('filename'), str):
            return {'event.name': event_name, 'content': filename, 'role': role}
        if content_item.get('file_data') is not None:
            return {'event.name': event_name, 'content': '[file_data]', 'role': role}
        return {'event.name': event_name, 'content': '[file]', 'role': role}
    return None
