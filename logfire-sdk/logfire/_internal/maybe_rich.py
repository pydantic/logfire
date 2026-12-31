"""Terminal output that uses `rich` when it's installed and falls back to plain text when it isn't.

`rich` is an optional dependency of `logfire-sdk`, so every use of it outside the Python CLI goes through this
module. `rich` is imported lazily in each function so that it's only loaded when needed.
"""

from __future__ import annotations

import os
import sys
from textwrap import indent as indent_text
from typing import TYPE_CHECKING, Literal, TextIO

from .stack_info import warn_at_user_stacklevel

if TYPE_CHECKING:
    from rich.console import Console, RenderableType

__all__ = (
    'ConsoleColorsValues',
    'TextParts',
    'ConsoleWriter',
    'print_project_url',
    'require_rich',
)

ConsoleColorsValues = Literal['auto', 'always', 'never']

# A list of (text, style) pairs that can be passed to rich's `Text.assemble`.
# When printing without colors, just the text is used.
TextParts = list[tuple[str, str]]


class ConsoleWriter:
    """Prints console exporter output, in color with rich if possible, otherwise as plain text."""

    def __init__(self, output: TextIO | None, colors: ConsoleColorsValues) -> None:
        self._output = output
        self._console: Console | None = None
        try:
            from rich.console import Console
        except ImportError:
            if colors == 'always':
                warn_at_user_stacklevel(
                    "Console `colors='always'` requires the `rich` package, output will not be colored. "
                    'Install it with `pip install rich`.',
                    category=UserWarning,
                )
        else:
            if colors == 'auto':
                force_terminal = None
                no_color = None
            else:
                force_terminal = colors == 'always'
                # Rich 15 honors NO_COLOR even with force_terminal=True unless no_color is set explicitly.
                no_color = colors == 'never'
            console = Console(
                color_system='standard' if os.environ.get('PYTEST_VERSION') else 'auto',
                file=output,
                force_terminal=force_terminal,
                highlight=False,
                markup=False,
                no_color=no_color,
                soft_wrap=True,
            )
            # Use plain `print` to `output` instead of rich when we don't need colors
            if console.is_terminal:
                self._console = console

    def _print_rich(self, *objects: RenderableType) -> None:
        assert self._console is not None
        if self._console.encoding in ('utf-8', 'utf8'):
            self._console.print(*objects)
            return

        # Rich may write several batches on Windows. Capture before writing so a later
        # encoding error cannot leave a partially written message that gets replayed.
        with self._console.capture() as capture:
            self._console.print(*objects)
        self._print_plain(capture.get().removesuffix('\n'))
        self._console.file.flush()

    def print_parts(self, parts: TextParts) -> None:
        """Print styled text parts on one line."""
        if self._console:
            from rich.text import Text

            self._print_rich(Text.assemble(*parts))
        else:
            self._print_plain(''.join(text for text, _style in parts))

    def print_arguments(self, arguments: dict[str, str], indent_str: str) -> None:
        """Print formatted logfire arguments, with Python syntax highlighting when using rich."""
        if self._console:
            self._print_arguments_rich(arguments, indent_str)
        else:
            self._print_arguments_plain(arguments, indent_str)

    def _print_arguments_rich(self, arguments: dict[str, str], indent_str: str) -> None:
        assert self._console is not None
        from rich.syntax import Syntax
        from rich.text import Text

        syntax = Syntax('', 'python', background_color='default')
        for k, value_code in arguments.items():
            # Rich adds a trailing newline when highlighting code without one.
            # Append our own so cropping removes only that generated newline,
            # preserving original trailing newlines and expanded tabs.
            highlighted = syntax.highlight(f'{value_code}\n')
            highlighted.right_crop(1)

            out = Text()
            for i, line in enumerate(highlighted.split('\n', allow_blank=True)):
                if i:
                    out.append('\n')
                out.append(indent_str)
                out.append('│ ', style='blue')
                if i == 0:
                    out.append(f'{k}=', style='blue')
                else:
                    out.append(' ' * (len(k) + 1))
                out.append_text(line)

            self._print_rich(out)

    def _print_arguments_plain(self, arguments: dict[str, str], indent_str: str) -> None:
        out: list[str] = []
        for k, value_code in arguments.items():
            # An empty value, e.g. b'', has no lines but still gets its `k=` line
            value_lines = value_code.splitlines() or ['']
            out += [f'{indent_str}│ {k}={value_lines[0]}']
            prefix = f'{indent_str}│ {" " * len(k)} '
            for line in value_lines[1:]:
                out += [f'{prefix}{line}']
        self._print_plain('\n'.join(out))

    def print_exception(self, exc_type: str, exc_msg: str, exc_tb: str, indent_str: str) -> None:
        """Print an exception's type, message and traceback, with the traceback highlighted when using rich."""
        indented_tb = indent_text(exc_tb, indent_str + '│ ')
        if self._console:
            from rich.console import Group
            from rich.syntax import Syntax
            from rich.text import Text

            barrier = Text(indent_str + '│ ', style='blue', end='')
            exc_type_text = Text(f'{exc_type}: ', end='', style='bold red')
            exc_msg_text = Text(exc_msg)
            tb_syntax = Syntax(indented_tb, 'python', background_color='default')
            self._print_rich(Group(barrier, exc_type_text, exc_msg_text), tb_syntax)
        else:
            self._print_plain(f'{indent_str}│ {exc_type}: {exc_msg}\n{indented_tb}')

    def _print_plain(self, text: str) -> None:
        output = self._output if self._output is not None else sys.stdout
        try:
            print(text, file=output)
        except UnicodeEncodeError:
            # The output's encoding can't represent some characters, e.g. stdout redirected to a file on Windows,
            # which uses a legacy code page by default. Draw the bar in ASCII and escape the rest, like Python's stderr.
            encoding = getattr(output, 'encoding', None) or 'ascii'
            print(text.replace('│', '|').encode(encoding, 'backslashreplace').decode(encoding), file=output)


def print_project_url(project_url: str) -> None:
    """Print the Logfire project URL to stderr."""
    try:
        from rich.console import Console
    except ImportError:
        sys.stderr.write(f'Logfire project URL: {project_url}\n')
    else:
        console = Console(stderr=True)
        # Make sure the URL isn't wrapped, so it can be clicked or copied.
        min_width = len(project_url) + 4
        if console.width < min_width:  # pragma: no cover
            console.width = min_width
        console.print(f'[bold]Logfire[/bold] project URL: [cyan]{project_url}[/cyan]')


def require_rich(feature: str) -> None:
    """Raise a helpful `ImportError` if rich isn't installed."""
    try:
        import rich  # noqa: F401  # pyright: ignore[reportUnusedImport]
    except ImportError as e:
        raise ImportError(f'{feature} requires the `rich` package, install it with `pip install rich`.') from e
