"""Tests for multi-distribution release version updates."""

from collections.abc import Callable
from pathlib import Path

import pytest

from release.versioning import update_meta_version, update_project_version


def test_update_project_version_only_changes_project_version(tmp_path: Path) -> None:
    """Do not rewrite unrelated version-like settings."""
    pyproject = tmp_path / 'pyproject.toml'
    pyproject.write_text('[tool.example]\nversion = "unchanged"\n[project]\nversion = "1.0.0"\n')

    update_project_version(pyproject, '2.0.0b1')

    assert pyproject.read_text() == '[tool.example]\nversion = "unchanged"\n[project]\nversion = "2.0.0b1"\n'


def test_update_meta_version_updates_base_and_extra_sdk_pins(tmp_path: Path) -> None:
    """Keep every forwarded SDK extra on the meta-package's release version."""
    pyproject = tmp_path / 'pyproject.toml'
    pyproject.write_text(
        '[project]\n'
        'version = "1.0.0"\n'
        'dependencies = ["logfire-sdk==1.0.0", "logfire-cli>=0.1.7"]\n'
        '[project.optional-dependencies]\n'
        'fastapi = ["logfire-sdk[fastapi]==1.0.0; python_version >= \'3.10\'"]\n'
    )

    update_meta_version(pyproject, '2.0.0b1')

    assert pyproject.read_text() == (
        '[project]\n'
        'version = "2.0.0b1"\n'
        'dependencies = ["logfire-sdk==2.0.0b1", "logfire-cli>=0.1.7"]\n'
        '[project.optional-dependencies]\n'
        'fastapi = ["logfire-sdk[fastapi]==2.0.0b1; python_version >= \'3.10\'"]\n'
    )


def test_update_meta_version_with_single_quoted_toml_strings(tmp_path: Path) -> None:
    """Stop the version rewrite at the closing quote of a TOML literal string."""
    pyproject = tmp_path / 'pyproject.toml'
    pyproject.write_text(
        "[project]\nversion = \"6.0.1\"\ndependencies = ['logfire-sdk==6.0.1', 'logfire-cli>=0.1.20']\n"
    )

    update_meta_version(pyproject, '6.0.2')

    assert pyproject.read_text() == (
        "[project]\nversion = \"6.0.2\"\ndependencies = ['logfire-sdk==6.0.2', 'logfire-cli>=0.1.20']\n"
    )


@pytest.mark.parametrize('updater', [update_project_version, update_meta_version])
def test_version_updaters_fail_when_required_metadata_is_missing(
    tmp_path: Path, updater: Callable[[str | Path, str], None]
) -> None:
    """Fail release preparation rather than silently publishing mismatched versions."""
    pyproject = tmp_path / 'pyproject.toml'
    pyproject.write_text('[project]\nname = "example"\n')

    with pytest.raises(ValueError, match='project version'):
        updater(pyproject, '2.0.0')


def test_update_meta_version_requires_an_sdk_dependency(tmp_path: Path) -> None:
    """Fail rather than release a meta-package detached from the SDK."""
    pyproject = tmp_path / 'pyproject.toml'
    pyproject.write_text('[project]\nversion = "1.0.0"\ndependencies = ["logfire-cli>=0.1.7"]\n')

    with pytest.raises(ValueError, match='exact logfire-sdk dependency'):
        update_meta_version(pyproject, '2.0.0')
    assert 'version = "1.0.0"' in pyproject.read_text()


def test_update_meta_version_ignores_similarly_named_dependencies(tmp_path: Path) -> None:
    pyproject = tmp_path / 'pyproject.toml'
    original = '[project]\nversion = "1.0.0"\ndependencies = ["other-logfire-sdk==1.0.0"]\n'
    pyproject.write_text(original)

    with pytest.raises(ValueError, match='exact logfire-sdk dependency'):
        update_meta_version(pyproject, '2.0.0')

    assert pyproject.read_text() == original


def test_update_meta_version_keeps_mixed_pins_in_sync(tmp_path: Path) -> None:
    pyproject = tmp_path / 'pyproject.toml'
    original = (
        "[project]\nversion = '1.0.0' # current release\n"
        'dependencies = ["logfire-sdk==1.0.0", "other-logfire-sdk==3.0.0"]\n'
        '[project.optional-dependencies]\n'
        'web = [\'Logfire_SDK [fastapi] == 1.0.0; python_version >= "3.11"\']\n'
    )
    pyproject.write_text(original)
    update_meta_version(pyproject, '2.0.0rc1')
    assert pyproject.read_text() == original.replace('1.0.0', '2.0.0rc1')


@pytest.mark.parametrize('pin', ['logfire-sdk>=1.0.0', 'logfire-sdk==1.0.*', 'logfire-sdk (==1.0.0)'])
def test_update_meta_version_refuses_partial_updates(tmp_path: Path, pin: str) -> None:
    pyproject = tmp_path / 'pyproject.toml'
    original = f'[project]\nversion = "1.0.0"\ndependencies = ["logfire-sdk==1.0.0", "{pin}"]\n'
    pyproject.write_text(original)

    with pytest.raises(ValueError, match='logfire-sdk'):
        update_meta_version(pyproject, '2.0.0')

    assert pyproject.read_text() == original


@pytest.mark.parametrize('other', ['# "logfire-sdk==1.0.0"', '[tool.example]\nlabel = "logfire-sdk==1.0.0"'])
def test_non_dependencies_cannot_satisfy_the_sdk_pin_check(tmp_path: Path, other: str) -> None:
    pyproject = tmp_path / 'pyproject.toml'
    original = f'[project]\nversion = "1.0.0"\ndependencies = []\n{other}\n'
    pyproject.write_text(original)

    with pytest.raises(ValueError, match='exact logfire-sdk dependency'):
        update_meta_version(pyproject, '2.0.0')

    assert pyproject.read_text() == original


def test_meta_version_fails_closed_on_ambiguous_replacement(tmp_path: Path) -> None:
    pyproject = tmp_path / 'pyproject.toml'
    original = (
        '[project]\nversion = "1.0.0"\ndependencies = ["logfire-sdk==1.0.0"]\n'
        '[tool.example]\nlabel = "logfire-sdk==1.0.0"\n'
    )
    pyproject.write_text(original)
    with pytest.raises(ValueError, match='safely update'):
        update_meta_version(pyproject, '2.0.0')

    assert pyproject.read_text() == original
