"""Attendance session, record, correction, and QR challenge models aligned with campusflow_v2."""

from __future__ import annotations

from sqlalchemy import CheckConstraint, UniqueConstraint

from database import db
from models.user import utcnow


class AttendanceSession(db.Model):
    """Conducted class period session stored in existing `attendance_sessions` table."""

    __tablename__ = "attendance_sessions"

    id = db.Column(db.Integer, primary_key=True)
    subject_id = db.Column(
        db.Integer, db.ForeignKey("subjects.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    teacher_id = db.Column(
        db.Integer, db.ForeignKey("teachers.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    class_id = db.Column(
        db.Integer, db.ForeignKey("classes.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    semester_id = db.Column(
        db.Integer, db.ForeignKey("semesters.id", ondelete="SET NULL"), nullable=True
    )
    session_date = db.Column(db.Date, nullable=False, index=True)
    period_number = db.Column(db.Integer, nullable=False, default=1)
    lecture_topic = db.Column(db.String(160), nullable=False, default="Scheduled Lecture")
    status = db.Column(db.String(20), nullable=False, default="active")
    started_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    paused_at = db.Column(db.DateTime(timezone=True), nullable=True)
    ended_at = db.Column(db.DateTime(timezone=True), nullable=True)
    qr_token = db.Column(db.String(128), unique=True, nullable=True, index=True)
    qr_image_filename = db.Column(db.String(200), nullable=True)
    expires_at = db.Column(db.DateTime(timezone=True), nullable=True)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    is_finalized = db.Column(db.Boolean, nullable=False, default=False)
    finalized_at = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    class_group = db.relationship("ClassGroup")
    subject = db.relationship("Subject")
    teacher = db.relationship("Teacher")
    semester = db.relationship("Semester")
    records = db.relationship(
        "AttendanceRecord",
        back_populates="session",
        lazy="dynamic",
        cascade="all, delete-orphan",
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'paused', 'ended')", name="attendance_sessions_status_check"
        ),
    )

    @property
    def topic(self) -> str:
        return self.lecture_topic

    @topic.setter
    def topic(self, value: str | None) -> None:
        self.lecture_topic = value or "Scheduled Lecture"


class AttendanceRecord(db.Model):
    """Per-student attendance record stored in existing `attendance_records` table."""

    __tablename__ = "attendance_records"

    id = db.Column(db.Integer, primary_key=True)
    session_id = db.Column(
        db.Integer,
        db.ForeignKey("attendance_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    student_id = db.Column(
        db.Integer, db.ForeignKey("students.id", ondelete="CASCADE"), nullable=False, index=True
    )
    subject_id = db.Column(
        db.Integer, db.ForeignKey("subjects.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    attendance_date = db.Column(db.Date, nullable=False, index=True)
    status = db.Column(db.String(12), nullable=False, default="Present")
    marked_via = db.Column(db.String(16), nullable=False, default="qr")
    marked_by_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    marked_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = db.Column(
        db.DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )
    correction_reason = db.Column(db.Text, nullable=True)

    session = db.relationship("AttendanceSession", back_populates="records")
    student = db.relationship("Student")
    subject = db.relationship("Subject")
    marked_by = db.relationship("User", foreign_keys=[marked_by_user_id])

    __table_args__ = (
        UniqueConstraint("session_id", "student_id", name="uq_record_session_student"),
    )


class AttendanceCorrection(db.Model):
    """Existing audit trail table specifically for attendance record modifications."""

    __tablename__ = "attendance_corrections"

    id = db.Column(db.Integer, primary_key=True)
    record_id = db.Column(
        db.Integer,
        db.ForeignKey("attendance_records.id", ondelete="CASCADE"),
        nullable=False,
    )
    corrected_by_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    old_status = db.Column(db.String(12), nullable=False)
    new_status = db.Column(db.String(12), nullable=False)
    reason = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)


class QrChallenge(db.Model):
    """Existing QR challenge nonce/signature tracking table."""

    __tablename__ = "qr_challenges"

    id = db.Column(db.Integer, primary_key=True)
    session_id = db.Column(
        db.Integer,
        db.ForeignKey("attendance_sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    token_nonce = db.Column(db.String(64), unique=True, nullable=False)
    signature = db.Column(db.String(128), nullable=False)
    issued_at = db.Column(db.DateTime(timezone=False), nullable=False, default=utcnow)
    expires_at = db.Column(db.DateTime(timezone=False), nullable=False)
