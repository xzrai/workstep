import base64
import asyncio
import hashlib
import json
import time

import pytest
import httpx
from fastapi import FastAPI
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from services.gateway_client.provider_config import verify_provider_bundle
from services.gateway_client.control import GatewayControlClient
from services.gateway_client.policy import ManagedPolicyCache
from services import config as config_module
from api.provider import router as provider_router
from engines.codex import CodexEngine
from engines.pydantic_ai import PydanticAIEngine
from engines.core.base import EngineTestResult
from types import SimpleNamespace


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _signed_bundle(gateway_key, recipient, *, revision=3, device_id="device-1",
                   default_provider_id="", endpoint="https://api.example.test"):
    ephemeral = X25519PrivateKey.generate()
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
               info=b"workstep-provider-device-v1").derive(
                   ephemeral.exchange(recipient.public_key()),
               )
    nonce = b"123456789012"
    providers = [{"id": "provider-1", "name": "Managed API", "type": "custom",
                  "api_key": "secret-api-key", "protocols": ["openai_responses"],
                  "protocol_base_urls": {"openai_responses": endpoint}}]
    ciphertext = AESGCM(key).encrypt(
        nonce, json.dumps({"providers": providers,
                           "default_provider_id": default_provider_id}).encode(),
        f"gateway-test:{device_id}:user-1:{revision}".encode(),
    )
    now = int(time.time())
    claims = {"iss": "gateway-test", "kind": "provider.bundle", "gateway_id": "gateway-test",
              "device_id": device_id, "user_id": "user-1", "revision": revision,
              "iat": now, "exp": now + 600,
              "ephemeral_public_key": _b64(ephemeral.public_key().public_bytes(
                  serialization.Encoding.Raw, serialization.PublicFormat.Raw,
              )), "nonce": _b64(nonce), "ciphertext": _b64(ciphertext)}
    header = _b64(b'{"alg":"EdDSA","typ":"JWT"}')
    payload = _b64(json.dumps(claims).encode())
    message = f"{header}.{payload}"
    return f"{message}.{_b64(gateway_key.sign(message.encode()))}"


def test_provider_bundle_verifies_pin_scope_revision_and_encryption():
    gateway_key = Ed25519PrivateKey.generate()
    public = gateway_key.public_key()
    pem = public.public_bytes(serialization.Encoding.PEM,
                              serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    fingerprint = hashlib.sha256(public.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo,
    )).hexdigest()
    recipient = X25519PrivateKey.generate()
    token = _signed_bundle(gateway_key, recipient, default_provider_id="provider-1")
    bundle = verify_provider_bundle(token, pem, fingerprint, "gateway-test", "device-1",
                                    "user-1", recipient, current_revision=2)
    assert bundle.revision == 3
    assert bundle.providers[0]["api_key"] == "secret-api-key"
    assert bundle.default_provider_id == "provider-1"
    with pytest.raises(ValueError):
        verify_provider_bundle(_signed_bundle(gateway_key, recipient,
                               default_provider_id="unassigned"), pem, fingerprint,
                               "gateway-test", "device-1", "user-1", recipient,
                               current_revision=2)
    with pytest.raises(ValueError):
        verify_provider_bundle(token, pem, fingerprint, "gateway-test", "device-2",
                               "user-1", recipient, current_revision=2)
    with pytest.raises(ValueError):
        verify_provider_bundle(token, pem, fingerprint, "gateway-test", "device-1",
                               "user-1", X25519PrivateKey.generate(), current_revision=2)
    with pytest.raises(ValueError):
        verify_provider_bundle(token, pem, fingerprint, "gateway-test", "device-1",
                               "user-1", recipient, current_revision=4)
    with pytest.raises(ValueError):
        verify_provider_bundle(token + "x", pem, fingerprint, "gateway-test", "device-1",
                               "user-1", recipient, current_revision=2)


