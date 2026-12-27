from __future__ import annotations

import ast
import uuid
from collections import deque
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any, TypeVar, cast

import logfire

from ..ast_utils import BaseTransformer, LogfireArgs

if TYPE_CHECKING:
    from ..main import Logfire


def compile_source(
    tree: ast.AST,
    filename: str,
    module_name: str,
    logfire_instance: Logfire,
    min_duration: int,
    extract_args: bool = False,
    record_return: bool = False,
) -> Callable[[dict[str, Any]], None]:
    """Compile a modified AST of the module's source code in the module's namespace.

    Returns a function which accepts module globals and executes the compiled code.

    The modified AST wraps the body of every function definition in `with context_factories[index]():`.
    `context_factories` is added to the module's namespace as `logfire_<uuid>`.
    `index` is a different constant number for each function definition.
    `context_factories[index]` is one of these:
        - `partial(logfire_instance._fast_span, name, attributes)` where the name and attributes
            are constructed from `filename`, `module_name`, attributes of `logfire_instance`,
            and the qualified name and line number of the current function.
        - `MeasureTime`, a class that measures the time elapsed. If it exceeds `min_duration`,
            then `context_factories[index]` is replaced with the `partial` above.
    If `min_duration` is greater than 0, then `context_factories[index]` is initially `MeasureTime`.
    Otherwise, it's initially the `partial` above.
    """
    logfire_name = f'logfire_{uuid.uuid4().hex}'
    context_factories: list[Callable[..., AbstractContextManager[Any]]] = []
    tree = rewrite_ast(
        tree,
        filename,
        logfire_name,
        module_name,
        logfire_instance,
        context_factories,
        min_duration,
        extract_args=extract_args,
        record_return=record_return,
    )
    assert isinstance(tree, ast.Module)  # for type checking
    # dont_inherit=True is necessary to prevent the module from inheriting the __future__ import from this module.
    code = compile(tree, filename, 'exec', dont_inherit=True)

    def execute(globs: dict[str, Any]):
        globs[logfire_name] = context_factories
        if record_return:
            globs[f'{logfire_name}_record_return'] = _record_return_attribute
        exec(code, globs, globs)

    return execute


def rewrite_ast(
    tree: ast.AST,
    filename: str,
    logfire_name: str,
    module_name: str,
    logfire_instance: Logfire,
    context_factories: list[Callable[..., AbstractContextManager[Any]]],
    min_duration: int,
    extract_args: bool = False,
    record_return: bool = False,
) -> ast.AST:
    logfire_args = LogfireArgs(logfire_instance._tags, logfire_instance._sample_rate)  # pyright: ignore[reportPrivateUsage]
    transformer = AutoTraceTransformer(
        logfire_args, logfire_name, filename, module_name, logfire_instance, context_factories, min_duration
    )
    transformer.extract_args = extract_args
    transformer.record_return = record_return
    return transformer.visit(tree)


