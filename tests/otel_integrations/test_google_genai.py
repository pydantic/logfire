import asyncio
import json
import os
import warnings
from importlib.metadata import version as package_version
from typing import Any
from unittest import mock
from unittest.mock import patch

import httpx
import pydantic
import pytest
from dirty_equals import IsInt, IsPartialDict, IsStr
from inline_snapshot import snapshot

import logfire
from logfire._internal.utils import get_version
from logfire.testing import CaptureLogfire, TestExporter

# Use the legacy value to verify that Logfire preserves compatibility with instrumentation < 1.0b0.
os.environ['OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT'] = 'true'
os.environ.setdefault('GOOGLE_API_KEY', 'foo')

pytestmark = [
    # These tests share process-global state (the singleton google-genai instrumentor and its cached
    # content-capture mode, the module-level env vars, and the VCR/HTTP replay). Under CI's
    # `--dist=loadgroup` they must run on a single worker in collection order, together with the autouse
    # `uninstrument_google_genai` fixture, or they contaminate each other (e.g. one test replaying another's
    # cassette). They pass deterministically when run serially on one worker.
    pytest.mark.xdist_group(name='google_genai'),
    # google-genai >= 2.9.0 requires pydantic >= 2.12.5. On older pydantic its generated
    # `_gaos` models (which declare `__pydantic_extra__` as a field) fail to import.
    pytest.mark.skipif(
        get_version(pydantic.__version__) < get_version('2.12.5'), reason='google-genai requires pydantic >= 2.12.5'
    ),
    pytest.mark.skipif(
        # opentelemetry-instrumentation-google-genai >= 1.0b0 depends on opentelemetry-util-genai, which
        # requires opentelemetry ~= 1.43 (it references gen_ai semconv attributes added in that release).
        # Logfire's core still supports opentelemetry down to 1.39, so skip when it's too old for this extra.
        get_version(package_version('opentelemetry-sdk')) < get_version('1.43.0'),
        reason='Requires opentelemetry >= 1.43 for opentelemetry-instrumentation-google-genai >= 1.0b0',
    ),
]


@pytest.fixture(autouse=True)
def uninstrument_google_genai():
    """Give every test a fresh instrumentor so its content-capture mode reflects that test's env.

    `opentelemetry-instrumentation-google-genai` is a global singleton whose `TelemetryHandler` caches the
    content-capture mode at instrument time, and re-instrumenting is a no-op. Without uninstrumenting
    between tests, whichever test instruments first would lock the mode for the rest of the (xdist worker's)
    session, making the suite order-dependent. Reach the existing singleton via `_instance` rather than
    constructing a new one, which would reset its internal snapshot and break `uninstrument()`.
    """
    yield
    from opentelemetry.instrumentation.google_genai import GoogleGenAiSdkInstrumentor

    instrumentor = GoogleGenAiSdkInstrumentor._instance  # pyright: ignore[reportPrivateUsage]
    if instrumentor is not None and instrumentor.is_instrumented_by_opentelemetry:
        instrumentor.uninstrument()


def test_missing_opentelemetry_dependency() -> None:
    with mock.patch.dict('sys.modules', {'opentelemetry.instrumentation.google_genai': None}):
        with pytest.raises(RuntimeError) as exc_info:
            logfire.instrument_google_genai()
        assert str(exc_info.value) == snapshot("""\
The `logfire.instrument_google_genai()` method requires the `opentelemetry-instrumentation-google-genai` package.
You can install this with:
    pip install 'logfire[google-genai]'\
""")


