# pyright: reportPrivateUsage=false
"""Tests for Claude Agent SDK instrumentation.

Unit tests for helper functions (content block conversion, usage extraction,
hook functions, hook injection) plus cassette-based integration tests that
replay recorded sessions through the real SubprocessCLITransport.

Recording cassettes (requires a real `claude` CLI with valid credentials):
    uv run pytest tests/otel_integrations/test_claude_agent_sdk.py --record-claude-cassettes

Replaying (default, no real CLI needed):
    uv run pytest tests/otel_integrations/test_claude_agent_sdk.py
"""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import stat
from collections.abc import AsyncIterator, Callable
from contextlib import suppress
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import anyio
import pydantic
import pytest
from inline_snapshot import snapshot

import logfire
from logfire._internal.utils import get_version
from logfire.testing import TestExporter

if get_version(pydantic.__version__) < get_version('2.11'):
    pytest.skip('Claude Agent SDK requires Pydantic 2.11 or higher', allow_module_level=True)

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    HookMatcher,
    ResultMessage,
    SystemMessage,
    TextBlock,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)
from claude_agent_sdk.types import HookContext, HookEvent

from logfire._internal.integrations.claude_agent_sdk import (
    _announcement_waiters,
    _clear_state,
    _content_blocks_to_output_messages,
    _ConversationState,
    _extract_usage,
    _get_states,
    _inject_tracing_hooks,
    _record_result,
    _set_state,
    _user_message_to_input_messages,
    post_tool_use_failure_hook,
    post_tool_use_hook,
    pre_tool_use_hook,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

FAKE_CLAUDE = Path(__file__).parent / 'fake_claude.py'
CASSETTES_DIR = Path(__file__).parent / 'cassettes' / 'test_claude_agent_sdk'

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _reset_instrumentation():
    """Instrument and reset SDK class patching between tests."""
    with logfire.instrument_claude_agent_sdk():
        yield


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _close_sdk_streams(client: ClaudeSDKClient) -> None:
    """Close streams the SDK neglects to close, preventing ResourceWarning on GC.

    The SDK's Query.close() doesn't close its internal MemoryObject streams,
    and SubprocessCLITransport.close() doesn't close stdout. Close them
    explicitly before disconnect() sets _query/_transport to None.
    """
    query = client._query
    if query is not None:
        # Closing a query may use the streams, so that has to be done first.
        with suppress(Exception):
            await query.close()
        with suppress(Exception):
            await query._message_send.aclose()
        with suppress(Exception):
            await query._message_receive.aclose()
        # Disconnecting the client tries to close the query again if it's not None, and it can't.
        client._query = None
    transport = client._transport
    if transport is not None:
        stdout = getattr(transport, '_stdout_stream', None)
        if stdout is not None:
            with suppress(Exception):
                await stdout.aclose()


def _make_client(
    cassette_name: str,
    *,
    monkeypatch: pytest.MonkeyPatch,
    system_prompt: str = 'Be helpful',
    record: bool = False,
) -> ClaudeSDKClient:
    """Create a ClaudeSDKClient backed by a cassette file.

    In replay mode (default), uses fake_claude.py to replay a recorded session.
    In record mode, uses fake_claude.py as a proxy to the real claude CLI,
    recording the session to the cassette file.
    """
    cassette_path = CASSETTES_DIR / cassette_name

    if not record and not cassette_path.exists():
        raise FileNotFoundError(
            f'Cassette not found: {cassette_path}\n'
            f'Record it with: uv run pytest {__file__} --record-claude-cassettes -k <test_name>'
        )

    # Ensure fake_claude.py is executable
    fake_claude_path = str(FAKE_CLAUDE)
    st = os.stat(fake_claude_path)
    if not (st.st_mode & stat.S_IEXEC):
        os.chmod(fake_claude_path, st.st_mode | stat.S_IEXEC)

    monkeypatch.setenv('CASSETTE_PATH', str(cassette_path))

    if record:
        real_claude = shutil.which('claude')
        if not real_claude:
            pytest.skip('Real claude CLI not found on PATH; cannot record cassette')
        monkeypatch.setenv('CASSETTE_MODE', 'record')
        monkeypatch.setenv('REAL_CLAUDE_PATH', real_claude)
    else:
        monkeypatch.setenv('CASSETTE_MODE', 'replay')
        monkeypatch.delenv('REAL_CLAUDE_PATH', raising=False)

    monkeypatch.setenv('CLAUDE_AGENT_SDK_SKIP_VERSION_CHECK', '1')

    return ClaudeSDKClient(
        options=ClaudeAgentOptions(
            system_prompt=system_prompt,
            cli_path=fake_claude_path,
        ),
    )


# ---------------------------------------------------------------------------
# Utility function tests (pure unit tests, no SDK dependency).
# ---------------------------------------------------------------------------


def test_content_blocks_to_output_messages() -> None:
    # Non-list returns empty
    assert _content_blocks_to_output_messages('just a string') == []

    # TextBlock
    assert _content_blocks_to_output_messages([TextBlock(text='hello world')]) == [
        {'role': 'assistant', 'parts': [{'type': 'text', 'content': 'hello world'}]}
    ]

    # ThinkingBlock → ReasoningPart
    assert _content_blocks_to_output_messages([ThinkingBlock(thinking='let me think...', signature='sig123')]) == [
        {'role': 'assistant', 'parts': [{'type': 'reasoning', 'content': 'let me think...'}]}
    ]

    # ToolUseBlock
    assert _content_blocks_to_output_messages([ToolUseBlock(id='tool_1', name='Bash', input={'command': 'ls'})]) == [
        {
            'role': 'assistant',
            'parts': [{'type': 'tool_call', 'id': 'tool_1', 'name': 'Bash', 'arguments': {'command': 'ls'}}],
        }
    ]

    # ToolResultBlock — content passed through directly
    assert _content_blocks_to_output_messages([ToolResultBlock(tool_use_id='tool_1', content='output text')]) == [
        {'role': 'assistant', 'parts': [{'type': 'tool_call_response', 'id': 'tool_1', 'response': 'output text'}]}
    ]

    # Unknown block type passes through
    block = Mock()
    result = _content_blocks_to_output_messages([block])
    assert len(result) == 1
    assert result[0]['parts'][0] is block


class TestExtractUsage:
    def test_extract_usage(self) -> None:
        usage = {
            'input_tokens': 100,
            'output_tokens': 50,
            'cache_read_input_tokens': 20,
            'cache_creation_input_tokens': 10,
        }
        result = _extract_usage(usage)
        # input_tokens is the total: 100 + 20 + 10 = 130
        assert result['gen_ai.usage.input_tokens'] == 130
        assert result['gen_ai.usage.output_tokens'] == 50
        assert result['gen_ai.usage.cache_read.input_tokens'] == 20
        assert result['gen_ai.usage.cache_creation.input_tokens'] == 10

    def test_extract_empty(self) -> None:
        assert _extract_usage(None) == {}
        assert _extract_usage({}) == {}

    def test_only_cache_read(self) -> None:
        result = _extract_usage({'input_tokens': 50, 'cache_read_input_tokens': 10})
        assert result['gen_ai.usage.input_tokens'] == 60  # total: 50 + 10
        assert result['gen_ai.usage.cache_read.input_tokens'] == 10

    def test_only_cache_create(self) -> None:
        result = _extract_usage({'output_tokens': 30, 'cache_creation_input_tokens': 5})
        assert result['gen_ai.usage.input_tokens'] == 5  # total: 0 + 0 + 5
        assert result['gen_ai.usage.output_tokens'] == 30
        assert result['gen_ai.usage.cache_creation.input_tokens'] == 5

    def test_non_dict_usage(self) -> None:
        class UsageObj:
            input_tokens = 100
            output_tokens = 50
            cache_read_input_tokens = None
            cache_creation_input_tokens = None

        result = _extract_usage(UsageObj())
        assert result == {'gen_ai.usage.input_tokens': 100, 'gen_ai.usage.output_tokens': 50}

    def test_partial_usage(self) -> None:
        result = _extract_usage({'input_tokens': 100, 'output_tokens': 50}, partial=True)
        assert result == {'gen_ai.usage.partial.input_tokens': 100, 'gen_ai.usage.partial.output_tokens': 50}
        assert 'gen_ai.usage.input_tokens' not in result

    def test_invalid_token_values(self) -> None:
        result = _extract_usage({'input_tokens': 'not_a_number', 'output_tokens': None})
        assert result == {}


# ---------------------------------------------------------------------------
# Hook function tests (direct calls, no transport needed).
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_tool_use_hooks(exporter: TestExporter) -> None:
    """Test pre/post tool use hooks create proper child spans."""
    logfire_instance = logfire.DEFAULT_LOGFIRE_INSTANCE.with_settings(custom_scope_suffix='claude_agent_sdk')

    with logfire_instance.span('root') as root_span:
        state = _ConversationState(logfire=logfire_instance, root_span=root_span, input_messages=[])
        # Normally the assistant message carrying the tool_use blocks announces the IDs
        # before the CLI invokes the PreToolUse hooks; do the same here so the hooks
        # don't wait for an announcement that never comes.
        state.announced_tool_ids.update({'tool_1', 'tool_no_resp', 'tool_2'})
        _set_state(state)
        try:
            # Successful tool call
            await pre_tool_use_hook(
                {'tool_name': 'Bash', 'tool_input': {'command': 'ls'}, 'tool_use_id': 'tool_1'},
                'tool_1',
                {'signal': None},
            )
            await post_tool_use_hook(
                {
                    'tool_name': 'Bash',
                    'tool_input': {'command': 'ls'},
                    'tool_response': 'file1.txt',
                    'tool_use_id': 'tool_1',
                },
                'tool_1',
                {'signal': None},
            )
            # Successful tool call with no tool_response
            await pre_tool_use_hook(
                {'tool_name': 'Read', 'tool_input': {'path': '/tmp'}, 'tool_use_id': 'tool_no_resp'},
                'tool_no_resp',
                {'signal': None},
            )
            await post_tool_use_hook(
                {'tool_name': 'Read', 'tool_input': {'path': '/tmp'}, 'tool_use_id': 'tool_no_resp'},
                'tool_no_resp',
                {'signal': None},
            )
            # Failed tool call
            await pre_tool_use_hook(
                {'tool_name': 'Write', 'tool_input': {'path': '/tmp/test'}, 'tool_use_id': 'tool_2'},
                'tool_2',
                {'signal': None},
            )
            await post_tool_use_failure_hook(
                {
                    'tool_name': 'Write',
                    'tool_input': {'path': '/tmp/test'},
                    'error': 'Permission denied',
                    'tool_use_id': 'tool_2',
                },
                'tool_2',
                {'signal': None},
            )
        finally:
            _clear_state(state)

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'execute_tool Bash',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 3000000000,
                'attributes': {
                    'code.filepath': 'test_claude_agent_sdk.py',
                    'code.function': 'test_tool_use_hooks',
                    'code.lineno': 123,
                    'logfire.msg_template': 'execute_tool {gen_ai.tool.name}',
                    'logfire.msg': 'execute_tool Bash',
                    'gen_ai.operation.name': 'execute_tool',
                    'gen_ai.tool.name': 'Bash',
                    'gen_ai.tool.call.id': 'tool_1',
                    'gen_ai.tool.call.arguments': {'command': 'ls'},
                    'logfire.span_type': 'span',
                    'gen_ai.tool.call.result': 'file1.txt',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'gen_ai.operation.name': {},
                            'gen_ai.tool.name': {},
                            'gen_ai.tool.call.id': {},
                            'gen_ai.tool.call.arguments': {'type': 'object'},
                            'gen_ai.tool.call.result': {},
                        },
                    },
                },
            },
            {
                'name': 'execute_tool Read',
                'context': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 4000000000,
                'end_time': 5000000000,
                'attributes': {
                    'code.filepath': 'test_claude_agent_sdk.py',
                    'code.function': 'test_tool_use_hooks',
                    'code.lineno': 123,
                    'logfire.msg_template': 'execute_tool {gen_ai.tool.name}',
                    'logfire.msg': 'execute_tool Read',
                    'gen_ai.operation.name': 'execute_tool',
                    'gen_ai.tool.name': 'Read',
                    'gen_ai.tool.call.id': 'tool_no_resp',
                    'gen_ai.tool.call.arguments': {'path': '/tmp'},
                    'logfire.span_type': 'span',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'gen_ai.operation.name': {},
                            'gen_ai.tool.name': {},
                            'gen_ai.tool.call.id': {},
                            'gen_ai.tool.call.arguments': {'type': 'object'},
                        },
                    },
                },
            },
            {
                'name': 'execute_tool Write',
                'context': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 6000000000,
                'end_time': 7000000000,
                'attributes': {
                    'code.filepath': 'test_claude_agent_sdk.py',
                    'code.function': 'test_tool_use_hooks',
                    'code.lineno': 123,
                    'logfire.msg_template': 'execute_tool {gen_ai.tool.name}',
                    'logfire.msg': 'execute_tool Write',
                    'gen_ai.operation.name': 'execute_tool',
                    'gen_ai.tool.name': 'Write',
                    'gen_ai.tool.call.id': 'tool_2',
                    'gen_ai.tool.call.arguments': {'path': '/tmp/test'},
                    'logfire.span_type': 'span',
                    'error.type': 'Permission denied',
                    'logfire.level_num': 17,
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'gen_ai.operation.name': {},
                            'gen_ai.tool.name': {},
                            'gen_ai.tool.call.id': {},
                            'gen_ai.tool.call.arguments': {'type': 'object'},
                            'error.type': {},
                        },
                    },
                },
            },
            {
                'name': 'root',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 8000000000,
                'attributes': {
                    'code.filepath': 'test_claude_agent_sdk.py',
                    'code.function': 'test_tool_use_hooks',
                    'code.lineno': 123,
                    'logfire.msg_template': 'root',
                    'logfire.msg': 'root',
                    'logfire.span_type': 'span',
                },
            },
        ]
    )


