"""Tests for Tachyon collapsed-stack output -> OTLP profiles export request.

Fixture `tachyon_demo.collapsed` is real output from the Python 3.15
`python -m profiling.sampling run --collapsed -r 2khz` profiler.
"""

from __future__ import annotations

import ctypes
import gc
import gzip
import os
import subprocess
import sys
import threading
import time
import weakref
from email.message import Message
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Queue
from typing import Any, Literal, TypedDict
from unittest.mock import patch

import pytest
import requests_mock
from inline_snapshot import snapshot
from opentelemetry.proto.collector.profiles.v1development.profiles_service_pb2 import (
    ExportProfilesServiceRequest,
)
from opentelemetry.proto.profiles.v1development import profiles_pb2

import logfire
from logfire._internal.config import GLOBAL_CONFIG, LogfireConfig, shutdown_profilers
from logfire._internal.integrations.executors import serialize_config
from logfire._internal.profiling.collapsed import parse_collapsed
from logfire._internal.profiling.exporter import ProfilesExporter
from logfire._internal.profiling.otlp import (
    MIN_PROTO_VERSION,
    build_export_request,
    profiles_proto_is_current,
    resource_from_attributes,
)
from logfire._internal.profiling.supervisor import (
    ProfilingSupervisor,
    _allow_ptrace_by,  # pyright: ignore[reportPrivateUsage]
    profiler_available,
)
from logfire._internal.utils import is_instrumentation_suppressed
from logfire.exceptions import LogfireProfilingWarning

FIXTURE = Path(__file__).parent / 'profiling_fixtures' / 'tachyon_demo.collapsed'
PROFILE_ID = b'\x11' * 16

# The OTLP profiles schema was renumbered and reshaped in proto v1.10.0, first packaged in
# opentelemetry-proto 1.43.0. Older bindings can't express what we build, so those tests are skipped
# on the CI job that pins an older OpenTelemetry.
requires_current_proto = pytest.mark.skipif(
    not profiles_proto_is_current(), reason=f'needs opentelemetry-proto >= {MIN_PROTO_VERSION}'
)


def _resolve_sample(request: ExportProfilesServiceRequest, sample: profiles_pb2.Sample) -> list[str]:
    """Resolve a sample's stack back to readable `file:func:line`, leaf-first."""
    d = request.dictionary
    out: list[str] = []
    for location_index in d.stack_table[sample.stack_index].location_indices:
        line = d.location_table[location_index].lines[0]
        function = d.function_table[line.function_index]
        filename = d.string_table[function.filename_strindex]
        name = d.string_table[function.name_strindex]
        out.append(f'{filename}:{name}:{line.line}')
    return out


def test_parse_collapsed():
    stacks = list(parse_collapsed(FIXTURE.read_text()))

    assert len(stacks) == snapshot(21)
    assert sum(stack.count for stack in stacks) == snapshot(955)
    # Every line in this fixture is the same single thread.
    assert {stack.thread_id for stack in stacks} == snapshot({57922729})

    # Aggregate samples by innermost (leaf) frame -> a hotspot table.
    by_leaf: dict[tuple[str, int], int] = {}
    for stack in stacks:
        leaf = stack.frames[0]
        key = (leaf.function, leaf.lineno)
        by_leaf[key] = by_leaf.get(key, 0) + stack.count
    assert sorted(by_leaf.items(), key=lambda kv: -kv[1]) == snapshot(
        [(('busy', 7), 632), (('fib', 3), 231), (('busy', 6), 82), (('fib', 2), 10)]
    )


@requires_current_proto
def test_build_export_request():
    request = build_export_request(
        parse_collapsed(FIXTURE.read_text()),
        scope_version='0.spike',
        profile_id=PROFILE_ID,
    )
    d = request.dictionary

    # One Resource -> one Scope -> one Profile.
    [resource_profiles] = request.resource_profiles
    [scope_profiles] = resource_profiles.scope_profiles
    [profile] = scope_profiles.profiles
    assert scope_profiles.scope.name == snapshot('logfire.profiling')

    # Shared dictionary tables, all deduplicated.
    assert (
        len(d.string_table),
        len(d.function_table),
        len(d.location_table),
        len(d.stack_table),
        len(d.attribute_table),
    ) == snapshot((12, 7, 10, 22, 2))

    # Index 0 of every table is the zero value that marks 'not set'.
    assert (d.string_table[0], d.mapping_table[0], d.function_table[0], d.stack_table[0]) == (
        '',
        profiles_pb2.Mapping(),
        profiles_pb2.Function(),
        profiles_pb2.Stack(),
    )
    assert (d.location_table[0], d.attribute_table[0], d.link_table[0]) == (
        profiles_pb2.Location(),
        profiles_pb2.KeyValueAndUnit(),
        profiles_pb2.Link(),
    )

    # The single attribute interned across every sample.
    assert d.string_table[d.attribute_table[1].key_strindex] == snapshot('thread.id')
    assert d.attribute_table[1].value.int_value == snapshot(57922729)

    # sample_type resolves through the string table.
    assert (
        d.string_table[profile.sample_type.type_strindex],
        d.string_table[profile.sample_type.unit_strindex],
    ) == snapshot(('samples', 'count'))

    # The hottest sample, resolved leaf-first.
    hottest = max(profile.samples, key=lambda s: s.values[0])
    assert hottest.values[0] == snapshot(632)
    assert _resolve_sample(request, hottest) == snapshot(
        [
            'prof_demo.py:busy:7',
            'prof_demo.py:main:12',
            'prof_demo.py:<module>:13',
            '<frozen runpy>:_run_code:87',
            '<frozen runpy>:_run_module_as_main:196',
        ]
    )


@requires_current_proto
def test_export_request_round_trips():
    request = build_export_request(parse_collapsed(FIXTURE.read_text()), profile_id=PROFILE_ID)
    reparsed = ExportProfilesServiceRequest()
    reparsed.ParseFromString(request.SerializeToString())
    assert reparsed == request


class _Call(TypedDict):
    url: str
    data: bytes
    headers: dict[str, str]
    timeout: float


class _FakeResponse:
    def __init__(self, status_code: int, text: str = '') -> None:
        self.status_code = status_code
        self.text = text


