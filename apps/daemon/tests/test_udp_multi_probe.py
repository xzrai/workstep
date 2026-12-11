"""Authenticated UDP traversal, including a destination-filtered NAT simulation."""
import asyncio
import socket

import pytest


def test_daemon_event_loop_maps_and_authenticates_on_one_udp_port(monkeypatch):
    from unittest.mock import AsyncMock
    from services.webrtc_p2p import udp_multi_probe as udp
    from workstep_webrtc_signal.stun import build_stun_binding_response, parse_stun_binding_request

    uvloop = pytest.importorskip('uvloop')

    async def exercise():
        loop = asyncio.get_running_loop()
        endpoints = []
        observations = []
        class Observer(asyncio.DatagramProtocol):
            def connection_made(self, transport):
                self.transport = transport

            def datagram_received(self, packet, addr):
                tx = parse_stun_binding_request(packet)
                if tx:
                    observations.append(addr)
                    self.transport.sendto(build_stun_binding_response(tx, *addr), addr)

        probe = udp.UdpMultiProbe(bytes(32))
        try:
            # Redirect only the fixed STUN destinations to two ephemeral loopback servers.
            for _ in range(2):
                transport, _ = await loop.create_datagram_endpoint(Observer, local_addr=('127.0.0.1', 0))
                endpoints.append(transport)
            monkeypatch.setattr(udp, 'UDP_OBSERVERS', tuple(t.get_extra_info('sockname') for t in endpoints))
            monkeypatch.setattr(udp, 'public_ipv4_route', AsyncMock(return_value=('127.0.0.1', None)))
            mapped = await probe.prepare()
            assert observations == [(mapped['host'], mapped['port'])] * 2
            frames = asyncio.Queue()
            class Phone(asyncio.DatagramProtocol):
                def datagram_received(self, packet, addr):
                    frames.put_nowait((udp.decode_frame(bytes(32), packet), addr))
            phone, _ = await loop.create_datagram_endpoint(Phone, local_addr=('127.0.0.1', 0))
            endpoints.append(phone)
            async with asyncio.TaskGroup() as group:
                group.create_task(probe.punch(*phone.get_extra_info('sockname')))
                addr = (mapped['host'], mapped['port'])
                nonce = b'v' * 16
                for packet, expected in [('C','S'), ('A','D')]:
                    phone.sendto(udp.encode_frame(bytes(32), packet, nonce), addr)
                    async with asyncio.timeout(2):
                        while True:
                            reply, source = await frames.get()
                            assert source == addr
                            if reply == (expected, nonce):
                                break
                phone.sendto(udp.encode_frame(bytes(32), 'F', nonce), addr)
            assert probe.authenticated
        finally:
            await probe.close()
            for transport in endpoints:
                transport.close()

    with asyncio.Runner(loop_factory=uvloop.new_event_loop) as runner:
        runner.run(exercise())


def test_frames_require_session_key_and_exact_length():
    from services.webrtc_p2p.udp_multi_probe import encode_frame, decode_frame
    packet = encode_frame(b'x' * 32, 'C', bytes(16))
    assert decode_frame(b'x' * 32, packet) == ('C', bytes(16))
    assert decode_frame(b'y' * 32, packet) is None
    assert decode_frame(b'x' * 32, packet + b'x') is None
    assert decode_frame(b'x' * 32, packet[:-1]) is None


def test_reports_do_not_include_secrets():
    from services.webrtc_p2p.udp_multi_probe import safe_udp_report
    assert safe_udp_report({'test':'udp-multi-v1','sent':8192,'authenticated':False,
        'pair_key':'secret','error':'fake\nlog','desktopPeer':'8.8.8.8:12345'}) == {
        'test':'udp-multi-v1','sent':8192,'authenticated':False,'desktopPeer':'8.8.8.8:12345'}


@pytest.mark.asyncio
async def test_probe_learns_actual_port_and_requires_round_trip_confirmation():
    from services.webrtc_p2p.udp_multi_probe import UdpMultiProbe, encode_frame, decode_frame
    key = b'x' * 32
    probe = UdpMultiProbe(key, timeout=2)
    source = await probe._bind('127.0.0.1')
    announced = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    announced.bind(('127.0.0.1', 0))
    announced.setblocking(False)
    peer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    peer.bind(('127.0.0.1', 0)); peer.setblocking(False)
    loop = asyncio.get_running_loop()
    task = asyncio.create_task(probe.punch(*announced.getsockname()))
    nonce = b'n' * 16
    try:
        packet, sender = await asyncio.wait_for(loop.sock_recvfrom(announced, 512), 1)
        assert sender == source and decode_frame(key, packet)[0] == 'P'
        await loop.sock_sendto(peer, encode_frame(b'y' * 32, 'C', nonce), source)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(loop.sock_recvfrom(peer, 512), .1)
        await loop.sock_sendto(peer, encode_frame(key, 'C', nonce), source)
        packet, addr = await asyncio.wait_for(loop.sock_recvfrom(peer, 512), 1)
        while decode_frame(key, packet)[0] != 'S':
            packet, addr = await asyncio.wait_for(loop.sock_recvfrom(peer, 512), 1)
        await loop.sock_sendto(peer, encode_frame(key, 'A', nonce), addr)
        packet, addr = await asyncio.wait_for(loop.sock_recvfrom(peer, 512), 1)
        while decode_frame(key, packet)[0] != 'D':
            packet, addr = await asyncio.wait_for(loop.sock_recvfrom(peer, 512), 1)
        assert not probe.authenticated
        await loop.sock_sendto(peer, encode_frame(key, 'F', nonce), addr)
        await task
        assert probe.authenticated
        assert probe.peer == f'127.0.0.1:{peer.getsockname()[1]}'
        assert probe.valid_received >= 3
    finally:
        task.cancel(); await asyncio.gather(task, return_exceptions=True)
        announced.close(); peer.close(); await probe.close()


