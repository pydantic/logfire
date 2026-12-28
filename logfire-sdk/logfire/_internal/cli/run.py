from __future__ import annotations as _annotations

import argparse
import importlib
import importlib.metadata
import os
import runpy
import shlex
import shutil
import sys
import warnings
from collections.abc import Callable, Collection, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from rich.box import ROUNDED
from rich.console import Console, Group
from rich.panel import Panel
from rich.rule import Rule
from rich.text import Text

import logfire
from logfire._internal.utils import get_version

if TYPE_CHECKING:
    from opentelemetry.instrumentation.dependencies import DependencyConflict

STANDARD_LIBRARY_PACKAGES = {'urllib', 'sqlite3'}
AMBIGUOUS_RECOMMENDATION_PACKAGES = {'requests', 'sqlite3', 'urllib'}

# Most instrumentation packages target one import package with the same name as the Logfire instrumentation method.
# HTTPX has one OTel package for two clients; Psycopg has two OTel packages routed through one Logfire method.
INSTRUMENTATION_TARGETS = {
    'opentelemetry-instrumentation-httpx': ('httpx', 'httpx2'),
    'opentelemetry-instrumentation-psycopg2': ('psycopg2',),
}
TARGET_PACKAGE_ALIASES = {'psycopg2': ('psycopg2', 'psycopg2-binary')}
INSTRUMENTATION_CALL_ARGUMENTS = {
    'opentelemetry-instrumentation-psycopg': ('psycopg',),
    'opentelemetry-instrumentation-psycopg2': ('psycopg2',),
}
MINIMUM_INSTRUMENTATION_VERSIONS = {
    ('opentelemetry-instrumentation-httpx', 'httpx2'): '0.65b0',
    ('opentelemetry-instrumentation-urllib3', 'urllib3'): '0.61b0',
}

# Map of instrumentation packages to the packages they instrument
OTEL_INSTRUMENTATION_MAP = {
    'opentelemetry-instrumentation-aio_pika': 'aio_pika',
    'opentelemetry-instrumentation-aiohttp-client': 'aiohttp_client',
    'opentelemetry-instrumentation-aiohttp-server': 'aiohttp_server',
    'opentelemetry-instrumentation-aiopg': 'aiopg',
    'opentelemetry-instrumentation-asyncpg': 'asyncpg',
    'opentelemetry-instrumentation-boto': 'boto',
    'opentelemetry-instrumentation-botocore': 'botocore',
    'opentelemetry-instrumentation-celery': 'celery',
    'opentelemetry-instrumentation-confluent-kafka': 'confluent_kafka',
    'opentelemetry-instrumentation-django': 'django',
    'opentelemetry-instrumentation-falcon': 'falcon',
    'opentelemetry-instrumentation-fastapi': 'fastapi',
    'opentelemetry-instrumentation-flask': 'flask',
    'opentelemetry-instrumentation-grpc': 'grpc',
    'opentelemetry-instrumentation-httpx': 'httpx',
    'opentelemetry-instrumentation-jinja2': 'jinja2',
    'opentelemetry-instrumentation-kafka-python': 'kafka_python',
    'opentelemetry-instrumentation-mysql': 'mysql',
    'opentelemetry-instrumentation-mysqlclient': 'mysqlclient',
    'opentelemetry-instrumentation-pika': 'pika',
    'opentelemetry-instrumentation-psycopg': 'psycopg',
    'opentelemetry-instrumentation-psycopg2': 'psycopg',
    'opentelemetry-instrumentation-pymemcache': 'pymemcache',
    'opentelemetry-instrumentation-pymongo': 'pymongo',
    'opentelemetry-instrumentation-pymysql': 'pymysql',
    'opentelemetry-instrumentation-pyramid': 'pyramid',
    'opentelemetry-instrumentation-redis': 'redis',
    'opentelemetry-instrumentation-remoulade': 'remoulade',
    'opentelemetry-instrumentation-requests': 'requests',
    'opentelemetry-instrumentation-sqlalchemy': 'sqlalchemy',
    'opentelemetry-instrumentation-sqlite3': 'sqlite3',
    'opentelemetry-instrumentation-starlette': 'starlette',
    'opentelemetry-instrumentation-tornado': 'tornado',
    'opentelemetry-instrumentation-tortoiseorm': 'tortoise_orm',
    'opentelemetry-instrumentation-urllib': 'urllib',
    'opentelemetry-instrumentation-urllib3': 'urllib3',
    # Those are not OpenTelemetry packages, but Logfire instruments them.
    'pydantic-ai-slim': 'pydantic_ai',
    'pydantic-monty-client': 'monty',
    'anthropic': 'anthropic',
    'openai': 'openai',
    'openai-agents': 'openai_agents',
}