@pytest.mark.anyio
async def test_clear_orphaned_tool_spans(exporter: TestExporter) -> None:
    """state.close() ends and removes any orphaned tool spans."""
    logfire_instance = logfire.DEFAULT_LOGFIRE_INSTANCE.with_settings(custom_scope_suffix='claude_agent_sdk')

    with logfire_instance.span('root') as root_span:
        state = _ConversationState(logfire=logfire_instance, root_span=root_span, input_messages=[])
        state.announced_tool_ids.add('orphan_1')
        _set_state(state)
        try:
            # Start a tool span but never call post_tool_use_hook
            await pre_tool_use_hook(
                {'tool_name': 'OrphanTool', 'tool_input': {}, 'tool_use_id': 'orphan_1'},
                'orphan_1',
                {'signal': None},
            )
            assert 'orphan_1' in state.active_tool_spans
            state.close()
            assert 'orphan_1' not in state.active_tool_spans
            assert len(state.active_tool_spans) == 0
        finally:
            _clear_state(state)

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'execute_tool OrphanTool',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 3000000000,
                'attributes': {
                    'code.filepath': 'test_claude_agent_sdk.py',
                    'code.function': 'test_clear_orphaned_tool_spans',
                    'code.lineno': 123,
                    'logfire.msg_template': 'execute_tool {gen_ai.tool.name}',
                    'logfire.msg': 'execute_tool OrphanTool',
                    'gen_ai.operation.name': 'execute_tool',
                    'gen_ai.tool.name': 'OrphanTool',
                    'gen_ai.tool.call.id': 'orphan_1',
                    'gen_ai.tool.call.arguments': {},
                    'logfire.span_type': 'span',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'gen_ai.operation.name': {},
                            'gen_ai.tool.name': {},
                            'gen_ai.tool.call.id': {},
                            'gen_ai.tool.call.arguments': {'type': 'object'},
                        },
                    },
                },
            },
            {
                'name': 'root',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 4000000000,
                'attributes': {
                    'code.filepath': 'test_claude_agent_sdk.py',
                    'code.function': 'test_clear_orphaned_tool_spans',
                    'code.lineno': 123,
                    'logfire.msg_template': 'root',
                    'logfire.msg': 'root',
                    'logfire.span_type': 'span',
                },
            },
        ]
    )


@pytest.mark.anyio
@pytest.mark.parametrize('tool_name', ['Bash', '{tool_name}', '{missing!r:>20}', 'unmatched {'])
async def test_tool_name_is_data(exporter: TestExporter, tool_name: str) -> None:
    logfire_instance = logfire.DEFAULT_LOGFIRE_INSTANCE.with_settings(custom_scope_suffix='claude_agent_sdk')

    with logfire_instance.span('root') as root_span:
        state = _ConversationState(logfire=logfire_instance, root_span=root_span, input_messages=[])
        state.announced_tool_ids.add('tool_1')
        _set_state(state)
        try:
            await pre_tool_use_hook(
                {'tool_name': tool_name, 'tool_input': {}, 'tool_use_id': 'tool_1'}, 'tool_1', {'signal': None}
            )
            state.close()
        finally:
            _clear_state(state)

    [tool_span, _root] = exporter.exported_spans_as_dict()
    assert tool_span['name'] == f'execute_tool {tool_name}'
    attributes = tool_span['attributes']
    assert attributes['logfire.msg_template'] == 'execute_tool {gen_ai.tool.name}'
    assert attributes['logfire.msg'] == f'execute_tool {tool_name}'
    assert attributes['gen_ai.tool.name'] == tool_name


@pytest.mark.anyio
async def test_pre_hook_waits_for_tool_announcement() -> None:
    """A PreToolUse hook scheduled before the assistant message blocks until it's applied."""
    logfire_instance = logfire.DEFAULT_LOGFIRE_INSTANCE.with_settings(custom_scope_suffix='claude_agent_sdk')

    with logfire_instance.span('root') as root_span:
        state = _ConversationState(logfire=logfire_instance, root_span=root_span, input_messages=[])
        _set_state(state)
        try:
            async with anyio.create_task_group() as tg:

                async def call_hook() -> None:
                    await pre_tool_use_hook(
                        {'tool_name': 'Bash', 'tool_input': {'command': 'ls'}, 'tool_use_id': 'tool_1'},
                        'tool_1',
                        {'signal': None},
                    )

                tg.start_soon(call_hook)
                await anyio.sleep(0.01)
                # The hook is waiting for the announcement; no span has been created yet.
                assert 'tool_1' not in state.active_tool_spans
                state.handle_assistant_message(
                    AssistantMessage(
                        content=[ToolUseBlock(id='tool_1', name='Bash', input={'command': 'ls'})],
                        model='claude-sonnet-4-6',
                    )
                )
            # The announcement woke the hook, which then created the span.
            assert 'tool_1' in state.active_tool_spans
            state.close()
        finally:
            _clear_state(state)


@pytest.mark.anyio
async def test_pre_hook_announcement_timeout() -> None:
    """A tool call that is never announced still gets a span after the safety-valve timeout."""
    logfire_instance = logfire.DEFAULT_LOGFIRE_INSTANCE.with_settings(custom_scope_suffix='claude_agent_sdk')

    with logfire_instance.span('root') as root_span:
        state = _ConversationState(logfire=logfire_instance, root_span=root_span, input_messages=[])
        state.tool_announcement_timeout = 0.01
        _set_state(state)
        try:
            await pre_tool_use_hook(
                {'tool_name': 'Bash', 'tool_input': {'command': 'ls'}, 'tool_use_id': 'tool_never'},
                'tool_never',
                {'signal': None},
            )
            assert 'tool_never' in state.active_tool_spans
            state.close()
        finally:
            _clear_state(state)


@pytest.mark.anyio
async def test_tool_hooks_find_their_conversation(exporter: TestExporter) -> None:
    """Conversations running concurrently on one event loop share the hooks; each tool call goes to its own."""
    logfire_instance = logfire.DEFAULT_LOGFIRE_INSTANCE.with_settings(custom_scope_suffix='claude_agent_sdk')

    with logfire_instance.span('conversation A') as root_a, logfire_instance.span('conversation B') as root_b:
        state_a = _ConversationState(logfire=logfire_instance, root_span=root_a, input_messages=[])
        state_b = _ConversationState(logfire=logfire_instance, root_span=root_b, input_messages=[])
        state_a.announced_tool_ids.add('tool_a')
        state_b.announced_tool_ids.add('tool_b')
        _set_state(state_a)
        _set_state(state_b)
        try:
            ctx: HookContext = {'signal': None}
            await pre_tool_use_hook({'tool_name': 'Bash', 'tool_input': {}}, 'tool_a', ctx)
            await pre_tool_use_hook({'tool_name': 'Read', 'tool_input': {}}, 'tool_b', ctx)
            await post_tool_use_hook({'tool_name': 'Read', 'tool_response': 'b'}, 'tool_b', ctx)
            state_b.close()
            _clear_state(state_b)  # conversation B ends while A's tool is still running
            await post_tool_use_failure_hook({'tool_name': 'Bash', 'error': 'a failed'}, 'tool_a', ctx)
            state_a.close()
        finally:
            _get_states().clear()

    spans = exporter.exported_spans_as_dict()
    names = {span['context']['span_id']: span['name'] for span in spans}
    tool_spans = {
        span['name']: (
            names[span['parent']['span_id']],
            span['attributes'].get('gen_ai.tool.call.result') or span['attributes'].get('error.type'),
        )
        for span in spans
        if span['name'].startswith('execute_tool')
    }
    assert tool_spans == snapshot(
        {'execute_tool Read': ('conversation B', 'b'), 'execute_tool Bash': ('conversation A', 'a failed')}
    )


@pytest.mark.anyio
async def test_parallel_tool_results_lead_to_one_chat_span(exporter: TestExporter) -> None:
    """The CLI sends each result of parallel tool calls in its own UserMessage, but the model is called once."""
    logfire_instance = logfire.DEFAULT_LOGFIRE_INSTANCE.with_settings(custom_scope_suffix='claude_agent_sdk')

    with logfire_instance.span('root') as root_span:
        state = _ConversationState(logfire=logfire_instance, root_span=root_span, input_messages=[])
        _set_state(state)
        try:
            ctx: HookContext = {'signal': None}
            state.open_chat_span()
            state.handle_assistant_message(
                AssistantMessage(
                    content=[
                        ToolUseBlock(id='tool_a', name='Bash', input={'command': 'echo alpha'}),
                        ToolUseBlock(id='tool_b', name='Bash', input={'command': 'echo beta'}),
                    ],
                    model='claude-haiku-4-5',
                )
            )
            await pre_tool_use_hook({'tool_name': 'Bash', 'tool_input': {'command': 'echo alpha'}}, 'tool_a', ctx)
            await pre_tool_use_hook({'tool_name': 'Bash', 'tool_input': {'command': 'echo beta'}}, 'tool_b', ctx)
            await post_tool_use_hook({'tool_name': 'Bash', 'tool_response': 'alpha'}, 'tool_a', ctx)
            state.handle_user_message()
            await post_tool_use_hook({'tool_name': 'Bash', 'tool_response': 'beta'}, 'tool_b', ctx)
            state.handle_user_message()
            state.handle_assistant_message(
                AssistantMessage(content=[TextBlock(text='alpha and beta')], model='claude-haiku-4-5')
            )
            state.close()
        finally:
            _clear_state(state)

    chat_spans = [
        span['attributes']
        for span in exporter.exported_spans_as_dict(parse_json_attributes=True)
        if span['name'].startswith('chat')
    ]
    assert [span.get('gen_ai.output.messages') for span in chat_spans] == snapshot(
        [
            [
                {
                    'role': 'assistant',
                    'parts': [
                        {'type': 'tool_call', 'id': 'tool_a', 'name': 'Bash', 'arguments': {'command': 'echo alpha'}},
                        {'type': 'tool_call', 'id': 'tool_b', 'name': 'Bash', 'arguments': {'command': 'echo beta'}},
                    ],
                }
            ],
            [{'role': 'assistant', 'parts': [{'type': 'text', 'content': 'alpha and beta'}]}],
        ]
    )
    assert chat_spans[1]['gen_ai.input.messages'] == snapshot(
        [
            {
                'role': 'assistant',
                'parts': [
                    {'type': 'tool_call', 'id': 'tool_a', 'name': 'Bash', 'arguments': {'command': 'echo alpha'}},
                    {'type': 'tool_call', 'id': 'tool_b', 'name': 'Bash', 'arguments': {'command': 'echo beta'}},
                ],
            },
            {
                'role': 'tool',
                'parts': [{'type': 'tool_call_response', 'id': 'tool_a', 'name': 'Bash', 'response': 'alpha'}],
            },
            {
                'role': 'tool',
                'parts': [{'type': 'tool_call_response', 'id': 'tool_b', 'name': 'Bash', 'response': 'beta'}],
            },
        ]
    )


@pytest.mark.anyio
async def test_waiting_tool_hook_finds_announcing_conversation() -> None:
    """A waiting hook follows the announcement from A, even when B is the newest conversation."""
    logfire_instance = logfire.DEFAULT_LOGFIRE_INSTANCE.with_settings(custom_scope_suffix='claude_agent_sdk')

    with logfire_instance.span('conversation A') as root_a, logfire_instance.span('conversation B') as root_b:
        state_a = _ConversationState(logfire=logfire_instance, root_span=root_a, input_messages=[])
        state_b = _ConversationState(logfire=logfire_instance, root_span=root_b, input_messages=[])
        _set_state(state_a)
        _set_state(state_b)
        try:
            hook_finished = anyio.Event()

            async def call_hook() -> None:
                await pre_tool_use_hook(
                    {'tool_name': 'Bash', 'tool_input': {}, 'tool_use_id': 'tool_a'},
                    'tool_a',
                    {'signal': None},
                )
                hook_finished.set()

            async with anyio.create_task_group() as tg:
                tg.start_soon(call_hook)
                with anyio.fail_after(1):
                    while not _announcement_waiters():
                        await anyio.sleep(0)
                assert not state_a.active_tool_spans
                assert not state_b.active_tool_spans

                state_a.handle_assistant_message(
                    AssistantMessage(
                        content=[ToolUseBlock(id='tool_a', name='Bash', input={})],
                        model='claude-sonnet-4-6',
                    )
                )
                await hook_finished.wait()

            assert 'tool_a' in state_a.active_tool_spans
            assert not state_b.active_tool_spans
            state_a.close()
            state_b.close()
        finally:
            _get_states().clear()


def test_clear_state_tolerates_already_removed_state() -> None:
    logfire_instance = logfire.DEFAULT_LOGFIRE_INSTANCE.with_settings(custom_scope_suffix='claude_agent_sdk')

    with logfire_instance.span('root') as root_span:
        state_a = _ConversationState(logfire=logfire_instance, root_span=root_span, input_messages=[])
        state_b = _ConversationState(logfire=logfire_instance, root_span=root_span, input_messages=[])
        _set_state(state_a)
        _set_state(state_b)
        try:
            _clear_state(state_a)
            _clear_state(state_a)
            assert _get_states() == [state_b]
        finally:
            _get_states().clear()


@pytest.mark.anyio
async def test_unannounced_tool_goes_to_conversation_still_running() -> None:
    """The newest conversation can end while a hook waits for an announcement; the span must not open in it."""
    logfire_instance = logfire.DEFAULT_LOGFIRE_INSTANCE.with_settings(custom_scope_suffix='claude_agent_sdk')

    with logfire_instance.span('conversation A') as root_a, logfire_instance.span('conversation B') as root_b:
        state_a = _ConversationState(logfire=logfire_instance, root_span=root_a, input_messages=[])
        state_b = _ConversationState(logfire=logfire_instance, root_span=root_b, input_messages=[])
        state_b.tool_announcement_timeout = 0.05
        _set_state(state_a)
        _set_state(state_b)
        try:

            async def end_b() -> None:
                await anyio.sleep(0.01)
                state_b.close()
                _clear_state(state_b)

            async with anyio.create_task_group() as tg:
                tg.start_soon(end_b)
                await pre_tool_use_hook({'tool_name': 'Bash', 'tool_input': {}}, 'tool_x', {'signal': None})
            assert 'tool_x' in state_a.active_tool_spans
            assert not state_b.active_tool_spans
            # The hook that timed out did not leave its waiter behind.
            assert _announcement_waiters() == []
            state_a.close()
        finally:
            _get_states().clear()


