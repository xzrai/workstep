"""Tau MCP connector bridging: declared capability, naming, resume and live round-trip."""
from pathlib import Path
import re
import sys

import pytest

DEMO = Path(__file__).resolve().parents[3] / 'scripts' / 'mcp_demo_server.py'


def tau_sdk_path():
    from engines.tau import engine as tau
    path = tau.dependency_path()
    return str(path) if (path / 'tau_agent' / 'harness.py').is_file() else None


def test_tau_declares_mcp_support():
    from engines.tau import TauEngine
    assert TauEngine.supports_mcp is True
    assert TauEngine().capabilities.supports_mcp is True
    assert callable(TauEngine().configure_mcp_servers)


async def test_configure_mcp_servers_merges_bridge_descriptors_without_mutation():
    from copy import deepcopy
    from engines.tau import TauEngine
    original = {'model': 'm', 'mcp_servers': [{'name': 'native', 'command': 'native-command'}]}
    servers = [{'name': 'workstep_demo', 'command': '/python', 'args': ['bridge.py'], 'env': {'ID': 'demo'}}]
    before = deepcopy((original, servers))
    configured = await TauEngine().configure_mcp_servers(servers, original)
    assert configured['model'] == 'm'
    assert [s['name'] for s in configured['mcp_servers']] == ['native', 'workstep_demo']
    assert (original, servers) == before
    with pytest.raises(ValueError, match='conflict'):
        await TauEngine().configure_mcp_servers([{'name': 'native'}], original)


def test_mcp_tool_name_is_provider_safe_and_unique():
    from engines.tau.mcp_bridge import MAX_TOOL_NAME, mcp_tool_name
    assert mcp_tool_name('svc one', 'do.search:x') == 'mcp__svc_one__do_search_x'
    long_a = mcp_tool_name('server', 'a' * 200)
    long_b = mcp_tool_name('server', 'b' * 200)
    assert len(long_a) <= MAX_TOOL_NAME and long_a != long_b
    assert re.fullmatch(r'[A-Za-z0-9_-]+', long_a)


async def test_connect_mcp_tools_rejects_unnamed_server_and_cleans_up():
    from engines.tau.mcp_bridge import connect_mcp_tools
    with pytest.raises(ValueError, match='missing its server name'):
        await connect_mcp_tools([{'name': ' '}])
    # Connection failures must not disclose commands, URLs or credentials.
    with pytest.raises(ValueError) as failed:
        await connect_mcp_tools([{'name': 'demo', 'command': '/usr/bin/missing-binary-secret'}])
    assert 'missing-binary-secret' not in str(failed.value)


async def test_resume_accepts_mcp_servers_but_still_rejects_add_dirs(tmp_path, monkeypatch):
    sdk = tau_sdk_path()
    if sdk is None:
        pytest.skip('tau-ai SDK not installed')
    if sdk not in sys.path:
        sys.path.append(sdk)
    from engines.tau import TauEngine
    from tau_agent.session import JsonlSessionStorage, SessionInfoEntry

    engine = TauEngine()
    monkeypatch.setattr(engine, 'session_path', lambda sid: tmp_path / (sid + '.jsonl'))
    storage = JsonlSessionStorage(engine.session_path('resume-me'))
    await TauEngine.append_entry(storage, SessionInfoEntry(cwd=str(tmp_path.resolve())))

    assert await engine.resume_session('resume-me', str(tmp_path), mcp_servers=[{'name': 'workstep_demo'}])
    assert not await engine.resume_session('resume-me', str(tmp_path), add_dirs=['/extra'])
    assert not await engine.resume_session('resume-me', '/somewhere/else')


async def test_mcp_tools_round_trip_through_demo_server_and_close():
    sdk = tau_sdk_path()
    if sdk is None or not DEMO.is_file():
        pytest.skip('tau-ai SDK or demo MCP server not available')
    if sdk not in sys.path:
        sys.path.append(sdk)
    from engines.tau.mcp_bridge import connect_mcp_tools, mcp_tool_name

    servers = [{'name': 'demo', 'command': sys.executable, 'args': [str(DEMO)],
                'env': {'WORKSTEP_MCP_DEMO_LABEL': 'tau-bridge'}}]
    stack, tools = await connect_mcp_tools(servers)
    try:
        by_name = {tool.name: tool for tool in tools}
        assert set(by_name) == {mcp_tool_name('demo', name)
                                for name in ('echo', 'add', 'get_demo_info')}
        assert all(tool.parameters.get('type') == 'object' for tool in tools)
        echo = await by_name[mcp_tool_name('demo', 'echo')].execute('call-1', {'message': '你好，MCP'})
        assert '你好，MCP' in echo.text
        added = await by_name[mcp_tool_name('demo', 'add')].execute('call-2', {'a': 20, 'b': 22})
        assert '42' in added.text
    finally:
        await stack.aclose()