@pytest.mark.asyncio
async def test_second_observed_port_opens_the_only_bidirectional_path():
    from services.webrtc_p2p.udp_multi_probe import UdpMultiProbe, encode_frame, decode_frame
    key = b'k' * 32
    probe = UdpMultiProbe(key, timeout=2)
    loop = asyncio.get_running_loop()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as first, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as second:
        first.bind(('127.0.0.1', 0))
        second.bind(('127.0.0.1', 0))
        second.setblocking(False)
        try:
            address = await probe._bind('127.0.0.1')
            ports = [first.getsockname()[1], second.getsockname()[1]]
            task = asyncio.create_task(probe.punch('127.0.0.1', ports))
            nonce = b'n' * 16
            try:
                # First socket discards all packets. The second grants return traffic
                # only after this same desktop socket has contacted its public port.
                packet, source = await asyncio.wait_for(loop.sock_recvfrom(second, 512), 1)
                assert source == address and decode_frame(key, packet)[0] == 'P'
                for kind, expected in [('C', 'S'), ('A', 'D')]:
                    await loop.sock_sendto(second, encode_frame(key, kind, nonce), address)
                    async with asyncio.timeout(1):
                        while True:
                            packet, source = await loop.sock_recvfrom(second, 512)
                            if decode_frame(key, packet) == (expected, nonce):
                                break
                await loop.sock_sendto(second, encode_frame(key, 'F', nonce), address)
                await task
                assert probe.authenticated and probe.peer.endswith(f':{ports[1]}')
                assert probe.diagnostics()['candidateCount'] == 2
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        finally:
            await probe.close()


@pytest.mark.asyncio
async def test_untrusted_packets_cannot_select_peer_or_keep_probe_alive():
    from services.webrtc_p2p.udp_multi_probe import UdpMultiProbe, encode_frame
    probe = UdpMultiProbe(b'x' * 32, timeout=.12)
    source = await probe._bind('127.0.0.1')
    peer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    peer.bind(('127.0.0.1', 0)); peer.setblocking(False)
    loop = asyncio.get_running_loop()
    task = asyncio.create_task(probe.punch('127.0.0.1', peer.getsockname()[1]))
    ticks = 0
    try:
        for _ in range(4):
            await loop.sock_sendto(peer, encode_frame(b'y' * 32, 'C', bytes(16)), source)
            await asyncio.sleep(.015); ticks += 1
        with pytest.raises(TimeoutError): await task
        assert ticks == 4 and probe.valid_received == 0 and not probe.authenticated
        assert probe.sent <= 2
        assert probe.peer == ''
    finally:
        peer.close(); await probe.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('prefer_ipv6', ['false', 'true'], ids=['ipv4-default', 'ipv6-default'])
