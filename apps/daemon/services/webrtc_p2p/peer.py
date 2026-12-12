"""aioice + DTLS + SCTP peer session with strict non-relay enforcement."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import socket
import struct
import subprocess
import sys
from collections.abc import Awaitable, Callable
from ipaddress import IPv4Network, IPv6Network, ip_address
from typing import Any
from urllib.parse import urlsplit

import aioice
import ifaddr
from aioice.ice import server_reflexive_candidate

from workstep_gateway_protocol.webrtc import is_direct_candidate_type, is_relay_candidate_line

from .bridge import WebRtcDataBridge
from .dtls import DtlsTransport, EphemeralCertificate, generate_ephemeral_certificate
from .sctp import (
    WEBRTC_BINARY,
    WEBRTC_BINARY_EMPTY,
    WEBRTC_STRING,
    WEBRTC_STRING_EMPTY,
    SctpAssociation,
)
from .sdp import (
    RelayCandidateInSdpError,
    build_datachannel_answer_sdp,
    choose_dtls_answer_setup,
    parse_datachannel_offer_sdp,
)
from .udp_port_map import (
    PortMappingLease,
    release_udp_port_mapping,
    run_port_mapping_renewal_loop,
    try_map_udp_port,
)

logger = logging.getLogger(__name__)

_FAKE_IP_TUN_NET = IPv4Network("198.18.0.0/15")
_FAKE_IPV6_TUN_NETS = (
    IPv6Network("fdfe:dcba:9876::/48"),  # Clash / Mihomo / Sing-box default TUN ULA
)
_NON_PHYSICAL_IFACE_PREFIXES = ("lo", "awdl", "llw", "utun", "tun", "tap", "wg")
_DARWIN_IP_BOUND_IF = 25
_DARWIN_IPV6_BOUND_IF = 125


def is_fake_ip_tun_address(host: str) -> bool:
    try:
        addr = ip_address(host.split("%", 1)[0])
    except ValueError:
        return False
    if addr.version == 4:
        return addr in _FAKE_IP_TUN_NET
    return any(addr in net for net in _FAKE_IPV6_TUN_NETS)


def filter_usable_host_addresses(addresses: list[str]) -> list[str]:
    """Exclude proxy Fake-IP TUN ranges (198.18.0.0/15 and Clash TUN ULA) from direct ICE candidates."""
    return [addr for addr in addresses if not is_fake_ip_tun_address(addr)]


def _local_ip_to_interface() -> dict[str, str]:
    mapping: dict[str, str] = {}
    try:
        for adapter in ifaddr.get_adapters():
            name = str(adapter.name or "")
            if not name:
                continue
            for entry in adapter.ips:
                raw = entry.ip[0] if isinstance(entry.ip, tuple) else entry.ip
                if isinstance(raw, str) and raw:
                    mapping[raw.split("%", 1)[0]] = name
    except Exception:
        pass
    return mapping


def _is_physical_interface(name: str) -> bool:
    lower = name.lower()
    return bool(lower) and not any(lower.startswith(prefix) for prefix in _NON_PHYSICAL_IFACE_PREFIXES)


_IFCONFIG_IFACE_RE = re.compile(r"^([A-Za-z0-9._-]+):\s+flags=")
_IFCONFIG_INET6_RE = re.compile(r"^\s+inet6\s+([0-9a-fA-F:]+)(?:%\S+)?\s+prefixlen\s+\d+\s+(.*)$")


def _parse_darwin_deprecated_ipv6(ifconfig_output: str) -> set[str]:
    """Return deprecated global IPv6 addresses on interfaces that also have an active global IPv6."""
    by_iface: dict[str, tuple[set[str], set[str]]] = {}
    current_iface = ""
    for line in ifconfig_output.splitlines():
        iface_match = _IFCONFIG_IFACE_RE.match(line)
        if iface_match:
            current_iface = iface_match.group(1)
            continue
        if not current_iface:
            continue
        inet6_match = _IFCONFIG_INET6_RE.match(line)
        if not inet6_match:
            continue
        raw_addr, flags_text = inet6_match.group(1), inet6_match.group(2)
        try:
            addr = ip_address(raw_addr)
        except ValueError:
            continue
        if addr.version != 6 or addr.is_loopback or addr.is_link_local or is_fake_ip_tun_address(addr.compressed):
            continue
        active_set, deprecated_set = by_iface.setdefault(current_iface, (set(), set()))
        flags = set(flags_text.split())
        if "deprecated" in flags:
            deprecated_set.add(addr.compressed)
        else:
            active_set.add(addr.compressed)
    droppable: set[str] = set()
    for active_set, deprecated_set in by_iface.values():
        if active_set and deprecated_set:
            droppable.update(deprecated_set)
    return droppable


def _darwin_deprecated_ipv6_addresses() -> set[str]:
    if sys.platform != "darwin":
        return set()
    try:
        out = subprocess.check_output(["ifconfig"], text=True, timeout=1.0, stderr=subprocess.DEVNULL)
    except Exception:
        return set()
    return _parse_darwin_deprecated_ipv6(out)


def _collect_interface_metadata(platform: str = sys.platform) -> tuple[dict[str, str], set[str]]:
    iface_map = _local_ip_to_interface()
    deprecated_v6 = _darwin_deprecated_ipv6_addresses() if platform == "darwin" else set()
    return iface_map, deprecated_v6


def _configure_physical_ice_sockets(
    ice: Any,
    *,
    ip_to_iface: dict[str, str] | None = None,
    deprecated_ipv6: set[str] | None = None,
    platform: str = sys.platform,
) -> int | None:
    """Drop proxy Fake-IP TUN and deprecated IPv6 addresses, and bind macOS physical ICE sockets.

    Preserves legitimate PPPoE (ppp0) and mesh/corporate VPN (Tailscale/WireGuard utun) candidates
    while allowing physical IPv4/IPv6 UDP sockets (e.g. en7 global IPv6) to bypass proxy TUN hijacks.
    Returns the first bound macOS physical IPv4 interface index, if any.
    """
    iface_map = _local_ip_to_interface() if ip_to_iface is None else ip_to_iface
    deprecated_set = (
        _darwin_deprecated_ipv6_addresses() if (deprecated_ipv6 is None and platform == "darwin") else (deprecated_ipv6 or set())
    )
    protocols = list(getattr(ice, "_protocols", []) or [])
    dropped_hosts: set[str] = set()
    kept_protocols: list[Any] = []
    physical_ipv4_ifindex: int | None = None

    for protocol in protocols:
        candidate = getattr(protocol, "local_candidate", None)
        host = str(getattr(candidate, "host", "") or "").split("%", 1)[0]
        ifname = iface_map.get(host, "")
        canonical_host = host
        try:
            canonical_host = ip_address(host).compressed
        except ValueError:
            pass
        if is_fake_ip_tun_address(host) or canonical_host in deprecated_set:
            dropped_hosts.add(host)
            transport = getattr(protocol, "transport", None)
            if transport is not None:
                try:
                    transport.close()
                except Exception:
                    pass
            continue
        kept_protocols.append(protocol)
        if platform == "darwin" and _is_physical_interface(ifname):
            try:
                addr = ip_address(host)
            except ValueError:
                continue
            if addr.is_loopback or addr.is_link_local:
                continue
            transport = getattr(protocol, "transport", None)
            sock = transport.get_extra_info("socket") if transport is not None else None
            if sock is None:
                continue
            try:
                ifindex = socket.if_nametoindex(ifname)
                if addr.version == 6:
                    sock.setsockopt(socket.IPPROTO_IPV6, _DARWIN_IPV6_BOUND_IF, ifindex)
                else:
                    sock.setsockopt(socket.IPPROTO_IP, _DARWIN_IP_BOUND_IF, ifindex)
                    if physical_ipv4_ifindex is None:
                        physical_ipv4_ifindex = ifindex
            except OSError:
                pass

    if dropped_hosts and hasattr(ice, "_protocols"):
        ice._protocols = kept_protocols
        if hasattr(ice, "_local_candidates"):
            ice._local_candidates = [
                cand for cand in ice._local_candidates
                if str(getattr(cand, "host", "") or "").split("%", 1)[0] not in dropped_hosts
            ]
    return physical_ipv4_ifindex


class RelayCandidateRejected(ValueError):
    """Raised when ICE selects or advertises a TURN relay candidate in direct-only mode."""


def parse_stun_servers(stun_urls: list[str]) -> list[tuple[str, int]]:
    """Extract all usable STUN (host, port) tuples from ICE server URLs preserving order."""
    servers: list[tuple[str, int]] = []
    for raw in stun_urls:
        url = raw.strip()
        if not url.lower().startswith("stun:"):
            continue
        parsed = urlsplit("stun://" + url[5:].lstrip("/"))
        host = parsed.hostname
        if not host:
            continue
        entry = (host, int(parsed.port or 3478))
        if entry not in servers:
            servers.append(entry)
    return servers


def parse_stun_server(stun_urls: list[str]) -> tuple[str, int] | None:
    """Extract the first usable STUN (host, port) tuple from ICE server URLs."""
    servers = parse_stun_servers(stun_urls)
    return servers[0] if servers else None


async def select_reachable_stun_server(
    stun_urls: list[str],
    *,
    timeout: float = 1.2,
    interface_index: int | None = None,
) -> tuple[str, int] | None:
    """Concurrently race RFC 5389 Binding requests and return the fastest reachable STUN server."""
    servers = parse_stun_servers(stun_urls)
    if not servers:
        return None
    loop = asyncio.get_running_loop()
    winner: asyncio.Future[tuple[str, int] | None] = loop.create_future()
    transports: list[asyncio.DatagramTransport] = []
    remaining = len(servers)

    class _ProbeProtocol(asyncio.DatagramProtocol):
        def __init__(self, target: tuple[str, int], tx_id: bytes) -> None:
            self._target = target
            self._tx_id = tx_id

        def datagram_received(self, data: bytes, _addr: tuple[str, int]) -> None:
            if len(data) < 20 or winner.done():
                return
            msg_type, _msg_len, cookie = struct.unpack("!HHI", data[:8])
            if msg_type == 0x0101 and cookie == 0x2112A442 and data[8:20] == self._tx_id:
                winner.set_result(self._target)

    async def _probe_one(target: tuple[str, int]) -> None:
        nonlocal remaining
        tx_id = os.urandom(12)
        packet = struct.pack("!HHI", 0x0001, 0, 0x2112A442) + tx_id
        transport: asyncio.DatagramTransport | None = None
        try:
            is_loopback = target[0] in {"127.0.0.1", "localhost", "::1"}
            if sys.platform == "darwin" and interface_index is not None and not is_loopback:
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                try:
                    sock.setblocking(False)
                    sock.setsockopt(socket.IPPROTO_IP, _DARWIN_IP_BOUND_IF, interface_index)
                    sock.bind(("0.0.0.0", 0))
                    transport, _ = await loop.create_datagram_endpoint(
                        lambda: _ProbeProtocol(target, tx_id),
                        sock=sock,
                    )
                except BaseException:
                    sock.close()
                    raise
                transports.append(transport)
                while not winner.done():
                    transport.sendto(packet, target)
                    await asyncio.sleep(0.25)
                return
            transport, _ = await loop.create_datagram_endpoint(
                lambda: _ProbeProtocol(target, tx_id),
                remote_addr=target,
            )
            transports.append(transport)
            while not winner.done():
                transport.sendto(packet)
                await asyncio.sleep(0.25)
        except OSError:
            remaining -= 1
            if remaining == 0 and not winner.done():
                winner.set_result(None)

    tasks = [asyncio.create_task(_probe_one(server)) for server in servers]
    try:
        return await asyncio.wait_for(asyncio.shield(winner), timeout=timeout)
    except asyncio.TimeoutError:
        return None
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for transport in transports:
            transport.close()


def verify_direct_candidate_pair(pair: Any, *, address_family: str = "auto") -> dict[str, Any]:
    """Verify that the nominated ICE candidate pair uses no TURN relay on either side."""
    if pair is None:
        raise RelayCandidateRejected("No ICE candidate pair was nominated")
    local = getattr(pair, "local_candidate", None)
    remote = getattr(pair, "remote_candidate", None)
    local_type = str(getattr(local, "type", "") or "").lower()
    remote_type = str(getattr(remote, "type", "") or "").lower()
    if not is_direct_candidate_type(local_type) or not is_direct_candidate_type(remote_type):
        raise RelayCandidateRejected(
            f"Direct P2P required, but ICE nominated relay/unsupported pair ({local_type} -> {remote_type})"
        )
    families = [ip_address(candidate.host).version for candidate in (local, remote)]
    if address_family != "auto" and any(version != (6 if address_family == "ipv6" else 4) for version in families):
        raise RelayCandidateRejected("Selected ICE pair does not match requested address family")
    return {
        "address_family": "ipv6" if families == [6, 6] else "ipv4" if families == [4, 4] else "mixed",
        "local_type": local_type,
        "local_address": f"{getattr(local, 'host', '')}:{getattr(local, 'port', 0)}",
        "remote_type": remote_type,
        "remote_address": f"{getattr(remote, 'host', '')}:{getattr(remote, 'port', 0)}",
    }


def _strip_candidate_prefix(candidate: str) -> str:
    raw = candidate.strip()
    if raw.startswith("a="):
        raw = raw[2:]
    if raw.startswith("candidate:"):
        raw = raw[len("candidate:") :]
    return raw


def ice_traffic(connection) -> dict[str, int] | None:
    """Aggregate observable ICE transactions, without addresses or credentials."""
    get_statistics = getattr(connection, "get_statistics", None)
    if get_statistics is None:
        return None
    pairs = get_statistics()
    return {name: sum(getattr(pair, attribute, 0) for pair in pairs) for name, attribute in (
        ("requestsSent", "requests_sent"), ("requestsReceived", "requests_received"),
        ("responsesSent", "responses_sent"), ("responsesReceived", "responses_received"),
    )}


class WebRtcPeerSession:
    """Manages one remote WebRTC DataChannel peer connection."""

    def __init__(
        self,
        *,
        session_id: str,
        device_id: str,
        expected_ticket: str,
        verify_pair_key: Callable[[str], Awaitable[bool]],
        stun_urls: list[str],
        asgi_app: Any,
        send_signal: Callable[[dict[str, Any]], Awaitable[None]],
        on_closed: Callable[[str], None] | None = None,
        address_family: str = "auto",
        multi_port_probe: bool = False,
    ) -> None:
        if address_family not in {"auto", "ipv4", "ipv6"}:
            raise ValueError("Invalid address family")
        self.address_family = address_family
        self.multi_port_probe = multi_port_probe
        self._port_probe = None
        self._port_probe_task: asyncio.Task | None = None
        self._port_probe_done = not multi_port_probe
        self.session_id = session_id
        self.device_id = device_id
        self.expected_ticket = expected_ticket
        self._verify_pair_key = verify_pair_key
        self.stun_urls = list(stun_urls)
        self.asgi_app = asgi_app
        self._send_signal = send_signal
        self._on_closed = on_closed

        self._cert: EphemeralCertificate = generate_ephemeral_certificate()
        self.ice: aioice.Connection | None = None
        self.dtls: DtlsTransport | None = None
        self.sctp: SctpAssociation | None = None
        self.bridge: WebRtcDataBridge | None = None
        self.candidate_info: dict[str, Any] | None = None

        self._primary_stream_id: int = 0
        self._runner_task: asyncio.Task | None = None
        self._recv_task: asyncio.Task | None = None
        self._dispatch_queue: asyncio.Queue[tuple[int, int, bytes]] = asyncio.Queue()
        self._dispatch_task: asyncio.Task | None = None
        self._diagnostic_task: asyncio.Task | None = None
        self._local_trickle_task: asyncio.Task | None = None
        self._local_trickle_done = True
        self._remote_end_received = False
        self._remote_candidate_tasks: set[asyncio.Task] = set()
        self._port_map_lease: PortMappingLease | None = None
        self._port_map_renew_task: asyncio.Task | None = None
        self._physical_ipv4_ifindex: int | None = None
        self._closed = False
        self._closed_event = asyncio.Event()

    async def accept_offer(self, offer_sdp: str, *, trickle_answer: bool = False) -> str:
        """Parse remote offer, gather non-relay ICE candidates, and return SDP answer."""
        offer = parse_datachannel_offer_sdp(offer_sdp)
        if any(is_relay_candidate_line(candidate) for candidate in offer.candidates):
            raise RelayCandidateRejected("Relay candidate rejected in direct-only mode")
        needs_trickle_stun = trickle_answer and self.address_family != "ipv6"
        self._local_trickle_done = not needs_trickle_stun
        stun_server = (
            None
            if (trickle_answer or self.address_family == "ipv6")
            else await select_reachable_stun_server(self.stun_urls)
        )
        self.ice = aioice.Connection(
            ice_controlling=False,
            components=1,
            stun_server=stun_server,
            turn_server=None,
            use_ipv4=self.address_family != "ipv6",
            use_ipv6=self.address_family != "ipv4",
        )
        self.ice.remote_username = offer.ice_ufrag
        self.ice.remote_password = offer.ice_pwd

        iface_meta_task = asyncio.create_task(asyncio.to_thread(_collect_interface_metadata))
        await self.ice.gather_candidates()
        iface_map, deprecated_v6 = await iface_meta_task
        self._physical_ipv4_ifindex = _configure_physical_ice_sockets(
            self.ice,
            ip_to_iface=iface_map,
            deprecated_ipv6=deprecated_v6,
        )
        if self.multi_port_probe:
            from .ice_port_probe import IcePortProbe
            self._port_probe = IcePortProbe(self.ice)
            self._port_probe_task = asyncio.create_task(self._run_port_probe())
        local_candidates: list[str] = []
        for candidate in self.ice.local_candidates:
            if str(candidate.type).lower() == "relay":
                continue
            if is_fake_ip_tun_address(getattr(candidate, "host", "")):
                continue
            local_candidates.append(f"candidate:{candidate.to_sdp()}")

        _, dtls_role = choose_dtls_answer_setup(offer.setup)
        answer_sdp = build_datachannel_answer_sdp(
            offer=offer,
            local_ufrag=self.ice.local_username,
            local_pwd=self.ice.local_password,
            local_fingerprint=self._cert.fingerprint,
            local_candidates=local_candidates,
            sctp_port=offer.sctp_port,
            max_message_size=min(offer.max_message_size, 262144),
            session_id=self.session_id[:12] or "1",
            end_of_candidates=not needs_trickle_stun,
        )
        self._runner_task = asyncio.create_task(self._run_transport(offer, dtls_role))
        self._diagnostic_task = asyncio.create_task(self._report_ice_traffic())
        return answer_sdp

    async def _report_ice_traffic(self) -> None:
        try:
            # Only report while establishing the peer path; never stream business data.
            for _ in range(60):
                if self._closed or (self.bridge is not None and self.bridge.authenticated.is_set()):
                    return
                traffic = ice_traffic(self.ice)
                if traffic is not None:
                    probe = self._port_probe
                    await asyncio.wait_for(self._send_signal({"type": "ice_diagnostics",
                        "session_id": self.session_id, "traffic": traffic,
                        **({"port_probe": {"sent": probe.sent, "phase": probe.phase}} if probe else {}),
                    }), timeout=1)
                await asyncio.sleep(1)
        except (OSError, TimeoutError):
            pass
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug("ICE diagnostic reporting unavailable")

    def start_trickle_answer(self) -> None:
        if self._local_trickle_done or self.address_family == "ipv6":
            return
        self._local_trickle_task = asyncio.create_task(self._trickle_local_candidates())

    async def _run_port_probe(self) -> None:
        try:
            await self._port_probe.run()
        finally:
            self._port_probe_done = True
            if not self._closed and self._remote_end_received and self._local_trickle_done:
                await self.add_remote_candidate(None)

    async def _trickle_local_candidates(self) -> None:
        ice = self.ice
        assert ice is not None
        tasks: list[asyncio.Task] = []
        try:
            ipv4_protocols = [
                protocol
                for protocol in getattr(ice, "_protocols", [])
                if ip_address(protocol.local_candidate.host).version == 4
                and not is_fake_ip_tun_address(protocol.local_candidate.host)
            ]
            if not ipv4_protocols:
                await self._send_local_candidate(None)
                return
            server = await select_reachable_stun_server(
                self.stun_urls,
                timeout=3.0,
                interface_index=self._physical_ipv4_ifindex,
            )
            if server is None:
                logger.warning(
                    "No reachable STUN server; publishing no srflx candidates, "
                    "direct connection across networks may fail"
                )
            else:
                # Query STUN on the same sockets that are already handling ICE checks.
                tasks = [
                    asyncio.create_task(server_reflexive_candidate(protocol, server))
                    for protocol in ipv4_protocols
                ]
                published = 0
                try:
                    async with asyncio.timeout(5.0):
                        for result in asyncio.as_completed(tasks):
                            try:
                                candidate, _ = await result
                            except (OSError, ValueError, KeyError, aioice.stun.TransactionError) as exc:
                                logger.debug("STUN srflx query failed: %s", type(exc).__name__)
                                continue
                            published += 1
                            await self._send_local_candidate(f"candidate:{candidate.to_sdp()}")
                            if not self.multi_port_probe and self._port_map_lease is None and getattr(candidate, "related_port", None):
                                lease = await try_map_udp_port(
                                    int(candidate.related_port),
                                    expected_external_host=candidate.host,
                                    timeout=0.8,
                                )
                                if lease is not None:
                                    self._port_map_lease = lease
                                    self._port_map_renew_task = asyncio.create_task(
                                        run_port_mapping_renewal_loop(
                                            get_lease=lambda: self._port_map_lease,
                                            set_lease=lambda value: setattr(self, "_port_map_lease", value),
                                            stop_event=self._closed_event,
                                        )
                                    )
                                    if lease.external_port != candidate.port:
                                        mapped = aioice.Candidate(
                                            foundation=candidate.foundation,
                                            component=candidate.component,
                                            transport=candidate.transport,
                                            priority=candidate.priority,
                                            host=lease.external_host,
                                            port=lease.external_port,
                                            type="srflx",
                                            related_address=candidate.related_address,
                                            related_port=candidate.related_port,
                                        )
                                        await self._send_local_candidate(f"candidate:{mapped.to_sdp()}")
                except asyncio.TimeoutError:
                    pass
                if published == 0:
                    logger.warning(
                        "All STUN srflx queries to %s failed; publishing no srflx candidates",
                        server[0],
                    )
                else:
                    logger.info("Published %d srflx candidate(s) via %s", published, server[0])
            await self._send_local_candidate(None)
        except Exception as exc:
            logger.warning("Could not complete WebRTC candidate signaling: %s", type(exc).__name__)
        finally:
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            self._local_trickle_done = True
            if not self._closed and self._remote_end_received:
                await self.add_remote_candidate(None)

    async def _send_local_candidate(self, candidate: str | None) -> None:
        await self._send_signal({
            "type": "ice_candidate", "session_id": self.session_id, "candidate": candidate,
        })

    async def _maybe_finish_remote_candidates(self) -> None:
        if (
            self.ice is None
            or self._closed
            or getattr(self.ice, "_remote_candidates_end", False)
            or not self._remote_end_received
            or not self._local_trickle_done
            or not self._port_probe_done
            or self._remote_candidate_tasks
        ):
            return
        await self.ice.add_remote_candidate(None)

    async def _add_mdns_remote_candidate(self, parsed: aioice.Candidate) -> None:
        try:
            if self.ice is None or self._closed or getattr(self.ice, "_remote_candidates_end", False):
                return
            await self.ice.add_remote_candidate(parsed)
        except (ValueError, OSError):
            pass
        finally:
            current = asyncio.current_task()
            if current is not None:
                self._remote_candidate_tasks.discard(current)
            await self._maybe_finish_remote_candidates()

    async def add_remote_candidate(self, candidate: str | None) -> None:
        if self.ice is None or self._closed:
            return
        if getattr(self.ice, "_remote_candidates_end", False):
            return
        if candidate is None or not candidate.strip():
            self._remote_end_received = True
            await self._maybe_finish_remote_candidates()
            return
        if is_relay_candidate_line(candidate):
            raise RelayCandidateRejected("Relay candidate rejected in direct-only mode")
        raw = _strip_candidate_prefix(candidate)
        parsed = aioice.Candidate.from_sdp(raw)
        if parsed.host.endswith(".local"):
            # aioice mDNS only queries IPv4 A records; never block signaling or resolve in IPv6-only mode.
            if self.address_family == "ipv6":
                return
            task = asyncio.create_task(self._add_mdns_remote_candidate(parsed))
            self._remote_candidate_tasks.add(task)
            return
        if self._port_probe is not None:
            self._port_probe.add_candidate(parsed)
        await self.ice.add_remote_candidate(parsed)

    async def _run_transport(self, offer, dtls_role: str) -> None:
        assert self.ice is not None
        candidate_tasks: list[asyncio.Task] = []
        try:
            for cand_str in offer.candidates:
                parsed = aioice.Candidate.from_sdp(_strip_candidate_prefix(cand_str))
                if parsed.host.endswith(".local"):
                    if self.address_family == "ipv6":
                        continue
                    candidate_tasks.append(asyncio.create_task(self.ice.add_remote_candidate(parsed)))
                else:
                    if self._port_probe is not None:
                        self._port_probe.add_candidate(parsed)
                    await self.ice.add_remote_candidate(parsed)

            await asyncio.wait_for(self.ice.connect(), timeout=40.0 if self.multi_port_probe else 20.0)
            if self._port_probe_task is not None:
                self._port_probe_task.cancel()
                await asyncio.gather(self._port_probe_task, return_exceptions=True)
            nominated = self.ice._nominated.get(1)
            self.candidate_info = verify_direct_candidate_pair(nominated, address_family=self.address_family)
            nominated_transport = getattr(getattr(nominated, "protocol", None), "transport", None)
            nominated_sock = nominated_transport.get_extra_info("socket") if nominated_transport is not None else None
            if nominated_sock is not None:
                for opt in (socket.SO_SNDBUF, socket.SO_RCVBUF):
                    try:
                        nominated_sock.setsockopt(socket.SOL_SOCKET, opt, 1024 * 1024)
                    except OSError:
                        pass
            logger.info(
                "WebRTC direct ICE connected session=%s local=%s remote=%s",
                self.session_id,
                self.candidate_info["local_type"],
                self.candidate_info["remote_type"],
            )

            self.dtls = DtlsTransport(
                role=dtls_role,
                certificate=self._cert,
                remote_fingerprint=offer.fingerprint,
                send_packet=self.ice.send,
            )
            self.sctp = SctpAssociation(
                send_packet=self.dtls.send_application_data,
                local_port=offer.sctp_port,
                remote_port=offer.sctp_port,
            )
            self.bridge = WebRtcDataBridge(
                app=self.asgi_app,
                device_id=self.device_id,
                expected_ticket=self.expected_ticket,
                verify_pair_key=self._verify_pair_key,
                candidate_info=self.candidate_info,
                send_text=lambda text: self.sctp.send_datachannel_text(stream_id=self._primary_stream_id, text=text),
                send_bytes=lambda raw: self.sctp.send_datachannel_bytes(stream_id=self._primary_stream_id, data=raw),
            )
            self.dtls.on_application_data = self.sctp.handle_incoming_packet
            self.sctp.on_channel_open = self._on_channel_open
            self.sctp.on_datachannel_message = self._on_datachannel_message

            self._recv_task = asyncio.create_task(self._ice_recv_loop())
            logger.debug("WebRTC session=%s starting DTLS handshake role=%s", self.session_id, dtls_role)
            await asyncio.wait_for(self.dtls.handshake(), timeout=15.0)
            logger.debug("WebRTC session=%s DTLS handshake done, starting SCTP", self.session_id)
            if dtls_role == "client":
                await asyncio.wait_for(self.sctp.connect(), timeout=15.0)
            else:
                await asyncio.wait_for(self.sctp.accept(), timeout=15.0)
            logger.debug("WebRTC session=%s SCTP established", self.session_id)
            await asyncio.wait_for(self.bridge.authenticated.wait(), timeout=10.0)
            if self._local_trickle_task is not None:
                self._local_trickle_task.cancel()
            await self._recv_task
        except RelayCandidateRejected as exc:
            logger.warning("WebRTC direct-only check rejected session=%s: %s", self.session_id, exc)
            try:
                await self._send_signal({
                    "type": "error",
                    "session_id": self.session_id,
                    "code": "relay_not_allowed",
                    "message": str(exc),
                })
            except Exception:
                pass
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug(
                "WebRTC session %s ended (%s): %s",
                self.session_id,
                type(exc).__name__,
                exc,
                exc_info=True,
            )
        finally:
            for task in candidate_tasks:
                task.cancel()
            if candidate_tasks:
                await asyncio.gather(*candidate_tasks, return_exceptions=True)
            await self.close()

    def _on_channel_open(self, stream_id: int, label: str, _protocol: str) -> None:
        if label == "workstep-proxy-v1" or self._primary_stream_id == 0:
            self._primary_stream_id = stream_id

    async def _on_datachannel_message(self, stream_id: int, ppid: int, payload: bytes) -> None:
        if self.bridge is None or self._closed:
            return
        self._primary_stream_id = stream_id
        if self._dispatch_task is None or self._dispatch_task.done():
            self._dispatch_task = asyncio.create_task(self._dispatch_loop())
        self._dispatch_queue.put_nowait((stream_id, ppid, payload))

    async def _dispatch_loop(self) -> None:
        try:
            while not self._closed:
                stream_id, ppid, payload = await self._dispatch_queue.get()
                if self.bridge is None or self._closed:
                    continue
                self._primary_stream_id = stream_id
                try:
                    if ppid == WEBRTC_STRING:
                        await self.bridge.handle_text(payload.decode("utf-8"))
                    elif ppid == WEBRTC_STRING_EMPTY:
                        await self.bridge.handle_text("")
                    elif ppid == WEBRTC_BINARY:
                        await self.bridge.handle_bytes(payload)
                    elif ppid == WEBRTC_BINARY_EMPTY:
                        await self.bridge.handle_bytes(b"")
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.debug("WebRTC bridge message dispatch error: %s", type(exc).__name__, exc_info=True)
        except asyncio.CancelledError:
            pass

    async def _ice_recv_loop(self) -> None:
        assert self.ice is not None and self.dtls is not None
        while not self._closed:
            data = await self.ice.recv()
            if not data:
                continue
            # RFC 7983 demultiplexing: DTLS packets carry content types 20..63.
            if 20 <= data[0] <= 63:
                await self.dtls.handle_incoming_packet(data)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._closed_event.set()
        if self._port_map_renew_task is not None and self._port_map_renew_task is not asyncio.current_task():
            self._port_map_renew_task.cancel()
            await asyncio.gather(self._port_map_renew_task, return_exceptions=True)
            self._port_map_renew_task = None
        if self._port_probe_task is not None:
            self._port_probe_task.cancel()
            await asyncio.gather(self._port_probe_task, return_exceptions=True)
        if self._diagnostic_task is not None and self._diagnostic_task is not asyncio.current_task():
            self._diagnostic_task.cancel()
            await asyncio.gather(self._diagnostic_task, return_exceptions=True)
        if self._local_trickle_task is not None:
            self._local_trickle_task.cancel()
        if self._remote_candidate_tasks:
            pending_mdns = list(self._remote_candidate_tasks)
            self._remote_candidate_tasks.clear()
            for task in pending_mdns:
                task.cancel()
            await asyncio.gather(*pending_mdns, return_exceptions=True)
        if self._recv_task is not None and self._recv_task is not asyncio.current_task():
            self._recv_task.cancel()
        if self._dispatch_task is not None and self._dispatch_task is not asyncio.current_task():
            self._dispatch_task.cancel()
            await asyncio.gather(self._dispatch_task, return_exceptions=True)
        if self._runner_task is not None and self._runner_task is not asyncio.current_task():
            self._runner_task.cancel()
        if self.bridge is not None:
            await self.bridge.close()
        if self.sctp is not None:
            await self.sctp.close()
        if self.dtls is not None:
            await self.dtls.close()
        lease = self._port_map_lease
        self._port_map_lease = None
        if lease is not None:
            await release_udp_port_mapping(lease)
        if self.ice is not None:
            try:
                await self.ice.close()
            except Exception:
                pass
        if self._on_closed is not None:
            self._on_closed(self.session_id)
