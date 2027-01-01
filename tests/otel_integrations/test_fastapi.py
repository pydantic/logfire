from __future__ import annotations

import importlib
import json
import os
from typing import Annotated, Any
from unittest import mock

import pytest
from dirty_equals import IsFloat, IsInt
from inline_snapshot import snapshot
from opentelemetry.propagate import inject
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.trace import SpanKind
from pydantic import BaseModel, Field
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.testclient import TestClient

# FastAPI 0.128.5+ requires pydantic>=2.7
pytest.importorskip('fastapi', reason='FastAPI requires pydantic>=2.7', exc_type=ImportError)

from fastapi import BackgroundTasks, FastAPI, Response, WebSocket
from fastapi.exceptions import HTTPException, RequestValidationError
from fastapi.params import Depends, Header
from fastapi.security import SecurityScopes
from fastapi.staticfiles import StaticFiles

import logfire
import logfire._internal
import logfire._internal.integrations
import logfire._internal.integrations.fastapi
from logfire._internal.main import set_user_attributes_on_raw_span
from logfire.testing import TestExporter


def test_missing_opentelemetry_dependency() -> None:
    with mock.patch.dict('sys.modules', {'opentelemetry.instrumentation.fastapi': None}):
        with pytest.raises(RuntimeError) as exc_info:
            importlib.reload(logfire._internal.integrations.fastapi)
        assert str(exc_info.value) == snapshot("""\
The `logfire.instrument_fastapi()` method requires the `opentelemetry-instrumentation-fastapi` package.
You can install this with:
    pip install 'logfire[fastapi]'\
""")


async def homepage() -> PlainTextResponse:
    logfire.info('inside request handler')
    return PlainTextResponse('middleware test')


async def other_route(
    foo: str,
    bar: int,
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    security_scopes: SecurityScopes,
):
    pass  # pragma: no cover


async def exception():
    raise ValueError('test exception')


async def validation_error():
    raise RequestValidationError([])


async def with_path_param(param: str):
    return {'param': param}


async def get_secret(path_param: str, foo: str, password: str, testauthorization: Annotated[str, Header()]):
    return {'foo': foo, 'password': password, 'testauthorization': testauthorization, 'path_param': path_param}


class Signup(BaseModel):
    username: str
    password: str = Field(min_length=12)


async def signup(body: Signup) -> Signup:  # pragma: no cover
    return body


async def echo_body(request: Request):
    return await request.body()


async def http_exception(code: int):
    raise HTTPException(code)


async def websocket_endpoint(websocket: WebSocket, name: str):
    logfire.info('websocket_endpoint: {name}', name=name)
    await websocket.accept()
    assert (await websocket.receive_text()) == 'ping'
    await websocket.send_text('pong')
    await websocket.close()


def bad_dependency():
    raise ValueError('bad dependency')


async def bad_dependency_route(good: str, bad: Annotated[str, Depends(bad_dependency)]):  # pragma: no cover
    return 'hi'


@pytest.fixture()
def app():
    # Don't define the endpoint functions in this fixture to prevent a qualname with <locals> in it
    # which won't be stripped out of the logfire msg, complicating things in different python versions.
    app = FastAPI()
    first_lvl_app = FastAPI()
    second_lvl_app = FastAPI()
    app.mount('/static', StaticFiles(), name='static')  # https://github.com/pydantic/logfire/issues/288
    app.mount('/first_lvl', first_lvl_app)
    first_lvl_app.mount('/second_lvl', second_lvl_app)

    app.get('/')(homepage)
    app.get('/other', name='other_route_name', operation_id='other_route_operation_id')(other_route)
    app.get('/exception')(exception)
    app.get('/validation_error')(validation_error)
    app.get('/http_exception/{code}')(http_exception)
    app.get('/with_path_param/{param}')(with_path_param)
    app.get('/secret/{path_param}', name='secret')(get_secret)
    app.post('/signup', name='signup')(signup)
    app.get('/bad_dependency_route/{good}')(bad_dependency_route)
    app.websocket('/ws/{name}')(websocket_endpoint)
    first_lvl_app.get('/other', name='other_route_name', operation_id='other_route_operation_id')(other_route)
    second_lvl_app.get('/other', name='other_route_name', operation_id='other_route_operation_id')(other_route)
    return app


@pytest.fixture(autouse=True)  # only applies within this module
def auto_instrument_fastapi(app: FastAPI):
    def request_attributes_mapper(request: Request | WebSocket, attributes: dict[str, Any]) -> dict[str, Any] | None:
        if request.scope['route'].name in ('other_route_name', 'secret', 'signup'):
            attributes['custom_attr'] = 'custom_value'
            return attributes

    # uninstrument at the end of each test
    with logfire.instrument_fastapi(
        app, request_attributes_mapper=request_attributes_mapper, record_send_receive=True, extra_spans=True
    ):
        yield


@pytest.fixture()
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


def test_bad_dependency_route(client: TestClient, exporter: TestExporter) -> None:
    with pytest.raises(ValueError):
        client.get('/bad_dependency_route/good_value')

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'FastAPI arguments',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 7000000000,
                'attributes': {
                    'logfire.msg_template': 'FastAPI arguments',
                    'logfire.msg': 'FastAPI arguments',
                    'logfire.span_type': 'span',
                    'http.method': 'GET',
                    'http.route': '/bad_dependency_route/{good}',
                    'fastapi.route.name': 'bad_dependency_route',
                    'fastapi.route.operation_id': 'null',
                    'logfire.level_num': 17,
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'http.method': {},
                            'http.route': {},
                            'fastapi.route.name': {},
                            'fastapi.route.operation_id': {'type': 'null'},
                        },
                    },
                },
                'events': [
                    {
                        'name': 'exception',
                        'timestamp': 6000000000,
                        'attributes': {
                            'exception.type': 'ValueError',
                            'exception.message': 'bad dependency',
                            'exception.stacktrace': 'ValueError: bad dependency',
                            'exception.escaped': 'True',
                        },
                    }
                ],
            },
            {
                'name': 'GET /bad_dependency_route/{good} http send response.start',
                'context': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 9000000000,
                'end_time': 10000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET /bad_dependency_route/{good} http send response.start',
                    'logfire.level_num': 5,
                    'asgi.event.type': 'http.response.start',
                    'http.status_code': 500,
                    'http.response.status_code': 500,
                    'error.type': '500',
                },
            },
            {
                'name': 'GET /bad_dependency_route/{good} http send response.body',
                'context': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 11000000000,
                'end_time': 12000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET /bad_dependency_route/{good} http send response.body',
                    'logfire.level_num': 5,
                    'asgi.event.type': 'http.response.body',
                },
            },
            {
                'name': 'GET /bad_dependency_route/{good}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 13000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET /bad_dependency_route/good_value',
                    'http.scheme': 'http',
                    'url.scheme': 'http',
                    'http.host': 'testserver',
                    'server.address': 'testserver',
                    'net.host.port': 80,
                    'server.port': 80,
                    'http.flavor': '1.1',
                    'network.protocol.version': '1.1',
                    'http.target': '/bad_dependency_route/good_value',
                    'url.path': '/bad_dependency_route/good_value',
                    'http.url': 'http://testserver/bad_dependency_route/good_value',
                    'http.method': 'GET',
                    'http.request.method': 'GET',
                    'http.server_name': 'testserver',
                    'http.user_agent': 'testclient',
                    'user_agent.original': 'testclient',
                    'net.peer.ip': 'testclient',
                    'client.address': 'testclient',
                    'net.peer.port': 50000,
                    'client.port': 50000,
                    'http.route': '/bad_dependency_route/{good}',
                    'fastapi.route.name': 'bad_dependency_route',
                    'fastapi.route.operation_id': 'null',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {'fastapi.route.name': {}, 'fastapi.route.operation_id': {'type': 'null'}},
                    },
                    'fastapi.arguments.start_timestamp': '1970-01-01T00:00:03.000000Z',
                    'fastapi.arguments.end_timestamp': '1970-01-01T00:00:04.000000Z',
                    'logfire.exception.fingerprint': '0000000000000000000000000000000000000000000000000000000000000000',
                    'http.status_code': 500,
                    'http.response.status_code': 500,
                    'error.type': '500',
                    'logfire.level_num': 17,
                },
                'events': [
                    {
                        'name': 'exception',
                        'timestamp': 8000000000,
                        'attributes': {
                            'exception.type': 'ValueError',
                            'exception.message': 'bad dependency',
                            'exception.stacktrace': 'ValueError: bad dependency',
                            'exception.escaped': 'False',
                        },
                    }
                ],
            },
        ]
    )


def test_404(client: TestClient, exporter: TestExporter) -> None:
    response = client.get('/missing')
    assert response.status_code == 404

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'GET http send response.start',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 3000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET http send response.start',
                    'http.status_code': 404,
                    'asgi.event.type': 'http.response.start',
                    'logfire.level_num': 5,
                    'http.response.status_code': 404,
                },
            },
            {
                'name': 'GET http send response.body',
                'context': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 4000000000,
                'end_time': 5000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET http send response.body',
                    'asgi.event.type': 'http.response.body',
                    'logfire.level_num': 5,
                },
            },
            {
                'name': 'GET',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 6000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET /missing',
                    'http.scheme': 'http',
                    'url.scheme': 'http',
                    'http.host': 'testserver',
                    'server.address': 'testserver',
                    'net.host.port': 80,
                    'server.port': 80,
                    'http.flavor': '1.1',
                    'network.protocol.version': '1.1',
                    'http.target': '/missing',
                    'url.path': '/missing',
                    'http.url': 'http://testserver/missing',
                    'http.method': 'GET',
                    'http.request.method': 'GET',
                    'http.server_name': 'testserver',
                    'http.user_agent': 'testclient',
                    'user_agent.original': 'testclient',
                    'net.peer.ip': 'testclient',
                    'client.address': 'testclient',
                    'net.peer.port': 50000,
                    'client.port': 50000,
                    'http.status_code': 404,
                    'http.response.status_code': 404,
                    'logfire.level_num': 13,
                },
            },
        ]
    )