@pytest.mark.vcr()
def test_instrument_google_genai(capfire: CaptureLogfire) -> None:
    from google.genai import Client, types

    logfire.instrument_google_genai()
    assert os.environ['OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT'] == 'SPAN_ONLY'

    client = Client()

    def get_current_weather(location: str) -> str:
        """Returns the current weather.

        Args:
          location: The city and state, e.g. San Francisco, CA
        """
        return 'rainy'

    with warnings.catch_warnings():
        # generate_content itself produces this warning, but only with pydantic 2.9.2 and python 3.13.
        warnings.filterwarnings('ignore', category=UserWarning)

        response = client.models.generate_content(  # type: ignore
            model='gemini-2.0-flash-001',
            contents=[
                'What is the weather like in Boston?',
                types.Part.from_bytes(data=b'123', mime_type='text/plain'),
            ],
            config=types.GenerateContentConfig(
                tools=[get_current_weather],
                system_instruction=[types.Part.from_text(text='help')],
            ),
        )

    assert response.text == snapshot('It is rainy in Boston, MA.\n')
    assert capfire.exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'execute_tool get_current_weather',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 3000000000,
                'attributes': {
                    'gen_ai.operation.name': 'execute_tool',
                    'gen_ai.tool.name': 'get_current_weather',
                    'gen_ai.tool.description': IsStr(),
                    'logfire.span_type': 'span',
                    'logfire.msg': 'execute_tool get_current_weather',
                    'gen_ai.tool.call.arguments': {'location': 'Boston, MA'},
                    'gen_ai.tool.call.result': 'rainy',
                },
            },
            {
                'name': 'generate_content gemini-2.0-flash-001',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': IsInt(),
                'end_time': 4000000000,
                'attributes': {
                    'gen_ai.request.model': 'gemini-2.0-flash-001',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.provider.name': 'gemini',
                    'server.address': 'generativelanguage.googleapis.com',
                    'logfire.span_type': 'span',
                    'logfire.msg': 'generate_content gemini-2.0-flash-001',
                    'gen_ai.response.id': '-QtkaLDGCIuT7dcPsNuzuAk',
                    'gen_ai.usage.input_tokens': 58,
                    'gen_ai.usage.output_tokens': 9,
                    'gen_ai.input.messages': [
                        {
                            'role': 'user',
                            'parts': [
                                {'content': 'What is the weather like in Boston?', 'type': 'text'},
                                {'mime_type': 'text/plain', 'modality': 'text', 'content': 'MTIz', 'type': 'blob'},
                            ],
                            'name': None,
                        }
                    ],
                    'gen_ai.output.messages': [
                        {
                            'role': 'assistant',
                            'parts': [{'content': 'It is rainy in Boston, MA.\n', 'type': 'text'}],
                            'finish_reason': 'stop',
                            'name': None,
                        }
                    ],
                    'gen_ai.usage.text.input_tokens': 58,
                    'gen_ai.usage.text.output_tokens': 9,
                    'gen_ai.system_instructions': [{'content': 'help', 'type': 'text'}],
                    'gen_ai.tool.definitions': [
                        {
                            'name': 'get_current_weather',
                            # Python 3.13+ strips leading whitespace from docstrings, so the exact
                            # formatting of the multi-line description varies by Python version.
                            'description': IsStr(),
                            'parameters': None,
                            'type': 'function',
                        }
                    ],
                    'gen_ai.response.finish_reasons': ('stop',),
                    'logfire.metrics': IsPartialDict(),
                    'gen_ai.response.model': 'gemini-2.0-flash-001',
                    'gen_ai.system': 'gemini',
                    'operation.cost': 9.4e-06,
                },
            },
        ]
    )
    assert capfire.log_exporter.exported_logs_as_dicts() == snapshot([])