INSTRUMENTATION_TO_EXTRA: dict[str, str] = {
    'opentelemetry-instrumentation-aiohttp-client': 'aiohttp',
    'opentelemetry-instrumentation-aiohttp-server': 'aiohttp-server',
    'opentelemetry-instrumentation-botocore': 'botocore',
    'opentelemetry-instrumentation-celery': 'celery',
    'opentelemetry-instrumentation-django': 'django',
    'opentelemetry-instrumentation-fastapi': 'fastapi',
    'opentelemetry-instrumentation-flask': 'flask',
    'opentelemetry-instrumentation-httpx': 'httpx',
    'opentelemetry-instrumentation-mysql': 'mysql',
    'opentelemetry-instrumentation-psycopg': 'psycopg',
    'opentelemetry-instrumentation-psycopg2': 'psycopg2',
    'opentelemetry-instrumentation-pymongo': 'pymongo',
    'opentelemetry-instrumentation-redis': 'redis',
    'opentelemetry-instrumentation-requests': 'requests',
    'opentelemetry-instrumentation-sqlalchemy': 'sqlalchemy',
    'opentelemetry-instrumentation-sqlite3': 'sqlite3',
    'opentelemetry-instrumentation-starlette': 'starlette',
    'opentelemetry-instrumentation-urllib': 'urllib',
    'opentelemetry-instrumentation-urllib3': 'urllib3',
}


@dataclass(frozen=True, order=True)
class InstrumentationRecommendation:
    package_name: str
    target_packages: tuple[str, ...]
    minimum_version: str | None = None
    already_installed: bool = False

    @property
    def package_spec(self) -> str:
        if self.minimum_version:
            return f'{self.package_name}>={self.minimum_version}'
        return self.package_name


@dataclass
class InstrumentationContext:
    instrument_pkg_map: dict[str, str]
    installed_pkgs: set[str]
    installed_otel_pkgs: set[str]
    installed_versions: dict[str, str]
    recommendations: set[InstrumentationRecommendation]


