"""TDD tests for encrypted reliable UDP direct tunnel (WSU2/WSD2) and WebRtcDataBridge integration."""
from __future__ import annotations

import asyncio
import json
import random
from unittest.mock import AsyncMock

from fastapi import FastAPI, WebSocket
import pytest


def test_wsu2_key_derivation_and_aes_gcm_anti_replay():
    from services.webrtc_p2p.udp_direct import (
        Wsd2Cipher,
        Wsd2Kind,
        derive_direct_master_key,
        derive_session_keys,
    )

    master = derive_direct_master_key('a' * 32, 'ticket-123')
    assert len(master) == 32
    c2s, s2c = derive_session_keys(master, b'\x01' * 16, b'\x02' * 16)
    assert len(c2s) == 32 and len(s2c) == 32 and c2s != s2c

    sender = Wsd2Cipher(send_key=c2s, recv_key=s2c)
    receiver = Wsd2Cipher(send_key=s2c, recv_key=c2s)

    wire = sender.seal(Wsd2Kind.TEXT_END, msg_seq=1, ack_seq=0, sack_mask=0, payload=b'hello')
    unpacked = receiver.open(wire)
    assert unpacked is not None
    kind, pkt_seq, msg_seq, ack_seq, sack_mask, payload = unpacked
    assert (kind, pkt_seq, msg_seq, ack_seq, sack_mask, payload) == (Wsd2Kind.TEXT_END, 1, 1, 0, 0, b'hello')

    # Replay of exact same packet must be rejected.
    assert receiver.open(wire) is None

    # Tampered AAD header byte must fail GCM authentication.
    tampered_hdr = bytearray(wire)
    tampered_hdr[5] ^= 0x01
    assert receiver.open(bytes(tampered_hdr)) is None

    # Tampered ciphertext must fail GCM authentication.
    tampered_body = bytearray(wire)
    tampered_body[-1] ^= 0xFF
    assert receiver.open(bytes(tampered_body)) is None


@pytest.mark.asyncio
async def test_reliable_udp_tunnel_delivers_large_messages_in_order_under_loss_and_reordering():
    from services.webrtc_p2p.udp_direct import UdpReliableChannel, derive_session_keys

    master = b'm' * 32
    c2s, s2c = derive_session_keys(master, b'c' * 16, b's' * 16)
    rng = random.Random(2026)

    received_a: list[tuple[str, str | bytes]] = []
    received_b: list[tuple[str, str | bytes]] = []

    loop = asyncio.get_running_loop()

    def make_lossy_link(target_getter):
        def send_raw(packet: bytes) -> None:
            # 20% packet loss + random 0..18ms jitter to induce reordering.
            if rng.random() < 0.20:
                return
            delay = rng.uniform(0.0, 0.018)
            loop.call_later(delay, lambda: target_getter().handle_datagram(packet))
        return send_raw

    chan_a: UdpReliableChannel | None = None
    chan_b: UdpReliableChannel | None = None

    async def on_text_a(text: str) -> None:
        received_a.append(('text', text))

    async def on_bytes_a(data: bytes) -> None:
        received_a.append(('bytes', data))

    async def on_text_b(text: str) -> None:
        received_b.append(('text', text))

    async def on_bytes_b(data: bytes) -> None:
        received_b.append(('bytes', data))

    chan_a = UdpReliableChannel(
        send_key=c2s,
        recv_key=s2c,
        send_datagram=make_lossy_link(lambda: chan_b),
        on_text=on_text_a,
        on_bytes=on_bytes_a,
        initial_rto=0.04,
    )
    chan_b = UdpReliableChannel(
        send_key=s2c,
        recv_key=c2s,
        send_datagram=make_lossy_link(lambda: chan_a),
        on_text=on_text_b,
        on_bytes=on_bytes_b,
        initial_rto=0.04,
    )
    chan_a.start()
    chan_b.start()

    max_lag = 0.0
    stop_canary = asyncio.Event()

    async def canary():
        nonlocal max_lag
        while not stop_canary.is_set():
            t0 = loop.time()
            await asyncio.sleep(0.01)
            max_lag = max(max_lag, (loop.time() - t0) - 0.01)

    canary_task = asyncio.create_task(canary())
    try:
        big_text = 'WorkStep直连测试-' * 600  # ~9 KB UTF-8 (>8 MTU segments)
        big_bin = bytes(i % 251 for i in range(48 * 1024))  # 48 KB binary (>44 MTU segments)

        await chan_a.send_text('first')
        await chan_a.send_text(big_text)
        await chan_a.send_bytes(big_bin)
        await chan_b.send_text('reply-ok')
        await chan_b.send_bytes(b'\xab' * 12000)

        async with asyncio.timeout(5.0):
            while len(received_b) < 3 or len(received_a) < 2:
                await asyncio.sleep(0.02)

        assert received_b == [('text', 'first'), ('text', big_text), ('bytes', big_bin)]
        assert received_a == [('text', 'reply-ok'), ('bytes', b'\xab' * 12000)]
        assert max_lag < 0.08
    finally:
        stop_canary.set()
        canary_task.cancel()
        await asyncio.gather(canary_task, return_exceptions=True)
        await chan_a.close()
        await chan_b.close()


