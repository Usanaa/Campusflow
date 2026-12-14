"""Add session_version to users and password_reset_otps table for OTP password recovery.

Revision ID: 0002_password_reset_otps
Revises: 0001_reconcile_campusflow_v2
Create Date: 2026-12-13 20:55:00
"""

from alembic import op
import sqlalchemy as sa


revision = "0002_password_reset_otps"
down_revision = "0001_reconcile_campusflow_v2"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    insp = sa.inspect(bind)

    if insp.has_table("users"):
        cols = {c["name"] for c in insp.get_columns("users")}
        if "session_version" not in cols:
            op.add_column(
                "users",
                sa.Column("session_version", sa.Integer(), nullable=False, server_default="1"),
            )

    if not insp.has_table("password_reset_otps"):
        op.create_table(
            "password_reset_otps",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("otp_hash", sa.String(length=128), nullable=False),
            sa.Column("request_ip", sa.String(length=64), nullable=True),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="5"),
            sa.Column("is_verified", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("is_used", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            ),
            sa.CheckConstraint("attempts >= 0", name="ck_otp_attempts_nonneg"),
            sa.CheckConstraint("max_attempts >= 1", name="ck_otp_max_attempts_pos"),
        )
        op.create_index("ix_otp_user_id", "password_reset_otps", ["user_id"], unique=False)
        op.create_index("ix_otp_is_used", "password_reset_otps", ["is_used"], unique=False)
        op.create_index("ix_otp_expires_at", "password_reset_otps", ["expires_at"], unique=False)
        op.create_index("ix_otp_created_at", "password_reset_otps", ["created_at"], unique=False)


def downgrade():
    # Intentionally non-destructive: preserve existing data and tables.
    pass
