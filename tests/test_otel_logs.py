from __future__ import annotations

import inspect
import logging
from collections.abc import Sequence
from typing import Any, Never, cast
from unittest.mock import Mock

import pytest
import requests.exceptions
from dirty_equals import IsPartialDict, IsStr
from inline_snapshot import snapshot
from opentelemetry.context import Context
from opentelemetry.sdk.resources import Resource

import logfire
from logfire import VERSION, suppress_instrumentation
from logfire._internal.exporters.otlp import QuietLogExporter
from logfire._internal.exporters.wrapper import WrapperLogExporter, WrapperLogProcessor
from logfire._internal.logs import ProxyLogger
from logfire._internal.otel_logs import (
    InMemoryLogRecordExporter,
    Logger,
    LogRecord,
    LogRecordExporter,
    LogRecordExportResult,
    LogRecordProcessor,
    ReadableLogRecord,
    ReadWriteLogRecord,
    SeverityNumber,
    SimpleLogRecordProcessor,
    get_logger,
    get_logger_provider,
)
from logfire.testing import TestLogExporter


def test_otel_logs_supress_scopes(logs_exporter: InMemoryLogRecordExporter, config_kwargs: dict[str, Any]) -> None:
    record = LogRecord(
        timestamp=1,
        observed_timestamp=2,
        severity_text='INFO',
        severity_number=SeverityNumber.INFO,
        body='body',
        attributes={'key': 'value'},
    )

    logfire.suppress_scopes('scope1')
    logger1 = get_logger('scope1')
    logger2 = get_logger('scope2')
    logfire.suppress_scopes('scope2')
    logger1.emit(record)
    logger2.emit(record)
    assert not logs_exporter.get_finished_logs()

    logs_exporter = InMemoryLogRecordExporter()
    config_kwargs['advanced'].log_record_processors = [SimpleLogRecordProcessor(logs_exporter)]
    logfire.configure(**config_kwargs)

    logger1 = get_logger('scope1')
    logger2 = get_logger('scope2')
    logger3 = get_logger('scope3')
    logger1.emit(record)
    logger2.emit(record)
    assert not logs_exporter.get_finished_logs()

    logger3.emit(record)
    with suppress_instrumentation():
        logger3.emit(record)
    [log_data] = logs_exporter.get_finished_logs()
    assert log_data.log_record == record
    assert log_data.instrumentation_scope
    assert log_data.instrumentation_scope.name == 'scope3'


def test_otel_logs_min_level(config_kwargs: dict[str, Any]) -> None:
    logs_exporter = InMemoryLogRecordExporter()
    config_kwargs['min_level'] = 'error'
    config_kwargs['advanced'].log_record_processors = [SimpleLogRecordProcessor(logs_exporter)]
    logfire.configure(**config_kwargs)

    logger = get_logger('scope')
    logger.emit(LogRecord(severity_number=SeverityNumber.DEBUG))
    logger.emit(LogRecord(severity_text='info'))
    logger.emit(LogRecord(severity_number=SeverityNumber.ERROR))
    logger.emit(LogRecord(severity_text='FATAL'))
    logger.emit(LogRecord(severity_text='unknown'))
    assert [
        (log.log_record.severity_number, log.log_record.severity_text) for log in logs_exporter.get_finished_logs()
    ] == snapshot(
        [
            (SeverityNumber.ERROR, None),
            (SeverityNumber.FATAL, 'FATAL'),
            (None, 'unknown'),
        ]
    )


def test_otel_logger_enabled(config_kwargs: dict[str, Any]) -> None:
    config_kwargs['min_level'] = 'error'
    logfire.configure(**config_kwargs)

    logger = get_logger('scope')
    assert not logger.enabled(severity_number=SeverityNumber.DEBUG)
    assert logger.enabled(severity_number=SeverityNumber.ERROR)


def test_proxy_logger_enabled_delegates() -> None:
    inner_logger = Mock()
    inner_logger.enabled.return_value = False
    logger = ProxyLogger(cast(Logger, inner_logger), SeverityNumber.ERROR.value, 'scope')
    context = Context()

    assert not logger.enabled(context=context, severity_number=SeverityNumber.DEBUG, event_name='event')
    inner_logger.enabled.assert_not_called()

    assert not logger.enabled(context=context, severity_number=SeverityNumber.ERROR, event_name='event')
    inner_logger.enabled.assert_called_once_with(
        context=context, severity_number=SeverityNumber.ERROR, event_name='event'
    )


def test_get_logger_provider() -> None:
    logger_provider = get_logger_provider()
    config = logfire.DEFAULT_LOGFIRE_INSTANCE.config
    assert logger_provider is config.get_logger_provider()
    resource = logger_provider.resource  # type: ignore
    assert isinstance(resource, Resource)
    assert get_logger('scope').resource is resource  # type: ignore


