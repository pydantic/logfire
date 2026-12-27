"""Tests for the deprecated `timezone` argument of the query clients.

These use an `httpx.MockTransport` to inspect the request body. The `vcr` marker of `test_query_client.py`
intercepts requests before they reach a mock transport.
"""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime
from typing import Any

import httpx
import pyarrow
import pytest

from logfire.query_client import AsyncLogfireQueryClient, LogfireQueryClient

BASE_URL = 'http://localhost:3000'
READ_TOKEN = 'fake-read-token'
MIN_TIMESTAMP = datetime(2020, 1, 1, tzinfo=UTC)


def capture_query_bodies(bodies: list[dict[str, Any]]) -> httpx.MockTransport:
    """A transport that stores each request body and answers with an empty result in the requested format."""
    arrow_result = io.BytesIO()
    with pyarrow.ipc.new_stream(arrow_result, pyarrow.schema([])):
        pass
    results = {
        'application/json': b'{"schema": {"fields": []}, "data": []}',
        'application/vnd.apache.arrow.stream': arrow_result.getvalue(),
        'text/csv': b'',
    }

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, content=results[request.headers['accept'].split(',')[0]])

    return httpx.MockTransport(handler)


TIMEZONE_WARNING = (
    'The `timezone` argument is deprecated and has no effect: queries always run in UTC. '
    'Use `AT TIME ZONE` in the SQL query instead.'
)


@pytest.mark.parametrize('method_name', ['query_arrow', 'query_csv', 'query_json_rows'])
def test_timezone_deprecated_sync(method_name: str):
    bodies: list[dict[str, Any]] = []
    with LogfireQueryClient(read_token=READ_TOKEN, base_url=BASE_URL, transport=capture_query_bodies(bodies)) as client:
        with pytest.warns(DeprecationWarning) as warnings:
            getattr(client, method_name)('SELECT 1', min_timestamp=MIN_TIMESTAMP, timezone='Europe/Paris')

    assert [(str(w.message), w.filename) for w in warnings] == [(TIMEZONE_WARNING, __file__)]
    assert bodies == [
        {'sql': 'SELECT 1', 'explain': False, 'include_schema': True, 'min_timestamp': '2020-01-01T00:00:00+00:00'}
    ]


@pytest.mark.anyio
@pytest.mark.parametrize('method_name', ['query_arrow', 'query_csv', 'query_json_rows'])
async def test_timezone_deprecated_async(method_name: str):
    bodies: list[dict[str, Any]] = []
    async with AsyncLogfireQueryClient(
        read_token=READ_TOKEN, base_url=BASE_URL, transport=capture_query_bodies(bodies)
    ) as client:
        with pytest.warns(DeprecationWarning) as warnings:
            await getattr(client, method_name)('SELECT 1', min_timestamp=MIN_TIMESTAMP, timezone='Europe/Paris')

    assert [(str(w.message), w.filename) for w in warnings] == [(TIMEZONE_WARNING, __file__)]
    assert bodies == [
        {'sql': 'SELECT 1', 'explain': False, 'include_schema': True, 'min_timestamp': '2020-01-01T00:00:00+00:00'}
    ]
