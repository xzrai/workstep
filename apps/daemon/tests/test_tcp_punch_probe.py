"""TCP probes verify actual peer sockets, source-port reuse and mutual proofs."""
import asyncio
import hashlib
import hmac
import json
import pytest
from services.webrtc_p2p.tcp_probe import TcpPunchProbe, probe_secret
from workstep_webrtc_signal.stun import StunServer


@pytest.mark.asyncio
async def test_tcp_probe_reuses_mapped_port_and_authenticates_peer():
    stun = StunServer(host="127.0.0.1", port=0)
    await stun.start()
    key = probe_secret("pair-key", "ticket")
    probe = TcpPunchProbe(key)
    try:
        endpoint = await probe.prepare("127.0.0.1", stun.tcp_bound_port)
        # A real peer dials the listener created on exactly the mapped source port.
        serving = asyncio.create_task(probe.punch("127.0.0.1", endpoint["port"] + 1))
        reader, writer = await asyncio.open_connection(endpoint["host"], endpoint["port"])
        def proof(value): return hmac.new(key, value.encode(), hashlib.sha256).hexdigest()
        nonce = "a" * 32
        writer.write((json.dumps({"nonce": nonce, "proof": proof("client:" + nonce)}) + "\n").encode()); await writer.drain()
        reply = json.loads(await reader.readline())
        assert hmac.compare_digest(reply["proof"], proof("server:" + nonce + ":" + reply["nonce"]))
        writer.write((json.dumps({"proof": proof("finish:" + reply["nonce"])}) + "\n").encode()); await writer.drain()
        assert json.loads(await reader.readline()) == {"ready": True}
        writer.write(b"workstep-tcp-ping\n"); await writer.drain()
        assert await reader.readline() == b"workstep-tcp-pong\n"
        writer.close(); await writer.wait_closed()
        await asyncio.wait_for(serving, 2)
    finally:
        await probe.close(); await stun.close()


