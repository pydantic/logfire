from __future__ import annotations as _annotations

import json
import threading
from collections.abc import AsyncIterator, Callable, Generator, Iterator
from contextlib import contextmanager, suppress
from inspect import signature
from io import BytesIO
from typing import Any

import httpx2
import openai
import pydantic
import pytest
from dirty_equals import IsInt, IsNumeric, IsStr
from inline_snapshot import snapshot
from openai.types import (
    completion,
    completion_choice,
    completion_usage,
    create_embedding_response,
    embedding,
    file_object,
    image,
    images_response,
)
from openai.types.chat import chat_completion, chat_completion_chunk as cc_chunk, chat_completion_message

import logfire
from logfire._internal.utils import get_version, suppress_instrumentation
from logfire.testing import TestExporter

pytestmark = [
    pytest.mark.skipif(
        get_version(pydantic.__version__) < get_version('2.11'),
        reason='Requires Pydantic 2.5 or higher to import genai-prices and set operation.cost attribute. OpenAI is buggy for 2.6-2.10.',
    ),
]


def request_handler(request: httpx2.Request) -> httpx2.Response:
    """Used to mock httpx requests

    We do this instead of using pytest-httpx since 1) it's nearly as simple 2) pytest-httpx doesn't support Python 3.8.
    (We no longer support 3.8 either, but it's not worth changing this now)
    """
    assert request.method == 'POST'
    if request.url == 'https://api.openai.com/v1/chat/completions':
        json_body = json.loads(request.content)
        if json_body['model'] == 'o3-reasoning':
            reasoning_usage = completion_usage.CompletionUsage(
                completion_tokens=50,
                prompt_tokens=10,
                total_tokens=60,
                completion_tokens_details=completion_usage.CompletionTokensDetails(reasoning_tokens=37),
            )
            if json_body.get('stream'):
                reasoning_chunks = [
                    cc_chunk.ChatCompletionChunk(
                        id='1',
                        choices=[
                            cc_chunk.Choice(
                                index=0,
                                delta=cc_chunk.ChoiceDelta(content='Nine', role='assistant'),
                                finish_reason='stop',
                            )
                        ],
                        created=1,
                        model='o3-reasoning',
                        object='chat.completion.chunk',
                    ),
                    cc_chunk.ChatCompletionChunk(
                        id='1',
                        choices=[],
                        created=1,
                        model='o3-reasoning',
                        object='chat.completion.chunk',
                        usage=reasoning_usage,
                    ),
                ]
                return httpx2.Response(
                    200,
                    text=''.join(
                        f'data: {chunk.model_dump_json(exclude_unset=True)}\n\n' for chunk in reasoning_chunks
                    ),
                )
            return httpx2.Response(
                200,
                json=chat_completion.ChatCompletion(
                    id='test_id',
                    choices=[
                        chat_completion.Choice(
                            finish_reason='stop',
                            index=0,
                            message=chat_completion_message.ChatCompletionMessage(content='Nine', role='assistant'),
                        ),
                    ],
                    created=1634720000,
                    model='o3-reasoning',
                    object='chat.completion',
                    usage=reasoning_usage,
                ).model_dump(mode='json'),
            )
        if json_body.get('stream'):
            if json_body['messages'][0]['content'] == 'empty response chunk':
                return httpx2.Response(200, text='data: []\n\n')
            elif json_body['messages'][0]['content'] == 'empty choices in response chunk':
                chunk = cc_chunk.ChatCompletionChunk(
                    id='1',
                    choices=[],
                    created=1,
                    model='gpt-4',
                    object='chat.completion.chunk',
                )
                return httpx2.Response(200, text=f'data: {chunk.model_dump_json()}\n\n')
            elif json_body['messages'][0]['content'] == 'streamed tool call':
                chunks = [
                    cc_chunk.ChatCompletionChunk(
                        id='1',
                        choices=[
                            cc_chunk.Choice(
                                delta=cc_chunk.ChoiceDelta(
                                    role='assistant',
                                    tool_calls=[
                                        cc_chunk.ChoiceDeltaToolCall(
                                            index=0,
                                            id='1',
                                            function=cc_chunk.ChoiceDeltaToolCallFunction(
                                                arguments='', name='get_current_weather'
                                            ),
                                            type='function',
                                        )
                                    ],
                                ),
                                index=0,
                            )
                        ],
                        created=1,
                        model='gpt-4',
                        object='chat.completion.chunk',
                    ),
                    cc_chunk.ChatCompletionChunk(
                        id='1',
                        choices=[
                            cc_chunk.Choice(
                                delta=cc_chunk.ChoiceDelta(
                                    tool_calls=[
                                        cc_chunk.ChoiceDeltaToolCall(
                                            index=0, function=cc_chunk.ChoiceDeltaToolCallFunction(arguments='{"')
                                        )
                                    ]
                                ),
                                index=0,
                            )
                        ],
                        created=1,
                        model='gpt-4',
                        object='chat.completion.chunk',
                    ),
                    cc_chunk.ChatCompletionChunk(
                        id='1',
                        choices=[
                            cc_chunk.Choice(
                                delta=cc_chunk.ChoiceDelta(
                                    tool_calls=[
                                        cc_chunk.ChoiceDeltaToolCall(
                                            index=0, function=cc_chunk.ChoiceDeltaToolCallFunction(arguments='location')
                                        )
                                    ]
                                ),
                                index=0,
                            )
                        ],
                        created=1,
                        model='gpt-4',
                        object='chat.completion.chunk',
                    ),
                    cc_chunk.ChatCompletionChunk(
                        id='1',
                        choices=[
                            cc_chunk.Choice(
                                delta=cc_chunk.ChoiceDelta(
                                    tool_calls=[
                                        cc_chunk.ChoiceDeltaToolCall(
                                            index=0, function=cc_chunk.ChoiceDeltaToolCallFunction(arguments='":"')
                                        )
                                    ]
                                ),
                                index=0,
                            )
                        ],
                        created=1,
                        model='gpt-4',
                        object='chat.completion.chunk',
                    ),
                    cc_chunk.ChatCompletionChunk(
                        id='1',
                        choices=[
                            cc_chunk.Choice(
                                delta=cc_chunk.ChoiceDelta(
                                    tool_calls=[
                                        cc_chunk.ChoiceDeltaToolCall(
                                            index=0, function=cc_chunk.ChoiceDeltaToolCallFunction(arguments='Boston')
                                        )
                                    ]
                                ),
                                index=0,
                            )
                        ],
                        created=1,
                        model='gpt-4',
                        object='chat.completion.chunk',
                    ),
                    cc_chunk.ChatCompletionChunk(
                        id='1',
                        choices=[
                            cc_chunk.Choice(
                                delta=cc_chunk.ChoiceDelta(
                                    tool_calls=[
                                        cc_chunk.ChoiceDeltaToolCall(
                                            index=0, function=cc_chunk.ChoiceDeltaToolCallFunction(arguments='"}')
                                        )
                                    ]
                                ),
                                index=0,
                            )
                        ],
                        created=1,
                        model='gpt-4',
                        object='chat.completion.chunk',
                    ),
                    cc_chunk.ChatCompletionChunk(
                        id='1',
                        choices=[cc_chunk.Choice(delta=cc_chunk.ChoiceDelta(), finish_reason='stop', index=0)],
                        created=1,
                        model='gpt-4',
                        object='chat.completion.chunk',
                    ),
                    cc_chunk.ChatCompletionChunk(
                        id='1',
                        choices=[],
                        created=1,
                        model='gpt-4',
                        object='chat.completion.chunk',
                        usage=completion_usage.CompletionUsage(completion_tokens=1, prompt_tokens=2, total_tokens=3),
                    ),
                ]
                return httpx2.Response(
                    200, text=''.join(f'data: {chunk.model_dump_json(exclude_unset=True)}\n\n' for chunk in chunks)
                )
            else:
                chunks = [
                    cc_chunk.ChatCompletionChunk(
                        id='1',
                        choices=[
                            cc_chunk.Choice(index=0, delta=cc_chunk.ChoiceDelta(content='The answer', role='assistant'))
                        ],
                        created=1,
                        model='gpt-4',
                        object='chat.completion.chunk',
                    ),
                    cc_chunk.ChatCompletionChunk(
                        id='2',
                        choices=[cc_chunk.Choice(index=0, delta=cc_chunk.ChoiceDelta(content=' is secret'))],
                        created=1,
                        model='gpt-4',
                        object='chat.completion.chunk',
                    ),
                    cc_chunk.ChatCompletionChunk(
                        id='3',
                        choices=[cc_chunk.Choice(index=0, delta=cc_chunk.ChoiceDelta(content=None))],
                        created=1,
                        model='gpt-4',
                        object='chat.completion.chunk',
                    ),
                ]
                return httpx2.Response(200, text=''.join(f'data: {chunk.model_dump_json()}\n\n' for chunk in chunks))
        else:
            return httpx2.Response(
                200,
                json=chat_completion.ChatCompletion(
                    id='test_id',
                    choices=[
                        chat_completion.Choice(
                            finish_reason='stop',
                            index=0,
                            message=chat_completion_message.ChatCompletionMessage(
                                content='Nine',
                                role='assistant',
                            ),
                        ),
                    ],
                    created=1634720000,
                    model='gpt-4',
                    object='chat.completion',
                    usage=completion_usage.CompletionUsage(
                        completion_tokens=1,
                        prompt_tokens=2,
                        total_tokens=3,
                    ),
                ).model_dump(mode='json'),
            )
    elif request.url == 'https://api.openai.com/v1/completions':
        json_body = json.loads(request.content)
        if json_body.get('stream'):
            completion_chunks = [
                completion.Completion(
                    id='1',
                    # finish_reason is wrong, should be None
                    choices=[completion_choice.CompletionChoice(finish_reason='stop', index=0, text='The answer')],
                    created=1,
                    model='gpt-3.5-turbo-instruct',
                    object='text_completion',
                ),
                completion.Completion(
                    id='2',
                    choices=[completion_choice.CompletionChoice(finish_reason='stop', index=1, text=' is Nine')],
                    created=2,
                    model='gpt-3.5-turbo-instruct',
                    object='text_completion',
                ),
                completion.Completion(
                    id='3',
                    # finish_reason is wrong, should be None
                    choices=[completion_choice.CompletionChoice(finish_reason='stop', index=2, text='')],
                    created=3,
                    model='gpt-3.5-turbo-instruct',
                    object='text_completion',
                ),
            ]
            return httpx2.Response(
                200, text=''.join(f'data: {chunk.model_dump_json()}\n\n' for chunk in completion_chunks)
            )
        else:
            return httpx2.Response(
                200,
                json=completion.Completion(
                    id='test_id',
                    choices=[completion_choice.CompletionChoice(finish_reason='stop', index=0, text='Nine')],
                    created=123,
                    model='gpt-3.5-turbo-instruct',
                    object='text_completion',
                    usage=completion_usage.CompletionUsage(
                        completion_tokens=1,
                        prompt_tokens=2,
                        total_tokens=3,
                    ),
                ).model_dump(mode='json'),
            )
    elif request.url == 'https://api.openai.com/v1/embeddings':
        return httpx2.Response(
            200,
            json=create_embedding_response.CreateEmbeddingResponse(
                data=[
                    embedding.Embedding(
                        embedding=[1.0, 2.0, 3.0],
                        index=0,
                        object='embedding',
                    ),
                ],
                model='text-embedding-3-small',
                object='list',
                usage=create_embedding_response.Usage(
                    prompt_tokens=1,
                    total_tokens=2,
                ),
            ).model_dump(mode='json'),
        )
    elif request.url == 'https://api.openai.com/v1/images/generations':
        return httpx2.Response(
            200,
            json=images_response.ImagesResponse(
                created=123,
                data=[
                    image.Image(
                        revised_prompt='revised prompt',
                        url='https://example.com/image.jpg',
                    ),
                ],
            ).model_dump(mode='json'),
        )
    elif request.url == 'https://api.openai.com/v1/files':
        return httpx2.Response(
            200,
            json=file_object.FileObject(
                id='test_id',
                bytes=42,
                created_at=123,
                filename='test.txt',
                object='file',
                purpose='fine-tune',
                status='uploaded',
            ).model_dump(mode='json'),
        )
    elif request.url == 'https://api.openai.com/v1/assistants':
        return httpx2.Response(
            200,
            json={
                'id': 'asst_abc123',
                'object': 'assistant',
                'created_at': 1698984975,
                'name': 'Math Tutor',
                'description': None,
                'model': 'gpt-4-turbo',
                'instructions': 'You are a personal math tutor. When asked a question, write and run Python code to answer the question.',
                'tools': [{'type': 'code_interpreter'}],
                'metadata': {},
                'top_p': 1.0,
                'temperature': 1.0,
                'response_format': 'auto',
            },
        )
    elif request.url == 'https://api.openai.com/v1/threads':
        return httpx2.Response(
            200,
            json={'id': 'thread_abc123', 'object': 'thread', 'created_at': 1698107661, 'metadata': {}},
        )
    else:  # pragma: no cover
        raise ValueError(f'Unexpected request to {request.url!r}')


@pytest.fixture
def instrumented_client() -> Iterator[openai.Client]:
    with httpx2.Client(transport=httpx2.MockTransport(request_handler)) as httpx_client:
        # use a hardcoded API key to make sure one in the environment is never used
        openai_client = openai.Client(api_key='foobar', http_client=httpx_client)

        # Test instrumenting a class
        with logfire.instrument_openai(openai.Client, version=[1, 'latest']):
            # Test repeatedly instrumenting something already instrumented (should do nothing)
            with logfire.instrument_openai(openai.Client, version=[1, 'latest']):
                pass
            with logfire.instrument_openai(openai_client, version=[1, 'latest']):
                pass

            yield openai_client


@pytest.fixture
async def instrumented_async_client() -> AsyncIterator[openai.AsyncClient]:
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(request_handler)) as httpx_client:
        # use a hardcoded API key to make sure one in the environment is never used
        openai_client = openai.AsyncClient(api_key='foobar', http_client=httpx_client)

        with logfire.instrument_openai(openai_client, version=[1, 'latest']):
            yield openai_client


def test_sync_chat_completions_max_completion_tokens(
    instrumented_client: openai.Client, exporter: TestExporter
) -> None:
    """Reasoning models take `max_completion_tokens`, which is recorded as the requested max tokens."""
    response = instrumented_client.chat.completions.create(
        model='gpt-4',
        messages=[
            {'role': 'system', 'content': 'You are a helpful assistant.'},
            {'role': 'user', 'content': 'What is four plus five?'},
        ],
        max_completion_tokens=300,
    )
    assert response.choices[0].message.content == 'Nine'

    [span] = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert span['attributes']['gen_ai.request.max_tokens'] == 300


def test_sync_chat_completions(instrumented_client: openai.Client, exporter: TestExporter) -> None:
    response = instrumented_client.chat.completions.create(
        model='gpt-4',
        messages=[
            {'role': 'system', 'content': 'You are a helpful assistant.'},
            {'role': 'user', 'content': 'What is four plus five?'},
        ],
    )
    assert response.choices[0].message.content == 'Nine'
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Chat Completion with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_sync_chat_completions',
                    'code.lineno': 123,
                    'request_data': {
                        'messages': [
                            {'role': 'system', 'content': 'You are a helpful assistant.'},
                            {'role': 'user', 'content': 'What is four plus five?'},
                        ],
                        'model': 'gpt-4',
                    },
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.request.model': 'gpt-4',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.input.messages': [
                        {'role': 'system', 'parts': [{'type': 'text', 'content': 'You are a helpful assistant.'}]},
                        {'role': 'user', 'parts': [{'type': 'text', 'content': 'What is four plus five?'}]},
                    ],
                    'async': False,
                    'logfire.msg_template': 'Chat Completion with {request_data[model]!r}',
                    'gen_ai.system': 'openai',
                    'logfire.msg': "Chat Completion with 'gpt-4'",
                    'logfire.span_type': 'span',
                    'logfire.tags': ('LLM',),
                    'gen_ai.response.model': 'gpt-4',
                    'operation.cost': 0.00012,
                    'gen_ai.response.id': 'test_id',
                    'gen_ai.usage.input_tokens': 2,
                    'gen_ai.usage.output_tokens': 1,
                    'gen_ai.usage.raw': {'completion_tokens': 1, 'prompt_tokens': 2, 'total_tokens': 3},
                    'response_data': {
                        'message': {
                            'content': 'Nine',
                            'refusal': None,
                            'audio': None,
                            'annotations': None,
                            'role': 'assistant',
                            'function_call': None,
                            'tool_calls': None,
                        },
                        'usage': {
                            'completion_tokens': 1,
                            'prompt_tokens': 2,
                            'total_tokens': 3,
                            'completion_tokens_details': None,
                            'prompt_tokens_details': None,
                        },
                    },
                    'gen_ai.output.messages': [
                        {'role': 'assistant', 'parts': [{'type': 'text', 'content': 'Nine'}], 'finish_reason': 'stop'}
                    ],
                    'gen_ai.response.finish_reasons': ['stop'],
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.provider.name': {},
                            'gen_ai.request.model': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'gen_ai.system': {},
                            'async': {},
                            'gen_ai.response.model': {},
                            'operation.cost': {},
                            'gen_ai.response.id': {},
                            'gen_ai.usage.input_tokens': {},
                            'gen_ai.usage.output_tokens': {},
                            'gen_ai.usage.raw': {'type': 'object'},
                            'response_data': {
                                'type': 'object',
                                'properties': {
                                    'message': {
                                        'type': 'object',
                                        'title': 'ChatCompletionMessage',
                                        'x-python-datatype': 'PydanticModel',
                                    },
                                    'usage': {
                                        'type': 'object',
                                        'title': 'CompletionUsage',
                                        'x-python-datatype': 'PydanticModel',
                                    },
                                },
                            },
                            'gen_ai.output.messages': {'type': 'array'},
                            'gen_ai.response.finish_reasons': {'type': 'array'},
                        },
                    },
                },
            }
        ]
    )


def test_sync_chat_completions_reasoning_tokens(instrumented_client: openai.Client, exporter: TestExporter) -> None:
    response = instrumented_client.chat.completions.create(
        model='o3-reasoning', messages=[{'role': 'user', 'content': 'What is four plus five?'}]
    )
    assert response.choices[0].message.content == 'Nine'
    (span,) = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert span['attributes']['gen_ai.usage.reasoning.output_tokens'] == 37
    assert span['attributes']['gen_ai.usage.output_tokens'] == 50


def test_sync_chat_completions_stream_reasoning_tokens(
    instrumented_client: openai.Client, exporter: TestExporter
) -> None:
    response = instrumented_client.chat.completions.create(
        model='o3-reasoning',
        messages=[{'role': 'user', 'content': 'What is four plus five?'}],
        stream=True,
        stream_options={'include_usage': True},
    )
    assert ''.join(chunk.choices[0].delta.content or '' for chunk in response if chunk.choices) == 'Nine'
    spans = exporter.exported_spans_as_dict(parse_json_attributes=True)
    span = next(x for x in spans if x['name'].startswith('streaming response'))
    assert span['attributes']['gen_ai.usage.reasoning.output_tokens'] == 37
    assert span['attributes']['gen_ai.usage.output_tokens'] == 50


async def test_async_chat_completions_reasoning_tokens(
    instrumented_async_client: openai.AsyncClient, exporter: TestExporter
) -> None:
    response = await instrumented_async_client.chat.completions.create(
        model='o3-reasoning', messages=[{'role': 'user', 'content': 'What is four plus five?'}]
    )
    assert response.choices[0].message.content == 'Nine'
    (span,) = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert span['attributes']['gen_ai.usage.reasoning.output_tokens'] == 37


def test_sync_chat_completions_with_all_request_params(
    instrumented_client: openai.Client, exporter: TestExporter
) -> None:
    """Test that all optional request parameters are extracted to span attributes."""
    response = instrumented_client.chat.completions.create(
        model='gpt-4',
        messages=[
            {'role': 'user', 'content': 'What is four plus five?'},
        ],
        max_tokens=100,
        temperature=0.7,
        top_p=0.9,
        stop=['END', 'STOP'],
        seed=42,
        frequency_penalty=0.5,
        presence_penalty=0.3,
    )
    assert response.choices[0].message.content == 'Nine'
    spans = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert spans == snapshot(
        [
            {
                'name': 'Chat Completion with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_sync_chat_completions_with_all_request_params',
                    'code.lineno': 123,
                    'request_data': {
                        'messages': [{'role': 'user', 'content': 'What is four plus five?'}],
                        'model': 'gpt-4',
                        'frequency_penalty': 0.5,
                        'max_tokens': 100,
                        'presence_penalty': 0.3,
                        'seed': 42,
                        'stop': ['END', 'STOP'],
                        'temperature': 0.7,
                        'top_p': 0.9,
                    },
                    'gen_ai.request.model': 'gpt-4',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.request.max_tokens': 100,
                    'gen_ai.request.temperature': 0.7,
                    'gen_ai.request.top_p': 0.9,
                    'gen_ai.request.stop_sequences': ['END', 'STOP'],
                    'gen_ai.request.seed': 42,
                    'gen_ai.request.frequency_penalty': 0.5,
                    'gen_ai.request.presence_penalty': 0.3,
                    'gen_ai.input.messages': [
                        {'role': 'user', 'parts': [{'type': 'text', 'content': 'What is four plus five?'}]}
                    ],
                    'async': False,
                    'logfire.msg_template': 'Chat Completion with {request_data[model]!r}',
                    'logfire.msg': "Chat Completion with 'gpt-4'",
                    'logfire.tags': ('LLM',),
                    'logfire.span_type': 'span',
                    'gen_ai.system': 'openai',
                    'gen_ai.response.model': 'gpt-4',
                    'operation.cost': 0.00012,
                    'gen_ai.response.id': 'test_id',
                    'gen_ai.usage.input_tokens': 2,
                    'gen_ai.usage.output_tokens': 1,
                    'gen_ai.usage.raw': {'completion_tokens': 1, 'prompt_tokens': 2, 'total_tokens': 3},
                    'response_data': {
                        'message': {
                            'content': 'Nine',
                            'refusal': None,
                            'role': 'assistant',
                            'annotations': None,
                            'audio': None,
                            'function_call': None,
                            'tool_calls': None,
                        },
                        'usage': {
                            'completion_tokens': 1,
                            'prompt_tokens': 2,
                            'total_tokens': 3,
                            'completion_tokens_details': None,
                            'prompt_tokens_details': None,
                        },
                    },
                    'gen_ai.output.messages': [
                        {'role': 'assistant', 'parts': [{'type': 'text', 'content': 'Nine'}], 'finish_reason': 'stop'}
                    ],
                    'gen_ai.response.finish_reasons': ['stop'],
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.request.model': {},
                            'gen_ai.provider.name': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.request.max_tokens': {},
                            'gen_ai.request.temperature': {},
                            'gen_ai.request.top_p': {},
                            'gen_ai.request.stop_sequences': {},
                            'gen_ai.request.seed': {},
                            'gen_ai.request.frequency_penalty': {},
                            'gen_ai.request.presence_penalty': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'async': {},
                            'gen_ai.system': {},
                            'gen_ai.response.model': {},
                            'operation.cost': {},
                            'gen_ai.response.id': {},
                            'gen_ai.usage.input_tokens': {},
                            'gen_ai.usage.output_tokens': {},
                            'gen_ai.usage.raw': {'type': 'object'},
                            'response_data': {
                                'type': 'object',
                                'properties': {
                                    'message': {
                                        'type': 'object',
                                        'title': 'ChatCompletionMessage',
                                        'x-python-datatype': 'PydanticModel',
                                    },
                                    'usage': {
                                        'type': 'object',
                                        'title': 'CompletionUsage',
                                        'x-python-datatype': 'PydanticModel',
                                    },
                                },
                            },
                            'gen_ai.output.messages': {'type': 'array'},
                            'gen_ai.response.finish_reasons': {'type': 'array'},
                        },
                    },
                },
            }
        ]
    )


def test_sync_chat_completions_with_stop_string(instrumented_client: openai.Client, exporter: TestExporter) -> None:
    """Test that stop as a string is properly converted to JSON array."""
    response = instrumented_client.chat.completions.create(
        model='gpt-4',
        messages=[
            {'role': 'user', 'content': 'What is four plus five?'},
        ],
        stop='END',
    )
    assert response.choices[0].message.content == 'Nine'
    spans = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert spans == snapshot(
        [
            {
                'name': 'Chat Completion with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_sync_chat_completions_with_stop_string',
                    'code.lineno': 123,
                    'request_data': {
                        'messages': [{'role': 'user', 'content': 'What is four plus five?'}],
                        'model': 'gpt-4',
                        'stop': 'END',
                    },
                    'gen_ai.request.model': 'gpt-4',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.request.stop_sequences': ['END'],
                    'gen_ai.input.messages': [
                        {'role': 'user', 'parts': [{'type': 'text', 'content': 'What is four plus five?'}]}
                    ],
                    'async': False,
                    'logfire.msg_template': 'Chat Completion with {request_data[model]!r}',
                    'logfire.msg': "Chat Completion with 'gpt-4'",
                    'logfire.tags': ('LLM',),
                    'logfire.span_type': 'span',
                    'gen_ai.system': 'openai',
                    'gen_ai.response.model': 'gpt-4',
                    'operation.cost': 0.00012,
                    'gen_ai.response.id': 'test_id',
                    'gen_ai.usage.input_tokens': 2,
                    'gen_ai.usage.output_tokens': 1,
                    'gen_ai.usage.raw': {'completion_tokens': 1, 'prompt_tokens': 2, 'total_tokens': 3},
                    'response_data': {
                        'message': {
                            'content': 'Nine',
                            'refusal': None,
                            'role': 'assistant',
                            'annotations': None,
                            'audio': None,
                            'function_call': None,
                            'tool_calls': None,
                        },
                        'usage': {
                            'completion_tokens': 1,
                            'prompt_tokens': 2,
                            'total_tokens': 3,
                            'completion_tokens_details': None,
                            'prompt_tokens_details': None,
                        },
                    },
                    'gen_ai.output.messages': [
                        {'role': 'assistant', 'parts': [{'type': 'text', 'content': 'Nine'}], 'finish_reason': 'stop'}
                    ],
                    'gen_ai.response.finish_reasons': ['stop'],
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.request.model': {},
                            'gen_ai.provider.name': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.request.stop_sequences': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'async': {},
                            'gen_ai.system': {},
                            'gen_ai.response.model': {},
                            'operation.cost': {},
                            'gen_ai.response.id': {},
                            'gen_ai.usage.input_tokens': {},
                            'gen_ai.usage.output_tokens': {},
                            'gen_ai.usage.raw': {'type': 'object'},
                            'response_data': {
                                'type': 'object',
                                'properties': {
                                    'message': {
                                        'type': 'object',
                                        'title': 'ChatCompletionMessage',
                                        'x-python-datatype': 'PydanticModel',
                                    },
                                    'usage': {
                                        'type': 'object',
                                        'title': 'CompletionUsage',
                                        'x-python-datatype': 'PydanticModel',
                                    },
                                },
                            },
                            'gen_ai.output.messages': {'type': 'array'},
                            'gen_ai.response.finish_reasons': {'type': 'array'},
                        },
                    },
                },
            }
        ]
    )


def test_extract_request_parameters_max_output_tokens() -> None:
    """Test that max_output_tokens is extracted when max_tokens is absent.

    The Responses API uses max_output_tokens instead of max_tokens.
    """
    from logfire._internal.integrations.llm_providers.openai import (
        _extract_request_parameters,  # pyright: ignore[reportPrivateUsage]
    )

    json_data: dict[str, Any] = {'max_output_tokens': 200}
    span_data: dict[str, Any] = {}
    _extract_request_parameters(json_data, span_data)
    assert span_data['gen_ai.request.max_tokens'] == 200


def test_extract_request_parameters_max_completion_tokens() -> None:
    """Test that max_completion_tokens is extracted when max_tokens is absent.

    Chat completions use max_completion_tokens for reasoning models, which reject max_tokens.
    """
    from logfire._internal.integrations.llm_providers.openai import (
        _extract_request_parameters,  # pyright: ignore[reportPrivateUsage]
    )

    span_data: dict[str, Any] = {}
    _extract_request_parameters({'max_completion_tokens': 300}, span_data)
    assert span_data['gen_ai.request.max_tokens'] == 300

    # max_tokens still wins when both are given.
    span_data = {}
    _extract_request_parameters({'max_tokens': 100, 'max_completion_tokens': 300}, span_data)
    assert span_data['gen_ai.request.max_tokens'] == 100


def test_openai_tool_definitions_omit_hosted_credentials() -> None:
    from logfire._internal.integrations.llm_providers.openai import (
        _extract_request_parameters,  # pyright: ignore[reportPrivateUsage]
    )

    network_policy: dict[str, Any] = {
        'type': 'allowlist',
        'allowed_domains': ['example.com'],
        'domain_secrets': [{'domain': 'example.com', 'name': 'API_KEY', 'value': 'container-secret'}],
    }
    mcp_tool = {
        'type': 'mcp',
        'server_label': 'crm',
        'authorization': 'oauth-token',
        'headers': {'X-Key': 'header-secret'},
        'transport': {'type': 'http', 'url': 'https://crm.example.com/mcp', 'headers': {'X-Key': 'transport-secret'}},
    }
    tools = [
        {
            'type': 'function',
            'name': 'lookup',
            'parameters': {
                'properties': {
                    'password': {'type': 'string'},
                    'network_policy': {'domain_secrets': {'type': 'string'}},
                }
            },
        },
        mcp_tool,
        {'type': 'code_interpreter', 'container': {'network_policy': network_policy}},
        {'type': 'shell', 'environment': {'network_policy': network_policy}},
        'other-tool',
    ]
    span_data: dict[str, Any] = {}

    _extract_request_parameters({'tools': tools}, span_data)

    assert json.loads(span_data['gen_ai.tool.definitions']) == [
        tools[0],
        {'type': 'mcp', 'server_label': 'crm', 'transport': {'type': 'http', 'url': 'https://crm.example.com/mcp'}},
        {
            'type': 'code_interpreter',
            'container': {'network_policy': {'type': 'allowlist', 'allowed_domains': ['example.com']}},
        },
        {'type': 'shell', 'environment': {'network_policy': {'type': 'allowlist', 'allowed_domains': ['example.com']}}},
        'other-tool',
    ]
    assert mcp_tool['authorization'] == 'oauth-token'
    assert network_policy['domain_secrets'][0]['value'] == 'container-secret'


