from __future__ import annotations

from types import SimpleNamespace

import pytest
from opentelemetry.semconv.schemas import Schemas

from . import mysql_connector_incompatible

if mysql_connector_incompatible:
    collect_ignore = ['test_mysql.py']


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        '--record-claude-cassettes',
        action='store_true',
        default=False,
        help='Record cassettes using a real claude CLI instead of replaying.',
    )


@pytest.fixture(autouse=True, scope='session')
def otel_messaging_schema():
    # The older SDK jobs downgrade semantic conventions but keep the locked instrumentations.
    # Instrumentation 0.67 looks up the messaging schema even for non-messaging signals.
    with pytest.MonkeyPatch.context() as patch:
        if not hasattr(Schemas, 'V1_44_0'):
            patch.setattr(
                Schemas, 'V1_44_0', SimpleNamespace(value='https://opentelemetry.io/schemas/1.44.0'), raising=False
            )
        yield
