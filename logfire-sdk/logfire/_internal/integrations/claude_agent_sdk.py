from __future__ import annotations

import functools
import threading
from collections.abc import AsyncGenerator, AsyncIterable
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

import anyio
import claude_agent_sdk
from claude_agent_sdk import (
    AssistantMessage,
    HookMatcher,
    ResultMessage,
    SystemMessage,
    TextBlock,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)
from claude_agent_sdk.types import HookContext, SyncHookJSONOutput
from opentelemetry import context as context_api, trace as trace_api

from logfire._internal.integrations.llm_providers.semconv import (
    CONVERSATION_ID,
    ERROR_TYPE,
    INPUT_MESSAGES,
    OPERATION_NAME,
    OUTPUT_MESSAGES,
    PROVIDER_NAME,
    REQUEST_MODEL,
    RESPONSE_FINISH_REASONS,
    RESPONSE_ID,
    RESPONSE_MODEL,
    SYSTEM,
    SYSTEM_INSTRUCTIONS,
    TOOL_CALL_ARGUMENTS,
    TOOL_CALL_ID,
    TOOL_CALL_RESULT,
    TOOL_NAME,
    ChatMessage,
    MessagePart,
    OutputMessage,
    ReasoningPart,
    TextPart,
    ToolCallPart,
    ToolCallResponsePart,
)
from logfire._internal.stack_info import get_user_stack_info
from logfire._internal.utils import handle_internal_errors

if TYPE_CHECKING:
    from logfire._internal.main import Logfire, LogfireSpan

# ---------------------------------------------------------------------------
# Thread-local storage for per-conversation state.
#
# The Claude Agent SDK uses anyio internally, and anyio tasks don't propagate
# contextvars from the parent. This means OTel's context propagation breaks
# for hook callbacks. We use threading.local() as a workaround — storing the
# _ConversationState objects that hooks retrieve. Several conversations can run
# concurrently on one event loop, so hooks find theirs by tool call ID.
# ---------------------------------------------------------------------------
_thread_local = threading.local()


def _get_states() -> list[_ConversationState]:
    return _thread_local.__dict__.setdefault('states', [])


def _set_state(state: _ConversationState) -> None:
    _get_states().append(state)


def _clear_state(state: _ConversationState) -> None:
    states = _get_states()
    if state in states:
        states.remove(state)


def _announcement_waiters() -> list[anyio.Event]:
    """Events of hooks waiting for any conversation on this thread to announce tool calls."""
    return _thread_local.__dict__.setdefault('announcement_waiters', [])


async def _state_for_new_tool(tool_use_id: str) -> _ConversationState | None:
    """The conversation whose assistant message announced `tool_use_id`, waiting until it has been handled.

    The CLI sends the assistant message (containing the `tool_use` block) before it
    invokes the PreToolUse hook, but hooks run in separate anyio tasks, so the hook
    can be scheduled before the main task has applied that message to its state.
    The timeout is a safety valve for tool calls that are never announced.
    """
    states = _get_states()
    if not states:
        return None
    with anyio.move_on_after(states[-1].tool_announcement_timeout):
        while True:
            for state in states:
                if tool_use_id in state.announced_tool_ids:
                    return state
            announced = anyio.Event()
            waiters = _announcement_waiters()
            waiters.append(announced)
            try:
                await announced.wait()
            finally:
                # An announcement clears the list; a timeout or cancellation leaves the Event behind.
                if announced in waiters:
                    waiters.remove(announced)
    # Never announced: guess the newest conversation still running, not one that ended while we waited.
    # This can misattribute the span when conversations overlap, but preserves the tool call span.
    return states[-1] if states else None


def _state_for_running_tool(tool_use_id: str) -> _ConversationState | None:
    return next((state for state in _get_states() if tool_use_id in state.active_tool_spans), None)


# ---------------------------------------------------------------------------
# Utility functions for converting SDK types to semconv part dicts.
# ---------------------------------------------------------------------------


