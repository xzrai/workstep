import base64
import hashlib
import json
import time

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from services.gateway_client.policy import ManagedPolicyCache, verify_policy_snapshot, require_managed_capability
from services.remote_access import ActorSnapshot, actor_context
from types import SimpleNamespace


def _signed_policy(**overrides):
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key()
    pem = public_key.public_bytes(serialization.Encoding.PEM,
                                  serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    fingerprint = hashlib.sha256(public_key.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo,
    )).hexdigest()
    now = int(time.time())
    claims = {"iss": "gateway-test", "kind": "policy.snapshot",
              "gateway_id": "gateway-test", "device_id": "device-1", "user_id": "user-1",
              "policy_revision": 2, "iat": now, "exp": now + 600,
              "allowed_provider_ids": [], "allowed_models": [],
              "allow_local_providers": False, "task_create": False,
              "project_publish": False, "task_share": False, "engine_install": False}
    claims.update(overrides)
    header = base64.urlsafe_b64encode(b'{"alg":"EdDSA","typ":"JWT"}').rstrip(b"=").decode()
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    data = f"{header}.{payload}"
    signature = base64.urlsafe_b64encode(private_key.sign(data.encode())).rstrip(b"=").decode()
    return f"{data}.{signature}", pem, fingerprint


def test_policy_snapshot_is_pinned_bound_and_expires():
    token, pem, fingerprint = _signed_policy()
    policy = verify_policy_snapshot(token, pem, fingerprint, "gateway-test", "device-1", "user-1")
    assert policy.revision == 2
    assert policy.allows("task.create") is False
    assert policy.valid is True
    with pytest.raises(ValueError):
        verify_policy_snapshot(token, pem, "0" * 64, "gateway-test", "device-1", "user-1")
    with pytest.raises(ValueError):
        verify_policy_snapshot(token, pem, fingerprint, "gateway-test", "other-device", "user-1")
    expired, pem, fingerprint = _signed_policy(exp=int(time.time()) - 1)
    with pytest.raises(ValueError):
        verify_policy_snapshot(expired, pem, fingerprint, "gateway-test", "device-1", "user-1")


def test_policy_cache_refuses_older_revision_and_expires(monkeypatch):
    cache = ManagedPolicyCache()
    token, pem, fingerprint = _signed_policy(policy_revision=2)
    newer = verify_policy_snapshot(token, pem, fingerprint, "gateway-test", "device-1", "user-1")
    cache.apply(newer)
    token, pem, fingerprint = _signed_policy(policy_revision=1)
    older = verify_policy_snapshot(token, pem, fingerprint, "gateway-test", "device-1", "user-1")
    with pytest.raises(ValueError):
        cache.apply(older)
    assert cache.current.revision == 2
    monkeypatch.setattr("services.gateway_client.policy.time.time",
                        lambda: cache.current.expires_at + 1)
    assert cache.current.valid is False
    assert cache.allows("task.create") is False


@pytest.mark.parametrize("action", ["task.create", "task.share", "project.publish", "provider.local", "engine.install"])
def test_authenticated_whole_device_access_has_device_capabilities(monkeypatch, action):
    import main

    monkeypatch.setattr(main, "gateway_client", SimpleNamespace(
        managed_config=object(), policy_cache=ManagedPolicyCache(),
    ))
    actor = ActorSnapshot("guest", "Guest", "device-1", "PC", "managed",
                          access_source="gateway")
    with actor_context(actor):
        require_managed_capability(action, project_id="host-1")
    from dataclasses import replace
    for restricted in (replace(actor, project_id="host-1"),
                       replace(actor, access_source="gateway_share"),
                       replace(actor, source="browser"),
                       replace(actor, access_source=None)):
        with actor_context(restricted):
            with pytest.raises(PermissionError):
                require_managed_capability(action, project_id="host-1")