@pytest.mark.anyio
async def test_unannounced_tool_after_last_conversation_ended() -> None:
    """If every conversation ended while the hook waited, there is nowhere to put the span."""
    logfire_instance = logfire.DEFAULT_LOGFIRE_INSTANCE.with_settings(custom_scope_suffix='claude_agent_sdk')

    with logfire_instance.span('conversation') as root:
        state = _ConversationState(logfire=logfire_instance, root_span=root, input_messages=[])
        state.tool_announcement_timeout = 0.05
        _set_state(state)
        try:

            async def end_conversation() -> None:
                await anyio.sleep(0.01)
                state.close()
                _clear_state(state)

            async with anyio.create_task_group() as tg:
                tg.start_soon(end_conversation)
                await pre_tool_use_hook({'tool_name': 'Bash', 'tool_input': {}}, 'tool_x', {'signal': None})
            assert not state.active_tool_spans
        finally:
            _get_states().clear()


@pytest.mark.anyio
async def test_hook_edge_cases() -> None:
    """Hooks return empty dict for edge cases: None tool_use_id, no parent span, missing entry."""
    ctx: HookContext = {'signal': None}

    # None tool_use_id
    assert await pre_tool_use_hook({}, None, ctx) == {}
    assert await post_tool_use_hook({}, None, ctx) == {}
    assert await post_tool_use_failure_hook({}, None, ctx) == {}

    # No state set — hooks bail out
    _get_states().clear()
    assert await pre_tool_use_hook({'tool_name': 'Bash', 'tool_input': {}}, 'tool_1', ctx) == {}
    assert await post_tool_use_hook({'tool_response': 'test'}, 'nonexistent', ctx) == {}
    assert await post_tool_use_failure_hook({'error': 'test'}, 'nonexistent', ctx) == {}


# ---------------------------------------------------------------------------
# Hook injection tests (use real HookMatcher from SDK).
# ---------------------------------------------------------------------------


def test_inject_hooks_no_hooks_attr() -> None:
    class NoHooksOptions:
        pass

    _inject_tracing_hooks(NoHooksOptions())


def test_inject_hooks_none_hooks() -> None:
    options = ClaudeAgentOptions(hooks=None)
    _inject_tracing_hooks(options)
    assert options.hooks is not None
    assert 'PreToolUse' in options.hooks
    assert len(options.hooks['PreToolUse']) == 1


def test_inject_hooks_with_existing_events() -> None:
    existing_hook = HookMatcher(matcher='existing', hooks=[pre_tool_use_hook])

    class Opts:
        hooks: dict[str, list[HookMatcher]] | None = {
            'PreToolUse': [existing_hook],
            'PostToolUse': [],
            'PostToolUseFailure': [],
        }

    options = Opts()
    _inject_tracing_hooks(options)
    assert options.hooks is not None
    assert len(options.hooks['PreToolUse']) == 2
    assert options.hooks['PreToolUse'][1] is existing_hook


def test_inject_hooks_shared_hooks_dict() -> None:
    """Clients whose options share a hooks dict, e.g. via `dataclasses.replace`, get the tracing hooks once.

    Each extra copy makes the CLI call the hooks again for every tool call,
    starting another `execute_tool` span that is never ended.
    """
    hooks: dict[HookEvent, list[HookMatcher]] = {}
    options = ClaudeAgentOptions(hooks=hooks)
    client = ClaudeSDKClient(options=options)

    # The tracing hooks are injected in place, so a hook added to the dict later still reaches the client.
    user_matcher = HookMatcher(matcher='Bash')
    hooks['PreToolUse'].append(user_matcher)
    assert client.options.hooks is not None
    assert client.options.hooks['PreToolUse'][-1] is user_matcher

    ClaudeSDKClient(options=options)
    ClaudeSDKClient(options=ClaudeAgentOptions(hooks=hooks))
    ClaudeSDKClient(options=dataclasses.replace(options, max_turns=1))

    assert hooks == {
        'PreToolUse': [HookMatcher(matcher=None, hooks=[pre_tool_use_hook]), user_matcher],
        'PostToolUse': [HookMatcher(matcher=None, hooks=[post_tool_use_hook])],
        'PostToolUseFailure': [HookMatcher(matcher=None, hooks=[post_tool_use_failure_hook])],
    }


@pytest.mark.anyio
async def test_already_instrumented() -> None:
    """Calling instrument twice is a no-op (idempotent)."""
    logfire.instrument_claude_agent_sdk()
    logfire.instrument_claude_agent_sdk()
    # No error, and only one layer of patching


def _result_message(**kwargs: Any) -> ResultMessage:
    return ResultMessage(
        subtype=kwargs.pop('subtype', 'success'),
        duration_ms=10,
        duration_api_ms=8,
        is_error=kwargs.pop('is_error', False),
        num_turns=1,
        session_id='session-1',
        **kwargs,
    )


@pytest.mark.parametrize(
    ('result_kwargs', 'expected_error_type'),
    [
        ({'subtype': 'error_max_turns', 'is_error': True}, 'error_max_turns'),
        ({'subtype': 'success', 'is_error': True, 'api_error_status': 529}, '529'),
        ({'subtype': 'success', 'is_error': True}, 'error'),
        ({'subtype': 'success', 'is_error': False}, None),
    ],
)
def test_record_result_reports_why_the_run_failed(
    exporter: TestExporter, result_kwargs: dict[str, Any], expected_error_type: str | None
) -> None:
    with logfire.span('invoke_agent') as span:
        _record_result(span, _result_message(**result_kwargs))

    attributes = exporter.exported_spans[-1].attributes or {}
    assert attributes.get('error.type') == expected_error_type
    assert (attributes.get('logfire.level_num') == 17) == (expected_error_type is not None)


# ---------------------------------------------------------------------------
# Cassette-based integration tests (replay through real transport).
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_basic_conversation_cassette(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, exporter: TestExporter
) -> None:
    """Basic conversation replayed from cassette produces correct spans."""
    record = request.config.getoption('--record-claude-cassettes', default=False)
    client = _make_client('basic_conversation.json', monkeypatch=monkeypatch, record=bool(record))
    try:
        await client.connect()
        await client.query('What is 2+2?')
        collected = [msg async for msg in client.receive_response()]
    finally:
        await _close_sdk_streams(client)
        await client.disconnect()

    assert len(collected) >= 2  # system + assistant + result

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'chat claude-sonnet-4-6',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 3000000000,
                'attributes': {
                    'code.filepath': 'test_claude_agent_sdk.py',
                    'code.function': 'test_basic_conversation_cassette',
                    'code.lineno': 123,
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.provider.name': 'anthropic',
                    'gen_ai.system': 'anthropic',
                    'gen_ai.response.model': 'claude-sonnet-4-6',
                    'gen_ai.system_instructions': [{'type': 'text', 'content': 'Be helpful'}],
                    'gen_ai.output.messages': [{'role': 'assistant', 'parts': [{'type': 'text', 'content': '4'}]}],
                    'gen_ai.input.messages': [{'role': 'user', 'parts': [{'type': 'text', 'content': 'What is 2+2?'}]}],
                    'gen_ai.usage.partial.input_tokens': 9344,
                    'gen_ai.request.model': 'claude-sonnet-4-6',
                    'gen_ai.usage.partial.output_tokens': 1,
                    'gen_ai.usage.partial.cache_read.input_tokens': 7166,
                    'gen_ai.response.id': 'msg_01BxK8UH2LyuFLVXSPamqHam',
                    'gen_ai.usage.partial.cache_creation.input_tokens': 2175,
                    'logfire.msg_template': 'chat',
                    'logfire.msg': 'chat claude-sonnet-4-6',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'gen_ai.operation.name': {},
                            'gen_ai.provider.name': {},
                            'gen_ai.system': {},
                            'gen_ai.response.model': {},
                            'gen_ai.system_instructions': {'type': 'array'},
                            'gen_ai.output.messages': {'type': 'array'},
                            'gen_ai.request.model': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'gen_ai.response.id': {},
                            'gen_ai.usage.partial.input_tokens': {},
                            'gen_ai.usage.partial.output_tokens': {},
                            'gen_ai.usage.partial.cache_read.input_tokens': {},
                            'gen_ai.usage.partial.cache_creation.input_tokens': {},
                            'gen_ai.response.finish_reasons': {'type': 'array'},
                        },
                    },
                    'gen_ai.response.finish_reasons': ['end_turn'],
                    'logfire.span_type': 'span',
                },
            },
            {
                'name': 'invoke_agent',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 4000000000,
                'attributes': {
                    'code.filepath': 'test_claude_agent_sdk.py',
                    'code.function': 'test_basic_conversation_cassette',
                    'code.lineno': 123,
                    'gen_ai.operation.name': 'invoke_agent',
                    'gen_ai.provider.name': 'anthropic',
                    'gen_ai.system': 'anthropic',
                    'gen_ai.input.messages': [{'role': 'user', 'parts': [{'type': 'text', 'content': 'What is 2+2?'}]}],
                    'gen_ai.system_instructions': [{'type': 'text', 'content': 'Be helpful'}],
                    'logfire.msg_template': 'invoke_agent',
                    'logfire.msg': 'invoke_agent',
                    'logfire.span_type': 'span',
                    'gen_ai.usage.input_tokens': 9344,
                    'gen_ai.usage.output_tokens': 5,
                    'gen_ai.usage.cache_read.input_tokens': 7166,
                    'gen_ai.usage.cache_creation.input_tokens': 2175,
                    'operation.cost': 0.01039005,
                    'gen_ai.conversation.id': '7ed3c21d-374b-491a-8c66-05e191f6a0be',
                    'num_turns': 1,
                    'duration_ms': 2263,
                    'gen_ai.request.model': 'claude-sonnet-4-6',
                    'gen_ai.response.model': 'claude-sonnet-4-6',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'gen_ai.operation.name': {},
                            'gen_ai.provider.name': {},
                            'gen_ai.system': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'gen_ai.system_instructions': {'type': 'array'},
                            'gen_ai.usage.input_tokens': {},
                            'gen_ai.usage.output_tokens': {},
                            'gen_ai.usage.cache_read.input_tokens': {},
                            'gen_ai.usage.cache_creation.input_tokens': {},
                            'operation.cost': {},
                            'gen_ai.conversation.id': {},
                            'num_turns': {},
                            'duration_ms': {},
                            'gen_ai.request.model': {},
                            'gen_ai.response.model': {},
                        },
                    },
                },
            },
        ]
    )