@pytest.mark.asyncio
async def test_udp_direct_session_proxies_asgi_http_and_ws_through_bridge(monkeypatch):
    from services.webrtc_p2p import udp_direct as ud
    from workstep_webrtc_signal.stun import build_stun_binding_response, parse_stun_binding_request

    app = FastAPI()

    @app.get('/api/ping-direct')
    async def ping_direct():
        return {'ok': True, 'via': 'udp-direct'}

    @app.websocket('/ws/echo-direct')
    async def ws_echo(ws: WebSocket):
        await ws.accept()
        msg = await ws.receive_text()
        await ws.send_text(f'echo:{msg}')
        await ws.close()

    loop = asyncio.get_running_loop()
    observers: list[asyncio.DatagramTransport] = []

    class Observer(asyncio.DatagramProtocol):
        def connection_made(self, transport):
            self.transport = transport

        def datagram_received(self, packet, addr):
            tx = parse_stun_binding_request(packet)
            if tx:
                self.transport.sendto(build_stun_binding_response(tx, *addr), addr)

    for _ in range(2):
        t, _ = await loop.create_datagram_endpoint(Observer, local_addr=('127.0.0.1', 0))
        observers.append(t)

    monkeypatch.setattr(ud, 'UDP_OBSERVERS', tuple(t.get_extra_info('sockname') for t in observers))
    monkeypatch.setattr(ud, 'public_ipv4_route', AsyncMock(return_value=('127.0.0.1', None)))

    pair_key = 'K' * 32
    ticket = 'ticket-e2e-xyz'
    signals: list[dict] = []

    async def send_signal(payload: dict) -> None:
        signals.append(payload)

    async def verify_pair_key(candidate: str) -> bool:
        return candidate == pair_key

    # Client UDP socket simulating Android phone.
    client_inbox: asyncio.Queue[tuple[bytes, tuple[str, int]]] = asyncio.Queue()

    class ClientProto(asyncio.DatagramProtocol):
        def datagram_received(self, data, addr):
            client_inbox.put_nowait((data, addr))

    client_transport, _ = await loop.create_datagram_endpoint(ClientProto, local_addr=('127.0.0.1', 0))
    client_port = client_transport.get_extra_info('sockname')[1]

    session = ud.UdpDirectSession(
        session_id='sess-1',
        device_id='dev-1',
        pair_key=pair_key,
        expected_ticket=ticket,
        verify_pair_key=verify_pair_key,
        asgi_app=app,
        send_signal=send_signal,
        enable_port_map=False,
        handshake_timeout=0.6,
    )
    try:
        endpoint = await session.prepare()
        server_addr = (endpoint['host'], endpoint['port'])
        session.start_punch('127.0.0.1', [client_port])

        # Perform WSU2 handshake from client side.
        master = ud.derive_direct_master_key(pair_key, ticket)
        client_nonce = b'N' * 16
        c_frame = ud.encode_handshake_c(master, client_nonce)
        client_transport.sendto(c_frame, server_addr)

        server_nonce = None
        async with asyncio.timeout(3.0):
            while server_nonce is None:
                pkt, _ = await client_inbox.get()
                decoded = ud.decode_handshake_s(master, pkt, client_nonce)
                if decoded is not None:
                    server_nonce = decoded

        c2s, s2c = ud.derive_session_keys(master, client_nonce, server_nonce)
        client_texts: asyncio.Queue[str] = asyncio.Queue()
        client_bins: asyncio.Queue[bytes] = asyncio.Queue()

        async def on_text(text: str) -> None:
            client_texts.put_nowait(text)

        async def on_bytes(data: bytes) -> None:
            client_bins.put_nowait(data)

        client_chan = ud.UdpReliableChannel(
            send_key=c2s,
            recv_key=s2c,
            send_datagram=lambda data: client_transport.sendto(data, server_addr),
            on_text=on_text,
            on_bytes=on_bytes,
            initial_rto=0.05,
        )
        client_chan.start()

        async def pump_client():
            while True:
                pkt, _ = await client_inbox.get()
                if pkt.startswith(b'WSD2'):
                    client_chan.handle_datagram(pkt)

        pump_task = asyncio.create_task(pump_client())
        try:
            # Authenticate over WebRtcDataBridge protocol.
            await client_chan.send_text(json.dumps({'type': 'p2p.auth', 'ticket': ticket, 'pair_key': pair_key}))
            auth_reply = json.loads(await asyncio.wait_for(client_texts.get(), timeout=3.0))
            assert auth_reply['type'] == 'p2p.ready'
            assert auth_reply['device_id'] == 'dev-1'
            assert auth_reply['candidate_info']['transport'] == 'udp-multi'

            # Proxy real HTTP GET /api/ping-direct using real ProxyFrame protocol.
            from workstep_gateway_protocol import FrameType, ProxyFrame
            from workstep_gateway_protocol.webrtc import DataChannelBinaryKind, decode_binary_frame, encode_binary_frame

            await client_chan.send_text(ProxyFrame(
                stream_id='s-1',
                type=FrameType.http_request,
                payload={'phase': 'start', 'method': 'GET', 'path': '/api/ping-direct', 'query': '', 'headers': []},
            ).model_dump_json())
            await client_chan.send_text(ProxyFrame(
                stream_id='s-1',
                type=FrameType.http_request,
                payload={'phase': 'end'},
            ).model_dump_json())
            start_frame = json.loads(await asyncio.wait_for(client_texts.get(), timeout=3.0))
            assert start_frame['type'] == FrameType.http_response.value
            assert start_frame['payload']['phase'] == 'start'
            assert start_frame['payload']['status'] == 200
            raw_chunk = await asyncio.wait_for(client_bins.get(), timeout=3.0)
            kind, sid, final, body = decode_binary_frame(raw_chunk)
            assert kind == DataChannelBinaryKind.http_response_body
            assert sid == 's-1' and final and json.loads(body.decode()) == {'ok': True, 'via': 'udp-direct'}
            end_frame = json.loads(await asyncio.wait_for(client_texts.get(), timeout=3.0))
            assert end_frame['type'] == FrameType.http_response.value and end_frame['payload']['phase'] == 'end'

            # Proxy real WebSocket /ws/echo-direct.
            await client_chan.send_text(ProxyFrame(
                stream_id='ws-1',
                type=FrameType.websocket_open,
                payload={'path': '/ws/echo-direct', 'query': '', 'headers': []},
            ).model_dump_json())
            ws_opened = json.loads(await asyncio.wait_for(client_texts.get(), timeout=3.0))
            assert ws_opened['type'] == FrameType.websocket_open.value and ws_opened['payload']['accepted'] is True
            await client_chan.send_bytes(encode_binary_frame(
                DataChannelBinaryKind.websocket_data_text, 'ws-1', b'ping-ws', final=True
            ))
            ws_bin = await asyncio.wait_for(client_bins.get(), timeout=3.0)
            ws_kind, ws_sid, _, ws_payload = decode_binary_frame(ws_bin)
            assert ws_kind == DataChannelBinaryKind.websocket_data_text
            assert ws_sid == 'ws-1' and ws_payload == b'echo:ping-ws'

            # Regression: session must survive well past handshake_timeout once WSD2 data is confirmed.
            await asyncio.sleep(0.85)
            assert session._closed is False
            await client_chan.send_text(json.dumps({'type': 'p2p.ping', 'nonce': 'alive-after-hs'}))
            pong = None
            async with asyncio.timeout(2.0):
                while True:
                    msg = json.loads(await client_texts.get())
                    if msg.get('type') == 'p2p.pong':
                        pong = msg
                        break
            assert pong == {'type': 'p2p.pong', 'nonce': 'alive-after-hs'}
        finally:
            pump_task.cancel()
            await asyncio.gather(pump_task, return_exceptions=True)
            await client_chan.close()
    finally:
        await session.close()
        client_transport.close()
        for t in observers:
            t.close()


