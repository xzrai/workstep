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
