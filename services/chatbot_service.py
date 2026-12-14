"""Role-scoped PostgreSQL-backed CampusFlow AI Chatbot Service."""

from __future__ import annotations

from datetime import date

from flask import current_app

from ai.predictor import analyze_student_attendance_risk
from database import db
from models import (
    AttendanceSession,
    LeaveRequest,
    OnDutyRequest,
    Student,
    Teacher,
    TeacherSubjectAssignment,
    TimetableEntry,
    User,
)
from services.attendance_service import (
    compute_student_attendance_summary,
    get_student_subject_breakdown,
    get_students_below_threshold,
)
from services.auth_service import get_institution_settings

DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def answer_chatbot_query(user: User, prompt: str) -> dict[str, str]:
    """Answer user questions strictly scoped to their role and PostgreSQL records."""
    text = (prompt or "").strip()
    lowered = text.lower()
    settings = get_institution_settings()
    external_ai_configured = bool(current_app.config.get("OPENAI_API_KEY"))

    if not text:
        return {
            "reply": "Ask me about attendance percentages, timetable, leave/OD status, low-attendance rules, or how to use QR attendance.",
            "source": "CampusFlow Assistant (PostgreSQL)",
            "external_ai_status": "Configured" if external_ai_configured else "Not configured (running live PostgreSQL assistant)",
        }

    # Common institutional rules question
    if any(k in lowered for k in ("rule", "threshold", "policy", "formula", "minimum", "qr")):
        od_rule = "counted as Present" if settings.count_od_as_present else "not counted as Present"
        leave_rule = (
            "counted as Present"
            if settings.count_approved_leave_as_present
            else "recorded as Excused (not counted as Present)"
        )
        reply = (
            f"Institutional Attendance Policy for {settings.institution_name}:\n"
            f"- Minimum threshold: {settings.attendance_threshold}%\n"
            f"- Formula: (Present Periods / Total Conducted Periods) x 100\n"
            f"- Approved On-Duty (OD): {od_rule}\n"
            f"- Approved Leave: {leave_rule}\n"
            f"- QR Expiry Window: {settings.qr_expiry_minutes} minute(s).\n"
            f"Note: Students submit QR attendance via server-side QR image upload or token submission; QR tokens expire automatically and prevent duplicate entries."
        )
        return {
            "reply": reply,
            "source": "CampusFlow Policy Engine (PostgreSQL)",
            "external_ai_status": "Configured" if external_ai_configured else "Local PostgreSQL Mode",
        }

    # Role: STUDENT (strictly own records only)
    if user.role == "student":
        student = user.student_profile
        if not student:
            return {"reply": "Your student profile is not yet linked. Contact the administrator.", "source": "CampusFlow"}

        if any(k in lowered for k in ("attendance", "percent", "percentage", "shortage", "risk", "predict", "subject")):
            summary = compute_student_attendance_summary(student.id, settings=settings)
            risk = analyze_student_attendance_risk(student, settings=settings)
            subjects = get_student_subject_breakdown(student.id, settings=settings)
            subj_lines = "\n".join(
                f"  - {s['subject'].code} ({s['subject'].name}): {s['percentage']}% ({s['present_periods']}/{s['total_conducted']})"
                for s in subjects
            ) or "  - No subject sessions conducted yet."
            pred_str = (
                f"{risk['predicted_percentage']}% (Risk: {risk['risk_level']}, Trend: {risk['trend_direction']})"
                if risk["predicted_percentage"] is not None
                else "Insufficient data for prediction"
            )
            reply = (
                f"Your Actual Attendance ({student.register_number}):\n"
                f"- Overall: {summary['percentage']}% ({summary['present_periods']} present / {summary['total_conducted']} conducted)\n"
                f"- Status: {summary['eligibility_status']} (Threshold: {summary['threshold']}%)\n"
                f"- Classes needed to recover: {summary['shortage_classes_needed']}\n"
                f"- AI Projection (next {risk.get('projection_horizon', 10)} classes): {pred_str}\n"
                f"Subject Breakdown:\n{subj_lines}"
            )
            return {"reply": reply, "source": "Student PostgreSQL Records"}

        if any(k in lowered for k in ("timetable", "schedule", "class", "period", "today")):
            if not student.class_id:
                return {"reply": "You are not assigned to a class yet.", "source": "CampusFlow"}
            today_idx = date.today().weekday()
            entries = (
                db.session.query(TimetableEntry)
                .filter(TimetableEntry.class_id == student.class_id)
                .order_by(TimetableEntry.day_of_week.asc(), TimetableEntry.period_number.asc())
                .all()
            )
            if not entries:
                return {"reply": "No timetable entries have been published for your class yet.", "source": "CampusFlow"}
            if "today" in lowered:
                today_entries = [e for e in entries if e.day_of_week == today_idx]
                if not today_entries:
                    return {"reply": f"No classes scheduled for today ({DAY_NAMES[today_idx]}).", "source": "CampusFlow"}
                lines = "\n".join(
                    f"  - Period {e.period_number} ({e.start_time}-{e.end_time}): {e.subject.code} {e.subject.name} with {e.teacher.user.full_name} [{e.room_number}]"
                    for e in today_entries
                )
                return {"reply": f"Today's Timetable ({DAY_NAMES[today_idx]}):\n{lines}", "source": "Timetable PostgreSQL"}
            lines = "\n".join(
                f"  - {DAY_NAMES[e.day_of_week]} P{e.period_number} ({e.start_time}-{e.end_time}): {e.subject.code} [{e.room_number}]"
                for e in entries[:12]
            )
            return {"reply": f"Your Class Timetable:\n{lines}", "source": "Timetable PostgreSQL"}

        if any(k in lowered for k in ("leave", "od", "on-duty", "on duty", "request", "status")):
            leaves = (
                db.session.query(LeaveRequest)
                .filter(LeaveRequest.student_id == student.id)
                .order_by(LeaveRequest.created_at.desc())
                .limit(5)
                .all()
            )
            ods = (
                db.session.query(OnDutyRequest)
                .filter(OnDutyRequest.student_id == student.id)
                .order_by(OnDutyRequest.created_at.desc())
                .limit(5)
                .all()
            )
            l_txt = "\n".join(f"  - Leave {l.start_date} to {l.end_date}: {l.status.upper()}" for l in leaves) or "  - None"
            o_txt = "\n".join(f"  - OD '{o.event_name}' ({o.start_date} to {o.end_date}): {o.status.upper()}" for o in ods) or "  - None"
            return {
                "reply": f"Your Recent Requests:\nLeave Requests:\n{l_txt}\nOn-Duty Requests:\n{o_txt}",
                "source": "Requests PostgreSQL",
            }

        return {
            "reply": (
                "I can show your attendance percentage, subject breakdown, AI risk projection, "
                "timetable, leave/OD status, and institutional attendance rules. "
                "For privacy, I only access your own records."
            ),
            "source": "CampusFlow Student Assistant",
        }

    # Role: TEACHER (scoped to assigned classes/subjects only)
    if user.role == "teacher":
        teacher = user.teacher_profile
        if not teacher:
            return {"reply": "Your teacher profile is not linked. Contact the administrator.", "source": "CampusFlow"}

        assignments = (
            db.session.query(TeacherSubjectAssignment)
            .filter(
                TeacherSubjectAssignment.teacher_id == teacher.id,
                TeacherSubjectAssignment.is_active.is_(True),
            )
            .all()
        )
        assigned_class_ids = {a.class_id for a in assignments}

        if any(k in lowered for k in ("low", "risk", "warning", "shortage", "below")):
            flagged = []
            for cid in assigned_class_ids:
                flagged.extend(get_students_below_threshold(class_id=cid))
            if not flagged:
                return {"reply": "No students in your assigned classes are currently below the threshold.", "source": "Teacher PostgreSQL"}
            lines = "\n".join(
                f"  - {item['student'].register_number} ({item['student'].user.full_name}): {item['summary']['percentage']}%"
                for item in flagged[:12]
            )
            return {"reply": f"Low-Attendance Students in Your Assigned Classes:\n{lines}", "source": "Teacher PostgreSQL"}

        if any(k in lowered for k in ("timetable", "schedule", "today", "class", "subject")):
            entries = (
                db.session.query(TimetableEntry)
                .filter(TimetableEntry.teacher_id == teacher.id)
                .order_by(TimetableEntry.day_of_week.asc(), TimetableEntry.period_number.asc())
                .all()
            )
            t_lines = "\n".join(
                f"  - {DAY_NAMES[e.day_of_week]} P{e.period_number}: {e.class_group.name}-{e.class_group.section} | {e.subject.code} [{e.room_number}]"
                for e in entries[:12]
            ) or "  - No timetable slots assigned yet."
            return {
                "reply": f"Your Assigned Teaching Timetable:\n{t_lines}",
                "source": "Teacher Timetable PostgreSQL",
            }

        if any(k in lowered for k in ("leave", "od", "pending", "request")):
            pending_leaves = (
                db.session.query(LeaveRequest)
                .join(Student, LeaveRequest.student_id == Student.id)
                .filter(Student.class_id.in_(assigned_class_ids), LeaveRequest.status == "pending")
                .count()
                if assigned_class_ids
                else 0
            )
            pending_ods = (
                db.session.query(OnDutyRequest)
                .join(Student, OnDutyRequest.student_id == Student.id)
                .filter(Student.class_id.in_(assigned_class_ids), OnDutyRequest.status == "pending")
                .count()
                if assigned_class_ids
                else 0
            )
            return {
                "reply": f"Pending Requests for Your Assigned Classes:\n- Leave Requests: {pending_leaves}\n- On-Duty Requests: {pending_ods}",
                "source": "Teacher Requests PostgreSQL",
            }

        return {
            "reply": (
                f"You currently have {len(assignments)} active subject/class assignment(s). "
                "Ask about your timetable, low-attendance students in your classes, pending Leave/OD requests, or attendance rules."
            ),
            "source": "CampusFlow Teacher Assistant",
        }

    # Role: ADMIN
    total_students = db.session.query(Student.id).count()
    total_teachers = db.session.query(Teacher.id).count()
    total_sessions = db.session.query(AttendanceSession.id).count()
    below_count = len(get_students_below_threshold())
    pending_leave = db.session.query(LeaveRequest.id).filter(LeaveRequest.status == "pending").count()
    pending_od = db.session.query(OnDutyRequest.id).filter(OnDutyRequest.status == "pending").count()

    return {
        "reply": (
            f"Admin Live System Summary ({settings.institution_name}):\n"
            f"- Total Students: {total_students}\n"
            f"- Total Teachers: {total_teachers}\n"
            f"- Total Attendance Sessions: {total_sessions}\n"
            f"- Students Below {settings.attendance_threshold}%: {below_count}\n"
            f"- Pending Leave Requests: {pending_leave} | Pending OD Requests: {pending_od}\n"
            "You can manage academics, attendance corrections, timetable, reports, and settings from the Admin sidebar."
        ),
        "source": "Admin PostgreSQL Telemetry",
    }
