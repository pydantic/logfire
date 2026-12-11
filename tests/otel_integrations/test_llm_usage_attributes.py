from __future__ import annotations

from typing import Any

import pydantic
import pytest
from anthropic.types import Message as AnthropicMessage, Usage as AnthropicUsage
from inline_snapshot import snapshot
from openai.types import CompletionUsage
from openai.types.chat import ChatCompletion
from openai.types.completion_usage import CompletionTokensDetails
from openai.types.create_embedding_response import CreateEmbeddingResponse, Usage as EmbeddingUsage
from openai.types.responses import Response
from openai.types.responses.response_usage import InputTokensDetails, OutputTokensDetails, ResponseUsage

from logfire._internal.integrations.llm_providers.anthropic import get_anthropic_usage_attributes
from logfire._internal.integrations.llm_providers.openai import get_openai_usage_attributes
from logfire._internal.integrations.llm_providers.usage import gateway_header_cost, get_usage_attributes

try:
    import genai_prices  # noqa: F401  # pyright: ignore[reportUnusedImport]

    GENAI_PRICES_AVAILABLE = True
except Exception:
    GENAI_PRICES_AVAILABLE = False  # pyright: ignore[reportConstantRedefinition]


class FakeUsage(pydantic.BaseModel):
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None


class FakeResponse(pydantic.BaseModel):
    model: str
    usage: dict[str, int]


def test_tokens_and_raw() -> None:
    usage = FakeUsage(prompt_tokens=10, completion_tokens=5)
    response = FakeResponse(model='gpt-4', usage={'prompt_tokens': 10, 'completion_tokens': 5})
    result = get_usage_attributes(response, usage, 10, 5, provider_id='openai', api_flavor='chat')
    if GENAI_PRICES_AVAILABLE:
        assert result.pop('operation.cost') == snapshot(0.0006)
    assert result == snapshot(
        {
            'gen_ai.usage.input_tokens': 10,
            'gen_ai.usage.output_tokens': 5,
            'gen_ai.usage.raw': {'prompt_tokens': 10, 'completion_tokens': 5},
        }
    )


def test_none_tokens() -> None:
    """When tokens are None, those attributes are omitted."""
    usage = FakeUsage()
    response = FakeResponse(model='gpt-4', usage={})
    result = get_usage_attributes(response, usage, None, None, provider_id='openai', api_flavor='chat')
    assert result == snapshot({'gen_ai.usage.raw': {}})


def test_no_model_dump() -> None:
    """When usage has no model_dump, USAGE_RAW is omitted."""
    usage = object()  # no model_dump
    response = FakeResponse(model='gpt-4', usage={})
    result = get_usage_attributes(response, usage, 10, 5, provider_id='openai', api_flavor='chat')
    assert result == snapshot({'gen_ai.usage.input_tokens': 10, 'gen_ai.usage.output_tokens': 5})


def test_api_flavor_none() -> None:
    """When api_flavor is None, extract_usage is called without it."""
    usage = FakeUsage(input_tokens=10, output_tokens=5)
    response = FakeResponse(model='claude-3-haiku-20240307', usage={'input_tokens': 10, 'output_tokens': 5})
    result = get_usage_attributes(response, usage, 10, 5, provider_id='anthropic')
    if GENAI_PRICES_AVAILABLE:
        assert result.pop('operation.cost') == snapshot(8.75e-06)
    assert result == snapshot(
        {
            'gen_ai.usage.input_tokens': 10,
            'gen_ai.usage.output_tokens': 5,
            'gen_ai.usage.raw': {'input_tokens': 10, 'output_tokens': 5},
        }
    )


def test_cost_failure_does_not_prevent_tokens() -> None:
    """Cost calculation failure must not prevent token attributes from being set."""
    usage = FakeUsage(prompt_tokens=10, completion_tokens=5)

    class BadResponse:
        def model_dump(self) -> dict[str, object]:
            raise RuntimeError('model_dump exploded')

    result = get_usage_attributes(BadResponse(), usage, 10, 5, provider_id='openai', api_flavor='chat')
    assert result == snapshot(
        {
            'gen_ai.usage.input_tokens': 10,
            'gen_ai.usage.output_tokens': 5,
            'gen_ai.usage.raw': {'prompt_tokens': 10, 'completion_tokens': 5},
        }
    )


