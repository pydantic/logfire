from __future__ import annotations

import sys
from contextlib import closing
from dataclasses import replace
from importlib import import_module
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from unittest import mock

import opentelemetry.instrumentation as instrumentation
import pytest
from botocore import UNSIGNED
from botocore.awsrequest import AWSPreparedRequest, AWSResponse
from botocore.compat import HTTPHeaders
from botocore.config import Config
from botocore.exceptions import ClientError
from botocore.session import get_session
from botocore.stub import Stubber
from inline_snapshot import snapshot
from opentelemetry.instrumentation.botocore import BotocoreInstrumentor
from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor
from opentelemetry.sdk.metrics.export import ExponentialHistogram, Histogram, InMemoryMetricReader
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.semconv._incubating.attributes import gen_ai_attributes
from opentelemetry.trace import Span, SpanKind, StatusCode
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from urllib3 import HTTPResponse

import logfire
from logfire.testing import TestExporter

if TYPE_CHECKING:
    from mypy_boto3_bedrock_runtime import BedrockRuntimeClient
    from mypy_boto3_s3 import S3Client


def test_instrument_botocore_uses_local_provider(config_kwargs: dict[str, Any]) -> None:
    exporter = TestExporter()
    kwargs: dict[str, Any] = {
        **config_kwargs,
        'additional_span_processors': [SimpleSpanProcessor(exporter)],
    }
    local = logfire.configure(local=True, **kwargs)
    local.instrument_botocore()
    try:
        client = cast(
            'S3Client',
            get_session().create_client(
                's3',
                endpoint_url='https://s3.amazonaws.com',
                region_name='us-east-1',
                aws_access_key_id='testing',
                aws_secret_access_key='testing',
                config=Config(signature_version=UNSIGNED),
            ),
        )
        with closing(client), Stubber(client) as stubber:
            stubber.add_response('list_buckets', {'Buckets': [], 'ResponseMetadata': {'HTTPStatusCode': 200}})
            stubber.add_client_error(
                'head_bucket',
                service_error_code='NoSuchBucket',
                service_message='Missing bucket',
                http_status_code=404,
                expected_params={'Bucket': 'missing'},
            )
            with local.span('AWS work'):
                client.list_buckets()
                with pytest.raises(ClientError):
                    client.head_bucket(Bucket='missing')
    finally:
        BotocoreInstrumentor().uninstrument()

    client_spans = [
        span
        for span in exporter.exported_spans
        if span.kind == SpanKind.CLIENT and (span.attributes or {}).get('logfire.span_type') != 'pending_span'
    ]
    assert [span.status.status_code for span in client_spans] == [StatusCode.UNSET, StatusCode.ERROR]
    assert exporter.exported_spans_as_dict(include_instrumentation_scope=True) == snapshot(
        [
            {
                'name': 'S3.ListBuckets',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 3000000000,
                'instrumentation_scope': 'opentelemetry.instrumentation.botocore',
                'attributes': {
                    'rpc.system': 'aws-api',
                    'rpc.service': 'S3',
                    'rpc.method': 'ListBuckets',
                    'cloud.region': 'us-east-1',
                    'server.address': 's3.amazonaws.com',
                    'server.port': 443,
                    'logfire.span_type': 'span',
                    'logfire.msg': 'S3.ListBuckets',
                    'http.status_code': 200,
                },
            },
            {
                'name': 'S3.HeadBucket',
                'context': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 4000000000,
                'end_time': 6000000000,
                'instrumentation_scope': 'opentelemetry.instrumentation.botocore',
                'attributes': {
                    'rpc.system': 'aws-api',
                    'rpc.service': 'S3',
                    'rpc.method': 'HeadBucket',
                    'cloud.region': 'us-east-1',
                    'server.address': 's3.amazonaws.com',
                    'server.port': 443,
                    'logfire.span_type': 'span',
                    'logfire.msg': 'S3.HeadBucket',
                    'http.status_code': 404,
                    'logfire.level_num': 17,
                },
                'events': [
                    {
                        'name': 'exception',
                        'timestamp': 5000000000,
                        'attributes': {
                            'exception.type': 'botocore.errorfactory.NoSuchBucket',
                            'exception.message': 'An error occurred (NoSuchBucket) when calling the HeadBucket operation: Missing bucket',
                            'exception.stacktrace': 'botocore.errorfactory.NoSuchBucket: An error occurred (NoSuchBucket) when calling the HeadBucket operation: Missing bucket',
                            'exception.escaped': 'False',
                        },
                    }
                ],
            },
            {
                'name': 'AWS work',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 7000000000,
                'instrumentation_scope': 'logfire',
                'attributes': {
                    'code.filepath': 'test_botocore.py',
                    'code.function': 'test_instrument_botocore_uses_local_provider',
                    'code.lineno': 123,
                    'logfire.msg_template': 'AWS work',
                    'logfire.msg': 'AWS work',
                    'logfire.span_type': 'span',
                },
            },
        ]
    )


