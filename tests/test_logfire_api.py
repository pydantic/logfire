from __future__ import annotations

import asyncio
import importlib
import logging
import subprocess
import sys
import warnings
from collections.abc import Callable
from importlib.metadata import version as package_version
from pathlib import Path
from types import ModuleType
from typing import get_args
from unittest.mock import MagicMock

import pytest
from loguru import logger as loguru_logger
from opentelemetry.instrumentation.instrumentor import BaseInstrumentor
from pydantic import __version__ as pydantic_version

from logfire._internal.auto_trace.import_hook import LogfireFinder
from logfire._internal.utils import get_version
from logfire.experimental.feature_flags import FlagErrorCode, FlagEvaluationReason
from logfire.variables.abstract import RuleEvaluationReason, VariableProviderEvaluationState
from scripts.postprocess_generated_stubs import (
    postprocess_feature_flags_pyi,
    postprocess_init_pyi,
    postprocess_main_pyi,
    postprocess_variables_abstract_pyi,
)

pydantic_pre_2_5 = get_version(pydantic_version) < get_version('2.5.0')
pydantic_pre_2_11 = get_version(pydantic_version) < get_version('2.11.0')


@pytest.fixture(autouse=True)
def uninstrument_global_instrumentors():
    """Undo global instrumentation applied by calling every `instrument_*` method.

    `test_runtime`'s `with_logfire` variant really calls methods like
    `instrument_requests()`, which patch shared libraries via `BaseInstrumentor`
    singletons, and `instrument_mcp()`, which wraps methods of MCP session classes
    without any already-instrumented guard. Left in place, these poison tests that
    run later in the same process: `logfire.instrument_requests()` becomes a
    warning no-op bound to this test's long-gone configuration, and every MCP
    span gets nested in a duplicate span from the leaked wrapper.
    """
    # The attributes instrument_mcp patches, saved here and restored afterwards.
    # Only import MCP on Pydantic versions supported by the dev dependencies, as in test_runtime.
    mcp_patched = []
    if get_version(pydantic_version) >= get_version('2.12'):
        try:
            from mcp.client.session import ClientSession
            from mcp.server import Server

            BaseSession = importlib.import_module('mcp.shared.session').BaseSession
        except ImportError:
            pass
        else:
            mcp_patched = [
                (BaseSession, 'send_request'),
                (BaseSession, 'send_notification'),
                (ClientSession, '_received_notification'),
                (ClientSession, '_received_request'),
                (Server, '_handle_request'),
            ]
    saved = [(cls, name, getattr(cls, name)) for cls, name in mcp_patched]

    yield

    # install_auto_tracing() adds an import hook that would stay active for every
    # module imported later in this process; drop it. Only LogfireFinder is removed:
    # imports during the test add unrelated finders (e.g. six._SixMetaPathImporter)
    # that later imports still need.
    sys.meta_path[:] = [finder for finder in sys.meta_path if not isinstance(finder, LogfireFinder)]
    for cls, name, value in saved:
        setattr(cls, name, value)

    to_visit = [BaseInstrumentor]
    while to_visit:
        cls = to_visit.pop()
        to_visit.extend(cls.__subclasses__())
        # The singleton is stored on each subclass that has been instantiated.
        instance = cls.__dict__.get('_instance')
        if isinstance(instance, BaseInstrumentor) and instance.is_instrumented_by_opentelemetry:
            try:
                instance.uninstrument()
            except Exception:
                # Some instrumentors can't uninstrument what the test set up, e.g.
                # AwsLambdaInstrumentor given a MagicMock handler is marked instrumented
                # without the internal state uninstrument expects.
                pass


def logfire_dunder_all() -> set[str]:
    logfire = importlib.import_module('logfire')
    return set(logfire.__all__)