def test_peer_filters_fake_ip_tun_addresses():
    from types import SimpleNamespace
    from services.webrtc_p2p.peer import (
        _DARWIN_IP_BOUND_IF,
        _DARWIN_IPV6_BOUND_IF,
        _configure_physical_ice_sockets,
        filter_usable_host_addresses,
    )

    addrs = ['192.168.200.156', '198.18.0.1', '198.19.255.254', '10.0.0.5', '240e:1234::1', 'fdfe:dcba:9876::1']
    assert filter_usable_host_addresses(addrs) == ['192.168.200.156', '10.0.0.5', '240e:1234::1']

    class FakeSock:
        def __init__(self):
            self.opts = []

        def setsockopt(self, level, opt, val):
            self.opts.append((level, opt, val))

    class FakeTransport:
        def __init__(self, sock):
            self._sock = sock
            self.closed = False

        def get_extra_info(self, name):
            return self._sock if name == 'socket' else None

        def close(self):
            self.closed = True

    sock_v6 = FakeSock()
    sock_v4 = FakeSock()
    sock_ts = FakeSock()
    sock_ppp = FakeSock()
    t_v6 = FakeTransport(sock_v6)
    t_v4 = FakeTransport(sock_v4)
    t_ts = FakeTransport(sock_ts)
    t_ppp = FakeTransport(sock_ppp)
    t_tun4 = FakeTransport(FakeSock())
    t_tun6 = FakeTransport(FakeSock())
    c_v6 = SimpleNamespace(host='2001:db8:4:27a0::1')
    c_v4 = SimpleNamespace(host='192.168.100.155')
    c_ts = SimpleNamespace(host='100.64.10.2')
    c_ppp = SimpleNamespace(host='198.51.100.20')
    c_tun4 = SimpleNamespace(host='198.18.0.1')
    c_tun6 = SimpleNamespace(host='fdfe:dcba:9876::1')
    ice = SimpleNamespace(
        _protocols=[
            SimpleNamespace(local_candidate=c_v6, transport=t_v6),
            SimpleNamespace(local_candidate=c_v4, transport=t_v4),
            SimpleNamespace(local_candidate=c_ts, transport=t_ts),
            SimpleNamespace(local_candidate=c_ppp, transport=t_ppp),
            SimpleNamespace(local_candidate=c_tun4, transport=t_tun4),
            SimpleNamespace(local_candidate=c_tun6, transport=t_tun6),
        ],
        _local_candidates=[c_v6, c_v4, c_ts, c_ppp, c_tun4, c_tun6],
    )
    import socket as _sock
    orig_idx = _sock.if_nametoindex
    _sock.if_nametoindex = lambda name: {'en7': 26, 'en0': 15, 'ppp0': 30}[name]
    try:
        bound_ipv4 = _configure_physical_ice_sockets(
            ice,
            ip_to_iface={
                '2001:db8:4:27a0::1': 'en7',
                '192.168.100.155': 'en7',
                '100.64.10.2': 'utun5',
                '198.51.100.20': 'ppp0',
                '198.18.0.1': 'utun4',
                'fdfe:dcba:9876::1': 'utun4',
            },
            platform='darwin',
        )
    finally:
        _sock.if_nametoindex = orig_idx

    # Only proxy Fake-IP TUN addresses are dropped; Tailscale utun & PPPoE ppp0 stay intact!
    assert t_tun4.closed is True and t_tun6.closed is True
    assert t_v6.closed is False and t_v4.closed is False and t_ts.closed is False and t_ppp.closed is False
    assert [c.host for c in ice._local_candidates] == [
        '2001:db8:4:27a0::1', '192.168.100.155', '100.64.10.2', '198.51.100.20',
    ]
    assert bound_ipv4 == 26
    assert sock_v6.opts == [(_sock.IPPROTO_IPV6, _DARWIN_IPV6_BOUND_IF, 26)]
    assert sock_v4.opts == [(_sock.IPPROTO_IP, _DARWIN_IP_BOUND_IF, 26)]
    assert sock_ppp.opts == [(_sock.IPPROTO_IP, _DARWIN_IP_BOUND_IF, 30)]
    assert sock_ts.opts == []


