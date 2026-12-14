"""Teacher portal blueprint scoped strictly to assigned classes and subjects."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, url_for
from sqlalchemy.exc import IntegrityError

from database import db
from models import (
    Announcement,
    AttendanceRecord,
    AttendanceSession,
    ClassGroup,
    LeaveRequest,
    OnDutyRequest,
    Student,
    StudentEnrollment,
    Subject,
    TeacherSubjectAssignment,
    TimetableEntry,
)
from services.analytics_service import compute_analytics_bundle
from services.attendance_service import (
    apply_approved_request_to_existing_sessions,
    compute_student_attendance_summary,
    correct_attendance_record,
    finalize_attendance_session,
    get_enrolled_students_for_class,
    get_student_subject_breakdown,
    get_students_below_threshold,
    is_status_counted_present,
    normalize_attendance_status,
)
from services.auth_service import (
    create_student_account,
    get_current_user,
    get_institution_settings,
    hash_password,
    record_audit_log,
    role_required,
)
from services.chatbot_service import answer_chatbot_query
from services.notification_service import create_notification
from services.qr_service import (
    DEFAULT_QR_ROTATION_SECONDS,
    ensure_active_qr_challenge,
    rotate_qr_challenge,
)
from services.report_service import (
    build_report_dataset,
    generate_excel_report,
    generate_pdf_report,
)

teacher_bp = Blueprint("teacher", __name__, url_prefix="/teacher")

DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]


def _get_teacher_scope():
    user = get_current_user()
    teacher = user.teacher_profile
    if not teacher:
        abort(403)
    assignments = (
        db.session.query(TeacherSubjectAssignment)
        .filter(
            TeacherSubjectAssignment.teacher_id == teacher.id,
            TeacherSubjectAssignment.is_active.is_(True),
        )
        .all()
    )
    class_ids = {a.class_id for a in assignments}
    subject_ids = {a.subject_id for a in assignments}
    pairs = {(a.class_id, a.subject_id) for a in assignments}
    return user, teacher, assignments, class_ids, subject_ids, pairs


@teacher_bp.route("/dashboard")
@role_required("teacher")
def dashboard():
    """Teacher dashboard showing assigned subjects, classes, today's timetable, and activity."""
    user, teacher, assignments, class_ids, subject_ids, _ = _get_teacher_scope()
    settings = get_institution_settings()
    today = date.today()
    today_weekday = today.weekday()

    today_timetable = (
        db.session.query(TimetableEntry)
        .filter(
            TimetableEntry.teacher_id == teacher.id,
            TimetableEntry.day_of_week == today_weekday,
        )
        .order_by(TimetableEntry.period_number.asc())
        .all()
    )

    total_students = (
        db.session.query(Student.id).filter(Student.class_id.in_(class_ids)).count()
        if class_ids
        else 0
    )

    today_records = (
        db.session.query(AttendanceRecord)
        .join(AttendanceSession, AttendanceRecord.session_id == AttendanceSession.id)
        .filter(
            AttendanceSession.teacher_id == teacher.id,
            AttendanceSession.session_date == today,
        )
        .all()
    )
    today_present = sum(1 for r in today_records if is_status_counted_present(r.status, settings))
    today_total = len(today_records)

    recent_sessions = (
        db.session.query(AttendanceSession)
        .filter(AttendanceSession.teacher_id == teacher.id)
        .order_by(AttendanceSession.session_date.desc(), AttendanceSession.created_at.desc())
        .limit(8)
        .all()
    )
    announcements = (
        db.session.query(Announcement)
        .filter(
            Announcement.is_active.is_(True),
            Announcement.target_role.in_(["all", "teacher"]),
        )
        .order_by(Announcement.created_at.desc())
        .limit(4)
        .all()
    )

    return render_template(
        "teacher/dashboard.html",
        teacher=teacher,
        assignments=assignments,
        assigned_class_count=len(class_ids),
        assigned_subject_count=len(subject_ids),
        total_students=total_students,
        today_present=today_present,
        today_total=today_total,
        today_timetable=today_timetable,
        recent_sessions=recent_sessions,
        announcements=announcements,
        today_name=DAY_NAMES[today_weekday] if today_weekday < len(DAY_NAMES) else "Sunday",
    )