def _content_blocks_to_output_messages(content: Any) -> list[OutputMessage]:
    """Convert SDK content block objects into semconv OutputMessages."""
    parts: list[MessagePart] = []
    if not isinstance(content, list):
        return []

    for block in cast('list[TextBlock | ThinkingBlock | ToolUseBlock | ToolResultBlock | Any]', content):
        if isinstance(block, TextBlock):
            parts.append(TextPart(type='text', content=block.text))
        elif isinstance(block, ThinkingBlock):
            parts.append(ReasoningPart(type='reasoning', content=block.thinking))
        elif isinstance(block, ToolUseBlock):
            part = ToolCallPart(
                type='tool_call',
                id=block.id or '',
                name=block.name or '',
            )
            part['arguments'] = block.input
            parts.append(part)
        elif isinstance(block, ToolResultBlock):
            parts.append(
                ToolCallResponsePart(
                    type='tool_call_response',
                    id=block.tool_use_id or '',
                    response=block.content,
                )
            )
        else:
            parts.append(block)

    msg = OutputMessage(role='assistant', parts=parts)
    return [msg]


def _user_message_to_input_messages(message: UserMessage) -> list[ChatMessage]:
    """Extract the user prompt from a subagent's opening UserMessage."""
    content = getattr(message, 'content', None)
    if isinstance(content, str):
        return [ChatMessage(role='user', parts=[TextPart(type='text', content=content)])] if content else []
    if isinstance(content, list):
        parts: list[MessagePart] = [
            TextPart(type='text', content=block.text)
            for block in cast('list[Any]', content)
            if isinstance(block, TextBlock)
        ]
        if parts:
            return [ChatMessage(role='user', parts=parts)]
    return []


def _clamped_end_time(span: LogfireSpan, end_time: int | None) -> int | None:
    """Use `end_time` only when it falls after `span`'s start time."""
    if end_time is None:
        return None
    start_time = getattr(span._span, 'start_time', None)  # pyright: ignore[reportPrivateUsage]
    if isinstance(start_time, int) and end_time > start_time:
        return end_time
    return None


def _is_background_launch(response: Any) -> bool:
    """Whether an Agent tool returned after launching a subagent in the background."""
    if isinstance(response, dict):
        data = cast('dict[str, Any]', response)
        return data.get('isAsync') is True or data.get('status') == 'async_launched'
    return False


def _extract_usage(usage: Any, *, partial: bool = False) -> dict[str, int]:
    """Extract usage metrics from a Claude usage object or dict.

    Args:
        usage: A usage object or dict from the SDK.
        partial: If True, prefix attribute names with `gen_ai.usage.partial.`
            instead of `gen_ai.usage.`. Used for chat spans where per-message
            usage from the SDK is unreliable.
    """
    if not usage:
        return {}

    def get(key: str) -> Any:
        if isinstance(usage, dict):
            return cast(dict[str, Any], usage).get(key)
        return getattr(usage, key, None)

    def to_int(value: Any) -> int | None:
        try:
            return int(value)
        except (ValueError, TypeError):
            return None

    prefix = 'gen_ai.usage.partial.' if partial else 'gen_ai.usage.'

    result: dict[str, int] = {}

    # input_tokens is the *total* input token count.
    # The Anthropic API's input_tokens only counts uncached tokens,
    # so we sum input + cache_read + cache_creation to get the actual total.
    input_tokens = to_int(get('input_tokens')) or 0
    cache_read = to_int(get('cache_read_input_tokens')) or 0
    cache_creation = to_int(get('cache_creation_input_tokens')) or 0
    total_input = input_tokens + cache_read + cache_creation
    if total_input:
        result[f'{prefix}input_tokens'] = total_input

    if (v := to_int(get('output_tokens'))) is not None:
        result[f'{prefix}output_tokens'] = v

    if cache_read:
        result[f'{prefix}cache_read.input_tokens'] = cache_read
    if cache_creation:
        result[f'{prefix}cache_creation.input_tokens'] = cache_creation

    return result


# ---------------------------------------------------------------------------
# Hook callbacks for tool call tracing.
# ---------------------------------------------------------------------------