def test_http_exceptions(client: TestClient, exporter: TestExporter) -> None:
    assert client.get('/http_exception/200').status_code == 200
    assert client.get('/http_exception/400').status_code == 400
    assert client.get('/http_exception/500').status_code == 500

    assert [
        span
        for span in exporter.exported_spans_as_dict(parse_json_attributes=True)
        if span['name'] == 'GET /http_exception/{code}'
    ] == snapshot(
        [
            {
                'name': 'GET /http_exception/{code}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 16000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET /http_exception/200',
                    'http.scheme': 'http',
                    'url.scheme': 'http',
                    'http.host': 'testserver',
                    'server.address': 'testserver',
                    'net.host.port': 80,
                    'server.port': 80,
                    'http.flavor': '1.1',
                    'network.protocol.version': '1.1',
                    'http.target': '/http_exception/200',
                    'url.path': '/http_exception/200',
                    'http.url': 'http://testserver/http_exception/200',
                    'http.method': 'GET',
                    'http.request.method': 'GET',
                    'http.server_name': 'testserver',
                    'http.user_agent': 'testclient',
                    'user_agent.original': 'testclient',
                    'net.peer.ip': 'testclient',
                    'client.address': 'testclient',
                    'net.peer.port': 50000,
                    'client.port': 50000,
                    'http.route': '/http_exception/{code}',
                    'fastapi.route.name': 'http_exception',
                    'fastapi.route.operation_id': 'null',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {'fastapi.route.name': {}, 'fastapi.route.operation_id': {'type': 'null'}},
                    },
                    'fastapi.arguments.start_timestamp': '1970-01-01T00:00:03.000000Z',
                    'fastapi.arguments.end_timestamp': '1970-01-01T00:00:04.000000Z',
                    'fastapi.endpoint_function.start_timestamp': '1970-01-01T00:00:07.000000Z',
                    'fastapi.endpoint_function.end_timestamp': '1970-01-01T00:00:08.000000Z',
                    'http.status_code': 200,
                    'http.response.status_code': 200,
                },
                'events': [
                    {
                        'name': 'exception',
                        'timestamp': 9000000000,
                        'attributes': {
                            'exception.type': 'fastapi.exceptions.HTTPException',
                            'exception.message': '200: OK',
                            'exception.stacktrace': 'fastapi.exceptions.HTTPException: 200: OK',
                            'exception.escaped': 'False',
                            'recorded_by_logfire_fastapi': True,
                            'logfire.exception.fingerprint': '0000000000000000000000000000000000000000000000000000000000000000',
                        },
                    }
                ],
            },
            {
                'name': 'GET /http_exception/{code}',
                'context': {'trace_id': 2, 'span_id': 11, 'is_remote': False},
                'parent': None,
                'start_time': 17000000000,
                'end_time': 32000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET /http_exception/400',
                    'http.scheme': 'http',
                    'url.scheme': 'http',
                    'http.host': 'testserver',
                    'server.address': 'testserver',
                    'net.host.port': 80,
                    'server.port': 80,
                    'http.flavor': '1.1',
                    'network.protocol.version': '1.1',
                    'http.target': '/http_exception/400',
                    'url.path': '/http_exception/400',
                    'http.url': 'http://testserver/http_exception/400',
                    'http.method': 'GET',
                    'http.request.method': 'GET',
                    'http.server_name': 'testserver',
                    'http.user_agent': 'testclient',
                    'user_agent.original': 'testclient',
                    'net.peer.ip': 'testclient',
                    'client.address': 'testclient',
                    'net.peer.port': 50000,
                    'client.port': 50000,
                    'http.route': '/http_exception/{code}',
                    'fastapi.route.name': 'http_exception',
                    'fastapi.route.operation_id': 'null',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {'fastapi.route.name': {}, 'fastapi.route.operation_id': {'type': 'null'}},
                    },
                    'fastapi.arguments.start_timestamp': '1970-01-01T00:00:19.000000Z',
                    'fastapi.arguments.end_timestamp': '1970-01-01T00:00:20.000000Z',
                    'fastapi.endpoint_function.start_timestamp': '1970-01-01T00:00:23.000000Z',
                    'fastapi.endpoint_function.end_timestamp': '1970-01-01T00:00:24.000000Z',
                    'logfire.level_num': 13,
                    'http.status_code': 400,
                    'http.response.status_code': 400,
                },
                'events': [
                    {
                        'name': 'exception',
                        'timestamp': 25000000000,
                        'attributes': {
                            'exception.type': 'fastapi.exceptions.HTTPException',
                            'exception.message': '400: Bad Request',
                            'exception.stacktrace': 'fastapi.exceptions.HTTPException: 400: Bad Request',
                            'exception.escaped': 'False',
                            'recorded_by_logfire_fastapi': True,
                            'logfire.exception.fingerprint': '0000000000000000000000000000000000000000000000000000000000000000',
                        },
                    }
                ],
            },
            {
                'name': 'GET /http_exception/{code}',
                'context': {'trace_id': 3, 'span_id': 21, 'is_remote': False},
                'parent': None,
                'start_time': 33000000000,
                'end_time': 48000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET /http_exception/500',
                    'http.scheme': 'http',
                    'url.scheme': 'http',
                    'http.host': 'testserver',
                    'server.address': 'testserver',
                    'net.host.port': 80,
                    'server.port': 80,
                    'http.flavor': '1.1',
                    'network.protocol.version': '1.1',
                    'http.target': '/http_exception/500',
                    'url.path': '/http_exception/500',
                    'http.url': 'http://testserver/http_exception/500',
                    'http.method': 'GET',
                    'http.request.method': 'GET',
                    'http.server_name': 'testserver',
                    'http.user_agent': 'testclient',
                    'user_agent.original': 'testclient',
                    'net.peer.ip': 'testclient',
                    'client.address': 'testclient',
                    'net.peer.port': 50000,
                    'client.port': 50000,
                    'http.route': '/http_exception/{code}',
                    'fastapi.route.name': 'http_exception',
                    'fastapi.route.operation_id': 'null',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {'fastapi.route.name': {}, 'fastapi.route.operation_id': {'type': 'null'}},
                    },
                    'fastapi.arguments.start_timestamp': '1970-01-01T00:00:35.000000Z',
                    'fastapi.arguments.end_timestamp': '1970-01-01T00:00:36.000000Z',
                    'fastapi.endpoint_function.start_timestamp': '1970-01-01T00:00:39.000000Z',
                    'fastapi.endpoint_function.end_timestamp': '1970-01-01T00:00:40.000000Z',
                    'http.status_code': 500,
                    'logfire.exception.fingerprint': '0000000000000000000000000000000000000000000000000000000000000000',
                    'http.response.status_code': 500,
                    'error.type': '500',
                    'logfire.level_num': 17,
                },
                'events': [
                    {
                        'name': 'exception',
                        'timestamp': 41000000000,
                        'attributes': {
                            'exception.type': 'fastapi.exceptions.HTTPException',
                            'exception.message': '500: Internal Server Error',
                            'exception.stacktrace': 'fastapi.exceptions.HTTPException: 500: Internal Server Error',
                            'exception.escaped': 'False',
                            'recorded_by_logfire_fastapi': True,
                            'logfire.exception.fingerprint': '0000000000000000000000000000000000000000000000000000000000000000',
                        },
                    }
                ],
            },
        ]
    )