def test_raw_usage_failure_does_not_prevent_cost() -> None:
    """Raw usage failure must not prevent cost from being calculated."""

    class BadUsage:
        def model_dump(self) -> dict[str, object]:
            raise RuntimeError('model_dump exploded')

    response = FakeResponse(model='gpt-4', usage={'prompt_tokens': 10, 'completion_tokens': 5})
    result = get_usage_attributes(response, BadUsage(), 10, 5, provider_id='openai', api_flavor='chat')
    if GENAI_PRICES_AVAILABLE:
        assert result.pop('operation.cost') == snapshot(0.0006)
    assert result == snapshot(
        {
            'gen_ai.usage.input_tokens': 10,
            'gen_ai.usage.output_tokens': 5,
        }
    )


def test_unknown_model_no_cost() -> None:
    """Unknown model should silently skip cost."""
    usage = FakeUsage(prompt_tokens=10, completion_tokens=5)
    response = FakeResponse(model='unknown-model-xyz', usage={'prompt_tokens': 10, 'completion_tokens': 5})
    result = get_usage_attributes(response, usage, 10, 5, provider_id='openai', api_flavor='chat')
    assert result == snapshot(
        {
            'gen_ai.usage.input_tokens': 10,
            'gen_ai.usage.output_tokens': 5,
            'gen_ai.usage.raw': {'prompt_tokens': 10, 'completion_tokens': 5},
        }
    )


def test_model_none_from_extract_usage() -> None:
    """When extract_usage returns model=None, cost is skipped."""
    usage = FakeUsage(prompt_tokens=10)

    class NoModelResponse:
        def model_dump(self, **kwargs: Any) -> dict[str, object]:
            return {'usage': {'prompt_tokens': 10}}  # no 'model' key

    # Use embeddings flavor so extract_usage succeeds (doesn't require completion_tokens)
    # but returns model=None due to missing 'model' key
    result = get_usage_attributes(NoModelResponse(), usage, 10, None, provider_id='openai', api_flavor='embeddings')
    assert result == snapshot({'gen_ai.usage.input_tokens': 10, 'gen_ai.usage.raw': {'prompt_tokens': 10}})


# --- Tests for get_openai_usage_attributes ---


class FakeOpenAIResponse(pydantic.BaseModel):
    """Response with usage as a FakeUsage (for get_openai_usage_attributes tests)."""

    model: str
    usage: FakeUsage | None = None


def test_openai_usage_chat_completion() -> None:
    """Chat completion response (not Response or CreateEmbeddingResponse) gets api_flavor='chat'."""
    response = FakeOpenAIResponse(model='gpt-4', usage=FakeUsage(prompt_tokens=10, completion_tokens=5))
    result = get_openai_usage_attributes(response)
    if GENAI_PRICES_AVAILABLE:
        assert result.pop('operation.cost') == snapshot(0.0006)
    assert result == snapshot(
        {
            'gen_ai.usage.input_tokens': 10,
            'gen_ai.usage.output_tokens': 5,
            'gen_ai.usage.raw': {'prompt_tokens': 10, 'completion_tokens': 5},
        }
    )


def test_openai_usage_responses_api() -> None:
    """Response API response gets api_flavor='responses'."""
    usage = ResponseUsage.model_construct(
        input_tokens=20,
        output_tokens=10,
        input_tokens_details=InputTokensDetails.model_construct(cached_tokens=0),
        output_tokens_details=OutputTokensDetails.model_construct(reasoning_tokens=0),
        total_tokens=30,
    )
    response = Response.model_construct(
        id='resp_123',
        model='gpt-4o',
        created_at=0.0,
        object='response',
        output=[],
        parallel_tool_calls=True,
        tool_choice='auto',
        tools=[],
        usage=usage,
    )
    result = get_openai_usage_attributes(response)
    if GENAI_PRICES_AVAILABLE:
        assert result.pop('operation.cost') == snapshot(0.00015)
    assert result == snapshot(
        {
            'gen_ai.usage.input_tokens': 20,
            'gen_ai.usage.output_tokens': 10,
            'gen_ai.usage.raw': {
                'input_tokens': 20,
                'input_tokens_details': {'cached_tokens': 0},
                'output_tokens': 10,
                'output_tokens_details': {'reasoning_tokens': 0},
                'total_tokens': 30,
            },
        }
    )