@pytest.mark.parametrize("action", ["task.create", "task.share", "project.publish", "provider.local", "engine.install"])
@pytest.mark.parametrize("policy_state", ["missing", "denied", "expired"])
def test_device_owner_has_managed_capabilities(monkeypatch, policy_state, action):
    import main
    from dataclasses import replace
    from services.remote_access import RemotePrincipal, _remote_dispatch_principal

    cache = ManagedPolicyCache()
    if policy_state != "missing":
        token, pem, fingerprint = _signed_policy()
        policy = verify_policy_snapshot(token, pem, fingerprint,
                                        "gateway-test", "device-1", "user-1")
        cache.apply(replace(policy, expires_at=0) if policy_state == "expired" else policy)
    monkeypatch.setattr(main, "gateway_client", SimpleNamespace(
        managed_config=object(), policy_cache=cache,
        current_user_id="user-1", device_id="device-1",
    ))
    owner = ActorSnapshot("user-1", "Alice", "device-1", "PC", "managed")
    with actor_context(owner):
        require_managed_capability(action, project_id="project-1")
        # A delegated request cannot borrow its host's owner identity.
        dispatch = _remote_dispatch_principal.set(RemotePrincipal("project-1", owner))
        try:
            with pytest.raises(PermissionError):
                require_managed_capability(action, project_id="project-1")
        finally:
            _remote_dispatch_principal.reset(dispatch)
    for restricted in (
        replace(owner, actor_id="guest"), replace(owner, device_id="other-device"),
        replace(owner, source="browser"), replace(owner, project_id="project-1"),
        replace(owner, access_source="gateway_share"),
    ):
        with actor_context(restricted), pytest.raises(PermissionError):
            require_managed_capability(action, project_id="project-1")
    # Saved creator metadata alone is not an authenticated owner session.
    with actor_context(None), pytest.raises(PermissionError):
        require_managed_capability(action, creator_fields={"creator_id": "user-1"},
                                   project_id="project-1")


def test_managed_task_creation_requires_matching_live_capability(monkeypatch):
    import main

    cache = ManagedPolicyCache()
    monkeypatch.setattr(main, "gateway_client", SimpleNamespace(
        managed_config=object(), policy_cache=cache,
    ))
    actor = ActorSnapshot("user-1", "alice", "device-1", "Alice PC", "managed")
    with actor_context(actor):
        with pytest.raises(PermissionError):
            require_managed_capability("task.create")
        token, pem, fingerprint = _signed_policy(task_create=True)
        cache.apply(verify_policy_snapshot(token, pem, fingerprint,
                                           "gateway-test", "device-1", "user-1"))
        require_managed_capability("task.create")
    with actor_context(ActorSnapshot("user-2", "bob", "device-1", "Alice PC", "managed")):
        with pytest.raises(PermissionError):
            require_managed_capability("task.create")


def test_project_scoped_task_creation_and_explicit_denial(monkeypatch):
    import main

    token, pem, fingerprint = _signed_policy(
        task_create_project_ids=["project-1"],
        task_create_denied_project_ids=["project-2"],
    )
    cache = ManagedPolicyCache()
    cache.apply(verify_policy_snapshot(token, pem, fingerprint,
                                       "gateway-test", "device-1", "user-1"))
    monkeypatch.setattr(main, "gateway_client", SimpleNamespace(
        managed_config=object(), policy_cache=cache,
    ))
    actor = ActorSnapshot("user-1", "alice", "device-1", "Alice PC", "managed")
    with actor_context(actor):
        require_managed_capability("task.create", project_id="project-1")
        with pytest.raises(PermissionError):
            require_managed_capability("task.create", project_id="project-2")
        with pytest.raises(PermissionError):
            require_managed_capability("task.create", project_id="project-3")
    assert cache.allows("task.create", project_id="project-1")
    assert not cache.allows("task.create", project_id="project-2")

    broad, pem, fingerprint = _signed_policy(
        task_create=True, task_create_denied_project_ids=["project-2"],
    )
    policy = verify_policy_snapshot(broad, pem, fingerprint,
                                    "gateway-test", "device-1", "user-1")
    assert policy.allows("task.create", project_id="project-1")
    assert not policy.allows("task.create", project_id="project-2")

    invalid, pem, fingerprint = _signed_policy(task_create_project_ids=["", 4])
    with pytest.raises(ValueError):
        verify_policy_snapshot(invalid, pem, fingerprint,
                               "gateway-test", "device-1", "user-1")


