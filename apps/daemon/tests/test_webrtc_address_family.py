"""Address-family experiments must never silently use a different path."""
import pytest
from services.webrtc_p2p.peer import WebRtcPeerSession, verify_direct_candidate_pair
from types import SimpleNamespace


def test_selected_pair_must_match_requested_family():
    def candidate(host):
        return SimpleNamespace(type="host", host=host, port=1234)
    pair = SimpleNamespace(local_candidate=candidate("2001:db8::1"), remote_candidate=candidate("2001:db8::2"))
    assert verify_direct_candidate_pair(pair, address_family="ipv6")["address_family"] == "ipv6"
    with pytest.raises(ValueError, match="family"):
        verify_direct_candidate_pair(pair, address_family="ipv4")
    pair.remote_candidate = candidate("192.0.2.1")
    with pytest.raises(ValueError, match="family"):
        verify_direct_candidate_pair(pair, address_family="ipv6")


@pytest.mark.asyncio
async def test_family_controls_actual_ice_sockets(monkeypatch):
    import services.webrtc_p2p.peer as module
    from services.webrtc_p2p.dtls import generate_ephemeral_certificate
    from services.webrtc_p2p.sdp import build_datachannel_answer_sdp, DataChannelOffer
    captured = []
    class Ice:
        local_username = "test"
        local_password = "password"
        local_candidates = []
        def __init__(self, **kwargs): captured.append(kwargs)
        async def gather_candidates(self): pass
        async def close(self): pass
    monkeypatch.setattr(module.aioice, "Connection", Ice)
    async def idle(*_args): pass
    monkeypatch.setattr(WebRtcPeerSession, "_run_transport", idle)
    cert = generate_ephemeral_certificate()
    offer = DataChannelOffer("0", "ufrag", "password", cert.fingerprint, "actpass", 5000, 262144, ())
    sdp = build_datachannel_answer_sdp(offer=offer, local_ufrag="ufrag", local_pwd="password", local_fingerprint=cert.fingerprint, local_candidates=[])
    for family in ("ipv4", "ipv6"):
        peer = WebRtcPeerSession(session_id="test", device_id="device", expected_ticket="ticket", verify_pair_key=idle, stun_urls=[], asgi_app=None, send_signal=idle, address_family=family)
        try:
            await peer.accept_offer(sdp, trickle_answer=True)
            assert captured[-1]["use_ipv4"] is (family == "ipv4")
            assert captured[-1]["use_ipv6"] is (family == "ipv6")
            assert captured[-1]["turn_server"] is None
        finally:
            await peer.close()


@pytest.mark.asyncio
async def test_real_ipv6_ice_sockets_exchange_data_without_ipv4(monkeypatch):
    import asyncio
    import aioice
    import aioice.ice
    monkeypatch.setattr(aioice.ice, "get_host_addresses", lambda use_ipv4, use_ipv6: ["::1"] if use_ipv6 else [])
    a = aioice.Connection(ice_controlling=True, use_ipv4=False, use_ipv6=True)
    b = aioice.Connection(ice_controlling=False, use_ipv4=False, use_ipv6=True)
    try:
        await asyncio.gather(a.gather_candidates(), b.gather_candidates())
        assert a.local_candidates and b.local_candidates
        for local, remote in ((a, b), (b, a)):
            local.remote_username = remote.local_username
            local.remote_password = remote.local_password
            for candidate in remote.local_candidates:
                assert candidate.host == "::1"
                await local.add_remote_candidate(candidate)
            await local.add_remote_candidate(None)
        await asyncio.wait_for(asyncio.gather(a.connect(), b.connect()), 3)
        from services.webrtc_p2p.peer import ice_traffic
        for connection in (a, b):
            traffic = ice_traffic(connection)
            assert traffic["requestsSent"] > 0
            assert traffic["responsesReceived"] > 0
            assert traffic["requestsReceived"] > 0
            assert traffic["responsesSent"] > 0
            assert len(traffic) == 4
        await a.send(b"ipv6 probe")
        assert await asyncio.wait_for(b.recv(), 1) == b"ipv6 probe"
        await b.send(b"ipv6 reply")
        assert await asyncio.wait_for(a.recv(), 1) == b"ipv6 reply"
    finally:
        await asyncio.gather(a.close(), b.close())