def test_path_param(client: TestClient, exporter: TestExporter) -> None:
    response = client.get('/with_path_param/param_val')
    assert response.status_code == 200
    assert response.json() == {'param': 'param_val'}

    assert exporter.exported_spans[1].instrumentation_scope.name == 'logfire.fastapi'  # type: ignore

    span_dicts = exporter.exported_spans_as_dict(_include_pending_spans=True)

    # Highlights of the below mega-assert:
    assert span_dicts[0]['name'] == 'GET /with_path_param/{param}'
    assert span_dicts[0]['attributes']['logfire.msg'] == 'GET /with_path_param/param_val'
    assert span_dicts[-1]['name'] == 'GET /with_path_param/{param}'
    assert span_dicts[-1]['attributes']['logfire.msg'] == 'GET /with_path_param/param_val'
    # TODO maybe later the messages for "endpoint function" and "http send response" etc.
    #   should also show the target instead of the route?

    assert span_dicts == snapshot(
        [
            {
                'name': 'GET /with_path_param/{param}',
                'context': {'trace_id': 1, 'span_id': 2, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 1000000000,
                'end_time': 1000000000,
                'attributes': {
                    'http.scheme': 'http',
                    'url.scheme': 'http',
                    'http.host': 'testserver',
                    'server.address': 'testserver',
                    'net.host.port': 80,
                    'server.port': 80,
                    'http.flavor': '1.1',
                    'network.protocol.version': '1.1',
                    'http.target': '/with_path_param/param_val',
                    'url.path': '/with_path_param/param_val',
                    'http.url': 'http://testserver/with_path_param/param_val',
                    'http.method': 'GET',
                    'http.request.method': 'GET',
                    'http.server_name': 'testserver',
                    'http.user_agent': 'testclient',
                    'user_agent.original': 'testclient',
                    'net.peer.ip': 'testclient',
                    'client.address': 'testclient',
                    'net.peer.port': 50000,
                    'client.port': 50000,
                    'http.route': '/with_path_param/{param}',
                    'logfire.span_type': 'pending_span',
                    'logfire.msg': 'GET /with_path_param/param_val',
                    'logfire.pending_parent_id': '0000000000000000',
                },
            },
            {
                'name': 'FastAPI arguments',
                'context': {'trace_id': 1, 'span_id': 4, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 2000000000,
                'attributes': {
                    'logfire.msg_template': 'FastAPI arguments',
                    'logfire.msg': 'FastAPI arguments',
                    'logfire.span_type': 'pending_span',
                    'logfire.pending_parent_id': '0000000000000001',
                },
            },
            {
                'name': 'FastAPI arguments',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 5000000000,
                'attributes': {
                    'logfire.msg_template': 'FastAPI arguments',
                    'logfire.msg': 'FastAPI arguments',
                    'logfire.span_type': 'span',
                    'http.method': 'GET',
                    'fastapi.route.name': 'with_path_param',
                    'http.route': '/with_path_param/{param}',
                    'fastapi.route.operation_id': 'null',
                    'logfire.level_num': 5,
                    'logfire.json_schema': '{"type":"object","properties":{"http.method":{},"http.route":{},"fastapi.route.name":{},"fastapi.route.operation_id":{"type":"null"}}}',
                },
            },
            {
                'name': '{method} {http.route} ({code.function})',
                'context': {'trace_id': 1, 'span_id': 6, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'start_time': 6000000000,
                'end_time': 6000000000,
                'attributes': {
                    'method': 'GET',
                    'http.route': '/with_path_param/{param}',
                    'code.filepath': 'test_fastapi.py',
                    'code.function': 'with_path_param',
                    'code.lineno': 123,
                    'logfire.msg_template': '{method} {http.route} ({code.function})',
                    'logfire.span_type': 'pending_span',
                    'logfire.json_schema': '{"type":"object","properties":{"method":{},"http.route":{}}}',
                    'logfire.msg': 'GET /with_path_param/{param} (with_path_param)',
                    'logfire.pending_parent_id': '0000000000000001',
                },
            },
            {
                'name': '{method} {http.route} ({code.function})',
                'context': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 6000000000,
                'end_time': 9000000000,
                'attributes': {
                    'method': 'GET',
                    'http.route': '/with_path_param/{param}',
                    'code.filepath': 'test_fastapi.py',
                    'code.function': 'with_path_param',
                    'code.lineno': 123,
                    'logfire.msg_template': '{method} {http.route} ({code.function})',
                    'logfire.span_type': 'span',
                    'logfire.json_schema': '{"type":"object","properties":{"method":{},"http.route":{}}}',
                    'logfire.msg': 'GET /with_path_param/{param} (with_path_param)',
                },
            },
            {
                'name': 'GET /with_path_param/{param} http send',
                'context': {'trace_id': 1, 'span_id': 8, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'start_time': 10000000000,
                'end_time': 10000000000,
                'attributes': {
                    'logfire.span_type': 'pending_span',
                    'logfire.msg': 'GET /with_path_param/{param} http send',
                    'logfire.level_num': 5,
                    'logfire.pending_parent_id': '0000000000000001',
                },
            },
            {
                'name': 'GET /with_path_param/{param} http send response.start',
                'context': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 10000000000,
                'end_time': 11000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET /with_path_param/{param} http send response.start',
                    'logfire.level_num': 5,
                    'http.status_code': 200,
                    'asgi.event.type': 'http.response.start',
                    'http.response.status_code': 200,
                },
            },
            {
                'name': 'GET /with_path_param/{param} http send',
                'context': {'trace_id': 1, 'span_id': 10, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 9, 'is_remote': False},
                'start_time': 12000000000,
                'end_time': 12000000000,
                'attributes': {
                    'logfire.span_type': 'pending_span',
                    'logfire.msg': 'GET /with_path_param/{param} http send',
                    'logfire.level_num': 5,
                    'logfire.pending_parent_id': '0000000000000001',
                },
            },
            {
                'name': 'GET /with_path_param/{param} http send response.body',
                'context': {'trace_id': 1, 'span_id': 9, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 12000000000,
                'end_time': 13000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET /with_path_param/{param} http send response.body',
                    'logfire.level_num': 5,
                    'asgi.event.type': 'http.response.body',
                },
            },
            {
                'name': 'GET /with_path_param/{param}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 14000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET /with_path_param/param_val',
                    'http.scheme': 'http',
                    'url.scheme': 'http',
                    'http.host': 'testserver',
                    'server.address': 'testserver',
                    'net.host.port': 80,
                    'server.port': 80,
                    'http.flavor': '1.1',
                    'network.protocol.version': '1.1',
                    'http.target': '/with_path_param/param_val',
                    'url.path': '/with_path_param/param_val',
                    'http.url': 'http://testserver/with_path_param/param_val',
                    'http.method': 'GET',
                    'http.request.method': 'GET',
                    'http.server_name': 'testserver',
                    'http.user_agent': 'testclient',
                    'user_agent.original': 'testclient',
                    'net.peer.ip': 'testclient',
                    'client.address': 'testclient',
                    'net.peer.port': 50000,
                    'client.port': 50000,
                    'http.route': '/with_path_param/{param}',
                    'fastapi.route.name': 'with_path_param',
                    'fastapi.route.operation_id': 'null',
                    'logfire.json_schema': '{"type":"object","properties":{"fastapi.route.name":{},"fastapi.route.operation_id":{"type":"null"}}}',
                    'fastapi.arguments.start_timestamp': '1970-01-01T00:00:03.000000Z',
                    'fastapi.arguments.end_timestamp': '1970-01-01T00:00:04.000000Z',
                    'fastapi.endpoint_function.start_timestamp': '1970-01-01T00:00:07.000000Z',
                    'fastapi.endpoint_function.end_timestamp': '1970-01-01T00:00:08.000000Z',
                    'http.status_code': 200,
                    'http.response.status_code': 200,
                },
            },
        ]
    )


def test_fastapi_instrumentation(client: TestClient, exporter: TestExporter) -> None:
    with logfire.span('outside request handler'):
        headers: dict[str, str] = {}
        inject(headers)
        response = client.get('/', headers=headers)

    assert response.status_code == 200
    assert response.text == 'middleware test'

    assert exporter.exported_spans_as_dict(_include_pending_spans=True, parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'outside request handler',
                'context': {'trace_id': 1, 'span_id': 2, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 1000000000,
                'end_time': 1000000000,
                'attributes': {
                    'code.lineno': 123,
                    'code.filepath': 'test_fastapi.py',
                    'code.function': 'test_fastapi_instrumentation',
                    'logfire.msg_template': 'outside request handler',
                    'logfire.msg': 'outside request handler',
                    'logfire.span_type': 'pending_span',
                    'logfire.pending_parent_id': '0000000000000000',
                },
            },
            {
                'name': 'GET /',
                'context': {'trace_id': 1, 'span_id': 4, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 2000000000,
                'attributes': {
                    'http.scheme': 'http',
                    'url.scheme': 'http',
                    'http.host': 'testserver',
                    'server.address': 'testserver',
                    'net.host.port': 80,
                    'server.port': 80,
                    'http.flavor': '1.1',
                    'network.protocol.version': '1.1',
                    'http.target': '/',
                    'url.path': '/',
                    'http.url': 'http://testserver/',
                    'http.method': 'GET',
                    'http.request.method': 'GET',
                    'http.server_name': 'testserver',
                    'http.user_agent': 'testclient',
                    'user_agent.original': 'testclient',
                    'net.peer.ip': 'testclient',
                    'client.address': 'testclient',
                    'net.peer.port': 50000,
                    'client.port': 50000,
                    'http.route': '/',
                    'logfire.span_type': 'pending_span',
                    'logfire.pending_parent_id': '0000000000000001',
                    'logfire.msg': 'GET /',
                },
            },
            {
                'name': 'FastAPI arguments',
                'context': {'trace_id': 1, 'span_id': 6, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'start_time': 3000000000,
                'end_time': 3000000000,
                'attributes': {
                    'logfire.msg_template': 'FastAPI arguments',
                    'logfire.msg': 'FastAPI arguments',
                    'logfire.span_type': 'pending_span',
                    'logfire.pending_parent_id': '0000000000000003',
                },
            },
            {
                'name': 'FastAPI arguments',
                'context': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'start_time': 3000000000,
                'end_time': 6000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg_template': 'FastAPI arguments',
                    'logfire.msg': 'FastAPI arguments',
                    'http.method': 'GET',
                    'fastapi.route.name': 'homepage',
                    'http.route': '/',
                    'fastapi.route.operation_id': 'null',
                    'logfire.level_num': 5,
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'http.method': {},
                            'http.route': {},
                            'fastapi.route.name': {},
                            'fastapi.route.operation_id': {'type': 'null'},
                        },
                    },
                },
            },
            {
                'name': '{method} {http.route} ({code.function})',
                'context': {'trace_id': 1, 'span_id': 8, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'start_time': 7000000000,
                'end_time': 7000000000,
                'attributes': {
                    'code.filepath': 'test_fastapi.py',
                    'code.function': 'homepage',
                    'code.lineno': 123,
                    'method': 'GET',
                    'http.route': '/',
                    'logfire.msg_template': '{method} {http.route} ({code.function})',
                    'logfire.json_schema': {'type': 'object', 'properties': {'method': {}, 'http.route': {}}},
                    'logfire.span_type': 'pending_span',
                    'logfire.msg': 'GET / (homepage)',
                    'logfire.pending_parent_id': '0000000000000003',
                },
            },
            {
                'name': 'inside request handler',
                'context': {'trace_id': 1, 'span_id': 9, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'start_time': 9000000000,
                'end_time': 9000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.msg_template': 'inside request handler',
                    'logfire.level_num': 9,
                    'logfire.msg': 'inside request handler',
                    'code.filepath': 'test_fastapi.py',
                    'code.function': 'homepage',
                    'code.lineno': 123,
                },
            },
            {
                'name': '{method} {http.route} ({code.function})',
                'context': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'start_time': 7000000000,
                'end_time': 11000000000,
                'attributes': {
                    'method': 'GET',
                    'http.route': '/',
                    'code.filepath': 'test_fastapi.py',
                    'code.function': 'homepage',
                    'code.lineno': 123,
                    'logfire.msg_template': '{method} {http.route} ({code.function})',
                    'logfire.span_type': 'span',
                    'logfire.json_schema': {'type': 'object', 'properties': {'method': {}, 'http.route': {}}},
                    'logfire.msg': 'GET / (homepage)',
                },
            },
            {
                'name': 'GET / http send',
                'context': {'trace_id': 1, 'span_id': 11, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 10, 'is_remote': False},
                'start_time': 12000000000,
                'end_time': 12000000000,
                'attributes': {
                    'logfire.span_type': 'pending_span',
                    'logfire.pending_parent_id': '0000000000000003',
                    'logfire.level_num': 5,
                    'logfire.msg': 'GET / http send',
                },
            },
            {
                'name': 'GET / http send response.start',
                'context': {'trace_id': 1, 'span_id': 10, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'start_time': 12000000000,
                'end_time': 13000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET / http send response.start',
                    'logfire.level_num': 5,
                    'http.status_code': 200,
                    'asgi.event.type': 'http.response.start',
                    'http.response.status_code': 200,
                },
            },
            {
                'name': 'GET / http send',
                'context': {'trace_id': 1, 'span_id': 13, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 12, 'is_remote': False},
                'start_time': 14000000000,
                'end_time': 14000000000,
                'attributes': {
                    'logfire.span_type': 'pending_span',
                    'logfire.msg': 'GET / http send',
                    'logfire.level_num': 5,
                    'logfire.pending_parent_id': '0000000000000003',
                },
            },
            {
                'name': 'GET / http send response.body',
                'context': {'trace_id': 1, 'span_id': 12, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'start_time': 14000000000,
                'end_time': 15000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET / http send response.body',
                    'logfire.level_num': 5,
                    'asgi.event.type': 'http.response.body',
                },
            },
            {
                'name': 'GET /',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 16000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET /',
                    'http.scheme': 'http',
                    'url.scheme': 'http',
                    'http.host': 'testserver',
                    'server.address': 'testserver',
                    'net.host.port': 80,
                    'server.port': 80,
                    'http.flavor': '1.1',
                    'network.protocol.version': '1.1',
                    'http.target': '/',
                    'url.path': '/',
                    'http.url': 'http://testserver/',
                    'http.method': 'GET',
                    'http.request.method': 'GET',
                    'http.server_name': 'testserver',
                    'http.user_agent': 'testclient',
                    'user_agent.original': 'testclient',
                    'net.peer.ip': 'testclient',
                    'client.address': 'testclient',
                    'net.peer.port': 50000,
                    'client.port': 50000,
                    'http.route': '/',
                    'fastapi.route.name': 'homepage',
                    'fastapi.route.operation_id': 'null',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {'fastapi.route.name': {}, 'fastapi.route.operation_id': {'type': 'null'}},
                    },
                    'fastapi.arguments.start_timestamp': '1970-01-01T00:00:04.000000Z',
                    'fastapi.arguments.end_timestamp': '1970-01-01T00:00:05.000000Z',
                    'fastapi.endpoint_function.start_timestamp': '1970-01-01T00:00:08.000000Z',
                    'fastapi.endpoint_function.end_timestamp': '1970-01-01T00:00:10.000000Z',
                    'http.status_code': 200,
                    'http.response.status_code': 200,
                },
            },
            {
                'name': 'outside request handler',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 17000000000,
                'attributes': {
                    'code.filepath': 'test_fastapi.py',
                    'code.function': 'test_fastapi_instrumentation',
                    'code.lineno': 123,
                    'logfire.msg_template': 'outside request handler',
                    'logfire.msg': 'outside request handler',
                    'logfire.span_type': 'span',
                    'logfire.metrics': {
                        'http.server.duration': {
                            'details': [
                                {
                                    'attributes': {
                                        'http.flavor': '1.1',
                                        'http.host': 'testserver',
                                        'http.method': 'GET',
                                        'http.scheme': 'http',
                                        'http.server_name': 'testserver',
                                        'http.status_code': 200,
                                        'http.target': '/',
                                        'net.host.port': 80,
                                    },
                                    'total': IsInt(),
                                }
                            ],
                            'total': IsInt(),
                        },
                        'http.server.request.duration': {
                            'details': [
                                {
                                    'attributes': {
                                        'http.request.method': 'GET',
                                        'http.response.status_code': 200,
                                        'http.route': '/',
                                        'network.protocol.version': '1.1',
                                        'url.scheme': 'http',
                                    },
                                    'total': IsFloat(),
                                }
                            ],
                            'total': IsFloat(),
                        },
                        'http.server.response.size': {
                            'details': [
                                {
                                    'attributes': {
                                        'http.flavor': '1.1',
                                        'http.host': 'testserver',
                                        'http.method': 'GET',
                                        'http.scheme': 'http',
                                        'http.server_name': 'testserver',
                                        'http.status_code': 200,
                                        'http.target': '/',
                                        'net.host.port': 80,
                                    },
                                    'total': 15,
                                }
                            ],
                            'total': 15,
                        },
                        'http.server.response.body.size': {
                            'details': [
                                {
                                    'attributes': {
                                        'http.request.method': 'GET',
                                        'http.response.status_code': 200,
                                        'http.route': '/',
                                        'network.protocol.version': '1.1',
                                        'url.scheme': 'http',
                                    },
                                    'total': 15,
                                }
                            ],
                            'total': 15,
                        },
                    },
                },
            },
        ]
    )


