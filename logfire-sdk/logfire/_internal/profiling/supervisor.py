"""Run the Python sampling profiler against this process and export OTLP profiles.

This drives the Python 3.15 `profiling.sampling` (Tachyon) profiler as a child
process that attaches back to this one, in repeated fixed-duration chunks. Each
chunk's collapsed-stack output is converted to OTLP profiles and exported.

If the profiler is unavailable or the platform does not allow attaching,
Logfire warns and stops sampling.

Profiling does not follow `os.fork()`: the background thread doesn't survive a
fork, so a forked worker isn't profiled unless it configures Logfire itself.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import tempfile
import threading
import time
import warnings
import weakref
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

from opentelemetry.proto.resource.v1.resource_pb2 import Resource

from logfire.exceptions import LogfireProfilingWarning

from ..exporters.api_key_gate import ApiKeyWriteAccess
from ..stack_info import warn_at_user_stacklevel
from .collapsed import parse_collapsed
from .exporter import ProfilesExporter
from .otlp import MIN_PROTO_VERSION, build_export_request, profiles_proto_is_current

if TYPE_CHECKING:
    from ..config import LogfireConfig

# prctl(PR_SET_PTRACER, <pid>) lets that one process ptrace us without root -
# which is what the profiler child needs on Linux under the common Yama
# `ptrace_scope=1`. The constant 0x59616d61 spells "Yama". Naming a pid rather
# than PR_SET_PTRACER_ANY keeps the exemption as narrow as possible, and pid 0
# revokes it again.
_PR_SET_PTRACER = 0x59616D61
_PTRACER_NONE = 0

# The first byte releases the child once the Linux ptrace grant is in place. The second
# asks Tachyon to finish early. Its sampling loop catches KeyboardInterrupt and writes
# the samples collected so far. Deliver it inside the isolated child, even on Windows
# where Popen.send_signal(SIGINT) isn't supported. Use unbuffered reads so the daemon
# thread never holds a Python stream lock during interpreter shutdown.
_RUN_PROFILER = """
import _thread, os, runpy, signal, threading

if not os.read(0, 1):
    raise SystemExit(1)

def stop_on_request():
    os.read(0, 1)
    _thread.interrupt_main()