def test_managed_provider_apply_is_atomic_scoped_and_idempotent(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config_module, "CONFIG_FILE", tmp_path / "config.json")
    store = config_module.ConfigStore()
    store.save_provider({"id": "local-1", "name": "Local", "type": "custom",
                         "protocols": ["openai"], "api_key": "local-secret"})
    store.set_managed_gateway_id("gateway-test", provider_guard=lambda provider_id: provider_id == "managed-1")
    desired = [{"id": "managed-1", "name": "Managed", "type": "custom",
                "protocols": ["openai_responses"], "protocol_base_urls": {
                    "openai_responses": "https://api.example.test",
                }, "api_key": "managed-secret", "models": ["model-a"]}]
    assert store.apply_managed_providers("gateway-test", 1, desired,
                                         default_provider_id="managed-1") is True
    assert store.get_managed_default_provider() == "managed-1"
    assert [item["id"] for item in store.get_providers()] == ["local-1", "managed-1"]
    assert store.get_provider("local-1")["api_key"] == "local-secret"
    assert store.get_provider("managed-1")["managed_gateway_id"] == "gateway-test"
    with pytest.raises(ValueError):
        store.apply_managed_providers("gateway-test", 2, desired,
                                      default_provider_id="unassigned")
    assert store.get_managed_default_provider() == "managed-1"
    assert store.apply_managed_providers("gateway-test", 1, desired,
                                         default_provider_id="managed-1") is False
    # A second signed-in user can have a different catalog at the same device revision.
    assert store.apply_managed_providers("gateway-test", 1, [], user_id="user-2") is True
    assert [item["id"] for item in store.get_providers()] == ["local-1"]
    assert store.get_managed_default_provider() == ""
    assert store.apply_managed_providers("gateway-test", 1, desired, user_id="user-1") is True
    with pytest.raises(PermissionError):
        store.save_provider({"id": "managed-1", "name": "Hijack", "type": "custom"})
    with pytest.raises(ValueError):
        store.apply_managed_providers("gateway-test", 0, [])
    with pytest.raises(ValueError):
        store.apply_managed_providers("gateway-test", 2, [
            {**desired[0], "id": "local-1"},
        ])
    assert store.get_provider("managed-1")["api_key"] == "managed-secret"
    with pytest.raises(RuntimeError):
        store.apply_managed_providers(
            "gateway-test", 2, [{**desired[0], "api_key": "changed"}],
            after_apply=lambda: (_ for _ in ()).throw(RuntimeError("reload failed")),
        )
    assert store.get_provider("managed-1")["api_key"] == "managed-secret"
    assert store.apply_managed_providers("gateway-test", 2, []) is True
    assert [item["id"] for item in store.get_providers()] == ["local-1"]
    store.set_managed_gateway_id(None)
    assert [item["id"] for item in store.get_providers()] == ["local-1"]


@pytest.mark.asyncio
async def test_host_can_toggle_managed_provider_across_sync(tmp_path, monkeypatch):
    import threading
    from services.remote_access import ActorSnapshot, actor_context

    monkeypatch.setattr(config_module, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config_module, "CONFIG_FILE", tmp_path / "config.json")
    store = config_module.ConfigStore()
    store.set_managed_gateway_id("gateway", provider_guard=lambda _: True)
    desired = [{"id": "distributed", "name": "Distributed", "type": "custom",
                "protocols": ["openai_responses"], "api_key": "fixture-key", "models": ["m"],
                "protocol_base_urls": {"openai_responses": "https://api.example.test"}}]
    def sync(revision, user="u"):
        return store.apply_managed_providers("gateway", revision, desired,
                                             user_id=user, default_provider_id="distributed")

    sync(1)
    monkeypatch.setattr("api.provider.config_store", store)
    app = FastAPI()
    app.include_router(provider_router)
    url = "/api/provider/distributed/enabled"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        actor = ActorSnapshot("worker", "Worker", "device", "Device", "managed",
                              project_id="visible", access_level="edit")
        with actor_context(actor):
            assert (await client.post(url, json={"enabled": False})).status_code == 403
        entered, release = threading.Event(), threading.Event()
        save = store._save

        def slow_save():
            entered.set()
            release.wait(2)
            save()

        with monkeypatch.context() as patch:
            patch.setattr(store, "_save", slow_save)
            pending = asyncio.create_task(client.post(url, json={"enabled": False}))
            try:
                assert await asyncio.to_thread(entered.wait, 1)
                await asyncio.wait_for(asyncio.sleep(.01), timeout=.2)
                assert not pending.done()
            finally:
                release.set()
                response = await pending
        assert response.json() == {"enabled": False}
        assert sync(1) is False
        sync(2)
        store.invalidate()
        assert store.get_provider("distributed")["enabled"] is False
        assert store.get_managed_default_provider() == ""
        assert (await client.post(url, json={"enabled": True})).json() == {"enabled": True}
        assert store.get_managed_default_provider() == "distributed"
        assert store.get_provider("distributed")["api_key"] == "fixture-key"
        await client.post(url, json={"enabled": False})
        sync(3, "other")
        assert store.get_provider("distributed")["enabled"] is True


