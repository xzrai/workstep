import pytest
from fastapi.testclient import TestClient
from gateway.app import create_app
from gateway.config import GatewaySettings
from gateway.services.external_identity import ExternalProfile
from gateway.services.identity import IdentityService
from test_external_identity import FakeConnector, _setup, _start


@pytest.mark.parametrize("provider", ["github", "google"])
def test_social_login_registration_policy_and_browser_binding(tmp_path, provider):
    app = create_app(GatewaySettings(data_dir=tmp_path))
    connector = FakeConnector()
    connector.profile = ExternalProfile(provider, "1234", "Owner")
    app.state.identity_connectors[provider] = connector
    with TestClient(app, base_url="https://gateway.test") as client:
        csrf = _setup(client)
        headers = {"X-CSRF-Token": csrf}
        result = client.post("/api/admin/identity-sources", headers=headers, json={
            "provider": provider, "tenant_id": provider, "client_id": "app",
            "client_secret": "test-secret", "sync_enabled": False})
        assert result.status_code == 201, result.text
        assert result.json()["id"] == provider
        assert client.get("/api/auth/identity-sources").json()["sources"] == [
            {"id": provider, "provider": provider}]
        path = f"/api/auth/external/{provider}/callback"
        from urllib.parse import parse_qs, urlsplit
        binding = client.post(f"/api/auth/external/{provider}/bind/start", headers=headers)
        bind_state = parse_qs(urlsplit(binding.json()["authorization_url"]).query)["state"][0]
        bound = client.get(path, params={"state": bind_state, "code": "valid-code"}, follow_redirects=False)
        assert bound.status_code == 303
        assert bound.headers["location"] == "/account?view=security"
        connector.profile = ExternalProfile(provider, "unbound", "Owner")
        state = _start(client, provider)
        assert client.get(path, params={"state": state, "code": "valid-code"}).status_code == 403
        client.portal.call(IdentityService(app.state.database).set_registration_mode, "open_with_approval", None)
        state = _start(client, provider)
        client.cookies.clear()
        assert client.get(path, params={"state": state, "code": "valid-code"}).status_code == 403
        state = _start(client, provider)
        pending = client.get(path, params={"state": state, "code": "valid-code"})
        assert pending.status_code == 202, pending.text
        assert pending.json()["user"]["username"] != "owner"
        assert client.get("/api/auth/session").status_code == 401

        client.portal.call(IdentityService(app.state.database).set_registration_mode, "open", None)
        connector.profile = ExternalProfile(provider, "5678", "Owner")
        state = _start(client, provider)
        callback = {"state": state, "code": "valid-code"}
        active = client.get(path, params=callback)
        assert active.status_code == 200
        user = active.json()["user"]
        assert user["username"] != "owner"
        assert client.get(path, params=callback).status_code == 409
        assert client.get("/api/auth/session").json()["user"]["id"] == user["id"]
        client.portal.call(IdentityService(app.state.database).set_registration_mode, "closed", None)
        client.cookies.clear()
        state = _start(client, provider)
        again = client.get(path, params={"state": state, "code": "valid-code"})
        assert again.json()["user"]["id"] == user["id"]


@pytest.mark.parametrize("provider", ["github", "google"])
async def test_provider_code_exchange(provider):
    from hashlib import sha256
    from base64 import urlsafe_b64encode
    from types import SimpleNamespace
    from urllib.parse import parse_qs, urlsplit
    import httpx
    from gateway.services.social_identity import SocialConnector

    source = SimpleNamespace(provider=provider, client_id="client")
    callback = f"https://gateway.test/api/auth/external/{provider}/callback"
    nonce = "x" * 43

    async def secret(_source):
        return "test-secret"

    def upstream(request):
        if request.method == "POST":
            fields = parse_qs(request.content.decode())
            assert fields["redirect_uri"] == [callback]
            assert fields["code_verifier"] == [nonce]
            assert fields["client_secret"] == ["test-secret"]
            return httpx.Response(200, json={"access_token": "test-token"})
        assert request.headers["Authorization"] == "Bearer test-token"
        return httpx.Response(200, json={"sub": "123", "id": 123, "name": "Display"})

    connector = SocialConnector(secret, httpx.MockTransport(upstream))
    params = parse_qs(urlsplit(connector.authorization_url(source, "state", nonce, callback)).query)
    assert params["code_challenge"] == [urlsafe_b64encode(sha256(nonce.encode()).digest()).decode().rstrip("=")]
    assert params["state"] == ["state"]
    assert await connector.exchange_code(source, "code", nonce, redirect_uri=callback) == ExternalProfile(provider, "123", "Display")