def test_log_events(logs_exporter: TestLogExporter) -> None:
    logger = get_logger('scope')
    with logfire.span('span'):
        record = LogRecord(
            event_name='my_event',
            timestamp=2,
            severity_number=SeverityNumber.INFO,
            body='body',
            attributes={'key': 'value'},
        )
        logger.emit(record)

    assert logs_exporter.exported_logs_as_dicts(include_resources=True, include_instrumentation_scope=True) == snapshot(
        [
            {
                'body': 'body',
                'severity_number': 9,
                'severity_text': None,
                'attributes': IsPartialDict({'key': 'value'}),
                'timestamp': 2000000000,
                'observed_timestamp': 3000000000,
                'trace_id': 1,
                'span_id': 1,
                'trace_flags': 1,
                'resource': {
                    'attributes': {
                        'service.instance.id': '00000000000000000000000000000000',
                        'telemetry.sdk.language': 'python',
                        'telemetry.sdk.name': 'opentelemetry',
                        'telemetry.sdk.version': '0.0.0',
                        'logfire.version': VERSION,
                        'service.name': 'unknown_service',
                        'process.pid': 1234,
                        'process.runtime.name': 'cpython',
                        'process.runtime.version': IsStr(),
                        'process.runtime.description': IsStr(),
                        'host.name': IsStr(),
                        'host.arch': IsStr(),
                        'os.type': IsStr(),
                        'os.version': IsStr(),
                        'service.version': IsStr(),
                    },
                },
                'instrumentation_scope': 'scope',
            }
        ]
    )


def test_quiet_log_exporter(caplog: pytest.LogCaptureFixture):
    class ConnectionErrorExporter(LogRecordExporter):
        shutdown_called = False

        def shutdown(self, timeout_millis: float = 30_000, **_kwargs: Never) -> None:
            self.shutdown_called = True

        def export(self, batch: Sequence[ReadableLogRecord]):
            raise requests.exceptions.ConnectionError()

        def force_flush(self, timeout_millis: int = 10_000) -> bool:
            return True

    connection_error_exporter = ConnectionErrorExporter()
    exporter = QuietLogExporter(connection_error_exporter)

    assert exporter.export([]) == LogRecordExportResult.FAILURE
    assert not caplog.messages

    assert exporter.force_flush() is True

    assert not connection_error_exporter.shutdown_called
    exporter.shutdown()
    assert connection_error_exporter.shutdown_called


def test_log_events_with_kwargs(logs_exporter: TestLogExporter) -> None:
    logger = get_logger('scope')
    with logfire.span('span'):
        logger.emit(
            event_name='my_event',
            timestamp=2,
            severity_number=SeverityNumber.INFO,
            body='body',
            attributes={'key': 'value'},
        )

    assert logs_exporter.exported_logs_as_dicts(include_resources=True, include_instrumentation_scope=True) == snapshot(
        [
            {
                'body': 'body',
                'severity_number': 9,
                'severity_text': None,
                'attributes': IsPartialDict({'key': 'value'}),
                'timestamp': 2000000000,
                'observed_timestamp': 3000000000,
                'trace_id': 1,
                'span_id': 1,
                'trace_flags': 1,
                'resource': {
                    'attributes': {
                        'service.instance.id': '00000000000000000000000000000000',
                        'telemetry.sdk.language': 'python',
                        'telemetry.sdk.name': 'opentelemetry',
                        'telemetry.sdk.version': '0.0.0',
                        'logfire.version': VERSION,
                        'service.name': 'unknown_service',
                        'process.pid': 1234,
                        'process.runtime.name': 'cpython',
                        'process.runtime.version': IsStr(),
                        'process.runtime.description': IsStr(),
                        'host.name': IsStr(),
                        'host.arch': IsStr(),
                        'os.type': IsStr(),
                        'os.version': IsStr(),
                        'service.version': IsStr(),
                    },
                },
                'instrumentation_scope': 'scope',
            }
        ]
    )


@pytest.mark.timeout(5)
def test_otel_logging_handler_during_force_flush_does_not_deadlock(config_kwargs: dict[str, Any]) -> None:
    emitted: list[ReadWriteLogRecord] = []

    class ExportFailureProcessor(LogRecordProcessor):
        def on_emit(self, log_record: ReadWriteLogRecord) -> None:
            emitted.append(log_record)

        def shutdown(self, timeout_millis: float = 30_000, **_kwargs: Never) -> None:
            pass

        def force_flush(self, timeout_millis: int = 30_000) -> bool:
            logging.getLogger('opentelemetry.exporter.otlp.proto.http._log_exporter').error(
                'Failed to export logs batch code: 404, reason: Not Found'
            )
            return True

    config_kwargs['advanced'].log_record_processors = [ExportFailureProcessor()]
    logfire.configure(**config_kwargs)

    class LoggingHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            get_logger(record.name).emit(LogRecord(body=record.getMessage()))

    handler = LoggingHandler()
    logger = logging.getLogger('opentelemetry.exporter.otlp.proto.http._log_exporter')
    propagate = logger.propagate
    logger.addHandler(handler)
    logger.propagate = False
    try:
        logfire.force_flush(timeout_millis=1_000)
        assert [record.log_record.body for record in emitted] == [
            'Failed to export logs batch code: 404, reason: Not Found'
        ]
    finally:
        logger.removeHandler(handler)
        logger.propagate = propagate


def test_log_shutdown_timeout() -> None:
    exporter = Mock(spec=LogRecordExporter)
    processor = Mock(spec=LogRecordProcessor)
    WrapperLogExporter(exporter).shutdown(timeout_millis=123)
    WrapperLogProcessor(processor).shutdown(timeout_millis=123)
    for wrapped, base in [(exporter, LogRecordExporter), (processor, LogRecordProcessor)]:
        if 'timeout_millis' in inspect.signature(base.shutdown).parameters:
            wrapped.shutdown.assert_called_once_with(timeout_millis=123)
        else:
            wrapped.shutdown.assert_called_once_with()