@pytest.mark.asyncio
async def test_managed_provider_tests_survive_reload_without_changing_bundle(tmp_path, monkeypatch):
    import threading
    from services.remote_access import ActorSnapshot, actor_context

    monkeypatch.setattr(config_module, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config_module, "CONFIG_FILE", tmp_path / "config.json")
    store = config_module.ConfigStore()
    store.set_managed_gateway_id("gateway", provider_guard=lambda _: True)
    protocols = ["openai_responses", "openai_chat_completions"]
    provider = {"id": "distributed", "name": "Distributed", "type": "custom",
                "protocols": protocols, "api_key": "fixture-key", "models": ["allowed"],
                "protocol_base_urls": dict.fromkeys(protocols, "https://api.example.test")}
    store.apply_managed_providers("gateway", 1, [provider])
    monkeypatch.setattr("api.provider.config_store", store)
    fail = False

    async def probe(*args, **kwargs):
        return EngineTestResult(not fail, "probe finished", 1)

    monkeypatch.setattr("api.provider.provider_service.test_connection", probe)
    app = FastAPI()
    app.include_router(provider_router)
    @app.get("/health")
    async def health():
        return {"ok": True}

    entered, release = threading.Event(), threading.Event()
    save = store._save

    def slow_save():
        entered.set()
        release.wait(2)
        save()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        async def badge():
            result = await client.get("/api/provider/list")
            return result.json()["providers"][0].get("test_success")

        async def test_protocol(protocol):
            return await client.post("/api/provider/distributed/test", json={"protocol": protocol})

        assert await badge() is None
        actor = ActorSnapshot("worker", "Worker", "device", "Device", "managed",
                              project_id="visible", access_level="edit")
        with actor_context(actor):
            assert (await test_protocol(protocols[0])).status_code == 403
        assert (await test_protocol(protocols[0])).json()["success"] is True
        assert await badge() is None
        monkeypatch.setattr(store, "_save", slow_save)
        pending = asyncio.create_task(test_protocol(protocols[1]))
        try:
            assert await asyncio.to_thread(entered.wait, 1)
            assert (await asyncio.wait_for(client.get("/health"), .2)).status_code == 200
        finally:
            release.set()
            response = await pending
            monkeypatch.setattr(store, "_save", save)
        assert response.json()["test_success"] is True
        store.invalidate()
        assert await badge() is True
        fail = True
        assert (await test_protocol(protocols[1])).json()["test_success"] is False
        store.invalidate()
        assert await badge() is False
        store.apply_managed_providers("gateway", 2, [{**provider, "models": ["new-model"]}])
        assert await badge() is False
        old_connection = store.get_provider("distributed")
        store.apply_managed_providers("gateway", 3, [{**provider, "api_key": "new-key"}])
        assert store.save_managed_provider_test(old_connection, protocols[1], False) is None
        assert await badge() is None
        assert store.get_provider("distributed")["api_key"] == "new-key"


@pytest.mark.asyncio
async def test_managed_model_catalog_does_not_require_a_preselected_model(tmp_path, monkeypatch):
    import api.engine as engine_api

    monkeypatch.setattr(config_module, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config_module, "CONFIG_FILE", tmp_path / "config.json")
    store = config_module.ConfigStore()
    store.set_managed_gateway_id("gateway", provider_guard=lambda _: True)
    store.apply_managed_providers("gateway", 1, [
        {"id": "distributed", "name": "Distributed", "type": "custom",
         "protocols": ["openai_responses"], "api_key": "fixture-key", "models": ["allowed"],
         "protocol_base_urls": {"openai_responses": "https://api.example.test"}},
    ])
    engine = CodexEngine()
    monkeypatch.setattr(engine, "provider_config_store", lambda: store)
    monkeypatch.setattr(engine_api, "config_store", store)
    monkeypatch.setattr(engine_api.provider_service, "config_store", store)
    monkeypatch.setattr(engine_api, "refresh_registry", lambda **_: None)
    monkeypatch.setattr(engine_api, "create_engine", lambda _: engine)
    for default in ("", "native-model"):
        store.set_engine_default_model("codex", default)
        result = await engine_api.list_engine_models("codex", provider_id="distributed")
        assert result["error"] is None
        assert [model["id"] for model in result["models"]] == ["allowed"]
    with pytest.raises(ValueError, match='not authorized by the platform vendor'):
        engine.resolve_provider_runtime("distributed", model="not-assigned")


def test_managed_provider_runtime_requires_catalog_model(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config_module, "CONFIG_FILE", tmp_path / "config.json")
    store = config_module.ConfigStore()
    store.set_managed_gateway_id("gateway-test", provider_guard=lambda _id: True)
    store.apply_managed_providers("gateway-test", 1, [{
        "id": "managed-1", "name": "Managed", "type": "custom",
        "protocols": ["openai_responses"],
        "protocol_base_urls": {"openai_responses": "https://api.example.test"},
        "api_key": "secret", "models": ["model-a"],
    }, {
        "id": "managed-2", "name": "Explicit", "type": "custom",
        "protocols": ["openai_responses"],
        "protocol_base_urls": {"openai_responses": "https://api.example.test"},
        "api_key": "secret", "models": ["model-a"],
    }], default_provider_id="managed-1")
    monkeypatch.setattr(CodexEngine, "provider_config_store", classmethod(lambda cls: store))
    store.save_provider({"id":"local-actual","name":"Local actual","type":"custom","protocols":["openai_responses"],"api_key":"local-secret"})
    store.set("assistant_defaults", {"task_coordinator":{"provider_id":"local-actual"}})
    assert store.get_assistant_defaults("task_coordinator")["provider_id"] == "local-actual"
    store.set("assistant_defaults", {})
    store.set_engine_provider("codex", "local-actual")
    assert CodexEngine().resolve_provider_id() == "local-actual"
    assert CodexEngine().get_full_config_values()["provider_id"] == "local-actual"
    store.set_engine_provider("codex", "local-1")
    assert CodexEngine().resolve_provider_id() == "managed-1"
    assert CodexEngine().resolve_provider_id("managed-2") == "managed-2"
    assert CodexEngine().get_full_config_values()["provider_id"] == "managed-1"
    assert store.get_assistant_defaults("task_coordinator")["provider_id"] == "managed-1"
    assert CodexEngine().resolve_provider_runtime(provider_id="managed-1",
                                                   model="model-a").provider_id == "managed-1"
    with pytest.raises(ValueError, match='selected model'):
        CodexEngine().resolve_provider_runtime(provider_id="managed-1", model="model-b")
    with pytest.raises(ValueError, match='selected model'):
        CodexEngine().resolve_provider_runtime(provider_id="managed-1", model=None)
    with pytest.raises(ValueError, match='The\\ selected\\ model\\ is\\ not\\ authorized\\ by\\ the\\ platform\\ vendor'):
        PydanticAIEngine.build_model(provider=store.get_provider("managed-1"),
                                     model_name="model-b")


