"""Bridge per-run MCP connector servers into Tau AgentTool objects.

Connector descriptors arrive from services.connectors.runtime as private
stdio bridge servers; HTTP/SSE descriptors are supported for symmetry with
the shared connector transports. Sessions stay open for the whole run and
must be closed by the caller through the returned exit stack.
"""
import asyncio
import hashlib
import os
import re
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from datetime import timedelta

_NAME_INVALID = re.compile(r'[^A-Za-z0-9_-]')
MAX_TOOL_NAME = 64


def mcp_tool_name(server, tool):
    """Map one MCP tool to a provider-safe, collision-resistant name."""
    prefix = 'mcp__' + _NAME_INVALID.sub('_', str(server)) + '__'
    name = prefix + _NAME_INVALID.sub('_', str(tool))
    if len(name) <= MAX_TOOL_NAME:
        return name
    digest = hashlib.sha1(name.encode('utf-8')).hexdigest()[:8]
    return name[:MAX_TOOL_NAME - 9].rstrip('_-') + '_' + digest


@asynccontextmanager
async def _server_session(server):
    """Open one initialized MCP session, mirroring services.connectors.transport."""
    from mcp import ClientSession, StdioServerParameters
    async with AsyncExitStack() as stack:
        transport = server.get('transport') or 'stdio'
        if transport == 'stdio':
            from mcp.client.stdio import stdio_client
            log = await asyncio.to_thread(open, os.devnull, 'w')
            stack.callback(log.close)
            stream = await stack.enter_async_context(stdio_client(StdioServerParameters(
                command=server['command'], args=server.get('args') or [],
                env={**os.environ, **(server.get('env') or {})}), errlog=log))
        elif transport == 'sse':
            from mcp.client.sse import sse_client
            stream = await stack.enter_async_context(
                sse_client(server['url'], headers=server.get('headers'), timeout=15))
        else:
            from mcp.client.streamable_http import streamablehttp_client
            stream = await stack.enter_async_context(
                streamablehttp_client(server['url'], headers=server.get('headers'), timeout=15))
        session = await stack.enter_async_context(
            ClientSession(stream[0], stream[1], read_timeout_seconds=timedelta(seconds=30)))
        await session.initialize()
        yield session


def _result_text(result):
    parts = [block.text for block in result.content if getattr(block, 'text', None) is not None]
    text = '\n'.join(parts)
    omitted = len(result.content) - len(parts)
    if omitted:
        text += f'\n[{omitted} non-text block(s) omitted]'
    return text


def _connector_tool(server_name, spec, session):
    from tau_agent.messages import TextContent
    from tau_agent.tools import AgentTool, AgentToolResult

    name = mcp_tool_name(server_name, spec.name)
    parameters = spec.inputSchema if isinstance(spec.inputSchema, dict) else {'type': 'object'}

    async def execute(tool_call_id, arguments, signal=None, on_update=None):
        if signal is not None and signal.is_cancelled():
            raise RuntimeError('MCP tool call was cancelled')
        result = await session.call_tool(spec.name, dict(arguments or {}))
        text = _result_text(result)
        if getattr(result, 'isError', False):
            raise RuntimeError(text or f'MCP tool {spec.name} reported an error')
        return AgentToolResult(content=[TextContent(text=text)] if text else [])

    return AgentTool(name=name, label=name,
                     description=spec.description or f'MCP tool {spec.name}',
                     parameters=parameters, execute_fn=execute)


async def connect_mcp_tools(servers):
    """Connect every server and project its tools; returns (exit_stack, tools).

    The caller must close the stack when the run ends. Connection failures
    raise without disclosing server commands, URLs or credentials.
    """
    stack = AsyncExitStack()
    tools = []
    try:
        for server in servers or []:
            name = str((server or {}).get('name') or '').strip()
            if not name:
                raise ValueError('An MCP connector is missing its server name')
            try:
                session = await stack.enter_async_context(_server_session(server))
                listing = await session.list_tools()
            except ValueError:
                raise
            except Exception as exc:
                raise ValueError(f'Failed to connect MCP service: {name}') from exc
            tools.extend(_connector_tool(name, spec, session) for spec in listing.tools)
    except BaseException:
        with suppress(Exception):
            await stack.aclose()
        raise
    return stack, tools