@pytest.mark.parametrize('missing_cache_constants', [False, True])
def test_instrument_botocore_uses_local_bedrock_providers(
    config_kwargs: dict[str, Any],
    exporter: TestExporter,
    logs_exporter: InMemoryLogRecordExporter,
    monkeypatch: pytest.MonkeyPatch,
    missing_cache_constants: bool,
) -> None:
    if missing_cache_constants:
        monkeypatch.delattr(gen_ai_attributes, 'GEN_AI_USAGE_CACHE_CREATION_INPUT_TOKENS', raising=False)
        monkeypatch.delattr(gen_ai_attributes, 'GEN_AI_USAGE_CACHE_READ_INPUT_TOKENS', raising=False)
    # Exercise the lazy import even if an earlier test already loaded the extension.
    monkeypatch.delitem(sys.modules, 'opentelemetry.instrumentation.botocore.extensions.bedrock', raising=False)
    monkeypatch.setenv('OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT', 'true')
    reader = InMemoryMetricReader()
    local_exporter = InMemoryLogRecordExporter()
    kwargs: dict[str, Any] = {
        **config_kwargs,
        'metrics': logfire.MetricsOptions(additional_readers=[reader]),
        'scrubbing': logfire.ScrubbingOptions(extra_patterns=['content']),
        'advanced': replace(
            config_kwargs['advanced'], log_record_processors=[SimpleLogRecordProcessor(local_exporter)]
        ),
    }
    local = logfire.configure(local=True, **kwargs)
    local.instrument_botocore()
    try:
        client = cast(
            'BedrockRuntimeClient',
            get_session().create_client(
                'bedrock-runtime',
                region_name='us-east-1',
                aws_access_key_id='testing',
                aws_secret_access_key='testing',
            ),
        )
        with closing(client), Stubber(client) as stubber:
            stubber.add_response(
                'converse',
                {
                    'output': {'message': {'role': 'assistant', 'content': [{'text': 'Hello'}]}},
                    'stopReason': 'end_turn',
                    'usage': {
                        'inputTokens': 10,
                        'outputTokens': 5,
                        'totalTokens': 15,
                        'cacheReadInputTokens': 3,
                        'cacheWriteInputTokens': 2,
                    },
                    'metrics': {'latencyMs': 1},
                    'ResponseMetadata': {'HTTPStatusCode': 200},
                },
            )
            client.converse(
                modelId='anthropic.claude-3-haiku-20240307-v1:0',
                messages=[{'role': 'user', 'content': [{'text': 'Local question'}]}],
            )
    finally:
        BotocoreInstrumentor().uninstrument()

    spans = exporter.exported_spans_as_dict()
    assert len(spans) == 1
    assert spans[0]['attributes']['gen_ai.usage.cache_read.input_tokens'] == 3
    assert spans[0]['attributes']['gen_ai.usage.cache_creation.input_tokens'] == 2

    data = reader.get_metrics_data()
    assert data is not None
    token_usage = next(
        metric
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
        if metric.name == 'gen_ai.client.token.usage'
    )
    assert isinstance(token_usage.data, (Histogram, ExponentialHistogram))
    assert {(point.attributes or {})['gen_ai.token.type']: point.sum for point in token_usage.data.data_points} == {
        'input': 10,
        'output': 5,
    }

    assert not logs_exporter.get_finished_logs()
    local_records = local_exporter.get_finished_logs()
    assert {record.log_record.event_name for record in local_records} == {'gen_ai.user.message', 'gen_ai.choice'}
    for record in local_records:
        assert 'logfire.scrubbed' in (record.log_record.attributes or {})
        body = str(record.log_record.body)
        assert 'Local question' not in body
        assert 'Hello' not in body


