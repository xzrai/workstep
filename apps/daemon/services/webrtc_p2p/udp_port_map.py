"""Bounded async local-gateway UDP port mapping (PCP / NAT-PMP / UPnP IGD) for probe experiments."""
from __future__ import annotations

import asyncio
import re
import secrets
import socket
import struct
import sys
from dataclasses import dataclass
from ipaddress import IPv4Address
from urllib.parse import urljoin, urlsplit
from xml.etree.ElementTree import ParseError

from workstep_gateway_protocol.xml_input import parse_protocol_xml

DEFAULT_PMP_PORT = 5351
SSDP_ADDR = ("239.255.255.250", 1900)
UPNP_SERVICE_TYPES = (
    "urn:schemas-upnp-org:service:WANIPConnection:2",
    "urn:schemas-upnp-org:service:WANIPConnection:1",
    "urn:schemas-upnp-org:service:WANPPPConnection:1",
)
_IPV4_MAPPED_PREFIX = b"\x00" * 10 + b"\xff\xff"


@dataclass
class PortMappingLease:
    protocol: str
    external_host: str
    external_port: int
    internal_port: int
    gateway: str
    local_ip: str = ""
    interface: int | None = None
    nonce: bytes = b""
    control_url: str = ""
    service_type: str = ""
    lease_seconds: int = 600