def import_logfire_api_without_logfire() -> ModuleType:
    logfire = sys.modules['logfire']
    try:
        sys.modules['logfire'] = None  # type: ignore
        sys.modules.pop('logfire_api', None)
        return importlib.import_module('logfire_api')
    finally:
        sys.modules['logfire'] = logfire


def import_logfire_api_with_logfire() -> ModuleType:
    logfire_api = importlib.import_module('logfire_api')
    return importlib.reload(logfire_api)


def test_postprocess_feature_flags_pyi_preserves_direct_constructor_inference() -> None:
    checked_in = (
        Path(__file__).parent.parent / 'logfire-api' / 'logfire_api' / 'experimental' / 'feature_flags.pyi'
    ).read_text()
    precise_alias = 'InferableFlagValue = bool | str | int | float | Enum | BaseModel\n'
    typed_constructor = 'def __init__(self: Flag[InferableFlagT], name: str, *, default: InferableFlagT,'
    generated_constructor = 'def __init__(self, name: str, *, default: InferableFlagT,'
    assert precise_alias in checked_in
    assert typed_constructor in checked_in
    generated = checked_in.replace(precise_alias, f'{precise_alias}InferableFlagValue = Any\n', 1).replace(
        typed_constructor, generated_constructor, 1
    )

    processed = postprocess_feature_flags_pyi(generated)

    assert processed == checked_in
    assert postprocess_feature_flags_pyi(processed) == processed