def test_fastapi_arguments(client: TestClient, exporter: TestExporter) -> None:
    response = client.get('/other?foo=foo_val&bar=bar_val')
    assert response.status_code == 422
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'FastAPI arguments',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 5000000000,
                'attributes': {
                    'custom_attr': 'custom_value',
                    'logfire.span_type': 'span',
                    'logfire.level_num': 13,
                    'logfire.msg_template': 'FastAPI arguments',
                    'logfire.msg': 'FastAPI arguments',
                    'values': {'foo': 'foo_val'},
                    'errors': [
                        {
                            'type': 'int_parsing',
                            'loc': ['query', 'bar'],
                            'msg': 'Input should be a valid integer, unable to parse string as an integer',
                            'input': 'bar_val',
                        }
                    ],
                    'http.method': 'GET',
                    'http.route': '/other',
                    'fastapi.route.name': 'other_route_name',
                    'fastapi.route.operation_id': 'other_route_operation_id',
                    'logfire.json_schema': (
                        {
                            'type': 'object',
                            'properties': {
                                'values': {'type': 'object'},
                                'errors': {
                                    'type': 'array',
                                    'items': {
                                        'type': 'object',
                                        'properties': {'loc': {'type': 'array', 'x-python-datatype': 'tuple'}},
                                    },
                                },
                                'http.method': {},
                                'http.route': {},
                                'fastapi.route.name': {},
                                'fastapi.route.operation_id': {},
                                'custom_attr': {},
                            },
                        }
                    ),
                },
            },
            {
                'name': 'GET /other http send response.start',
                'context': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 6000000000,
                'end_time': 7000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET /other http send response.start',
                    'http.status_code': 422,
                    'asgi.event.type': 'http.response.start',
                    'logfire.level_num': 5,
                    'http.response.status_code': 422,
                },
            },
            {
                'name': 'GET /other http send response.body',
                'context': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 8000000000,
                'end_time': 9000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET /other http send response.body',
                    'asgi.event.type': 'http.response.body',
                    'logfire.level_num': 5,
                },
            },
            {
                'name': 'GET /other',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 10000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': "GET /other ? bar='bar_val' & foo='foo_val'",
                    'http.scheme': 'http',
                    'url.scheme': 'http',
                    'http.host': 'testserver',
                    'server.address': 'testserver',
                    'net.host.port': 80,
                    'server.port': 80,
                    'http.flavor': '1.1',
                    'network.protocol.version': '1.1',
                    'http.target': '/other',
                    'url.path': '/other',
                    'url.query': 'foo=foo_val&bar=bar_val',
                    'http.url': 'http://testserver/other?foo=foo_val&bar=bar_val',
                    'http.method': 'GET',
                    'http.request.method': 'GET',
                    'http.server_name': 'testserver',
                    'http.user_agent': 'testclient',
                    'user_agent.original': 'testclient',
                    'net.peer.ip': 'testclient',
                    'client.address': 'testclient',
                    'net.peer.port': 50000,
                    'client.port': 50000,
                    'http.route': '/other',
                    'fastapi.route.name': 'other_route_name',
                    'fastapi.route.operation_id': 'other_route_operation_id',
                    'fastapi.arguments.start_timestamp': '1970-01-01T00:00:03.000000Z',
                    'fastapi.arguments.end_timestamp': '1970-01-01T00:00:04.000000Z',
                    'fastapi.arguments.values': {'foo': 'foo_val'},
                    'fastapi.arguments.errors': [
                        {
                            'type': 'int_parsing',
                            'loc': ['query', 'bar'],
                            'msg': 'Input should be a valid integer, unable to parse string as an integer',
                            'input': 'bar_val',
                        }
                    ],
                    'custom_attr': 'custom_value',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'fastapi.route.name': {},
                            'fastapi.route.operation_id': {},
                            'custom_attr': {},
                            'fastapi.arguments.values': {'type': 'object'},
                            'fastapi.arguments.errors': {
                                'type': 'array',
                                'items': {
                                    'type': 'object',
                                    'properties': {'loc': {'type': 'array', 'x-python-datatype': 'tuple'}},
                                },
                            },
                        },
                    },
                    'http.status_code': 422,
                    'http.response.status_code': 422,
                    'logfire.level_num': 13,
                },
            },
        ]
    )


def test_get_fastapi_arguments(client: TestClient, exporter: TestExporter) -> None:
    response = client.get('/other?foo=foo_val&bar=1')
    assert response.status_code == 200
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'FastAPI arguments',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 5000000000,
                'attributes': {
                    'custom_attr': 'custom_value',
                    'logfire.span_type': 'span',
                    'logfire.msg_template': 'FastAPI arguments',
                    'logfire.msg': 'FastAPI arguments',
                    'values': {'foo': 'foo_val', 'bar': 1},
                    'errors': [],
                    'http.method': 'GET',
                    'http.route': '/other',
                    'fastapi.route.name': 'other_route_name',
                    'fastapi.route.operation_id': 'other_route_operation_id',
                    'logfire.json_schema': (
                        {
                            'type': 'object',
                            'properties': {
                                'values': {'type': 'object'},
                                'errors': {
                                    'type': 'array',
                                },
                                'http.method': {},
                                'http.route': {},
                                'fastapi.route.name': {},
                                'fastapi.route.operation_id': {},
                                'custom_attr': {},
                            },
                        }
                    ),
                },
            },
            {
                'name': '{method} {http.route} ({code.function})',
                'context': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 6000000000,
                'end_time': 9000000000,
                'attributes': {
                    'method': 'GET',
                    'code.filepath': 'test_fastapi.py',
                    'code.function': 'other_route',
                    'code.lineno': 123,
                    'http.route': '/other',
                    'logfire.msg_template': '{method} {http.route} ({code.function})',
                    'logfire.msg': 'GET /other (other_route)',
                    'logfire.json_schema': {'type': 'object', 'properties': {'method': {}, 'http.route': {}}},
                    'logfire.span_type': 'span',
                },
            },
            {
                'name': 'GET /other http send response.start',
                'context': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 10000000000,
                'end_time': 11000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET /other http send response.start',
                    'http.status_code': 200,
                    'asgi.event.type': 'http.response.start',
                    'logfire.level_num': 5,
                    'http.response.status_code': 200,
                },
            },
            {
                'name': 'GET /other http send response.body',
                'context': {'trace_id': 1, 'span_id': 9, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 12000000000,
                'end_time': 13000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET /other http send response.body',
                    'asgi.event.type': 'http.response.body',
                    'logfire.level_num': 5,
                },
            },
            {
                'name': 'GET /other',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 14000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': "GET /other ? bar='1' & foo='foo_val'",
                    'http.scheme': 'http',
                    'url.scheme': 'http',
                    'http.host': 'testserver',
                    'server.address': 'testserver',
                    'net.host.port': 80,
                    'server.port': 80,
                    'http.flavor': '1.1',
                    'network.protocol.version': '1.1',
                    'http.target': '/other',
                    'url.path': '/other',
                    'url.query': 'foo=foo_val&bar=1',
                    'http.url': 'http://testserver/other?foo=foo_val&bar=1',
                    'http.method': 'GET',
                    'http.request.method': 'GET',
                    'http.server_name': 'testserver',
                    'http.user_agent': 'testclient',
                    'user_agent.original': 'testclient',
                    'net.peer.ip': 'testclient',
                    'client.address': 'testclient',
                    'net.peer.port': 50000,
                    'client.port': 50000,
                    'http.route': '/other',
                    'fastapi.route.name': 'other_route_name',
                    'fastapi.route.operation_id': 'other_route_operation_id',
                    'fastapi.arguments.start_timestamp': '1970-01-01T00:00:03.000000Z',
                    'fastapi.arguments.end_timestamp': '1970-01-01T00:00:04.000000Z',
                    'fastapi.arguments.values': {'foo': 'foo_val', 'bar': 1},
                    'fastapi.arguments.errors': [],
                    'custom_attr': 'custom_value',
                    'fastapi.endpoint_function.start_timestamp': '1970-01-01T00:00:07.000000Z',
                    'fastapi.endpoint_function.end_timestamp': '1970-01-01T00:00:08.000000Z',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'fastapi.route.name': {},
                            'fastapi.route.operation_id': {},
                            'custom_attr': {},
                            'fastapi.arguments.values': {'type': 'object'},
                            'fastapi.arguments.errors': {'type': 'array'},
                        },
                    },
                    'http.status_code': 200,
                    'http.response.status_code': 200,
                },
            },
        ]
    )


def test_first_lvl_subapp_fastapi_arguments(client: TestClient, exporter: TestExporter) -> None:
    response = client.get('/first_lvl/other?foo=foo_val&bar=1')
    assert response.status_code == 200
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'FastAPI arguments',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 5000000000,
                'attributes': {
                    'custom_attr': 'custom_value',
                    'logfire.span_type': 'span',
                    'logfire.msg_template': 'FastAPI arguments',
                    'logfire.msg': 'FastAPI arguments',
                    'values': {'foo': 'foo_val', 'bar': 1},
                    'errors': [],
                    'http.method': 'GET',
                    'http.route': '/other',
                    'fastapi.route.name': 'other_route_name',
                    'fastapi.route.operation_id': 'other_route_operation_id',
                    'logfire.json_schema': (
                        {
                            'type': 'object',
                            'properties': {
                                'values': {'type': 'object'},
                                'errors': {
                                    'type': 'array',
                                },
                                'http.method': {},
                                'http.route': {},
                                'fastapi.route.name': {},
                                'fastapi.route.operation_id': {},
                                'custom_attr': {},
                            },
                        }
                    ),
                },
            },
            {
                'name': '{method} {http.route} ({code.function})',
                'context': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 6000000000,
                'end_time': 9000000000,
                'attributes': {
                    'method': 'GET',
                    'code.filepath': 'test_fastapi.py',
                    'code.function': 'other_route',
                    'code.lineno': 123,
                    'http.route': '/other',
                    'logfire.msg_template': '{method} {http.route} ({code.function})',
                    'logfire.msg': 'GET /other (other_route)',
                    'logfire.json_schema': {'type': 'object', 'properties': {'method': {}, 'http.route': {}}},
                    'logfire.span_type': 'span',
                },
            },
            {
                'name': 'GET /first_lvl http send response.start',
                'context': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 10000000000,
                'end_time': 11000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET /first_lvl http send response.start',
                    'http.status_code': 200,
                    'asgi.event.type': 'http.response.start',
                    'logfire.level_num': 5,
                    'http.response.status_code': 200,
                },
            },
            {
                'name': 'GET /first_lvl http send response.body',
                'context': {'trace_id': 1, 'span_id': 9, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 12000000000,
                'end_time': 13000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET /first_lvl http send response.body',
                    'asgi.event.type': 'http.response.body',
                    'logfire.level_num': 5,
                },
            },
            {
                'name': 'GET /first_lvl',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 14000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': "GET /first_lvl/other ? bar='1' & foo='foo_val'",
                    'http.scheme': 'http',
                    'url.scheme': 'http',
                    'http.host': 'testserver',
                    'server.address': 'testserver',
                    'net.host.port': 80,
                    'server.port': 80,
                    'http.flavor': '1.1',
                    'network.protocol.version': '1.1',
                    'http.target': '/first_lvl/other',
                    'url.path': '/first_lvl/other',
                    'url.query': 'foo=foo_val&bar=1',
                    'http.url': 'http://testserver/first_lvl/other?foo=foo_val&bar=1',
                    'http.method': 'GET',
                    'http.request.method': 'GET',
                    'http.server_name': 'testserver',
                    'http.user_agent': 'testclient',
                    'user_agent.original': 'testclient',
                    'net.peer.ip': 'testclient',
                    'client.address': 'testclient',
                    'net.peer.port': 50000,
                    'client.port': 50000,
                    'http.route': '/first_lvl',
                    'fastapi.route.name': 'other_route_name',
                    'fastapi.route.operation_id': 'other_route_operation_id',
                    'fastapi.arguments.start_timestamp': '1970-01-01T00:00:03.000000Z',
                    'fastapi.arguments.end_timestamp': '1970-01-01T00:00:04.000000Z',
                    'fastapi.arguments.values': {'foo': 'foo_val', 'bar': 1},
                    'fastapi.arguments.errors': [],
                    'custom_attr': 'custom_value',
                    'fastapi.endpoint_function.start_timestamp': '1970-01-01T00:00:07.000000Z',
                    'fastapi.endpoint_function.end_timestamp': '1970-01-01T00:00:08.000000Z',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'fastapi.route.name': {},
                            'fastapi.route.operation_id': {},
                            'custom_attr': {},
                            'fastapi.arguments.values': {'type': 'object'},
                            'fastapi.arguments.errors': {'type': 'array'},
                        },
                    },
                    'http.status_code': 200,
                    'http.response.status_code': 200,
                },
            },
        ]
    )