signal.signal(signal.SIGINT, signal.default_int_handler)
threading.Thread(target=stop_on_request, daemon=True).start()
runpy.run_module('profiling.sampling', run_name='__main__', alter_sys=True)
"""

_NS_PER_SECOND = 1_000_000_000

# How long after its requested duration the profiler subprocess is given to finish.
_SUBPROCESS_TIMEOUT_GRACE_SECONDS = 30.0


def profiler_available() -> bool:
    """Check for a suitable interpreter. Only the isolated child should import profiling."""
    # find_spec('profiling.sampling') would execute a local profiling.py in the application.
    # In a frozen application sys.executable would launch the application again.
    return sys.version_info >= (3, 15) and bool(sys.executable) and not getattr(sys, 'frozen', False)


def _ptrace_grant_needed() -> bool:
    """Whether this platform needs a ptrace exemption for the profiler to attach.

    Only Linux has Yama; macOS / Windows need elevation instead, which fails soft.
    """
    return sys.platform.startswith('linux')


def _allow_ptrace_by(pid: int) -> None:
    """Best-effort: let process `pid` (`_PTRACER_NONE` to revoke) ptrace this one (Linux / Yama only)."""
    if not _ptrace_grant_needed():
        return
    try:
        libc = ctypes.CDLL(None, use_errno=True)  # not "libc.so.6" - works on musl too
        libc.prctl(_PR_SET_PTRACER, pid, 0, 0, 0)
    except (OSError, AttributeError, ValueError):
        pass  # hardened kernel / no prctl - the profiler simply fails its first chunk


class ProfilingSupervisor:
    """Continuously profiles this process in a background thread.

    Each cycle runs the profiler for `chunk_duration_seconds`, converts the
    result to OTLP profiles and hands it to `exporter`.
    """

    def __init__(
        self,
        exporter: ProfilesExporter,
        *,
        config_ref: weakref.ReferenceType[LogfireConfig] | None = None,
        api_key_write_access: ApiKeyWriteAccess | None = None,
        resource: Resource | None = None,
        resource_schema_url: str = '',
        sample_rate_hz: int = 1000,
        chunk_duration_seconds: int = 60,
        scope_version: str = '',
    ) -> None:
        self._owner_pid = os.getpid()
        self._exporter = exporter
        self._config_ref = config_ref
        self._api_key_write_access = api_key_write_access
        self._resource = resource
        self._resource_schema_url = resource_schema_url
        self._sample_rate_hz = sample_rate_hz
        self._chunk_duration = chunk_duration_seconds
        self._scope_version = scope_version
        self._stop = threading.Event()
        self._discard = threading.Event()
        self._thread: threading.Thread | None = None
        # `_proc` is shared with whoever calls `shutdown`, so `_lock` guards it. Holding the lock
        # across the spawn is what stops a profiler from starting after a shutdown terminated it.
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._stop_at_ns: int | None = None

    def start(self) -> bool:
        """Start background profiling. Returns False (with a warning) if unsupported."""
        if not profiler_available():
            warn_at_user_stacklevel(
                'Logfire profiling needs a standalone Python 3.15+ interpreter with profiling.sampling. Profiling is disabled.',
                category=LogfireProfilingWarning,
            )
            return False
        if not profiles_proto_is_current():
            # Serializing with older bindings would produce profiles that consumers silently misread.
            warn_at_user_stacklevel(
                f'Logfire profiling needs opentelemetry-proto >= {MIN_PROTO_VERSION}. '
                "Install 'logfire[profiling]' or 'logfire-sdk[profiling]'. Profiling is disabled.",
                category=LogfireProfilingWarning,
            )
            return False
        if self._thread is not None:
            return True  # already running
        message = 'Logfire CPU profiling is experimental. A child process will sample all threads.'
        if _ptrace_grant_needed():
            message += (
                ' On Linux with Yama, this replaces any existing ptrace exception and can break crash reporting.'
                ' Stopping the profiler does not restore the previous exception.'
            )
        warn_at_user_stacklevel(message, category=LogfireProfilingWarning)
        # Each configuration gets a fresh supervisor. Once shutdown has requested
        # a stop, never restart it or let shutdown try to join an unstarted thread.
        with self._lock:
            if self._stop.is_set():
                return False
            thread = threading.Thread(target=self._run, name='logfire-profiling', daemon=True)
            thread.start()
            self._thread = thread
        return True

    def shutdown(self, timeout: float = 5.0, *, flush: bool = True) -> bool:
        """Stop profiling and return whether the background thread has exited."""
        if os.getpid() != self._owner_pid:
            return True  # Inherited locks may be held by threads that only exist in the parent.
        deadline = time.monotonic() + timeout
        if not flush:
            self._discard.set()
        with self._lock:
            proc = self._proc
            if not self._stop.is_set():
                self._stop.set()
                if proc is not None:
                    if flush:
                        self._stop_at_ns = time.monotonic_ns()
                        assert proc.stdin is not None
                        with suppress(OSError):  # the child may already have closed its pipe
                            proc.stdin.write(b's')
                    else:
                        proc.terminate()
        thread = self._thread
        if thread is threading.current_thread():
            return False  # A response hook requested shutdown. The loop exits when it returns.
        if thread is not None:
            thread.join(timeout=max(0, deadline - time.monotonic()))
            if thread.is_alive():
                # A stuck child must not outlive a timed-out shutdown.
                with self._lock:
                    if self._proc is not None:
                        self._proc.kill()
            if not thread.is_alive():
                # Only forget a thread that has actually stopped, so that a restart can't leave
                # two of them profiling (and exporting) at once.
                self._thread = None
        return self._thread is None

    def _run(self) -> None:
        pid = os.getpid()
        while not self._stop.is_set():
            try:
                keep_going = self._run_once(pid)
            except Exception as exc:
                warnings.warn(
                    f'Logfire profiling: unexpected error, disabling profiling: {exc!r}', LogfireProfilingWarning
                )
                return
            if not keep_going:
                # A failed chunk is almost always permanent (permissions, platform),
                # so stop rather than spin and emit the same warning forever.
                return

    def _run_once(self, pid: int) -> bool:
        """Capture, convert and export one profiling chunk. Returns False on failure."""
        start_time = time.time_ns()
        started_ns = time.monotonic_ns()
        collapsed = self._capture_chunk(pid, self._chunk_duration, self._sample_rate_hz)
        if collapsed is None or self._discard.is_set():
            return False
        # The worker keeps this supervisor alive even after the last local Logfire
        # instance goes away. Drop its capture and stop before exporting anything.
        if self._config_ref is not None:
            # Hold the config through conversion and export, but release it before
            # the next capture so a local instance can still be collected.
            config = self._config_ref()
            if config is None:
                return False
        # The SDK checks a fallback API key in parallel with the first capture.
        # It already warned on rejection. Discard the chunk and stop sampling.
        if self._api_key_write_access is not None and not self._api_key_write_access.allows_export():
            return False
        if not collapsed.strip():
            return True  # nothing sampled this chunk (e.g. an idle process) - keep going

        duration_ns = self._chunk_duration * _NS_PER_SECOND
        if self._stop_at_ns is not None:
            duration_ns = min(duration_ns, self._stop_at_ns - started_ns)
        request = build_export_request(
            parse_collapsed(collapsed),
            resource=self._resource,
            resource_schema_url=self._resource_schema_url,
            scope_version=self._scope_version,
            period_type='cpu',
            period_unit='nanoseconds',
            period=_NS_PER_SECOND // self._sample_rate_hz,
            start_time_unix_nano=start_time,
            duration_nano=duration_ns,
        )
        # Shutdown may have cancelled this capture during credential checks or conversion.
        if self._discard.is_set():
            return False
        self._exporter.export(request)  # fails soft internally
        return True

    def _capture_chunk(self, pid: int, duration: int, rate: int) -> str | None:
        """Run one profiler subprocess; return collapsed-stack text, or None on failure.

        An idle interval can produce an empty file. A missing file indicates
        failure even when the profiler exits successfully.
        """
        with tempfile.TemporaryDirectory(prefix='logfire-profiling-') as tmp:
            out = Path(tmp) / 'chunk.collapsed'
            try:
                with self._lock:
                    if self._stop.is_set():
                        return None  # shutting down: don't start a profiler nobody will terminate
                    cmd = self._profiler_command(out, pid, duration, rate)
                    self._proc = proc = subprocess.Popen(
                        cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, bufsize=0
                    )
                    # Grant ptrace only to this profiler, only while it runs. Under the same lock as
                    # the spawn, so the pid can only ever be this child's, and the child is still
                    # waiting in the handshake, so the grant lands before it can attach.
                    _allow_ptrace_by(proc.pid)
                    assert proc.stdin is not None
                    with suppress(OSError):  # the child may have failed during startup
                        proc.stdin.write(b'g')
            except OSError as exc:
                warnings.warn(
                    f'Logfire could not run the profiler ({exc!r}). Profiling is disabled.', LogfireProfilingWarning
                )
                return None

            try:
                proc.wait(timeout=duration + _SUBPROCESS_TIMEOUT_GRACE_SECONDS)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                warnings.warn('Logfire profiler subprocess timed out. Profiling is disabled.', LogfireProfilingWarning)
                return None
            finally:
                _allow_ptrace_by(_PTRACER_NONE)
                with self._lock:
                    self._proc = None
                    proc.stdin.close()

            if proc.returncode != 0 or not out.exists():
                if not self._stop.is_set():  # termination during shutdown is expected
                    # Tachyon's stderr can suggest running the application as root.
                    warnings.warn(
                        f'Logfire profiler produced no data (exit code {proc.returncode}). Profiling is disabled. '
                        'Check that profiling.sampling is available and your environment permits a child process '
                        'to read the application’s memory.',
                        LogfireProfilingWarning,
                    )
                return None
            return out.read_text()

    def _profiler_command(self, out: Path, pid: int, duration: int, rate: int) -> list[str]:
        """The command line running the profiler against `pid`, writing collapsed stacks to `out`."""
        return [
            sys.executable, '-I', '-S', '-c', _RUN_PROFILER, 'attach',
            '--collapsed', '--all-threads', '--mode', 'cpu',
            '-d', str(duration), '-r', str(rate),
            '-o', str(out), str(pid),
        ]  # fmt: skip
