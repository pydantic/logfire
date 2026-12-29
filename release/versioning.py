"""Helpers for keeping the released distributions on one version."""

import re
import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


def replace_project_version(content: str, path: Path, new_version: str) -> str:
    """Return TOML with its single PEP 621 project version replaced."""
    lines = content.splitlines(keepends=True)
    try:
        project_start = next(index for index, line in enumerate(lines) if line.strip() == '[project]') + 1
    except StopIteration:
        raise ValueError(f'Could not find one project version in {path}') from None
    project_end = next(
        (index for index in range(project_start, len(lines)) if lines[index].lstrip().startswith('[')),
        len(lines),
    )
    version_lines = [index for index in range(project_start, project_end) if re.match(r'^\s*version\s*=', lines[index])]
    if len(version_lines) != 1:
        raise ValueError(f'Could not find one project version in {path}')
    version_line = version_lines[0]
    lines[version_line], count = re.subn(
        r"""^(\s*version\s*=\s*)(["'])([^"']+)\2""",
        lambda m: f'{m[1]}{m[2]}{new_version}{m[2]}',
        lines[version_line],
        count=1,
    )
    if count != 1:
        raise ValueError(f'Could not find one project version in {path}')
    return ''.join(lines)


def update_project_version(pyproject_file: str | Path, new_version: str) -> None:
    """Update the single PEP 621 project version in a `pyproject.toml`."""
    path = Path(pyproject_file)
    updated = replace_project_version(path.read_text(), path, new_version)
    path.write_text(updated)


def update_meta_version(pyproject_file: str | Path, new_version: str) -> None:
    """Update the meta-package version and every exact SDK dependency."""
    path = Path(pyproject_file)
    content = replace_project_version(path.read_text(), path, new_version)
    expected = tomllib.loads(content)
    project = expected['project']
    groups = [project.get('dependencies', []), *project.get('optional-dependencies', {}).values()]
    replacements: dict[str, str] = {}
    for group in groups:
        for index, raw in enumerate(group):
            requirement = Requirement(raw)
            if canonicalize_name(requirement.name) != 'logfire-sdk':
                continue
            # Keep whitespace, extras and environment markers exactly as written.
            pin = re.fullmatch(r'([^;=]+==\s*)([^;\s]+)(\s*(?:;.*)?)', raw)
            spec = next(iter(requirement.specifier), None)
            if not pin or not spec or spec.operator != '==' or spec.version != pin[2] or '*' in spec.version:
                raise ValueError(f'Expected an exact logfire-sdk dependency in {path}')
            group[index] = replacements[raw] = f'{pin[1]}{new_version}{pin[3]}'

    if not replacements:
        raise ValueError(f'Could not find an exact logfire-sdk dependency in {path}')

    # Preserve TOML formatting, and refuse to write if an escaped string was
    # missed or a matching string outside the dependency lists also changed.
    updated = content
    for old, new in replacements.items():
        for quote in ('"', "'"):
            updated = updated.replace(f'{quote}{old}{quote}', f'{quote}{new}{quote}')
    if tomllib.loads(updated) != expected:
        raise ValueError(f'Could not safely update every logfire-sdk dependency in {path}')
    path.write_text(updated)