def parse_run(args: argparse.Namespace) -> None:
    summary = cast(bool, args.summary)
    exclude = cast(Collection[str], args.exclude)

    # `python -m logfire` puts the working directory on `sys.path`, so local files could shadow the installed
    # packages that configuration and instrumentation import.
    with without_working_directory_on_sys_path():
        logfire.configure()
        ctx = collect_instrumentation_context(exclude)
        instrumented_packages = instrument_packages(ctx.installed_otel_pkgs, ctx.instrument_pkg_map)

    if summary:
        console = Console(file=sys.stderr)
        instrumentation_text = instrumented_packages_text(
            ctx.installed_otel_pkgs, instrumented_packages, ctx.installed_pkgs, ctx.installed_versions
        )
        print_otel_summary(
            console=console, instrumented_packages_text=instrumentation_text, recommendations=ctx.recommendations
        )

    # Get arguments from the script_and_args parameter
    script_and_args = args.script_and_args
    # argparse keeps the `--` option terminator in REMAINDER values, so it must not become the script path.
    # In module mode, and after the command name, it belongs to the application's arguments.
    if not args.module and script_and_args and script_and_args[0] == '--':
        script_and_args = script_and_args[1:]

    console_entry_point: Callable[[], object] | None = None
    if not args.module and script_and_args:
        script_path = script_and_args[0]
        # A bare name is an installed console command if there is one, like a command on PATH.
        # A same-named file in the working directory only runs when no such command is installed;
        # use a path such as `./name` to run that file instead.
        if not os.path.dirname(script_path):
            console_entry_point = load_console_entry_point(script_path)

    if module_name := args.module:
        # Explicit modules should import application code from the working directory.
        sys.path.insert(0, os.getcwd())
        module_args = script_and_args

        # We need to change the `sys.argv` to make sure the module sees the right CLI args
        # e.g. in case of `logfire run -m uvicorn main:app --reload`, the application will see
        # ["<uvicorn.__main__.py>", "main:app", "--reload"].
        # alter_sys=True replaces the first element of sys.argv with the module path.
        # So we can really put anything there. That's why `-m {module_name}` is a single string.
        with alter_sys_argv([f'-m {module_name}'] + module_args, f'python -m {module_name} {" ".join(module_args)}'):
            runpy.run_module(module_name, run_name='__main__', alter_sys=True)
    elif script_and_args:
        # Script mode
        script_path = script_and_args[0]

        if console_entry_point is not None:
            run_console_entry_point(console_entry_point, script_and_args)
            return

        put_script_directory_first_on_sys_path(os.path.dirname(os.path.abspath(script_path)))

        with alter_sys_argv(script_and_args, f'python {" ".join(script_and_args)}'):
            runpy.run_path(os.path.abspath(script_path), run_name='__main__')
    else:
        print('Usage: logfire run [-m MODULE] [args...] OR logfire run SCRIPT [args...]')
        sys.exit(1)


def put_script_directory_first_on_sys_path(script_dir: str) -> None:
    """Give `sys.path` the first entry that `python script.py` would give it: the script's directory.

    Both ways of launching `logfire run` (`python -m logfire` and the `logfire` binary's `python -c` bootstrap)
    put the working directory at `sys.path[0]`, where `python script.py` would put the script's directory.
    Only `sys.path[0]` is replaced, so working-directory entries from `PYTHONPATH` are kept.
    """
    path = sys.path
    if path and not sys.flags.safe_path and is_working_directory(path[0]):
        path = path[1:]
    sys.path[:] = [script_dir, *(entry for entry in path if entry != script_dir)]


def is_working_directory(path: str) -> bool:
    """Whether a `sys.path` entry refers to the working directory, as `''` does."""
    return os.path.normcase(os.path.realpath(path or os.curdir)) == os.path.normcase(os.path.realpath(os.getcwd()))


def load_console_entry_point(name: str) -> Callable[[], object] | None:
    """Load one installed `console_scripts` entry point before local modules can shadow it."""
    with without_working_directory_on_sys_path():
        entry_points = list(importlib.metadata.entry_points(group='console_scripts', name=name))
        if not entry_points:
            return None
        if len(entry_points) > 1:
            print(f'Multiple installed packages provide the `{name}` console command.', file=sys.stderr)
            sys.exit(1)
        return cast(Callable[[], object], entry_points[0].load())


@contextmanager
def without_working_directory_on_sys_path() -> Generator[None, None, None]:
    """Temporarily give entry-point imports the path behavior of an installed launcher."""
    working_directory = os.path.normcase(os.path.realpath(os.getcwd()))
    original_path = sys.path
    sys.path = [
        path for path in original_path if path and os.path.normcase(os.path.realpath(path)) != working_directory
    ]
    try:
        yield
    finally:
        sys.path = original_path


def run_console_entry_point(entry_point: Callable[[], object], argv: list[str]) -> None:
    """Run a loaded console entry point with the target command's arguments."""
    with alter_sys_argv(argv, shlex.join(argv)):
        result = entry_point()
    if result is not None:
        raise SystemExit(result)


@contextmanager
def alter_sys_argv(argv: list[str], cmd: str) -> Generator[None, None, None]:
    orig_argv = sys.argv.copy()
    sys.argv = argv
    try:
        logfire.info('Running command: {cmd_str}', cmd_str=cmd)
        yield
    finally:
        sys.argv = orig_argv


def is_uv_installed() -> bool:
    """Check if uv package manager is installed and available in the PATH."""
    return shutil.which('uv') is not None


