from __future__ import annotations

from typing import Any, cast
from unittest import mock

import pytest
import requests
import urllib3
from dirty_equals import IsFloat, IsNumeric
from inline_snapshot import snapshot
from opentelemetry.instrumentation.requests import RequestsInstrumentor
from opentelemetry.instrumentation.urllib3 import RequestInfo, URLLib3Instrumentor
from opentelemetry.trace import Span
from opentelemetry.util.http import redact_url

import logfire
from logfire.testing import TestExporter


@pytest.fixture
def instrument_urllib3():
    logfire.instrument_urllib3()
    yield
    URLLib3Instrumentor().uninstrument()


@pytest.mark.vcr()
def test_urllib3_instrumentation(exporter: TestExporter, instrument_urllib3: None):
    with logfire.span('test span'):
        response = urllib3.PoolManager().request('GET', 'https://httpbin.org/status/200')

    assert response.status == 200
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'GET',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 3000000000,
                'attributes': {
                    'http.method': 'GET',
                    'http.request.method': 'GET',
                    'http.url': 'https://httpbin.org/status/200',
                    'url.full': 'https://httpbin.org/status/200',
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET httpbin.org/status/200',
                    'http.status_code': 200,
                    'http.response.status_code': 200,
                    'logfire.metrics': {
                        'http.client.duration': {
                            'details': [
                                {
                                    'attributes': {
                                        'http.host': 'httpbin.org',
                                        'http.method': 'GET',
                                        'http.scheme': 'https',
                                        'http.status_code': 200,
                                        'net.peer.name': 'httpbin.org',
                                        'net.peer.port': 443,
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
                                        'http.request.method': 'GET',
                                        'http.response.status_code': 200,
                                        'server.address': 'httpbin.org',
                                        'server.port': 443,
                                    },
                                    'total': IsFloat(),
                                }
                            ],
                            'total': IsFloat(),
                        },
                        'http.client.request.size': {
                            'details': [
                                {
                                    'attributes': {
                                        'http.host': 'httpbin.org',
                                        'http.method': 'GET',
                                        'http.scheme': 'https',
                                        'http.status_code': 200,
                                        'net.peer.name': 'httpbin.org',
                                        'net.peer.port': 443,
                                    },
                                    'total': 0,
                                }
                            ],
                            'total': 0,
                        },
                        'http.client.request.body.size': {
                            'details': [
                                {
                                    'attributes': {
                                        'http.request.method': 'GET',
                                        'http.response.status_code': 200,
                                        'server.address': 'httpbin.org',
                                        'server.port': 443,
                                    },
                                    'total': 0,
                                }
                            ],
                            'total': 0,
                        },
                        'http.client.response.size': {
                            'details': [
                                {
                                    'attributes': {
                                        'http.host': 'httpbin.org',
                                        'http.method': 'GET',
                                        'http.scheme': 'https',
                                        'http.status_code': 200,
                                        'net.peer.name': 'httpbin.org',
                                        'net.peer.port': 443,
                                    },
                                    'total': 0,
                                }
                            ],
                            'total': 0,
                        },
                        'http.client.response.body.size': {
                            'details': [
                                {
                                    'attributes': {
                                        'http.request.method': 'GET',
                                        'http.response.status_code': 200,
                                        'server.address': 'httpbin.org',
                                        'server.port': 443,
                                    },
                                    'total': 0,
                                }
                            ],
                            'total': 0,
                        },
                    },
                    'http.target': '/status/200',
                },
            },
            {
                'name': 'test span',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 4000000000,
                'attributes': {
                    'code.filepath': 'test_urllib3.py',
                    'code.function': 'test_urllib3_instrumentation',
                    'code.lineno': 123,
                    'logfire.msg_template': 'test span',
                    'logfire.msg': 'test span',
                    'logfire.span_type': 'span',
                    'logfire.metrics': {
                        'http.client.duration': {
                            'details': [
                                {
                                    'attributes': {
                                        'http.host': 'httpbin.org',
                                        'http.method': 'GET',
                                        'http.scheme': 'https',
                                        'http.status_code': 200,
                                        'net.peer.name': 'httpbin.org',
                                        'net.peer.port': 443,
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
                                        'http.request.method': 'GET',
                                        'http.response.status_code': 200,
                                        'server.address': 'httpbin.org',
                                        'server.port': 443,
                                    },
                                    'total': IsFloat(),
                                }
                            ],
                            'total': IsFloat(),
                        },
                        'http.client.request.size': {
                            'details': [
                                {
                                    'attributes': {
                                        'http.host': 'httpbin.org',
                                        'http.method': 'GET',
                                        'http.scheme': 'https',
                                        'http.status_code': 200,
                                        'net.peer.name': 'httpbin.org',
                                        'net.peer.port': 443,
                                    },
                                    'total': 0,
                                }
                            ],
                            'total': 0,
                        },
                        'http.client.request.body.size': {
                            'details': [
                                {
                                    'attributes': {
                                        'http.request.method': 'GET',
                                        'http.response.status_code': 200,
                                        'server.address': 'httpbin.org',
                                        'server.port': 443,
                                    },
                                    'total': 0,
                                }
                            ],
                            'total': 0,
                        },
                        'http.client.response.size': {
                            'details': [
                                {
                                    'attributes': {
                                        'http.host': 'httpbin.org',
                                        'http.method': 'GET',
                                        'http.scheme': 'https',
                                        'http.status_code': 200,
                                        'net.peer.name': 'httpbin.org',
                                        'net.peer.port': 443,
                                    },
                                    'total': 0,
                                }
                            ],
                            'total': 0,
                        },
                        'http.client.response.body.size': {
                            'details': [
                                {
                                    'attributes': {
                                        'http.request.method': 'GET',
                                        'http.response.status_code': 200,
                                        'server.address': 'httpbin.org',
                                        'server.port': 443,
                                    },
                                    'total': 0,
                                }
                            ],
                            'total': 0,
                        },
                    },
                },
            },
        ]
    )