async def pre_tool_use_hook(
    input_data: Any,
    tool_use_id: str | None,
    _context: HookContext,
) -> SyncHookJSONOutput:
    """Create a child span when a tool execution starts."""
    if not tool_use_id:
        return {}

    with handle_internal_errors:
        state = await _state_for_new_tool(tool_use_id)
        if state is None:
            return {}

        tool_name = str(input_data.get('tool_name', 'unknown_tool'))
        tool_input = input_data.get('tool_input', {})
        # Close the current chat span so it doesn't overlap with tool execution.
        state.close_chat_span()

        # Temporarily attach root span context so the new span is parented correctly,
        # then immediately detach. We can't keep the context attached because hooks
        # run in different async contexts (anyio tasks) and detaching later would fail.
        otel_span = state.root_span._span  # pyright: ignore[reportPrivateUsage]
        if otel_span is None:  # pragma: no cover
            return {}
        parent_ctx = trace_api.set_span_in_context(otel_span)
        token = context_api.attach(parent_ctx)
        try:
            tool_attributes: dict[str, Any] = {TOOL_NAME: tool_name}
            span = state.logfire.span(
                'execute_tool {gen_ai.tool.name}', _span_name=f'execute_tool {tool_name}', **tool_attributes
            )
            # Replace the code attributes inferred from this hook task's stack with the
            # ones captured at receive_response time; set directly on the OTLP attributes
            # so they stay out of logfire.json_schema like other code attributes.
            # The cast is needed because a TypedDict doesn't satisfy Mapping's value variance.
            span._otlp_attributes.update(cast('dict[str, str | int]', state.code_attrs))  # pyright: ignore[reportPrivateUsage]
            span.set_attributes(
                {
                    OPERATION_NAME: 'execute_tool',
                    TOOL_CALL_ID: tool_use_id,
                    TOOL_CALL_ARGUMENTS: tool_input,
                }
            )
            span._start()  # pyright: ignore[reportPrivateUsage]
            state.active_tool_spans[tool_use_id] = span
        finally:
            context_api.detach(token)

    return {}


async def post_tool_use_hook(
    input_data: Any,
    tool_use_id: str | None,
    _context: HookContext,
) -> SyncHookJSONOutput:
    """End the tool span after successful execution."""
    if not tool_use_id:
        return {}

    with handle_internal_errors:
        state = _state_for_running_tool(tool_use_id)
        if state is None:
            return {}

        # Record that this tool finished; any subagent spawned by it stays open until its
        # result arrives in the message stream so unread blocks of the current turn stay on
        # the same chat span. A background subagent keeps running after the tool returns.
        state.finish_tool(tool_use_id, background=_is_background_launch(input_data.get('tool_response')))

        span = state.active_tool_spans.pop(tool_use_id)
        tool_response = input_data.get('tool_response')
        if tool_response is not None:
            span.set_attribute(TOOL_CALL_RESULT, tool_response)
        span._end()  # pyright: ignore[reportPrivateUsage]

        # Record tool result for the next chat span's input messages
        tool_name = str(input_data.get('tool_name', 'unknown_tool'))
        state.add_tool_result(tool_use_id, tool_name, tool_response if tool_response is not None else '')

    return {}


async def post_tool_use_failure_hook(
    input_data: Any,
    tool_use_id: str | None,
    _context: HookContext,
) -> SyncHookJSONOutput:
    """End the tool span with an error after failed execution."""
    if not tool_use_id:
        return {}

    with handle_internal_errors:
        state = _state_for_running_tool(tool_use_id)
        if state is None:
            return {}

        state.finish_tool(tool_use_id)

        span = state.active_tool_spans.pop(tool_use_id)
        error = str(input_data.get('error', 'Unknown error'))
        span.set_attribute(ERROR_TYPE, error)
        span.set_level('error')
        span._end()  # pyright: ignore[reportPrivateUsage]

        # Record the error as a tool result so the next turn's input is complete.
        tool_name = str(input_data.get('tool_name', 'unknown_tool'))
        state.add_tool_result(tool_use_id, tool_name, error)

    return {}


# ---------------------------------------------------------------------------
# Instrumentation entry point.
# ---------------------------------------------------------------------------


