"""Leave and On-Duty (OD) request models."""

from __future__ import annotations

from sqlalchemy import CheckConstraint

from database import db
from models.user import utcnow


class LeaveRequest(db.Model):
    """Student leave application with optional supporting document."""

    __tablename__ = "leave_requests"

    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(
        db.Integer, db.ForeignKey("students.id", ondelete="CASCADE"), nullable=False, index=True
    )
    start_date = db.Column(db.Date, nullable=False)
    end_date = db.Column(db.Date, nullable=False)
    leave_type = db.Column(db.String(40), nullable=False, default="Medical / Personal")
    reason = db.Column(db.Text, nullable=False)
    document_path = db.Column(db.String(255), nullable=True)
    status = db.Column(db.String(20), nullable=False, default="pending", index=True)
    reviewed_by_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    review_remarks = db.Column(db.Text, nullable=True)
    reviewed_at = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    student = db.relationship("Student")
    reviewed_by = db.relationship("User", foreign_keys=[reviewed_by_user_id])

    __table_args__ = (
        CheckConstraint("status IN ('pending', 'approved', 'rejected')", name="ck_leave_status"),
        CheckConstraint("end_date >= start_date", name="ck_leave_dates"),
    )


class OnDutyRequest(db.Model):
    """Student On-Duty (OD) application for academic/institutional events."""

    __tablename__ = "on_duty_requests"

    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(
        db.Integer, db.ForeignKey("students.id", ondelete="CASCADE"), nullable=False, index=True
    )
    start_date = db.Column(db.Date, nullable=False)
    end_date = db.Column(db.Date, nullable=False)
    event_name = db.Column(db.String(160), nullable=False)
    organizer = db.Column(db.String(160), nullable=True)
    reason = db.Column(db.Text, nullable=False)
    document_path = db.Column(db.String(255), nullable=True)
    status = db.Column(db.String(20), nullable=False, default="pending", index=True)
    reviewed_by_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    review_remarks = db.Column(db.Text, nullable=True)
    reviewed_at = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    student = db.relationship("Student")
    reviewed_by = db.relationship("User", foreign_keys=[reviewed_by_user_id])

    __table_args__ = (
        CheckConstraint("status IN ('pending', 'approved', 'rejected')", name="ck_od_status"),
        CheckConstraint("end_date >= start_date", name="ck_od_dates"),
    )
