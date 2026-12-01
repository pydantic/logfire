"""Regression coverage for the shared OpenTelemetry compatibility setup."""

import subprocess
import sys
from importlib import metadata
from pathlib import Path

import pytest

from scripts import install_otel_dependencies
from scripts.install_otel_dependencies import check_otel_dependencies, otel_requirements


def write_distribution(directory: Path, name: str, version: str, *requirements: str) -> None:
    normalized_name = name.replace('-', '_')
    info = directory / f'{normalized_name}-{version}.dist-info'
    info.mkdir(parents=True)
    info.joinpath('METADATA').write_text(
        f'Name: {name}\nVersion: {version}\n'
        + ''.join(f'Requires-Dist: {requirement}\n' for requirement in requirements)
    )


def test_selects_synchronized_packages_and_preserves_declared_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / 'logfire-sdk').mkdir()
    (tmp_path / 'logfire-sdk/pyproject.toml').write_text(
        """
[project]
dependencies = [
    "opentelemetry-sdk>=1.39,<1.46",
    "opentelemetry-semantic-conventions>=0.60b0,<0.67",
    "requests>=2",
]
"""
    )
    (tmp_path / 'pyproject.toml').write_text(
        """
[dependency-groups]
dev = [
    "opentelemetry-instrumentation-example>=0.55b0",
    "opentelemetry-instrumentation-independent>=1",
    {include-group = "other"},
]
"""
    )
    site = tmp_path / 'site'
    write_distribution(site, 'opentelemetry-sdk', '1.45.2', 'opentelemetry-semantic-conventions==0.66b2')
    write_distribution(site, 'opentelemetry-instrumentation-example', '0.66b2', 'opentelemetry-instrumentation==0.66b2')
    write_distribution(
        site, 'opentelemetry-instrumentation-transitive', '0.66b2', 'opentelemetry-semantic-conventions==0.66b2'
    )
    write_distribution(
        site, 'opentelemetry-instrumentation-independent', '1.3b0', 'opentelemetry-instrumentation>=0.64b0'
    )
    write_distribution(
        site,
        'opentelemetry-instrumentation-test-only',
        '0.66b2',
        'opentelemetry-instrumentation==0.66b2; extra == "test"',
    )
    write_distribution(site, 'another-library', '0.66b2', 'opentelemetry-instrumentation==0.66b2')
    monkeypatch.setattr(metadata, 'distributions', lambda: metadata.Distribution.discover(path=[str(site)]))

    assert otel_requirements(tmp_path, '1.40') == [
        'opentelemetry-sdk>=1.39,<1.46',
        'opentelemetry-semantic-conventions>=0.60b0,<0.67',
        'opentelemetry-sdk==1.40.*',
        'opentelemetry-exporter-otlp-proto-http==1.40.*',
        'opentelemetry-instrumentation-example>=0.55b0',
        'opentelemetry-instrumentation-transitive',
    ]


@pytest.mark.parametrize('installed_version', ['0.60b1', '0.66b2'])
def test_checks_actual_installed_dependency_versions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, installed_version: str
) -> None:
    write_distribution(
        tmp_path,
        'otel-test-sdk',
        '1.39.1',
        'opentelemetry-test-conventions==0.60b1',
        'opentelemetry-missing; extra == "test"',
        'unrelated-missing',
    )
    write_distribution(tmp_path, 'opentelemetry-test-conventions', installed_version)
    monkeypatch.setattr(sys, 'path', [str(tmp_path), *sys.path])

    if installed_version == '0.60b1':
        check_otel_dependencies(['otel-test-sdk'])
    else:
        with pytest.raises(RuntimeError, match='requires opentelemetry-test-conventions==0.60b1'):
            check_otel_dependencies(['otel-test-sdk'])


def test_missing_required_otel_dependency_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_distribution(tmp_path, 'otel-test-sdk', '1.39.1', 'opentelemetry-missing')
    monkeypatch.setattr(sys, 'path', [str(tmp_path), *sys.path])
    with pytest.raises(metadata.PackageNotFoundError, match='opentelemetry-missing'):
        check_otel_dependencies(['otel-test-sdk'])


@pytest.mark.parametrize('install_fails', [False, True])
def test_installs_together_before_validating(monkeypatch: pytest.MonkeyPatch, install_fails: bool) -> None:
    requirements = ['opentelemetry-sdk==1.40.*', 'opentelemetry-instrumentation-example>=0.55b0']
    commands: list[list[str]] = []
    validated: list[list[str]] = []
    monkeypatch.setattr(sys, 'argv', ['install_otel_dependencies.py', '1.40'])

    def select_requirements(root: Path, version: str) -> list[str]:
        assert root == Path(__file__).parents[1]
        assert version == '1.40'
        return requirements

    monkeypatch.setattr(install_otel_dependencies, 'otel_requirements', select_requirements)
    monkeypatch.setattr(install_otel_dependencies, 'check_otel_dependencies', validated.append)

    def install(command: list[str], *, check: bool) -> None:
        assert check
        commands.append(command)
        assert not validated
        if install_fails:
            raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(subprocess, 'run', install)
    if install_fails:
        with pytest.raises(subprocess.CalledProcessError):
            install_otel_dependencies.main()
        assert not validated
    else:
        install_otel_dependencies.main()
        assert validated == [['opentelemetry-instrumentation-example', 'opentelemetry-sdk']]

    assert commands == [
        [
            'uv',
            'pip',
            'install',
            '--python',
            sys.executable,
            '--upgrade-package',
            'opentelemetry-sdk',
            '--upgrade-package',
            'opentelemetry-exporter-otlp-proto-http',
            *requirements,
        ]
    ]


@pytest.mark.parametrize('workflow_name', ['main.yml', 'deps_test.yml'])
def test_ci_uses_shared_otel_setup(workflow_name: str) -> None:
    import yaml

    root = Path(__file__).parents[1]
    workflow = yaml.safe_load((root / '.github/workflows' / workflow_name).read_text())
    steps = workflow['jobs']['test']['steps']
    assert any(
        step.get('run') == "uv run --no-sync python scripts/install_otel_dependencies.py '${{ matrix.otel-version }}'"
        for step in steps
    )
    assert not any("uv pip install 'opentelemetry-sdk==" in step.get('run', '') for step in steps)


@pytest.mark.parametrize('workflow_name', ['main.yml', 'deps_test.yml'])
def test_ci_disables_automatic_snapshot_updates(workflow_name: str) -> None:
    import yaml

    root = Path(__file__).parents[1]
    workflow = yaml.safe_load((root / '.github/workflows' / workflow_name).read_text())
    assert workflow['env']['INLINE_SNAPSHOT_DEFAULT_FLAGS'] == 'disable'
