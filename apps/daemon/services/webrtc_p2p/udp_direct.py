"""Encrypted reliable ordered UDP direct session (WSU2/WSD2) bridged to WebRtcDataBridge."""
from __future__ import annotations

import asyncio
import enum
import hashlib
import hmac
import logging
import secrets
import socket
import struct
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from itertools import cycle
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .bridge import WebRtcDataBridge
from .tcp_probe import parse_tcp_mapping, public_ipv4_route
from .udp_multi_probe import PROBE_SDP, UDP_OBSERVERS, build_sweep_ports
from .udp_port_map import (
    PortMappingLease,
    release_udp_port_mapping,
    run_port_mapping_renewal_loop,
    try_map_udp_port,
)

logger = logging.getLogger(__name__)

HS_MAGIC = b"WSU2"
DATA_MAGIC = b"WSD2"
WSD2_HEADER = struct.Struct("!4sBB Q III")  # magic(4), kind(1), flags(1), pkt_seq(8), msg_seq(4), ack_seq(4), sack_mask(4) = 26 bytes
MAX_SEGMENT_PAYLOAD = 1360
SEND_WINDOW = 256
CONTROL_SEND_WINDOW = SEND_WINDOW + 128
REPLAY_WINDOW_BITS = 256
MAX_OOS_SEGMENTS = 1024
MAX_REASSEMBLED_BYTES = 16 * 1024 * 1024
KEEPALIVE_INTERVAL = 5.0
IDLE_TIMEOUT = 35.0


class Wsd2Kind(enum.IntEnum):
    TEXT_PART = 0x10
    TEXT_END = 0x11
    BIN_PART = 0x12
    BIN_END = 0x13
    ACK = 0x20
    PING = 0x30
    PONG = 0x31
    CLOSE = 0x40


def derive_direct_master_key(pair_key: str, ticket: str) -> bytes:
    return hmac.new(
        pair_key.encode("utf-8"),
        f"workstep-udp-direct-v1:{ticket}".encode("utf-8"),
        hashlib.sha256,
    ).digest()


def derive_session_keys(master_key: bytes, client_nonce: bytes, server_nonce: bytes) -> tuple[bytes, bytes]:
    if len(master_key) != 32 or len(client_nonce) != 16 or len(server_nonce) != 16:
        raise ValueError("Invalid WSU2 key material")
    c2s = hmac.new(master_key, b"c2s" + client_nonce + server_nonce, hashlib.sha256).digest()
    s2c = hmac.new(master_key, b"s2c" + client_nonce + server_nonce, hashlib.sha256).digest()
    return c2s, s2c


def encode_handshake_p(master_key: bytes) -> bytes:
    body = HS_MAGIC + b"P" + bytes(16)
    return body + hmac.new(master_key, body, hashlib.sha256).digest()


def encode_handshake_c(master_key: bytes, client_nonce: bytes) -> bytes:
    body = HS_MAGIC + b"C" + client_nonce
    return body + hmac.new(master_key, body, hashlib.sha256).digest()


def decode_handshake_c(master_key: bytes, packet: bytes) -> bytes | None:
    if len(packet) != 53 or packet[:5] != HS_MAGIC + b"C":
        return None
    expected = hmac.new(master_key, packet[:21], hashlib.sha256).digest()
    if not hmac.compare_digest(packet[21:], expected):
        return None
    return packet[5:21]


def encode_handshake_s(master_key: bytes, client_nonce: bytes, server_nonce: bytes) -> bytes:
    body = HS_MAGIC + b"S" + client_nonce + server_nonce
    return body + hmac.new(master_key, body, hashlib.sha256).digest()


def decode_handshake_s(master_key: bytes, packet: bytes, expected_client_nonce: bytes) -> bytes | None:
    if len(packet) != 69 or packet[:5] != HS_MAGIC + b"S":
        return None
    if not hmac.compare_digest(packet[5:21], expected_client_nonce):
        return None
    expected = hmac.new(master_key, packet[:37], hashlib.sha256).digest()
    if not hmac.compare_digest(packet[37:], expected):
        return None
    return packet[21:37]