class _FakeSession:
    def __init__(self, response: _FakeResponse | Exception) -> None:
        self._response = response
        self.calls: list[_Call] = []

    def post(self, url: str, *, data: bytes, headers: dict[str, str], timeout: float) -> _FakeResponse:
        assert is_instrumentation_suppressed()
        self.calls.append({'url': url, 'data': data, 'headers': headers, 'timeout': timeout})
        if isinstance(self._response, Exception):
            raise self._response
        return self._response


@requires_current_proto
def test_exporter_posts_gzipped_protobuf():
    request = build_export_request(parse_collapsed(FIXTURE.read_text()), profile_id=PROFILE_ID)
    session = _FakeSession(_FakeResponse(200))
    exporter = ProfilesExporter(session, 'https://logfire.example/v1development/profiles')

    assert exporter.export(request) is True
    assert not is_instrumentation_suppressed()
    [call] = session.calls
    assert call['headers'] == snapshot({'Content-Type': 'application/x-protobuf', 'Content-Encoding': 'gzip'})
    # The posted body is gzipped and decodes back to the same request.
    reparsed = ExportProfilesServiceRequest()
    reparsed.ParseFromString(gzip.decompress(call['data']))
    assert reparsed == request


@requires_current_proto
def test_exporter_fails_soft_on_rejection():
    request = build_export_request(parse_collapsed(FIXTURE.read_text()), profile_id=PROFILE_ID)
    exporter = ProfilesExporter(
        _FakeSession(_FakeResponse(503, 'overloaded')), 'https://logfire.example/v1development/profiles'
    )
    with pytest.warns(LogfireProfilingWarning, match='profile export rejected'):
        assert exporter.export(request) is False


ENDPOINT = 'https://logfire.example/v1development/profiles'


