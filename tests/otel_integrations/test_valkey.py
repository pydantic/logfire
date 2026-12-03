from __future__ import annotations

import importlib
import sys
from collections.abc import Iterator
from typing import Any
from unittest import mock

import pytest
from inline_snapshot import snapshot
from valkey.exceptions import BusyLoadingError, NoScriptError, ResponseError

import logfire
from logfire._internal.integrations.valkey import uninstrument_valkey
from logfire.integrations.valkey import RequestHookContext, ResponseHookContext
from logfire.testing import TestExporter


def _sync_execute(client: Any, *args: Any) -> Any:
    return client.execute_command(*args)


async def _async_execute(client: Any, *args: Any) -> Any:
    return await client.execute_command(*args)


@pytest.fixture
def valkey_behavior(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """Patch both Valkey clients with fakes so no server is needed, then instrument."""
    from valkey import Valkey
    from valkey.asyncio import Valkey as AsyncValkey

    behavior: dict[str, Any] = {'error': None}

    def fake_sync(self: Any, *args: Any, **kwargs: Any) -> Any:
        if behavior['error'] is not None:
            raise behavior['error']
        return 'OK'

    async def fake_async(self: Any, *args: Any, **kwargs: Any) -> Any:
        if behavior['error'] is not None:
            raise behavior['error']
        return 'OK'

    monkeypatch.setattr(Valkey, 'execute_command', fake_sync)
    monkeypatch.setattr(AsyncValkey, 'execute_command', fake_async)
    logfire.instrument_valkey()
    try:
        yield behavior
    finally:
        uninstrument_valkey()


def test_instrument_valkey(valkey_behavior: dict[str, Any], exporter: TestExporter):
    from valkey import Valkey

    client = Valkey(host='localhost', port=6379, db=0)
    assert _sync_execute(client, 'SET', 'my-key', 123) == 'OK'

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'SET',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_valkey.py',
                    'code.function': '_sync_execute',
                    'code.lineno': 123,
                    'logfire.msg_template': '{db.query.text}',
                    'logfire.span_type': 'span',
                    'logfire.msg': 'SET ? ?',
                    'db.operation.name': 'SET',
                    'db.system.name': 'valkey',
                    'db.query.text': 'SET ? ?',
                    'db.valkey.args_length': 3,
                    'db.namespace': '0',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'db.system.name': {},
                            'db.query.text': {},
                            'db.valkey.args_length': {},
                            'db.operation.name': {},
                            'server.address': {},
                            'db.namespace': {},
                        },
                    },
                    'server.address': 'localhost',
                },
            }
        ]
    )


def test_instrument_valkey_capture_statement(valkey_behavior: dict[str, Any], exporter: TestExporter):
    from valkey import Valkey

    uninstrument_valkey()
    logfire.instrument_valkey(capture_statement=True)

    client = Valkey(host='localhost', port=6379, db=0)
    assert _sync_execute(client, 'SET', b'my-key', 123) == 'OK'

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'SET',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_valkey.py',
                    'code.function': '_sync_execute',
                    'code.lineno': 123,
                    'logfire.msg_template': '{db.query.text}',
                    'logfire.span_type': 'span',
                    'logfire.msg': 'SET ? ?',
                    'db.operation.name': 'SET',
                    'db.system.name': 'valkey',
                    'db.query.text': 'SET ? ?',
                    'db.valkey.command': 'SET my-key 123',
                    'db.valkey.args_length': 3,
                    'db.namespace': '0',
                    'server.address': 'localhost',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'db.system.name': {},
                            'db.query.text': {},
                            'db.valkey.args_length': {},
                            'db.operation.name': {},
                            'server.address': {},
                            'db.namespace': {},
                            'db.valkey.command': {},
                        },
                    },
                },
            }
        ]
    )


