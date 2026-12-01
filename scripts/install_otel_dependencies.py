"""Install a matching OpenTelemetry SDK and contrib release family for CI."""

from __future__ import annotations

import argparse
import subprocess
import sys
import tomllib
from importlib import invalidate_caches, metadata
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


def otel_requirements(root: Path, sdk_version: str) -> list[str]:
    """Select core constraints and instrumentors that share contrib release versions."""
    sdk = tomllib.loads((root / 'logfire-sdk/pyproject.toml').read_text())
    project = tomllib.loads((root / 'pyproject.toml').read_text())
    core: list[str] = [
        requirement
        for requirement in sdk['project']['dependencies']
        if canonicalize_name(Requirement(requirement).name).startswith('opentelemetry-')
    ]
    declared: dict[str, str] = {
        canonicalize_name(Requirement(requirement).name): requirement
        for requirement in project['dependency-groups']['dev']
        if isinstance(requirement, str)
    }

    synchronized: set[str] = set()
    for distribution in metadata.distributions():
        name = canonicalize_name(distribution.metadata['Name'])
        if not name.startswith('opentelemetry-'):
            continue
        for dependency in distribution.requires or ():
            requirement = Requirement(dependency)
            if (
                canonicalize_name(requirement.name)
                in {'opentelemetry-instrumentation', 'opentelemetry-semantic-conventions'}
                and str(requirement.specifier) == f'=={distribution.version}'
                and (requirement.marker is None or requirement.marker.evaluate())
            ):
                synchronized.add(name)

    # Independently versioned integrations keep their existing SDK compatibility skips.
    # Resolve every package in the synchronized release family in one transaction,
    # retaining the repository's dependency bounds and optional-library minimums.
    return [
        *core,
        f'opentelemetry-sdk=={sdk_version}.*',
        f'opentelemetry-exporter-otlp-proto-http=={sdk_version}.*',
        *(declared.get(name, name) for name in sorted(synchronized)),
    ]


def check_otel_dependencies(packages: list[str]) -> None:
    """Reject incompatible OpenTelemetry dependencies in the selected release family."""
    for package in packages:
        distribution = metadata.distribution(package)
        for dependency in distribution.requires or ():
            requirement = Requirement(dependency)
            if not canonicalize_name(requirement.name).startswith('opentelemetry-'):
                continue
            if requirement.marker is not None and not requirement.marker.evaluate():
                continue
            installed_version = metadata.version(requirement.name)
            if installed_version not in requirement.specifier:
                raise RuntimeError(
                    f'{package} {distribution.version} requires {requirement}, '
                    f'but {requirement.name} {installed_version} is installed'
                )


def main() -> None:
    """Install and validate the SDK version selected by the CI matrix."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sdk_version', help='SDK major or minor version, for example 1 or 1.40')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    requirements = otel_requirements(root, args.sdk_version)
    subprocess.run(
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
        ],
        check=True,
    )
    # The current process may have cached distributions from before installation.
    invalidate_caches()
    check_otel_dependencies(sorted({Requirement(requirement).name for requirement in requirements}))


if __name__ == '__main__':
    main()