@pytest.mark.anyio
@pytest.mark.parametrize('consumer_delay', [0, 0.05])
async def test_tool_use_conversation_cassette(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, exporter: TestExporter, consumer_delay: float
) -> None:
    """Tool use conversation: assistant calls Bash, gets result, then responds.

    The delayed-consumer variant slows down message processing so the SDK's spawned
    hook tasks are scheduled before the main task applies the assistant message,
    exercising `wait_for_tool_announcement`. The spans must be identical either way.
    """
    record = request.config.getoption('--record-claude-cassettes', default=False)
    if record and consumer_delay:
        pytest.skip('Only record the cassette once')
    client = _make_client('tool_use_conversation.json', monkeypatch=monkeypatch, record=bool(record))
    try:
        await client.connect()
        await client.query('List files in the current directory')
        collected: list[object] = []
        async for msg in client.receive_response():
            if consumer_delay:
                # Delay processing of the next message so hook tasks run first.
                await anyio.sleep(consumer_delay)
            collected.append(msg)
    finally:
        await _close_sdk_streams(client)
        await client.disconnect()

    # assistant (tool_use) + user (tool_result) + assistant (text) + result
    assert len(collected) >= 3

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'chat claude-sonnet-4-6',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 3000000000,
                'attributes': {
                    'code.filepath': 'test_claude_agent_sdk.py',
                    'code.function': 'test_tool_use_conversation_cassette',
                    'code.lineno': 123,
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.provider.name': 'anthropic',
                    'gen_ai.system': 'anthropic',
                    'gen_ai.input.messages': [
                        {'role': 'user', 'parts': [{'type': 'text', 'content': 'List files in the current directory'}]}
                    ],
                    'gen_ai.system_instructions': [{'type': 'text', 'content': 'Be helpful'}],
                    'gen_ai.output.messages': [
                        {
                            'role': 'assistant',
                            'parts': [
                                {'type': 'reasoning', 'content': 'Let me list the files in the current directory.'},
                                {
                                    'type': 'tool_call',
                                    'id': 'toolu_01MRdgcFhYNo1LHvRQKvKckg',
                                    'name': 'Bash',
                                    'arguments': {'command': 'ls', 'description': 'List files in current directory'},
                                },
                            ],
                        }
                    ],
                    'gen_ai.response.model': 'claude-sonnet-4-6',
                    'gen_ai.usage.partial.input_tokens': 9343,
                    'gen_ai.request.model': 'claude-sonnet-4-6',
                    'gen_ai.usage.partial.output_tokens': 0,
                    'gen_ai.usage.partial.cache_read.input_tokens': 8313,
                    'gen_ai.response.id': 'msg_012DpPdrAVfKdLdmF5gharfL',
                    'gen_ai.usage.partial.cache_creation.input_tokens': 1027,
                    'logfire.msg_template': 'chat',
                    'logfire.msg': 'chat claude-sonnet-4-6',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'gen_ai.operation.name': {},
                            'gen_ai.provider.name': {},
                            'gen_ai.system': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'gen_ai.system_instructions': {'type': 'array'},
                            'gen_ai.output.messages': {'type': 'array'},
                            'gen_ai.request.model': {},
                            'gen_ai.response.model': {},
                            'gen_ai.response.id': {},
                            'gen_ai.usage.partial.input_tokens': {},
                            'gen_ai.usage.partial.output_tokens': {},
                            'gen_ai.usage.partial.cache_read.input_tokens': {},
                            'gen_ai.usage.partial.cache_creation.input_tokens': {},
                        },
                    },
                    'logfire.span_type': 'span',
                },
            },
            {
                'name': 'execute_tool Bash',
                'context': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 4000000000,
                'end_time': 5000000000,
                'attributes': {
                    'code.filepath': 'test_claude_agent_sdk.py',
                    'code.lineno': 123,
                    'logfire.msg_template': 'execute_tool {gen_ai.tool.name}',
                    'gen_ai.tool.name': 'Bash',
                    'code.function': 'test_tool_use_conversation_cassette',
                    'gen_ai.tool.call.id': 'toolu_01MRdgcFhYNo1LHvRQKvKckg',
                    'gen_ai.tool.call.arguments': {'command': 'ls', 'description': 'List files in current directory'},
                    'gen_ai.tool.call.result': {
                        'stdout': """\
CHANGELOG.md
CLAUDE.md
CONTRIBUTING.md
LICENSE
Makefile
README.md
dist
docs
examples
ignoreme
logfire
logfire-api
mkdocs.yml
plans
pyodide_test
pyproject.toml
release
scratch
site
specs
tests
uv.lock\
""",
                        'stderr': '',
                        'interrupted': False,
                        'isImage': False,
                        'noOutputExpected': False,
                    },
                    'logfire.msg': 'execute_tool Bash',
                    'gen_ai.operation.name': 'execute_tool',
                    'logfire.span_type': 'span',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'gen_ai.operation.name': {},
                            'gen_ai.tool.name': {},
                            'gen_ai.tool.call.id': {},
                            'gen_ai.tool.call.arguments': {'type': 'object'},
                            'gen_ai.tool.call.result': {'type': 'object'},
                        },
                    },
                },
            },
            {
                'name': 'chat claude-sonnet-4-6',
                'context': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 6000000000,
                'end_time': 7000000000,
                'attributes': {
                    'code.filepath': 'test_claude_agent_sdk.py',
                    'code.function': 'test_tool_use_conversation_cassette',
                    'code.lineno': 123,
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.provider.name': 'anthropic',
                    'gen_ai.system': 'anthropic',
                    'gen_ai.response.model': 'claude-sonnet-4-6',
                    'gen_ai.system_instructions': [{'type': 'text', 'content': 'Be helpful'}],
                    'gen_ai.output.messages': [
                        {
                            'role': 'assistant',
                            'parts': [
                                {
                                    'type': 'text',
                                    'content': """\
Here are the files and directories in the current directory:

| Name | Type |
|------|------|
| `CHANGELOG.md` | File |
| `CLAUDE.md` | File |
| `CONTRIBUTING.md` | File |
| `LICENSE` | File |
| `Makefile` | File |
| `README.md` | File |
| `mkdocs.yml` | File |
| `pyproject.toml` | File |
| `uv.lock` | File |
| `dist/` | Directory |
| `docs/` | Directory |
| `examples/` | Directory |
| `ignoreme/` | Directory |
| `logfire/` | Directory |
| `logfire-api/` | Directory |
| `plans/` | Directory |
| `pyodide_test/` | Directory |
| `release/` | Directory |
| `scratch/` | Directory |
| `site/` | Directory |
| `specs/` | Directory |
| `tests/` | Directory |

There are **9 files** and **12 directories** in the current directory. It looks like a Python project (given `pyproject.toml`, `uv.lock`) — likely the **Logfire** SDK or library based on the `logfire/` and `logfire-api/` directories.\
""",
                                }
                            ],
                        }
                    ],
                    'gen_ai.input.messages': [
                        {
                            'role': 'user',
                            'parts': [{'type': 'text', 'content': 'List files in the current directory'}],
                        },
                        {
                            'role': 'assistant',
                            'parts': [
                                {'type': 'reasoning', 'content': 'Let me list the files in the current directory.'},
                                {
                                    'type': 'tool_call',
                                    'id': 'toolu_01MRdgcFhYNo1LHvRQKvKckg',
                                    'name': 'Bash',
                                    'arguments': {'command': 'ls', 'description': 'List files in current directory'},
                                },
                            ],
                        },
                        {
                            'role': 'tool',
                            'parts': [
                                {
                                    'type': 'tool_call_response',
                                    'id': 'toolu_01MRdgcFhYNo1LHvRQKvKckg',
                                    'name': 'Bash',
                                    'response': {
                                        'stdout': """\
CHANGELOG.md
CLAUDE.md
CONTRIBUTING.md
LICENSE
Makefile
README.md
dist
docs
examples
ignoreme
logfire
logfire-api
mkdocs.yml
plans
pyodide_test
pyproject.toml
release
scratch
site
specs
tests
uv.lock\
""",
                                        'stderr': '',
                                        'interrupted': False,
                                        'isImage': False,
                                        'noOutputExpected': False,
                                    },
                                }
                            ],
                        },
                    ],
                    'gen_ai.usage.partial.input_tokens': 9529,
                    'gen_ai.request.model': 'claude-sonnet-4-6',
                    'gen_ai.usage.partial.output_tokens': 1,
                    'gen_ai.usage.partial.cache_read.input_tokens': 9340,
                    'gen_ai.response.id': 'msg_015HEK7Jn8ExYpnauec8nXMJ',
                    'gen_ai.usage.partial.cache_creation.input_tokens': 188,
                    'logfire.msg_template': 'chat',
                    'logfire.msg': 'chat claude-sonnet-4-6',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'gen_ai.operation.name': {},
                            'gen_ai.provider.name': {},
                            'gen_ai.system': {},
                            'gen_ai.response.model': {},
                            'gen_ai.system_instructions': {'type': 'array'},
                            'gen_ai.output.messages': {'type': 'array'},
                            'gen_ai.request.model': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'gen_ai.response.id': {},
                            'gen_ai.usage.partial.input_tokens': {},
                            'gen_ai.usage.partial.output_tokens': {},
                            'gen_ai.usage.partial.cache_read.input_tokens': {},
                            'gen_ai.usage.partial.cache_creation.input_tokens': {},
                            'gen_ai.response.finish_reasons': {'type': 'array'},
                        },
                    },
                    'gen_ai.response.finish_reasons': ['end_turn'],
                    'logfire.span_type': 'span',
                },
            },
            {
                'name': 'invoke_agent',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 8000000000,
                'attributes': {
                    'code.filepath': 'test_claude_agent_sdk.py',
                    'code.function': 'test_tool_use_conversation_cassette',
                    'code.lineno': 123,
                    'gen_ai.operation.name': 'invoke_agent',
                    'gen_ai.provider.name': 'anthropic',
                    'gen_ai.system': 'anthropic',
                    'gen_ai.system_instructions': [{'type': 'text', 'content': 'Be helpful'}],
                    'gen_ai.input.messages': [
                        {
                            'role': 'user',
                            'parts': [{'type': 'text', 'content': 'List files in the current directory'}],
                        }
                    ],
                    'gen_ai.usage.input_tokens': 18872,
                    'gen_ai.usage.output_tokens': 415,
                    'gen_ai.usage.cache_read.input_tokens': 17653,
                    'gen_ai.usage.cache_creation.input_tokens': 1215,
                    'logfire.msg_template': 'invoke_agent',
                    'operation.cost': 0.01608915,
                    'gen_ai.conversation.id': 'ca03765b-a7e1-483b-9629-448c7aba5e7a',
                    'num_turns': 2,
                    'duration_ms': 9352,
                    'logfire.msg': 'invoke_agent',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'gen_ai.operation.name': {},
                            'gen_ai.provider.name': {},
                            'gen_ai.system': {},
                            'gen_ai.system_instructions': {'type': 'array'},
                            'gen_ai.input.messages': {'type': 'array'},
                            'gen_ai.usage.input_tokens': {},
                            'gen_ai.usage.output_tokens': {},
                            'gen_ai.usage.cache_read.input_tokens': {},
                            'gen_ai.usage.cache_creation.input_tokens': {},
                            'operation.cost': {},
                            'gen_ai.conversation.id': {},
                            'num_turns': {},
                            'duration_ms': {},
                            'gen_ai.request.model': {},
                            'gen_ai.response.model': {},
                        },
                    },
                    'gen_ai.request.model': 'claude-sonnet-4-6',
                    'gen_ai.response.model': 'claude-sonnet-4-6',
                    'logfire.span_type': 'span',
                },
            },
        ]
    )


# ---------------------------------------------------------------------------
# Subagent tracing tests
# ---------------------------------------------------------------------------


async def _run_fake_conversation(
    prompt: str,
    step_fn: Callable[[ClaudeSDKClient, HookContext], AsyncIterator[Any]],
    *,
    system_prompt: str | None = 'Main system prompt',
) -> list[Any]:
    """Run an instrumented ClaudeSDKClient.receive_response() with a scripted message/hook stream."""
    options = ClaudeAgentOptions(system_prompt=system_prompt)
    client = ClaudeSDKClient(options=options)
    client._logfire_prompt = prompt  # type: ignore[attr-defined]
    ctx: HookContext = {'signal': None}

    async def fake_receive_messages() -> AsyncIterator[Any]:
        async for msg in step_fn(client, ctx):
            yield msg

    client.receive_messages = fake_receive_messages
    return [msg async for msg in client.receive_response()]


def _span_parent_name(span: dict[str, Any], by_id: dict[int, dict[str, Any]]) -> str | None:
    parent = span.get('parent')
    if parent is None:
        return None
    return by_id[parent['span_id']]['name']


