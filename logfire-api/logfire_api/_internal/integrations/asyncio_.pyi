from ..async_ import log_slow_callbacks as log_slow_callbacks
from ..main import Logfire as Logfire
from ..utils import get_version as get_version, handle_internal_errors as handle_internal_errors
from collections.abc import Callable as Callable
from contextlib import AbstractContextManager
from typing import Any
from weakref import ReferenceType as ReferenceType

def instrument_asyncio(logfire_instance: Logfire, slow_duration: float, **kwargs: Any) -> AbstractContextManager[None]: ...