def test_openai_usage_chat_reasoning_tokens() -> None:
    usage = CompletionUsage(
        prompt_tokens=10,
        completion_tokens=50,
        total_tokens=60,
        completion_tokens_details=CompletionTokensDetails(reasoning_tokens=37),
    )
    response = ChatCompletion.model_construct(
        id='c1', model='o3', choices=[], created=0, object='chat.completion', usage=usage
    )
    result = get_openai_usage_attributes(response)
    assert result['gen_ai.usage.reasoning.output_tokens'] == 37
    assert result['gen_ai.usage.output_tokens'] == 50


def test_openai_usage_responses_reasoning_tokens() -> None:
    usage = ResponseUsage.model_construct(
        input_tokens=20,
        output_tokens=90,
        input_tokens_details=InputTokensDetails.model_construct(cached_tokens=0),
        output_tokens_details=OutputTokensDetails.model_construct(reasoning_tokens=37),
        total_tokens=110,
    )
    response = Response.model_construct(
        id='resp_1',
        model='o3',
        created_at=0.0,
        object='response',
        output=[],
        parallel_tool_calls=True,
        tool_choice='auto',
        tools=[],
        usage=usage,
    )
    result = get_openai_usage_attributes(response)
    assert result['gen_ai.usage.reasoning.output_tokens'] == 37
    assert result['gen_ai.usage.output_tokens'] == 90
    assert result['gen_ai.usage.input_tokens'] == 20


def test_openai_usage_zero_reasoning_tokens_omitted() -> None:
    usage = CompletionUsage(
        prompt_tokens=10,
        completion_tokens=5,
        total_tokens=15,
        completion_tokens_details=CompletionTokensDetails(reasoning_tokens=0),
    )
    response = ChatCompletion.model_construct(
        id='c1', model='gpt-4', choices=[], created=0, object='chat.completion', usage=usage
    )
    assert 'gen_ai.usage.reasoning.output_tokens' not in get_openai_usage_attributes(response)


def test_get_usage_attributes_reasoning_tokens() -> None:
    response = FakeResponse(model='x', usage={})
    result = get_usage_attributes(response, FakeUsage(), 10, 5, provider_id='openai', reasoning_tokens=37)
    assert result['gen_ai.usage.reasoning.output_tokens'] == 37
    result = get_usage_attributes(response, FakeUsage(), 10, 5, provider_id='openai', reasoning_tokens=0)
    assert 'gen_ai.usage.reasoning.output_tokens' not in result


def test_openai_usage_embeddings() -> None:
    """Embeddings response gets api_flavor='embeddings'."""
    emb_usage = EmbeddingUsage(prompt_tokens=15, total_tokens=15)
    response = CreateEmbeddingResponse(data=[], model='text-embedding-3-small', object='list', usage=emb_usage)
    result = get_openai_usage_attributes(response)
    if GENAI_PRICES_AVAILABLE:
        assert result.pop('operation.cost') == snapshot(3e-07)
    assert result == snapshot(
        {'gen_ai.usage.input_tokens': 15, 'gen_ai.usage.raw': {'prompt_tokens': 15, 'total_tokens': 15}}
    )


def test_openai_usage_none() -> None:
    """Response with usage=None returns empty dict."""
    response = FakeOpenAIResponse(model='gpt-4', usage=None)
    result = get_openai_usage_attributes(response)
    assert result == snapshot({})


# --- Tests for get_anthropic_usage_attributes ---


def test_anthropic_usage_basic() -> None:
    """Basic Anthropic usage with no cache tokens."""
    usage = AnthropicUsage.model_construct(input_tokens=10, output_tokens=5)
    response = AnthropicMessage.model_construct(
        model='claude-3-haiku-20240307',
        usage=usage,
    )
    result = get_anthropic_usage_attributes(response)
    if GENAI_PRICES_AVAILABLE:
        result.pop('operation.cost')
    assert result == snapshot(
        {
            'gen_ai.usage.input_tokens': 10,
            'gen_ai.usage.output_tokens': 5,
            'gen_ai.usage.raw': {'input_tokens': 10, 'output_tokens': 5},
        }
    )


def test_anthropic_usage_with_cache_tokens() -> None:
    """Anthropic usage with cache_read and cache_creation tokens adds to input_tokens."""
    usage = AnthropicUsage.model_construct(
        input_tokens=10,
        output_tokens=5,
        cache_read_input_tokens=3,
        cache_creation_input_tokens=2,
    )
    response = AnthropicMessage.model_construct(
        model='claude-3-haiku-20240307',
        usage=usage,
    )
    result = get_anthropic_usage_attributes(response)
    if GENAI_PRICES_AVAILABLE:
        result.pop('operation.cost')
    assert result == snapshot(
        {
            'gen_ai.usage.input_tokens': 15,
            'gen_ai.usage.output_tokens': 5,
            'gen_ai.usage.cache_read.input_tokens': 3,
            'gen_ai.usage.cache_creation.input_tokens': 2,
            'gen_ai.usage.raw': {
                'input_tokens': 10,
                'output_tokens': 5,
                'cache_read_input_tokens': 3,
                'cache_creation_input_tokens': 2,
            },
        }
    )


def test_anthropic_usage_none() -> None:
    """When usage is None, returns empty dict."""
    response = AnthropicMessage.model_construct(
        model='claude-3-haiku-20240307',
        usage=None,
    )
    assert get_anthropic_usage_attributes(response) == snapshot({})


def test_openai_embeddings_model_dump_uses_include() -> None:
    """For OpenAI embeddings, model_dump must be called with include={'model', 'usage'} only."""
    dump_calls: list[dict[str, Any]] = []

    class TrackingResponse:
        def model_dump(self, **kwargs: Any) -> dict[str, Any]:
            dump_calls.append(kwargs)
            return {'model': 'text-embedding-3-small', 'usage': {'prompt_tokens': 10, 'total_tokens': 10}}

    result = get_usage_attributes(TrackingResponse(), object(), 10, None, provider_id='openai', api_flavor='embeddings')
    assert result.get('gen_ai.usage.input_tokens') == 10
    if GENAI_PRICES_AVAILABLE:
        assert dump_calls
        assert dump_calls[0].get('include') == {'model', 'usage'}


def test_non_embedding_flavors_use_plain_model_dump() -> None:
    """chat, responses, and api_flavor=None must call plain model_dump() with no kwargs,
    preserving access to full response fields for pricing extraction."""
    cases = [
        ('openai', 'chat'),
        ('openai', 'responses'),
        ('anthropic', None),
    ]
    for provider_id, flavor in cases:
        dump_calls: list[dict[str, Any]] = []

        class TrackingResponse:
            def model_dump(self, **kwargs: Any) -> dict[str, Any]:
                dump_calls.append(kwargs)
                return {'model': 'gpt-4', 'usage': {'prompt_tokens': 10, 'completion_tokens': 5}}

        result = get_usage_attributes(TrackingResponse(), object(), 10, 5, provider_id=provider_id, api_flavor=flavor)
        assert result.get('gen_ai.usage.input_tokens') == 10
        if GENAI_PRICES_AVAILABLE:
            assert len(dump_calls) == 1, f'expected exactly one model_dump call for {provider_id}/{flavor}'
            assert dump_calls[0] == {}, f'expected no kwargs for {provider_id}/{flavor}'


# --- Tests for the cost reported by the AI Gateway ---


class FakeGatewayUsage(pydantic.BaseModel, extra='allow'):
    prompt_tokens: int = 10
    completion_tokens: int = 5


# The estimate for these tokens is 0.0006, or nothing without genai-prices.
ESTIMATE_RESPONSE = FakeResponse(model='gpt-4', usage={'prompt_tokens': 10, 'completion_tokens': 5})


def gateway_cost_attribute(response: Any = ESTIMATE_RESPONSE, **usage_fields: Any) -> object:
    usage = FakeGatewayUsage(**usage_fields)
    result = get_usage_attributes(response, usage, 10, 5, provider_id='openai', api_flavor='chat')
    return result.get('operation.cost')


