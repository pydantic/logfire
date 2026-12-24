"""OpenTelemetry 1.46 promoted the logs API, SDK and HTTP exporter to public modules."""

from typing import TYPE_CHECKING

try:
    from opentelemetry.exporter.otlp.proto.http.log_exporter import (
        DEFAULT_TIMEOUT as DEFAULT_LOGS_TIMEOUT,
        OTLPLogExporter,
    )
except ImportError:  # pragma: no cover - OpenTelemetry < 1.46
    from opentelemetry.exporter.otlp.proto.http._log_exporter import (
        DEFAULT_TIMEOUT as DEFAULT_LOGS_TIMEOUT,
        OTLPLogExporter,
    )

try:
    from opentelemetry.logs import (
        Logger,
        LoggerProvider,
        LogRecord,
        NoOpLoggerProvider,
        SeverityNumber,
        get_logger,
        get_logger_provider,
        set_logger_provider,
    )
    from opentelemetry.sdk.logs import (
        Logger as SDKLogger,
        LoggerProvider as SDKLoggerProvider,
        LogRecordProcessor,
        ReadableLogRecord,
        ReadWriteLogRecord,
        SynchronousMultiLogRecordProcessor,
    )
    from opentelemetry.sdk.logs.export import (
        BatchLogRecordProcessor,
        InMemoryLogRecordExporter,
        LogRecordExporter,
        LogRecordExportResult,
        SimpleLogRecordProcessor,
    )
except ImportError:  # pragma: no cover - OpenTelemetry < 1.46
    from opentelemetry._logs import (
        Logger,
        LoggerProvider,
        LogRecord,
        NoOpLoggerProvider,
        SeverityNumber,
        get_logger,
        get_logger_provider,
        set_logger_provider,
    )
    from opentelemetry.sdk._logs import (
        Logger as SDKLogger,
        LoggerProvider as SDKLoggerProvider,
        LogRecordProcessor,
        ReadableLogRecord,
        ReadWriteLogRecord,
    )

    if not TYPE_CHECKING:
        from opentelemetry.sdk._logs._internal import SynchronousMultiLogRecordProcessor
    from opentelemetry.sdk._logs.export import (
        BatchLogRecordProcessor,
        InMemoryLogRecordExporter,
        LogRecordExporter,
        LogRecordExportResult,
        SimpleLogRecordProcessor,
    )

    log_shutdown_supports_timeout = False
else:
    log_shutdown_supports_timeout = True

__all__ = [
    'log_shutdown_supports_timeout',
    'BatchLogRecordProcessor',
    'DEFAULT_LOGS_TIMEOUT',
    'InMemoryLogRecordExporter',
    'LogRecord',
    'LogRecordExportResult',
    'LogRecordExporter',
    'LogRecordProcessor',
    'Logger',
    'LoggerProvider',
    'NoOpLoggerProvider',
    'OTLPLogExporter',
    'ReadWriteLogRecord',
    'ReadableLogRecord',
    'SDKLogger',
    'SDKLoggerProvider',
    'SeverityNumber',
    'SimpleLogRecordProcessor',
    'SynchronousMultiLogRecordProcessor',
    'get_logger',
    'get_logger_provider',
    'set_logger_provider',
]