async def test_android_java_through_destination_mapping_and_ip_filter(tmp_path, prefer_ipv6):
    """The phone changes public port by destination. The desktop filters by remote IP."""
    import shutil
    from pathlib import Path
    from services.webrtc_p2p.udp_multi_probe import UdpMultiProbe
    from workstep_webrtc_signal.stun import build_stun_binding_response, parse_stun_binding_request
    if not shutil.which('javac'):
        pytest.skip('JDK unavailable')
    root = Path(__file__).resolve().parents[3]
    source = root / 'apps/android/app/src/main/java/com/workstep/android'
    compiler = await asyncio.create_subprocess_exec('javac', '-d', str(tmp_path),
        str(source / 'TcpProbeSocket.java'), str(source / 'UdpMultiProbe.java'),
        str(Path(__file__).parent / 'fixtures/webrtc/UdpMultiRunner.java'),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    _, err = await compiler.communicate()
    assert compiler.returncode == 0, err.decode()
    loop = asyncio.get_running_loop()
    probe = UdpMultiProbe(bytes(32), timeout=4)
    source = await probe._bind('127.0.0.1')
    state = {'phone': None, 'opened': False, 'dropped': 0, 'lost_s':False, 'lost_f':False}
    class PhoneNat(asyncio.DatagramProtocol):
        def connection_made(self, transport): self.transport = transport
        def datagram_received(self, packet, addr):
            if packet[4:5] == b'S' and not state['lost_s']:
                state['lost_s'] = True
                return
            if state['phone']:
                ingress.transport.sendto(packet, state['phone'])
    class DesktopNat(asyncio.DatagramProtocol):
        def connection_made(self, transport): self.transport = transport
        def datagram_received(self, packet, addr):
            state['phone'] = addr
            if packet[4:5] == b'F' and not state['lost_f']:
                state['lost_f'] = True
                return
            if state['opened']:
                phone_nat.transport.sendto(packet, source)
            else:
                state['dropped'] += 1
    ingress = DesktopNat(); phone_nat = PhoneNat()
    ingress_transport, _ = await loop.create_datagram_endpoint(lambda: ingress, local_addr=('127.0.0.1', 0))
    nat_transport, _ = await loop.create_datagram_endpoint(lambda: phone_nat, local_addr=('127.0.0.1', 0))
    class ObserverMapping(asyncio.DatagramProtocol):
        def connection_made(self, transport):
            self.transport = transport

        def datagram_received(self, packet, addr):
            tx = parse_stun_binding_request(packet)
            if tx:
                mapped = self.transport.get_extra_info('sockname')
                self.transport.sendto(build_stun_binding_response(tx, *mapped), addr)
            elif addr == source and packet[4:5] == b'P':
                state['opened'] = True

    observer, _ = await loop.create_datagram_endpoint(ObserverMapping, local_addr=('127.0.0.1', 0))
    process = await asyncio.create_subprocess_exec('java', f'-Djava.net.preferIPv6Addresses={prefer_ipv6}',
        '-cp', str(tmp_path), 'com.workstep.android.UdpMultiRunner', str(observer.get_extra_info('sockname')[1]),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    task = None
    try:
        process.stdin.write(b'00' * 32 + b'\n'); await process.stdin.drain()
        mapped = (await asyncio.wait_for(process.stdout.readline(), 5)).decode().strip()
        if not mapped:
            _, err = await asyncio.wait_for(process.communicate(), 2)
            pytest.fail(f'Phone failed before obtaining an IPv4 mapping: {err.decode()}')
        assert mapped.startswith('127.0.0.1:')
        advertised = int(mapped.split(':')[1])
        actual = nat_transport.get_extra_info('sockname')[1]
        assert advertised != actual
        process.stdin.write(f"127.0.0.1:{ingress_transport.get_extra_info('sockname')[1]}\n".encode())
        await process.stdin.drain()
        await asyncio.sleep(.12)
        assert state['dropped'] > 0  # Ordinary peer HELLOs could not get through.
        task = asyncio.create_task(probe.punch('127.0.0.1', advertised))
        result = await asyncio.wait_for(process.stdout.readline(), 6)
        await task
        assert result.startswith(b'done:true:'), result
        assert probe.authenticated and probe.peer == f'127.0.0.1:{actual}'
        assert state['lost_s'] and state['lost_f']
        await asyncio.wait_for(process.wait(), 2)
        assert process.returncode == 0
    finally:
        if task:
            task.cancel(); await asyncio.gather(task, return_exceptions=True)
        if process.returncode is None:
            process.kill(); await process.wait()
        ingress_transport.close(); nat_transport.close()
        observer.close(); await probe.close()


@pytest.mark.asyncio
async def test_udp_session_rejects_private_destination_on_public_signal(monkeypatch):
    from unittest.mock import AsyncMock
    from services.webrtc_p2p.client import WebRtcClientService
    service = WebRtcClientService()
    service.get_settings = AsyncMock(return_value={'signal_url':'https://signal.example'})
    ws = AsyncMock()
    await service._run_udp_probe(ws, {'session_id':'test','p2p_ticket':'ticket',
        'udp_probe':{'version':1,'host':'127.0.0.1','port':2345}})
    import json
    result = json.loads(ws.send.await_args.args[0])
    assert result['error'] == 'udp_desktop_mapping_failed'
    assert result['udp_probe_version'] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('offer, ports', [({}, [2345]), ({'candidatePorts':[2345, 3456]}, [2345, 3456])])
async def test_udp_session_uses_existing_offer_answer_and_closes(monkeypatch, offer, ports):
    from unittest.mock import AsyncMock
    from services.webrtc_p2p.client import WebRtcClientService
    import json
    service = WebRtcClientService()
    service.get_settings = AsyncMock(return_value={'signal_url':'https://signal.example'})
    service._ensure_section_sync = lambda: {'pair_key':'key'}
    probe = AsyncMock()
    probe.prepare.return_value = {'host':'1.1.1.1','port':2345}
    probe.diagnostics = lambda: {'authenticated':True,'sent':12,'received':3,'validReceived':3}
    monkeypatch.setattr('services.webrtc_p2p.udp_multi_probe.UdpMultiProbe', lambda key:probe)
    ws = AsyncMock()
    await service._run_udp_probe(ws, {'session_id':'test','p2p_ticket':'ticket',
        'udp_probe':{'version':1,'host':'8.8.8.8','port':2345,**offer}})
    messages = [json.loads(call.args[0]) for call in ws.send.await_args_list]
    assert messages[0]['type'] == 'answer'
    assert messages[0]['udp_probe'] == {'host':'1.1.1.1','port':2345}
    assert messages[-1]['udp_outcome'] == 'success'
    assert messages[0]['udp_diagnostics']['candidateCount'] == len(ports)
    probe.punch.assert_awaited_once_with('8.8.8.8',ports)
    probe.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_existing_gateway_forwards_udp_metadata_with_trusted_ticket():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from workstep_webrtc_signal import SignalingHub
    from services.webrtc_p2p.udp_multi_probe import PROBE_SDP
    import json
    hub = SignalingHub()
    device = SimpleNamespace(device_id='device', ws=AsyncMock())
    session = SimpleNamespace(device_id='device', session_id='session', ws=AsyncMock(),
        p2p_ticket='trusted', ticket_delivered=False, stun_urls=[], tcp_stun={})
    hub._devices['device'] = device; hub._sessions['session'] = session
    request = {'type':'offer','sdp':PROBE_SDP,'p2p_ticket':'forged',
        'udp_probe':{'version':1,'host':'8.8.8.8','port':23456}}
    await hub.forward_from_client(session, json.dumps(request), request)
    forwarded = device.ws.send_json.await_args.args[0]
    assert forwarded['p2p_ticket'] == 'trusted'
    assert forwarded['udp_probe'] == request['udp_probe']
    reply = {'type':'answer','sdp':PROBE_SDP,'session_id':'session','udp_probe_version':1,
        'udp_outcome':'success','udp_diagnostics':{'authenticated':True}}
    await hub.forward_from_device(device, json.dumps(reply), reply)
    assert session.ws.send_json.await_args.args[0] == reply


def test_build_sweep_ports_prioritizes_neighbors_pba_block_and_random_birthday():
    import random
    from services.webrtc_p2p.udp_multi_probe import build_sweep_ports

    announced = [16663, 16975]
    ports = build_sweep_ports(announced, pba_block_size=1024, neighbor_radius=8, random_count=500, rng=random.Random(42))
    assert len(ports) == len(set(ports))
    assert all(1024 <= p <= 65535 for p in ports)
    assert 16663 not in ports and 16975 not in ports
    # Immediate sequential neighbors come first.
    assert set(ports[:32]) >= {16664, 16662, 16976, 16974}
    # Entire aligned 1024-port PBA block [16384, 17407] is covered before full-range random ports.
    pba_slice = set(ports[:1024])
    assert set(range(16384, 17408)) - set(announced) <= pba_slice
    # Full-range birthday random ports span well outside the single PBA block.
    outside_pba = [p for p in ports if p < 16384 or p >= 17408]
    assert len(outside_pba) == 500


@pytest.mark.asyncio
async def test_strict_apdf_and_pba_symmetric_cgnat_with_low_ttl_pinhole_opening(monkeypatch):
    """Strict Port-Restricted Cone (APDF) desktop x Symmetric CGNAT (PBA block) phone.

    Models the exact China Telecom (NAT3) x China Unicom (NAT4 PBA) topology:
    - Phone's STUN port != Phone's peer-facing port (both inside one 1024 PBA block).
    - Desktop NAT drops every inbound phone packet unless Desktop first sent a packet to that EXACT port.
    - Low-TTL (<= 4) packets from Desktop open Desktop's APDF pinhole and expire mid-network
      (never delivered to Phone), proving handshake 'S'/'D' packets restore normal TTL (> 4).
    """
    from services.webrtc_p2p import udp_multi_probe as udp

    key = b'p' * 32
    loop = asyncio.get_running_loop()
    probe = udp.UdpMultiProbe(
        key,
        timeout=5.0,
        sweep_grace=0.05,
        sweep_ttl=4,
        sweep_batch_size=8,
        sweep_batch_interval=0.004,
        sweep_random_count=200,
    )
    desk_addr = await probe._bind('127.0.0.1')

    # Phone's single socket sends from a disjoint CGNAT port inside the same 1024 PBA block [16384, 17407].
    stun_ports = [16663, 16975]
    cgnat_actual_port = 17120
    assert cgnat_actual_port not in stun_ports

    apdf_allowed_ports: set[int] = set()
    observed_ttls: dict[str, list[int]] = {'pinhole': [], 'handshake': []}
    phone_received: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue()

    # Intercept Desktop outbound sends to inspect real IP_TTL on the socket and enforce APDF + hop expiry.
    real_sendto = probe.transport.sendto

    def nat_intercept_sendto(data: bytes, addr=None):
        sock = probe.transport.get_extra_info('socket')
        ttl = sock.getsockopt(socket.IPPROTO_IP, socket.IP_TTL)
        dst_host, dst_port = addr
        assert dst_host == '127.0.0.1'
        # Crossing Desktop's NAT router creates the APDF pinhole for exact dst_port regardless of low TTL.
        apdf_allowed_ports.add(dst_port)
        decoded = udp.decode_frame(key, data)
        if ttl <= 4:
            observed_ttls['pinhole'].append(ttl)
            # Expires in Telecom backbone before reaching Phone's CGNAT!
            return
        if decoded and decoded[0] in ('S', 'D'):
            observed_ttls['handshake'].append(ttl)
        if dst_port == cgnat_actual_port and decoded is not None:
            phone_received.put_nowait(decoded)

    monkeypatch.setattr(probe.transport, 'sendto', nat_intercept_sendto)

    # Simulate Phone behind Symmetric CGNAT sending 'C' from cgnat_actual_port to Desktop's single EIM endpoint.
    nonce = b'z' * 16
    phone_done = asyncio.Event()
    dropped_before_open = 0

    async def phone_loop():
        nonlocal dropped_before_open
        phase = 'C'
        while not phone_done.is_set():
            frame = udp.encode_frame(key, phase, nonce)
            if cgnat_actual_port in apdf_allowed_ports:
                probe.inbox.datagram_received(frame, ('127.0.0.1', cgnat_actual_port))
            else:
                dropped_before_open += 1
            try:
                kind, rx_nonce = await asyncio.wait_for(phone_received.get(), timeout=0.02)
            except TimeoutError:
                continue
            if rx_nonce != nonce:
                continue
            if kind == 'S':
                phase = 'A'
            elif kind == 'D':
                phase = 'F'
                probe.inbox.datagram_received(udp.encode_frame(key, 'F', nonce), ('127.0.0.1', cgnat_actual_port))
                phone_done.set()

    # Event-loop responsiveness canary during sweep.
    max_tick_lag = 0.0
    stop_canary = asyncio.Event()

    async def canary():
        nonlocal max_tick_lag
        while not stop_canary.is_set():
            t0 = loop.time()
            await asyncio.sleep(0.01)
            lag = (loop.time() - t0) - 0.01
            if lag > max_tick_lag:
                max_tick_lag = lag

    phone_task = asyncio.create_task(phone_loop())
    canary_task = asyncio.create_task(canary())
    try:
        await probe.punch('127.0.0.1', stun_ports)
        await asyncio.wait_for(phone_done.wait(), timeout=2.0)
        assert probe.authenticated
        assert probe.peer == f'127.0.0.1:{cgnat_actual_port}'
        assert dropped_before_open > 0
        assert observed_ttls['pinhole'] and all(t == 4 for t in observed_ttls['pinhole'])
        assert observed_ttls['handshake'] and all(t >= 32 for t in observed_ttls['handshake'])
        assert probe.transport.get_extra_info('socket').getsockopt(socket.IPPROTO_IP, socket.IP_TTL) >= 32
        assert max_tick_lag < 0.08
    finally:
        stop_canary.set()
        phone_done.set()
        phone_task.cancel()
        canary_task.cancel()
        await asyncio.gather(phone_task, canary_task, return_exceptions=True)
        monkeypatch.setattr(probe.transport, 'sendto', real_sendto)
        await probe.close()


@pytest.mark.asyncio
async def test_strict_apdf_and_full_random_cgnat_birthday_paradox(monkeypatch):
    """Phone opens 256 sockets assigned ports uniformly across 1024..65535 (outside STUN PBA block)."""
    import random
    from services.webrtc_p2p import udp_multi_probe as udp

    key = b'b' * 32
    probe = udp.UdpMultiProbe(
        key,
        timeout=6.0,
        sweep_grace=0.05,
        sweep_ttl=4,
        sweep_batch_size=16,
        sweep_batch_interval=0.002,
        sweep_random_count=1500,
    )
    await probe._bind('127.0.0.1')

    rng = random.Random(12345)
    stun_ports = [16663, 16975]
    # 256 phone CGNAT ports strictly outside the STUN PBA block [16384, 17407].
    pool = [p for p in range(1024, 65536) if not (16384 <= p < 17408)]
    phone_cgnat_ports = rng.sample(pool, 256)

    apdf_allowed_ports: set[int] = set()
    phone_inbox: asyncio.Queue[tuple[int, str, bytes]] = asyncio.Queue()

    real_sendto = probe.transport.sendto

    def nat_intercept_sendto(data: bytes, addr=None):
        sock = probe.transport.get_extra_info('socket')
        ttl = sock.getsockopt(socket.IPPROTO_IP, socket.IP_TTL)
        _, dst_port = addr
        apdf_allowed_ports.add(dst_port)
        if ttl <= 4:
            return
        decoded = udp.decode_frame(key, data)
        if decoded is not None and dst_port in phone_cgnat_ports:
            phone_inbox.put_nowait((dst_port, decoded[0], decoded[1]))

    monkeypatch.setattr(probe.transport, 'sendto', nat_intercept_sendto)

    nonce = b'r' * 16
    phone_done = asyncio.Event()

    async def phone_256_sockets():
        selected_port = None
        phase = 'C'
        cursor = 0
        while not phone_done.is_set():
            if selected_port is None:
                # Emit a burst of 16 sockets per tick (modeling 256-socket continuous cycle).
                for _ in range(16):
                    p = phone_cgnat_ports[cursor % 256]
                    cursor += 1
                    if p in apdf_allowed_ports:
                        probe.inbox.datagram_received(udp.encode_frame(key, 'C', nonce), ('127.0.0.1', p))
            else:
                probe.inbox.datagram_received(udp.encode_frame(key, phase, nonce), ('127.0.0.1', selected_port))
            try:
                dst_port, kind, rx_nonce = await asyncio.wait_for(phone_inbox.get(), timeout=0.01)
            except TimeoutError:
                continue
            if rx_nonce != nonce:
                continue
            if kind == 'S' and (selected_port is None or selected_port == dst_port):
                selected_port = dst_port
                phase = 'A'
            elif kind == 'D' and selected_port == dst_port:
                phase = 'F'
                probe.inbox.datagram_received(udp.encode_frame(key, 'F', nonce), ('127.0.0.1', selected_port))
                phone_done.set()

    phone_task = asyncio.create_task(phone_256_sockets())
    try:
        await probe.punch('127.0.0.1', stun_ports)
        await asyncio.wait_for(phone_done.wait(), timeout=2.0)
        assert probe.authenticated
        winning_port = int(probe.peer.rsplit(':', 1)[1])
        assert winning_port in phone_cgnat_ports
        assert probe.diagnostics()['sweepPhase'] == 'wave1_low_ttl'
    finally:
        phone_done.set()
        phone_task.cancel()
        await asyncio.gather(phone_task, return_exceptions=True)
        monkeypatch.setattr(probe.transport, 'sendto', real_sendto)
        await probe.close()


@pytest.mark.asyncio
async def test_port_mapping_nat_pmp_adopts_matching_ip_and_releases_on_close():
    import struct
    from ipaddress import IPv4Address
    from services.webrtc_p2p.udp_port_map import try_map_udp_port, release_udp_port_mapping

    loop = asyncio.get_running_loop()
    received_ops: list[tuple[int, int]] = []

    class FakeNatPmpGateway(asyncio.DatagramProtocol):
        def __init__(self, ext_ip: str, ext_port: int):
            self.ext_ip = ext_ip
            self.ext_port = ext_port

        def connection_made(self, transport):
            self.transport = transport

        def datagram_received(self, data, addr):
            if len(data) == 2 and data[0] == 0 and data[1] == 0:
                received_ops.append((0, 0))
                reply = struct.pack('!BBHI', 0, 128, 0, 100) + IPv4Address(self.ext_ip).packed
                self.transport.sendto(reply, addr)
            elif len(data) == 12 and data[0] == 0 and data[1] == 1:
                _, _, _, int_port, req_ext, lifetime = struct.unpack('!BBHHHI', data)
                received_ops.append((1, lifetime))
                assigned = 0 if lifetime == 0 else self.ext_port
                reply = struct.pack('!BBHIHHI', 0, 129, 0, 101, int_port, assigned, lifetime)
                self.transport.sendto(reply, addr)

    # Case 1: Single NAT matching public IP -> succeeds and releases lease.
    transport, _ = await loop.create_datagram_endpoint(
        lambda: FakeNatPmpGateway('198.51.100.20', 54321),
        local_addr=('127.0.0.1', 0),
    )
    try:
        gw_port = transport.get_extra_info('sockname')[1]
        lease = await try_map_udp_port(
            54000,
            expected_external_host='198.51.100.20',
            gateway_info=('127.0.0.1', '127.0.0.1', None),
            pmp_port=gw_port,
            enable_upnp=False,
            timeout=1.0,
        )
        assert lease is not None
        assert lease.protocol == 'nat-pmp'
        assert lease.external_host == '198.51.100.20'
        assert lease.external_port == 54321
        await release_udp_port_mapping(lease, pmp_port=gw_port, timeout=0.5)
        await asyncio.sleep(0.05)
        assert (1, 0) in received_ops
    finally:
        transport.close()

    # Case 2: Double NAT returning private WAN IP -> strictly rejected.
    received_ops.clear()
    transport2, _ = await loop.create_datagram_endpoint(
        lambda: FakeNatPmpGateway('192.168.1.2', 54321),
        local_addr=('127.0.0.1', 0),
    )
    try:
        gw_port2 = transport2.get_extra_info('sockname')[1]
        lease2 = await try_map_udp_port(
            54000,
            expected_external_host='198.51.100.20',
            gateway_info=('127.0.0.1', '127.0.0.1', None),
            pmp_port=gw_port2,
            enable_upnp=False,
            timeout=0.5,
        )
        assert lease2 is None
    finally:
        transport2.close()


@pytest.mark.asyncio
async def test_port_mapping_timeout_does_not_block_event_loop():
    from services.webrtc_p2p.udp_port_map import try_map_udp_port

    loop = asyncio.get_running_loop()
    # Bind an unresponsive blackhole UDP port.
    blackhole, _ = await loop.create_datagram_endpoint(asyncio.DatagramProtocol, local_addr=('127.0.0.1', 0))
    max_lag = 0.0
    stop = asyncio.Event()

    async def canary():
        nonlocal max_lag
        while not stop.is_set():
            t0 = loop.time()
            await asyncio.sleep(0.01)
            max_lag = max(max_lag, (loop.time() - t0) - 0.01)

    canary_task = asyncio.create_task(canary())
    try:
        gw_port = blackhole.get_extra_info('sockname')[1]
        lease = await try_map_udp_port(
            54000,
            expected_external_host='198.51.100.20',
            gateway_info=('127.0.0.1', '127.0.0.1', None),
            pmp_port=gw_port,
            enable_upnp=False,
            timeout=0.2,
        )
        assert lease is None
        assert max_lag < 0.06
    finally:
        stop.set()
        canary_task.cancel()
        await asyncio.gather(canary_task, return_exceptions=True)
        blackhole.close()


def test_uvloop_low_ttl_and_real_android_java_strict_apdf_disjoint_cgnat(tmp_path):
    """End-to-end on uvloop with real compiled Android UdpMultiProbe.java across strict APDF + disjoint Symmetric NAT."""
    import shutil
    import subprocess
    from pathlib import Path
    from services.webrtc_p2p.udp_multi_probe import UdpMultiProbe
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
            str(source_dir / 'UdpMultiProbe.java'),
            str(Path(__file__).parent / 'fixtures/webrtc/UdpMultiRunner.java'),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert compiled.returncode == 0, compiled.stderr

    async def exercise():
        loop = asyncio.get_running_loop()
        probe = UdpMultiProbe(
            bytes(32),
            timeout=8.0,
            enable_port_map=False,
            sweep_grace=0.05,
            sweep_ttl=4,
            sweep_batch_size=16,
            sweep_batch_interval=0.004,
            sweep_random_count=1500,
        )
        desk_addr = await probe._bind('127.0.0.1')

        # Strict APDF Desktop NAT + Disjoint PBA Symmetric Phone CGNAT on real loopback UDP sockets.
        apdf_contacted: set[int] = set()
        transports: list[asyncio.DatagramTransport] = []
        phone_by_cgnat: dict[int, tuple[str, int]] = {}
        cgnat_by_phone: dict[tuple[str, int], asyncio.DatagramTransport] = {}
        dropped = 0

        async def make_udp(callback, port: int = 0):
            class _Proto(asyncio.DatagramProtocol):
                def datagram_received(self, data, addr):
                    callback(data, addr)
            t, _ = await loop.create_datagram_endpoint(_Proto, local_addr=('127.0.0.1', port))
            transports.append(t)
            return t

        # Allocate a real disjoint CGNAT socket whose port is within the same 1024-port PBA block as STUN observer port.
        stun_assigned: dict[tuple[str, int], int] = {}

        def on_observer(data, addr):
            tx = parse_stun_binding_request(data)
            if not tx:
                return
            # Report a STUN port in the same 1024 PBA block as our first allocated CGNAT socket, but NEVER equal to it!
            cgnat_port = cgnat_pool[0].get_extra_info('sockname')[1]
            pba_base = (cgnat_port // 1024) * 1024
            fake_stun_port = pba_base + ((cgnat_port - pba_base + 312) % 1024)
            if fake_stun_port < 1024:
                fake_stun_port = pba_base + 500
            stun_assigned[addr] = fake_stun_port
            observer.sendto(build_stun_binding_response(tx, '127.0.0.1', fake_stun_port), addr)

        # Pre-allocate 12 disjoint CGNAT sockets to represent phone's peer-facing symmetric ports.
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
            box: list[asyncio.DatagramTransport] = []
            t = await make_udp(make_back(box))
            box.append(t)
            cgnat_pool.append(t)

        def on_wan_inbound(data, addr):
            nonlocal dropped
            t = cgnat_by_phone.get(addr)
            if t is None:
                t = cgnat_pool[len(cgnat_by_phone) % len(cgnat_pool)]
                cgnat_by_phone[addr] = t
                phone_by_cgnat[t.get_extra_info('sockname')[1]] = addr
            cgnat_port = t.get_extra_info('sockname')[1]
            if cgnat_port in apdf_contacted:
                t.sendto(data, desk_addr)
            else:
                dropped += 1

        observer = await make_udp(on_observer)
        wan_ingress = await make_udp(on_wan_inbound)

        proc = await asyncio.create_subprocess_exec(
            'java', '-cp', str(tmp_path), 'com.workstep.android.UdpMultiRunner',
            str(observer.get_extra_info('sockname')[1]),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        task = None
        try:
            proc.stdin.write(b'00' * 32 + b'\n')
            await proc.stdin.drain()
            announced_line = (await asyncio.wait_for(proc.stdout.readline(), 5)).decode().strip()
            advertised_port = int(announced_line.split(':')[1])
            assert advertised_port not in {t.get_extra_info('sockname')[1] for t in cgnat_pool}
            proc.stdin.write(f"127.0.0.1:{wan_ingress.get_extra_info('sockname')[1]}\n".encode())
            await proc.stdin.drain()
            await asyncio.sleep(0.08)
            assert dropped > 0
            task = asyncio.create_task(probe.punch('127.0.0.1', [advertised_port]))
            result = await asyncio.wait_for(proc.stdout.readline(), 8)
            await task
            assert result.startswith(b'done:true:'), result
            assert probe.authenticated
            # Verify socket TTL is restored cleanly on uvloop.
            assert probe.transport.get_extra_info('socket').getsockopt(socket.IPPROTO_IP, socket.IP_TTL) >= 32
        finally:
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
            for t in transports:
                t.close()
            await probe.close()

    with asyncio.Runner(loop_factory=uvloop.new_event_loop) as runner:
        runner.run(exercise())


@pytest.mark.asyncio
async def test_port_mapping_pcp_upnp_and_prepare_integration(monkeypatch):
    import struct
    from ipaddress import IPv4Address
    from unittest.mock import AsyncMock
    from aiohttp import web
    from services.webrtc_p2p import udp_multi_probe as udp
    from services.webrtc_p2p.udp_port_map import PortMappingLease, release_udp_port_mapping, try_map_udp_port
    from workstep_webrtc_signal.stun import build_stun_binding_response, parse_stun_binding_request

    loop = asyncio.get_running_loop()

    # 1. PCP (RFC 6887) single-NAT acceptance and lease deletion.
    pcp_lifetimes: list[int] = []

    class FakePcpGateway(asyncio.DatagramProtocol):
        def connection_made(self, transport):
            self.transport = transport

        def datagram_received(self, data, addr):
            if len(data) == 60 and data[0] == 2 and data[1] == 1:
                lifetime = struct.unpack('!I', data[4:8])[0]
                pcp_lifetimes.append(lifetime)
                nonce = data[24:36]
                int_port = struct.unpack('!H', data[40:42])[0]
                ext_port = 0 if lifetime == 0 else 55123
                header = struct.pack('!BBBBI', 2, 0x81, 0, 0, lifetime) + struct.pack('!I', 99) + bytes(12)
                body = struct.pack('!12sB3sHH', nonce, 17, b'\x00\x00\x00', int_port, ext_port) + b'\x00' * 10 + b'\xff\xff' + IPv4Address('198.51.100.20').packed
                self.transport.sendto(header + body, addr)

    pcp_gw, _ = await loop.create_datagram_endpoint(FakePcpGateway, local_addr=('127.0.0.1', 0))
    try:
        gw_port = pcp_gw.get_extra_info('sockname')[1]
        lease = await try_map_udp_port(
            55000,
            expected_external_host='198.51.100.20',
            gateway_info=('127.0.0.1', '127.0.0.1', None),
            pmp_port=gw_port,
            enable_upnp=False,
            timeout=1.0,
        )
        assert lease is not None and lease.protocol == 'pcp' and lease.external_port == 55123
        await release_udp_port_mapping(lease, pmp_port=gw_port)
        await asyncio.sleep(0.05)
        assert 0 in pcp_lifetimes
    finally:
        pcp_gw.close()

    # 2. UPnP IGD SSDP + SOAP AddPortMapping + DeletePortMapping.
    soap_actions: list[str] = []

    async def handle_desc(_request):
        xml = (
            '<?xml version="1.0"?><root><device><deviceList><device><serviceList><service>'
            '<serviceType>urn:schemas-upnp-org:service:WANIPConnection:1</serviceType>'
            '<controlURL>/ctl/IPConn</controlURL>'
            '</service></serviceList></device></deviceList></device></root>'
        )
        return web.Response(text=xml, content_type='text/xml')

    async def handle_ctl(request):
        action = request.headers.get('SOAPAction', '')
        soap_actions.append(action)
        if 'GetExternalIPAddress' in action:
            return web.Response(text='<NewExternalIPAddress>198.51.100.20</NewExternalIPAddress>')
        return web.Response(text='<ok/>')

    app = web.Application()
    app.router.add_get('/rootDesc.xml', handle_desc)
    app.router.add_post('/ctl/IPConn', handle_ctl)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 0)
    await site.start()
    http_port = site._server.sockets[0].getsockname()[1]

    class FakeSsdp(asyncio.DatagramProtocol):
        def connection_made(self, transport):
            self.transport = transport

        def datagram_received(self, data, addr):
            if b'M-SEARCH' in data:
                reply = (
                    f'HTTP/1.1 200 OK\r\nLOCATION: http://127.0.0.1:{http_port}/rootDesc.xml\r\n\r\n'
                ).encode('ascii')
                self.transport.sendto(reply, addr)

    ssdp_gw, _ = await loop.create_datagram_endpoint(FakeSsdp, local_addr=('127.0.0.1', 0))
    dead_pmp, _ = await loop.create_datagram_endpoint(asyncio.DatagramProtocol, local_addr=('127.0.0.1', 0))
    try:
        lease = await try_map_udp_port(
            55001,
            expected_external_host='198.51.100.20',
            gateway_info=('127.0.0.1', '127.0.0.1', None),
            pmp_port=dead_pmp.get_extra_info('sockname')[1],
            ssdp_addr=ssdp_gw.get_extra_info('sockname'),
            enable_upnp=True,
            timeout=1.2,
        )
        assert lease is not None and lease.protocol == 'upnp' and lease.external_port == 55001
        await release_udp_port_mapping(lease)
        assert any('AddPortMapping' in a for a in soap_actions)
        assert any('DeletePortMapping' in a for a in soap_actions)
    finally:
        ssdp_gw.close()
        dead_pmp.close()
        await runner.cleanup()

    # 3. UdpMultiProbe.prepare() adopts mapped port and close() releases it.
    released: list[PortMappingLease] = []
    fake_lease = PortMappingLease(protocol='upnp', external_host='198.51.100.20', external_port=60001, internal_port=50000, gateway='192.168.200.1')

    class GlobalStunObserver(asyncio.DatagramProtocol):
        def connection_made(self, transport):
            self.transport = transport

        def datagram_received(self, packet, addr):
            tx = parse_stun_binding_request(packet)
            if tx:
                self.transport.sendto(build_stun_binding_response(tx, '198.51.100.20', 50000), addr)

    observers = []
    for _ in range(2):
        t, _ = await loop.create_datagram_endpoint(GlobalStunObserver, local_addr=('127.0.0.1', 0))
        observers.append(t)
    probe = udp.UdpMultiProbe(bytes(32))
    try:
        monkeypatch.setattr(udp, 'UDP_OBSERVERS', tuple(t.get_extra_info('sockname') for t in observers))
        monkeypatch.setattr(udp, 'public_ipv4_route', AsyncMock(return_value=('127.0.0.1', None)))
        monkeypatch.setattr(udp, 'try_map_udp_port', AsyncMock(return_value=fake_lease))

        async def _record_release(item):
            released.append(item)

        monkeypatch.setattr(udp, 'release_udp_port_mapping', _record_release)
        mapped = await probe.prepare()
        assert mapped == {'host': '198.51.100.20', 'port': 60001}
        assert probe.diagnostics()['portMapProtocol'] == 'upnp'
    finally:
        await probe.close()
        for t in observers:
            t.close()
    assert released == [fake_lease]


@pytest.mark.asyncio
async def test_wave2_full_ttl_fallback_opens_pinhole_when_low_ttl_is_ignored(monkeypatch):
    """If a router ignores/drops low-TTL state in Wave 1, Wave 2 full-TTL sweep still connects."""
    from services.webrtc_p2p import udp_multi_probe as udp

    key = b'w' * 32
    probe = udp.UdpMultiProbe(
        key,
        timeout=5.0,
        sweep_grace=0.02,
        sweep_ttl=4,
        sweep_batch_size=32,
        sweep_batch_interval=0.001,
        sweep_pba_block_size=128,
        sweep_neighbor_radius=4,
        sweep_random_count=32,
        sweep_wave2_delay=0.05,
        sweep_wave2_random_count=64,
    )
    await probe._bind('127.0.0.1')

    stun_ports = [20000]
    actual_port = 20030
    full_ttl_opened: set[int] = set()
    phone_rx: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue()
    real_sendto = probe.transport.sendto

    def intercept(data: bytes, addr=None):
        ttl = probe.transport.get_extra_info('socket').getsockopt(socket.IPPROTO_IP, socket.IP_TTL)
        _, dst_port = addr
        if ttl <= 4:
            # Simulate a proprietary router that ignores low-TTL packets for NAT pinhole creation.
            return
        full_ttl_opened.add(dst_port)
        decoded = udp.decode_frame(key, data)
        if dst_port == actual_port and decoded is not None:
            phone_rx.put_nowait(decoded)

    monkeypatch.setattr(probe.transport, 'sendto', intercept)
    nonce = b'f' * 16
    done = asyncio.Event()

    async def phone():
        phase = 'C'
        while not done.is_set():
            if actual_port in full_ttl_opened:
                probe.inbox.datagram_received(udp.encode_frame(key, phase, nonce), ('127.0.0.1', actual_port))
            try:
                kind, rx_nonce = await asyncio.wait_for(phone_rx.get(), timeout=0.01)
            except TimeoutError:
                continue
            if kind == 'P' and phase == 'C':
                probe.inbox.datagram_received(udp.encode_frame(key, 'C', nonce), ('127.0.0.1', actual_port))
            elif rx_nonce == nonce and kind == 'S':
                phase = 'A'
            elif rx_nonce == nonce and kind == 'D':
                probe.inbox.datagram_received(udp.encode_frame(key, 'F', nonce), ('127.0.0.1', actual_port))
                done.set()

    phone_task = asyncio.create_task(phone())
    try:
        await probe.punch('127.0.0.1', stun_ports)
        await asyncio.wait_for(done.wait(), timeout=2.0)
        assert probe.authenticated
        assert probe.peer == f'127.0.0.1:{actual_port}'
        assert probe.diagnostics()['sweepPhase'] == 'wave2_full_ttl'
    finally:
        done.set()
        phone_task.cancel()
        await asyncio.gather(phone_task, return_exceptions=True)
        monkeypatch.setattr(probe.transport, 'sendto', real_sendto)
        await probe.close()


def test_upnp_description_disallows_doctype():
    from services.webrtc_p2p.udp_port_map import _extract_upnp_control

    address = "http://192.168.1.1/description.xml"
    xml = ("<root><service><serviceType>urn:schemas-upnp-org:service:WANIPConnection:2"
           "</serviceType><controlURL>/upnp/control</controlURL></service></root>")
    assert _extract_upnp_control(xml, address) == (
        "urn:schemas-upnp-org:service:WANIPConnection:2", "http://192.168.1.1/upnp/control"
    )
    assert _extract_upnp_control("<!DOCTYPE root>" + xml, address) is None