def test_instrument_valkey_empty_args(valkey_behavior: dict[str, Any], exporter: TestExporter):
    from valkey import Valkey

    client = Valkey(host='localhost', port=6379, db=0)
    assert _sync_execute(client) == 'OK'

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'valkey',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_valkey.py',
                    'code.function': '_sync_execute',
                    'code.lineno': 123,
                    'logfire.msg_template': '{db.query.text}',
                    'logfire.span_type': 'span',
                    'logfire.msg': '',
                    'db.system.name': 'valkey',
                    'db.query.text': '',
                    'db.valkey.args_length': 0,
                    'db.namespace': '0',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'db.system.name': {},
                            'db.query.text': {},
                            'db.valkey.args_length': {},
                            'server.address': {},
                            'db.namespace': {},
                        },
                    },
                    'server.address': 'localhost',
                },
            }
        ]
    )


def test_instrument_valkey_compound_command_redacted(valkey_behavior: dict[str, Any], exporter: TestExporter):
    """`execute_command('AUTH secret')` is valid — credentials must not leak with capture off."""
    from valkey import Valkey

    client = Valkey(host='localhost', port=6379, db=0)
    assert _sync_execute(client, 'AUTH secret123') == 'OK'

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'AUTH',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_valkey.py',
                    'code.function': '_sync_execute',
                    'code.lineno': 123,
                    'logfire.msg_template': '{db.query.text}',
                    'logfire.span_type': 'span',
                    'logfire.msg': 'AUTH ?',
                    'db.operation.name': 'AUTH',
                    'db.system.name': 'valkey',
                    'db.query.text': 'AUTH ?',
                    'db.valkey.args_length': 2,
                    'db.namespace': '0',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'db.system.name': {},
                            'db.query.text': {},
                            'db.valkey.args_length': {},
                            'db.operation.name': {},
                            'server.address': {},
                            'db.namespace': {},
                        },
                    },
                    'server.address': 'localhost',
                },
            }
        ]
    )


def test_instrument_valkey_whitespace_command(valkey_behavior: dict[str, Any], exporter: TestExporter):
    """Whitespace-only first arg has no verb — must not leak and must not crash."""
    from valkey import Valkey

    client = Valkey(host='localhost', port=6379, db=0)
    assert _sync_execute(client, '   ') == 'OK'

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'valkey',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_valkey.py',
                    'code.function': '_sync_execute',
                    'code.lineno': 123,
                    'logfire.msg_template': '{db.query.text}',
                    'logfire.span_type': 'span',
                    'logfire.msg': '?',
                    'db.system.name': 'valkey',
                    'db.query.text': '?',
                    'db.valkey.args_length': 1,
                    'db.namespace': '0',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'db.system.name': {},
                            'db.query.text': {},
                            'db.valkey.args_length': {},
                            'server.address': {},
                            'db.namespace': {},
                        },
                    },
                    'server.address': 'localhost',
                },
            }
        ]
    )


def test_instrument_valkey_bytes_command(valkey_behavior: dict[str, Any], exporter: TestExporter):
    from valkey import Valkey

    client = Valkey(host='localhost', port=6379, db=0)
    assert _sync_execute(client, b'SET', b'my-key', b'123') == 'OK'

    spans = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert spans[0]['name'] == 'SET'
    assert spans[0]['attributes']['db.query.text'] == 'SET ? ?'
    assert spans[0]['attributes']['db.valkey.args_length'] == 3


def test_valkey_tokenizes_binary_commands_without_calling_user_code(
    valkey_behavior: dict[str, Any], exporter: TestExporter
) -> None:
    from valkey import Valkey

    class Command(bytes):
        def __bytes__(self) -> bytes:
            raise ValueError('do not convert the command')

    client = Valkey()
    assert _sync_execute(client, Command(b'GET'), 'key') == 'OK'
    assert _sync_execute(client, bytearray(b'SET'), 'key', 'value') == 'OK'
    assert [span['attributes']['db.query.text'] for span in exporter.exported_spans_as_dict()] == [
        'GET ?',
        'SET ? ?',
    ]


def test_valkey_nondefault_server_port(valkey_behavior: dict[str, Any], exporter: TestExporter) -> None:
    from valkey import Valkey

    assert _sync_execute(Valkey(port=6380), 'PING') == 'OK'
    (span,) = exporter.exported_spans_as_dict()
    assert span['attributes']['server.port'] == 6380