def test_missing_opentelemetry_dependency() -> None:
    with mock.patch.dict('sys.modules', {'opentelemetry.instrumentation.urllib3': None}):
        with pytest.raises(RuntimeError) as exc_info:
            logfire.instrument_urllib3()
        assert str(exc_info.value) == snapshot("""\
`logfire.instrument_urllib3()` requires the `opentelemetry-instrumentation-urllib3` package.
You can install a compatible version with:
    pip install -U 'logfire[urllib3]'\
""")


def test_internal_opentelemetry_import_error() -> None:
    module = 'opentelemetry.instrumentation.urllib3.version'
    with mock.patch.dict('sys.modules', {module: None}):
        with pytest.raises(ModuleNotFoundError) as exc_info:
            logfire.instrument_urllib3()
    assert exc_info.value.name == module


def test_unsupported_opentelemetry_version() -> None:
    with mock.patch('opentelemetry.instrumentation.urllib3.version.__version__', '0.60b0'):
        with pytest.raises(RuntimeError, match='opentelemetry-instrumentation-urllib3 >= 0.61b0'):
            logfire.instrument_urllib3()


def test_url_redaction_with_upstream_filter(exporter: TestExporter):
    secret_url = 'https://alice:secret@example.com/path?sig=sensitive&x=ok'
    logfire.instrument_urllib3(url_filter=redact_url)
    try:
        with mock.patch(
            'urllib3.connectionpool.HTTPConnectionPool._make_request',
            return_value=urllib3.HTTPResponse(status=200),
        ):
            urllib3.HTTPSConnectionPool('example.com').urlopen('GET', secret_url)
        (span,) = exporter.exported_spans_as_dict()
        for key in ('http.url', 'url.full'):
            assert span['attributes'][key] == 'https://REDACTED:REDACTED@example.com/path?sig=REDACTED&x=ok'
    finally:
        URLLib3Instrumentor().uninstrument()


def test_urllib3_default_does_not_install_url_filter() -> None:
    with mock.patch.object(URLLib3Instrumentor, 'instrument') as instrument:
        logfire.instrument_urllib3()
    assert 'url_filter' not in instrument.call_args.kwargs


def test_urllib3_rejects_noncallable_url_filter() -> None:
    with mock.patch.object(URLLib3Instrumentor, 'instrument') as instrument:
        with pytest.raises(TypeError, match='url_filter must be callable'):
            logfire.instrument_urllib3(url_filter=cast(Any, 1))
    instrument.assert_not_called()


def test_urllib3_options_forwarded():
    url_filter = mock.Mock(return_value='https://user:secret@example.com/filtered')
    request_hook = mock.Mock()
    response_hook = mock.Mock()
    tracer_provider = mock.Mock()
    meter_provider = mock.Mock()
    with mock.patch.object(URLLib3Instrumentor, 'instrument') as instrument:
        logfire.instrument_urllib3(
            excluded_urls='health',
            request_hook=request_hook,
            response_hook=response_hook,
            url_filter=url_filter,
            tracer_provider=tracer_provider,
            meter_provider=meter_provider,
            captured_request_headers=['content-type'],
        )
    options = dict(instrument.call_args.kwargs)
    filter_url = options.pop('url_filter')
    assert filter_url('https://example.com/original') == 'https://user:secret@example.com/filtered'
    url_filter.assert_called_once_with('https://example.com/original')
    assert options.pop('request_hook').__wrapped__ is request_hook
    assert options.pop('response_hook').__wrapped__ is response_hook
    assert options == {
        'excluded_urls': 'health',
        'tracer_provider': tracer_provider,
        'meter_provider': meter_provider,
        'captured_request_headers': ['content-type'],
    }