@pytest.mark.anyio
async def test_subagent_turns_and_tools_are_isolated(exporter: TestExporter) -> None:
    """Subagent turns and tool calls nest under execute_tool Agent with isolated histories and no empty chat span."""

    async def stream(_client: ClaudeSDKClient, ctx: HookContext) -> AsyncIterator[Any]:
        # Main agent turn 1: thinks and delegates to Agent tool.
        yield AssistantMessage(
            content=[ThinkingBlock(thinking='Need a subagent', signature='sig1')],
            model='claude-haiku-4-5',
        )
        yield AssistantMessage(
            content=[ToolUseBlock(id='tool_agent', name='Agent', input={'prompt': 'Read note.txt'})],
            model='claude-haiku-4-5',
        )
        await pre_tool_use_hook({'tool_name': 'Agent', 'tool_input': {'prompt': 'Read note.txt'}}, 'tool_agent', ctx)

        # Subagent opens with its prompt UserMessage.
        yield UserMessage(
            content=[TextBlock(text='Read note.txt and return the secret word.')],
            parent_tool_use_id='tool_agent',
        )
        # Subagent turn 1: calls Read.
        yield AssistantMessage(
            content=[ToolUseBlock(id='tool_read', name='Read', input={'path': 'note.txt'})],
            model='claude-haiku-4-5',
            parent_tool_use_id='tool_agent',
        )
        await pre_tool_use_hook({'tool_name': 'Read', 'tool_input': {'path': 'note.txt'}}, 'tool_read', ctx)
        await post_tool_use_hook(
            {'tool_name': 'Read', 'tool_response': 'The secret word is pumpkin.'}, 'tool_read', ctx
        )
        yield UserMessage(
            content=[ToolResultBlock(tool_use_id='tool_read', content='The secret word is pumpkin.')],
            parent_tool_use_id='tool_agent',
        )

        # Subagent turn 2: calls SubagentHandback.
        yield AssistantMessage(
            content=[ToolUseBlock(id='tool_hb', name='SubagentHandback', input={'result': 'pumpkin'})],
            model='claude-haiku-4-5',
            parent_tool_use_id='tool_agent',
        )
        await pre_tool_use_hook({'tool_name': 'SubagentHandback', 'tool_input': {'result': 'pumpkin'}}, 'tool_hb', ctx)
        await post_tool_use_hook({'tool_name': 'SubagentHandback', 'tool_response': 'ok'}, 'tool_hb', ctx)
        # Final UserMessage inside subagent with no subsequent model call — must NOT emit an empty chat span.
        yield UserMessage(
            content=[ToolResultBlock(tool_use_id='tool_hb', content='ok')],
            parent_tool_use_id='tool_agent',
        )

        # Agent tool completes.
        await post_tool_use_hook({'tool_name': 'Agent', 'tool_response': 'pumpkin'}, 'tool_agent', ctx)

        # Main agent receives Agent tool result and replies.
        yield UserMessage(content=[ToolResultBlock(tool_use_id='tool_agent', content='pumpkin')])
        # Late message for already-finished subagent is ignored.
        yield UserMessage(content='late message', parent_tool_use_id='tool_agent')
        yield AssistantMessage(
            content=[
                ThinkingBlock(thinking='Got pumpkin', signature='sig2'),
                TextBlock(text='pumpkin'),
            ],
            model='claude-haiku-4-5',
        )
        yield _result_message(stop_reason='end_turn')

    await _run_fake_conversation('Use a subagent to read note.txt.', stream)

    spans = exporter.exported_spans_as_dict(parse_json_attributes=True)
    by_id = {s['context']['span_id']: s for s in spans}

    # Verify span tree: 4 chat spans (2 main + 2 subagent), 3 tool spans, 1 invoke_agent.
    # No empty chat span after SubagentHandback.
    tree = [(s['name'], _span_parent_name(s, by_id)) for s in sorted(spans, key=lambda s: s['start_time'])]
    assert tree == [
        ('invoke_agent', None),
        ('chat claude-haiku-4-5', 'invoke_agent'),
        ('execute_tool Agent', 'invoke_agent'),
        ('chat claude-haiku-4-5', 'execute_tool Agent'),
        ('execute_tool Read', 'execute_tool Agent'),
        ('chat claude-haiku-4-5', 'execute_tool Agent'),
        ('execute_tool SubagentHandback', 'execute_tool Agent'),
        ('chat claude-haiku-4-5', 'invoke_agent'),
    ]

    # Verify no subagent span outlives execute_tool Agent and subagent chat spans have positive duration.
    agent_span = next(s for s in spans if s['name'] == 'execute_tool Agent')
    subagent_children = [s for s in spans if _span_parent_name(s, by_id) == 'execute_tool Agent']
    for child in subagent_children:
        assert child['start_time'] >= agent_span['start_time']
        assert child['end_time'] <= agent_span['end_time']
        assert child['end_time'] > child['start_time']

    # Verify isolated message histories.
    chat_spans = [s for s in sorted(spans, key=lambda s: s['start_time']) if s['name'].startswith('chat')]
    assert len(chat_spans) == 4
    # Main turn 1
    assert [m['role'] for m in chat_spans[0]['attributes']['gen_ai.input.messages']] == ['user']
    assert chat_spans[0]['attributes']['gen_ai.input.messages'][0]['parts'] == [
        {'type': 'text', 'content': 'Use a subagent to read note.txt.'}
    ]
    # Subagent turn 1: starts with subagent's own prompt, no main system instructions.
    assert 'gen_ai.system_instructions' not in chat_spans[1]['attributes']
    assert chat_spans[1]['attributes']['gen_ai.input.messages'] == [
        {'role': 'user', 'parts': [{'type': 'text', 'content': 'Read note.txt and return the secret word.'}]}
    ]
    # Subagent turn 2: subagent prompt + Read call + Read result.
    assert [m['role'] for m in chat_spans[2]['attributes']['gen_ai.input.messages']] == ['user', 'assistant', 'tool']
    # Main turn 2: ONLY main prompt + Agent call + Agent result (3 messages, not 7).
    assert [m['role'] for m in chat_spans[3]['attributes']['gen_ai.input.messages']] == ['user', 'assistant', 'tool']
    assert chat_spans[3]['attributes']['gen_ai.input.messages'][2]['parts'][0]['id'] == 'tool_agent'

    summary = [
        {
            'name': s['name'],
            'parent': _span_parent_name(s, by_id),
            'start_time': s['start_time'],
            'end_time': s['end_time'],
            **(
                {
                    'input_messages': s['attributes'].get('gen_ai.input.messages'),
                    'output_messages': s['attributes'].get('gen_ai.output.messages'),
                }
                if s['name'].startswith('chat')
                else {}
            ),
        }
        for s in sorted(spans, key=lambda s: s['start_time'])
    ]
    assert summary == snapshot(
        [
            {'name': 'invoke_agent', 'parent': None, 'start_time': 1000000000, 'end_time': 17000000000},
            {
                'name': 'chat claude-haiku-4-5',
                'parent': 'invoke_agent',
                'start_time': 2000000000,
                'end_time': 3000000000,
                'input_messages': [
                    {'role': 'user', 'parts': [{'type': 'text', 'content': 'Use a subagent to read note.txt.'}]}
                ],
                'output_messages': [
                    {
                        'role': 'assistant',
                        'parts': [
                            {'type': 'reasoning', 'content': 'Need a subagent'},
                            {
                                'type': 'tool_call',
                                'id': 'tool_agent',
                                'name': 'Agent',
                                'arguments': {'prompt': 'Read note.txt'},
                            },
                        ],
                    }
                ],
            },
            {'name': 'execute_tool Agent', 'parent': 'invoke_agent', 'start_time': 4000000000, 'end_time': 14000000000},
            {
                'name': 'chat claude-haiku-4-5',
                'parent': 'execute_tool Agent',
                'start_time': 5000000000,
                'end_time': 6000000000,
                'input_messages': [
                    {
                        'role': 'user',
                        'parts': [{'type': 'text', 'content': 'Read note.txt and return the secret word.'}],
                    }
                ],
                'output_messages': [
                    {
                        'role': 'assistant',
                        'parts': [
                            {'type': 'tool_call', 'id': 'tool_read', 'name': 'Read', 'arguments': {'path': 'note.txt'}}
                        ],
                    }
                ],
            },
            {
                'name': 'execute_tool Read',
                'parent': 'execute_tool Agent',
                'start_time': 7000000000,
                'end_time': 8000000000,
            },
            {
                'name': 'chat claude-haiku-4-5',
                'parent': 'execute_tool Agent',
                'start_time': 9000000000,
                'end_time': 10000000000,
                'input_messages': [
                    {
                        'role': 'user',
                        'parts': [{'type': 'text', 'content': 'Read note.txt and return the secret word.'}],
                    },
                    {
                        'role': 'assistant',
                        'parts': [
                            {'type': 'tool_call', 'id': 'tool_read', 'name': 'Read', 'arguments': {'path': 'note.txt'}}
                        ],
                    },
                    {
                        'role': 'tool',
                        'parts': [
                            {
                                'type': 'tool_call_response',
                                'id': 'tool_read',
                                'name': 'Read',
                                'response': 'The secret word is pumpkin.',
                            }
                        ],
                    },
                ],
                'output_messages': [
                    {
                        'role': 'assistant',
                        'parts': [
                            {
                                'type': 'tool_call',
                                'id': 'tool_hb',
                                'name': 'SubagentHandback',
                                'arguments': {'result': 'pumpkin'},
                            }
                        ],
                    }
                ],
            },
            {
                'name': 'execute_tool SubagentHandback',
                'parent': 'execute_tool Agent',
                'start_time': 11000000000,
                'end_time': 12000000000,
            },
            {
                'name': 'chat claude-haiku-4-5',
                'parent': 'invoke_agent',
                'start_time': 15000000000,
                'end_time': 16000000000,
                'input_messages': [
                    {'role': 'user', 'parts': [{'type': 'text', 'content': 'Use a subagent to read note.txt.'}]},
                    {
                        'role': 'assistant',
                        'parts': [
                            {'type': 'reasoning', 'content': 'Need a subagent'},
                            {
                                'type': 'tool_call',
                                'id': 'tool_agent',
                                'name': 'Agent',
                                'arguments': {'prompt': 'Read note.txt'},
                            },
                        ],
                    },
                    {
                        'role': 'tool',
                        'parts': [
                            {'type': 'tool_call_response', 'id': 'tool_agent', 'name': 'Agent', 'response': 'pumpkin'}
                        ],
                    },
                ],
                'output_messages': [
                    {
                        'role': 'assistant',
                        'parts': [
                            {'type': 'reasoning', 'content': 'Got pumpkin'},
                            {'type': 'text', 'content': 'pumpkin'},
                        ],
                    }
                ],
            },
        ]
    )


@pytest.mark.anyio
async def test_parallel_subagents_are_isolated(exporter: TestExporter) -> None:
    """Two parallel Agent calls keep separate histories, separate parent spans, and close before their tool spans end."""

    async def stream(_client: ClaudeSDKClient, ctx: HookContext) -> AsyncIterator[Any]:
        yield AssistantMessage(
            content=[
                ToolUseBlock(id='agent_1', name='Agent', input={'prompt': 'Task A'}),
                ToolUseBlock(id='agent_2', name='Agent', input={'prompt': 'Task B'}),
            ],
            model='claude-haiku-4-5',
        )
        await pre_tool_use_hook({'tool_name': 'Agent', 'tool_input': {'prompt': 'Task A'}}, 'agent_1', ctx)
        await pre_tool_use_hook({'tool_name': 'Agent', 'tool_input': {'prompt': 'Task B'}}, 'agent_2', ctx)

        # Interleaved prompts (str vs list[TextBlock]).
        yield UserMessage(content='Do task A', parent_tool_use_id='agent_1')
        yield UserMessage(content=[TextBlock(text='Do task B')], parent_tool_use_id='agent_2')

        # Interleaved tool calls in both subagents.
        yield AssistantMessage(
            content=[ToolUseBlock(id='read_a', name='Read', input={'path': 'a.txt'})],
            model='claude-haiku-4-5',
            parent_tool_use_id='agent_1',
        )
        yield AssistantMessage(
            content=[ToolUseBlock(id='bash_b', name='Bash', input={'cmd': 'ls'})],
            model='claude-haiku-4-5',
            parent_tool_use_id='agent_2',
        )
        await pre_tool_use_hook({'tool_name': 'Read', 'tool_input': {'path': 'a.txt'}}, 'read_a', ctx)
        await pre_tool_use_hook({'tool_name': 'Bash', 'tool_input': {'cmd': 'ls'}}, 'bash_b', ctx)
        await post_tool_use_hook({'tool_name': 'Read', 'tool_response': 'content A'}, 'read_a', ctx)
        await post_tool_use_hook({'tool_name': 'Bash', 'tool_response': 'content B'}, 'bash_b', ctx)
        yield UserMessage(
            content=[ToolResultBlock(tool_use_id='read_a', content='content A')], parent_tool_use_id='agent_1'
        )
        yield UserMessage(
            content=[ToolResultBlock(tool_use_id='bash_b', content='content B')], parent_tool_use_id='agent_2'
        )

        # Subagent 1 finishes with plain text (no handback tool).
        yield AssistantMessage(
            content=[TextBlock(text='Done A')],
            model='claude-haiku-4-5',
            parent_tool_use_id='agent_1',
        )
        await post_tool_use_hook({'tool_name': 'Agent', 'tool_response': 'Done A'}, 'agent_1', ctx)

        # Subagent 2 finishes with plain text.
        yield AssistantMessage(
            content=[TextBlock(text='Done B')],
            model='claude-haiku-4-5',
            parent_tool_use_id='agent_2',
        )
        await post_tool_use_hook({'tool_name': 'Agent', 'tool_response': 'Done B'}, 'agent_2', ctx)

        # Main receives both Agent tool results (parallel results -> one main chat span).
        yield UserMessage(content=[ToolResultBlock(tool_use_id='agent_1', content='Done A')])
        yield UserMessage(content=[ToolResultBlock(tool_use_id='agent_2', content='Done B')])
        yield AssistantMessage(content=[TextBlock(text='Both done')], model='claude-haiku-4-5')
        yield _result_message(stop_reason='end_turn')

    await _run_fake_conversation('Run A and B in parallel', stream)

    spans = exporter.exported_spans_as_dict(parse_json_attributes=True)
    agent_spans = {s['attributes']['gen_ai.tool.call.id']: s for s in spans if s['name'] == 'execute_tool Agent'}
    assert set(agent_spans) == {'agent_1', 'agent_2'}

    read_span = next(s for s in spans if s['name'] == 'execute_tool Read')
    bash_span = next(s for s in spans if s['name'] == 'execute_tool Bash')
    assert read_span['parent']['span_id'] == agent_spans['agent_1']['context']['span_id']
    assert bash_span['parent']['span_id'] == agent_spans['agent_2']['context']['span_id']

    # Plain-text-ending subagent chat spans closed before their parent execute_tool Agent ended.
    for agent_id, agent_span in agent_spans.items():
        child_chats = [
            s
            for s in spans
            if s['name'].startswith('chat')
            and s['parent'] is not None
            and s['parent']['span_id'] == agent_span['context']['span_id']
        ]
        assert len(child_chats) == 2, f'Expected 2 chat spans under {agent_id}'
        for c in child_chats:
            assert c['end_time'] <= agent_span['end_time']
        # First chat span has only that subagent's prompt.
        expected_prompt = 'Do task A' if agent_id == 'agent_1' else 'Do task B'
        assert child_chats[0]['attributes']['gen_ai.input.messages'] == [
            {'role': 'user', 'parts': [{'type': 'text', 'content': expected_prompt}]}
        ]


@pytest.mark.anyio
async def test_nested_subagents_nest_under_inner_agent_tool(exporter: TestExporter) -> None:
    """A subagent spawning another subagent creates a 3-level span tree with isolated histories."""

    async def stream(_client: ClaudeSDKClient, ctx: HookContext) -> AsyncIterator[Any]:
        # Main -> outer Agent
        yield AssistantMessage(
            content=[ToolUseBlock(id='agent_outer', name='Agent', input={'prompt': 'Outer'})],
            model='claude-haiku-4-5',
        )
        await pre_tool_use_hook({'tool_name': 'Agent', 'tool_input': {'prompt': 'Outer'}}, 'agent_outer', ctx)

        # Outer subagent -> inner Agent
        yield UserMessage(content='Outer prompt', parent_tool_use_id='agent_outer')
        yield AssistantMessage(
            content=[ToolUseBlock(id='agent_inner', name='Agent', input={'prompt': 'Inner'})],
            model='claude-haiku-4-5',
            parent_tool_use_id='agent_outer',
        )
        await pre_tool_use_hook({'tool_name': 'Agent', 'tool_input': {'prompt': 'Inner'}}, 'agent_inner', ctx)

        # Inner subagent -> Read
        yield UserMessage(content='Inner prompt', parent_tool_use_id='agent_inner')
        yield AssistantMessage(
            content=[ToolUseBlock(id='inner_read', name='Read', input={'path': 'x.txt'})],
            model='claude-haiku-4-5',
            parent_tool_use_id='agent_inner',
        )
        await pre_tool_use_hook({'tool_name': 'Read', 'tool_input': {'path': 'x.txt'}}, 'inner_read', ctx)
        await post_tool_use_hook({'tool_name': 'Read', 'tool_response': '42'}, 'inner_read', ctx)
        yield UserMessage(
            content=[ToolResultBlock(tool_use_id='inner_read', content='42')], parent_tool_use_id='agent_inner'
        )
        yield AssistantMessage(
            content=[TextBlock(text='42')], model='claude-haiku-4-5', parent_tool_use_id='agent_inner'
        )
        await post_tool_use_hook({'tool_name': 'Agent', 'tool_response': '42'}, 'agent_inner', ctx)

        # Outer subagent finishes
        yield UserMessage(
            content=[ToolResultBlock(tool_use_id='agent_inner', content='42')], parent_tool_use_id='agent_outer'
        )
        yield AssistantMessage(
            content=[TextBlock(text='Outer got 42')], model='claude-haiku-4-5', parent_tool_use_id='agent_outer'
        )
        await post_tool_use_hook({'tool_name': 'Agent', 'tool_response': 'Outer got 42'}, 'agent_outer', ctx)

        # Main finishes
        yield UserMessage(content=[ToolResultBlock(tool_use_id='agent_outer', content='Outer got 42')])
        yield AssistantMessage(content=[TextBlock(text='Final: 42')], model='claude-haiku-4-5')
        yield _result_message(stop_reason='end_turn')

    await _run_fake_conversation('Main prompt', stream)

    spans = exporter.exported_spans_as_dict(parse_json_attributes=True)
    root = next(s for s in spans if s['name'] == 'invoke_agent')
    outer_agent = next(
        s
        for s in spans
        if s['name'] == 'execute_tool Agent' and s['attributes']['gen_ai.tool.call.id'] == 'agent_outer'
    )
    inner_agent = next(
        s
        for s in spans
        if s['name'] == 'execute_tool Agent' and s['attributes']['gen_ai.tool.call.id'] == 'agent_inner'
    )
    inner_read = next(s for s in spans if s['name'] == 'execute_tool Read')

    assert outer_agent['parent']['span_id'] == root['context']['span_id']
    assert inner_agent['parent']['span_id'] == outer_agent['context']['span_id']
    assert inner_read['parent']['span_id'] == inner_agent['context']['span_id']

    inner_chats = [
        s for s in spans if s['name'].startswith('chat') and s['parent']['span_id'] == inner_agent['context']['span_id']
    ]
    assert len(inner_chats) == 2
    assert inner_chats[0]['attributes']['gen_ai.input.messages'] == [
        {'role': 'user', 'parts': [{'type': 'text', 'content': 'Inner prompt'}]}
    ]


