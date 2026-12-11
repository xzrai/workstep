"""Optional TCP diagnostics must not prevent Gateway startup or existing UDP."""
import socket
import struct

import pytest
from fastapi.testclient import TestClient
from gateway.app import create_app
from gateway.config import GatewaySettings


def test_tcp_probe_uses_accessed_public_alias_instead_of_platform_canonical_host(tmp_path):
    app = create_app(GatewaySettings(data_dir=tmp_path / "alias", public_origin="https://canonical.example",
        stun_host="127.0.0.1", stun_port=0, stun_urls=[]))
    with TestClient(app, base_url="https://accessed.example") as client:
        config = client.get("/api/webrtc/config").json()
        assert config["tcp_stun"]["host"] == "accessed.example"
        assert config["stun_urls"] == [f"stun:accessed.example:{config['tcp_stun']['port']}"]


@pytest.mark.parametrize("occupied_transport", ["tcp", "udp"])
def test_occupied_diagnostic_port_keeps_gateway_healthy_after_restart(tmp_path, occupied_transport):
    kind = socket.SOCK_STREAM if occupied_transport == "tcp" else socket.SOCK_DGRAM
    with socket.socket(socket.AF_INET, kind) as occupied:
        occupied.bind(("127.0.0.1", 0))
        if occupied_transport == "tcp":
            occupied.listen()
        port = occupied.getsockname()[1]
        workspace = tmp_path / "workspace-web"
        bootstrap = workspace / "rtc-bootstrap"
        bootstrap.mkdir(parents=True)
        (bootstrap / "index.html").write_text("<html>Startup check</html>", encoding="utf-8")
        for _round in range(2):
            settings = GatewaySettings(data_dir=tmp_path / "gateway", stun_host="127.0.0.1", stun_port=port, stun_urls=[],
                workspace_web_dist=workspace)
            app = create_app(settings)
            with TestClient(app, base_url="http://127.0.0.1") as client:
                assert client.get("/api/health").status_code == 200
                config = client.get("/api/webrtc/config").json()
                assert config["tcp_stun"] is None
                page = client.get("/p2p/startup-check/?direct_test=1")
                assert page.status_code == 200
                assert "Startup check" in page.text
                if occupied_transport == "tcp":
                    assert config["stun_urls"] == [f"stun:127.0.0.1:{port}"]
                    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                        probe.settimeout(1)
                        nonce = b"startupcheck"
                        probe.sendto(struct.pack("!HHI", 1, 0, 0x2112A442) + nonce, ("127.0.0.1", port))
                        response, _ = probe.recvfrom(1500)
                        assert response[8:20] == nonce
                else:
                    assert config["stun_urls"] == []
            assert app.state.ready is False