def instrument_claude_agent_sdk(logfire_instance: Logfire) -> AbstractContextManager[None]:
    """Instrument the Claude Agent SDK by monkey-patching ClaudeSDKClient.

    Returns:
        A context manager that will revert the instrumentation when exited.
            This context manager doesn't take into account threads or other concurrency.
            Calling this function will immediately apply the instrumentation
            without waiting for the context manager to be opened,
            i.e. it's not necessary to use this as a context manager.
    """
    cls = claude_agent_sdk.ClaudeSDKClient

    if getattr(cls, '_is_instrumented_by_logfire', False):
        return nullcontext()

    original_init = cls.__init__
    original_query = cls.query
    original_receive_response = cls.receive_response

    cls._is_instrumented_by_logfire = True  # pyright: ignore[reportAttributeAccessIssue]

    logfire_claude = logfire_instance.with_settings(custom_scope_suffix='claude_agent_sdk')

    # --- Patch __init__ ---
    @functools.wraps(original_init)
    def patched_init(self: Any, *args: Any, **kwargs: Any) -> None:
        original_init(self, *args, **kwargs)

        self._logfire_prompt = None

        if self.options:  # pragma: no branch
            _inject_tracing_hooks(self.options)

    cls.__init__ = patched_init

    # --- Patch query ---
    @functools.wraps(original_query)
    async def patched_query(self: Any, *args: Any, **kwargs: Any) -> Any:
        self._logfire_prompt = None
        prompt = args[0] if args else kwargs.get('prompt')

        if isinstance(prompt, str):
            self._logfire_prompt = prompt
        elif prompt is not None and not isinstance(prompt, AsyncIterable):  # pragma: no cover
            self._logfire_prompt = str(prompt)

        return await original_query(self, *args, **kwargs)

    cls.query = patched_query

    # --- Patch receive_response ---
    @functools.wraps(original_receive_response)
    async def patched_receive_response(self: Any) -> AsyncGenerator[Any, None]:
        prompt = getattr(self, '_logfire_prompt', None)
        input_messages: list[ChatMessage] = []
        if prompt:  # pragma: no branch
            input_messages = [ChatMessage(role='user', parts=[TextPart(type='text', content=prompt)])]

        span_data: dict[str, Any] = {
            OPERATION_NAME: 'invoke_agent',
            PROVIDER_NAME: 'anthropic',
            SYSTEM: 'anthropic',
        }
        if input_messages:  # pragma: no branch
            span_data[INPUT_MESSAGES] = input_messages
        if hasattr(self, 'options') and self.options:  # pragma: no branch
            system_prompt = getattr(self.options, 'system_prompt', None)
            if system_prompt:  # pragma: no branch
                text = str(system_prompt)
                span_data[SYSTEM_INSTRUCTIONS] = [TextPart(type='text', content=text)]

        with logfire_claude.span('invoke_agent', **span_data) as root_span:
            state = _ConversationState(
                logfire=logfire_claude,
                root_span=root_span,
                input_messages=input_messages,
                system_instructions=span_data.get(SYSTEM_INSTRUCTIONS),
            )
            _set_state(state)
            # Open the first chat span now — the LLM call starts at query time.
            state.open_chat_span()

            try:
                async for msg in original_receive_response(self):
                    with handle_internal_errors:
                        if isinstance(msg, (AssistantMessage, UserMessage)):
                            parent_tool_use_id = getattr(msg, 'parent_tool_use_id', None)
                            if parent_tool_use_id is None:
                                target: _ConversationState | None = state
                            else:
                                initial = _user_message_to_input_messages(msg) if isinstance(msg, UserMessage) else []
                                target = state.get_or_create_subagent(parent_tool_use_id, initial_messages=initial)
                            if target is not None:
                                if isinstance(msg, AssistantMessage):
                                    target.handle_assistant_message(msg)
                                else:
                                    state.handle_tool_results(msg, target)
                                    target.handle_user_message()
                        elif isinstance(msg, SystemMessage):
                            state.handle_task_message(msg)
                        elif isinstance(msg, ResultMessage):  # pragma: no branch
                            _record_result(root_span, msg)
                            state.set_finish_reason(msg.stop_reason)
                            if state.model:  # pragma: no branch
                                root_span.set_attribute(REQUEST_MODEL, state.model)
                                root_span.set_attribute(RESPONSE_MODEL, state.model)

                    yield msg
            finally:
                state.close()
                _clear_state(state)

    cls.receive_response = patched_receive_response

    @contextmanager
    def uninstrument_context():
        try:
            yield
        finally:
            cls.__init__ = original_init
            cls.query = original_query
            cls.receive_response = original_receive_response
            cls._is_instrumented_by_logfire = False  # pyright: ignore[reportAttributeAccessIssue]

    return uninstrument_context()