@pytest.mark.asyncio
async def test_client_service_dispatches_and_cleans_up_udp_direct_session(monkeypatch):
    from services.webrtc_p2p.client import WebRtcClientService

    service = WebRtcClientService()
    service.get_settings = AsyncMock(return_value={'signal_url': 'https://signal.example'})
    service._ensure_section_sync = lambda: {'pair_key': 'K' * 32}

    created = []

    class FakeUdpDirectSession:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.candidate_info = {'transport': 'udp-multi'}
            self.punched = None
            self.closed = False
            created.append(self)

        async def prepare(self):
            return {'host': '198.51.100.20', 'port': 56134}

        def start_punch(self, host, ports):
            self.punched = (host, ports)

        async def close(self):
            self.closed = True
            self.kwargs['on_closed'](self.kwargs['session_id'])

    monkeypatch.setattr('services.webrtc_p2p.udp_direct.UdpDirectSession', FakeUdpDirectSession)
    ws = AsyncMock()
    await service._handle_signal_message(
        ws,
        {
            'type': 'offer',
            'session_id': 's-direct',
            'p2p_ticket': 'ticket-1',
            'udp_direct': {'version': 1, 'host': '198.51.100.21', 'port': 25884, 'candidatePorts': [25884, 25900]},
        },
        'dev-1',
        [],
    )
    assert len(created) == 1
    assert created[0].punched == ('198.51.100.21', [25884, 25900])
    assert 's-direct' in service._sessions
    answer = json.loads(ws.send.await_args.args[0])
    assert answer['type'] == 'answer'
    assert answer['udp_direct_version'] == 1
    assert answer['udp_direct'] == {'host': '198.51.100.20', 'port': 56134}

    # bye cleanly closes and removes the session.
    await service._handle_signal_message(ws, {'type': 'bye', 'session_id': 's-direct'}, 'dev-1', [])
    assert created[0].closed is True
    assert 's-direct' not in service._sessions