def _enable_profiler(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pretend the profiler and the current profiles bindings are both available."""
    monkeypatch.setattr('logfire._internal.profiling.supervisor.profiler_available', lambda: True)
    monkeypatch.setattr('logfire._internal.profiling.supervisor.profiles_proto_is_current', lambda: True)


def test_profiler_available_matches_python_version():
    # `profiling.sampling` is stdlib from Python 3.15.
    assert profiler_available() is (sys.version_info >= (3, 15))


def test_supervisor_disabled_without_profiler(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr('logfire._internal.profiling.supervisor.profiler_available', lambda: False)
    supervisor = ProfilingSupervisor(ProfilesExporter(_FakeSession(_FakeResponse(200)), ENDPOINT))
    with pytest.warns(LogfireProfilingWarning, match='Python 3.15'):
        assert supervisor.start() is False
    supervisor.shutdown()  # a no-op, but must be safe even when never started


@requires_current_proto
def test_supervisor_profiles_and_exports(monkeypatch: pytest.MonkeyPatch):
    _enable_profiler(monkeypatch)
    session = _FakeSession(_FakeResponse(200))
    supervisor = ProfilingSupervisor(
        ProfilesExporter(session, ENDPOINT),
        resource_schema_url='https://example.org/schema',
        sample_rate_hz=1000,
        chunk_duration_seconds=1,
    )

    exported = threading.Event()
    fixture_text = FIXTURE.read_text()
    calls: list[int] = []

    def fake_capture(pid: int, duration: int, rate: int) -> str | None:
        calls.append(pid)
        if len(calls) == 1:
            return fixture_text
        exported.set()
        return None

    monkeypatch.setattr(supervisor, '_capture_chunk', fake_capture)
    with pytest.warns(LogfireProfilingWarning, match='experimental.*all threads') as caught:
        assert supervisor.start() is True
        assert supervisor.start() is True  # starting twice is a no-op
    assert len(caught) == 1
    assert ('ptrace' in str(caught[0].message)) == sys.platform.startswith('linux')
    assert exported.wait(timeout=5)
    supervisor.shutdown()

    # The one chunk was converted and exported.
    [call] = session.calls
    reparsed = ExportProfilesServiceRequest()
    reparsed.ParseFromString(gzip.decompress(call['data']))
    assert reparsed.resource_profiles[0].schema_url == 'https://example.org/schema'
    profile = reparsed.resource_profiles[0].scope_profiles[0].profiles[0]
    assert len(profile.samples) == 21
    assert profile.period == 1_000_000  # 1e9 ns / 1000 Hz


def test_supervisor_skips_empty_chunks(monkeypatch: pytest.MonkeyPatch):
    _enable_profiler(monkeypatch)
    session = _FakeSession(_FakeResponse(200))
    supervisor = ProfilingSupervisor(ProfilesExporter(session, ENDPOINT))

    calls: list[int] = []

    def fake_capture(pid: int, duration: int, rate: int) -> str | None:
        calls.append(pid)
        if len(calls) == 1:
            return capture(pid, duration, rate)
        resumed.set()
        return None

    script = 'import pathlib, sys; pathlib.Path(sys.argv[1]).touch()'
    _run_fake_profiler(supervisor, monkeypatch, [sys.executable, '-c', script, '{out}'])
    capture = supervisor._capture_chunk  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(supervisor, '_capture_chunk', fake_capture)
    resumed = threading.Event()
    with pytest.warns(LogfireProfilingWarning, match='experimental'):
        assert supervisor.start()
    try:
        assert resumed.wait(timeout=5)
    finally:
        supervisor.shutdown()

    assert calls == [os.getpid(), os.getpid()]
    assert session.calls == []  # an empty chunk is not exported


@requires_current_proto
def test_exporter_fails_soft_on_exception():
    request = build_export_request(parse_collapsed(FIXTURE.read_text()), profile_id=PROFILE_ID)
    exporter = ProfilesExporter(_FakeSession(ConnectionError('boom')), 'https://logfire.example/v1development/profiles')
    with pytest.warns(LogfireProfilingWarning, match='failed to export profile'):
        assert exporter.export(request) is False


@requires_current_proto
def test_resource_attribute_types():
    resource = resource_from_attributes(
        {
            'str': 'value',
            'bool': True,
            'int': 3,
            'min': -(2**63),
            'max': 2**63 - 1,
            'below': -(2**63) - 1,
            'above': 2**63,
            'float': 1.5,
            'seq': ['a', 2],
            'other': Path('/tmp/x'),
        }
    )
    values = {attribute.key: attribute.value for attribute in resource.attributes}
    assert values['str'].string_value == 'value'
    assert values['bool'].bool_value is True
    assert values['int'].int_value == 3
    assert values['min'].int_value == -(2**63)
    assert values['max'].int_value == 2**63 - 1
    assert values['below'].string_value == '-9223372036854775809'
    assert values['above'].string_value == '9223372036854775808'
    assert values['float'].double_value == 1.5
    assert [item.string_value or item.int_value for item in values['seq'].array_value.values] == ['a', 2]
    assert values['other'].string_value == str(Path('/tmp/x'))


def test_supervisor_disabled_with_outdated_proto(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr('logfire._internal.profiling.supervisor.profiler_available', lambda: True)
    monkeypatch.setattr('logfire._internal.profiling.supervisor.profiles_proto_is_current', lambda: False)
    supervisor = ProfilingSupervisor(ProfilesExporter(_FakeSession(_FakeResponse(200)), ENDPOINT))

    with pytest.warns(LogfireProfilingWarning, match=f'needs opentelemetry-proto >= {MIN_PROTO_VERSION}'):
        assert supervisor.start() is False


def test_supervisor_stops_on_unexpected_error(monkeypatch: pytest.MonkeyPatch):
    _enable_profiler(monkeypatch)
    supervisor = ProfilingSupervisor(ProfilesExporter(_FakeSession(_FakeResponse(200)), ENDPOINT))

    entered = threading.Event()

    def boom(pid: int, duration: int, rate: int) -> str | None:
        entered.set()
        raise RuntimeError('kaboom')

    monkeypatch.setattr(supervisor, '_capture_chunk', boom)
    with pytest.warns(LogfireProfilingWarning) as caught:
        assert supervisor.start() is True
        assert entered.wait(timeout=5)
        supervisor.shutdown()
    assert "unexpected error, disabling profiling: RuntimeError('kaboom')" in str(caught[1].message)


def _run_fake_profiler(
    supervisor: ProfilingSupervisor,
    monkeypatch: pytest.MonkeyPatch,
    command: list[str],
    *,
    ptrace_grant: bool = False,
) -> None:
    """Make the supervisor run `command` instead of the real profiler.

    `{out}` in an argument is replaced by the path the profiler is expected to write to.
    `ptrace_grant` pins the platform decision so tests behave the same on Linux and elsewhere:
    with it set, the profiler is started behind the ptrace handshake.
    """

    def profiler_command(out: Path, pid: int, duration: int, rate: int) -> list[str]:
        return [argument.format(out=out) for argument in command]

    monkeypatch.setattr('logfire._internal.profiling.supervisor._ptrace_grant_needed', lambda: ptrace_grant)
    monkeypatch.setattr(supervisor, '_profiler_command', profiler_command)


def _supervisor() -> ProfilingSupervisor:
    return ProfilingSupervisor(ProfilesExporter(_FakeSession(_FakeResponse(200)), ENDPOINT))


def test_capture_chunk_reads_the_profiler_output(monkeypatch: pytest.MonkeyPatch):
    supervisor = _supervisor()
    script = 'import pathlib, sys; pathlib.Path(sys.argv[1]).write_text("tid:1;a.py:f:1 3\\n")'
    _run_fake_profiler(supervisor, monkeypatch, [sys.executable, '-c', script, '{out}'])

    assert supervisor._capture_chunk(os.getpid(), 0, 1000) == 'tid:1;a.py:f:1 3\n'  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize('exit_code', [0, 1])
def test_capture_chunk_warns_when_the_profiler_writes_nothing(monkeypatch: pytest.MonkeyPatch, exit_code: int):
    supervisor = _supervisor()
    script = f'import sys; sys.stderr.write("Try sudo -E !!"); sys.exit({exit_code})'
    _run_fake_profiler(supervisor, monkeypatch, [sys.executable, '-c', script])

    with pytest.warns(LogfireProfilingWarning, match=f'exit code {exit_code}.*Profiling is disabled') as caught:
        assert supervisor._capture_chunk(os.getpid(), 0, 1000) is None  # pyright: ignore[reportPrivateUsage]

    assert 'sudo' not in str(caught[0].message)


def test_capture_chunk_does_not_start_a_profiler_while_shutting_down(monkeypatch: pytest.MonkeyPatch):
    supervisor = _supervisor()

    def fail(out: Path, pid: int, duration: int, rate: int) -> list[str]:  # pragma: no cover
        raise AssertionError('should not spawn a profiler after shutdown')

    monkeypatch.setattr(supervisor, '_profiler_command', fail)
    supervisor.shutdown()  # sets the stop flag without ever having started

    assert supervisor._capture_chunk(os.getpid(), 0, 1000) is None  # pyright: ignore[reportPrivateUsage]


def test_capture_chunk_warns_when_the_profiler_cannot_run(monkeypatch: pytest.MonkeyPatch):
    supervisor = _supervisor()
    _run_fake_profiler(supervisor, monkeypatch, [str(Path(__file__).parent / 'not-a-real-executable')])

    with pytest.warns(LogfireProfilingWarning, match='could not run the profiler'):
        assert supervisor._capture_chunk(os.getpid(), 0, 1000) is None  # pyright: ignore[reportPrivateUsage]


def test_capture_chunk_kills_a_profiler_that_overruns(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr('logfire._internal.profiling.supervisor._SUBPROCESS_TIMEOUT_GRACE_SECONDS', 0.5)
    supervisor = _supervisor()
    _run_fake_profiler(supervisor, monkeypatch, [sys.executable, '-c', 'import time; time.sleep(30)'])

    with pytest.warns(LogfireProfilingWarning, match='profiler subprocess timed out'):
        assert supervisor._capture_chunk(os.getpid(), 0, 1000) is None  # pyright: ignore[reportPrivateUsage]


def test_allow_ptrace_is_a_no_op_off_linux(monkeypatch: pytest.MonkeyPatch):
    def fail(*args: Any, **kwargs: Any) -> None:  # pragma: no cover
        raise AssertionError('should not touch libc off Linux')

    monkeypatch.setattr(sys, 'platform', 'darwin')
    monkeypatch.setattr(ctypes, 'CDLL', fail)
    _allow_ptrace_by(4321)


def test_allow_ptrace_calls_prctl_on_linux(monkeypatch: pytest.MonkeyPatch):
    calls: list[tuple[Any, ...]] = []

    class FakeLibc:
        def prctl(self, *args: Any) -> int:
            calls.append(args)
            return 0

    def fake_cdll(*args: Any, **kwargs: Any) -> FakeLibc:
        return FakeLibc()

    monkeypatch.setattr(sys, 'platform', 'linux')
    monkeypatch.setattr(ctypes, 'CDLL', fake_cdll)
    _allow_ptrace_by(4321)

    # PR_SET_PTRACER, the one process allowed to attach, then the three unused prctl arguments.
    assert calls == [(0x59616D61, 4321, 0, 0, 0)]


def test_allow_ptrace_ignores_a_hardened_kernel(monkeypatch: pytest.MonkeyPatch):
    def raise_os_error(*args: Any, **kwargs: Any) -> None:
        raise OSError('no libc for you')

    monkeypatch.setattr(sys, 'platform', 'linux')
    monkeypatch.setattr(ctypes, 'CDLL', raise_os_error)
    _allow_ptrace_by(4321)  # must not raise


def wait_for_check_token_thread():
    for thread in threading.enumerate():
        if thread.name == 'check_logfire_token':  # pragma: no cover
            thread.join()


def test_configure_wires_profiling(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(LogfireConfig, '_initialize_credentials_from_token', lambda *args: None)  # type: ignore
    started: list[ProfilingSupervisor] = []

    def start(self: ProfilingSupervisor) -> bool:
        started.append(self)
        return True

    monkeypatch.setattr(ProfilingSupervisor, 'start', start)

    logfire_instance = logfire.configure(
        local=True,
        token='pylf_v1_us_token',
        send_to_logfire=True,
        console=False,
        metrics=False,
        advanced=logfire.AdvancedOptions(profiling=True),
    )
    wait_for_check_token_thread()

    [supervisor] = started
    assert logfire_instance.config._profiling_supervisor is supervisor  # pyright: ignore[reportPrivateUsage]
    # Profiles go to the same region as the other signals, authenticated with the same token.
    exporter = supervisor._exporter  # pyright: ignore[reportPrivateUsage]
    assert exporter._endpoint == 'https://logfire-us.pydantic.dev/v1development/profiles'  # pyright: ignore[reportPrivateUsage]
    assert exporter._headers['Authorization'] == 'pylf_v1_us_token'  # pyright: ignore[reportPrivateUsage]

    logfire_instance.shutdown(flush=False)
    assert logfire_instance.config._profiling_supervisor is None  # pyright: ignore[reportPrivateUsage]


def test_exit_only_stops_live_profilers() -> None:
    with patch.object(LogfireConfig, '_ensure_flush_after_aws_lambda'):
        instance = logfire.configure(local=True, send_to_logfire=False, console=False, metrics=False)
        other = logfire.configure(local=True, send_to_logfire=False, console=False, metrics=False)
    supervisor = _supervisor()
    instance.config._profiling_supervisor = supervisor  # pyright: ignore[reportPrivateUsage]
    with patch.object(supervisor, 'shutdown') as stop:
        shutdown_profilers()
        stop.assert_called_once()
        assert 0 < stop.call_args.kwargs['timeout'] <= 5
        del instance
        gc.collect()
        shutdown_profilers()
        stop.assert_called_once()
    assert other.config._profiling_supervisor is None  # pyright: ignore[reportPrivateUsage]


def test_profiler_discards_capture_when_local_config_is_collected() -> None:
    with (
        patch.object(LogfireConfig, '_initialize_credentials_from_token', return_value=None),
        patch.object(ProfilingSupervisor, 'start', return_value=True),
        # The test environment loads a Lambda client whose flush hooks retain the config.
        patch.object(LogfireConfig, '_ensure_flush_after_aws_lambda'),
    ):
        instance = logfire.configure(
            local=True,
            token='pylf_v1_us_token',
            send_to_logfire=True,
            console=False,
            metrics=False,
            advanced=logfire.AdvancedOptions(profiling=True, emit_configuration_span=False),
        )
        wait_for_check_token_thread()
    supervisor = instance.config._profiling_supervisor  # pyright: ignore[reportPrivateUsage]
    assert supervisor is not None
    config_ref = weakref.ref(instance.config)
    del instance
    gc.collect()
    assert config_ref() is None
    with (
        patch.object(supervisor, '_capture_chunk', return_value=FIXTURE.read_text()),
        patch.object(ProfilesExporter, 'export') as export,
    ):
        assert not supervisor._run_once(os.getpid())  # pyright: ignore[reportPrivateUsage]
        export.assert_not_called()


@requires_current_proto
def test_profiler_holds_local_config_only_until_export_finishes() -> None:
    with patch.object(LogfireConfig, '_ensure_flush_after_aws_lambda'):
        instances = [logfire.configure(local=True, send_to_logfire=False, console=False, metrics=False)]
    config_ref = weakref.ref(instances[0].config)
    supervisor = ProfilingSupervisor(
        ProfilesExporter(_FakeSession(_FakeResponse(200)), ENDPOINT), config_ref=config_ref
    )

    def export(request: ExportProfilesServiceRequest) -> None:
        instances.clear()
        gc.collect()
        assert config_ref() is not None

    with (
        patch.object(supervisor, '_capture_chunk', return_value=FIXTURE.read_text()),
        patch.object(ProfilesExporter, 'export', side_effect=export),
    ):
        assert supervisor._run_once(os.getpid())  # pyright: ignore[reportPrivateUsage]
    gc.collect()
    assert config_ref() is None


def test_rejected_api_key_stops_profiling(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv('LOGFIRE_TOKEN', raising=False)
    with requests_mock.Mocker() as requests, patch.object(ProfilingSupervisor, 'start', return_value=True):
        requests.get('https://logfire-eu.pydantic.dev/v1/info', json={'detail': 'Unknown token'}, status_code=401)
        with pytest.warns(UserWarning, match='project:write_otlp'):
            instance = logfire.configure(
                local=True,
                api_key='pylf_v2_eu_00000000-0000-0000-0000-000000000000_project_api_key',
                send_to_logfire=True,
                data_dir=tmp_path,
                console=False,
                metrics=False,
                advanced=logfire.AdvancedOptions(profiling=True),
            )
            wait_for_check_token_thread()
        supervisor = instance.config._profiling_supervisor  # pyright: ignore[reportPrivateUsage]
        assert supervisor is not None
        with patch.object(supervisor, '_capture_chunk', return_value=FIXTURE.read_text()):
            assert not supervisor._run_once(os.getpid())  # pyright: ignore[reportPrivateUsage]
        instance.shutdown()
        assert [request.method for request in requests.request_history] == ['GET']


def _configure_profiling(**resource_attributes: str) -> None:
    logfire.configure(
        token='pylf_v1_us_token',
        send_to_logfire=True,
        console=False,
        metrics=False,
        resource_attributes=resource_attributes,
        advanced=logfire.AdvancedOptions(profiling=True, emit_configuration_span=False),
    )


def test_profiler_resource_encoding_failure() -> None:
    with patch.object(LogfireConfig, '_initialize_credentials_from_token', return_value=None):
        with pytest.warns(LogfireProfilingWarning, match='could not start the profiler .*UnicodeEncodeError'):
            _configure_profiling(label='bad\udc80')
        wait_for_check_token_thread()
    assert GLOBAL_CONFIG._profiling_supervisor is None  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize('before_start', [True, False])
def test_shutdown_during_profiler_startup(monkeypatch: pytest.MonkeyPatch, before_start: bool) -> None:
    _enable_profiler(monkeypatch)
    original_start = ProfilingSupervisor.start
    started: list[bool] = []

    def start(supervisor: ProfilingSupervisor) -> bool:
        if before_start:
            logfire.shutdown(flush=False)
        started.append(original_start(supervisor))
        if not before_start:
            logfire.shutdown(flush=False)
        return started[0]

    monkeypatch.setattr(ProfilingSupervisor, 'start', start)
    with (
        patch.object(LogfireConfig, '_initialize_credentials_from_token', return_value=None),
        patch.object(ProfilingSupervisor, '_capture_chunk', return_value=None) as capture,
        pytest.warns(LogfireProfilingWarning, match='experimental'),
    ):
        _configure_profiling()
        wait_for_check_token_thread()
    assert started == [not before_start]
    if before_start:
        capture.assert_not_called()
    assert GLOBAL_CONFIG._profiling_supervisor is None  # pyright: ignore[reportPrivateUsage]


def test_profiler_thread_failure_does_not_break_reconfiguration(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable_profiler(monkeypatch)
    original_start = threading.Thread.start

    def start(thread: threading.Thread) -> None:
        if thread.name == 'logfire-profiling':
            raise RuntimeError("can't start new thread")
        original_start(thread)

    monkeypatch.setattr(threading.Thread, 'start', start)
    with patch.object(LogfireConfig, '_initialize_credentials_from_token', return_value=None):
        with pytest.warns(LogfireProfilingWarning) as caught:
            _configure_profiling()
        wait_for_check_token_thread()
    assert 'could not start the profiler (RuntimeError)' in str(caught[1].message)
    assert GLOBAL_CONFIG._profiling_supervisor is None  # pyright: ignore[reportPrivateUsage]
    assert logfire.shutdown()
    logfire.configure(send_to_logfire=False, console=False)


def test_profiler_setup_error_leaves_other_signals_running(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, 'logfire._internal.profiling.exporter', None)
    with requests_mock.Mocker() as requests:
        requests.get('https://logfire-us.pydantic.dev/v1/info', json={'project_name': 'test', 'project_url': ''})
        traces = requests.post('https://logfire-us.pydantic.dev/v1/traces')
        with pytest.warns(LogfireProfilingWarning, match='could not start the profiler .*ModuleNotFoundError'):
            _configure_profiling()
        wait_for_check_token_thread()
        logfire.info('still running')
        logfire.force_flush()
        assert traces.called


@pytest.mark.filterwarnings('error::logfire.exceptions.LogfireProfilingWarning')
@pytest.mark.parametrize('warnings_as_errors', [True, False])
def test_configure_with_unsupported_profiler(monkeypatch: pytest.MonkeyPatch, warnings_as_errors: bool) -> None:
    monkeypatch.setattr('logfire._internal.profiling.supervisor.profiler_available', lambda: False)
    with patch.object(LogfireConfig, '_initialize_credentials_from_token', return_value=None):
        check = pytest.raises if warnings_as_errors else pytest.warns
        with check(LogfireProfilingWarning, match='Python 3.15'):
            _configure_profiling()
        wait_for_check_token_thread()
    assert GLOBAL_CONFIG._profiling_supervisor is None  # pyright: ignore[reportPrivateUsage]


def test_reconfiguring_replaces_the_profiling_supervisor(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(LogfireConfig, '_initialize_credentials_from_token', lambda *args: None)  # type: ignore
    shutdowns: list[ProfilingSupervisor] = []

    def start(self: ProfilingSupervisor) -> bool:
        return True

    def shutdown(self: ProfilingSupervisor, timeout: float = 5.0, *, flush: bool = True) -> bool:
        assert not flush
        shutdowns.append(self)
        return True

    monkeypatch.setattr(ProfilingSupervisor, 'start', start)
    monkeypatch.setattr(ProfilingSupervisor, 'shutdown', shutdown)

    kwargs: dict[str, Any] = dict(
        token='pylf_v1_us_token',
        send_to_logfire=True,
        console=False,
        metrics=False,
        advanced=logfire.AdvancedOptions(profiling=True),
    )
    logfire.configure(**kwargs)
    first = logfire.DEFAULT_LOGFIRE_INSTANCE.config._profiling_supervisor  # pyright: ignore[reportPrivateUsage]
    logfire.configure(**kwargs)
    second = logfire.DEFAULT_LOGFIRE_INSTANCE.config._profiling_supervisor  # pyright: ignore[reportPrivateUsage]
    wait_for_check_token_thread()

    assert first is not None and second is not None and first is not second
    assert shutdowns == [first]


def test_reconfigure_retries_timed_out_profiler_shutdown(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(LogfireConfig, '_initialize_credentials_from_token', lambda *args: None)  # type: ignore
    started: list[ProfilingSupervisor] = []
    stopped = False

    def start(self: ProfilingSupervisor) -> bool:
        started.append(self)
        return True

    def shutdown(self: ProfilingSupervisor, timeout: float = 5.0, *, flush: bool = True) -> bool:
        return stopped

    monkeypatch.setattr(ProfilingSupervisor, 'start', start)
    monkeypatch.setattr(ProfilingSupervisor, 'shutdown', shutdown)
    kwargs: dict[str, Any] = dict(
        token='pylf_v1_us_token',
        send_to_logfire=True,
        console=False,
        metrics=False,
        advanced=logfire.AdvancedOptions(profiling=True),
    )
    logfire.configure(**kwargs)
    [first] = started
    with pytest.warns(LogfireProfilingWarning, match='previous Logfire profiler is still stopping'):
        logfire.configure(**kwargs)
    wait_for_check_token_thread()
    assert started == [first]
    logfire.configure(send_to_logfire=False, console=False)
    assert not logfire.shutdown(flush=False)
    assert GLOBAL_CONFIG._profiling_supervisor is first  # pyright: ignore[reportPrivateUsage]
    stopped = True
    assert logfire.shutdown(flush=False)
    assert GLOBAL_CONFIG._profiling_supervisor is None  # pyright: ignore[reportPrivateUsage]


def test_shutdown_preserves_a_replacement_supervisor() -> None:
    instance = logfire.configure(local=True, send_to_logfire=False, console=False, metrics=False)
    original = _supervisor()
    replacement = _supervisor()
    instance.config._profiling_supervisor = original  # pyright: ignore[reportPrivateUsage]

    def replace_while_stopping(timeout: float, *, flush: bool) -> bool:
        instance.config._profiling_supervisor = replacement  # pyright: ignore[reportPrivateUsage]
        return True

    with patch.object(original, 'shutdown', side_effect=replace_while_stopping):
        assert instance.shutdown()
    assert instance.config._profiling_supervisor is replacement  # pyright: ignore[reportPrivateUsage]


def test_configure_profiling_without_a_token_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv('LOGFIRE_TOKEN', raising=False)
    monkeypatch.delenv('LOGFIRE_API_KEY', raising=False)
    with pytest.warns(LogfireProfilingWarning, match='needs a Logfire write token') as caught:
        logfire_instance = logfire.configure(
            local=True,
            send_to_logfire='if-token-present',
            data_dir=tmp_path,
            console=False,
            advanced=logfire.AdvancedOptions(profiling=True),
        )
    assert caught[0].filename == __file__
    assert logfire_instance.config._profiling_supervisor is None  # pyright: ignore[reportPrivateUsage]


def test_parse_collapsed_synthetic_frames():
    [stack] = parse_collapsed('tid:1;a.py:f:1;<GC> 3')
    assert stack.count == 3
    assert [(f.filename, f.function, f.lineno) for f in stack.frames] == [('~', '<GC>', 0), ('a.py', 'f', 1)]


def test_parse_collapsed_tolerates_odd_lines():
    stacks = list(
        parse_collapsed(
            '\n'.join(
                [
                    '',  # blank
                    '   ',  # whitespace only
                    'a header line',  # no sample count
                    '42',  # a count with no stack
                    'samples dropped 3',
                    'tid:1;a.py:f:1;broken 2',
                    'tid:1 4',  # thread id without frames
                    'a.py:f:1;b.py:g:2 5',  # no thread id
                    'tid:nope;a.py:f:1 6',  # unparseable thread id
                    'tid:7;a.py:f:oops;; 8',  # unparseable line number, and an empty frame
                ]
            )
        )
    )

    assert [
        (stack.thread_id, [(frame.function, frame.lineno) for frame in stack.frames], stack.count) for stack in stacks
    ] == snapshot(
        [
            (0, [('g', 2), ('f', 1)], 5),
            (0, [('f', 1)], 6),
            (7, [('f', 0)], 8),
        ]
    )


@requires_current_proto
def test_build_export_request_without_thread_ids():
    resource = resource_from_attributes({'service.name': 'my-service'})
    request = build_export_request(
        parse_collapsed('a.py:f:1;b.py:g:2 5\na.py:f:1;b.py:g:2 7'), resource=resource, profile_id=PROFILE_ID
    )

    [resource_profiles] = request.resource_profiles
    assert [attribute.key for attribute in resource_profiles.resource.attributes] == ['service.name']
    [profile] = resource_profiles.scope_profiles[0].profiles
    # The two lines share a stack, so they share the one interned stack-table entry
    # (index 1: index 0 is the zero value).
    assert [sample.stack_index for sample in profile.samples] == [1, 1]
    assert [sample.values[0] for sample in profile.samples] == [5, 7]
    assert len(request.dictionary.stack_table) == 2
    # Without a thread id there's nothing to attribute the samples with.
    assert [list(sample.attribute_indices) for sample in profile.samples] == [[], []]
    # Only the zero value, no interned attributes.
    assert list(request.dictionary.attribute_table) == [profiles_pb2.KeyValueAndUnit()]


def test_profiler_check_does_not_import_application_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / 'profiling.py').write_text('raise RuntimeError("application code")')
    monkeypatch.setattr(sys, 'path', [str(tmp_path), *sys.path])
    monkeypatch.delitem(sys.modules, 'profiling', raising=False)
    monkeypatch.delitem(sys.modules, 'profiling.sampling', raising=False)
    assert profiler_available() is (sys.version_info >= (3, 15))
    assert 'profiling' not in sys.modules


def test_profiler_does_not_relaunch_a_frozen_application(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    assert profiler_available() is False


def test_shutdown_from_profiling_thread(monkeypatch: pytest.MonkeyPatch):
    _enable_profiler(monkeypatch)
    supervisor = _supervisor()
    results: Queue[bool] = Queue()

    def capture(pid: int, duration: int, rate: int) -> str:
        results.put(supervisor.shutdown())
        return ''

    monkeypatch.setattr(supervisor, '_capture_chunk', capture)
    with pytest.warns(LogfireProfilingWarning, match='experimental'):
        assert supervisor.start()
    assert results.get(timeout=5) is False
    assert supervisor.shutdown()


def test_shutdown_ignores_inherited_profiler(monkeypatch: pytest.MonkeyPatch):
    supervisor = _supervisor()
    child_pid = os.getpid() + 1
    monkeypatch.setattr(os, 'getpid', lambda: child_pid)
    assert supervisor.shutdown()
    assert not supervisor._stop.is_set()  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize('flush', [True, False])
def test_shutdown_terminates_a_running_profiler(monkeypatch: pytest.MonkeyPatch, flush: bool):
    _enable_profiler(monkeypatch)
    supervisor = _supervisor()
    _run_fake_profiler(supervisor, monkeypatch, [sys.executable, '-c', 'import time; time.sleep(30)'])
    running = threading.Event()
    capture_chunk = supervisor._capture_chunk  # pyright: ignore[reportPrivateUsage]

    def capture(pid: int, duration: int, rate: int) -> str | None:
        running.set()
        return capture_chunk(pid, duration, rate)

    monkeypatch.setattr(supervisor, '_capture_chunk', capture)
    with pytest.warns(LogfireProfilingWarning, match='experimental'):
        assert supervisor.start() is True
    assert running.wait(timeout=10)
    deadline = time.monotonic() + 10
    while supervisor._proc is None:  # pragma: no cover  # pyright: ignore[reportPrivateUsage]
        assert time.monotonic() < deadline, 'the profiler subprocess never started'
        time.sleep(0.01)

    if flush:
        # This child ignores the request to write its samples, so shutdown must kill it.
        assert not supervisor.shutdown(timeout=0.01)
    assert supervisor.shutdown(timeout=10, flush=flush)
    assert supervisor._thread is None  # pyright: ignore[reportPrivateUsage]


def test_profiler_command_targets_this_process():
    supervisor = ProfilingSupervisor(
        ProfilesExporter(_FakeSession(_FakeResponse(200)), ENDPOINT), sample_rate_hz=2000, chunk_duration_seconds=30
    )
    command = supervisor._profiler_command(Path('/tmp/chunk.collapsed'), 123, 30, 2000)  # pyright: ignore[reportPrivateUsage]

    assert command[:4] == [sys.executable, '-I', '-S', '-c']
    assert 'profiling.sampling' in command[4]
    assert command[5:] == snapshot(
        [
            'attach',
            '--collapsed',
            '--all-threads',
            '--mode',
            'cpu',
            '-d',
            '30',
            '-r',
            '2000',
            '-o',
            '/tmp/chunk.collapsed',
            '123',
        ]
    )


def test_shutdown_keeps_the_thread_it_could_not_join(monkeypatch: pytest.MonkeyPatch):
    _enable_profiler(monkeypatch)
    supervisor = _supervisor()
    entered = threading.Event()
    release = threading.Event()

    def blocking_capture(pid: int, duration: int, rate: int) -> str | None:
        entered.set()
        release.wait(timeout=10)
        return None

    monkeypatch.setattr(supervisor, '_capture_chunk', blocking_capture)
    with pytest.warns(LogfireProfilingWarning, match='experimental'):
        assert supervisor.start() is True

    assert entered.wait(timeout=5)
    # The loop is stuck in a chunk, so this join times out.
    assert not supervisor.shutdown(timeout=0.01)
    thread = supervisor._thread  # pyright: ignore[reportPrivateUsage]
    # A restart must not add a second thread while this one is still going.
    assert thread is not None and thread.is_alive()
    assert supervisor.start() is True
    assert supervisor._thread is thread  # pyright: ignore[reportPrivateUsage]

    release.set()
    assert supervisor.shutdown(timeout=10)
    assert supervisor._thread is None  # pyright: ignore[reportPrivateUsage]


@requires_current_proto
@pytest.mark.parametrize('during_conversion', [False, True])
def test_shutdown_discards_completed_capture(during_conversion: bool) -> None:
    supervisor = _supervisor()

    def capture(pid: int, duration: int, rate: int) -> str:
        if not during_conversion:
            supervisor.shutdown(flush=False)
        return 'tid:1;a.py:f:1 3'

    def convert(*args: Any, **kwargs: Any) -> ExportProfilesServiceRequest:
        supervisor.shutdown(flush=False)
        return build_export_request(*args, **kwargs)

    with (
        patch.object(supervisor, '_capture_chunk', side_effect=capture),
        patch('logfire._internal.profiling.supervisor.build_export_request', side_effect=convert) as build,
        patch.object(ProfilesExporter, 'export') as export,
    ):
        assert not supervisor._run_once(os.getpid())  # pyright: ignore[reportPrivateUsage]
        assert build.called is during_conversion
        export.assert_not_called()


@requires_current_proto
def test_shutdown_exports_partial_capture(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _enable_profiler(monkeypatch)
    session = _FakeSession(_FakeResponse(200))
    supervisor = ProfilingSupervisor(ProfilesExporter(session, ENDPOINT))
    ready = tmp_path / 'ready'
    # Exercise the real child handshake and interrupt without requiring permission to attach.
    script = """
import pathlib, sys, time
try:
    pathlib.Path(sys.argv[1]).touch()
    while True:
        time.sleep(0.01)
except KeyboardInterrupt:
    pathlib.Path(sys.argv[2]).write_text('tid:1;a.py:f:1 3')
"""
    command = supervisor._profiler_command(ready, 1, 60, 1000)  # pyright: ignore[reportPrivateUsage]
    bootstrap = command[4].split('runpy.run_module')[0]
    _run_fake_profiler(supervisor, monkeypatch, [*command[:4], bootstrap + script, str(ready), '{out}'])
    with pytest.warns(LogfireProfilingWarning, match='experimental'):
        assert supervisor.start()
    deadline = time.monotonic() + 5
    while not ready.exists():  # pragma: no cover
        assert time.monotonic() < deadline
        time.sleep(0.01)
    assert supervisor.shutdown()
    [call] = session.calls
    request = ExportProfilesServiceRequest.FromString(gzip.decompress(call['data']))
    profile = request.resource_profiles[0].scope_profiles[0].profiles[0]
    assert 0 < profile.duration_nano < 10_000_000_000
    assert profile.samples[0].values == [3]


def test_capture_chunk_holds_the_profiler_back_until_ptrace_is_granted(monkeypatch: pytest.MonkeyPatch):
    supervisor = _supervisor()
    script = 'import pathlib, sys; pathlib.Path(sys.argv[1]).write_text("tid:1;a.py:f:1 3\\n")'
    _run_fake_profiler(supervisor, monkeypatch, [sys.executable, '-c', script, '{out}'], ptrace_grant=True)
    granted: list[int] = []
    monkeypatch.setattr('logfire._internal.profiling.supervisor._allow_ptrace_by', granted.append)

    assert supervisor._capture_chunk(os.getpid(), 0, 1000) == 'tid:1;a.py:f:1 3\n'  # pyright: ignore[reportPrivateUsage]
    # The profiler's own pid was allowed to attach, then the exemption was revoked.
    [profiler_pid, revoked] = granted
    assert profiler_pid > 0
    assert revoked == 0


def test_profiling_is_not_inherited_by_process_pool_workers():
    with pytest.warns(LogfireProfilingWarning, match='send_to_logfire=False'):
        logfire.configure(send_to_logfire=False, console=False, advanced=logfire.AdvancedOptions(profiling=True))
    assert GLOBAL_CONFIG.advanced.profiling is True

    serialized = serialize_config()

    # Otherwise every worker in a pool would start its own profiler subprocess.
    assert serialized is not None
    assert 'profiling' not in serialized['advanced']
    logfire.configure(**serialized)
    assert GLOBAL_CONFIG.advanced.profiling is False


def _profile_server(posts: Queue[tuple[str, Message, bytes]]) -> ThreadingHTTPServer:
    class Collector(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"project_name":"local","project_url":""}')

        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers['Content-Length']))
            self.send_response(200)
            self.end_headers()
            posts.put((self.path, self.headers, body))

    return ThreadingHTTPServer(('127.0.0.1', 0), Collector)


@pytest.mark.skipif(
    sys.version_info < (3, 15) or sys.platform != 'linux', reason='unprivileged Tachyon attach on Linux'
)
@requires_current_proto
@pytest.mark.parametrize('exit_mode', ['shutdown', 'implicit', 'discard'])
def test_short_lived_profile(exit_mode: str) -> None:
    posts: Queue[tuple[str, Message, bytes]] = Queue()
    script = """
import sys, time
import logfire

def short_workload():
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        sum(i * i for i in range(1000))

logfire.configure(
    token='pylf_v1_us_token', send_to_logfire=True, console=False, metrics=False,
    advanced=logfire.AdvancedOptions(
        base_url=sys.argv[1], profiling=True, compression='gzip', emit_configuration_span=False,
    ),
)
short_workload()
if sys.argv[2] != 'implicit':
    assert logfire.shutdown(flush=sys.argv[2] != 'discard')
"""
    with _profile_server(posts) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            result = subprocess.run(
                [sys.executable, '-c', script, f'http://127.0.0.1:{server.server_port}', exit_mode],
                capture_output=True,
                text=True,
                timeout=20,
                check=True,
            )
        finally:
            server.shutdown()
            thread.join()
    assert 'Exception ignored' not in result.stderr
    if exit_mode == 'discard':
        assert posts.empty()
        return
    assert posts.qsize() == 1, result.stderr
    path, _, body = posts.get_nowait()
    assert path == '/v1development/profiles'
    request = ExportProfilesServiceRequest.FromString(gzip.decompress(body))
    profile = request.resource_profiles[0].scope_profiles[0].profiles[0]
    assert 1_000_000_000 < profile.duration_nano < 10_000_000_000
    assert any('short_workload' in frame for sample in profile.samples for frame in _resolve_sample(request, sample))


@pytest.mark.skipif(
    sys.version_info < (3, 15) or sys.platform != 'linux', reason='unprivileged Tachyon attach on Linux'
)
@requires_current_proto
@pytest.mark.parametrize('compression', ['gzip', 'zstd'])
def test_profiling_end_to_end(monkeypatch: pytest.MonkeyPatch, compression: Literal['gzip', 'zstd']) -> None:
    posts: Queue[tuple[str, Message, bytes]] = Queue()
    # Keep the real attach, capture and export loop, shortening only the usual minute-long chunk.
    monkeypatch.setattr(
        'logfire._internal.profiling.supervisor.ProfilingSupervisor',
        partial(ProfilingSupervisor, chunk_duration_seconds=1),
    )

    def profiled_workload() -> None:
        deadline = time.monotonic() + 15
        while posts.qsize() < 2 and time.monotonic() < deadline:
            sum(i * i for i in range(1000))

    with _profile_server(posts) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            with pytest.warns(LogfireProfilingWarning, match='experimental.*ptrace'):
                instance = logfire.configure(
                    local=True,
                    send_to_logfire=True,
                    token='pylf_v1_us_token',
                    service_name='profile-test',
                    console=False,
                    metrics=False,
                    advanced=logfire.AdvancedOptions(
                        base_url=f'http://127.0.0.1:{server.server_port}', compression=compression, profiling=True
                    ),
                )
            try:
                profiled_workload()
            finally:
                instance.shutdown()
        finally:
            server.shutdown()
            thread.join()

    assert posts.qsize() >= 2
    profiles: list[profiles_pb2.Profile] = []
    for _ in range(2):
        path, headers, body = posts.get_nowait()
        assert path == '/v1development/profiles'
        assert headers['Authorization'] == 'pylf_v1_us_token'
        assert headers['Content-Type'] == 'application/x-protobuf'
        assert headers['Content-Encoding'] == compression
        if sys.version_info >= (3, 14) and compression == 'zstd':
            from compression.zstd import decompress

            payload = decompress(body)
        else:
            payload = gzip.decompress(body)
        request = ExportProfilesServiceRequest.FromString(payload)
        [resource] = request.resource_profiles
        assert any(
            a.key == 'service.name' and a.value.string_value == 'profile-test' for a in resource.resource.attributes
        )
        [scope] = resource.scope_profiles
        assert scope.scope.name == 'logfire.profiling'
        [profile] = scope.profiles
        assert profile.duration_nano == 1_000_000_000
        assert profile.period == 1_000_000
        assert any(
            sample.values[0] > 0
            and any(
                f'test_profiling.py:{profiled_workload.__qualname__}:' in frame
                for frame in _resolve_sample(request, sample)
            )
            for sample in profile.samples
        )
        profiles.append(profile)

    assert profiles[0].profile_id != profiles[1].profile_id
    assert profiles[0].time_unix_nano < profiles[1].time_unix_nano