def _inject_tracing_hooks(options: Any) -> None:
    """Inject logfire tracing hooks into ClaudeAgentOptions.

    Guards against duplicate injection when the same hooks dict is used by multiple
    ClaudeSDKClient instances, e.g. by reusing an options object or copying it with
    `dataclasses.replace`.
    """
    if not hasattr(options, 'hooks'):
        return

    hooks: dict[str, list[HookMatcher]]
    if options.hooks is None:
        hooks = options.hooks = {}
    else:
        hooks = options.hooks
    with handle_internal_errors:
        for event, hook in (
            ('PreToolUse', pre_tool_use_hook),
            ('PostToolUse', post_tool_use_hook),
            ('PostToolUseFailure', post_tool_use_failure_hook),
        ):
            matcher = HookMatcher(matcher=None, hooks=[hook])
            matchers = hooks.setdefault(event, [])
            # HookMatcher is a dataclass, so this also finds the matcher injected
            # through another options object that shares this hooks dict.
            if matcher not in matchers:
                matchers.insert(0, matcher)


@dataclass
class _EndedTool:
    owner: _ConversationState
    span: LogfireSpan
    background: bool


@dataclass
class _SubagentTracking:
    """Subagent lifecycle shared by the main conversation and all of its subagents."""

    closed: set[str] = field(default_factory=set[str])
    ended_tools: dict[str, _EndedTool] = field(default_factory=lambda: {})
    task_tools: dict[str, str] = field(default_factory=lambda: {})