@pytest.mark.parametrize(
    'usage_fields, expected',
    [
        pytest.param({'logfire_ai_gateway': {'cost': '0.0038'}}, 0.0038, id='decimal-string'),
        pytest.param({'logfire_ai_gateway': {'cost': 0.0038}}, 0.0038, id='float'),
        pytest.param({'logfire_ai_gateway': {'cost': 2}}, 2.0, id='int'),
        pytest.param({'logfire_ai_gateway': {'cost': '0'}}, 0.0, id='zero-string'),
        pytest.param({'logfire_ai_gateway': {'cost': 0}}, 0.0, id='zero-int'),
    ],
)
def test_gateway_cost_is_used(usage_fields: dict[str, Any], expected: float) -> None:
    assert gateway_cost_attribute(**usage_fields) == expected


@pytest.mark.parametrize(
    'block',
    [
        pytest.param({'cost': 'nan'}, id='nan'),
        pytest.param({'cost': float('nan')}, id='float-nan'),
        pytest.param({'cost': 'inf'}, id='inf'),
        pytest.param({'cost': '1e999'}, id='overflow'),
        pytest.param({'cost': 10**400}, id='huge-int'),
        pytest.param({'cost': 10**5000}, id='int-string-overflow'),
        pytest.param({'cost': '-0.01'}, id='negative'),
        pytest.param({'cost': '-1e-400'}, id='negative-underflow'),
        pytest.param({'cost': True}, id='bool'),
        pytest.param({'cost': 'free'}, id='not-a-number'),
        pytest.param({'cost': ''}, id='empty'),
        pytest.param({'cost': None}, id='none'),
        pytest.param({'cost': ['0.01']}, id='list'),
        pytest.param({}, id='no-cost'),
        pytest.param('0.01', id='block-not-a-dict'),
    ],
)
def test_invalid_gateway_cost_falls_back_to_the_estimate(block: Any) -> None:
    cost = gateway_cost_attribute(logfire_ai_gateway=block)
    assert cost == (0.0006 if GENAI_PRICES_AVAILABLE else None)


def test_gateway_cost_does_not_need_the_estimate() -> None:
    """The response is only needed to estimate a cost, so a reported cost survives a failing estimate."""

    class BadResponse:
        def model_dump(self) -> dict[str, object]:
            raise RuntimeError('model_dump exploded')

    assert gateway_cost_attribute(BadResponse(), logfire_ai_gateway={'cost': '0.0038'}) == 0.0038


def test_openai_embeddings_gateway_cost() -> None:
    usage = EmbeddingUsage.model_validate(
        {'prompt_tokens': 15, 'total_tokens': 15, 'logfire_ai_gateway': {'cost': '0.5'}}
    )
    response = CreateEmbeddingResponse(data=[], model='text-embedding-3-small', object='list', usage=usage)
    assert get_openai_usage_attributes(response)['operation.cost'] == 0.5


def test_anthropic_gateway_cost() -> None:
    usage = AnthropicUsage.model_validate(
        {'input_tokens': 10, 'output_tokens': 5, 'logfire_ai_gateway': {'cost': '0.5'}}
    )
    response = AnthropicMessage.model_construct(model='claude-3-haiku-20240307', usage=usage)
    assert get_anthropic_usage_attributes(response)['operation.cost'] == 0.5


@pytest.mark.parametrize(
    'headers, expected',
    [
        pytest.param({'logfire-ai-gateway-cost': '0.0125USD'}, 0.0125, id='lowercase'),
        pytest.param({'Logfire-AI-Gateway-Cost': '0.0125USD'}, 0.0125, id='any-case'),
        pytest.param({'logfire-ai-gateway-cost': '0USD'}, 0.0, id='zero'),
        pytest.param({'logfire-ai-gateway-cost': '0.0125'}, None, id='no-currency'),
        pytest.param({'logfire-ai-gateway-cost': 'nanUSD'}, None, id='nan'),
        pytest.param({'logfire-ai-gateway-cost': '-1USD'}, None, id='negative'),
        pytest.param({'logfire-ai-gateway-cost': '-1e-400USD'}, None, id='negative-underflow'),
        pytest.param({'logfire-ai-gateway-cost': '1e999USD'}, None, id='overflow'),
        pytest.param({}, None, id='no-header'),
        pytest.param(None, None, id='no-headers'),
    ],
)
def test_gateway_header_cost(headers: dict[str, str] | None, expected: float | None) -> None:
    assert gateway_header_cost(headers) == expected