@dataclass
class AutoTraceTransformer(BaseTransformer):
    """Trace all encountered functions except those explicitly marked with `@no_auto_trace`."""

    logfire_instance: Logfire
    context_factories: list[Callable[..., AbstractContextManager[Any]]]
    min_duration: int
    extract_args: bool = False
    record_return: bool = False

    def check_no_auto_trace(self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> bool:
        """Return true if the node has a `@no_auto_trace` or `@logfire.no_auto_trace` decorator."""
        return any(
            (
                isinstance(node, ast.Name)
                and node.id == no_auto_trace.__name__
                or (
                    isinstance(node, ast.Attribute)
                    and node.attr == no_auto_trace.__name__
                    and isinstance(node.value, ast.Name)
                    and node.value.id == logfire.__name__
                )
            )
            for node in node.decorator_list
        )

    def visit_ClassDef(self, node: ast.ClassDef):
        if self.check_no_auto_trace(node):
            return node

        return super().visit_ClassDef(node)

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef):
        if self.check_no_auto_trace(node):
            return node

        return super().visit_FunctionDef(node)

    def rewrite_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef, qualname: str) -> ast.AST:
        if has_yield(node):
            return node

        transformed = super().rewrite_function(node, qualname)
        if transformed is node or not self.record_return:
            return transformed

        assert isinstance(transformed, (ast.FunctionDef, ast.AsyncFunctionDef))
        with_stmt = transformed.body[-1]
        assert isinstance(with_stmt, ast.With)
        span_var = f'{self.logfire_method_name}_span'
        ret_var = f'{self.logfire_method_name}_ret'
        failed_var = f'{self.logfire_method_name}_failed'
        record_fn = f'{self.logfire_method_name}_record_return'
        with_stmt.items[0].optional_vars = ast.Name(id=span_var, ctx=ast.Store())
        with_stmt.body = _wrap_return_recording(with_stmt.body, span_var, ret_var, failed_var, record_fn, with_stmt)
        return ast.fix_missing_locations(transformed)

    def logfire_method_call_node(self, node: ast.FunctionDef | ast.AsyncFunctionDef, qualname: str) -> ast.Call:
        # See the exec_source docstring
        index = len(self.context_factories)
        param_names = _extract_param_names(node.args) if self.extract_args else []
        span_factory = partial(
            self._span_factory_method(param_names), *self.logfire_method_arg_values(qualname, node.lineno)
        )
        if self.min_duration > 0:
            config = self.logfire_instance._config  # pyright: ignore[reportPrivateUsage]

            # Local vars for fast access
            timer = config.advanced.ns_timestamp_generator
            min_duration = self.min_duration

            # This needs to be as fast as possible since it's the cost of auto-tracing a function
            # that never actually gets instrumented because its calls are all faster than `min_duration`.
            class MeasureTime:
                __slots__ = 'start'

                def __init__(_self, *_args: Any) -> None:
                    pass

                def __enter__(_self):
                    _self.start = timer()

                def __exit__(_self, *_):
                    if timer() - _self.start >= min_duration:
                        self.context_factories[index] = span_factory

            self.context_factories.append(MeasureTime)
        else:
            self.context_factories.append(span_factory)

        call_args: list[ast.expr] = (
            [
                ast.Dict(
                    keys=[ast.Constant(value=name) for name in param_names],
                    values=[ast.Name(id=name, ctx=ast.Load()) for name in param_names],
                )
            ]
            if param_names
            else []
        )

        # This node means:
        #   context_factories[index]()  (or context_factories[index]({...}) when extract_args=True)
        # where `context_factories` is a global variable with the name `self.logfire_method_name`
        # pointing to the `self.context_factories` list.
        return ast.Call(
            func=ast.Subscript(
                value=ast.Name(id=self.logfire_method_name, ctx=ast.Load()),
                slice=ast.Index(value=ast.Constant(value=index)),  # pyright: ignore[reportDeprecated]
                ctx=ast.Load(),
            ),
            args=call_args,
            keywords=[],
        )

    def _span_factory_method(self, param_names: list[str]) -> Callable[..., Any]:
        if param_names:
            return self.logfire_instance._instrument_span_with_args  # pyright: ignore[reportPrivateUsage]
        return self.logfire_instance._fast_span  # pyright: ignore[reportPrivateUsage]


T = TypeVar('T')


def no_auto_trace(x: T) -> T:
    """Decorator to prevent a function/class from being traced by `logfire.install_auto_tracing`.

    This is useful for small functions that are called very frequently and would generate too much noise.

    The decorator is detected at import time.
    Only `@no_auto_trace` or `@logfire.no_auto_trace` are supported.
    Renaming/aliasing either the function or module won't work.
    Neither will calling this indirectly via another function.

    Any decorated function, or any function defined anywhere inside a decorated function/class,
    will be completely ignored by `logfire.install_auto_tracing`.

    This decorator simply returns the argument unchanged, so there is zero runtime overhead.
    """
    return x  # pragma: no cover


