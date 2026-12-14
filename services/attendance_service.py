"""Attendance calculation, session finalization, leave/OD policy, and corrections."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import and_, func

from database import db
from models import (
    AttendanceCorrection,
    AttendanceRecord,
    AttendanceSession,
    LeaveRequest,
    OnDutyRequest,
    Student,
    StudentEnrollment,
    Subject,
)
from services.auth_service import get_institution_settings, record_audit_log
from services.notification_service import create_notification

CANONICAL_STATUS_MAP = {
    "present": "Present",
    "absent": "Absent",
    "late": "Late",
    "od": "OD",
    "excused": "Excused",
}


def normalize_attendance_status(raw_status: str | None) -> str | None:
    """Normalize attendance status string to canonical PostgreSQL form."""
    if not raw_status:
        return None
    return CANONICAL_STATUS_MAP.get(raw_status.strip().lower())


def is_status_counted_present(status: str, settings=None) -> bool:
    """Determine if an attendance status counts toward Present Periods under institutional policy."""
    if settings is None:
        settings = get_institution_settings()
    s = (status or "").strip().lower()
    if s in {"present", "late"}:
        return True
    if s == "od":
        return bool(settings.count_od_as_present)
    if s == "excused":
        return bool(settings.count_approved_leave_as_present)
    return False


def get_enrolled_students_for_class(class_id: int | None) -> list[Student]:
    """Return active students assigned to a class either directly or via enrollments."""
    if not class_id:
        return []
    direct_ids = {
        row[0]
        for row in db.session.query(Student.id).filter(Student.class_id == class_id).all()
    }
    enrolled_ids = {
        row[0]
        for row in db.session.query(StudentEnrollment.student_id)
        .filter(
            StudentEnrollment.class_id == class_id,
            StudentEnrollment.is_active.is_(True),
        )
        .all()
    }
    all_ids = direct_ids | enrolled_ids
    if not all_ids:
        return []
    return (
        db.session.query(Student)
        .filter(Student.id.in_(all_ids))
        .order_by(Student.roll_number.asc())
        .all()
    )


def has_approved_od_for_date(student_id: int, target_date: date) -> bool:
    """Return True if student has an approved OD request covering target_date."""
    return (
        db.session.query(OnDutyRequest.id)
        .filter(
            OnDutyRequest.student_id == student_id,
            OnDutyRequest.status == "approved",
            OnDutyRequest.start_date <= target_date,
            OnDutyRequest.end_date >= target_date,
        )
        .first()
        is not None
    )


def has_approved_leave_for_date(student_id: int, target_date: date) -> bool:
    """Return True if student has an approved leave request covering target_date."""
    return (
        db.session.query(LeaveRequest.id)
        .filter(
            LeaveRequest.student_id == student_id,
            LeaveRequest.status == "approved",
            LeaveRequest.start_date <= target_date,
            LeaveRequest.end_date >= target_date,
        )
        .first()
        is not None
    )


def compute_student_attendance_summary(
    student_id: int,
    *,
    subject_id: int | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    settings=None,
) -> dict[str, Any]:
    """Calculate exact attendance metrics from PostgreSQL AttendanceRecord rows."""
    if settings is None:
        settings = get_institution_settings()
    threshold = float(settings.attendance_threshold)

    query = (
        db.session.query(AttendanceRecord)
        .join(AttendanceSession, AttendanceRecord.session_id == AttendanceSession.id)
        .filter(AttendanceRecord.student_id == student_id)
    )
    if subject_id is not None:
        query = query.filter(AttendanceSession.subject_id == subject_id)
    if start_date is not None:
        query = query.filter(AttendanceSession.session_date >= start_date)
    if end_date is not None:
        query = query.filter(AttendanceSession.session_date <= end_date)

    records = query.all()
    total_conducted = len(records)
    present_periods = sum(
        1 for rec in records if is_status_counted_present(rec.status, settings)
    )
    absent_periods = total_conducted - present_periods
    od_periods = sum(1 for rec in records if (rec.status or "").lower() == "od")
    excused_periods = sum(1 for rec in records if (rec.status or "").lower() == "excused")

    if total_conducted == 0:
        percentage = 100.0
        status_label = "No Classes Conducted"
        is_below = False
    else:
        percentage = round((present_periods / total_conducted) * 100.0, 2)
        is_below = percentage < threshold
        status_label = "Below Threshold" if is_below else "Eligible"

    shortage_classes = 0
    if total_conducted > 0 and is_below and threshold < 100.0:
        t = threshold / 100.0
        numerator = t * total_conducted - present_periods
        denominator = 1.0 - t
        if denominator > 0 and numerator > 0:
            shortage_classes = int(-(-numerator // denominator))

    return {
        "total_conducted": total_conducted,
        "present_periods": present_periods,
        "absent_periods": absent_periods,
        "od_periods": od_periods,
        "excused_periods": excused_periods,
        "percentage": percentage,
        "threshold": threshold,
        "is_below_threshold": is_below,
        "eligibility_status": status_label,
        "shortage_classes_needed": shortage_classes,
    }


def get_student_subject_breakdown(student_id: int, settings=None) -> list[dict[str, Any]]:
    """Return subject-wise attendance stats for a student."""
    if settings is None:
        settings = get_institution_settings()
    rows = (
        db.session.query(AttendanceRecord, AttendanceSession, Subject)
        .join(AttendanceSession, AttendanceRecord.session_id == AttendanceSession.id)
        .join(Subject, AttendanceSession.subject_id == Subject.id)
        .filter(AttendanceRecord.student_id == student_id)
        .all()
    )

    by_subject: dict[int, dict[str, Any]] = {}
    for rec, sess, subj in rows:
        bucket = by_subject.setdefault(
            subj.id,
            {
                "subject": subj,
                "total_conducted": 0,
                "present_periods": 0,
                "absent_periods": 0,
            },
        )
        bucket["total_conducted"] += 1
        if is_status_counted_present(rec.status, settings):
            bucket["present_periods"] += 1
        else:
            bucket["absent_periods"] += 1

    threshold = float(settings.attendance_threshold)
    result = []
    for item in by_subject.values():
        total = item["total_conducted"]
        pres = item["present_periods"]
        pct = round((pres / total) * 100.0, 2) if total else 100.0
        item["percentage"] = pct
        item["is_below_threshold"] = total > 0 and pct < threshold
        result.append(item)

    result.sort(key=lambda x: x["subject"].subject_code)
    return result


def finalize_attendance_session(
    session_obj: AttendanceSession, actor_user_id: int
) -> dict[str, int]:
    """Finalize session: fill unmarked enrolled students using OD/Leave policy or Absent."""
    settings = get_institution_settings()
    enrolled = get_enrolled_students_for_class(session_obj.class_id)
    existing_student_ids = {
        r[0]
        for r in db.session.query(AttendanceRecord.student_id)
        .filter(AttendanceRecord.session_id == session_obj.id)
        .all()
    }

    auto_marked = 0
    low_warnings = 0

    for student in enrolled:
        if student.id not in existing_student_ids:
            if has_approved_od_for_date(student.id, session_obj.session_date):
                status = "OD"
                via = "od_policy"
            elif has_approved_leave_for_date(student.id, session_obj.session_date):
                status = "Excused"
                via = "leave_policy"
            else:
                status = "Absent"
                via = "manual"

            rec = AttendanceRecord(
                session_id=session_obj.id,
                student_id=student.id,
                subject_id=session_obj.subject_id,
                attendance_date=session_obj.session_date,
                status=status,
                marked_via=via,
                marked_by_user_id=actor_user_id,
            )
            db.session.add(rec)
            auto_marked += 1

    now_utc = datetime.now(timezone.utc)
    session_obj.is_finalized = True
    session_obj.is_active = False
    session_obj.status = "ended"
    session_obj.ended_at = now_utc
    session_obj.finalized_at = now_utc
    db.session.flush()

    for student in enrolled:
        summary = compute_student_attendance_summary(student.id, settings=settings)
        if summary["total_conducted"] > 0 and summary["is_below_threshold"]:
            create_notification(
                user_id=student.user_id,
                title="Low Attendance Warning",
                message=(
                    f"Your overall attendance is {summary['percentage']}% "
                    f"(below the {summary['threshold']}% institutional threshold)."
                ),
                category="warning",
                link_url="/student/attendance",
            )
            low_warnings += 1

    record_audit_log(
        user_id=actor_user_id,
        action="ATTENDANCE_SESSION_FINALIZED",
        entity_type="attendance_session",
        entity_id=session_obj.id,
        details=(
            f"Finalized session {session_obj.id} for class {session_obj.class_id}, "
            f"subject {session_obj.subject_id} on {session_obj.session_date}. "
            f"Auto-filled {auto_marked} records."
        ),
    )
    db.session.commit()
    return {"auto_marked": auto_marked, "low_warnings": low_warnings}


def correct_attendance_record(
    record: AttendanceRecord,
    *,
    new_status: str,
    reason: str,
    actor_user_id: int,
) -> AttendanceRecord:
    """Correct an attendance record with mandatory audit trail and attendance_corrections log."""
    cleaned_reason = (reason or "").strip()
    if len(cleaned_reason) < 5:
        raise ValueError("A clear correction reason (at least 5 characters) is mandatory.")
    canonical = normalize_attendance_status(new_status)
    if not canonical:
        raise ValueError("Invalid attendance status selected.")

    old_status = record.status
    record.status = canonical
    record.correction_reason = cleaned_reason
    record.marked_by_user_id = actor_user_id

    db.session.add(
        AttendanceCorrection(
            record_id=record.id,
            corrected_by_user_id=actor_user_id,
            old_status=old_status,
            new_status=canonical,
            reason=cleaned_reason,
        )
    )
    record_audit_log(
        user_id=actor_user_id,
        action="ATTENDANCE_CORRECTED",
        entity_type="attendance_record",
        entity_id=record.id,
        details=(
            f"Student ID {record.student_id}, Session ID {record.session_id}: "
            f"{old_status} -> {canonical}. Reason: {cleaned_reason}"
        ),
    )
    create_notification(
        user_id=record.student.user_id,
        title="Attendance Record Updated",
        message=(
            f"Attendance for {record.session.subject.code} on {record.session.session_date} "
            f"was updated from {old_status} to {canonical}."
        ),
        category="info",
        link_url="/student/attendance",
    )
    db.session.commit()
    return record


def get_students_below_threshold(
    *, class_id: int | None = None, department_id: int | None = None
) -> list[dict[str, Any]]:
    """Return all active students currently below institutional attendance threshold."""
    settings = get_institution_settings()
    query = db.session.query(Student)
    if class_id is not None:
        query = query.filter(Student.class_id == class_id)
    if department_id is not None:
        query = query.filter(Student.department_id == department_id)

    students = query.order_by(Student.roll_number.asc()).all()
    flagged = []
    for student in students:
        summary = compute_student_attendance_summary(student.id, settings=settings)
        if summary["total_conducted"] > 0 and summary["is_below_threshold"]:
            flagged.append({"student": student, "summary": summary})
    return flagged


def apply_approved_request_to_existing_sessions(
    *, student_id: int, start_date: date, end_date: date, kind: str, actor_user_id: int
) -> int:
    """Update existing absent records within approved Leave/OD range per policy."""
    new_status = "OD" if kind == "od" else "Excused"
    marked_via = "od_policy" if kind == "od" else "leave_policy"
    rows = (
        db.session.query(AttendanceRecord)
        .join(AttendanceSession, AttendanceRecord.session_id == AttendanceSession.id)
        .filter(
            and_(
                AttendanceRecord.student_id == student_id,
                AttendanceSession.session_date >= start_date,
                AttendanceSession.session_date <= end_date,
                func.lower(AttendanceRecord.status) == "absent",
            )
        )
        .all()
    )
    for rec in rows:
        old_status = rec.status
        rec.status = new_status
        rec.marked_via = marked_via
        rec.correction_reason = f"Updated by approved {kind.upper()} request"
        rec.marked_by_user_id = actor_user_id
        db.session.add(
            AttendanceCorrection(
                record_id=rec.id,
                corrected_by_user_id=actor_user_id,
                old_status=old_status,
                new_status=new_status,
                reason=rec.correction_reason,
            )
        )
    return len(rows)