class _ConversationState:
    """Per-conversation state stored in thread-local during a receive_response iteration.

    Holds everything hooks need: the root span, logfire instance, active tool spans,
    chat span lifecycle, and conversation history. This keeps all mutable state in one
    object instead of scattered across globals and thread-local attributes.
    """

    def __init__(
        self,
        *,
        logfire: Logfire,
        root_span: LogfireSpan,
        input_messages: list[ChatMessage],
        system_instructions: list[TextPart] | None = None,
        defer_chat_span: bool = False,
        tracking: _SubagentTracking | None = None,
        owner: _ConversationState | None = None,
    ) -> None:
        self.logfire = logfire
        self.root_span = root_span
        self.active_tool_spans: dict[str, LogfireSpan] = {}
        self._subagents: dict[str, _ConversationState] = {}
        self._tracking = tracking if tracking is not None else _SubagentTracking()
        self._owner = owner
        self._defer_chat_span = defer_chat_span
        self._pending_chat_start: int | None = None
        self._current_span: LogfireSpan | None = None
        # Running conversation history — each chat span gets the full history as input.
        self._history: list[ChatMessage] = list(input_messages)
        # Track current span's output parts for merging consecutive messages.
        self._current_output_parts: list[MessagePart] = []
        self._system_instructions = system_instructions
        self.model: str | None = None
        # Tool call IDs from assistant messages that have been applied to this state.
        self.announced_tool_ids: set[str] = set()
        self.tool_announcement_timeout = 1.0
        # Code attributes for spans created in hook tasks, whose own stacks have no
        # meaningful user frame (the task is rooted in the event loop, so the first
        # non-library frame varies with how the process was started, if one exists
        # at all). Capture the user's frame here, where it's still on the stack.
        self.code_attrs = get_user_stack_info()

    def _find_subagent(self, tool_use_id: str) -> _ConversationState | None:
        if tool_use_id in self._subagents:
            return self._subagents[tool_use_id]
        for subagent in self._subagents.values():
            found = subagent._find_subagent(tool_use_id)
            if found is not None:
                return found
        return None

    def _find_tool_owner(self, tool_use_id: str) -> _ConversationState | None:
        if tool_use_id in self.active_tool_spans:
            return self
        for subagent in self._subagents.values():
            owner = subagent._find_tool_owner(tool_use_id)
            if owner is not None:
                return owner
        return None

    def get_or_create_subagent(
        self,
        parent_tool_use_id: str,
        *,
        initial_messages: list[ChatMessage],
    ) -> _ConversationState | None:
        """Return the subagent state for `parent_tool_use_id`, creating it on first message.

        Returns `None` if that subagent has already finished.
        """
        if parent_tool_use_id in self._tracking.closed:
            return None
        existing = self._find_subagent(parent_tool_use_id)
        if existing is not None:
            return existing

        owner = self._find_tool_owner(parent_tool_use_id)
        ended = self._tracking.ended_tools.get(parent_tool_use_id)
        if owner is not None:
            root_span = owner.active_tool_spans[parent_tool_use_id]
        elif ended is not None:
            # The hook ran before the consumer read these messages, or the subagent runs in the background.
            owner = ended.owner
            root_span = ended.span
        else:
            owner = self
            root_span = self.root_span

        subagent = _ConversationState(
            logfire=self.logfire,
            root_span=root_span,
            input_messages=initial_messages,
            defer_chat_span=True,
            tracking=self._tracking,
            owner=owner,
        )
        owner._subagents[parent_tool_use_id] = subagent
        _set_state(subagent)
        return subagent

    def finish_tool(self, tool_use_id: str, *, background: bool = False) -> None:
        """Record that a tool's post hook ran.

        Hooks run independently of message consumption, so the consumer may not
        have read the subagent's messages yet. The subagent is finally closed
        when the consumer reaches the tool result in the ordered message stream.
        """
        tracking = self._tracking
        if tool_use_id in tracking.closed:
            self.close_subagent(tool_use_id)
            return
        previous = tracking.ended_tools.get(tool_use_id)
        background = background or (previous is not None and previous.background)
        tracking.ended_tools[tool_use_id] = _EndedTool(self, self.active_tool_spans[tool_use_id], background)

    def close_subagent(self, tool_use_id: str, *, end_time: int | None = None) -> None:
        """Close and unregister the subagent spawned by `tool_use_id`, if any."""
        subagent = self._subagents.pop(tool_use_id, None)
        if subagent is not None:
            self._tracking.closed.add(tool_use_id)
            ended = self._tracking.ended_tools.pop(tool_use_id, None)
            if ended is not None and not ended.background:
                tool_end = getattr(ended.span._span, 'end_time', None)  # pyright: ignore[reportPrivateUsage]
                if isinstance(tool_end, int):  # pragma: no branch
                    end_time = tool_end
            subagent.close(end_time=end_time)
            _clear_state(subagent)

    def _finish_subagent(self, tool_use_id: str) -> None:
        """Close a subagent at the end of its messages, including one whose messages never arrived."""
        tracking = self._tracking
        tracking.closed.add(tool_use_id)
        subagent = self._find_subagent(tool_use_id)
        if subagent is not None:
            cast('_ConversationState', subagent._owner).close_subagent(tool_use_id)
        else:
            tracking.ended_tools.pop(tool_use_id, None)

    def handle_tool_results(self, message: UserMessage, target: _ConversationState) -> None:
        """End subagents when their results appear in the parent conversation's message stream."""
        content = message.content
        if not isinstance(content, list):
            return
        results = [block for block in content if isinstance(block, ToolResultBlock)]
        background_result = len(results) == 1 and _is_background_launch(getattr(message, 'tool_use_result', None))
        for block in results:
            tool_use_id = block.tool_use_id
            ended = self._tracking.ended_tools.get(tool_use_id)
            if ended is not None and ended.background:
                continue
            if background_result:
                # The message can be consumed before the post hook itself has run.
                owner = self._find_tool_owner(tool_use_id) or target
                span = owner.active_tool_spans.get(tool_use_id, owner.root_span)
                self._tracking.ended_tools[tool_use_id] = _EndedTool(owner, span, True)
                continue
            self._finish_subagent(tool_use_id)

    def handle_task_message(self, message: SystemMessage) -> None:
        """End background subagents when their task completes, fails, or stops."""
        data = message.data
        task_id = data.get('task_id')
        if not isinstance(task_id, str):
            return
        tracking = self._tracking
        tool_use_id = data.get('tool_use_id')
        if isinstance(tool_use_id, str):
            tracking.task_tools[task_id] = tool_use_id
        else:
            tool_use_id = tracking.task_tools.get(task_id)

        patch = data.get('patch')
        terminal = message.subtype == 'task_notification' or (
            message.subtype == 'task_updated'
            and isinstance(patch, dict)
            and cast('dict[str, Any]', patch).get('status') in ('completed', 'failed', 'stopped', 'killed')
        )
        if terminal and isinstance(tool_use_id, str):
            ended = tracking.ended_tools.get(tool_use_id)
            if ended is not None and ended.background:
                self._finish_subagent(tool_use_id)

    def add_tool_result(self, tool_use_id: str, tool_name: str, result: Any) -> None:
        """Record a tool result to include in the next chat span's input messages."""
        msg = ChatMessage(
            role='tool',
            parts=[ToolCallResponsePart(type='tool_call_response', id=tool_use_id, name=tool_name, response=result)],
        )
        self._history.append(msg)
        if self._current_span is not None and not self._current_output_parts:
            self._current_span.set_attribute(INPUT_MESSAGES, list(self._history))

    def open_chat_span(self, *, start_time: int | None = None) -> None:
        """Open a new chat span — call when the LLM starts processing."""
        self.close_chat_span()

        span_data: dict[str, Any] = {
            OPERATION_NAME: 'chat',
            PROVIDER_NAME: 'anthropic',
            SYSTEM: 'anthropic',
        }
        if self._history:
            span_data[INPUT_MESSAGES] = list(self._history)
        if self._system_instructions:
            span_data[SYSTEM_INSTRUCTIONS] = self._system_instructions

        otel_span = self.root_span._span  # pyright: ignore[reportPrivateUsage]
        if otel_span is None:  # pragma: no cover
            return
        token = context_api.attach(trace_api.set_span_in_context(otel_span))
        try:
            self._current_span = self.logfire.span('chat', **span_data)
            # Start without entering context — chat spans don't need to be on the
            # context stack, and this allows close_chat_span() to be called safely
            # from hooks running in different async contexts.
            self._current_span._start(start_time=start_time)  # pyright: ignore[reportPrivateUsage]
        finally:
            context_api.detach(token)
        self._current_output_parts = []

    def close_chat_span(self, *, end_time: int | None = None) -> None:
        """Close the current chat span without opening a new one.

        Safe to call from hooks (different async contexts) because chat spans
        are never entered into the OTel context stack.
        """
        if self._current_span is not None:
            if self._current_output_parts:  # pragma: no branch
                self._history.append(ChatMessage(role='assistant', parts=list(self._current_output_parts)))
            self._current_span._end(end_time=_clamped_end_time(self._current_span, end_time))  # pyright: ignore[reportPrivateUsage]
            self._current_span = None
            self._current_output_parts = []

    def handle_user_message(self) -> None:
        """Handle UserMessage: open a new chat span for the next LLM call."""
        if self._defer_chat_span:
            self.close_chat_span()
            if self._pending_chat_start is None:
                self._pending_chat_start = self.logfire.config.advanced.ns_timestamp_generator()
            return
        # The CLI sends each result of parallel tool calls in its own UserMessage,
        # all before the single LLM call that follows them.
        if self._current_span is not None and not self._current_output_parts:
            self._current_span.set_attribute(INPUT_MESSAGES, list(self._history))
            return
        self.open_chat_span()

    def handle_assistant_message(self, message: AssistantMessage) -> None:
        """Handle AssistantMessage: add output and usage to the current chat span."""
        content = getattr(message, 'content', [])

        new_tool_ids = {block.id for block in content if isinstance(block, ToolUseBlock)}
        if new_tool_ids:
            self.announced_tool_ids.update(new_tool_ids)
            # Wake any PreToolUse hooks waiting for these tool calls.
            waiters = _announcement_waiters()
            for event in waiters:
                event.set()
            waiters.clear()

        if self._current_span is None and self._defer_chat_span:
            self.open_chat_span(start_time=self._pending_chat_start)
            self._pending_chat_start = None

        if self._current_span is None:  # pragma: no cover
            return

        output_messages = _content_blocks_to_output_messages(content)
        new_parts = output_messages[0]['parts'] if output_messages else []

        self._current_output_parts.extend(new_parts)
        self._current_span.set_attribute(
            OUTPUT_MESSAGES, [OutputMessage(role='assistant', parts=self._current_output_parts)]
        )

        model = getattr(message, 'model', None)
        if model:  # pragma: no branch
            self.model = model
            self._current_span.set_attribute(REQUEST_MODEL, model)
            self._current_span.set_attribute(RESPONSE_MODEL, model)
            # Update span name to include model.
            self._current_span.message = f'chat {model}'
            self._current_span.update_name(f'chat {model}')  # pyright: ignore[reportAttributeAccessIssue,reportUnknownMemberType]

        message_id = getattr(message, 'message_id', None)
        if message_id:  # pragma: no branch
            self._current_span.set_attribute(RESPONSE_ID, message_id)

        self.set_finish_reason(getattr(message, 'stop_reason', None))

        usage = getattr(message, 'usage', None)
        if usage:  # pragma: no branch
            self._current_span.set_attributes(_extract_usage(usage, partial=True))

        error = getattr(message, 'error', None)
        if error:  # pragma: no cover
            self._current_span.set_attribute(ERROR_TYPE, str(error))
            self._current_span.set_level('error')

    def set_finish_reason(self, stop_reason: str | None) -> None:
        """Record the stop reason on the current chat span.

        The CLI streams assistant messages with a null `stop_reason`;
        the final one is only reported on the ResultMessage.
        """
        if stop_reason and self._current_span is not None:
            self._current_span.set_attribute(RESPONSE_FINISH_REASONS, [stop_reason])

    def close(self, *, end_time: int | None = None) -> None:
        """Close subagents, chat span, and any orphaned tool spans."""
        for tool_use_id in list(self._subagents):
            self.close_subagent(tool_use_id, end_time=end_time)
        for tool_use_id, ended in list(self._tracking.ended_tools.items()):
            if ended.owner is self:
                self._tracking.closed.add(tool_use_id)
                del self._tracking.ended_tools[tool_use_id]
        self.close_chat_span(end_time=end_time)
        for span in self.active_tool_spans.values():
            span._end(end_time=_clamped_end_time(span, end_time))  # pyright: ignore[reportPrivateUsage]
        self.active_tool_spans.clear()