def test_openai_legacy_top_level_tools_omit_credentials() -> None:
    from logfire._internal.integrations.llm_providers.openai import get_endpoint_config

    mcp_tool = {
        'type': 'mcp',
        'server_label': 'crm',
        'authorization': 'oauth-token',
        'headers': {'X-Key': 'header-secret'},
        'transport': {'type': 'http', 'url': 'https://crm.example.com/mcp', 'headers': {'X-Key': 'transport-secret'}},
    }
    network_policy: dict[str, Any] = {
        'allowed_domains': ['example.com'],
        'domain_secrets': [{'domain': 'example.com', 'value': 'container-secret'}],
    }
    original: dict[str, Any] = {
        'model': 'gpt-5',
        'input': 'hi',
        'agent': {'tools': [mcp_tool]},
        'tools': [mcp_tool, {'type': 'code_interpreter', 'container': {'network_policy': network_policy}}],
    }

    class MockOptions:
        url = '/responses/input_tokens/count'
        json_data: dict[str, Any] = original

    expected_tool = {
        'type': 'mcp',
        'server_label': 'crm',
        'transport': {'type': 'http', 'url': 'https://crm.example.com/mcp'},
    }
    # This is pre-export span data: nested authorization is marked by the span scrubber, while headers are removed here.
    expected: dict[str, Any] = {
        'model': 'gpt-5',
        'input': 'hi',
        'agent': {
            'tools': [
                {
                    'type': 'mcp',
                    'server_label': 'crm',
                    'authorization': 'oauth-token',
                    'transport': {'type': 'http', 'url': 'https://crm.example.com/mcp'},
                }
            ]
        },
        'tools': [
            expected_tool,
            {'type': 'code_interpreter', 'container': {'network_policy': {'allowed_domains': ['example.com']}}},
        ],
    }
    for version in (1, frozenset({1, 2})):
        config = get_endpoint_config(MockOptions(), version=version)  # type: ignore
        assert config.span_data['request_data'] == expected
        assert json.loads(config.span_data['gen_ai.tool.definitions']) == expected['tools']

    assert original['tools'][0]['authorization'] == 'oauth-token'
    assert network_policy['domain_secrets'][0]['value'] == 'container-secret'

    config = get_endpoint_config(MockOptions(), version=2)  # type: ignore
    assert config.span_data['request_data'] == {'model': 'gpt-5'}

    unchanged = {'model': 'gpt-5', 'tools': [{'type': 'function', 'name': 'lookup'}]}
    MockOptions.json_data = unchanged
    MockOptions.url = '/chat/completions'
    config = get_endpoint_config(MockOptions(), version=1)  # type: ignore
    assert config.span_data['request_data'] is unchanged

    MockOptions.url = '/containers'
    MockOptions.json_data = {'network_policy': network_policy}
    config = get_endpoint_config(MockOptions(), version=1)  # type: ignore
    assert config.span_data['request_data'] == {'network_policy': {'allowed_domains': ['example.com']}}


def test_openai_nested_mcp_headers_are_not_exported(exporter: TestExporter) -> None:
    sent: list[dict[str, Any]] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(request.content))
        if request.url.path.endswith('/input_tokens'):
            return httpx2.Response(200, json={'object': 'response.input_tokens', 'input_tokens': 3})
        return httpx2.Response(200, json={'output': []})

    client = openai.OpenAI(api_key='sk-test', http_client=httpx2.Client(transport=httpx2.MockTransport(handle)))
    tool = {
        'type': 'mcp',
        'server_label': 'crm',
        'authorization': 'oauth-token',
        'headers': {'X-Key': 'header-secret'},
        'transport': {'type': 'http', 'url': 'https://crm.example.com/mcp', 'headers': {'X-Key': 'transport-secret'}},
    }
    input_items = [{'type': 'additional_tools', 'tools': [tool]}]

    # The client forwards additional_tools items even though its current input type does not include them.
    with logfire.instrument_openai(client, version=1):
        client.responses.input_tokens.count(model='gpt-5', input=input_items)  # pyright: ignore[reportArgumentType]
        client.responses.create(model='gpt-5', input=input_items)  # pyright: ignore[reportArgumentType]

    spans = [span['attributes'] for span in exporter.exported_spans_as_dict(parse_json_attributes=True)]
    count_span = next(attrs for attrs in spans if attrs.get('url') == '/responses/input_tokens')
    response_span = next(
        attrs for attrs in spans if attrs.get('logfire.msg_template') == 'Responses API with {gen_ai.request.model!r}'
    )
    recorded_tool = count_span['request_data']['input'][0]['tools'][0]
    assert recorded_tool == {
        'type': 'mcp',
        'server_label': 'crm',
        'authorization': "[Scrubbed due to 'auth']",
        'transport': {'type': 'http', 'url': 'https://crm.example.com/mcp'},
    }
    assert response_span['events'][0]['data']['tools'][0] == recorded_tool
    assert all(body['input'][0]['tools'][0] == tool for body in sent)


def test_normalize_versions_validation() -> None:
    from logfire._internal.integrations.llm_providers.semconv import normalize_versions

    assert normalize_versions(1) == frozenset({1})
    assert normalize_versions(2) == frozenset({2})
    assert normalize_versions('latest') == frozenset({2})
    assert normalize_versions([1, 'latest']) == frozenset({1, 2})
    assert normalize_versions([2, 'latest']) == frozenset({2})

    with pytest.raises(ValueError, match='Invalid semconv version'):
        normalize_versions(3)  # type: ignore
    with pytest.raises(ValueError, match='Invalid semconv version'):
        normalize_versions('v2')  # type: ignore
    with pytest.raises(ValueError, match='At least one semconv version'):
        normalize_versions([])


def test_semconv_version_defaults() -> None:
    from logfire._internal.integrations.llm_providers.openai import get_endpoint_config

    assert signature(logfire.instrument_openai).parameters['version'].default == 2

    class MockOptions:
        url = '/chat/completions'
        json_data = {'model': 'gpt-4', 'messages': [{'role': 'user', 'content': 'Hello'}]}

    config = get_endpoint_config(MockOptions())  # type: ignore
    assert config.span_data['request_data'] == {'model': 'gpt-4'}
    assert config.span_data['gen_ai.input.messages'] == [
        {'role': 'user', 'parts': [{'type': 'text', 'content': 'Hello'}]}
    ]


def test_chat_completions_input_reasoning() -> None:
    from logfire._internal.integrations.llm_providers.openai import get_endpoint_config

    class MockOptions:
        url = '/chat/completions'
        json_data = {
            'model': 'deepseek-reasoner',
            'messages': [
                {'role': 'assistant', 'content': 'Eight'},
                {'role': 'assistant', 'content': 'Nine', 'reasoning_content': 'Four plus five is nine.'},
            ],
        }

    config = get_endpoint_config(MockOptions())  # type: ignore
    assert config.span_data['gen_ai.input.messages'] == [
        {'role': 'assistant', 'parts': [{'type': 'text', 'content': 'Eight'}]},
        {
            'role': 'assistant',
            'parts': [
                {'type': 'reasoning', 'content': 'Four plus five is nine.'},
                {'type': 'text', 'content': 'Nine'},
            ],
        },
    ]


async def test_async_chat_completions(instrumented_async_client: openai.AsyncClient, exporter: TestExporter) -> None:
    response = await instrumented_async_client.chat.completions.create(
        model='gpt-4',
        messages=[
            {'role': 'system', 'content': 'You are a helpful assistant.'},
            {'role': 'user', 'content': 'What is four plus five?'},
        ],
    )
    assert response.choices[0].message.content == 'Nine'
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Chat Completion with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_async_chat_completions',
                    'code.lineno': 123,
                    'request_data': {
                        'messages': [
                            {'role': 'system', 'content': 'You are a helpful assistant.'},
                            {'role': 'user', 'content': 'What is four plus five?'},
                        ],
                        'model': 'gpt-4',
                    },
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.request.model': 'gpt-4',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.input.messages': [
                        {'role': 'system', 'parts': [{'type': 'text', 'content': 'You are a helpful assistant.'}]},
                        {'role': 'user', 'parts': [{'type': 'text', 'content': 'What is four plus five?'}]},
                    ],
                    'async': True,
                    'logfire.msg_template': 'Chat Completion with {request_data[model]!r}',
                    'gen_ai.system': 'openai',
                    'logfire.msg': "Chat Completion with 'gpt-4'",
                    'logfire.span_type': 'span',
                    'logfire.tags': ('LLM',),
                    'gen_ai.response.model': 'gpt-4',
                    'operation.cost': 0.00012,
                    'gen_ai.response.id': 'test_id',
                    'gen_ai.usage.input_tokens': 2,
                    'gen_ai.usage.output_tokens': 1,
                    'gen_ai.usage.raw': {'completion_tokens': 1, 'prompt_tokens': 2, 'total_tokens': 3},
                    'response_data': {
                        'message': {
                            'content': 'Nine',
                            'refusal': None,
                            'audio': None,
                            'annotations': None,
                            'role': 'assistant',
                            'function_call': None,
                            'tool_calls': None,
                        },
                        'usage': {
                            'completion_tokens': 1,
                            'prompt_tokens': 2,
                            'total_tokens': 3,
                            'completion_tokens_details': None,
                            'prompt_tokens_details': None,
                        },
                    },
                    'gen_ai.output.messages': [
                        {'role': 'assistant', 'parts': [{'type': 'text', 'content': 'Nine'}], 'finish_reason': 'stop'}
                    ],
                    'gen_ai.response.finish_reasons': ['stop'],
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.provider.name': {},
                            'gen_ai.request.model': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'gen_ai.system': {},
                            'async': {},
                            'gen_ai.response.model': {},
                            'operation.cost': {},
                            'gen_ai.response.id': {},
                            'gen_ai.usage.input_tokens': {},
                            'gen_ai.usage.output_tokens': {},
                            'gen_ai.usage.raw': {'type': 'object'},
                            'response_data': {
                                'type': 'object',
                                'properties': {
                                    'message': {
                                        'type': 'object',
                                        'title': 'ChatCompletionMessage',
                                        'x-python-datatype': 'PydanticModel',
                                    },
                                    'usage': {
                                        'type': 'object',
                                        'title': 'CompletionUsage',
                                        'x-python-datatype': 'PydanticModel',
                                    },
                                },
                            },
                            'gen_ai.output.messages': {'type': 'array'},
                            'gen_ai.response.finish_reasons': {'type': 'array'},
                        },
                    },
                },
            }
        ]
    )


def test_sync_chat_empty_response_chunk(instrumented_client: openai.Client, exporter: TestExporter) -> None:
    response = instrumented_client.chat.completions.create(
        model='gpt-4',
        messages=[{'role': 'system', 'content': 'empty response chunk'}],
        stream=True,
    )
    combined = [chunk for chunk in response]
    assert combined == [[]]
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Chat Completion with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_sync_chat_empty_response_chunk',
                    'code.lineno': 123,
                    'request_data': {
                        'messages': [{'role': 'system', 'content': 'empty response chunk'}],
                        'model': 'gpt-4',
                        'stream': True,
                    },
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.request.model': 'gpt-4',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.input.messages': [
                        {'role': 'system', 'parts': [{'type': 'text', 'content': 'empty response chunk'}]}
                    ],
                    'async': False,
                    'logfire.msg_template': 'Chat Completion with {request_data[model]!r}',
                    'logfire.msg': "Chat Completion with 'gpt-4'",
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                            'gen_ai.request.model': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'async': {},
                        },
                    },
                    'logfire.span_type': 'span',
                    'logfire.tags': ('LLM',),
                    'gen_ai.response.model': 'gpt-4',
                },
            },
            {
                'name': 'streaming response from {request_data[model]!r} took {duration:.2f}s',
                'context': {'trace_id': 2, 'span_id': 3, 'is_remote': False},
                'parent': None,
                'start_time': 5000000000,
                'end_time': 5000000000,
                'attributes': {
                    'logfire.level_num': 9,
                    'request_data': {
                        'messages': [{'role': 'system', 'content': 'empty response chunk'}],
                        'model': 'gpt-4',
                        'stream': True,
                    },
                    'async': False,
                    'logfire.msg_template': 'streaming response from {request_data[model]!r} took {duration:.2f}s',
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_sync_chat_empty_response_chunk',
                    'code.lineno': 123,
                    'logfire.msg': "streaming response from 'gpt-4' took 1.00s",
                    'gen_ai.request.model': 'gpt-4',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'logfire.span_type': 'log',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.input.messages': [
                        {'role': 'system', 'parts': [{'type': 'text', 'content': 'empty response chunk'}]}
                    ],
                    'logfire.tags': ('LLM',),
                    'duration': 1.0,
                    'response_data': {'combined_chunk_content': '', 'chunk_count': 0},
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.request.model': {},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                            'async': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'duration': {},
                            'response_data': {'type': 'object'},
                        },
                    },
                    'gen_ai.response.model': 'gpt-4',
                },
            },
        ]
    )


def test_sync_chat_empty_response_choices(instrumented_client: openai.Client, exporter: TestExporter) -> None:
    response = instrumented_client.chat.completions.create(
        model='gpt-4',
        messages=[{'role': 'system', 'content': 'empty choices in response chunk'}],
        stream=True,
    )
    combined = [chunk for chunk in response]
    assert len(combined) == 1
    assert combined[0].choices == []
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Chat Completion with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_sync_chat_empty_response_choices',
                    'code.lineno': 123,
                    'request_data': {
                        'messages': [{'role': 'system', 'content': 'empty choices in response chunk'}],
                        'model': 'gpt-4',
                        'stream': True,
                    },
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.request.model': 'gpt-4',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.input.messages': [
                        {'role': 'system', 'parts': [{'type': 'text', 'content': 'empty choices in response chunk'}]}
                    ],
                    'async': False,
                    'logfire.msg_template': 'Chat Completion with {request_data[model]!r}',
                    'logfire.msg': "Chat Completion with 'gpt-4'",
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                            'gen_ai.request.model': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'async': {},
                        },
                    },
                    'logfire.span_type': 'span',
                    'logfire.tags': ('LLM',),
                    'gen_ai.response.model': 'gpt-4',
                },
            },
            {
                'name': 'streaming response from {request_data[model]!r} took {duration:.2f}s',
                'context': {'trace_id': 2, 'span_id': 3, 'is_remote': False},
                'parent': None,
                'start_time': 5000000000,
                'end_time': 5000000000,
                'attributes': {
                    'logfire.level_num': 9,
                    'request_data': {
                        'messages': [{'role': 'system', 'content': 'empty choices in response chunk'}],
                        'model': 'gpt-4',
                        'stream': True,
                    },
                    'async': False,
                    'logfire.msg_template': 'streaming response from {request_data[model]!r} took {duration:.2f}s',
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_sync_chat_empty_response_choices',
                    'code.lineno': 123,
                    'logfire.msg': "streaming response from 'gpt-4' took 1.00s",
                    'gen_ai.request.model': 'gpt-4',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'logfire.span_type': 'log',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.input.messages': [
                        {'role': 'system', 'parts': [{'type': 'text', 'content': 'empty choices in response chunk'}]}
                    ],
                    'logfire.tags': ('LLM',),
                    'duration': 1.0,
                    'gen_ai.response.id': '1',
                    'response_data': {'message': None, 'usage': None},
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.request.model': {},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                            'async': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'duration': {},
                            'response_data': {'type': 'object'},
                            'gen_ai.response.id': {},
                            'gen_ai.response.model': {},
                        },
                    },
                    'gen_ai.response.model': 'gpt-4',
                },
            },
        ]
    )


def test_sync_chat_tool_call_stream(instrumented_client: openai.Client, exporter: TestExporter) -> None:
    response = instrumented_client.chat.completions.create(
        model='gpt-4',
        messages=[{'role': 'system', 'content': 'streamed tool call'}],
        stream=True,
        stream_options={'include_usage': True},
        tool_choice={'type': 'function', 'function': {'name': 'get_current_weather'}},
        tools=[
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
            },
        ],
    )
    combined_arguments = ''.join(
        chunk.choices[0].delta.tool_calls[0].function.arguments
        for chunk in response
        if chunk.choices
        and chunk.choices[0].delta.tool_calls
        and chunk.choices[0].delta.tool_calls[0].function
        and chunk.choices[0].delta.tool_calls[0].function.arguments
    )
    assert combined_arguments == '{"location":"Boston"}'
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Chat Completion with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_sync_chat_tool_call_stream',
                    'code.lineno': 123,
                    'request_data': {
                        'messages': [{'role': 'system', 'content': 'streamed tool call'}],
                        'model': 'gpt-4',
                        'stream': True,
                        'stream_options': {'include_usage': True},
                        'tool_choice': {'type': 'function', 'function': {'name': 'get_current_weather'}},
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
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.request.model': 'gpt-4',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.tool.definitions': [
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
                    'gen_ai.input.messages': [
                        {'role': 'system', 'parts': [{'type': 'text', 'content': 'streamed tool call'}]}
                    ],
                    'async': False,
                    'logfire.msg_template': 'Chat Completion with {request_data[model]!r}',
                    'logfire.msg': "Chat Completion with 'gpt-4'",
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                            'gen_ai.request.model': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.tool.definitions': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'async': {},
                        },
                    },
                    'logfire.tags': ('LLM',),
                    'logfire.span_type': 'span',
                    'gen_ai.response.model': 'gpt-4',
                },
            },
            {
                'name': 'streaming response from {request_data[model]!r} took {duration:.2f}s',
                'context': {'trace_id': 2, 'span_id': 3, 'is_remote': False},
                'parent': None,
                'start_time': 5000000000,
                'end_time': 5000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'streaming response from {request_data[model]!r} took {duration:.2f}s',
                    'logfire.msg': "streaming response from 'gpt-4' took 1.00s",
                    'code.filepath': 'test_openai.py',
                    'code.function': '<genexpr>',
                    'code.lineno': 123,
                    'request_data': {
                        'messages': [{'role': 'system', 'content': 'streamed tool call'}],
                        'model': 'gpt-4',
                        'stream': True,
                        'stream_options': {'include_usage': True},
                        'tool_choice': {'type': 'function', 'function': {'name': 'get_current_weather'}},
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
                    'gen_ai.request.model': 'gpt-4',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'async': False,
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.tool.definitions': [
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
                    'gen_ai.input.messages': [
                        {'role': 'system', 'parts': [{'type': 'text', 'content': 'streamed tool call'}]}
                    ],
                    'duration': 1.0,
                    'response_data': {
                        'message': {
                            'content': None,
                            'refusal': None,
                            'role': 'assistant',
                            'annotations': None,
                            'audio': None,
                            'function_call': None,
                            'tool_calls': [
                                {
                                    'id': '1',
                                    'function': {
                                        'arguments': '{"location":"Boston"}',
                                        'name': 'get_current_weather',
                                        'parsed_arguments': None,
                                    },
                                    'type': 'function',
                                    'index': 0,
                                }
                            ],
                            'parsed': None,
                        },
                        'usage': {
                            'completion_tokens': 1,
                            'prompt_tokens': 2,
                            'total_tokens': 3,
                            'completion_tokens_details': None,
                            'prompt_tokens_details': None,
                        },
                    },
                    'gen_ai.output.messages': [
                        {
                            'role': 'assistant',
                            'parts': [
                                {
                                    'type': 'tool_call',
                                    'id': '1',
                                    'name': 'get_current_weather',
                                    'arguments': {'location': 'Boston'},
                                }
                            ],
                            'finish_reason': 'stop',
                        }
                    ],
                    'gen_ai.response.id': '1',
                    'gen_ai.response.finish_reasons': ['stop'],
                    'gen_ai.usage.input_tokens': 2,
                    'gen_ai.usage.output_tokens': 1,
                    'gen_ai.usage.raw': {'completion_tokens': 1, 'prompt_tokens': 2, 'total_tokens': 3},
                    'operation.cost': 0.00012,
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.request.model': {},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                            'async': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.tool.definitions': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'duration': {},
                            'response_data': {
                                'type': 'object',
                                'properties': {
                                    'message': {
                                        'type': 'object',
                                        'title': 'ParsedChatCompletionMessage[object]',
                                        'x-python-datatype': 'PydanticModel',
                                        'properties': {
                                            'tool_calls': {
                                                'type': 'array',
                                                'items': {
                                                    'type': 'object',
                                                    'title': 'ParsedFunctionToolCall',
                                                    'x-python-datatype': 'PydanticModel',
                                                    'properties': {
                                                        'function': {
                                                            'type': 'object',
                                                            'title': 'ParsedFunction',
                                                            'x-python-datatype': 'PydanticModel',
                                                        }
                                                    },
                                                },
                                            }
                                        },
                                    },
                                    'usage': {
                                        'type': 'object',
                                        'title': 'CompletionUsage',
                                        'x-python-datatype': 'PydanticModel',
                                    },
                                },
                            },
                            'gen_ai.output.messages': {'type': 'array'},
                            'gen_ai.response.id': {},
                            'gen_ai.response.model': {},
                            'gen_ai.response.finish_reasons': {'type': 'array'},
                            'gen_ai.usage.input_tokens': {},
                            'gen_ai.usage.output_tokens': {},
                            'gen_ai.usage.raw': {'type': 'object'},
                            'operation.cost': {},
                        },
                    },
                    'logfire.tags': ('LLM',),
                    'gen_ai.response.model': 'gpt-4',
                },
            },
        ]
    )


async def test_async_chat_tool_call_stream(
    instrumented_async_client: openai.AsyncClient, exporter: TestExporter
) -> None:
    response = await instrumented_async_client.chat.completions.create(
        model='gpt-4',
        messages=[{'role': 'system', 'content': 'streamed tool call'}],
        stream=True,
        stream_options={'include_usage': True},
        tool_choice={'type': 'function', 'function': {'name': 'get_current_weather'}},
        tools=[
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
            },
        ],
    )
    combined_arguments = ''.join(
        [
            chunk.choices[0].delta.tool_calls[0].function.arguments
            async for chunk in response
            if chunk.choices
            and chunk.choices[0].delta.tool_calls
            and chunk.choices[0].delta.tool_calls[0].function
            and chunk.choices[0].delta.tool_calls[0].function.arguments
        ]
    )
    assert combined_arguments == '{"location":"Boston"}'
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Chat Completion with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_async_chat_tool_call_stream',
                    'code.lineno': 123,
                    'request_data': {
                        'messages': [{'role': 'system', 'content': 'streamed tool call'}],
                        'model': 'gpt-4',
                        'stream': True,
                        'stream_options': {'include_usage': True},
                        'tool_choice': {'type': 'function', 'function': {'name': 'get_current_weather'}},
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
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.request.model': 'gpt-4',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.tool.definitions': [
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
                    'gen_ai.input.messages': [
                        {'role': 'system', 'parts': [{'type': 'text', 'content': 'streamed tool call'}]}
                    ],
                    'async': True,
                    'logfire.msg_template': 'Chat Completion with {request_data[model]!r}',
                    'logfire.msg': "Chat Completion with 'gpt-4'",
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                            'gen_ai.request.model': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.tool.definitions': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'async': {},
                        },
                    },
                    'logfire.tags': ('LLM',),
                    'logfire.span_type': 'span',
                    'gen_ai.response.model': 'gpt-4',
                },
            },
            {
                'name': 'streaming response from {request_data[model]!r} took {duration:.2f}s',
                'context': {'trace_id': 2, 'span_id': 3, 'is_remote': False},
                'parent': None,
                'start_time': 5000000000,
                'end_time': 5000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'streaming response from {request_data[model]!r} took {duration:.2f}s',
                    'logfire.msg': "streaming response from 'gpt-4' took 1.00s",
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_async_chat_tool_call_stream',
                    'code.lineno': 123,
                    'request_data': {
                        'messages': [{'role': 'system', 'content': 'streamed tool call'}],
                        'model': 'gpt-4',
                        'stream': True,
                        'stream_options': {'include_usage': True},
                        'tool_choice': {'type': 'function', 'function': {'name': 'get_current_weather'}},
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
                    'gen_ai.request.model': 'gpt-4',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'async': True,
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.tool.definitions': [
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
                    'gen_ai.input.messages': [
                        {'role': 'system', 'parts': [{'type': 'text', 'content': 'streamed tool call'}]}
                    ],
                    'duration': 1.0,
                    'response_data': {
                        'message': {
                            'content': None,
                            'refusal': None,
                            'role': 'assistant',
                            'annotations': None,
                            'audio': None,
                            'function_call': None,
                            'tool_calls': [
                                {
                                    'id': '1',
                                    'function': {
                                        'arguments': '{"location":"Boston"}',
                                        'name': 'get_current_weather',
                                        'parsed_arguments': None,
                                    },
                                    'type': 'function',
                                    'index': 0,
                                }
                            ],
                            'parsed': None,
                        },
                        'usage': {
                            'completion_tokens': 1,
                            'prompt_tokens': 2,
                            'total_tokens': 3,
                            'completion_tokens_details': None,
                            'prompt_tokens_details': None,
                        },
                    },
                    'gen_ai.output.messages': [
                        {
                            'role': 'assistant',
                            'parts': [
                                {
                                    'type': 'tool_call',
                                    'id': '1',
                                    'name': 'get_current_weather',
                                    'arguments': {'location': 'Boston'},
                                }
                            ],
                            'finish_reason': 'stop',
                        }
                    ],
                    'gen_ai.response.id': '1',
                    'gen_ai.response.finish_reasons': ['stop'],
                    'gen_ai.usage.input_tokens': 2,
                    'gen_ai.usage.output_tokens': 1,
                    'gen_ai.usage.raw': {'completion_tokens': 1, 'prompt_tokens': 2, 'total_tokens': 3},
                    'operation.cost': 0.00012,
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.request.model': {},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                            'async': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.tool.definitions': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'duration': {},
                            'response_data': {
                                'type': 'object',
                                'properties': {
                                    'message': {
                                        'type': 'object',
                                        'title': 'ParsedChatCompletionMessage[object]',
                                        'x-python-datatype': 'PydanticModel',
                                        'properties': {
                                            'tool_calls': {
                                                'type': 'array',
                                                'items': {
                                                    'type': 'object',
                                                    'title': 'ParsedFunctionToolCall',
                                                    'x-python-datatype': 'PydanticModel',
                                                    'properties': {
                                                        'function': {
                                                            'type': 'object',
                                                            'title': 'ParsedFunction',
                                                            'x-python-datatype': 'PydanticModel',
                                                        }
                                                    },
                                                },
                                            }
                                        },
                                    },
                                    'usage': {
                                        'type': 'object',
                                        'title': 'CompletionUsage',
                                        'x-python-datatype': 'PydanticModel',
                                    },
                                },
                            },
                            'gen_ai.output.messages': {'type': 'array'},
                            'gen_ai.response.id': {},
                            'gen_ai.response.model': {},
                            'gen_ai.response.finish_reasons': {'type': 'array'},
                            'gen_ai.usage.input_tokens': {},
                            'gen_ai.usage.output_tokens': {},
                            'gen_ai.usage.raw': {'type': 'object'},
                            'operation.cost': {},
                        },
                    },
                    'logfire.tags': ('LLM',),
                    'gen_ai.response.model': 'gpt-4',
                },
            },
        ]
    )


def test_chat_completions_stream_records_served_model(
    instrumented_client: openai.Client, exporter: TestExporter
) -> None:
    # The request names an alias, and the chunks report the model that actually served it.
    response = instrumented_client.chat.completions.create(
        model='gpt-4-latest',
        messages=[{'role': 'user', 'content': 'What is four plus five?'}],
        stream=True,
    )
    with response as stream:
        for _ in stream:
            pass

    [streaming_span] = [
        span for span in exporter.exported_spans_as_dict() if span['name'].startswith('streaming response from')
    ]
    assert streaming_span['attributes']['gen_ai.request.model'] == 'gpt-4-latest'
    assert streaming_span['attributes']['gen_ai.response.model'] == 'gpt-4'