@pytest.mark.asyncio
@pytest.mark.parametrize("policy_mode", ["missing", "denied", "expired"])
async def test_managed_provider_api_allows_local_mutations(tmp_path, monkeypatch, policy_mode):
    import main
    from dataclasses import replace
    from services.gateway_client.policy import verify_policy_snapshot
    from services.remote_access import ActorSnapshot, actor_context
    from tests.test_gateway_policy import _signed_policy

    monkeypatch.setattr(config_module, "CONFIG_FILE", tmp_path / "config.json")
    store = config_module.ConfigStore()
    store.set_managed_gateway_id("gateway-test", provider_guard=lambda _id: True)
    cache = ManagedPolicyCache()
    if policy_mode != "missing":
        token, pem, fingerprint = _signed_policy(allow_local_providers=False)
        cache.apply(verify_policy_snapshot(token, pem, fingerprint, "gateway-test", "device-1", "user-1"))
        if policy_mode == "expired":
            cache.current = replace(cache.current, expires_at=0)
    monkeypatch.setattr(main, "gateway_client", SimpleNamespace(managed_config=object(), policy_cache=cache))
    monkeypatch.setattr("api.provider.config_store", store)
    monkeypatch.setattr("api.provider.refresh_registry", lambda: None)
    monkeypatch.setattr("api.provider.project_manager.provider_references", lambda _: [])
    monkeypatch.setattr("api.provider.provider_service.scan_cc_switch_providers", lambda: [])
    app = FastAPI()
    app.include_router(provider_router)
    actor = ActorSnapshot("user-1", "Alice", "device-1", "PC", "managed")
    with actor_context(actor):
        await _assert_local_provider_mutations(app, store)


async def _assert_local_provider_mutations(app, store):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        response = await client.post("/api/provider", json={"name":"Local","type":"custom","protocols":["openai_chat_completions"],"base_url":"https://api.example.test","api_key":"local-secret"})
        assert response.status_code == 200 and response.json()["saved"]
        provider_id = response.json()["provider"]["id"]
        response = await client.post("/api/provider", json={"id": provider_id, "name":"Updated","type":"custom","protocols":["openai_chat_completions"],"base_url":"https://api.example.test"})
        assert response.status_code == 200 and response.json()["saved"]
        assert store.get_provider(provider_id)["name"] == "Updated"
        response = await client.post(f"/api/provider/{provider_id}/models/selection", json={"models": [{"id": "own-model"}]})
        assert response.status_code == 200 and response.json()["count"] == 1
        assert (await client.post(f"/api/provider/{provider_id}/reveal")).json()["value"] == "local-secret"
        assert (await client.post("/api/provider/import/cc-switch", json={})).status_code == 200
        assert (await client.get("/api/provider/import/sources")).json() == {"sources": []}
        assert (await client.delete(f"/api/provider/{provider_id}")).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["project", "distributed"])
