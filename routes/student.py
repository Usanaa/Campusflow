"""Student portal blueprint (strictly scoped to own records; read-only attendance)."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for

from ai.predictor import analyze_student_attendance_risk
from database import db
from models import (
    Announcement,
    AttendanceRecord,
    AttendanceSession,
    LeaveRequest,
    Notification,
    OnDutyRequest,
    TimetableEntry,
)
from services.attendance_service import (
    compute_student_attendance_summary,
    get_student_subject_breakdown,
    is_status_counted_present,
)
from services.auth_service import (
    get_current_user,
    get_institution_settings,
    record_audit_log,
    role_required,
    save_uploaded_file,
)
from services.chatbot_service import answer_chatbot_query
from services.qr_service import decode_qr_from_bytes, submit_student_qr_attendance

student_bp = Blueprint("student", __name__, url_prefix="/student")

DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]


def _get_student():
    user = get_current_user()
    student = user.student_profile
    if not student:
        abort(403)
    return user, student


@student_bp.route("/dashboard")
@role_required("student")
def dashboard():
    """Student overview: profile, overall attendance %, warning status, announcements."""
    user, student = _get_student()
    settings = get_institution_settings()
    summary = compute_student_attendance_summary(student.id, settings=settings)
    subjects = get_student_subject_breakdown(student.id, settings=settings)
    ai_risk = analyze_student_attendance_risk(student, settings=settings)

    announcements = (
        db.session.query(Announcement)
        .filter(
            Announcement.is_active.is_(True),
            Announcement.target_role.in_(["all", "student"]),
        )
        .order_by(Announcement.created_at.desc())
        .limit(5)
        .all()
    )
    recent_notifications = (
        db.session.query(Notification)
        .filter(Notification.user_id == user.id)
        .order_by(Notification.created_at.desc())
        .limit(5)
        .all()
    )
    active_qr_count = 0
    if student.class_id:
        now_utc = datetime.now(timezone.utc)
        active_qr_count = (
            db.session.query(AttendanceSession.id)
            .filter(
                AttendanceSession.class_id == student.class_id,
                AttendanceSession.is_active.is_(True),
                AttendanceSession.is_finalized.is_(False),
                AttendanceSession.expires_at >= now_utc,
            )
            .count()
        )

    return render_template(
        "student/dashboard.html",
        student=student,
        summary=summary,
        subjects=subjects,
        ai_risk=ai_risk,
        announcements=announcements,
        recent_notifications=recent_notifications,
        active_qr_count=active_qr_count,
    )


@student_bp.route("/attendance")
@role_required("student")
def attendance():
    """Student daily, subject-wise, monthly attendance & active QR session status."""
    _, student = _get_student()
    settings = get_institution_settings()
    summary = compute_student_attendance_summary(student.id, settings=settings)
    subjects = get_student_subject_breakdown(student.id, settings=settings)

    records = (
        db.session.query(AttendanceRecord)
        .join(AttendanceSession, AttendanceRecord.session_id == AttendanceSession.id)
        .filter(AttendanceRecord.student_id == student.id)
        .order_by(AttendanceSession.session_date.desc(), AttendanceSession.period_number.desc())
        .all()
    )

    monthly_map: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for rec in records:
        mkey = rec.session.session_date.strftime("%Y-%m")
        monthly_map[mkey][1] += 1
        if is_status_counted_present(rec.status, settings):
            monthly_map[mkey][0] += 1
    monthly_rows = [
        {
            "month": k,
            "present": v[0],
            "absent": v[1] - v[0],
            "total": v[1],
            "percentage": round((v[0] / v[1]) * 100.0, 2) if v[1] else 0.0,
        }
        for k, v in sorted(monthly_map.items(), reverse=True)
    ]

    active_sessions = []
    if student.class_id:
        now_utc = datetime.now(timezone.utc)
        active_sessions = (
            db.session.query(AttendanceSession)
            .filter(
                AttendanceSession.class_id == student.class_id,
                AttendanceSession.is_active.is_(True),
                AttendanceSession.is_finalized.is_(False),
                AttendanceSession.expires_at >= now_utc,
            )
            .order_by(AttendanceSession.created_at.desc())
            .all()
        )

    return render_template(
        "student/attendance.html",
        student=student,
        summary=summary,
        subjects=subjects,
        monthly_rows=monthly_rows,
        records=records[:100],
        active_sessions=active_sessions,
    )


@student_bp.route("/qr", methods=["GET", "POST"])
@role_required("student")
def qr_submit():
    """Server-side QR image upload or token submission for student attendance."""
    _, student = _get_student()
    result_info = None

    if request.method == "POST":
        qr_file = request.files.get("qr_image")
        manual_token = request.form.get("qr_token", "").strip()
        decoded_token = ""

        if qr_file and qr_file.filename:
            ext = qr_file.filename.rsplit(".", 1)[-1].lower() if "." in qr_file.filename else ""
            if ext not in current_app.config["ALLOWED_QR_EXTENSIONS"]:
                flash("Upload a valid PNG, JPG, JPEG, or WEBP QR code image.", "danger")
                return redirect(url_for("student.qr_submit"))
            raw_bytes = qr_file.read()
            decoded_token = decode_qr_from_bytes(raw_bytes) or ""
            if not decoded_token:
                flash(
                    "Could not detect a readable QR code inside the uploaded image. "
                    "Upload a clearer screenshot/image or paste the decoded QR token below.",
                    "danger",
                )
                return redirect(url_for("student.qr_submit"))
        else:
            decoded_token = manual_token

        ok, message, record = submit_student_qr_attendance(
            student=student, qr_token=decoded_token
        )
        flash(message, "success" if ok else "danger")
        result_info = {"ok": ok, "message": message, "record": record}

    now_utc = datetime.now(timezone.utc)
    active_sessions = (
        db.session.query(AttendanceSession)
        .filter(
            AttendanceSession.class_id == student.class_id,
            AttendanceSession.is_active.is_(True),
            AttendanceSession.is_finalized.is_(False),
            AttendanceSession.expires_at >= now_utc,
        )
        .all()
        if student.class_id
        else []
    )
    return render_template(
        "student/qr_submit.html",
        student=student,
        active_sessions=active_sessions,
        result_info=result_info,
    )


@student_bp.route("/timetable")
@role_required("student")
def timetable():
    """View weekly class timetable with subject and teacher details."""
    _, student = _get_student()
    entries = (
        db.session.query(TimetableEntry)
        .filter(TimetableEntry.class_id == student.class_id)
        .order_by(TimetableEntry.day_of_week.asc(), TimetableEntry.period_number.asc())
        .all()
        if student.class_id
        else []
    )
    return render_template(
        "student/timetable.html",
        student=student,
        entries=entries,
        day_names=DAY_NAMES,
    )


@student_bp.route("/leave", methods=["GET", "POST"])
@role_required("student")
def leave():
    """Apply for leave with optional supporting document and view status/remarks."""
    user, student = _get_student()

    if request.method == "POST":
        sd_str = request.form.get("start_date", "").strip()
        ed_str = request.form.get("end_date", "").strip()
        leave_type = request.form.get("leave_type", "Medical / Personal").strip()
        reason = request.form.get("reason", "").strip()

        try:
            start_d = datetime.strptime(sd_str, "%Y-%m-%d").date()
            end_d = datetime.strptime(ed_str, "%Y-%m-%d").date()
        except ValueError:
            flash("Valid start and end dates are required.", "danger")
            return redirect(url_for("student.leave"))

        if end_d < start_d:
            flash("End date cannot be earlier than start date.", "danger")
            return redirect(url_for("student.leave"))
        if len(reason) < 5:
            flash("Please provide a valid leave reason.", "danger")
            return redirect(url_for("student.leave"))

        doc_path = None
        doc_file = request.files.get("document")
        if doc_file and doc_file.filename:
            try:
                doc_path = save_uploaded_file(
                    doc_file, "leave", current_app.config["ALLOWED_DOC_EXTENSIONS"]
                )
            except ValueError as exc:
                flash(str(exc), "danger")
                return redirect(url_for("student.leave"))

        req_obj = LeaveRequest(
            student_id=student.id,
            start_date=start_d,
            end_date=end_d,
            leave_type=leave_type,
            reason=reason,
            document_path=doc_path,
            status="pending",
        )
        db.session.add(req_obj)
        db.session.flush()
        record_audit_log(
            user_id=user.id,
            action="LEAVE_SUBMITTED",
            entity_type="leave_request",
            entity_id=req_obj.id,
            details=f"Student {student.register_number} submitted leave ({start_d} to {end_d}).",
        )
        db.session.commit()
        flash("Leave request submitted to PostgreSQL for review.", "success")
        return redirect(url_for("student.leave"))

    leaves = (
        db.session.query(LeaveRequest)
        .filter(LeaveRequest.student_id == student.id)
        .order_by(LeaveRequest.created_at.desc())
        .all()
    )
    return render_template("student/leave.html", student=student, leaves=leaves)


@student_bp.route("/on-duty", methods=["GET", "POST"])
@role_required("student")
def on_duty():
    """Apply for On-Duty (OD) with optional supporting document and view status/remarks."""
    user, student = _get_student()

    if request.method == "POST":
        sd_str = request.form.get("start_date", "").strip()
        ed_str = request.form.get("end_date", "").strip()
        event_name = request.form.get("event_name", "").strip()
        organizer = request.form.get("organizer", "").strip()
        reason = request.form.get("reason", "").strip()

        try:
            start_d = datetime.strptime(sd_str, "%Y-%m-%d").date()
            end_d = datetime.strptime(ed_str, "%Y-%m-%d").date()
        except ValueError:
            flash("Valid start and end dates are required.", "danger")
            return redirect(url_for("student.on_duty"))

        if end_d < start_d:
            flash("End date cannot be earlier than start date.", "danger")
            return redirect(url_for("student.on_duty"))
        if not event_name or len(reason) < 5:
            flash("Event name and a clear reason are required.", "danger")
            return redirect(url_for("student.on_duty"))

        doc_path = None
        doc_file = request.files.get("document")
        if doc_file and doc_file.filename:
            try:
                doc_path = save_uploaded_file(
                    doc_file, "od", current_app.config["ALLOWED_DOC_EXTENSIONS"]
                )
            except ValueError as exc:
                flash(str(exc), "danger")
                return redirect(url_for("student.on_duty"))

        req_obj = OnDutyRequest(
            student_id=student.id,
            start_date=start_d,
            end_date=end_d,
            event_name=event_name,
            organizer=organizer,
            reason=reason,
            document_path=doc_path,
            status="pending",
        )
        db.session.add(req_obj)
        db.session.flush()
        record_audit_log(
            user_id=user.id,
            action="OD_SUBMITTED",
            entity_type="on_duty_request",
            entity_id=req_obj.id,
            details=f"Student {student.register_number} submitted OD '{event_name}' ({start_d} to {end_d}).",
        )
        db.session.commit()
        flash("On-Duty (OD) request submitted for review.", "success")
        return redirect(url_for("student.on_duty"))

    ods = (
        db.session.query(OnDutyRequest)
        .filter(OnDutyRequest.student_id == student.id)
        .order_by(OnDutyRequest.created_at.desc())
        .all()
    )
    return render_template("student/on_duty.html", student=student, ods=ods)


@student_bp.route("/ai-insights")
@role_required("student")
def ai_insights():
    """AI attendance predictions & recovery guidance for the signed-in student."""
    _, student = _get_student()
    insight = analyze_student_attendance_risk(student)
    return render_template("student/ai_insights.html", student=student, insight=insight)


@student_bp.route("/chatbot", methods=["GET", "POST"])
@role_required("student")
def chatbot():
    """Student assistant strictly scoped to own PostgreSQL records."""
    user, student = _get_student()
    prompt = ""
    response_data = None
    if request.method == "POST":
        prompt = request.form.get("prompt", "").strip()
        response_data = answer_chatbot_query(user, prompt)
    return render_template(
        "student/chatbot.html", student=student, prompt=prompt, response=response_data
    )


@student_bp.route("/profile")
@role_required("student")
def profile():
    """Student profile page."""
    _, student = _get_student()
    summary = compute_student_attendance_summary(student.id)
    return render_template("student/profile.html", student=student, summary=summary)