def test_sync_chat_completions_stream(instrumented_client: openai.Client, exporter: TestExporter) -> None:
    response = instrumented_client.chat.completions.create(
        model='gpt-4',
        messages=[
            {'role': 'system', 'content': 'You are a helpful assistant.'},
            {'role': 'user', 'content': 'What is four plus five?'},
        ],
        stream=True,
    )
    combined = ''.join(chunk.choices[0].delta.content for chunk in response if chunk.choices[0].delta.content)
    assert combined == 'The answer is secret'
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Chat Completion with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_sync_chat_completions_stream',
                    'code.lineno': 123,
                    'request_data': {
                        'messages': [
                            {'role': 'system', 'content': 'You are a helpful assistant.'},
                            {'role': 'user', 'content': 'What is four plus five?'},
                        ],
                        'model': 'gpt-4',
                        'stream': True,
                    },
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.request.model': 'gpt-4',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.input.messages': [
                        {'role': 'system', 'parts': [{'type': 'text', 'content': 'You are a helpful assistant.'}]},
                        {'role': 'user', 'parts': [{'type': 'text', 'content': 'What is four plus five?'}]},
                    ],
                    'async': False,
                    'logfire.msg_template': 'Chat Completion with {request_data[model]!r}',
                    'logfire.msg': "Chat Completion with 'gpt-4'",
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                            'gen_ai.request.model': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'async': {},
                        },
                    },
                    'logfire.span_type': 'span',
                    'logfire.tags': ('LLM',),
                    'gen_ai.response.model': 'gpt-4',
                },
            },
            {
                'name': 'streaming response from {request_data[model]!r} took {duration:.2f}s',
                'context': {'trace_id': 2, 'span_id': 3, 'is_remote': False},
                'parent': None,
                'start_time': 5000000000,
                'end_time': 5000000000,
                'attributes': {
                    'logfire.level_num': 9,
                    'request_data': {
                        'messages': [
                            {'role': 'system', 'content': 'You are a helpful assistant.'},
                            {'role': 'user', 'content': 'What is four plus five?'},
                        ],
                        'model': 'gpt-4',
                        'stream': True,
                    },
                    'async': False,
                    'logfire.msg_template': 'streaming response from {request_data[model]!r} took {duration:.2f}s',
                    'code.filepath': 'test_openai.py',
                    'code.function': '<genexpr>',
                    'code.lineno': 123,
                    'logfire.msg': "streaming response from 'gpt-4' took 1.00s",
                    'gen_ai.request.model': 'gpt-4',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'logfire.span_type': 'log',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.input.messages': [
                        {'role': 'system', 'parts': [{'type': 'text', 'content': 'You are a helpful assistant.'}]},
                        {'role': 'user', 'parts': [{'type': 'text', 'content': 'What is four plus five?'}]},
                    ],
                    'logfire.tags': ('LLM',),
                    'duration': 1.0,
                    'gen_ai.output.messages': [
                        {'role': 'assistant', 'parts': [{'type': 'text', 'content': 'The answer is secret'}]}
                    ],
                    'gen_ai.response.id': '1',
                    'response_data': {
                        'message': {
                            'content': 'The answer is secret',
                            'refusal': None,
                            'role': 'assistant',
                            'annotations': None,
                            'audio': None,
                            'function_call': None,
                            'tool_calls': None,
                            'parsed': None,
                        },
                        'usage': None,
                    },
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.request.model': {},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                            'async': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'duration': {},
                            'response_data': {
                                'type': 'object',
                                'properties': {
                                    'message': {
                                        'type': 'object',
                                        'title': 'ParsedChatCompletionMessage[object]',
                                        'x-python-datatype': 'PydanticModel',
                                    }
                                },
                            },
                            'gen_ai.output.messages': {'type': 'array'},
                            'gen_ai.response.id': {},
                            'gen_ai.response.model': {},
                        },
                    },
                    'gen_ai.response.model': 'gpt-4',
                },
            },
        ]
    )


async def test_async_chat_completions_stream(
    instrumented_async_client: openai.AsyncClient, exporter: TestExporter
) -> None:
    response = await instrumented_async_client.chat.completions.create(
        model='gpt-4',
        messages=[
            {'role': 'system', 'content': 'You are a helpful assistant.'},
            {'role': 'user', 'content': 'What is four plus five?'},
        ],
        stream=True,
    )
    chunk_content = [chunk.choices[0].delta.content async for chunk in response if chunk.choices[0].delta.content]
    combined = ''.join(chunk_content)
    assert combined == 'The answer is secret'
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Chat Completion with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_async_chat_completions_stream',
                    'code.lineno': 123,
                    'request_data': {
                        'messages': [
                            {'role': 'system', 'content': 'You are a helpful assistant.'},
                            {'role': 'user', 'content': 'What is four plus five?'},
                        ],
                        'model': 'gpt-4',
                        'stream': True,
                    },
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.request.model': 'gpt-4',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.input.messages': [
                        {'role': 'system', 'parts': [{'type': 'text', 'content': 'You are a helpful assistant.'}]},
                        {'role': 'user', 'parts': [{'type': 'text', 'content': 'What is four plus five?'}]},
                    ],
                    'async': True,
                    'logfire.msg_template': 'Chat Completion with {request_data[model]!r}',
                    'logfire.msg': "Chat Completion with 'gpt-4'",
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                            'gen_ai.request.model': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'async': {},
                        },
                    },
                    'logfire.span_type': 'span',
                    'logfire.tags': ('LLM',),
                    'gen_ai.response.model': 'gpt-4',
                },
            },
            {
                'name': 'streaming response from {request_data[model]!r} took {duration:.2f}s',
                'context': {'trace_id': 2, 'span_id': 3, 'is_remote': False},
                'parent': None,
                'start_time': 5000000000,
                'end_time': 5000000000,
                'attributes': {
                    'logfire.level_num': 9,
                    'request_data': {
                        'messages': [
                            {'role': 'system', 'content': 'You are a helpful assistant.'},
                            {'role': 'user', 'content': 'What is four plus five?'},
                        ],
                        'model': 'gpt-4',
                        'stream': True,
                    },
                    'async': True,
                    'logfire.msg_template': 'streaming response from {request_data[model]!r} took {duration:.2f}s',
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_async_chat_completions_stream',
                    'code.lineno': 123,
                    'logfire.msg': "streaming response from 'gpt-4' took 1.00s",
                    'gen_ai.request.model': 'gpt-4',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'logfire.span_type': 'log',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.input.messages': [
                        {'role': 'system', 'parts': [{'type': 'text', 'content': 'You are a helpful assistant.'}]},
                        {'role': 'user', 'parts': [{'type': 'text', 'content': 'What is four plus five?'}]},
                    ],
                    'logfire.tags': ('LLM',),
                    'duration': 1.0,
                    'gen_ai.output.messages': [
                        {'role': 'assistant', 'parts': [{'type': 'text', 'content': 'The answer is secret'}]}
                    ],
                    'gen_ai.response.id': '1',
                    'response_data': {
                        'message': {
                            'content': 'The answer is secret',
                            'refusal': None,
                            'role': 'assistant',
                            'annotations': None,
                            'audio': None,
                            'function_call': None,
                            'tool_calls': None,
                            'parsed': None,
                        },
                        'usage': None,
                    },
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.request.model': {},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                            'async': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'duration': {},
                            'response_data': {
                                'type': 'object',
                                'properties': {
                                    'message': {
                                        'type': 'object',
                                        'title': 'ParsedChatCompletionMessage[object]',
                                        'x-python-datatype': 'PydanticModel',
                                    }
                                },
                            },
                            'gen_ai.output.messages': {'type': 'array'},
                            'gen_ai.response.id': {},
                            'gen_ai.response.model': {},
                        },
                    },
                    'gen_ai.response.model': 'gpt-4',
                },
            },
        ]
    )


def test_completions(instrumented_client: openai.Client, exporter: TestExporter) -> None:
    response = instrumented_client.completions.create(
        model='gpt-3.5-turbo-instruct',
        prompt='What is four plus five?',
    )
    assert response.choices[0].text == 'Nine'
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Completion with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_completions',
                    'code.lineno': 123,
                    'request_data': {'model': 'gpt-3.5-turbo-instruct', 'prompt': 'What is four plus five?'},
                    'gen_ai.provider.name': 'openai',
                    'async': False,
                    'gen_ai.operation.name': 'text_completion',
                    'logfire.msg_template': 'Completion with {request_data[model]!r}',
                    'gen_ai.input.messages': [
                        {'role': 'user', 'parts': [{'type': 'text', 'content': 'What is four plus five?'}]}
                    ],
                    'logfire.msg': "Completion with 'gpt-3.5-turbo-instruct'",
                    'logfire.span_type': 'span',
                    'logfire.tags': ('LLM',),
                    'gen_ai.system': 'openai',
                    'gen_ai.request.model': 'gpt-3.5-turbo-instruct',
                    'gen_ai.response.model': 'gpt-3.5-turbo-instruct',
                    'gen_ai.usage.input_tokens': 2,
                    'gen_ai.response.id': 'test_id',
                    'gen_ai.usage.output_tokens': 1,
                    'operation.cost': 5e-06,
                    'gen_ai.usage.raw': {'completion_tokens': 1, 'prompt_tokens': 2, 'total_tokens': 3},
                    'response_data': {
                        'finish_reason': 'stop',
                        'text': 'Nine',
                        'usage': {
                            'completion_tokens': 1,
                            'prompt_tokens': 2,
                            'total_tokens': 3,
                            'completion_tokens_details': None,
                            'prompt_tokens_details': None,
                        },
                    },
                    'gen_ai.output.messages': [
                        {'role': 'assistant', 'parts': [{'type': 'text', 'content': 'Nine'}], 'finish_reason': 'stop'}
                    ],
                    'gen_ai.response.finish_reasons': ['stop'],
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.provider.name': {},
                            'async': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.system': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'gen_ai.request.model': {},
                            'gen_ai.response.model': {},
                            'gen_ai.usage.input_tokens': {},
                            'gen_ai.response.id': {},
                            'gen_ai.usage.output_tokens': {},
                            'operation.cost': {},
                            'gen_ai.usage.raw': {'type': 'object'},
                            'response_data': {
                                'type': 'object',
                                'properties': {
                                    'usage': {
                                        'type': 'object',
                                        'title': 'CompletionUsage',
                                        'x-python-datatype': 'PydanticModel',
                                    }
                                },
                            },
                            'gen_ai.output.messages': {'type': 'array'},
                            'gen_ai.response.finish_reasons': {'type': 'array'},
                        },
                    },
                },
            }
        ]
    )


@pytest.mark.vcr()
def test_sync_chat_completions_version_latest(exporter: TestExporter) -> None:
    """Test that version='latest' uses semconv attributes with minimal request_data and no response_data."""
    client = openai.Client(api_key='foobar')
    logfire.instrument_openai(client, version='latest')
    response = client.chat.completions.create(
        model='gpt-4.1',
        messages=[
            {'role': 'system', 'content': 'You are a helpful assistant.'},
            {'role': 'user', 'content': 'What is four plus five?'},
        ],
    )
    assert response.choices[0].message.content == 'Four plus five is nine.'
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Chat Completion with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_sync_chat_completions_version_latest',
                    'code.lineno': 123,
                    'request_data': {'model': 'gpt-4.1'},
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.request.model': 'gpt-4.1',
                    'gen_ai.input.messages': [
                        {'role': 'system', 'parts': [{'type': 'text', 'content': 'You are a helpful assistant.'}]},
                        {'role': 'user', 'parts': [{'type': 'text', 'content': 'What is four plus five?'}]},
                    ],
                    'async': False,
                    'logfire.msg_template': 'Chat Completion with {request_data[model]!r}',
                    'logfire.msg': "Chat Completion with 'gpt-4.1'",
                    'logfire.tags': ('LLM',),
                    'logfire.span_type': 'span',
                    'gen_ai.system': 'openai',
                    'gen_ai.response.model': IsStr(),
                    'operation.cost': IsNumeric(),
                    'gen_ai.response.id': IsStr(),
                    'gen_ai.usage.input_tokens': IsInt(),
                    'gen_ai.usage.output_tokens': IsInt(),
                    'gen_ai.usage.raw': {
                        'completion_tokens': 6,
                        'prompt_tokens': 23,
                        'total_tokens': 29,
                        'completion_tokens_details': {
                            'accepted_prediction_tokens': 0,
                            'audio_tokens': 0,
                            'reasoning_tokens': 0,
                            'rejected_prediction_tokens': 0,
                        },
                        'prompt_tokens_details': {'audio_tokens': 0, 'cached_tokens': 0},
                    },
                    'gen_ai.output.messages': [
                        {
                            'role': 'assistant',
                            'parts': [{'type': 'text', 'content': 'Four plus five is nine.'}],
                            'finish_reason': 'stop',
                        }
                    ],
                    'gen_ai.response.finish_reasons': ['stop'],
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.provider.name': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.request.model': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'async': {},
                            'gen_ai.system': {},
                            'gen_ai.response.model': {},
                            'operation.cost': {},
                            'gen_ai.response.id': {},
                            'gen_ai.usage.input_tokens': {},
                            'gen_ai.usage.output_tokens': {},
                            'gen_ai.usage.raw': {'type': 'object'},
                            'gen_ai.output.messages': {'type': 'array'},
                            'gen_ai.response.finish_reasons': {'type': 'array'},
                        },
                    },
                },
            }
        ]
    )


@pytest.mark.vcr()
def test_sync_chat_completions_version_v1_only(exporter: TestExporter) -> None:
    """Test that version=1 does not emit gen_ai.input.messages or gen_ai.output.messages."""
    client = openai.Client(api_key='foobar')
    logfire.instrument_openai(client, version=1)
    response = client.chat.completions.create(
        model='gpt-4.1',
        messages=[
            {'role': 'system', 'content': 'You are a helpful assistant.'},
            {'role': 'user', 'content': 'What is four plus five?'},
        ],
    )
    assert response.choices[0].message.content == 'Four plus five is nine.'
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Chat Completion with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_sync_chat_completions_version_v1_only',
                    'code.lineno': 123,
                    'request_data': {
                        'messages': [
                            {'role': 'system', 'content': 'You are a helpful assistant.'},
                            {'role': 'user', 'content': 'What is four plus five?'},
                        ],
                        'model': 'gpt-4.1',
                    },
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.request.model': 'gpt-4.1',
                    'async': False,
                    'logfire.msg_template': 'Chat Completion with {request_data[model]!r}',
                    'logfire.msg': "Chat Completion with 'gpt-4.1'",
                    'logfire.tags': ('LLM',),
                    'logfire.span_type': 'span',
                    'gen_ai.system': 'openai',
                    'gen_ai.response.model': IsStr(),
                    'operation.cost': IsNumeric(),
                    'gen_ai.response.id': IsStr(),
                    'gen_ai.usage.input_tokens': IsInt(),
                    'gen_ai.usage.output_tokens': IsInt(),
                    'gen_ai.usage.raw': {
                        'completion_tokens': 6,
                        'prompt_tokens': 23,
                        'total_tokens': 29,
                        'completion_tokens_details': {
                            'accepted_prediction_tokens': 0,
                            'audio_tokens': 0,
                            'reasoning_tokens': 0,
                            'rejected_prediction_tokens': 0,
                        },
                        'prompt_tokens_details': {'audio_tokens': 0, 'cached_tokens': 0},
                    },
                    'response_data': {
                        'message': {
                            'content': 'Four plus five is nine.',
                            'refusal': None,
                            'role': 'assistant',
                            'annotations': [],
                            'audio': None,
                            'function_call': None,
                            'tool_calls': None,
                        },
                        'usage': {
                            'completion_tokens': IsInt(),
                            'prompt_tokens': IsInt(),
                            'total_tokens': IsInt(),
                            'completion_tokens_details': {
                                'accepted_prediction_tokens': 0,
                                'audio_tokens': 0,
                                'reasoning_tokens': 0,
                                'rejected_prediction_tokens': 0,
                                'text_tokens': None,
                            },
                            'prompt_tokens_details': {
                                'audio_tokens': 0,
                                'cache_write_tokens': None,
                                'cached_tokens': 0,
                                'image_tokens': None,
                                'text_tokens': None,
                            },
                        },
                    },
                    'gen_ai.response.finish_reasons': ['stop'],
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.provider.name': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.request.model': {},
                            'async': {},
                            'gen_ai.system': {},
                            'gen_ai.response.model': {},
                            'operation.cost': {},
                            'gen_ai.response.id': {},
                            'gen_ai.usage.input_tokens': {},
                            'gen_ai.usage.output_tokens': {},
                            'gen_ai.usage.raw': {'type': 'object'},
                            'response_data': {
                                'type': 'object',
                                'properties': {
                                    'message': {
                                        'type': 'object',
                                        'title': 'ChatCompletionMessage',
                                        'x-python-datatype': 'PydanticModel',
                                    },
                                    'usage': {
                                        'type': 'object',
                                        'title': 'CompletionUsage',
                                        'x-python-datatype': 'PydanticModel',
                                        'properties': {
                                            'completion_tokens_details': {
                                                'type': 'object',
                                                'title': 'CompletionTokensDetails',
                                                'x-python-datatype': 'PydanticModel',
                                            },
                                            'prompt_tokens_details': {
                                                'type': 'object',
                                                'title': 'PromptTokensDetails',
                                                'x-python-datatype': 'PydanticModel',
                                            },
                                        },
                                    },
                                },
                            },
                            'gen_ai.response.finish_reasons': {'type': 'array'},
                        },
                    },
                },
            }
        ]
    )


@pytest.mark.vcr()
def test_sync_chat_completions_stream_version_latest(exporter: TestExporter) -> None:
    """Test that streaming with version='latest' emits semconv attributes without response_data."""
    client = openai.Client(api_key='foobar')
    logfire.instrument_openai(client, version='latest')
    response = client.chat.completions.create(
        model='gpt-4.1',
        messages=[
            {'role': 'system', 'content': 'You are a helpful assistant.'},
            {'role': 'user', 'content': 'What is four plus five?'},
        ],
        stream=True,
    )
    combined = ''.join(chunk.choices[0].delta.content for chunk in response if chunk.choices[0].delta.content)
    assert combined == 'Four plus five is nine.'
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Chat Completion with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_sync_chat_completions_stream_version_latest',
                    'code.lineno': 123,
                    'request_data': {'model': 'gpt-4.1'},
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.request.model': 'gpt-4.1',
                    'gen_ai.input.messages': [
                        {'role': 'system', 'parts': [{'type': 'text', 'content': 'You are a helpful assistant.'}]},
                        {'role': 'user', 'parts': [{'type': 'text', 'content': 'What is four plus five?'}]},
                    ],
                    'async': False,
                    'logfire.msg_template': 'Chat Completion with {request_data[model]!r}',
                    'logfire.msg': "Chat Completion with 'gpt-4.1'",
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.request.model': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'async': {},
                        },
                    },
                    'logfire.tags': ('LLM',),
                    'logfire.span_type': 'span',
                    'gen_ai.response.model': IsStr(),
                },
            },
            {
                'name': 'streaming response from {request_data[model]!r} took {duration:.2f}s',
                'context': {'trace_id': 2, 'span_id': 3, 'is_remote': False},
                'parent': None,
                'start_time': 5000000000,
                'end_time': 5000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'streaming response from {request_data[model]!r} took {duration:.2f}s',
                    'logfire.msg': "streaming response from 'gpt-4.1' took 1.00s",
                    'code.filepath': 'test_openai.py',
                    'code.function': '<genexpr>',
                    'code.lineno': 123,
                    'duration': 1.0,
                    'request_data': {'model': 'gpt-4.1'},
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.request.model': 'gpt-4.1',
                    'gen_ai.input.messages': [
                        {'role': 'system', 'parts': [{'type': 'text', 'content': 'You are a helpful assistant.'}]},
                        {'role': 'user', 'parts': [{'type': 'text', 'content': 'What is four plus five?'}]},
                    ],
                    'async': False,
                    'gen_ai.output.messages': [
                        {
                            'role': 'assistant',
                            'parts': [{'type': 'text', 'content': 'Four plus five is nine.'}],
                            'finish_reason': 'stop',
                        }
                    ],
                    'gen_ai.response.id': 'chatcmpl-D8EA5nZ0hOZP7LH1T8J9NNIiYa8n1',
                    'gen_ai.response.finish_reasons': ['stop'],
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'duration': {},
                            'request_data': {'type': 'object'},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.request.model': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'async': {},
                            'gen_ai.output.messages': {'type': 'array'},
                            'gen_ai.response.id': {},
                            'gen_ai.response.model': {},
                            'gen_ai.response.finish_reasons': {'type': 'array'},
                        },
                    },
                    'logfire.tags': ('LLM',),
                    'gen_ai.response.model': IsStr(),
                },
            },
        ]
    )


@pytest.mark.vcr()
def test_sync_chat_completions_stream_version_v1_only(exporter: TestExporter) -> None:
    """Test that streaming with version=1 emits response_data without semconv message attributes."""
    client = openai.Client(api_key='foobar')
    logfire.instrument_openai(client, version=1)
    response = client.chat.completions.create(
        model='gpt-4.1',
        messages=[
            {'role': 'system', 'content': 'You are a helpful assistant.'},
            {'role': 'user', 'content': 'What is four plus five?'},
        ],
        stream=True,
    )
    combined = ''.join(chunk.choices[0].delta.content for chunk in response if chunk.choices[0].delta.content)
    assert combined == 'Four plus five is nine.'
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Chat Completion with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_sync_chat_completions_stream_version_v1_only',
                    'code.lineno': 123,
                    'request_data': {
                        'messages': [
                            {'role': 'system', 'content': 'You are a helpful assistant.'},
                            {'role': 'user', 'content': 'What is four plus five?'},
                        ],
                        'model': 'gpt-4.1',
                        'stream': True,
                    },
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.request.model': 'gpt-4.1',
                    'async': False,
                    'logfire.msg_template': 'Chat Completion with {request_data[model]!r}',
                    'logfire.msg': "Chat Completion with 'gpt-4.1'",
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.request.model': {},
                            'async': {},
                        },
                    },
                    'logfire.tags': ('LLM',),
                    'logfire.span_type': 'span',
                    'gen_ai.response.model': IsStr(),
                },
            },
            {
                'name': 'streaming response from {request_data[model]!r} took {duration:.2f}s',
                'context': {'trace_id': 2, 'span_id': 3, 'is_remote': False},
                'parent': None,
                'start_time': 5000000000,
                'end_time': 5000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'streaming response from {request_data[model]!r} took {duration:.2f}s',
                    'logfire.msg': "streaming response from 'gpt-4.1' took 1.00s",
                    'code.filepath': 'test_openai.py',
                    'code.function': '<genexpr>',
                    'code.lineno': 123,
                    'duration': 1.0,
                    'request_data': {
                        'messages': [
                            {'role': 'system', 'content': 'You are a helpful assistant.'},
                            {'role': 'user', 'content': 'What is four plus five?'},
                        ],
                        'model': 'gpt-4.1',
                        'stream': True,
                    },
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.request.model': 'gpt-4.1',
                    'async': False,
                    'response_data': {
                        'message': {
                            'content': 'Four plus five is nine.',
                            'refusal': None,
                            'role': 'assistant',
                            'annotations': None,
                            'audio': None,
                            'function_call': None,
                            'tool_calls': None,
                            'parsed': None,
                        },
                        'usage': None,
                    },
                    'gen_ai.response.id': 'chatcmpl-D8EA5fF3qB9JXQ0fMSoKp3Li7ab0g',
                    'gen_ai.response.finish_reasons': ['stop'],
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'duration': {},
                            'request_data': {'type': 'object'},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.request.model': {},
                            'async': {},
                            'response_data': {
                                'type': 'object',
                                'properties': {
                                    'message': {
                                        'type': 'object',
                                        'title': 'ParsedChatCompletionMessage[object]',
                                        'x-python-datatype': 'PydanticModel',
                                    }
                                },
                            },
                            'gen_ai.response.id': {},
                            'gen_ai.response.model': {},
                            'gen_ai.response.finish_reasons': {'type': 'array'},
                        },
                    },
                    'logfire.tags': ('LLM',),
                    'gen_ai.response.model': IsStr(),
                },
            },
        ]
    )


@pytest.mark.vcr()
def test_embeddings_version_latest(exporter: TestExporter) -> None:
    """Test that embeddings API with version='latest' does not emit response_data."""
    client = openai.Client(api_key='foobar')
    logfire.instrument_openai(client, version='latest')
    client.embeddings.create(
        input='hello',
        model='text-embedding-3-small',
    )
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Embedding Creation with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_embeddings_version_latest',
                    'code.lineno': 123,
                    'request_data': {'model': 'text-embedding-3-small'},
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.operation.name': 'embeddings',
                    'gen_ai.request.model': 'text-embedding-3-small',
                    'async': False,
                    'logfire.msg_template': 'Embedding Creation with {request_data[model]!r}',
                    'logfire.msg': "Embedding Creation with 'text-embedding-3-small'",
                    'logfire.tags': ('LLM',),
                    'logfire.span_type': 'span',
                    'gen_ai.system': 'openai',
                    'gen_ai.response.model': 'text-embedding-3-small',
                    'gen_ai.usage.input_tokens': IsInt(),
                    'gen_ai.usage.raw': {'prompt_tokens': 1, 'total_tokens': 1},
                    'operation.cost': 2e-08,
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.provider.name': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.request.model': {},
                            'async': {},
                            'gen_ai.system': {},
                            'gen_ai.response.model': {},
                            'gen_ai.usage.input_tokens': {},
                            'gen_ai.usage.raw': {'type': 'object'},
                            'operation.cost': {},
                        },
                    },
                },
            }
        ]
    )


@pytest.mark.vcr()
def test_embeddings_version_v1_only(exporter: TestExporter) -> None:
    """Test that embeddings API with version=1 emits response_data."""
    client = openai.Client(api_key='foobar')
    logfire.instrument_openai(client, version=1)
    client.embeddings.create(
        input='hello',
        model='text-embedding-3-small',
    )
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Embedding Creation with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_embeddings_version_v1_only',
                    'code.lineno': 123,
                    'request_data': {'input': 'hello', 'model': 'text-embedding-3-small', 'encoding_format': 'base64'},
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.operation.name': 'embeddings',
                    'gen_ai.request.model': 'text-embedding-3-small',
                    'async': False,
                    'logfire.msg_template': 'Embedding Creation with {request_data[model]!r}',
                    'logfire.msg': "Embedding Creation with 'text-embedding-3-small'",
                    'logfire.tags': ('LLM',),
                    'logfire.span_type': 'span',
                    'gen_ai.system': 'openai',
                    'gen_ai.response.model': 'text-embedding-3-small',
                    'gen_ai.usage.input_tokens': IsInt(),
                    'gen_ai.usage.raw': {'prompt_tokens': 1, 'total_tokens': 1},
                    'operation.cost': 2e-08,
                    'response_data': {'usage': {'prompt_tokens': IsInt(), 'total_tokens': IsInt()}},
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.provider.name': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.request.model': {},
                            'async': {},
                            'gen_ai.system': {},
                            'gen_ai.response.model': {},
                            'gen_ai.usage.input_tokens': {},
                            'gen_ai.usage.raw': {'type': 'object'},
                            'operation.cost': {},
                            'response_data': {
                                'type': 'object',
                                'additionalProperties': {
                                    'type': 'object',
                                    'title': 'Usage',
                                    'x-python-datatype': 'PydanticModel',
                                },
                            },
                        },
                    },
                },
            }
        ]
    )


@pytest.mark.vcr()
def test_responses_stream(exporter: TestExporter) -> None:
    client = openai.Client(api_key='foobar')
    logfire.instrument_openai(client, version=[1, 'latest'])
    with client.responses.stream(
        model='gpt-4.1',
        input='What is four plus five?',
    ) as stream:
        for _ in stream:
            pass

        final_response = stream.get_final_response()

    assert final_response.output_text == snapshot('Four plus five equals **nine**.')
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Responses API with {gen_ai.request.model!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_responses_stream',
                    'code.lineno': 123,
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.system': 'openai',
                    'events': [
                        {'event.name': 'gen_ai.user.message', 'content': 'What is four plus five?', 'role': 'user'}
                    ],
                    'request_data': {'model': 'gpt-4.1', 'stream': True},
                    'gen_ai.request.model': 'gpt-4.1',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.input.messages': [
                        {'role': 'user', 'parts': [{'type': 'text', 'content': 'What is four plus five?'}]}
                    ],
                    'async': False,
                    'logfire.msg_template': 'Responses API with {gen_ai.request.model!r}',
                    'logfire.msg': "Responses API with 'gpt-4.1'",
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'gen_ai.provider.name': {},
                            'gen_ai.system': {},
                            'events': {'type': 'array'},
                            'request_data': {'type': 'object'},
                            'gen_ai.request.model': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'async': {},
                        },
                    },
                    'logfire.tags': ('LLM',),
                    'logfire.span_type': 'span',
                    'gen_ai.response.model': 'gpt-4.1',
                },
            },
            {
                'name': 'streaming response from {request_data[model]!r} took {duration:.2f}s',
                'context': {'trace_id': 2, 'span_id': 3, 'is_remote': False},
                'parent': None,
                'start_time': 5000000000,
                'end_time': 5000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'streaming response from {request_data[model]!r} took {duration:.2f}s',
                    'logfire.msg': "streaming response from 'gpt-4.1' took 1.00s",
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_responses_stream',
                    'code.lineno': 123,
                    'request_data': {'model': 'gpt-4.1', 'stream': True},
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.system': 'openai',
                    'events': [
                        {'event.name': 'gen_ai.user.message', 'content': 'What is four plus five?', 'role': 'user'},
                        {
                            'event.name': 'gen_ai.assistant.message',
                            'content': 'Four plus five equals **nine**.',
                            'role': 'assistant',
                        },
                    ],
                    'gen_ai.request.model': 'gpt-4.1',
                    'async': False,
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.input.messages': [
                        {'role': 'user', 'parts': [{'type': 'text', 'content': 'What is four plus five?'}]}
                    ],
                    'duration': 1.0,
                    'gen_ai.output.messages': [
                        {
                            'role': 'assistant',
                            'parts': [{'type': 'text', 'content': 'Four plus five equals **nine**.'}],
                            'finish_reason': 'stop',
                        }
                    ],
                    'gen_ai.response.id': 'resp_079fceed100a827c0068e011e9cefc81969ea6a843546705e6',
                    'gen_ai.usage.input_tokens': 13,
                    'gen_ai.response.finish_reasons': ['stop'],
                    'gen_ai.usage.output_tokens': 9,
                    'gen_ai.usage.raw': {
                        'input_tokens': 13,
                        'input_tokens_details': {'cached_tokens': 0},
                        'output_tokens': 9,
                        'output_tokens_details': {'reasoning_tokens': 0},
                        'total_tokens': 22,
                    },
                    'operation.cost': 9.8e-05,
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.provider.name': {},
                            'gen_ai.system': {},
                            'events': {'type': 'array'},
                            'gen_ai.request.model': {},
                            'async': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'duration': {},
                            'gen_ai.output.messages': {'type': 'array'},
                            'gen_ai.response.id': {},
                            'gen_ai.response.model': {},
                            'gen_ai.response.finish_reasons': {'type': 'array'},
                            'gen_ai.usage.input_tokens': {},
                            'gen_ai.usage.output_tokens': {},
                            'gen_ai.usage.raw': {'type': 'object'},
                            'operation.cost': {},
                        },
                    },
                    'logfire.tags': ('LLM',),
                    'gen_ai.response.model': 'gpt-4.1-2025-04-14',
                },
            },
        ]
    )