@pytest.mark.anyio
async def test_subagent_tool_failure_and_agent_failure(exporter: TestExporter) -> None:
    """Failed tool inside a subagent and failed Agent tool both record errors and clean up properly."""

    async def stream(_client: ClaudeSDKClient, ctx: HookContext) -> AsyncIterator[Any]:
        yield AssistantMessage(
            content=[ToolUseBlock(id='agent_fail', name='Agent', input={'prompt': 'Try bash'})],
            model='claude-haiku-4-5',
        )
        await pre_tool_use_hook({'tool_name': 'Agent', 'tool_input': {'prompt': 'Try bash'}}, 'agent_fail', ctx)

        yield UserMessage(content='Run failing command', parent_tool_use_id='agent_fail')
        yield AssistantMessage(
            content=[ToolUseBlock(id='sub_bash', name='Bash', input={'command': 'false'})],
            model='claude-haiku-4-5',
            parent_tool_use_id='agent_fail',
        )
        await pre_tool_use_hook({'tool_name': 'Bash', 'tool_input': {'command': 'false'}}, 'sub_bash', ctx)
        await post_tool_use_failure_hook({'tool_name': 'Bash', 'error': 'exit code 1'}, 'sub_bash', ctx)
        yield UserMessage(
            content=[ToolResultBlock(tool_use_id='sub_bash', content='exit code 1', is_error=True)],
            parent_tool_use_id='agent_fail',
        )
        yield AssistantMessage(
            content=[TextBlock(text='Command failed')],
            model='claude-haiku-4-5',
            parent_tool_use_id='agent_fail',
        )
        # Agent tool itself fails while subagent's final chat span is open.
        await post_tool_use_failure_hook({'tool_name': 'Agent', 'error': 'subagent aborted'}, 'agent_fail', ctx)

        yield UserMessage(
            content=[ToolResultBlock(tool_use_id='agent_fail', content='subagent aborted', is_error=True)]
        )
        yield AssistantMessage(content=[TextBlock(text='Subagent failed')], model='claude-haiku-4-5')
        yield _result_message(stop_reason='end_turn')

    await _run_fake_conversation('Delegate failing command', stream)

    spans = exporter.exported_spans_as_dict(parse_json_attributes=True)
    agent_span = next(s for s in spans if s['name'] == 'execute_tool Agent')
    bash_span = next(s for s in spans if s['name'] == 'execute_tool Bash')
    assert bash_span['parent']['span_id'] == agent_span['context']['span_id']
    assert bash_span['attributes']['error.type'] == 'exit code 1'
    assert agent_span['attributes']['error.type'] == 'subagent aborted'

    subagent_chats = [
        s
        for s in sorted(spans, key=lambda s: s['start_time'])
        if s['name'].startswith('chat') and s['parent']['span_id'] == agent_span['context']['span_id']
    ]
    assert len(subagent_chats) == 2
    assert subagent_chats[1]['attributes']['gen_ai.input.messages'][-1] == {
        'role': 'tool',
        'parts': [{'type': 'tool_call_response', 'id': 'sub_bash', 'name': 'Bash', 'response': 'exit code 1'}],
    }
    assert subagent_chats[1]['end_time'] <= agent_span['end_time']


@pytest.mark.anyio
async def test_subagent_parallel_tool_results_and_fallback_cleanup(exporter: TestExporter) -> None:
    """Parallel tool results inside a subagent open one backdated chat span; missing hooks fall back cleanly."""

    async def stream(_client: ClaudeSDKClient, ctx: HookContext) -> AsyncIterator[Any]:
        yield AssistantMessage(
            content=[
                ToolUseBlock(id='agent_ok', name='Agent', input={'prompt': 'Parallel tools'}),
                ToolUseBlock(id='agent_no_hook', name='Agent', input={'prompt': 'No hook'}),
            ],
            model='claude-haiku-4-5',
        )
        # Only agent_ok gets a PreToolUse hook; agent_no_hook exercises the fallback to invoke_agent.
        await pre_tool_use_hook({'tool_name': 'Agent', 'tool_input': {'prompt': 'Parallel tools'}}, 'agent_ok', ctx)

        # Subagent 1 runs two tools in parallel.
        yield UserMessage(content=[TextBlock(text='Run two tools')], parent_tool_use_id='agent_ok')
        yield AssistantMessage(
            content=[
                ToolUseBlock(id='sub_t1', name='Read', input={'path': '1.txt'}),
                ToolUseBlock(id='sub_t2', name='Read', input={'path': '2.txt'}),
            ],
            model='claude-haiku-4-5',
            parent_tool_use_id='agent_ok',
        )
        await pre_tool_use_hook({'tool_name': 'Read', 'tool_input': {'path': '1.txt'}}, 'sub_t1', ctx)
        await pre_tool_use_hook({'tool_name': 'Read', 'tool_input': {'path': '2.txt'}}, 'sub_t2', ctx)
        await post_tool_use_hook({'tool_name': 'Read', 'tool_response': 'one'}, 'sub_t1', ctx)
        yield UserMessage(content=[ToolResultBlock(tool_use_id='sub_t1', content='one')], parent_tool_use_id='agent_ok')
        await post_tool_use_hook({'tool_name': 'Read', 'tool_response': 'two'}, 'sub_t2', ctx)
        yield UserMessage(content=[ToolResultBlock(tool_use_id='sub_t2', content='two')], parent_tool_use_id='agent_ok')
        yield AssistantMessage(
            content=[TextBlock(text='one and two')], model='claude-haiku-4-5', parent_tool_use_id='agent_ok'
        )
        # Subagent 2 has no execute_tool Agent span and starts with an AssistantMessage directly
        # while agent_ok is still active. It is never closed by a PostToolUse hook, so main
        # state.close() cleans it up in finally.
        yield AssistantMessage(
            content=[TextBlock(text='Fallback reply')],
            model='claude-haiku-4-5',
            parent_tool_use_id='agent_no_hook',
        )
        await post_tool_use_hook({'tool_name': 'Agent', 'tool_response': 'one and two'}, 'agent_ok', ctx)
        yield _result_message(stop_reason='end_turn')

    await _run_fake_conversation('Main prompt', stream)

    # All states (main + subagents) must be unregistered from thread-local storage.
    assert _get_states() == []

    spans = exporter.exported_spans_as_dict(parse_json_attributes=True)
    root = next(s for s in spans if s['name'] == 'invoke_agent')
    agent_ok = next(s for s in spans if s['name'] == 'execute_tool Agent')

    ok_chats = [
        s
        for s in sorted(spans, key=lambda s: s['start_time'])
        if s['name'].startswith('chat') and s['parent']['span_id'] == agent_ok['context']['span_id']
    ]
    assert len(ok_chats) == 2
    assert [m['role'] for m in ok_chats[1]['attributes']['gen_ai.input.messages']] == [
        'user',
        'assistant',
        'tool',
        'tool',
    ]

    # Fallback subagent chat span is parented under invoke_agent and closed cleanly.
    fallback_chats = [
        s
        for s in spans
        if s['name'].startswith('chat')
        and s['parent']['span_id'] == root['context']['span_id']
        and s['attributes'].get('gen_ai.output.messages')
        == [{'role': 'assistant', 'parts': [{'type': 'text', 'content': 'Fallback reply'}]}]
    ]
    assert len(fallback_chats) == 1
    assert 'gen_ai.input.messages' not in fallback_chats[0]['attributes']


@pytest.mark.anyio
async def test_concurrent_conversations_with_subagents_stay_isolated(exporter: TestExporter) -> None:
    """Two concurrent top-level conversations that each spawn a subagent do not mix spans or histories."""

    async def make_stream(label: str) -> list[Any]:
        async def stream(_client: ClaudeSDKClient, ctx: HookContext) -> AsyncIterator[Any]:
            agent_id = f'agent_{label}'
            tool_id = f'read_{label}'
            yield AssistantMessage(
                content=[ToolUseBlock(id=agent_id, name='Agent', input={'prompt': f'Sub {label}'})],
                model='claude-haiku-4-5',
            )
            await anyio.sleep(0)
            await pre_tool_use_hook({'tool_name': 'Agent', 'tool_input': {'prompt': f'Sub {label}'}}, agent_id, ctx)
            yield UserMessage(content=f'Sub prompt {label}', parent_tool_use_id=agent_id)
            await anyio.sleep(0)
            yield AssistantMessage(
                content=[ToolUseBlock(id=tool_id, name='Read', input={'path': f'{label}.txt'})],
                model='claude-haiku-4-5',
                parent_tool_use_id=agent_id,
            )
            await pre_tool_use_hook({'tool_name': 'Read', 'tool_input': {'path': f'{label}.txt'}}, tool_id, ctx)
            await anyio.sleep(0)
            await post_tool_use_hook({'tool_name': 'Read', 'tool_response': f'data {label}'}, tool_id, ctx)
            yield UserMessage(
                content=[ToolResultBlock(tool_use_id=tool_id, content=f'data {label}')],
                parent_tool_use_id=agent_id,
            )
            yield AssistantMessage(
                content=[TextBlock(text=f'Sub done {label}')],
                model='claude-haiku-4-5',
                parent_tool_use_id=agent_id,
            )
            await post_tool_use_hook({'tool_name': 'Agent', 'tool_response': f'Sub done {label}'}, agent_id, ctx)
            yield UserMessage(content=[ToolResultBlock(tool_use_id=agent_id, content=f'Sub done {label}')])
            yield AssistantMessage(content=[TextBlock(text=f'Main done {label}')], model='claude-haiku-4-5')
            yield _result_message(stop_reason='end_turn')

        return await _run_fake_conversation(f'Main prompt {label}', stream)

    async with anyio.create_task_group() as tg:
        tg.start_soon(make_stream, 'A')
        tg.start_soon(make_stream, 'B')

    assert _get_states() == []

    spans = exporter.exported_spans_as_dict(parse_json_attributes=True)
    for label in ('A', 'B'):
        agent_span = next(
            s
            for s in spans
            if s['name'] == 'execute_tool Agent' and s['attributes']['gen_ai.tool.call.id'] == f'agent_{label}'
        )
        read_span = next(
            s
            for s in spans
            if s['name'] == 'execute_tool Read' and s['attributes']['gen_ai.tool.call.id'] == f'read_{label}'
        )
        assert read_span['parent']['span_id'] == agent_span['context']['span_id']
        sub_chats = [
            s
            for s in sorted(spans, key=lambda s: s['start_time'])
            if s['name'].startswith('chat') and s['parent']['span_id'] == agent_span['context']['span_id']
        ]
        assert len(sub_chats) == 2
        assert sub_chats[0]['attributes']['gen_ai.input.messages'] == [
            {'role': 'user', 'parts': [{'type': 'text', 'content': f'Sub prompt {label}'}]}
        ]


def test_user_message_to_input_messages() -> None:
    assert _user_message_to_input_messages(UserMessage(content='hello')) == [
        {'role': 'user', 'parts': [{'type': 'text', 'content': 'hello'}]}
    ]
    assert _user_message_to_input_messages(UserMessage(content='')) == []
    assert _user_message_to_input_messages(UserMessage(content=[TextBlock(text='hi')])) == [
        {'role': 'user', 'parts': [{'type': 'text', 'content': 'hi'}]}
    ]
    assert _user_message_to_input_messages(UserMessage(content=[ToolResultBlock(tool_use_id='t1', content='ok')])) == []
    assert _user_message_to_input_messages(UserMessage(content=None)) == []  # type: ignore[arg-type]


@pytest.mark.anyio
@pytest.mark.parametrize('failure', [False, True], ids=['success', 'failure'])
@pytest.mark.parametrize('late_kind', ['user', 'assistant'])
async def test_late_subagent_messages_after_agent_ended_without_messages(
    exporter: TestExporter, failure: bool, late_kind: str
) -> None:
    """A subagent message after the Agent tool has finished creates no new span, even if no earlier message arrived."""
    late: Any = (
        UserMessage(content='late prompt', parent_tool_use_id='agent')
        if late_kind == 'user'
        else AssistantMessage(
            content=[TextBlock(text='late answer')], model='claude-haiku-4-5', parent_tool_use_id='agent'
        )
    )

    async def stream(_client: ClaudeSDKClient, ctx: HookContext) -> AsyncIterator[Any]:
        yield AssistantMessage(
            content=[ToolUseBlock(id='agent', name='Agent', input={'prompt': 'Do task'})], model='claude-haiku-4-5'
        )
        await pre_tool_use_hook({'tool_name': 'Agent', 'tool_input': {'prompt': 'Do task'}}, 'agent', ctx)
        if failure:
            await post_tool_use_failure_hook({'tool_name': 'Agent', 'error': 'failed'}, 'agent', ctx)
        else:
            await post_tool_use_hook({'tool_name': 'Agent', 'tool_response': 'done'}, 'agent', ctx)
        yield UserMessage(content=[ToolResultBlock(tool_use_id='agent', content='done', is_error=failure)])
        yield late
        if late_kind == 'user':
            # A following assistant message must not turn the ignored user message into a chat span either.
            yield AssistantMessage(
                content=[TextBlock(text='later answer')], model='claude-haiku-4-5', parent_tool_use_id='agent'
            )
        assert len(_get_states()) == 1
        yield AssistantMessage(content=[TextBlock(text='main answer')], model='claude-haiku-4-5')
        yield _result_message(stop_reason='end_turn')

    received = await _run_fake_conversation('Main prompt', stream)

    assert any(msg is late for msg in received)
    assert _get_states() == []
    spans = exporter.exported_spans_as_dict(parse_json_attributes=True)
    by_id = {s['context']['span_id']: s for s in spans}
    assert [(s['name'], _span_parent_name(s, by_id)) for s in sorted(spans, key=lambda s: s['start_time'])] == [
        ('invoke_agent', None),
        ('chat claude-haiku-4-5', 'invoke_agent'),
        ('execute_tool Agent', 'invoke_agent'),
        ('chat claude-haiku-4-5', 'invoke_agent'),
    ]
    outputs = [
        part['content']
        for s in sorted(spans, key=lambda s: s['start_time'])
        if s['name'].startswith('chat')
        for m in s['attributes'].get('gen_ai.output.messages', [])
        for part in m['parts']
        if part['type'] == 'text'
    ]
    assert outputs == ['main answer']