def test_admin_manages_individual_social_bindings(tmp_path):
    from urllib.parse import parse_qs, urlsplit
    app = create_app(GatewaySettings(data_dir=tmp_path))
    with TestClient(app, base_url="https://gateway.test") as client:
        csrf = _setup(client)
        headers = {"X-CSRF-Token": csrf}
        revoked = []
        fail_revoke = False
        async def revoke(source, token):
            if fail_revoke:
                raise TimeoutError()
            revoked.append((source.provider, token))
        for provider in ["github", "google"]:
            connector = FakeConnector()
            connector.profile = ExternalProfile(provider, "123", "Test", revocation_token=provider + "-credential")
            connector.revoke = revoke
            app.state.identity_connectors[provider] = connector
            client.post("/api/admin/identity-sources", headers=headers, json={
                "provider": provider, "tenant_id": provider, "client_id": "test", "client_secret": "secret"}).raise_for_status()
            start = client.post(f"/api/auth/external/{provider}/bind/start", headers=headers)
            params = parse_qs(urlsplit(start.json()["authorization_url"]).query)
            assert params["prompt"] == ["select_account consent" if provider == "google" else "select_account"]
            state = params["state"][0]
            client.get(f"/api/auth/external/{provider}/callback", params={"state": state, "code": "valid-code"}, follow_redirects=False)
        def owner():
            return client.get("/api/admin/users?q=owner").json()["users"][0]
        user = owner()
        assert [item["provider"] for item in user["social_accounts"]] == ["github", "google"]
        binding = user["social_accounts"][0]["id"]
        endpoint = f"/api/admin/users/{user['id']}/social-accounts/{binding}/unlink"
        assert client.post(endpoint).status_code == 403
        client.post("/api/auth/step-up", headers=headers, json={"password": "OwnerPassphrase-2026!"}).raise_for_status()
        fail_revoke = True
        assert client.post(endpoint, headers=headers).status_code == 502
        assert len(owner()["social_accounts"]) == 2
        fail_revoke = False
        assert client.post(endpoint, headers=headers).status_code == 204
        assert [item["provider"] for item in owner()["social_accounts"]] == ["google"]
        assert client.post(endpoint, headers=headers).status_code == 404

        start = client.post(f"/api/auth/external/github/start", json={"return_to": "/auth?next=%2Fdevices"})
        state = parse_qs(urlsplit(start.json()["authorization_url"]).query)["state"][0]
        denied = client.get("/api/auth/external/github/callback", params={"state": state, "code": "valid-code"}, follow_redirects=False)
        assert denied.headers["location"] == "/auth?next=%2Fdevices&scan_error=unbound_registration_closed"

        # The last external login must survive when password login is disabled.
        client.put("/api/admin/login-policy", headers=headers, json={"password_login_enabled": False}).raise_for_status()
        last = owner()["social_accounts"][0]["id"]
        result = client.post(f"/api/admin/users/{user['id']}/social-accounts/{last}/unlink", headers=headers)
        assert result.status_code == 409
        assert owner()["social_accounts"][0]["id"] == last
        accounts = client.get("/api/account/login-sources").json()["sources"]
        assert next(source for source in accounts if source["provider"] == "google")["binding_id"] == last
        own_endpoint = f"/api/account/social-accounts/{last}/unlink"
        assert client.post(own_endpoint).status_code == 403
        assert client.post(own_endpoint, headers=headers).status_code == 409
        client.put("/api/admin/login-policy", headers=headers, json={"password_login_enabled": True}).raise_for_status()
        assert client.post(own_endpoint, headers=headers).status_code == 204
        assert owner()["social_accounts"] == []
        assert revoked == [("github", "github-credential"), ("google", "google-credential")]


@pytest.mark.parametrize("provider", ["github", "google"])
async def test_revoke_provider_grant(provider):
    import httpx
    import json
    from types import SimpleNamespace
    from gateway.services.social_identity import SocialConnector

    async def secret(_source):
        return "client-secret"

    def upstream(request):
        if provider == "google":
            assert request.method == "POST" and str(request.url) == "https://oauth2.googleapis.com/revoke"
            assert request.content == b"token=test-token"
            return httpx.Response(200)
        assert request.method == "DELETE" and str(request.url) == "https://api.github.com/applications/app/grant"
        assert request.headers["authorization"].startswith("Basic ")
        assert json.loads(request.content) == {"access_token": "test-token"}
        return httpx.Response(204)

    connector = SocialConnector(secret, httpx.MockTransport(upstream))
    await connector.revoke(SimpleNamespace(provider=provider, client_id="app"), "test-token")
