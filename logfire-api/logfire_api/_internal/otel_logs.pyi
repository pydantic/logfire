from opentelemetry._logs import LogRecord as LogRecord, Logger as Logger, LoggerProvider as LoggerProvider, NoOpLoggerProvider as NoOpLoggerProvider, SeverityNumber as SeverityNumber, get_logger as get_logger, get_logger_provider as get_logger_provider, set_logger_provider as set_logger_provider
from opentelemetry.exporter.otlp.proto.http._log_exporter import DEFAULT_TIMEOUT as DEFAULT_LOGS_TIMEOUT, OTLPLogExporter as OTLPLogExporter
from opentelemetry.sdk._logs import LogRecordProcessor as LogRecordProcessor, Logger as SDKLogger, LoggerProvider as SDKLoggerProvider, ReadWriteLogRecord as ReadWriteLogRecord, ReadableLogRecord as ReadableLogRecord
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor as BatchLogRecordProcessor, InMemoryLogRecordExporter as InMemoryLogRecordExporter, LogRecordExportResult as LogRecordExportResult, LogRecordExporter as LogRecordExporter, SimpleLogRecordProcessor as SimpleLogRecordProcessor
from opentelemetry.sdk.logs import SynchronousMultiLogRecordProcessor as SynchronousMultiLogRecordProcessor

__all__ = ['log_shutdown_supports_timeout', 'BatchLogRecordProcessor', 'DEFAULT_LOGS_TIMEOUT', 'InMemoryLogRecordExporter', 'LogRecord', 'LogRecordExportResult', 'LogRecordExporter', 'LogRecordProcessor', 'Logger', 'LoggerProvider', 'NoOpLoggerProvider', 'OTLPLogExporter', 'ReadWriteLogRecord', 'ReadableLogRecord', 'SDKLogger', 'SDKLoggerProvider', 'SeverityNumber', 'SimpleLogRecordProcessor', 'SynchronousMultiLogRecordProcessor', 'get_logger', 'get_logger_provider', 'set_logger_provider']

log_shutdown_supports_timeout: bool
