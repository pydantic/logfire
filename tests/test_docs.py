"""Test Python code examples in documentation and docstrings."""

import gc
import os
import re
from collections.abc import Iterator
from pathlib import Path
from tomllib import loads

import pydantic
import pytest
from packaging.utils import canonicalize_name
from pytest_examples import CodeExample, EvalExample, find_examples

from logfire._internal.utils import get_version

# Prevent accidental live API calls during testing
os.environ.setdefault('LOGFIRE_SEND_TO_LOGFIRE', 'false')

ruff_ignore = [
    'D101',  # ignore missing docstring in public classes
    'D102',  # ignore missing docstring in public methods
    'D103',  # ignore missing docstring in public functions
    # Rules newly enabled by default in ruff 0.16 that docs examples trip.
    # Examples favour brevity and realism over lint strictness.
    'B017',  # pytest.raises(Exception)
    'B018',  # useless expression
    'BLE001',  # blind except Exception
    'DTZ011',  # date.today() without timezone
    'PIE790',  # unnecessary pass/ellipsis
    'SIM117',  # nested with statements
    'SIM118',  # key in dict.keys()
    'TRY002',  # raise plain Exception
    'UP035',  # deprecated import (e.g. typing.List)
]

SKIP_RUN_TAGS = ['skip', 'skip-run']
"""Tags to skip running the example with pytest-examples."""

SKIP_LINT_TAGS = ['skip', 'skip-lint']
"""Tags to skip linting the example with pytest-examples."""

COLLECTION_INTERVAL_PATTERN = re.compile(r'\bcollection_interval:\s*["\']?(\d+(?:\.\d+)?)(ms|s|m)\b')
MILLISECOND_METRIC_INTERVAL_PATTERNS = (
    re.compile(r'\botel_interval_milliseconds\s*=\s*(\d+)\b'),
    re.compile(r'\bOTEL_METRICS?_EXPORT(?:ER)?_INTERVAL(?:_MILLIS)?=(\d+)\b'),
)
SENSITIVE_FROM_LITERAL_PATTERN = re.compile(
    r"""--from-literal(?:=|[ \t]+)["']?(?:[A-Z0-9_.-]*(?:TOKEN|PASSWORD|SECRET|[_.-]KEY)|KEY)=""",
    re.IGNORECASE,
)
LOGFIRE_EXTRAS_PATTERN = re.compile(
    r'(?<![\w.-])logfire\[\s*([a-z0-9][a-z0-9._-]*(?:\s*,\s*[a-z0-9][a-z0-9._-]*)*)\s*\]',
    re.IGNORECASE,
)


def set_eval_config(eval_example: EvalExample):
    """Set the evaluation configuration."""
    eval_example.set_config(
        line_length=120,
        quotes='single',
        isort=True,
        ruff_ignore=ruff_ignore,
        target_version='py311',  # pyright: ignore[reportArgumentType]  # pytest-examples types stop at py310
    )


def _iter_documentation_sources() -> Iterator[tuple[Path, str]]:
    for path in Path('docs').rglob('*.md'):
        yield path, path.read_text()


def _unsupported_logfire_extras(source: str, supported: set[str]) -> Iterator[tuple[int, list[str]]]:
    for match in LOGFIRE_EXTRAS_PATTERN.finditer(source):
        extras: set[str] = {canonicalize_name(extra.strip()) for extra in match.group(1).split(',')}
        if unsupported := sorted(extras - supported):
            yield source.count('\n', 0, match.start()) + 1, unsupported


def test_documented_logfire_extras_exist():
    """Prevent the unsupported install extras fixed in #2197 from returning."""
    project = loads(Path('logfire/pyproject.toml').read_text())['project']
    supported: set[str] = {canonicalize_name(extra) for extra in project['optional-dependencies']}
    paths = [
        Path('README.md'),
        *Path('docs').rglob('*.md'),
        *Path('logfire-sdk/logfire/.agents').rglob('*.md'),
    ]
    errors = [
        f'{path}:{line}: unsupported Logfire extras: {", ".join(extras)}'
        for path in sorted(paths)
        for line, extras in _unsupported_logfire_extras(path.read_text(), supported)
    ]
    assert not errors, '\n'.join(errors)


@pytest.mark.parametrize(
    ('source', 'expected'),
    [
        ('pip install "logfire[pydantic-ai]"', [(1, ['pydantic-ai'])]),
        ('pip install "logfire[pydantic-ai,psycopg]"', [(1, ['pydantic-ai'])]),
        ("uv add 'logfire[openai]' 'logfire[anthropic]'", [(1, ['openai']), (1, ['anthropic'])]),
        ('Example:\n\n    pip install logfire[missing]>=6', [(3, ['missing'])]),
        ('pip install "logfire[httpx, missing, unknown]"', [(1, ['missing', 'unknown'])]),
        ("uv add 'logfire[httpx,psycopg]'", []),
        ('Install `logfire[httpx]` for HTTPX.', []),
        ('pip install "Logfire[HTTPX,system_metrics,system.metrics]"', []),
        ('pip install logfire openai pydantic-ai', []),
        ('pip install "other-logfire[unknown]" "logfire-api[unknown]"', []),
        ("'logfire[._ -]?token',", []),
    ],
)
def test_unsupported_logfire_extras(source: str, expected: list[tuple[int, list[str]]]):
    assert list(_unsupported_logfire_extras(source, {'httpx', 'psycopg', 'system-metrics'})) == expected


