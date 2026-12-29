from __future__ import annotations

import contextvars
import os
from typing import Any

import numpy as np
import pytest
from dirty_equals import IsInt, IsPartialDict, IsStr
from inline_snapshot import snapshot
from openai import AsyncOpenAI
from openai.types.responses import Response

import logfire
from logfire._internal.exporters.test import TestExporter

pytest.importorskip('agents', reason='openai-agents requires a newer pydantic', exc_type=ImportError)

from agents import (
    Agent,
    AgentSpanData,
    CustomSpanData,
    FileSearchTool,
    FunctionSpanData,
    GenerationSpanData,
    GuardrailFunctionOutput,
    GuardrailSpanData,
    HandoffSpanData,
    InputGuardrailTripwireTriggered,
    OpenAIChatCompletionsModel,
    Runner,
    SpanData,
    SpeechGroupSpanData,
    SpeechSpanData,
    TranscriptionSpanData,
    agent_span,
    custom_span,
    function_tool,
    generation_span,
    get_current_span,
    get_current_trace,
    input_guardrail,
    trace,
)
from agents.tracing import get_trace_provider
from agents.tracing.span_data import MCPListToolsSpanData, ResponseSpanData, TaskSpanData, TurnSpanData
from agents.tracing.spans import NoOpSpan
from agents.tracing.traces import NoOpTrace
from agents.voice import AudioInput, SingleAgentVoiceWorkflow, VoicePipeline

from logfire._internal.integrations import openai_agents
from logfire._internal.integrations.openai_agents import LogfireSpanWrapper, LogfireTraceWrapper

os.environ['OPENAI_DEFAULT_MODEL'] = 'gpt-4o'


def test_openai_agent_tracing(exporter: TestExporter):
    logfire.instrument_openai_agents()

    with logfire.span('logfire span 1'):
        assert get_current_trace() is None
        with trace('trace_name') as t:
            assert isinstance(t, LogfireTraceWrapper)
            assert get_current_trace() is t
            with logfire.span('logfire span 2'):
                assert get_current_span() is None
                with agent_span('agent_name') as s:
                    assert get_current_trace() is t
                    assert get_current_span() is s
                    assert isinstance(s, LogfireSpanWrapper)
                    logfire.info('Hi')
                assert get_current_span() is None
        assert get_current_trace() is None

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Hi',
                'context': {'trace_id': 1, 'span_id': 9, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'start_time': 5000000000,
                'end_time': 5000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'Hi',
                    'logfire.msg': 'Hi',
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_openai_agent_tracing',
                    'code.lineno': 123,
                },
            },
            {
                'name': 'Agent run: {name!r}',
                'context': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'start_time': 4000000000,
                'end_time': 6000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_openai_agent_tracing',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Agent run: {name!r}',
                    'logfire.span_type': 'span',
                    'name': 'agent_name',
                    'handoffs': 'null',
                    'tools': 'null',
                    'output_type': 'null',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'name': {},
                            'handoffs': {'type': 'null'},
                            'tools': {'type': 'null'},
                            'output_type': {'type': 'null'},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                        },
                    },
                    'logfire.msg': "Agent run: 'agent_name'",
                },
            },
            {
                'name': 'logfire span 2',
                'context': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'start_time': 3000000000,
                'end_time': 7000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_openai_agent_tracing',
                    'code.lineno': 123,
                    'logfire.msg_template': 'logfire span 2',
                    'logfire.msg': 'logfire span 2',
                    'logfire.span_type': 'span',
                },
            },
            {
                'name': 'OpenAI Agents trace: {name}',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 8000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_openai_agent_tracing',
                    'code.lineno': 123,
                    'name': 'trace_name',
                    'agent_trace_id': IsStr(),
                    'metadata': 'null',
                    'tracing': 'null',
                    'group_id': 'null',
                    'logfire.msg_template': 'OpenAI Agents trace: {name}',
                    'logfire.span_type': 'span',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'name': {},
                            'agent_trace_id': {},
                            'group_id': {'type': 'null'},
                            'metadata': {'type': 'null'},
                            'tracing': {'type': 'null'},
                        },
                    },
                    'logfire.msg': 'OpenAI Agents trace: trace_name',
                },
            },
            {
                'name': 'logfire span 1',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 9000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_openai_agent_tracing',
                    'code.lineno': 123,
                    'logfire.msg_template': 'logfire span 1',
                    'logfire.msg': 'logfire span 1',
                    'logfire.span_type': 'span',
                },
            },
        ]
    )


def test_openai_agent_tracing_manual_start_end(exporter: TestExporter):
    logfire.instrument_openai_agents()

    with logfire.span('logfire span 1'):
        t = trace('trace_name')
        assert isinstance(t, LogfireTraceWrapper)
        assert not t.span_helper.span.is_recording()
        assert get_current_trace() is None
        t.start(mark_as_current=True)
        assert t.span_helper.span.is_recording()
        assert get_current_trace() is t
        with logfire.span('logfire span 2'):
            s = agent_span('agent_name')
            assert isinstance(s, LogfireSpanWrapper)
            assert get_current_span() is None
            s.start(mark_as_current=True)
            assert get_current_span() is s

            s2 = agent_span('agent_name2')
            assert isinstance(s2, LogfireSpanWrapper)
            assert get_current_span() is s
            s2.start()
            assert get_current_span() is s

            logfire.info('Hi')

            s2.finish(reset_current=True)
            assert get_current_span() is s
            s.finish(reset_current=True)
            assert get_current_span() is None

        assert get_current_trace() is t
        t.finish(reset_current=True)
        assert get_current_trace() is None

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Hi',
                'context': {'trace_id': 1, 'span_id': 11, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'start_time': 6000000000,
                'end_time': 6000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'Hi',
                    'logfire.msg': 'Hi',
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_openai_agent_tracing_manual_start_end',
                    'code.lineno': 123,
                },
            },
            {
                'name': 'Agent run: {name!r}',
                'context': {'trace_id': 1, 'span_id': 9, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'start_time': 5000000000,
                'end_time': 7000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_openai_agent_tracing_manual_start_end',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Agent run: {name!r}',
                    'logfire.span_type': 'span',
                    'name': 'agent_name2',
                    'handoffs': 'null',
                    'tools': 'null',
                    'output_type': 'null',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'name': {},
                            'handoffs': {'type': 'null'},
                            'tools': {'type': 'null'},
                            'output_type': {'type': 'null'},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                        },
                    },
                    'logfire.msg': "Agent run: 'agent_name2'",
                },
            },
            {
                'name': 'Agent run: {name!r}',
                'context': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'start_time': 4000000000,
                'end_time': 8000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_openai_agent_tracing_manual_start_end',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Agent run: {name!r}',
                    'logfire.span_type': 'span',
                    'name': 'agent_name',
                    'handoffs': 'null',
                    'tools': 'null',
                    'output_type': 'null',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'name': {},
                            'handoffs': {'type': 'null'},
                            'tools': {'type': 'null'},
                            'output_type': {'type': 'null'},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                        },
                    },
                    'logfire.msg': "Agent run: 'agent_name'",
                },
            },
            {
                'name': 'logfire span 2',
                'context': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'start_time': 3000000000,
                'end_time': 9000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_openai_agent_tracing_manual_start_end',
                    'code.lineno': 123,
                    'logfire.msg_template': 'logfire span 2',
                    'logfire.msg': 'logfire span 2',
                    'logfire.span_type': 'span',
                },
            },
            {
                'name': 'OpenAI Agents trace: {name}',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 10000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_openai_agent_tracing_manual_start_end',
                    'code.lineno': 123,
                    'name': 'trace_name',
                    'agent_trace_id': IsStr(),
                    'metadata': 'null',
                    'tracing': 'null',
                    'group_id': 'null',
                    'logfire.msg_template': 'OpenAI Agents trace: {name}',
                    'logfire.span_type': 'span',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'name': {},
                            'agent_trace_id': {},
                            'group_id': {'type': 'null'},
                            'metadata': {'type': 'null'},
                            'tracing': {'type': 'null'},
                        },
                    },
                    'logfire.msg': 'OpenAI Agents trace: trace_name',
                },
            },
            {
                'name': 'logfire span 1',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 11000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_openai_agent_tracing_manual_start_end',
                    'code.lineno': 123,
                    'logfire.msg_template': 'logfire span 1',
                    'logfire.msg': 'logfire span 1',
                    'logfire.span_type': 'span',
                },
            },
        ]
    )


def test_generator_close(exporter: TestExporter, caplog: pytest.LogCaptureFixture):
    logfire.instrument_openai_agents()

    def traced_generator(name: str):
        with trace(name):
            with custom_span('span_name'):
                yield

    # Closed from the context that advanced it, e.g. by breaking out of a loop over it.
    generator = traced_generator('trace 1')
    next(generator)
    generator.close()
    assert get_current_span() is None
    assert get_current_trace() is None

    # So starting the next trace doesn't make openai-agents warn that a trace already exists.
    with trace('trace 2'):
        pass
    assert 'Trace already exists' not in caplog.text

    # Finalized from another context, which can't reset the context the generator ran in: no error.
    generator = traced_generator('trace 3')
    contextvars.copy_context().run(next, generator)
    generator.close()

    assert [span['name'] for span in exporter.exported_spans_as_dict()] == snapshot(
        [
            'Custom span: {name}',
            'OpenAI Agents trace: {name}',
            'OpenAI Agents trace: {name}',
            'Custom span: {name}',
            'OpenAI Agents trace: {name}',
        ]
    )


def test_manual_parents(exporter: TestExporter):
    logfire.instrument_openai_agents()

    t = trace('my_trace', trace_id='trace_123')
    t.start()
    s = agent_span('my_span', parent=t)
    s.start()
    with custom_span('my_custom_span', parent=s):
        pass
    s.finish()
    t.finish()

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Custom span: {name}',
                'context': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'start_time': 3000000000,
                'end_time': 4000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_manual_parents',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Custom span: {name}',
                    'logfire.span_type': 'span',
                    'name': 'my_custom_span',
                    'data': {},
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'logfire.msg': 'Custom span: my_custom_span',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'name': {},
                            'data': {'type': 'object'},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                        },
                    },
                },
            },
            {
                'name': 'Agent run: {name!r}',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 5000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_manual_parents',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Agent run: {name!r}',
                    'logfire.span_type': 'span',
                    'name': 'my_span',
                    'handoffs': 'null',
                    'tools': 'null',
                    'output_type': 'null',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'logfire.msg': "Agent run: 'my_span'",
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'name': {},
                            'handoffs': {'type': 'null'},
                            'tools': {'type': 'null'},
                            'output_type': {'type': 'null'},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                        },
                    },
                },
            },
            {
                'name': 'OpenAI Agents trace: {name}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 6000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_manual_parents',
                    'code.lineno': 123,
                    'name': 'my_trace',
                    'group_id': 'null',
                    'metadata': 'null',
                    'tracing': 'null',
                    'logfire.msg_template': 'OpenAI Agents trace: {name}',
                    'logfire.msg': 'OpenAI Agents trace: my_trace',
                    'logfire.span_type': 'span',
                    'agent_trace_id': 'trace_123',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'name': {},
                            'agent_trace_id': {},
                            'group_id': {'type': 'null'},
                            'metadata': {'type': 'null'},
                            'tracing': {'type': 'null'},
                        },
                    },
                },
            },
        ]
    )


