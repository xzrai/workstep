"""Experimental browser ICE probes stay authenticated, bounded and cancellable."""
import asyncio
import socket
from types import SimpleNamespace

import aioice
import aioice.stun
import pytest

from services.webrtc_p2p.ice_port_probe import IcePortProbe


def candidate(host="8.8.8.8", port=40000, kind="srflx"):
    return aioice.Candidate("test", 1, "udp", 100, host, port, kind)


@pytest.mark.asyncio
async def test_probe_uses_existing_ice_socket_credentials_and_restores_ttl():
    ice = aioice.Connection(ice_controlling=False)
    ice.remote_username = "browser"
    ice.remote_password = "browser-password"
    received = []
    class Sock:
        ttl = 64
        def getsockopt(self, *_): return self.ttl
        def setsockopt(self, _level, option, value):
            assert option == socket.IP_TTL
            self.ttl = value
    sock = Sock()
    protocol = SimpleNamespace(local_candidate=candidate("192.168.1.2", kind="host"),
        transport=SimpleNamespace(get_extra_info=lambda _: sock))
    def send(message, address):
        decoded = aioice.stun.parse_message(bytes(message))
        assert decoded.check_message_integrity(b"browser-password")
        received.append((decoded, address, sock.ttl))
    protocol.send_stun = send
    ice._protocols = [protocol]
    probe = IcePortProbe(ice)
    for host in ("127.0.0.1", "192.168.1.1", "100.64.0.1", "198.18.0.1", "224.0.0.1", "::1"):
        probe.add_candidate(candidate(host))
    assert probe.target_count == 0
    probe.add_candidate(candidate())
    probe.add_candidate(candidate("1.1.1.1"))
    assert probe.target_count == 1  # One signaled public IP per session.
    task = asyncio.create_task(probe.run())
    for _ in range(100):
        if any(ttl == 4 for _, _, ttl in received): break
        await asyncio.sleep(0.01)
    task.cancel()
    result = await asyncio.gather(task, return_exceptions=True)
    assert isinstance(result[0], asyncio.CancelledError), result
    assert received
    assert any(ttl == 4 for _, _, ttl in received)
    assert sock.ttl == 64
    assert all(msg.attributes["USERNAME"] == f"browser:{ice.local_username}" for msg, _, _ in received)
    assert all(addr[0] == "8.8.8.8" for _, addr, _ in received)
    assert probe.sent == len(received)


@pytest.mark.asyncio
async def test_probe_yields_to_event_loop_and_stops_when_ice_is_nominated():
    ice = aioice.Connection(ice_controlling=False)
    probe = IcePortProbe(ice)
    task = asyncio.create_task(probe.run())
    await asyncio.wait_for(asyncio.sleep(0.02), 0.2)
    ice._nominated[1] = object()
    await asyncio.wait_for(task, 0.3)
    assert probe.sent == 0


@pytest.mark.asyncio
async def test_probe_send_failure_restores_socket_ttl():
    ice = aioice.Connection(ice_controlling=False)
    ice.remote_username, ice.remote_password = "browser", "password"
    class Sock:
        ttl = 64
        def getsockopt(self, *_): return self.ttl
        def setsockopt(self, _level, _option, value): self.ttl = value
    sock = Sock()
    def fail(*_): raise OSError("unreachable")
    protocol = SimpleNamespace(local_candidate=candidate("192.168.1.2", kind="host"),
        transport=SimpleNamespace(get_extra_info=lambda _: sock), send_stun=fail)
    ice._protocols = [protocol]
    probe = IcePortProbe(ice)
    probe.add_candidate(candidate())
    probe.send(protocol, 41000, ttl=4)
    assert sock.ttl == 64
    assert probe.sent == 0


@pytest.mark.asyncio
async def test_real_ice_peer_learns_probe_source_and_completes_bidirectional_data(monkeypatch):
    import aioice.ice
    monkeypatch.setattr(aioice.ice, "get_host_addresses", lambda **_: ["127.0.0.1"])
    desktop = aioice.Connection(ice_controlling=False, use_ipv6=False)
    browser = aioice.Connection(ice_controlling=True, use_ipv6=False)
    tasks = []
    try:
        await asyncio.gather(desktop.gather_candidates(), browser.gather_candidates())
        for local, remote in ((desktop, browser), (browser, desktop)):
            local.remote_username, local.remote_password = remote.local_username, remote.local_password
        # Neither side knows the other's real port. A probe from the existing
        # desktop ICE socket must trigger discovery and nomination, not just a reply.
        tasks = [asyncio.create_task(desktop.connect()), asyncio.create_task(browser.connect())]
        await asyncio.sleep(0.05)
        probe = IcePortProbe(desktop)
        probe.host = "127.0.0.1"  # Only this isolated test bypasses public target validation.
        probe.send(desktop._protocols[0], browser.local_candidates[0].port, ttl=None)
        await asyncio.wait_for(asyncio.gather(*tasks), 3)
        assert any(c.type == "prflx" for c in desktop.remote_candidates)
        await desktop.send(b"probe ping")
        assert await asyncio.wait_for(browser.recv(), 1) == b"probe ping"
        await browser.send(b"probe pong")
        assert await asyncio.wait_for(desktop.recv(), 1) == b"probe pong"
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.gather(desktop.close(), browser.close())