def test_formatting(eval_example: EvalExample, monkeypatch: pytest.MonkeyPatch):
    """Ensure examples in documentation are formatted correctly."""
    examples = find_examples('docs/', 'README.md')
    # Filter out skipped examples
    examples = [ex for ex in examples if not any(ex.prefix_settings().get(key) == 'true' for key in SKIP_LINT_TAGS)]

    set_eval_config(eval_example)
    monkeypatch.chdir('logfire-sdk')

    for example in examples:
        if eval_example.update_examples:  # pragma: no cover
            eval_example.format(example)
        else:
            eval_example.lint_ruff(example)


def test_documented_metric_intervals_are_at_least_one_minute():
    """Prevent examples from accidentally recommending high-volume metric intervals."""
    short_intervals: list[str] = []

    for path, source in _iter_documentation_sources():
        matches_with_seconds = [
            (
                match,
                float(match.group(1)) * {'ms': 0.001, 's': 1, 'm': 60}[match.group(2)],
            )
            for match in COLLECTION_INTERVAL_PATTERN.finditer(source)
        ]
        for pattern in MILLISECOND_METRIC_INTERVAL_PATTERNS:
            matches_with_seconds.extend((match, int(match.group(1)) / 1000) for match in pattern.finditer(source))

        for match, seconds in matches_with_seconds:
            if seconds < 60:
                line_number = source.count('\n', 0, match.start()) + 1
                short_intervals.append(f'{path}:{line_number}: {match.group(0)}')

    assert not short_intervals, 'Metric examples must use intervals of at least 60 seconds:\n' + '\n'.join(
        short_intervals
    )


def test_documented_secrets_do_not_use_shell_arguments():
    """Prevent examples from placing sensitive values in process arguments or shell history."""
    unsafe_literals: list[str] = []

    for path, source in _iter_documentation_sources():
        for match in SENSITIVE_FROM_LITERAL_PATTERN.finditer(source):
            line_number = source.count('\n', 0, match.start()) + 1
            unsafe_literals.append(f'{path}:{line_number}: {match.group(0)}')

    assert not unsafe_literals, 'Read documented secrets from stdin instead of --from-literal:\n' + '\n'.join(
        unsafe_literals
    )


@pytest.mark.parametrize(
    ('name', 'is_sensitive'),
    [
        ('LOGFIRE_TOKEN', True),
        ('USER_PASSWORD', True),
        ('SECRET', True),
        ('SECRET_KEY', True),
        ('LOGFIRE_WRITE_KEY', True),
        ('API_KEY', True),
        ('logfire-token', True),
        ('secret.key', True),
        ('write-key', True),
        ('KEY', True),
        ('TOKEN_EXPIRY_DAYS', False),
        ('MONKEY', False),
        ('USERNAME', False),
    ],
)
@pytest.mark.parametrize('separator', ['=', ' ', '\t'])
@pytest.mark.parametrize('quote', ['', '"', "'"])
def test_sensitive_from_literal_pattern(name: str, is_sensitive: bool, separator: str, quote: str):
    argument = f'--from-literal{separator}{quote}{name}=value{quote}'
    assert bool(SENSITIVE_FROM_LITERAL_PATTERN.match(argument)) is is_sensitive


def _get_runnable_examples():
    """Get examples that should be run, filtering out skipped ones."""
    examples = find_examples('logfire-sdk/logfire/', 'docs/', 'README.md')
    return [
        ex
        for ex in examples
        if '.agents' not in ex.path.parts and not any(ex.prefix_settings().get(key) == 'true' for key in SKIP_RUN_TAGS)
    ]


def test_skill_examples_formatting(eval_example: EvalExample):
    """Ensure skill examples are formatted, without running instrumentation snippets."""
    examples = find_examples('logfire-sdk/logfire/.agents')
    examples = [ex for ex in examples if not any(ex.prefix_settings().get(key) == 'true' for key in SKIP_LINT_TAGS)]

    eval_example.set_config(
        line_length=120,
        quotes='either',
        isort=False,
        ruff_ignore=[*ruff_ignore, 'F821', 'I001', 'Q'],
        target_version='py311',  # pyright: ignore[reportArgumentType]  # pytest-examples types stop at py310
    )

    for example in examples:
        if eval_example.update_examples:  # pragma: no cover
            eval_example.format(example)
        else:
            eval_example.lint_ruff(example)


@pytest.fixture
def restore_aws_instrumentation() -> Iterator[None]:
    # Runnable Boto3 examples install process-wide wrappers that must not affect later tests.
    from opentelemetry.instrumentation.botocore import BotocoreInstrumentor
    from opentelemetry.instrumentation.threading import ThreadingInstrumentor

    instrumentors = [BotocoreInstrumentor(), ThreadingInstrumentor()]
    initially_active = [instrumentor.is_instrumented_by_opentelemetry for instrumentor in instrumentors]
    yield
    for instrumentor, was_active in zip(instrumentors, initially_active):
        if not was_active and instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.uninstrument()


@pytest.mark.parametrize('example', _get_runnable_examples(), ids=str)
@pytest.mark.timeout(10)
@pytest.mark.usefixtures('restore_aws_instrumentation')
def test_runnable(example: CodeExample, eval_example: EvalExample):
    """Ensure examples in documentation are runnable."""
    if 'from fastapi' in example.source and get_version(pydantic.__version__) < get_version('2.7.0'):
        pytest.skip('FastAPI requires pydantic>=2.7')

    set_eval_config(eval_example)

    if eval_example.update_examples:  # pragma: no cover
        eval_example.run_print_update(example)
    else:
        eval_example.run_print_check(example)

    gc.collect()
