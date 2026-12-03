import argparse
from _typeshed import Incomplete
from collections.abc import Callable, Collection, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from logfire._internal.utils import get_version as get_version
from opentelemetry.instrumentation.dependencies import DependencyConflict
from rich.console import Console
from rich.text import Text

STANDARD_LIBRARY_PACKAGES: Incomplete
AMBIGUOUS_RECOMMENDATION_PACKAGES: Incomplete
INSTRUMENTATION_TARGETS: Incomplete
TARGET_PACKAGE_ALIASES: Incomplete
INSTRUMENTATION_CALL_ARGUMENTS: Incomplete
MINIMUM_INSTRUMENTATION_VERSIONS: Incomplete
OTEL_INSTRUMENTATION_MAP: Incomplete
INSTRUMENTATION_TO_EXTRA: dict[str, str]

@dataclass(frozen=True, order=True)
class InstrumentationRecommendation:
    package_name: str
    target_packages: tuple[str, ...]
    minimum_version: str | None = ...
    already_installed: bool = ...
    @property
    def package_spec(self) -> str: ...

@dataclass
class InstrumentationContext:
    instrument_pkg_map: dict[str, str]
    installed_pkgs: set[str]
    installed_otel_pkgs: set[str]
    installed_versions: dict[str, str]
    recommendations: set[InstrumentationRecommendation]

def parse_run(args: argparse.Namespace) -> None: ...
def put_script_directory_first_on_sys_path(script_dir: str) -> None:
    """Give `sys.path` the first entry that `python script.py` would give it: the script's directory.

    Both ways of launching `logfire run` (`python -m logfire` and the `logfire` binary's `python -c` bootstrap)
    put the working directory at `sys.path[0]`, where `python script.py` would put the script's directory.
    Only `sys.path[0]` is replaced, so working-directory entries from `PYTHONPATH` are kept.
    """
def is_working_directory(path: str) -> bool:
    """Whether a `sys.path` entry refers to the working directory, as `''` does."""
def load_console_entry_point(name: str) -> Callable[[], object] | None:
    """Load one installed `console_scripts` entry point before local modules can shadow it."""
@contextmanager
def without_working_directory_on_sys_path() -> Generator[None, None, None]:
    """Temporarily give entry-point imports the path behavior of an installed launcher."""
def run_console_entry_point(entry_point: Callable[[], object], argv: list[str]) -> None:
    """Run a loaded console entry point with the target command's arguments."""
@contextmanager
def alter_sys_argv(argv: list[str], cmd: str) -> Generator[None, None, None]: ...
def is_uv_installed() -> bool:
    """Check if uv package manager is installed and available in the PATH."""
def instrument_packages(installed_otel_packages: set[str], instrument_pkg_map: dict[str, str]) -> list[str]:
    """Call every `logfire.instrument_x()` we can based on what's installed.

    Packages without a Logfire method fall back to their own OpenTelemetry instrumentors.

    Returns a list of packages that were successfully instrumented.
    """
def instrument_package(import_name: str, *args: str) -> None: ...
def warn_on_version_conflict(source: str, conflict: DependencyConflict) -> None:
    """Warn when an instrumented library is installed at a version its instrumentation doesn't support.

    A library that isn't installed at all is skipped quietly, as `opentelemetry-instrument` does.
    """
def instrument_with_entry_points(otel_pkg_name: str) -> bool:
    """Call the `opentelemetry_instrumentor` entry points registered by an OpenTelemetry instrumentation package.

    This follows `opentelemetry-instrument`, but passes Logfire's providers and warns on every failure,
    including a missing module, where `opentelemetry-instrument` raises or only logs.
    Returns whether at least one instrumentor was activated.
    """
def find_recommended_instrumentations_to_install(instrument_pkg_map: dict[str, str], installed_otel_pkgs: set[str], installed_pkgs: set[str], installed_versions: Mapping[str, str] | None = None) -> set[InstrumentationRecommendation]:
    """Determine which OpenTelemetry instrumentation packages are recommended for installation.

    Args:
        instrument_pkg_map: Mapping of instrumentation package names to the packages they instrument.
        installed_otel_pkgs: Set of already installed instrumentation package names.
        installed_pkgs: Set of all installed package names.
        installed_versions: Installed versions keyed by instrumentation package name.

    Returns:
        Instrumentation packages that should be installed or upgraded.
    """
def instrumented_packages_text(installed_otel_pkgs: set[str], instrumented_packages: list[str], installed_pkgs: set[str], installed_versions: Mapping[str, str] | None = None) -> Text: ...
def get_recommendation_texts(recommendations: set[InstrumentationRecommendation]) -> tuple[Text, Text]:
    """Return (recommended_packages_text, install_all_text) as Text objects."""
def print_otel_summary(*, console: Console, instrumented_packages_text: Text | None = None, recommendations: set[InstrumentationRecommendation]) -> None: ...
def installed_packages() -> set[str]:
    """Get a set of all installed packages."""
def collect_instrumentation_context(exclude: Collection[str]) -> InstrumentationContext:
    """Collects all relevant context for instrumentation and recommendations."""
