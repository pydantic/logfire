from __future__ import annotations

from typing import Any

try:
    from opentelemetry.instrumentation.botocore import BotocoreInstrumentor
except ModuleNotFoundError as exc:
    if exc.name != 'opentelemetry.instrumentation.botocore':
        raise
    raise RuntimeError(
        '`logfire.instrument_botocore()` requires the `opentelemetry-instrumentation-botocore` package.\n'
        'You can install this with:\n'
        "    pip install 'logfire[botocore]'"
    ) from exc


def instrument_botocore(**kwargs: Any) -> None:
    """Instrument boto3 and botocore clients so that AWS API calls create spans.

    See the `Logfire.instrument_botocore` method for details.
    """
    from opentelemetry.semconv._incubating.attributes import gen_ai_attributes

    # Newer instrumentors import these names when loading the Bedrock extension.
    # Older supported semantic-conventions releases lack these string constants.
    for name, value in {
        'GEN_AI_USAGE_CACHE_CREATION_INPUT_TOKENS': 'gen_ai.usage.cache_creation.input_tokens',
        'GEN_AI_USAGE_CACHE_READ_INPUT_TOKENS': 'gen_ai.usage.cache_read.input_tokens',
    }.items():
        if not hasattr(gen_ai_attributes, name):
            setattr(gen_ai_attributes, name, value)

    return BotocoreInstrumentor().instrument(**kwargs)