def instrument_packages(installed_otel_packages: set[str], instrument_pkg_map: dict[str, str]) -> list[str]:
    """Call every `logfire.instrument_x()` we can based on what's installed.

    Packages without a Logfire method fall back to their own OpenTelemetry instrumentors.

    Returns a list of packages that were successfully instrumented.
    """
    instrumented: list[str] = []

    # Set the environment variables to enable tracing in LangSmith.
    os.environ.setdefault('LANGSMITH_OTEL_ENABLED', 'true')
    os.environ.setdefault('LANGSMITH_TRACING_ENABLED', 'true')

    # Process all installed OpenTelemetry packages
    for otel_pkg_name in sorted(installed_otel_packages):
        base_pkg = otel_pkg_name.replace('opentelemetry-instrumentation-', '')

        import_name = instrument_pkg_map[otel_pkg_name]
        if not hasattr(logfire, f'instrument_{import_name}'):
            # Logfire has no method for this package, so use the package's own OpenTelemetry instrumentors.
            if instrument_with_entry_points(otel_pkg_name):
                instrumented.append(base_pkg)
            continue
        try:
            instrument_package(import_name, *INSTRUMENTATION_CALL_ARGUMENTS.get(otel_pkg_name, ()))
        except Exception:
            continue
        instrumented.append(base_pkg)
    return instrumented


def instrument_package(import_name: str, *args: str) -> None:
    instrument_attr = f'instrument_{import_name}'
    if import_name in ('fastapi', 'flask', 'starlette'):
        # The public APIs require an app; the CLI must instrument apps created later.
        module = importlib.import_module(f'logfire._internal.integrations.{import_name}')
        getattr(module, instrument_attr)(logfire.DEFAULT_LOGFIRE_INSTANCE)
    else:
        getattr(logfire, instrument_attr)(*args)


def warn_on_version_conflict(source: str, conflict: DependencyConflict) -> None:
    """Warn when an instrumented library is installed at a version its instrumentation doesn't support.

    A library that isn't installed at all is skipped quietly, as `opentelemetry-instrument` does.
    """
    if conflict.found or conflict.found_any:
        warnings.warn(f'Failed to instrument with {source}: {conflict}')


def instrument_with_entry_points(otel_pkg_name: str) -> bool:
    """Call the `opentelemetry_instrumentor` entry points registered by an OpenTelemetry instrumentation package.

    This follows `opentelemetry-instrument`, but passes Logfire's providers and warns on every failure,
    including a missing module, where `opentelemetry-instrument` raises or only logs.
    Returns whether at least one instrumentor was activated.
    """
    try:
        # Old versions of these need `pkg_resources`, and can't read `importlib.metadata` distributions.
        from opentelemetry.instrumentation.dependencies import get_dependency_conflicts, get_dist_dependency_conflicts
        from opentelemetry.instrumentation.instrumentor import BaseInstrumentor

        dist = importlib.metadata.distribution(otel_pkg_name)
        # Check the package's requirements once, before importing any of its instrumentors.
        conflict = get_dist_dependency_conflicts(dist)
        # A malformed `entry_points.txt` raises here.
        entry_points = dist.entry_points.select(group='opentelemetry_instrumentor')
    except Exception as exc:
        warnings.warn(f'Failed to instrument with {otel_pkg_name}: {exc!r}')
        return False
    if conflict:
        warn_on_version_conflict(otel_pkg_name, conflict)
        return False

    config = logfire.DEFAULT_LOGFIRE_INSTANCE.config
    instrumented = False
    for entry_point in entry_points:
        try:
            instrumentor = cast(type[BaseInstrumentor], entry_point.load())()
            # The package check passes if any of its libraries is usable, e.g. botocore without aiobotocore,
            # so check this instrumentor's own library too. `instrument()` repeats this check, but would only log.
            if conflict := get_dependency_conflicts(instrumentor.instrumentation_dependencies()):
                warn_on_version_conflict(entry_point.value, conflict)
                continue
            # Pass Logfire's providers explicitly, like the `logfire.instrument_*()` methods, not the global ones.
            instrumentor.instrument(
                tracer_provider=config.get_tracer_provider(),
                meter_provider=config.get_meter_provider(),
                logger_provider=config.get_logger_provider(),
            )
        except Exception as exc:
            warnings.warn(f'Failed to instrument with {entry_point.value}: {exc!r}')
            continue
        instrumented = True
    return instrumented


