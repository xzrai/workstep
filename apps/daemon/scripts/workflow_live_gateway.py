"""Real isolated Gateway, PKCE device onboarding, signed control/data tunnel and project grants."""
import asyncio
import base64
import hashlib
import json
from pathlib import Path
import secrets
import socket
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from scripts.workflow_live_edges import simple, reply
from scripts.workflow_live_matrix import COVERAGE


async def gateway_workflow(suite, *, direct=False):
    import httpx
    import main
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from services.gateway_client.service import GatewayClientService
    from services.gateway_client.control import GatewayControlClient
    from services.gateway_client.identity import ManagedAuthorizationVerifier

    root = Path(__file__).resolve().parents[3]
    gateway_dir = root / "apps/gateway"
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    origin = f"http://127.0.0.1:{port}"
    data = suite.output / ("gateway-webrtc" if direct else "gateway-http")
    await asyncio.to_thread(data.mkdir, parents=True, exist_ok=True)
    log = await asyncio.to_thread((data / "server.log").open, "wb")
    process = await asyncio.create_subprocess_exec("uv", "run", "--no-sync", "--directory", str(gateway_dir),
        "python", str(Path(__file__).with_name("workflow_live_gateway_server.py")), "--data", str(data), "--port", str(port),
        stdout=log, stderr=log)
    previous = main.gateway_client
    gateway = GatewayClientService()
    p2p = None
    old_p2p = main.app.state.webrtc_client
    old_scope = main.app.state.webrtc_scope_token
    task, _, token = await simple(suite, review={"mode": "manual"})
    transcript = []
    try:
        async with httpx.AsyncClient(base_url=origin, trust_env=False, timeout=20) as owner:
            async def request(client, method, path, *, expected=200, **kwargs):
                response = await client.request(method, path, **kwargs)
                transcript.append({"method": method, "path": path, "status": response.status_code})
                assert response.status_code == expected, f"Gateway {method} {path}: HTTP {response.status_code}, expected {expected}"
                return response

            for _ in range(150):
                if process.returncode is not None:
                    raise AssertionError(f"Isolated Gateway exited; see {data.name}/server.log")
                try:
                    if (await owner.get("/api/health")).status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                await asyncio.sleep(0.1)
            else:
                raise TimeoutError("Isolated Gateway did not become healthy")
            password = "Acceptance!" + secrets.token_hex(16)
            setup = (await request(owner, "POST", "/api/platform/setup", expected=201, json={
                "username": "owner", "display_name": "AcceptanceOwner", "password": password,
                "recovery_username": "recovery", "recovery_password": "Recovery!" + secrets.token_hex(16),
                "registration_mode": "open"})).json()
            csrf = {"X-CSRF-Token": setup["csrf_token"]}
            await request(owner, "POST", "/api/auth/step-up", headers=csrf, json={"password": password})
            key = Ed25519PrivateKey.generate()
            public = key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()

            async def redeem():
                verifier = secrets.token_urlsafe(48)
                challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
                state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
                authorization = (await request(owner, "POST", "/api/desktop/authorize", headers=csrf, json={
                    "state": state, "nonce": nonce, "code_challenge": challenge,
                    "app_instance_id": "workflow-acceptance-instance", "gateway_id": "workflow-acceptance-gateway"})).json()
                code = parse_qs(urlsplit(authorization["callback_url"]).query)["code"][0]
                return (await request(owner, "POST", "/api/desktop/token", json={"code": code, "state": state, "nonce": nonce,
                    "code_verifier": verifier, "app_instance_id": "workflow-acceptance-instance", "gateway_id": "workflow-acceptance-gateway",
                    "device_public_key": public, "device_name": "AcceptanceDevice", "version": "1.0.0"})).json()

            pending = await redeem()
            device = pending["device"]["id"]
            await request(owner, "POST", f"/api/admin/devices/{device}/approve", headers=csrf, expected=204)
            active = await redeem()
            authorization = active["device_authorization"]
            gateway_key = (await request(owner, "GET", "/api/platform/gateway-key")).json()
            gateway.managed_config = SimpleNamespace(gateway_id="workflow-acceptance-gateway", gateway_origin=origin,
                gateway_public_key_fingerprint=gateway_key["fingerprint"])
            b64 = lambda value: base64.urlsafe_b64encode(value).rstrip(b"=").decode()
            verifier = ManagedAuthorizationVerifier("workflow-acceptance-gateway", origin, gateway_key["fingerprint"])
            actor = await verifier.verify(authorization, b64(key.sign(authorization.encode())))
            gateway.current_actor, gateway.current_user_id, gateway.device_id = actor, actor.user_id, device
            main.gateway_client = gateway
            control_key = Ed25519PrivateKey.generate()
            control_public = control_key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
            control_private = control_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
            fingerprint = hashlib.sha256(control_key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).hexdigest()
            delegation = b64(key.sign(f"workstep-control-delegate-v1:{authorization}:{fingerprint}".encode()))
            control = GatewayControlClient(origin, gateway_id="workflow-acceptance-gateway", public_key_fingerprint=gateway_key["fingerprint"],
                user_id=actor.user_id, policy_cache=gateway.policy_cache, asgi_app=main.app, heartbeat_seconds=1)
            gateway.control_client = control
            control.start(authorization, device, control_private, control_public, delegation)
            deadline = time.monotonic() + 20
            while not control.online and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
            assert control.online, "real signed Gateway control connection did not authenticate"
            ticket = (await request(owner, "GET", f"/api/devices/{device}/access")).json()
            workspace = f"/workspace/{device}"
            await request(owner, "POST", workspace + "/api/remote/redeem", data={"ticket": ticket["ticket"]}, expected=303)
            remote_secret = "REMOTE_" + secrets.token_hex(8)
            await request(owner, "POST", workspace + "/api/task/run", params={"project_id": suite.project.id},
                headers={"Origin": origin}, json={"task_id": task, "prompt": "RemoteSecret=" + remote_secret + ". Execute the declared stage requirement."})
            await reply(suite, task, token, wanted=("awaiting_review",))
            reviews = (await suite.request("GET", f"/api/task/{task}/reviews"))["reviews"]
            pending_review = next(r for r in reviews if r["status"] == "pending")
            expiry_ticket = (await request(owner, "GET", f"/api/devices/{device}/access")).json()
            expires_at = time.monotonic() + expiry_ticket["expires_in"]
            publication = (await request(owner, "POST", f"/api/admin/devices/{device}/projects/{suite.project.id}/publish", headers=csrf)).json()
            platform_project = publication.get("project_id") or publication.get("id")
            assert platform_project, "publication did not return the platform project identity"
            async with httpx.AsyncClient(base_url=origin, trust_env=False, timeout=30) as worker:
                worker_password = "Worker!" + secrets.token_hex(16)
                registered = (await request(worker, "POST", "/api/auth/register", expected=201,
                    json={"username": "worker", "display_name": "AcceptanceWorker", "password": worker_password})).json()
                session = (await request(worker, "GET", "/api/auth/session")).json()
                user_id = session.get("user", {}).get("id") or session.get("id") or registered.get("user", {}).get("id")
                assert user_id, "worker registration did not expose identity"
                await request(owner, "POST", f"/api/admin/projects/{platform_project}/grants", headers=csrf,
                    json={"subject_type": "user", "subject_id": user_id, "access_level": "read"})
                read_ticket = (await request(worker, "GET", f"/api/projects/{platform_project}/access")).json()
                await request(worker, "POST", workspace + "/api/remote/redeem", data={"ticket": read_ticket["ticket"]}, expected=303)
                await request(worker, "GET", workspace + f"/api/task/{task}", params={"project_id": suite.project.id})
                await request(worker, "POST", workspace + "/api/task/run", params={"project_id": suite.project.id},
                    headers={"Origin": origin}, json={"task_id": task, "prompt": "must deny"}, expected=403)
                await request(worker, "POST", workspace + f"/api/task/{task}/steps/verify/review/approve", params={"project_id": suite.project.id},
                    headers={"Origin": origin}, json={"review_run_id": pending_review["id"]}, expected=403)
                await request(worker, "GET", workspace + "/api/task/list", params={"project_id": "acceptance-other-project"}, expected=403)
                await request(owner, "DELETE", f"/api/admin/projects/{platform_project}/grants/user/{user_id}", headers=csrf, expected=204)
                await request(worker, "GET", workspace + f"/api/task/{task}", params={"project_id": suite.project.id}, expected=403)
            await request(owner, "POST", workspace + f"/api/task/{task}/steps/verify/review/approve", params={"project_id": suite.project.id},
                headers={"Origin": origin}, json={"review_run_id": pending_review["id"]})
            await suite.settled(task, "verify")
            direct_screenshots = []
            if direct:
                from services.webrtc_p2p.client import WebRtcClientService
                from services.config import config_store
                from urllib.parse import urlencode
                p2p = WebRtcClientService(config_store=config_store)
                p2p.asgi_app = main.app
                p2p.event_sink = main.event_bus.publish
                main.app.state.webrtc_client = p2p
                main.app.state.webrtc_scope_token = p2p.scope_token
                settings = await p2p.update_settings(enabled=True, signal_url=origin)
                deadline = time.monotonic() + 20
                approved = False
                while not p2p.online and time.monotonic() < deadline:
                    if not approved and "awaiting administrator approval" in p2p.last_error:
                        devices = (await request(owner, "GET", "/api/admin/devices?status=pending")).json()
                        pending = next(
                            (row for row in devices["webrtc_pending"] if row["device_id"] == settings["device_id"]),
                            None,
                        )
                        if pending is not None:
                            await request(owner, "POST", f"/api/admin/webrtc-registrations/{pending['id']}/approve",
                                          headers=csrf, expected=204)
                            approved = True
                    await asyncio.sleep(0.1)
                assert p2p.online, f"real WebRTC signaling registration failed: {p2p.last_error or 'no registration response'}"
                suffix = "P2P_" + secrets.token_hex(8)
                content = "Reply exactly with the original value requested by the stage, a space, RemoteSecret from the earlier conversation, a space, and " + suffix
                direct_screenshots = await suite.capture(task, "webrtc-live", url=origin + f"/p2p/{settings['device_id']}/tasks?" + urlencode({"project": suite.project.name, "task": task}),
                    direct={"deviceId": settings["device_id"], "pairKey": settings["pair_key"], "projectId": suite.project.id,
                            "content": content, "expected": token + " " + remote_secret + " " + suffix})
                await suite.settled(task, "verify", wanted=("awaiting_review",))
                reviews = (await suite.request("GET", f"/api/task/{task}/reviews"))["reviews"]
                pending = next(r for r in reviews if r["status"] == "pending")
                await request(owner, "POST", workspace + f"/api/task/{task}/steps/verify/review/approve", params={"project_id": suite.project.id},
                    headers={"Origin": origin}, json={"review_run_id": pending["id"]})
                await suite.settled(task, "verify")
            else:
                while time.monotonic() <= expires_at + 1:
                    await asyncio.sleep(min(1, expires_at + 1 - time.monotonic()))
                await request(owner, "POST", workspace + "/api/remote/redeem", data={"ticket": expiry_ticket["ticket"]}, expected=403)
            return {"task_id": task, "device_id": device, "platform_project_id": platform_project,
                "screenshots": direct_screenshots, "direct": suite.state.get("direct_evidence") if direct else None,
                "gateway_requests": transcript, "checks": ["new Gateway process and empty database", "real PKCE and approved device", "signed control and data channels",
                "remote run calls real engine", "read-only cannot execute or approve", "owner approves valid review", "cross-project rejected", "revoked grant immediately rejected",
                "real WebRTC data channel and cross-path history receipt" if direct else "real elapsed ticket TTL rejected"]}
    finally:
        if p2p:
            await p2p.close()
        main.app.state.webrtc_client = old_p2p
        main.app.state.webrtc_scope_token = old_scope
        if gateway.control_client:
            await gateway.control_client.stop()
        main.gateway_client = previous
        process.terminate()
        try:
            await asyncio.wait_for(process.wait(), 15)
        except TimeoutError:
            process.kill()
            await process.wait()
        await asyncio.to_thread(log.close)


def register(scenarios):
    from functools import partial
    scenarios["gateway_workflow"] = gateway_workflow
    COVERAGE["gateway_workflow"] = ["25.02", "25.05", "25.06", "25.07", "12.06"]
    scenarios["webrtc_workflow"] = partial(gateway_workflow, direct=True)
    COVERAGE["webrtc_workflow"] = ["25.03", "25.04"]