def test_instrument_valkey_no_connection_attributes(
    monkeypatch: pytest.MonkeyPatch, valkey_behavior: dict[str, Any], exporter: TestExporter
):
    from valkey import ConnectionPool, Valkey

    pool = ConnectionPool(host='localhost', port=6379, db=0)
    client = Valkey(connection_pool=pool)
    monkeypatch.setattr(pool, 'connection_kwargs', {})
    assert _sync_execute(client, 'GET', 'my-key') == 'OK'

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'GET',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_valkey.py',
                    'code.function': '_sync_execute',
                    'code.lineno': 123,
                    'logfire.msg_template': '{db.query.text}',
                    'logfire.span_type': 'span',
                    'logfire.msg': 'GET ?',
                    'db.operation.name': 'GET',
                    'db.system.name': 'valkey',
                    'db.query.text': 'GET ?',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'db.system.name': {},
                            'db.query.text': {},
                            'db.valkey.args_length': {},
                            'db.operation.name': {},
                        },
                    },
                    'db.valkey.args_length': 2,
                },
            }
        ]
    )


def test_instrument_valkey_error(valkey_behavior: dict[str, Any], exporter: TestExporter):
    from valkey import Valkey

    valkey_behavior['error'] = ValueError('boom')

    client = Valkey(host='localhost', port=6379, db=0)
    with pytest.raises(ValueError, match='boom'):
        _sync_execute(client, 'GET', 'my-key')

    spans = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert len(spans) == 1
    assert spans[0]['name'] == 'GET'
    assert spans[0]['attributes']['db.system.name'] == 'valkey'
    assert spans[0]['attributes']['error.type'] == 'ValueError'
    assert [e['name'] for e in spans[0]['events']] == ['exception']


def test_valkey_server_error_records_exception_message(valkey_behavior: dict[str, Any], exporter: TestExporter) -> None:
    from valkey import Valkey

    error = ResponseError("unknown command 'GTE', with args beginning with: 'private-key-123'")
    valkey_behavior['error'] = error
    with pytest.raises(ResponseError) as exc_info:
        _sync_execute(Valkey(), 'GTE', 'private-key-123')

    assert exc_info.value is error
    (span,) = exporter.exported_spans_as_dict()
    (event,) = span['events']
    assert span['attributes']['error.type'] == 'ResponseError'
    assert 'db.response.status_code' not in span['attributes']
    assert event['attributes']['exception.type'] == 'valkey.exceptions.ResponseError'
    assert event['attributes']['exception.message'] == str(error)
    assert 'private-key-123' in event['attributes']['exception.stacktrace']
    assert exporter.exported_spans[-1].status.description == f'ResponseError: {error}'


@pytest.mark.parametrize(
    ('error', 'code'),
    [
        (ResponseError('WRONGTYPE Operation against a key holding the wrong kind of value'), 'WRONGTYPE'),
        (NoScriptError('No matching script. Please use EVAL.'), 'NOSCRIPT'),
        (BusyLoadingError('Valkey is loading the dataset in memory'), 'LOADING'),
    ],
)
def test_valkey_server_error_records_known_status_code(
    error: Exception, code: str, valkey_behavior: dict[str, Any], exporter: TestExporter
) -> None:
    from valkey import Valkey

    valkey_behavior['error'] = error
    with pytest.raises(type(error)):
        _sync_execute(Valkey(), 'GET', 'key')

    (span,) = exporter.exported_spans_as_dict()
    assert span['attributes']['db.response.status_code'] == code
    assert span['attributes']['error.type'] == code