@teacher_bp.route("/classes")
@role_required("teacher")
def classes():
    """List assigned classes and subjects."""
    _, teacher, assignments, _, _, _ = _get_teacher_scope()
    return render_template("teacher/classes.html", teacher=teacher, assignments=assignments)


@teacher_bp.route("/students")
@role_required("teacher")
def students():
    """View students in teacher's assigned classes with attendance percentages."""
    _, _, assignments, class_ids, _, _ = _get_teacher_scope()
    settings = get_institution_settings()
    filter_class_id = request.args.get("class_id", type=int)
    only_low = request.args.get("low") == "1"

    if filter_class_id and filter_class_id not in class_ids:
        abort(403)

    target_classes = {filter_class_id} if filter_class_id else class_ids
    student_list = (
        db.session.query(Student)
        .filter(Student.class_id.in_(target_classes))
        .order_by(Student.roll_number.asc())
        .all()
        if target_classes
        else []
    )

    rows = []
    for s in student_list:
        summary = compute_student_attendance_summary(s.id, settings=settings)
        if only_low and not summary["is_below_threshold"]:
            continue
        rows.append({"student": s, "summary": summary})

    assigned_classes = (
        db.session.query(ClassGroup).filter(ClassGroup.id.in_(class_ids)).order_by(ClassGroup.name).all()
        if class_ids
        else []
    )
    return render_template(
        "teacher/students.html",
        rows=rows,
        assigned_classes=assigned_classes,
        filter_class_id=filter_class_id,
        only_low=only_low,
    )


@teacher_bp.route("/students/add", methods=["GET", "POST"])
@role_required("teacher")
def add_student():
    """Allow teacher to create a Student account strictly within their assigned classes."""
    user, teacher, _, class_ids, _, _ = _get_teacher_scope()
    assigned_classes = (
        db.session.query(ClassGroup).filter(ClassGroup.id.in_(class_ids)).order_by(ClassGroup.name).all()
        if class_ids
        else []
    )

    if request.method == "POST":
        if not class_ids:
            abort(403)
        class_id = request.form.get("class_id", type=int)
        if not class_id or class_id not in class_ids:
            abort(403)
        cls = db.session.get(ClassGroup, class_id)
        if not cls:
            abort(404)

        full_name = request.form.get("full_name", "").strip()
        email = request.form.get("email", "").strip().lower()
        username = request.form.get("username", "").strip().lower()
        register_number = request.form.get("register_number", "").strip().upper()
        password = request.form.get("password", "")
        phone = request.form.get("phone", "").strip()
        guardian_name = request.form.get("guardian_name", "").strip()
        guardian_phone = request.form.get("guardian_phone", "").strip()

        try:
            create_student_account(
                full_name=full_name,
                email=email,
                username=username,
                register_number=register_number,
                password=password,
                department_id=cls.department_id,
                course_id=cls.course_id,
                class_id=cls.id,
                semester_id=cls.semester_id,
                phone=phone,
                guardian_name=guardian_name,
                guardian_phone=guardian_phone,
                actor_user_id=user.id,
                audit_action="TEACHER_CREATED_STUDENT",
            )
            flash(f"Student {register_number} created in {cls.name}-{cls.section}.", "success")
            return redirect(url_for("teacher.students"))
        except ValueError as exc:
            flash(str(exc), "danger")
        except IntegrityError:
            db.session.rollback()
            flash("Username, email, or register number already exists.", "danger")

    return render_template(
        "teacher/student_form.html",
        student=None,
        assigned_classes=assigned_classes,
    )