@pytest.mark.vcr()
def test_instrument_google_genai_no_content(exporter: TestExporter) -> None:
    from google.genai import Client, types

    with patch.dict(os.environ, {'OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT': 'false'}):
        logfire.instrument_google_genai()
        assert os.environ['OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT'] == 'NO_CONTENT'

        client = Client()

        def get_current_weather(location: str) -> str:
            """Returns the current weather."""
            return 'rainy'

        with warnings.catch_warnings():
            # generate_content itself produces this warning, but only with pydantic 2.9.2 and python 3.13.
            warnings.filterwarnings('ignore', category=UserWarning)

            response = client.models.generate_content(  # type: ignore
                model='gemini-2.0-flash-001',
                contents=[
                    'What is the weather like in Boston?',
                    types.Part.from_bytes(data=b'123', mime_type='text/plain'),
                ],
                config=types.GenerateContentConfig(
                    tools=[get_current_weather],
                ),
            )

    assert response.text == snapshot('It is rainy in Boston.\n')
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'execute_tool get_current_weather',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 3000000000,
                'attributes': {
                    'gen_ai.operation.name': 'execute_tool',
                    'gen_ai.tool.name': 'get_current_weather',
                    'gen_ai.tool.description': 'Returns the current weather.',
                    'logfire.span_type': 'span',
                    'logfire.msg': 'execute_tool get_current_weather',
                    'logfire.metrics': IsPartialDict(),
                },
            },
            {
                'name': 'generate_content gemini-2.0-flash-001',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': IsInt(),
                'end_time': 4000000000,
                'attributes': {
                    'gen_ai.request.model': 'gemini-2.0-flash-001',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.provider.name': 'gemini',
                    'server.address': 'generativelanguage.googleapis.com',
                    'logfire.span_type': 'span',
                    'logfire.msg': 'generate_content gemini-2.0-flash-001',
                    'gen_ai.response.id': 'aWOnaLbzLaDPvdIPz4nJ0QI',
                    'gen_ai.usage.input_tokens': 39,
                    'gen_ai.usage.output_tokens': 7,
                    'gen_ai.response.finish_reasons': ('stop',),
                    'gen_ai.usage.text.input_tokens': 39,
                    'gen_ai.usage.text.output_tokens': 7,
                    'logfire.metrics': IsPartialDict(),
                    'gen_ai.response.model': 'gemini-2.0-flash-001',
                    'gen_ai.system': 'gemini',
                    'operation.cost': 6.7e-06,
                },
            },
        ]
    )


@pytest.mark.vcr()
def test_instrument_google_genai_response_schema(exporter: TestExporter) -> None:
    from google.genai import Client, types

    logfire.instrument_google_genai()

    client = Client()

    class ResponseData(pydantic.BaseModel):
        answer: str

    with warnings.catch_warnings():
        # generate_content itself produces this warning, but only with pydantic 2.9.2 and python 3.13.
        warnings.filterwarnings('ignore', category=UserWarning)

        response = client.models.generate_content(  # type: ignore
            model='gemini-2.5-flash',
            contents='Hi',
            config=types.GenerateContentConfig(response_schema=ResponseData, response_mime_type='application/json'),
        )
        assert response.text == snapshot('{"answer":"Hello! How can I help you today?"}')

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'generate_content gemini-2.5-flash',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': IsInt(),
                'end_time': 2000000000,
                'attributes': {
                    'gen_ai.request.model': 'gemini-2.5-flash',
                    'gen_ai.operation.name': 'chat',
                    'gen_ai.provider.name': 'gemini',
                    'server.address': 'generativelanguage.googleapis.com',
                    'logfire.span_type': 'span',
                    'gen_ai.output.type': 'json',
                    'gen_ai.response.id': '92CnaIKJCczj7M8P27z38Ag',
                    'logfire.msg': 'generate_content gemini-2.5-flash',
                    'gen_ai.usage.input_tokens': 2,
                    'gen_ai.usage.output_tokens': 71,
                    'gen_ai.usage.reasoning.output_tokens': 58,
                    'gen_ai.response.finish_reasons': ('stop',),
                    'logfire.metrics': IsPartialDict(),
                    'gen_ai.usage.text.input_tokens': 2,
                    'gen_ai.input.messages': [
                        {'role': 'user', 'parts': [{'content': 'Hi', 'type': 'text'}], 'name': None}
                    ],
                    'gen_ai.output.messages': [
                        {
                            'role': 'assistant',
                            'parts': [{'content': '{"answer":"Hello! How can I help you today?"}', 'type': 'text'}],
                            'finish_reason': 'stop',
                            'name': None,
                        }
                    ],
                    'gen_ai.response.model': 'gemini-2.5-flash',
                    'gen_ai.system': 'gemini',
                    'operation.cost': 0.0001781,
                },
            }
        ]
    )


def test_legacy_google_genai_scope(exporter: TestExporter) -> None:
    """Retain the chat attributes and specific scope for instrumentor versions before 1.2b0."""
    from opentelemetry.sdk.util.instrumentation import InstrumentationScope
    from opentelemetry.trace import get_tracer

    tracer = get_tracer(
        'opentelemetry.util.genai.handler',
        '1.1b0',
        schema_url='https://example.com/schema',
        attributes={'source': 'legacy'},
    )
    with tracer.start_as_current_span(
        'generate_content gemini-test',
        attributes={'gen_ai.provider.name': 'gemini', 'gen_ai.operation.name': 'generate_content'},
    ):
        pass

    [span] = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert span['attributes']['gen_ai.operation.name'] == 'chat'
    assert span['attributes']['gen_ai.system'] == 'gemini'
    assert exporter.exported_spans[0].instrumentation_scope == InstrumentationScope(
        'opentelemetry.instrumentation.google_genai', '1.1b0', 'https://example.com/schema', {'source': 'legacy'}
    )