def test_responses_stream_error_propagates() -> None:
    """Test that streaming errors propagate and aren't masked by a secondary error.

    When streaming fails (e.g., API error), the original error should propagate.
    Previously, get_response_data() would raise a RuntimeError when no response.completed
    event was received, which would mask the original error. Now the original error propagates.
    """
    from opentelemetry.context import get_current

    from logfire._internal.integrations.llm_providers.llm_provider import record_streaming
    from logfire._internal.integrations.llm_providers.openai import OpenaiResponsesStreamState

    class StreamingError(Exception):
        pass

    span_data = {
        'events': [{'event.name': 'gen_ai.user.message', 'content': 'Hello', 'role': 'user'}],
        'request_data': {'model': 'gpt-4.1'},
    }

    with pytest.raises(StreamingError):
        with record_streaming(
            logfire.DEFAULT_LOGFIRE_INSTANCE,
            span_data,
            OpenaiResponsesStreamState,
            get_current(),
        ):
            raise StreamingError('API connection lost')


@pytest.mark.parametrize(
    'final_fields',
    [
        {'status': 'incomplete', 'incomplete_details': {'reason': 'max_output_tokens'}},
        {'status': 'failed', 'error': {'code': 'server_error', 'message': 'The model failed to generate a response.'}},
    ],
)
def test_responses_stream_incomplete_or_failed(final_fields: dict[str, Any], exporter: TestExporter) -> None:
    """A stream can end with `response.incomplete` or `response.failed` instead of `response.completed`."""
    response: dict[str, Any] = {
        'id': 'resp_1',
        'object': 'response',
        'created_at': 1,
        'model': 'gpt-4.1',
        'output': [],
        'parallel_tool_calls': True,
        'tool_choice': 'auto',
        'tools': [],
    }
    final_response: dict[str, Any] = {
        **response,
        **final_fields,
        'output': [
            {
                'id': 'msg_1',
                'type': 'message',
                'status': 'incomplete',
                'role': 'assistant',
                'content': [{'type': 'output_text', 'text': 'Four plus', 'annotations': []}],
            }
        ],
        'usage': {
            'input_tokens': 13,
            'input_tokens_details': {'cached_tokens': 0},
            'output_tokens': 16,
            'output_tokens_details': {'reasoning_tokens': 0},
            'total_tokens': 29,
        },
    }
    events: list[dict[str, Any]] = [
        {'type': 'response.created', 'sequence_number': 0, 'response': {**response, 'status': 'in_progress'}},
        {'type': f'response.{final_fields["status"]}', 'sequence_number': 1, 'response': final_response},
    ]

    def handler(request: httpx2.Request) -> httpx2.Response:
        body = ''.join(f'event: {event["type"]}\ndata: {json.dumps(event)}\n\n' for event in events)
        return httpx2.Response(200, text=body, headers={'content-type': 'text/event-stream'})

    client = openai.Client(api_key='fake_api_key', http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))
    with logfire.instrument_openai(client):
        list(
            client.responses.create(model='gpt-4.1', input='What is four plus five?', max_output_tokens=16, stream=True)
        )
    attributes = exporter.exported_spans_as_dict(parse_json_attributes=True)[-1]['attributes']
    assert attributes['gen_ai.response.id'] == 'resp_1'
    assert attributes['gen_ai.usage.input_tokens'] == 13
    assert attributes['gen_ai.usage.output_tokens'] == 16
    assert attributes['operation.cost'] == snapshot(0.000154)
    output_message: dict[str, Any] = {'role': 'assistant', 'parts': [{'type': 'text', 'content': 'Four plus'}]}
    if final_fields['status'] == 'incomplete':
        output_message['finish_reason'] = 'length'
    assert attributes['gen_ai.output.messages'] == [output_message]
    client.close()


def test_completions_stream(instrumented_client: openai.Client, exporter: TestExporter) -> None:
    response = instrumented_client.completions.create(
        model='gpt-3.5-turbo-instruct',
        prompt='What is four plus five?',
        stream=True,
    )
    combined = ''.join(chunk.choices[0].text for chunk in response if chunk.choices[0].text)
    assert combined == 'The answer is Nine'
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Completion with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_completions_stream',
                    'code.lineno': 123,
                    'request_data': {
                        'model': 'gpt-3.5-turbo-instruct',
                        'prompt': 'What is four plus five?',
                        'stream': True,
                    },
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.request.model': 'gpt-3.5-turbo-instruct',
                    'gen_ai.operation.name': 'text_completion',
                    'gen_ai.input.messages': [
                        {'role': 'user', 'parts': [{'type': 'text', 'content': 'What is four plus five?'}]}
                    ],
                    'async': False,
                    'logfire.msg_template': 'Completion with {request_data[model]!r}',
                    'logfire.msg': "Completion with 'gpt-3.5-turbo-instruct'",
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                            'gen_ai.request.model': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'async': {},
                        },
                    },
                    'logfire.span_type': 'span',
                    'logfire.tags': ('LLM',),
                    'gen_ai.response.model': 'gpt-3.5-turbo-instruct',
                },
            },
            {
                'name': 'streaming response from {request_data[model]!r} took {duration:.2f}s',
                'context': {'trace_id': 2, 'span_id': 3, 'is_remote': False},
                'parent': None,
                'start_time': 5000000000,
                'end_time': 5000000000,
                'attributes': {
                    'logfire.level_num': 9,
                    'request_data': {
                        'model': 'gpt-3.5-turbo-instruct',
                        'prompt': 'What is four plus five?',
                        'stream': True,
                    },
                    'async': False,
                    'logfire.msg_template': 'streaming response from {request_data[model]!r} took {duration:.2f}s',
                    'code.filepath': 'test_openai.py',
                    'code.function': '<genexpr>',
                    'code.lineno': 123,
                    'logfire.msg': "streaming response from 'gpt-3.5-turbo-instruct' took 1.00s",
                    'gen_ai.request.model': 'gpt-3.5-turbo-instruct',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'logfire.span_type': 'log',
                    'gen_ai.operation.name': 'text_completion',
                    'gen_ai.input.messages': [
                        {'role': 'user', 'parts': [{'type': 'text', 'content': 'What is four plus five?'}]}
                    ],
                    'logfire.tags': ('LLM',),
                    'duration': 1.0,
                    'gen_ai.output.messages': [
                        {'role': 'assistant', 'parts': [{'type': 'text', 'content': 'The answer is Nine'}]}
                    ],
                    'response_data': {'combined_chunk_content': 'The answer is Nine', 'chunk_count': 2},
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.request.model': {},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                            'async': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'duration': {},
                            'response_data': {'type': 'object'},
                            'gen_ai.output.messages': {'type': 'array'},
                        },
                    },
                    'gen_ai.response.model': 'gpt-3.5-turbo-instruct',
                },
            },
        ]
    )


def test_embeddings(instrumented_client: openai.Client, exporter: TestExporter) -> None:
    response = instrumented_client.embeddings.create(
        input='This is a sentence to embed.',
        model='text-embedding-3-small',
    )
    assert response.data[0].embedding == [1.0, 2.0, 3.0]
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Embedding Creation with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_embeddings',
                    'code.lineno': 123,
                    'request_data': {
                        'input': 'This is a sentence to embed.',
                        'model': 'text-embedding-3-small',
                        'encoding_format': 'base64',
                    },
                    'gen_ai.provider.name': 'openai',
                    'async': False,
                    'gen_ai.operation.name': 'embeddings',
                    'logfire.msg_template': 'Embedding Creation with {request_data[model]!r}',
                    'logfire.msg': "Embedding Creation with 'text-embedding-3-small'",
                    'logfire.span_type': 'span',
                    'logfire.tags': ('LLM',),
                    'gen_ai.system': 'openai',
                    'gen_ai.request.model': 'text-embedding-3-small',
                    'gen_ai.response.model': 'text-embedding-3-small',
                    'gen_ai.usage.input_tokens': 1,
                    'gen_ai.usage.raw': {'prompt_tokens': 1, 'total_tokens': 2},
                    'operation.cost': 2e-08,
                    'response_data': {'usage': {'prompt_tokens': 1, 'total_tokens': 2}},
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.provider.name': {},
                            'async': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.system': {},
                            'gen_ai.request.model': {},
                            'gen_ai.response.model': {},
                            'gen_ai.usage.input_tokens': {},
                            'gen_ai.usage.raw': {'type': 'object'},
                            'operation.cost': {},
                            'response_data': {
                                'type': 'object',
                                'additionalProperties': {
                                    'type': 'object',
                                    'title': 'Usage',
                                    'x-python-datatype': 'PydanticModel',
                                },
                            },
                        },
                    },
                },
            }
        ]
    )


def test_images(instrumented_client: openai.Client, exporter: TestExporter) -> None:
    response = instrumented_client.images.generate(
        model='dall-e-3',
        prompt='A picture of a cat.',
    )
    assert response.data
    assert response.data[0].revised_prompt == 'revised prompt'
    assert response.data[0].url == 'https://example.com/image.jpg'
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Image Generation with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_images',
                    'code.lineno': 123,
                    'request_data': {'prompt': 'A picture of a cat.', 'model': 'dall-e-3'},
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.request.model': 'dall-e-3',
                    'gen_ai.operation.name': 'image_generation',
                    'async': False,
                    'logfire.msg_template': 'Image Generation with {request_data[model]!r}',
                    'logfire.msg': "Image Generation with 'dall-e-3'",
                    'logfire.span_type': 'span',
                    'gen_ai.system': 'openai',
                    'logfire.tags': ('LLM',),
                    'response_data': {
                        'images': [
                            {
                                'b64_json': None,
                                'revised_prompt': 'revised prompt',
                                'url': 'https://example.com/image.jpg',
                            }
                        ]
                    },
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.provider.name': {},
                            'gen_ai.request.model': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.system': {},
                            'async': {},
                            'response_data': {
                                'type': 'object',
                                'additionalProperties': {
                                    'type': 'array',
                                    'items': {'type': 'object', 'title': 'Image', 'x-python-datatype': 'PydanticModel'},
                                },
                            },
                        },
                    },
                    'gen_ai.response.model': 'dall-e-3',
                },
            }
        ]
    )


def test_dont_suppress_httpx(exporter: TestExporter) -> None:
    with httpx2.Client(transport=httpx2.MockTransport(request_handler)) as httpx_client:
        logfire.instrument_httpx(httpx_client)
        # use a hardcoded API key to make sure one in the environment is never used
        openai_client = openai.Client(api_key='foobar', http_client=httpx_client)

        with logfire.instrument_openai(openai_client, version=[1, 'latest']):
            response = openai_client.completions.create(model='gpt-3.5-turbo-instruct', prompt='xxx')

    assert response.choices[0].text == 'Nine'
    assert exporter.exported_spans_as_dict(parse_json_attributes=True, include_instrumentation_scope=True) == snapshot(
        [
            {
                'name': 'POST',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 3000000000,
                'instrumentation_scope': 'opentelemetry.instrumentation.httpx',
                'attributes': {
                    'http.method': 'POST',
                    'http.request.method': 'POST',
                    'http.url': 'https://api.openai.com/v1/completions',
                    'url.full': 'https://api.openai.com/v1/completions',
                    'http.host': 'api.openai.com',
                    'server.address': 'api.openai.com',
                    'network.peer.address': 'api.openai.com',
                    'logfire.span_type': 'span',
                    'logfire.msg': 'POST api.openai.com/v1/completions',
                    'http.status_code': 200,
                    'http.response.status_code': 200,
                    'http.flavor': '1.1',
                    'network.protocol.version': '1.1',
                    'logfire.metrics': {
                        'http.client.duration': {
                            'details': [
                                {
                                    'attributes': {
                                        'http.flavor': '1.1',
                                        'http.host': 'api.openai.com',
                                        'http.method': 'POST',
                                        'http.scheme': 'https',
                                        'http.status_code': 200,
                                        'net.peer.name': 'api.openai.com',
                                    },
                                    'total': IsNumeric(),
                                }
                            ],
                            'total': IsNumeric(),
                        },
                        'http.client.request.duration': {
                            'details': [
                                {
                                    'attributes': {
                                        'http.request.method': 'POST',
                                        'http.response.status_code': 200,
                                        'network.protocol.version': '1.1',
                                        'server.address': 'api.openai.com',
                                    },
                                    'total': IsNumeric(),
                                }
                            ],
                            'total': IsNumeric(),
                        },
                    },
                    'http.target': '/v1/completions',
                },
            },
            {
                'name': 'Completion with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 4000000000,
                'instrumentation_scope': 'logfire.openai',
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_dont_suppress_httpx',
                    'code.lineno': 123,
                    'request_data': {'model': 'gpt-3.5-turbo-instruct', 'prompt': 'xxx'},
                    'gen_ai.provider.name': 'openai',
                    'async': False,
                    'gen_ai.operation.name': 'text_completion',
                    'logfire.msg_template': 'Completion with {request_data[model]!r}',
                    'gen_ai.input.messages': [{'role': 'user', 'parts': [{'type': 'text', 'content': 'xxx'}]}],
                    'logfire.msg': "Completion with 'gpt-3.5-turbo-instruct'",
                    'logfire.span_type': 'span',
                    'logfire.tags': ('LLM',),
                    'gen_ai.system': 'openai',
                    'gen_ai.request.model': 'gpt-3.5-turbo-instruct',
                    'gen_ai.response.model': 'gpt-3.5-turbo-instruct',
                    'gen_ai.usage.input_tokens': 2,
                    'gen_ai.response.id': 'test_id',
                    'gen_ai.usage.output_tokens': 1,
                    'operation.cost': 5e-06,
                    'gen_ai.usage.raw': {'completion_tokens': 1, 'prompt_tokens': 2, 'total_tokens': 3},
                    'response_data': {
                        'finish_reason': 'stop',
                        'text': 'Nine',
                        'usage': {
                            'completion_tokens': 1,
                            'prompt_tokens': 2,
                            'total_tokens': 3,
                            'completion_tokens_details': None,
                            'prompt_tokens_details': None,
                        },
                    },
                    'gen_ai.output.messages': [
                        {'role': 'assistant', 'parts': [{'type': 'text', 'content': 'Nine'}], 'finish_reason': 'stop'}
                    ],
                    'gen_ai.response.finish_reasons': ['stop'],
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.provider.name': {},
                            'async': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.system': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'gen_ai.request.model': {},
                            'gen_ai.response.model': {},
                            'gen_ai.usage.input_tokens': {},
                            'gen_ai.response.id': {},
                            'gen_ai.usage.output_tokens': {},
                            'operation.cost': {},
                            'gen_ai.usage.raw': {'type': 'object'},
                            'response_data': {
                                'type': 'object',
                                'properties': {
                                    'usage': {
                                        'type': 'object',
                                        'title': 'CompletionUsage',
                                        'x-python-datatype': 'PydanticModel',
                                    }
                                },
                            },
                            'gen_ai.output.messages': {'type': 'array'},
                            'gen_ai.response.finish_reasons': {'type': 'array'},
                        },
                    },
                    'logfire.metrics': {
                        'http.client.duration': {
                            'details': [
                                {
                                    'attributes': {
                                        'http.flavor': '1.1',
                                        'http.host': 'api.openai.com',
                                        'http.method': 'POST',
                                        'http.scheme': 'https',
                                        'http.status_code': 200,
                                        'net.peer.name': 'api.openai.com',
                                    },
                                    'total': IsNumeric(),
                                }
                            ],
                            'total': IsNumeric(),
                        },
                        'http.client.request.duration': {
                            'details': [
                                {
                                    'attributes': {
                                        'http.request.method': 'POST',
                                        'http.response.status_code': 200,
                                        'network.protocol.version': '1.1',
                                        'server.address': 'api.openai.com',
                                    },
                                    'total': IsNumeric(),
                                }
                            ],
                            'total': IsNumeric(),
                        },
                    },
                },
            },
        ]
    )


def test_suppress_httpx(exporter: TestExporter) -> None:
    with httpx2.Client(transport=httpx2.MockTransport(request_handler)) as httpx_client:
        logfire.instrument_httpx(httpx_client)
        # use a hardcoded API key to make sure one in the environment is never used
        openai_client = openai.Client(api_key='foobar', http_client=httpx_client)

        with logfire.instrument_openai(openai_client, suppress_other_instrumentation=True, version=[1, 'latest']):
            response = openai_client.completions.create(model='gpt-3.5-turbo-instruct', prompt='xxx')

    assert response.choices[0].text == 'Nine'
    assert exporter.exported_spans_as_dict(parse_json_attributes=True, include_instrumentation_scope=True) == snapshot(
        [
            {
                'name': 'Completion with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'instrumentation_scope': 'logfire.openai',
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_suppress_httpx',
                    'code.lineno': 123,
                    'request_data': {'model': 'gpt-3.5-turbo-instruct', 'prompt': 'xxx'},
                    'gen_ai.provider.name': 'openai',
                    'async': False,
                    'gen_ai.operation.name': 'text_completion',
                    'logfire.msg_template': 'Completion with {request_data[model]!r}',
                    'gen_ai.input.messages': [{'role': 'user', 'parts': [{'type': 'text', 'content': 'xxx'}]}],
                    'logfire.msg': "Completion with 'gpt-3.5-turbo-instruct'",
                    'logfire.span_type': 'span',
                    'logfire.tags': ('LLM',),
                    'gen_ai.system': 'openai',
                    'gen_ai.request.model': 'gpt-3.5-turbo-instruct',
                    'gen_ai.response.model': 'gpt-3.5-turbo-instruct',
                    'gen_ai.usage.input_tokens': 2,
                    'gen_ai.response.id': 'test_id',
                    'gen_ai.usage.output_tokens': 1,
                    'operation.cost': 5e-06,
                    'gen_ai.usage.raw': {'completion_tokens': 1, 'prompt_tokens': 2, 'total_tokens': 3},
                    'response_data': {
                        'finish_reason': 'stop',
                        'text': 'Nine',
                        'usage': {
                            'completion_tokens': 1,
                            'prompt_tokens': 2,
                            'total_tokens': 3,
                            'completion_tokens_details': None,
                            'prompt_tokens_details': None,
                        },
                    },
                    'gen_ai.output.messages': [
                        {'role': 'assistant', 'parts': [{'type': 'text', 'content': 'Nine'}], 'finish_reason': 'stop'}
                    ],
                    'gen_ai.response.finish_reasons': ['stop'],
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.provider.name': {},
                            'async': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.system': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'gen_ai.request.model': {},
                            'gen_ai.response.model': {},
                            'gen_ai.usage.input_tokens': {},
                            'gen_ai.response.id': {},
                            'gen_ai.usage.output_tokens': {},
                            'operation.cost': {},
                            'gen_ai.usage.raw': {'type': 'object'},
                            'response_data': {
                                'type': 'object',
                                'properties': {
                                    'usage': {
                                        'type': 'object',
                                        'title': 'CompletionUsage',
                                        'x-python-datatype': 'PydanticModel',
                                    }
                                },
                            },
                            'gen_ai.output.messages': {'type': 'array'},
                            'gen_ai.response.finish_reasons': {'type': 'array'},
                        },
                    },
                },
            },
        ]
    )


def test_openai_suppressed(instrumented_client: openai.Client, exporter: TestExporter) -> None:
    with suppress_instrumentation():
        response = instrumented_client.completions.create(model='gpt-3.5-turbo-instruct', prompt='xxx')
    assert response.choices[0].text == 'Nine'
    assert (
        exporter.exported_spans_as_dict(
            parse_json_attributes=True,
        )
        == []
    )


async def test_async_openai_suppressed(instrumented_async_client: openai.AsyncClient, exporter: TestExporter) -> None:
    with suppress_instrumentation():
        response = await instrumented_async_client.completions.create(model='gpt-3.5-turbo-instruct', prompt='xxx')
    assert response.choices[0].text == 'Nine'
    assert (
        exporter.exported_spans_as_dict(
            parse_json_attributes=True,
        )
        == []
    )


def test_create_files(instrumented_client: openai.Client, exporter: TestExporter) -> None:
    response = instrumented_client.files.create(file=BytesIO(b'file contents'), purpose='fine-tune')
    assert response.filename == 'test.txt'
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'OpenAI API call to {url!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.tags': ('LLM',),
                    'request_data': {'purpose': 'fine-tune'},
                    'url': '/files',
                    'async': False,
                    'gen_ai.provider.name': 'openai',
                    'logfire.msg_template': 'OpenAI API call to {url!r}',
                    'logfire.msg': "OpenAI API call to '/files'",
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_create_files',
                    'code.lineno': 123,
                    'gen_ai.system': 'openai',
                    'gen_ai.response.id': 'test_id',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'url': {},
                            'gen_ai.provider.name': {},
                            'async': {},
                            'gen_ai.system': {},
                            'gen_ai.response.id': {},
                        },
                    },
                },
            }
        ]
    )


async def test_create_files_async(instrumented_async_client: openai.AsyncClient, exporter: TestExporter) -> None:
    response = await instrumented_async_client.files.create(file=BytesIO(b'file contents'), purpose='fine-tune')
    assert response.filename == 'test.txt'
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'OpenAI API call to {url!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.tags': ('LLM',),
                    'request_data': {'purpose': 'fine-tune'},
                    'url': '/files',
                    'async': True,
                    'gen_ai.provider.name': 'openai',
                    'logfire.msg_template': 'OpenAI API call to {url!r}',
                    'logfire.msg': "OpenAI API call to '/files'",
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_create_files_async',
                    'code.lineno': 123,
                    'gen_ai.system': 'openai',
                    'gen_ai.response.id': 'test_id',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'url': {},
                            'gen_ai.provider.name': {},
                            'async': {},
                            'gen_ai.system': {},
                            'gen_ai.response.id': {},
                        },
                    },
                },
            }
        ]
    )


@pytest.mark.filterwarnings('ignore::DeprecationWarning')
def test_create_assistant(instrumented_client: openai.Client, exporter: TestExporter) -> None:
    assistant = instrumented_client.beta.assistants.create(  # pyright: ignore[reportDeprecated]
        name='Math Tutor',
        instructions='You are a personal math tutor. Write and run code to answer math questions.',
        tools=[{'type': 'code_interpreter'}],
        model='gpt-4o',
    )
    assert assistant.name == 'Math Tutor'
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'OpenAI API call to {url!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.tags': ('LLM',),
                    'request_data': (
                        {
                            'model': 'gpt-4o',
                            'instructions': 'You are a personal math tutor. Write and run code to answer math questions.',
                            'name': 'Math Tutor',
                            'tools': [{'type': 'code_interpreter'}],
                        }
                    ),
                    'url': '/assistants',
                    'async': False,
                    'gen_ai.provider.name': 'openai',
                    'logfire.msg_template': 'OpenAI API call to {url!r}',
                    'gen_ai.tool.definitions': [{'type': 'code_interpreter'}],
                    'logfire.msg': "OpenAI API call to '/assistants'",
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_create_assistant',
                    'code.lineno': 123,
                    'gen_ai.request.model': 'gpt-4o',
                    'gen_ai.system': 'openai',
                    'gen_ai.response.model': 'gpt-4-turbo',
                    'gen_ai.response.id': 'asst_abc123',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'url': {},
                            'gen_ai.provider.name': {},
                            'async': {},
                            'gen_ai.tool.definitions': {},
                            'gen_ai.request.model': {},
                            'gen_ai.system': {},
                            'gen_ai.response.model': {},
                            'gen_ai.response.id': {},
                        },
                    },
                },
            }
        ]
    )


def test_create_thread(instrumented_client: openai.Client, exporter: TestExporter) -> None:
    with pytest.warns(DeprecationWarning):
        thread = instrumented_client.beta.threads.create()  # type: ignore
    assert thread.id == 'thread_abc123'
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'OpenAI API call to {url!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.tags': ('LLM',),
                    'request_data': {},
                    'url': '/threads',
                    'async': False,
                    'gen_ai.provider.name': 'openai',
                    'logfire.msg_template': 'OpenAI API call to {url!r}',
                    'logfire.msg': "OpenAI API call to '/threads'",
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_create_thread',
                    'code.lineno': 123,
                    'gen_ai.system': 'openai',
                    'gen_ai.response.id': 'thread_abc123',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'url': {},
                            'gen_ai.provider.name': {},
                            'async': {},
                            'gen_ai.system': {},
                            'gen_ai.response.id': {},
                        },
                    },
                },
            }
        ]
    )


@pytest.mark.vcr()
def test_responses_api(exporter: TestExporter) -> None:
    client = openai.Client(api_key='foobar')
    logfire.instrument_openai(client, version=[1, 'latest'])
    tools: Any = [
        {
            'type': 'function',
            'name': 'get_weather',
            'description': 'Get current temperature for a given location.',
            'parameters': {
                'type': 'object',
                'properties': {'location': {'type': 'string', 'description': 'City and country e.g. Bogotá, Colombia'}},
                'required': ['location'],
                'additionalProperties': False,
            },
        }
    ]

    input_messages: Any = [{'role': 'user', 'content': 'What is the weather like in Paris today?'}]
    response = client.responses.create(
        model='gpt-4.1', input=input_messages[0]['content'], tools=tools, instructions='Be nice'
    )
    tool_call: Any = response.output[0]
    input_messages.append(tool_call)
    input_messages.append({'type': 'function_call_output', 'call_id': tool_call.call_id, 'output': 'Rainy'})
    response2: Any = client.responses.create(model='gpt-4.1', input=input_messages)
    assert response2.output[0].content[0].text == snapshot(
        "The weather in Paris today is rainy. If you're planning to go out, don't forget an umbrella!"
    )
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Responses API with {gen_ai.request.model!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_responses_api',
                    'code.lineno': 123,
                    'gen_ai.provider.name': 'openai',
                    'async': False,
                    'request_data': {'model': 'gpt-4.1', 'stream': False},
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.tool.definitions': [
                        {
                            'type': 'function',
                            'name': 'get_weather',
                            'description': 'Get current temperature for a given location.',
                            'parameters': {
                                'type': 'object',
                                'properties': {
                                    'location': {
                                        'type': 'string',
                                        'description': 'City and country e.g. Bogotá, Colombia',
                                    }
                                },
                                'required': ['location'],
                                'additionalProperties': False,
                            },
                        }
                    ],
                    'gen_ai.input.messages': [
                        {
                            'role': 'user',
                            'parts': [{'type': 'text', 'content': 'What is the weather like in Paris today?'}],
                        }
                    ],
                    'gen_ai.system_instructions': [{'type': 'text', 'content': 'Be nice'}],
                    'logfire.msg_template': 'Responses API with {gen_ai.request.model!r}',
                    'logfire.msg': "Responses API with 'gpt-4.1'",
                    'gen_ai.system': 'openai',
                    'logfire.tags': ('LLM',),
                    'logfire.span_type': 'span',
                    'gen_ai.request.model': 'gpt-4.1',
                    'gen_ai.response.model': 'gpt-4.1-2025-04-14',
                    'events': [
                        {'event.name': 'gen_ai.system.message', 'content': 'Be nice', 'role': 'system'},
                        {
                            'event.name': 'gen_ai.user.message',
                            'content': 'What is the weather like in Paris today?',
                            'role': 'user',
                        },
                        {
                            'event.name': 'gen_ai.assistant.message',
                            'role': 'assistant',
                            'tool_calls': [
                                {
                                    'id': 'call_uilZSE2qAuMA2NWct72DBwd6',
                                    'type': 'function',
                                    'function': {'name': 'get_weather', 'arguments': '{"location":"Paris, France"}'},
                                }
                            ],
                        },
                    ],
                    'gen_ai.response.id': 'resp_039e74dd66b112920068dfe10528b8819c82d1214897014964',
                    'gen_ai.usage.input_tokens': 65,
                    'gen_ai.usage.output_tokens': 17,
                    'gen_ai.usage.raw': {
                        'input_tokens': 65,
                        'input_tokens_details': {'cached_tokens': 0},
                        'output_tokens': 17,
                        'output_tokens_details': {'reasoning_tokens': 0},
                        'total_tokens': 82,
                    },
                    'gen_ai.response.finish_reasons': ['tool_calls'],
                    'gen_ai.output.messages': [
                        {
                            'role': 'assistant',
                            'parts': [
                                {
                                    'type': 'tool_call',
                                    'id': 'call_uilZSE2qAuMA2NWct72DBwd6',
                                    'name': 'get_weather',
                                    'arguments': {'location': 'Paris, France'},
                                }
                            ],
                            'finish_reason': 'tool_calls',
                        }
                    ],
                    'operation.cost': 0.000266,
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'gen_ai.provider.name': {},
                            'events': {'type': 'array'},
                            'gen_ai.request.model': {},
                            'request_data': {'type': 'object'},
                            'gen_ai.operation.name': {},
                            'gen_ai.tool.definitions': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'gen_ai.system_instructions': {'type': 'array'},
                            'gen_ai.system': {},
                            'async': {},
                            'gen_ai.response.model': {},
                            'gen_ai.usage.input_tokens': {},
                            'gen_ai.response.id': {},
                            'gen_ai.usage.output_tokens': {},
                            'operation.cost': {},
                            'gen_ai.usage.raw': {'type': 'object'},
                            'gen_ai.response.finish_reasons': {'type': 'array'},
                            'gen_ai.output.messages': {'type': 'array'},
                        },
                    },
                },
            },
            {
                'name': 'Responses API with {gen_ai.request.model!r}',
                'context': {'trace_id': 2, 'span_id': 3, 'is_remote': False},
                'parent': None,
                'start_time': 3000000000,
                'end_time': 4000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_responses_api',
                    'code.lineno': 123,
                    'gen_ai.provider.name': 'openai',
                    'async': False,
                    'request_data': {'model': 'gpt-4.1', 'stream': False},
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.input.messages': [
                        {
                            'role': 'user',
                            'parts': [{'type': 'text', 'content': 'What is the weather like in Paris today?'}],
                        },
                        {
                            'role': 'assistant',
                            'parts': [
                                {
                                    'type': 'tool_call',
                                    'id': 'call_uilZSE2qAuMA2NWct72DBwd6',
                                    'name': 'get_weather',
                                    'arguments': {'location': 'Paris, France'},
                                }
                            ],
                        },
                        {
                            'role': 'tool',
                            'parts': [
                                {
                                    'type': 'tool_call_response',
                                    'id': 'call_uilZSE2qAuMA2NWct72DBwd6',
                                    'response': 'Rainy',
                                }
                            ],
                        },
                    ],
                    'logfire.msg_template': 'Responses API with {gen_ai.request.model!r}',
                    'logfire.msg': "Responses API with 'gpt-4.1'",
                    'logfire.tags': ('LLM',),
                    'gen_ai.system': 'openai',
                    'logfire.span_type': 'span',
                    'gen_ai.request.model': 'gpt-4.1',
                    'gen_ai.response.model': 'gpt-4.1-2025-04-14',
                    'gen_ai.usage.input_tokens': 43,
                    'gen_ai.response.id': 'resp_039e74dd66b112920068dfe10687b4819cb0bc63819abcde35',
                    'events': [
                        {
                            'event.name': 'gen_ai.user.message',
                            'content': 'What is the weather like in Paris today?',
                            'role': 'user',
                        },
                        {
                            'event.name': 'gen_ai.assistant.message',
                            'role': 'assistant',
                            'tool_calls': [
                                {
                                    'id': 'call_uilZSE2qAuMA2NWct72DBwd6',
                                    'type': 'function',
                                    'function': {'name': 'get_weather', 'arguments': '{"location":"Paris, France"}'},
                                }
                            ],
                        },
                        {
                            'event.name': 'gen_ai.tool.message',
                            'role': 'tool',
                            'id': 'call_uilZSE2qAuMA2NWct72DBwd6',
                            'content': 'Rainy',
                            'name': 'get_weather',
                        },
                        {
                            'event.name': 'gen_ai.assistant.message',
                            'content': "The weather in Paris today is rainy. If you're planning to go out, don't forget an umbrella!",
                            'role': 'assistant',
                        },
                    ],
                    'gen_ai.usage.output_tokens': 21,
                    'gen_ai.usage.raw': {
                        'input_tokens': 43,
                        'input_tokens_details': {'cached_tokens': 0},
                        'output_tokens': 21,
                        'output_tokens_details': {'reasoning_tokens': 0},
                        'total_tokens': 64,
                    },
                    'gen_ai.response.finish_reasons': ['stop'],
                    'gen_ai.output.messages': [
                        {
                            'role': 'assistant',
                            'parts': [
                                {
                                    'type': 'text',
                                    'content': "The weather in Paris today is rainy. If you're planning to go out, don't forget an umbrella!",
                                }
                            ],
                            'finish_reason': 'stop',
                        }
                    ],
                    'operation.cost': 0.000254,
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'gen_ai.provider.name': {},
                            'events': {'type': 'array'},
                            'gen_ai.request.model': {},
                            'request_data': {'type': 'object'},
                            'gen_ai.operation.name': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'gen_ai.system': {},
                            'async': {},
                            'gen_ai.response.model': {},
                            'gen_ai.usage.input_tokens': {},
                            'gen_ai.response.id': {},
                            'gen_ai.usage.output_tokens': {},
                            'operation.cost': {},
                            'gen_ai.usage.raw': {'type': 'object'},
                            'gen_ai.response.finish_reasons': {'type': 'array'},
                            'gen_ai.output.messages': {'type': 'array'},
                        },
                    },
                },
            },
        ]
    )


