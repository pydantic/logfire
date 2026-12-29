# No from __future__ import annotations here
# because it breaks `ctx: Context` being recognised by `@fastmcp.tool()` properly.

import asyncio
import os
from contextlib import asynccontextmanager
from importlib import import_module
from typing import TYPE_CHECKING

import anyio
import pytest
from dirty_equals import IsInt, IsPartialDict, IsStr
from inline_snapshot import snapshot

import logfire
from logfire._internal.exporters.test import TestExporter
from tests.otel_integrations.test_openai_agents import simplify_spans

# The installed AI frameworks require Pydantic 2.12; skip before importing MCP.
pytest.importorskip('pydantic', minversion='2.12')
# These snapshots exercise Logfire's MCP 1 instrumentation; MCP 2 has its own tests.
try:
    import_module('mcp.shared.session')
except ModuleNotFoundError as exc:
    if exc.name not in {'mcp', 'mcp.shared', 'mcp.shared.session'}:
        raise
    pytest.skip('Requires MCP 1', allow_module_level=True)

if TYPE_CHECKING:
    from typing import Any as Context
else:
    Context = import_module('mcp.server.fastmcp').Context

try:
    from agents import Agent, Runner, trace
    from agents.mcp.server import _MCPServerWithClientSession  # type: ignore

    types = import_module('mcp.types')
    FastMCP = import_module('mcp.server.fastmcp').FastMCP
    from mcp.shared.memory import create_client_server_memory_streams
except ImportError:
    if TYPE_CHECKING:
        assert False

os.environ.setdefault('OPENAI_API_KEY', 'foo')
os.environ['OPENAI_DEFAULT_MODEL'] = 'gpt-4o'


@pytest.mark.anyio
@pytest.mark.parametrize('logger_name', [None, '', 'my_logger', '{data}', '{missing!r:>20}', 'unmatched {'])
async def test_mcp_logger_is_data(exporter: TestExporter, logger_name: str | None):
    """Server logger names must remain literal data, never message format syntax."""
    fastmcp = FastMCP()

    async def emit_log(ctx: Context) -> str:
        await ctx.log('info', 'hello', logger_name=logger_name)
        return 'done'

    fastmcp.tool()(emit_log)
    ClientSession = import_module('mcp.client.session').ClientSession
    async with create_client_server_memory_streams() as (client_streams, server_streams):
        async with anyio.create_task_group() as task_group:
            server = fastmcp._mcp_server
            task_group.start_soon(server.run, *server_streams, server.create_initialization_options())
            async with ClientSession(*client_streams) as session:
                await session.initialize()
                await session.call_tool('emit_log')
            task_group.cancel_scope.cancel()

    logs = [span for span in exporter.exported_spans_as_dict() if span['attributes'].get('logfire.span_type') == 'log']
    assert len(logs) == 1
    attributes = logs[0]['attributes']
    assert attributes['data'] == 'hello'
    if logger_name:
        assert logs[0]['name'] == attributes['logfire.msg_template'] == 'MCP server log from {logger}'
        assert attributes['logfire.msg'] == f'MCP server log from {logger_name}'
        assert attributes['logger'] == logger_name
    else:
        assert logs[0]['name'] == attributes['logfire.msg_template'] == attributes['logfire.msg'] == 'MCP server log'
        assert 'logger' not in attributes


@pytest.mark.anyio
@pytest.mark.parametrize(
    'tool_name', ['my_tool', '{request}', '{request.params.arguments[x]}', '{missing!r:>20}', 'unmatched {']
)
async def test_mcp_tool_name_is_data(exporter: TestExporter, tool_name: str):
    fastmcp = FastMCP()

    async def my_tool(x: int = 0) -> str:
        return 'done'

    fastmcp.tool(name=tool_name)(my_tool)
    ClientSession = import_module('mcp.client.session').ClientSession
    async with create_client_server_memory_streams() as (client_streams, server_streams):
        async with anyio.create_task_group() as task_group:
            server = fastmcp._mcp_server
            task_group.start_soon(server.run, *server_streams, server.create_initialization_options())
            async with ClientSession(*client_streams) as session:
                await session.initialize()
                await session.call_tool(tool_name, {'x': 1})
            task_group.cancel_scope.cancel()

    spans = [
        span
        for span in exporter.exported_spans_as_dict(parse_json_attributes=True)
        if span['attributes'].get('rpc.method') == 'tools/call'
    ]
    assert len(spans) == 1
    assert spans[0]['name'] == f'MCP request: tools/call {tool_name}'
    attributes = spans[0]['attributes']
    assert attributes['logfire.msg_template'] == 'MCP request: tools/call {request.params.name}'
    assert attributes['logfire.msg'] == f'MCP request: tools/call {tool_name}'
    assert attributes['request']['params']['name'] == tool_name