def test_instrument_botocore_preserves_existing_semantic_conventions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        gen_ai_attributes, 'GEN_AI_USAGE_CACHE_CREATION_INPUT_TOKENS', 'existing.creation', raising=False
    )
    monkeypatch.setattr(gen_ai_attributes, 'GEN_AI_USAGE_CACHE_READ_INPUT_TOKENS', 'existing.read', raising=False)
    logfire.instrument_botocore()
    try:
        assert getattr(gen_ai_attributes, 'GEN_AI_USAGE_CACHE_CREATION_INPUT_TOKENS') == 'existing.creation'
        assert getattr(gen_ai_attributes, 'GEN_AI_USAGE_CACHE_READ_INPUT_TOKENS') == 'existing.read'
    finally:
        BotocoreInstrumentor().uninstrument()


def test_missing_opentelemetry_dependency() -> None:
    with mock.patch.dict('sys.modules', {'opentelemetry.instrumentation.botocore': None}):
        sys.modules.pop('logfire._internal.integrations.botocore', None)
        with pytest.raises(RuntimeError) as exc_info:
            logfire.instrument_botocore()
        assert isinstance(exc_info.value.__context__, ModuleNotFoundError)


@pytest.mark.parametrize(
    'statement, error_type, missing_name',
    [
        ('from math import missing_botocore_symbol', ImportError, 'math'),
        ('import missing_botocore_transport', ModuleNotFoundError, 'missing_botocore_transport'),
    ],
)
def test_broken_opentelemetry_dependency(
    tmp_path: Path, statement: str, error_type: type[ImportError], missing_name: str
) -> None:
    (tmp_path / 'botocore.py').write_text(statement + '\n')
    with mock.patch.dict(sys.modules), mock.patch.object(instrumentation, '__path__', [str(tmp_path)]):
        sys.modules.pop('opentelemetry.instrumentation.botocore', None)
        sys.modules.pop('logfire._internal.integrations.botocore', None)
        with pytest.raises(error_type) as exc_info:
            logfire.instrument_botocore()
        assert exc_info.value.name == missing_name


@pytest.mark.parametrize('distributed_tracing', [None, False, True])
@pytest.mark.parametrize('custom_propagator', [False, True])
def test_botocore_hooks_and_propagator_on_existing_client(
    exporter: TestExporter,
    monkeypatch: pytest.MonkeyPatch,
    config_kwargs: dict[str, Any],
    distributed_tracing: bool | None,
    custom_propagator: bool,
) -> None:
    client = cast(
        'S3Client',
        get_session().create_client(
            's3',
            region_name='us-east-1',
            aws_access_key_id='testing',
            aws_secret_access_key='testing',
            config=Config(signature_version=UNSIGNED),
        ),
    )
    kwargs: dict[str, Any] = {**config_kwargs, 'distributed_tracing': distributed_tracing}
    logfire.configure(**kwargs)
    requests: list[tuple[str, str, dict[str, Any]]] = []
    responses: list[dict[str, Any] | None] = []
    headers: list[dict[str, Any]] = []

    def request_hook(span: Span, service: str, operation: str, params: dict[str, Any]) -> None:
        assert span.is_recording()
        requests.append((service, operation, params))
        span.set_attribute('hook.called', True)

    def response_hook(span: Span, service: str, operation: str, result: dict[str, Any] | None) -> None:
        assert span.is_recording()
        assert (service, operation) == ('s3', 'ListBuckets')
        responses.append(result)

    def send(request: AWSPreparedRequest, **kwargs: Any) -> AWSResponse:
        headers.append(dict(request.headers))
        return AWSResponse(
            request.url,
            200,
            HTTPHeaders(),
            HTTPResponse(
                body=BytesIO(b'<ListAllMyBucketsResult><Buckets/></ListAllMyBucketsResult>'),
                preload_content=False,
            ),
        )

    instrumentor = BotocoreInstrumentor()
    # Upstream retains the propagator on its singleton after uninstrumenting.
    monkeypatch.setattr(instrumentor, 'propagator', instrumentor.propagator)
    with closing(client):
        # Botocore's before-send event accepts a response, despite the stub's None return type.
        client.meta.events.register('before-send.s3.ListBuckets', send)  # pyright: ignore[reportArgumentType]
        options = {'propagator': TraceContextTextMapPropagator()} if custom_propagator else {}
        logfire.instrument_botocore(request_hook=request_hook, response_hook=response_hook, **options)
        try:
            result = client.list_buckets()
        finally:
            instrumentor.uninstrument()

    assert requests == [('s3', 'ListBuckets', {})]
    assert len(responses) == 1
    assert responses[0] is result
    assert result['Buckets'] == []
    if custom_propagator:
        assert headers[0]['traceparent'].startswith(b'00-00000000000000000000000000000001-')
        assert 'X-Amzn-Trace-Id' not in headers[0]
    else:
        assert headers[0]['X-Amzn-Trace-Id'].startswith(b'Root=1-00000000-000000000000000000000001;Parent=')
        assert 'traceparent' not in headers[0]
    spans = exporter.exported_spans_as_dict()
    assert len(spans) == 1
    assert spans[0]['attributes']['hook.called'] is True