def test_instrument_valkey_with_hooks(valkey_behavior: dict[str, Any], exporter: TestExporter):
    from valkey import Valkey

    def request_hook(context: RequestHookContext) -> None:
        context.span.set_attribute('potato', 'tomato')

    def response_hook(context: ResponseHookContext) -> None:
        context.span.set_attribute('response', str(context.response))

    uninstrument_valkey()
    logfire.instrument_valkey(request_hook=request_hook, response_hook=response_hook)

    client = Valkey(host='localhost', port=6379, db=0)
    assert _sync_execute(client, 'GET', 'my-key') == 'OK'

    spans = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert spans[0]['attributes']['potato'] == 'tomato'
    assert spans[0]['attributes']['response'] == 'OK'


def test_instrument_valkey_hook_error(valkey_behavior: dict[str, Any], exporter: TestExporter):
    from valkey import Valkey

    def bad_hook(context: RequestHookContext | ResponseHookContext) -> None:
        raise RuntimeError('hook failure')

    uninstrument_valkey()
    logfire.instrument_valkey(request_hook=bad_hook, response_hook=bad_hook)

    client = Valkey(host='localhost', port=6379, db=0)
    assert _sync_execute(client, 'GET', 'my-key') == 'OK'

    spans = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert len(spans) == 1
    assert spans[0]['name'] == 'GET'


@pytest.mark.anyio
async def test_instrument_valkey_async(valkey_behavior: dict[str, Any], exporter: TestExporter):
    from valkey.asyncio import Valkey as AsyncValkey

    client = AsyncValkey(host='localhost', port=6379, db=0)
    assert await _async_execute(client, 'SET', 'my-key', 123) == 'OK'

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'SET',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'test_valkey.py',
                    'code.function': '_async_execute',
                    'code.lineno': 123,
                    'logfire.msg_template': '{db.query.text}',
                    'logfire.span_type': 'span',
                    'logfire.msg': 'SET ? ?',
                    'db.operation.name': 'SET',
                    'db.system.name': 'valkey',
                    'db.query.text': 'SET ? ?',
                    'db.valkey.args_length': 3,
                    'db.namespace': '0',
                    'logfire.json_schema': {
                        'type': 'object',
                        'properties': {
                            'db.system.name': {},
                            'db.query.text': {},
                            'db.valkey.args_length': {},
                            'db.operation.name': {},
                            'server.address': {},
                            'db.namespace': {},
                        },
                    },
                    'server.address': 'localhost',
                },
            }
        ]
    )


@pytest.mark.anyio
async def test_instrument_valkey_async_error(valkey_behavior: dict[str, Any], exporter: TestExporter):
    from valkey.asyncio import Valkey as AsyncValkey

    valkey_behavior['error'] = ConnectionError('lost')

    client = AsyncValkey(host='localhost', port=6379, db=0)
    with pytest.raises(ConnectionError, match='lost'):
        await _async_execute(client, 'GET', 'my-key')

    spans = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert len(spans) == 1
    assert [e['name'] for e in spans[0]['events']] == ['exception']


def test_instrument_valkey_idempotent(valkey_behavior: dict[str, Any], exporter: TestExporter):
    from valkey import Valkey

    logfire.instrument_valkey()
    logfire.instrument_valkey()

    client = Valkey(host='localhost', port=6379, db=0)
    assert _sync_execute(client, 'PING') == 'OK'

    assert len(exporter.exported_spans_as_dict()) == 1


def test_uninstrument_valkey_preserves_later_wrappers(
    monkeypatch: pytest.MonkeyPatch, valkey_behavior: dict[str, Any], exporter: TestExporter
) -> None:
    from valkey import Valkey

    instrumented = vars(Valkey)['execute_command']

    def later_wrapper(self: Valkey, *args: Any, **kwargs: Any) -> Any:
        return instrumented(self, *args, **kwargs)

    monkeypatch.setattr(Valkey, 'execute_command', later_wrapper)
    uninstrument_valkey()
    assert vars(Valkey)['execute_command'] is later_wrapper
    client = Valkey()
    assert _sync_execute(client, 'PING') == 'OK'
    assert not exporter.exported_spans_as_dict()

    logfire.instrument_valkey()
    assert _sync_execute(client, 'PING') == 'OK'
    assert len(exporter.exported_spans_as_dict()) == 1
    uninstrument_valkey()
    # Undo this patch before the fixture restores its fake command methods.
    monkeypatch.undo()