@pytest.mark.anyio
async def test_mcp_tool_error_marks_spans(exporter: TestExporter):
    fastmcp = FastMCP()

    async def failing_tool() -> str:
        raise ValueError('card declined')

    fastmcp.tool(name='failing_tool')(failing_tool)
    ClientSession = import_module('mcp.client.session').ClientSession
    async with create_client_server_memory_streams() as (client_streams, server_streams):
        async with anyio.create_task_group() as task_group:
            server = fastmcp._mcp_server
            task_group.start_soon(server.run, *server_streams, server.create_initialization_options())
            async with ClientSession(*client_streams) as session:
                await session.initialize()
                result = await session.call_tool('failing_tool', {})
                assert result.isError
            task_group.cancel_scope.cancel()
    spans = {
        span['name']: (span['attributes'].get('error.type'), span['attributes'].get('logfire.level_num'))
        for span in exporter.exported_spans_as_dict(parse_json_attributes=True)
        if span['name'] in ('MCP request: tools/call failing_tool', 'MCP server handle request: tools/call')
    }
    assert spans == snapshot(
        {
            'MCP request: tools/call failing_tool': ('tool_error', 17),
            'MCP server handle request: tools/call': ('tool_error', 17),
        }
    )


@pytest.mark.anyio
async def test_dict_meta_context(exporter: TestExporter):
    """A bare request type with `meta` as a plain dict still propagates the incoming trace context."""
    Server = import_module('mcp.server').Server
    traceparent = '00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01'
    params = types.RequestParams()
    params.meta = {'traceparent': traceparent}
    request = types.PingRequest(method='ping', params=params)

    class Responder:
        message_metadata = None

        async def respond(self, response: object) -> None:
            pass

    class ServerWithNoHandlers:
        request_handlers: dict[type, object] = {}

    await Server._handle_request(ServerWithNoHandlers(), Responder(), request, None, None, False)

    [span] = [s for s in exporter.exported_spans_as_dict() if s['name'] == 'MCP server handle request: ping']
    assert span['parent'] == {
        'trace_id': 0x4BF92F3577B34DA6A3CE929D0E0E4736,
        'span_id': 0x00F067AA0BA902B7,
        'is_remote': True,
    }