@pytest.mark.vcr()
def test_responses_api_nonrecording(exporter: TestExporter, config_kwargs: dict[str, Any]) -> None:
    client = openai.Client(api_key='foobar')
    logfire.instrument_openai(client, version=[1, 'latest'])
    logfire.configure(**config_kwargs, sampling=logfire.SamplingOptions(head=0))
    with logfire.span('span'):
        response = client.responses.create(model='gpt-4.1', input='hi')
    assert response.output_text == snapshot('Hello! How can I help you today? 😊')

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == []


@pytest.mark.vcr()
def test_openrouter_streaming_reasoning(exporter: TestExporter) -> None:
    client = openai.Client(api_key='foobar', base_url='https://openrouter.ai/api/v1')
    logfire.instrument_openai(client, version=[1, 'latest'])

    response = client.chat.completions.create(
        model='google/gemini-2.5-flash',
        messages=[{'role': 'user', 'content': 'Hello, how are you? (This is a trick question)'}],
        stream=True,
        extra_body={'reasoning': {'effort': 'low'}},
    )

    for _ in response:
        ...

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Chat Completion with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_openrouter_streaming_reasoning',
                    'code.lineno': 123,
                    'request_data': {
                        'messages': [{'role': 'user', 'content': 'Hello, how are you? (This is a trick question)'}],
                        'model': 'google/gemini-2.5-flash',
                        'stream': True,
                    },
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.request.model': 'google/gemini-2.5-flash',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.input.messages': [
                        {
                            'role': 'user',
                            'parts': [{'type': 'text', 'content': 'Hello, how are you? (This is a trick question)'}],
                        }
                    ],
                    'async': False,
                    'logfire.msg_template': 'Chat Completion with {request_data[model]!r}',
                    'logfire.msg': "Chat Completion with 'google/gemini-2.5-flash'",
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                            'gen_ai.request.model': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'async': {},
                        },
                    },
                    'logfire.tags': ('LLM',),
                    'logfire.span_type': 'span',
                    'gen_ai.response.model': 'google/gemini-2.5-flash',
                },
            },
            {
                'name': 'streaming response from {request_data[model]!r} took {duration:.2f}s',
                'context': {'trace_id': 2, 'span_id': 3, 'is_remote': False},
                'parent': None,
                'start_time': 5000000000,
                'end_time': 5000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'streaming response from {request_data[model]!r} took {duration:.2f}s',
                    'logfire.msg': "streaming response from 'google/gemini-2.5-flash' took 1.00s",
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_openrouter_streaming_reasoning',
                    'code.lineno': 123,
                    'request_data': {
                        'messages': [{'role': 'user', 'content': 'Hello, how are you? (This is a trick question)'}],
                        'model': 'google/gemini-2.5-flash',
                        'stream': True,
                    },
                    'gen_ai.request.model': 'google/gemini-2.5-flash',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'async': False,
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.input.messages': [
                        {
                            'role': 'user',
                            'parts': [{'type': 'text', 'content': 'Hello, how are you? (This is a trick question)'}],
                        }
                    ],
                    'duration': 1.0,
                    'response_data': {
                        'message': {
                            'content': """\
That's a clever way to put it! You're right, it is a bit of a trick question for an AI.

As a large language model, I don't experience emotions, have a physical body, or "feel" things in the human sense, so I can't really quantify "how" I am.

However, I am fully operational, my systems are running smoothly, and I'm ready to assist you!

So, while I can't genuinely answer it for myself, how are *you* doing today, and what can I help you with?\
""",
                            'refusal': None,
                            'role': 'assistant',
                            'annotations': None,
                            'audio': None,
                            'function_call': None,
                            'tool_calls': None,
                            'parsed': None,
                            'reasoning': """\
**Interpreting User Intent**

I'm zeroing in on the core of the query. The "how are you" is basic, but the "trick question" label is key. My focus is on decoding what the user *really* wants. I'm anticipating something beyond a simple pleasantry.


""",
                            'reasoning_details': [
                                {
                                    'type': 'reasoning.text',
                                    'text': """\
**Interpreting User Intent**

I'm zeroing in on the core of the query. The "how are you" is basic, but the "trick question" label is key. My focus is on decoding what the user *really* wants. I'm anticipating something beyond a simple pleasantry.


""",
                                    'provider': 'google-vertex',
                                }
                            ],
                        },
                        'usage': {
                            'completion_tokens': 1003,
                            'prompt_tokens': 13,
                            'total_tokens': 1016,
                            'completion_tokens_details': None,
                            'prompt_tokens_details': None,
                        },
                    },
                    'gen_ai.output.messages': [
                        {
                            'role': 'assistant',
                            'parts': [
                                {
                                    'type': 'reasoning',
                                    'content': """\
**Interpreting User Intent**

I'm zeroing in on the core of the query. The "how are you" is basic, but the "trick question" label is key. My focus is on decoding what the user *really* wants. I'm anticipating something beyond a simple pleasantry.


""",
                                },
                                {
                                    'type': 'text',
                                    'content': """\
That's a clever way to put it! You're right, it is a bit of a trick question for an AI.

As a large language model, I don't experience emotions, have a physical body, or "feel" things in the human sense, so I can't really quantify "how" I am.

However, I am fully operational, my systems are running smoothly, and I'm ready to assist you!

So, while I can't genuinely answer it for myself, how are *you* doing today, and what can I help you with?\
""",
                                },
                            ],
                            'finish_reason': 'stop',
                        }
                    ],
                    'gen_ai.response.id': 'gen-1751918758-SZqPQwzFgmd8JdDUxRuL',
                    'gen_ai.response.finish_reasons': ['stop'],
                    'gen_ai.usage.input_tokens': 13,
                    'gen_ai.usage.output_tokens': 1003,
                    'gen_ai.usage.raw': {'completion_tokens': 1003, 'prompt_tokens': 13, 'total_tokens': 1016},
                    'operation.cost': 0.0025114,
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.request.model': {},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                            'async': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'duration': {},
                            'response_data': {
                                'type': 'object',
                                'properties': {
                                    'message': {
                                        'type': 'object',
                                        'title': 'ParsedChatCompletionMessage[object]',
                                        'x-python-datatype': 'PydanticModel',
                                    },
                                    'usage': {
                                        'type': 'object',
                                        'title': 'CompletionUsage',
                                        'x-python-datatype': 'PydanticModel',
                                    },
                                },
                            },
                            'gen_ai.output.messages': {'type': 'array'},
                            'gen_ai.response.id': {},
                            'gen_ai.response.model': {},
                            'gen_ai.response.finish_reasons': {'type': 'array'},
                            'gen_ai.usage.input_tokens': {},
                            'gen_ai.usage.output_tokens': {},
                            'gen_ai.usage.raw': {'type': 'object'},
                            'operation.cost': {},
                        },
                    },
                    'logfire.tags': ('LLM',),
                    'gen_ai.response.model': 'google/gemini-2.5-flash',
                },
            },
        ]
    )


@pytest.mark.vcr()
def test_chat_completions_with_audio_input(exporter: TestExporter) -> None:
    import base64

    client = openai.Client(api_key='foobar')
    logfire.instrument_openai(client, version=[1, 'latest'])
    import struct
    import wave

    # Generate 0.2s of silence at 16kHz mono 16-bit — minimum for OpenAI
    buf = BytesIO()
    with wave.open(buf, 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(struct.pack('<' + 'h' * 3200, *([0] * 3200)))
    wav_data = buf.getvalue()
    response = client.chat.completions.create(
        model='gpt-4o-audio-preview',
        messages=[
            {
                'role': 'user',
                'content': [
                    {'type': 'text', 'text': 'Respond with just the word "hello".'},
                    {
                        'type': 'input_audio',
                        'input_audio': {'data': base64.b64encode(wav_data).decode(), 'format': 'wav'},
                    },
                ],
            }
        ],
    )
    assert response.choices[0].message.content is not None
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Chat Completion with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_chat_completions_with_audio_input',
                    'code.lineno': 123,
                    'request_data': {
                        'messages': [
                            {
                                'role': 'user',
                                'content': [
                                    {'type': 'text', 'text': 'Respond with just the word "hello".'},
                                    {
                                        'type': 'input_audio',
                                        'input_audio': {
                                            'data': IsStr(),
                                            'format': 'wav',
                                        },
                                    },
                                ],
                            }
                        ],
                        'model': 'gpt-4o-audio-preview',
                    },
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.request.model': 'gpt-4o-audio-preview',
                    'gen_ai.input.messages': [
                        {
                            'role': 'user',
                            'parts': [
                                {'type': 'text', 'content': 'Respond with just the word "hello".'},
                                {
                                    'type': 'blob',
                                    'content': 'UklGRiQZAABXQVZFZm10IBAAAAABAAEAgD4AAAB9AAACABAAZGF0YQAZAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA',
                                    'modality': 'audio',
                                },
                            ],
                        }
                    ],
                    'async': False,
                    'logfire.msg_template': 'Chat Completion with {request_data[model]!r}',
                    'logfire.msg': "Chat Completion with 'gpt-4o-audio-preview'",
                    'logfire.tags': ('LLM',),
                    'logfire.span_type': 'span',
                    'gen_ai.system': 'openai',
                    'gen_ai.response.model': 'gpt-4o-audio-preview-2025-06-03',
                    'operation.cost': 6.25e-05,
                    'gen_ai.response.id': 'chatcmpl-D5caSDR31gOd1Qpyucf0b5VvVy9zY',
                    'gen_ai.usage.input_tokens': 21,
                    'gen_ai.usage.output_tokens': 1,
                    'gen_ai.usage.raw': {
                        'completion_tokens': 1,
                        'prompt_tokens': 21,
                        'total_tokens': 22,
                        'completion_tokens_details': {
                            'accepted_prediction_tokens': 0,
                            'audio_tokens': 0,
                            'reasoning_tokens': 0,
                            'rejected_prediction_tokens': 0,
                            'text_tokens': 1,
                        },
                        'prompt_tokens_details': {
                            'audio_tokens': 2,
                            'cached_tokens': 0,
                            'text_tokens': 19,
                            'image_tokens': 0,
                        },
                    },
                    'response_data': {
                        'message': {
                            'content': 'Hello',
                            'refusal': None,
                            'role': 'assistant',
                            'annotations': [],
                            'audio': None,
                            'function_call': None,
                            'tool_calls': None,
                        },
                        'usage': {
                            'completion_tokens': 1,
                            'prompt_tokens': 21,
                            'total_tokens': 22,
                            'completion_tokens_details': {
                                'accepted_prediction_tokens': 0,
                                'audio_tokens': 0,
                                'reasoning_tokens': 0,
                                'rejected_prediction_tokens': 0,
                                'text_tokens': 1,
                            },
                            'prompt_tokens_details': {
                                'audio_tokens': 2,
                                'cache_write_tokens': None,
                                'cached_tokens': 0,
                                'text_tokens': 19,
                                'image_tokens': 0,
                            },
                        },
                    },
                    'gen_ai.output.messages': [
                        {'role': 'assistant', 'parts': [{'type': 'text', 'content': 'Hello'}], 'finish_reason': 'stop'}
                    ],
                    'gen_ai.response.finish_reasons': ['stop'],
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.provider.name': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.request.model': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'async': {},
                            'gen_ai.system': {},
                            'gen_ai.response.model': {},
                            'operation.cost': {},
                            'gen_ai.response.id': {},
                            'gen_ai.usage.input_tokens': {},
                            'gen_ai.usage.output_tokens': {},
                            'gen_ai.usage.raw': {'type': 'object'},
                            'response_data': {
                                'type': 'object',
                                'properties': {
                                    'message': {
                                        'type': 'object',
                                        'title': 'ChatCompletionMessage',
                                        'x-python-datatype': 'PydanticModel',
                                    },
                                    'usage': {
                                        'type': 'object',
                                        'title': 'CompletionUsage',
                                        'x-python-datatype': 'PydanticModel',
                                        'properties': {
                                            'completion_tokens_details': {
                                                'type': 'object',
                                                'title': 'CompletionTokensDetails',
                                                'x-python-datatype': 'PydanticModel',
                                            },
                                            'prompt_tokens_details': {
                                                'type': 'object',
                                                'title': 'PromptTokensDetails',
                                                'x-python-datatype': 'PydanticModel',
                                            },
                                        },
                                    },
                                },
                            },
                            'gen_ai.output.messages': {'type': 'array'},
                            'gen_ai.response.finish_reasons': {'type': 'array'},
                        },
                    },
                },
            }
        ]
    )


def test_input_to_events_unknown_type() -> None:
    """Test input_to_events with an unknown input type."""
    from logfire._internal.integrations.llm_providers.openai import input_to_events

    inp: dict[str, Any] = {'type': 'some_unknown_type', 'role': 'user', 'data': 'some data'}
    events = input_to_events(inp, {})

    assert events == snapshot(
        [
            {
                'event.name': 'gen_ai.unknown',
                'role': 'user',
                'content': 'some_unknown_type\n\nSee JSON for details',
                'data': {'type': 'some_unknown_type', 'role': 'user', 'data': 'some data'},
            }
        ]
    )


def test_input_to_events_unknown_type_no_role() -> None:
    """Test unknown_event with no role."""
    from logfire._internal.integrations.llm_providers.openai import input_to_events

    inp: dict[str, Any] = {'type': 'weird'}
    events = input_to_events(inp, {})
    assert events == snapshot(
        [
            {
                'event.name': 'gen_ai.unknown',
                'role': 'unknown',
                'content': 'weird\n\nSee JSON for details',
                'data': {'type': 'weird'},
            }
        ]
    )


def test_input_to_events_responses_api_content_parts() -> None:
    """Test Responses API content parts on the legacy events path."""
    from logfire._internal.integrations.llm_providers.openai import input_to_events

    inp: dict[str, Any] = {
        'type': 'message',
        'role': 'user',
        'content': [
            {'type': 'input_text', 'text': 'What is in these files?'},
            {'type': 'input_image', 'image_url': 'data:image/png;base64,abc123'},
            {'type': 'input_image', 'file_data': 'ignored-on-events-path'},
            {'type': 'input_image', 'file_id': 'file_image_123'},
            {'type': 'input_image', 'detail': 'low'},
            {'type': 'input_file', 'file_url': 'https://example.com/report.pdf'},
            {'type': 'input_file', 'file_id': 'file_123'},
            {'type': 'input_file', 'file_data': 'JVBERi0x'},
            {'type': 'input_file', 'filename': 'report.pdf', 'file_data': 'JVBERi0x'},
            {'type': 'input_file'},
            {'type': 'input_unknown', 'value': 'kept as unknown'},
        ],
    }

    events = input_to_events(inp, {})

    assert events == snapshot(
        [
            {'event.name': 'gen_ai.user.message', 'content': 'What is in these files?', 'role': 'user'},
            {'event.name': 'gen_ai.user.message', 'content': 'data:image/png;base64,abc123', 'role': 'user'},
            {'event.name': 'gen_ai.user.message', 'content': '[file_data]', 'role': 'user'},
            {'event.name': 'gen_ai.user.message', 'content': 'file_image_123', 'role': 'user'},
            {
                'event.name': 'gen_ai.unknown',
                'role': 'unknown',
                'content': 'input_image\n\nSee JSON for details',
                'data': {'type': 'input_image', 'detail': 'low'},
            },
            {'event.name': 'gen_ai.user.message', 'content': 'https://example.com/report.pdf', 'role': 'user'},
            {'event.name': 'gen_ai.user.message', 'content': 'file_123', 'role': 'user'},
            {'event.name': 'gen_ai.user.message', 'content': '[file_data]', 'role': 'user'},
            {'event.name': 'gen_ai.user.message', 'content': 'report.pdf', 'role': 'user'},
            {'event.name': 'gen_ai.user.message', 'content': '[file]', 'role': 'user'},
            {
                'event.name': 'gen_ai.unknown',
                'role': 'unknown',
                'content': 'input_unknown\n\nSee JSON for details',
                'data': {'type': 'input_unknown', 'value': 'kept as unknown'},
            },
        ]
    )


def test_inputs_to_events_no_inputs() -> None:
    """Test inputs_to_events with no inputs."""
    from logfire._internal.integrations.llm_providers.openai import inputs_to_events

    assert inputs_to_events(None, None) == snapshot([])
    assert inputs_to_events(None, 'Be nice') == snapshot(
        [{'event.name': 'gen_ai.system.message', 'content': 'Be nice', 'role': 'system'}]
    )


def test_get_endpoint_config_chat_completions_v2_empty_messages() -> None:
    """Test get_endpoint_config for /chat/completions with version 2 and empty messages."""
    from logfire._internal.integrations.llm_providers.openai import get_endpoint_config

    class MockOptions:
        url = '/chat/completions'
        json_data: dict[str, Any] = {'model': 'gpt-4', 'messages': []}

    config = get_endpoint_config(MockOptions(), version=2)  # type: ignore
    assert config.message_template == 'Chat Completion with {request_data[model]!r}'
    assert 'gen_ai.input.messages' not in config.span_data


def test_get_endpoint_config_responses_v1_only() -> None:
    """Test get_endpoint_config for /responses with version=1 only."""
    from logfire._internal.integrations.llm_providers.openai import get_endpoint_config

    class MockOptions:
        url = '/responses'
        json_data = {'model': 'gpt-4.1', 'input': 'Hello'}

    config = get_endpoint_config(MockOptions(), version=1)  # type: ignore
    assert config.message_template == 'Responses API with {gen_ai.request.model!r}'
    assert 'events' in config.span_data
    assert 'gen_ai.input.messages' not in config.span_data


def test_get_endpoint_config_responses_v2_only() -> None:
    """Test get_endpoint_config for /responses with version 2 only."""
    from logfire._internal.integrations.llm_providers.openai import get_endpoint_config

    class MockOptions:
        url = '/responses'
        json_data = {'model': 'gpt-4.1', 'input': 'Hello'}

    config = get_endpoint_config(MockOptions(), version=2)  # type: ignore
    assert config.message_template == 'Responses API with {gen_ai.request.model!r}'
    assert 'events' not in config.span_data
    assert 'gen_ai.input.messages' in config.span_data


def test_get_endpoint_config_responses_v2_no_inputs() -> None:
    """Test get_endpoint_config for /responses with version 2 but no inputs."""
    from logfire._internal.integrations.llm_providers.openai import get_endpoint_config

    class MockOptions:
        url = '/responses'
        json_data = {'model': 'gpt-4.1'}

    config = get_endpoint_config(MockOptions(), version=2)  # type: ignore
    assert 'gen_ai.input.messages' not in config.span_data
    assert 'gen_ai.system_instructions' not in config.span_data


def _completions_config(prompt: Any, version: Any = 2) -> Any:
    from logfire._internal.integrations.llm_providers.openai import get_endpoint_config

    class MockOptions:
        url = '/completions'
        json_data: dict[str, Any] = {'model': 'gpt-3.5-turbo-instruct', 'prompt': prompt}

    return get_endpoint_config(MockOptions(), version=version)  # type: ignore


def test_get_endpoint_config_completions_v2_string_prompt() -> None:
    config = _completions_config('Hello')
    assert config.span_data['request_data'] == snapshot({'model': 'gpt-3.5-turbo-instruct'})
    assert config.span_data['gen_ai.input.messages'] == snapshot(
        [{'role': 'user', 'parts': [{'type': 'text', 'content': 'Hello'}]}]
    )


def test_get_endpoint_config_completions_v2_list_of_strings() -> None:
    config = _completions_config(['first', 'second'])
    assert config.span_data['gen_ai.input.messages'] == snapshot(
        [
            {'role': 'user', 'parts': [{'type': 'text', 'content': 'first'}]},
            {'role': 'user', 'parts': [{'type': 'text', 'content': 'second'}]},
        ]
    )


def test_get_endpoint_config_completions_v2_empty_string_prompt() -> None:
    for prompt in ('', ['']):
        config = _completions_config(prompt)
        assert config.span_data['gen_ai.input.messages'] == snapshot(
            [{'role': 'user', 'parts': [{'type': 'text', 'content': ''}]}]
        )


def test_get_endpoint_config_completions_v2_token_ids_skipped() -> None:
    for prompt in ([1, 2, 3], [[1, 2], [3, 4]], None, [], 5):
        config = _completions_config(prompt)
        assert 'gen_ai.input.messages' not in config.span_data


def test_get_endpoint_config_completions_v1_only_unchanged() -> None:
    config = _completions_config('Hello', version=1)
    assert config.span_data['request_data'] == snapshot({'model': 'gpt-3.5-turbo-instruct', 'prompt': 'Hello'})
    assert 'gen_ai.input.messages' not in config.span_data


def test_get_endpoint_config_completions_v1_and_v2() -> None:
    config = _completions_config('Hello', version=frozenset({1, 2}))
    assert config.span_data['request_data'] == snapshot({'model': 'gpt-3.5-turbo-instruct', 'prompt': 'Hello'})
    assert config.span_data['gen_ai.input.messages'] == snapshot(
        [{'role': 'user', 'parts': [{'type': 'text', 'content': 'Hello'}]}]
    )


def _choice_count_attribute(url: str, json_data: dict[str, Any]) -> Any:
    from logfire._internal.integrations.llm_providers.openai import get_endpoint_config

    class MockOptions:
        pass

    options = MockOptions()
    options.url = url  # type: ignore
    options.json_data = json_data  # type: ignore
    return get_endpoint_config(options, version=2).span_data.get('gen_ai.request.choice.count')  # type: ignore


@pytest.mark.parametrize('url', ['/chat/completions', '/completions'])
def test_request_choice_count_recorded_when_not_one(url: str) -> None:
    assert _choice_count_attribute(url, {'model': 'gpt-4', 'n': 3}) == 3


@pytest.mark.parametrize('url', ['/chat/completions', '/completions'])
def test_request_choice_count_omitted_when_one_or_absent(url: str) -> None:
    assert _choice_count_attribute(url, {'model': 'gpt-4', 'n': 1}) is None
    assert _choice_count_attribute(url, {'model': 'gpt-4'}) is None
    assert _choice_count_attribute(url, {'model': 'gpt-4', 'n': None}) is None


@pytest.mark.parametrize('url', ['/embeddings', '/images/generations', '/responses'])
def test_request_choice_count_not_recorded_for_other_endpoints(url: str) -> None:
    assert _choice_count_attribute(url, {'model': 'gpt-4', 'n': 3}) is None


def test_sync_chat_completions_request_choice_count(instrumented_client: openai.Client, exporter: TestExporter) -> None:
    instrumented_client.chat.completions.create(
        model='gpt-4',
        messages=[{'role': 'user', 'content': 'What is four plus five?'}],
        n=3,
    )
    [span] = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert span['attributes']['gen_ai.request.choice.count'] == 3


def test_convert_responses_inputs_no_instructions() -> None:
    """Test convert_responses_inputs_to_semconv with no instructions."""
    from logfire._internal.integrations.llm_providers.openai import convert_responses_inputs_to_semconv

    input_messages, system_instructions = convert_responses_inputs_to_semconv(
        [{'role': 'user', 'content': 'Hello'}], None
    )
    assert (input_messages, system_instructions) == snapshot(
        ([{'role': 'user', 'parts': [{'type': 'text', 'content': 'Hello'}]}], [])
    )


def test_convert_openai_response_custom_tool_call() -> None:
    """A custom tool call carries a free-form `input` string, which is kept as the arguments."""
    from openai.types.chat import ChatCompletionMessage
    from openai.types.chat.chat_completion_message_custom_tool_call import (
        ChatCompletionMessageCustomToolCall,
        Custom,
    )
    from openai.types.chat.chat_completion_message_function_tool_call import (
        ChatCompletionMessageFunctionToolCall,
        Function,
    )

    from logfire._internal.integrations.llm_providers.openai import convert_openai_response_to_semconv

    message = ChatCompletionMessage(
        role='assistant',
        content=None,
        tool_calls=[
            ChatCompletionMessageFunctionToolCall(
                id='call_1', type='function', function=Function(name='weather', arguments='{"city": "Paris"}')
            ),
            ChatCompletionMessageCustomToolCall(
                id='call_2', type='custom', custom=Custom(name='apply_patch', input='*** Begin Patch')
            ),
            ChatCompletionMessageCustomToolCall(
                id='call_3', type='custom', custom=Custom(name='run_query', input='{"a": 1}')
            ),
        ],
    )

    assert convert_openai_response_to_semconv(message, 'tool_calls') == snapshot(
        {
            'role': 'assistant',
            'parts': [
                {'type': 'tool_call', 'id': 'call_1', 'name': 'weather', 'arguments': {'city': 'Paris'}},
                {'type': 'tool_call', 'id': 'call_2', 'name': 'apply_patch', 'arguments': '*** Begin Patch'},
                # The input of a custom tool is free text, so JSON-looking input stays a string.
                {'type': 'tool_call', 'id': 'call_3', 'name': 'run_query', 'arguments': '{"a": 1}'},
            ],
            'finish_reason': 'tool_calls',
        }
    )


def test_convert_chat_completions_custom_tool_call_input() -> None:
    """A custom tool call replayed in the history keeps its name and input."""
    from logfire._internal.integrations.llm_providers.openai import convert_chat_completions_to_semconv

    messages: list[dict[str, Any]] = [
        {
            'role': 'assistant',
            'tool_calls': [
                {'id': 'call_2', 'type': 'custom', 'custom': {'name': 'apply_patch', 'input': '*** Begin Patch'}},
                {'id': 'call_3', 'type': 'custom', 'custom': {'name': 'run_query', 'input': '{"a": 1}'}},
            ],
        },
        {'role': 'tool', 'tool_call_id': 'call_2', 'content': 'Applied'},
    ]

    assert convert_chat_completions_to_semconv(messages) == snapshot(
        [
            {
                'role': 'assistant',
                'parts': [
                    {'type': 'tool_call', 'id': 'call_2', 'name': 'apply_patch', 'arguments': '*** Begin Patch'},
                    {'type': 'tool_call', 'id': 'call_3', 'name': 'run_query', 'arguments': '{"a": 1}'},
                ],
            },
            {'role': 'tool', 'parts': [{'type': 'tool_call_response', 'id': 'call_2', 'response': 'Applied'}]},
        ]
    )


def test_convert_chat_completions_legacy_function_call_input() -> None:
    """A legacy `function_call` replayed in the history is recorded as a tool call."""
    from logfire._internal.integrations.llm_providers.openai import convert_chat_completions_to_semconv

    messages: list[dict[str, Any]] = [
        {'role': 'user', 'content': 'Weather in Lima?'},
        {
            'role': 'assistant',
            'content': None,
            'function_call': {'name': 'get_weather', 'arguments': '{"city": "Lima"}'},
        },
    ]

    assert convert_chat_completions_to_semconv(messages) == snapshot(
        [
            {'role': 'user', 'parts': [{'type': 'text', 'content': 'Weather in Lima?'}]},
            {
                'role': 'assistant',
                'parts': [{'type': 'tool_call', 'id': '', 'name': 'get_weather', 'arguments': {'city': 'Lima'}}],
            },
        ]
    )