def test_uninstrument_valkey_without_instrument():
    uninstrument_valkey()
    uninstrument_valkey()


def test_missing_valkey_dependency() -> None:
    with mock.patch.dict('sys.modules', {'valkey': None}):
        # Evict cached integration modules so the missing `valkey` dependency is actually exercised.
        sys.modules.pop('logfire._internal.integrations.valkey', None)
        with pytest.raises(RuntimeError) as exc_info:
            importlib.import_module('logfire._internal.integrations.valkey')
        assert str(exc_info.value) == snapshot(
            """\
`logfire.instrument_valkey()` requires the `valkey` package.
You can install this with:
    pip install 'logfire[valkey]'\
"""
        )


def test_unrelated_import_error_reraised() -> None:
    """Unrelated ModuleNotFoundError must not be masked as missing valkey."""
    import builtins

    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == 'valkey':
            raise ModuleNotFoundError("No module named 'other_dep'", name='other_dep')
        return real_import(name, *args, **kwargs)

    with mock.patch.dict(sys.modules), mock.patch('builtins.__import__', side_effect=fake_import):
        sys.modules.pop('logfire._internal.integrations.valkey', None)
        with pytest.raises(ModuleNotFoundError) as exc_info:
            importlib.import_module('logfire._internal.integrations.valkey')
        assert exc_info.value.name == 'other_dep'


def test_internal_exception_does_not_block_valkey_command(valkey_behavior: dict[str, Any]) -> None:
    from valkey import Valkey

    class Unprintable:
        def __str__(self) -> str:
            raise ValueError('cannot format telemetry')

    uninstrument_valkey()
    logfire.instrument_valkey(capture_statement=True)
    assert _sync_execute(Valkey(), 'SET', 'key', Unprintable()) == 'OK'


def test_valkey_capture_scrubs_secrets(valkey_behavior: dict[str, Any], exporter: TestExporter) -> None:
    from valkey import Valkey

    uninstrument_valkey()
    logfire.instrument_valkey(capture_statement=True)
    client = Valkey()
    _sync_execute(client, 'AUTH', 'opaque-credential-123')
    _sync_execute(client, 'SENTINEL CONFIG SET', 'sentinel-pass', 'sentinel-credential-789')
    _sync_execute(client, 'SET', 'password', 'another-credential-456')
    spans = exporter.exported_spans_as_dict(parse_json_attributes=True)
    assert spans[0]['name'] == 'AUTH'
    assert spans[0]['attributes']['db.operation.name'] == 'AUTH'
    assert spans[0]['attributes']['db.query.text'] == 'AUTH ?'
    assert spans[0]['attributes']['logfire.msg'] == 'AUTH ?'
    assert 'db.valkey.command' not in spans[0]['attributes']
    assert spans[1]['name'] == 'SENTINEL'
    assert 'db.valkey.command' not in spans[1]['attributes']
    assert 'Scrubbed' in spans[2]['attributes']['db.valkey.command']
    assert 'opaque-credential-123' not in str(spans)
    assert 'sentinel-credential-789' not in str(spans)
    assert 'another-credential-456' not in str(spans)


@pytest.mark.anyio
async def test_valkey_context_and_suppression(valkey_behavior: dict[str, Any], exporter: TestExporter) -> None:
    from opentelemetry.trace import get_current_span
    from valkey.asyncio import Valkey

    def request_hook(context: RequestHookContext) -> None:
        assert context.client is client
        assert context.args == ('PING',)
        context.span.set_attribute('request_hook_called', True)

    def response_hook(context: ResponseHookContext) -> None:
        assert context.client is client
        assert context.response == 'OK'
        context.span.set_attribute('response_hook_called', True)

    client = Valkey()
    uninstrument_valkey()
    logfire.instrument_valkey(request_hook=request_hook, response_hook=response_hook)
    with logfire.span('parent') as parent:
        assert await _async_execute(client, 'PING') == 'OK'
        assert get_current_span().get_span_context() == parent.context
        with logfire.suppress_instrumentation():
            assert await _async_execute(client, 'PING') == 'OK'
    command, parent_span = exporter.exported_spans_as_dict(include_instrumentation_scope=True)
    assert command['parent'] == parent_span['context']
    assert command['instrumentation_scope'] == 'logfire.valkey'
    assert command['attributes']['request_hook_called'] is True
    assert command['attributes']['response_hook_called'] is True


