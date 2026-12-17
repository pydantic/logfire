from __future__ import annotations

import importlib
from unittest import mock

import mysql.connector
import pytest
from dirty_equals import IsFloat, IsInt, IsPartialDict, IsStr
from inline_snapshot import snapshot
from opentelemetry.instrumentation.mysql import MySQLInstrumentor
from testcontainers.mysql import MySqlContainer

import logfire
import logfire._internal.integrations.mysql
from logfire.testing import TestExporter


@pytest.fixture(scope='module')
def mysql_container():
    with MySqlContainer() as mysql_container:
        yield mysql_container


def get_mysql_connection(mysql_container: MySqlContainer):
    host = mysql_container.get_container_host_ip()
    port = mysql_container.get_exposed_port(3306)
    connection = mysql.connector.connect(host=host, port=port, user='test', password='test', database='test')
    return connection


def test_mysql_instrumentation(exporter: TestExporter, mysql_container: MySqlContainer):
    # The instrumentation's declared upper bound (mysql-connector-python < 10.0) rejects the
    # server-version-aligned 26.x releases even though they're functionally unchanged:
    # https://github.com/open-telemetry/opentelemetry-python-contrib/issues/4921
    logfire.instrument_mysql(skip_dep_check=True)

    with get_mysql_connection(mysql_container) as conn:
        with conn.cursor() as cursor:
            cursor.execute('DROP TABLE IF EXISTS test')
            cursor.execute('CREATE TABLE test (id INT PRIMARY KEY, name VARCHAR(255))')

    assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
        [
            {
                'name': 'DROP',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'DROP TABLE IF EXISTS test',
                    'db.system': 'mysql',
                    'db.name': 'test',
                    'db.statement': 'DROP TABLE IF EXISTS test',
                    'db.user': 'test',
                    'net.peer.name': 'localhost',
                    'server.address': 'localhost',
                    'net.peer.port': IsInt(),
                    'server.port': IsInt(),
                    'logfire.metrics': {
                        'db.client.operation.duration': IsPartialDict(total=IsFloat()),
                        'db.client.response.returned_rows': IsPartialDict(total=0),
                    },
                },
            },
            {
                'name': 'CREATE',
                'context': {'trace_id': 2, 'span_id': 3, 'is_remote': False},
                'parent': None,
                'start_time': 3000000000,
                'end_time': 4000000000,
                'attributes': {
                    'logfire.span_type': 'span',
                    'logfire.msg': 'CREATE TABLE test (id INT PRIMARY KEY, name VARCHAR(255))',
                    'db.system': 'mysql',
                    'db.name': 'test',
                    'db.statement': 'CREATE TABLE test (id INT PRIMARY KEY, name VARCHAR(255))',
                    'db.user': 'test',
                    'net.peer.name': 'localhost',
                    'server.address': 'localhost',
                    'net.peer.port': IsInt(),
                    'server.port': IsInt(),
                    'logfire.metrics': {
                        'db.client.operation.duration': IsPartialDict(total=IsFloat()),
                        'db.client.response.returned_rows': IsPartialDict(total=0),
                    },
                },
            },
        ]
    )
    MySQLInstrumentor().uninstrument()


def test_instrument_mysql_connection(exporter: TestExporter, mysql_container: MySqlContainer):
    with get_mysql_connection(mysql_container) as conn:
        with conn.cursor() as cursor:
            cursor.execute('DROP TABLE IF EXISTS test')
            cursor.execute('CREATE TABLE test (id INT PRIMARY KEY, name VARCHAR(255))')

        assert exporter.exported_spans_as_dict(parse_json_attributes=True) == []

        conn = logfire.instrument_mysql(conn)
        with conn.cursor() as cursor:
            cursor.execute('INSERT INTO test (id, name) VALUES (1, "test")')

        assert exporter.exported_spans_as_dict(parse_json_attributes=True) == snapshot(
            [
                {
                    'name': 'INSERT',
                    'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                    'parent': None,
                    'start_time': 1000000000,
                    'end_time': 2000000000,
                    'attributes': {
                        'logfire.span_type': 'span',
                        'logfire.msg': 'INSERT INTO test (id, name) VALUES (1, "test")',
                        'db.system': 'mysql',
                        'db.name': 'test',
                        'db.statement': 'INSERT INTO test (id, name) VALUES (1, "test")',
                        'db.user': 'test',
                        'net.peer.name': 'localhost',
                        'server.address': 'localhost',
                        'net.peer.port': IsInt(),
                        'server.port': IsInt(),
                        'logfire.metrics': {
                            'db.client.operation.duration': IsPartialDict(total=IsFloat()),
                            'db.client.response.returned_rows': IsPartialDict(total=1),
                        },
                    },
                }
            ]
        )

        conn = MySQLInstrumentor().uninstrument_connection(conn)  # type: ignore
        with conn.cursor() as cursor:
            cursor.execute('INSERT INTO test (id, name) VALUES (2, "test-2")')

        assert len(exporter.exported_spans_as_dict(parse_json_attributes=True)) == 1


def test_instrument_mysql_connection_with_commenter(exporter: TestExporter, mysql_container: MySqlContainer):
    with get_mysql_connection(mysql_container) as conn:
        conn = logfire.instrument_mysql(
            conn, enable_commenter=True, enable_attribute_commenter=True, skip_dep_check=True
        )
        with conn.cursor() as cursor:
            cursor.execute('SELECT 1')
            cursor.fetchall()

        [span] = exporter.exported_spans_as_dict()
        assert span['attributes']['db.statement'] == IsStr(regex=r"SELECT 1 /\*.*traceparent='00-0+1-0+1-01'\*/")

        MySQLInstrumentor().uninstrument_connection(conn)  # type: ignore


def test_missing_opentelemetry_dependency() -> None:
    with mock.patch.dict('sys.modules', {'opentelemetry.instrumentation.mysql': None}):
        with pytest.raises(RuntimeError) as exc_info:
            importlib.reload(logfire._internal.integrations.mysql)
        assert str(exc_info.value) == snapshot("""\
`logfire.instrument_mysql()` requires the `opentelemetry-instrumentation-mysql` package.
You can install this with:
    pip install 'logfire[mysql]'\
""")