def test_second_lvl_subapp_fastapi_arguments(client: TestClient, exporter: TestExporter) -> None:
    response = client.get('/first_lvl/second_lvl/other?foo=foo_val&bar=1')
    assert response.status_code == 200
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'FastAPI arguments',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 5000000000,
                'attributes': {
                    'custom_attr': 'custom_value',
                    'logfire.span_type': 'span',
                    'logfire.msg_template': 'FastAPI arguments',
                    'logfire.msg': 'FastAPI arguments',
                    'values': {'foo': 'foo_val', 'bar': 1},
                    'errors': [],
                    'http.method': 'GET',
                    'http.route': '/other',
                    'fastapi.route.name': 'other_route_name',
                    'fastapi.route.operation_id': 'other_route_operation_id',
                    'logfire.json_schema': (
                        {
                            'type': 'object',
                            'properties': {
                                'values': {'type': 'object'},
                                'errors': {
                                    'type': 'array',
                                },
                                'http.method': {},
                                'http.route': {},
                                'fastapi.route.name': {},
                                'fastapi.route.operation_id': {},
                                'custom_attr': {},
                            },
                        }
                    ),
                },
            },
            {
                'name': '{method} {http.route} ({code.function})',
                'context': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 6000000000,
                'end_time': 9000000000,
                'attributes': {
                    'code.filepath': 'test_fastapi.py',
                    'code.function': 'other_route',
                    'code.lineno': 123,
                    'method': 'GET',
                    'http.route': '/other',
                    'logfire.msg_template': '{method} {http.route} ({code.function})',
                    'logfire.msg': 'GET /other (other_route)',
                    'logfire.json_schema': {'type': 'object', 'properties': {'method': {}, 'http.route': {}}},
                    'logfire.span_type': 'span',
                },
            },
            {
                'name': 'GET /first_lvl http send response.start',
                'context': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 10000000000,
                'end_time': 11000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET /first_lvl http send response.start',
                    'http.status_code': 200,
                    'asgi.event.type': 'http.response.start',
                    'logfire.level_num': 5,
                    'http.response.status_code': 200,
                },
            },
            {
                'name': 'GET /first_lvl http send response.body',
                'context': {'trace_id': 1, 'span_id': 9, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 12000000000,
                'end_time': 13000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET /first_lvl http send response.body',
                    'asgi.event.type': 'http.response.body',
                    'logfire.level_num': 5,
                },
            },
            {
                'name': 'GET /first_lvl',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 14000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': "GET /first_lvl/second_lvl/other ? bar='1' & foo='foo_val'",
                    'http.scheme': 'http',
                    'url.scheme': 'http',
                    'http.host': 'testserver',
                    'server.address': 'testserver',
                    'net.host.port': 80,
                    'server.port': 80,
                    'http.flavor': '1.1',
                    'network.protocol.version': '1.1',
                    'http.target': '/first_lvl/second_lvl/other',
                    'url.path': '/first_lvl/second_lvl/other',
                    'url.query': 'foo=foo_val&bar=1',
                    'http.url': 'http://testserver/first_lvl/second_lvl/other?foo=foo_val&bar=1',
                    'http.method': 'GET',
                    'http.request.method': 'GET',
                    'http.server_name': 'testserver',
                    'http.user_agent': 'testclient',
                    'user_agent.original': 'testclient',
                    'net.peer.ip': 'testclient',
                    'client.address': 'testclient',
                    'net.peer.port': 50000,
                    'client.port': 50000,
                    'http.route': '/first_lvl',
                    'fastapi.route.name': 'other_route_name',
                    'fastapi.route.operation_id': 'other_route_operation_id',
                    'fastapi.arguments.start_timestamp': '1970-01-01T00:00:03.000000Z',
                    'fastapi.arguments.end_timestamp': '1970-01-01T00:00:04.000000Z',
                    'fastapi.arguments.values': {'foo': 'foo_val', 'bar': 1},
                    'fastapi.arguments.errors': [],
                    'custom_attr': 'custom_value',
                    'fastapi.endpoint_function.start_timestamp': '1970-01-01T00:00:07.000000Z',
                    'fastapi.endpoint_function.end_timestamp': '1970-01-01T00:00:08.000000Z',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'fastapi.route.name': {},
                            'fastapi.route.operation_id': {},
                            'custom_attr': {},
                            'fastapi.arguments.values': {'type': 'object'},
                            'fastapi.arguments.errors': {'type': 'array'},
                        },
                    },
                    'http.status_code': 200,
                    'http.response.status_code': 200,
                },
            },
        ]
    )


@pytest.mark.parametrize('mount_first', [True, False], ids=['before', 'after'])
def test_mounted_app_instrumentation_order(exporter: TestExporter, mount_first: bool) -> None:
    parent = FastAPI()
    child = FastAPI()

    @child.get('/items/{item_id}')
    def get_item(item_id: int) -> dict[str, int]:
        return {'item_id': item_id}

    if mount_first:
        parent.mount('/api', child)

    with logfire.instrument_fastapi(parent):
        if not mount_first:
            parent.mount('/api', child)
        with TestClient(parent) as client:
            response = client.get('/api/items/42')

    assert response.status_code == 200
    assert response.json() == {'item_id': 42}
    server_spans = [
        span
        for span in exporter.exported_spans
        if span.kind is SpanKind.SERVER and (span.attributes or {}).get('logfire.span_type') != 'pending_span'
    ]
    assert len(server_spans) == 1
    attributes = server_spans[0].attributes
    assert attributes is not None
    values = attributes.get('fastapi.arguments.values')
    assert isinstance(values, str)
    assert json.loads(values) == {'item_id': 42}
    assert attributes['fastapi.endpoint_function.start_timestamp'] == '1970-01-01T00:00:04.000000Z'
    assert attributes['fastapi.endpoint_function.end_timestamp'] == '1970-01-01T00:00:05.000000Z'


def _request_span_summaries(exporter: TestExporter) -> list[dict[str, Any]]:
    return [
        {
            'name': span['name'],
            **{
                key: value
                for key, value in span['attributes'].items()
                if key in ('root', 'fastapi.arguments.values', 'http.route')
            },
        }
        for span in exporter.exported_spans_as_dict(parse_json_attributes=True)
    ]


@pytest.mark.parametrize('public_first', [True, False], ids=['public_first', 'internal_first'])
def test_sub_app_mounted_in_two_instrumented_apps(
    exporter: TestExporter, config_kwargs: dict[str, Any], public_first: bool
) -> None:
    child = FastAPI()

    @child.get('/items/{item_id}')
    def get_item(item_id: int) -> dict[str, int]:
        return {'item_id': item_id}

    public = FastAPI()
    public.mount('/api', child)
    internal = FastAPI()
    internal.mount('/api', child)

    internal_exporter = TestExporter()
    config_kwargs['additional_span_processors'] = [SimpleSpanProcessor(internal_exporter)]
    internal_logfire = logfire.configure(local=True, **config_kwargs)

    def public_mapper(request: Request | WebSocket, attributes: dict[str, Any]) -> dict[str, Any]:
        return {'root': 'public'}

    def internal_mapper(request: Request | WebSocket, attributes: dict[str, Any]) -> dict[str, Any]:
        return {**attributes, 'root': 'internal'}

    def instrument_public() -> Any:
        return logfire.instrument_fastapi(public, request_attributes_mapper=public_mapper)

    def instrument_internal() -> Any:
        return internal_logfire.instrument_fastapi(
            internal, request_attributes_mapper=internal_mapper, extra_spans=True
        )

    first, second = (
        (instrument_public, instrument_internal) if public_first else (instrument_internal, instrument_public)
    )
    with first(), second():
        with TestClient(public) as client:
            assert client.get('/api/items/1').json() == {'item_id': 1}
        public_spans = _request_span_summaries(exporter)
        assert _request_span_summaries(internal_exporter) == []
        exporter.clear()

        with TestClient(internal) as client:
            assert client.get('/api/items/2').json() == {'item_id': 2}
        assert _request_span_summaries(exporter) == []
        internal_spans = _request_span_summaries(internal_exporter)

    assert public_spans == snapshot([{'name': 'GET /api', 'http.route': '/api', 'root': 'public'}])
    assert internal_spans == snapshot(
        [
            {'name': 'FastAPI arguments', 'http.route': '/items/{item_id}', 'root': 'internal'},
            {'name': '{method} {http.route} ({code.function})', 'http.route': '/items/{item_id}'},
            {'name': 'GET /api', 'http.route': '/api', 'root': 'internal', 'fastapi.arguments.values': {'item_id': 2}},
        ]
    )


def test_instrumented_sub_app_mounted_in_instrumented_app(exporter: TestExporter) -> None:
    child = FastAPI()

    @child.get('/items/{item_id}')
    def get_item(item_id: int) -> dict[str, int]:
        return {'item_id': item_id}

    parent = FastAPI()

    def child_mapper(request: Request | WebSocket, attributes: dict[str, Any]) -> dict[str, Any]:
        return {**attributes, 'root': 'child'}

    def parent_mapper(request: Request | WebSocket, attributes: dict[str, Any]) -> dict[str, Any]:
        return {**attributes, 'root': 'parent'}

    with (
        logfire.instrument_fastapi(child, request_attributes_mapper=child_mapper),
        logfire.instrument_fastapi(parent, request_attributes_mapper=parent_mapper),
    ):
        # Mounting after instrumenting keeps the child's own registration.
        parent.mount('/api', child)
        with TestClient(parent) as client:
            assert client.get('/api/items/1').json() == {'item_id': 1}
        through_parent = _request_span_summaries(exporter)
        exporter.clear()

        with TestClient(child) as client:
            assert client.get('/items/2').json() == {'item_id': 2}
        direct = _request_span_summaries(exporter)

    assert through_parent == snapshot(
        [
            {'name': 'GET /api', 'http.route': '/api', 'root': 'parent', 'fastapi.arguments.values': {'item_id': 1}},
            {'name': 'GET /items/{item_id}', 'http.route': '/items/{item_id}'},
        ]
    )
    assert direct == snapshot(
        [
            {
                'name': 'GET /items/{item_id}',
                'http.route': '/items/{item_id}',
                'root': 'child',
                'fastapi.arguments.values': {'item_id': 2},
            }
        ]
    )


