"""Persist direct device registration approvals."""
from alembic import op
import sqlalchemy as sa

revision = "0054_webrtc_registration"
down_revision = "0053_reusable_invitation_links"
branch_labels = depends_on = None


def upgrade():
    op.create_table("webrtc_registrations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("device_id", sa.String(128), nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("managed_id", sa.String(64)),
        sa.Column("status", sa.String(16), nullable=False),
        sa.UniqueConstraint("device_id", "fingerprint"))
    op.create_index("uq_webrtc_claimed_device", "webrtc_registrations", ["device_id"], unique=True,
                    sqlite_where=sa.text("status != 'pending'"), postgresql_where=sa.text("status != 'pending'"))
    op.create_index("ix_webrtc_registrations_status", "webrtc_registrations", ["status"])


def downgrade():
    op.drop_table("webrtc_registrations")
