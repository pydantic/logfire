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

    url_filter = kwargs.get('url_filter')
    if url_filter is not None and not callable(url_filter):
        raise TypeError('url_filter must be callable')
    if callable(url_filter):

        def safe_url_filter(url: str) -> str:
            filtered_url = url
            with handle_internal_errors:
                candidate = url_filter(url)
                if not isinstance(candidate, str):
                    raise TypeError('url_filter must return a string')
                filtered_url = candidate
            return filtered_url

        kwargs['url_filter'] = safe_url_filter

    for name in ('request_hook', 'response_hook'):
        hook = kwargs.get(name)
        if callable(hook):
            kwargs[name] = handle_internal_errors(hook)

    URLLib3Instrumentor().instrument(**kwargs)
