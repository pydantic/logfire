from ..utils import handle_internal_errors as handle_internal_errors
from typing import Any

def instrument_botocore(**kwargs: Any) -> None:
    """Instrument boto3 and botocore clients so that AWS API calls create spans.

    See the `Logfire.instrument_botocore` method for details.
    """
