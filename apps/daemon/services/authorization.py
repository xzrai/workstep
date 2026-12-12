"""Resolve authenticated scope independently of task and message attribution."""

import asyncio
from dataclasses import dataclass
from typing import Literal

from services.remote_access import (
    ActorSnapshot, actor_origin_fields, authenticated_remote_dispatch, get_current_actor,
    get_effective_actor, native_workspace_active,
)


HOST_ACTIONS = frozenset({"task.create", "task.share", "project.publish", "provider.local", "engine.install"})
DIRECT_ACTIONS = frozenset({"task.create", "task.share", "project.publish"})
PROJECT_ACTIONS = frozenset({"task.create", "task.share"})


@dataclass(frozen=True)
class AccessContext:
    scope: Literal["native", "direct", "host", "device", "project", "share", "account", "automation", "unverified"]
    actor: ActorSnapshot | None = None
    project_id: str | None = None
    grants: frozenset[str] = frozenset()
    policy_user_id: str | None = None

    @property
    def restricted(self) -> bool:
        return self.scope in {"project", "share"}

    def allows_lan_share_management(self, project_id: str) -> bool:
        if self.scope == "project":
            return self.project_id == project_id and "task.share" in self.grants
        return self.scope in {"native", "direct"}

    def allows(self, action: str, project_id: str | None, gateway) -> bool:
        if self.scope == "share":
            return False
        if self.scope == "project":
            return bool(project_id and project_id == self.project_id and action in self.grants)
        if self.scope == "native" or gateway.managed_config is None:
            return True
        if action in self.grants:
            return True
        policy = gateway.policy_cache.current
        return bool(self.policy_user_id and policy and policy.user_id == self.policy_user_id
                    and policy.allows(action, project_id=project_id))


def is_managed_device_owner(user_id: str | None, device_id: str | None) -> bool:
    """Match a verified or persisted managed identity to this bound device."""
    from main import gateway_client

    return bool(user_id and device_id
                and user_id == getattr(gateway_client, "current_user_id", None)
                and device_id == getattr(gateway_client, "device_id", None))


def current_access() -> AccessContext:
    """Project/share restrictions take precedence over any ambient host grant."""
    actor = get_current_actor()
    principal = authenticated_remote_dispatch()
    if actor and actor.access_source in {"task_share", "gateway_share"}:
        return AccessContext("share", actor)
    if principal is not None:
        matched = (actor is not None and actor.source == principal.actor.source == "remote"
                   and actor.device_id == principal.actor.device_id
                   and actor.project_id in (None, principal.project_id))
        return AccessContext("project", actor, principal.project_id,
                             PROJECT_ACTIONS if matched else frozenset())
    if actor and actor.project_id is not None:
        can_create = actor.source == "managed" and actor.access_level == "edit" and actor.remote_task_create
        return AccessContext("project", actor, actor.project_id,
                             frozenset({"task.create"}) if can_create else frozenset())
    if native_workspace_active():
        if (actor is None or actor.source in {"local", "browser"}
                or (actor.source == "managed" and actor.access_source is None)):
            return AccessContext("native", actor)
        if actor.source == "remote" and actor.access_source == "webrtc_p2p":
            return AccessContext("direct", actor, grants=DIRECT_ACTIONS)
    if actor and actor.source == "managed":
        if actor.access_source == "gateway":
            return AccessContext("device", actor, grants=HOST_ACTIONS)
        if actor.access_source is None and is_managed_device_owner(actor.actor_id, actor.device_id):
            return AccessContext("host", actor, grants=HOST_ACTIONS)
        return AccessContext("account", actor, policy_user_id=actor.actor_id)
    return AccessContext("unverified", actor)


def hook_owner_id() -> str | None:
    """Only a verified Gateway identity can own a managed hook."""
    access = current_access()
    actor = access.actor
    if access.scope == "share" or actor is None:
        return None
    if actor.source == "managed":
        return actor.actor_id
    if access.scope in {"native", "direct", "host"}:
        attributed = get_effective_actor()
        if attributed and attributed.identity_source == "gateway":
            return attributed.actor_id
    return None


def _require(access: AccessContext, action: str, project_id: str | None) -> None:
    from main import gateway_client

    if not access.allows(action, project_id, gateway_client):
        raise PermissionError(f"Managed capability denied: {action}")


def require_permission(action: str, *, project_id: str | None = None) -> None:
    _require(current_access(), action, project_id)


def require_automation_creation(project_id: str | None, owner_id: str | None) -> None:
    """Recheck a stored principal without inheriting the caller's workspace."""
    _require(AccessContext("automation", policy_user_id=owner_id), "task.create", project_id)


