from ..utils import get_version as get_version, handle_internal_errors as handle_internal_errors
from typing import Any

def instrument_urllib3(**kwargs: Any) -> None:
    """Instrument urllib3 using the supplied Logfire providers and upstream options."""
