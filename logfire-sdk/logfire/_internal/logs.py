from __future__ import annotations

import dataclasses
import functools
from dataclasses import dataclass
from threading import RLock
from typing import TYPE_CHECKING, Any, Never, overload
from weakref import WeakSet

from opentelemetry import trace
from opentelemetry.context import Context

from logfire._internal.constants import LEVEL_NUMBERS
from logfire._internal.otel_logs import Logger, LoggerProvider, LogRecord, NoOpLoggerProvider, SeverityNumber

if TYPE_CHECKING:
    from opentelemetry.util.types import Attributes


@dataclass
class ProxyLoggerProvider(LoggerProvider):
    """A logger provider that wraps another internal logger provider allowing it to be re-assigned."""

    provider: LoggerProvider

    loggers: WeakSet[ProxyLogger] = dataclasses.field(default_factory=WeakSet['ProxyLogger'])
    # Re-entrancy prevents provider callbacks that emit logs from deadlocking.
    lock: RLock = dataclasses.field(default_factory=RLock)
    suppressed_scopes: set[str] = dataclasses.field(default_factory=set[str])
    min_level: int = 0

    def get_logger(
        self,
        name: str,
        version: str | None = None,
        schema_url: str | None = None,
        attributes: Attributes | None = None,
        **_kwargs: Never,
    ) -> Logger:
        with self.lock:
            if name in self.suppressed_scopes:
                provider = NoOpLoggerProvider()
            else:
                provider = self.provider
            inner_logger = provider.get_logger(name, version=version, schema_url=schema_url, attributes=attributes)
            logger = ProxyLogger(inner_logger, self.min_level, name, version, schema_url, attributes)
            self.loggers.add(logger)
            return logger

    def set_min_level(self, min_level: int) -> None:
        with self.lock:
            self.min_level = min_level
            for logger in self.loggers:
                logger.min_level = min_level

    def suppress_scopes(self, *scopes: str) -> None:
        with self.lock:
            self.suppressed_scopes.update(scopes)
            for logger in self.loggers:
                if logger.name in scopes:
                    logger.set_logger(NoOpLoggerProvider())

    def set_provider(self, logger_provider: LoggerProvider) -> None:
        with self.lock:
            self.provider = logger_provider
            for logger in self.loggers:
                logger.set_logger(NoOpLoggerProvider() if logger.name in self.suppressed_scopes else logger_provider)

    def __getattr__(self, item: str) -> Any:
        try:
            result = getattr(self.provider, item)
        except AttributeError:
            if item in ['shutdown', 'force_flush']:
                # These methods don't exist on the default NoOpLoggerProvider
                return lambda *_, **__: None  # pyright: ignore[reportUnknownVariableType, reportUnknownLambdaType]
            raise  # pragma: no cover

        if callable(result):

            @functools.wraps(result)
            def wrapper(*args: Any, **kwargs: Any):
                with self.lock:
                    return result(*args, **kwargs)

            return wrapper
        else:
            return result


@dataclass(eq=False)
class ProxyLogger(Logger):
    logger: Logger
    min_level: int
    name: str
    version: str | None = None
    schema_url: str | None = None
    attributes: Attributes | None = None

    @overload
    def emit(self, record: LogRecord) -> None: ...

    @overload
    def emit(self, **kwargs: Any) -> None: ...

    def emit(self, record: LogRecord | None = None, **kwargs: Any) -> None:  # pyright: ignore[reportIncompatibleMethodOverride]
        # If record is not provided, create one from kwargs
        if record is None:
            record = LogRecord(**kwargs)

        if record.severity_number is not None:
            if record.severity_number.value < self.min_level:
                return
        elif record.severity_text and (level_name := record.severity_text.lower()) in LEVEL_NUMBERS:
            level_number = LEVEL_NUMBERS[level_name]
            if level_number < self.min_level:
                return
            # record.severity_number is known to be None here, so we can safely set it
            record.severity_number = SeverityNumber(level_number)

        if not record.trace_id:
            span_context = trace.get_current_span().get_span_context()
            record.trace_id = span_context.trace_id
            record.span_id = span_context.span_id
            record.trace_flags = span_context.trace_flags
        self.logger.emit(record)

    def set_logger(self, provider: LoggerProvider) -> None:
        self.logger = provider.get_logger(
            self.name, version=self.version, schema_url=self.schema_url, attributes=self.attributes
        )

    def enabled(
        self,
        *,
        context: Context | None = None,
        severity_number: SeverityNumber | None = None,
        event_name: str | None = None,
        **_kwargs: Never,
    ) -> bool:
        if severity_number is not None and severity_number.value < self.min_level:
            return False
        enabled = getattr(self.logger, 'enabled', None)
        return enabled(context=context, severity_number=severity_number, event_name=event_name) if enabled else True

    def __getattr__(self, item: str):
        return getattr(self.logger, item)