@pytest.mark.parametrize("enabled", [True, False])
async def test_provider_mutations_preserve_host_scope_and_distributed_records(tmp_path, monkeypatch, scope, enabled):
    from services.remote_access import ActorSnapshot, actor_context

    monkeypatch.setattr(config_module, "CONFIG_FILE", tmp_path / "config.json")
    store = config_module.ConfigStore()
    store.set_managed_gateway_id("gateway-test", provider_guard=lambda _id: True)
    provider = {"id": "provider", "name": "Original", "type": "custom", "enabled": enabled,
                "protocols": ["openai_responses"], "api_key": "fixture-secret",
                "protocol_base_urls": {"openai_responses": "https://api.example.test"}}
    if scope == "distributed":
        store.apply_managed_providers("gateway-test", 1, [provider])
    else:
        store.save_provider(provider)
    monkeypatch.setattr("api.provider.config_store", store)
    app = FastAPI()
    app.include_router(provider_router)
    actor = ActorSnapshot("user-1", "Alice", "device-1", "PC", "managed",
                          project_id="project-1" if scope == "project" else None)
    requests = [
        ("POST", "/api/provider", {**provider, "name": "Changed"}),
        ("DELETE", "/api/provider/provider", None),
        ("POST", "/api/provider/provider/reveal", None),
        ("POST", "/api/provider/provider/models/selection", {"models": []}),
        ("GET", "/api/provider/provider/models?refresh=true", None),
        ("GET", "/api/provider/provider/models/preview", None),
    ]
    if scope == "project":
        requests.extend([
            ("POST", "/api/provider", {"name": "New"}),
            ("GET", "/api/provider/import/sources", None),
            ("POST", "/api/provider/import/cc-switch", {}),
        ])
    with actor_context(actor):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
            if scope == "distributed":
                listed = await client.get('/api/provider/list')
                assert listed.json()['providers'][0]['managed'] is True
            for method, path, body in requests:
                response = await client.request(method, path, **({"json": body} if body is not None else {}))
                assert response.status_code == 403, (method, path, response.text)
    assert store.get_provider("provider")["name"] == "Original"
    assert store.get_provider("provider")["api_key"] == "fixture-secret"


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["https://api.example.test", "http://127.0.0.1:8000/v1", "http://provider.example.test/v1"])
async def test_control_applies_signed_provider_bundle_and_acknowledges(tmp_path, monkeypatch, endpoint):
    monkeypatch.setattr(config_module, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config_module, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr("engines.core.registry.refresh_registry", lambda: None)
    store = config_module.ConfigStore()
    store.set_managed_gateway_id("gateway-test", provider_guard=lambda _id: True)
    gateway_key = Ed25519PrivateKey.generate()
    public = gateway_key.public_key()
    pem = public.public_bytes(serialization.Encoding.PEM,
                              serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    fingerprint = hashlib.sha256(public.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo,
    )).hexdigest()
    recipient = X25519PrivateKey.generate()
    token = _signed_bundle(gateway_key, recipient, default_provider_id="provider-1", endpoint=endpoint)
    client = GatewayControlClient("https://gateway.test", gateway_id="gateway-test",
                                  public_key_fingerprint=fingerprint, user_id="user-1",
                                  policy_cache=ManagedPolicyCache(), provider_store=store)
    client.config_private_key = recipient
    messages = asyncio.Queue()
    sent = []
    class Socket:
        async def send(self, value):
            result = json.loads(value)
            sent.append(result)
            messages.put_nowait({"kind": "provider_applied_ack", "version": 1,
                                 "device_id": "device-1", "revision": result["revision"]})
    await client._apply_provider_bundle(Socket(), messages, {"provider_bundle": token},
                                        pem, "device-1")
    assert sent[0]["result"] == "success"
    assert store.get_provider("provider-1")["api_key"] == "secret-api-key"
    assert store.get_managed_default_provider() == "provider-1"
    await client._apply_provider_bundle(Socket(), messages, {"provider_bundle": token + "x"},
                                        pem, "device-1")
    assert sent[1]["result"] == "error"
    assert sent[1]["revision"] == 0  # Unverified bundles never acknowledge a cached newer revision.
    assert store.get_provider("provider-1")["api_key"] == "secret-api-key"


@pytest.mark.asyncio
async def test_provider_probe_uses_local_service_and_reports_only_bounded_status(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config_module, "CONFIG_FILE", tmp_path / "config.json")
    store = config_module.ConfigStore()
    store.set_managed_gateway_id("gateway-test", provider_guard=lambda _id: True)
    store.apply_managed_providers("gateway-test", 1, [{
        "id": "provider-1", "name": "Managed API", "type": "custom",
        "api_key": "secret-api-key", "protocols": ["openai_responses"],
        "protocol_base_urls": {"openai_responses": "https://api.example.test"},
    }])
    calls = []
    async def fake_test(provider, *, timeout_seconds, protocol=None):
        calls.append((provider["id"], timeout_seconds))
        return EngineTestResult(success=False, message="secret-api-key", duration_ms=19)
    monkeypatch.setattr("services.providers.test_connection", fake_test)
    policy_cache = ManagedPolicyCache()
    client = GatewayControlClient("https://gateway.test", gateway_id="gateway-test",
                                  public_key_fingerprint="pin", user_id="user-1",
                                  policy_cache=policy_cache, provider_store=store)
    sent = []
    class Socket:
        async def send(self, value):
            sent.append(json.loads(value))
    await client._send_provider_test(Socket(), "device-1", "z" * 32, "provider-1")
    assert sent[-1]["error_code"] == "provider_unavailable"
    assert calls == []
    policy_cache.current = SimpleNamespace(valid=True, gateway_id="gateway-test",
                                           device_id="device-1", user_id="user-1",
                                           allowed_provider_ids=frozenset({"provider-1"}))
    await client._send_provider_test(Socket(), "device-1", "a" * 32, "provider-1")
    assert calls == [("provider-1", 10)]
    assert sent[-1] == {"kind": "provider_test_result", "version": 1,
                     "device_id": "device-1", "request_id": "a" * 32,
                     "status": "failed", "duration_ms": 19,
                     "error_code": "connection_failed"}
    await client._send_provider_test(Socket(), "device-1", "b" * 32, "missing")
    assert sent[-1]["error_code"] == "provider_unavailable"
    assert "secret-api-key" not in json.dumps(sent)
    original_get = store.get_provider
    def slow_get(provider_id):
        time.sleep(0.15)
        return original_get(provider_id)
    monkeypatch.setattr(store, "get_provider", slow_get)
    probe = asyncio.create_task(client._send_provider_test(
        Socket(), "device-1", "c" * 32, "provider-1"))
    await asyncio.wait_for(asyncio.sleep(0.01), timeout=0.05)
    await probe


@pytest.mark.asyncio
async def test_control_reader_dispatches_bounded_provider_probe_request(monkeypatch):
    client = GatewayControlClient("https://gateway.test", gateway_id="gateway-test",
                                  public_key_fingerprint="pin", user_id="user-1",
                                  policy_cache=ManagedPolicyCache())
    wire = asyncio.Queue()
    handled = asyncio.Event()
    calls = []
    async def probe(socket, device_id, request_id, provider_id):
        calls.append((device_id, request_id, provider_id))
        handled.set()
    monkeypatch.setattr(client, "_send_provider_test", probe)
    class Socket:
        async def recv(self):
            return await wire.get()
    queues = [asyncio.Queue() for _ in range(5)]
    reader = asyncio.create_task(client._read_control_messages(
        Socket(), "device-1", *queues))
    wire.put_nowait(json.dumps({"kind": "provider_test_request", "version": 1,
                                "device_id": "device-1", "request_id": "a" * 32,
                                "provider_id": "provider-1"}))
    await asyncio.wait_for(handled.wait(), timeout=1)
    assert calls == [("device-1", "a" * 32, "provider-1")]
    reader.cancel()
    await asyncio.gather(reader, return_exceptions=True)


@pytest.mark.asyncio
async def test_slow_provider_disk_apply_does_not_block_control_loop(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config_module, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr("engines.core.registry.refresh_registry", lambda: None)
    store = config_module.ConfigStore()
    store.set_managed_gateway_id("gateway-test", provider_guard=lambda _id: True)
    original = store.apply_managed_providers

    def slow_apply(*args, **kwargs):
        time.sleep(0.15)
        return original(*args, **kwargs)

    monkeypatch.setattr(store, "apply_managed_providers", slow_apply)
    gateway_key = Ed25519PrivateKey.generate()
    public = gateway_key.public_key()
    pem = public.public_bytes(serialization.Encoding.PEM,
                              serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    fingerprint = hashlib.sha256(public.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo,
    )).hexdigest()
    recipient = X25519PrivateKey.generate()
    client = GatewayControlClient("https://gateway.test", gateway_id="gateway-test",
                                  public_key_fingerprint=fingerprint, user_id="user-1",
                                  policy_cache=ManagedPolicyCache(), provider_store=store)
    client.config_private_key = recipient
    messages = asyncio.Queue()

    class Socket:
        async def send(self, value):
            messages.put_nowait({"kind": "provider_applied_ack", "version": 1,
                                 "device_id": "device-1", "revision": json.loads(value)["revision"]})

    task = asyncio.create_task(client._apply_provider_bundle(
        Socket(), messages, {"provider_bundle": _signed_bundle(gateway_key, recipient)},
        pem, "device-1",
    ))
    await asyncio.sleep(0.02)
    assert not task.done()
    await asyncio.wait_for(asyncio.sleep(0.01), timeout=0.05)
    await task


def test_remote_actor_uses_only_providers_installed_and_authorized_on_device(tmp_path, monkeypatch):
    from services.remote_access import ActorSnapshot, actor_context
    monkeypatch.setattr(config_module, 'CONFIG_FILE', tmp_path / 'config.json')
    store = config_module.ConfigStore()
    store.set_managed_gateway_id('gateway', provider_guard=lambda _id: True)
    store.apply_managed_providers('gateway', 1, [{
        'id': 'owner-only', 'name': 'Owner API', 'type': 'custom', 'protocols': ['openai_responses'],
        'protocol_base_urls': {'openai_responses': 'https://api.example.test'},
        'api_key': 'owner-secret', 'models': ['model-a'],
    }], user_id='owner', default_provider_id='owner-only')
    monkeypatch.setattr(CodexEngine, 'provider_config_store', classmethod(lambda cls: store))
    actor = ActorSnapshot(actor_id='other', username='other', user_name='Other', device_id='pc',
                          device_name='PC', source='managed', project_id='project',
                          provider_ids=frozenset({'not-installed'}),
                          provider_grant_expires_at=int(time.time()) + 60)
    with actor_context(actor):
        assert [provider['id'] for provider in store.get_providers()] == ['owner-only']
        assert store.get_provider('owner-only') is not None
        assert CodexEngine().resolve_provider_runtime(model='model-a').provider_id == 'owner-only'
        with pytest.raises(ValueError, match='^Provider not found$'):
            CodexEngine().resolve_provider_runtime(provider_id='not-installed', model='model-a')
        with pytest.raises(ValueError, match='selected model is not authorized'):
            CodexEngine().resolve_provider_runtime(provider_id='owner-only', model='not-downloaded')
    store.set_managed_gateway_id('gateway', provider_guard=lambda _id: False)
    with actor_context(actor):
        assert store.get_providers() == []
        with pytest.raises(ValueError, match='^Provider not found$'):
            CodexEngine().resolve_provider_runtime(provider_id='owner-only', model='model-a')


@pytest.mark.asyncio
@pytest.mark.parametrize('engine_id', ['openclaw', 'qoder_sdk', 'cursor_sdk'])
async def test_native_credentials_engines_remain_available_in_managed_mode(engine_id, tmp_path, monkeypatch):
    from engines.openclaw import OpenClawEngine
    from engines.qoder.engine import QoderSDKEngine
    from engines.cursor_sdk import CursorSdkEngine
    store = config_module.ConfigStore()
    store.set_managed_gateway_id('gateway', provider_guard=lambda _id: True)
    engine_class = {'openclaw': OpenClawEngine, 'qoder_sdk': QoderSDKEngine,
                    'cursor_sdk': CursorSdkEngine}[engine_id]
    monkeypatch.setattr(engine_class, 'provider_config_store', classmethod(lambda cls: store))
    engine_class().require_native_credentials_allowed()


def test_gateway_connection_allows_local_provider_and_native_runtime(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config_module, "CONFIG_FILE", tmp_path / "config.json")
    store = config_module.ConfigStore()
    store.set_managed_gateway_id("gateway", provider_guard=lambda _id: False)
    store.save_provider({"id": "local", "name": "Local", "type": "custom", "protocols": ["openai_responses"], "api_key": "local-secret"})
    monkeypatch.setattr(CodexEngine, "provider_config_store", classmethod(lambda cls: store))
    assert CodexEngine().resolve_provider_runtime(provider_id="local", model="own-model").provider_id == "local"
    from services.providers import require_managed_model
    monkeypatch.setattr("services.providers.config_store", store)
    require_managed_model(store.get_provider("local"), "own-model")
    assert store.delete_provider("local") is True
    assert CodexEngine().resolve_provider_runtime().provider_id == ""
    CodexEngine().require_native_credentials_allowed()


@pytest.mark.asyncio
async def test_provider_origin_check_keeps_event_loop_responsive(tmp_path, monkeypatch):
    import threading
    monkeypatch.setattr(config_module, "CONFIG_FILE", tmp_path / "config.json")
    store = config_module.ConfigStore()
    store.set_managed_gateway_id("gateway", provider_guard=lambda _id: True)
    store.apply_managed_providers("gateway", 1, [{"id":"distributed","name":"Distributed","type":"custom","protocols":["openai_responses"],"protocol_base_urls":{"openai_responses":"https://api.example.test"},"api_key":"secret","models":["model"]}])
    monkeypatch.setattr("api.provider.config_store", store)
    entered = threading.Event()
    release = threading.Event()
    original = store.get_providers
    def slow_read(*args, **kwargs):
        entered.set()
        release.wait(2)
        return original(*args, **kwargs)
    monkeypatch.setattr(store, "get_providers", slow_read)
    app = FastAPI()
    app.include_router(provider_router)
    @app.get("/health")
    async def health():
        return {"ok":True}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        pending = asyncio.create_task(client.post("/api/provider/distributed/reveal"))
        try:
            assert await asyncio.to_thread(entered.wait, 1)
            response = await asyncio.wait_for(client.get("/health"), .2)
            assert response.status_code == 200
        finally:
            release.set()
        assert (await pending).status_code == 403


@pytest.mark.asyncio
async def test_local_provider_catalog_and_execution_are_independent_of_gateway_mutation_permission(tmp_path, monkeypatch):
    import main
    from tests.test_gateway_policy import _signed_policy
    from services.gateway_client.policy import verify_policy_snapshot
    from services.remote_access import ActorSnapshot, actor_context

    monkeypatch.setattr(config_module, "CONFIG_FILE", tmp_path / "config.json")
    store = config_module.ConfigStore()
    store.save_provider({"id": "local", "name": "Local", "type": "custom",
                         "protocols": ["openai_responses"], "api_key": "local-secret"})
    cache = ManagedPolicyCache()
    store.set_managed_gateway_id("gateway-test")
    monkeypatch.setattr(main, "gateway_client", SimpleNamespace(managed_config=object(), policy_cache=cache))
    monkeypatch.setattr("api.provider.config_store", store)
    monkeypatch.setattr("services.providers.config_store", store)
    monkeypatch.setattr(CodexEngine, "provider_config_store", classmethod(lambda cls: store))
    app = FastAPI()
    app.include_router(provider_router)
    actor = ActorSnapshot("user-1", "Alice", "device-1", "PC", "managed")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        with actor_context(actor):
            assert [item['id'] for item in (await client.get("/api/provider/list")).json()["providers"]] == ['local']
            CodexEngine().require_native_credentials_allowed()
            for revision, allowed in ((2, True), (3, False)):
                token, pem, fingerprint = _signed_policy(policy_revision=revision, allow_local_providers=allowed)
                cache.apply(verify_policy_snapshot(token, pem, fingerprint, "gateway-test", "device-1", "user-1"))
                result = (await client.get("/api/provider/list")).json()["providers"]
                assert [item["id"] for item in result] == ["local"]
                assert CodexEngine().resolve_provider_runtime(provider_id="local", model="own-model").provider_id == "local"
                if allowed:
                    assert CodexEngine().resolve_provider_runtime(provider_id="local", model="own-model").provider_id == "local"
                else:
                    from services.providers import require_managed_model
                    require_managed_model({"id": "local"}, "own-model")
                    monkeypatch.setattr("api.provider.refresh_registry", lambda: None)
                    monkeypatch.setattr("api.provider.project_manager.provider_references", lambda _: [])
                    assert (await client.delete("/api/provider/local")).status_code == 200
                    assert store.get_provider("local") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["denied", "expired", "other-user", "project", "distributed", "referenced"])
async def test_local_provider_cleanup_preserves_authorization_and_references(tmp_path, monkeypatch, mode):
    import main
    from dataclasses import replace
    from services.gateway_client.policy import verify_policy_snapshot
    from services.remote_access import ActorSnapshot, actor_context
    from tests.test_gateway_policy import _signed_policy

    monkeypatch.setattr(config_module, "CONFIG_FILE", tmp_path / "config.json")
    store = config_module.ConfigStore()
    store.save_provider({"id": "local", "name": "Local", "type": "custom"})
    store.set_managed_gateway_id("gateway-test")
    cache = ManagedPolicyCache()
    token, pem, fingerprint = _signed_policy(allow_local_providers=False)
    cache.apply(verify_policy_snapshot(token, pem, fingerprint, "gateway-test", "device-1", "user-1"))
    if mode == "expired":
        cache.current = replace(cache.current, expires_at=0)
    if mode == "distributed":
        store.delete_provider("local")
        store.apply_managed_providers("gateway-test", 1, [{
            "id": "local", "name": "Distributed", "type": "custom",
            "protocols": ["openai_responses"], "api_key": "fixture-secret",
            "protocol_base_urls": {"openai_responses": "https://example.test"},
            "models": ["model"],
        }])
    monkeypatch.setattr(main, "gateway_client", SimpleNamespace(managed_config=object(), policy_cache=cache))
    monkeypatch.setattr("api.provider.config_store", store)
    monkeypatch.setattr("api.provider.refresh_registry", lambda: None)
    monkeypatch.setattr("api.provider.project_manager.provider_references", lambda _: (
        [{"project_name": "Demo", "location": "step"}] if mode == "referenced" else []))
    app = FastAPI()
    app.include_router(provider_router)
    actor = ActorSnapshot("user-2" if mode == "other-user" else "user-1", "Alice", "device-1", "PC", "managed",
                          project_id="project" if mode == "project" else None)
    with actor_context(actor):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
            response = await client.delete("/api/provider/local")
    allowed = mode in {"denied", "expired", "other-user"}
    assert response.status_code == (200 if allowed else 400 if mode == "referenced" else 403), response.text
    assert bool(store.get_providers(include_unmanaged=True)) == (not allowed)


@pytest.mark.asyncio
@pytest.mark.parametrize("engine_reference,project_reference", [(True, False), (False, True), (True, True)])
async def test_disabled_local_provider_can_be_deleted_with_references(tmp_path, monkeypatch, engine_reference, project_reference):
    monkeypatch.setattr(config_module, "CONFIG_FILE", tmp_path / "config.json")
    store = config_module.ConfigStore()
    store.save_provider({"id": "local", "name": "Local", "type": "custom", "enabled": False})
    store.set_engine_provider("codex", "local" if engine_reference else "")
    store.set_provider_models("local", [{"id": "model"}], "2026-11-18T00:00:00Z", "openai_responses")
    monkeypatch.setattr("api.provider.config_store", store)
    monkeypatch.setattr("api.provider.refresh_registry", lambda: None)
    monkeypatch.setattr("api.provider.project_manager.provider_references", lambda _: (
        [{"project_name": "Demo", "location": "step"}] if project_reference else []))
    app = FastAPI()
    app.include_router(provider_router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        response = await client.delete("/api/provider/local")
    assert response.status_code == 200, response.text
    assert response.json() == {"deleted": True}
    assert store.get_provider("local") is None
    assert not store.get_provider_models("local", "openai_responses").get("models")


@pytest.mark.asyncio
@pytest.mark.parametrize("previous_device", [None, "old-device"])
async def test_provider_revision_is_scoped_to_device_and_legacy_state_migrates(tmp_path, monkeypatch, previous_device):
    monkeypatch.setattr(config_module, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(config_module, 'CONFIG_FILE', tmp_path / 'config.json')
    monkeypatch.setattr('engines.core.registry.refresh_registry', lambda: None)
    store = config_module.ConfigStore()
    store.set_managed_gateway_id('gateway-test', provider_guard=lambda _: True)
    state = {'gateway_id':'gateway-test', 'user_id':'user-1', 'revision':1, 'digest':'old'}
    if previous_device is not None:
        state['device_id'] = previous_device
    store.set('managed_provider_state', state)
    gateway_key = Ed25519PrivateKey.generate()
    public = gateway_key.public_key()
    pem = public.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    fingerprint = hashlib.sha256(public.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).hexdigest()
    recipient = X25519PrivateKey.generate()
    client = GatewayControlClient('https://gateway.test', gateway_id='gateway-test', public_key_fingerprint=fingerprint,
        user_id='user-1', policy_cache=ManagedPolicyCache(), provider_store=store)
    client.config_private_key = recipient
    messages = asyncio.Queue()
    sent = []
    class Socket:
        async def send(self, value):
            result = json.loads(value)
            sent.append(result)
            messages.put_nowait({'kind':'provider_applied_ack', 'version':1, 'device_id':'device-1', 'revision':result['revision']})
    for revision in (0, 2, 1):
        await client._apply_provider_bundle(Socket(), messages,
            {'provider_bundle':_signed_bundle(gateway_key, recipient, revision=revision)}, pem, 'device-1')
    assert [item['result'] for item in sent] == ['success', 'success', 'error']
    assert store.get('managed_provider_state')['device_id'] == 'device-1'
    assert store.get('managed_provider_state')['revision'] == 2