def test_urllib3_hooks_exclusion_and_repeated_installation(exporter: TestExporter, caplog: pytest.LogCaptureFixture):
    pool = urllib3.HTTPSConnectionPool('example.com')

    def request_hook(span: Span, pool: urllib3.HTTPConnectionPool, request: RequestInfo) -> None:
        span.set_attribute('test.request_method', request.method)

    def response_hook(span: Span, pool: urllib3.HTTPConnectionPool, response: urllib3.HTTPResponse) -> None:
        span.set_attribute('test.response_status', response.status)

    logfire.instrument_urllib3(
        excluded_urls='/health',
        url_filter=lambda url: url.split('?', 1)[0],
        request_hook=request_hook,
        response_hook=response_hook,
        captured_request_headers=['x-example'],
        sensitive_headers=['x-example'],
    )
    try:
        logfire.instrument_urllib3(excluded_urls='.*')
        assert 'Attempting to instrument while already instrumented' in caplog.text

        with mock.patch.object(
            pool, '_make_request', side_effect=[urllib3.HTTPResponse(status=200), urllib3.HTTPResponse(status=200)]
        ):
            pool.urlopen('GET', '/health')
            response = pool.urlopen(
                'POST', '/example?private=value', b'private-body', {'X-Example': 'private-credential'}
            )
        assert response.status == 200
        (span,) = exporter.exported_spans_as_dict(parse_json_attributes=True)
        assert span['attributes']['http.url'] == 'https://example.com/example'
        assert span['attributes']['test.request_method'] == 'POST'
        assert span['attributes']['test.response_status'] == 200
        assert span['attributes']['http.request.header.x_example'] == ('[REDACTED]',)
        assert 'private-body' not in repr(span)
        assert 'private-credential' not in repr(span)
    finally:
        URLLib3Instrumentor().uninstrument()


@pytest.mark.parametrize('request_failure', [False, True])
def test_internal_exception_in_urllib3_hooks(
    exporter: TestExporter, caplog: pytest.LogCaptureFixture, request_failure: bool
) -> None:
    calls: list[str] = []

    def request_hook(span: Span, pool: urllib3.HTTPConnectionPool, request: RequestInfo) -> None:
        calls.append('request')
        raise RuntimeError('request hook failed')

    def response_hook(span: Span, pool: urllib3.HTTPConnectionPool, response: urllib3.HTTPResponse) -> None:
        calls.append('response')
        raise RuntimeError('response hook failed')

    error = urllib3.exceptions.ProtocolError('connection dropped')
    logfire.instrument_urllib3(request_hook=request_hook, response_hook=response_hook)
    try:
        with mock.patch.object(
            urllib3.HTTPConnectionPool,
            '_make_request',
            side_effect=error if request_failure else None,
            return_value=urllib3.HTTPResponse(status=200),
        ):
            if request_failure:
                with pytest.raises(urllib3.exceptions.ProtocolError) as exc_info:
                    urllib3.PoolManager().request('GET', 'https://example.com/', retries=False)
                assert exc_info.value is error
            else:
                assert urllib3.PoolManager().request('GET', 'https://example.com/').status == 200
    finally:
        URLLib3Instrumentor().uninstrument()

    assert calls == (['request'] if request_failure else ['request', 'response'])
    assert [str(record.exc_info[1]) for record in caplog.records if record.exc_info] == [
        f'{name} hook failed' for name in calls
    ]
    assert len(exporter.exported_spans_as_dict()) == 1