def test_convert_openai_response_refusal() -> None:
    """A refusal is recorded as a text part, since the message has no content."""
    from logfire._internal.integrations.llm_providers.openai import convert_openai_response_to_semconv

    message = chat_completion_message.ChatCompletionMessage(
        role='assistant', content=None, refusal="I can't help with that."
    )
    assert convert_openai_response_to_semconv(message, 'stop') == snapshot(
        {
            'role': 'assistant',
            'parts': [{'type': 'text', 'content': "I can't help with that."}],
            'finish_reason': 'stop',
        }
    )


def test_convert_openai_response_audio() -> None:
    """An audio response has no content: the audio is recorded as a blob part, with no text part made up from its transcript."""
    from openai.types.chat.chat_completion_audio import ChatCompletionAudio

    from logfire._internal.integrations.llm_providers.openai import convert_openai_response_to_semconv

    message = chat_completion_message.ChatCompletionMessage(
        role='assistant',
        content=None,
        audio=ChatCompletionAudio(id='audio_1', data='UklGRg==', expires_at=1, transcript='Hello there.'),
    )
    assert convert_openai_response_to_semconv(message, 'stop') == snapshot(
        {
            'role': 'assistant',
            'parts': [{'type': 'blob', 'content': 'UklGRg==', 'modality': 'audio'}],
            'finish_reason': 'stop',
        }
    )


def test_convert_openai_response_legacy_function_call() -> None:
    """The legacy `function_call` field is recorded as a tool call."""
    from logfire._internal.integrations.llm_providers.openai import convert_openai_response_to_semconv

    message = chat_completion_message.ChatCompletionMessage(
        role='assistant',
        content=None,
        function_call=chat_completion_message.FunctionCall(name='get_weather', arguments='{"city": "Lima"}'),
    )
    assert convert_openai_response_to_semconv(message, 'function_call') == snapshot(
        {
            'role': 'assistant',
            'parts': [
                {'type': 'tool_call', 'id': '', 'name': 'get_weather', 'arguments': {'city': 'Lima'}},
            ],
            'finish_reason': 'function_call',
        }
    )


def test_chat_completion_stream_state_refusal() -> None:
    """A streamed refusal ends up in the output messages."""
    from logfire._internal.integrations.llm_providers.openai import OpenaiChatCompletionStreamState

    state = OpenaiChatCompletionStreamState()
    for delta, finish_reason in [
        ({'role': 'assistant', 'refusal': "I'm sorry, "}, None),
        ({'refusal': "I can't help with that."}, None),
        ({}, 'stop'),
    ]:
        state.record_chunk(
            cc_chunk.ChatCompletionChunk.model_validate(
                {
                    'id': 'chatcmpl-1',
                    'object': 'chat.completion.chunk',
                    'created': 0,
                    'model': 'gpt-4o-mini',
                    'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish_reason}],
                }
            )
        )

    assert state.get_attributes({})['gen_ai.output.messages'] == snapshot(
        [
            {
                'role': 'assistant',
                'parts': [{'type': 'text', 'content': "I'm sorry, I can't help with that."}],
                'finish_reason': 'stop',
            }
        ]
    )


def _stream_output_messages(deltas: list[tuple[dict[str, Any], str | None]]) -> Any:
    from logfire._internal.integrations.llm_providers.openai import OpenaiChatCompletionStreamState

    state = OpenaiChatCompletionStreamState()
    for delta, finish_reason in deltas:
        state.record_chunk(
            cc_chunk.ChatCompletionChunk.model_validate(
                {
                    'id': 'chatcmpl-1',
                    'object': 'chat.completion.chunk',
                    'created': 0,
                    'model': 'gpt-4o-mini',
                    'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish_reason}],
                }
            )
        )
    return state.get_attributes({})['gen_ai.output.messages']


def test_chat_completion_stream_state_audio() -> None:
    """A streamed audio response ends up in the output messages as its audio only."""
    assert _stream_output_messages(
        [
            ({'role': 'assistant', 'audio': {'id': 'audio_1', 'transcript': 'Hel'}}, None),
            ({'audio': {'transcript': 'lo.', 'data': 'UklGRg==', 'expires_at': 1}}, None),
            ({}, 'stop'),
        ]
    ) == snapshot(
        [
            {
                'role': 'assistant',
                'parts': [{'type': 'blob', 'content': 'UklGRg==', 'modality': 'audio'}],
                'finish_reason': 'stop',
            }
        ]
    )


def test_chat_completion_stream_state_legacy_function_call() -> None:
    """A streamed legacy `function_call` ends up in the output messages as a tool call."""
    assert _stream_output_messages(
        [
            ({'role': 'assistant', 'function_call': {'name': 'get_weather', 'arguments': '{"ci'}}, None),
            ({'function_call': {'arguments': 'ty": "Lima"}'}}, None),
            ({}, 'function_call'),
        ]
    ) == snapshot(
        [
            {
                'role': 'assistant',
                'parts': [{'type': 'tool_call', 'id': '', 'name': 'get_weather', 'arguments': {'city': 'Lima'}}],
                'finish_reason': 'function_call',
            }
        ]
    )


def test_convert_responses_inputs_no_inputs() -> None:
    """Test convert_responses_inputs_to_semconv with no inputs."""
    from logfire._internal.integrations.llm_providers.openai import convert_responses_inputs_to_semconv

    input_messages, system_instructions = convert_responses_inputs_to_semconv(None, 'Be helpful')
    assert (input_messages, system_instructions) == snapshot(([], [{'type': 'text', 'content': 'Be helpful'}]))


def test_convert_responses_inputs_function_call_non_string_args() -> None:
    """Test convert_responses_inputs_to_semconv with function_call with dict arguments."""
    from logfire._internal.integrations.llm_providers.openai import convert_responses_inputs_to_semconv

    inputs: list[dict[str, Any]] = [
        {'type': 'function_call', 'call_id': 'call_1', 'name': 'get_weather', 'arguments': {'location': 'Paris'}},
        {'type': 'function_call_output', 'call_id': 'call_1', 'output': 'Sunny'},
    ]
    input_messages, system_instructions = convert_responses_inputs_to_semconv(inputs, None)

    assert (input_messages, system_instructions) == snapshot(
        (
            [
                {
                    'role': 'assistant',
                    'parts': [
                        {
                            'type': 'tool_call',
                            'id': 'call_1',
                            'name': 'get_weather',
                            'arguments': {'location': 'Paris'},
                        }
                    ],
                },
                {
                    'role': 'tool',
                    'parts': [{'type': 'tool_call_response', 'id': 'call_1', 'response': 'Sunny'}],
                },
            ],
            [],
        )
    )


def test_convert_responses_inputs_function_call_output_content_list() -> None:
    """A tool can return a list of content parts, e.g. an image; each one is converted like message content."""
    from logfire._internal.integrations.llm_providers.openai import convert_responses_inputs_to_semconv

    inputs: list[dict[str, Any]] = [
        {
            'type': 'function_call_output',
            'call_id': 'call_1',
            'output': [
                {'type': 'input_text', 'text': 'Here is the chart'},
                {'type': 'input_image', 'image_url': 'https://example.com/chart.png', 'detail': 'auto'},
                {'type': 'input_file', 'file_id': 'file_123'},
            ],
        },
        {'type': 'function_call_output', 'call_id': 'call_2', 'output': []},
    ]

    input_messages, _ = convert_responses_inputs_to_semconv(inputs, None)

    assert input_messages == snapshot(
        [
            {
                'role': 'tool',
                'parts': [
                    {
                        'type': 'tool_call_response',
                        'id': 'call_1',
                        'response': [
                            {'type': 'text', 'content': 'Here is the chart'},
                            {'type': 'uri', 'uri': 'https://example.com/chart.png', 'modality': 'image'},
                            {'type': 'file', 'file_id': 'file_123', 'modality': 'document'},
                        ],
                    }
                ],
            },
            {'role': 'tool', 'parts': [{'type': 'tool_call_response', 'id': 'call_2', 'response': []}]},
        ]
    )


def test_convert_responses_inputs_unknown_type() -> None:
    """Test convert_responses_inputs_to_semconv with unknown type."""
    from logfire._internal.integrations.llm_providers.openai import convert_responses_inputs_to_semconv

    inputs: list[dict[str, Any]] = [
        {'type': 'unknown_type', 'data': 'something'},
        {'role': 'user', 'content': 'Hello'},
    ]
    input_messages, system_instructions = convert_responses_inputs_to_semconv(inputs, None)

    assert (input_messages, system_instructions) == snapshot(
        ([{'role': 'user', 'parts': [{'type': 'text', 'content': 'Hello'}]}], [])
    )


def test_convert_responses_inputs_multimodal_content_parts() -> None:
    """Test Responses API text, image, and file input parts."""
    from logfire._internal.integrations.llm_providers.openai import convert_responses_inputs_to_semconv

    inputs: list[dict[str, Any]] = [
        {
            'role': 'user',
            'content': [
                {'type': 'input_text', 'text': 'Summarize these inputs'},
                {'type': 'image_url', 'image_url': {'url': 'https://example.com/chat-image.png'}},
                {'type': 'image_url', 'image_url': {}, 'file_id': 'file_chat_image_123'},
                {'type': 'input_image', 'image_url': 'https://example.com/image.png'},
                {'type': 'input_image', 'file_data': 'iVBORw0KGgo='},
                {'type': 'input_image', 'file_id': 'file_image_123'},
                {'type': 'input_image', 'detail': 'low'},
                {'type': 'input_file', 'file_url': 'https://example.com/report.pdf'},
                {'type': 'input_file', 'file_id': 'file_doc_123'},
                {'type': 'input_file', 'file_data': 'JVBERi0x', 'filename': 'inline.pdf'},
                {'type': 'input_file', 'filename': 'missing-data.pdf'},
            ],
        }
    ]

    input_messages, system_instructions = convert_responses_inputs_to_semconv(inputs, None)

    assert (input_messages, system_instructions) == snapshot(
        (
            [
                {
                    'role': 'user',
                    'parts': [
                        {'type': 'text', 'content': 'Summarize these inputs'},
                        {'type': 'uri', 'uri': 'https://example.com/chat-image.png', 'modality': 'image'},
                        {'type': 'file', 'file_id': 'file_chat_image_123', 'modality': 'image'},
                        {'type': 'uri', 'uri': 'https://example.com/image.png', 'modality': 'image'},
                        {'type': 'blob', 'content': 'iVBORw0KGgo=', 'modality': 'image'},
                        {'type': 'file', 'file_id': 'file_image_123', 'modality': 'image'},
                        {'type': 'input_image', 'detail': 'low'},
                        {'type': 'uri', 'uri': 'https://example.com/report.pdf', 'modality': 'document'},
                        {'type': 'file', 'file_id': 'file_doc_123', 'modality': 'document'},
                        {'type': 'blob', 'content': 'JVBERi0x', 'modality': 'document'},
                        {'type': 'input_file', 'filename': 'missing-data.pdf'},
                    ],
                }
            ],
            [],
        )
    )


def test_convert_responses_outputs_no_content() -> None:
    """Test convert_responses_outputs_to_semconv with non-message output."""
    from unittest.mock import MagicMock

    from logfire._internal.integrations.llm_providers.openai import convert_responses_outputs_to_semconv

    response = MagicMock()
    out1 = MagicMock()
    out1.model_dump.return_value = {'type': 'message', 'content': [{'type': 'output_text', 'text': 'Hello'}]}
    out2 = MagicMock()
    out2.model_dump.return_value = {'type': 'reasoning', 'content': None}
    response.output = [out1, out2]

    assert convert_responses_outputs_to_semconv(response) == snapshot(
        [{'role': 'assistant', 'parts': [{'type': 'text', 'content': 'Hello'}]}]
    )


def test_convert_responses_outputs_reasoning_summary() -> None:
    """Reasoning summaries and raw text are kept with the message or tool call that follows them."""
    from unittest.mock import MagicMock

    from logfire._internal.integrations.llm_providers.openai import convert_responses_outputs_to_semconv

    def item(**fields: Any) -> MagicMock:
        out = MagicMock()
        out.model_dump.return_value = fields
        return out

    response = MagicMock()
    response.output = [
        item(type='reasoning', summary=[{'type': 'summary_text', 'text': 'Check the weather first.'}]),
        item(type='function_call', call_id='call_1', name='weather', arguments='{"city": "Paris"}'),
        item(type='reasoning', summary=[]),
        item(
            type='reasoning',
            summary=[{'type': 'summary_text', 'text': 'Now answer.'}],
            content=[
                {'type': 'reasoning_text', 'text': ''},
                {'type': 'reasoning_text', 'text': 'Report the forecast.'},
            ],
        ),
        item(type='web_search_call', id='ws_1', status='completed'),
        item(type='message', content=[{'type': 'output_text', 'text': 'Sunny.'}]),
        item(type='reasoning', summary=[{'type': 'summary_text', 'text': 'Use the custom tool.'}]),
        item(type='custom_tool_call', call_id='call_2', name='apply_patch', input='*** Begin Patch'),
        item(type='reasoning', summary=[{'type': 'summary_text', 'text': 'Done.'}]),
    ]

    assert convert_responses_outputs_to_semconv(response) == snapshot(
        [
            {
                'role': 'assistant',
                'parts': [
                    {'type': 'reasoning', 'content': 'Check the weather first.'},
                    {'type': 'tool_call', 'id': 'call_1', 'name': 'weather', 'arguments': {'city': 'Paris'}},
                ],
            },
            {
                'role': 'assistant',
                'parts': [
                    {'type': 'reasoning', 'content': 'Now answer.'},
                    {'type': 'reasoning', 'content': 'Report the forecast.'},
                    {'type': 'text', 'content': 'Sunny.'},
                ],
            },
            {
                'role': 'assistant',
                'parts': [
                    {'type': 'reasoning', 'content': 'Use the custom tool.'},
                    {'type': 'tool_call', 'id': 'call_2', 'name': 'apply_patch', 'arguments': '*** Begin Patch'},
                ],
            },
            {'role': 'assistant', 'parts': [{'type': 'reasoning', 'content': 'Done.'}]},
        ]
    )


def test_convert_responses_inputs_reasoning_summary() -> None:
    """Reasoning items replayed in the input keep their summary text."""
    from logfire._internal.integrations.llm_providers.openai import convert_responses_inputs_to_semconv

    inputs: list[dict[str, Any]] = [
        {'role': 'user', 'content': 'Weather?'},
        {'type': 'reasoning', 'id': 'rs_1', 'summary': [{'type': 'summary_text', 'text': 'Look it up.'}]},
        {'type': 'reasoning', 'id': 'rs_2', 'summary': []},
    ]
    input_messages, _ = convert_responses_inputs_to_semconv(inputs, None)

    assert input_messages == snapshot(
        [
            {'role': 'user', 'parts': [{'type': 'text', 'content': 'Weather?'}]},
            {'role': 'assistant', 'parts': [{'type': 'reasoning', 'content': 'Look it up.'}]},
        ]
    )


def test_convert_responses_outputs_non_text_content() -> None:
    """Test convert_responses_outputs_to_semconv with content items that aren't output_text."""
    from unittest.mock import MagicMock

    from logfire._internal.integrations.llm_providers.openai import convert_responses_outputs_to_semconv

    response = MagicMock()
    out = MagicMock()
    out.model_dump.return_value = {
        'type': 'message',
        'content': [{'type': 'refusal', 'refusal': 'I cannot help with that'}],
    }
    response.output = [out]

    assert convert_responses_outputs_to_semconv(response) == snapshot(
        [{'role': 'assistant', 'parts': [{'type': 'text', 'content': 'I cannot help with that'}]}]
    )


def test_completion_stream_state_version_v2_only() -> None:
    """Test OpenaiCompletionStreamState.get_attributes with version 2."""
    from logfire._internal.integrations.llm_providers.openai import (
        OpenaiCompletionStreamState,
        _versioned_stream_cls,  # pyright: ignore[reportPrivateUsage]
    )

    stream_cls = _versioned_stream_cls(OpenaiCompletionStreamState, frozenset({2}))
    state = stream_cls()
    state._content = ['Hello', ' world']  # type: ignore[attr-defined]

    result = state.get_attributes({'gen_ai.request.model': 'gpt-3.5-turbo'})
    assert 'response_data' not in result
    assert result['gen_ai.output.messages'] == snapshot(
        [{'role': 'assistant', 'parts': [{'type': 'text', 'content': 'Hello world'}]}]
    )


def test_completion_stream_state_version_v2_empty_content() -> None:
    """Test OpenaiCompletionStreamState with version 2 but no content."""
    from logfire._internal.integrations.llm_providers.openai import (
        OpenaiCompletionStreamState,
        _versioned_stream_cls,  # pyright: ignore[reportPrivateUsage]
    )

    stream_cls = _versioned_stream_cls(OpenaiCompletionStreamState, frozenset({2}))
    state = stream_cls()

    result = state.get_attributes({})
    assert 'response_data' not in result
    assert 'gen_ai.output.messages' not in result


def test_completion_stream_state_v1_only() -> None:
    """Test OpenaiCompletionStreamState.get_attributes with version=1 only."""
    from logfire._internal.integrations.llm_providers.openai import (
        OpenaiCompletionStreamState,
        _versioned_stream_cls,  # pyright: ignore[reportPrivateUsage]
    )

    stream_cls = _versioned_stream_cls(OpenaiCompletionStreamState, frozenset({1}))
    state = stream_cls()
    state._content = ['Hello']  # type: ignore[attr-defined]

    result = state.get_attributes({})
    assert result['response_data'] == snapshot({'combined_chunk_content': 'Hello', 'chunk_count': 1})
    assert 'gen_ai.output.messages' not in result


def test_responses_stream_state_version_specific() -> None:
    """Test OpenaiResponsesStreamState.get_attributes with specific versions."""
    from unittest.mock import MagicMock

    from logfire._internal.integrations.llm_providers.openai import (
        OpenaiResponsesStreamState,
        _versioned_stream_cls,  # pyright: ignore[reportPrivateUsage]
    )

    # Test with version 2 only and a truthy response
    stream_cls = _versioned_stream_cls(OpenaiResponsesStreamState, frozenset({2}))
    state = stream_cls()
    mock_response_latest = MagicMock()
    mock_response_latest.output = []
    state._state._completed_response = mock_response_latest  # type: ignore[attr-defined]

    result = state.get_attributes({})
    assert 'gen_ai.output.messages' in result
    assert 'events' not in result

    # Test with v1 only and a truthy response
    stream_cls_v1 = _versioned_stream_cls(OpenaiResponsesStreamState, frozenset({1}))
    state_v1 = stream_cls_v1()
    mock_response = MagicMock()
    mock_response.output = []
    state_v1._state._completed_response = mock_response  # type: ignore[attr-defined]

    result_v1 = state_v1.get_attributes({})
    assert 'gen_ai.output.messages' not in result_v1
    assert 'events' in result_v1

    # Test with no response
    state_none = stream_cls()
    state_none._state._completed_response = None  # type: ignore[attr-defined]

    result_none = state_none.get_attributes({})
    assert 'gen_ai.output.messages' not in result_none
    assert 'events' not in result_none


@pytest.mark.vcr()
def test_completions_version_v1_only(exporter: TestExporter) -> None:
    """Test text completions with version=1 only."""
    client = openai.Client(api_key='foobar')
    logfire.instrument_openai(client, version=1)
    response = client.completions.create(
        model='gpt-3.5-turbo-instruct',
        prompt='What is four plus five?',
        max_tokens=10,
    )
    assert response.choices[0].text == 'Nine'
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Completion with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_completions_version_v1_only',
                    'code.lineno': 123,
                    'request_data': {
                        'model': 'gpt-3.5-turbo-instruct',
                        'prompt': 'What is four plus five?',
                        'max_tokens': 10,
                    },
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.operation.name': 'text_completion',
                    'gen_ai.request.model': 'gpt-3.5-turbo-instruct',
                    'gen_ai.request.max_tokens': 10,
                    'async': False,
                    'logfire.msg_template': 'Completion with {request_data[model]!r}',
                    'logfire.msg': "Completion with 'gpt-3.5-turbo-instruct'",
                    'logfire.tags': ('LLM',),
                    'logfire.span_type': 'span',
                    'gen_ai.system': 'openai',
                    'gen_ai.response.model': IsStr(),
                    'operation.cost': IsNumeric(),
                    'gen_ai.response.id': IsStr(),
                    'gen_ai.usage.input_tokens': IsInt(),
                    'gen_ai.usage.output_tokens': IsInt(),
                    'gen_ai.usage.raw': {'completion_tokens': 1, 'prompt_tokens': 5, 'total_tokens': 6},
                    'response_data': {
                        'finish_reason': 'stop',
                        'text': 'Nine',
                        'usage': {
                            'completion_tokens': IsInt(),
                            'prompt_tokens': IsInt(),
                            'total_tokens': IsInt(),
                            'completion_tokens_details': None,
                            'prompt_tokens_details': None,
                        },
                    },
                    'gen_ai.response.finish_reasons': ['stop'],
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.provider.name': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.request.model': {},
                            'gen_ai.request.max_tokens': {},
                            'async': {},
                            'gen_ai.system': {},
                            'gen_ai.response.model': {},
                            'operation.cost': {},
                            'gen_ai.response.id': {},
                            'gen_ai.usage.input_tokens': {},
                            'gen_ai.usage.output_tokens': {},
                            'gen_ai.usage.raw': {'type': 'object'},
                            'response_data': {
                                'type': 'object',
                                'properties': {
                                    'usage': {
                                        'type': 'object',
                                        'title': 'CompletionUsage',
                                        'x-python-datatype': 'PydanticModel',
                                    }
                                },
                            },
                            'gen_ai.response.finish_reasons': {'type': 'array'},
                        },
                    },
                },
            }
        ]
    )


@pytest.mark.vcr()
def test_completions_version_latest_only(exporter: TestExporter) -> None:
    """Test text completions with version='latest' only."""
    client = openai.Client(api_key='foobar')
    logfire.instrument_openai(client, version='latest')
    response = client.completions.create(
        model='gpt-3.5-turbo-instruct',
        prompt='What is four plus five?',
        max_tokens=10,
    )
    assert response.choices[0].text == 'Nine'
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Completion with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_completions_version_latest_only',
                    'code.lineno': 123,
                    'request_data': {'model': 'gpt-3.5-turbo-instruct'},
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.operation.name': 'text_completion',
                    'gen_ai.request.model': 'gpt-3.5-turbo-instruct',
                    'gen_ai.request.max_tokens': 10,
                    'async': False,
                    'gen_ai.input.messages': [
                        {'role': 'user', 'parts': [{'type': 'text', 'content': 'What is four plus five?'}]}
                    ],
                    'logfire.msg_template': 'Completion with {request_data[model]!r}',
                    'logfire.msg': "Completion with 'gpt-3.5-turbo-instruct'",
                    'logfire.tags': ('LLM',),
                    'logfire.span_type': 'span',
                    'gen_ai.system': 'openai',
                    'gen_ai.response.model': IsStr(),
                    'operation.cost': IsNumeric(),
                    'gen_ai.response.id': IsStr(),
                    'gen_ai.usage.input_tokens': IsInt(),
                    'gen_ai.usage.output_tokens': IsInt(),
                    'gen_ai.usage.raw': {'completion_tokens': 1, 'prompt_tokens': 5, 'total_tokens': 6},
                    'gen_ai.output.messages': [
                        {'role': 'assistant', 'parts': [{'type': 'text', 'content': 'Nine'}], 'finish_reason': 'stop'}
                    ],
                    'gen_ai.response.finish_reasons': ['stop'],
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.provider.name': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.request.model': {},
                            'gen_ai.request.max_tokens': {},
                            'async': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'gen_ai.system': {},
                            'gen_ai.response.model': {},
                            'operation.cost': {},
                            'gen_ai.response.id': {},
                            'gen_ai.usage.input_tokens': {},
                            'gen_ai.usage.output_tokens': {},
                            'gen_ai.usage.raw': {'type': 'object'},
                            'gen_ai.output.messages': {'type': 'array'},
                            'gen_ai.response.finish_reasons': {'type': 'array'},
                        },
                    },
                },
            }
        ]
    )


@pytest.mark.vcr()
def test_responses_api_version_v1_only(exporter: TestExporter) -> None:
    """Test responses API with version=1 only."""
    client = openai.Client(api_key='foobar')
    logfire.instrument_openai(client, version=1)
    response = client.responses.create(
        model='gpt-4.1',
        input='What is four plus five?',
    )
    assert response.output[0].content[0].text == 'Four plus five is nine.'  # type: ignore
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Responses API with {gen_ai.request.model!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_responses_api_version_v1_only',
                    'code.lineno': 123,
                    'request_data': {'model': 'gpt-4.1', 'stream': False},
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.request.model': 'gpt-4.1',
                    'async': False,
                    'logfire.msg_template': 'Responses API with {gen_ai.request.model!r}',
                    'logfire.msg': "Responses API with 'gpt-4.1'",
                    'logfire.tags': ('LLM',),
                    'logfire.span_type': 'span',
                    'gen_ai.system': 'openai',
                    'gen_ai.response.model': IsStr(),
                    'operation.cost': IsNumeric(),
                    'gen_ai.response.id': IsStr(),
                    'gen_ai.usage.input_tokens': IsInt(),
                    'gen_ai.usage.output_tokens': IsInt(),
                    'gen_ai.usage.raw': {
                        'input_tokens': 12,
                        'input_tokens_details': {'cached_tokens': 0},
                        'output_tokens': 8,
                        'output_tokens_details': {'reasoning_tokens': 0},
                        'total_tokens': 20,
                    },
                    'gen_ai.response.finish_reasons': ['stop'],
                    'events': [
                        {'event.name': 'gen_ai.user.message', 'content': 'What is four plus five?', 'role': 'user'},
                        {
                            'event.name': 'gen_ai.assistant.message',
                            'content': 'Four plus five is nine.',
                            'role': 'assistant',
                        },
                    ],
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.provider.name': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.request.model': {},
                            'events': {'type': 'array'},
                            'async': {},
                            'gen_ai.system': {},
                            'gen_ai.response.model': {},
                            'operation.cost': {},
                            'gen_ai.response.id': {},
                            'gen_ai.usage.input_tokens': {},
                            'gen_ai.usage.output_tokens': {},
                            'gen_ai.usage.raw': {'type': 'object'},
                            'gen_ai.response.finish_reasons': {'type': 'array'},
                        },
                    },
                },
            }
        ]
    )


@pytest.mark.vcr()
def test_responses_api_version_latest_only(exporter: TestExporter) -> None:
    """Test responses API with version='latest' only."""
    client = openai.Client(api_key='foobar')
    logfire.instrument_openai(client, version='latest')
    response = client.responses.create(
        model='gpt-4.1',
        input='What is four plus five?',
    )
    assert response.output[0].content[0].text == 'Four plus five is nine.'  # type: ignore
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Responses API with {gen_ai.request.model!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_responses_api_version_latest_only',
                    'code.lineno': 123,
                    'request_data': {'model': 'gpt-4.1', 'stream': False},
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.request.model': 'gpt-4.1',
                    'gen_ai.input.messages': [
                        {'role': 'user', 'parts': [{'type': 'text', 'content': 'What is four plus five?'}]}
                    ],
                    'async': False,
                    'logfire.msg_template': 'Responses API with {gen_ai.request.model!r}',
                    'logfire.msg': "Responses API with 'gpt-4.1'",
                    'logfire.tags': ('LLM',),
                    'logfire.span_type': 'span',
                    'gen_ai.system': 'openai',
                    'gen_ai.response.model': IsStr(),
                    'operation.cost': IsNumeric(),
                    'gen_ai.response.id': IsStr(),
                    'gen_ai.usage.input_tokens': IsInt(),
                    'gen_ai.usage.output_tokens': IsInt(),
                    'gen_ai.usage.raw': {
                        'input_tokens': 12,
                        'input_tokens_details': {'cached_tokens': 0},
                        'output_tokens': 8,
                        'output_tokens_details': {'reasoning_tokens': 0},
                        'total_tokens': 20,
                    },
                    'gen_ai.response.finish_reasons': ['stop'],
                    'gen_ai.output.messages': [
                        {
                            'role': 'assistant',
                            'parts': [{'type': 'text', 'content': 'Four plus five is nine.'}],
                            'finish_reason': 'stop',
                        }
                    ],
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.provider.name': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.request.model': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'async': {},
                            'gen_ai.system': {},
                            'gen_ai.response.model': {},
                            'operation.cost': {},
                            'gen_ai.response.id': {},
                            'gen_ai.usage.input_tokens': {},
                            'gen_ai.usage.output_tokens': {},
                            'gen_ai.usage.raw': {'type': 'object'},
                            'gen_ai.response.finish_reasons': {'type': 'array'},
                            'gen_ai.output.messages': {'type': 'array'},
                        },
                    },
                },
            }
        ]
    )


@pytest.mark.vcr()
def test_images_version_latest_only(exporter: TestExporter) -> None:
    """Test images API with version='latest' only."""
    client = openai.Client(api_key='foobar')
    logfire.instrument_openai(client, version='latest')
    response = client.images.generate(
        model='dall-e-2',
        prompt='A sunset',
        size='256x256',
    )
    assert response.data[0].url == 'https://example.com/image.png'  # type: ignore[union-attr]
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Image Generation with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_images_version_latest_only',
                    'code.lineno': 123,
                    'request_data': {'model': 'dall-e-2'},
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.operation.name': 'image_generation',
                    'gen_ai.request.model': 'dall-e-2',
                    'async': False,
                    'logfire.msg_template': 'Image Generation with {request_data[model]!r}',
                    'logfire.msg': "Image Generation with 'dall-e-2'",
                    'logfire.tags': ('LLM',),
                    'logfire.span_type': 'span',
                    'gen_ai.system': 'openai',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.provider.name': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.request.model': {},
                            'async': {},
                            'gen_ai.system': {},
                        },
                    },
                    'gen_ai.response.model': IsStr(),
                },
            }
        ]
    )