@pytest.mark.anyio
@pytest.mark.parametrize('async_client', [False, True])
@pytest.mark.parametrize('stream', [False, True])
async def test_google_genai_estimated_cost(exporter: TestExporter, async_client: bool, stream: bool) -> None:
    pytest.importorskip('genai_prices')
    from google.genai import Client, types

    usage = {
        'promptTokenCount': 1000,
        'cachedContentTokenCount': 400,
        'candidatesTokenCount': 100,
        'thoughtsTokenCount': 200,
    }

    def respond(_request: httpx.Request) -> httpx.Response:
        if stream:
            # Gemini reports cumulative usage on successive chunks.
            chunks = [
                {'candidates': [{'content': {'parts': [{'text': 'hello'}]}}], 'usageMetadata': usage},
                {'modelVersion': 'gemini-2.5-flash', 'usageMetadata': usage},
            ]
            return httpx.Response(
                200,
                headers={'content-type': 'text/event-stream'},
                text=''.join(f'data: {json.dumps(chunk)}\n\n' for chunk in chunks),
            )
        return httpx.Response(
            200,
            json={
                'modelVersion': 'gemini-2.5-flash',
                'candidates': [{'content': {'parts': [{'text': 'hello'}]}}],
                'usageMetadata': usage,
            },
        )

    logfire.instrument_google_genai()
    client = Client(
        api_key='test',
        http_options=types.HttpOptions(
            client_args={'transport': httpx.MockTransport(respond)},
            async_client_args={'transport': httpx.MockTransport(respond)},
        ),
    )
    model = 'unpriced-model-alias'
    if async_client:
        async with client.aio as aio:
            if stream:
                responses = await aio.models.generate_content_stream(model=model, contents='Hi')  # pyright: ignore[reportUnknownMemberType]
                parts = [part async for part in responses]
                assert parts[0].text == 'hello'
            else:
                response = await aio.models.generate_content(model=model, contents='Hi')  # pyright: ignore[reportUnknownMemberType]
                assert response.text == 'hello'
    else:
        with client:
            if stream:
                responses = client.models.generate_content_stream(model=model, contents='Hi')  # pyright: ignore[reportUnknownMemberType]
                assert list(responses)[0].text == 'hello'
            else:
                response = client.models.generate_content(model=model, contents='Hi')  # pyright: ignore[reportUnknownMemberType]
                assert response.text == 'hello'

    [span] = exporter.exported_spans_as_dict(parse_json_attributes=True)
    attrs = span['attributes']
    assert attrs['gen_ai.usage.input_tokens'] == 1000
    assert attrs['gen_ai.usage.output_tokens'] == 300
    # 600 uncached input tokens, 400 cached input tokens, and 300 output tokens including thinking.
    assert attrs['operation.cost'] == pytest.approx(0.000942)


@pytest.mark.parametrize('case', ['known_cost', 'request_model', 'unknown_model', 'missing_pricing', 'missing_usage'])
def test_google_genai_cost_is_optional(exporter: TestExporter, case: str) -> None:
    from opentelemetry.trace import get_tracer

    attributes: dict[str, str | int | float] = {
        'gen_ai.provider.name': 'gemini',
        'gen_ai.operation.name': 'generate_content',
        'gen_ai.request.model': 'gemini-2.5-flash',
    }
    if case != 'missing_usage':
        attributes.update({'gen_ai.usage.input_tokens': 1000, 'gen_ai.usage.output_tokens': 300})
    if case == 'unknown_model':
        attributes['gen_ai.request.model'] = 'unpriced-test-model'
    if case == 'known_cost':
        attributes['operation.cost'] = 0.0

    tracer = get_tracer('opentelemetry.instrumentation.google_genai')
    with mock.patch.dict('sys.modules', {'genai_prices': None} if case == 'missing_pricing' else {}):
        with tracer.start_as_current_span('generate_content', attributes=attributes):
            pass

    [span] = exporter.exported_spans_as_dict(parse_json_attributes=True)
    if case == 'known_cost':
        assert span['attributes']['operation.cost'] == 0.0
    elif case == 'request_model':
        assert span['attributes']['operation.cost'] == pytest.approx(0.00105)
    else:
        assert 'operation.cost' not in span['attributes']
    if case != 'missing_usage':
        assert span['attributes']['gen_ai.usage.input_tokens'] == 1000
        assert span['attributes']['gen_ai.usage.output_tokens'] == 300