@teacher_bp.route("/students/<int:student_id>/edit", methods=["GET", "POST"])
@role_required("teacher")
def edit_student(student_id: int):
    """Allow teacher to edit a Student strictly inside their assigned classes."""
    user, _, _, class_ids, _, _ = _get_teacher_scope()
    student = db.session.get(Student, student_id)
    if not student or student.class_id not in class_ids:
        abort(403)
    assigned_classes = (
        db.session.query(ClassGroup).filter(ClassGroup.id.in_(class_ids)).order_by(ClassGroup.name).all()
        if class_ids
        else []
    )

    if request.method == "POST":
        new_class_id = request.form.get("class_id", type=int)
        if not new_class_id or new_class_id not in class_ids:
            abort(403)
        cls = db.session.get(ClassGroup, new_class_id)
        if not cls:
            abort(404)

        student.user.full_name = request.form.get("full_name", "").strip()
        student.user.email = request.form.get("email", "").strip().lower()
        student.user.is_active = request.form.get("is_active") == "1"
        student.roll_number = request.form.get("register_number", "").strip().upper()
        student.class_id = cls.id
        student.department_id = cls.department_id
        student.course_id = cls.course_id
        student.semester_id = cls.semester_id
        student.phone = request.form.get("phone", "").strip()
        student.guardian_name = request.form.get("guardian_name", "").strip()
        student.guardian_phone = request.form.get("guardian_phone", "").strip()

        new_pw = request.form.get("new_password", "").strip()
        if new_pw:
            if len(new_pw) < 6:
                flash("Password reset must be at least 6 characters.", "danger")
                return redirect(url_for("teacher.edit_student", student_id=student.id))
            student.user.password_hash = hash_password(new_pw)

        try:
            existing_enr = (
                db.session.query(StudentEnrollment)
                .filter(
                    StudentEnrollment.student_id == student.id,
                    StudentEnrollment.class_id == cls.id,
                )
                .first()
            )
            if not existing_enr:
                db.session.add(
                    StudentEnrollment(
                        student_id=student.id,
                        class_id=cls.id,
                        semester_id=cls.semester_id,
                        is_active=True,
                    )
                )
            record_audit_log(
                user_id=user.id,
                action="TEACHER_UPDATED_STUDENT",
                entity_type="student",
                entity_id=student.id,
                details=f"Teacher updated student {student.register_number}.",
            )
            db.session.commit()
            flash("Student details updated.", "success")
            return redirect(url_for("teacher.student_detail", student_id=student.id))
        except IntegrityError:
            db.session.rollback()
            flash("Email or register number conflicts with an existing record.", "danger")

    return render_template(
        "teacher/student_form.html",
        student=student,
        assigned_classes=assigned_classes,
    )


@teacher_bp.route("/students/<int:student_id>/toggle", methods=["POST"])
@role_required("teacher")
def toggle_student_access(student_id: int):
    """Activate or deactivate a student strictly within teacher's assigned classes."""
    user, _, _, class_ids, _, _ = _get_teacher_scope()
    student = db.session.get(Student, student_id)
    if not student or student.class_id not in class_ids:
        abort(403)
    student.user.is_active = not student.user.is_active
    state = "activated" if student.user.is_active else "deactivated"
    record_audit_log(
        user_id=user.id,
        action="TEACHER_TOGGLED_STUDENT",
        entity_type="student",
        entity_id=student.id,
        details=f"Teacher {state} student {student.register_number}.",
    )
    db.session.commit()
    flash(f"Student {student.register_number} {state}.", "info")
    return redirect(url_for("teacher.students"))


@teacher_bp.route("/students/<int:student_id>")
@role_required("teacher")
def student_detail(student_id: int):
    """View attendance breakdown and history for a student in teacher's assigned class."""
    _, _, _, class_ids, _, _ = _get_teacher_scope()
    student = db.session.get(Student, student_id)
    if not student or student.class_id not in class_ids:
        abort(403)

    summary = compute_student_attendance_summary(student.id)
    subjects = get_student_subject_breakdown(student.id)
    history = (
        db.session.query(AttendanceRecord)
        .join(AttendanceSession, AttendanceRecord.session_id == AttendanceSession.id)
        .filter(AttendanceRecord.student_id == student.id)
        .order_by(AttendanceSession.session_date.desc(), AttendanceSession.period_number.desc())
        .limit(40)
        .all()
    )
    return render_template(
        "teacher/student_detail.html",
        student=student,
        summary=summary,
        subjects=subjects,
        history=history,
    )


