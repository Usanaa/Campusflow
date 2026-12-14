"""User authentication, audit log, and user preference models aligned with campusflow_v2."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import CheckConstraint, Index, text

from database import db


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


class User(db.Model):
    """Centralized single-institution user account for Admin, Teacher, and Student."""

    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    full_name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(150), unique=True, nullable=False, index=True)
    username = db.Column(db.String(80), unique=True, nullable=True, index=True)
    password_hash = db.Column(db.Text, nullable=False)
    role = db.Column(db.String(20), nullable=False, index=True)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    must_change_password = db.Column(db.Boolean, nullable=False, default=False)
    session_version = db.Column(db.Integer, nullable=False, default=1)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = db.Column(
        db.DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )
    last_login_at = db.Column(db.DateTime(timezone=True), nullable=True)

    teacher_profile = db.relationship(
        "Teacher", back_populates="user", uselist=False, cascade="all, delete-orphan"
    )
    student_profile = db.relationship(
        "Student", back_populates="user", uselist=False, cascade="all, delete-orphan"
    )
    notifications = db.relationship(
        "Notification", back_populates="user", lazy="dynamic", cascade="all, delete-orphan"
    )
    preferences = db.relationship(
        "UserPreference", back_populates="user", uselist=False, cascade="all, delete-orphan"
    )
    password_reset_otps = db.relationship(
        "PasswordResetOTP", back_populates="user", lazy="dynamic", cascade="all, delete-orphan"
    )

    __table_args__ = (
        CheckConstraint("role IN ('admin', 'teacher', 'student')", name="users_role_check"),
        Index(
            "uq_single_admin_role",
            "role",
            unique=True,
            postgresql_where=text("role = 'admin'"),
        ),
    )

    def __repr__(self) -> str:
        return f"<User {self.username or self.email} ({self.role})>"


class AuditLog(db.Model):
    """Immutable audit trail matching existing campusflow_v2 audit_logs schema."""

    __tablename__ = "audit_logs"

    id = db.Column(db.Integer, primary_key=True)
    actor_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    event_type = db.Column(db.String(64), nullable=False, index=True)
    severity = db.Column(db.String(16), nullable=False, default="info")
    entity_type = db.Column(db.String(60), nullable=True)
    entity_id = db.Column(db.Integer, nullable=True)
    details = db.Column(db.Text, nullable=False)
    ip_address = db.Column(db.String(64), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow, index=True)

    actor = db.relationship("User", foreign_keys=[actor_user_id])

    __table_args__ = (
        CheckConstraint("severity IN ('info', 'warning', 'critical')", name="audit_logs_severity_check"),
    )

    @property
    def action(self) -> str:
        return self.event_type

    @property
    def user_id(self) -> int | None:
        return self.actor_user_id

    def __repr__(self) -> str:
        return f"<AuditLog {self.event_type} on {self.entity_type}:{self.entity_id}>"


class UserPreference(db.Model):
    """Existing per-user UI and alert preferences table."""

    __tablename__ = "user_preferences"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    theme_mode = db.Column(db.String(10), nullable=False, default="light")
    notify_risk_alerts = db.Column(db.Boolean, nullable=False, default=True)
    updated_at = db.Column(
        db.DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    user = db.relationship("User", back_populates="preferences")

    __table_args__ = (
        CheckConstraint("theme_mode IN ('dark', 'light')", name="user_preferences_theme_mode_check"),
    )


class PasswordResetOTP(db.Model):
    """Hashed, time-limited, single-use OTP challenge for Forgot Password recovery."""

    __tablename__ = "password_reset_otps"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    otp_hash = db.Column(db.String(128), nullable=False)
    request_ip = db.Column(db.String(64), nullable=True)
    attempts = db.Column(db.Integer, nullable=False, default=0)
    max_attempts = db.Column(db.Integer, nullable=False, default=5)
    is_verified = db.Column(db.Boolean, nullable=False, default=False)
    is_used = db.Column(db.Boolean, nullable=False, default=False, index=True)
    verified_at = db.Column(db.DateTime(timezone=True), nullable=True)
    expires_at = db.Column(db.DateTime(timezone=True), nullable=False, index=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow, index=True)

    user = db.relationship("User", back_populates="password_reset_otps")

    __table_args__ = (
        CheckConstraint("attempts >= 0", name="ck_otp_attempts_nonneg"),
        CheckConstraint("max_attempts >= 1", name="ck_otp_max_attempts_pos"),
    )
