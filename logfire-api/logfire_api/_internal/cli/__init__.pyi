import argparse
from collections.abc import Sequence
from typing import Any

__all__ = ['main']

class SplitArgs(argparse.Action):
    def __call__(self, parser: argparse.ArgumentParser, namespace: argparse.Namespace, values: str | Sequence[Any] | None, option_string: str | None = None) -> None: ...

def main(args: list[str] | None = None) -> None:
    """Run the Python instrumentation helpers."""