@pytest.mark.asyncio
async def test_ipv6_mode_skips_ipv4_stun_and_ends_candidates_immediately(monkeypatch):
    import asyncio
    import services.webrtc_p2p.peer as module
    from services.webrtc_p2p.dtls import generate_ephemeral_certificate
    from services.webrtc_p2p.sdp import DataChannelOffer, build_datachannel_answer_sdp

    stun_called = 0

    async def fail_if_stun_called(*_args, **_kwargs):
        nonlocal stun_called
        stun_called += 1
        raise AssertionError("IPv6 mode must not probe IPv4 STUN servers")

    class FakeIce:
        local_username = "u"
        local_password = "p"
        local_candidates = []
        _protocols = []
        _remote_candidates_end = False

        def __init__(self, **_kwargs):
            self.remote_added = []

        async def gather_candidates(self):
            pass

        async def add_remote_candidate(self, cand):
            self.remote_added.append(cand)
            if cand is None:
                self._remote_candidates_end = True

        async def close(self):
            pass

    monkeypatch.setattr(module, "select_reachable_stun_server", fail_if_stun_called)
    monkeypatch.setattr(module.aioice, "Connection", FakeIce)
    async def idle(*_args):
        pass
    monkeypatch.setattr(WebRtcPeerSession, "_run_transport", idle)

    cert = generate_ephemeral_certificate()
    offer = DataChannelOffer("0", "ufrag", "password", cert.fingerprint, "actpass", 5000, 262144, ())
    sdp = build_datachannel_answer_sdp(
        offer=offer, local_ufrag="ufrag", local_pwd="password",
        local_fingerprint=cert.fingerprint, local_candidates=[],
    )
    peer = WebRtcPeerSession(
        session_id="v6-fast",
        device_id="dev",
        expected_ticket="ticket",
        verify_pair_key=idle,
        stun_urls=["stun:stun.cloudflare.com:3478"],
        asgi_app=None,
        send_signal=idle,
        address_family="ipv6",
    )
    try:
        answer = await peer.accept_offer(sdp, trickle_answer=True)
        assert "a=end-of-candidates" in answer
        assert peer._local_trickle_done is True
        peer.start_trickle_answer()
        await asyncio.sleep(0.02)
        assert stun_called == 0
    finally:
        await peer.close()


@pytest.mark.asyncio
async def test_trickled_mdns_candidate_does_not_block_ipv6_candidates(monkeypatch):
    import asyncio
    import time
    import services.webrtc_p2p.peer as module
    from services.webrtc_p2p.dtls import generate_ephemeral_certificate
    from services.webrtc_p2p.sdp import DataChannelOffer, build_datachannel_answer_sdp

    class SlowMdnsIce:
        local_username = "u"
        local_password = "p"
        local_candidates = []
        _protocols = []
        _remote_candidates_end = False

        def __init__(self, **_kwargs):
            self.received_hosts = []
            self.mdns_started = asyncio.Event()

        async def gather_candidates(self):
            pass

        async def add_remote_candidate(self, cand):
            if cand is None:
                self._remote_candidates_end = True
                self.received_hosts.append(None)
                return
            if cand.host.endswith(".local"):
                self.mdns_started.set()
                await asyncio.sleep(1.0)
            self.received_hosts.append(cand.host)

        async def close(self):
            pass

    monkeypatch.setattr(module.aioice, "Connection", SlowMdnsIce)
    async def idle(*_args):
        pass
    monkeypatch.setattr(WebRtcPeerSession, "_run_transport", idle)

    cert = generate_ephemeral_certificate()
    offer = DataChannelOffer("0", "ufrag", "password", cert.fingerprint, "actpass", 5000, 262144, ())
    sdp = build_datachannel_answer_sdp(
        offer=offer, local_ufrag="ufrag", local_pwd="password",
        local_fingerprint=cert.fingerprint, local_candidates=[],
    )

    # 1. In ipv6 mode, .local mDNS candidates are skipped immediately (aioice mDNS only resolves IPv4 A records).
    v6_peer = WebRtcPeerSession(
        session_id="v6-mdns", device_id="dev", expected_ticket="ticket",
        verify_pair_key=idle, stun_urls=[], asgi_app=None, send_signal=idle, address_family="ipv6",
    )
    # 2. In auto mode, .local mDNS resolution must run asynchronously so subsequent IPv6 candidates arrive immediately.
    auto_peer = WebRtcPeerSession(
        session_id="auto-mdns", device_id="dev", expected_ticket="ticket",
        verify_pair_key=idle, stun_urls=[], asgi_app=None, send_signal=idle, address_family="auto",
    )
    try:
        await v6_peer.accept_offer(sdp, trickle_answer=True)
        t0 = time.monotonic()
        await v6_peer.add_remote_candidate("candidate:1 1 udp 1000 abcdef12-1234.local 50000 typ host")
        await v6_peer.add_remote_candidate("candidate:2 1 udp 1000 240e:3bc:50::1 50001 typ host")
        assert time.monotonic() - t0 < 0.1
        assert v6_peer.ice.received_hosts == ["240e:3bc:50::1"]
        assert not v6_peer.ice.mdns_started.is_set()

        await auto_peer.accept_offer(sdp, trickle_answer=True)
        t1 = time.monotonic()
        await auto_peer.add_remote_candidate("candidate:1 1 udp 1000 abcdef12-1234.local 50000 typ host")
        await auto_peer.add_remote_candidate("candidate:2 1 udp 1000 240e:3bc:50::2 50001 typ host")
        assert time.monotonic() - t1 < 0.1, "trickled .local candidate must not block signaling loop"
        assert "240e:3bc:50::2" in auto_peer.ice.received_hosts
    finally:
        await v6_peer.close()
        await auto_peer.close()