@pytest.mark.anyio
@pytest.mark.parametrize('failure', [False, True], ids=['success', 'failure'])
@pytest.mark.parametrize('processed_before_hook', [0, 1, 2])
async def test_subagent_messages_processed_after_agent_hook_are_kept(
    exporter: TestExporter, failure: bool, processed_before_hook: int
) -> None:
    """The post hook can run before a slow consumer reads the subagent's messages."""

    async def stream(_client: ClaudeSDKClient, ctx: HookContext) -> AsyncIterator[Any]:
        yield AssistantMessage(
            content=[ToolUseBlock(id='agent', name='Agent', input={'prompt': 'Do task'})], model='claude-haiku-4-5'
        )
        await pre_tool_use_hook({'tool_name': 'Agent', 'tool_input': {'prompt': 'Do task'}}, 'agent', ctx)
        messages: list[Any] = [
            UserMessage(content='Subagent prompt', parent_tool_use_id='agent'),
            AssistantMessage(
                content=[ToolUseBlock(id='inner', name='Agent', input={'prompt': 'Inner'})],
                model='claude-haiku-4-5',
                parent_tool_use_id='agent',
            ),
        ]
        for msg in messages[:processed_before_hook]:
            yield msg
        if processed_before_hook == 2:
            await pre_tool_use_hook({'tool_name': 'Agent', 'tool_input': {'prompt': 'Inner'}}, 'inner', ctx)
            yield AssistantMessage(
                content=[TextBlock(text='Inner partial')], model='claude-haiku-4-5', parent_tool_use_id='inner'
            )
        if failure:
            await post_tool_use_failure_hook({'tool_name': 'Agent', 'error': 'failed'}, 'agent', ctx)
        else:
            await post_tool_use_hook({'tool_name': 'Agent', 'tool_response': 'done'}, 'agent', ctx)
        for msg in messages[processed_before_hook:]:
            yield msg
        yield UserMessage(
            content=[ToolResultBlock(tool_use_id='inner', content='inner done')], parent_tool_use_id='agent'
        )
        yield AssistantMessage(
            content=[TextBlock(text='Subagent answer')], model='claude-haiku-4-5', parent_tool_use_id='agent'
        )
        yield UserMessage(content=[ToolResultBlock(tool_use_id='agent', content='done', is_error=failure)])
        assert len(_get_states()) == 1
        yield AssistantMessage(
            content=[TextBlock(text='Really late')], model='claude-haiku-4-5', parent_tool_use_id='agent'
        )
        yield AssistantMessage(content=[TextBlock(text='Main answer')], model='claude-haiku-4-5')
        yield _result_message()

    await _run_fake_conversation('Main prompt', stream)

    assert _get_states() == []
    spans = exporter.exported_spans_as_dict(parse_json_attributes=True)
    agent = next(
        s for s in spans if s['name'] == 'execute_tool Agent' and s['attributes']['gen_ai.tool.call.id'] == 'agent'
    )
    chats = [
        s
        for s in sorted(spans, key=lambda s: s['start_time'])
        if s['name'].startswith('chat') and s['parent'] and s['parent']['span_id'] == agent['context']['span_id']
    ]
    assert len(chats) == 2
    assert chats[0]['attributes']['gen_ai.input.messages'] == [
        {'role': 'user', 'parts': [{'type': 'text', 'content': 'Subagent prompt'}]}
    ]
    assert chats[1]['attributes']['gen_ai.input.messages'][0] == chats[0]['attributes']['gen_ai.input.messages'][0]
    assert chats[1]['attributes']['gen_ai.output.messages'] == [
        {'role': 'assistant', 'parts': [{'type': 'text', 'content': 'Subagent answer'}]}
    ]
    assert 'Really late' not in json.dumps([s['attributes'].get('gen_ai.output.messages') for s in spans])


@pytest.mark.anyio
@pytest.mark.parametrize(
    'launch',
    ['hook', 'result_before_hook', 'no_hooks', 'started_before_hook'],
)
@pytest.mark.parametrize('completion', ['task_notification', 'task_updated'])
async def test_background_subagent_is_traced_until_task_finishes(
    exporter: TestExporter, launch: str, completion: str
) -> None:
    """Background agents return from the Agent tool before the subagent does its work."""
    launched: dict[str, Any] = {'isAsync': True, 'status': 'async_launched', 'agentId': 'a1'}

    async def stream(_client: ClaudeSDKClient, ctx: HookContext) -> AsyncIterator[Any]:
        yield SystemMessage(subtype='init', data={})
        yield AssistantMessage(
            content=[ToolUseBlock(id='agent', name='Agent', input={'prompt': 'Background task'})],
            model='claude-haiku-4-5',
        )
        if launch != 'no_hooks':
            await pre_tool_use_hook({'tool_name': 'Agent', 'tool_input': {'prompt': 'Background task'}}, 'agent', ctx)
        yield SystemMessage(
            subtype='task_started', data={'task_id': 'task1', 'tool_use_id': 'agent', 'is_backgrounded': True}
        )
        yield UserMessage(content='Main user message')
        if launch == 'started_before_hook':
            yield UserMessage(content='Background prompt', parent_tool_use_id='agent')
        if launch in ('hook', 'started_before_hook'):
            await post_tool_use_hook({'tool_name': 'Agent', 'tool_response': launched}, 'agent', ctx)
        yield UserMessage(content=[ToolResultBlock(tool_use_id='agent', content='launched')], tool_use_result=launched)
        if launch == 'result_before_hook':
            await post_tool_use_hook({'tool_name': 'Agent', 'tool_response': launched}, 'agent', ctx)

        if launch != 'started_before_hook':
            yield UserMessage(content='Background prompt', parent_tool_use_id='agent')
        yield AssistantMessage(
            content=[ToolUseBlock(id='read', name='Read', input={'path': 'note.txt'})],
            model='claude-haiku-4-5',
            parent_tool_use_id='agent',
        )
        if launch != 'no_hooks':
            await pre_tool_use_hook({'tool_name': 'Read', 'tool_input': {'path': 'note.txt'}}, 'read', ctx)
            await post_tool_use_hook({'tool_name': 'Read', 'tool_response': 'note'}, 'read', ctx)
        yield UserMessage(content=[ToolResultBlock(tool_use_id='read', content='note')], parent_tool_use_id='agent')
        yield SystemMessage(subtype='task_updated', data={'task_id': 'task1', 'patch': {'status': 'running'}})
        # A terminal notification for an unrelated task does not end this subagent.
        yield SystemMessage(subtype='task_notification', data={'task_id': 'unknown', 'status': 'completed'})
        yield SystemMessage(
            subtype='task_notification', data={'task_id': 'foreground', 'tool_use_id': 'other', 'status': 'completed'}
        )
        yield AssistantMessage(
            content=[TextBlock(text='Background answer')], model='claude-haiku-4-5', parent_tool_use_id='agent'
        )

        if completion == 'task_notification':
            yield SystemMessage(
                subtype='task_notification',
                data={'task_id': 'task1', 'tool_use_id': 'agent', 'status': 'completed'},
            )
        else:
            yield SystemMessage(subtype='task_updated', data={'task_id': 'task1', 'patch': {'status': 'completed'}})
        assert len(_get_states()) == 1
        yield AssistantMessage(
            content=[TextBlock(text='Really late')], model='claude-haiku-4-5', parent_tool_use_id='agent'
        )
        yield AssistantMessage(content=[TextBlock(text='Main answer')], model='claude-haiku-4-5')
        yield _result_message()

    await _run_fake_conversation('Main prompt', stream)

    assert _get_states() == []
    spans = exporter.exported_spans_as_dict(parse_json_attributes=True)
    by_id = {s['context']['span_id']: s for s in spans}
    parent = next(s for s in spans if s['name'] == ('invoke_agent' if launch == 'no_hooks' else 'execute_tool Agent'))
    chats = [
        s
        for s in sorted(spans, key=lambda s: s['start_time'])
        if s['name'].startswith('chat')
        and (s['attributes'].get('gen_ai.input.messages') or [{}])[0]
        == {'role': 'user', 'parts': [{'type': 'text', 'content': 'Background prompt'}]}
    ]
    assert len(chats) == 2
    for chat in chats:
        assert chat['parent']['span_id'] == parent['context']['span_id']
    assert chats[1]['attributes']['gen_ai.output.messages'] == [
        {'role': 'assistant', 'parts': [{'type': 'text', 'content': 'Background answer'}]}
    ]
    if launch != 'no_hooks':
        read = next(s for s in spans if s['name'] == 'execute_tool Read')
        assert _span_parent_name(read, by_id) == 'execute_tool Agent'
    assert 'Really late' not in json.dumps([s['attributes'].get('gen_ai.output.messages') for s in spans])


@pytest.mark.anyio
@pytest.mark.parametrize('failure', [False, True], ids=['success', 'failure'])
async def test_agent_hook_after_parent_received_tool_result(exporter: TestExporter, failure: bool) -> None:
    """If the consumer sees the tool result before the post hook runs, the subagent still stays closed."""

    async def stream(_client: ClaudeSDKClient, ctx: HookContext) -> AsyncIterator[Any]:
        yield AssistantMessage(
            content=[
                ToolUseBlock(id='agent1', name='Agent', input={}),
                ToolUseBlock(id='agent2', name='Agent', input={}),
            ],
            model='claude-haiku-4-5',
        )
        for agent in ('agent1', 'agent2'):
            await pre_tool_use_hook({'tool_name': 'Agent', 'tool_input': {}}, agent, ctx)
        yield AssistantMessage(
            content=[TextBlock(text='answer')], model='claude-haiku-4-5', parent_tool_use_id='agent1'
        )
        for agent in ('agent1', 'agent2'):
            yield UserMessage(content=[ToolResultBlock(tool_use_id=agent, content='done')])
            if failure:
                await post_tool_use_failure_hook({'tool_name': 'Agent', 'error': 'failed'}, agent, ctx)
            else:
                await post_tool_use_hook({'tool_name': 'Agent', 'tool_response': 'done'}, agent, ctx)
            yield AssistantMessage(
                content=[TextBlock(text='Really late')], model='claude-haiku-4-5', parent_tool_use_id=agent
            )
        yield AssistantMessage(content=[TextBlock(text='Main answer')], model='claude-haiku-4-5')
        yield _result_message()

    await _run_fake_conversation('Main prompt', stream)
    spans = exporter.exported_spans_as_dict(parse_json_attributes=True)
    outputs = json.dumps([s['attributes'].get('gen_ai.output.messages') for s in spans])
    assert 'Really late' not in outputs
    assert 'Main answer' in outputs
    assert len([s for s in spans if s['name'] == 'execute_tool Agent']) == 2


@pytest.mark.anyio
@pytest.mark.parametrize('consumer_delay', [0.0, 0.3])
async def test_subagent_delayed_consumer_cassette(
    monkeypatch: pytest.MonkeyPatch, exporter: TestExporter, tmp_path: Path, consumer_delay: float
) -> None:
    """Replay subagent messages and hooks through the real SDK transport with a slow consumer."""
    cassette = json.loads((CASSETTES_DIR / 'tool_use_conversation.json').read_text())
    messages: list[dict[str, Any]] = cassette['messages']

    def recv(message: dict[str, Any]) -> dict[str, Any]:
        return {'direction': 'recv', 'message': message}

    def assistant(content: list[dict[str, Any]], parent: str | None = None) -> dict[str, Any]:
        return recv(
            {
                'type': 'assistant',
                'message': {'model': 'claude-haiku-4-5', 'role': 'assistant', 'content': content},
                'parent_tool_use_id': parent,
            }
        )

    def user(content: list[dict[str, Any]], parent: str | None = None) -> dict[str, Any]:
        return recv({'type': 'user', 'message': {'role': 'user', 'content': content}, 'parent_tool_use_id': parent})

    def hook(callback: str, event: str, **kwargs: Any) -> list[dict[str, Any]]:
        request_id = f'request_{event}'
        return [
            recv(
                {
                    'type': 'control_request',
                    'request_id': request_id,
                    'request': {
                        'subtype': 'hook_callback',
                        'callback_id': callback,
                        'input': {'hook_event_name': event, 'tool_name': 'Agent', 'tool_use_id': 'agent', **kwargs},
                        'tool_use_id': 'agent',
                    },
                }
            ),
            {
                'direction': 'send',
                'message': {
                    'type': 'control_response',
                    'response': {'subtype': 'success', 'request_id': request_id, 'response': {}},
                },
            },
        ]

    cassette['messages'] = [
        *messages[:3],
        assistant([{'type': 'tool_use', 'id': 'agent', 'name': 'Agent', 'input': {'prompt': 'Subagent prompt'}}]),
        *hook('hook_0', 'PreToolUse', tool_input={'prompt': 'Subagent prompt'}),
        user([{'type': 'text', 'text': 'Subagent prompt'}], 'agent'),
        assistant([{'type': 'text', 'text': 'Subagent answer'}], 'agent'),
        *hook('hook_1', 'PostToolUse', tool_response='Subagent answer'),
        user([{'type': 'tool_result', 'tool_use_id': 'agent', 'content': 'Subagent answer'}]),
        assistant([{'type': 'text', 'text': 'Really late'}], 'agent'),
        assistant([{'type': 'text', 'text': 'Main answer'}]),
        messages[-1],
    ]
    path = tmp_path / 'subagent.json'
    path.write_text(json.dumps(cassette))
    client = _make_client('tool_use_conversation.json', monkeypatch=monkeypatch)
    monkeypatch.setenv('CASSETTE_PATH', str(path))
    try:
        await client.connect()
        await client.query('List files in the current directory')
        async for msg in client.receive_response():
            if (
                consumer_delay
                and isinstance(msg, AssistantMessage)
                and any(isinstance(block, ToolUseBlock) for block in msg.content)
            ):
                with anyio.fail_after(5):
                    while not any(s.name == 'execute_tool Agent' for s in exporter.exported_spans):
                        await anyio.sleep(0.01)
    finally:
        await _close_sdk_streams(client)
        await client.disconnect()

    spans = exporter.exported_spans_as_dict(parse_json_attributes=True)
    by_id = {s['context']['span_id']: s for s in spans}
    subagent_chats = [
        s
        for s in spans
        if s['attributes'].get('gen_ai.output.messages')
        == [{'role': 'assistant', 'parts': [{'type': 'text', 'content': 'Subagent answer'}]}]
    ]
    assert len(subagent_chats) == 1
    assert _span_parent_name(subagent_chats[0], by_id) == 'execute_tool Agent'
    assert subagent_chats[0]['attributes']['gen_ai.input.messages'] == [
        {'role': 'user', 'parts': [{'type': 'text', 'content': 'Subagent prompt'}]}
    ]
    assert 'Really late' not in json.dumps([s['attributes'].get('gen_ai.output.messages') for s in spans])