class Wsd2Cipher:
    """AES-256-GCM framing with monotonic 64-bit packet sequence nonces and 64-packet anti-replay window."""

    def __init__(self, *, send_key: bytes, recv_key: bytes) -> None:
        self._send = AESGCM(send_key)
        self._recv = AESGCM(recv_key)
        self._send_pkt_seq = 0
        self._recv_max_seq = 0
        self._recv_window = 0

    def seal(self, kind: int, *, msg_seq: int, ack_seq: int, sack_mask: int, payload: bytes = b"") -> bytes:
        self._send_pkt_seq += 1
        pkt_seq = self._send_pkt_seq
        header = WSD2_HEADER.pack(DATA_MAGIC, int(kind), 0, pkt_seq, msg_seq & 0xFFFFFFFF, ack_seq & 0xFFFFFFFF, sack_mask & 0xFFFFFFFF)
        nonce = DATA_MAGIC + struct.pack("!Q", pkt_seq)
        return header + self._send.encrypt(nonce, payload, header)

    def open(self, packet: bytes) -> tuple[int, int, int, int, int, bytes] | None:
        if len(packet) < WSD2_HEADER.size + 16 or packet[:4] != DATA_MAGIC:
            return None
        header = packet[: WSD2_HEADER.size]
        _magic, kind, _flags, pkt_seq, msg_seq, ack_seq, sack_mask = WSD2_HEADER.unpack(header)
        if pkt_seq == 0:
            return None
        # Anti-replay check BEFORE decryption? Check after decrypt so forged pkt_seq cannot advance window!
        if pkt_seq <= self._recv_max_seq:
            diff = self._recv_max_seq - pkt_seq
            if diff >= REPLAY_WINDOW_BITS or (self._recv_window & (1 << diff)):
                return None
        nonce = DATA_MAGIC + struct.pack("!Q", pkt_seq)
        try:
            payload = self._recv.decrypt(nonce, packet[WSD2_HEADER.size :], header)
        except InvalidTag:
            return None
        if pkt_seq > self._recv_max_seq:
            shift = pkt_seq - self._recv_max_seq
            self._recv_window = (
                ((self._recv_window << shift) | 1) & ((1 << REPLAY_WINDOW_BITS) - 1)
                if shift < REPLAY_WINDOW_BITS
                else 1
            )
            self._recv_max_seq = pkt_seq
        else:
            self._recv_window |= 1 << (self._recv_max_seq - pkt_seq)
        return kind, pkt_seq, msg_seq, ack_seq, sack_mask, payload


@dataclass
class _InflightSegment:
    msg_seq: int
    kind: int
    payload: bytes
    sent_at: float
    rto: float
    retries: int = 0
    later_acks: int = 0
    fast_retransmitted: bool = False