@pytest.mark.asyncio
async def test_android_java_socket_against_python_peer(tmp_path):
    import shutil
    from pathlib import Path
    if not shutil.which("javac") or not shutil.which("java"):
        pytest.skip("JDK unavailable")
    root = Path(__file__).resolve().parents[3]
    compiler = await asyncio.create_subprocess_exec("javac", "-d", str(tmp_path),
        str(root / "apps/android/app/src/main/java/com/workstep/android/TcpProbeSocket.java"),
        str(Path(__file__).parent / "fixtures/webrtc/TcpProbeRunner.java"),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    _out, errors = await compiler.communicate()
    assert compiler.returncode == 0, errors.decode()
    stun = StunServer(host="127.0.0.1", port=0)
    await stun.start()
    probe = TcpPunchProbe(bytes(32))
    process = await asyncio.create_subprocess_exec("java", "-cp", str(tmp_path), "com.workstep.android.TcpProbeRunner", str(stun.tcp_bound_port),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    task = None
    try:
        process.stdin.write(b"00" * 32 + b"\n"); await process.stdin.drain()
        mapped = (await asyncio.wait_for(process.stdout.readline(), 5)).decode().strip().split(":")
        assert len(mapped) == 2
        local = await probe.prepare("127.0.0.1", stun.tcp_bound_port)
        task = asyncio.create_task(probe.punch(mapped[0], int(mapped[1])))
        process.stdin.write(f"{local['host']}:{local['port']}\n".encode()); await process.stdin.drain()
        result = await asyncio.wait_for(process.stdout.readline(), 15)
        assert result.startswith(b"done:"), (result, (await process.stderr.read()).decode())
        await task
        await asyncio.wait_for(process.wait(), 3)
        assert process.returncode == 0
    finally:
        if task:
            task.cancel(); await asyncio.gather(task, return_exceptions=True)
        if process.returncode is None:
            process.kill(); await process.wait()
        await probe.close(); await stun.close()


@pytest.mark.asyncio
async def test_tcp_probe_rejects_wrong_secret_and_remains_nonblocking():
    stun = StunServer(host="127.0.0.1", port=0)
    await stun.start()
    probe = TcpPunchProbe(b"x" * 32, timeout=0.2)
    try:
        endpoint = await probe.prepare("127.0.0.1", stun.tcp_bound_port)
        task = asyncio.create_task(probe.punch("127.0.0.1", endpoint["port"] + 1))
        reader, writer = await asyncio.open_connection(endpoint["host"], endpoint["port"])
        writer.write(b'{"nonce":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","proof":"wrong"}\n'); await writer.drain()
        assert await reader.readline() == b""
        ticks = 0
        while not task.done():
            await asyncio.sleep(0.01); ticks += 1
        with pytest.raises(TimeoutError): await task
        assert ticks > 2
        writer.close(); await writer.wait_closed()
    finally:
        await probe.close(); await stun.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["mapping", "punch"])
async def test_desktop_tcp_failure_reports_actual_phase(monkeypatch, phase):
    from unittest.mock import AsyncMock
    from services.webrtc_p2p.client import WebRtcClientService
    service = WebRtcClientService()
    service.get_settings = AsyncMock(return_value={"signal_url": "https://signal.example"})
    service._ensure_section_sync = lambda: {"pair_key": "pair-key"}
    probe = AsyncMock()
    probe.stage = "mapping"
    probe.attempts = 0
    probe.accepted = 0
    probe.prepare.return_value = {"host": "1.1.1.1", "port": 12345}
    if phase == "mapping":
        probe.prepare.side_effect = TimeoutError()
    else:
        probe.punch.side_effect = TimeoutError()
    monkeypatch.setattr("services.webrtc_p2p.tcp_probe.TcpPunchProbe", lambda key: probe)
    ws = AsyncMock()
    await service._run_tcp_probe(ws, {"session_id": "session", "p2p_ticket": "ticket", "host": "8.8.8.8", "port": 12345,
        "tcp_stun": {"host": "signal.example", "port": 3478}})
    messages = [json.loads(call.args[0]) for call in ws.send.await_args_list]
    expected = "tcp_desktop_mapping_failed" if phase == "mapping" else "tcp_punch_failed"
    assert messages[-1]["error"] == expected
    assert len(messages) == (1 if phase == "mapping" else 2)
    probe.close.assert_awaited_once()
    probe.prepare.assert_awaited_once_with("stun.nextcloud.com", 443)



def test_public_stun_response_accepts_padded_attributes_and_requires_ipv4():
    import ipaddress
    import struct
    from services.webrtc_p2p.tcp_probe import parse_tcp_mapping, MappingIPv4RequiredError
    tx = bytes(range(12))
    def packet(address):
        ip = ipaddress.ip_address(address)
        mask = struct.pack("!I", 0x2112A442) + tx
        value = bytes([0, 1 if ip.version == 4 else 2]) + struct.pack("!H", 4567 ^ 0x2112)
        value += bytes(a ^ b for a, b in zip(ip.packed, mask))
        body = struct.pack("!HH", 0x8022, 3) + b"abc\x00" + struct.pack("!HH", 0x20, len(value)) + value
        return struct.pack("!HHI", 0x101, len(body), 0x2112A442) + tx + body
    assert parse_tcp_mapping(packet("8.8.8.8"), tx) == {"host": "8.8.8.8", "port": 4567}
    with pytest.raises(MappingIPv4RequiredError):
        parse_tcp_mapping(packet("2001:4860::1"), tx)
    with pytest.raises(ValueError):
        parse_tcp_mapping(packet("8.8.8.8"), b"wrong nonce!")
    with pytest.raises(ValueError):
        parse_tcp_mapping(packet("8.8.8.8")[:-1], tx)


def test_android_report_keeps_counts_but_never_credentials_or_log_injection():
    from services.webrtc_p2p.tcp_probe import safe_tcp_report
    assert safe_tcp_report({"test":"other"}) is None
    result = safe_tcp_report({"test":"tcp-ipv4-v2", "stage":"tcpPunch", "attempts":8,
        "authenticated":False, "tcpMappingStatus":"changed", "udpMappingStatus":"same", "tcpLocalPort":65000, "errorCounts":{"SocketTimeoutException":1,"fake\nlog":3}, "pair_key":"secret", "session_token":"secret",
        "errorType":"bad\nforged log", "connected":-1})
    assert result == {"test":"tcp-ipv4-v2", "stage":"tcpPunch", "attempts":8, "authenticated":False, "tcpMappingStatus":"changed", "udpMappingStatus":"same", "tcpLocalPort":65000, "errorCounts":{"SocketTimeoutException":1}}


@pytest.mark.asyncio
async def test_public_ipv4_route_uses_system_dns_without_google(monkeypatch):
    import httpx
    import socket
    from services.webrtc_p2p import tcp_probe

    def resolve(host, port, family, type, proto, flags):
        assert (host, port, family, type) == ("stun.nextcloud.com", 443, socket.AF_INET, socket.SOCK_DGRAM)
        return [
            (family, type, 0, "", ("198.18.0.1", port)),
            (family, type, 0, "", ("8.8.8.8", port)),
        ]

    def unavailable_doh(**kwargs):
        raise httpx.ConnectTimeout("dns.google unavailable")

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(httpx, "AsyncClient", unavailable_doh)
    monkeypatch.setattr(tcp_probe.sys, "platform", "linux")
    assert await tcp_probe.public_ipv4_route("stun.nextcloud.com", 443) == ("8.8.8.8", None)


@pytest.mark.asyncio
async def test_public_dns_delay_does_not_block_event_loop(monkeypatch):
    import httpx
    import socket
    from services.webrtc_p2p import tcp_probe

    def fake_ip_answer(host, port, family, type, proto, flags):
        import time
        time.sleep(0.06)
        return [(family, type, 0, "", ("198.18.0.1", port))]

    queries = []
    class Response:
        def raise_for_status(self): pass
        def json(self): return {"Answer":[{"type":1,"data":"8.8.8.8"}]}
    class Client:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def get(self, url, **kwargs):
            assert ticks >= 3
            queries.append(url)
            await asyncio.sleep(0.06)
            if len(queries) == 1:
                raise httpx.ConnectTimeout("first resolver unavailable")
            return Response()
    monkeypatch.setattr(httpx,"AsyncClient",Client)
    monkeypatch.setattr(socket, "getaddrinfo", fake_ip_answer)
    monkeypatch.setattr(tcp_probe.sys,"platform","linux")
    operation = asyncio.create_task(tcp_probe.public_ipv4_route("stun.nextcloud.com",443))
    ticks = 0
    while not operation.done():
        await asyncio.sleep(0.01)
        ticks += 1
    assert await operation == ("8.8.8.8",None)
    assert queries == ["https://dns.alidns.com/resolve", "https://dns.google/resolve"]


@pytest.mark.asyncio
async def test_tcp_punch_keeps_a_slow_pending_connect_alive(monkeypatch):
    from services.webrtc_p2p.tcp_probe import TcpPunchProbe
    import socket
    loop = asyncio.get_running_loop()
    original = loop.sock_connect
    ready = asyncio.Event()
    async def accept(reader, writer):
        # Authenticate in the same client role as Android.
        key = bytes(32)
        def proof(value): return hmac.new(key,value.encode(),hashlib.sha256).hexdigest()
        nonce = "a"*32
        writer.write((json.dumps({"nonce":nonce,"proof":proof("client:"+nonce)})+"\n").encode()); await writer.drain()
        challenge = json.loads(await reader.readline())["nonce"]
        writer.write((json.dumps({"proof":proof("finish:"+challenge)})+"\n").encode()); await writer.drain()
        await reader.readline()
        writer.write(b"workstep-tcp-ping\n"); await writer.drain()
        assert await reader.readline() == b"workstep-tcp-pong\n"
        writer.close(); await writer.wait_closed();ready.set()
    server = await asyncio.start_server(accept,"127.0.0.1",0)
    target = server.sockets[0].getsockname()
    async def delayed(sock,address):
        if address == target: await asyncio.sleep(1.0)
        return await original(sock,address)
    monkeypatch.setattr(loop,"sock_connect",delayed)
    stun = StunServer(host="127.0.0.1",port=0); await stun.start()
    probe = TcpPunchProbe(bytes(32),timeout=3)
    try:
        await probe.prepare("127.0.0.1",stun.tcp_bound_port)
        await probe.punch(*target)
        await asyncio.wait_for(ready.wait(),1)
        assert probe.authenticated
        assert probe.attempts == 1
    finally:
        await probe.close();await stun.close();server.close();await server.wait_closed()
