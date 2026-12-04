"""Keep encrypted credentials for provider grant revocation."""
from alembic import op
import sqlalchemy as sa

revision = "0055_social_revocation"
down_revision = "0054_webrtc_registration"
branch_labels = depends_on = None


def upgrade():
    op.add_column("external_identities", sa.Column("encrypted_revocation_token", sa.Text(), nullable=True))


def downgrade():
    op.drop_column("external_identities", "encrypted_revocation_token")