class UdpReliableChannel:
    """Reliable ordered text/binary message channel over WSD2 AES-256-GCM UDP datagrams."""

    def __init__(
        self,
        *,
        send_key: bytes,
        recv_key: bytes,
        send_datagram: Callable[[bytes], None],
        on_text: Callable[[str], Awaitable[None]],
        on_bytes: Callable[[bytes], Awaitable[None]],
        on_closed: Callable[[str], None] | None = None,
        initial_rto: float = 0.10,
        max_rto: float = 1.5,
        keepalive_interval: float = KEEPALIVE_INTERVAL,
        idle_timeout: float = IDLE_TIMEOUT,
    ) -> None:
        self._cipher = Wsd2Cipher(send_key=send_key, recv_key=recv_key)
        self._send_datagram = send_datagram
        self._on_text = on_text
        self._on_bytes = on_bytes
        self._on_closed = on_closed
        self._initial_rto = initial_rto
        self._max_rto = max_rto
        self._keepalive_interval = keepalive_interval
        self._idle_timeout = idle_timeout

        self._next_send_seq = 1
        self._inflight: dict[int, _InflightSegment] = {}
        self._window_open = asyncio.Event()
        self._window_open.set()
        self._bulk_lock = asyncio.Lock()
        self._send_lock = asyncio.Lock()

        self._recv_ack_seq = 0
        self._recv_oos: dict[int, tuple[int, bytes]] = {}
        self._reassembly_parts: list[bytes] = []
        self._reassembly_bytes = 0
        self._reassembly_kind: int | None = None
        self._delivery_queue: asyncio.Queue[tuple[bool, str | bytes]] = asyncio.Queue()

        self._ack_dirty = False
        self._unacked_rx_count = 0
        self._last_rx = time.monotonic()
        self._closed = False
        self._tasks: list[asyncio.Task] = []

    def start(self) -> None:
        if self._tasks:
            return
        self._last_rx = time.monotonic()
        self._tasks = [
            asyncio.create_task(self._retransmit_loop()),
            asyncio.create_task(self._delivery_loop()),
        ]

    def _compute_sack_mask(self) -> int:
        mask = 0
        base = self._recv_ack_seq
        for bit in range(32):
            if (base + 1 + bit) in self._recv_oos:
                mask |= 1 << bit
        return mask

    def _emit_wire(self, kind: int, msg_seq: int, payload: bytes = b"") -> None:
        if self._closed:
            return
        self._ack_dirty = False
        self._unacked_rx_count = 0
        wire = self._cipher.seal(
            kind,
            msg_seq=msg_seq,
            ack_seq=self._recv_ack_seq,
            sack_mask=self._compute_sack_mask(),
            payload=payload,
        )
        try:
            self._send_datagram(wire)
        except OSError:
            pass

    async def send_text(self, text: str) -> None:
        await self._send_message(text.encode("utf-8"), is_binary=False)

    async def send_bytes(self, data: bytes) -> None:
        await self._send_message(bytes(data), is_binary=True)

    async def _emit_chunks(
        self,
        chunks: list[bytes],
        *,
        part_kind: int,
        end_kind: int,
        is_control: bool,
    ) -> None:
        async with self._send_lock:
            if self._closed:
                raise ConnectionError("UDP direct channel closed")
            last_idx = len(chunks) - 1
            for idx, chunk in enumerate(chunks):
                if not is_control and len(chunks) > SEND_WINDOW and idx > 0:
                    while len(self._inflight) >= SEND_WINDOW and not self._closed:
                        self._window_open.clear()
                        await self._window_open.wait()
                if self._closed:
                    raise ConnectionError("UDP direct channel closed")
                seq = self._next_send_seq
                self._next_send_seq += 1
                kind = end_kind if idx == last_idx else part_kind
                self._inflight[seq] = _InflightSegment(
                    msg_seq=seq,
                    kind=kind,
                    payload=chunk,
                    sent_at=time.monotonic(),
                    rto=self._initial_rto,
                )
                self._emit_wire(kind, seq, chunk)
                if idx % 8 == 7:
                    await asyncio.sleep(0)

    async def _emit_chunks_atomically(
        self,
        chunks: list[bytes],
        *,
        part_kind: int,
        end_kind: int,
        is_control: bool,
    ) -> None:
        # Once a WSD2 message starts emitting, finish its PART..END sequence so cancelling
        # an HTTP stream mid-chunk never corrupts the receiver's reassembly stream.
        task = asyncio.create_task(
            self._emit_chunks(chunks, part_kind=part_kind, end_kind=end_kind, is_control=is_control)
        )
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
            raise

    async def _send_message(self, raw: bytes, *, is_binary: bool) -> None:
        if self._closed:
            raise ConnectionError("UDP direct channel closed")
        part_kind = Wsd2Kind.BIN_PART if is_binary else Wsd2Kind.TEXT_PART
        end_kind = Wsd2Kind.BIN_END if is_binary else Wsd2Kind.TEXT_END
        chunks = [raw[i : i + MAX_SEGMENT_PAYLOAD] for i in range(0, len(raw), MAX_SEGMENT_PAYLOAD)] or [b""]
        is_control = (not is_binary) and len(chunks) == 1
        # Single-chunk control messages (p2p.pong, window.update, small JSON replies) bypass
        # _bulk_lock and bulk backpressure up to CONTROL_SEND_WINDOW so they never wait behind downloads.
        if is_control:
            while len(self._inflight) >= CONTROL_SEND_WINDOW and not self._closed:
                self._window_open.clear()
                await self._window_open.wait()
            if self._closed:
                raise ConnectionError("UDP direct channel closed")
            await self._emit_chunks_atomically(chunks, part_kind=part_kind, end_kind=end_kind, is_control=True)
            return

        async with self._bulk_lock:
            needed = min(len(chunks), SEND_WINDOW)
            while len(self._inflight) + needed > SEND_WINDOW and not self._closed:
                self._window_open.clear()
                await self._window_open.wait()
            if self._closed:
                raise ConnectionError("UDP direct channel closed")
            await self._emit_chunks_atomically(chunks, part_kind=part_kind, end_kind=end_kind, is_control=False)

    def handle_datagram(
        self,
        packet: bytes,
        *,
        on_authenticated: Callable[[], None] | None = None,
    ) -> bool:
        """Process one inbound WSD2 packet. Returns True if authenticated."""
        if self._closed:
            return False
        unpacked = self._cipher.open(packet)
        if unpacked is None:
            return False
        if on_authenticated is not None:
            on_authenticated()
        kind, _pkt_seq, msg_seq, ack_seq, sack_mask, payload = unpacked
        self._last_rx = time.monotonic()

        # Process cumulative ACK & selective ACK.
        newly_acked: list[int] = []
        for seq in [s for s in self._inflight if s <= ack_seq]:
            self._inflight.pop(seq, None)
            newly_acked.append(seq)
        if sack_mask:
            for bit in range(32):
                if sack_mask & (1 << bit):
                    if self._inflight.pop(ack_seq + 1 + bit, None) is not None:
                        newly_acked.append(ack_seq + 1 + bit)
        # Count newly acknowledged later segments, not duplicate ACK packets.
        # An old Android peer already supplies this evidence through its SACK mask.
        for seg in self._inflight.values():
            seg.later_acks += sum(seq > seg.msg_seq for seq in newly_acked)
            if seg.later_acks >= 3 and not seg.fast_retransmitted:
                seg.fast_retransmitted = True
                seg.sent_at = time.monotonic()
                seg.retries += 1
                self._emit_wire(seg.kind, seg.msg_seq, seg.payload)
        if newly_acked and len(self._inflight) < CONTROL_SEND_WINDOW:
            self._window_open.set()

        if kind == Wsd2Kind.CLOSE:
            asyncio.create_task(self.close(reason="peer_closed", notify_peer=False))
            return True
        if kind == Wsd2Kind.PING:
            self._emit_wire(Wsd2Kind.PONG, 0)
            return True
        if kind in (Wsd2Kind.ACK, Wsd2Kind.PONG):
            return True

        if kind in (Wsd2Kind.TEXT_PART, Wsd2Kind.TEXT_END, Wsd2Kind.BIN_PART, Wsd2Kind.BIN_END):
            if msg_seq > self._recv_ack_seq and msg_seq not in self._recv_oos and len(self._recv_oos) < MAX_OOS_SEGMENTS:
                self._recv_oos[msg_seq] = (kind, payload)
            # Drain contiguous ordered segments.
            while (self._recv_ack_seq + 1) in self._recv_oos:
                self._recv_ack_seq += 1
                seg_kind, seg_payload = self._recv_oos.pop(self._recv_ack_seq)
                self._accept_ordered_segment(seg_kind, seg_payload)
            self._ack_dirty = True
            self._unacked_rx_count += 1
            if self._unacked_rx_count >= 8 or msg_seq > self._recv_ack_seq:
                self._emit_wire(Wsd2Kind.ACK, 0)
        return True

    def _accept_ordered_segment(self, seg_kind: int, payload: bytes) -> None:
        is_binary = seg_kind in (Wsd2Kind.BIN_PART, Wsd2Kind.BIN_END)
        is_end = seg_kind in (Wsd2Kind.TEXT_END, Wsd2Kind.BIN_END)
        if self._reassembly_kind is None:
            self._reassembly_kind = 1 if is_binary else 0
        self._reassembly_parts.append(payload)
        self._reassembly_bytes += len(payload)
        if self._reassembly_bytes > MAX_REASSEMBLED_BYTES:
            self._reassembly_parts.clear()
            self._reassembly_bytes = 0
            self._reassembly_kind = None
            asyncio.create_task(self.close(reason="message_too_large"))
            return
        if is_end:
            full = b"".join(self._reassembly_parts)
            self._reassembly_parts.clear()
            self._reassembly_bytes = 0
            self._reassembly_kind = None
            if is_binary:
                self._delivery_queue.put_nowait((True, full))
            else:
                try:
                    self._delivery_queue.put_nowait((False, full.decode("utf-8")))
                except UnicodeDecodeError:
                    pass

    async def _delivery_loop(self) -> None:
        try:
            while not self._closed:
                is_binary, item = await self._delivery_queue.get()
                try:
                    if is_binary:
                        await self._on_bytes(item)  # type: ignore[arg-type]
                    else:
                        await self._on_text(item)  # type: ignore[arg-type]
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.debug("UDP direct delivery error: %s", type(exc).__name__)
        except asyncio.CancelledError:
            raise

    async def _retransmit_loop(self) -> None:
        last_ping = time.monotonic()
        try:
            while not self._closed:
                await asyncio.sleep(0.010)
                now = time.monotonic()
                if now - self._last_rx > self._idle_timeout:
                    asyncio.create_task(self.close(reason="idle_timeout", notify_peer=False))
                    return
                if self._ack_dirty:
                    self._emit_wire(Wsd2Kind.ACK, 0)
                sent_retransmits = 0
                for seg in list(self._inflight.values()):
                    if now - seg.sent_at >= seg.rto:
                        seg.sent_at = now
                        seg.retries += 1
                        seg.later_acks = 0
                        seg.fast_retransmitted = False
                        seg.rto = min(self._max_rto, seg.rto * 1.5)
                        self._emit_wire(seg.kind, seg.msg_seq, seg.payload)
                        sent_retransmits += 1
                        if sent_retransmits >= 24:
                            break
                if now - last_ping >= self._keepalive_interval:
                    last_ping = now
                    self._emit_wire(Wsd2Kind.PING, 0)
        except asyncio.CancelledError:
            raise

    async def close(self, *, reason: str = "closed", notify_peer: bool = True) -> None:
        if self._closed:
            return
        if notify_peer:
            try:
                self._emit_wire(Wsd2Kind.CLOSE, 0)
            except Exception:
                pass
        self._closed = True
        self._window_open.set()
        current = asyncio.current_task()
        for task in self._tasks:
            if task is not current:
                task.cancel()
        if self._tasks:
            await asyncio.gather(*(t for t in self._tasks if t is not current), return_exceptions=True)
        self._tasks.clear()
        if self._on_closed is not None:
            self._on_closed(reason)


