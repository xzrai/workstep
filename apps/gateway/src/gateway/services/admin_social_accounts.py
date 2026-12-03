"""Social login bindings visible to user administrators."""
import json
from uuid import uuid4

from sqlalchemy import delete, select, update
from gateway.contracts import GatewayCall
from gateway.models import AuditEvent, AuthSession, DirectoryPerson, ExternalIdentity, User
from gateway.services.errors import GatewayError
from gateway.services.identity import COOKIE_NAME, _now
from gateway.services.login_policy import password_login_enabled, scan_sources

SOCIAL_SOURCES = ("github", "google")


async def social_accounts_for_users(session, user_ids):
    accounts = {}
    if user_ids:
        rows = await session.execute(select(
            ExternalIdentity.user_id, ExternalIdentity.id, ExternalIdentity.source_id,
            ExternalIdentity.display_name,
        ).where(ExternalIdentity.user_id.in_(user_ids), ExternalIdentity.source_id.in_(SOCIAL_SOURCES))
          .order_by(ExternalIdentity.source_id))
        for user_id, binding_id, provider, name in rows:
            accounts.setdefault(user_id, []).append({"id": binding_id, "provider": provider, "display_name": name})
    return accounts


async def unlink_social_account(call: GatewayCall, user_id: str, binding_id: str):
    from gateway.services.identity_api import _user_manager_request
    identity, actor = await _user_manager_request(call, user_id)
    _, auth = await identity.session_user(call.tokens.get(COOKIE_NAME))
    await identity.require_step_up(auth)
    async with call.database.session() as session:
        async with session.begin():
            # Serialize alternative-login checks for simultaneous unlinks of the same user.
            user = await session.scalar(update(User).where(User.id == user_id)
                .values(status=User.status).returning(User))
            if user is None or user.status == "deleted":
                raise GatewayError("not_found", "User unavailable")
            if user.is_recovery or (await identity.super_admin_in_session(session, user_id)
                                    and not await identity.super_admin_in_session(session, actor.id)):
                raise GatewayError("forbidden", "Protected account")
            provider = await session.scalar(delete(ExternalIdentity).where(
                ExternalIdentity.user_id == user_id, ExternalIdentity.id == binding_id,
                ExternalIdentity.source_id.in_(SOCIAL_SOURCES)).returning(ExternalIdentity.source_id))
            if provider is None:
                raise GatewayError("not_found", "Binding unavailable")
            if not (user.password_hash and await password_login_enabled(session)):
                enabled_ids = [source.id for source, _ in await scan_sources(session)]
                inactive = select(DirectoryPerson.id).where(
                    DirectoryPerson.source_id == ExternalIdentity.source_id,
                    DirectoryPerson.subject == ExternalIdentity.subject, DirectoryPerson.active == 0).exists()
                remaining = await session.scalar(select(ExternalIdentity.id).where(
                    ExternalIdentity.user_id == user_id, ExternalIdentity.source_id.in_(enabled_ids), ~inactive).limit(1))
                if not remaining:
                    raise GatewayError("conflict", "At least one login method is required")
            await session.execute(update(AuthSession).where(AuthSession.user_id == user_id,
                AuthSession.authentication_provider == provider, AuthSession.revoked_at.is_(None)).values(revoked_at=_now()))
            session.add(AuditEvent(id=str(uuid4()), action="admin.social_account.unlink", result="success",
                user_id=user_id, initiated_by_user_id=actor.id, actor_username=actor.username,
                metadata_json=json.dumps({"provider": provider, "binding_id": binding_id})))