def test_configure_physical_ice_sockets_drops_deprecated_ipv6_when_active_exists():
    from services.webrtc_p2p.peer import _configure_physical_ice_sockets, _parse_darwin_deprecated_ipv6

    ifconfig_sample = """\
en7: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tinet6 fe80::1808:f96a:4188:9678%en7 prefixlen 64 secured scopeid 0x1a
\tinet6 240e:3bc:50:2e70:1839:2292:69c5:61c1 prefixlen 64 autoconf secured
\tinet6 240e:3bc:50:2e70:9890:a44e:5a5c:d949 prefixlen 64 deprecated autoconf temporary
\tinet6 240e:3bc:50:2e70:bdfc:efd6:c38c:5906 prefixlen 64 deprecated autoconf temporary
en8: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tinet6 240e:3bc:50:9999::1 prefixlen 64 deprecated autoconf temporary
"""
    # en7 has an active global IPv6 -> its two deprecated addresses are droppable.
    # en8 ONLY has a deprecated address -> must NOT drop en8's only address.
    droppable = _parse_darwin_deprecated_ipv6(ifconfig_sample)
    assert droppable == {
        "240e:3bc:50:2e70:9890:a44e:5a5c:d949",
        "240e:3bc:50:2e70:bdfc:efd6:c38c:5906",
    }

    closed_hosts = []

    def make_proto(host):
        class _Transport:
            def close(self):
                closed_hosts.append(host)

            def get_extra_info(self, _name):
                return None

        return SimpleNamespace(local_candidate=SimpleNamespace(host=host), transport=_Transport())

    ice = SimpleNamespace(
        _protocols=[
            make_proto("240e:3bc:50:2e70:1839:2292:69c5:61c1"),
            make_proto("240e:3bc:50:2e70:9890:a44e:5a5c:d949"),
            make_proto("240e:3bc:50:9999::1"),
        ],
        _local_candidates=[
            SimpleNamespace(host="240e:3bc:50:2e70:1839:2292:69c5:61c1"),
            SimpleNamespace(host="240e:3bc:50:2e70:9890:a44e:5a5c:d949"),
            SimpleNamespace(host="240e:3bc:50:9999::1"),
        ],
    )
    _configure_physical_ice_sockets(
        ice,
        ip_to_iface={
            "240e:3bc:50:2e70:1839:2292:69c5:61c1": "en7",
            "240e:3bc:50:2e70:9890:a44e:5a5c:d949": "en7",
            "240e:3bc:50:9999::1": "en8",
        },
        deprecated_ipv6=droppable,
        platform="darwin",
    )
    assert [c.host for c in ice._local_candidates] == [
        "240e:3bc:50:2e70:1839:2292:69c5:61c1",
        "240e:3bc:50:9999::1",
    ]
    assert closed_hosts == ["240e:3bc:50:2e70:9890:a44e:5a5c:d949"]
