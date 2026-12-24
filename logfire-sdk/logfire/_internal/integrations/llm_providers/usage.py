from __future__ import annotations

import math
import warnings
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

from .semconv import (
    CACHE_CREATION_INPUT_TOKENS,
    CACHE_READ_INPUT_TOKENS,
    INPUT_TOKENS,
    OUTPUT_TOKENS,
    REASONING_OUTPUT_TOKENS,
    USAGE_RAW,
)


def _parse_gateway_cost(value: object) -> float | None:
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return None
    try:
        cost = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    # Validate before float conversion can round a tiny negative cost to zero.
    if not cost.is_finite() or cost < 0:
        return None
    float_cost = float(cost)
    return float_cost if math.isfinite(float_cost) else None


def gateway_reported_cost(usage: Any) -> float | None:
    """The cost the AI Gateway reported in the `usage` object, if any.

    The gateway's block is an extra field on the usage object, or a key when it's a mapping (e.g. a
    Gemini `part_metadata`), so this needs neither genai_prices nor a dump of the response.
    A reported `0` (e.g. a gateway cache hit) is a real cost.
    """
    block = (  # pyright: ignore[reportUnknownVariableType]
        usage.get('logfire_ai_gateway') if isinstance(usage, Mapping) else getattr(usage, 'logfire_ai_gateway', None)  # pyright: ignore[reportUnknownMemberType]
    )
    if isinstance(block, dict):
        return _parse_gateway_cost(block.get('cost'))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    return None


def gateway_header_cost(headers: Mapping[str, str] | None) -> float | None:
    """The cost in the AI Gateway's `logfire-ai-gateway-cost` response header, e.g. `0.0125USD`, if any."""
    value = next((v for k, v in (headers or {}).items() if k.lower() == 'logfire-ai-gateway-cost'), None)
    if value is None or not value.endswith('USD'):
        return None
    return _parse_gateway_cost(value[:-3])


def get_usage_attributes(
    response: Any,
    usage: Any,
    input_tokens: int | None,
    output_tokens: int | None,
    provider_id: str,
    api_flavor: str | None = None,
    provider_url: str | None = None,
    cache_read_tokens: int | None = None,
    cache_write_tokens: int | None = None,
    reasoning_tokens: int | None = None,
) -> dict[str, Any]:
    """Build usage attributes: INPUT_TOKENS, OUTPUT_TOKENS, USAGE_RAW, operation.cost.

    Callers extract input/output (and optionally cache read/write) tokens themselves (API-surface-specific).
    response is the full API response object, passed to genai_prices for cost calculation
    (genai_prices extracts both model and usage from it). usage is the usage sub-object,
    used for USAGE_RAW. api_flavor is needed for OpenAI ('chat', 'responses', or 'embeddings').
    Returns only attributes that have values.

    provider_url is the client's base URL. When present it takes precedence over provider_id
    for identifying the provider, since the URL identifies who actually served (and bills)
    the request, e.g. Anthropic models served by Bedrock are priced under `aws`. This mirrors
    pydantic-ai's resolution order:
    https://github.com/pydantic/pydantic-ai/blob/28a58d53b4d75b4da6d3b372edb9651f9cbe2411/pydantic_ai_slim/pydantic_ai/usage.py#L327-L329

    A cost reported by the AI Gateway in `usage` takes precedence over the genai_prices estimate,
    since it is the cost the gateway calculated, including any custom prices.
    An invalid reported cost is ignored in favor of the estimate.

    Token/raw-usage and cost fail independently: a cost error does not prevent tokens
    from being set. Cost errors are silently caught (expected for unknown models etc.).
    """
    result: dict[str, Any] = {}

    if isinstance(input_tokens, int):
        result[INPUT_TOKENS] = input_tokens
    if isinstance(output_tokens, int):
        result[OUTPUT_TOKENS] = output_tokens
    # Only recorded when non-zero, so spans without prompt caching are unchanged.
    if isinstance(cache_read_tokens, int) and cache_read_tokens:
        result[CACHE_READ_INPUT_TOKENS] = cache_read_tokens
    if isinstance(cache_write_tokens, int) and cache_write_tokens:
        result[CACHE_CREATION_INPUT_TOKENS] = cache_write_tokens
    if isinstance(reasoning_tokens, int) and reasoning_tokens:
        result[REASONING_OUTPUT_TOKENS] = reasoning_tokens
    try:
        if hasattr(usage, 'model_dump'):
            result[USAGE_RAW] = usage.model_dump(exclude_none=True)
    except Exception:
        pass

    if (reported_cost := gateway_reported_cost(usage)) is not None:
        result['operation.cost'] = reported_cost
        return result

    # Resolve the provider the way pydantic-ai's RequestUsage.extract does: the client's
    # base URL first, then the integration's provider id, trying each in turn because
    # find_provider raises when a candidate does not resolve. The URL wins because it
    # identifies who actually served and bills the request, e.g. Anthropic models served
    # by Bedrock are priced under `aws`.
    candidates: list[tuple[str | None, str | None]] = [(None, provider_url), (provider_id, None)]

    try:
        from genai_prices import calc_price
        from genai_prices.data_snapshot import get_snapshot

        for candidate_id, candidate_url in candidates:
            try:
                provider = get_snapshot().find_provider(None, candidate_id, candidate_url)

                if api_flavor == 'embeddings':
                    response_data = response.model_dump(include={'model', 'usage'})
                else:
                    # Dumping a `ParsedChatCompletion` from `chat.completions.parse()` makes Pydantic warn
                    # about the `parsed` field. The dump is only used for pricing, so don't show that warning.
                    # Keep the call a plain model_dump(), since pricing relies on the full response.
                    with warnings.catch_warnings():
                        warnings.filterwarnings('ignore', message='Pydantic serializer warnings', category=UserWarning)
                        response_data = response.model_dump()
                # `anthropic` is a flavor on the aws provider only, so it is chosen from
                # the resolved provider rather than assumed.
                api_flavor = api_flavor or (
                    'anthropic' if provider.id == 'aws' and provider_id == 'anthropic' else 'default'
                )
                model_ref, price_usage = provider.extract_usage(response_data, api_flavor=api_flavor)
                if model_ref is None:
                    continue

                price = calc_price(price_usage, model_ref=model_ref, provider_id=provider.id)
                result['operation.cost'] = float(price.total_price)
                break
            except Exception:
                pass
    except Exception:
        pass

    return result