def test_pre_mounted_instrumented_sub_app_keeps_its_instrumentation(
    exporter: TestExporter, config_kwargs: dict[str, Any]
) -> None:
    child = FastAPI()

    @child.get('/items/{item_id}')
    def get_item(item_id: int) -> dict[str, int]:
        return {'item_id': item_id}

    parent = FastAPI()
    parent.mount('/api', child)

    child_exporter = TestExporter()
    config_kwargs['additional_span_processors'] = [SimpleSpanProcessor(child_exporter)]
    child_logfire = logfire.configure(local=True, **config_kwargs)

    def child_mapper(request: Request | WebSocket, attributes: dict[str, Any]) -> dict[str, Any]:
        return {**attributes, 'root': 'child'}

    def parent_mapper(request: Request | WebSocket, attributes: dict[str, Any]) -> dict[str, Any]:
        return {**attributes, 'root': 'parent'}

    with child_logfire.instrument_fastapi(child, request_attributes_mapper=child_mapper):
        with logfire.instrument_fastapi(parent, request_attributes_mapper=parent_mapper):
            with TestClient(parent) as client:
                assert client.get('/api/items/1').json() == {'item_id': 1}
            through_parent = _request_span_summaries(exporter)
            through_parent_child_spans = _request_span_summaries(child_exporter)
            exporter.clear()
            child_exporter.clear()

            with TestClient(child) as client:
                assert client.get('/items/2').json() == {'item_id': 2}
            assert _request_span_summaries(exporter) == []
            direct_during = _request_span_summaries(child_exporter)
            child_exporter.clear()

        with TestClient(child) as client:
            assert client.get('/items/3').json() == {'item_id': 3}
        assert _request_span_summaries(exporter) == []
        direct_after = _request_span_summaries(child_exporter)

    assert through_parent == snapshot(
        [
            {'name': 'GET /api', 'http.route': '/api', 'root': 'parent', 'fastapi.arguments.values': {'item_id': 1}},
        ]
    )
    assert through_parent_child_spans == snapshot(
        [
            {'name': 'GET /items/{item_id}', 'http.route': '/items/{item_id}'},
        ]
    )
    assert direct_during == snapshot(
        [
            {
                'name': 'GET /items/{item_id}',
                'http.route': '/items/{item_id}',
                'root': 'child',
                'fastapi.arguments.values': {'item_id': 2},
            }
        ]
    )
    assert direct_after == snapshot(
        [
            {
                'name': 'GET /items/{item_id}',
                'http.route': '/items/{item_id}',
                'root': 'child',
                'fastapi.arguments.values': {'item_id': 3},
            }
        ]
    )


def test_instrument_sub_app_after_instrumenting_parent(exporter: TestExporter) -> None:
    child = FastAPI()

    @child.get('/items/{item_id}')
    def get_item(item_id: int) -> dict[str, int]:
        return {'item_id': item_id}

    parent = FastAPI()
    parent.mount('/api', child)

    def child_mapper(request: Request | WebSocket, attributes: dict[str, Any]) -> dict[str, Any]:
        return {**attributes, 'root': 'child'}

    def parent_mapper(request: Request | WebSocket, attributes: dict[str, Any]) -> dict[str, Any]:
        return {**attributes, 'root': 'parent'}

    with logfire.instrument_fastapi(parent, request_attributes_mapper=parent_mapper):
        with logfire.instrument_fastapi(child, request_attributes_mapper=child_mapper):
            with TestClient(parent) as client:
                assert client.get('/api/items/1').json() == {'item_id': 1}
            through_parent = _request_span_summaries(exporter)
            exporter.clear()

            with TestClient(child) as client:
                assert client.get('/items/2').json() == {'item_id': 2}
            direct = _request_span_summaries(exporter)

    assert through_parent == snapshot(
        [
            {'name': 'GET /api', 'http.route': '/api', 'root': 'parent', 'fastapi.arguments.values': {'item_id': 1}},
            {'name': 'GET /items/{item_id}', 'http.route': '/items/{item_id}'},
        ]
    )
    assert direct == snapshot(
        [
            {
                'name': 'GET /items/{item_id}',
                'http.route': '/items/{item_id}',
                'root': 'child',
                'fastapi.arguments.values': {'item_id': 2},
            }
        ]
    )


def test_fastapi_unhandled_exception(client: TestClient, exporter: TestExporter) -> None:
    with pytest.raises(ValueError):
        client.get('/exception')

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'FastAPI arguments',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 5000000000,
                'attributes': {
                    'logfire.msg_template': 'FastAPI arguments',
                    'logfire.msg': 'FastAPI arguments',
                    'logfire.span_type': 'span',
                    'http.method': 'GET',
                    'fastapi.route.name': 'exception',
                    'http.route': '/exception',
                    'fastapi.route.operation_id': 'null',
                    'logfire.level_num': 5,
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'http.method': {},
                            'http.route': {},
                            'fastapi.route.name': {},
                            'fastapi.route.operation_id': {'type': 'null'},
                        },
                    },
                },
            },
            {
                'name': '{method} {http.route} ({code.function})',
                'context': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 6000000000,
                'end_time': 11000000000,
                'attributes': {
                    'method': 'GET',
                    'http.route': '/exception',
                    'code.filepath': 'test_fastapi.py',
                    'code.function': 'exception',
                    'code.lineno': 123,
                    'logfire.msg_template': '{method} {http.route} ({code.function})',
                    'logfire.msg': 'GET /exception (exception)',
                    'logfire.json_schema': {'type': 'object', 'properties': {'method': {}, 'http.route': {}}},
                    'logfire.span_type': 'span',
                    'logfire.level_num': 17,
                },
                'events': [
                    {
                        'name': 'exception',
                        'timestamp': 10000000000,
                        'attributes': {
                            'exception.type': 'ValueError',
                            'exception.message': 'test exception',
                            'exception.stacktrace': 'ValueError: test exception',
                            'exception.escaped': 'True',
                        },
                    }
                ],
            },
            {
                'name': 'GET /exception http send response.start',
                'context': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 13000000000,
                'end_time': 14000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET /exception http send response.start',
                    'logfire.level_num': 5,
                    'asgi.event.type': 'http.response.start',
                    'http.status_code': 500,
                    'http.response.status_code': 500,
                    'error.type': '500',
                },
            },
            {
                'name': 'GET /exception http send response.body',
                'context': {'trace_id': 1, 'span_id': 9, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 15000000000,
                'end_time': 16000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET /exception http send response.body',
                    'logfire.level_num': 5,
                    'asgi.event.type': 'http.response.body',
                },
            },
            {
                'name': 'GET /exception',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 17000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET /exception',
                    'http.scheme': 'http',
                    'url.scheme': 'http',
                    'http.host': 'testserver',
                    'server.address': 'testserver',
                    'net.host.port': 80,
                    'server.port': 80,
                    'http.flavor': '1.1',
                    'network.protocol.version': '1.1',
                    'http.target': '/exception',
                    'url.path': '/exception',
                    'http.url': 'http://testserver/exception',
                    'http.method': 'GET',
                    'http.request.method': 'GET',
                    'http.server_name': 'testserver',
                    'http.user_agent': 'testclient',
                    'user_agent.original': 'testclient',
                    'net.peer.ip': 'testclient',
                    'client.address': 'testclient',
                    'net.peer.port': 50000,
                    'client.port': 50000,
                    'http.route': '/exception',
                    'fastapi.route.name': 'exception',
                    'fastapi.route.operation_id': 'null',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {'fastapi.route.name': {}, 'fastapi.route.operation_id': {'type': 'null'}},
                    },
                    'fastapi.arguments.start_timestamp': '1970-01-01T00:00:03.000000Z',
                    'fastapi.arguments.end_timestamp': '1970-01-01T00:00:04.000000Z',
                    'fastapi.endpoint_function.start_timestamp': '1970-01-01T00:00:07.000000Z',
                    'fastapi.endpoint_function.end_timestamp': '1970-01-01T00:00:08.000000Z',
                    'logfire.exception.fingerprint': '0000000000000000000000000000000000000000000000000000000000000000',
                    'http.status_code': 500,
                    'http.response.status_code': 500,
                    'error.type': '500',
                    'logfire.level_num': 17,
                },
                'events': [
                    {
                        'name': 'exception',
                        'timestamp': 12000000000,
                        'attributes': {
                            'exception.type': 'ValueError',
                            'exception.message': 'test exception',
                            'exception.stacktrace': 'ValueError: test exception',
                            'exception.escaped': 'False',
                        },
                    }
                ],
            },
        ]
    )


def test_fastapi_handled_exception(client: TestClient, exporter: TestExporter) -> None:
    # FastAPI automatically handles RequestValidationError and returns a 422 response.
    # Our instrumentation still captures the exception as it happens in the endpoint.
    response = client.get('/validation_error')
    assert response.status_code == 422

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'FastAPI arguments',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 5000000000,
                'attributes': {
                    'logfire.msg_template': 'FastAPI arguments',
                    'logfire.msg': 'FastAPI arguments',
                    'logfire.span_type': 'span',
                    'http.method': 'GET',
                    'fastapi.route.name': 'validation_error',
                    'http.route': '/validation_error',
                    'fastapi.route.operation_id': 'null',
                    'logfire.level_num': 5,
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'http.method': {},
                            'http.route': {},
                            'fastapi.route.name': {},
                            'fastapi.route.operation_id': {'type': 'null'},
                        },
                    },
                },
            },
            {
                'name': '{method} {http.route} ({code.function})',
                'context': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 6000000000,
                'end_time': 11000000000,
                'attributes': {
                    'method': 'GET',
                    'http.route': '/validation_error',
                    'code.filepath': 'test_fastapi.py',
                    'code.function': 'validation_error',
                    'code.lineno': 123,
                    'logfire.msg_template': '{method} {http.route} ({code.function})',
                    'logfire.msg': 'GET /validation_error (validation_error)',
                    'logfire.json_schema': {'type': 'object', 'properties': {'method': {}, 'http.route': {}}},
                    'logfire.span_type': 'span',
                    'logfire.level_num': 17,
                },
                'events': [
                    {
                        'name': 'exception',
                        'timestamp': 10000000000,
                        'attributes': {
                            'exception.type': 'fastapi.exceptions.RequestValidationError',
                            'exception.message': '0 validation errors:',
                            'exception.stacktrace': 'fastapi.exceptions.RequestValidationError: 0 validation errors:',
                            'exception.escaped': 'True',
                        },
                    }
                ],
            },
            {
                'name': 'GET /validation_error http send response.start',
                'context': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 12000000000,
                'end_time': 13000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET /validation_error http send response.start',
                    'logfire.level_num': 5,
                    'http.status_code': 422,
                    'asgi.event.type': 'http.response.start',
                    'http.response.status_code': 422,
                },
            },
            {
                'name': 'GET /validation_error http send response.body',
                'context': {'trace_id': 1, 'span_id': 9, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 14000000000,
                'end_time': 15000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET /validation_error http send response.body',
                    'logfire.level_num': 5,
                    'asgi.event.type': 'http.response.body',
                },
            },
            {
                'name': 'GET /validation_error',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 16000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET /validation_error',
                    'http.scheme': 'http',
                    'url.scheme': 'http',
                    'http.host': 'testserver',
                    'server.address': 'testserver',
                    'net.host.port': 80,
                    'server.port': 80,
                    'http.flavor': '1.1',
                    'network.protocol.version': '1.1',
                    'http.target': '/validation_error',
                    'url.path': '/validation_error',
                    'http.url': 'http://testserver/validation_error',
                    'http.method': 'GET',
                    'http.request.method': 'GET',
                    'http.server_name': 'testserver',
                    'http.user_agent': 'testclient',
                    'user_agent.original': 'testclient',
                    'net.peer.ip': 'testclient',
                    'client.address': 'testclient',
                    'net.peer.port': 50000,
                    'client.port': 50000,
                    'http.route': '/validation_error',
                    'fastapi.route.name': 'validation_error',
                    'fastapi.route.operation_id': 'null',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {'fastapi.route.name': {}, 'fastapi.route.operation_id': {'type': 'null'}},
                    },
                    'fastapi.arguments.start_timestamp': '1970-01-01T00:00:03.000000Z',
                    'fastapi.arguments.end_timestamp': '1970-01-01T00:00:04.000000Z',
                    'fastapi.endpoint_function.start_timestamp': '1970-01-01T00:00:07.000000Z',
                    'fastapi.endpoint_function.end_timestamp': '1970-01-01T00:00:08.000000Z',
                    'http.status_code': 422,
                    'http.response.status_code': 422,
                    'logfire.level_num': 13,
                },
                'events': [
                    {
                        'name': 'exception',
                        'timestamp': 9000000000,
                        'attributes': {
                            'exception.type': 'fastapi.exceptions.RequestValidationError',
                            'exception.message': '0 validation errors:',
                            'exception.stacktrace': 'fastapi.exceptions.RequestValidationError: 0 validation errors:',
                            'exception.escaped': 'False',
                            'recorded_by_logfire_fastapi': True,
                            'logfire.exception.fingerprint': '0000000000000000000000000000000000000000000000000000000000000000',
                        },
                    }
                ],
            },
        ]
    )


