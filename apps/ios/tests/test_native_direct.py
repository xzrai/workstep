"""Run the actual iOS Swift transport against daemon wire protocols on loopback.
No public STUN, gateway, user service or device credentials are used.
"""
from __future__ import annotations
import asyncio
import hashlib
import hmac
import json
import pathlib
import random
import shutil
import sys
import subprocess
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'apps/daemon'))

@pytest.fixture(scope='module')
def runner():
    if sys.platform != 'darwin' or not shutil.which('swiftc'):
        pytest.skip('iOS native transport requires macOS Swift/CryptoKit')
    out = ROOT / 'tmp/ios-direct/native-runner'
    out.parent.mkdir(parents=True, exist_ok=True)
    sources = sorted((ROOT / 'apps/ios/WorkStep/Core/Direct').glob('*.swift'))
    result = subprocess.run(['swiftc', *map(str, sources), str(ROOT / 'apps/ios/NativeDirectTests/main.swift'), '-o', str(out)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return out

class Observer(asyncio.DatagramProtocol):
    def connection_made(self, transport): self.transport = transport
    def datagram_received(self, data, addr):
        from workstep_webrtc_signal.stun import build_stun_binding_response, parse_stun_binding_request
        transaction = parse_stun_binding_request(data)
        if transaction: self.transport.sendto(build_stun_binding_response(transaction, *addr), addr)

async def launch(runner, mode, observer_port):
    return await asyncio.create_subprocess_exec(str(runner), mode, str(observer_port), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
async def read(process):
    line = await asyncio.wait_for(process.stdout.readline(), 12)
    assert line, (await process.stderr.read()).decode()
    return json.loads(line)

@pytest.mark.asyncio
async def test_stun_validation_and_cancelled_socket_pool(runner):
    process = await launch(runner, 'stun', 1)
    assert await read(process) == {'ok': True}
    assert await process.wait() == 0

@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['direct', 'probe', 'cancel'])
async def test_swift_udp_against_daemon_protocols(runner, mode):
    from services.webrtc_p2p.udp_direct import UdpReliableChannel, derive_session_keys
    key = bytes.fromhex('11' * 32)
    loop = asyncio.get_running_loop()
    observer, _ = await loop.create_datagram_endpoint(Observer, local_addr=('127.0.0.1', 0))
    rng = random.Random(20261202)
    server_channel = None
    received = []
    client_address = None
    class Server(asyncio.DatagramProtocol):
        def connection_made(self, transport): self.transport = transport
        def datagram_received(self, data, addr):
            nonlocal server_channel, client_address
            if mode == 'cancel': return
            version = b'WSU2' if mode == 'direct' else b'WSU1'
            if data.startswith(version) and len(data) == 53 and hmac.compare_digest(data[-32:], hmac.digest(key, data[:-32], 'sha256')):
                kind, nonce = data[4:5], data[5:21]
                if kind == b'C':
                    body = version + b'S' + nonce
                    if mode == 'direct':
                        server_nonce = b's' * 16
                        body += server_nonce
                        if server_channel is None:
                            client_address = addr
                            c2s, s2c = derive_session_keys(key, nonce, server_nonce)
                            async def text(value):
                                received.append(value)
                                await server_channel.send_text('reply-ios')
                            async def binary(value):
                                received.append(value)
                                await server_channel.send_bytes(value)
                            def send(packet):
                                # Deterministic loss, duplication and reordering stress reliability and anti-replay.
                                if rng.random() < 0.15: return
                                loop.call_later(rng.uniform(0, .012), self.transport.sendto, packet, client_address)
                                if rng.random() < 0.15: loop.call_later(.02, self.transport.sendto, packet, client_address)
                            server_channel = UdpReliableChannel(send_key=s2c, recv_key=c2s, send_datagram=send, on_text=text, on_bytes=binary)
                            server_channel.start()
                    self.transport.sendto(body + hmac.digest(key, body, 'sha256'), addr)
                elif kind == b'A':
                    body = version + b'D' + nonce
                    self.transport.sendto(body + hmac.digest(key, body, 'sha256'), addr)
            elif server_channel is not None and addr == client_address:
                server_channel.handle_datagram(data)
    transport, _ = await loop.create_datagram_endpoint(Server, local_addr=('127.0.0.1', 0))
    process = await launch(runner, mode, observer.get_extra_info('sockname')[1])
    try:
        mapped = await read(process)
        assert mapped['host'] == '127.0.0.1' and len(mapped['candidates']) == 2
        process.stdin.write(f"127.0.0.1:{transport.get_extra_info('sockname')[1]}\n".encode()); await process.stdin.drain()
        result = await read(process)
        assert result.get('ok'), result
        assert await asyncio.wait_for(process.wait(), 3) == 0
        if mode == 'direct':
            assert received == ['hello-ios', bytes(i % 251 for i in range(65536))]
    finally:
        if process.returncode is None: process.kill(); await process.wait()
        if server_channel: await server_channel.close()
        transport.close(); observer.close()

@pytest.mark.asyncio
async def test_swift_tcp_preserves_port_and_authenticates(runner):
    from workstep_webrtc_signal.stun import build_stun_binding_response
    key = bytes.fromhex('11' * 32)
    connections = set()
    async def observer(reader, writer):
        connections.add(writer)
        try:
            data = await reader.readexactly(20)
            writer.write(build_stun_binding_response(data[8:20], *writer.get_extra_info('peername'))); await writer.drain()
            await reader.read()
        finally: writer.close(); connections.discard(writer)
    async def peer(reader, writer):
        try:
            request = json.loads(await reader.readline()); nonce = request['nonce']; server_nonce = 'ab' * 16
            proof = lambda value: hmac.new(key, value.encode(), hashlib.sha256).hexdigest()
            assert hmac.compare_digest(request['proof'], proof('client:' + nonce))
            writer.write((json.dumps({'nonce': server_nonce, 'proof': proof(f'server:{nonce}:{server_nonce}')}) + '\n').encode()); await writer.drain()
            finish = json.loads(await reader.readline()); assert hmac.compare_digest(finish['proof'], proof('finish:' + server_nonce))
            writer.write(b'{"ready":true}\n'); await writer.drain()
            assert await reader.readline() == b'workstep-tcp-ping\n'
            writer.write(b'workstep-tcp-pong\n'); await writer.drain()
        finally: writer.close()
    observation = await asyncio.start_server(observer, '127.0.0.1', 0)
    server = await asyncio.start_server(peer, '127.0.0.1', 0)
    process = await launch(runner, 'tcp', observation.sockets[0].getsockname()[1])
    try:
        mapped = await read(process); assert mapped['port'] == mapped['local_port']
        process.stdin.write(f"127.0.0.1:{server.sockets[0].getsockname()[1]}\n".encode()); await process.stdin.drain()
        assert (await read(process))['authenticated'] is True
        assert await asyncio.wait_for(process.wait(), 3) == 0
    finally:
        if process.returncode is None: process.kill(); await process.wait()
        for writer in connections: writer.close()
        observation.close(); server.close()
        await observation.wait_closed(); await server.wait_closed()