@pytest.mark.parametrize('aws_error', [False, True])
def test_internal_exception_in_botocore_hooks(
    aws_error: bool, caplog: pytest.LogCaptureFixture, exporter: TestExporter
) -> None:
    calls: list[str] = []

    def request_hook(span: Span, service: str, operation: str, params: dict[str, Any]) -> None:
        calls.append('request')
        raise RuntimeError('request hook failed')

    def response_hook(span: Span, service: str, operation: str, result: dict[str, Any] | None) -> None:
        calls.append('response')
        raise RuntimeError('response hook failed')

    client = cast(
        'S3Client',
        get_session().create_client(
            's3',
            region_name='us-east-1',
            aws_access_key_id='testing',
            aws_secret_access_key='testing',
        ),
    )
    with closing(client), Stubber(client) as stubber:
        logfire.instrument_botocore(request_hook=request_hook, response_hook=response_hook)
        try:
            if aws_error:
                stubber.add_client_error('list_buckets', service_error_code='AccessDenied', http_status_code=403)
                with pytest.raises(ClientError) as exc:
                    client.list_buckets()
                assert exc.value.response.get('Error', {}).get('Code') == 'AccessDenied'
            else:
                stubber.add_response('list_buckets', {'Buckets': []})
                assert client.list_buckets()['Buckets'] == []
            stubber.assert_no_pending_responses()
        finally:
            BotocoreInstrumentor().uninstrument()

    assert calls == ['request', 'response']
    assert [str(record.exc_info[1]) for record in caplog.records if record.exc_info] == [
        'request hook failed',
        'response hook failed',
    ]
    completed_spans = [
        span for span in exporter.exported_spans if (span.attributes or {}).get('logfire.span_type') != 'pending_span'
    ]
    assert len(completed_spans) == 1
    expected_status = StatusCode.ERROR if aws_error else StatusCode.UNSET
    assert completed_spans[0].status.status_code == expected_status


def test_botocore_without_incubating_gen_ai_module(monkeypatch: pytest.MonkeyPatch, exporter: TestExporter) -> None:
    incubating_attributes = import_module('opentelemetry.semconv._incubating.attributes')
    monkeypatch.delattr(incubating_attributes, 'gen_ai_attributes')
    monkeypatch.setitem(sys.modules, 'opentelemetry.semconv._incubating.attributes.gen_ai_attributes', None)
    client = cast(
        'S3Client',
        get_session().create_client(
            's3', region_name='us-east-1', aws_access_key_id='testing', aws_secret_access_key='testing'
        ),
    )
    with closing(client), Stubber(client) as stubber:
        stubber.add_response('list_buckets', {'Buckets': []})
        logfire.instrument_botocore()
        try:
            assert client.list_buckets()['Buckets'] == []
        finally:
            BotocoreInstrumentor().uninstrument()
    assert [span['name'] for span in exporter.exported_spans_as_dict()] == ['S3.ListBuckets']


@pytest.mark.parametrize(
    'statement, error_type, missing_name',
    [
        ('from math import missing_gen_ai_symbol', ImportError, 'math'),
        ('import missing_gen_ai_dependency', ModuleNotFoundError, 'missing_gen_ai_dependency'),
    ],
)
def test_botocore_preserves_incubating_import_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    statement: str,
    error_type: type[ImportError],
    missing_name: str,
) -> None:
    (tmp_path / 'gen_ai_attributes.py').write_text(statement + '\n')
    incubating_attributes = import_module('opentelemetry.semconv._incubating.attributes')
    monkeypatch.delattr(incubating_attributes, 'gen_ai_attributes')
    monkeypatch.setattr(incubating_attributes, '__path__', [str(tmp_path)])
    with mock.patch.dict(sys.modules):
        sys.modules.pop('opentelemetry.semconv._incubating.attributes.gen_ai_attributes', None)
        with pytest.raises(error_type) as exc:
            logfire.instrument_botocore()
        assert exc.value.name == missing_name