class _UdpInbox(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.packets: asyncio.Queue[tuple[bytes, tuple[str, int]]] = asyncio.Queue(maxsize=32)

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if len(data) <= 8192 and not self.packets.full():
            self.packets.put_nowait((data, addr))


def _is_global_ipv4(value: str) -> bool:
    try:
        return IPv4Address(value).is_global
    except ValueError:
        return False


def _is_private_ipv4(value: str) -> bool:
    try:
        ip = IPv4Address(value)
        return ip.is_private and not ip.is_loopback and not ip.is_unspecified
    except ValueError:
        return False


async def default_ipv4_gateway() -> tuple[str, str, int | None] | None:
    """Discover (gateway_ip, local_ip, ifindex) on macOS physical en* without blocking."""
    if sys.platform != "darwin":
        return None
    proc = await asyncio.create_subprocess_exec(
        "/sbin/route", "-n", "get", "default",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        output, _ = await asyncio.wait_for(proc.communicate(), timeout=1.0)
    except BaseException:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        return None
    gateway = ""
    iface = ""
    for raw in output.decode(errors="ignore").splitlines():
        line = raw.strip()
        if line.startswith("gateway:"):
            gateway = line.split(":", 1)[1].strip()
        elif line.startswith("interface:"):
            iface = line.split(":", 1)[1].strip()
    if not iface.startswith("en") or not _is_private_ipv4(gateway):
        return None
    ifindex = await asyncio.to_thread(socket.if_nametoindex, iface)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setblocking(False)
        sock.setsockopt(socket.IPPROTO_IP, 25, ifindex)  # macOS IP_BOUND_IF
        sock.connect((gateway, DEFAULT_PMP_PORT))
        local_ip = sock.getsockname()[0]
    except OSError:
        return None
    finally:
        sock.close()
    return (gateway, local_ip, ifindex)


async def _open_udp(local_ip: str = "0.0.0.0", interface: int | None = None) -> tuple[asyncio.DatagramTransport, _UdpInbox]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setblocking(False)
        if interface is not None and sys.platform == "darwin":
            sock.setsockopt(socket.IPPROTO_IP, 25, interface)
        sock.bind((local_ip, 0))
        inbox = _UdpInbox()
        transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(lambda: inbox, sock=sock)
        return transport, inbox
    except BaseException:
        sock.close()
        raise


def _pcp_map_request(local_ip: str, internal_port: int, external_port: int, lifetime: int, nonce: bytes) -> bytes:
    header = struct.pack("!BBHI", 2, 1, 0, lifetime) + _IPV4_MAPPED_PREFIX + IPv4Address(local_ip).packed
    body = struct.pack("!12sB3sHH", nonce, 17, b"\x00\x00\x00", internal_port, external_port) + _IPV4_MAPPED_PREFIX + bytes(4)
    return header + body


def _parse_pcp_map_response(data: bytes, nonce: bytes, internal_port: int) -> tuple[str, int, int] | None:
    if len(data) < 60 or data[0] != 2 or data[1] != 0x81 or data[3] != 0:
        return None
    if data[24:36] != nonce or data[36] != 17:
        return None
    granted_lifetime = struct.unpack("!I", data[4:8])[0]
    resp_internal, assigned_port = struct.unpack("!HH", data[40:44])
    if resp_internal != internal_port or not 1 <= assigned_port <= 65535:
        return None
    ext_raw = data[44:60]
    if not ext_raw.startswith(_IPV4_MAPPED_PREFIX):
        return None
    return str(IPv4Address(ext_raw[12:16])), assigned_port, granted_lifetime


async def _try_pcp(
    internal_port: int,
    expected_external_host: str,
    gateway: str,
    local_ip: str,
    interface: int | None,
    *,
    pmp_port: int,
    timeout: float,
    lease_seconds: int,
    nonce: bytes | None = None,
    requested_external_port: int | None = None,
) -> PortMappingLease | None:
    nonce = nonce or secrets.token_bytes(12)
    ext_req = requested_external_port if requested_external_port is not None else internal_port
    request = _pcp_map_request(local_ip, internal_port, ext_req, lease_seconds, nonce)
    transport, inbox = await _open_udp(local_ip, interface)
    try:
        target = (gateway, pmp_port)
        transport.sendto(request, target)
        async with asyncio.timeout(timeout):
            while True:
                data, source = await inbox.packets.get()
                if source != target:
                    continue
                parsed = _parse_pcp_map_response(data, nonce, internal_port)
                if parsed is None:
                    return None
                ext_host, ext_port, granted_lifetime = parsed
                if ext_host != expected_external_host:
                    # Reject double-NAT / mismatched WAN IP and release the temporary mapping.
                    transport.sendto(_pcp_map_request(local_ip, internal_port, 0, 0, nonce), target)
                    return None
                effective_lease = max(30, granted_lifetime) if granted_lifetime > 0 else lease_seconds
                return PortMappingLease(
                    protocol="pcp",
                    external_host=ext_host,
                    external_port=ext_port,
                    internal_port=internal_port,
                    gateway=gateway,
                    local_ip=local_ip,
                    interface=interface,
                    nonce=nonce,
                    lease_seconds=effective_lease,
                )
    except (TimeoutError, OSError):
        return None
    finally:
        transport.close()


async def _try_nat_pmp(
    internal_port: int,
    expected_external_host: str,
    gateway: str,
    local_ip: str,
    interface: int | None,
    *,
    pmp_port: int,
    timeout: float,
    lease_seconds: int,
    requested_external_port: int | None = None,
) -> PortMappingLease | None:
    transport, inbox = await _open_udp(local_ip, interface)
    try:
        target = (gateway, pmp_port)
        # RFC 6886 §3.2: verify router WAN IP matches STUN before requesting a mapping.
        transport.sendto(struct.pack("!BB", 0, 0), target)
        async with asyncio.timeout(timeout):
            while True:
                data, source = await inbox.packets.get()
                if source != target:
                    continue
                if len(data) != 12 or data[0] != 0 or data[1] != 128:
                    return None
                result_code = struct.unpack("!H", data[2:4])[0]
                if result_code != 0:
                    return None
                ext_host = str(IPv4Address(data[8:12]))
                if ext_host != expected_external_host:
                    return None
                break
            # RFC 6886 §3.3: request UDP port mapping (opcode 1).
            ext_req = requested_external_port if requested_external_port is not None else internal_port
            transport.sendto(struct.pack("!BBHHHI", 0, 1, 0, internal_port, ext_req, lease_seconds), target)
            while True:
                data, source = await inbox.packets.get()
                if source != target:
                    continue
                if len(data) != 16 or data[0] != 0 or data[1] != 129:
                    return None
                result_code, _epoch, resp_int, ext_port, granted_life = struct.unpack("!HIHHI", data[2:16])
                if result_code != 0 or resp_int != internal_port or not 1 <= ext_port <= 65535:
                    return None
                effective_lease = max(30, granted_life) if granted_life > 0 else lease_seconds
                return PortMappingLease(
                    protocol="nat-pmp",
                    external_host=ext_host,
                    external_port=ext_port,
                    internal_port=internal_port,
                    gateway=gateway,
                    local_ip=local_ip,
                    interface=interface,
                    lease_seconds=effective_lease,
                )
    except (TimeoutError, OSError):
        return None
    finally:
        transport.close()


def _safe_lan_url(url: str) -> str | None:
    parsed = urlsplit(url.strip())
    if parsed.scheme != "http" or not parsed.hostname:
        return None
    try:
        host_ip = IPv4Address(parsed.hostname)
    except ValueError:
        return None
    if not (host_ip.is_private or host_ip.is_loopback) or host_ip.is_unspecified:
        return None
    return url.strip()


def _extract_upnp_control(xml_text: str, base_url: str) -> tuple[str, str] | None:
    try:
        root = parse_protocol_xml(xml_text)
    except ParseError:
        return None
    found: dict[str, str] = {}
    for elem in root.iter():
        if elem.tag.endswith("service"):
            stype = ""
            ctrl = ""
            for child in elem:
                if child.tag.endswith("serviceType") and child.text:
                    stype = child.text.strip()
                elif child.tag.endswith("controlURL") and child.text:
                    ctrl = child.text.strip()
            if stype in UPNP_SERVICE_TYPES and ctrl:
                resolved = _safe_lan_url(urljoin(base_url, ctrl))
                if resolved is not None:
                    found[stype] = resolved
    for preferred in UPNP_SERVICE_TYPES:
        if preferred in found:
            return preferred, found[preferred]
    return None


async def _soap_call(client, control_url: str, service_type: str, action: str, args: dict[str, str | int]) -> str | None:
    inner = "".join(f"<{k}>{v}</{k}>" for k, v in args.items())
    body = (
        '<?xml version="1.0"?>'
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
        's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
        f'<s:Body><u:{action} xmlns:u="{service_type}">{inner}</u:{action}></s:Body></s:Envelope>'
    )
    resp = await client.post(
        control_url,
        content=body.encode("utf-8"),
        headers={
            "Content-Type": 'text/xml; charset="utf-8"',
            "SOAPAction": f'"{service_type}#{action}"',
        },
    )
    if resp.status_code != 200 or len(resp.content) > 65536:
        return None
    return resp.text


async def _try_upnp_igd(
    internal_port: int,
    expected_external_host: str,
    gateway: str,
    local_ip: str,
    interface: int | None,
    *,
    ssdp_addr: tuple[str, int] = SSDP_ADDR,
    timeout: float,
    lease_seconds: int,
) -> PortMappingLease | None:
    import httpx

    transport, inbox = await _open_udp(local_ip, interface)
    locations: list[str] = []
    try:
        for st in (
            "urn:schemas-upnp-org:device:InternetGatewayDevice:1",
            "urn:schemas-upnp-org:device:InternetGatewayDevice:2",
        ):
            msearch = (
                f"M-SEARCH * HTTP/1.1\r\n"
                f"HOST: {ssdp_addr[0]}:{ssdp_addr[1]}\r\n"
                f'MAN: "ssdp:discover"\r\n'
                f"MX: 1\r\n"
                f"ST: {st}\r\n\r\n"
            ).encode("ascii")
            transport.sendto(msearch, ssdp_addr)
        try:
            async with asyncio.timeout(min(0.45, timeout * 0.5)):
                while len(locations) < 4:
                    data, _ = await inbox.packets.get()
                    match = re.search(rb"(?im)^LOCATION:\s*(\S+)\s*$", data)
                    if match:
                        safe = _safe_lan_url(match.group(1).decode("ascii", errors="ignore"))
                        if safe and safe not in locations:
                            locations.append(safe)
        except TimeoutError:
            pass
    except OSError:
        return None
    finally:
        transport.close()

    if not locations:
        return None

    try:
        async with asyncio.timeout(timeout):
            async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
                for location in locations:
                    try:
                        desc = await client.get(location)
                    except httpx.HTTPError:
                        continue
                    if desc.status_code != 200 or len(desc.content) > 131072:
                        continue
                    control = _extract_upnp_control(desc.text, location)
                    if control is None:
                        continue
                    service_type, control_url = control
                    ext_xml = await _soap_call(client, control_url, service_type, "GetExternalIPAddress", {})
                    if not ext_xml:
                        continue
                    ext_match = re.search(r"<NewExternalIPAddress>\s*([0-9.]+)\s*</NewExternalIPAddress>", ext_xml)
                    if not ext_match or ext_match.group(1) != expected_external_host:
                        continue
                    mapped_xml = await _soap_call(
                        client,
                        control_url,
                        service_type,
                        "AddPortMapping",
                        {
                            "NewRemoteHost": "",
                            "NewExternalPort": internal_port,
                            "NewProtocol": "UDP",
                            "NewInternalPort": internal_port,
                            "NewInternalClient": local_ip,
                            "NewEnabled": 1,
                            "NewPortMappingDescription": "WorkStepUDPProbe",
                            "NewLeaseDuration": lease_seconds,
                        },
                    )
                    if mapped_xml is not None:
                        return PortMappingLease(
                            protocol="upnp",
                            external_host=expected_external_host,
                            external_port=internal_port,
                            internal_port=internal_port,
                            gateway=gateway,
                            local_ip=local_ip,
                            interface=interface,
                            control_url=control_url,
                            service_type=service_type,
                            lease_seconds=lease_seconds,
                        )
    except (TimeoutError, OSError, httpx.HTTPError):
        return None
    return None


async def try_map_udp_port(
    internal_port: int,
    *,
    expected_external_host: str,
    gateway_info: tuple[str, str, int | None] | None = None,
    pmp_port: int = DEFAULT_PMP_PORT,
    ssdp_addr: tuple[str, int] = SSDP_ADDR,
    enable_upnp: bool = True,
    timeout: float = 1.0,
    lease_seconds: int = 600,
) -> PortMappingLease | None:
    """Try PCP, NAT-PMP, then UPnP IGD; accept only a single-NAT mapping matching STUN public IP."""
    if not 1 <= internal_port <= 65535 or not _is_global_ipv4(expected_external_host):
        return None
    if gateway_info is None:
        gateway_info = await default_ipv4_gateway()
    if gateway_info is None:
        return None
    gateway, local_ip, interface = gateway_info
    step_timeout = max(0.1, timeout * 0.45)

    # 1. PCP (RFC 6887)
    lease = await _try_pcp(
        internal_port,
        expected_external_host,
        gateway,
        local_ip,
        interface,
        pmp_port=pmp_port,
        timeout=step_timeout,
        lease_seconds=lease_seconds,
    )
    if lease is not None:
        return lease

    # 2. NAT-PMP (RFC 6886)
    lease = await _try_nat_pmp(
        internal_port,
        expected_external_host,
        gateway,
        local_ip,
        interface,
        pmp_port=pmp_port,
        timeout=step_timeout,
        lease_seconds=lease_seconds,
    )
    if lease is not None:
        return lease

    # 3. UPnP IGD
    if enable_upnp:
        return await _try_upnp_igd(
            internal_port,
            expected_external_host,
            gateway,
            local_ip,
            interface,
            ssdp_addr=ssdp_addr,
            timeout=timeout,
            lease_seconds=lease_seconds,
        )
    return None


async def renew_udp_port_mapping(
    lease: PortMappingLease,
    *,
    pmp_port: int = DEFAULT_PMP_PORT,
    timeout: float = 1.0,
) -> PortMappingLease | None:
    """Best-effort renewal of an active PCP, NAT-PMP, or UPnP UDP port mapping."""
    try:
        if lease.protocol == "pcp":
            return await _try_pcp(
                lease.internal_port,
                lease.external_host,
                lease.gateway,
                lease.local_ip or "0.0.0.0",
                lease.interface,
                pmp_port=pmp_port,
                timeout=timeout,
                lease_seconds=max(60, lease.lease_seconds),
                nonce=lease.nonce or None,
                requested_external_port=lease.external_port,
            )
        if lease.protocol == "nat-pmp":
            return await _try_nat_pmp(
                lease.internal_port,
                lease.external_host,
                lease.gateway,
                lease.local_ip or "0.0.0.0",
                lease.interface,
                pmp_port=pmp_port,
                timeout=timeout,
                lease_seconds=max(60, lease.lease_seconds),
                requested_external_port=lease.external_port,
            )
        if lease.protocol == "upnp" and lease.control_url and lease.service_type:
            import httpx

            async with asyncio.timeout(timeout):
                async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
                    mapped_xml = await _soap_call(
                        client,
                        lease.control_url,
                        lease.service_type,
                        "AddPortMapping",
                        {
                            "NewRemoteHost": "",
                            "NewExternalPort": lease.external_port,
                            "NewProtocol": "UDP",
                            "NewInternalPort": lease.internal_port,
                            "NewInternalClient": lease.local_ip,
                            "NewEnabled": 1,
                            "NewPortMappingDescription": "WorkStepUDPProbe",
                            "NewLeaseDuration": max(60, lease.lease_seconds),
                        },
                    )
                    if mapped_xml is not None:
                        return lease
    except Exception:
        pass
    return None


async def run_port_mapping_renewal_loop(
    *,
    get_lease,
    set_lease,
    stop_event: asyncio.Event,
    renew_fn=renew_udp_port_mapping,
    min_interval: float = 15.0,
    interval_scale: float = 0.5,
) -> None:
    """Periodically renew a router UDP port mapping at half-life until stop_event is set."""
    while not stop_event.is_set():
        lease = get_lease()
        if lease is None:
            return
        delay = max(min_interval, float(lease.lease_seconds) * interval_scale)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=delay)
            return
        except TimeoutError:
            pass
        if stop_event.is_set():
            return
        current = get_lease()
        if current is None:
            return
        renewed = await renew_fn(current)
        if renewed is not None and not stop_event.is_set():
            set_lease(renewed)


async def release_udp_port_mapping(
    lease: PortMappingLease,
    *,
    pmp_port: int = DEFAULT_PMP_PORT,
    timeout: float = 0.5,
) -> None:
    """Best-effort cleanup of a temporary port mapping lease."""
    try:
        if lease.protocol == "pcp":
            transport, _ = await _open_udp(lease.local_ip or "0.0.0.0", lease.interface)
            try:
                transport.sendto(
                    _pcp_map_request(lease.local_ip or "0.0.0.0", lease.internal_port, 0, 0, lease.nonce),
                    (lease.gateway, pmp_port),
                )
            finally:
                transport.close()
        elif lease.protocol == "nat-pmp":
            transport, _ = await _open_udp(lease.local_ip or "0.0.0.0", lease.interface)
            try:
                transport.sendto(
                    struct.pack("!BBHHHI", 0, 1, 0, lease.internal_port, 0, 0),
                    (lease.gateway, pmp_port),
                )
            finally:
                transport.close()
        elif lease.protocol == "upnp" and lease.control_url and lease.service_type:
            import httpx

            async with asyncio.timeout(timeout):
                async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
                    await _soap_call(
                        client,
                        lease.control_url,
                        lease.service_type,
                        "DeletePortMapping",
                        {
                            "NewRemoteHost": "",
                            "NewExternalPort": lease.external_port,
                            "NewProtocol": "UDP",
                        },
                    )
    except Exception:
        pass