def test_scrubbing(client: TestClient, exporter: TestExporter) -> None:
    os.environ['OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_SERVER_REQUEST'] = 'TestAuthorization'

    response = client.get(
        '/secret/test_auth?foo=foo_val&password=hunter2',
        headers={'TestAuthorization': 'Bearer abcd'},
    )
    assert response.status_code == 200

    # TODO scrub URL parameters
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'FastAPI arguments',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 5000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg_template': 'FastAPI arguments',
                    'logfire.msg': 'FastAPI arguments',
                    'values': (
                        {
                            'path_param': "[Scrubbed due to 'auth']",
                            'foo': 'foo_val',
                            'password': "[Scrubbed due to 'password']",
                            'testauthorization': "[Scrubbed due to 'auth']",
                        }
                    ),
                    'errors': [],
                    'custom_attr': 'custom_value',
                    'fastapi.route.operation_id': 'null',
                    'http.method': 'GET',
                    'http.route': '/secret/{path_param}',
                    'fastapi.route.name': 'secret',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'http.method': {},
                            'http.route': {},
                            'fastapi.route.name': {},
                            'fastapi.route.operation_id': {'type': 'null'},
                            'values': {'type': 'object'},
                            'errors': {'type': 'array'},
                            'custom_attr': {},
                        },
                    },
                    'logfire.scrubbed': (
                        [
                            {'path': ['attributes', 'values', 'path_param'], 'matched_substring': 'auth'},
                            {'path': ['attributes', 'values', 'password'], 'matched_substring': 'password'},
                            {'path': ['attributes', 'values', 'testauthorization'], 'matched_substring': 'auth'},
                        ]
                    ),
                },
            },
            {
                'name': '{method} {http.route} ({code.function})',
                'context': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 6000000000,
                'end_time': 9000000000,
                'attributes': {
                    'code.filepath': 'test_fastapi.py',
                    'code.function': 'get_secret',
                    'code.lineno': 123,
                    'method': 'GET',
                    'http.route': '/secret/{path_param}',
                    'logfire.msg_template': '{method} {http.route} ({code.function})',
                    'logfire.msg': 'GET /secret/{path_param} (get_secret)',
                    'logfire.json_schema': {'type': 'object', 'properties': {'method': {}, 'http.route': {}}},
                    'logfire.span_type': 'span',
                },
            },
            {
                'name': 'GET /secret/{path_param} http send response.start',
                'context': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 10000000000,
                'end_time': 11000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET /secret/{path_param} http send response.start',
                    'http.status_code': 200,
                    'asgi.event.type': 'http.response.start',
                    'logfire.level_num': 5,
                    'http.response.status_code': 200,
                },
            },
            {
                'name': 'GET /secret/{path_param} http send response.body',
                'context': {'trace_id': 1, 'span_id': 9, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 12000000000,
                'end_time': 13000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET /secret/{path_param} http send response.body',
                    'asgi.event.type': 'http.response.body',
                    'logfire.level_num': 5,
                },
            },
            {
                'name': 'GET /secret/{path_param}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 14000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': "GET /secret/test_auth ? foo='foo_val' & password='hunter2'",
                    'http.scheme': 'http',
                    'url.scheme': 'http',
                    'http.host': 'testserver',
                    'server.address': 'testserver',
                    'net.host.port': 80,
                    'server.port': 80,
                    'http.flavor': '1.1',
                    'network.protocol.version': '1.1',
                    'http.target': '/secret/test_auth',
                    'url.path': '/secret/test_auth',
                    'url.query': 'foo=foo_val&password=hunter2',
                    'http.url': 'http://testserver/secret/test_auth?foo=foo_val&password=hunter2',
                    'http.method': 'GET',
                    'http.request.method': 'GET',
                    'http.server_name': 'testserver',
                    'http.user_agent': 'testclient',
                    'user_agent.original': 'testclient',
                    'net.peer.ip': 'testclient',
                    'client.address': 'testclient',
                    'net.peer.port': 50000,
                    'client.port': 50000,
                    'http.route': '/secret/{path_param}',
                    'http.request.header.testauthorization': ("[Scrubbed due to 'auth']",),
                    'fastapi.route.name': 'secret',
                    'fastapi.route.operation_id': 'null',
                    'fastapi.arguments.start_timestamp': '1970-01-01T00:00:03.000000Z',
                    'fastapi.arguments.end_timestamp': '1970-01-01T00:00:04.000000Z',
                    'fastapi.arguments.values': {
                        'path_param': "[Scrubbed due to 'auth']",
                        'foo': 'foo_val',
                        'password': "[Scrubbed due to 'password']",
                        'testauthorization': "[Scrubbed due to 'auth']",
                    },
                    'fastapi.arguments.errors': [],
                    'custom_attr': 'custom_value',
                    'fastapi.endpoint_function.start_timestamp': '1970-01-01T00:00:07.000000Z',
                    'fastapi.endpoint_function.end_timestamp': '1970-01-01T00:00:08.000000Z',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'fastapi.route.name': {},
                            'fastapi.route.operation_id': {'type': 'null'},
                            'custom_attr': {},
                            'fastapi.arguments.values': {'type': 'object'},
                            'fastapi.arguments.errors': {'type': 'array'},
                        },
                    },
                    'http.status_code': 200,
                    'http.response.status_code': 200,
                    'logfire.scrubbed': (
                        [
                            {
                                'path': ['attributes', 'http.request.header.testauthorization'],
                                'matched_substring': 'auth',
                            },
                            {
                                'path': ['attributes', 'fastapi.arguments.values', 'path_param'],
                                'matched_substring': 'auth',
                            },
                            {
                                'path': ['attributes', 'fastapi.arguments.values', 'password'],
                                'matched_substring': 'password',
                            },
                            {
                                'path': ['attributes', 'fastapi.arguments.values', 'testauthorization'],
                                'matched_substring': 'auth',
                            },
                        ]
                    ),
                },
            },
        ]
    )


def test_scrubbing_validation_error_input(client: TestClient, exporter: TestExporter) -> None:
    response = client.post('/signup', json={'username': 'alice', 'password': 'hunter2'})
    assert response.status_code == 422

    [attributes] = [
        span['attributes']
        for span in exporter.exported_spans_as_dict(parse_json_attributes=True)
        if 'fastapi.arguments.errors' in span['attributes']
    ]
    assert attributes['fastapi.arguments.errors'] == snapshot(
        [
            {
                'type': 'string_too_short',
                'loc': ['body', 'password'],
                'msg': 'String should have at least 12 characters',
                'input': "[Scrubbed due to 'password']",
                'ctx': {'min_length': 12},
            }
        ]
    )
    assert attributes['logfire.scrubbed'] == snapshot(
        [{'path': ['attributes', 'fastapi.arguments.errors', 0, 'body', 'password'], 'matched_substring': 'password'}]
    )
    assert 'hunter2' not in json.dumps(exporter.exported_spans_as_dict())


def test_scrubbing_missing_validation_error_input(client: TestClient, exporter: TestExporter) -> None:
    response = client.post('/signup', json={'username': 'alice', 'api_key': 'secret-value'})
    assert response.status_code == 422

    [attributes] = [
        span['attributes']
        for span in exporter.exported_spans_as_dict(parse_json_attributes=True)
        if 'fastapi.arguments.errors' in span['attributes']
    ]
    [error] = attributes['fastapi.arguments.errors']
    assert error['loc'] == ['body', 'password']
    assert error['input'] == {'username': 'alice', 'api_key': "[Scrubbed due to 'api_key']"}


def make_request_hook_spans(record_send_receive: bool):
    # Instrument an app with request hooks to make sure that they work.
    # We make a new app here instead of using the fixtures because the same app can't be instrumented twice.
    # Then make a request to it to generate spans.
    # The tests then check that the spans are in the right place both with and without send/receive spans.
    app = FastAPI()
    # This endpoint reads the request body, which means that OTEL will create an ASGI receive span.
    app.post('/echo_body')(echo_body)
    client = TestClient(app)

    def server_request_hook(span: Any, _scope: dict[str, Any]):
        logfire.info('server_request_hook')
        set_user_attributes_on_raw_span(span, {'attr_key': 'attr_val'})
        span.add_event('server_request_hook')

    with logfire.instrument_fastapi(
        app,
        record_send_receive=record_send_receive,
        server_request_hook=server_request_hook,
        client_request_hook=lambda *_, **__: logfire.info('client_request_hook'),  # type: ignore
        client_response_hook=lambda *_, **__: logfire.info('client_response_hook'),  # type: ignore
        extra_spans=False,
    ):
        response = client.post('/echo_body', content=b'hello')
        assert response.status_code == 200
        assert response.content == b'"hello"'