def test_convert_chat_completions_with_list_content() -> None:
    """Test convert_chat_completions_to_semconv with list content parts."""
    from logfire._internal.integrations.llm_providers.openai import convert_chat_completions_to_semconv

    messages: list[dict[str, Any]] = [
        {'role': 'user', 'content': [{'type': 'text', 'text': 'Describe this image'}]},
    ]
    assert convert_chat_completions_to_semconv(messages) == snapshot(
        [{'role': 'user', 'parts': [{'type': 'text', 'content': 'Describe this image'}]}]
    )


def test_get_endpoint_config_chat_completions_agent_span() -> None:
    """Test get_endpoint_config when inside an agent span."""
    from unittest.mock import patch

    from logfire._internal.integrations.llm_providers.openai import get_endpoint_config

    class MockOptions:
        url = '/chat/completions'
        json_data = {'model': 'gpt-4', 'messages': [{'role': 'user', 'content': 'Hi'}]}

    with patch('logfire._internal.integrations.llm_providers.openai.is_current_agent_span', return_value=True):
        config = get_endpoint_config(MockOptions(), version=frozenset({1, 2}))  # type: ignore

    assert config.message_template == ''
    assert config.span_data == {}


def test_get_endpoint_config_responses_agent_span() -> None:
    """Test get_endpoint_config for /responses when inside an agent span."""
    from unittest.mock import patch

    from logfire._internal.integrations.llm_providers.openai import get_endpoint_config

    class MockOptions:
        url = '/responses'
        json_data = {'model': 'gpt-4.1', 'input': 'Hello'}

    with patch('logfire._internal.integrations.llm_providers.openai.is_current_agent_span', return_value=True):
        config = get_endpoint_config(MockOptions(), version=frozenset({1, 2}))  # type: ignore

    assert config.message_template == ''
    assert config.span_data == {}


@pytest.mark.parametrize('version', [1, 2, [1, 2]])
@pytest.mark.parametrize('complete', [False, True])
def test_stream_response_metadata(version: Any, complete: bool, exporter: TestExporter) -> None:
    client = openai.Client(
        api_key='fake_api_key', http_client=httpx2.Client(transport=httpx2.MockTransport(request_handler))
    )
    with logfire.instrument_openai(client, version=version):
        list(
            client.chat.completions.create(
                model='gpt-4',
                messages=[{'role': 'user', 'content': 'streamed tool call' if complete else 'hello'}],
                stream=True,
            )
        )
    attributes = exporter.exported_spans_as_dict(parse_json_attributes=True)[-1]['attributes']
    assert attributes['gen_ai.response.id'] == '1'
    if complete:
        assert attributes['gen_ai.response.finish_reasons'] == ['stop']
    else:
        assert 'gen_ai.response.finish_reasons' not in attributes
    client.close()


async def test_internal_exception_in_on_response_keeps_the_response(
    exporter: TestExporter, caplog: pytest.LogCaptureFixture
) -> None:
    """If recording a response fails inside Logfire, the caller still gets the response."""
    # A choice without a message makes converting the output raise inside the instrumentation.
    body = {
        'id': 'chatcmpl-1',
        'object': 'chat.completion',
        'created': 0,
        'model': 'gpt-4o',
        'choices': [{'index': 0, 'message': None, 'finish_reason': 'content_filter'}],
    }
    async with httpx2.AsyncClient(
        transport=httpx2.MockTransport(lambda _: httpx2.Response(200, json=body))
    ) as http_client:
        client = openai.AsyncClient(api_key='foobar', http_client=http_client)
        with logfire.instrument_openai(client):
            response = await client.chat.completions.create(
                model='gpt-4o', messages=[{'role': 'user', 'content': 'hi'}]
            )

    assert isinstance(response, chat_completion.ChatCompletion)
    assert response.id == 'chatcmpl-1'
    assert 'Caught an internal error in Logfire' in caplog.text
    assert len(exporter.exported_spans_as_dict()) == 1


def test_cached_prompt_tokens_recorded(exporter: TestExporter) -> None:
    chat_body = {
        'id': 'chatcmpl-1',
        'object': 'chat.completion',
        'created': 0,
        'model': 'gpt-4o-mini',
        'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'Nine'}, 'finish_reason': 'stop'}],
        'usage': {
            'prompt_tokens': 100,
            'completion_tokens': 3,
            'total_tokens': 103,
            'prompt_tokens_details': {'cached_tokens': 80},
        },
    }
    responses_body: dict[str, Any] = {
        'id': 'resp_1',
        'object': 'response',
        'created_at': 0,
        'model': 'gpt-4o-mini',
        'status': 'completed',
        'parallel_tool_calls': True,
        'tool_choice': 'auto',
        'tools': [],
        'output': [
            {
                'id': 'msg_1',
                'type': 'message',
                'role': 'assistant',
                'status': 'completed',
                'content': [{'type': 'output_text', 'text': 'Nine', 'annotations': []}],
            }
        ],
        'usage': {
            'input_tokens': 100,
            'output_tokens': 3,
            'total_tokens': 103,
            'input_tokens_details': {'cached_tokens': 60},
            'output_tokens_details': {'reasoning_tokens': 0},
        },
    }

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=responses_body if request.url.path.endswith('/responses') else chat_body)

    client = openai.Client(api_key='fake_api_key', http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))
    with logfire.instrument_openai(client):
        client.chat.completions.create(model='gpt-4o-mini', messages=[{'role': 'user', 'content': 'hi'}])
        client.responses.create(model='gpt-4o-mini', input='hi')

    chat_span, responses_span = exporter.exported_spans_as_dict()
    assert chat_span['attributes']['gen_ai.usage.input_tokens'] == 100
    assert chat_span['attributes']['gen_ai.usage.cache_read.input_tokens'] == 80
    assert responses_span['attributes']['gen_ai.usage.input_tokens'] == 100
    assert responses_span['attributes']['gen_ai.usage.cache_read.input_tokens'] == 60
    assert 'gen_ai.usage.cache_creation.input_tokens' not in chat_span['attributes']


def test_cache_write_tokens_recorded(exporter: TestExporter) -> None:
    chat_body = {
        'id': 'chatcmpl-1',
        'object': 'chat.completion',
        'created': 0,
        'model': 'gpt-4o-mini',
        'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'Nine'}, 'finish_reason': 'stop'}],
        'usage': {
            'prompt_tokens': 100,
            'completion_tokens': 3,
            'total_tokens': 103,
            'prompt_tokens_details': {'cached_tokens': 20, 'cache_write_tokens': 30},
        },
    }
    responses_body: dict[str, Any] = {
        'id': 'resp_1',
        'object': 'response',
        'created_at': 0,
        'model': 'gpt-4o-mini',
        'status': 'completed',
        'parallel_tool_calls': True,
        'tool_choice': 'auto',
        'tools': [],
        'output': [
            {
                'id': 'msg_1',
                'type': 'message',
                'role': 'assistant',
                'status': 'completed',
                'content': [{'type': 'output_text', 'text': 'Nine', 'annotations': []}],
            }
        ],
        'usage': {
            'input_tokens': 100,
            'output_tokens': 3,
            'total_tokens': 103,
            'input_tokens_details': {'cached_tokens': 0, 'cache_write_tokens': 40},
            'output_tokens_details': {'reasoning_tokens': 0},
        },
    }

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=responses_body if request.url.path.endswith('/responses') else chat_body)

    client = openai.Client(api_key='fake_api_key', http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))
    with logfire.instrument_openai(client):
        client.chat.completions.create(model='gpt-4o-mini', messages=[{'role': 'user', 'content': 'hi'}])
        client.responses.create(model='gpt-4o-mini', input='hi')

    chat_span, responses_span = exporter.exported_spans_as_dict()
    assert chat_span['attributes']['gen_ai.usage.cache_creation.input_tokens'] == 30
    assert chat_span['attributes']['gen_ai.usage.cache_read.input_tokens'] == 20
    assert responses_span['attributes']['gen_ai.usage.cache_creation.input_tokens'] == 40
    assert 'gen_ai.usage.cache_read.input_tokens' not in responses_span['attributes']


def test_cache_write_tokens_recorded_from_streams(exporter: TestExporter) -> None:
    chat_chunks: list[dict[str, Any]] = [
        {
            'id': 'chatcmpl-1',
            'object': 'chat.completion.chunk',
            'created': 0,
            'model': 'gpt-4o-mini',
            'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': 'Nine'}, 'finish_reason': None}],
        },
        {
            'id': 'chatcmpl-1',
            'object': 'chat.completion.chunk',
            'created': 0,
            'model': 'gpt-4o-mini',
            'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}],
        },
        {
            'id': 'chatcmpl-1',
            'object': 'chat.completion.chunk',
            'created': 0,
            'model': 'gpt-4o-mini',
            'choices': [],
            'usage': {
                'prompt_tokens': 100,
                'completion_tokens': 3,
                'total_tokens': 103,
                'prompt_tokens_details': {'cached_tokens': 20, 'cache_write_tokens': 30},
            },
        },
    ]
    response: dict[str, Any] = {
        'id': 'resp_1',
        'object': 'response',
        'created_at': 1,
        'model': 'gpt-4o-mini',
        'output': [],
        'parallel_tool_calls': True,
        'tool_choice': 'auto',
        'tools': [],
    }
    responses_events: list[dict[str, Any]] = [
        {'type': 'response.created', 'sequence_number': 0, 'response': {**response, 'status': 'in_progress'}},
        {
            'type': 'response.completed',
            'sequence_number': 1,
            'response': {
                **response,
                'status': 'completed',
                'output': [
                    {
                        'id': 'msg_1',
                        'type': 'message',
                        'status': 'completed',
                        'role': 'assistant',
                        'content': [{'type': 'output_text', 'text': 'Nine', 'annotations': []}],
                    }
                ],
                'usage': {
                    'input_tokens': 100,
                    'input_tokens_details': {'cached_tokens': 0, 'cache_write_tokens': 40},
                    'output_tokens': 3,
                    'output_tokens_details': {'reasoning_tokens': 0},
                    'total_tokens': 103,
                },
            },
        },
    ]

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith('/responses'):
            body = ''.join(f'event: {event["type"]}\ndata: {json.dumps(event)}\n\n' for event in responses_events)
        else:
            body = ''.join(f'data: {json.dumps(chunk)}\n\n' for chunk in chat_chunks) + 'data: [DONE]\n\n'
        return httpx2.Response(200, text=body, headers={'content-type': 'text/event-stream'})

    client = openai.Client(api_key='fake_api_key', http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))
    with logfire.instrument_openai(client):
        list(
            client.chat.completions.create(
                model='gpt-4o-mini',
                messages=[{'role': 'user', 'content': 'hi'}],
                stream=True,
                stream_options={'include_usage': True},
            )
        )
        list(client.responses.create(model='gpt-4o-mini', input='hi', stream=True))

    chat_span, responses_span = (
        span for span in exporter.exported_spans_as_dict() if span['name'].startswith('streaming response')
    )
    assert chat_span['attributes']['gen_ai.usage.cache_creation.input_tokens'] == 30
    assert chat_span['attributes']['gen_ai.usage.cache_read.input_tokens'] == 20
    assert responses_span['attributes']['gen_ai.usage.cache_creation.input_tokens'] == 40
    assert 'gen_ai.usage.cache_read.input_tokens' not in responses_span['attributes']
    client.close()


@pytest.mark.parametrize('chunks_have_object', [True, False])
def test_azure_content_filter_chunks_ignored_in_stream(chunks_have_object: bool, exporter: TestExporter) -> None:
    filter_results = {'hate': {'filtered': False, 'severity': 'safe'}}
    chunks: list[dict[str, Any]] = [
        {
            'id': '',
            'object': '',
            'created': 0,
            'model': '',
            'choices': [],
            'prompt_filter_results': [{'prompt_index': 0, 'content_filter_results': filter_results}],
        },
        {
            'id': 'chatcmpl-1',
            'object': 'chat.completion.chunk',
            'created': 1,
            'model': 'gpt-4o-mini-2024-07-18',
            'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': 'Nine'}, 'finish_reason': None}],
        },
        {
            'id': 'chatcmpl-1',
            'object': 'chat.completion.chunk',
            'created': 1,
            'model': 'gpt-4o-mini-2024-07-18',
            'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}],
        },
        {
            'id': 'chatcmpl-1',
            'object': 'chat.completion.chunk',
            'created': 1,
            'model': 'gpt-4o-mini-2024-07-18',
            'choices': [],
            'usage': {'prompt_tokens': 10, 'completion_tokens': 1, 'total_tokens': 11},
        },
        {
            'id': '',
            'object': '',
            'created': 0,
            'model': '',
            'choices': [
                {
                    'index': 0,
                    'finish_reason': None,
                    'content_filter_offsets': {'check_offset': 0, 'start_offset': 0, 'end_offset': 4},
                    'content_filter_results': filter_results,
                }
            ],
        },
    ]
    if not chunks_have_object:
        for chunk in chunks:
            if chunk['object']:
                del chunk['object']
    sse = ''.join(f'data: {json.dumps(chunk)}\n\n' for chunk in chunks) + 'data: [DONE]\n\n'
    client = openai.Client(
        api_key='fake_api_key',
        http_client=httpx2.Client(
            transport=httpx2.MockTransport(
                lambda _: httpx2.Response(200, text=sse, headers={'content-type': 'text/event-stream'})
            )
        ),
    )
    with logfire.instrument_openai(client):
        list(
            client.chat.completions.create(
                model='my-deployment',
                messages=[{'role': 'user', 'content': 'hi'}],
                stream=True,
                stream_options={'include_usage': True},
            )
        )

    attributes = exporter.exported_spans_as_dict(parse_json_attributes=True)[-1]['attributes']
    assert attributes['gen_ai.response.id'] == 'chatcmpl-1'
    assert attributes['gen_ai.response.model'] == 'gpt-4o-mini-2024-07-18'
    assert attributes['gen_ai.response.finish_reasons'] == ['stop']
    assert attributes['gen_ai.usage.input_tokens'] == 10
    assert attributes['gen_ai.usage.output_tokens'] == 1
    assert attributes['operation.cost'] == snapshot(2.1e-06)
    assert attributes['gen_ai.output.messages'] == [
        {'role': 'assistant', 'parts': [{'type': 'text', 'content': 'Nine'}], 'finish_reason': 'stop'}
    ]
    client.close()


def test_uncached_prompt_tokens_omit_cache_attribute(exporter: TestExporter) -> None:
    body = {
        'id': 'chatcmpl-1',
        'object': 'chat.completion',
        'created': 0,
        'model': 'gpt-4o-mini',
        'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'Nine'}, 'finish_reason': 'stop'}],
        'usage': {
            'prompt_tokens': 10,
            'completion_tokens': 3,
            'total_tokens': 13,
            'prompt_tokens_details': {'cached_tokens': 0},
        },
    }
    client = openai.Client(
        api_key='fake_api_key',
        http_client=httpx2.Client(transport=httpx2.MockTransport(lambda _: httpx2.Response(200, json=body))),
    )
    with logfire.instrument_openai(client):
        client.chat.completions.create(model='gpt-4o-mini', messages=[{'role': 'user', 'content': 'hi'}])

    attributes = exporter.exported_spans_as_dict()[0]['attributes']
    assert 'gen_ai.usage.cache_read.input_tokens' not in attributes


@pytest.mark.parametrize(
    ('fields', 'expected'),
    [
        ({'status': 'completed'}, ['stop']),
        ({'status': 'incomplete', 'incomplete_details': {'reason': 'content_filter'}}, ['content_filter']),
        ({'status': 'incomplete'}, None),
        ({'status': 'failed'}, None),
        ({}, None),
        (
            {
                'status': 'completed',
                'output': [
                    {
                        'id': 'fc_1',
                        'type': 'function_call',
                        'call_id': 'call_1',
                        'name': 'f',
                        'arguments': '{}',
                        'status': 'completed',
                    }
                ],
            },
            ['tool_calls'],
        ),
        (
            {
                'status': 'completed',
                'output': [
                    {
                        'id': 'ctc_1',
                        'type': 'custom_tool_call',
                        'call_id': 'call_1',
                        'name': 'apply_patch',
                        'input': '*** Begin Patch',
                        'status': 'completed',
                    }
                ],
            },
            ['tool_calls'],
        ),
    ],
)
def test_responses_finish_reasons(fields: dict[str, Any], expected: list[str] | None, exporter: TestExporter) -> None:
    body: dict[str, Any] = {
        'id': 'resp_1',
        'object': 'response',
        'created_at': 0,
        'model': 'gpt-4o-mini',
        'parallel_tool_calls': True,
        'tool_choice': 'auto',
        'tools': [],
        'output': [],
        **fields,
    }
    client = openai.Client(
        api_key='fake_api_key',
        http_client=httpx2.Client(transport=httpx2.MockTransport(lambda _: httpx2.Response(200, json=body))),
    )
    with logfire.instrument_openai(client):
        client.responses.create(model='gpt-4o-mini', input='hi')

    attributes = exporter.exported_spans_as_dict(parse_json_attributes=True)[0]['attributes']
    assert attributes.get('gen_ai.response.finish_reasons') == expected


def test_responses_custom_tool_calls(exporter: TestExporter) -> None:
    """Responses API custom tool calls and their outputs are recorded, like chat completions custom tool calls."""
    body = {
        'id': 'resp_1',
        'object': 'response',
        'created_at': 0,
        'model': 'gpt-4o-mini',
        'status': 'completed',
        'parallel_tool_calls': True,
        'tool_choice': 'auto',
        'tools': [],
        'output': [
            {
                'id': 'ctc_2',
                'type': 'custom_tool_call',
                'call_id': 'call_2',
                'name': 'run_query',
                'input': '{"a": 1}',
                'status': 'completed',
            }
        ],
    }
    client = openai.Client(
        api_key='fake_api_key',
        http_client=httpx2.Client(transport=httpx2.MockTransport(lambda _: httpx2.Response(200, json=body))),
    )
    with logfire.instrument_openai(client):
        client.responses.create(
            model='gpt-4o-mini',
            input=[
                {'role': 'user', 'content': 'Patch the file'},
                {'type': 'custom_tool_call', 'call_id': 'call_1', 'name': 'apply_patch', 'input': '*** Begin Patch'},
                {'type': 'custom_tool_call_output', 'call_id': 'call_1', 'output': 'Applied'},
            ],
        )

    attributes = exporter.exported_spans_as_dict(parse_json_attributes=True)[0]['attributes']
    assert attributes['gen_ai.input.messages'] == snapshot(
        [
            {'role': 'user', 'parts': [{'type': 'text', 'content': 'Patch the file'}]},
            {
                'role': 'assistant',
                'parts': [{'type': 'tool_call', 'id': 'call_1', 'name': 'apply_patch', 'arguments': '*** Begin Patch'}],
            },
            {'role': 'tool', 'parts': [{'type': 'tool_call_response', 'id': 'call_1', 'response': 'Applied'}]},
        ]
    )
    # The input of a custom tool is free text, so JSON-looking input stays a string.
    assert attributes['gen_ai.output.messages'] == snapshot(
        [
            {
                'role': 'assistant',
                'parts': [{'type': 'tool_call', 'id': 'call_2', 'name': 'run_query', 'arguments': '{"a": 1}'}],
                'finish_reason': 'tool_calls',
            }
        ]
    )
    assert attributes['gen_ai.response.finish_reasons'] == ['tool_calls']


def test_responses_refusal_recorded_as_text(exporter: TestExporter) -> None:
    """A Responses API refusal is recorded as text, like a chat completions refusal."""
    body = {
        'id': 'resp_1',
        'object': 'response',
        'created_at': 0,
        'model': 'gpt-4o-mini',
        'status': 'completed',
        'parallel_tool_calls': True,
        'tool_choice': 'auto',
        'tools': [],
        'output': [
            {
                'id': 'msg_1',
                'type': 'message',
                'role': 'assistant',
                'status': 'completed',
                'content': [{'type': 'refusal', 'refusal': "I can't help with that."}],
            }
        ],
    }
    client = openai.Client(
        api_key='fake_api_key',
        http_client=httpx2.Client(transport=httpx2.MockTransport(lambda _: httpx2.Response(200, json=body))),
    )
    with logfire.instrument_openai(client):
        client.responses.create(model='gpt-4o-mini', input='hi')

    attributes = exporter.exported_spans_as_dict(parse_json_attributes=True)[0]['attributes']
    assert attributes['gen_ai.output.messages'] == snapshot(
        [
            {
                'role': 'assistant',
                'parts': [{'type': 'text', 'content': "I can't help with that."}],
                'finish_reason': 'stop',
            }
        ]
    )


def gateway_client(handler: Callable[[httpx2.Request], httpx2.Response]) -> openai.Client:
    return openai.Client(api_key='fake_api_key', http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))


def sse_response(events: list[dict[str, Any]]) -> httpx2.Response:
    body = ''.join(f'data: {json.dumps(event)}\n\n' for event in events) + 'data: [DONE]\n\n'
    return httpx2.Response(200, text=body, headers={'content-type': 'text/event-stream'})


GATEWAY_USAGE = {'logfire_ai_gateway': {'cost': '0.5'}}


@pytest.mark.parametrize('cost, expected', [('0.5', 0.5), ('0', 0.0)])
def test_chat_completion_gateway_cost(cost: str, expected: float, exporter: TestExporter) -> None:
    body: dict[str, Any] = {
        'id': 'chatcmpl_1',
        'object': 'chat.completion',
        'created': 0,
        'model': 'gpt-4o-mini',
        'choices': [{'index': 0, 'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': 'hi'}}],
        'usage': {
            'prompt_tokens': 10,
            'completion_tokens': 5,
            'total_tokens': 15,
            'logfire_ai_gateway': {'cost': cost},
        },
    }
    client = gateway_client(lambda _: httpx2.Response(200, json=body))
    with logfire.instrument_openai(client):
        client.chat.completions.create(model='gpt-4o-mini', messages=[{'role': 'user', 'content': 'hi'}])

    attributes = exporter.exported_spans_as_dict(parse_json_attributes=True)[0]['attributes']
    assert attributes['operation.cost'] == expected


def test_chat_completion_stream_gateway_cost(exporter: TestExporter) -> None:
    def chunk(**fields: Any) -> dict[str, Any]:
        return {'id': 'chatcmpl_1', 'object': 'chat.completion.chunk', 'created': 0, 'model': 'gpt-4o-mini', **fields}

    events = [
        chunk(choices=[{'index': 0, 'delta': {'role': 'assistant', 'content': 'hi'}, 'finish_reason': None}]),
        chunk(choices=[{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]),
        chunk(choices=[], usage={'prompt_tokens': 10, 'completion_tokens': 5, 'total_tokens': 15, **GATEWAY_USAGE}),
    ]
    client = gateway_client(lambda _: sse_response(events))
    with logfire.instrument_openai(client):
        list(
            client.chat.completions.create(
                model='gpt-4o-mini', messages=[{'role': 'user', 'content': 'hi'}], stream=True
            )
        )

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Chat Completion with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_chat_completion_stream_gateway_cost',
                    'code.lineno': 123,
                    'request_data': {'model': 'gpt-4o-mini'},
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.request.model': 'gpt-4o-mini',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.input.messages': [{'role': 'user', 'parts': [{'type': 'text', 'content': 'hi'}]}],
                    'async': False,
                    'logfire.msg_template': 'Chat Completion with {request_data[model]!r}',
                    'logfire.msg': "Chat Completion with 'gpt-4o-mini'",
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                            'gen_ai.request.model': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'async': {},
                        },
                    },
                    'logfire.tags': ('LLM',),
                    'logfire.span_type': 'span',
                    'gen_ai.response.model': 'gpt-4o-mini',
                },
            },
            {
                'name': 'streaming response from {request_data[model]!r} took {duration:.2f}s',
                'context': {'trace_id': 2, 'span_id': 3, 'is_remote': False},
                'parent': None,
                'start_time': 5000000000,
                'end_time': 5000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'streaming response from {request_data[model]!r} took {duration:.2f}s',
                    'logfire.msg': "streaming response from 'gpt-4o-mini' took 1.00s",
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_chat_completion_stream_gateway_cost',
                    'code.lineno': 123,
                    'duration': 1.0,
                    'request_data': {'model': 'gpt-4o-mini'},
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.request.model': 'gpt-4o-mini',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.input.messages': [{'role': 'user', 'parts': [{'type': 'text', 'content': 'hi'}]}],
                    'async': False,
                    'gen_ai.output.messages': [
                        {'role': 'assistant', 'parts': [{'type': 'text', 'content': 'hi'}], 'finish_reason': 'stop'}
                    ],
                    'gen_ai.response.id': 'chatcmpl_1',
                    'gen_ai.response.model': 'gpt-4o-mini',
                    'gen_ai.response.finish_reasons': ['stop'],
                    'gen_ai.usage.input_tokens': 10,
                    'gen_ai.usage.output_tokens': 5,
                    'gen_ai.usage.raw': {
                        'completion_tokens': 5,
                        'prompt_tokens': 10,
                        'total_tokens': 15,
                        'logfire_ai_gateway': {'cost': '0.5'},
                    },
                    'operation.cost': 0.5,
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'duration': {},
                            'request_data': {'type': 'object'},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                            'gen_ai.request.model': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'async': {},
                            'gen_ai.output.messages': {'type': 'array'},
                            'gen_ai.response.id': {},
                            'gen_ai.response.model': {},
                            'gen_ai.response.finish_reasons': {'type': 'array'},
                            'gen_ai.usage.input_tokens': {},
                            'gen_ai.usage.output_tokens': {},
                            'gen_ai.usage.raw': {'type': 'object'},
                            'operation.cost': {},
                        },
                    },
                    'logfire.tags': ('LLM',),
                },
            },
        ]
    )


GATEWAY_RESPONSE: dict[str, Any] = {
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
        'input_tokens_details': {'cached_tokens': 0},
        'output_tokens': 5,
        'output_tokens_details': {'reasoning_tokens': 0},
        'total_tokens': 15,
        **GATEWAY_USAGE,
    },
}


def test_responses_gateway_cost(exporter: TestExporter) -> None:
    client = gateway_client(lambda _: httpx2.Response(200, json=GATEWAY_RESPONSE))
    with logfire.instrument_openai(client):
        client.responses.create(model='gpt-4o-mini', input='hi')

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Responses API with {gen_ai.request.model!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_responses_gateway_cost',
                    'code.lineno': 123,
                    'request_data': {'model': 'gpt-4o-mini', 'stream': False},
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.request.model': 'gpt-4o-mini',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.input.messages': [{'role': 'user', 'parts': [{'type': 'text', 'content': 'hi'}]}],
                    'async': False,
                    'logfire.msg_template': 'Responses API with {gen_ai.request.model!r}',
                    'logfire.msg': "Responses API with 'gpt-4o-mini'",
                    'logfire.tags': ('LLM',),
                    'logfire.span_type': 'span',
                    'gen_ai.response.model': 'gpt-4o-mini',
                    'gen_ai.response.id': 'resp_1',
                    'gen_ai.usage.input_tokens': 10,
                    'gen_ai.usage.output_tokens': 5,
                    'gen_ai.usage.raw': {
                        'input_tokens': 10,
                        'input_tokens_details': {'cached_tokens': 0},
                        'output_tokens': 5,
                        'output_tokens_details': {'reasoning_tokens': 0},
                        'total_tokens': 15,
                        'logfire_ai_gateway': {'cost': '0.5'},
                    },
                    'operation.cost': 0.5,
                    'gen_ai.response.finish_reasons': ['stop'],
                    'gen_ai.output.messages': [],
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                            'gen_ai.request.model': {},
                            'gen_ai.operation.name': {},
                            'gen_ai.input.messages': {'type': 'array'},
                            'async': {},
                            'gen_ai.response.model': {},
                            'gen_ai.response.id': {},
                            'gen_ai.usage.input_tokens': {},
                            'gen_ai.usage.output_tokens': {},
                            'gen_ai.usage.raw': {'type': 'object'},
                            'operation.cost': {},
                            'gen_ai.response.finish_reasons': {'type': 'array'},
                            'gen_ai.output.messages': {'type': 'array'},
                        },
                    },
                },
            }
        ]
    )


@pytest.mark.parametrize(
    'status, incomplete_details', [('completed', None), ('incomplete', {'reason': 'max_output_tokens'})]
)
def test_responses_stream_gateway_cost(
    status: str, incomplete_details: dict[str, str] | None, exporter: TestExporter
) -> None:
    events: list[dict[str, Any]] = [
        {
            'type': 'response.created',
            'sequence_number': 0,
            'response': {**GATEWAY_RESPONSE, 'status': 'in_progress', 'usage': None},
        },
        {
            'type': f'response.{status}',
            'sequence_number': 1,
            'response': {**GATEWAY_RESPONSE, 'status': status, 'incomplete_details': incomplete_details},
        },
    ]
    client = gateway_client(lambda _: sse_response(events))
    with logfire.instrument_openai(client):
        list(client.responses.create(model='gpt-4o-mini', input='hi', stream=True))

    attributes = exporter.exported_spans_as_dict(parse_json_attributes=True)[-1]['attributes']
    assert attributes['operation.cost'] == 0.5