@teacher_bp.route("/attendance/start", methods=["GET", "POST"])
@role_required("teacher")
def start_attendance():
    """Select assigned class & subject, start session, and generate unique QR code."""
    user, teacher, assignments, class_ids, subject_ids, pairs = _get_teacher_scope()
    settings = get_institution_settings()

    if request.method == "POST":
        class_id = request.form.get("class_id", type=int)
        subject_id = request.form.get("subject_id", type=int)
        date_str = request.form.get("session_date", "").strip()
        period_number = request.form.get("period_number", type=int) or 1
        topic = request.form.get("topic", "").strip()
        expiry_minutes = request.form.get("expiry_minutes", type=int) or settings.qr_expiry_minutes

        if (class_id, subject_id) not in pairs:
            flash("Unauthorized: you are only permitted to start sessions for your assigned class and subject.", "danger")
            return redirect(url_for("teacher.start_attendance"))

        try:
            session_date = datetime.strptime(date_str, "%Y-%m-%d").date()
        except ValueError:
            flash("Valid session date is required.", "danger")
            return redirect(url_for("teacher.start_attendance"))

        if not (1 <= expiry_minutes <= 180):
            expiry_minutes = settings.qr_expiry_minutes

        cls = db.session.get(ClassGroup, class_id)
        expires_at = datetime.now(timezone.utc) + timedelta(minutes=expiry_minutes)

        sess = AttendanceSession(
            class_id=class_id,
            subject_id=subject_id,
            teacher_id=teacher.id,
            semester_id=cls.semester_id if cls else None,
            session_date=session_date,
            period_number=period_number,
            lecture_topic=topic or "Scheduled Lecture",
            status="active",
            qr_token=f"CFQR-INIT-{teacher.id}-{period_number}",
            expires_at=expires_at,
            is_active=True,
            is_finalized=False,
        )
        try:
            db.session.add(sess)
            db.session.flush()
            rotate_qr_challenge(
                sess, rotation_seconds=DEFAULT_QR_ROTATION_SECONDS, commit=False
            )
            record_audit_log(
                user_id=user.id,
                action="ATTENDANCE_SESSION_STARTED",
                entity_type="attendance_session",
                entity_id=sess.id,
                details=(
                    f"Teacher {teacher.employee_id} started session #{sess.id} for "
                    f"class {class_id}, subject {subject_id} on {session_date} P{period_number} "
                    f"(30s auto-rotating QR, session expires in {expiry_minutes}m)."
                ),
            )
            db.session.commit()
            flash("Attendance session started with 30-second rotating QR code.", "success")
            return redirect(url_for("teacher.attendance_session", session_id=sess.id))
        except IntegrityError:
            db.session.rollback()
            existing = (
                db.session.query(AttendanceSession)
                .filter(
                    AttendanceSession.class_id == class_id,
                    AttendanceSession.subject_id == subject_id,
                    AttendanceSession.session_date == session_date,
                    AttendanceSession.period_number == period_number,
                )
                .first()
            )
            if existing:
                flash("A session already exists for that class, subject, date, and period. Opened existing session.", "info")
                return redirect(url_for("teacher.attendance_session", session_id=existing.id))
            flash("Could not create attendance session due to a database constraint.", "danger")

    assigned_classes = (
        db.session.query(ClassGroup).filter(ClassGroup.id.in_(class_ids)).order_by(ClassGroup.name).all()
        if class_ids
        else []
    )
    assigned_subjects = (
        db.session.query(Subject).filter(Subject.id.in_(subject_ids)).order_by(Subject.subject_code).all()
        if subject_ids
        else []
    )
    return render_template(
        "teacher/attendance_start.html",
        assignments=assignments,
        assigned_classes=assigned_classes,
        assigned_subjects=assigned_subjects,
        today_str=date.today().strftime("%Y-%m-%d"),
        default_expiry=settings.qr_expiry_minutes,
    )


