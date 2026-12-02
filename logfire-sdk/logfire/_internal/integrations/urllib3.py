from __future__ import annotations

from typing import Any

from ..utils import get_version, handle_internal_errors

_MINIMUM_VERSION = '0.61b0'
_INSTALL_INSTRUCTIONS = "\nYou can install a compatible version with:\n    pip install -U 'logfire[urllib3]'"


def instrument_urllib3(**kwargs: Any) -> None:
    """Instrument urllib3 using the supplied Logfire providers and upstream options."""
    try:
        from opentelemetry.instrumentation.urllib3 import URLLib3Instrumentor
        from opentelemetry.instrumentation.urllib3.version import __version__
    except ModuleNotFoundError as exc:
        if exc.name != 'opentelemetry.instrumentation.urllib3':
            raise
        raise RuntimeError(
            '`logfire.instrument_urllib3()` requires the `opentelemetry-instrumentation-urllib3` package.'
            + _INSTALL_INSTRUCTIONS
        ) from exc

    if get_version(__version__) < get_version(_MINIMUM_VERSION):
        raise RuntimeError(
            f'`logfire.instrument_urllib3()` requires `opentelemetry-instrumentation-urllib3 >= {_MINIMUM_VERSION}`.'
            + _INSTALL_INSTRUCTIONS
        )

    from opentelemetry.util.http import redact_url, remove_url_credentials

    url_filter = kwargs.pop('url_filter', None)

    def redact_url_credentials(url: str) -> str:
        if url_filter is None:
            return remove_url_credentials(url)

        filtered_url = redact_url(url)
        with handle_internal_errors:
            candidate = url_filter(url)
            if not isinstance(candidate, str):
                raise TypeError('url_filter must return a string')
            filtered_url = candidate
        return remove_url_credentials(filtered_url)

    for name in ('request_hook', 'response_hook'):
        hook = kwargs.get(name)
        if callable(hook):
            kwargs[name] = handle_internal_errors(hook)

    URLLib3Instrumentor().instrument(url_filter=redact_url_credentials, **kwargs)