def find_recommended_instrumentations_to_install(
    instrument_pkg_map: dict[str, str],
    installed_otel_pkgs: set[str],
    installed_pkgs: set[str],
    installed_versions: Mapping[str, str] | None = None,
) -> set[InstrumentationRecommendation]:
    """Determine which OpenTelemetry instrumentation packages are recommended for installation.

    Args:
        instrument_pkg_map: Mapping of instrumentation package names to the packages they instrument.
        installed_otel_pkgs: Set of already installed instrumentation package names.
        installed_pkgs: Set of all installed package names.
        installed_versions: Installed versions keyed by instrumentation package name.

    Returns:
        Instrumentation packages that should be installed or upgraded.
    """
    installed_versions = installed_versions or {}
    recommendations: set[InstrumentationRecommendation] = set()

    for otel_pkg, import_name in instrument_pkg_map.items():
        target_packages = _installed_target_packages(otel_pkg, import_name, installed_pkgs)
        if not target_packages:
            continue

        if otel_pkg in installed_otel_pkgs:
            unsupported_targets = tuple(
                target for target in target_packages if not _target_is_supported(otel_pkg, target, installed_versions)
            )
            if unsupported_targets:
                recommendations.add(
                    InstrumentationRecommendation(
                        otel_pkg,
                        unsupported_targets,
                        _minimum_instrumentation_version(otel_pkg, unsupported_targets),
                        already_installed=True,
                    )
                )
        else:
            recommendations.add(
                InstrumentationRecommendation(
                    otel_pkg,
                    target_packages,
                    _minimum_instrumentation_version(otel_pkg, target_packages),
                )
            )

    # Special case: if fastapi is installed, don't show starlette instrumentation.
    if 'fastapi' in installed_pkgs:
        recommendations = {
            recommendation
            for recommendation in recommendations
            if recommendation.package_name != 'opentelemetry-instrumentation-starlette'
        }
    # Requests uses urllib3 internally, so recommend the higher-level integration by default.
    if 'requests' in installed_pkgs and 'opentelemetry-instrumentation-requests' in instrument_pkg_map:
        recommendations = {
            recommendation
            for recommendation in recommendations
            if recommendation.package_name != 'opentelemetry-instrumentation-urllib3'
            or recommendation.already_installed
        }
    return recommendations


def instrumented_packages_text(
    installed_otel_pkgs: set[str],
    instrumented_packages: list[str],
    installed_pkgs: set[str],
    installed_versions: Mapping[str, str] | None = None,
) -> Text:
    installed_versions = installed_versions or {}

    # Hide Starlette only when FastAPI instrumentation actually succeeded.
    if 'fastapi' in instrumented_packages:
        installed_otel_pkgs = installed_otel_pkgs - {'opentelemetry-instrumentation-starlette'}
    text = Text('Your instrumentation checklist:\n\n')
    for pkg_name in sorted(installed_otel_pkgs):
        base_pkg = pkg_name.replace('opentelemetry-instrumentation-', '')
        import_name = OTEL_INSTRUMENTATION_MAP.get(pkg_name, base_pkg)
        target_packages = _installed_target_packages(pkg_name, import_name, installed_pkgs) or _instrumentation_targets(
            pkg_name, import_name
        )
        for target_package in target_packages:
            is_instrumented = base_pkg in instrumented_packages and _target_is_supported(
                pkg_name, target_package, installed_versions
            )
            if is_instrumented:
                text.append(f'✓ {target_package} (installed and instrumented)\n', style='green')
            else:
                # This covers failed Logfire methods, packages whose OpenTelemetry instrumentors couldn't be
                # activated, and client families unsupported by an older OTel package.
                text.append(f'⚠️ {target_package} (installed but not automatically instrumented)\n', style='yellow')
    return text