@teacher_bp.route("/attendance/session/<int:session_id>", methods=["GET", "POST"])
@role_required("teacher")
def attendance_session(session_id: int):
    """Display QR code, live submissions, manual marking, and session finalization."""
    user, teacher, _, _, _, _ = _get_teacher_scope()
    sess = db.session.get(AttendanceSession, session_id)
    if not sess or sess.teacher_id != teacher.id:
        abort(403)

    enrolled_students = get_enrolled_students_for_class(sess.class_id)

    if request.method == "POST":
        action = request.form.get("action", "manual_save")
        if action == "manual_save":
            if sess.is_finalized:
                flash("Session is finalized. Use 'Correct' on individual records to modify with an audit reason.", "warning")
                return redirect(url_for("teacher.attendance_session", session_id=sess.id))

            saved_count = 0
            for stu in enrolled_students:
                canonical_status = normalize_attendance_status(request.form.get(f"status_{stu.id}"))
                if not canonical_status:
                    continue
                rec = (
                    db.session.query(AttendanceRecord)
                    .filter(
                        AttendanceRecord.session_id == sess.id,
                        AttendanceRecord.student_id == stu.id,
                    )
                    .first()
                )
                if rec:
                    rec.status = canonical_status
                    rec.marked_by_user_id = user.id
                else:
                    rec = AttendanceRecord(
                        session_id=sess.id,
                        student_id=stu.id,
                        subject_id=sess.subject_id,
                        attendance_date=sess.session_date,
                        status=canonical_status,
                        marked_via="manual",
                        marked_by_user_id=user.id,
                    )
                    db.session.add(rec)
                saved_count += 1

            record_audit_log(
                user_id=user.id,
                action="MANUAL_ATTENDANCE_SAVED",
                entity_type="attendance_session",
                entity_id=sess.id,
                details=f"Saved manual attendance for {saved_count} student(s) in session #{sess.id}.",
            )
            db.session.commit()
            flash(f"Saved attendance for {saved_count} student(s).", "success")
            return redirect(url_for("teacher.attendance_session", session_id=sess.id))

        elif action == "finalize":
            if sess.is_finalized:
                flash("Session is already finalized.", "info")
            else:
                res = finalize_attendance_session(sess, user.id)
                flash(
                    f"Session finalized. Auto-filled {res['auto_marked']} unmarked student(s); "
                    f"issued {res['low_warnings']} low-attendance warning(s).",
                    "success",
                )
            return redirect(url_for("teacher.attendance_session", session_id=sess.id))

        elif action == "regenerate_qr":
            if sess.is_finalized:
                flash("Cannot regenerate QR for a finalized session.", "danger")
            else:
                settings = get_institution_settings()
                now_utc = datetime.now(timezone.utc)
                sess_exp = sess.expires_at if sess.expires_at and sess.expires_at.tzinfo else (sess.expires_at.replace(tzinfo=timezone.utc) if sess.expires_at else None)
                if not sess_exp or now_utc >= sess_exp:
                    sess.expires_at = now_utc + timedelta(minutes=settings.qr_expiry_minutes)
                sess.is_active = True
                sess.status = "active"
                rotate_qr_challenge(sess, rotation_seconds=DEFAULT_QR_ROTATION_SECONDS, now_utc=now_utc, commit=True)
                flash("Issued a new 30-second QR code and expired the previous token.", "success")
            return redirect(url_for("teacher.attendance_session", session_id=sess.id))

    active_challenge, refresh_seconds = ensure_active_qr_challenge(
        sess, rotation_seconds=DEFAULT_QR_ROTATION_SECONDS
    )

    records = (
        db.session.query(AttendanceRecord)
        .filter(AttendanceRecord.session_id == sess.id)
        .all()
    )
    record_by_student = {r.student_id: r for r in records}
    now_utc = datetime.now(timezone.utc)
    expires_at = sess.expires_at if sess.expires_at.tzinfo else sess.expires_at.replace(tzinfo=timezone.utc)
    is_expired = now_utc > expires_at

    return render_template(
        "teacher/attendance_session.html",
        sess=sess,
        enrolled_students=enrolled_students,
        record_by_student=record_by_student,
        is_expired=is_expired,
        active_challenge=active_challenge,
        refresh_seconds=refresh_seconds,
        rotation_seconds=DEFAULT_QR_ROTATION_SECONDS,
        qr_count=sum(1 for r in records if r.marked_via == "qr"),
        present_count=sum(1 for r in records if (r.status or "").lower() in {"present", "late", "od"}),
    )