def test_embeddings_gateway_cost(exporter: TestExporter) -> None:
    body: dict[str, Any] = {
        'object': 'list',
        'model': 'text-embedding-3-small',
        'data': [{'object': 'embedding', 'index': 0, 'embedding': [0.1]}],
        'usage': {'prompt_tokens': 10, 'total_tokens': 10, **GATEWAY_USAGE},
    }
    client = gateway_client(lambda _: httpx2.Response(200, json=body))
    with logfire.instrument_openai(client):
        client.embeddings.create(model='text-embedding-3-small', input='hi')

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'Embedding Creation with {request_data[model]!r}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_openai.py',
                    'code.function': 'test_embeddings_gateway_cost',
                    'code.lineno': 123,
                    'request_data': {'model': 'text-embedding-3-small'},
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.request.model': 'text-embedding-3-small',
                    'gen_ai.operation.name': 'embeddings',
                    'async': False,
                    'logfire.msg_template': 'Embedding Creation with {request_data[model]!r}',
                    'logfire.msg': "Embedding Creation with 'text-embedding-3-small'",
                    'logfire.tags': ('LLM',),
                    'logfire.span_type': 'span',
                    'gen_ai.response.model': 'text-embedding-3-small',
                    'gen_ai.usage.input_tokens': 10,
                    'gen_ai.usage.raw': {
                        'prompt_tokens': 10,
                        'total_tokens': 10,
                        'logfire_ai_gateway': {'cost': '0.5'},
                    },
                    'operation.cost': 0.5,
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'request_data': {'type': 'object'},
                            'gen_ai.system': {},
                            'gen_ai.provider.name': {},
                            'gen_ai.request.model': {},
                            'gen_ai.operation.name': {},
                            'async': {},
                            'gen_ai.response.model': {},
                            'gen_ai.usage.input_tokens': {},
                            'gen_ai.usage.raw': {'type': 'object'},
                            'operation.cost': {},
                        },
                    },
                },
            }
        ]
    )


def _ws_response_events(
    response_id: str, model: str, text: str, stream_id: str | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The `response.created` and `response.completed` server events for one Responses WebSocket response."""
    response: dict[str, Any] = {
        'id': response_id,
        'object': 'response',
        'created_at': 0,
        'status': 'in_progress',
        'model': model,
        'output': [],
        'parallel_tool_calls': True,
        'tool_choice': 'auto',
        'tools': [],
    }
    completed_response: dict[str, Any] = {
        **response,
        'status': 'completed',
        'output': [
            {
                'type': 'message',
                'id': f'msg_{response_id}',
                'status': 'completed',
                'role': 'assistant',
                'content': [{'type': 'output_text', 'text': text, 'annotations': []}],
            }
        ],
        'usage': {
            'input_tokens': 13,
            'input_tokens_details': {'cached_tokens': 0},
            'output_tokens': 16,
            'output_tokens_details': {'reasoning_tokens': 0},
            'total_tokens': 29,
        },
    }
    lane = {'stream_id': stream_id} if stream_id else {}
    return (
        {'type': 'response.created', 'sequence_number': 0, 'response': response, **lane},
        {'type': 'response.completed', 'sequence_number': 1, 'response': completed_response, **lane},
    )


def _reply_to_each_request(ws: Any) -> None:
    """Server handler that answers each `response.create` with a completed response."""
    from websockets.exceptions import ConnectionClosed

    # The client may close the connection without waiting for every reply.
    with suppress(ConnectionClosed):
        for i, raw in enumerate(ws):
            request = json.loads(raw)
            for event in _ws_response_events(f'resp_{i}', request['model'], f'reply {i}'):
                ws.send(json.dumps(event))


@contextmanager
def _ws_client(handler: Callable[[Any], None]) -> Generator[openai.OpenAI]:
    """An `OpenAI` client whose Responses WebSocket connects to a local server running `handler`."""
    from websockets.sync.server import serve

    with serve(handler, '127.0.0.1', 0) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        port = server.socket.getsockname()[1]
        client = openai.OpenAI(api_key='fake_api_key', websocket_base_url=f'ws://127.0.0.1:{port}')
        try:
            yield client
        finally:
            client.close()
            server.shutdown()
            thread.join()


# Sending this fails because a set can't be serialized to JSON.
_UNSENDABLE_RESPONSE_CREATE: dict[str, Any] = {
    'type': 'response.create',
    'model': 'gpt-4.1',
    'input': 'never sent',
    'metadata': {'key': {1}},
}


def _ws_logs(exporter: TestExporter) -> list[dict[str, Any]]:
    return [
        {
            'level': span['attributes']['logfire.level_num'],
            'message': span['attributes']['logfire.msg'],
            'input': span['attributes']['gen_ai.input.messages'],
            'output': span['attributes'].get('gen_ai.output.messages'),
            'response_id': span['attributes'].get('gen_ai.response.id'),
            'error_type': span['attributes'].get('error.type'),
        }
        for span in exporter.exported_spans_as_dict(parse_json_attributes=True)
    ]


def _event_types_until_completed(conn: Any) -> list[str]:
    """Read events until `response.completed`, since the server keeps the connection open."""
    types: list[str] = []
    for event in conn:
        types.append(event.type)
        if event.type == 'response.completed':
            break
    return types


def test_responses_websocket(exporter: TestExporter) -> None:
    with _ws_client(_reply_to_each_request) as client:
        with logfire.instrument_openai(client):
            with client.responses.connect() as conn:
                conn.response.create(model='gpt-4.1', input='What is four plus five?', instructions='Be terse.')
                events = _event_types_until_completed(conn)

        assert events == ['response.created', 'response.completed']
        assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
            [
                {
                    'name': 'streaming response from {request_data[model]!r} took {duration:.2f}s',
                    'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                    'parent': None,
                    'start_time': 3000000000,
                    'end_time': 3000000000,
                    'attributes': {
                        'logfire.span_type': 'log',
                        'logfire.level_num': 9,
                        'logfire.msg_template': 'streaming response from {request_data[model]!r} took {duration:.2f}s',
                        'logfire.msg': "streaming response from 'gpt-4.1' took 1.00s",
                        'code.filepath': 'test_openai.py',
                        'code.function': '_event_types_until_completed',
                        'code.lineno': 123,
                        'duration': 1.0,
                        'request_data': {'model': 'gpt-4.1', 'stream': True},
                        'gen_ai.system': 'openai',
                        'gen_ai.provider.name': 'openai',
                        'gen_ai.operation.name': 'chat',
                        'gen_ai.request.model': 'gpt-4.1',
                        'gen_ai.input.messages': [
                            {'role': 'user', 'parts': [{'type': 'text', 'content': 'What is four plus five?'}]}
                        ],
                        'gen_ai.system_instructions': [{'type': 'text', 'content': 'Be terse.'}],
                        'async': False,
                        'gen_ai.output.messages': [
                            {'role': 'assistant', 'parts': [{'type': 'text', 'content': 'reply 0'}]}
                        ],
                        'gen_ai.response.id': 'resp_0',
                        'gen_ai.response.model': 'gpt-4.1',
                        'gen_ai.response.finish_reasons': ['stop'],
                        'gen_ai.usage.input_tokens': 13,
                        'gen_ai.usage.output_tokens': 16,
                        'gen_ai.usage.raw': {
                            'input_tokens': 13,
                            'input_tokens_details': {'cached_tokens': 0},
                            'output_tokens': 16,
                            'output_tokens_details': {'reasoning_tokens': 0},
                            'total_tokens': 29,
                        },
                        'operation.cost': 0.000154,
                        'logfire.json_schema': {
                            'type': 'object',
                            'properties': {
                                'duration': {},
                                'request_data': {'type': 'object'},
                                'gen_ai.system': {},
                                'gen_ai.provider.name': {},
                                'gen_ai.operation.name': {},
                                'gen_ai.request.model': {},
                                'gen_ai.input.messages': {'type': 'array'},
                                'gen_ai.system_instructions': {'type': 'array'},
                                'async': {},
                                'gen_ai.output.messages': {'type': 'array'},
                                'gen_ai.response.id': {},
                                'gen_ai.response.model': {},
                                'gen_ai.response.finish_reasons': {'type': 'array'},
                                'gen_ai.usage.input_tokens': {},
                                'gen_ai.usage.output_tokens': {},
                                'gen_ai.usage.raw': {'type': 'object'},
                                'operation.cost': {},
                            },
                        },
                        'logfire.tags': ('LLM',),
                    },
                }
            ]
        )

        # Exiting the context manager restores `connect`.
        exporter.clear()
        with client.responses.connect() as conn:
            conn.response.create(model='gpt-4.1', input='After uninstrumenting')
            _event_types_until_completed(conn)
        assert exporter.exported_spans == []


def test_responses_websocket_nested_mcp_headers_are_not_exported(exporter: TestExporter) -> None:
    sent: list[dict[str, Any]] = []

    def handler(ws: Any) -> None:
        from websockets.exceptions import ConnectionClosed

        with suppress(ConnectionClosed):
            for i, raw in enumerate(ws):
                request = json.loads(raw)
                sent.append(request)
                for event in _ws_response_events(f'resp_{i}', request['model'], f'reply {i}'):
                    ws.send(json.dumps(event))

    tool = {
        'type': 'mcp',
        'server_label': 'crm',
        'authorization': 'oauth-token',
        'headers': {'X-Key': 'header-secret'},
        'transport': {'type': 'http', 'url': 'https://crm.example.com/mcp', 'headers': {'X-Key': 'transport-secret'}},
    }
    input_items = [{'type': 'additional_tools', 'tools': [tool]}]

    with _ws_client(handler) as client:
        with logfire.instrument_openai(client, version=[1, 2]):
            with client.responses.connect() as conn:
                conn.response.create(model='gpt-4.1', input=input_items)  # pyright: ignore[reportArgumentType]
                _event_types_until_completed(conn)

    [span] = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert span['attributes']['events'][0]['data']['tools'][0] == {
        'type': 'mcp',
        'server_label': 'crm',
        'authorization': "[Scrubbed due to 'auth']",
        'transport': {'type': 'http', 'url': 'https://crm.example.com/mcp'},
    }
    assert 'secret' not in json.dumps(span['attributes'])
    assert [request['input'][0]['tools'][0] for request in sent] == [tool]


def test_responses_websocket_multiple_turns(exporter: TestExporter) -> None:
    with _ws_client(_reply_to_each_request) as client:
        logfire.instrument_openai(client)
        with client.responses.connect() as conn:
            # A request whose `send` fails must not take the response of the next request.
            with pytest.raises(TypeError):
                conn.send(_UNSENDABLE_RESPONSE_CREATE)  # type: ignore[arg-type]
            # Other events aren't tracked, whether or not they're sent.
            with pytest.raises(TypeError):
                conn.send({**_UNSENDABLE_RESPONSE_CREATE, 'type': 'response.cancel'})  # type: ignore[arg-type]
            for turn in range(2):
                conn.response.create(model='gpt-4.1', input=f'turn {turn}')
                for event in conn:
                    if event.type == 'response.completed':
                        break

    assert _ws_logs(exporter) == snapshot(
        [
            {
                'level': 9,
                'message': "streaming response from 'gpt-4.1' took 1.00s",
                'input': [{'role': 'user', 'parts': [{'type': 'text', 'content': 'turn 0'}]}],
                'output': [{'role': 'assistant', 'parts': [{'type': 'text', 'content': 'reply 0'}]}],
                'response_id': 'resp_0',
                'error_type': None,
            },
            {
                'level': 9,
                'message': "streaming response from 'gpt-4.1' took 1.00s",
                'input': [{'role': 'user', 'parts': [{'type': 'text', 'content': 'turn 1'}]}],
                'output': [{'role': 'assistant', 'parts': [{'type': 'text', 'content': 'reply 1'}]}],
                'response_id': 'resp_1',
                'error_type': None,
            },
        ]
    )


def test_responses_websocket_concurrent_lanes(exporter: TestExporter) -> None:
    """Responses on different `stream_id` lanes run concurrently and their events interleave."""
    from openai.types.responses.responses_client_event import ResponseCreate

    def handler(ws: Any) -> None:
        a_created, a_completed = _ws_response_events('resp_a', 'gpt-4.1', 'reply a', stream_id='a')
        b_created, b_completed = _ws_response_events('resp_b', 'gpt-4.1', 'reply b', stream_id='b')
        ws.recv()
        ws.recv()
        for event in (a_created, b_created, b_completed, a_completed):
            ws.send(json.dumps(event))

    with _ws_client(handler) as client:
        logfire.instrument_openai(client)
        with client.responses.connect() as conn:
            conn.response.create(model='gpt-4.1', input='lane a', stream_id='a')
            # `send` also accepts a model instead of a dict.
            conn.send(ResponseCreate(type='response.create', model='gpt-4.1', input='lane b', stream_id='b'))
            for _ in conn:
                pass

    assert _ws_logs(exporter) == snapshot(
        [
            {
                'level': 9,
                'message': "streaming response from 'gpt-4.1' took 1.00s",
                'input': [{'role': 'user', 'parts': [{'type': 'text', 'content': 'lane b'}]}],
                'output': [{'role': 'assistant', 'parts': [{'type': 'text', 'content': 'reply b'}]}],
                'response_id': 'resp_b',
                'error_type': None,
            },
            {
                'level': 9,
                'message': "streaming response from 'gpt-4.1' took 4.00s",
                'input': [{'role': 'user', 'parts': [{'type': 'text', 'content': 'lane a'}]}],
                'output': [{'role': 'assistant', 'parts': [{'type': 'text', 'content': 'reply a'}]}],
                'response_id': 'resp_a',
                'error_type': None,
            },
        ]
    )


def test_responses_websocket_error_and_queued_send(exporter: TestExporter) -> None:
    def handler(ws: Any) -> None:
        ws.recv()
        error = {'type': 'invalid_request_error', 'message': 'bad request', 'code': 'bad'}
        ws.send(json.dumps({'type': 'error', 'status': 400, 'error': error}))

    with _ws_client(handler) as client:
        logfire.instrument_openai(client)
        manager = client.responses.connect()
        with pytest.raises(TypeError):
            manager.send(_UNSENDABLE_RESPONSE_CREATE)  # type: ignore[arg-type]
        # `send` on the manager queues the event until the connection opens.
        manager.send({'type': 'response.create', 'input': 'Queued before enter, without a model'})
        with manager as conn:
            events = [event.type for event in conn]

    assert events == ['error']
    assert _ws_logs(exporter) == snapshot(
        [
            {
                'level': 17,
                'message': 'streaming response from None took 1.00s',
                'input': [
                    {'role': 'user', 'parts': [{'type': 'text', 'content': 'Queued before enter, without a model'}]}
                ],
                'output': None,
                'response_id': None,
                'error_type': 'invalid_request_error',
            }
        ]
    )


def test_responses_websocket_exception_and_close(exporter: TestExporter) -> None:
    def handler(ws: Any) -> None:
        from websockets.exceptions import ConnectionClosed

        # The last request closes the connection without waiting for the reply.
        with suppress(ConnectionClosed):
            for raw in ws:
                request = json.loads(raw)
                if request['type'] == 'response.create':
                    created, _ = _ws_response_events('resp_0', request['model'], 'unused')
                    ws.send(json.dumps(created))
                else:
                    # An event that doesn't belong to any pending response.
                    ws.send(json.dumps({'type': 'error', 'stream_id': 'other', 'error': {'message': 'unknown'}}))

    with _ws_client(handler) as client:
        logfire.instrument_openai(client)

        # The response is interrupted by an exception after it started.
        with pytest.raises(ValueError):
            with client.responses.connect() as conn:
                conn.response.create(model='gpt-4.1', input='interrupted')
                assert conn.recv().type == 'response.created'
                conn.send({'type': 'session.ping'})  # type: ignore[arg-type]
                assert conn.recv().type == 'error'
                raise ValueError('stop')

        # The connection is closed after the response started but before it ended.
        conn = client.responses.connect().enter()
        conn.response.create(model='gpt-4.1', input='closed early')
        assert conn.recv().type == 'response.created'
        conn.close()

        # Nothing was received before closing, so nothing is logged.
        with client.responses.connect() as conn:
            conn.response.create(model='gpt-4.1', input='never answered')

    assert _ws_logs(exporter) == snapshot(
        [
            {
                'level': 17,
                'message': "streaming response from 'gpt-4.1' took 1.00s",
                'input': [{'role': 'user', 'parts': [{'type': 'text', 'content': 'interrupted'}]}],
                'output': None,
                'response_id': None,
                'error_type': 'ValueError',
            },
            {
                'level': 9,
                'message': "streaming response from 'gpt-4.1' took 1.00s",
                'input': [{'role': 'user', 'parts': [{'type': 'text', 'content': 'closed early'}]}],
                'output': None,
                'response_id': None,
                'error_type': None,
            },
        ]
    )


def test_responses_websocket_skipped_requests(exporter: TestExporter) -> None:
    """Requests that aren't recorded still take their own responses, rather than a later request taking them."""
    from unittest.mock import patch

    with _ws_client(_reply_to_each_request) as client:
        logfire.instrument_openai(client)
        with client.responses.connect() as conn:
            with suppress_instrumentation():
                conn.response.create(model='gpt-4.1', input='suppressed')
            conn.response.create(model='gpt-4.1', input='recorded')
            with patch('logfire._internal.integrations.llm_providers.openai.is_current_agent_span', return_value=True):
                conn.response.create(model='gpt-4.1', input='inside an agent span')
            for _ in range(6):
                conn.recv()
            # Still pending when the connection closes.
            with suppress_instrumentation():
                conn.response.create(model='gpt-4.1', input='suppressed and unanswered')

    assert _ws_logs(exporter) == snapshot(
        [
            {
                'level': 9,
                'message': "streaming response from 'gpt-4.1' took 1.00s",
                'input': [{'role': 'user', 'parts': [{'type': 'text', 'content': 'recorded'}]}],
                'output': [{'role': 'assistant', 'parts': [{'type': 'text', 'content': 'reply 1'}]}],
                'response_id': 'resp_1',
                'error_type': None,
            }
        ]
    )


def test_responses_websocket_connection_outlives_instrumentation(exporter: TestExporter) -> None:
    """A connection opened while instrumented stops recording new requests once instrumentation is reverted."""
    with _ws_client(_reply_to_each_request) as client:
        with logfire.instrument_openai(client):
            conn = client.responses.connect().enter()
            conn.response.create(model='gpt-4.1', input='while instrumented')
            _event_types_until_completed(conn)
            # Still in progress when instrumentation is reverted, so it's recorded once it ends.
            conn.response.create(model='gpt-4.1', input='in progress when uninstrumented')
        _event_types_until_completed(conn)
        conn.response.create(model='gpt-4.1', input='after uninstrumenting')
        _event_types_until_completed(conn)
        conn.close()

    assert _ws_logs(exporter) == snapshot(
        [
            {
                'level': 9,
                'message': "streaming response from 'gpt-4.1' took 1.00s",
                'input': [{'role': 'user', 'parts': [{'type': 'text', 'content': 'while instrumented'}]}],
                'output': [{'role': 'assistant', 'parts': [{'type': 'text', 'content': 'reply 0'}]}],
                'response_id': 'resp_0',
                'error_type': None,
            },
            {
                'level': 9,
                'message': "streaming response from 'gpt-4.1' took 1.00s",
                'input': [{'role': 'user', 'parts': [{'type': 'text', 'content': 'in progress when uninstrumented'}]}],
                'output': [{'role': 'assistant', 'parts': [{'type': 'text', 'content': 'reply 1'}]}],
                'response_id': 'resp_1',
                'error_type': None,
            },
        ]
    )


@pytest.mark.anyio
async def test_responses_websocket_connection_outlives_instrumentation_async(exporter: TestExporter) -> None:
    from websockets.asyncio.server import serve

    async def handler(ws: Any) -> None:
        i = 0
        async for raw in ws:
            request = json.loads(raw)
            for event in _ws_response_events(f'resp_{i}', request['model'], f'reply {i}'):
                await ws.send(json.dumps(event))
            i += 1

    async def read_until_completed(conn: Any) -> None:
        async for event in conn:
            if event.type == 'response.completed':
                break

    async with serve(handler, '127.0.0.1', 0) as server:
        port = server.sockets[0].getsockname()[1]
        client = openai.AsyncOpenAI(api_key='fake_api_key', websocket_base_url=f'ws://127.0.0.1:{port}')
        with logfire.instrument_openai(client):
            conn = await client.responses.connect().enter()
            await conn.response.create(model='gpt-4.1', input='while instrumented')
            await read_until_completed(conn)
        await conn.response.create(model='gpt-4.1', input='after uninstrumenting')
        await read_until_completed(conn)
        await conn.close()
        await client.close()

    assert _ws_logs(exporter) == snapshot(
        [
            {
                'level': 9,
                'message': "streaming response from 'gpt-4.1' took 1.00s",
                'input': [{'role': 'user', 'parts': [{'type': 'text', 'content': 'while instrumented'}]}],
                'output': [{'role': 'assistant', 'parts': [{'type': 'text', 'content': 'reply 0'}]}],
                'response_id': 'resp_0',
                'error_type': None,
            }
        ]
    )


def test_responses_websocket_failed_response(exporter: TestExporter) -> None:
    def handler(ws: Any) -> None:
        request = json.loads(ws.recv())
        created, _ = _ws_response_events('resp_0', request['model'], 'unused')
        error = {'code': 'server_error', 'message': 'The server had an error.'}
        failed_response = {**created['response'], 'status': 'failed', 'error': error}
        ws.send(json.dumps(created))
        ws.send(json.dumps({'type': 'response.failed', 'sequence_number': 1, 'response': failed_response}))

    with _ws_client(handler) as client:
        logfire.instrument_openai(client)
        with client.responses.connect() as conn:
            conn.response.create(model='gpt-4.1', input='fails')
            events = [event.type for event in conn]

    assert events == ['response.created', 'response.failed']
    assert _ws_logs(exporter) == snapshot(
        [
            {
                'level': 17,
                'message': "streaming response from 'gpt-4.1' took 1.00s",
                'input': [{'role': 'user', 'parts': [{'type': 'text', 'content': 'fails'}]}],
                'output': [],
                'response_id': 'resp_0',
                'error_type': 'server_error',
            }
        ]
    )


def test_responses_websocket_client_subclass(exporter: TestExporter) -> None:
    """Instrumenting a client class doesn't affect other client classes that share the `Responses` resource."""

    class InstrumentedOpenAI(openai.OpenAI):
        pass

    class OtherOpenAI(openai.OpenAI):
        pass

    with _ws_client(_reply_to_each_request) as base_client:
        websocket_base_url = base_client.websocket_base_url
        instrumented_client = InstrumentedOpenAI(api_key='fake_api_key', websocket_base_url=websocket_base_url)
        other_client = OtherOpenAI(api_key='fake_api_key', websocket_base_url=websocket_base_url)
        with logfire.instrument_openai(InstrumentedOpenAI):
            for client, name in [
                (other_client, 'other subclass'),
                (instrumented_client, 'instrumented subclass'),
                (base_client, 'base class'),
            ]:
                with client.responses.connect() as conn:
                    conn.response.create(model='gpt-4.1', input=name)
                    _event_types_until_completed(conn)
        instrumented_client.close()
        other_client.close()

    assert _ws_logs(exporter) == snapshot(
        [
            {
                'level': 9,
                'message': "streaming response from 'gpt-4.1' took 1.00s",
                'input': [{'role': 'user', 'parts': [{'type': 'text', 'content': 'instrumented subclass'}]}],
                'output': [{'role': 'assistant', 'parts': [{'type': 'text', 'content': 'reply 0'}]}],
                'response_id': 'resp_0',
                'error_type': None,
            }
        ]
    )


def test_responses_websocket_class_instrumentation(exporter: TestExporter) -> None:
    with _ws_client(_reply_to_each_request) as client:
        with logfire.instrument_openai():
            # Already instrumented through the class, so this is a no-op.
            logfire.instrument_openai(client)
            with client.responses.connect() as conn:
                conn.response.create(model='gpt-4.1', input='class instrumented')
                _event_types_until_completed(conn)

    assert _ws_logs(exporter) == snapshot(
        [
            {
                'level': 9,
                'message': "streaming response from 'gpt-4.1' took 1.00s",
                'input': [{'role': 'user', 'parts': [{'type': 'text', 'content': 'class instrumented'}]}],
                'output': [{'role': 'assistant', 'parts': [{'type': 'text', 'content': 'reply 0'}]}],
                'response_id': 'resp_0',
                'error_type': None,
            }
        ]
    )


@pytest.mark.anyio
async def test_responses_websocket_async(exporter: TestExporter) -> None:
    from websockets.asyncio.server import serve

    async def handler(ws: Any) -> None:
        async for raw in ws:
            request = json.loads(raw)
            for event in _ws_response_events('resp_0', request['model'], 'async reply'):
                await ws.send(json.dumps(event))

    async with serve(handler, '127.0.0.1', 0) as server:
        port = server.sockets[0].getsockname()[1]
        client = openai.AsyncOpenAI(api_key='fake_api_key', websocket_base_url=f'ws://127.0.0.1:{port}')
        with logfire.instrument_openai(client):
            async with client.responses.connect() as conn:
                with pytest.raises(TypeError):
                    await conn.send(_UNSENDABLE_RESPONSE_CREATE)  # type: ignore[arg-type]
                await conn.response.create(model='gpt-4.1', input='Hello async')
                events: list[str] = []
                async for event in conn:
                    events.append(event.type)
                    if event.type == 'response.completed':
                        break

            conn = await client.responses.connect().enter()
            await conn.response.create(model='gpt-4.1', input='closed early')
            assert (await conn.recv()).type == 'response.created'
            await conn.close()
        await client.close()

    assert events == ['response.created', 'response.completed']
    assert _ws_logs(exporter) == snapshot(
        [
            {
                'level': 9,
                'message': "streaming response from 'gpt-4.1' took 1.00s",
                'input': [{'role': 'user', 'parts': [{'type': 'text', 'content': 'Hello async'}]}],
                'output': [{'role': 'assistant', 'parts': [{'type': 'text', 'content': 'async reply'}]}],
                'response_id': 'resp_0',
                'error_type': None,
            },
            {
                'level': 9,
                'message': "streaming response from 'gpt-4.1' took 1.00s",
                'input': [{'role': 'user', 'parts': [{'type': 'text', 'content': 'closed early'}]}],
                'output': None,
                'response_id': None,
                'error_type': None,
            },
        ]
    )


def test_sync_chat_completions_reasoning_content(exporter: TestExporter) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={
                'id': 'test_id',
                'object': 'chat.completion',
                'created': 1634720000,
                'model': 'deepseek-reasoner',
                'choices': [
                    {
                        'index': 0,
                        'finish_reason': 'stop',
                        'message': {
                            'role': 'assistant',
                            'content': 'Nine',
                            'reasoning_content': 'Four plus five is nine.',
                        },
                    }
                ],
                'usage': {'completion_tokens': 1, 'prompt_tokens': 2, 'total_tokens': 3},
            },
        )

    with httpx2.Client(transport=httpx2.MockTransport(handler)) as httpx_client:
        client = openai.Client(api_key='foobar', http_client=httpx_client)
        with logfire.instrument_openai(client, version=[1, 'latest']):
            client.chat.completions.create(
                model='deepseek-reasoner', messages=[{'role': 'user', 'content': 'What is four plus five?'}]
            )

    [span] = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert span['attributes']['gen_ai.output.messages'] == snapshot(
        [
            {
                'role': 'assistant',
                'parts': [
                    {'type': 'reasoning', 'content': 'Four plus five is nine.'},
                    {'type': 'text', 'content': 'Nine'},
                ],
                'finish_reason': 'stop',
            }
        ]
    )


@pytest.mark.parametrize(
    ('extra', 'expected_parts'),
    [
        (
            {'reasoning': '', 'reasoning_content': 'rc'},
            [{'type': 'reasoning', 'content': 'rc'}, {'type': 'text', 'content': 'Nine'}],
        ),
        (
            {'reasoning': 'r', 'reasoning_content': 'rc'},
            [{'type': 'reasoning', 'content': 'r'}, {'type': 'text', 'content': 'Nine'}],
        ),
        ({'reasoning': {'summary': 'x'}}, [{'type': 'text', 'content': 'Nine'}]),
    ],
)
def test_convert_openai_response_reasoning_extras(extra: dict[str, Any], expected_parts: list[dict[str, str]]) -> None:
    from logfire._internal.integrations.llm_providers.openai import convert_openai_response_to_semconv

    message = chat_completion_message.ChatCompletionMessage.model_validate(
        {'role': 'assistant', 'content': 'Nine', **extra}
    )
    assert convert_openai_response_to_semconv(message, 'stop') == {
        'role': 'assistant',
        'parts': expected_parts,
        'finish_reason': 'stop',
    }


@pytest.mark.parametrize('field', ['reasoning', 'reasoning_content'])
def test_sync_chat_completions_streaming_reasoning_deltas(exporter: TestExporter, field: str) -> None:
    def chunk(delta: dict[str, Any], finish_reason: str | None = None) -> dict[str, Any]:
        return {
            'id': 'test_id',
            'object': 'chat.completion.chunk',
            'created': 1634720000,
            'model': 'deepseek-reasoner',
            'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish_reason}],
        }

    chunks = [
        chunk({'role': 'assistant', 'content': '', field: 'Four '}),
        chunk({'content': '', field: 'plus five '}),
        chunk({'content': '', field: 'is nine.'}),
        chunk({'content': 'Ni'}),
        chunk({'content': 'ne'}),
        chunk({}, 'stop'),
    ]

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            text=''.join(f'data: {json.dumps(c)}\n\n' for c in chunks) + 'data: [DONE]\n\n',
            headers={'content-type': 'text/event-stream'},
        )

    with httpx2.Client(transport=httpx2.MockTransport(handler)) as httpx_client:
        client = openai.Client(api_key='foobar', http_client=httpx_client)
        with logfire.instrument_openai(client, version=[1, 'latest']):
            response = client.chat.completions.create(
                model='deepseek-reasoner',
                messages=[{'role': 'user', 'content': 'What is four plus five?'}],
                stream=True,
            )
            for _ in response:
                ...

    span = exporter.exported_spans_as_dict(parse_json_attributes=True)[-1]
    assert span['attributes']['gen_ai.output.messages'] == snapshot(
        [
            {
                'role': 'assistant',
                'parts': [
                    {'type': 'reasoning', 'content': 'Four plus five is nine.'},
                    {'type': 'text', 'content': 'Nine'},
                ],
                'finish_reason': 'stop',
            }
        ]
    )