def test_valkey_non_recording_command_keeps_client_behavior(
    valkey_behavior: dict[str, Any], config_kwargs: dict[str, Any], exporter: TestExporter
) -> None:
    from valkey import Valkey

    uninstrument_valkey()
    logfire.instrument_valkey(capture_statement=True)
    logfire.configure(**config_kwargs, sampling=logfire.SamplingOptions(head=0))
    assert _sync_execute(Valkey(), 'PING') == 'OK'
    assert not exporter.exported_spans_as_dict()


def test_valkey_suppressed_and_malformed_commands(valkey_behavior: dict[str, Any], exporter: TestExporter) -> None:
    from valkey import Valkey

    client = Valkey()
    with logfire.suppress_instrumentation():
        assert _sync_execute(client, 'PING') == 'OK'
    assert _sync_execute(client, 123) == 'OK'
    (span,) = exporter.exported_spans_as_dict()
    assert span['name'] == 'valkey'
    assert span['attributes']['db.query.text'] == '?'


def test_valkey_instruments_existing_client_at_transport_boundary(
    monkeypatch: pytest.MonkeyPatch, exporter: TestExporter
) -> None:
    from valkey import Connection, ConnectionPool, Valkey

    pool = ConnectionPool()
    client = Valkey(connection_pool=pool)
    connection = Connection()
    send = mock.Mock()
    monkeypatch.setattr(pool, 'get_connection', mock.Mock(return_value=connection))
    monkeypatch.setattr(pool, 'release', mock.Mock())
    monkeypatch.setattr(connection, 'send_command', send)
    monkeypatch.setattr(connection, 'read_response', mock.Mock(return_value=b'PONG'))

    logfire.instrument_valkey()
    try:
        assert client.ping() is True  # pyright: ignore[reportUnknownMemberType]
    finally:
        uninstrument_valkey()

    assert send.call_args.args == ('PING',)
    assert len(exporter.exported_spans_as_dict()) == 1
    span = exporter.exported_spans[-1]
    assert span.name == 'PING'
    assert span.kind.name == 'CLIENT'


@pytest.mark.anyio
@pytest.mark.parametrize('asynchronous', [False, True])
async def test_valkey_attributes_available_to_sampler(
    asynchronous: bool, valkey_behavior: dict[str, Any], config_kwargs: dict[str, Any]
) -> None:
    from opentelemetry.sdk.trace.sampling import ALWAYS_ON
    from valkey import Valkey
    from valkey.asyncio import Valkey as AsyncValkey

    logfire.configure(**config_kwargs, sampling=logfire.SamplingOptions(head=ALWAYS_ON))
    with mock.patch.object(ALWAYS_ON, 'should_sample', wraps=ALWAYS_ON.should_sample) as sample:
        if asynchronous:
            assert await _async_execute(AsyncValkey(host='cache.example', port=6380, db=3), 'get', 'key') == 'OK'
        else:
            assert _sync_execute(Valkey(host='cache.example', port=6380, db=3), 'get', 'key') == 'OK'

    sample.assert_called_once()
    attributes = sample.call_args.args[4]
    assert attributes['db.system.name'] == 'valkey'
    assert attributes['db.operation.name'] == 'get'
    assert attributes['db.query.text'] == 'GET ?'
    assert attributes['db.namespace'] == '3'
    assert attributes['server.address'] == 'cache.example'
    assert attributes['server.port'] == 6380