def get_recommendation_texts(recommendations: set[InstrumentationRecommendation]) -> tuple[Text, Text]:
    """Return (recommended_packages_text, install_all_text) as Text objects."""
    sorted_recommendations = sorted(recommendations)
    recommended_text = Text()
    ambiguous_recommendations: list[str] = []
    for recommendation in sorted_recommendations:
        instrumented_pkgs = recommendation.target_packages
        marker = ''
        ambiguous_targets = [target for target in instrumented_pkgs if target in AMBIGUOUS_RECOMMENDATION_PACKAGES]
        if ambiguous_targets:
            marker = ' [*]'
            ambiguous_recommendations.extend(ambiguous_targets)
        action = 'upgrade' if recommendation.already_installed else 'install'
        recommended_text.append(
            f'☐ {_format_target_list(instrumented_pkgs)}{marker} (need to {action} {recommendation.package_spec})\n',
            style='grey50',
        )
    if ambiguous_recommendations:
        special_cases = _format_package_list(ambiguous_recommendations)
        recommendation = 'this recommendation' if len(ambiguous_recommendations) == 1 else 'these recommendations'
        recommended_text.append(
            f'\n[*] {special_cases} may not actually be used by your app, '
            f'in which case you can ignore {recommendation}\n',
            style='grey50',
        )
    recommended_text.append('\n')

    install_text = Text()
    if recommendations:  # pragma: no branch
        action = 'install or upgrade' if any(item.already_installed for item in recommendations) else 'install'
        install_text.append(f'To {action} all recommended packages at once, run:\n\n')
        install_text.append(_full_install_command(sorted_recommendations), style='bold')
        install_text.append('\n')
    return recommended_text, install_text


def _format_package_list(package_names: list[str]) -> str:
    quoted_names = [f'`{name}`' for name in package_names]
    if len(quoted_names) == 1:
        return quoted_names[0]
    if len(quoted_names) == 2:
        return f'{quoted_names[0]} and {quoted_names[1]}'
    return f'{", ".join(quoted_names[:-1])}, and {quoted_names[-1]}'


def _format_target_list(package_names: tuple[str, ...]) -> str:
    if len(package_names) == 1:
        return package_names[0]
    if len(package_names) == 2:
        return f'{package_names[0]} and {package_names[1]}'
    return f'{", ".join(package_names[:-1])}, and {package_names[-1]}'


def print_otel_summary(
    *,
    console: Console,
    instrumented_packages_text: Text | None = None,
    recommendations: set[InstrumentationRecommendation],
) -> None:
    # Create note about hiding the summary
    hide_note = Text('\nTo hide this summary box, use: ', style='italic')
    hide_note.append('logfire run --no-summary', style='italic bold')
    hide_note.append('.', style='italic')

    # Create a final rule for the bottom section
    footer_rule = Rule(style='blue')

    # Generate recommended and install texts
    recommended_packages_text, install_all_text = get_recommendation_texts(recommendations)

    # We don't want a new line between the two sections.
    if instrumented_packages_text:
        packages_text = instrumented_packages_text + recommended_packages_text  # pragma: no cover
    else:
        packages_text = recommended_packages_text

    # Build group with all elements
    content = Group(
        packages_text,
        install_all_text,
        footer_rule,
        hide_note,
    )

    # Create a panel containing the content with a rounded box border
    panel = Panel(
        content,
        title='[bold blue]Logfire Summary[/bold blue]',
        border_style='blue',
        box=ROUNDED,
        padding=(1, 2),
    )

    console.print('\n')
    console.print(panel)
    console.print()


def installed_packages() -> set[str]:
    """Get a set of all installed packages."""
    try:
        # Try using importlib.metadata first (it's available in Python >=3.10)
        return {dist.metadata['Name'].lower() for dist in importlib.metadata.distributions()}
    except (ImportError, AttributeError):  # pragma: no cover
        # Fall back to pkg_resources
        with warnings.catch_warnings():
            warnings.filterwarnings('ignore', category=UserWarning)
            import pkg_resources  # pyright: ignore[reportMissingImports]

            return {pkg.key for pkg in pkg_resources.working_set}  # pyright: ignore[reportUnknownVariableType,reportUnknownMemberType]


