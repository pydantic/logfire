from .scrubbing import BaseScrubber as BaseScrubber, JsonPath as JsonPath
from pydantic import ValidationError
from pydantic_core import InitErrorDetails as InitErrorDetails

def scrubbed_validation_error(exc: ValidationError, scrubber: BaseScrubber, path: JsonPath) -> ValidationError | None:
    """Rebuild a validation error so its rendered text uses scrubbed inputs."""
def replace_validation_errors(exc: BaseException, scrubber: BaseScrubber, path: JsonPath) -> BaseException:
    """Return a scrubbed copy of an exception chain without changing application exceptions."""
