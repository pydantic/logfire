from _typeshed import Incomplete
from typing import TextIO

__all__ = ['ConsoleColorsValues', 'TextParts', 'ConsoleWriter', 'print_project_url', 'require_rich']

ConsoleColorsValues: Incomplete
TextParts = list[tuple[str, str]]

class ConsoleWriter:
    """Prints console exporter output, in color with rich if possible, otherwise as plain text."""
    def __init__(self, output: TextIO | None, colors: ConsoleColorsValues) -> None: ...
    def print_parts(self, parts: TextParts) -> None:
        """Print styled text parts on one line."""
    def print_arguments(self, arguments: dict[str, str], indent_str: str) -> None:
        """Print formatted logfire arguments, with Python syntax highlighting when using rich."""
    def print_exception(self, exc_type: str, exc_msg: str, exc_tb: str, indent_str: str) -> None:
        """Print an exception's type, message and traceback, with the traceback highlighted when using rich."""

def print_project_url(project_url: str) -> None:
    """Print the Logfire project URL to stderr."""
def require_rich(feature: str) -> None:
    """Raise a helpful `ImportError` if rich isn't installed."""
