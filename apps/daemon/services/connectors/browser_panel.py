"""Use daemon-owned browser tools for the selected conversation."""
import asyncio
import json
import os

import httpx
from mcp import types

from services.local_cli import local_cli_headers, local_origin

TOOLS = {
    'navigate': ('Open a page by its HTTP or HTTPS address.', {'url': 'string'}),
    'snapshot': ('Read the current page URL and accessibility snapshot.', {}),
    'click': ('Click one element using a unique Playwright selector, such as a CSS selector or a role selector.', {'selector': 'string'}),
    'fill': ('Fill one editable element using a unique Playwright selector, such as a CSS selector or a role selector.', {'selector': 'string', 'text': 'string'}),
    'key': ('Press Enter, Tab, Backspace, Escape, ArrowUp, or ArrowDown.', {'key': 'string'}),
}


async def serve_shared_browser(server, item, checked, project, session):
    from services.digital_person_browser import KEY, config_store
    state = await asyncio.to_thread(config_store.get, KEY, {})
    if state.get('connector_id') != item['id']:
        return False
    if not state.get('enabled'):
        raise PermissionError('Browser connector is disabled')
    origin = local_origin(os.environ.get('WORKSTEP_DAEMON_URL', ''))
    if not origin:
        raise ValueError('Local browser endpoint unavailable')
    headers = await asyncio.to_thread(local_cli_headers, origin)
    if not headers:
        raise ValueError('Local browser endpoint unavailable')

    async with httpx.AsyncClient(base_url=origin, headers=headers, trust_env=False, timeout=30) as client:
        async def request(operation, arguments):
            result = await client.post('/api/digital-person/browser/panel/agent',
                json={**arguments, 'project': project, 'session': session, 'operation': operation})
            try:
                body = result.json()
            except ValueError:
                body = {}
            return result.is_success, body

        ok, status = await request('identify', {})
        if not ok:
            raise ValueError('Unable to verify the browser session')
        if not status.get('shared'):
            raise PermissionError('Browser connector is not enabled for this session')

        @server.list_tools()
        async def list_tools():
            await checked()
            return [types.Tool(name='browser_' + name, description=description,
                   inputSchema={'type': 'object', 'additionalProperties': False, 'required': list(fields),
                                'properties': {field: {'type': kind} for field, kind in fields.items()}})
                    for name, (description, fields) in TOOLS.items()]

        @server.call_tool()
        async def call_tool(name, arguments):
            await checked()
            operation = name.removeprefix('browser_')
            if name == operation or operation not in TOOLS:
                raise ValueError('Unknown tool')
            try:
                ok, result = await request(operation, arguments)
            except httpx.RequestError:
                ok, result = False, {'detail': 'Browser unavailable'}
            return types.CallToolResult(
                isError=not ok, content=[types.TextContent(type='text', text=json.dumps(result, ensure_ascii=False))])

        from mcp.server.stdio import stdio_server
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())
        return True