class _SessionProtocol(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.inbox: asyncio.Queue[tuple[bytes, tuple[str, int]]] = asyncio.Queue(maxsize=512)
        self.on_data_packet: Callable[[bytes, tuple[str, int]], None] | None = None

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if self.on_data_packet is not None and data[:4] == DATA_MAGIC:
            self.on_data_packet(data, addr)
            return
        if len(data) <= 4116 and not self.inbox.full():
            self.inbox.put_nowait((data, addr))


class UdpDirectSession:
    """Full P2P direct session: STUN + optional PCP/NAT-PMP/UPnP + low-TTL Birthday punch -> AES-GCM bridge."""

    def __init__(
        self,
        *,
        session_id: str,
        device_id: str,
        pair_key: str,
        expected_ticket: str,
        verify_pair_key: Callable[[str], Awaitable[bool]],
        asgi_app: Any,
        send_signal: Callable[[dict[str, Any]], Awaitable[None]],
        on_closed: Callable[[str], None] | None = None,
        enable_port_map: bool = True,
        handshake_timeout: float = 35.0,
    ) -> None:
        self.session_id = session_id
        self.device_id = device_id
        self.expected_ticket = expected_ticket
        self._master_key = derive_direct_master_key(pair_key, expected_ticket)
        self._verify_pair_key = verify_pair_key
        self._asgi_app = asgi_app
        self._send_signal = send_signal
        self._on_closed = on_closed
        self._enable_port_map = enable_port_map
        self._handshake_timeout = handshake_timeout

        self.transport: asyncio.DatagramTransport | None = None
        self._proto = _SessionProtocol()
        self._default_ttl = 64
        self._port_map_lease: PortMappingLease | None = None
        self._port_map_renew_task: asyncio.Task | None = None
        self.port_map_protocol = ""
        self.local_endpoint: dict[str, Any] | None = None
        self.candidate_info: dict[str, Any] | None = None
        self.channel: UdpReliableChannel | None = None
        self.bridge: WebRtcDataBridge | None = None
        self._runner_task: asyncio.Task | None = None
        self._closed = False
        self._closed_event = asyncio.Event()

    async def _bind(self, host: str, interface: int | None = None) -> tuple[str, int]:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setblocking(False)
            if interface is not None:
                sock.setsockopt(socket.IPPROTO_IP, 25, interface)
            sock.bind((host, 0))
            for opt in (socket.SO_RCVBUF, socket.SO_SNDBUF):
                try:
                    sock.setsockopt(socket.SOL_SOCKET, opt, 1024 * 1024)
                except OSError:
                    pass
            try:
                self._default_ttl = sock.getsockopt(socket.IPPROTO_IP, socket.IP_TTL) or 64
            except OSError:
                self._default_ttl = 64
            self.transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
                lambda: self._proto, sock=sock
            )
        except BaseException:
            sock.close()
            raise
        return self.transport.get_extra_info("sockname")

    async def prepare(self) -> dict[str, Any]:
        async def observe(target: tuple[str, int]) -> dict[str, Any]:
            tx = secrets.token_bytes(12)
            packet = struct.pack("!HHI", 1, 0, 0x2112A442) + tx
            for delay in (0.5, 1.0, 1.5):
                assert self.transport is not None
                self.transport.sendto(packet, target)
                try:
                    async with asyncio.timeout(delay):
                        while True:
                            resp, source = await self._proto.inbox.get()
                            if source != target or resp[8:20] != tx:
                                continue
                            return parse_tcp_mapping(resp, tx)
                except TimeoutError:
                    continue
            raise TimeoutError("UDP observer unavailable")

        mappings = []
        for host, port in UDP_OBSERVERS:
            address, interface = await public_ipv4_route(host, port)
            if self.transport is None:
                await self._bind("0.0.0.0", interface)
            mappings.append(await observe((address, port)))
        a, b = mappings
        if a != b:
            raise ValueError("udp_desktop_mapping_changed")
        if self._enable_port_map and self.transport is not None:
            local_port = self.transport.get_extra_info("sockname")[1]
            lease = await try_map_udp_port(local_port, expected_external_host=a["host"], timeout=1.0)
            if lease is not None:
                self._port_map_lease = lease
                self.port_map_protocol = lease.protocol
                a = {"host": lease.external_host, "port": lease.external_port}
                self._port_map_renew_task = asyncio.create_task(
                    run_port_mapping_renewal_loop(
                        get_lease=lambda: self._port_map_lease,
                        set_lease=lambda value: setattr(self, "_port_map_lease", value),
                        stop_event=self._closed_event,
                    )
                )
        self.local_endpoint = a
        return a

    def start_punch(self, remote_host: str, candidate_ports: list[int]) -> None:
        self._runner_task = asyncio.create_task(self._run(remote_host, candidate_ports))

    async def _run(self, remote_host: str, candidate_ports: list[int]) -> None:
        assert self.transport is not None
        candidates = cycle(candidate_ports)
        probe_frame = encode_handshake_p(self._master_key)
        selected: tuple[str, int] | None = None
        client_nonce: bytes | None = None
        server_nonce = secrets.token_bytes(16)
        s_frame: bytes | None = None
        data_confirmed = asyncio.Event()

        def send_batch(batch: list[int], *, ttl: int | None) -> None:
            if self._closed or self.transport is None:
                return
            raw_sock = self.transport.get_extra_info("socket")
            if ttl is not None and raw_sock is not None:
                try:
                    raw_sock.setsockopt(socket.IPPROTO_IP, socket.IP_TTL, ttl)
                    for p in batch:
                        self.transport.sendto(probe_frame, (remote_host, p))
                finally:
                    try:
                        raw_sock.setsockopt(socket.IPPROTO_IP, socket.IP_TTL, self._default_ttl)
                    except OSError:
                        pass
            else:
                for p in batch:
                    self.transport.sendto(probe_frame, (remote_host, p))

        async def punch_sender() -> None:
            loop = asyncio.get_running_loop()
            grace = 2.0 if self.port_map_protocol else 0.35
            grace_until = loop.time() + grace
            while selected is None and not self._closed:
                self.transport.sendto(probe_frame, (remote_host, next(candidates)))
                if loop.time() >= grace_until:
                    break
                await asyncio.sleep(min(0.2, max(0.01, grace_until - loop.time())))

            if selected is None and not self._closed:
                # Prioritize neighbors + 128 PBA sample + immediate 1500 full-range Birthday Paradox!
                wave1 = build_sweep_ports(
                    candidate_ports,
                    pba_block_size=1024,
                    pba_first_count=128,
                    neighbor_radius=16,
                    random_count=1500,
                )
                for idx in range(0, len(wave1), 6):
                    if selected is not None or self._closed:
                        break
                    send_batch(wave1[idx : idx + 6], ttl=4)
                    if idx % 120 == 0:
                        self.transport.sendto(probe_frame, (remote_host, next(candidates)))
                    await asyncio.sleep(0.015)

            if selected is None and not self._closed:
                cooldown_until = loop.time() + 2.5
                while selected is None and not self._closed and loop.time() < cooldown_until:
                    self.transport.sendto(probe_frame, (remote_host, next(candidates)))
                    await asyncio.sleep(0.2)

            if selected is None and not self._closed:
                wave2 = build_sweep_ports(
                    candidate_ports,
                    pba_block_size=512,
                    pba_first_count=64,
                    neighbor_radius=16,
                    random_count=1000,
                )
                for idx in range(0, len(wave2), 3):
                    if selected is not None or self._closed:
                        break
                    send_batch(wave2[idx : idx + 3], ttl=None)
                    await asyncio.sleep(0.015)

            while not self._closed and not data_confirmed.is_set():
                if selected is not None and s_frame is not None:
                    self.transport.sendto(s_frame, selected)
                    await asyncio.sleep(0.1)
                else:
                    self.transport.sendto(probe_frame, (remote_host, next(candidates)))
                    await asyncio.sleep(0.25)

        sender_task = asyncio.create_task(punch_sender())
        try:
            async with asyncio.timeout(self._handshake_timeout):
                confirmed_wait = asyncio.create_task(data_confirmed.wait())
                try:
                    while not self._closed and not data_confirmed.is_set():
                        inbox_wait = asyncio.create_task(self._proto.inbox.get())
                        done, _ = await asyncio.wait(
                            (inbox_wait, confirmed_wait),
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        if confirmed_wait in done:
                            inbox_wait.cancel()
                            await asyncio.gather(inbox_wait, return_exceptions=True)
                            break
                        packet, addr = inbox_wait.result()
                        if addr[0] != remote_host:
                            continue
                        decoded_c = decode_handshake_c(self._master_key, packet)
                        if decoded_c is not None:
                            if selected is None:
                                selected = addr
                                client_nonce = decoded_c
                                s_frame = encode_handshake_s(self._master_key, client_nonce, server_nonce)
                                self._setup_encrypted_bridge(selected, client_nonce, server_nonce, data_confirmed)
                                self.transport.sendto(s_frame, selected)
                            elif addr == selected and decoded_c == client_nonce and s_frame is not None:
                                self.transport.sendto(s_frame, selected)
                            continue
                        if selected is not None and addr == selected and self.channel is not None and packet[:4] == DATA_MAGIC:
                            if self.channel.handle_datagram(packet):
                                data_confirmed.set()
                finally:
                    confirmed_wait.cancel()
                    await asyncio.gather(confirmed_wait, return_exceptions=True)
            sender_task.cancel()
            await asyncio.gather(sender_task, return_exceptions=True)

            assert self.bridge is not None
            await asyncio.wait_for(self.bridge.authenticated.wait(), timeout=12.0)
            logger.info(
                "UDP direct session connected session=%s peer=%s port_map=%s",
                self.session_id,
                f"{selected[0]}:{selected[1]}" if selected else "",
                self.port_map_protocol or "none",
            )
            # Keep session alive until closed by peer, idle timeout, or daemon shutdown.
            while not self._closed:
                await asyncio.sleep(0.5)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.info("UDP direct session %s ended: %s", self.session_id, type(exc).__name__)
        finally:
            sender_task.cancel()
            await asyncio.gather(sender_task, return_exceptions=True)
            await self.close()

    def _setup_encrypted_bridge(
        self,
        peer_addr: tuple[str, int],
        client_nonce: bytes,
        server_nonce: bytes,
        data_confirmed: asyncio.Event,
    ) -> None:
        c2s_key, s2c_key = derive_session_keys(self._master_key, client_nonce, server_nonce)
        local_ep = self.local_endpoint or {"host": "", "port": 0}
        self.candidate_info = {
            "address_family": "ipv4",
            "local_type": "srflx",
            "local_address": f"{local_ep['host']}:{local_ep['port']}",
            "remote_type": "prflx",
            "remote_address": f"{peer_addr[0]}:{peer_addr[1]}",
            "transport": "udp-multi",
            "port_map": self.port_map_protocol or "none",
        }

        async def on_text(text: str) -> None:
            if self.bridge is not None:
                await self.bridge.handle_text(text)

        async def on_bytes(data: bytes) -> None:
            if self.bridge is not None:
                await self.bridge.handle_bytes(data)

        def on_channel_closed(reason: str) -> None:
            logger.info("UDP direct channel closed session=%s reason=%s", self.session_id, reason)
            if not self._closed:
                asyncio.create_task(self.close())

        active_peer: list[tuple[str, int]] = [peer_addr]

        def send_datagram(raw: bytes) -> None:
            if self.transport is not None and not self._closed:
                self.transport.sendto(raw, active_peer[0])

        self.channel = UdpReliableChannel(
            send_key=s2c_key,
            recv_key=c2s_key,
            send_datagram=send_datagram,
            on_text=on_text,
            on_bytes=on_bytes,
            on_closed=on_channel_closed,
        )
        self.bridge = WebRtcDataBridge(
            app=self._asgi_app,
            device_id=self.device_id,
            expected_ticket=self.expected_ticket,
            verify_pair_key=self._verify_pair_key,
            candidate_info=self.candidate_info,
            send_text=self.channel.send_text,
            send_bytes=self.channel.send_bytes,
        )
        self.channel.start()

        def on_data_packet(data: bytes, addr: tuple[str, int]) -> None:
            if self.channel is None:
                return

            def on_authenticated() -> None:
                if addr != active_peer[0]:
                    logger.info(
                        "UDP direct peer migrated session=%s from=%s:%d to=%s:%d",
                        self.session_id,
                        active_peer[0][0],
                        active_peer[0][1],
                        addr[0],
                        addr[1],
                    )
                    active_peer[0] = addr
                    if self.candidate_info is not None:
                        self.candidate_info["remote_address"] = f"{addr[0]}:{addr[1]}"

            if self.channel.handle_datagram(data, on_authenticated=on_authenticated) and not data_confirmed.is_set():
                data_confirmed.set()

        self._proto.on_data_packet = on_data_packet

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._closed_event.set()
        self._proto.on_data_packet = None
        current = asyncio.current_task()
        if self._port_map_renew_task is not None and self._port_map_renew_task is not current:
            self._port_map_renew_task.cancel()
            await asyncio.gather(self._port_map_renew_task, return_exceptions=True)
            self._port_map_renew_task = None
        if self._runner_task is not None and self._runner_task is not current:
            self._runner_task.cancel()
            await asyncio.gather(self._runner_task, return_exceptions=True)
        if self.bridge is not None:
            await self.bridge.close()
        if self.channel is not None:
            await self.channel.close(notify_peer=True)
        lease = self._port_map_lease
        self._port_map_lease = None
        if lease is not None:
            await release_udp_port_mapping(lease)
        if self.transport is not None:
            self.transport.close()
            self.transport = None
        if self._on_closed is not None:
            self._on_closed(self.session_id)
