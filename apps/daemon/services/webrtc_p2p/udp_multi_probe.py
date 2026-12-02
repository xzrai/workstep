"""Bounded hard-NAT experiment; fixed authenticated frames, no application traffic."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import random
import re
import secrets
import socket
import struct
from itertools import cycle

from .tcp_probe import parse_tcp_mapping, public_ipv4_route
from .udp_port_map import PortMappingLease, release_udp_port_mapping, try_map_udp_port

UDP_OBSERVERS = (('stun.nextcloud.com', 443), ('stun.cloudflare.com', 3478))

PROBE_SDP = 'v=0\r\no=- 0 0 IN IP4 0.0.0.0\r\ns=WorkStep\r\nt=0 0\r\nm=application 9 UDP workstep-probe\r\na=inactive\r\n'


def build_sweep_ports(
    announced: list[int],
    *,
    pba_block_size: int = 1024,
    pba_first_count: int | None = None,
    neighbor_radius: int = 32,
    random_count: int = 1500,
    rng: random.Random | None = None,
) -> list[int]:
    """Order candidate ports: sequential neighbors -> PBA priority sample -> full-range birthday -> PBA tail."""
    rand = rng if rng is not None else secrets.SystemRandom()
    seen: set[int] = {p for p in announced if 1 <= p <= 65535}
    ordered: list[int] = []

    # 1. Immediate sequential deltas around observed STUN ports.
    for delta in range(1, neighbor_radius + 1):
        for base in announced:
            for candidate in (base + delta, base - delta):
                if 1024 <= candidate <= 65535 and candidate not in seen:
                    seen.add(candidate)
                    ordered.append(candidate)

    # 2. Shuffled aligned CGNAT PBA block(s) containing observed STUN ports.
    pba_ports: list[int] = []
    visited_blocks: set[int] = set()
    if pba_block_size > 0:
        for base in announced:
            block_start = max(1024, (base // pba_block_size) * pba_block_size)
            if block_start in visited_blocks:
                continue
            visited_blocks.add(block_start)
            block_end = min(65536, block_start + pba_block_size)
            for candidate in range(block_start, block_end):
                if candidate not in seen:
                    seen.add(candidate)
                    pba_ports.append(candidate)
        rand.shuffle(pba_ports)

    pba_head = pba_ports if pba_first_count is None else pba_ports[:max(0, pba_first_count)]
    pba_tail = [] if pba_first_count is None else pba_ports[max(0, pba_first_count):]
    ordered.extend(pba_head)

    # 3. Full-range Birthday Paradox random sample without replacement across 1024..65535.
    if random_count > 0:
        remaining = [p for p in range(1024, 65536) if p not in seen]
        take = min(random_count, len(remaining))
        if take > 0:
            ordered.extend(rand.sample(remaining, take))

    # 4. Remainder of the aligned PBA block (guarantees 100% block coverage even for single-socket peers).
    ordered.extend(pba_tail)

    return ordered


def safe_udp_report(value):
    if not isinstance(value, dict) or value.get('test') != 'udp-multi-v1':
        return None
    result = {'test': 'udp-multi-v1'}
    for key in ('outcome', 'stage', 'error', 'localEndpoint', 'remoteEndpoint', 'peer', 'desktopPeer', 'desktopStage'):
        item = value.get(key)
        if isinstance(item, str) and re.fullmatch(r'[A-Za-z0-9._:\-]{0,128}', item):
            result[key] = item
    for key in ('sent', 'received', 'validReceived', 'opened', 'desktopSent', 'desktopReceived', 'desktopValidReceived', 'desktopCandidateCount', 'candidateCount', 'rtt_ms'):
        item = value.get(key)
        if type(item) is int and 0 <= item <= 100000:
            result[key] = item
    for key in ('authenticated', 'desktopAuthenticated'):
        if type(value.get(key)) is bool:
            result[key] = value[key]
    return result


def encode_frame(key: bytes, kind: str, nonce: bytes) -> bytes:
    body = b'WSU1' + kind.encode('ascii') + nonce
    return body + hmac.new(key, body, hashlib.sha256).digest()


def decode_frame(key: bytes, packet: bytes) -> tuple[str, bytes] | None:
    if len(packet) != 53 or packet[:4] != b'WSU1' or packet[4:5] not in (b'P', b'C', b'S', b'A', b'D', b'F'):
        return None
    if not hmac.compare_digest(packet[21:], hmac.new(key, packet[:21], hashlib.sha256).digest()):
        return None
    return chr(packet[4]), packet[5:21]


class _Inbox(asyncio.DatagramProtocol):
    def __init__(self):
        self.packets = asyncio.Queue(maxsize=128)

    def datagram_received(self, data, addr):
        if len(data) <= 4116 and not self.packets.full():
            self.packets.put_nowait((data, addr))


class UdpMultiProbe:
    def __init__(
        self,
        key: bytes,
        *,
        timeout: float = 35,
        enable_port_map: bool = True,
        sweep_grace: float = 0.4,
        sweep_ttl: int = 4,
        sweep_batch_size: int = 4,
        sweep_batch_interval: float = 0.016,
        sweep_pba_block_size: int = 1024,
        sweep_neighbor_radius: int = 32,
        sweep_random_count: int = 1500,
        sweep_wave2_delay: float = 3.0,
        sweep_wave2_random_count: int = 1000,
    ) -> None:
        self.key = key
        self.timeout = timeout
        self.enable_port_map = enable_port_map
        self.sweep_grace = sweep_grace
        self.sweep_ttl = sweep_ttl
        self.sweep_batch_size = max(1, sweep_batch_size)
        self.sweep_batch_interval = sweep_batch_interval
        self.sweep_pba_block_size = sweep_pba_block_size
        self.sweep_neighbor_radius = sweep_neighbor_radius
        self.sweep_random_count = sweep_random_count
        self.sweep_wave2_delay = sweep_wave2_delay
        self.sweep_wave2_random_count = sweep_wave2_random_count
        self.transport: asyncio.DatagramTransport | None = None
        self._default_ttl = 64
        self._port_map_lease: PortMappingLease | None = None
        self.port_map_protocol = ''
        self.sweep_phase = 'idle'
        self.sweep_sent = 0
        self.inbox = _Inbox()
        self.sent = self.received = self.valid_received = 0
        self.authenticated = False
        self.peer = ''
        self.stage = 'mapping'
        self.mapping_status = 'unavailable'
        self.mapping_step = 'initial'
        self.candidate_count = 0

    async def _bind(self, host, interface=None):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setblocking(False)
            if interface is not None:
                sock.setsockopt(socket.IPPROTO_IP, 25, interface)
            sock.bind((host, 0))
            try:
                self._default_ttl = sock.getsockopt(socket.IPPROTO_IP, socket.IP_TTL) or 64
            except OSError:
                self._default_ttl = 64
            self.transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
                lambda: self.inbox, sock=sock)
        except BaseException:
            sock.close()
            raise
        return self.transport.get_extra_info('sockname')

    async def prepare(self) -> dict:
        async def observe(target):
            tx = secrets.token_bytes(12)
            packet = struct.pack('!HHI', 1, 0, 0x2112A442) + tx
            for delay in (.5, 1, 1.5):
                self.transport.sendto(packet, target)
                try:
                    async with asyncio.timeout(delay):
                        while True:
                            response, source = await self.inbox.packets.get()
                            if source != target or response[8:20] != tx:
                                continue
                            return parse_tcp_mapping(response, tx)
                except TimeoutError:
                    continue
            raise TimeoutError('UDP observer unavailable')

        mappings = []
        for host, port in UDP_OBSERVERS:
            self.mapping_step = f'resolve {host}'
            address, interface = await public_ipv4_route(host, port)
            if self.transport is None:
                self.mapping_step = 'bind'
                await self._bind('0.0.0.0', interface)
            self.mapping_step = f'observe {host}'
            mappings.append(await observe((address, port)))
        a, b = mappings
        self.mapping_status = 'same' if a == b else 'changed'
        # This strategy needs a stable port on the desktop side.
        if a != b:
            raise ValueError('udp_desktop_mapping_changed')
        if self.enable_port_map and self.transport is not None:
            self.mapping_step = 'port_map'
            local_port = self.transport.get_extra_info('sockname')[1]
            lease = await try_map_udp_port(local_port, expected_external_host=a['host'], timeout=1.0)
            if lease is not None:
                self._port_map_lease = lease
                self.port_map_protocol = lease.protocol
                a = {'host': lease.external_host, 'port': lease.external_port}
        self.stage = 'ready'
        return a

    def diagnostics(self) -> dict:
        return dict(
            stage=self.stage,
            sent=self.sent,
            received=self.received,
            validReceived=self.valid_received,
            authenticated=self.authenticated,
            peer=self.peer,
            mappingStatus=self.mapping_status,
            candidateCount=self.candidate_count,
            portMapProtocol=self.port_map_protocol,
            sweepPhase=self.sweep_phase,
            sweepSent=self.sweep_sent,
        )

    async def punch(self, host: str, announced: list[int] | int) -> None:
        ports = [announced] if isinstance(announced, int) else announced
        self.candidate_count = len(ports)
        candidates = cycle(ports)
        selected = None
        nonce = None
        confirmed = False
        self.stage = 'probing'
        self.sweep_phase = 'announced'
        probe_frame = encode_frame(self.key, 'P', bytes(16))

        def send(kind, value, target):
            self.transport.sendto(encode_frame(self.key, kind, value), target)
            self.sent += 1

        def send_sweep_batch(batch: list[int], *, ttl: int | None) -> None:
            raw_sock = self.transport.get_extra_info('socket') if self.transport is not None else None
            if ttl is not None and raw_sock is not None:
                try:
                    raw_sock.setsockopt(socket.IPPROTO_IP, socket.IP_TTL, ttl)
                    for target_port in batch:
                        self.transport.sendto(probe_frame, (host, target_port))
                        self.sent += 1
                        self.sweep_sent += 1
                finally:
                    try:
                        raw_sock.setsockopt(socket.IPPROTO_IP, socket.IP_TTL, self._default_ttl)
                    except OSError:
                        pass
            else:
                for target_port in batch:
                    self.transport.sendto(probe_frame, (host, target_port))
                    self.sent += 1
                    self.sweep_sent += 1

        async def wait_handshake_loop():
            while True:
                send('D' if confirmed else 'S', nonce, selected)
                await asyncio.sleep(.1)

        async def run_sweep_wave(wave_ports: list[int], *, phase: str, ttl: int | None, batch_size: int) -> None:
            self.sweep_phase = phase
            since_announced = 0
            for idx in range(0, len(wave_ports), batch_size):
                if selected is not None:
                    return
                batch = wave_ports[idx:idx + batch_size]
                send_sweep_batch(batch, ttl=ttl)
                since_announced += len(batch)
                if since_announced >= 128:
                    since_announced = 0
                    send('P', bytes(16), (host, next(candidates)))
                await asyncio.sleep(self.sweep_batch_interval)

        async def transmit():
            # Phase 0: normal-TTL probes to STUN-announced ports first (LAN / Wi-Fi / NAT1 / NAT2 / UPnP).
            loop = asyncio.get_running_loop()
            grace = max(self.sweep_grace, 2.5) if self.port_map_protocol else self.sweep_grace
            grace_until = loop.time() + grace
            while selected is None:
                send('P', bytes(16), (host, next(candidates)))
                if loop.time() >= grace_until:
                    break
                await asyncio.sleep(min(.25, max(.01, grace_until - loop.time())))

            if selected is not None:
                await wait_handshake_loop()

            # Phase 1 (Wave 1): Low-TTL pinhole opening on Desktop APDF router across PBA block + Birthday Paradox.
            wave1 = build_sweep_ports(
                ports,
                pba_block_size=self.sweep_pba_block_size,
                neighbor_radius=self.sweep_neighbor_radius,
                random_count=self.sweep_random_count,
            )
            await run_sweep_wave(wave1, phase='wave1_low_ttl', ttl=self.sweep_ttl, batch_size=self.sweep_batch_size)

            if selected is not None:
                await wait_handshake_loop()

            # Cooldown: let Phone's 256-socket cycle sweep across all Wave-1 open router pinholes.
            self.sweep_phase = 'wave1_cooldown'
            cooldown_until = loop.time() + self.sweep_wave2_delay
            while selected is None and loop.time() < cooldown_until:
                send('P', bytes(16), (host, next(candidates)))
                await asyncio.sleep(min(.25, max(.01, cooldown_until - loop.time())))

            if selected is not None:
                await wait_handshake_loop()

            # Phase 2 (Wave 2): Bounded full-TTL fallback if intermediate router cleared low-TTL state or >4 hops.
            if self.sweep_wave2_random_count > 0:
                wave2 = build_sweep_ports(
                    ports,
                    pba_block_size=min(512, self.sweep_pba_block_size),
                    neighbor_radius=self.sweep_neighbor_radius,
                    random_count=self.sweep_wave2_random_count,
                )
                await run_sweep_wave(
                    wave2,
                    phase='wave2_full_ttl',
                    ttl=None,
                    batch_size=max(1, self.sweep_batch_size // 2),
                )

            if selected is not None:
                await wait_handshake_loop()

            self.sweep_phase = 'announced_tail'
            while True:
                if selected is None:
                    send('P', bytes(16), (host, next(candidates)))
                    await asyncio.sleep(.25)
                else:
                    send('D' if confirmed else 'S', nonce, selected)
                    await asyncio.sleep(.1)

        sender = asyncio.create_task(transmit())
        try:
            async with asyncio.timeout(self.timeout):
                while True:
                    packet, address = await self.inbox.packets.get()
                    self.received += 1
                    if self.received % 64 == 0:
                        await asyncio.sleep(0)
                    if address[0] != host:
                        continue
                    decoded = decode_frame(self.key, packet)
                    if decoded is None:
                        continue
                    self.valid_received += 1
                    kind, value = decoded
                    if kind == 'C' and selected is None:
                        selected, nonce = address, value
                        self.peer = f'{address[0]}:{address[1]}'
                        self.stage = 'verifying'
                        send('S', nonce, selected)
                    elif address == selected and value == nonce:
                        if kind == 'C':
                            send('S', nonce, selected)
                        elif kind == 'A':
                            confirmed = True
                            send('D', nonce, selected)
                        elif kind == 'F' and confirmed:
                            self.authenticated = True
                            self.stage = 'complete'
                            return
        finally:
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)

    async def close(self):
        lease = self._port_map_lease
        self._port_map_lease = None
        if lease is not None:
            await release_udp_port_mapping(lease)
        if self.transport is not None:
            self.transport.close()
            self.transport = None