def test_valkey_unix_socket_address(valkey_behavior: dict[str, Any], exporter: TestExporter) -> None:
    from valkey import Valkey

    assert _sync_execute(Valkey(unix_socket_path='/tmp/valkey.sock'), 'PING') == 'OK'
    (span,) = exporter.exported_spans_as_dict()
    assert span['attributes']['server.address'] == '/tmp/valkey.sock'
    assert 'server.port' not in span['attributes']


def test_internal_exception_reading_valkey_metadata(
    monkeypatch: pytest.MonkeyPatch, valkey_behavior: dict[str, Any], exporter: TestExporter
) -> None:
    from valkey import ConnectionPool, Valkey

    pool = ConnectionPool()
    client = Valkey(connection_pool=pool)
    monkeypatch.setattr(pool, 'connection_kwargs', None)
    assert _sync_execute(client, 'PING') == 'OK'
    (span,) = exporter.exported_spans_as_dict()
    assert span['attributes']['db.system.name'] == 'valkey'
    assert span['attributes']['db.operation.name'] == 'PING'


@pytest.mark.parametrize(
    ('command', 'arguments', 'procedure'),
    [
        ('FCALL', ('lookup', 0), 'lookup'),
        ('FCALL_RO', (b'lookup', 0), 'lookup'),
        ('EVALSHA', ('a' * 40, 0), 'a' * 40),
        (b'EVALSHA_RO', (b'b' * 40, 0), 'b' * 40),
        ('fcall lookup', (0,), 'lookup'),
        ('FCALL', (), None),
        ('EVAL', ('return 1', 0), None),
        ('GET', ('key',), None),
    ],
)
def test_valkey_stored_procedure_identifiers(
    command: str | bytes,
    arguments: tuple[Any, ...],
    procedure: str | None,
    valkey_behavior: dict[str, Any],
    exporter: TestExporter,
) -> None:
    from valkey import Valkey

    assert _sync_execute(Valkey(), command, *arguments) == 'OK'
    (span,) = exporter.exported_spans_as_dict()
    assert span['attributes'].get('db.stored_procedure.name') == procedure
    assert 'return 1' not in str(span)


def test_valkey_query_text_is_bounded(valkey_behavior: dict[str, Any], exporter: TestExporter) -> None:
    from valkey import Valkey

    keys = ('private-key',) * 10_000
    assert _sync_execute(Valkey(), 'MGET', *keys) == 'OK'
    (span,) = exporter.exported_spans_as_dict()
    assert len(span['attributes']['db.query.text']) <= 2048
    assert span['attributes']['db.valkey.args_length'] == 10_001
    assert 'private-key' not in str(span)


@pytest.mark.parametrize('many_arguments', [False, True])
def test_valkey_captured_command_is_bounded(
    many_arguments: bool, valkey_behavior: dict[str, Any], exporter: TestExporter
) -> None:
    from valkey import Valkey

    uninstrument_valkey()
    logfire.instrument_valkey(capture_statement=True)
    if many_arguments:
        command = 'MGET'
        arguments = ('key',) * 10_000
    else:
        command = 'SET'
        arguments = ('key', 'x' * 10_000)
    assert _sync_execute(Valkey(), command, *arguments) == 'OK'
    (span,) = exporter.exported_spans_as_dict()
    captured = span['attributes']['db.valkey.command']
    assert len(captured) <= 2048
    assert captured.startswith(f'{command} ')
    assert '...' in captured


@pytest.mark.parametrize('payload', [b'x' * 10_000, bytearray(b'x' * 10_000)], ids=['bytes', 'bytearray'])
def test_valkey_captured_binary_command_is_bounded(
    payload: bytes | bytearray, valkey_behavior: dict[str, Any], exporter: TestExporter
) -> None:
    from valkey import Valkey

    uninstrument_valkey()
    logfire.instrument_valkey(capture_statement=True)
    assert _sync_execute(Valkey(), 'SET', 'key', payload) == 'OK'

    (span,) = exporter.exported_spans_as_dict()
    captured = span['attributes']['db.valkey.command']
    assert len(captured) <= 2048
    assert captured.startswith('SET key ')
    assert '...' in captured