def test_non_gemini_util_genai_span_not_transformed(exporter: TestExporter) -> None:
    """A non-Gemini span under the shared `opentelemetry.util.genai.handler` scope is left untouched.

    Guards against the chat transform accidentally rewriting spans from other (future)
    util.genai-based integrations that happen to share the scope.
    """
    from opentelemetry.trace import get_tracer

    tracer = get_tracer('opentelemetry.util.genai.handler')
    with tracer.start_as_current_span(
        'generate_content',
        attributes={
            'gen_ai.provider.name': 'openai',
            'gen_ai.operation.name': 'generate_content',
        },
    ):
        pass

    [span] = exporter.exported_spans_as_dict(parse_json_attributes=True)
    # The operation name is preserved (not rewritten to 'chat') and no chat json_schema is injected.
    assert span['attributes']['gen_ai.operation.name'] == 'generate_content'
    assert 'logfire.json_schema' not in span['attributes']


def test_instrument_google_genai_without_capture_setting() -> None:
    env_var = 'OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT'
    with patch.dict(os.environ):
        os.environ.pop(env_var)
        logfire.instrument_google_genai()
        assert env_var not in os.environ


@pytest.mark.vcr('test_instrument_google_genai.yaml')
def test_instrument_google_genai_emit_event_opt_in(capfire: CaptureLogfire) -> None:
    from google.genai import Client, types

    # The instrumentation force-sets OTEL_INSTRUMENTATION_GENAI_EMIT_EVENT=true; if the user set it
    # explicitly, that choice should survive so they can opt back into the event log. Unlike
    # test_instrument_google_genai (which leaves it at the SPAN_ONLY default and gets no event), a request
    # here should actually emit the event, proving the setting is honoured at request time.
    env_var = 'OTEL_INSTRUMENTATION_GENAI_EMIT_EVENT'
    with patch.dict(os.environ, {env_var: 'true'}):
        logfire.instrument_google_genai()
        assert os.environ[env_var] == 'true'

        client = Client()

        def get_current_weather(location: str) -> str:
            """Returns the current weather.

            Args:
              location: The city and state, e.g. San Francisco, CA
            """
            return 'rainy'

        with warnings.catch_warnings():
            # generate_content itself produces this warning, but only with pydantic 2.9.2 and python 3.13.
            warnings.filterwarnings('ignore', category=UserWarning)

            client.models.generate_content(  # type: ignore
                model='gemini-2.0-flash-001',
                contents=[
                    'What is the weather like in Boston?',
                    types.Part.from_bytes(data=b'123', mime_type='text/plain'),
                ],
                config=types.GenerateContentConfig(
                    tools=[get_current_weather],
                    system_instruction=[types.Part.from_text(text='help')],
                ),
            )

    [log] = capfire.log_exporter.exported_logs_as_dicts()
    assert log['attributes']['gen_ai.operation.name'] == 'generate_content'


GATEWAY_COST_BLOCK = {'logfire_ai_gateway': {'cost': '0.0256'}}


def gateway_client(final_parts: list[dict[str, Any]], headers: dict[str, str]) -> Any:
    """A client for a fake AI Gateway. A stream sends a first chunk, then the final chunk with `final_parts`."""
    from google.genai import Client, types

    def handler(request: httpx.Request) -> httpx.Response:
        final = {
            'candidates': [{'content': {'role': 'model', 'parts': final_parts}, 'finishReason': 'STOP'}],
            'usageMetadata': {'promptTokenCount': 7, 'candidatesTokenCount': 249, 'totalTokenCount': 256},
            'modelVersion': 'gemini-2.5-flash',
        }
        if not request.url.path.endswith(':streamGenerateContent'):
            return httpx.Response(200, json=final, headers=headers)
        first = {
            'candidates': [{'content': {'role': 'model', 'parts': [{'text': 'Hi'}]}}],
            'modelVersion': 'gemini-2.5-flash',
        }
        body = ''.join(f'data: {json.dumps(chunk)}\r\n\r\n' for chunk in (first, final))
        return httpx.Response(200, text=body, headers={'content-type': 'text/event-stream', **headers})

    transport = httpx.MockTransport(handler)
    return Client(
        http_options=types.HttpOptions(client_args={'transport': transport}, async_client_args={'transport': transport})
    )