@pytest.mark.anyio
async def test_subagent_delayed_consumer_mid_turn_not_split_by_finish_tool(exporter: TestExporter) -> None:
    """PostToolUse(Agent) firing between ThinkingBlock and TextBlock of a subagent turn must not split the chat span."""

    async def stream(_client: ClaudeSDKClient, ctx: HookContext) -> AsyncIterator[Any]:
        yield AssistantMessage(
            content=[ToolUseBlock(id='agent1', name='Agent', input={'prompt': 'sub'})],
            model='claude-haiku-4-5',
        )
        await pre_tool_use_hook({'tool_name': 'Agent', 'tool_input': {'prompt': 'sub'}}, 'agent1', ctx)
        yield UserMessage(content='Think then answer', parent_tool_use_id='agent1')
        yield AssistantMessage(
            content=[ThinkingBlock(thinking='reasoning...', signature='sig')],
            model='claude-haiku-4-5',
            parent_tool_use_id='agent1',
        )
        # Consumer is delayed here; PostToolUse(Agent) runs before the consumer reads TextBlock of the same turn.
        await post_tool_use_hook({'tool_name': 'Agent', 'tool_response': 'final'}, 'agent1', ctx)
        yield AssistantMessage(
            content=[TextBlock(text='final')],
            model='claude-haiku-4-5',
            parent_tool_use_id='agent1',
        )
        yield UserMessage(content=[ToolResultBlock(tool_use_id='agent1', content='final')])
        yield AssistantMessage(content=[TextBlock(text='done')], model='claude-haiku-4-5')
        yield _result_message()

    await _run_fake_conversation('Ask subagent', stream)

    assert _get_states() == []
    spans = exporter.exported_spans_as_dict(parse_json_attributes=True)
    by_id = {s['context']['span_id']: s for s in spans}
    agent_span = next(s for s in spans if s['name'] == 'execute_tool Agent')
    sub_chats = [
        s
        for s in sorted(spans, key=lambda s: s['start_time'])
        if s['name'].startswith('chat') and _span_parent_name(s, by_id) == 'execute_tool Agent'
    ]
    assert len(sub_chats) == 1
    assert sub_chats[0]['attributes']['gen_ai.input.messages'] == [
        {'role': 'user', 'parts': [{'type': 'text', 'content': 'Think then answer'}]}
    ]
    assert sub_chats[0]['attributes']['gen_ai.output.messages'] == [
        {
            'role': 'assistant',
            'parts': [
                {'type': 'reasoning', 'content': 'reasoning...'},
                {'type': 'text', 'content': 'final'},
            ],
        }
    ]
    assert sub_chats[0]['end_time'] <= agent_span['end_time']
    assert sub_chats[0]['end_time'] > sub_chats[0]['start_time']


@pytest.mark.anyio
async def test_nested_background_subagent_without_hooks_parents_under_outer_subagent(
    exporter: TestExporter,
) -> None:
    """A background subagent launched by a nested subagent without hooks falls back to the outer subagent, not root."""
    launched: dict[str, Any] = {'isAsync': True, 'status': 'async_launched', 'agentId': 'bg1'}

    async def stream(_client: ClaudeSDKClient, ctx: HookContext) -> AsyncIterator[Any]:
        yield AssistantMessage(
            content=[ToolUseBlock(id='agent_outer', name='Agent', input={'prompt': 'Outer'})],
            model='claude-haiku-4-5',
        )
        await pre_tool_use_hook({'tool_name': 'Agent', 'tool_input': {'prompt': 'Outer'}}, 'agent_outer', ctx)
        yield UserMessage(content='Outer prompt', parent_tool_use_id='agent_outer')
        yield AssistantMessage(
            content=[ToolUseBlock(id='agent_bg', name='Agent', input={'prompt': 'Inner bg'})],
            model='claude-haiku-4-5',
            parent_tool_use_id='agent_outer',
        )
        # No hooks fire for agent_bg; outer subagent receives the async_launched tool result directly.
        yield UserMessage(
            content=[ToolResultBlock(tool_use_id='agent_bg', content='launched')],
            tool_use_result=launched,
            parent_tool_use_id='agent_outer',
        )
        yield UserMessage(content='Inner bg prompt', parent_tool_use_id='agent_bg')
        yield AssistantMessage(
            content=[TextBlock(text='Inner bg answer')],
            model='claude-haiku-4-5',
            parent_tool_use_id='agent_bg',
        )
        yield SystemMessage(
            subtype='task_notification',
            data={'task_id': 'task_bg', 'tool_use_id': 'agent_bg', 'status': 'completed'},
        )
        yield AssistantMessage(
            content=[TextBlock(text='Outer done')],
            model='claude-haiku-4-5',
            parent_tool_use_id='agent_outer',
        )
        await post_tool_use_hook({'tool_name': 'Agent', 'tool_response': 'Outer done'}, 'agent_outer', ctx)
        yield UserMessage(content=[ToolResultBlock(tool_use_id='agent_outer', content='Outer done')])
        yield AssistantMessage(content=[TextBlock(text='Main done')], model='claude-haiku-4-5')
        yield _result_message()

    await _run_fake_conversation('Main prompt', stream)

    assert _get_states() == []
    spans = exporter.exported_spans_as_dict(parse_json_attributes=True)
    outer_agent_span = next(s for s in spans if s['name'] == 'execute_tool Agent')
    bg_chats = [
        s
        for s in spans
        if s['name'].startswith('chat')
        and s['attributes'].get('gen_ai.output.messages')
        == [{'role': 'assistant', 'parts': [{'type': 'text', 'content': 'Inner bg answer'}]}]
    ]
    assert len(bg_chats) == 1
    assert bg_chats[0]['parent']['span_id'] == outer_agent_span['context']['span_id']


@pytest.mark.anyio
async def test_regular_tool_result_before_post_hook_refreshes_chat_input(exporter: TestExporter) -> None:
    """If a tool result UserMessage is consumed before PostToolUse runs, the open chat span still gets the result."""

    async def stream(_client: ClaudeSDKClient, ctx: HookContext) -> AsyncIterator[Any]:
        yield AssistantMessage(
            content=[ToolUseBlock(id='bash1', name='Bash', input={'cmd': 'ls'})],
            model='claude-haiku-4-5',
        )
        await pre_tool_use_hook({'tool_name': 'Bash', 'tool_input': {'cmd': 'ls'}}, 'bash1', ctx)
        yield UserMessage(content=[ToolResultBlock(tool_use_id='bash1', content='file.txt')])
        await post_tool_use_hook({'tool_name': 'Bash', 'tool_response': 'file.txt'}, 'bash1', ctx)
        yield AssistantMessage(content=[TextBlock(text='Done')], model='claude-haiku-4-5')
        yield _result_message()

    await _run_fake_conversation('List files', stream)

    spans = exporter.exported_spans_as_dict(parse_json_attributes=True)
    chats = [s for s in sorted(spans, key=lambda s: s['start_time']) if s['name'].startswith('chat')]
    assert len(chats) == 2
    assert chats[1]['attributes']['gen_ai.input.messages'] == [
        {'role': 'user', 'parts': [{'type': 'text', 'content': 'List files'}]},
        {
            'role': 'assistant',
            'parts': [{'type': 'tool_call', 'id': 'bash1', 'name': 'Bash', 'arguments': {'cmd': 'ls'}}],
        },
        {
            'role': 'tool',
            'parts': [{'type': 'tool_call_response', 'id': 'bash1', 'name': 'Bash', 'response': 'file.txt'}],
        },
    ]


@pytest.mark.anyio
async def test_background_agent_result_before_post_hook_refreshes_chat_input(exporter: TestExporter) -> None:
    """If a background Agent tool result UserMessage precedes PostToolUse, the next chat span still gets the result."""
    launched: dict[str, Any] = {'isAsync': True, 'status': 'async_launched', 'agentId': 'a1'}

    async def stream(_client: ClaudeSDKClient, ctx: HookContext) -> AsyncIterator[Any]:
        yield AssistantMessage(
            content=[ToolUseBlock(id='agent1', name='Agent', input={'prompt': 'bg'})],
            model='claude-haiku-4-5',
        )
        await pre_tool_use_hook({'tool_name': 'Agent', 'tool_input': {'prompt': 'bg'}}, 'agent1', ctx)
        yield UserMessage(
            content=[ToolResultBlock(tool_use_id='agent1', content='launched')],
            tool_use_result=launched,
        )
        await post_tool_use_hook({'tool_name': 'Agent', 'tool_response': launched}, 'agent1', ctx)
        yield AssistantMessage(content=[TextBlock(text='Main answer')], model='claude-haiku-4-5')
        yield _result_message()

    await _run_fake_conversation('Run bg', stream)

    spans = exporter.exported_spans_as_dict(parse_json_attributes=True)
    chats = [s for s in sorted(spans, key=lambda s: s['start_time']) if s['name'].startswith('chat')]
    assert len(chats) == 2
    assert chats[1]['attributes']['gen_ai.input.messages'] == [
        {'role': 'user', 'parts': [{'type': 'text', 'content': 'Run bg'}]},
        {
            'role': 'assistant',
            'parts': [{'type': 'tool_call', 'id': 'agent1', 'name': 'Agent', 'arguments': {'prompt': 'bg'}}],
        },
        {
            'role': 'tool',
            'parts': [{'type': 'tool_call_response', 'id': 'agent1', 'name': 'Agent', 'response': launched}],
        },
    ]


@pytest.mark.anyio
async def test_subagent_tool_result_before_post_hook_keeps_result(exporter: TestExporter) -> None:
    """Inside a subagent, a tool result UserMessage preceding PostToolUse still appears in the next chat span."""

    async def stream(_client: ClaudeSDKClient, ctx: HookContext) -> AsyncIterator[Any]:
        yield AssistantMessage(
            content=[ToolUseBlock(id='agent1', name='Agent', input={'prompt': 'sub'})],
            model='claude-haiku-4-5',
        )
        await pre_tool_use_hook({'tool_name': 'Agent', 'tool_input': {'prompt': 'sub'}}, 'agent1', ctx)
        yield UserMessage(content='Read note.txt', parent_tool_use_id='agent1')
        yield AssistantMessage(
            content=[ToolUseBlock(id='read1', name='Read', input={'path': 'note.txt'})],
            model='claude-haiku-4-5',
            parent_tool_use_id='agent1',
        )
        await pre_tool_use_hook({'tool_name': 'Read', 'tool_input': {'path': 'note.txt'}}, 'read1', ctx)
        yield UserMessage(
            content=[ToolResultBlock(tool_use_id='read1', content='pumpkin')],
            parent_tool_use_id='agent1',
        )
        await post_tool_use_hook({'tool_name': 'Read', 'tool_response': 'pumpkin'}, 'read1', ctx)
        yield AssistantMessage(
            content=[TextBlock(text='pumpkin')],
            model='claude-haiku-4-5',
            parent_tool_use_id='agent1',
        )
        await post_tool_use_hook({'tool_name': 'Agent', 'tool_response': 'pumpkin'}, 'agent1', ctx)
        yield UserMessage(content=[ToolResultBlock(tool_use_id='agent1', content='pumpkin')])
        yield AssistantMessage(content=[TextBlock(text='pumpkin')], model='claude-haiku-4-5')
        yield _result_message()

    await _run_fake_conversation('Ask subagent', stream)

    spans = exporter.exported_spans_as_dict(parse_json_attributes=True)
    sub_chats = [
        s
        for s in sorted(spans, key=lambda s: s['start_time'])
        if s['name'].startswith('chat')
        and (s['attributes'].get('gen_ai.input.messages') or [{}])[0]
        == {'role': 'user', 'parts': [{'type': 'text', 'content': 'Read note.txt'}]}
    ]
    assert len(sub_chats) == 2
    assert sub_chats[1]['attributes']['gen_ai.input.messages'] == [
        {'role': 'user', 'parts': [{'type': 'text', 'content': 'Read note.txt'}]},
        {
            'role': 'assistant',
            'parts': [{'type': 'tool_call', 'id': 'read1', 'name': 'Read', 'arguments': {'path': 'note.txt'}}],
        },
        {
            'role': 'tool',
            'parts': [{'type': 'tool_call_response', 'id': 'read1', 'name': 'Read', 'response': 'pumpkin'}],
        },
    ]
