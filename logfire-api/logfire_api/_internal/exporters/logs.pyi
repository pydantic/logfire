from dataclasses import dataclass
from logfire._internal.constants import ATTRIBUTES_MESSAGE_KEY as ATTRIBUTES_MESSAGE_KEY
from logfire._internal.exporters.wrapper import WrapperLogProcessor as WrapperLogProcessor
from logfire._internal.otel_logs import ReadWriteLogRecord as ReadWriteLogRecord
from logfire._internal.scrubbing import BaseScrubber as BaseScrubber
from logfire._internal.utils import handle_internal_errors as handle_internal_errors, is_instrumentation_suppressed as is_instrumentation_suppressed

class CheckSuppressInstrumentationLogProcessorWrapper(WrapperLogProcessor):
    """Checks if instrumentation is suppressed, then suppresses instrumentation itself.

    Placed at the root of the tree of processors.
    """
    def on_emit(self, log_record: ReadWriteLogRecord): ...

@dataclass
class MainLogProcessorWrapper(WrapperLogProcessor):
    scrubber: BaseScrubber
    def on_emit(self, log_record: ReadWriteLogRecord): ...
