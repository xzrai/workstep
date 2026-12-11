"""Admission for verified signaling devices, independent of workspace access."""
import asyncio
import json
from uuid import uuid4

from sqlalchemy import exists, select
from sqlalchemy.exc import IntegrityError
from workstep_webrtc_signal import SignalingError

from gateway.models import AuditEvent, Device, WebRtcRegistration
from gateway.services.device_approval_policy import device_approval_mode
from gateway.services.errors import GatewayError
from gateway.services.management_scope import device_manager


class WebRtcAdmission:
    def __init__(self):
        # A gateway database is owned by one running instance.
        self.lock = asyncio.Lock()

    async def check(self, database, device_id, name, fingerprint, gateway_fp):
        async with self.lock, database.session.begin() as session:
            registration = select(WebRtcRegistration).where(WebRtcRegistration.device_id == device_id)
            record = await session.scalar(registration.where(WebRtcRegistration.fingerprint == fingerprint))
            if await session.scalar(select(exists(registration.where(
                    WebRtcRegistration.fingerprint != fingerprint,
                    WebRtcRegistration.status != "pending")))):
                raise SignalingError("device_conflict", "Device ID is bound to another key")
            managed = None
            if gateway_fp:
                managed = await session.scalar(select(Device).where(
                    Device.public_key_fingerprint == gateway_fp))
            if record and record.managed_id and (not managed or managed.id != record.managed_id):
                raise SignalingError("device_denied", "Registered device binding required")
            if record is None:
                if managed:
                    status = managed.status
                else:
                    previously_requested = await session.scalar(select(exists(registration)))
                    automatic = await device_approval_mode(session) == "automatic"
                    status = "active" if automatic and not previously_requested else "pending"
                record = WebRtcRegistration(id=str(uuid4()), device_id=device_id, name=name,
                    fingerprint=fingerprint, managed_id=managed.id if managed else None, status=status)
                session.add(record)
            if managed:
                record.managed_id = managed.id
                record.status = managed.status
            status = record.status

        # Commit the pending application before rejecting its signaling connection.
        if status == "pending":
            raise SignalingError("approval_pending", "Device registration is awaiting administrator approval")
        if status != "active":
            raise SignalingError("device_denied", "Device registration is disabled or revoked")


async def pending_registrations(session, search):
    query = select(WebRtcRegistration).where(WebRtcRegistration.status == "pending",
                                             WebRtcRegistration.managed_id.is_(None))
    if search:
        term = f"%{search}%"
        query = query.where(WebRtcRegistration.name.ilike(term) | WebRtcRegistration.device_id.ilike(term))
    claimed = WebRtcRegistration.__table__.alias("claimed")
    query = query.where(~exists(select(1).where(claimed.c.device_id == WebRtcRegistration.device_id,
                                                 claimed.c.status != "pending")))
    rows = await session.scalars(query.order_by(WebRtcRegistration.name, WebRtcRegistration.id))
    return [{"id": row.id, "device_id": row.device_id, "name": row.name} for row in rows]


async def approve_registration(call, registration_id):
    _, actor, allowed = await device_manager(call, mutation=True)
    if allowed is not None:
        raise GatewayError("forbidden", "Platform device management required")
    async with call.database.session.begin() as session:
        record = await session.get(WebRtcRegistration, registration_id, with_for_update=True)
        if record is None or record.managed_id:
            raise GatewayError("not_found", "Registration not found")
        if record.status == "pending":
            record.status = "active"
            try:
                await session.flush()
            except IntegrityError as exc:
                raise GatewayError("conflict", "Device ID already approved for another key") from exc
            session.add(AuditEvent(id=str(uuid4()), user_id=actor.id, action="admin.webrtc_device_approved",
                                   result="success", metadata_json=json.dumps({"device_id": record.device_id})))
