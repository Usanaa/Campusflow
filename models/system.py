"""Notifications, announcements, policies, predictions, and institutional settings models."""

from __future__ import annotations

from sqlalchemy import CheckConstraint

from database import db
from models.user import utcnow


class Notification(db.Model):
    """In-app notification stored in PostgreSQL."""

    __tablename__ = "notifications"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title = db.Column(db.String(160), nullable=False)
    message = db.Column(db.Text, nullable=False)
    category = db.Column(db.String(40), nullable=False, default="info")
    link_url = db.Column(db.String(255), nullable=True)
    is_read = db.Column(db.Boolean, nullable=False, default=False, index=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow, index=True)

    user = db.relationship("User", back_populates="notifications")


class Announcement(db.Model):
    """Institution-wide or role-targeted academic announcements."""

    __tablename__ = "announcements"

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(180), nullable=False)
    content = db.Column(db.Text, nullable=False)
    target_role = db.Column(db.String(20), nullable=False, default="all")
    created_by_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow, index=True)

    created_by = db.relationship("User", foreign_keys=[created_by_user_id])

    __table_args__ = (
        CheckConstraint(
            "target_role IN ('all', 'teacher', 'student')", name="ck_announcement_target"
        ),
    )


class AttendancePolicy(db.Model):
    """Existing department/institution attendance policy table."""

    __tablename__ = "attendance_policies"

    id = db.Column(db.Integer, primary_key=True)
    department_id = db.Column(
        db.Integer, db.ForeignKey("departments.id", ondelete="CASCADE"), unique=True, nullable=True
    )
    min_percentage = db.Column(db.Float, nullable=False, default=75.0)
    qr_rotation_seconds = db.Column(db.Integer, nullable=False, default=30)
    excused_affects_denominator = db.Column(db.Boolean, nullable=False, default=False)
    updated_at = db.Column(
        db.DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )


class PredictionHistory(db.Model):
    """Existing AI prediction history table."""

    __tablename__ = "prediction_history"

    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(
        db.Integer, db.ForeignKey("students.id", ondelete="CASCADE"), nullable=False
    )
    predicted_next_5_pct = db.Column(db.Float, nullable=True)
    risk_level = db.Column(db.String(24), nullable=False)
    model_mae = db.Column(db.Float, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)


class InstitutionSetting(db.Model):
    """Single-institution configuration and attendance policy stored in PostgreSQL."""

    __tablename__ = "settings"

    id = db.Column(db.Integer, primary_key=True)
    institution_name = db.Column(db.String(180), nullable=False, default="CampusFlow Institute of Technology")
    institution_code = db.Column(db.String(40), nullable=False, default="CFIT")
    institution_email = db.Column(db.String(150), nullable=True)
    institution_phone = db.Column(db.String(40), nullable=True)
    institution_address = db.Column(db.Text, nullable=True)
    attendance_threshold = db.Column(db.Float, nullable=False, default=75.0)
    qr_expiry_minutes = db.Column(db.Integer, nullable=False, default=10)
    count_od_as_present = db.Column(db.Boolean, nullable=False, default=True)
    count_approved_leave_as_present = db.Column(db.Boolean, nullable=False, default=False)
    current_academic_year_id = db.Column(
        db.Integer, db.ForeignKey("academic_years.id", ondelete="SET NULL"), nullable=True
    )
    current_semester_id = db.Column(
        db.Integer, db.ForeignKey("semesters.id", ondelete="SET NULL"), nullable=True
    )
    updated_at = db.Column(
        db.DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    current_academic_year = db.relationship("AcademicYear", foreign_keys=[current_academic_year_id])
    current_semester = db.relationship("Semester", foreign_keys=[current_semester_id])

    __table_args__ = (
        CheckConstraint(
            "attendance_threshold >= 1 AND attendance_threshold <= 100",
            name="ck_settings_threshold",
        ),
        CheckConstraint(
            "qr_expiry_minutes >= 1 AND qr_expiry_minutes <= 180",
            name="ck_settings_qr_expiry",
        ),
    )
