import ast
import asyncio
import importlib.resources
import runpy
import sys
from collections.abc import Callable
from contextlib import AbstractContextManager
from importlib.machinery import SourceFileLoader
from typing import Any

import pytest
from inline_snapshot import snapshot

import logfire
from logfire import DEFAULT_LOGFIRE_INSTANCE, AutoTraceModule
from logfire._internal.auto_trace import (
    AutoTraceModuleAlreadyImportedException,
    AutoTraceModuleAlreadyImportedWarning,
    LogfireFinder,
)
from logfire._internal.auto_trace.import_hook import LogfireLoader
from logfire._internal.auto_trace.rewrite_ast import rewrite_ast
from logfire.testing import TestExporter


def test_auto_trace_sample(exporter: TestExporter) -> None:
    meta_path = sys.meta_path.copy()

    logfire.with_tags('testing', 'auto-tracing').install_auto_tracing('tests.auto_trace_samples', min_duration=0)
    # Check that having multiple LogfireFinders doesn't break things
    logfire.install_auto_tracing('tests.blablabla', min_duration=0)

    assert sys.meta_path[2:] == meta_path
    finder = sys.meta_path[1]
    assert isinstance(finder, LogfireFinder)

    assert finder.modules_filter(AutoTraceModule('tests.auto_trace_samples', '<filename>'))
    assert finder.modules_filter(AutoTraceModule('tests.auto_trace_samples.foo', '<filename>'))
    assert finder.modules_filter(AutoTraceModule('tests.auto_trace_samples.bar.baz', '<filename>'))
    assert not finder.modules_filter(AutoTraceModule('tests', '<filename>'))
    assert not finder.modules_filter(AutoTraceModule('tests_auto_trace_samples', '<filename>'))
    assert not finder.modules_filter(AutoTraceModule('tests.auto_trace_samples_foo', '<filename>'))

    from tests.auto_trace_samples import foo

    # Check ignoring imported modules
    logfire.install_auto_tracing('tests.auto_trace_samples', check_imported_modules='ignore', min_duration=0)

    loader = foo.__loader__
    assert isinstance(loader, LogfireLoader)
    # The exact plain loader here isn't that essential.
    assert isinstance(loader.plain_spec.loader, SourceFileLoader)
    assert loader.plain_spec.name == foo.__name__ == foo.__spec__.name == 'tests.auto_trace_samples.foo'

    assert (
        importlib.resources.files('tests.auto_trace_samples') / 'dir/resource.txt'
    ).read_text() == 'example resource\n'
    if sys.version_info[:2] >= (3, 12):
        # https://docs.python.org/3/library/importlib.resources.html#module-importlib.resources
        # Changed in version 3.12: ... anchor can now be a non-package module
        # (this is actually the case that triggers a bug that needed fixing)
        assert (
            importlib.resources.files('tests.auto_trace_samples.foo') / 'dir/resource.txt'
        ).read_text() == 'example resource\n'

    with pytest.raises(IndexError):  # foo.bar intentionally raises an error to test that it's recorded below
        asyncio.run(foo.bar())

    # Simulate `python -m tests.auto_trace_samples`
    runpy.run_module('tests.auto_trace_samples')

    assert exporter.exported_spans[0].instrumentation_scope.name == 'logfire.auto_tracing'  # type: ignore

    assert exporter.exported_spans_as_dict(_include_pending_spans=True, _strip_function_qualname=False) == snapshot(
        [
            {
                'name': 'Calling tests.auto_trace_samples.foo.bar',
                'context': {'trace_id': 1, 'span_id': 2, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 1000000000,
                'end_time': 1000000000,
                'attributes': {
                    'code.filepath': 'foo.py',
                    'code.lineno': 123,
                    'code.function': 'bar',
                    'logfire.msg_template': 'Calling tests.auto_trace_samples.foo.bar',
                    'logfire.tags': ('testing', 'auto-tracing'),
                    'logfire.msg': 'Calling tests.auto_trace_samples.foo.bar',
                    'logfire.span_type': 'pending_span',
                    'logfire.pending_parent_id': '0000000000000000',
                },
            },
            {
                'name': 'Calling tests.auto_trace_samples.foo.async_gen.<locals>.inner',
                'context': {'trace_id': 1, 'span_id': 4, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'foo.py',
                    'code.lineno': 123,
                    'code.function': 'async_gen.<locals>.inner',
                    'logfire.msg_template': 'Calling tests.auto_trace_samples.foo.async_gen.<locals>.inner',
                    'logfire.tags': ('testing', 'auto-tracing'),
                    'logfire.span_type': 'pending_span',
                    'logfire.msg': 'Calling tests.auto_trace_samples.foo.async_gen.<locals>.inner',
                    'logfire.pending_parent_id': '0000000000000001',
                },
            },
            {
                'name': 'Calling tests.auto_trace_samples.foo.async_gen.<locals>.inner',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 2000000000,
                'end_time': 3000000000,
                'attributes': {
                    'code.filepath': 'foo.py',
                    'code.lineno': 123,
                    'code.function': 'async_gen.<locals>.inner',
                    'logfire.msg_template': 'Calling tests.auto_trace_samples.foo.async_gen.<locals>.inner',
                    'logfire.tags': ('testing', 'auto-tracing'),
                    'logfire.span_type': 'span',
                    'logfire.msg': 'Calling tests.auto_trace_samples.foo.async_gen.<locals>.inner',
                },
            },
            {
                'name': 'Calling tests.auto_trace_samples.foo.bar',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 5000000000,
                'attributes': {
                    'code.filepath': 'foo.py',
                    'code.lineno': 123,
                    'code.function': 'bar',
                    'logfire.msg_template': 'Calling tests.auto_trace_samples.foo.bar',
                    'logfire.tags': ('testing', 'auto-tracing'),
                    'logfire.span_type': 'span',
                    'logfire.msg': 'Calling tests.auto_trace_samples.foo.bar',
                    'logfire.level_num': 17,
                    'logfire.exception.fingerprint': '0000000000000000000000000000000000000000000000000000000000000000',
                },
                'events': [
                    {
                        'name': 'exception',
                        'timestamp': 4000000000,
                        'attributes': {
                            'exception.type': 'IndexError',
                            'exception.message': 'list index out of range',
                            'exception.stacktrace': 'IndexError: list index out of range',
                            'exception.escaped': 'True',
                        },
                    }
                ],
            },
            {
                'name': 'Calling tests.auto_trace_samples.__main__.main',
                'context': {'trace_id': 2, 'span_id': 6, 'is_remote': False},
                'parent': {'trace_id': 2, 'span_id': 5, 'is_remote': False},
                'start_time': 6000000000,
                'end_time': 6000000000,
                'attributes': {
                    'code.filepath': '__main__.py',
                    'code.lineno': 123,
                    'code.function': 'main',
                    'logfire.msg_template': 'Calling tests.auto_trace_samples.__main__.main',
                    'logfire.span_type': 'pending_span',
                    'logfire.msg': 'Calling tests.auto_trace_samples.__main__.main',
                    'logfire.pending_parent_id': '0000000000000000',
                },
            },
            {
                'name': 'Calling tests.auto_trace_samples.__main__.main',
                'context': {'trace_id': 2, 'span_id': 5, 'is_remote': False},
                'parent': None,
                'start_time': 6000000000,
                'end_time': 7000000000,
                'attributes': {
                    'code.filepath': '__main__.py',
                    'code.lineno': 123,
                    'code.function': 'main',
                    'logfire.msg_template': 'Calling tests.auto_trace_samples.__main__.main',
                    'logfire.span_type': 'span',
                    'logfire.msg': 'Calling tests.auto_trace_samples.__main__.main',
                },
            },
        ]
    )

    if sys.version_info >= (3, 12):
        from tests.auto_trace_samples import param_spec

        assert param_spec.check_param_spec_syntax(1, 2, a=3, b=4) == ((1, 2), {'a': 3, 'b': 4})  # type: ignore


def test_check_already_imported() -> None:
    # Check that nothing gets imported during this test,
    # because we don't want anything to get auto-traced here.
    imported_modules = set(sys.modules.items())

    meta_path = sys.meta_path.copy()

    with pytest.raises(AutoTraceModuleAlreadyImportedException, match=r"The module 'tests.*' matches modules to trace"):
        logfire.install_auto_tracing(['tests'], min_duration=0)

    with pytest.raises(ValueError):
        logfire.install_auto_tracing(['tests'], check_imported_modules='other', min_duration=0)  # type: ignore

    # No tracing installed.
    assert sys.meta_path == meta_path

    with pytest.warns(AutoTraceModuleAlreadyImportedWarning, match=r"The module 'tests.*' matches modules to trace"):
        logfire.install_auto_tracing(['tests'], check_imported_modules='warn', min_duration=0)

    # The tracing was installed, undo it.
    assert sys.meta_path[1:] == meta_path
    sys.meta_path = meta_path

    assert set(sys.modules.items()) == imported_modules


# language=Python
nested_sample = '''
def func():
    """A docstring"""

    x = 1

    class Class:
        x = 2

        def method(self):
            y = 3
            return y

        async def method2(self):
            class Class2:
                z = 4

                async def method3(self):
                    a = 5
                    return a
            return Class2().method3()

    return (x, Class)

class Class3:
    x = 6

    def method4(self):
        b = 7
        return b

def only_docstring_function():
    """Empty body"""

def only_pass_function():
    """Trivial body"""
    pass

def only_ellipsis_function():
    ...
'''


def test_rewrite_ast():
    context_factories: list[Callable[..., AbstractContextManager[Any]]] = []
    tree = rewrite_ast(
        ast.parse(nested_sample),
        'foo.py',
        'logfire_span',
        'module.name',
        DEFAULT_LOGFIRE_INSTANCE,
        context_factories,
        min_duration=0,
    )
    result = '''
def func():
    """A docstring"""
    with logfire_span[3]():
        x = 1

        class Class:
            x = 2

            def method(self):
                with logfire_span[0]():
                    y = 3
                    return y

            async def method2(self):
                with logfire_span[2]():

                    class Class2:
                        z = 4

                        async def method3(self):
                            with logfire_span[1]():
                                a = 5
                                return a
                    return Class2().method3()
        return (x, Class)

class Class3:
    x = 6

    def method4(self):
        with logfire_span[4]():
            b = 7
            return b

def only_docstring_function():
    """Empty body"""

def only_pass_function():
    """Trivial body"""
    pass

def only_ellipsis_function():
    ...
'''

    assert ast.unparse(tree).strip() == result.strip()

    assert [f.args for f in context_factories] == snapshot(  # type: ignore
        [
            (
                'Calling module.name.func.<locals>.Class.method',
                {
                    'code.filepath': 'foo.py',
                    'code.lineno': 10,
                    'code.function': 'func.<locals>.Class.method',
                    'logfire.msg_template': 'Calling module.name.func.<locals>.Class.method',
                },
            ),
            (
                'Calling module.name.func.<locals>.Class.method2.<locals>.Class2.method3',
                {
                    'code.filepath': 'foo.py',
                    'code.lineno': 18,
                    'code.function': 'func.<locals>.Class.method2.<locals>.Class2.method3',
                    'logfire.msg_template': 'Calling module.name.func.<locals>.Class.method2.<locals>.Class2.method3',
                },
            ),
            (
                'Calling module.name.func.<locals>.Class.method2',
                {
                    'code.filepath': 'foo.py',
                    'code.lineno': 14,
                    'code.function': 'func.<locals>.Class.method2',
                    'logfire.msg_template': 'Calling module.name.func.<locals>.Class.method2',
                },
            ),
            (
                'Calling module.name.func',
                {
                    'code.filepath': 'foo.py',
                    'code.lineno': 2,
                    'code.function': 'func',
                    'logfire.msg_template': 'Calling module.name.func',
                },
            ),
            (
                'Calling module.name.Class3.method4',
                {
                    'code.filepath': 'foo.py',
                    'code.lineno': 28,
                    'code.function': 'Class3.method4',
                    'logfire.msg_template': 'Calling module.name.Class3.method4',
                },
            ),
        ]
    )


def test_parts_start_with():
    for mod in [
        'foo',
        'foo.spam',
        'bar',
        'bar.spam',
        'xxx',
        'xxx.spam',
    ]:
        assert AutoTraceModule(mod, None).parts_start_with(['foo', 'bar', 'x+'])

    for mod in [
        'spam',
        'spam.foo',
        'spam.bar',
        'spam.bar.foo',
        'spam.foo.bar',
        'spam.xxx',
    ]:
        assert not AutoTraceModule(mod, None).parts_start_with(['foo', 'bar', 'x+'])


# language=Python
no_auto_trace_sample = """
from logfire import no_auto_trace


@str
def traced_func():
    async def inner():
        return 1
    return inner


@str
@no_auto_trace
@str
def not_traced_func():
    async def inner():
        return 1
    return inner


@str
class TracedClass:
    async def traced_method(self):
        return 1

    @no_auto_trace
    def not_traced_method(self):
        return 1


@no_auto_trace
@str
class NotTracedClass:
    async def would_be_traced_method(self):
        def inner():
            return 1
        return inner

    @no_auto_trace
    def definitely_not_traced_method(self):
        return 1
"""


def get_calling_strings(sample: str):
    context_factories: list[Callable[..., AbstractContextManager[Any]]] = []
    rewrite_ast(
        ast.parse(sample),
        'foo.py',
        'logfire_span',
        'module.name',
        DEFAULT_LOGFIRE_INSTANCE,
        context_factories,
        min_duration=0,
    )
    return {f.args[0] for f in context_factories}  # type: ignore


def test_no_auto_trace():
    filtered_calling_strings = {
        'Calling module.name.traced_func',
        'Calling module.name.traced_func.<locals>.inner',
        'Calling module.name.TracedClass.traced_method',
    }

    all_calling_strings = {
        'Calling module.name.not_traced_func',
        'Calling module.name.TracedClass.traced_method',
        'Calling module.name.NotTracedClass.would_be_traced_method',
        'Calling module.name.not_traced_func.<locals>.inner',
        'Calling module.name.traced_func',
        'Calling module.name.NotTracedClass.would_be_traced_method.<locals>.inner',
        'Calling module.name.traced_func.<locals>.inner',
        'Calling module.name.TracedClass.not_traced_method',
        'Calling module.name.NotTracedClass.definitely_not_traced_method',
    }
    assert filtered_calling_strings < all_calling_strings

    # @no_auto_trace and @logfire.no_auto_trace have the same effect
    assert get_calling_strings(no_auto_trace_sample) == filtered_calling_strings
    assert (
        get_calling_strings(no_auto_trace_sample.replace('@no_auto_trace', '@logfire.no_auto_trace'))
        == filtered_calling_strings
    )

    # But @other or @other.no_auto_trace have no effect
    assert get_calling_strings(no_auto_trace_sample.replace('no_auto_trace', 'other')) == all_calling_strings
    assert (
        get_calling_strings(no_auto_trace_sample.replace('@no_auto_trace', '@other.no_auto_trace'))
        == all_calling_strings
    )


generators_sample = """
def make_gen():
    def gen():
        async def foo():
            async def bar():
                return lambda: (yield 1)
            yield bar()
        yield from foo()
    return gen
"""


def test_generators():
    assert get_calling_strings(generators_sample) == {
        'Calling module.name.make_gen',
        'Calling module.name.make_gen.<locals>.gen.<locals>.foo.<locals>.bar',
    }


def test_min_duration(exporter: TestExporter):
    logfire.install_auto_tracing('tests.auto_trace_samples.simple_nesting', min_duration=5)

    from tests.auto_trace_samples import simple_nesting

    assert simple_nesting.func1() == 42

    # The first time the functions are called, we only measure their durations,
    # so no spans are created.
    assert exporter.exported_spans == []

    assert simple_nesting.func1() == 42

    # In the first run, func1 and func2 are found to take at least 5 seconds,
    # (because the timestamp generator is advanced when measuring the duration)
    # so now they have spans, but func3 and func4 are still too short.
    assert exporter.exported_spans_as_dict() == snapshot(
        [
            {
                'name': 'Calling tests.auto_trace_samples.simple_nesting.func2',
                'context': {'trace_id': 1, 'span_id': 3, 'is_remote': False},
                'parent': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'start_time': 10000000000,
                'end_time': 15000000000,
                'attributes': {
                    'code.filepath': 'simple_nesting.py',
                    'code.lineno': 123,
                    'code.function': 'func2',
                    'logfire.msg_template': 'Calling tests.auto_trace_samples.simple_nesting.func2',
                    'logfire.span_type': 'span',
                    'logfire.msg': 'Calling tests.auto_trace_samples.simple_nesting.func2',
                },
            },
            {
                'name': 'Calling tests.auto_trace_samples.simple_nesting.func1',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 9000000000,
                'end_time': 16000000000,
                'attributes': {
                    'code.filepath': 'simple_nesting.py',
                    'code.lineno': 123,
                    'code.function': 'func1',
                    'logfire.msg_template': 'Calling tests.auto_trace_samples.simple_nesting.func1',
                    'logfire.span_type': 'span',
                    'logfire.msg': 'Calling tests.auto_trace_samples.simple_nesting.func1',
                },
            },
        ]
    )


def test_wrong_type_modules():
    with pytest.raises(TypeError, match='modules must be a list of strings or a callable'):
        logfire.install_auto_tracing(123, min_duration=0)  # type: ignore


def _load_temp_module(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    source: str,
) -> Any:
    import importlib

    module_file = tmp_path / f'{name}.py'
    module_file.write_text(source, encoding='utf-8')
    monkeypatch.setattr(sys, 'path', [str(tmp_path), *sys.path])
    sys.modules.pop(name, None)
    try:
        return importlib.import_module(name)
    finally:
        sys.modules.pop(name, None)


def test_auto_trace_extract_args_and_record_return(
    exporter: TestExporter,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module_name = 'auto_trace_args_return_sample'
    logfire.install_auto_tracing(
        [module_name],
        min_duration=0,
        extract_args=True,
        record_return=True,
    )
    mod = _load_temp_module(
        tmp_path,
        monkeypatch,
        module_name,
        """
calls = 0

def inc_once() -> int:
    global calls
    calls += 1
    return calls

def compute(a: int, /, b: int = 10, *args: int, password: str, **kwargs: str) -> dict[str, int]:
    total = a + b + sum(args)
    return {'total': total, 'extra': len(kwargs)}

def no_params() -> int:
    return inc_once()

def bare_return(flag: bool):
    if flag:
        return
    return 'done'

def implicit_none(flag: bool):
    if flag:
        x = 1
        assert x == 1

def may_fail(x: int) -> int:
    if x < 0:
        raise ValueError('bad')
    return x * 2

def outer(x: int) -> int:
    class LocalHelper:
        def helper(self, z: int) -> int:
            return z + 2

    def inner(y: int) -> int:
        return LocalHelper().helper(y)

    async def unused_nested_async(w: int) -> int:
        return w

    assert unused_nested_async is not None
    return inner(x) * 10

finally_ran = False

def finally_cleanup() -> int:
    global finally_ran
    try:
        return 1
    finally:
        finally_ran = True

def finally_raises() -> int:
    try:
        return 1
    finally:
        raise ValueError('finally failed')

def shadow_base_exception(BaseException: int = 1) -> int:
    raise ValueError(f'shadowed {BaseException}')
""",
    )

    assert mod.compute(1, 2, 3, 4, password='secret-value', env='prod') == {'total': 10, 'extra': 1}
    assert mod.no_params() == 1
    assert mod.calls == 1
    assert mod.bare_return(True) is None
    assert mod.implicit_none(True) is None
    with pytest.raises(ValueError, match='bad'):
        mod.may_fail(-1)
    assert mod.outer(5) == 70
    assert mod.finally_cleanup() == 1
    assert mod.finally_ran is True
    with pytest.raises(ValueError, match='finally failed'):
        mod.finally_raises()
    with pytest.raises(ValueError, match='shadowed 9'):
        mod.shadow_base_exception(9)

    spans = exporter.exported_spans_as_dict(_strip_function_qualname=False)
    by_name = {s['name']: s['attributes'] for s in spans}

    compute_attrs = by_name[f'Calling {module_name}.compute']
    assert compute_attrs['a'] == 1
    assert compute_attrs['b'] == 2
    assert compute_attrs['args'] == '[3,4]'
    assert compute_attrs['password'] == "[Scrubbed due to 'password']"
    assert compute_attrs['kwargs'] == '{"env":"prod"}'
    assert compute_attrs['return'] == '{"total":10,"extra":1}'

    no_params_attrs = by_name[f'Calling {module_name}.no_params']
    assert no_params_attrs['return'] == 1

    bare_attrs = by_name[f'Calling {module_name}.bare_return']
    assert bare_attrs['flag'] is True
    assert 'return' in bare_attrs and bare_attrs['return'] == 'null'

    implicit_attrs = by_name[f'Calling {module_name}.implicit_none']
    assert implicit_attrs['flag'] is True
    assert 'return' in implicit_attrs and implicit_attrs['return'] == 'null'

    fail_attrs = by_name[f'Calling {module_name}.may_fail']
    assert fail_attrs['x'] == -1
    assert 'return' not in fail_attrs

    inner_attrs = by_name[f'Calling {module_name}.outer.<locals>.inner']
    outer_attrs = by_name[f'Calling {module_name}.outer']
    assert inner_attrs['y'] == 5
    assert inner_attrs['return'] == 7
    assert outer_attrs['x'] == 5
    assert outer_attrs['return'] == 70
    assert by_name[f'Calling {module_name}.finally_cleanup']['return'] == 1
    assert 'return' not in by_name[f'Calling {module_name}.finally_raises']
    shadow_attrs = by_name[f'Calling {module_name}.shadow_base_exception']
    assert shadow_attrs['BaseException'] == 9
    assert 'return' not in shadow_attrs


def test_auto_trace_async_extract_args_and_record_return(
    exporter: TestExporter,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module_name = 'auto_trace_async_args_return_sample'
    logfire.install_auto_tracing(
        [module_name],
        min_duration=0,
        extract_args=True,
        record_return=True,
    )
    mod = _load_temp_module(
        tmp_path,
        monkeypatch,
        module_name,
        """
async def fetch_value(x: int) -> int:
    return x + 1

async def combine(x: int, y: int = 2) -> int:
    return await fetch_value(x) * y
""",
    )

    assert asyncio.run(mod.combine(4)) == 10
    spans = exporter.exported_spans_as_dict(_strip_function_qualname=False)
    by_name = {s['name']: s['attributes'] for s in spans}
    assert by_name[f'Calling {module_name}.fetch_value']['x'] == 4
    assert by_name[f'Calling {module_name}.fetch_value']['return'] == 5
    assert by_name[f'Calling {module_name}.combine']['x'] == 4
    assert by_name[f'Calling {module_name}.combine']['y'] == 2
    assert by_name[f'Calling {module_name}.combine']['return'] == 10


def test_auto_trace_min_duration_with_args_and_return(
    exporter: TestExporter,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module_name = 'auto_trace_min_duration_args_return_sample'
    logfire.install_auto_tracing(
        [module_name],
        min_duration=3,
        extract_args=True,
        record_return=True,
    )
    mod = _load_temp_module(
        tmp_path,
        monkeypatch,
        module_name,
        """
def inner_leaf(v: int) -> int:
    return v + 1

def slow_add(x: int, y: int) -> int:
    return inner_leaf(x) + y
""",
    )

    assert mod.slow_add(2, 3) == 6
    assert exporter.exported_spans == []

    assert mod.slow_add(10, 20) == 31
    spans = exporter.exported_spans_as_dict(_strip_function_qualname=False)
    assert len(spans) == 1
    attrs = spans[0]['attributes']
    assert attrs['x'] == 10
    assert attrs['y'] == 20
    assert attrs['return'] == 31