def test_resumed_dispatch_rechecks_target_without_borrowing_host(monkeypatch):
    import main
    from services.authorization import require_dispatch_creation
    from services.remote_access import native_workspace_context

    token, pem, fingerprint = _signed_policy(task_create_project_ids=["target"])
    cache = ManagedPolicyCache()
    cache.apply(verify_policy_snapshot(token, pem, fingerprint, "gateway-test", "device-1", "user-1"))
    monkeypatch.setattr(main, "gateway_client", SimpleNamespace(managed_config=object(), policy_cache=cache))
    run = SimpleNamespace(identity_source="gateway", initiated_by_user_id="user-1")
    with actor_context(None), native_workspace_context(True):
        require_dispatch_creation("target", run)
        with pytest.raises(PermissionError):
            require_dispatch_creation("other", run)
        cache.clear()
        with pytest.raises(PermissionError):
            require_dispatch_creation("target", run)


@pytest.mark.parametrize("source", ["gateway_share", "task_share"])
def test_share_cannot_inherit_host_capabilities(monkeypatch, source):
    import main
    from services.remote_access import native_workspace_context

    token, pem, fingerprint = _signed_policy(task_create=True)
    cache = ManagedPolicyCache()
    cache.apply(verify_policy_snapshot(token, pem, fingerprint, "gateway-test", "device-1", "user-1"))
    monkeypatch.setattr(main, "gateway_client", SimpleNamespace(managed_config=object(), policy_cache=cache))
    actor = ActorSnapshot("user-1", "Visitor", "device-1", "PC",
                          "managed" if source == "gateway_share" else "browser", access_source=source)
    with actor_context(actor), native_workspace_context(True), pytest.raises(PermissionError):
        require_managed_capability("task.create", project_id="host-1")


def test_remote_project_task_creation_uses_its_own_capability(monkeypatch):
    import main

    monkeypatch.setattr(main, "gateway_client", SimpleNamespace(
        managed_config=object(), policy_cache=ManagedPolicyCache(),
    ))
    actor = ActorSnapshot("worker", "Worker", "device-1", "PC", "managed",
                          project_id="host-1", access_level="edit",
                          remote_task_create=True)
    with actor_context(actor):
        require_managed_capability("task.create", project_id="host-1")
        with pytest.raises(PermissionError):
            require_managed_capability("task.create", project_id="host-2")
    with actor_context(ActorSnapshot("worker", "Worker", "device-1", "PC", "managed",
                                     project_id="host-1", access_level="read",
                                     remote_task_create=True)):
        with pytest.raises(PermissionError):
            require_managed_capability("task.create", project_id="host-1")


def test_native_remote_task_creation_requires_trusted_matching_project(monkeypatch):
    import main
    from services.remote_access import RemotePrincipal, _remote_dispatch_principal

    monkeypatch.setattr(main, "gateway_client", SimpleNamespace(
        managed_config=object(), policy_cache=ManagedPolicyCache(),
    ))
    actor = ActorSnapshot("guest", "Guest", "remote-device", "Remote PC", "remote")
    with actor_context(actor):
        # A remote-looking actor alone is not an authenticated connection.
        with pytest.raises(PermissionError):
            require_managed_capability("task.create", project_id="host-1")
        token = _remote_dispatch_principal.set(RemotePrincipal("host-1", actor))
        try:
            require_managed_capability("task.create", project_id="host-1")
            for project_id in (None, "host-2"):
                with pytest.raises(PermissionError):
                    require_managed_capability("task.create", project_id=project_id)
            for action in ("engine.install", "project.publish", "provider.local"):
                with pytest.raises(PermissionError):
                    require_managed_capability(action, project_id="host-1")
            from dataclasses import replace
            for untrusted_actor in (replace(actor, device_id="other-device"),
                                    replace(actor, source="managed")):
                with actor_context(untrusted_actor):
                    with pytest.raises(PermissionError):
                        require_managed_capability("task.create", project_id="host-1")
        finally:
            _remote_dispatch_principal.reset(token)