def test_java_udp_direct_tunnel_and_python_session_cross_language_e2e(tmp_path, monkeypatch):
    """Real Android UdpDirectTunnel.java <-> Python UdpDirectSession + WebRtcDataBridge + FastAPI ASGI over APDF x Symmetric CGNAT."""
    import shutil
    import subprocess
    from pathlib import Path
    from services.webrtc_p2p import udp_direct as ud
    from services.webrtc_p2p.udp_direct import UdpDirectSession, derive_direct_master_key
    from workstep_gateway_protocol import FrameType, ProxyFrame
    from workstep_webrtc_signal.stun import build_stun_binding_response, parse_stun_binding_request

    uvloop = pytest.importorskip('uvloop')
    if not shutil.which('javac'):
        pytest.skip('JDK unavailable')

    root = Path(__file__).resolve().parents[3]
    source_dir = root / 'apps/android/app/src/main/java/com/workstep/android'
    compiled = subprocess.run(
        [
            'javac', '-d', str(tmp_path),
            str(source_dir / 'TcpProbeSocket.java'),
            str(source_dir / 'UdpDirectTunnel.java'),
            str(Path(__file__).parent / 'fixtures/webrtc/UdpDirectRunner.java'),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert compiled.returncode == 0, compiled.stderr

    async def exercise():
        loop = asyncio.get_running_loop()
        pair_key = 'X' * 32
        ticket = 'ticket-java-e2e'
        secret_hex = derive_direct_master_key(pair_key, ticket).hex()

        app = FastAPI()

        @app.get('/api/java-direct')
        async def java_direct():
            return {'ok': True, 'blob': 'Z' * 16384}

        transports: list[asyncio.DatagramTransport] = []

        async def make_udp(callback):
            class _Proto(asyncio.DatagramProtocol):
                def datagram_received(self, data, addr):
                    callback(data, addr)
            t, _ = await loop.create_datagram_endpoint(_Proto, local_addr=('127.0.0.1', 0))
            transports.append(t)
            return t

        # Two loopback STUN observers for Python desktop session.
        desk_observers = []
        for _ in range(2):
            box: list[asyncio.DatagramTransport] = []
            def make_obs(holder):
                def on_rx(data, addr):
                    tx = parse_stun_binding_request(data)
                    if tx:
                        holder[0].sendto(build_stun_binding_response(tx, *addr), addr)
                return on_rx
            obs = await make_udp(make_obs(box))
            box.append(obs)
            desk_observers.append(obs)

        monkeypatch.setattr(ud, 'UDP_OBSERVERS', tuple(t.get_extra_info('sockname') for t in desk_observers))
        monkeypatch.setattr(ud, 'public_ipv4_route', AsyncMock(return_value=('127.0.0.1', None)))

        async def verify_pair_key(candidate: str) -> bool:
            return candidate == pair_key

        async def send_signal(_payload: dict) -> None:
            return None

        session = UdpDirectSession(
            session_id='sess-java',
            device_id='dev-java',
            pair_key=pair_key,
            expected_ticket=ticket,
            verify_pair_key=verify_pair_key,
            asgi_app=app,
            send_signal=send_signal,
            on_closed=lambda _sid: None,
            enable_port_map=False,
            handshake_timeout=12.0,
        )
        proc = None
        try:
            mapped = await session.prepare()
            desk_addr = (mapped['host'], mapped['port'])

            # Strict APDF Desktop NAT + Disjoint PBA Symmetric Phone CGNAT relay.
            apdf_contacted: set[int] = set()
            phone_by_cgnat: dict[int, tuple[str, int]] = {}
            cgnat_by_phone: dict[tuple[str, int], asyncio.DatagramTransport] = {}
            cgnat_pool: list[asyncio.DatagramTransport] = []

            for _ in range(12):
                def make_back(holder):
                    def on_from_desk(data, addr):
                        if addr != desk_addr:
                            return
                        port = holder[0].get_extra_info('sockname')[1]
                        apdf_contacted.add(port)
                        phone_addr = phone_by_cgnat.get(port)
                        if phone_addr is not None:
                            wan_ingress.sendto(data, phone_addr)
                    return on_from_desk
                box = []
                t = await make_udp(make_back(box))
                box.append(t)
                cgnat_pool.append(t)

            def on_wan_inbound(data, addr):
                t = cgnat_by_phone.get(addr)
                if t is None:
                    t = cgnat_pool[len(cgnat_by_phone) % len(cgnat_pool)]
                    cgnat_by_phone[addr] = t
                    phone_by_cgnat[t.get_extra_info('sockname')[1]] = addr
                cgnat_port = t.get_extra_info('sockname')[1]
                if cgnat_port in apdf_contacted:
                    t.sendto(data, desk_addr)

            wan_ingress = await make_udp(on_wan_inbound)

            def on_phone_stun(data, addr):
                tx = parse_stun_binding_request(data)
                if not tx:
                    return
                cgnat_port = cgnat_pool[0].get_extra_info('sockname')[1]
                pba_base = (cgnat_port // 1024) * 1024
                fake_port = pba_base + ((cgnat_port - pba_base + 29) % 1024)
                if fake_port < 1024:
                    fake_port = pba_base + 500
                phone_obs.sendto(build_stun_binding_response(tx, '127.0.0.1', fake_port), addr)

            phone_obs = await make_udp(on_phone_stun)

            proc = await asyncio.create_subprocess_exec(
                'java', '-cp', str(tmp_path), 'com.workstep.android.UdpDirectRunner',
                secret_hex,
                str(phone_obs.get_extra_info('sockname')[1]),
                str(wan_ingress.get_extra_info('sockname')[1]),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )

            ready_line = (await asyncio.wait_for(proc.stdout.readline(), timeout=5.0)).decode().strip()
            assert ready_line.startswith('READY:127.0.0.1:'), ready_line
            advertised_port = int(ready_line.rsplit(':', 1)[1])

            session.start_punch('127.0.0.1', [advertised_port])
            open_line = (await asyncio.wait_for(proc.stdout.readline(), timeout=12.0)).decode().strip()
            assert open_line.startswith('OPEN:'), open_line

            # Send p2p.auth from real Java UdpDirectTunnel to real Python WebRtcDataBridge!
            auth_msg = json.dumps({'type': 'p2p.auth', 'ticket': ticket, 'pair_key': pair_key})
            proc.stdin.write(f'T:{auth_msg}\n'.encode())
            await proc.stdin.drain()
            rxt = (await asyncio.wait_for(proc.stdout.readline(), timeout=4.0)).decode().strip()
            assert rxt.startswith('RXT:'), rxt
            auth_resp = json.loads(rxt[4:])
            assert auth_resp['type'] == 'p2p.ready'
            assert auth_resp['device_id'] == 'dev-java'
            assert auth_resp['candidate_info']['transport'] == 'udp-multi'

            # Issue HTTP GET /api/java-direct (16KB JSON body across multiple encrypted WSD2 chunks!).
            req_start = ProxyFrame(
                stream_id='j-1',
                type=FrameType.http_request,
                payload={'phase': 'start', 'method': 'GET', 'path': '/api/java-direct', 'query': '', 'headers': []},
            ).model_dump_json()
            req_end = ProxyFrame(stream_id='j-1', type=FrameType.http_request, payload={'phase': 'end'}).model_dump_json()
            proc.stdin.write(f'T:{req_start}\nT:{req_end}\n'.encode())
            await proc.stdin.drain()

            lines = []
            while True:
                line = (await asyncio.wait_for(proc.stdout.readline(), timeout=5.0)).decode().strip()
                lines.append(line)
                if line.startswith('RXT:') and '"phase":"end"' in line.replace(' ', ''):
                    break
            assert any(l.startswith('RXT:') and '"status":200' in l.replace(' ', '') for l in lines), lines
            total_bin = sum(int(l.split(':')[1]) for l in lines if l.startswith('RXB:'))
            assert total_bin > 16384, lines
            assert any(l.startswith('RXT:') and '"phase":"end"' in l.replace(' ', '') for l in lines), lines

            proc.stdin.write(b'CLOSE\n')
            await proc.stdin.drain()
            await asyncio.wait_for(proc.wait(), timeout=5.0)
        finally:
            if proc is not None and proc.returncode is None:
                proc.kill()
                await proc.wait()
            await session.close()
            for t in transports:
                t.close()

    with asyncio.Runner(loop_factory=uvloop.new_event_loop) as runner:
        runner.run(exercise())


@pytest.mark.asyncio
async def test_sack_repairs_a_download_gap_without_waiting_for_retransmission_timer():
    from services.webrtc_p2p.udp_direct import UdpReliableChannel, Wsd2Cipher, Wsd2Kind
    send_key, recv_key = b'a' * 32, b'b' * 32
    emitted = []
    sender = UdpReliableChannel(send_key=send_key, recv_key=recv_key,
        send_datagram=emitted.append, on_text=AsyncMock(), on_bytes=AsyncMock(), initial_rto=5)
    peer = Wsd2Cipher(send_key=recv_key, recv_key=send_key)
    try:
        await sender.send_bytes(b'x' * 5500)
        assert len(emitted) == 5
        def sack(mask):
            sender.handle_datagram(peer.seal(Wsd2Kind.ACK, msg_seq=0, ack_seq=0, sack_mask=mask))
        # Only two distinct later segments arrived. Repeated reports are not new evidence.
        for _ in range(4):
            sack(0b110)
        assert len(emitted) == 5
        sack(0b1110)
        assert len(emitted) == 6, 'three distinct later acknowledgements should repair missing segment 1 immediately'
        decoded = peer.open(emitted[-1])
        assert decoded is not None and decoded[2] == 1
        sack(0b11110)
        assert len(emitted) == 6, 'one loss episode must not repeatedly retransmit the same gap'
    finally:
        await sender.close(notify_peer=False)


@pytest.mark.asyncio
async def test_bulk_download_recovers_repeated_gaps_over_a_delayed_link():
    """A multi-megabyte image/HTML transfer must not stall behind each missing packet."""
    from services.webrtc_p2p.udp_direct import UdpReliableChannel, WSD2_HEADER
    loop = asyncio.get_running_loop()
    delivered = loop.create_future()
    dropped = set()
    handles = []
    payload = bytes(range(256)) * 8192

    async def receive(data):
        if not delivered.done():
            delivered.set_result(data)

    def downlink(packet):
        seq = WSD2_HEADER.unpack_from(packet)[4]
        if seq % 64 == 1 and seq not in dropped:
            dropped.add(seq)
            return
        handles.append(loop.call_later(0.025, receiver.handle_datagram, packet))

    sender = UdpReliableChannel(send_key=b'a' * 32, recv_key=b'b' * 32,
        send_datagram=downlink, on_text=AsyncMock(), on_bytes=AsyncMock(), initial_rto=5)
    receiver = UdpReliableChannel(send_key=b'b' * 32, recv_key=b'a' * 32,
        send_datagram=lambda packet: handles.append(loop.call_later(0.025, sender.handle_datagram, packet)),
        on_text=AsyncMock(), on_bytes=receive)
    sender.start()
    receiver.start()
    max_lag = 0

    async def canary():
        nonlocal max_lag
        while True:
            before = loop.time()
            await asyncio.sleep(0.01)
            max_lag = max(max_lag, loop.time() - before - 0.01)

    monitor = asyncio.create_task(canary())
    try:
        started = loop.time()
        async with asyncio.timeout(4):
            await sender.send_bytes(payload)
            assert await delivered == payload
        assert len(dropped) > 20
        assert max_lag < 0.1
        print(f'2 MiB, 50 ms RTT, {len(dropped)} lost packets: {loop.time() - started:.2f}s; max loop lag {max_lag:.3f}s')
    finally:
        monitor.cancel()
        await asyncio.gather(monitor, return_exceptions=True)
        await sender.close(notify_peer=False)
        await receiver.close(notify_peer=False)
        for handle in handles:
            handle.cancel()


def test_udp_direct_keepalive_interval_is_5s():
    from services.webrtc_p2p.udp_direct import IDLE_TIMEOUT, KEEPALIVE_INTERVAL

    assert KEEPALIVE_INTERVAL == 5.0
    assert IDLE_TIMEOUT == 35.0


@pytest.mark.asyncio
async def test_udp_reliable_channel_control_text_bypasses_bulk_window_backpressure():
    """Small control messages like p2p.pong must not starve behind a stalled bulk send_bytes."""
    from services.webrtc_p2p.udp_direct import (
        MAX_SEGMENT_PAYLOAD,
        SEND_WINDOW,
        UdpReliableChannel,
        Wsd2Cipher,
        Wsd2Kind,
    )

    emitted: list[bytes] = []
    sender = UdpReliableChannel(
        send_key=b'a' * 32,
        recv_key=b'b' * 32,
        send_datagram=emitted.append,
        on_text=AsyncMock(),
        on_bytes=AsyncMock(),
        initial_rto=10.0,
    )
    peer = Wsd2Cipher(send_key=b'b' * 32, recv_key=b'a' * 32)
    # Fill the bulk send window without ACKing so the next bulk send blocks.
    await sender.send_bytes(b'x' * (MAX_SEGMENT_PAYLOAD * SEND_WINDOW))
    assert len(sender._inflight) == SEND_WINDOW

    bulk_task = asyncio.create_task(sender.send_bytes(b'y' * (MAX_SEGMENT_PAYLOAD * 4)))
    await asyncio.sleep(0.02)
    assert not bulk_task.done()

    try:
        # Control text (p2p.pong) must emit immediately instead of blocking on bulk backpressure.
        await asyncio.wait_for(
            sender.send_text('{"type":"p2p.pong","nonce":"n1"}'),
            timeout=0.3,
        )
        decoded = [peer.open(pkt) for pkt in emitted]
        text_payloads = [d[5] for d in decoded if d is not None and d[0] == Wsd2Kind.TEXT_END]
        assert b'{"type":"p2p.pong","nonce":"n1"}' in text_payloads
    finally:
        bulk_task.cancel()
        await asyncio.gather(bulk_task, return_exceptions=True)
        await sender.close(notify_peer=False)


@pytest.mark.asyncio
async def test_udp_reliable_channel_partial_window_bulk_send_does_not_block_control_text():
    """A multi-chunk bulk send hitting SEND_WINDOW mid-message must not hold _send_lock and block p2p.pong."""
    from services.webrtc_p2p.udp_direct import (
        MAX_SEGMENT_PAYLOAD,
        SEND_WINDOW,
        UdpReliableChannel,
        Wsd2Cipher,
        Wsd2Kind,
    )

    emitted: list[bytes] = []
    sender = UdpReliableChannel(
        send_key=b'a' * 32,
        recv_key=b'b' * 32,
        send_datagram=emitted.append,
        on_text=AsyncMock(),
        on_bytes=AsyncMock(),
        initial_rto=10.0,
    )
    peer = Wsd2Cipher(send_key=b'b' * 32, recv_key=b'a' * 32)
    # Leave only 2 segments free (< 24 chunks for a 32 KiB HTTP frame).
    await sender.send_bytes(b'x' * (MAX_SEGMENT_PAYLOAD * (SEND_WINDOW - 2)))
    assert len(sender._inflight) == SEND_WINDOW - 2

    bulk_task = asyncio.create_task(sender.send_bytes(b'y' * 32768))
    await asyncio.sleep(0.02)
    assert not bulk_task.done()

    try:
        # Must NOT deadlock behind bulk_task holding _send_lock waiting for ACKs.
        await asyncio.wait_for(
            sender.send_text('{"type":"p2p.pong","nonce":"partial-win"}'),
            timeout=0.2,
        )
        decoded = [peer.open(pkt) for pkt in emitted]
        text_payloads = [d[5] for d in decoded if d is not None and d[0] == Wsd2Kind.TEXT_END]
        assert b'{"type":"p2p.pong","nonce":"partial-win"}' in text_payloads
    finally:
        bulk_task.cancel()
        await asyncio.gather(bulk_task, return_exceptions=True)
        await sender.close(notify_peer=False)


@pytest.mark.asyncio
async def test_udp_port_map_records_granted_lifetime_and_renews_pcp_and_nat_pmp():
    import socket
    import struct
    from ipaddress import IPv4Address
    from services.webrtc_p2p.udp_port_map import (
        _IPV4_MAPPED_PREFIX,
        renew_udp_port_mapping,
        try_map_udp_port,
    )

    requests_seen: list[tuple[str, int]] = []

    class FakeRouter(asyncio.DatagramProtocol):
        def connection_made(self, transport):
            self.transport = transport

        def datagram_received(self, data: bytes, addr):
            # PCP MAP request (version=2, opcode=1)
            if len(data) >= 60 and data[0] == 2 and data[1] == 1:
                req_life = struct.unpack("!I", data[4:8])[0]
                nonce = data[24:36]
                int_port, ext_port = struct.unpack("!HH", data[40:44])
                requests_seen.append(("pcp", req_life))
                granted_life = min(req_life, 90)
                resp = (
                    struct.pack("!BBHI", 2, 0x81, 0, granted_life)
                    + struct.pack("!I", 1234)
                    + bytes(12)
                    + struct.pack("!12sB3sHH", nonce, 17, b"\x00\x00\x00", int_port, ext_port or int_port)
                    + _IPV4_MAPPED_PREFIX
                    + IPv4Address("93.184.216.34").packed
                )
                self.transport.sendto(resp, addr)

    loop = asyncio.get_running_loop()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    sock.setblocking(False)
    pmp_port = sock.getsockname()[1]
    transport, _ = await loop.create_datagram_endpoint(FakeRouter, sock=sock)
    try:
        lease = await try_map_udp_port(
            41234,
            expected_external_host="93.184.216.34",
            gateway_info=("127.0.0.1", "127.0.0.1", None),
            pmp_port=pmp_port,
            enable_upnp=False,
            timeout=1.0,
        )
        assert lease is not None
        assert lease.protocol == "pcp"
        assert requests_seen[0] == ("pcp", 600)
        assert lease.lease_seconds == 90

        renewed = await renew_udp_port_mapping(lease, pmp_port=pmp_port, timeout=1.0)
        assert renewed is not None
        assert renewed.external_port == lease.external_port
        assert renewed.lease_seconds == 90
        assert len(requests_seen) == 2
    finally:
        transport.close()


@pytest.mark.asyncio
async def test_port_mapping_renewal_loop_renews_before_expiry_and_stops_on_close():
    from services.webrtc_p2p.udp_port_map import PortMappingLease, run_port_mapping_renewal_loop

    lease = PortMappingLease(
        protocol="pcp",
        external_host="198.51.100.10",
        external_port=41234,
        internal_port=41234,
        gateway="192.168.1.1",
        lease_seconds=60,
    )
    renewals: list[int] = []
    closed = asyncio.Event()

    async def fake_renew(current: PortMappingLease) -> PortMappingLease:
        renewals.append(current.external_port)
        if len(renewals) >= 2:
            closed.set()
        return current

    await asyncio.wait_for(
        run_port_mapping_renewal_loop(
            get_lease=lambda: lease,
            set_lease=lambda _v: None,
            stop_event=closed,
            renew_fn=fake_renew,
            min_interval=0.02,
            interval_scale=0.0005,
        ),
        timeout=1.0,
    )
    assert renewals == [41234, 41234]


@pytest.mark.asyncio
async def test_udp_reliable_channel_delivery_loop_survives_handler_exception():
    from services.webrtc_p2p.udp_direct import UdpReliableChannel, derive_session_keys

    c2s, s2c = derive_session_keys(b"m" * 32, b"c" * 16, b"s" * 16)
    delivered: list[str] = []
    client_ch: UdpReliableChannel | None = None
    server_ch: UdpReliableChannel | None = None

    async def on_server_text(text: str) -> None:
        if text == "boom":
            raise ValueError("malformed frame")
        delivered.append(text)

    async def noop_bytes(_data: bytes) -> None:
        return None

    async def noop_text(_text: str) -> None:
        return None

    client_ch = UdpReliableChannel(
        send_key=c2s,
        recv_key=s2c,
        send_datagram=lambda pkt: server_ch.handle_datagram(pkt) if server_ch else None,
        on_text=noop_text,
        on_bytes=noop_bytes,
    )
    server_ch = UdpReliableChannel(
        send_key=s2c,
        recv_key=c2s,
        send_datagram=lambda pkt: client_ch.handle_datagram(pkt) if client_ch else None,
        on_text=on_server_text,
        on_bytes=noop_bytes,
    )
    client_ch.start()
    server_ch.start()
    try:
        await client_ch.send_text("boom")
        await client_ch.send_text("alive-after-error")
        async with asyncio.timeout(1.0):
            while "alive-after-error" not in delivered:
                await asyncio.sleep(0.01)
        assert delivered == ["alive-after-error"]
    finally:
        await client_ch.close()
        await server_ch.close()


@pytest.mark.asyncio
async def test_udp_direct_session_migrates_peer_address_only_after_aead_auth():
    from services.webrtc_p2p.udp_direct import (
        UdpDirectSession,
        Wsd2Cipher,
        Wsd2Kind,
        derive_direct_master_key,
        derive_session_keys,
    )

    sent_packets: list[tuple[bytes, tuple[str, int]]] = []

    class FakeTransport:
        def sendto(self, data: bytes, addr: tuple[str, int]) -> None:
            sent_packets.append((data, addr))

        def close(self) -> None:
            pass

    session = UdpDirectSession(
        session_id="sid-migrate",
        device_id="dev-1",
        pair_key="k" * 32,
        expected_ticket="ticket-migrate",
        verify_pair_key=AsyncMock(return_value=True),
        asgi_app=FastAPI(),
        send_signal=AsyncMock(),
    )
    session.transport = FakeTransport()  # type: ignore[assignment]
    session.local_endpoint = {"host": "198.51.100.2", "port": 50000}

    client_nonce = b"\x11" * 16
    server_nonce = b"\x22" * 16
    data_confirmed = asyncio.Event()
    old_addr = ("203.0.113.10", 40001)
    new_addr = ("203.0.113.10", 49999)
    session._setup_encrypted_bridge(old_addr, client_nonce, server_nonce, data_confirmed)

    master = derive_direct_master_key("k" * 32, "ticket-migrate")
    c2s, s2c = derive_session_keys(master, client_nonce, server_nonce)
    client_cipher = Wsd2Cipher(send_key=c2s, recv_key=s2c)
    forged_cipher = Wsd2Cipher(send_key=b"\x99" * 32, recv_key=s2c)

    try:
        # 1. Forged packet from new_addr must be ignored and must not migrate peer_addr.
        forged_ping = forged_cipher.seal(Wsd2Kind.PING, msg_seq=0, ack_seq=0, sack_mask=0)
        session._proto.datagram_received(forged_ping, new_addr)
        assert session.candidate_info["remote_address"] == "203.0.113.10:40001"
        assert sent_packets == []

        # 2. Authentic AEAD packet from new_addr migrates peer_addr and receives PONG at new_addr.
        valid_ping = client_cipher.seal(Wsd2Kind.PING, msg_seq=0, ack_seq=0, sack_mask=0)
        session._proto.datagram_received(valid_ping, new_addr)
        assert session.candidate_info["remote_address"] == "203.0.113.10:49999"
        assert len(sent_packets) == 1
        pong_wire, pong_target = sent_packets[0]
        assert pong_target == new_addr
        unpacked = client_cipher.open(pong_wire)
        assert unpacked is not None and unpacked[0] == Wsd2Kind.PONG
    finally:
        await session.close()