def call_gemini(client: Any, stream: bool, use_async: bool) -> None:
    kwargs: dict[str, Any] = {'model': 'gemini-2.5-flash', 'contents': 'Say hi'}
    if not use_async:
        if stream:
            list(client.models.generate_content_stream(**kwargs))
        else:
            client.models.generate_content(**kwargs)
        return

    async def run() -> None:
        if stream:
            [chunk async for chunk in await client.aio.models.generate_content_stream(**kwargs)]
        else:
            await client.aio.models.generate_content(**kwargs)

    asyncio.run(run())


def span_cost(exporter: TestExporter) -> object:
    [span] = exporter.exported_spans_as_dict()
    return span['attributes'].get('operation.cost')


@pytest.mark.parametrize('use_async', [False, True], ids=['sync', 'async'])
@pytest.mark.parametrize('stream', [False, True], ids=['buffered', 'stream'])
def test_gateway_cost(exporter: TestExporter, stream: bool, use_async: bool) -> None:
    """A non-streamed response has the cost in a header, and a stream in `part_metadata` of its final part."""
    logfire.instrument_google_genai()
    if stream:
        client = gateway_client([{'text': '!', 'thoughtSignature': 'c2ln', 'partMetadata': GATEWAY_COST_BLOCK}], {})
    else:
        client = gateway_client([{'text': 'Hi!'}], {'Logfire-AI-Gateway-Cost': '0.0125USD'})

    call_gemini(client, stream, use_async)

    assert span_cost(exporter) == (0.0256 if stream else 0.0125)


def test_gateway_cost_on_added_empty_part(exporter: TestExporter) -> None:
    """When the final chunk has no parts, the gateway adds an empty text part to carry the cost."""
    logfire.instrument_google_genai()
    call_gemini(gateway_client([{'text': '', 'partMetadata': GATEWAY_COST_BLOCK}], {}), stream=True, use_async=False)
    assert span_cost(exporter) == 0.0256


@pytest.mark.parametrize('stream', [False, True], ids=['buffered', 'stream'])
def test_no_gateway_cost(exporter: TestExporter, stream: bool) -> None:
    pytest.importorskip('genai_prices')
    logfire.instrument_google_genai()
    call_gemini(gateway_client([{'text': 'Hi!', 'partMetadata': {'other': 1}}], {}), stream, use_async=False)
    assert span_cost(exporter) == pytest.approx(0.0006246)


@pytest.mark.parametrize('stream', [False, True], ids=['buffered', 'stream'])
def test_internal_exception_in_gateway_cost_keeps_the_response(
    exporter: TestExporter, caplog: pytest.LogCaptureFixture, stream: bool
) -> None:
    pytest.importorskip('genai_prices')
    logfire.instrument_google_genai()
    client = gateway_client([{'text': '!'}], {})
    with patch(
        'logfire._internal.integrations.google_genai._gateway_cost', side_effect=RuntimeError('cost lookup failed')
    ):
        if stream:
            response_text = ''.join(
                chunk.text for chunk in client.models.generate_content_stream(model='gemini-2.5-flash', contents='Hi')
            )
        else:
            response_text = client.models.generate_content(model='gemini-2.5-flash', contents='Hi').text

    assert response_text == ('Hi!' if stream else '!')
    assert 'Caught an internal error in Logfire' in caplog.text
    assert 'cost lookup failed' in caplog.text
    [span] = exporter.exported_spans_as_dict()
    assert span['attributes']['gen_ai.usage.input_tokens'] == 7
    assert span['attributes']['gen_ai.usage.output_tokens'] == 249
    assert span['attributes']['operation.cost'] == pytest.approx(0.0006246)