def _full_install_command(recommendations: list[InstrumentationRecommendation]) -> str:
    """Generate a command to install all recommended packages at once."""
    if not recommendations:
        return ''  # pragma: no cover

    extras: set[str] = set()
    package_specs: list[str] = []
    for recommendation in recommendations:
        extra = INSTRUMENTATION_TO_EXTRA.get(recommendation.package_name)
        if extra:
            extras.add(extra)
        if not extra or recommendation.minimum_version:
            package_specs.append(recommendation.package_spec)

    if extras:
        package_specs.insert(0, f'logfire[{",".join(sorted(extras))}]')

    if is_uv_installed():
        installer = 'uv add'
    elif any(
        recommendation.package_name == 'opentelemetry-instrumentation-httpx' and recommendation.minimum_version
        for recommendation in recommendations
    ):
        installer = 'pip install -U'
    else:
        installer = 'pip install'

    return f'{installer} {shlex.join(package_specs)}'


def _instrumentation_targets(otel_pkg: str, import_name: str) -> tuple[str, ...]:
    return INSTRUMENTATION_TARGETS.get(otel_pkg, (import_name,))


def _installed_target_packages(otel_pkg: str, import_name: str, installed_pkgs: set[str]) -> tuple[str, ...]:
    return tuple(
        target
        for target in _instrumentation_targets(otel_pkg, import_name)
        if any(
            package_name in installed_pkgs or package_name in STANDARD_LIBRARY_PACKAGES
            for package_name in TARGET_PACKAGE_ALIASES.get(target, (target,))
        )
    )


def _minimum_instrumentation_version(otel_pkg: str, target_packages: tuple[str, ...]) -> str | None:
    minimum_versions = [
        MINIMUM_INSTRUMENTATION_VERSIONS[(otel_pkg, target)]
        for target in target_packages
        if (otel_pkg, target) in MINIMUM_INSTRUMENTATION_VERSIONS
    ]
    if not minimum_versions:
        return None
    return str(max(map(get_version, minimum_versions)))


def _target_is_supported(otel_pkg: str, target_package: str, installed_versions: Mapping[str, str]) -> bool:
    minimum_version = MINIMUM_INSTRUMENTATION_VERSIONS.get((otel_pkg, target_package))
    installed_version = installed_versions.get(otel_pkg)
    return (
        minimum_version is None
        or installed_version is None
        or get_version(installed_version) >= get_version(minimum_version)
    )


def _installed_package_versions(package_names: set[str]) -> dict[str, str]:
    versions: dict[str, str] = {}
    for package_name in package_names:
        try:
            versions[package_name] = importlib.metadata.version(package_name)
        except importlib.metadata.PackageNotFoundError:  # pragma: no cover
            pass
    return versions


def collect_instrumentation_context(exclude: Collection[str]) -> InstrumentationContext:
    """Collects all relevant context for instrumentation and recommendations."""
    exclude = {name.strip().lower() for name in exclude if name.strip()}
    instrument_pkg_map = {
        otel_pkg: pkg
        for otel_pkg, pkg in OTEL_INSTRUMENTATION_MAP.items()
        if not any(
            package_name in exclude
            for target in _instrumentation_targets(otel_pkg, pkg)
            for package_name in TARGET_PACKAGE_ALIASES.get(target, (target,))
        )
    }
    installed_pkgs = installed_packages()
    installed_otel_pkgs = {pkg for pkg in instrument_pkg_map.keys() if pkg in installed_pkgs}
    installed_versions = _installed_package_versions(installed_otel_pkgs)
    recommendations = find_recommended_instrumentations_to_install(
        instrument_pkg_map, installed_otel_pkgs, installed_pkgs, installed_versions
    )
    return InstrumentationContext(
        instrument_pkg_map=instrument_pkg_map,
        installed_pkgs=installed_pkgs,
        installed_otel_pkgs=installed_otel_pkgs,
        installed_versions=installed_versions,
        recommendations=recommendations,
    )
