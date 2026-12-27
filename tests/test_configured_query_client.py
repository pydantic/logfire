from __future__ import annotations

import warnings
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

import logfire
from logfire._internal.config import LogfireConfigWarning
from logfire.exceptions import LogfireConfigError
from logfire.query_client import AsyncLogfireQueryClient, LogfireQueryClient

MIN_TIMESTAMP = datetime(2020, 1, 1, tzinfo=UTC)


@pytest.mark.anyio
async def test_query_clients_from_configured_instance(config_kwargs: dict[str, Any]) -> None:
    logfire.configure(**config_kwargs, api_key='pylf_v1_eu_configured')

    with logfire.query_client() as sync_client:
        async with logfire.async_query_client() as async_client:
            assert isinstance(sync_client, LogfireQueryClient)
            assert isinstance(async_client, AsyncLogfireQueryClient)
            assert sync_client.read_token == 'pylf_v1_eu_configured'
            assert async_client.read_token == 'pylf_v1_eu_configured'
            assert sync_client.base_url == 'https://logfire-eu.pydantic.dev'
            assert async_client.base_url == 'https://logfire-eu.pydantic.dev'


def test_query_client_from_local_instance_and_env(
    monkeypatch: pytest.MonkeyPatch, config_kwargs: dict[str, Any]
) -> None:
    monkeypatch.setenv('LOGFIRE_API_KEY', 'pylf_v1_us_fromenv')
    local_instance = logfire.configure(**config_kwargs, local=True)

    with local_instance.query_client() as client:
        assert client.read_token == 'pylf_v1_us_fromenv'
        assert client.base_url == 'https://logfire-us.pydantic.dev'


def test_query_client_respects_self_hosted_base_url_and_overrides(config_kwargs: dict[str, Any]) -> None:
    config_kwargs['advanced'].base_url = 'https://logfire.selfhosted.example'
    logfire.configure(**config_kwargs, api_key='pylf_v1_us_abc')

    with logfire.query_client(timeout=httpx.Timeout(12.0), headers={'x-custom': 'yes'}) as client:
        assert client.base_url == 'https://logfire.selfhosted.example'
        assert client.timeout == httpx.Timeout(12.0)
        assert client.client.headers['x-custom'] == 'yes'

    with logfire.query_client(api_key='pylf_v1_eu_override', base_url='https://override.example') as override_client:
        assert override_client.read_token == 'pylf_v1_eu_override'
        assert override_client.base_url == 'https://override.example'


def test_query_client_missing_api_key_explains_scope_and_write_token(
    monkeypatch: pytest.MonkeyPatch, config_kwargs: dict[str, Any]
) -> None:
    monkeypatch.delenv('LOGFIRE_API_KEY', raising=False)
    logfire.configure(**config_kwargs, token='pylf_v1_us_writetoken')

    for factory in (logfire.query_client, logfire.async_query_client):
        with pytest.raises(LogfireConfigError) as exc_info:
            factory()
        message = str(exc_info.value)
        assert 'project:read_otlp' in message
        assert 'write token' in message.lower()
        assert 'LOGFIRE_API_KEY' in message


def test_query_client_warns_on_region_mismatch(config_kwargs: dict[str, Any]) -> None:
    logfire.configure(**config_kwargs, token='pylf_v1_eu_writetoken', api_key='pylf_v1_us_apikey')

    with pytest.warns(LogfireConfigWarning, match='region'):
        with logfire.query_client() as client:
            assert client.base_url == 'https://logfire-us.pydantic.dev'


def test_query_client_warns_on_project_mismatch_sync(config_kwargs: dict[str, Any]) -> None:
    logfire.configure(**config_kwargs, api_key='pylf_v1_us_apikey')
    logfire.DEFAULT_LOGFIRE_INSTANCE.config._project_url = 'https://logfire-us.pydantic.dev/acme/send-project'  # type: ignore[reportPrivateUsage]

    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={'schema': {'fields': []}, 'data': []},
            headers={'x-logfire-context': 'acme/other-project'},
        )
    )
    with logfire.query_client(transport=transport) as client:
        with pytest.warns(LogfireConfigWarning, match='acme/other-project'):
            client.query_json_rows('SELECT 1', min_timestamp=MIN_TIMESTAMP)
        # Subsequent responses do not spam duplicate warnings.
        with warnings.catch_warnings(record=True) as recorded:
            warnings.simplefilter('always')
            client.query_json_rows('SELECT 1', min_timestamp=MIN_TIMESTAMP)
        assert not [w for w in recorded if issubclass(w.category, LogfireConfigWarning)]


@pytest.mark.anyio
async def test_async_query_client_warns_on_info_project_mismatch_and_allows_match(
    config_kwargs: dict[str, Any],
) -> None:
    logfire.configure(**config_kwargs, api_key='pylf_v1_us_apikey')
    logfire.DEFAULT_LOGFIRE_INSTANCE.config._project_url = 'https://logfire-us.pydantic.dev/acme/app-prod'  # type: ignore[reportPrivateUsage]

    mismatch_transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json={'organization_name': 'acme', 'project_name': 'staging'})
    )
    async with logfire.async_query_client(transport=mismatch_transport) as client:
        with pytest.warns(LogfireConfigWarning, match='acme/staging'):
            await client.info()

    matching_transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={'schema': {'fields': []}, 'data': []},
            headers={'x-logfire-context': 'acme/app-prod'},
        )
    )
    async with logfire.async_query_client(transport=matching_transport) as client:
        with warnings.catch_warnings(record=True) as recorded:
            warnings.simplefilter('always')
            await client.query_json_rows('SELECT 1', min_timestamp=MIN_TIMESTAMP)
        assert not [w for w in recorded if issubclass(w.category, LogfireConfigWarning)]


def test_query_client_matching_region_and_incomplete_project_url(config_kwargs: dict[str, Any]) -> None:
    logfire.configure(**config_kwargs, token='pylf_v1_us_writetoken', api_key='pylf_v1_us_apikey')

    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={'schema': {'fields': []}, 'data': []},
            headers={'x-logfire-context': 'acme/other-project'},
        )
    )
    with warnings.catch_warnings(record=True) as recorded:
        warnings.simplefilter('always')
        with logfire.query_client(transport=transport) as client:
            # Missing _project_url and single-segment path both skip project mismatch warning.
            logfire.DEFAULT_LOGFIRE_INSTANCE.config._project_url = None  # type: ignore[reportPrivateUsage]
            client.query_json_rows('SELECT 1', min_timestamp=MIN_TIMESTAMP)

            logfire.DEFAULT_LOGFIRE_INSTANCE.config._project_url = 'https://logfire-us.pydantic.dev/only-org'  # type: ignore[reportPrivateUsage]
            client.query_json_rows('SELECT 1', min_timestamp=MIN_TIMESTAMP)
    assert not [w for w in recorded if issubclass(w.category, LogfireConfigWarning)]
