"""Bounded native TCP hole-punch experiment; carries authenticated probes only."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import secrets
import socket
import struct
import sys
import re

PUBLIC_TCP_STUN = {"host": "stun.nextcloud.com", "port": 443}
_PUBLIC_DOH_URLS = ("https://dns.alidns.com/resolve", "https://dns.google/resolve")


class MappingIPv4RequiredError(ValueError):
    pass


def safe_tcp_report(value: object) -> dict | None:
    """Keep bounded diagnostic fields only; reports are observations, never authority."""
    if not isinstance(value, dict) or value.get("test") != "tcp-ipv4-v2":
        return None
    result = {"test": "tcp-ipv4-v2"}
    for key in ("outcome", "stage", "mode", "nativeStage", "errorType", "lastErrorType", "desktopStage", "desktopErrorType",
                "endpoint", "localEndpoint", "remoteEndpoint", "tcpMappingStatus", "udpMappingStatus",
                "tcpComparisonEndpoint", "udpFirstEndpoint", "udpSecondEndpoint", "tcpMappingError",
                "tcpComparisonError", "udpFirstError", "udpSecondError"):
        item = value.get(key)
        if isinstance(item, str) and re.fullmatch(r"[A-Za-z0-9._:\-]{0,256}", item):
            result[key] = item
    for key in ("attempts", "connected", "desktopAttempts", "desktopAccepted", "rtt_ms", "tcpLocalPort", "tcpComparisonLocalPort", "udpLocalPort"):
        item = value.get(key)
        if type(item) in (int, float) and 0 <= item <= 65535:
            result[key] = item
    if isinstance(value.get("authenticated"), bool):
        result["authenticated"] = value["authenticated"]
    errors = value.get("errorCounts")
    if isinstance(errors, dict):
        result["errorCounts"] = {key: count for key, count in list(errors.items())[:16]
            if isinstance(key, str) and re.fullmatch(r"[A-Za-z]{1,64}", key) and type(count) is int and 0 <= count < 10000}
    return result


def parse_tcp_mapping(packet: bytes, transaction: bytes) -> dict:
    if len(packet) < 20:
        raise ValueError("Truncated TCP STUN response")
    typ, size, cookie = struct.unpack("!HHI", packet[:8])
    if typ != 0x101 or cookie != 0x2112A442 or packet[8:20] != transaction or size > 4096 or len(packet) != size + 20:
        raise ValueError("Invalid TCP STUN response")
    offset = 20
    mapped = None
    while offset + 4 <= len(packet):
        kind, length = struct.unpack_from("!HH", packet, offset)
        value = packet[offset + 4:offset + 4 + length]
        offset += 4 + ((length + 3) // 4) * 4
        if len(value) != length or offset > len(packet):
            raise ValueError("Truncated TCP STUN attribute")
        if kind == 0x20:
            if length < 4 or value[0] != 0:
                raise ValueError("Invalid TCP mapping")
            if value[1] != 1:
                raise MappingIPv4RequiredError("TCP probe requires an IPv4 mapping")
            if length != 8:
                raise ValueError("Invalid TCP IPv4 mapping")
            port, address = struct.unpack("!HI", value[2:])
            mapped = {"host": str(ipaddress.IPv4Address(address ^ cookie)), "port": port ^ 0x2112}
            if not mapped["port"]:
                raise ValueError("Invalid TCP mapped port")
    if offset != len(packet) or mapped is None:
        raise ValueError("Missing TCP mapped address")
    return mapped


async def public_ipv4_route(host: str, port: int) -> tuple[str, int | None]:
    """Resolve a public IPv4 address and select the physical route on macOS."""
    loop = asyncio.get_running_loop()
    try:
        async with asyncio.timeout(2):
            results = await loop.getaddrinfo(host, port, family=socket.AF_INET, type=socket.SOCK_DGRAM)
    except (OSError, TimeoutError):
        results = []
    addresses = [addr[0] for _, _, _, _, addr in results if ipaddress.IPv4Address(addr[0]).is_global]
    if not addresses:
        import httpx
        async with httpx.AsyncClient(trust_env=False) as client:
            for url in _PUBLIC_DOH_URLS:
                try:
                    async with asyncio.timeout(2):
                        response = await client.get(url, params={"name": host, "type": "A"})
                        response.raise_for_status()
                        addresses = [item["data"] for item in response.json().get("Answer", [])
                                     if item.get("type") == 1 and ipaddress.IPv4Address(item["data"]).is_global]
                except (httpx.HTTPError, TimeoutError, ValueError):
                    continue
                if addresses:
                    break
    if not addresses:
        raise ValueError("Public TCP STUN IPv4 address unavailable")
    interface = None
    if sys.platform == "darwin":
        process = await asyncio.create_subprocess_exec("/sbin/route", "-n", "get", "default",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            output, _ = await asyncio.wait_for(process.communicate(), 2)
        except BaseException:
            if process.returncode is None:
                process.kill()
                await process.wait()
            raise
        name = next((line.split(":", 1)[1].strip() for line in output.decode().splitlines()
                     if line.strip().startswith("interface:")), "")
        if not name.startswith("en"):
            raise ValueError("Physical IPv4 interface unavailable")
        interface = await asyncio.to_thread(socket.if_nametoindex, name)
    return addresses[0], interface


def probe_secret(pair_key: str, ticket: str) -> bytes:
    return hmac.new(pair_key.encode(), ("workstep-tcp-probe-v1:" + ticket).encode(), hashlib.sha256).digest()


def reusable_socket(interface: int | None = None) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        except OSError:
            pass
    sock.setblocking(False)
    if interface is not None:
        try:
            sock.setsockopt(socket.IPPROTO_IP, 25, interface)  # macOS IP_BOUND_IF
        except BaseException:
            sock.close()
            raise
    return sock


class TcpPunchProbe:
    def __init__(self, key: bytes, *, timeout: float = 15) -> None:
        self.key = key
        self.timeout = timeout
        self.listener: socket.socket | None = None
        self.local: tuple | None = None
        self._sockets: set[socket.socket] = set()
        self._writers: set[asyncio.StreamWriter] = set()
        self.interface: int | None = None
        self.stage = "mapping"
        self.attempts = 0
        self.accepted = 0
        self.authenticated = False
        self.last_error = ""

    async def prepare(self, host: str, port: int) -> dict:
        loop = asyncio.get_running_loop()
        if host == PUBLIC_TCP_STUN["host"] and port == PUBLIC_TCP_STUN["port"]:
            address, self.interface = await public_ipv4_route(host, port)
            target = (address, port)
        else:
            addresses = await loop.getaddrinfo(host, port, family=socket.AF_INET, type=socket.SOCK_STREAM)
            target = addresses[0][4]
        sock = reusable_socket(self.interface)
        self._sockets.add(sock)
        sock.bind(("0.0.0.0", 0))
        tx = secrets.token_bytes(12)
        async with asyncio.timeout(4):
            await loop.sock_connect(sock, target)
            self.local = sock.getsockname()
            reader, writer = await asyncio.open_connection(sock=sock)
            self._sockets.discard(sock)
            self._writers.add(writer)
            writer.write(struct.pack("!HHI", 1, 0, 0x2112A442) + tx)
            await writer.drain()
            header = await reader.readexactly(20)
            typ, size, cookie = struct.unpack("!HHI", header[:8])
            if typ != 0x101 or cookie != 0x2112A442 or header[8:] != tx or size > 4096:
                raise ValueError("Invalid TCP STUN response")
            body = await reader.readexactly(size)
            mapped = parse_tcp_mapping(header + body, tx)
        # Retain the established mapping while the peer is coordinated.
        self.listener = reusable_socket(self.interface)
        self._sockets.add(self.listener)
        self.listener.bind(self.local)
        self.listener.listen(4)
        return mapped

    def _proof(self, value: str) -> str:
        return hmac.new(self.key, value.encode(), hashlib.sha256).hexdigest()

    async def _authenticate(self, sock: socket.socket) -> None:
        reader, writer = await asyncio.open_connection(sock=sock, limit=2048)
        self._sockets.discard(sock)
        self._writers.add(writer)
        try:
            async with asyncio.timeout(2):
                hello = json.loads(await reader.readline())
                if not isinstance(hello, dict):
                    raise ValueError("Invalid TCP peer proof")
                nonce = hello.get("nonce", "")
                if not isinstance(nonce, str) or len(nonce) != 32 or not hmac.compare_digest(str(hello.get("proof", "")), self._proof("client:" + nonce)):
                    raise ValueError("Invalid TCP peer proof")
                challenge = secrets.token_hex(16)
                writer.write((json.dumps({"nonce": challenge, "proof": self._proof("server:" + nonce + ":" + challenge)}) + "\n").encode())
                await writer.drain()
                finish = json.loads(await reader.readline())
                if not isinstance(finish, dict):
                    raise ValueError("Invalid TCP peer confirmation")
                if not hmac.compare_digest(str(finish.get("proof", "")), self._proof("finish:" + challenge)):
                    raise ValueError("Invalid TCP peer confirmation")
                writer.write(b'{"ready":true}\n'); await writer.drain()
                if await reader.readline() != b"workstep-tcp-ping\n":
                    raise ValueError("Invalid TCP probe")
                writer.write(b"workstep-tcp-pong\n"); await writer.drain()
                self.authenticated = True
                self.stage = "complete"
        finally:
            writer.close()
            await writer.wait_closed()
            self._writers.discard(writer)

    async def punch(self, host: str, port: int) -> None:
        loop = asyncio.get_running_loop()
        async def dial():
            pause = 0.15
            while True:
                sock = reusable_socket(self.interface); self._sockets.add(sock)
                try:
                    self.attempts += 1
                    self.stage = "binding"
                    sock.bind(self.local)
                    self.stage = "connecting_peer"
                    # The session deadline bounds a pending SYN. Do not tear down a
                    # half-open connection on a shorter retry timer.
                    await loop.sock_connect(sock, (host, port))
                    self.stage = "peer_verification"
                    await self._authenticate(sock)
                    return
                except (OSError, ValueError, TimeoutError, asyncio.IncompleteReadError) as error:
                    self.last_error = type(error).__name__
                    await asyncio.sleep(pause)
                    pause = min(2, pause * 1.5)
                finally:
                    self._sockets.discard(sock); sock.close()
        async def accept():
            while True:
                sock, _ = await loop.sock_accept(self.listener)
                self.accepted += 1
                self._sockets.add(sock)
                try:
                    await self._authenticate(sock)
                    return
                except (OSError, ValueError, TimeoutError, asyncio.IncompleteReadError):
                    pass
                finally:
                    self._sockets.discard(sock); sock.close()
        tasks = [asyncio.create_task(dial()), asyncio.create_task(accept())]
        try:
            async with asyncio.timeout(self.timeout):
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                await next(iter(done))
        finally:
            for task in tasks: task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self.close()

    async def close(self) -> None:
        for sock in list(self._sockets): sock.close()
        self._sockets.clear()
        for writer in list(self._writers): writer.close()
        self._writers.clear()