def require_dispatch_creation(project_id: str, workflow_run) -> None:
    """A resumed run can only use the current policy of its saved Gateway initiator."""
    access = current_access()
    if (access.actor is None and not access.restricted
            and getattr(workflow_run, "identity_source", None) == "gateway"):
        require_automation_creation(project_id, workflow_run.initiated_by_user_id)
        return
    _require(access, "task.create", project_id)


def schedule_creator() -> dict | None:
    """Keep durable attribution and any narrower grant together on the rule."""
    actor = get_effective_actor()
    if actor is None:
        return None
    creator = {
        "id": actor.actor_id, "username": actor.username or actor.user_name,
        "name": actor.user_name, "device_id": actor.device_id, "device_name": actor.device_name,
        "source": actor.source, **actor_origin_fields(actor),
    }
    access = current_access()
    if access.scope == "native":
        # Internal schedule provenance, never read from the submitted template.
        creator["source"] = "native_workspace"
    if access.restricted:
        creator["restriction"] = {
            "project_id": access.project_id,
            "task_create": "task.create" in access.grants,
        }
    return creator


async def require_scheduled_creation(
    project_id: str, creator_fields: dict | None, creator_source: str | None,
    restriction: dict | None = None,
) -> None:
    """Recheck saved native device grants; never borrow the scheduler's actor."""
    from main import gateway_client, remote_access_service

    def denied(detail):
        return PermissionError(f"Managed capability denied: task.create（{detail}）")

    if restriction is not None and (
        not isinstance(restriction, dict) or restriction.get("project_id") != project_id
        or restriction.get("task_create") is not True
    ):
        raise denied("The original project grant does not allow task creation.")
    if gateway_client.managed_config is None:
        return

    if not creator_fields or not creator_fields.get("creator_id"):
        raise denied("Scheduled rule lacks creator identity; please have a user with task creation permissions resave the rule.")
    if restriction is None and creator_source == "native_workspace":
        return
    if creator_source in {"browser", "channel"} and creator_fields.get("identity_source") != "gateway":
        raise denied("The schedule requires a verified Gateway identity.")
    # ScheduleModule persists this identity from the authenticated actor, never
    # from request-supplied template metadata. Recheck ownership at every run.
    if restriction is None and creator_source == "managed" and is_managed_device_owner(
        creator_fields["creator_id"], creator_fields.get("creator_device_id"),
    ):
        return
    if restriction is None and creator_source == "remote" and creator_fields.get("access_source") == "webrtc_p2p":
        from services.remote_access import get_host_actor

        host = await asyncio.to_thread(get_host_actor)
        if (host is not None and host.identity_source == creator_fields.get("identity_source") == "gateway"
                and host.actor_id == creator_fields["creator_id"] == gateway_client.current_user_id
                and host.device_id == creator_fields.get("creator_device_id")):
            return
        raise denied("The saved direct connection schedule no longer matches the current host identity.")
    if creator_source in {None, "remote"}:
        device_id = creator_fields.get("creator_device_id")

        def native_device_status():
            if not device_id:
                return None
            for device in remote_access_service.list_devices(project_id):
                if device["project_id"] == project_id and device["device_id"] == device_id:
                    return (device["status"] if remote_access_service.settings().get("enabled", False)
                            else "disabled")
            return None

        # Legacy schedules lack source metadata. A current project/device grant
        # is still required; being disconnected does not revoke that grant.
        status = await asyncio.to_thread(native_device_status)
        if status == "active":
            return
        if status is not None or creator_source == "remote":
            detail = {
                "disabled": "宿主已关闭远程项目访问",
                "revoked": "创建人设备的目标项目授权已撤销",
                "expired": "创建人设备的目标项目授权已过期",
            }.get(status, "找不到创建人设备的目标项目授权")
            raise denied(f"Scheduled rule authorization expired: {detail}")
    policy = gateway_client.policy_cache.current
    if policy is None:
        raise denied("Gateway permissions are not ready. Check that the host is signed in and connected.")
    if not policy.valid:
        raise denied("Gateway permissions have expired. Check the host’s gateway connection.")
    if policy.user_id != creator_fields["creator_id"]:
        raise denied("The schedule owner differs from the current gateway user. Ask a user who can create tasks to recreate the schedule.")
    try:
        require_automation_creation(project_id, creator_fields["creator_id"])
    except PermissionError as exc:
        raise denied("The schedule owner cannot create tasks in the target project.") from exc