def has_yield(node: ast.AST):
    queue = deque([node])
    while queue:
        node = queue.popleft()
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.Yield, ast.YieldFrom)):
                return True
            if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                queue.append(child)


def _record_return_attribute(span: Any, value: Any) -> None:
    from ..main import FastLogfireSpan, set_user_attributes_on_raw_span

    if isinstance(span, FastLogfireSpan):
        set_user_attributes_on_raw_span(span._span, {'return': value})  # pyright: ignore[reportPrivateUsage, reportArgumentType]


def _extract_param_names(args: ast.arguments) -> list[str]:
    names = [arg.arg for arg in (*args.posonlyargs, *args.args)]
    if args.vararg is not None:
        names.append(args.vararg.arg)
    names.extend(arg.arg for arg in args.kwonlyargs)
    if args.kwarg is not None:
        names.append(args.kwarg.arg)
    return names


def _make_record_call(record_fn: str, span_var: str, value_expr: ast.expr, loc_node: ast.AST) -> ast.Expr:
    call = ast.Call(
        func=ast.Name(id=record_fn, ctx=ast.Load()),
        args=[ast.Name(id=span_var, ctx=ast.Load()), value_expr],
        keywords=[],
    )
    return ast.copy_location(ast.Expr(value=call), loc_node)


def _wrap_return_recording(
    body: list[ast.stmt],
    span_var: str,
    ret_var: str,
    failed_var: str,
    record_fn: str,
    loc_node: ast.AST,
) -> list[ast.stmt]:
    rewriter = _ReturnRewriter(ret_var)
    rewritten_body: list[ast.stmt] = []
    for stmt in body:
        res: Any = rewriter.visit(stmt)
        if isinstance(res, list):
            rewritten_body.extend(cast('list[ast.stmt]', res))
        else:
            rewritten_body.append(res)

    init_ret = ast.copy_location(
        ast.Assign(targets=[ast.Name(id=ret_var, ctx=ast.Store())], value=ast.Constant(value=None)),
        loc_node,
    )
    init_failed = ast.copy_location(
        ast.Assign(targets=[ast.Name(id=failed_var, ctx=ast.Store())], value=ast.Constant(value=False)),
        loc_node,
    )
    mark_failed = ast.copy_location(
        ast.Assign(targets=[ast.Name(id=failed_var, ctx=ast.Store())], value=ast.Constant(value=True)),
        loc_node,
    )
    reraise = ast.copy_location(ast.Raise(exc=None, cause=None), loc_node)
    handler = ast.copy_location(
        ast.ExceptHandler(
            type=ast.Name(id='BaseException', ctx=ast.Load()),
            name=None,
            body=[mark_failed, reraise],
        ),
        loc_node,
    )
    record_call = _make_record_call(record_fn, span_var, ast.Name(id=ret_var, ctx=ast.Load()), loc_node)
    final_check = ast.copy_location(
        ast.If(
            test=ast.UnaryOp(op=ast.Not(), operand=ast.Name(id=failed_var, ctx=ast.Load())),
            body=[record_call],
            orelse=[],
        ),
        loc_node,
    )
    try_stmt = ast.copy_location(
        ast.Try(
            body=rewritten_body,
            handlers=[handler],
            orelse=[],
            finalbody=[final_check],
        ),
        loc_node,
    )
    return [init_ret, init_failed, try_stmt]


@dataclass
class _ReturnRewriter(ast.NodeTransformer):
    ret_var: str

    def generic_visit(self, node: ast.AST) -> ast.AST:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return node
        return super().generic_visit(node)

    def visit_Return(self, node: ast.Return) -> list[ast.stmt]:
        ret_assign = ast.copy_location(
            ast.Assign(
                targets=[ast.Name(id=self.ret_var, ctx=ast.Store())],
                value=node.value if node.value is not None else ast.Constant(value=None),
            ),
            node,
        )
        new_return = ast.copy_location(
            ast.Return(value=ast.Name(id=self.ret_var, ctx=ast.Load()) if node.value is not None else None),
            node,
        )
        return [ret_assign, new_return]