@teacher_bp.route("/attendance/history")
@role_required("teacher")
def attendance_history():
    """List past and active sessions conducted by this teacher."""
    _, teacher, _, _, _, _ = _get_teacher_scope()
    sessions = (
        db.session.query(AttendanceSession)
        .filter(AttendanceSession.teacher_id == teacher.id)
        .order_by(AttendanceSession.session_date.desc(), AttendanceSession.period_number.desc())
        .limit(100)
        .all()
    )
    return render_template("teacher/attendance_history.html", sessions=sessions)


@teacher_bp.route("/attendance/correct/<int:record_id>", methods=["GET", "POST"])
@role_required("teacher")
def correct_attendance(record_id: int):
    """Allow teacher to correct attendance for their own session with mandatory reason."""
    user, teacher, _, _, _, _ = _get_teacher_scope()
    rec = db.session.get(AttendanceRecord, record_id)
    if not rec or rec.session.teacher_id != teacher.id:
        abort(403)

    if request.method == "POST":
        new_status = request.form.get("status", "")
        reason = request.form.get("reason", "")
        try:
            correct_attendance_record(
                rec, new_status=new_status, reason=reason, actor_user_id=user.id
            )
            flash("Attendance corrected and logged.", "success")
            return redirect(url_for("teacher.attendance_session", session_id=rec.session_id))
        except ValueError as exc:
            flash(str(exc), "danger")

    return render_template("teacher/attendance_correct.html", record=rec)


@teacher_bp.route("/timetable")
@role_required("teacher")
def timetable():
    """View teacher's assigned weekly timetable."""
    _, teacher, _, _, _, _ = _get_teacher_scope()
    entries = (
        db.session.query(TimetableEntry)
        .filter(TimetableEntry.teacher_id == teacher.id)
        .order_by(TimetableEntry.day_of_week.asc(), TimetableEntry.period_number.asc())
        .all()
    )
    return render_template("teacher/timetable.html", entries=entries, day_names=DAY_NAMES)


@teacher_bp.route("/requests", methods=["GET", "POST"])
@role_required("teacher")
def requests_view():
    """Review Leave & OD requests for students in teacher's assigned classes."""
    user, teacher, _, class_ids, _, _ = _get_teacher_scope()

    if request.method == "POST":
        kind = request.form.get("kind")
        req_id = request.form.get("request_id", type=int)
        decision = request.form.get("decision")
        remarks = request.form.get("remarks", "").strip()

        model_cls = OnDutyRequest if kind == "od" else LeaveRequest
        item = db.session.get(model_cls, req_id)
        if not item or item.student.class_id not in class_ids:
            abort(403)
        if decision not in {"approved", "rejected"}:
            flash("Invalid decision.", "danger")
            return redirect(url_for("teacher.requests_view"))

        item.status = decision
        item.review_remarks = remarks or f"{decision.title()} by {user.full_name}"
        item.reviewed_by_user_id = user.id
        item.reviewed_at = datetime.now(timezone.utc)

        if decision == "approved":
            apply_approved_request_to_existing_sessions(
                student_id=item.student_id,
                start_date=item.start_date,
                end_date=item.end_date,
                kind="od" if kind == "od" else "leave",
                actor_user_id=user.id,
            )

        label = "On-Duty (OD)" if kind == "od" else "Leave"
        create_notification(
            user_id=item.student.user_id,
            title=f"{label} Request {decision.title()}",
            message=(
                f"Your {label} request ({item.start_date} to {item.end_date}) was {decision} "
                f"by {user.full_name}. Remarks: {item.review_remarks}"
            ),
            category="success" if decision == "approved" else "danger",
            link_url="/student/on-duty" if kind == "od" else "/student/leave",
        )
        record_audit_log(
            user_id=user.id,
            action=f"TEACHER_{kind.upper()}_{decision.upper()}",
            entity_type=kind,
            entity_id=item.id,
            details=f"Teacher {teacher.employee_id} {decision} {label} #{item.id}.",
        )
        db.session.commit()
        flash(f"{label} request #{item.id} {decision}.", "success")
        return redirect(url_for("teacher.requests_view"))

    leaves = (
        db.session.query(LeaveRequest)
        .join(Student, LeaveRequest.student_id == Student.id)
        .filter(Student.class_id.in_(class_ids))
        .order_by(LeaveRequest.created_at.desc())
        .all()
        if class_ids
        else []
    )
    ods = (
        db.session.query(OnDutyRequest)
        .join(Student, OnDutyRequest.student_id == Student.id)
        .filter(Student.class_id.in_(class_ids))
        .order_by(OnDutyRequest.created_at.desc())
        .all()
        if class_ids
        else []
    )
    return render_template("teacher/requests.html", leaves=leaves, ods=ods)


