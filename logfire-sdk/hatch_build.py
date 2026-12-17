"""Build hooks for the migration-safe SDK wheel layout."""

from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class CustomBuildHook(BuildHookInterface):
    """Keep the SDK importable across upgrades from the monolithic Logfire package."""

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        """Include the migration fallback only in standard wheels."""
        if self.target_name == 'wheel' and version == 'standard':
            # Pip installs dependencies before their dependants. During a monolithic -> split upgrade,
            # uninstalling the old `logfire` distribution therefore deletes the top-level
            # files already installed by `logfire-sdk`. Keep a private fallback copy on the
            # import path so the SDK survives that uninstall; the normal copy remains for
            # fresh installs, static analysis, and runtimes such as Pyodide that ignore .pth.
            build_data['force_include'].update(
                {'logfire': '_logfire_sdk/logfire', 'logfire_sdk.pth': 'logfire_sdk.pth'}
            )