def test_postprocess_real_generated_stubs(tmp_path: Path) -> None:
    subprocess.run(
        [
            sys.executable,
            '-c',
            'from mypy.stubgen import main; main()',
            '-m',
            'logfire',
            '-m',
            'logfire.experimental.feature_flags',
            '--include-docstrings',
            '--no-analysis',
            '-o',
            str(tmp_path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    generated = postprocess_init_pyi((tmp_path / 'logfire' / '__init__.pyi').read_text())
    assert 'Incomplete' not in generated
    assert generated.count('DEFAULT_LOGFIRE_INSTANCE = Logfire()') == 1
    assert 'span = DEFAULT_LOGFIRE_INSTANCE.span' in generated
    flags = postprocess_feature_flags_pyi((tmp_path / 'logfire' / 'experimental' / 'feature_flags.pyi').read_text())
    assert 'def __init__(self: Flag[InferableFlagT],' in flags
    for name, alias in [('FlagEvaluationReason', FlagEvaluationReason), ('FlagErrorCode', FlagErrorCode)]:
        values = ', '.join(map(repr, get_args(alias)))
        assert f'{name} = Literal[{values}]' in flags


def test_postprocess_main_pyi_removes_only_an_unused_private_type_variable() -> None:
    declaration = "VariableT = TypeVar('VariableT', bound='_FlagEvaluationCore[Any]')\n"
    assert postprocess_main_pyi(declaration) == '\n'
    used = declaration + 'def register(value: VariableT) -> VariableT: ...\n'
    assert postprocess_main_pyi(used) == used


def test_postprocess_feature_flags_pyi_rejects_an_unknown_constructor() -> None:
    with pytest.raises(ValueError, match='generated Flag constructor signature changed'):
        postprocess_feature_flags_pyi(
            'InferableFlagValue = bool | str | int | float | Enum | BaseModel\nclass Flag: ...\n'
        )


def test_postprocess_feature_flags_pyi_rejects_missing_or_duplicate_aliases() -> None:
    with pytest.raises(ValueError, match='generated InferableFlagValue alias changed'):
        postprocess_feature_flags_pyi('class Flag: ...\n')

    checked_in = (
        Path(__file__).parent.parent / 'logfire-api' / 'logfire_api' / 'experimental' / 'feature_flags.pyi'
    ).read_text()
    with pytest.raises(ValueError, match='alias was emitted more than once'):
        postprocess_feature_flags_pyi(checked_in + 'InferableFlagValue = Any\n' * 2)


def test_postprocess_variables_abstract_pyi_preserves_literal_aliases() -> None:
    checked_in = (
        Path(__file__).parent.parent / 'logfire-api' / 'logfire_api' / 'variables' / 'abstract.pyi'
    ).read_text()
    generated = checked_in.replace('from typing import Literal, ', 'from typing import ', 1)
    for name, values in (
        ('VariableProviderEvaluationState', get_args(VariableProviderEvaluationState)),
        ('RuleEvaluationReason', get_args(RuleEvaluationReason)),
    ):
        runtime_alias = f'{name} = Literal[{", ".join(map(repr, values))}]'
        assert runtime_alias in checked_in
        generated = generated.replace(runtime_alias, f'{name}: Incomplete')

    processed = postprocess_variables_abstract_pyi(generated)

    assert processed == checked_in
    assert postprocess_variables_abstract_pyi(processed) == processed


@pytest.mark.parametrize('alias', ['VariableProviderEvaluationState', 'RuleEvaluationReason'])
@pytest.mark.parametrize('duplicate', [False, True])
def test_postprocess_variables_abstract_pyi_rejects_changed_aliases(alias: str, duplicate: bool) -> None:
    content = (Path(__file__).parent.parent / 'logfire-api' / 'logfire_api' / 'variables' / 'abstract.pyi').read_text()
    if duplicate:
        content += f'\n{alias}: Incomplete\n'
    else:
        content = content.replace(f'{alias} = Literal[', f'{alias} = tuple[')
    with pytest.raises(ValueError, match=f'The generated {alias} alias changed'):
        postprocess_variables_abstract_pyi(content)


def test_postprocess_init_pyi_rejects_incomplete_aliases_without_span() -> None:
    with pytest.raises(ValueError, match='The generated span alias changed'):
        postprocess_init_pyi('from _typeshed import Incomplete\nnew_alias: Incomplete\n')


@pytest.mark.parametrize(
    ['logfire_api_factory', 'module_name'],
    [
        pytest.param(import_logfire_api_without_logfire, 'logfire_api.', id='without_logfire'),
        pytest.param(import_logfire_api_with_logfire, 'logfire.', id='with_logfire'),
    ],
)
def test_runtime(logfire_api_factory: Callable[[], ModuleType], module_name: str) -> None:
    logfire__all__ = logfire_dunder_all()

    logfire_api = logfire_api_factory()
    assert logfire_api is not None

    for member in dir(logfire_api):
        if member.startswith('instrument_'):
            assert member in logfire__all__, member

    assert hasattr(logfire_api, 'Logfire')
    assert module_name in str(logfire_api.Logfire())
    logfire__all__.remove('Logfire')

    assert hasattr(logfire_api, 'configure')
    # inspect_arguments=False: f-string introspection has dedicated coverage elsewhere,
    # and `executing` can sporadically fail to match a node under a heavily loaded machine.
    configured = logfire_api.configure(send_to_logfire=False, console=False, inspect_arguments=False)
    assert configured is logfire_api.DEFAULT_LOGFIRE_INSTANCE
    local_configured = logfire_api.configure(local=True, send_to_logfire=False, console=False, inspect_arguments=False)
    assert isinstance(local_configured, logfire_api.Logfire)
    assert local_configured is not logfire_api.DEFAULT_LOGFIRE_INSTANCE
    logfire__all__.remove('configure')

    assert hasattr(logfire_api, 'VERSION')
    logfire__all__.remove('VERSION')

    assert hasattr(logfire_api, 'LevelName')
    logfire__all__.remove('LevelName')

    with logfire_api.span('test span') as span:
        assert isinstance(span, logfire_api.LogfireSpan)
        span.set_attribute('foo', 'bar')

        assert span.name == '' if module_name == 'logfire_api.' else 'test span'
        if module_name == 'logfire_api.':
            assert span.attributes == {}
            assert span.context is None
            assert span.start_time is None
            assert span.instrumentation_scope is None
        assert span.events == ()
        assert span.links == ()
        assert span.resource.attributes
        assert span.parent is None
        assert span.end_time is None

    logfire__all__.remove('LogfireSpan')
    logfire__all__.remove('span')

    assert hasattr(logfire_api, 'log')
    logfire_api.log('info', 'test log')
    logfire__all__.remove('log')

    for log_method in ['trace', 'debug', 'info', 'notice', 'warn', 'warning', 'error', 'exception', 'fatal']:
        assert hasattr(logfire_api, log_method)
        getattr(logfire_api, log_method)('test log')
        logfire__all__.remove(log_method)

    assert logfire_api.metric_counter('test_logfire_api.counter', unit='1').add(1) is None
    assert logfire_api.metric_histogram('test_logfire_api.histogram', unit='ms').record(1) is None
    assert logfire_api.metric_up_down_counter('test_logfire_api.up_down_counter').add(-1) is None
    assert logfire_api.metric_gauge('test_logfire_api.gauge').set(1) is None
    for metric_method in ['metric_counter_callback', 'metric_gauge_callback', 'metric_up_down_counter_callback']:
        assert getattr(logfire_api, metric_method)(f'test_logfire_api.{metric_method}', callbacks=[]) is None
    for metric_method in [
        'metric_counter',
        'metric_histogram',
        'metric_up_down_counter',
        'metric_gauge',
        'metric_counter_callback',
        'metric_gauge_callback',
        'metric_up_down_counter_callback',
    ]:
        logfire__all__.remove(metric_method)

    assert hasattr(logfire_api, 'with_settings')
    assert isinstance(logfire_api.with_settings(), logfire_api.Logfire)
    logfire__all__.remove('with_settings')

    assert hasattr(logfire_api, 'with_tags')
    logfire_api.with_tags('test tag')
    logfire__all__.remove('with_tags')

    assert hasattr(logfire_api, 'force_flush')
    assert logfire_api.force_flush() is True
    logfire__all__.remove('force_flush')

    assert hasattr(logfire_api, 'no_auto_trace')
    logfire_api.no_auto_trace(lambda: None)  # pragma: no branch
    logfire__all__.remove('no_auto_trace')

    assert hasattr(logfire_api, 'add_non_user_code_prefix')
    logfire_api.add_non_user_code_prefix('/foo/bar')
    logfire__all__.remove('add_non_user_code_prefix')

    assert hasattr(logfire_api, 'suppress_instrumentation')
    with logfire_api.suppress_instrumentation():
        ...
    logfire__all__.remove('suppress_instrumentation')

    assert hasattr(logfire_api, 'suppress_scopes')
    logfire_api.suppress_scopes()
    logfire__all__.remove('suppress_scopes')

    assert hasattr(logfire_api, 'ConsoleOptions')
    logfire_api.ConsoleOptions(colors='auto')
    logfire__all__.remove('ConsoleOptions')

    # Variables APIs are intentionally not in logfire-api — users of variables should use the full SDK
    for name in [
        'var',
        'template_var',
        'variables',
        'variables_get',
        'variables_push',
        'variables_push_types',
        'variables_validate',
        'variables_push_config',
        'variables_pull_config',
        'variables_build_config',
        'VariablesOptions',
        'LocalVariablesOptions',
    ]:
        logfire__all__.discard(name)

    assert hasattr(logfire_api, 'PydanticPlugin')
    logfire_api.PydanticPlugin()
    logfire__all__.remove('PydanticPlugin')

    assert hasattr(logfire_api, 'ScrubMatch')
    logfire_api.ScrubMatch(path='test', value='test', pattern_match='test')
    logfire__all__.remove('ScrubMatch')

    assert hasattr(logfire_api, 'log_slow_async_callbacks')
    # NOTE: We don't call the log_slow_async_callbacks, to not give side effect to the test suite.
    logfire__all__.remove('log_slow_async_callbacks')

    assert hasattr(logfire_api, 'install_auto_tracing')
    logfire_api.install_auto_tracing(modules=['all'], min_duration=0)
    logfire__all__.remove('install_auto_tracing')

    assert hasattr(logfire_api, 'instrument')

    @logfire_api.instrument()
    def func() -> None: ...

    func()

    if module_name == 'logfire_api.':

        @logfire_api.instrument
        def bare_instrumented() -> str:
            return 'ok'

        assert bare_instrumented() == 'ok'
        assert bare_instrumented.__name__ == 'bare_instrumented'

    logfire__all__.remove('instrument')

    assert hasattr(logfire_api, 'instrument_aws_lambda'), 'instrument_aws_lambda'
    logfire_api.instrument_aws_lambda(lambda_handler=MagicMock())
    logfire__all__.remove('instrument_aws_lambda')

    assert hasattr(logfire_api, 'instrument_asgi'), 'instrument_asgi'
    assert getattr(logfire_api, 'instrument_asgi')(app=MagicMock()) is not None
    logfire__all__.remove('instrument_asgi')

    assert hasattr(logfire_api, 'instrument_wsgi'), 'instrument_wsgi'
    assert getattr(logfire_api, 'instrument_wsgi')(app=MagicMock()) is not None
    logfire__all__.remove('instrument_wsgi')

    for member in [m for m in ('instrument_flask', 'instrument_starlette')]:
        assert hasattr(logfire_api, member), member
        getattr(logfire_api, member)(app=MagicMock())
        logfire__all__.remove(member)

    assert hasattr(logfire_api, 'instrument_litestar')
    if module_name == 'logfire_api.':
        app = MagicMock()
        assert logfire_api.instrument_litestar(app) is app
    logfire__all__.remove('instrument_litestar')

    assert hasattr(logfire_api, 'instrument_fastapi')
    if get_version(pydantic_version) >= get_version('2.7.0'):
        logfire_api.instrument_fastapi(app=MagicMock())
    logfire__all__.remove('instrument_fastapi')

    for member in [m for m in ('instrument_openai', 'instrument_anthropic', 'instrument_print')]:
        assert hasattr(logfire_api, member), member
        with getattr(logfire_api, member)():
            ...
        logfire__all__.remove(member)

    assert hasattr(logfire_api, 'instrument_openai_agents')
    # openai-agents 0.20 requires pydantic >=2.12.2.
    if get_version(pydantic_version) >= get_version('2.12.2'):
        logfire_api.instrument_openai_agents()
    logfire__all__.remove('instrument_openai_agents')

    assert hasattr(logfire_api, 'instrument_pydantic_ai')
    # pydantic-ai-slim 2.54 requires pydantic >=2.12.
    if get_version(pydantic_version) >= get_version('2.12.0'):
        logfire_api.instrument_pydantic_ai()
    if module_name == 'logfire_api.':
        model = MagicMock()
        assert logfire_api.instrument_pydantic_ai(model) is model
    logfire__all__.remove('instrument_pydantic_ai')

    assert hasattr(logfire_api, 'instrument_mcp')
    if get_version(pydantic_version) >= get_version('2.12.0'):
        with warnings.catch_warnings():
            # MCP 2 is already instrumented; this test only checks that the API is callable.
            warnings.filterwarnings(
                'ignore', message=r'`logfire\.instrument_mcp\(\)` is unnecessary', category=UserWarning
            )
            logfire_api.instrument_mcp()
    logfire__all__.remove('instrument_mcp')

    assert hasattr(logfire_api, 'instrument_claude_agent_sdk')
    # The Claude SDK imports MCP, whose installed version requires pydantic >=2.12.
    if get_version(pydantic_version) >= get_version('2.12.0'):
        logfire_api.instrument_claude_agent_sdk()
    logfire__all__.remove('instrument_claude_agent_sdk')

    assert hasattr(logfire_api, 'instrument_google_genai')
    if get_version(pydantic_version) >= get_version('2.12.5') and get_version(
        package_version('opentelemetry-sdk')
    ) >= get_version('1.43.0'):
        logfire_api.instrument_google_genai()
    logfire__all__.remove('instrument_google_genai')

    assert hasattr(logfire_api, 'instrument_litellm')
    if not pydantic_pre_2_11:
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', category=DeprecationWarning)
            try:
                importlib.import_module('litellm')
            except AttributeError:  # pragma: no cover  # TODO figure this out
                pass
            else:
                logfire_api.instrument_litellm()
    logfire__all__.remove('instrument_litellm')

    assert hasattr(logfire_api, 'instrument_dspy')
    if not pydantic_pre_2_11:
        # DSPy emits deprecation warnings while being instrumented; pytest treats warnings as errors.
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', category=DeprecationWarning)
            try:
                importlib.import_module('openinference.instrumentation.dspy')
            except ImportError:
                pass
            else:
                logfire_api.instrument_dspy()
    logfire__all__.remove('instrument_dspy')

    assert hasattr(logfire_api, 'agent_sandboxes')
    if module_name == 'logfire_api.':
        with pytest.raises(RuntimeError, match=r'requires the `logfire` package'):
            logfire_api.agent_sandboxes()
    logfire__all__.remove('agent_sandboxes')

    for member in ('instrument_sqlite3', 'instrument_mysql'):
        assert hasattr(logfire_api, member), member
        if module_name == 'logfire_api.':
            conn = MagicMock()
            assert getattr(logfire_api, member)(conn) is conn
            assert getattr(logfire_api, member)(conn=conn) is conn
        assert getattr(logfire_api, member)() is None
        logfire__all__.remove(member)

    for member in [m for m in logfire__all__ if m.startswith('instrument_')]:
        assert hasattr(logfire_api, member), member
        if member == 'instrument_monty' and module_name == 'logfire.':
            # Monty's native instrumentation is process-global and one-shot.
            pass
        elif not (pydantic_pre_2_5 and member == 'instrument_pydantic'):
            # skip pydantic instrumentation (which uses the plugin) for versions prior to v2.5
            getattr(logfire_api, member)()
        # just remove the member unconditionally to pass future asserts
        logfire__all__.remove(member)

    assert hasattr(logfire_api, 'shutdown')
    assert logfire_api.shutdown() is True
    logfire__all__.remove('shutdown')

    assert hasattr(logfire_api, 'AutoTraceModule')
    logfire_api.AutoTraceModule(name='test', filename='test')
    logfire__all__.remove('AutoTraceModule')

    assert hasattr(logfire_api, 'LogfireLoggingHandler')
    logging_handler = logfire_api.LogfireLoggingHandler()
    assert isinstance(logging_handler, logging.Handler)
    stdlib_logger = logging.getLogger('test_logfire_api')
    stdlib_logger.addHandler(logging_handler)
    try:
        stdlib_logger.warning('stdlib logging message')
    finally:
        stdlib_logger.removeHandler(logging_handler)
    logfire__all__.remove('LogfireLoggingHandler')

    assert hasattr(logfire_api, 'loguru_handler')
    logfire_api.loguru_handler()
    handler_id = loguru_logger.add(**logfire_api.loguru_handler(console_log=False))
    try:
        loguru_logger.info('loguru message')
    finally:
        loguru_logger.remove(handler_id)
    logfire__all__.remove('loguru_handler')

    assert hasattr(logfire_api, 'StructlogProcessor')
    event_dict = {'event': 'structlog message', 'level': 'info'}
    assert logfire_api.StructlogProcessor()(None, 'info', event_dict) is event_dict
    logfire__all__.remove('StructlogProcessor')

    assert hasattr(logfire_api, 'SamplingOptions')
    logfire_api.SamplingOptions()
    logfire__all__.remove('SamplingOptions')

    assert hasattr(logfire_api, 'CodeSource')
    logfire_api.CodeSource(repository='https://github.com/pydantic/logfire', revision='main', root_path='test')
    logfire__all__.remove('CodeSource')

    assert hasattr(logfire_api, 'ScrubbingOptions')
    logfire_api.ScrubbingOptions()
    logfire__all__.remove('ScrubbingOptions')

    assert hasattr(logfire_api, 'AdvancedOptions')
    logfire_api.AdvancedOptions()
    logfire__all__.remove('AdvancedOptions')

    assert hasattr(logfire_api, 'MetricsOptions')
    logfire_api.MetricsOptions()
    logfire__all__.remove('MetricsOptions')

    assert hasattr(logfire_api, 'logfire_info')
    logfire_api.logfire_info()
    logfire__all__.remove('logfire_info')

    assert hasattr(logfire_api, 'get_baggage')
    logfire_api.get_baggage()
    logfire__all__.remove('get_baggage')

    assert hasattr(logfire_api, 'set_baggage')
    with logfire_api.set_baggage(a='1'):
        pass
    logfire__all__.remove('set_baggage')

    assert hasattr(logfire_api, 'get_context')
    logfire_api.get_context()
    logfire__all__.remove('get_context')

    assert hasattr(logfire_api, 'attach_context')
    with logfire_api.attach_context({'traceparent': '00-d1b9e555b056907ee20b0daebf62282c-7dcd821387246e1c-01'}):
        pass
    logfire__all__.remove('attach_context')

    assert hasattr(logfire_api, 'url_from_eval')
    logfire_api.url_from_eval(MagicMock(trace_id='abc', span_id='def'))
    logfire__all__.remove('url_from_eval')

    assert hasattr(logfire_api, 'forward_export_request')
    logfire_api.forward_export_request(path='/invalid', headers={}, body=b'')
    logfire__all__.remove('forward_export_request')

    assert hasattr(logfire_api, 'forward_export_request_starlette')
    request = MagicMock(method='GET', headers={})
    asyncio.run(logfire_api.forward_export_request_starlette(request))
    logfire__all__.remove('forward_export_request_starlette')

    # If it's not empty, it means that some of the __all__ members are not tested.
    assert logfire__all__ == set(), logfire__all__


def test_match_version_on_pyproject() -> None:
    import tomllib

    logfire_pyproject = (Path(__file__).parent.parent / 'logfire-sdk' / 'pyproject.toml').read_text()
    logfire_api_pyproject = (Path(__file__).parent.parent / 'logfire-api' / 'pyproject.toml').read_text()

    logfire_pyproject_content = tomllib.loads(logfire_pyproject)
    logfire_api_pyproject_content = tomllib.loads(logfire_api_pyproject)

    assert logfire_pyproject_content['project']['version'] == logfire_api_pyproject_content['project']['version']


def test_postprocess_generated_stubs() -> None:  # pragma: no cover
    """Prove the checked-in generated stubs have already been post-processed."""
    api_dir = Path(__file__).parent.parent / 'logfire-api' / 'logfire_api'
    init_pyi_path = api_dir / '__init__.pyi'
    init_pyi = init_pyi_path.read_text()
    feature_flags_pyi_path = api_dir / 'experimental' / 'feature_flags.pyi'
    feature_flags_pyi = feature_flags_pyi_path.read_text()
    variables_abstract_pyi_path = api_dir / 'variables' / 'abstract.pyi'
    variables_abstract_pyi = variables_abstract_pyi_path.read_text()

    assert postprocess_init_pyi(init_pyi) == init_pyi
    assert postprocess_feature_flags_pyi(feature_flags_pyi) == feature_flags_pyi
    assert postprocess_variables_abstract_pyi(variables_abstract_pyi) == variables_abstract_pyi