@pytest.mark.parametrize('request_failure', [False, True])
@pytest.mark.parametrize('invalid_result', [False, True])
def test_internal_exception_in_urllib3_url_filter(
    exporter: TestExporter, caplog: pytest.LogCaptureFixture, request_failure: bool, invalid_result: bool
) -> None:
    url_filter = (
        mock.Mock(return_value=None) if invalid_result else mock.Mock(side_effect=RuntimeError('url filter failed'))
    )
    error = urllib3.exceptions.ProtocolError('connection dropped')
    url = 'https://example.com/path?x=ok'
    logfire.instrument_urllib3(url_filter=url_filter)
    try:
        with mock.patch.object(
            urllib3.HTTPConnectionPool,
            '_make_request',
            side_effect=error if request_failure else None,
            return_value=urllib3.HTTPResponse(status=200),
        ):
            pool = urllib3.HTTPSConnectionPool('example.com')
            if request_failure:
                with pytest.raises(urllib3.exceptions.ProtocolError) as exc_info:
                    pool.urlopen('GET', url, retries=False)
                assert exc_info.value is error
            else:
                assert pool.urlopen('GET', url).status == 200
    finally:
        URLLib3Instrumentor().uninstrument()

    url_filter.assert_called_once_with(url)
    expected_error = 'url_filter must return a string' if invalid_result else 'url filter failed'
    assert [str(record.exc_info[1]) for record in caplog.records if record.exc_info] == [expected_error]
    (span,) = exporter.exported_spans_as_dict()
    assert span['attributes']['http.url'] == url
    assert span['attributes']['url.full'] == url


def test_urllib3_request_failure_restores_context(exporter: TestExporter, instrument_urllib3: None):
    error = urllib3.exceptions.ProtocolError('connection dropped')
    with logfire.span('parent'):
        with mock.patch.object(urllib3.HTTPConnectionPool, '_make_request', side_effect=error):
            with pytest.raises(urllib3.exceptions.ProtocolError) as exc_info:
                urllib3.PoolManager().request('GET', 'https://example.com/', retries=False)
        assert exc_info.value is error
        logfire.info('after request')

    request, after, parent = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert request['parent'] == after['parent'] == parent['context']
    assert request['events'][0]['name'] == 'exception'
    assert request['events'][0]['attributes']['exception.message'] == 'connection dropped'


@pytest.mark.parametrize(
    ('setting', 'expected'),
    [
        ('environment', ('[REDACTED]',)),
        ('disable_capture', None),
        ('disable_redaction', ('example',)),
    ],
)
def test_header_environment_overrides(
    exporter: TestExporter,
    monkeypatch: pytest.MonkeyPatch,
    setting: str,
    expected: tuple[str, ...] | None,
):
    monkeypatch.setenv('OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_CLIENT_REQUEST', 'x-example')
    monkeypatch.setenv('OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_CLIENT_RESPONSE', 'x-example')
    monkeypatch.setenv('OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_SANITIZE_FIELDS', 'x-example')
    if setting == 'disable_capture':
        logfire.instrument_urllib3(captured_request_headers=[], captured_response_headers=[])
    elif setting == 'disable_redaction':
        logfire.instrument_urllib3(sensitive_headers=[])
    else:
        logfire.instrument_urllib3()
    try:
        with mock.patch(
            'urllib3.connectionpool.HTTPConnectionPool._make_request',
            return_value=urllib3.HTTPResponse(status=200, headers={'X-Example': 'example'}),
        ):
            urllib3.PoolManager().request('GET', 'https://example.com/', headers={'X-Example': 'example'})
        (span,) = exporter.exported_spans_as_dict()
        assert span['attributes'].get('http.request.header.x_example') == expected
        assert span['attributes'].get('http.response.header.x_example') == expected
    finally:
        URLLib3Instrumentor().uninstrument()


def test_requests_and_urllib3_instrumentation_coexist(exporter: TestExporter) -> None:
    logfire.instrument_requests()
    logfire.instrument_urllib3()
    try:
        responses = [
            urllib3.HTTPResponse(status=200, body=b'ok', headers={'Content-Length': '2'}),
            urllib3.HTTPResponse(status=200, body=b'ok', headers={'Content-Length': '2'}),
        ]
        with mock.patch.object(urllib3.HTTPConnectionPool, '_make_request', side_effect=responses):
            with requests.Session() as session:
                session.trust_env = False
                response = session.get('http://example.com/requests', stream=True)
                assert response.status_code == 200
                response.close()
            assert urllib3.PoolManager().request('GET', 'http://example.com/urllib3').status == 200

        spans = exporter.exported_spans_as_dict(include_instrumentation_scope=True)
        assert [(span['instrumentation_scope'], span['attributes']['http.url']) for span in spans] == [
            ('opentelemetry.instrumentation.requests', 'http://example.com/requests'),
            ('opentelemetry.instrumentation.urllib3', 'http://example.com/urllib3'),
        ]
    finally:
        URLLib3Instrumentor().uninstrument()
        RequestsInstrumentor().uninstrument()