def test_request_hooks_without_send_receiev_spans(exporter: TestExporter):
    make_request_hook_spans(record_send_receive=False)
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'server_request_hook',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 2000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'server_request_hook',
                    'logfire.msg': 'server_request_hook',
                    'code.filepath': 'test_fastapi.py',
                    'code.function': 'server_request_hook',
                    'code.lineno': 123,
                },
            },
            {
                'name': 'client_request_hook',
                'context': {'trace_id': 1, 'span_id': 4, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 7000000000,
                'end_time': 7000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'client_request_hook',
                    'logfire.msg': 'client_request_hook',
                    'code.filepath': 'test_fastapi.py',
                    'code.function': '<lambda>',
                    'code.lineno': 123,
                },
            },
            {
                'name': 'client_response_hook',
                'context': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 9000000000,
                'end_time': 9000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'client_response_hook',
                    'logfire.msg': 'client_response_hook',
                    'code.filepath': 'test_fastapi.py',
                    'code.function': '<lambda>',
                    'code.lineno': 123,
                },
            },
            {
                'name': 'client_response_hook',
                'context': {'trace_id': 1, 'span_id': 6, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 10000000000,
                'end_time': 10000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'client_response_hook',
                    'logfire.msg': 'client_response_hook',
                    'code.filepath': 'test_fastapi.py',
                    'code.function': '<lambda>',
                    'code.lineno': 123,
                },
            },
            {
                'name': 'POST /echo_body',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 11000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'POST /echo_body',
                    'http.scheme': 'http',
                    'url.scheme': 'http',
                    'http.host': 'testserver',
                    'server.address': 'testserver',
                    'net.host.port': 80,
                    'server.port': 80,
                    'http.flavor': '1.1',
                    'network.protocol.version': '1.1',
                    'http.target': '/echo_body',
                    'url.path': '/echo_body',
                    'http.url': 'http://testserver/echo_body',
                    'http.method': 'POST',
                    'http.request.method': 'POST',
                    'http.server_name': 'testserver',
                    'http.user_agent': 'testclient',
                    'user_agent.original': 'testclient',
                    'net.peer.ip': 'testclient',
                    'client.address': 'testclient',
                    'net.peer.port': 50000,
                    'client.port': 50000,
                    'http.route': '/echo_body',
                    'attr_key': 'attr_val',
                    'fastapi.route.name': 'echo_body',
                    'fastapi.route.operation_id': 'null',
                    'fastapi.arguments.start_timestamp': '1970-01-01T00:00:04.000000Z',
                    'fastapi.arguments.end_timestamp': '1970-01-01T00:00:05.000000Z',
                    'fastapi.arguments.values': {},
                    'fastapi.arguments.errors': [],
                    'fastapi.endpoint_function.start_timestamp': '1970-01-01T00:00:06.000000Z',
                    'fastapi.endpoint_function.end_timestamp': '1970-01-01T00:00:08.000000Z',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'attr_key': {},
                            'fastapi.route.name': {},
                            'fastapi.route.operation_id': {'type': 'null'},
                            'fastapi.arguments.values': {'type': 'object'},
                            'fastapi.arguments.errors': {'type': 'array'},
                        },
                    },
                    'http.status_code': 200,
                    'http.response.status_code': 200,
                },
                'events': [{'name': 'server_request_hook', 'timestamp': 3000000000}],
            },
        ]
    )


def test_request_hooks_with_send_receive_spans(exporter: TestExporter):
    make_request_hook_spans(record_send_receive=True)
    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'server_request_hook',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 2000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'server_request_hook',
                    'logfire.msg': 'server_request_hook',
                    'code.filepath': 'test_fastapi.py',
                    'code.function': 'server_request_hook',
                    'code.lineno': 123,
                },
            },
            {
                'name': 'client_request_hook',
                'context': {'trace_id': 1, 'span_id': 6, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 4, 'is_remote': False},
                'start_time': 8000000000,
                'end_time': 8000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'client_request_hook',
                    'logfire.msg': 'client_request_hook',
                    'code.filepath': 'test_fastapi.py',
                    'code.function': '<lambda>',
                    'code.lineno': 123,
                },
            },
            {
                'name': 'POST /echo_body http receive request',
                'context': {'trace_id': 1, 'span_id': 4, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 7000000000,
                'end_time': 9000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'POST /echo_body http receive request',
                    'logfire.level_num': 5,
                    'asgi.event.type': 'http.request',
                },
            },
            {
                'name': 'client_response_hook',
                'context': {'trace_id': 1, 'span_id': 9, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'start_time': 12000000000,
                'end_time': 12000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'client_response_hook',
                    'logfire.msg': 'client_response_hook',
                    'code.filepath': 'test_fastapi.py',
                    'code.function': '<lambda>',
                    'code.lineno': 123,
                },
            },
            {
                'name': 'POST /echo_body http send response.start',
                'context': {'trace_id': 1, 'span_id': 7, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 11000000000,
                'end_time': 13000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'POST /echo_body http send response.start',
                    'logfire.level_num': 5,
                    'asgi.event.type': 'http.response.start',
                    'http.status_code': 200,
                    'http.response.status_code': 200,
                },
            },
            {
                'name': 'client_response_hook',
                'context': {'trace_id': 1, 'span_id': 12, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 10, 'is_remote': False},
                'start_time': 15000000000,
                'end_time': 15000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'client_response_hook',
                    'logfire.msg': 'client_response_hook',
                    'code.filepath': 'test_fastapi.py',
                    'code.function': '<lambda>',
                    'code.lineno': 123,
                },
            },
            {
                'name': 'POST /echo_body http send response.body',
                'context': {'trace_id': 1, 'span_id': 10, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 14000000000,
                'end_time': 16000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'POST /echo_body http send response.body',
                    'logfire.level_num': 5,
                    'asgi.event.type': 'http.response.body',
                },
            },
            {
                'name': 'POST /echo_body',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 17000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'POST /echo_body',
                    'http.scheme': 'http',
                    'url.scheme': 'http',
                    'http.host': 'testserver',
                    'server.address': 'testserver',
                    'net.host.port': 80,
                    'server.port': 80,
                    'http.flavor': '1.1',
                    'network.protocol.version': '1.1',
                    'http.target': '/echo_body',
                    'url.path': '/echo_body',
                    'http.url': 'http://testserver/echo_body',
                    'http.method': 'POST',
                    'http.request.method': 'POST',
                    'http.server_name': 'testserver',
                    'http.user_agent': 'testclient',
                    'user_agent.original': 'testclient',
                    'net.peer.ip': 'testclient',
                    'client.address': 'testclient',
                    'net.peer.port': 50000,
                    'client.port': 50000,
                    'http.route': '/echo_body',
                    'attr_key': 'attr_val',
                    'fastapi.route.name': 'echo_body',
                    'fastapi.route.operation_id': 'null',
                    'fastapi.arguments.start_timestamp': '1970-01-01T00:00:04.000000Z',
                    'fastapi.arguments.end_timestamp': '1970-01-01T00:00:05.000000Z',
                    'fastapi.arguments.values': {},
                    'fastapi.arguments.errors': [],
                    'fastapi.endpoint_function.start_timestamp': '1970-01-01T00:00:06.000000Z',
                    'fastapi.endpoint_function.end_timestamp': '1970-01-01T00:00:10.000000Z',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'attr_key': {},
                            'fastapi.route.name': {},
                            'fastapi.route.operation_id': {'type': 'null'},
                            'fastapi.arguments.values': {'type': 'object'},
                            'fastapi.arguments.errors': {'type': 'array'},
                        },
                    },
                    'http.status_code': 200,
                    'http.response.status_code': 200,
                },
                'events': [
                    {
                        'name': 'server_request_hook',
                        'timestamp': 3000000000,
                    }
                ],
            },
        ]
    )


def test_websocket(client: TestClient, exporter: TestExporter) -> None:
    with client.websocket_connect('/ws/foo') as websocket:
        websocket.send_text('ping')
        data = websocket.receive_text()
        assert data == 'pong'

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'FastAPI arguments',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 5000000000,
                'attributes': {
                    'logfire.msg_template': 'FastAPI arguments',
                    'logfire.msg': 'FastAPI arguments',
                    'logfire.span_type': 'span',
                    'fastapi.route.name': 'websocket_endpoint',
                    'http.route': '/ws/{name}',
                    'logfire.level_num': 5,
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {'http.route': {}, 'fastapi.route.name': {}},
                    },
                },
            },
            {
                'name': 'websocket_endpoint: {name}',
                'context': {'trace_id': 1, 'span_id': 5, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 6000000000,
                'end_time': 6000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'websocket_endpoint: {name}',
                    'logfire.msg': 'websocket_endpoint: foo',
                    'code.filepath': 'test_fastapi.py',
                    'code.function': 'websocket_endpoint',
                    'code.lineno': 123,
                    'name': 'foo',
                    'logfire.json_schema': {'type': 'object', 'properties': {'name': {}}},
                },
            },
            {
                'name': 'HTTP /ws/{name} websocket receive connect',
                'context': {'trace_id': 1, 'span_id': 6, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 7000000000,
                'end_time': 8000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'HTTP /ws/{name} websocket receive connect',
                    'logfire.level_num': 5,
                    'asgi.event.type': 'websocket.connect',
                },
            },
            {
                'name': 'HTTP /ws/{name} websocket send accept',
                'context': {'trace_id': 1, 'span_id': 8, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 9000000000,
                'end_time': 10000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'HTTP /ws/{name} websocket send accept',
                    'logfire.level_num': 5,
                    'asgi.event.type': 'websocket.accept',
                },
            },
            {
                'name': 'HTTP /ws/{name} websocket receive',
                'context': {'trace_id': 1, 'span_id': 10, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 11000000000,
                'end_time': 12000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'HTTP /ws/{name} websocket receive',
                    'logfire.level_num': 5,
                    'http.status_code': 200,
                    'http.response.status_code': 200,
                    'asgi.event.type': 'websocket.receive',
                },
            },
            {
                'name': 'HTTP /ws/{name} websocket send',
                'context': {'trace_id': 1, 'span_id': 12, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 13000000000,
                'end_time': 14000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'HTTP /ws/{name} websocket send',
                    'logfire.level_num': 5,
                    'asgi.event.type': 'websocket.send',
                    'http.status_code': 200,
                    'http.response.status_code': 200,
                },
            },
            {
                'name': 'HTTP /ws/{name} websocket send close',
                'context': {'trace_id': 1, 'span_id': 14, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 15000000000,
                'end_time': 16000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'HTTP /ws/{name} websocket send close',
                    'logfire.level_num': 5,
                    'asgi.event.type': 'websocket.close',
                },
            },
            {
                'name': 'HTTP /ws/{name}',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 17000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'HTTP /ws/foo',
                    'http.scheme': 'ws',
                    'url.scheme': 'ws',
                    'http.host': 'testserver',
                    'server.address': 'testserver',
                    'client.address': 'testclient',
                    'net.host.port': 80,
                    'server.port': 80,
                    'http.target': '/ws/foo',
                    'url.path': '/ws/foo',
                    'http.url': 'ws://testserver/ws/foo',
                    'http.server_name': 'testserver',
                    'http.user_agent': 'testclient',
                    'user_agent.original': 'testclient',
                    'net.peer.ip': 'testclient',
                    'net.peer.port': 50000,
                    'client.port': 50000,
                    'http.route': '/ws/{name}',
                    'fastapi.route.name': 'websocket_endpoint',
                    'logfire.json_schema': {'type': 'object', 'properties': {'fastapi.route.name': {}}},
                    'fastapi.arguments.start_timestamp': '1970-01-01T00:00:03.000000Z',
                    'fastapi.arguments.end_timestamp': '1970-01-01T00:00:04.000000Z',
                    'http.status_code': 200,
                    'http.response.status_code': 200,
                },
            },
        ]
    )


def test_sampled_out(client: TestClient, exporter: TestExporter, config_kwargs: dict[str, Any]) -> None:
    logfire.configure(**config_kwargs, sampling=logfire.SamplingOptions(head=0))
    make_request_hook_spans(record_send_receive=True)
    make_request_hook_spans(record_send_receive=False)

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == []
