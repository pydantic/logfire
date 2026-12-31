import json
import logging
import warnings
from typing import Any
from unittest import mock

import pydantic
import pytest
from dirty_equals import IsPartialDict
from inline_snapshot import snapshot

import logfire
from logfire._internal.exporters.processor_wrapper import guess_system
from logfire._internal.utils import get_version
from logfire.testing import TestExporter


def test_missing_opentelemetry_dependency() -> None:
    with mock.patch.dict('sys.modules', {'openinference.instrumentation.litellm': None}):
        with pytest.raises(RuntimeError) as exc_info:
            logfire.instrument_litellm()
        assert str(exc_info.value) == snapshot("""\
The `logfire.instrument_litellm()` method requires the `openinference-instrumentation-litellm` package.
You can install this with:
    pip install 'logfire[litellm]'\
""")


@pytest.mark.vcr()
@pytest.mark.skipif(
    get_version(pydantic.__version__) < get_version('2.11.0'), reason='LiteLLM requires Pydantic >= 2.11'
)
def test_litellm_instrumentation(exporter: TestExporter) -> None:
    with warnings.catch_warnings():
        warnings.filterwarnings('ignore', category=DeprecationWarning)
        import litellm

    logging.getLogger('LiteLLM').disabled = True

    logfire.instrument_litellm()

    def get_current_weather(location: str):
        """Get the current weather in a given location"""
        return json.dumps({'location': 'San Francisco', 'temperature': '72', 'unit': 'fahrenheit'})

    messages = [{'role': 'user', 'content': "What's the weather like in San Francisco?"}]
    tools = [
        {
            'type': 'function',
            'function': {
                'name': 'get_current_weather',
                'description': 'Get the current weather in a given location',
                'parameters': {
                    'type': 'object',
                    'properties': {
                        'location': {
                            'type': 'string',
                            'description': 'The city and state, e.g. San Francisco, CA',
                        },
                        'unit': {'type': 'string', 'enum': ['celsius', 'fahrenheit']},
                    },
                    'required': ['location'],
                },
            },
        }
    ]

    def completion() -> Any:
        model = 'gpt-4o-mini'
        with warnings.catch_warnings():
            warnings.filterwarnings('ignore', category=UserWarning)
            return litellm.completion(model=model, messages=messages, tools=tools)

    response = completion()
    response_message = response.choices[0].message
    messages.append(response_message)

    [tool_call] = response_message.tool_calls
    function_name = tool_call.function.name
    assert function_name == get_current_weather.__name__
    function_args = json.loads(tool_call.function.arguments)
    function_response = get_current_weather(**function_args)
    messages.append(
        {
            'tool_call_id': tool_call.id,
            'role': 'tool',
            'name': function_name,
            'content': function_response,
        }
    )

    second_response = completion()
    assert second_response.choices[0].message.content == snapshot(
        'The current temperature in San Francisco is 72°F. If you need more specific weather details or a forecast, let me know!'
    )

    # openinference-litellm only emits `llm.cost.total` when litellm has been
    # able to load a price map for the model — flaky across CI environments
    # where the remote price-map fetch is blocked, so strip it.
    exported = exporter.exported_spans_as_dict(parse_json_attributes=True)
    for span in exported:
        span['attributes'].pop('llm.cost.total', None)
    assert exported == snapshot(
        [
            {
                'name': 'completion',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'completion',
                    'llm.model_name': 'gpt-4o-mini',
                    'llm.provider': 'openai',
                    'llm.input_messages.0.message.role': 'user',
                    'llm.input_messages.0.message.content': "What's the weather like in San Francisco?",
                    'input.value': {
                        'messages': [{'role': 'user', 'content': "What's the weather like in San Francisco?"}]
                    },
                    'input.mime_type': 'application/json',
                    'llm.invocation_parameters': {
                        'model': 'gpt-4o-mini',
                        'tools': [
                            {
                                'type': 'function',
                                'function': {
                                    'name': 'get_current_weather',
                                    'description': 'Get the current weather in a given location',
                                    'parameters': {
                                        'type': 'object',
                                        'properties': {
                                            'location': {
                                                'type': 'string',
                                                'description': 'The city and state, e.g. San Francisco, CA',
                                            },
                                            'unit': {'type': 'string', 'enum': ['celsius', 'fahrenheit']},
                                        },
                                        'required': ['location'],
                                    },
                                },
                            }
                        ],
                    },
                    'llm.tools.0.tool.json_schema': {
                        'type': 'function',
                        'function': {
                            'name': 'get_current_weather',
                            'description': 'Get the current weather in a given location',
                            'parameters': {
                                'type': 'object',
                                'properties': {
                                    'location': {
                                        'type': 'string',
                                        'description': 'The city and state, e.g. San Francisco, CA',
                                    },
                                    'unit': {'type': 'string', 'enum': ['celsius', 'fahrenheit']},
                                },
                                'required': ['location'],
                            },
                        },
                    },
                    'output.value': {
                        'id': 'chatcmpl-Br2eczuAVPiovQVLOcoEi7qbHonyZ',
                        'created': 1751981286,
                        'model': 'gpt-4o-mini-2024-07-18',
                        'object': 'chat.completion',
                        'system_fingerprint': 'fp_34a54ae93c',
                        'choices': [
                            {
                                'finish_reason': 'tool_calls',
                                'index': 0,
                                'message': {
                                    'content': None,
                                    'role': 'assistant',
                                    'tool_calls': [
                                        {
                                            'function': {
                                                'arguments': '{"location":"San Francisco, CA"}',
                                                'name': 'get_current_weather',
                                            },
                                            'id': 'call_SWFIWhfCI6AeHuaV6EM1MRsJ',
                                            'type': 'function',
                                        }
                                    ],
                                    'function_call': None,
                                    'provider_specific_fields': None,
                                    'annotations': [],
                                    'refusal': None,
                                },
                                'provider_specific_fields': {},
                                'logprobs': None,
                            }
                        ],
                        'usage': {
                            'completion_tokens': 18,
                            'prompt_tokens': 80,
                            'total_tokens': 98,
                            'completion_tokens_details': IsPartialDict(),
                            'prompt_tokens_details': IsPartialDict(),
                        },
                        'service_tier': 'default',
                    },
                    'output.mime_type': 'application/json',
                    'llm.output_messages.0.message.role': 'assistant',
                    'llm.output_messages.0.message.tool_calls.0.tool_call.id': 'call_SWFIWhfCI6AeHuaV6EM1MRsJ',
                    'llm.output_messages.0.message.tool_calls.0.tool_call.function.name': 'get_current_weather',
                    'llm.output_messages.0.message.tool_calls.0.tool_call.function.arguments': {
                        'location': 'San Francisco, CA'
                    },
                    'llm.finish_reason': 'tool_calls',
                    'llm.token_count.prompt': 80,
                    'llm.token_count.prompt_details.cache_read': 0,
                    'llm.token_count.prompt_details.audio': 0,
                    'llm.token_count.completion': 18,
                    'llm.token_count.completion_details.reasoning': 0,
                    'llm.token_count.completion_details.audio': 0,
                    'llm.token_count.total': 98,
                    'openinference.span.kind': 'LLM',
                    'request_data': {
                        'messages': [{'role': 'user', 'content': "What's the weather like in San Francisco?"}]
                    },
                    'response_data': {
                        'message': {
                            'content': None,
                            'role': 'assistant',
                            'tool_calls': [
                                {
                                    'function': {
                                        'arguments': '{"location":"San Francisco, CA"}',
                                        'name': 'get_current_weather',
                                    },
                                    'id': 'call_SWFIWhfCI6AeHuaV6EM1MRsJ',
                                    'type': 'function',
                                }
                            ],
                            'function_call': None,
                            'provider_specific_fields': None,
                            'annotations': [],
                            'refusal': None,
                        }
                    },
                    'gen_ai.request.model': 'gpt-4o-mini',
                    'gen_ai.response.model': 'gpt-4o-mini-2024-07-18',
                    'gen_ai.usage.input_tokens': 80,
                    'gen_ai.usage.output_tokens': 18,
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.response.finish_reasons': ['tool_calls'],
                    'logfire.tags': ['LLM'],
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {'request_data': {'type': 'object'}, 'response_data': {'type': 'object'}},
                    },
                },
            },
            {
                'name': 'completion',
                'context': {'trace_id': 2, 'span_id': 3, 'is_remote': False},
                'parent': None,
                'start_time': 3000000000,
                'end_time': 4000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'completion',
                    'llm.model_name': 'gpt-4o-mini',
                    'llm.provider': 'openai',
                    'llm.input_messages.0.message.role': 'user',
                    'llm.input_messages.0.message.content': "What's the weather like in San Francisco?",
                    'llm.input_messages.1.message.role': 'assistant',
                    'llm.input_messages.1.message.tool_calls.0.tool_call.id': 'call_SWFIWhfCI6AeHuaV6EM1MRsJ',
                    'llm.input_messages.1.message.tool_calls.0.tool_call.function.name': 'get_current_weather',
                    'llm.input_messages.1.message.tool_calls.0.tool_call.function.arguments': {
                        'location': 'San Francisco, CA'
                    },
                    'llm.input_messages.2.message.role': 'tool',
                    'llm.input_messages.2.message.content': {
                        'location': 'San Francisco',
                        'temperature': '72',
                        'unit': 'fahrenheit',
                    },
                    'input.value': {
                        'messages': [
                            {'role': 'user', 'content': "What's the weather like in San Francisco?"},
                            {
                                'content': None,
                                'role': 'assistant',
                                'tool_calls': [
                                    {
                                        'function': {
                                            'arguments': '{"location":"San Francisco, CA"}',
                                            'name': 'get_current_weather',
                                        },
                                        'id': 'call_SWFIWhfCI6AeHuaV6EM1MRsJ',
                                        'type': 'function',
                                    }
                                ],
                                'function_call': None,
                                'provider_specific_fields': None,
                                'annotations': [],
                                'refusal': None,
                            },
                            {
                                'tool_call_id': 'call_SWFIWhfCI6AeHuaV6EM1MRsJ',
                                'role': 'tool',
                                'name': 'get_current_weather',
                                'content': '{"location": "San Francisco", "temperature": "72", "unit": "fahrenheit"}',
                            },
                        ]
                    },
                    'input.mime_type': 'application/json',
                    'llm.invocation_parameters': {
                        'model': 'gpt-4o-mini',
                        'tools': [
                            {
                                'type': 'function',
                                'function': {
                                    'name': 'get_current_weather',
                                    'description': 'Get the current weather in a given location',
                                    'parameters': {
                                        'type': 'object',
                                        'properties': {
                                            'location': {
                                                'type': 'string',
                                                'description': 'The city and state, e.g. San Francisco, CA',
                                            },
                                            'unit': {'type': 'string', 'enum': ['celsius', 'fahrenheit']},
                                        },
                                        'required': ['location'],
                                    },
                                },
                            }
                        ],
                    },
                    'llm.tools.0.tool.json_schema': {
                        'type': 'function',
                        'function': {
                            'name': 'get_current_weather',
                            'description': 'Get the current weather in a given location',
                            'parameters': {
                                'type': 'object',
                                'properties': {
                                    'location': {
                                        'type': 'string',
                                        'description': 'The city and state, e.g. San Francisco, CA',
                                    },
                                    'unit': {'type': 'string', 'enum': ['celsius', 'fahrenheit']},
                                },
                                'required': ['location'],
                            },
                        },
                    },
                    'output.value': 'The current temperature in San Francisco is 72°F. If you need more specific weather details or a forecast, let me know!',
                    'llm.output_messages.0.message.role': 'assistant',
                    'llm.output_messages.0.message.content': 'The current temperature in San Francisco is 72°F. If you need more specific weather details or a forecast, let me know!',
                    'llm.finish_reason': 'stop',
                    'llm.token_count.prompt': 62,
                    'llm.token_count.prompt_details.cache_read': 0,
                    'llm.token_count.prompt_details.audio': 0,
                    'llm.token_count.completion': 26,
                    'llm.token_count.completion_details.reasoning': 0,
                    'llm.token_count.completion_details.audio': 0,
                    'llm.token_count.total': 88,
                    'openinference.span.kind': 'LLM',
                    'request_data': {
                        'messages': [
                            {'role': 'user', 'content': "What's the weather like in San Francisco?"},
                            {
                                'content': None,
                                'role': 'assistant',
                                'tool_calls': [
                                    {
                                        'function': {
                                            'arguments': '{"location":"San Francisco, CA"}',
                                            'name': 'get_current_weather',
                                        },
                                        'id': 'call_SWFIWhfCI6AeHuaV6EM1MRsJ',
                                        'type': 'function',
                                    }
                                ],
                                'function_call': None,
                                'provider_specific_fields': None,
                                'annotations': [],
                                'refusal': None,
                            },
                            {
                                'tool_call_id': 'call_SWFIWhfCI6AeHuaV6EM1MRsJ',
                                'role': 'tool',
                                'name': 'get_current_weather',
                                'content': '{"location": "San Francisco", "temperature": "72", "unit": "fahrenheit"}',
                            },
                        ]
                    },
                    'response_data': {
                        'message': {
                            'content': 'The current temperature in San Francisco is 72°F. If you need more specific weather details or a forecast, let me know!',
                            'role': 'assistant',
                        }
                    },
                    'gen_ai.request.model': 'gpt-4o-mini',
                    'gen_ai.response.model': 'gpt-4o-mini',
                    'gen_ai.usage.input_tokens': 62,
                    'gen_ai.usage.output_tokens': 26,
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.response.finish_reasons': ['stop'],
                    'gen_ai.system': 'openai',
                    'logfire.tags': ['LLM'],
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {'request_data': {'type': 'object'}, 'response_data': {'type': 'object'}},
                    },
                },
            },
        ]
    )


def test_guess_system():
    assert guess_system('GPT-4') == 'openai'
    assert guess_system('gpt-4o-mini') == 'openai'
    assert guess_system('gpt-3.5-turbo') == 'openai'
    assert guess_system('some-openai-model') == 'openai'
    assert guess_system('google-other') == 'google'
    assert guess_system('gemini-1.5-pro') == 'google'
    assert guess_system('claude-sonnet') == 'anthropic'
    assert guess_system('other-anthropic') == 'anthropic'
    assert guess_system('gpt-5') == 'openai'
    assert guess_system('gpt-5-mini') == 'openai'
    assert guess_system('GPT-5.1') == 'openai'
    assert guess_system('gpt-5.2') == 'openai'
    assert guess_system('gpt-5-codex') == 'openai'
    assert guess_system('azure/gpt-5-nano') == 'openai'
    assert guess_system('o1') == 'openai'
    assert guess_system('o1-mini') == 'openai'
    assert guess_system('o3') == 'openai'
    assert guess_system('o3-mini') == 'openai'
    assert guess_system('o4-mini') == 'openai'
    assert guess_system('azure/o3-mini') == 'openai'
    assert guess_system('chatgpt-5-latest') == 'openai'
    assert guess_system('gpt-6-sol') == 'openai'
    assert guess_system('gpt-6.1-terra') == 'openai'
    assert guess_system('GPT-6.2-sol') == 'openai'
    assert guess_system('azure/gpt-6.2-astra') == 'openai'
    assert guess_system('unknown-model', 'litellm') == 'litellm'
    assert guess_system('o') == ''
    assert guess_system('o1x') == ''
    assert guess_system('o2') == ''
    assert guess_system('orca-mini') == ''
    assert guess_system('olmo-2') == ''
    assert guess_system('opus') == ''
    assert guess_system('marco-o1') == ''
    assert guess_system('minigpt-5') == ''
    assert guess_system('gpt-50') == ''
    assert guess_system('provider/gpt-5x') == ''
    assert guess_system('gpt-5o') == ''
    assert guess_system('minigpt-6') == ''
    assert guess_system('gpt-60') == ''
    assert guess_system('gpt-neo-2.7b', 'litellm') == 'litellm'
    assert guess_system('gpt-j-6b') == ''
    assert guess_system('text-embedding-004', 'litellm') == 'litellm'


@pytest.mark.skipif(
    get_version(pydantic.__version__) < get_version('2.11.0'), reason='LiteLLM requires Pydantic >= 2.11'
)
def test_litellm_stream_without_usage(exporter: TestExporter) -> None:
    with warnings.catch_warnings():
        warnings.filterwarnings('ignore', category=DeprecationWarning)
        import litellm

    logging.getLogger('LiteLLM').disabled = True
    logfire.instrument_litellm()

    with warnings.catch_warnings():
        warnings.filterwarnings('ignore', category=UserWarning)
        response = litellm.completion(
            model='gpt-4o-mini',
            messages=[{'role': 'user', 'content': 'hello'}],
            mock_response='hi',
            stream=True,
        )
        for _ in response:  # type: ignore
            pass

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'completion',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'completion',
                    'llm.model_name': 'gpt-4o-mini',
                    'llm.provider': 'openai',
                    'llm.input_messages.0.message.role': 'user',
                    'llm.input_messages.0.message.content': 'hello',
                    'input.value': {'messages': [{'role': 'user', 'content': 'hello'}]},
                    'input.mime_type': 'application/json',
                    'llm.invocation_parameters': {'model': 'gpt-4o-mini', 'mock_response': 'hi', 'stream': True},
                    'output.value': 'hi',
                    'llm.finish_reason': 'stop',
                    'llm.output_messages.0.message.role': 'assistant',
                    'llm.output_messages.0.message.content': 'hi',
                    'openinference.span.kind': 'LLM',
                    'request_data': {'messages': [{'role': 'user', 'content': 'hello'}]},
                    'response_data': {'message': {'content': 'hi', 'role': 'assistant'}},
                    'gen_ai.request.model': 'gpt-4o-mini',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.response.finish_reasons': ['stop'],
                    'logfire.tags': ['LLM'],
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {'request_data': {'type': 'object'}, 'response_data': {'type': 'object'}},
                    },
                    'gen_ai.response.model': 'gpt-4o-mini',
                },
            }
        ]
    )


def _record_litellm_span(attributes: dict[str, Any], name: str = 'completion') -> None:
    from opentelemetry.trace import get_tracer

    tracer = get_tracer('openinference.instrumentation.litellm')
    with tracer.start_as_current_span(name, attributes=attributes):
        pass


def _litellm_attributes(**token_counts: int) -> dict[str, Any]:
    return {
        'llm.model_name': 'claude-sonnet-4',
        'input.value': json.dumps({'messages': [{'role': 'user', 'content': 'hello'}]}),
        'output.value': 'hi',
        'llm.output_messages.0.message.content': 'hi',
        **token_counts,
    }


@pytest.mark.skipif(
    get_version(pydantic.__version__) < get_version('2.11.0'), reason='LiteLLM requires Pydantic >= 2.11'
)
@pytest.mark.parametrize('content', [None, 'Let me check the weather.'])
def test_litellm_stream_tool_call(exporter: TestExporter, content: 'str | None') -> None:
    import httpx2
    import openai

    with warnings.catch_warnings():
        warnings.filterwarnings('ignore', category=DeprecationWarning)
        import litellm

    logging.getLogger('LiteLLM').disabled = True
    logfire.instrument_litellm()

    tool_call = {
        'id': 'call_1',
        'type': 'function',
        'function': {'name': 'get_current_weather', 'arguments': '{"location": "Paris"}'},
    }
    deltas: list[dict[str, Any]] = [
        {'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': content}, 'finish_reason': None}]},
        {'choices': [{'index': 0, 'delta': {'tool_calls': [{'index': 0, **tool_call}]}, 'finish_reason': None}]},
        {'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'tool_calls'}]},
        {'choices': [], 'usage': {'prompt_tokens': 50, 'completion_tokens': 15, 'total_tokens': 65}},
    ]
    chunk = {'id': 'chatcmpl-1', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'gpt-4o-mini'}
    body = ''.join(f'data: {json.dumps({**chunk, **delta})}\n\n' for delta in deltas) + 'data: [DONE]\n\n'

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=body, headers={'content-type': 'text/event-stream'})

    client = openai.OpenAI(api_key='test', http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))
    with warnings.catch_warnings():
        warnings.filterwarnings('ignore', category=UserWarning)
        warnings.filterwarnings('ignore', category=DeprecationWarning)
        response = litellm.completion(
            model='gpt-4o-mini',
            messages=[{'role': 'user', 'content': "What's the weather like in Paris?"}],
            tools=[{'type': 'function', 'function': {'name': 'get_current_weather', 'parameters': {'type': 'object'}}}],
            stream=True,
            stream_options={'include_usage': True},
            client=client,
        )
        for _ in response:  # type: ignore
            pass

    [span] = exporter.exported_spans_as_dict(parse_json_attributes=True)
    attributes = span['attributes']
    assert attributes['response_data'] == {
        'message': {'content': content, 'role': 'assistant', 'tool_calls': [tool_call]}
    }
    assert attributes['request_data'] == {
        'messages': [{'role': 'user', 'content': "What's the weather like in Paris?"}]
    }
    assert {k: v for k, v in attributes.items() if k.startswith(('gen_ai.', 'logfire.tags'))} == snapshot(
        {
            'gen_ai.request.model': 'gpt-4o-mini',
            'gen_ai.usage.input_tokens': 50,
            'gen_ai.usage.output_tokens': 15,
            'gen_ai.system': 'openai',
            'gen_ai.provider.name': 'openai',
            'gen_ai.response.finish_reasons': ['tool_calls'],
            'logfire.tags': ['LLM'],
            'gen_ai.response.model': 'gpt-4o-mini',
        }
    )


def test_litellm_span_without_output(exporter: TestExporter) -> None:
    attributes = _litellm_attributes()
    del attributes['output.value']
    del attributes['llm.output_messages.0.message.content']
    _record_litellm_span(attributes)

    [span] = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert 'response_data' not in span['attributes']
    assert 'logfire.tags' not in span['attributes']


def test_litellm_span_cache_tokens(exporter: TestExporter) -> None:
    _record_litellm_span(
        _litellm_attributes(
            **{
                'llm.token_count.prompt': 1200,
                'llm.token_count.completion': 20,
                'llm.token_count.prompt_details.cache_read': 1000,
                'llm.token_count.prompt_details.cache_write': 100,
            }
        )
    )

    [span] = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert {k: v for k, v in span['attributes'].items() if k.startswith('gen_ai.usage.')} == snapshot(
        {
            'gen_ai.usage.input_tokens': 1200,
            'gen_ai.usage.output_tokens': 20,
            'gen_ai.usage.cache_read.input_tokens': 1000,
            'gen_ai.usage.cache_creation.input_tokens': 100,
        }
    )


def test_litellm_span_zero_cache_tokens_omitted(exporter: TestExporter) -> None:
    _record_litellm_span(
        _litellm_attributes(
            **{
                'llm.token_count.prompt': 80,
                'llm.token_count.completion': 18,
                'llm.token_count.prompt_details.cache_read': 0,
                'llm.token_count.prompt_details.cache_write': 0,
            }
        )
    )

    [span] = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert {k: v for k, v in span['attributes'].items() if k.startswith('gen_ai.usage.')} == snapshot(
        {'gen_ai.usage.input_tokens': 80, 'gen_ai.usage.output_tokens': 18}
    )


@pytest.mark.parametrize(
    ('span_name', 'operation_name'),
    [
        ('completion', 'chat'),
        ('completion_with_retries', 'chat'),
        ('acompletion', None),
        ('CreateEmbeddings', None),
    ],
)
def test_litellm_span_operation_name(exporter: TestExporter, span_name: str, operation_name: str | None) -> None:
    from opentelemetry.trace import get_tracer

    tracer = get_tracer('openinference.instrumentation.litellm')
    with tracer.start_as_current_span(
        span_name,
        attributes={
            'llm.model_name': 'text-embedding-3-small',
            'input.value': json.dumps({'input': 'hello'}),
            'output.value': 'hi',
            'llm.output_messages.0.message.content': 'hi',
        },
    ):
        pass

    [span] = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert span['attributes'].get('gen_ai.operation.name') == operation_name


@pytest.mark.parametrize(
    ('span_name', 'operation_name'),
    [
        ('completion', 'chat'),
        ('completion_with_retries', 'chat'),
        ('acompletion', None),
    ],
)
@pytest.mark.parametrize('output_value', [None, 'not json'])
def test_litellm_failed_span_operation_name(
    exporter: TestExporter, span_name: str, operation_name: str | None, output_value: str | None
) -> None:
    from opentelemetry.trace import get_tracer

    attributes: dict[str, Any] = {
        'llm.model_name': 'gpt-4o-mini',
        'input.value': json.dumps({'messages': [{'role': 'user', 'content': 'hello'}]}),
    }
    if output_value is not None:
        attributes['output.value'] = output_value

    tracer = get_tracer('openinference.instrumentation.litellm')
    with pytest.raises(RuntimeError):
        with tracer.start_as_current_span(span_name, attributes=attributes):
            raise RuntimeError('boom')

    [span] = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert span['attributes'].get('gen_ai.operation.name') == operation_name
    assert 'response_data' not in span['attributes']
    assert 'logfire.tags' not in span['attributes']