@pytest.mark.vcr()
@pytest.mark.anyio
async def test_mcp(exporter: TestExporter):
    logfire.instrument_openai_agents()

    fastmcp = FastMCP()

    async def random_number(ctx: Context) -> int:
        await ctx.info('Generating a random number')
        await ctx.log(
            'alert',
            'Dice broken! Improvising...',
            logger_name='my_logger',
        )
        return 4

    fastmcp.tool()(random_number)

    async with create_client_server_memory_streams() as (client_streams, server_streams):
        lowlevel_mcp = fastmcp._mcp_server
        asyncio.create_task(
            lowlevel_mcp.run(
                *server_streams,
                lowlevel_mcp.create_initialization_options(),
                raise_exceptions=True,
            )
        )

        class MyMCPServer(_MCPServerWithClientSession):
            @asynccontextmanager
            async def create_streams(self):
                yield client_streams

            @property
            def name(self):
                return 'MyMCPServer'

        async with MyMCPServer(cache_tools_list=False, client_session_timeout_seconds=1000) as openai_mcp_server:
            agent = Agent(name='Assistant', mcp_servers=[openai_mcp_server])
            with trace('my_trace', trace_id='trace_123'):
                result = await Runner.run(agent, 'Give me a random number')
            assert result.final_output == snapshot("Here's a random number for you: 4")

            assert openai_mcp_server.session
            params1 = types.RequestParams()
            params1.meta = {'foo': 'bar1'}
            params2 = types.RequestParams(_meta={'foo': 'bar2'})
            for params in (params1, params2):
                await openai_mcp_server.session.send_request(
                    types.ClientRequest(types.PingRequest(method='ping', params=params)), types.EmptyResult
                )

    # Agent span scheduling and call sites vary across supported Pydantic minors.
    # Match their generated IDs and times while checking the span contents.
    assert simplify_spans(exporter.exported_spans_as_dict(parse_json_attributes=True)) == snapshot(
        [
            {
                'name': 'MCP request: initialize',
                'context': {'trace_id': 1, 'span_id': 1, 'is_remote': False},
                'parent': None,
                'start_time': 1000000000,
                'end_time': 2000000000,
                'attributes': {
                    'code.filepath': 'session.py',
                    'code.function': 'initialize',
                    'code.lineno': 123,
                    'request': {
                        'method': 'initialize',
                        'params': IsPartialDict(),
                    },
                    'rpc.system': 'jsonrpc',
                    'rpc.jsonrpc.version': '2.0',
                    'rpc.method': 'initialize',
                    'logfire.msg_template': 'MCP request: initialize',
                    'logfire.msg': 'MCP request: initialize',
                    'logfire.span_type': 'span',
                    'response': IsPartialDict(),
                },
            },
            {
                'name': 'MCP server handle request: tools/list',
                'context': {'trace_id': 2, 'span_id': IsInt(), 'is_remote': False},
                'parent': {'trace_id': 2, 'span_id': IsInt(), 'is_remote': True},
                'start_time': IsInt(),
                'end_time': IsInt(),
                'attributes': {
                    'code.filepath': 'server.py',
                    'code.function': '_handle_message',
                    'code.lineno': 123,
                    'request': {
                        'method': 'tools/list',
                        'params': {
                            'task': None,
                            'meta': {
                                'progressToken': None,
                                'traceparent': IsStr(),
                            },
                            'cursor': None,
                        },
                        'jsonrpc': '2.0',
                        'id': 1,
                    },
                    'logfire.msg_template': 'MCP server handle request: tools/list',
                    'logfire.msg': 'MCP server handle request: tools/list',
                    'logfire.span_type': 'span',
                    'response': {
                        'meta': None,
                        'nextCursor': None,
                        'tools': [IsPartialDict()],
                    },
                },
            },
            {
                'name': 'MCP request: tools/list',
                'context': {'trace_id': 2, 'span_id': IsInt(), 'is_remote': False},
                'parent': {'trace_id': 2, 'span_id': IsInt(), 'is_remote': False},
                'start_time': IsInt(),
                'end_time': IsInt(),
                'attributes': {
                    'code.filepath': 'session.py',
                    'code.function': 'list_tools',
                    'code.lineno': 123,
                    'request': {
                        'method': 'tools/list',
                        'params': None,
                    },
                    'rpc.system': 'jsonrpc',
                    'rpc.jsonrpc.version': '2.0',
                    'rpc.method': 'tools/list',
                    'logfire.msg_template': 'MCP request: tools/list',
                    'logfire.msg': 'MCP request: tools/list',
                    'logfire.span_type': 'span',
                    'response': {
                        'meta': None,
                        'nextCursor': None,
                        'tools': [IsPartialDict()],
                    },
                },
            },
            {
                'name': 'MCP: list tools from server {server}',
                'context': {'trace_id': 2, 'span_id': IsInt(), 'is_remote': False},
                'parent': {'trace_id': 2, 'span_id': IsInt(), 'is_remote': False},
                'start_time': IsInt(),
                'end_time': IsInt(),
                'attributes': {
                    'code.filepath': IsStr(),
                    'code.function': IsStr(),
                    'code.lineno': 123,
                    'logfire.msg_template': 'MCP: list tools from server {server}',
                    'logfire.span_type': 'span',
                    'server': 'MyMCPServer',
                    'result': ['random_number'],
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'logfire.msg': 'MCP: list tools from server MyMCPServer',
                },
            },
            {
                'name': 'Responses API with {gen_ai.request.model!r}',
                'context': {'trace_id': 2, 'span_id': 17, 'is_remote': False},
                'parent': {'trace_id': 2, 'span_id': IsInt(), 'is_remote': False},
                'start_time': 13000000000,
                'end_time': 14000000000,
                'attributes': {
                    'code.filepath': '_asyncio.py',
                    'code.function': 'run_test',
                    'code.lineno': 123,
                    'gen_ai.request.model': 'gpt-4o',
                    'logfire.msg_template': 'Responses API with {gen_ai.request.model!r}',
                    'logfire.span_type': 'span',
                    'response_id': 'resp_67e6908455c48191a9de5131e91abcb805b6a918ffc4827a',
                    'gen_ai.response.id': 'resp_67e6908455c48191a9de5131e91abcb805b6a918ffc4827a',
                    'gen_ai.response.finish_reasons': ['tool_calls'],
                    'usage': {
                        'requests': 1,
                        'input_tokens': 51,
                        'output_tokens': 11,
                        'total_tokens': 62,
                        'input_tokens_details': {
                            'cache_write_tokens': 0,
                            'cached_tokens': 0,
                            'cache_write_tokens_details': None,
                        },
                        'output_tokens_details': {'reasoning_tokens': 0},
                    },
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.response.model': 'gpt-4o-2024-08-06',
                    'gen_ai.operation.name': 'chat',
                    'raw_input': [{'content': 'Give me a random number', 'role': 'user'}],
                    'events': [
                        {'event.name': 'gen_ai.user.message', 'content': 'Give me a random number', 'role': 'user'},
                        {
                            'event.name': 'gen_ai.assistant.message',
                            'role': 'assistant',
                            'tool_calls': [
                                {
                                    'id': 'call_jfYaCkab5PQtyNrcrSgMdlRf',
                                    'type': 'function',
                                    'function': {'name': 'random_number', 'arguments': '{}'},
                                }
                            ],
                        },
                    ],
                    'gen_ai.usage.input_tokens': 51,
                    'gen_ai.usage.output_tokens': 11,
                    'gen_ai.usage.raw': {
                        'input_tokens': 51,
                        'input_tokens_details': {'cached_tokens': 0},
                        'output_tokens': 11,
                        'output_tokens_details': {'reasoning_tokens': 0},
                        'total_tokens': 62,
                    },
                    'operation.cost': 0.0002375,
                    'logfire.msg': "Responses API with 'gpt-4o'",
                },
            },
            {
                'name': 'MCP server log',
                'context': {'trace_id': 2, 'span_id': 25, 'is_remote': False},
                'parent': {'trace_id': 2, 'span_id': 23, 'is_remote': True},
                'start_time': 18000000000,
                'end_time': 18000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 9,
                    'logfire.msg_template': 'MCP server log',
                    'logfire.msg': 'MCP server log',
                    'code.filepath': 'session.py',
                    'code.function': '_receive_loop',
                    'code.lineno': 123,
                    'data': 'Generating a random number',
                },
            },
            {
                'name': 'MCP server log from {logger}',
                'context': {'trace_id': 2, 'span_id': 26, 'is_remote': False},
                'parent': {'trace_id': 2, 'span_id': 23, 'is_remote': True},
                'start_time': 19000000000,
                'end_time': 19000000000,
                'attributes': {
                    'logfire.span_type': 'log',
                    'logfire.level_num': 21,
                    'logfire.msg_template': 'MCP server log from {logger}',
                    'logfire.msg': 'MCP server log from my_logger',
                    'code.filepath': 'session.py',
                    'code.function': '_receive_loop',
                    'code.lineno': 123,
                    'data': 'Dice broken! Improvising...',
                    'logger': 'my_logger',
                },
            },
            {
                'name': 'MCP server handle request: tools/call',
                'context': {'trace_id': 2, 'span_id': 23, 'is_remote': False},
                'parent': {'trace_id': 2, 'span_id': 21, 'is_remote': True},
                'start_time': 17000000000,
                'end_time': 20000000000,
                'attributes': {
                    'code.filepath': 'server.py',
                    'code.function': '_handle_message',
                    'code.lineno': 123,
                    'request': {
                        'method': 'tools/call',
                        'params': {
                            'task': None,
                            'meta': {
                                'progressToken': None,
                                'traceparent': '00-00000000000000000000000000000002-0000000000000015-01',
                            },
                            'name': 'random_number',
                            'arguments': {},
                        },
                        'jsonrpc': '2.0',
                        'id': 2,
                    },
                    'logfire.msg_template': 'MCP server handle request: tools/call',
                    'logfire.msg': 'MCP server handle request: tools/call',
                    'logfire.span_type': 'span',
                    'response': {
                        'meta': None,
                        'content': [{'type': 'text', 'text': '4', 'annotations': None, 'meta': None}],
                        'structuredContent': {'result': 4},
                        'isError': False,
                    },
                },
            },
            {
                'name': 'MCP request: tools/call random_number',
                'context': {'trace_id': 2, 'span_id': 21, 'is_remote': False},
                'parent': {'trace_id': 2, 'span_id': 19, 'is_remote': False},
                'start_time': 16000000000,
                'end_time': 21000000000,
                'attributes': {
                    'code.filepath': 'session.py',
                    'code.function': 'call_tool',
                    'code.lineno': 123,
                    'request': {
                        'method': 'tools/call',
                        'params': {'task': None, 'meta': None, 'name': 'random_number', 'arguments': {}},
                    },
                    'rpc.system': 'jsonrpc',
                    'rpc.jsonrpc.version': '2.0',
                    'rpc.method': 'tools/call',
                    'logfire.msg_template': 'MCP request: tools/call {request.params.name}',
                    'logfire.msg': 'MCP request: tools/call random_number',
                    'logfire.span_type': 'span',
                    'response': {
                        'meta': None,
                        'content': [{'type': 'text', 'text': '4', 'annotations': None, 'meta': None}],
                        'structuredContent': {'result': 4},
                        'isError': False,
                    },
                },
            },
            {
                'name': 'Function: {name}',
                'context': {'trace_id': 2, 'span_id': 19, 'is_remote': False},
                'parent': {'trace_id': 2, 'span_id': IsInt(), 'is_remote': False},
                'start_time': 15000000000,
                'end_time': 22000000000,
                'attributes': {
                    'code.filepath': '_asyncio.py',
                    'code.function': 'run_test',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Function: {name}',
                    'logfire.span_type': 'span',
                    'name': 'random_number',
                    'input': {},
                    'output': {'type': 'text', 'text': '4'},
                    'mcp_data': {'server': 'MyMCPServer'},
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'logfire.msg': 'Function: random_number',
                },
            },
            {
                'name': 'Turn {turn} for agent Assistant',
                'context': {'trace_id': 2, 'span_id': IsInt(), 'is_remote': False},
                'parent': {'trace_id': 2, 'span_id': IsInt(), 'is_remote': False},
                'start_time': IsInt(),
                'end_time': 23000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents_mcp.py',
                    'code.function': 'test_mcp',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Turn {turn} for agent Assistant',
                    'type': 'custom',
                    'name': 'turn',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'sdk_span_type': 'turn',
                    'turn': 1,
                    'agent_name': 'Assistant',
                    'usage': {
                        'input_tokens': 51,
                        'output_tokens': 11,
                        'cached_input_tokens': 0,
                        'cache_write_input_tokens': 0,
                    },
                    'logfire.msg': 'Turn 1 for agent Assistant',
                    'logfire.span_type': 'span',
                },
            },
            {
                'name': 'MCP server handle request: tools/list',
                'context': {'trace_id': 2, 'span_id': IsInt(), 'is_remote': False},
                'parent': {'trace_id': 2, 'span_id': IsInt(), 'is_remote': True},
                'start_time': IsInt(),
                'end_time': IsInt(),
                'attributes': {
                    'code.filepath': 'server.py',
                    'code.function': '_handle_message',
                    'code.lineno': 123,
                    'request': {
                        'method': 'tools/list',
                        'params': {
                            'task': None,
                            'meta': {
                                'progressToken': None,
                                'traceparent': IsStr(),
                            },
                            'cursor': None,
                        },
                        'jsonrpc': '2.0',
                        'id': 3,
                    },
                    'logfire.msg_template': 'MCP server handle request: tools/list',
                    'logfire.msg': 'MCP server handle request: tools/list',
                    'logfire.span_type': 'span',
                    'response': {
                        'meta': None,
                        'nextCursor': None,
                        'tools': [IsPartialDict()],
                    },
                },
            },
            {
                'name': 'MCP request: tools/list',
                'context': {'trace_id': 2, 'span_id': IsInt(), 'is_remote': False},
                'parent': {'trace_id': 2, 'span_id': IsInt(), 'is_remote': False},
                'start_time': IsInt(),
                'end_time': IsInt(),
                'attributes': {
                    'code.filepath': 'session.py',
                    'code.function': 'list_tools',
                    'code.lineno': 123,
                    'request': {'method': 'tools/list', 'params': None},
                    'rpc.system': 'jsonrpc',
                    'rpc.jsonrpc.version': '2.0',
                    'rpc.method': 'tools/list',
                    'logfire.msg_template': 'MCP request: tools/list',
                    'logfire.span_type': 'span',
                    'logfire.msg': 'MCP request: tools/list',
                    'response': {
                        'meta': None,
                        'nextCursor': None,
                        'tools': [
                            {
                                'name': 'random_number',
                                'title': None,
                                'description': '',
                                'inputSchema': {'properties': {}, 'title': 'random_numberArguments', 'type': 'object'},
                                'outputSchema': {
                                    'properties': {'result': {'title': 'Result', 'type': 'integer'}},
                                    'required': ['result'],
                                    'title': 'random_numberOutput',
                                    'type': 'object',
                                },
                                'icons': None,
                                'annotations': None,
                                'meta': None,
                                'execution': None,
                            }
                        ],
                    },
                },
            },
            {
                'name': 'MCP: list tools from server {server}',
                'context': {'trace_id': 2, 'span_id': IsInt(), 'is_remote': False},
                'parent': {'trace_id': 2, 'span_id': IsInt(), 'is_remote': False},
                'start_time': IsInt(),
                'end_time': IsInt(),
                'attributes': {
                    'code.filepath': 'test_openai_agents_mcp.py',
                    'code.function': 'test_mcp',
                    'code.lineno': 123,
                    'logfire.msg_template': 'MCP: list tools from server {server}',
                    'server': 'MyMCPServer',
                    'result': ['random_number'],
                    'logfire.span_type': 'span',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'logfire.msg': 'MCP: list tools from server MyMCPServer',
                },
            },
            {
                'name': 'Responses API with {gen_ai.request.model!r}',
                'context': {'trace_id': 2, 'span_id': 35, 'is_remote': False},
                'parent': {'trace_id': 2, 'span_id': IsInt(), 'is_remote': False},
                'start_time': 31000000000,
                'end_time': 32000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents_mcp.py',
                    'code.function': 'test_mcp',
                    'code.lineno': 123,
                    'gen_ai.request.model': 'gpt-4o',
                    'logfire.msg_template': 'Responses API with {gen_ai.request.model!r}',
                    'logfire.span_type': 'span',
                    'response_id': 'resp_67e6908542b08191a02609780bb4c28205b6a918ffc4827a',
                    'gen_ai.response.id': 'resp_67e6908542b08191a02609780bb4c28205b6a918ffc4827a',
                    'gen_ai.response.finish_reasons': ['stop'],
                    'usage': {
                        'requests': 1,
                        'input_tokens': 83,
                        'output_tokens': 11,
                        'total_tokens': 94,
                        'input_tokens_details': {
                            'cache_write_tokens': 0,
                            'cached_tokens': 0,
                            'cache_write_tokens_details': None,
                        },
                        'output_tokens_details': {'reasoning_tokens': 0},
                    },
                    'gen_ai.response.model': 'gpt-4o-2024-08-06',
                    'gen_ai.operation.name': 'chat',
                    'raw_input': [
                        {'content': 'Give me a random number', 'role': 'user'},
                        {
                            'arguments': '{}',
                            'call_id': 'call_jfYaCkab5PQtyNrcrSgMdlRf',
                            'name': 'random_number',
                            'type': 'function_call',
                            'id': 'fc_67e69084b6188191bba33a5f67ac345b05b6a918ffc4827a',
                            'status': 'completed',
                        },
                        {
                            'call_id': 'call_jfYaCkab5PQtyNrcrSgMdlRf',
                            'output': [{'type': 'input_text', 'text': '4'}],
                            'type': 'function_call_output',
                        },
                    ],
                    'events': [
                        {'event.name': 'gen_ai.user.message', 'content': 'Give me a random number', 'role': 'user'},
                        {
                            'event.name': 'gen_ai.assistant.message',
                            'role': 'assistant',
                            'tool_calls': [
                                {
                                    'id': 'call_jfYaCkab5PQtyNrcrSgMdlRf',
                                    'type': 'function',
                                    'function': {'name': 'random_number', 'arguments': '{}'},
                                }
                            ],
                        },
                        {
                            'event.name': 'gen_ai.tool.message',
                            'role': 'tool',
                            'id': 'call_jfYaCkab5PQtyNrcrSgMdlRf',
                            'content': [{'type': 'input_text', 'text': '4'}],
                            'name': 'random_number',
                        },
                        {
                            'event.name': 'gen_ai.assistant.message',
                            'content': "Here's a random number for you: 4",
                            'role': 'assistant',
                        },
                    ],
                    'gen_ai.usage.input_tokens': 83,
                    'gen_ai.usage.output_tokens': 11,
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'gen_ai.usage.raw': {
                        'input_tokens': 83,
                        'input_tokens_details': {'cached_tokens': 0},
                        'output_tokens': 11,
                        'output_tokens_details': {'reasoning_tokens': 0},
                        'total_tokens': 94,
                    },
                    'operation.cost': 0.0003175,
                    'logfire.msg': "Responses API with 'gpt-4o'",
                },
            },
            {
                'name': 'Turn {turn} for agent Assistant',
                'context': {'trace_id': 2, 'span_id': IsInt(), 'is_remote': False},
                'parent': {'trace_id': 2, 'span_id': IsInt(), 'is_remote': False},
                'start_time': IsInt(),
                'end_time': 33000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents_mcp.py',
                    'code.function': 'test_mcp',
                    'code.lineno': 123,
                    'name': 'turn',
                    'type': 'custom',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'logfire.msg_template': 'Turn {turn} for agent Assistant',
                    'sdk_span_type': 'turn',
                    'turn': 2,
                    'agent_name': 'Assistant',
                    'usage': {
                        'input_tokens': 83,
                        'output_tokens': 11,
                        'cached_input_tokens': 0,
                        'cache_write_input_tokens': 0,
                    },
                    'logfire.msg': 'Turn 2 for agent Assistant',
                    'logfire.span_type': 'span',
                },
            },
            {
                'name': 'Agent run: {name!r}',
                'context': {'trace_id': 2, 'span_id': IsInt(), 'is_remote': False},
                'parent': {'trace_id': 2, 'span_id': 5, 'is_remote': False},
                'start_time': IsInt(),
                'end_time': 34000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents_mcp.py',
                    'code.function': 'test_mcp',
                    'code.lineno': 123,
                    'logfire.msg_template': 'Agent run: {name!r}',
                    'name': 'Assistant',
                    'handoffs': [],
                    'tools': ['random_number'],
                    'output_type': 'str',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'logfire.msg': "Agent run: 'Assistant'",
                    'logfire.span_type': 'span',
                },
            },
            {
                'name': 'Task: Agent workflow',
                'context': {'trace_id': 2, 'span_id': 5, 'is_remote': False},
                'parent': {'trace_id': 2, 'span_id': 3, 'is_remote': False},
                'start_time': 4000000000,
                'end_time': 35000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents_mcp.py',
                    'code.function': 'test_mcp',
                    'code.lineno': 123,
                    'type': 'custom',
                    'name': 'Agent workflow',
                    'gen_ai.system': 'openai',
                    'gen_ai.provider.name': 'openai',
                    'logfire.msg_template': 'Task: Agent workflow',
                    'sdk_span_type': 'task',
                    'usage': {
                        'input_tokens': 134,
                        'output_tokens': 22,
                        'cached_input_tokens': 0,
                        'cache_write_input_tokens': 0,
                        'requests': 2,
                        'total_tokens': 156,
                    },
                    'logfire.msg': 'Task: Agent workflow',
                    'logfire.span_type': 'span',
                },
            },
            {
                'name': 'OpenAI Agents trace: {name}',
                'context': {'trace_id': 2, 'span_id': 3, 'is_remote': False},
                'parent': None,
                'start_time': 3000000000,
                'end_time': 36000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents_mcp.py',
                    'code.function': 'test_mcp',
                    'code.lineno': 123,
                    'name': 'my_trace',
                    'group_id': 'null',
                    'metadata': 'null',
                    'tracing': 'null',
                    'logfire.msg_template': 'OpenAI Agents trace: {name}',
                    'logfire.msg': 'OpenAI Agents trace: my_trace',
                    'logfire.span_type': 'span',
                    'agent_trace_id': 'trace_123',
                },
            },
            {
                'name': 'MCP server handle request: ping',
                'context': {'trace_id': 3, 'span_id': 39, 'is_remote': False},
                'parent': {'trace_id': 3, 'span_id': 37, 'is_remote': True},
                'start_time': 38000000000,
                'end_time': 39000000000,
                'attributes': {
                    'code.filepath': 'server.py',
                    'code.function': '_handle_message',
                    'code.lineno': 123,
                    'request': {
                        'method': 'ping',
                        'params': {
                            'task': None,
                            'meta': {
                                'progressToken': None,
                                'traceparent': '00-00000000000000000000000000000003-0000000000000025-01',
                                'foo': 'bar1',
                            },
                        },
                        'jsonrpc': '2.0',
                        'id': 4,
                    },
                    'logfire.msg_template': 'MCP server handle request: ping',
                    'logfire.msg': 'MCP server handle request: ping',
                    'logfire.span_type': 'span',
                    'response': {'meta': None},
                },
            },
            {
                'name': 'MCP request: ping',
                'context': {'trace_id': 3, 'span_id': 37, 'is_remote': False},
                'parent': None,
                'start_time': 37000000000,
                'end_time': 40000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents_mcp.py',
                    'code.function': 'test_mcp',
                    'code.lineno': 123,
                    'request': "\"PingRequest(method='ping', params=RequestParams(task=None, meta={'foo': 'bar1'}))\"",
                    'rpc.system': 'jsonrpc',
                    'rpc.jsonrpc.version': '2.0',
                    'rpc.method': 'ping',
                    'logfire.msg_template': 'MCP request: ping',
                    'logfire.msg': 'MCP request: ping',
                    'logfire.span_type': 'span',
                    'response': {'meta': None},
                },
            },
            {
                'name': 'MCP server handle request: ping',
                'context': {'trace_id': 4, 'span_id': 43, 'is_remote': False},
                'parent': {'trace_id': 4, 'span_id': 41, 'is_remote': True},
                'start_time': 42000000000,
                'end_time': 43000000000,
                'attributes': {
                    'code.filepath': 'server.py',
                    'code.function': '_handle_message',
                    'code.lineno': 123,
                    'request': {
                        'method': 'ping',
                        'params': {
                            'task': None,
                            'meta': {
                                'progressToken': None,
                                'traceparent': '00-00000000000000000000000000000004-0000000000000029-01',
                                'foo': 'bar2',
                            },
                        },
                        'jsonrpc': '2.0',
                        'id': 5,
                    },
                    'logfire.msg_template': 'MCP server handle request: ping',
                    'logfire.msg': 'MCP server handle request: ping',
                    'logfire.span_type': 'span',
                    'response': {'meta': None},
                },
            },
            {
                'name': 'MCP request: ping',
                'context': {'trace_id': 4, 'span_id': 41, 'is_remote': False},
                'parent': None,
                'start_time': 41000000000,
                'end_time': 44000000000,
                'attributes': {
                    'code.filepath': 'test_openai_agents_mcp.py',
                    'code.function': 'test_mcp',
                    'code.lineno': 123,
                    'request': {
                        'method': 'ping',
                        'params': {'task': None, 'meta': {'progressToken': None, 'foo': 'bar2'}},
                    },
                    'rpc.system': 'jsonrpc',
                    'rpc.jsonrpc.version': '2.0',
                    'rpc.method': 'ping',
                    'logfire.msg_template': 'MCP request: ping',
                    'logfire.msg': 'MCP request: ping',
                    'logfire.span_type': 'span',
                    'response': {'meta': None},
                },
            },
        ]
    )