def _record_result(span: LogfireSpan, msg: ResultMessage) -> None:
    """Record ResultMessage data onto the root span."""
    attrs: dict[str, Any] = {}

    if hasattr(msg, 'usage') and msg.usage:  # pragma: no branch
        attrs.update(_extract_usage(msg.usage))

    if hasattr(msg, 'total_cost_usd') and msg.total_cost_usd is not None:  # pragma: no branch
        attrs['operation.cost'] = float(msg.total_cost_usd)

    session_id = getattr(msg, 'session_id', None)
    if session_id is not None:  # pragma: no branch
        attrs[CONVERSATION_ID] = session_id

    for attr in ('num_turns', 'duration_ms'):
        if (value := getattr(msg, attr, None)) is not None:  # pragma: no branch
            attrs[attr] = value

    is_error = getattr(msg, 'is_error', None)
    if is_error:
        attrs[ERROR_TYPE] = _result_error_type(msg)

    span.set_attributes(attrs)

    if is_error:
        span.set_level('error')


def _result_error_type(msg: ResultMessage) -> str:
    """Describe why a ResultMessage is an error: its subtype, else the HTTP status of the failed API call."""
    subtype = getattr(msg, 'subtype', None)
    if subtype and subtype != 'success':
        return str(subtype)
    api_error_status = getattr(msg, 'api_error_status', None)
    if api_error_status is not None:
        return str(api_error_status)
    return 'error'