@teacher_bp.route("/analytics")
@role_required("teacher")
def analytics():
    """Analytics scoped strictly to teacher's assigned classes."""
    _, _, _, class_ids, _, _ = _get_teacher_scope()
    bundle = compute_analytics_bundle(allowed_class_ids=class_ids)
    return render_template("teacher/analytics.html", bundle=bundle)


@teacher_bp.route("/reports")
@role_required("teacher")
def reports():
    """Generate and export PDF/Excel reports scoped to teacher's assigned classes."""
    _, _, _, class_ids, subject_ids, _ = _get_teacher_scope()
    report_type = request.args.get("report_type", "student")
    class_id = request.args.get("class_id", type=int)
    subject_id = request.args.get("subject_id", type=int)
    month_str = request.args.get("month", "").strip() or None
    export_fmt = request.args.get("export", "").lower()

    if class_id and class_id not in class_ids:
        abort(403)
    if subject_id and subject_id not in subject_ids:
        abort(403)

    title, headers, rows = build_report_dataset(
        report_type=report_type,
        class_id=class_id,
        subject_id=subject_id,
        month_str=month_str,
        allowed_class_ids=class_ids,
    )

    if export_fmt == "pdf":
        buf = generate_pdf_report(title, headers, rows)
        return send_file(
            buf,
            as_attachment=True,
            download_name=f"teacher_{report_type}_report.pdf",
            mimetype="application/pdf",
        )
    if export_fmt == "excel":
        buf = generate_excel_report(title, headers, rows)
        return send_file(
            buf,
            as_attachment=True,
            download_name=f"teacher_{report_type}_report.xlsx",
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    assigned_classes = (
        db.session.query(ClassGroup).filter(ClassGroup.id.in_(class_ids)).order_by(ClassGroup.name).all()
        if class_ids
        else []
    )
    assigned_subjects = (
        db.session.query(Subject).filter(Subject.id.in_(subject_ids)).order_by(Subject.subject_code).all()
        if subject_ids
        else []
    )
    return render_template(
        "teacher/reports.html",
        title=title,
        headers=headers,
        rows=rows,
        assigned_classes=assigned_classes,
        assigned_subjects=assigned_subjects,
        filters={
            "report_type": report_type,
            "class_id": class_id,
            "subject_id": subject_id,
            "month": month_str or "",
        },
    )


@teacher_bp.route("/chatbot", methods=["GET", "POST"])
@role_required("teacher")
def chatbot():
    """Teacher assistant scoped to assigned classes."""
    user = get_current_user()
    prompt = ""
    response_data = None
    if request.method == "POST":
        prompt = request.form.get("prompt", "").strip()
        response_data = answer_chatbot_query(user, prompt)
    return render_template("teacher/chatbot.html", prompt=prompt, response=response_data)
