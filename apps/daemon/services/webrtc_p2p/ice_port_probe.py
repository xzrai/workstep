"""Opt-in browser test: bounded, authenticated ICE checks from existing sockets."""
from __future__ import annotations

import asyncio
import socket
from ipaddress import IPv4Network, ip_address

from aioice.ice import CandidatePair

from .udp_multi_probe import build_sweep_ports


class IcePortProbe:
    def __init__(self, ice):
        self.ice = ice
        self.host: str | None = None
        self.ports: list[int] = []
        self.sent = 0
        self.phase = "waiting"

    @property
    def target_count(self) -> int:
        return int(self.host is not None)

    def add_candidate(self, candidate) -> None:
        try:
            address = ip_address(candidate.host)
        except ValueError:
            return
        if (address.version != 4 or not address.is_global or address.is_multicast
                or candidate.transport.lower() != "udp" or candidate.type not in {"srflx", "prflx"}
                or not 1 <= candidate.port <= 65535):
            return
        if self.host is None:
            self.host = candidate.host
        if self.host == candidate.host and candidate.port not in self.ports and len(self.ports) < 4:
            self.ports.append(candidate.port)

    def send(self, protocol, port: int, *, ttl: int | None) -> None:
        from aioice import Candidate
        if self.host is None or not self.ice.remote_password:
            return
        target = Candidate("probe", 1, "udp", 1, self.host, port, "srflx")
        request = self.ice.build_request(CandidatePair(protocol, target), nominate=False)
        request.add_message_integrity(self.ice.remote_password.encode("utf8"))
        sock = protocol.transport.get_extra_info("socket")
        default_ttl = None
        try:
            if ttl is not None:
                if sock is None:
                    return
                default_ttl = sock.getsockopt(socket.IPPROTO_IP, socket.IP_TTL)
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_TTL, ttl)
            protocol.send_stun(request, (self.host, port))
            self.sent += 1
        except OSError:
            pass
        finally:
            # No await while TTL differs: normal ICE / DTLS traffic retains its TTL.
            if default_ttl is not None:
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_TTL, default_ttl)

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 38
        protocols = []
        while loop.time() < deadline and not self.ice._nominated:
            protocols = [p for p in self.ice._protocols
                         if ip_address(p.local_candidate.host).version == 4
                         and ip_address(p.local_candidate.host) not in IPv4Network("198.18.0.0/15")]
            if self.host and protocols and self.ice.remote_password:
                break
            await asyncio.sleep(0.05)
        if not self.host or not protocols or self.ice._nominated:
            return

        # Cap each session at ~100 packets/s and 3072 sweep packets. Four browser
        # sessions share the host's existing eight-session limit.
        for phase, ttl, limit in (("low_ttl", 4, 2048), ("normal_ttl", None, 1024)):
            self.phase = phase
            ports = list(self.ports) + build_sweep_ports(
                self.ports, neighbor_radius=16, pba_first_count=64, random_count=1500,
            )
            for index, port in enumerate(ports[:limit]):
                if self.ice._nominated or loop.time() >= deadline:
                    return
                self.send(protocols[index % len(protocols)], port, ttl=ttl)
                await asyncio.sleep(0.01)
            if ttl is not None:
                self.phase = "cooldown"
                for _ in range(25):
                    if self.ice._nominated or loop.time() >= deadline:
                        return
                    await asyncio.sleep(0.1)
        self.phase = "complete"