def without_code_attrs(spans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    The Agents SDK runs some things in some weird async context that messes with getting consistent code attributes.

    This function removes the code attributes from the spans to make the tests more stable.
    It only does this if code.function is missing which is a sign of the problem.
    """
    return [
        {
            **span,
            'attributes': {
                k: v
                for k, v in span['attributes'].items()
                if 'code.function' in span['attributes'] or not k.startswith('code')
            },
        }
        for span in spans
    ]


def simplify_spans(spans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for span in spans:
        span['attributes'].pop('logfire.json_schema', None)
        span['attributes'].pop('logfire.metrics', None)
        if span['name'] == 'Responses API with {gen_ai.request.model!r}':
            # These are huge and constantly change when OpenAI updates
            assert isinstance(span['attributes'].pop('response'), dict)
            assert isinstance(span['attributes'].pop('model_settings'), dict)
        result.append(span)
    return without_code_attrs(result)


@pytest.mark.vcr()
@pytest.mark.anyio
async def test_responses(exporter: TestExporter, monkeypatch: pytest.MonkeyPatch):
    get_openai_usage_attributes = openai_agents.get_openai_usage_attributes

    def assert_provider_url(response: Any, base_url: str | None = None) -> dict[str, Any]:
        assert base_url == 'https://api.openai.com/v1/'
        return get_openai_usage_attributes(response, base_url)

    monkeypatch.setattr(openai_agents, 'get_openai_usage_attributes', assert_provider_url)
    logfire.instrument_openai_agents()

    @function_tool
    def random_number() -> int:
        return 4

    agent2 = Agent(name='agent2', instructions='Return double the number')
    agent1 = Agent(name='agent1', tools=[random_number], handoffs=[agent2])

    with logfire.instrument_openai():
        await Runner.run(agent1, input='Generate a random number then, hand off to agent2.')

    assert simplify_spans(exporter.exported_spans_as_dict(parse_json_attributes=True)) == snapshot(
        [
            {
                'name': 'Responses API with {gen_ai.request.model!r}',
                'context': {'trace_id': 1, 'span_id': 9, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'start_time': 5000000000,
                'end_time': 6000000000,
                'attributes': {
                    'logfire.msg_template': 'Responses API with {gen_ai.request.model!r}',
                    'logfire.span_type': 'span',
                    'logfire.msg': "Responses API with 'gpt-4o'",
                    'response_id': 'resp_67ced68228748191b31ea5d9172a7b4b',
                    'usage': {
                        'requests': 1,
                        'input_tokens': 0,
                        'output_tokens': 0,
                        'total_tokens': 0,
                        'input_tokens_details': {
                            'cache_write_tokens': 0,
                            'cached_tokens': 0,
                            'cache_write_tokens_details': None,
                        },
                        'output_tokens_details': {'reasoning_tokens': 0},
                    },
                    'gen_ai.request.model': 'gpt-4o',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.response.model': 'gpt-4o-2024-08-06',
                    'gen_ai.system': 'openai',
                    'gen_ai.response.id': 'resp_67ced68228748191b31ea5d9172a7b4b',
                    'gen_ai.response.finish_reasons': ['tool_calls'],
                    'gen_ai.operation.name': 'chat',
                    'raw_input': [{'content': 'Generate a random number then, hand off to agent2.', 'role': 'user'}],
                    'events': [
                        {
                            'event.name': 'gen_ai.user.message',
                            'content': 'Generate a random number then, hand off to agent2.',
                            'role': 'user',
                        },
                        {
                            'event.name': 'gen_ai.assistant.message',
                            'role': 'assistant',
                            'tool_calls': [
                                {
                                    'id': 'call_vwqy7HyGGnNht9NNfxMnnouY',
                                    'type': 'function',
                                    'function': {'name': 'random_number', 'arguments': '{}'},
                                }
                            ],
                        },
                        {
                            'event.name': 'gen_ai.assistant.message',
                            'role': 'assistant',
                            'tool_calls': [
                                {
                                    'id': 'call_oEA0MnUXCwKevx8txteoopNL',
                                    'type': 'function',
                                    'function': {'name': 'transfer_to_agent2', 'arguments': '{}'},
                                }
                            ],
                        },
                    ],
                },
            },
            {
                'name': 'Function: {name}',
                'context': {'trace_id': 1, 'span_id': 11, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'start_time': 7000000000,
                'end_time': 8000000000,
                'attributes': {
                    'logfire.msg_template': 'Function: {name}',
                    'logfire.span_type': 'span',
                    'logfire.msg': 'Function: random_number',
                    'name': 'random_number',
                    'input': {},
                    'mcp_data': 'null',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'output': 4,
                },
            },
            {
                'name': 'Handoff: {from_agent} → {to_agent}',
                'context': {'trace_id': 1, 'span_id': 13, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'start_time': 9000000000,
                'end_time': 10000000000,
                'attributes': {
                    'logfire.msg_template': 'Handoff: {from_agent} → {to_agent}',
                    'logfire.span_type': 'span',
                    'logfire.msg': 'Handoff: agent1 → agent2',
                    'from_agent': 'agent1',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'to_agent': 'agent2',
                },
            },
            {
                'name': 'Turn {turn} for agent agent1',
                'context': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'start_time': 4000000000,
                'end_time': 11000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_responses',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Turn {turn} for agent agent1',
                    'logfire.span_type': 'span',
                    'type': 'custom',
                    'logfire.msg': 'Turn 1 for agent agent1',
                    'sdk_span_type': 'turn',
                    'gen_ai.provider.name': 'openai',
                    'turn': 1,
                    'agent_name': 'agent1',
                    'usage': {
                        'input_tokens': 0,
                        'output_tokens': 0,
                        'cached_input_tokens': 0,
                        'cache_write_input_tokens': 0,
                    },
                    'name': 'turn',
                    'gen_ai.system': 'openai',
                },
            },
            {
                'name': 'Agent run: {name!r}',
                'context': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'start_time': 3000000000,
                'end_time': 12000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_responses',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Agent run: {name!r}',
                    'logfire.span_type': 'span',
                    'name': 'agent1',
                    'handoffs': ['agent2'],
                    'tools': ['random_number'],
                    'output_type': 'str',
                    'logfire.msg': "Agent run: 'agent1'",
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.system': 'openai',
                },
            },
            {
                'name': 'Responses API with {gen_ai.request.model!r}',
                'context': {'trace_id': 1, 'span_id': 19, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 17, 'is_remote': False},
                'start_time': 15000000000,
                'end_time': 16000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_responses',
                    'code.lineno': 123,
                    'gen_ai.request.model': 'gpt-4o',
                    'logfire.msg_template': 'Responses API with {gen_ai.request.model!r}',
                    'logfire.span_type': 'span',
                    'response_id': 'resp_67ced68425f48191a5fb0c2b61cb27dd',
                    'usage': {
                        'requests': 1,
                        'input_tokens': 89,
                        'output_tokens': 18,
                        'total_tokens': 107,
                        'input_tokens_details': {
                            'cache_write_tokens': 0,
                            'cached_tokens': 0,
                            'cache_write_tokens_details': None,
                        },
                        'output_tokens_details': {'reasoning_tokens': 0},
                    },
                    'logfire.msg': "Responses API with 'gpt-4o'",
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.response.model': 'gpt-4o-2024-08-06',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.response.id': 'resp_67ced68425f48191a5fb0c2b61cb27dd',
                    'gen_ai.response.finish_reasons': ['stop'],
                    'operation.cost': 0.0004025,
                    'raw_input': [
                        {'content': 'Generate a random number then, hand off to agent2.', 'role': 'user'},
                        {
                            'arguments': '{}',
                            'call_id': 'call_vwqy7HyGGnNht9NNfxMnnouY',
                            'name': 'random_number',
                            'type': 'function_call',
                            'id': 'fc_67ced68352a48191aca3872f9376de86',
                            'status': 'completed',
                        },
                        {
                            'arguments': '{}',
                            'call_id': 'call_oEA0MnUXCwKevx8txteoopNL',
                            'name': 'transfer_to_agent2',
                            'type': 'function_call',
                            'id': 'fc_67ced683c8d88191b21be486e163e815',
                            'status': 'completed',
                        },
                        {'call_id': 'call_vwqy7HyGGnNht9NNfxMnnouY', 'output': '4', 'type': 'function_call_output'},
                        {
                            'call_id': 'call_oEA0MnUXCwKevx8txteoopNL',
                            'output': '{"assistant": "agent2"}',
                            'type': 'function_call_output',
                        },
                    ],
                    'gen_ai.usage.raw': {
                        'input_tokens': 89,
                        'input_tokens_details': {'cached_tokens': 0},
                        'output_tokens': 18,
                        'output_tokens_details': {'reasoning_tokens': 0},
                        'total_tokens': 107,
                    },
                    'events': [
                        {
                            'event.name': 'gen_ai.system.message',
                            'content': 'Return double the number',
                            'role': 'system',
                        },
                        {
                            'event.name': 'gen_ai.user.message',
                            'content': 'Generate a random number then, hand off to agent2.',
                            'role': 'user',
                        },
                        {
                            'event.name': 'gen_ai.assistant.message',
                            'role': 'assistant',
                            'tool_calls': [
                                {
                                    'id': 'call_vwqy7HyGGnNht9NNfxMnnouY',
                                    'type': 'function',
                                    'function': {'name': 'random_number', 'arguments': '{}'},
                                }
                            ],
                        },
                        {
                            'event.name': 'gen_ai.assistant.message',
                            'role': 'assistant',
                            'tool_calls': [
                                {
                                    'id': 'call_oEA0MnUXCwKevx8txteoopNL',
                                    'type': 'function',
                                    'function': {'name': 'transfer_to_agent2', 'arguments': '{}'},
                                }
                            ],
                        },
                        {
                            'event.name': 'gen_ai.tool.message',
                            'role': 'tool',
                            'id': 'call_vwqy7HyGGnNht9NNfxMnnouY',
                            'content': '4',
                            'name': 'random_number',
                        },
                        {
                            'event.name': 'gen_ai.tool.message',
                            'role': 'tool',
                            'id': 'call_oEA0MnUXCwKevx8txteoopNL',
                            'content': '{"assistant": "agent2"}',
                            'name': 'transfer_to_agent2',
                        },
                        {
                            'event.name': 'gen_ai.assistant.message',
                            'content': "The random number generated is 4, and it's been handed off to agent2.",
                            'role': 'assistant',
                        },
                    ],
                    'gen_ai.usage.input_tokens': 89,
                    'gen_ai.usage.output_tokens': 18,
                    'gen_ai.system': 'openai',
                },
            },
            {
                'name': 'Turn {turn} for agent agent2',
                'context': {'trace_id': 1, 'span_id': 17, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 15, 'is_remote': False},
                'start_time': 14000000000,
                'end_time': 17000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_responses',
                    'code.lineno': 123,
                    'name': 'turn',
                    'type': 'custom',
                    'gen_ai.system': 'openai',
                    'logfire.msg_template': 'Turn {turn} for agent agent2',
                    'sdk_span_type': 'turn',
                    'gen_ai.provider.name': 'openai',
                    'turn': 2,
                    'agent_name': 'agent2',
                    'usage': {
                        'input_tokens': 89,
                        'output_tokens': 18,
                        'cached_input_tokens': 0,
                        'cache_write_input_tokens': 0,
                    },
                    'logfire.msg': 'Turn 2 for agent agent2',
                    'logfire.span_type': 'span',
                },
            },
            {
                'name': 'Agent run: {name!r}',
                'context': {'trace_id': 1, 'span_id': 15, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'start_time': 13000000000,
                'end_time': 18000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_responses',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Agent run: {name!r}',
                    'logfire.span_type': 'span',
                    'name': 'agent2',
                    'handoffs': [],
                    'tools': [],
                    'output_type': 'str',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'logfire.msg': "Agent run: 'agent2'",
                },
            },
            {
                'name': 'Task: Agent workflow',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 19000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_responses',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Task: Agent workflow',
                    'logfire.span_type': 'span',
                    'type': 'custom',
                    'name': 'Agent workflow',
                    'sdk_span_type': 'task',
                    'gen_ai.provider.name': 'openai',
                    'usage': {
                        'input_tokens': 89,
                        'output_tokens': 18,
                        'cached_input_tokens': 0,
                        'cache_write_input_tokens': 0,
                        'requests': 2,
                        'total_tokens': 107,
                    },
                    'gen_ai.system': 'openai',
                    'logfire.msg': 'Task: Agent workflow',
                },
            },
            {
                'name': 'OpenAI Agents trace: {name}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 20000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_responses',
                    'code.lineno': 123,
                    'name': 'Agent workflow',
                    'group_id': 'null',
                    'metadata': 'null',
                    'tracing': 'null',
                    'logfire.msg_template': 'OpenAI Agents trace: {name}',
                    'logfire.msg': 'OpenAI Agents trace: Agent workflow',
                    'logfire.span_type': 'span',
                    'agent_trace_id': IsStr(),
                },
            },
        ]
    )


def test_tracing_disabled(exporter: TestExporter):
    with trace('my_trace', disabled=True) as t:
        assert isinstance(t, NoOpTrace)
        with agent_span('my_agent') as s:
            assert isinstance(s, NoOpSpan)

    assert not exporter.exported_spans


@pytest.mark.vcr()
@pytest.mark.anyio
async def test_input_guardrails(exporter: TestExporter):
    logfire.instrument_openai_agents()

    @input_guardrail
    async def zero_guardrail(_context: Any, _agent: Agent[Any], inp: Any) -> GuardrailFunctionOutput:
        return GuardrailFunctionOutput(output_info={'input': inp}, tripwire_triggered='0' in str(inp))

    agent = Agent[str](name='my_agent', input_guardrails=[zero_guardrail])

    await Runner.run(agent, '1+1?')
    assert simplify_spans(exporter.exported_spans_as_dict(parse_json_attributes=True)) == snapshot(
        [
            {
                'name': 'Guardrail {name!r} {triggered=}',
                'context': {'trace_id': 1, 'span_id': 9, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'start_time': 5000000000,
                'end_time': 6000000000,
                'attributes': {
                    'logfire.msg_template': 'Guardrail {name!r} {triggered=}',
                    'logfire.span_type': 'span',
                    'logfire.msg': "Guardrail 'zero_guardrail' triggered=False",
                    'name': 'zero_guardrail',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'triggered': False,
                },
            },
            {
                'name': 'Responses API with {gen_ai.request.model!r}',
                'context': {'trace_id': 1, 'span_id': 11, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'start_time': 7000000000,
                'end_time': 8000000000,
                'attributes': {
                    'logfire.msg_template': 'Responses API with {gen_ai.request.model!r}',
                    'logfire.span_type': 'span',
                    'logfire.msg': "Responses API with 'gpt-4o'",
                    'response_id': 'resp_67cee263c6e0819184efdc0fe2624cc8',
                    'usage': {
                        'requests': 1,
                        'input_tokens': 29,
                        'output_tokens': 9,
                        'total_tokens': 38,
                        'input_tokens_details': {
                            'cache_write_tokens': 0,
                            'cached_tokens': 0,
                            'cache_write_tokens_details': None,
                        },
                        'output_tokens_details': {'reasoning_tokens': 0},
                    },
                    'gen_ai.request.model': 'gpt-4o',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.response.model': 'gpt-4o-2024-08-06',
                    'gen_ai.system': 'openai',
                    'gen_ai.response.id': 'resp_67cee263c6e0819184efdc0fe2624cc8',
                    'gen_ai.response.finish_reasons': ['stop'],
                    'gen_ai.operation.name': 'chat',
                    'raw_input': [{'content': '1+1?', 'role': 'user'}],
                    'events': [
                        {'event.name': 'gen_ai.user.message', 'content': '1+1?', 'role': 'user'},
                        {'event.name': 'gen_ai.assistant.message', 'content': '1 + 1 equals 2.', 'role': 'assistant'},
                    ],
                    'gen_ai.usage.input_tokens': 29,
                    'gen_ai.usage.raw': {
                        'input_tokens': 29,
                        'input_tokens_details': {'cached_tokens': 0},
                        'output_tokens': 9,
                        'output_tokens_details': {'reasoning_tokens': 0},
                        'total_tokens': 38,
                    },
                    'operation.cost': 0.0001625,
                    'gen_ai.usage.output_tokens': 9,
                },
            },
            {
                'name': 'Turn {turn} for agent my_agent',
                'context': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'start_time': 4000000000,
                'end_time': 9000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_input_guardrails',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Turn {turn} for agent my_agent',
                    'logfire.span_type': 'span',
                    'type': 'custom',
                    'logfire.msg': 'Turn 1 for agent my_agent',
                    'sdk_span_type': 'turn',
                    'gen_ai.provider.name': 'openai',
                    'turn': 1,
                    'agent_name': 'my_agent',
                    'usage': {
                        'input_tokens': 29,
                        'output_tokens': 9,
                        'cached_input_tokens': 0,
                        'cache_write_input_tokens': 0,
                    },
                    'name': 'turn',
                    'gen_ai.system': 'openai',
                },
            },
            {
                'name': 'Agent run: {name!r}',
                'context': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'start_time': 3000000000,
                'end_time': 10000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_input_guardrails',
                    'code.lineno': 123,
                    'name': 'my_agent',
                    'handoffs': [],
                    'tools': [],
                    'output_type': 'str',
                    'gen_ai.system': 'openai',
                    'logfire.msg_template': 'Agent run: {name!r}',
                    'logfire.msg': "Agent run: 'my_agent'",
                    'gen_ai.provider.name': 'openai',
                    'logfire.span_type': 'span',
                },
            },
            {
                'name': 'Task: Agent workflow',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 11000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_input_guardrails',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Task: Agent workflow',
                    'logfire.span_type': 'span',
                    'type': 'custom',
                    'logfire.msg': 'Task: Agent workflow',
                    'sdk_span_type': 'task',
                    'gen_ai.provider.name': 'openai',
                    'usage': {
                        'input_tokens': 29,
                        'output_tokens': 9,
                        'cached_input_tokens': 0,
                        'cache_write_input_tokens': 0,
                        'requests': 1,
                        'total_tokens': 38,
                    },
                    'name': 'Agent workflow',
                    'gen_ai.system': 'openai',
                },
            },
            {
                'name': 'OpenAI Agents trace: {name}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 12000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_input_guardrails',
                    'code.lineno': 123,
                    'logfire.msg_template': 'OpenAI Agents trace: {name}',
                    'group_id': 'null',
                    'metadata': 'null',
                    'tracing': 'null',
                    'logfire.span_type': 'span',
                    'logfire.msg': 'OpenAI Agents trace: Agent workflow',
                    'name': 'Agent workflow',
                    'agent_trace_id': IsStr(),
                },
            },
        ]
    )

    exporter.exported_spans.clear()
    with pytest.raises(InputGuardrailTripwireTriggered):
        await Runner.run(agent, '0?')

    spans = exporter.exported_spans_as_dict(parse_json_attributes=True)
    # The model call runs concurrently with input guardrails. Depending on when it is
    # cancelled, the Agents SDK may or may not emit an incomplete Responses API span.
    # Assert the guardrail telemetry independently of that span and its effect on end times.
    spans = [span for span in spans if span['name'] != 'Responses API with {gen_ai.request.model!r}']
    assert simplify_spans(spans) == snapshot(
        [
            {
                'name': 'Guardrail {name!r} {triggered=}',
                'context': {'trace_id': 2, 'span_id': 21, 'is_remote': False},
                'parent': {'trace_id': 2, 'span_id': 19, 'is_remote': False},
                'start_time': 17000000000,
                'end_time': 18000000000,
                'attributes': {
                    'triggered': True,
                    'gen_ai.system': 'openai',
                    'name': 'zero_guardrail',
                    'logfire.msg_template': 'Guardrail {name!r} {triggered=}',
                    'logfire.msg': "Guardrail 'zero_guardrail' triggered=True",
                    'gen_ai.provider.name': 'openai',
                    'logfire.span_type': 'span',
                },
            },
            {
                'name': 'Turn {turn} for agent my_agent',
                'context': {'trace_id': 2, 'span_id': 19, 'is_remote': False},
                'parent': {'trace_id': 2, 'span_id': 17, 'is_remote': False},
                'start_time': 16000000000,
                'end_time': IsInt(),
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_input_guardrails',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Turn {turn} for agent my_agent',
                    'logfire.span_type': 'span',
                    'logfire.level_num': 17,
                    'type': 'custom',
                    'name': 'turn',
                    'sdk_span_type': 'turn',
                    'gen_ai.provider.name': 'openai',
                    'turn': 1,
                    'agent_name': 'my_agent',
                    'gen_ai.system': 'openai',
                    'error': {'message': 'Guardrail tripwire triggered', 'data': {'guardrail': 'zero_guardrail'}},
                    'logfire.msg': 'Turn 1 for agent my_agent failed: Guardrail tripwire triggered',
                },
            },
            {
                'name': 'Agent run: {name!r}',
                'context': {'trace_id': 2, 'span_id': 17, 'is_remote': False},
                'parent': {'trace_id': 2, 'span_id': 15, 'is_remote': False},
                'start_time': 15000000000,
                'end_time': IsInt(),
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_input_guardrails',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Agent run: {name!r}',
                    'logfire.span_type': 'span',
                    'name': 'my_agent',
                    'handoffs': [],
                    'tools': [],
                    'output_type': 'str',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'logfire.msg': "Agent run: 'my_agent'",
                },
            },
            {
                'name': 'Task: Agent workflow',
                'context': {'trace_id': 2, 'span_id': 15, 'is_remote': False},
                'parent': {'trace_id': 2, 'span_id': 13, 'is_remote': False},
                'start_time': 14000000000,
                'end_time': IsInt(),
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_input_guardrails',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Task: Agent workflow',
                    'logfire.span_type': 'span',
                    'type': 'custom',
                    'name': 'Agent workflow',
                    'sdk_span_type': 'task',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.system': 'openai',
                    'logfire.msg': 'Task: Agent workflow',
                },
            },
            {
                'name': 'OpenAI Agents trace: {name}',
                'context': {'trace_id': 2, 'span_id': 13, 'is_remote': False},
                'parent': None,
                'start_time': 13000000000,
                'end_time': IsInt(),
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_input_guardrails',
                    'code.lineno': 123,
                    'name': 'Agent workflow',
                    'group_id': 'null',
                    'metadata': 'null',
                    'tracing': 'null',
                    'logfire.msg_template': 'OpenAI Agents trace: {name}',
                    'logfire.msg': 'OpenAI Agents trace: Agent workflow',
                    'logfire.span_type': 'span',
                    'agent_trace_id': IsStr(),
                },
            },
        ]
    )


@pytest.mark.vcr()
@pytest.mark.anyio
async def test_chat_completions(exporter: TestExporter):
    logfire.instrument_openai_agents()

    model = OpenAIChatCompletionsModel('gpt-4o', AsyncOpenAI())
    agent = Agent[str](name='my_agent', model=model)
    with logfire.instrument_openai():
        await Runner.run(agent, '1+1?')
    assert simplify_spans(exporter.exported_spans_as_dict(parse_json_attributes=True)) == snapshot(
        [
            {
                'name': 'Chat completion with {gen_ai.request.model!r}',
                'context': {'trace_id': 1, 'span_id': 9, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'start_time': 5000000000,
                'end_time': 6000000000,
                'attributes': {
                    'logfire.msg_template': 'Chat completion with {gen_ai.request.model!r}',
                    'logfire.tags': ('LLM',),
                    'logfire.span_type': 'span',
                    'logfire.msg': "Chat completion with 'gpt-4o'",
                    'input': [{'role': 'user', 'content': '1+1?'}],
                    'output': [
                        {
                            'content': '1 + 1 = 2',
                            'refusal': None,
                            'role': 'assistant',
                            'audio': None,
                            'function_call': None,
                            'tool_calls': None,
                            'annotations': [],
                        }
                    ],
                    'model_config': IsPartialDict(),
                    'usage': {
                        'requests': 1,
                        'input_tokens': 11,
                        'output_tokens': 8,
                        'total_tokens': 19,
                        'input_tokens_details': {
                            'cache_write_tokens': 0,
                            'cached_tokens': 0,
                            'cache_write_tokens_details': None,
                        },
                        'output_tokens_details': {'reasoning_tokens': 0},
                    },
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.system': 'openai',
                    'gen_ai.request.model': 'gpt-4o',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.response.model': 'gpt-4o',
                    'gen_ai.usage.input_tokens': 11,
                    'gen_ai.usage.output_tokens': 8,
                    'request_data': {
                        'messages': [
                            {'role': 'user', 'content': '1+1?'},
                            {
                                'content': '1 + 1 = 2',
                                'refusal': None,
                                'role': 'assistant',
                                'annotations': [],
                                'audio': None,
                                'function_call': None,
                                'tool_calls': None,
                            },
                        ],
                        'model': 'gpt-4o',
                    },
                },
            },
            {
                'name': 'Turn {turn} for agent my_agent',
                'context': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'start_time': 4000000000,
                'end_time': 7000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_chat_completions',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Turn {turn} for agent my_agent',
                    'logfire.span_type': 'span',
                    'type': 'custom',
                    'logfire.msg': 'Turn 1 for agent my_agent',
                    'sdk_span_type': 'turn',
                    'gen_ai.provider.name': 'openai',
                    'turn': 1,
                    'agent_name': 'my_agent',
                    'usage': {
                        'input_tokens': 11,
                        'output_tokens': 8,
                        'cached_input_tokens': 0,
                        'cache_write_input_tokens': 0,
                    },
                    'name': 'turn',
                    'gen_ai.system': 'openai',
                },
            },
            {
                'name': 'Agent run: {name!r}',
                'context': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'start_time': 3000000000,
                'end_time': 8000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_chat_completions',
                    'code.lineno': 123,
                    'name': 'my_agent',
                    'handoffs': [],
                    'tools': [],
                    'output_type': 'str',
                    'gen_ai.system': 'openai',
                    'logfire.msg_template': 'Agent run: {name!r}',
                    'logfire.msg': "Agent run: 'my_agent'",
                    'gen_ai.provider.name': 'openai',
                    'logfire.span_type': 'span',
                },
            },
            {
                'name': 'Task: Agent workflow',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 9000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_chat_completions',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Task: Agent workflow',
                    'logfire.span_type': 'span',
                    'type': 'custom',
                    'name': 'Agent workflow',
                    'sdk_span_type': 'task',
                    'gen_ai.provider.name': 'openai',
                    'usage': {
                        'input_tokens': 11,
                        'output_tokens': 8,
                        'cached_input_tokens': 0,
                        'cache_write_input_tokens': 0,
                        'requests': 1,
                        'total_tokens': 19,
                    },
                    'gen_ai.system': 'openai',
                    'logfire.msg': 'Task: Agent workflow',
                },
            },
            {
                'name': 'OpenAI Agents trace: {name}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 10000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_chat_completions',
                    'code.lineno': 123,
                    'name': 'Agent workflow',
                    'group_id': 'null',
                    'metadata': 'null',
                    'tracing': 'null',
                    'logfire.msg_template': 'OpenAI Agents trace: {name}',
                    'logfire.msg': 'OpenAI Agents trace: Agent workflow',
                    'logfire.span_type': 'span',
                    'agent_trace_id': IsStr(),
                },
            },
        ]
    )


def test_custom_span(exporter: TestExporter):
    logfire.instrument_openai_agents()

    with trace('my_trace', trace_id='trace_123', group_id='456'):
        with custom_span('my_span') as s:
            s.span_data.name = 'my_span2'
            s.span_data.data = {'foo': 'bar'}

    assert exporter.exported_spans_as_dict(parse_json_attributes=True, _include_pending_spans=True) == snapshot(
        [
            {
                'name': 'OpenAI Agents trace: {name}',
                'context': {'trace_id': 1, 'span_id': 2, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 1000000000,
                'end_time': 1000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_custom_span',
                    'code.lineno': 123,
                    'name': 'my_trace',
                    'agent_trace_id': 'trace_123',
                    'group_id': '456',
                    'metadata': 'null',
                    'tracing': 'null',
                    'logfire.msg_template': 'OpenAI Agents trace: {name}',
                    'logfire.msg': 'OpenAI Agents trace: my_trace',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'name': {},
                            'agent_trace_id': {},
                            'group_id': {},
                            'metadata': {'type': 'null'},
                            'tracing': {'type': 'null'},
                        },
                    },
                    'logfire.span_type': 'pending_span',
                    'logfire.pending_parent_id': '0000000000000000',
                },
            },
            {
                'name': 'Custom span: {name}',
                'context': {'trace_id': 1, 'span_id': 4, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_custom_span',
                    'code.lineno': 123,
                    'name': 'my_span',
                    'data': {},
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'logfire.msg_template': 'Custom span: {name}',
                    'logfire.msg': 'Custom span: my_span',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'name': {},
                            'data': {'type': 'object'},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                        },
                    },
                    'logfire.span_type': 'pending_span',
                    'logfire.pending_parent_id': '0000000000000001',
                },
            },
            {
                'name': 'Custom span: {name}',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 3000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_custom_span',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Custom span: {name}',
                    'logfire.span_type': 'span',
                    'logfire.msg': 'Custom span: my_span2',
                    'name': 'my_span2',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'data': {'foo': 'bar'},
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'name': {},
                            'data': {'type': 'object'},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                        },
                    },
                },
            },
            {
                'name': 'OpenAI Agents trace: {name}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 4000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_custom_span',
                    'code.lineno': 123,
                    'name': 'my_trace',
                    'metadata': 'null',
                    'tracing': 'null',
                    'group_id': '456',
                    'logfire.msg_template': 'OpenAI Agents trace: {name}',
                    'logfire.msg': 'OpenAI Agents trace: my_trace',
                    'logfire.span_type': 'span',
                    'agent_trace_id': 'trace_123',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'name': {},
                            'agent_trace_id': {},
                            'group_id': {},
                            'metadata': {'type': 'null'},
                            'tracing': {'type': 'null'},
                        },
                    },
                },
            },
        ]
    )


def all_subclasses(cls: type) -> list[type]:
    result: list[type] = []
    for subclass in cls.__subclasses__():
        result += [subclass] + all_subclasses(subclass)
    return result


def test_unknown_span(exporter: TestExporter):
    logfire.instrument_openai_agents()

    class MySpanData(SpanData):
        def export(self):
            return {'foo': 'bar', 'type': self.type}

        @property
        def type(self) -> str:
            return 'my_span'

    with trace('my_trace', trace_id='trace_123', group_id='456') as t:
        assert t.name == 'my_trace'
        with get_trace_provider().create_span(span_data=MySpanData(), span_id='span_789') as s:
            assert s.trace_id == 'trace_123'
            assert s.span_id == 'span_789'
            assert s.parent_id is None
        s.finish()
    t.finish()

    assert t.export() == snapshot(
        {'object': 'trace', 'id': 'trace_123', 'workflow_name': 'my_trace', 'group_id': '456', 'metadata': None}
    )
    assert s.export() == snapshot(
        {
            'object': 'trace.span',
            'id': 'span_789',
            'trace_id': 'trace_123',
            'parent_id': None,
            'started_at': s.started_at,
            'ended_at': s.ended_at,
            'span_data': {'foo': 'bar', 'type': 'my_span'},
            'error': None,
        }
    )

    assert simplify_spans(exporter.exported_spans_as_dict(parse_json_attributes=True)) == snapshot(
        [
            {
                'name': 'OpenAI agents: {type} span',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 3000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_unknown_span',
                    'code.lineno': 123,
                    'logfire.msg_template': 'OpenAI agents: {type} span',
                    'logfire.span_type': 'span',
                    'logfire.msg': 'OpenAI agents: my_span span',
                    'foo': 'bar',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'type': 'my_span',
                },
            },
            {
                'name': 'OpenAI Agents trace: {name}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 4000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_unknown_span',
                    'code.lineno': 123,
                    'name': 'my_trace',
                    'metadata': 'null',
                    'tracing': 'null',
                    'logfire.msg_template': 'OpenAI Agents trace: {name}',
                    'logfire.msg': 'OpenAI Agents trace: my_trace',
                    'logfire.span_type': 'span',
                    'agent_trace_id': 'trace_123',
                    'group_id': '456',
                },
            },
        ]
    )

    assert set(all_subclasses(SpanData)) == {
        MySpanData,
        AgentSpanData,
        GuardrailSpanData,
        HandoffSpanData,
        GenerationSpanData,
        CustomSpanData,
        FunctionSpanData,
        ResponseSpanData,
        SpeechGroupSpanData,
        SpeechSpanData,
        TranscriptionSpanData,
        MCPListToolsSpanData,
        TaskSpanData,
        TurnSpanData,
    }, 'Need to update LogfireTraceProviderWrapper.create_span'


@pytest.mark.vcr()
@pytest.mark.anyio
async def test_responses_simple(exporter: TestExporter):
    logfire.instrument_openai_agents()

    agent1 = Agent(name='agent1')

    with trace('my_trace', trace_id='trace_123'):
        result = await Runner.run(agent1, input='2+2?')
        await Runner.run(agent1, input=result.to_input_list() + [{'role': 'user', 'content': '4?'}])

    assert simplify_spans(exporter.exported_spans_as_dict(parse_json_attributes=True)) == snapshot(
        [
            {
                'name': 'Responses API with {gen_ai.request.model!r}',
                'context': {'trace_id': 1, 'span_id': 9, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'start_time': 5000000000,
                'end_time': 6000000000,
                'attributes': {
                    'logfire.msg_template': 'Responses API with {gen_ai.request.model!r}',
                    'logfire.span_type': 'span',
                    'logfire.msg': "Responses API with 'gpt-4o'",
                    'response_id': 'resp_01544eeb9f4d9c9100699336d86b9481a1aeace2b855734b8a',
                    'usage': {
                        'requests': 1,
                        'input_tokens': 11,
                        'output_tokens': 8,
                        'total_tokens': 19,
                        'input_tokens_details': {
                            'cache_write_tokens': 0,
                            'cached_tokens': 0,
                            'cache_write_tokens_details': None,
                        },
                        'output_tokens_details': {'reasoning_tokens': 0},
                    },
                    'gen_ai.request.model': 'gpt-4o',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.response.model': 'gpt-4o-2024-08-06',
                    'gen_ai.system': 'openai',
                    'gen_ai.response.id': 'resp_01544eeb9f4d9c9100699336d86b9481a1aeace2b855734b8a',
                    'gen_ai.response.finish_reasons': ['stop'],
                    'gen_ai.operation.name': 'chat',
                    'raw_input': [{'content': '2+2?', 'role': 'user'}],
                    'events': [
                        {'event.name': 'gen_ai.user.message', 'content': '2+2?', 'role': 'user'},
                        {'event.name': 'gen_ai.assistant.message', 'content': '2 + 2 = 4', 'role': 'assistant'},
                    ],
                    'gen_ai.usage.input_tokens': 11,
                    'gen_ai.usage.raw': {
                        'input_tokens': 11,
                        'input_tokens_details': {'cached_tokens': 0},
                        'output_tokens': 8,
                        'output_tokens_details': {'reasoning_tokens': 0},
                        'total_tokens': 19,
                    },
                    'operation.cost': 0.0001075,
                    'gen_ai.usage.output_tokens': 8,
                },
            },
            {
                'name': 'Turn {turn} for agent agent1',
                'context': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'start_time': 4000000000,
                'end_time': 7000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_responses_simple',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Turn {turn} for agent agent1',
                    'logfire.span_type': 'span',
                    'type': 'custom',
                    'logfire.msg': 'Turn 1 for agent agent1',
                    'sdk_span_type': 'turn',
                    'gen_ai.provider.name': 'openai',
                    'turn': 1,
                    'agent_name': 'agent1',
                    'usage': {
                        'input_tokens': 11,
                        'output_tokens': 8,
                        'cached_input_tokens': 0,
                        'cache_write_input_tokens': 0,
                    },
                    'name': 'turn',
                    'gen_ai.system': 'openai',
                },
            },
            {
                'name': 'Agent run: {name!r}',
                'context': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'start_time': 3000000000,
                'end_time': 8000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_responses_simple',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Agent run: {name!r}',
                    'logfire.span_type': 'span',
                    'name': 'agent1',
                    'handoffs': [],
                    'tools': [],
                    'output_type': 'str',
                    'logfire.msg': "Agent run: 'agent1'",
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.system': 'openai',
                },
            },
            {
                'name': 'Task: Agent workflow',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 9000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_responses_simple',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Task: Agent workflow',
                    'logfire.span_type': 'span',
                    'type': 'custom',
                    'logfire.msg': 'Task: Agent workflow',
                    'sdk_span_type': 'task',
                    'gen_ai.provider.name': 'openai',
                    'usage': {
                        'input_tokens': 11,
                        'output_tokens': 8,
                        'cached_input_tokens': 0,
                        'cache_write_input_tokens': 0,
                        'requests': 1,
                        'total_tokens': 19,
                    },
                    'name': 'Agent workflow',
                    'gen_ai.system': 'openai',
                },
            },
            {
                'name': 'Responses API with {gen_ai.request.model!r}',
                'context': {'trace_id': 1, 'span_id': 17, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 15, 'is_remote': False},
                'start_time': 13000000000,
                'end_time': 14000000000,
                'attributes': {
                    'gen_ai.request.model': 'gpt-4o',
                    'response_id': 'resp_01544eeb9f4d9c9100699336da82d081a1a2b74cadabbd9a07',
                    'usage': {
                        'requests': 1,
                        'input_tokens': 28,
                        'output_tokens': 6,
                        'total_tokens': 34,
                        'input_tokens_details': {
                            'cache_write_tokens': 0,
                            'cached_tokens': 0,
                            'cache_write_tokens_details': None,
                        },
                        'output_tokens_details': {'reasoning_tokens': 0},
                    },
                    'gen_ai.system': 'openai',
                    'gen_ai.response.model': 'gpt-4o-2024-08-06',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.provider.name': 'openai',
                    'raw_input': [
                        {'content': '2+2?', 'role': 'user'},
                        {
                            'id': 'msg_01544eeb9f4d9c9100699336d96a4081a1ab96132d47d6fabe',
                            'content': [
                                {'annotations': [], 'text': '2 + 2 = 4', 'type': 'output_text', 'logprobs': []}
                            ],
                            'role': 'assistant',
                            'status': 'completed',
                            'type': 'message',
                        },
                        {'role': 'user', 'content': '4?'},
                    ],
                    'events': [
                        {'event.name': 'gen_ai.user.message', 'content': '2+2?', 'role': 'user'},
                        {'event.name': 'gen_ai.assistant.message', 'content': '2 + 2 = 4', 'role': 'assistant'},
                        {'event.name': 'gen_ai.user.message', 'content': '4?', 'role': 'user'},
                        {
                            'event.name': 'gen_ai.assistant.message',
                            'content': "Yes, that's correct!",
                            'role': 'assistant',
                        },
                    ],
                    'gen_ai.response.id': 'resp_01544eeb9f4d9c9100699336da82d081a1a2b74cadabbd9a07',
                    'gen_ai.response.finish_reasons': ['stop'],
                    'gen_ai.usage.input_tokens': 28,
                    'gen_ai.usage.output_tokens': 6,
                    'logfire.msg_template': 'Responses API with {gen_ai.request.model!r}',
                    'logfire.msg': "Responses API with 'gpt-4o'",
                    'gen_ai.usage.raw': {
                        'input_tokens': 28,
                        'input_tokens_details': {'cached_tokens': 0},
                        'output_tokens': 6,
                        'output_tokens_details': {'reasoning_tokens': 0},
                        'total_tokens': 34,
                    },
                    'operation.cost': 0.00013,
                    'logfire.span_type': 'span',
                },
            },
            {
                'name': 'Turn {turn} for agent agent1',
                'context': {'trace_id': 1, 'span_id': 15, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 13, 'is_remote': False},
                'start_time': 12000000000,
                'end_time': 15000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_responses_simple',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Turn {turn} for agent agent1',
                    'logfire.span_type': 'span',
                    'type': 'custom',
                    'name': 'turn',
                    'sdk_span_type': 'turn',
                    'gen_ai.provider.name': 'openai',
                    'turn': 1,
                    'agent_name': 'agent1',
                    'usage': {
                        'input_tokens': 28,
                        'output_tokens': 6,
                        'cached_input_tokens': 0,
                        'cache_write_input_tokens': 0,
                    },
                    'gen_ai.system': 'openai',
                    'logfire.msg': 'Turn 1 for agent agent1',
                },
            },
            {
                'name': 'Agent run: {name!r}',
                'context': {'trace_id': 1, 'span_id': 13, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 11, 'is_remote': False},
                'start_time': 11000000000,
                'end_time': 16000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_responses_simple',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Agent run: {name!r}',
                    'logfire.span_type': 'span',
                    'name': 'agent1',
                    'handoffs': [],
                    'tools': [],
                    'output_type': 'str',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'logfire.msg': "Agent run: 'agent1'",
                },
            },
            {
                'name': 'Task: Agent workflow',
                'context': {'trace_id': 1, 'span_id': 11, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 10000000000,
                'end_time': 17000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_responses_simple',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Task: Agent workflow',
                    'logfire.span_type': 'span',
                    'type': 'custom',
                    'name': 'Agent workflow',
                    'sdk_span_type': 'task',
                    'gen_ai.provider.name': 'openai',
                    'usage': {
                        'input_tokens': 28,
                        'output_tokens': 6,
                        'cached_input_tokens': 0,
                        'cache_write_input_tokens': 0,
                        'requests': 1,
                        'total_tokens': 34,
                    },
                    'gen_ai.system': 'openai',
                    'logfire.msg': 'Task: Agent workflow',
                },
            },
            {
                'name': 'OpenAI Agents trace: {name}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 18000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_responses_simple',
                    'code.lineno': 123,
                    'name': 'my_trace',
                    'group_id': 'null',
                    'metadata': 'null',
                    'tracing': 'null',
                    'logfire.msg_template': 'OpenAI Agents trace: {name}',
                    'logfire.msg': 'OpenAI Agents trace: my_trace',
                    'logfire.span_type': 'span',
                    'agent_trace_id': 'trace_123',
                },
            },
        ]
    )


@pytest.mark.vcr()
@pytest.mark.anyio
async def test_file_search(exporter: TestExporter):
    logfire.instrument_openai_agents()

    agent = Agent(
        name='agent',
        tools=[FileSearchTool(max_num_results=1, vector_store_ids=['vs_67cd9e6afeb4819198cbffafab95d8ba'])],
    )

    with trace('my_trace', trace_id='trace_123'):
        result = await Runner.run(agent, 'Who made Logfire?')
        await Runner.run(agent, input=result.to_input_list() + [{'role': 'user', 'content': '2+2?'}])

    assert simplify_spans(exporter.exported_spans_as_dict(parse_json_attributes=True)) == snapshot(
        [
            {
                'name': 'Responses API with {gen_ai.request.model!r}',
                'context': {'trace_id': 1, 'span_id': 9, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'start_time': 5000000000,
                'end_time': 6000000000,
                'attributes': {
                    'logfire.msg_template': 'Responses API with {gen_ai.request.model!r}',
                    'logfire.span_type': 'span',
                    'logfire.msg': "Responses API with 'gpt-4o'",
                    'response_id': 'resp_05cdfcc11457b63e0069933708a22881a08d070f84c840a8c8',
                    'usage': {
                        'requests': 1,
                        'input_tokens': 1144,
                        'output_tokens': 38,
                        'total_tokens': 1182,
                        'input_tokens_details': {
                            'cache_write_tokens': 0,
                            'cached_tokens': 0,
                            'cache_write_tokens_details': None,
                        },
                        'output_tokens_details': {'reasoning_tokens': 0},
                    },
                    'gen_ai.request.model': 'gpt-4o',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.response.model': 'gpt-4o-2024-08-06',
                    'gen_ai.system': 'openai',
                    'gen_ai.response.id': 'resp_05cdfcc11457b63e0069933708a22881a08d070f84c840a8c8',
                    'gen_ai.response.finish_reasons': ['stop'],
                    'gen_ai.operation.name': 'chat',
                    'raw_input': [{'content': 'Who made Logfire?', 'role': 'user'}],
                    'events': [
                        {'event.name': 'gen_ai.user.message', 'content': 'Who made Logfire?', 'role': 'user'},
                        {
                            'event.name': 'gen_ai.unknown',
                            'role': 'assistant',
                            'content': """\
file_search_call

See JSON for details\
""",
                            'data': {
                                'id': 'fs_05cdfcc11457b63e0069933709b8ec81a0b339e16bec80b213',
                                'queries': ['Who made Logfire?'],
                                'status': 'completed',
                                'type': 'file_search_call',
                                'results': None,
                            },
                        },
                        {
                            'event.name': 'gen_ai.assistant.message',
                            'content': 'Logfire is made by Pydantic.',
                            'role': 'assistant',
                        },
                    ],
                    'gen_ai.usage.input_tokens': 1144,
                    'gen_ai.usage.raw': {
                        'input_tokens': 1144,
                        'input_tokens_details': {'cached_tokens': 0},
                        'output_tokens': 38,
                        'output_tokens_details': {'reasoning_tokens': 0},
                        'total_tokens': 1182,
                    },
                    'operation.cost': 0.00324,
                    'gen_ai.usage.output_tokens': 38,
                },
            },
            {
                'name': 'Turn {turn} for agent agent',
                'context': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'start_time': 4000000000,
                'end_time': 7000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_file_search',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Turn {turn} for agent agent',
                    'logfire.span_type': 'span',
                    'type': 'custom',
                    'logfire.msg': 'Turn 1 for agent agent',
                    'sdk_span_type': 'turn',
                    'gen_ai.provider.name': 'openai',
                    'turn': 1,
                    'agent_name': 'agent',
                    'usage': {
                        'input_tokens': 1144,
                        'output_tokens': 38,
                        'cached_input_tokens': 0,
                        'cache_write_input_tokens': 0,
                    },
                    'name': 'turn',
                    'gen_ai.system': 'openai',
                },
            },
            {
                'name': 'Agent run: {name!r}',
                'context': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'start_time': 3000000000,
                'end_time': 8000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_file_search',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Agent run: {name!r}',
                    'logfire.span_type': 'span',
                    'name': 'agent',
                    'handoffs': [],
                    'tools': ['file_search'],
                    'output_type': 'str',
                    'logfire.msg': "Agent run: 'agent'",
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.system': 'openai',
                },
            },
            {
                'name': 'Task: Agent workflow',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 9000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_file_search',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Task: Agent workflow',
                    'logfire.span_type': 'span',
                    'type': 'custom',
                    'logfire.msg': 'Task: Agent workflow',
                    'sdk_span_type': 'task',
                    'gen_ai.provider.name': 'openai',
                    'usage': {
                        'input_tokens': 1144,
                        'output_tokens': 38,
                        'cached_input_tokens': 0,
                        'cache_write_input_tokens': 0,
                        'requests': 1,
                        'total_tokens': 1182,
                    },
                    'name': 'Agent workflow',
                    'gen_ai.system': 'openai',
                },
            },
            {
                'name': 'Responses API with {gen_ai.request.model!r}',
                'context': {'trace_id': 1, 'span_id': 17, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 15, 'is_remote': False},
                'start_time': 13000000000,
                'end_time': 14000000000,
                'attributes': {
                    'gen_ai.request.model': 'gpt-4o',
                    'response_id': 'resp_05cdfcc11457b63e006993370c20d881a0ac8a9082d4d1b977',
                    'usage': {
                        'requests': 1,
                        'input_tokens': 862,
                        'output_tokens': 10,
                        'total_tokens': 872,
                        'input_tokens_details': {
                            'cache_write_tokens': 0,
                            'cached_tokens': 0,
                            'cache_write_tokens_details': None,
                        },
                        'output_tokens_details': {'reasoning_tokens': 0},
                    },
                    'gen_ai.system': 'openai',
                    'gen_ai.response.model': 'gpt-4o-2024-08-06',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.provider.name': 'openai',
                    'raw_input': [
                        {'content': 'Who made Logfire?', 'role': 'user'},
                        {
                            'id': 'fs_05cdfcc11457b63e0069933709b8ec81a0b339e16bec80b213',
                            'queries': ['Who made Logfire?'],
                            'status': 'completed',
                            'type': 'file_search_call',
                            'results': None,
                        },
                        {
                            'id': 'msg_05cdfcc11457b63e006993370ae66881a0bddd68b7a653056f',
                            'content': [
                                {
                                    'annotations': [
                                        {
                                            'file_id': 'file-CmKZQn5qLRRgcAjS61GSqv',
                                            'filename': 'test.txt',
                                            'index': 27,
                                            'type': 'file_citation',
                                        }
                                    ],
                                    'text': 'Logfire is made by Pydantic.',
                                    'type': 'output_text',
                                    'logprobs': [],
                                }
                            ],
                            'role': 'assistant',
                            'status': 'completed',
                            'type': 'message',
                        },
                        {'role': 'user', 'content': '2+2?'},
                    ],
                    'events': [
                        {'event.name': 'gen_ai.user.message', 'content': 'Who made Logfire?', 'role': 'user'},
                        {
                            'event.name': 'gen_ai.unknown',
                            'role': 'unknown',
                            'content': """\
file_search_call

See JSON for details\
""",
                            'data': {
                                'id': 'fs_05cdfcc11457b63e0069933709b8ec81a0b339e16bec80b213',
                                'queries': ['Who made Logfire?'],
                                'status': 'completed',
                                'type': 'file_search_call',
                                'results': None,
                            },
                        },
                        {
                            'event.name': 'gen_ai.assistant.message',
                            'content': 'Logfire is made by Pydantic.',
                            'role': 'assistant',
                        },
                        {'event.name': 'gen_ai.user.message', 'content': '2+2?', 'role': 'user'},
                        {'event.name': 'gen_ai.assistant.message', 'content': '2 + 2 equals 4.', 'role': 'assistant'},
                    ],
                    'gen_ai.response.id': 'resp_05cdfcc11457b63e006993370c20d881a0ac8a9082d4d1b977',
                    'gen_ai.response.finish_reasons': ['stop'],
                    'gen_ai.usage.input_tokens': 862,
                    'gen_ai.usage.output_tokens': 10,
                    'logfire.msg_template': 'Responses API with {gen_ai.request.model!r}',
                    'logfire.msg': "Responses API with 'gpt-4o'",
                    'gen_ai.usage.raw': {
                        'input_tokens': 862,
                        'input_tokens_details': {'cached_tokens': 0},
                        'output_tokens': 10,
                        'output_tokens_details': {'reasoning_tokens': 0},
                        'total_tokens': 872,
                    },
                    'operation.cost': 0.002255,
                    'logfire.span_type': 'span',
                },
            },
            {
                'name': 'Turn {turn} for agent agent',
                'context': {'trace_id': 1, 'span_id': 15, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 13, 'is_remote': False},
                'start_time': 12000000000,
                'end_time': 15000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_file_search',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Turn {turn} for agent agent',
                    'logfire.span_type': 'span',
                    'type': 'custom',
                    'name': 'turn',
                    'sdk_span_type': 'turn',
                    'gen_ai.provider.name': 'openai',
                    'turn': 1,
                    'agent_name': 'agent',
                    'usage': {
                        'input_tokens': 862,
                        'output_tokens': 10,
                        'cached_input_tokens': 0,
                        'cache_write_input_tokens': 0,
                    },
                    'gen_ai.system': 'openai',
                    'logfire.msg': 'Turn 1 for agent agent',
                },
            },
            {
                'name': 'Agent run: {name!r}',
                'context': {'trace_id': 1, 'span_id': 13, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 11, 'is_remote': False},
                'start_time': 11000000000,
                'end_time': 16000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_file_search',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Agent run: {name!r}',
                    'logfire.span_type': 'span',
                    'name': 'agent',
                    'handoffs': [],
                    'tools': ['file_search'],
                    'output_type': 'str',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'logfire.msg': "Agent run: 'agent'",
                },
            },
            {
                'name': 'Task: Agent workflow',
                'context': {'trace_id': 1, 'span_id': 11, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 10000000000,
                'end_time': 17000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_file_search',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Task: Agent workflow',
                    'logfire.span_type': 'span',
                    'type': 'custom',
                    'name': 'Agent workflow',
                    'sdk_span_type': 'task',
                    'gen_ai.provider.name': 'openai',
                    'usage': {
                        'input_tokens': 862,
                        'output_tokens': 10,
                        'cached_input_tokens': 0,
                        'cache_write_input_tokens': 0,
                        'requests': 1,
                        'total_tokens': 872,
                    },
                    'gen_ai.system': 'openai',
                    'logfire.msg': 'Task: Agent workflow',
                },
            },
            {
                'name': 'OpenAI Agents trace: {name}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 18000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_file_search',
                    'code.lineno': 123,
                    'name': 'my_trace',
                    'group_id': 'null',
                    'metadata': 'null',
                    'tracing': 'null',
                    'logfire.msg_template': 'OpenAI Agents trace: {name}',
                    'logfire.msg': 'OpenAI Agents trace: my_trace',
                    'logfire.span_type': 'span',
                    'agent_trace_id': 'trace_123',
                },
            },
        ]
    )


@pytest.mark.vcr()
@pytest.mark.anyio
async def test_function_tool_exception(exporter: TestExporter):
    logfire.instrument_openai_agents()

    @function_tool
    def tool():
        raise RuntimeError("Ouch, don't do that again!")

    agent = Agent(name='Start Agent', tools=[tool])
    await Runner.run(agent, input='Call the tool.')

    assert simplify_spans(exporter.exported_spans_as_dict(parse_json_attributes=True)) == snapshot(
        [
            {
                'name': 'Responses API with {gen_ai.request.model!r}',
                'context': {'trace_id': 1, 'span_id': 9, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'start_time': 5000000000,
                'end_time': 6000000000,
                'attributes': {
                    'gen_ai.request.model': 'gpt-4o',
                    'logfire.msg_template': 'Responses API with {gen_ai.request.model!r}',
                    'logfire.span_type': 'span',
                    'response_id': 'resp_67d17435ebcc8191b68300d26c22b0f90273f8a636c82b58',
                    'usage': {
                        'requests': 1,
                        'input_tokens': 244,
                        'output_tokens': 10,
                        'total_tokens': 254,
                        'input_tokens_details': {
                            'cache_write_tokens': 0,
                            'cached_tokens': 0,
                            'cache_write_tokens_details': None,
                        },
                        'output_tokens_details': {'reasoning_tokens': 0},
                    },
                    'gen_ai.response.model': 'gpt-4o-2024-08-06',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.response.id': 'resp_67d17435ebcc8191b68300d26c22b0f90273f8a636c82b58',
                    'gen_ai.system': 'openai',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.response.finish_reasons': ['tool_calls'],
                    'raw_input': [{'content': 'Call the tool.', 'role': 'user'}],
                    'events': [
                        {'event.name': 'gen_ai.user.message', 'content': 'Call the tool.', 'role': 'user'},
                        {
                            'event.name': 'gen_ai.assistant.message',
                            'role': 'assistant',
                            'tool_calls': [
                                {
                                    'id': 'call_OpJ32C09GImFzxYLe01MiOOd',
                                    'type': 'function',
                                    'function': {'name': 'tool', 'arguments': '{}'},
                                }
                            ],
                        },
                    ],
                    'gen_ai.usage.input_tokens': 244,
                    'gen_ai.usage.output_tokens': 10,
                    'gen_ai.usage.raw': {
                        'input_tokens': 244,
                        'input_tokens_details': {'cached_tokens': 0},
                        'output_tokens': 10,
                        'output_tokens_details': {'reasoning_tokens': 0},
                        'total_tokens': 254,
                    },
                    'operation.cost': 0.00071,
                    'logfire.msg': "Responses API with 'gpt-4o'",
                },
            },
            {
                'name': 'Function: {name}',
                'context': {'trace_id': 1, 'span_id': 11, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'start_time': 7000000000,
                'end_time': 9000000000,
                'attributes': {
                    'logfire.msg_template': 'Function: {name}',
                    'logfire.span_type': 'span',
                    'logfire.level_num': 17,
                    'name': 'tool',
                    'input': {},
                    'output': "An error occurred while running the tool. Please try again. Error: Ouch, don't do that again!",
                    'mcp_data': 'null',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'error': {
                        'message': 'Error running tool (non-fatal)',
                        'data': {'tool_name': 'tool', 'error': "Ouch, don't do that again!"},
                    },
                    'logfire.msg': 'Function: tool failed: Error running tool (non-fatal)',
                },
                'events': [
                    {
                        'name': 'exception',
                        'timestamp': 8000000000,
                        'attributes': {
                            'exception.type': 'RuntimeError',
                            'exception.message': "Ouch, don't do that again!",
                            'exception.stacktrace': "RuntimeError: Ouch, don't do that again!",
                            'exception.escaped': 'False',
                        },
                    }
                ],
            },
            {
                'name': 'Turn {turn} for agent Start Agent',
                'context': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'start_time': 4000000000,
                'end_time': 10000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_function_tool_exception',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Turn {turn} for agent Start Agent',
                    'type': 'custom',
                    'name': 'turn',
                    'logfire.span_type': 'span',
                    'sdk_span_type': 'turn',
                    'gen_ai.provider.name': 'openai',
                    'turn': 1,
                    'agent_name': 'Start Agent',
                    'usage': {
                        'input_tokens': 244,
                        'output_tokens': 10,
                        'cached_input_tokens': 0,
                        'cache_write_input_tokens': 0,
                    },
                    'gen_ai.system': 'openai',
                    'logfire.msg': 'Turn 1 for agent Start Agent',
                },
            },
            {
                'name': 'Responses API with {gen_ai.request.model!r}',
                'context': {'trace_id': 1, 'span_id': 15, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 13, 'is_remote': False},
                'start_time': 12000000000,
                'end_time': 13000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_function_tool_exception',
                    'code.lineno': 123,
                    'gen_ai.request.model': 'gpt-4o',
                    'logfire.msg_template': 'Responses API with {gen_ai.request.model!r}',
                    'logfire.span_type': 'span',
                    'response_id': 'resp_67d17436e29481919a2bd269518a8a3e0273f8a636c82b58',
                    'usage': {
                        'requests': 1,
                        'input_tokens': 283,
                        'output_tokens': 30,
                        'total_tokens': 313,
                        'input_tokens_details': {
                            'cache_write_tokens': 0,
                            'cached_tokens': 0,
                            'cache_write_tokens_details': None,
                        },
                        'output_tokens_details': {'reasoning_tokens': 0},
                    },
                    'gen_ai.response.model': 'gpt-4o-2024-08-06',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.response.id': 'resp_67d17436e29481919a2bd269518a8a3e0273f8a636c82b58',
                    'gen_ai.operation.name': 'chat',
                    'raw_input': [
                        {'content': 'Call the tool.', 'role': 'user'},
                        {
                            'arguments': '{}',
                            'call_id': 'call_OpJ32C09GImFzxYLe01MiOOd',
                            'name': 'tool',
                            'type': 'function_call',
                            'id': 'fc_67d1743683b4819192c2f0487f38fa280273f8a636c82b58',
                            'status': 'completed',
                        },
                        {
                            'call_id': 'call_OpJ32C09GImFzxYLe01MiOOd',
                            'output': "An error occurred while running the tool. Please try again. Error: Ouch, don't do that again!",
                            'type': 'function_call_output',
                        },
                    ],
                    'gen_ai.response.finish_reasons': ['stop'],
                    'events': [
                        {'event.name': 'gen_ai.user.message', 'content': 'Call the tool.', 'role': 'user'},
                        {
                            'event.name': 'gen_ai.assistant.message',
                            'role': 'assistant',
                            'tool_calls': [
                                {
                                    'id': 'call_OpJ32C09GImFzxYLe01MiOOd',
                                    'type': 'function',
                                    'function': {'name': 'tool', 'arguments': '{}'},
                                }
                            ],
                        },
                        {
                            'event.name': 'gen_ai.tool.message',
                            'role': 'tool',
                            'id': 'call_OpJ32C09GImFzxYLe01MiOOd',
                            'content': "An error occurred while running the tool. Please try again. Error: Ouch, don't do that again!",
                            'name': 'tool',
                        },
                        {
                            'event.name': 'gen_ai.assistant.message',
                            'content': 'It seems there was an error when trying to call the tool. If you need help with something specific, feel free to let me know!',
                            'role': 'assistant',
                        },
                    ],
                    'gen_ai.usage.input_tokens': 283,
                    'gen_ai.usage.output_tokens': 30,
                    'gen_ai.system': 'openai',
                    'gen_ai.usage.raw': {
                        'input_tokens': 283,
                        'input_tokens_details': {'cached_tokens': 0},
                        'output_tokens': 30,
                        'output_tokens_details': {'reasoning_tokens': 0},
                        'total_tokens': 313,
                    },
                    'operation.cost': 0.0010075,
                    'logfire.msg': "Responses API with 'gpt-4o'",
                },
            },
            {
                'name': 'Turn {turn} for agent Start Agent',
                'context': {'trace_id': 1, 'span_id': 13, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'start_time': 11000000000,
                'end_time': 14000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_function_tool_exception',
                    'code.lineno': 123,
                    'name': 'turn',
                    'type': 'custom',
                    'gen_ai.system': 'openai',
                    'logfire.msg_template': 'Turn {turn} for agent Start Agent',
                    'sdk_span_type': 'turn',
                    'gen_ai.provider.name': 'openai',
                    'turn': 2,
                    'agent_name': 'Start Agent',
                    'usage': {
                        'input_tokens': 283,
                        'output_tokens': 30,
                        'cached_input_tokens': 0,
                        'cache_write_input_tokens': 0,
                    },
                    'logfire.msg': 'Turn 2 for agent Start Agent',
                    'logfire.span_type': 'span',
                },
            },
            {
                'name': 'Agent run: {name!r}',
                'context': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'start_time': 3000000000,
                'end_time': 15000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_function_tool_exception',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Agent run: {name!r}',
                    'logfire.span_type': 'span',
                    'name': 'Start Agent',
                    'handoffs': [],
                    'tools': ['tool'],
                    'output_type': 'str',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'logfire.msg': "Agent run: 'Start Agent'",
                },
            },
            {
                'name': 'Task: Agent workflow',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 16000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_function_tool_exception',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Task: Agent workflow',
                    'logfire.span_type': 'span',
                    'type': 'custom',
                    'name': 'Agent workflow',
                    'sdk_span_type': 'task',
                    'gen_ai.provider.name': 'openai',
                    'usage': {
                        'input_tokens': 527,
                        'output_tokens': 40,
                        'cached_input_tokens': 0,
                        'cache_write_input_tokens': 0,
                        'requests': 2,
                        'total_tokens': 567,
                    },
                    'gen_ai.system': 'openai',
                    'logfire.msg': 'Task: Agent workflow',
                },
            },
            {
                'name': 'OpenAI Agents trace: {name}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 17000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents.py',
                    'code.function': 'test_function_tool_exception',
                    'code.lineno': 123,
                    'name': 'Agent workflow',
                    'group_id': 'null',
                    'metadata': 'null',
                    'tracing': 'null',
                    'logfire.msg_template': 'OpenAI Agents trace: {name}',
                    'logfire.msg': 'OpenAI Agents trace: Agent workflow',
                    'logfire.span_type': 'span',
                    'agent_trace_id': IsStr(),
                },
            },
        ]
    )


@pytest.mark.vcr()
@pytest.mark.anyio
async def test_voice_pipeline(exporter: TestExporter):
    logfire.instrument_openai_agents()

    agent = Agent(name='Assistant')
    pipeline = VoicePipeline(workflow=SingleAgentVoiceWorkflow(agent))
    buffer = np.zeros(2400, dtype=np.int16)
    audio_input = AudioInput(buffer=buffer)
    result = await pipeline.run(audio_input)
    assert [{k: v for k, v in event.__dict__.items() if k != 'data'} async for event in result.stream()] == snapshot(
        [
            {'event': 'turn_started', 'type': 'voice_stream_event_lifecycle'},
            {'type': 'voice_stream_event_audio'},
            {'type': 'voice_stream_event_audio'},
            {'type': 'voice_stream_event_audio'},
            {'type': 'voice_stream_event_audio'},
            {'type': 'voice_stream_event_audio'},
            {'event': 'turn_ended', 'type': 'voice_stream_event_lifecycle'},
            {'event': 'session_ended', 'type': 'voice_stream_event_lifecycle'},
        ]
    )

    assert simplify_spans(exporter.exported_spans_as_dict(parse_json_attributes=True)) == snapshot(
        [
            {
                'name': 'Speech → Text with {gen_ai.request.model!r}',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 3000000000,
                'attributes': {
                    'logfire.msg_template': 'Speech → Text with {gen_ai.request.model!r}',
                    'logfire.span_type': 'span',
                    'input': {'format': 'pcm'},
                    'output': 'あたし',
                    'gen_ai.request.model': 'gpt-4o-transcribe',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'model_config': {'temperature': None, 'language': None, 'prompt': None},
                    'gen_ai.response.model': 'gpt-4o-transcribe',
                    'logfire.msg': "Speech → Text with 'gpt-4o-transcribe': あたし",
                },
            },
            {
                'name': 'Responses API with {gen_ai.request.model!r}',
                'context': {'trace_id': 1, 'span_id': 11, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 9, 'is_remote': False},
                'start_time': 7000000000,
                'end_time': 9000000000,
                'attributes': {
                    'gen_ai.request.model': 'gpt-4o',
                    'response_id': 'resp_0f4c5a783ebc79bc00699336f0df488194bddca1fa9a623a2e',
                    'gen_ai.system': 'openai',
                    'gen_ai.response.model': 'gpt-4o-2024-08-06',
                    'usage': {
                        'requests': 1,
                        'input_tokens': 10,
                        'output_tokens': 41,
                        'total_tokens': 51,
                        'input_tokens_details': {
                            'cache_write_tokens': 0,
                            'cached_tokens': 0,
                            'cache_write_tokens_details': None,
                        },
                        'output_tokens_details': {'reasoning_tokens': 0},
                    },
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.response.id': 'resp_0f4c5a783ebc79bc00699336f0df488194bddca1fa9a623a2e',
                    'raw_input': [{'role': 'user', 'content': 'あたし'}],
                    'events': [
                        {'event.name': 'gen_ai.user.message', 'content': 'あたし', 'role': 'user'},
                        {
                            'event.name': 'gen_ai.assistant.message',
                            'content': '「"あたし"」は日本語で「私」を意味する女性が多く使う一人称です。何か特定のことについてお話ししますか？',
                            'role': 'assistant',
                        },
                    ],
                    'gen_ai.response.finish_reasons': ['stop'],
                    'gen_ai.usage.input_tokens': 10,
                    'gen_ai.usage.output_tokens': 41,
                    'logfire.msg_template': 'Responses API with {gen_ai.request.model!r}',
                    'logfire.msg': "Responses API with 'gpt-4o'",
                    'gen_ai.usage.raw': {
                        'input_tokens': 10,
                        'input_tokens_details': {'cached_tokens': 0},
                        'output_tokens': 41,
                        'output_tokens_details': {'reasoning_tokens': 0},
                        'total_tokens': 51,
                    },
                    'operation.cost': 0.000435,
                    'logfire.span_type': 'span',
                },
            },
            {
                'name': 'Turn {turn} for agent Assistant',
                'context': {'trace_id': 1, 'span_id': 9, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'start_time': 6000000000,
                'end_time': 10000000000,
                'attributes': {
                    'logfire.msg_template': 'Turn {turn} for agent Assistant',
                    'name': 'turn',
                    'type': 'custom',
                    'logfire.span_type': 'span',
                    'sdk_span_type': 'turn',
                    'gen_ai.provider.name': 'openai',
                    'turn': 1,
                    'agent_name': 'Assistant',
                    'usage': {
                        'input_tokens': 10,
                        'output_tokens': 41,
                        'cached_input_tokens': 0,
                        'cache_write_input_tokens': 0,
                    },
                    'gen_ai.system': 'openai',
                    'logfire.msg': 'Turn 1 for agent Assistant',
                },
            },
            {
                'name': 'Agent run: {name!r}',
                'context': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'start_time': 5000000000,
                'end_time': 11000000000,
                'attributes': {
                    'logfire.msg_template': 'Agent run: {name!r}',
                    'logfire.span_type': 'span',
                    'name': 'Assistant',
                    'handoffs': [],
                    'tools': [],
                    'output_type': 'str',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'logfire.msg': "Agent run: 'Assistant'",
                },
            },
            {
                'name': 'Task: Agent workflow',
                'context': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 4000000000,
                'end_time': 12000000000,
                'attributes': {
                    'logfire.msg_template': 'Task: Agent workflow',
                    'logfire.span_type': 'span',
                    'type': 'custom',
                    'name': 'Agent workflow',
                    'sdk_span_type': 'task',
                    'gen_ai.provider.name': 'openai',
                    'usage': {
                        'input_tokens': 10,
                        'output_tokens': 41,
                        'cached_input_tokens': 0,
                        'cache_write_input_tokens': 0,
                        'requests': 1,
                        'total_tokens': 51,
                    },
                    'gen_ai.system': 'openai',
                    'logfire.msg': 'Task: Agent workflow',
                },
            },
            {
                'name': 'Text → Speech',
                'context': {'trace_id': 1, 'span_id': 15, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 13, 'is_remote': False},
                'start_time': 13000000000,
                'end_time': 14000000000,
                'attributes': {
                    'input': '「"あたし"」は日本語で「私」を意味する女性が多く使う一人称です。何か特定のことについてお話ししますか？',
                    'output': {'format': 'pcm'},
                    'model_config': {
                        'voice': None,
                        'instructions': 'You will receive partial sentences. Do not complete the sentence just read out the text.',
                        'speed': None,
                    },
                    'first_content_at': IsStr(),
                    'gen_ai.system': 'openai',
                    'gen_ai.request.model': 'gpt-4o-mini-tts',
                    'gen_ai.response.model': 'gpt-4o-mini-tts',
                    'gen_ai.provider.name': 'openai',
                    'logfire.msg_template': 'Text → Speech',
                    'logfire.span_type': 'span',
                    'logfire.msg': 'Text → Speech: 「"あたし"」は日本語で「私」を意味する女性が多く使う一人称です。何か特定のことについてお話ししますか？',
                },
            },
            {
                'name': 'Text → Speech group',
                'context': {'trace_id': 1, 'span_id': 13, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 8000000000,
                'end_time': 15000000000,
                'attributes': {
                    'logfire.msg_template': 'Text → Speech group',
                    'logfire.span_type': 'span',
                    'input': '「"あたし"」は日本語で「私」を意味する女性が多く使う一人称です。何か特定のことについてお話ししますか？',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'logfire.msg': 'Text → Speech group: 「"あたし"」は日本語で「私」を意味する女性が多く使う一人称です。何か特定のことについてお話ししますか？',
                },
            },
            {
                'name': 'OpenAI Agents trace: {name}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 16000000000,
                'attributes': {
                    'name': 'Voice Agent',
                    'metadata': 'null',
                    'tracing': 'null',
                    'logfire.msg_template': 'OpenAI Agents trace: {name}',
                    'logfire.msg': 'OpenAI Agents trace: Voice Agent',
                    'logfire.span_type': 'span',
                    'agent_trace_id': IsStr(),
                    'group_id': IsStr(),
                },
            },
        ]
    )


@pytest.mark.parametrize(
    ('fields', 'expected'),
    [
        ({'status': 'completed'}, ['stop']),
        ({'status': 'incomplete', 'incomplete_details': {'reason': 'max_output_tokens'}}, ['length']),
        ({'status': 'failed'}, None),
    ],
)
def test_response_id_and_finish_reasons(fields: dict[str, Any], expected: list[str] | None):
    response = Response.model_validate(
        {
            'id': 'resp_1',
            'object': 'response',
            'created_at': 0,
            'model': 'gpt-4o',
            'parallel_tool_calls': True,
            'tool_choice': 'auto',
            'tools': [],
            'output': [],
            **fields,
        }
    )

    attributes = openai_agents.get_basic_response_attributes(response)

    assert attributes['gen_ai.response.id'] == 'resp_1'
    assert attributes.get('gen_ai.response.finish_reasons') == expected
    assert attributes['gen_ai.system'] == 'openai'
    assert attributes['gen_ai.provider.name'] == 'openai'


def test_response_span_gateway_cost() -> None:
    """The deduplicated Agents span reports the same gateway cost as the OpenAI span it replaces."""
    response = Response.model_validate(
        {
            'id': 'resp_1',
            'object': 'response',
            'created_at': 0,
            'model': 'gpt-4o-mini',
            'status': 'completed',
            'parallel_tool_calls': True,
            'tool_choice': 'auto',
            'tools': [],
            'output': [],
            'usage': {
                'input_tokens': 10,
                'input_tokens_details': {'cached_tokens': 0, 'cache_write_tokens': 0},
                'output_tokens': 5,
                'output_tokens_details': {'reasoning_tokens': 0},
                'total_tokens': 15,
                'logfire_ai_gateway': {'cost': '0.5'},
            },
        }
    )
    attributes = openai_agents.attributes_from_span_data(ResponseSpanData(response=response), 'Responses API')
    assert attributes['operation.cost'] == 0.5


def test_response_span_usage_without_response() -> None:
    """With `trace_include_sensitive_data=False`, the Agents SDK sets `usage` on the span data but not `response`."""
    span_data = ResponseSpanData(
        usage={
            'requests': 1,
            'input_tokens': 11,
            'output_tokens': 8,
            'total_tokens': 19,
            'input_tokens_details': {'cached_tokens': 3, 'cache_write_tokens': 0},
            'output_tokens_details': {'reasoning_tokens': 5},
        }
    )
    attributes = openai_agents.attributes_from_span_data(span_data, 'Responses API')
    assert attributes['gen_ai.operation.name'] == 'chat'
    assert {k: v for k, v in attributes.items() if k.startswith('gen_ai.usage.')} == snapshot(
        {
            'gen_ai.usage.input_tokens': 11,
            'gen_ai.usage.output_tokens': 8,
            'gen_ai.usage.cache_read.input_tokens': 3,
            'gen_ai.usage.reasoning.output_tokens': 5,
        }
    )


def test_response_span_zero_usage_without_response() -> None:
    span_data = ResponseSpanData(usage={'requests': 0, 'input_tokens': 0, 'output_tokens': 0, 'total_tokens': 0})
    attributes = openai_agents.attributes_from_span_data(span_data, 'Responses API')
    assert attributes['gen_ai.operation.name'] == 'chat'
    assert not [k for k in attributes if k.startswith('gen_ai.usage.')]


def test_generation_span_operation_name_and_cache_read_tokens() -> None:
    attributes = openai_agents.attributes_from_span_data(
        GenerationSpanData(
            model='gpt-4o',
            usage={'input_tokens': 20, 'output_tokens': 3, 'input_tokens_details': {'cached_tokens': 5}},
        ),
        'Chat completion',
    )
    assert attributes['gen_ai.operation.name'] == 'chat'
    assert attributes['gen_ai.usage.input_tokens'] == 20
    assert attributes['gen_ai.usage.output_tokens'] == 3
    assert attributes['gen_ai.usage.cache_read.input_tokens'] == 5


@pytest.mark.parametrize(
    ('model', 'expected'),
    [
        ('anthropic/claude-3-5-sonnet-20240620', 'anthropic'),
        ('gemini/gemini-1.5-pro', 'google'),
        ('mistral/mistral-large', 'litellm'),
        (None, 'litellm'),
    ],
)
def test_litellm_generation_span_provider(model: str | None, expected: str) -> None:
    attributes = openai_agents.attributes_from_span_data(
        GenerationSpanData(model=model, model_config={'model_impl': 'litellm'}), 'Chat completion'
    )
    assert attributes['gen_ai.system'] == expected
    assert attributes['gen_ai.provider.name'] == expected


def test_openai_generation_span_provider() -> None:
    cases: list[tuple[str, dict[str, str] | None]] = [
        ('gpt-4o', None),
        ('gpt-4o', {'model_impl': 'openai'}),
        ('claude-3-5-sonnet', None),
        ('anthropic/claude-3-5-sonnet', {'model_impl': 'any-llm'}),
    ]
    for model, model_config in cases:
        attributes = openai_agents.attributes_from_span_data(
            GenerationSpanData(model=model, model_config=model_config), 'Chat completion'
        )
        assert attributes['gen_ai.system'] == 'openai'
        assert attributes['gen_ai.provider.name'] == 'openai'


def test_generation_span_request_parameters() -> None:
    attributes = openai_agents.attributes_from_span_data(
        GenerationSpanData(
            model='gpt-4o',
            model_config={
                'temperature': 0.2,
                'top_p': 0.9,
                'max_tokens': 100,
                'frequency_penalty': 0,
                'presence_penalty': 0.5,
            },
        ),
        'Chat completion',
    )
    assert attributes['gen_ai.request.temperature'] == 0.2
    assert attributes['gen_ai.request.top_p'] == 0.9
    assert attributes['gen_ai.request.max_tokens'] == 100
    assert attributes['gen_ai.request.frequency_penalty'] == 0
    assert attributes['gen_ai.request.presence_penalty'] == 0.5


def test_generation_span_request_parameters_absent() -> None:
    for model_config in (None, {'temperature': None, 'top_p': None}):
        attributes = openai_agents.attributes_from_span_data(
            GenerationSpanData(model='gpt-4o', model_config=model_config), 'Chat completion'
        )
        assert not [key for key in attributes if key.startswith('gen_ai.request.') and key != 'gen_ai.request.model']


def test_generation_span_zero_cached_tokens_omitted() -> None:
    attributes = openai_agents.attributes_from_span_data(
        GenerationSpanData(
            usage={'input_tokens': 20, 'output_tokens': 3, 'input_tokens_details': {'cached_tokens': 0}},
        ),
        'Chat completion',
    )
    assert attributes['gen_ai.operation.name'] == 'chat'
    assert 'gen_ai.usage.cache_read.input_tokens' not in attributes


def test_generation_span_missing_input_tokens_details() -> None:
    attributes = openai_agents.attributes_from_span_data(
        GenerationSpanData(usage={'input_tokens': 20, 'output_tokens': 3}), 'Chat completion'
    )
    assert attributes['gen_ai.usage.input_tokens'] == 20
    assert attributes['gen_ai.usage.output_tokens'] == 3
    assert 'gen_ai.usage.cache_read.input_tokens' not in attributes


def test_generation_span_operation_name_without_usage() -> None:
    attributes = openai_agents.attributes_from_span_data(GenerationSpanData(), 'Chat completion')
    assert attributes['gen_ai.operation.name'] == 'chat'
    assert 'gen_ai.usage.input_tokens' not in attributes


def test_generation_span_reasoning_tokens(exporter: TestExporter) -> None:
    logfire.instrument_openai_agents()
    with trace('t'):
        with generation_span(
            model='o3',
            usage={'input_tokens': 10, 'output_tokens': 50, 'output_tokens_details': {'reasoning_tokens': 37}},
        ):
            pass
    [span] = [s for s in exporter.exported_spans_as_dict() if s['name'].startswith('Chat completion')]
    assert span['attributes']['gen_ai.usage.reasoning.output_tokens'] == 37
    assert span['attributes']['gen_ai.usage.output_tokens'] == 50


def test_generation_span_zero_reasoning_tokens_omitted(exporter: TestExporter) -> None:
    logfire.instrument_openai_agents()
    with trace('t'):
        with generation_span(
            model='gpt-4o',
            usage={'input_tokens': 10, 'output_tokens': 50, 'output_tokens_details': {'reasoning_tokens': 0}},
        ):
            pass
    [span] = [s for s in exporter.exported_spans_as_dict() if s['name'].startswith('Chat completion')]
    assert 'gen_ai.usage.reasoning.output_tokens' not in span['attributes']
