"""Admin portal blueprint for single-institution CampusFlow."""

from __future__ import annotations

from datetime import date, datetime, timezone

from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, url_for
from sqlalchemy.exc import IntegrityError

from database import db
from models import (
    AcademicYear,
    Announcement,
    AttendanceRecord,
    AttendanceSession,
    AuditLog,
    ClassGroup,
    Course,
    Department,
    LeaveRequest,
    OnDutyRequest,
    Semester,
    Student,
    StudentEnrollment,
    Subject,
    Teacher,
    TeacherSubjectAssignment,
    TimetableEntry,
    User,
)
from services.analytics_service import compute_analytics_bundle
from services.attendance_service import (
    apply_approved_request_to_existing_sessions,
    compute_student_attendance_summary,
    correct_attendance_record,
    get_student_subject_breakdown,
    get_students_below_threshold,
    is_status_counted_present,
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
from services.report_service import (
    build_report_dataset,
    generate_excel_report,
    generate_pdf_report,
)

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")

DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]


def _parse_date(val: str | None) -> date | None:
    if not val:
        return None
    try:
        return datetime.strptime(val.strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


@admin_bp.route("/dashboard")
@role_required("admin")
def dashboard():
    """Admin dashboard with live PostgreSQL statistics."""
    settings = get_institution_settings()
    today = date.today()

    total_students = db.session.query(Student.id).count()
    total_teachers = db.session.query(Teacher.id).count()
    total_departments = db.session.query(Department.id).count()
    total_courses = db.session.query(Course.id).count()
    total_subjects = db.session.query(Subject.id).count()
    total_classes = db.session.query(ClassGroup.id).count()
    total_sessions = db.session.query(AttendanceSession.id).count()

    today_records = (
        db.session.query(AttendanceRecord)
        .join(AttendanceSession, AttendanceRecord.session_id == AttendanceSession.id)
        .filter(AttendanceSession.session_date == today)
        .all()
    )
    today_total = len(today_records)
    today_present = sum(1 for r in today_records if is_status_counted_present(r.status, settings))
    today_absent = today_total - today_present
    today_pct = round((today_present / today_total) * 100.0, 2) if today_total else 0.0

    all_records = db.session.query(AttendanceRecord).all()
    all_total = len(all_records)
    all_present = sum(1 for r in all_records if is_status_counted_present(r.status, settings))
    overall_pct = round((all_present / all_total) * 100.0, 2) if all_total else 0.0

    low_students = get_students_below_threshold()
    pending_leave = db.session.query(LeaveRequest.id).filter(LeaveRequest.status == "pending").count()
    pending_od = db.session.query(OnDutyRequest.id).filter(OnDutyRequest.status == "pending").count()

    recent_sessions = (
        db.session.query(AttendanceSession)
        .order_by(AttendanceSession.created_at.desc())
        .limit(8)
        .all()
    )
    announcements = (
        db.session.query(Announcement)
        .filter(Announcement.is_active.is_(True))
        .order_by(Announcement.created_at.desc())
        .limit(5)
        .all()
    )

    return render_template(
        "admin/dashboard.html",
        stats={
            "total_students": total_students,
            "total_teachers": total_teachers,
            "total_departments": total_departments,
            "total_courses": total_courses,
            "total_subjects": total_subjects,
            "total_classes": total_classes,
            "total_sessions": total_sessions,
            "today_total": today_total,
            "today_present": today_present,
            "today_absent": today_absent,
            "today_pct": today_pct,
            "overall_pct": overall_pct,
            "below_threshold_count": len(low_students),
            "pending_requests": pending_leave + pending_od,
        },
        low_students=low_students[:6],
        recent_sessions=recent_sessions,
        announcements=announcements,
    )


# ---------------------------------------------------------------------------
# Student Management
# ---------------------------------------------------------------------------
@admin_bp.route("/students")
@role_required("admin")
def students():
    """List, search, and filter students."""
    q_str = request.args.get("q", "").strip()
    dept_id = request.args.get("department_id", type=int)
    class_id = request.args.get("class_id", type=int)

    query = db.session.query(Student).join(User, Student.user_id == User.id)
    if q_str:
        like_pat = f"%{q_str}%"
        query = query.filter(
            (Student.roll_number.ilike(like_pat))
            | (User.full_name.ilike(like_pat))
            | (User.email.ilike(like_pat))
        )
    if dept_id:
        query = query.filter(Student.department_id == dept_id)
    if class_id:
        query = query.filter(Student.class_id == class_id)

    student_list = query.order_by(Student.roll_number.asc()).all()
    settings = get_institution_settings()
    summaries = {
        s.id: compute_student_attendance_summary(s.id, settings=settings) for s in student_list
    }
    return render_template(
        "admin/students.html",
        students=student_list,
        summaries=summaries,
        departments=db.session.query(Department).order_by(Department.name).all(),
        classes=db.session.query(ClassGroup).order_by(ClassGroup.name).all(),
        filters={"q": q_str, "department_id": dept_id, "class_id": class_id},
    )


@admin_bp.route("/students/add", methods=["GET", "POST"])
@role_required("admin")
def add_student():
    """Create a new student user + profile in PostgreSQL."""
    admin_user = get_current_user()
    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        email = request.form.get("email", "").strip().lower()
        username = request.form.get("username", "").strip().lower()
        register_number = request.form.get("register_number", "").strip().upper()
        password = request.form.get("password", "")
        department_id = request.form.get("department_id", type=int)
        course_id = request.form.get("course_id", type=int)
        class_id = request.form.get("class_id", type=int) or None
        semester_id = request.form.get("semester_id", type=int) or None
        phone = request.form.get("phone", "").strip()
        guardian_name = request.form.get("guardian_name", "").strip()
        guardian_phone = request.form.get("guardian_phone", "").strip()

        if not all([full_name, email, username, register_number, password, department_id]):
            flash("All mandatory student fields must be completed.", "danger")
        else:
            try:
                create_student_account(
                    full_name=full_name,
                    email=email,
                    username=username,
                    register_number=register_number,
                    password=password,
                    department_id=department_id,
                    course_id=course_id or None,
                    class_id=class_id,
                    semester_id=semester_id,
                    phone=phone,
                    guardian_name=guardian_name,
                    guardian_phone=guardian_phone,
                    actor_user_id=admin_user.id,
                    audit_action="STUDENT_CREATED",
                )
                flash(f"Student {register_number} added successfully.", "success")
                return redirect(url_for("admin.students"))
            except ValueError as exc:
                flash(str(exc), "danger")
            except IntegrityError:
                db.session.rollback()
                flash("Username, email, or register number already exists.", "danger")

    return render_template(
        "admin/student_form.html",
        student=None,
        departments=db.session.query(Department).order_by(Department.name).all(),
        courses=db.session.query(Course).order_by(Course.name).all(),
        classes=db.session.query(ClassGroup).order_by(ClassGroup.name).all(),
        semesters=db.session.query(Semester).order_by(Semester.number).all(),
    )


@admin_bp.route("/students/<int:student_id>")
@role_required("admin")
def student_detail(student_id: int):
    """View student profile, attendance percentage, and full history."""
    student = db.session.get(Student, student_id)
    if not student:
        abort(404)
    summary = compute_student_attendance_summary(student.id)
    subjects = get_student_subject_breakdown(student.id)
    history = (
        db.session.query(AttendanceRecord)
        .join(AttendanceSession, AttendanceRecord.session_id == AttendanceSession.id)
        .filter(AttendanceRecord.student_id == student.id)
        .order_by(AttendanceSession.session_date.desc(), AttendanceSession.period_number.desc())
        .limit(50)
        .all()
    )
    return render_template(
        "admin/student_detail.html",
        student=student,
        summary=summary,
        subjects=subjects,
        history=history,
    )


@admin_bp.route("/students/<int:student_id>/edit", methods=["GET", "POST"])
@role_required("admin")
def edit_student(student_id: int):
    """Edit student details and academic assignments."""
    admin_user = get_current_user()
    student = db.session.get(Student, student_id)
    if not student:
        abort(404)

    if request.method == "POST":
        student.user.full_name = request.form.get("full_name", "").strip()
        student.user.email = request.form.get("email", "").strip().lower()
        student.user.is_active = request.form.get("is_active") == "1"
        student.roll_number = request.form.get("register_number", "").strip().upper()
        student.department_id = request.form.get("department_id", type=int) or None
        student.course_id = request.form.get("course_id", type=int) or None
        student.class_id = request.form.get("class_id", type=int) or None
        student.semester_id = request.form.get("semester_id", type=int) or None
        student.phone = request.form.get("phone", "").strip()
        student.guardian_name = request.form.get("guardian_name", "").strip()
        student.guardian_phone = request.form.get("guardian_phone", "").strip()

        new_pw = request.form.get("new_password", "").strip()
        if new_pw:
            if len(new_pw) < 6:
                flash("Password reset must be at least 6 characters.", "danger")
                return redirect(url_for("admin.edit_student", student_id=student.id))
            student.user.password_hash = hash_password(new_pw)

        try:
            if student.class_id:
                existing_enr = (
                    db.session.query(StudentEnrollment)
                    .filter(
                        StudentEnrollment.student_id == student.id,
                        StudentEnrollment.class_id == student.class_id,
                    )
                    .first()
                )
                if not existing_enr:
                    db.session.add(
                        StudentEnrollment(
                            student_id=student.id,
                            class_id=student.class_id,
                            semester_id=student.semester_id,
                            is_active=True,
                        )
                    )
            record_audit_log(
                user_id=admin_user.id,
                action="STUDENT_UPDATED",
                entity_type="student",
                entity_id=student.id,
                details=f"Updated student {student.register_number}.",
            )
            db.session.commit()
            flash("Student details updated.", "success")
            return redirect(url_for("admin.student_detail", student_id=student.id))
        except IntegrityError:
            db.session.rollback()
            flash("Email or register number conflicts with an existing record.", "danger")

    return render_template(
        "admin/student_form.html",
        student=student,
        departments=db.session.query(Department).order_by(Department.name).all(),
        courses=db.session.query(Course).order_by(Course.name).all(),
        classes=db.session.query(ClassGroup).order_by(ClassGroup.name).all(),
        semesters=db.session.query(Semester).order_by(Semester.number).all(),
    )


@admin_bp.route("/students/<int:student_id>/toggle", methods=["POST"])
@role_required("admin")
def toggle_student_access(student_id: int):
    """Activate or deactivate a student account."""
    admin_user = get_current_user()
    student = db.session.get(Student, student_id)
    if not student:
        abort(404)
    student.user.is_active = not student.user.is_active
    state = "activated" if student.user.is_active else "deactivated"
    record_audit_log(
        user_id=admin_user.id,
        action="STUDENT_ACCESS_TOGGLED",
        entity_type="student",
        entity_id=student.id,
        details=f"Student {student.register_number} access {state}.",
    )
    db.session.commit()
    flash(f"Student {student.register_number} {state}.", "info")
    return redirect(url_for("admin.students"))


@admin_bp.route("/students/<int:student_id>/delete", methods=["GET", "POST"])
@role_required("admin")
def delete_student(student_id: int):
    """Confirm and delete a student account."""
    admin_user = get_current_user()
    student = db.session.get(Student, student_id)
    if not student:
        abort(404)

    if request.method == "POST":
        reg = student.register_number
        name = student.user.full_name
        user_obj = student.user
        db.session.delete(user_obj)
        record_audit_log(
            user_id=admin_user.id,
            action="STUDENT_DELETED",
            entity_type="student",
            entity_id=student_id,
            details=f"Deleted student {reg} ({name}).",
        )
        db.session.commit()
        flash(f"Student {reg} removed from PostgreSQL.", "info")
        return redirect(url_for("admin.students"))

    return render_template("admin/student_delete_confirm.html", student=student)


# ---------------------------------------------------------------------------
# Teacher Management
# ---------------------------------------------------------------------------
@admin_bp.route("/teachers")
@role_required("admin")
def teachers():
    """List and search teachers."""
    q_str = request.args.get("q", "").strip()
    query = db.session.query(Teacher).join(User, Teacher.user_id == User.id)
    if q_str:
        pat = f"%{q_str}%"
        query = query.filter(
            (Teacher.employee_code.ilike(pat))
            | (User.full_name.ilike(pat))
            | (User.email.ilike(pat))
        )
    teacher_list = query.order_by(Teacher.employee_code.asc()).all()
    return render_template("admin/teachers.html", teachers=teacher_list, q=q_str)


@admin_bp.route("/teachers/add", methods=["GET", "POST"])
@role_required("admin")
def add_teacher():
    """Add a new teacher account and profile."""
    admin_user = get_current_user()
    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        email = request.form.get("email", "").strip().lower()
        username = request.form.get("username", "").strip().lower()
        employee_id = request.form.get("employee_id", "").strip().upper()
        password = request.form.get("password", "")
        department_id = request.form.get("department_id", type=int)
        designation = request.form.get("designation", "").strip() or "Assistant Professor"
        phone = request.form.get("phone", "").strip()

        if not all([full_name, email, username, employee_id, password, department_id]):
            flash("All required teacher fields must be filled.", "danger")
        elif len(password) < 6:
            flash("Initial password must be at least 6 characters.", "danger")
        else:
            try:
                user = User(
                    full_name=full_name,
                    email=email,
                    username=username,
                    password_hash=hash_password(password),
                    role="teacher",
                    is_active=True,
                )
                db.session.add(user)
                db.session.flush()
                teacher = Teacher(
                    user_id=user.id,
                    employee_code=employee_id,
                    department_id=department_id,
                    designation=designation,
                    phone=phone,
                )
                db.session.add(teacher)
                db.session.flush()
                record_audit_log(
                    user_id=admin_user.id,
                    action="TEACHER_CREATED",
                    entity_type="teacher",
                    entity_id=teacher.id,
                    details=f"Added teacher {employee_id} ({full_name}).",
                )
                db.session.commit()
                flash(f"Teacher {employee_id} created successfully.", "success")
                return redirect(url_for("admin.teachers"))
            except IntegrityError:
                db.session.rollback()
                flash("Username, email, or employee ID already exists.", "danger")

    return render_template(
        "admin/teacher_form.html",
        teacher=None,
        departments=db.session.query(Department).order_by(Department.name).all(),
    )


@admin_bp.route("/teachers/<int:teacher_id>")
@role_required("admin")
def teacher_detail(teacher_id: int):
    """View teacher assignments and session activity."""
    teacher = db.session.get(Teacher, teacher_id)
    if not teacher:
        abort(404)
    assignments = teacher.assignments.all()
    sessions = (
        db.session.query(AttendanceSession)
        .filter(AttendanceSession.teacher_id == teacher.id)
        .order_by(AttendanceSession.session_date.desc(), AttendanceSession.period_number.desc())
        .limit(20)
        .all()
    )
    return render_template(
        "admin/teacher_detail.html",
        teacher=teacher,
        assignments=assignments,
        sessions=sessions,
        subjects=db.session.query(Subject).order_by(Subject.subject_code).all(),
        classes=db.session.query(ClassGroup).order_by(ClassGroup.name).all(),
        semesters=db.session.query(Semester).order_by(Semester.number).all(),
    )


@admin_bp.route("/teachers/<int:teacher_id>/edit", methods=["GET", "POST"])
@role_required("admin")
def edit_teacher(teacher_id: int):
    """Edit teacher details."""
    admin_user = get_current_user()
    teacher = db.session.get(Teacher, teacher_id)
    if not teacher:
        abort(404)

    if request.method == "POST":
        teacher.user.full_name = request.form.get("full_name", "").strip()
        teacher.user.email = request.form.get("email", "").strip().lower()
        teacher.user.is_active = request.form.get("is_active") == "1"
        teacher.employee_code = request.form.get("employee_id", "").strip().upper()
        teacher.department_id = request.form.get("department_id", type=int)
        teacher.designation = request.form.get("designation", "").strip() or "Assistant Professor"
        teacher.phone = request.form.get("phone", "").strip()

        new_pw = request.form.get("new_password", "").strip()
        if new_pw:
            if len(new_pw) < 6:
                flash("Password reset must be at least 6 characters.", "danger")
                return redirect(url_for("admin.edit_teacher", teacher_id=teacher.id))
            teacher.user.password_hash = hash_password(new_pw)

        try:
            record_audit_log(
                user_id=admin_user.id,
                action="TEACHER_UPDATED",
                entity_type="teacher",
                entity_id=teacher.id,
                details=f"Updated teacher {teacher.employee_id}.",
            )
            db.session.commit()
            flash("Teacher updated successfully.", "success")
            return redirect(url_for("admin.teacher_detail", teacher_id=teacher.id))
        except IntegrityError:
            db.session.rollback()
            flash("Email or employee ID already exists.", "danger")

    return render_template(
        "admin/teacher_form.html",
        teacher=teacher,
        departments=db.session.query(Department).order_by(Department.name).all(),
    )


@admin_bp.route("/teachers/<int:teacher_id>/toggle", methods=["POST"])
@role_required("admin")
def toggle_teacher_access(teacher_id: int):
    """Activate or deactivate a teacher account."""
    admin_user = get_current_user()
    teacher = db.session.get(Teacher, teacher_id)
    if not teacher:
        abort(404)
    teacher.user.is_active = not teacher.user.is_active
    state = "activated" if teacher.user.is_active else "deactivated"
    record_audit_log(
        user_id=admin_user.id,
        action="TEACHER_ACCESS_TOGGLED",
        entity_type="teacher",
        entity_id=teacher.id,
        details=f"Teacher {teacher.employee_id} access {state}.",
    )
    db.session.commit()
    flash(f"Teacher {teacher.employee_id} {state}.", "info")
    return redirect(url_for("admin.teachers"))


# ---------------------------------------------------------------------------
# Academic Management
# ---------------------------------------------------------------------------
@admin_bp.route("/academics", methods=["GET", "POST"])
@role_required("admin")
def academics():
    """Manage departments, courses, academic years, semesters, classes, subjects, assignments, and enrollments."""
    admin_user = get_current_user()

    if request.method == "POST":
        action = request.form.get("action", "")
        try:
            if action == "add_department":
                dept = Department(
                    code=request.form.get("code", "").strip().upper(),
                    name=request.form.get("name", "").strip(),
                    description=request.form.get("description", "").strip(),
                )
                db.session.add(dept)
                db.session.commit()
                flash(f"Department {dept.code} added.", "success")

            elif action == "add_course":
                course = Course(
                    department_id=request.form.get("department_id", type=int),
                    code=request.form.get("code", "").strip().upper(),
                    name=request.form.get("name", "").strip(),
                    duration_years=request.form.get("duration_years", type=int) or 4,
                )
                db.session.add(course)
                db.session.commit()
                flash(f"Course {course.code} added.", "success")

            elif action == "add_academic_year":
                sd = _parse_date(request.form.get("start_date"))
                ed = _parse_date(request.form.get("end_date"))
                if not sd or not ed or ed <= sd:
                    flash("Valid start and end dates are required.", "danger")
                else:
                    ay = AcademicYear(
                        name=request.form.get("name", "").strip(),
                        start_date=sd,
                        end_date=ed,
                        is_current=request.form.get("is_current") == "1",
                    )
                    if ay.is_current:
                        db.session.query(AcademicYear).update({"is_current": False})
                    db.session.add(ay)
                    db.session.commit()
                    flash(f"Academic Year {ay.name} saved.", "success")

            elif action == "add_semester":
                sd = _parse_date(request.form.get("start_date"))
                ed = _parse_date(request.form.get("end_date"))
                if not sd or not ed or ed <= sd:
                    flash("Valid semester dates are required.", "danger")
                else:
                    sem = Semester(
                        academic_year_id=request.form.get("academic_year_id", type=int),
                        name=request.form.get("name", "").strip(),
                        number=request.form.get("number", type=int) or 1,
                        start_date=sd,
                        end_date=ed,
                        is_current=request.form.get("is_current") == "1",
                    )
                    if sem.is_current:
                        db.session.query(Semester).update({"is_current": False})
                    db.session.add(sem)
                    db.session.commit()
                    flash(f"Semester {sem.name} saved.", "success")

            elif action == "add_class":
                batch_y = request.form.get("batch_year", type=int) or 2026
                cls = ClassGroup(
                    name=request.form.get("name", "").strip(),
                    section=request.form.get("section", "A").strip().upper(),
                    batch_year=batch_y,
                    year=1,
                    semester=1,
                    academic_year=f"{batch_y}-{batch_y + 1}",
                    department_id=request.form.get("department_id", type=int),
                    course_id=request.form.get("course_id", type=int) or None,
                    semester_id=request.form.get("semester_id", type=int) or None,
                )
                db.session.add(cls)
                db.session.commit()
                flash(f"Class {cls.name}-{cls.section} added.", "success")

            elif action == "add_subject":
                subj = Subject(
                    subject_code=request.form.get("code", "").strip().upper(),
                    subject_name=request.form.get("name", "").strip(),
                    credits=request.form.get("credits", type=int) or 3,
                    department_id=request.form.get("department_id", type=int),
                    course_id=request.form.get("course_id", type=int) or None,
                    semester_id=request.form.get("semester_id", type=int) or None,
                    semester=1,
                    academic_year="2026-2027",
                )
                db.session.add(subj)
                db.session.commit()
                flash(f"Subject {subj.code} added.", "success")

            elif action == "assign_teacher":
                assignment = TeacherSubjectAssignment(
                    teacher_id=request.form.get("teacher_id", type=int),
                    subject_id=request.form.get("subject_id", type=int),
                    class_id=request.form.get("class_id", type=int),
                    semester_id=request.form.get("semester_id", type=int) or None,
                    is_active=True,
                )
                db.session.add(assignment)
                record_audit_log(
                    user_id=admin_user.id,
                    action="TEACHER_ASSIGNED",
                    entity_type="teacher_subject_assignment",
                    entity_id=None,
                    details=(
                        f"Assigned teacher {assignment.teacher_id} to subject "
                        f"{assignment.subject_id} for class {assignment.class_id}."
                    ),
                )
                db.session.commit()
                flash("Teacher assigned to subject and class.", "success")

            elif action == "delete_assignment":
                aid = request.form.get("assignment_id", type=int)
                a = db.session.get(TeacherSubjectAssignment, aid)
                if a:
                    db.session.delete(a)
                    db.session.commit()
                    flash("Assignment removed.", "info")

            elif action == "enroll_student":
                stu_id = request.form.get("student_id", type=int)
                cls_id = request.form.get("class_id", type=int)
                sem_id = request.form.get("semester_id", type=int) or None
                ay_id = request.form.get("academic_year_id", type=int) or None
                stu = db.session.get(Student, stu_id)
                if stu:
                    stu.class_id = cls_id
                    if sem_id:
                        stu.semester_id = sem_id
                    enr = StudentEnrollment(
                        student_id=stu_id,
                        class_id=cls_id,
                        academic_year_id=ay_id,
                        semester_id=sem_id,
                        is_active=True,
                    )
                    db.session.add(enr)
                    db.session.commit()
                    flash(f"Enrolled student {stu.register_number} into class.", "success")

            return redirect(url_for("admin.academics"))
        except IntegrityError:
            db.session.rollback()
            flash("Duplicate or conflicting academic record prevented by PostgreSQL.", "danger")
        except Exception as exc:
            db.session.rollback()
            flash(f"Could not save academic entry: {exc}", "danger")

    return render_template(
        "admin/academics.html",
        departments=db.session.query(Department).order_by(Department.code).all(),
        courses=db.session.query(Course).order_by(Course.code).all(),
        academic_years=db.session.query(AcademicYear).order_by(AcademicYear.start_date.desc()).all(),
        semesters=db.session.query(Semester).order_by(Semester.number).all(),
        classes=db.session.query(ClassGroup).order_by(ClassGroup.name).all(),
        subjects=db.session.query(Subject).order_by(Subject.subject_code).all(),
        teachers=db.session.query(Teacher).order_by(Teacher.employee_code).all(),
        students=db.session.query(Student).order_by(Student.roll_number).all(),
        assignments=db.session.query(TeacherSubjectAssignment).all(),
        enrollments=db.session.query(StudentEnrollment).order_by(StudentEnrollment.enrolled_at.desc()).limit(50).all(),
    )


# ---------------------------------------------------------------------------
# Timetable Management
# ---------------------------------------------------------------------------
@admin_bp.route("/timetable", methods=["GET", "POST"])
@role_required("admin")
def timetable():
    """Create, edit, and validate conflict-free timetable entries."""
    admin_user = get_current_user()
    edit_id = request.args.get("edit_id", type=int)
    edit_entry = db.session.get(TimetableEntry, edit_id) if edit_id else None

    if request.method == "POST":
        action = request.form.get("action", "save")
        if action == "delete":
            eid = request.form.get("entry_id", type=int)
            entry = db.session.get(TimetableEntry, eid)
            if entry:
                db.session.delete(entry)
                db.session.commit()
                flash("Timetable slot deleted.", "info")
            return redirect(url_for("admin.timetable"))

        entry_id = request.form.get("entry_id", type=int)
        class_id = request.form.get("class_id", type=int)
        subject_id = request.form.get("subject_id", type=int)
        teacher_id = request.form.get("teacher_id", type=int)
        day_of_week = request.form.get("day_of_week", type=int)
        period_number = request.form.get("period_number", type=int)
        start_time = request.form.get("start_time", "").strip()
        end_time = request.form.get("end_time", "").strip()
        room_number = request.form.get("room_number", "").strip() or "Room 101"

        # Check explicit conflicts (class slot, teacher slot, room slot)
        class_conflict = (
            db.session.query(TimetableEntry)
            .filter(
                TimetableEntry.class_id == class_id,
                TimetableEntry.day_of_week == day_of_week,
                TimetableEntry.period_number == period_number,
                TimetableEntry.id != (entry_id or -1),
            )
            .first()
        )
        teacher_conflict = (
            db.session.query(TimetableEntry)
            .filter(
                TimetableEntry.teacher_id == teacher_id,
                TimetableEntry.day_of_week == day_of_week,
                TimetableEntry.period_number == period_number,
                TimetableEntry.id != (entry_id or -1),
            )
            .first()
        )
        room_conflict = (
            db.session.query(TimetableEntry)
            .filter(
                TimetableEntry.room == room_number,
                TimetableEntry.day_of_week == day_of_week,
                TimetableEntry.period_number == period_number,
                TimetableEntry.id != (entry_id or -1),
            )
            .first()
        )

        if class_conflict:
            flash("Timetable conflict: that class already has a period in this slot.", "danger")
        elif teacher_conflict:
            flash("Timetable conflict: that teacher is already scheduled in this slot.", "danger")
        elif room_conflict:
            flash(f"Timetable conflict: room '{room_number}' is already occupied in this slot.", "danger")
        else:
            if entry_id:
                entry = db.session.get(TimetableEntry, entry_id)
                if not entry:
                    abort(404)
            else:
                entry = TimetableEntry()
                db.session.add(entry)

            entry.class_id = class_id
            entry.subject_id = subject_id
            entry.teacher_id = teacher_id
            entry.day_of_week = day_of_week
            entry.period_number = period_number
            entry.start_time = start_time
            entry.end_time = end_time
            entry.room = room_number
            record_audit_log(
                user_id=admin_user.id,
                action="TIMETABLE_SAVED",
                entity_type="timetable",
                entity_id=entry.id,
                details=f"Timetable slot saved for class {class_id} day {day_of_week} P{period_number}.",
            )
            db.session.commit()
            flash("Timetable entry saved without conflicts.", "success")
            return redirect(url_for("admin.timetable"))

    class_filter = request.args.get("class_id", type=int)
    q = db.session.query(TimetableEntry)
    if class_filter:
        q = q.filter(TimetableEntry.class_id == class_filter)
    entries = q.order_by(TimetableEntry.day_of_week, TimetableEntry.period_number).all()

    return render_template(
        "admin/timetable.html",
        entries=entries,
        edit_entry=edit_entry,
        day_names=DAY_NAMES,
        class_filter=class_filter,
        classes=db.session.query(ClassGroup).order_by(ClassGroup.name).all(),
        subjects=db.session.query(Subject).order_by(Subject.subject_code).all(),
        teachers=db.session.query(Teacher).order_by(Teacher.employee_code).all(),
    )


# ---------------------------------------------------------------------------
# Attendance Management
# ---------------------------------------------------------------------------
@admin_bp.route("/attendance")
@role_required("admin")
def attendance():
    """Filter and inspect all attendance sessions and records."""
    filter_date = _parse_date(request.args.get("date"))
    dept_id = request.args.get("department_id", type=int)
    class_id = request.args.get("class_id", type=int)
    subject_id = request.args.get("subject_id", type=int)

    q = (
        db.session.query(AttendanceSession)
        .join(ClassGroup, AttendanceSession.class_id == ClassGroup.id)
    )
    if filter_date:
        q = q.filter(AttendanceSession.session_date == filter_date)
    if dept_id:
        q = q.filter(ClassGroup.department_id == dept_id)
    if class_id:
        q = q.filter(AttendanceSession.class_id == class_id)
    if subject_id:
        q = q.filter(AttendanceSession.subject_id == subject_id)

    sessions = q.order_by(
        AttendanceSession.session_date.desc(), AttendanceSession.period_number.desc()
    ).limit(100).all()

    return render_template(
        "admin/attendance.html",
        sessions=sessions,
        departments=db.session.query(Department).order_by(Department.name).all(),
        classes=db.session.query(ClassGroup).order_by(ClassGroup.name).all(),
        subjects=db.session.query(Subject).order_by(Subject.subject_code).all(),
        filters={
            "date": request.args.get("date", ""),
            "department_id": dept_id,
            "class_id": class_id,
            "subject_id": subject_id,
        },
    )


@admin_bp.route("/attendance/session/<int:session_id>")
@role_required("admin")
def attendance_session_detail(session_id: int):
    """View present and absent student records for a session."""
    sess = db.session.get(AttendanceSession, session_id)
    if not sess:
        abort(404)
    records = (
        db.session.query(AttendanceRecord)
        .join(Student, AttendanceRecord.student_id == Student.id)
        .filter(AttendanceRecord.session_id == sess.id)
        .order_by(Student.roll_number.asc())
        .all()
    )
    return render_template(
        "admin/attendance_session_detail.html",
        sess=sess,
        records=records,
    )


@admin_bp.route("/attendance/correct/<int:record_id>", methods=["GET", "POST"])
@role_required("admin")
def correct_attendance(record_id: int):
    """Admin correction of an attendance record with mandatory audit trail."""
    admin_user = get_current_user()
    rec = db.session.get(AttendanceRecord, record_id)
    if not rec:
        abort(404)

    if request.method == "POST":
        new_status = request.form.get("status", "")
        reason = request.form.get("reason", "")
        try:
            correct_attendance_record(
                rec, new_status=new_status, reason=reason, actor_user_id=admin_user.id
            )
            flash("Attendance record corrected and logged in audit trail.", "success")
            return redirect(url_for("admin.attendance_session_detail", session_id=rec.session_id))
        except ValueError as exc:
            flash(str(exc), "danger")

    return render_template("admin/attendance_correct.html", record=rec)


# ---------------------------------------------------------------------------
# Leave & On-Duty Requests
# ---------------------------------------------------------------------------
@admin_bp.route("/requests", methods=["GET", "POST"])
@role_required("admin")
def requests_view():
    """Review and approve/reject student Leave and OD requests."""
    admin_user = get_current_user()

    if request.method == "POST":
        kind = request.form.get("kind")
        req_id = request.form.get("request_id", type=int)
        decision = request.form.get("decision")
        remarks = request.form.get("remarks", "").strip()

        model_cls = OnDutyRequest if kind == "od" else LeaveRequest
        item = db.session.get(model_cls, req_id)
        if not item:
            abort(404)
        if decision not in {"approved", "rejected"}:
            flash("Invalid decision.", "danger")
            return redirect(url_for("admin.requests_view"))

        item.status = decision
        item.review_remarks = remarks or f"{decision.title()} by Administrator"
        item.reviewed_by_user_id = admin_user.id
        item.reviewed_at = datetime.now(timezone.utc)

        updated_count = 0
        if decision == "approved":
            updated_count = apply_approved_request_to_existing_sessions(
                student_id=item.student_id,
                start_date=item.start_date,
                end_date=item.end_date,
                kind="od" if kind == "od" else "leave",
                actor_user_id=admin_user.id,
            )

        label = "On-Duty (OD)" if kind == "od" else "Leave"
        create_notification(
            user_id=item.student.user_id,
            title=f"{label} Request {decision.title()}",
            message=(
                f"Your {label} request ({item.start_date} to {item.end_date}) was {decision}. "
                f"Remarks: {item.review_remarks}"
            ),
            category="success" if decision == "approved" else "danger",
            link_url="/student/on-duty" if kind == "od" else "/student/leave",
        )
        record_audit_log(
            user_id=admin_user.id,
            action=f"{kind.upper()}_{decision.upper()}",
            entity_type=kind,
            entity_id=item.id,
            details=(
                f"{label} request #{item.id} for {item.student.register_number} {decision}. "
                f"Updated {updated_count} existing record(s). Remarks: {item.review_remarks}"
            ),
        )
        db.session.commit()
        flash(f"{label} request #{item.id} marked as {decision}.", "success")
        return redirect(url_for("admin.requests_view"))

    leaves = db.session.query(LeaveRequest).order_by(LeaveRequest.created_at.desc()).all()
    ods = db.session.query(OnDutyRequest).order_by(OnDutyRequest.created_at.desc()).all()
    return render_template("admin/requests.html", leaves=leaves, ods=ods)


# ---------------------------------------------------------------------------
# Analytics, Reports, Announcements, Chatbot, Audit Logs, Settings
# ---------------------------------------------------------------------------
@admin_bp.route("/analytics")
@role_required("admin")
def analytics():
    """Institution-wide analytics & AI risk predictions."""
    dept_id = request.args.get("department_id", type=int)
    class_id = request.args.get("class_id", type=int)
    bundle = compute_analytics_bundle(department_id=dept_id, class_id=class_id)
    return render_template(
        "admin/analytics.html",
        bundle=bundle,
        departments=db.session.query(Department).order_by(Department.name).all(),
        classes=db.session.query(ClassGroup).order_by(ClassGroup.name).all(),
        filters={"department_id": dept_id, "class_id": class_id},
    )


@admin_bp.route("/reports")
@role_required("admin")
def reports():
    """Generate live attendance reports and export to PDF or Excel."""
    report_type = request.args.get("report_type", "student")
    class_id = request.args.get("class_id", type=int)
    subject_id = request.args.get("subject_id", type=int)
    semester_id = request.args.get("semester_id", type=int)
    month_str = request.args.get("month", "").strip() or None
    export_fmt = request.args.get("export", "").lower()

    title, headers, rows = build_report_dataset(
        report_type=report_type,
        class_id=class_id,
        subject_id=subject_id,
        month_str=month_str,
        semester_id=semester_id,
    )

    if export_fmt == "pdf":
        buf = generate_pdf_report(title, headers, rows)
        return send_file(
            buf,
            as_attachment=True,
            download_name=f"campusflow_{report_type}_report.pdf",
            mimetype="application/pdf",
        )
    if export_fmt == "excel":
        buf = generate_excel_report(title, headers, rows)
        return send_file(
            buf,
            as_attachment=True,
            download_name=f"campusflow_{report_type}_report.xlsx",
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    return render_template(
        "admin/reports.html",
        title=title,
        headers=headers,
        rows=rows,
        classes=db.session.query(ClassGroup).order_by(ClassGroup.name).all(),
        subjects=db.session.query(Subject).order_by(Subject.subject_code).all(),
        semesters=db.session.query(Semester).order_by(Semester.number).all(),
        filters={
            "report_type": report_type,
            "class_id": class_id,
            "subject_id": subject_id,
            "semester_id": semester_id,
            "month": month_str or "",
        },
    )


@admin_bp.route("/announcements", methods=["GET", "POST"])
@role_required("admin")
def announcements():
    """Publish and manage academic announcements."""
    admin_user = get_current_user()
    if request.method == "POST":
        action = request.form.get("action", "create")
        if action == "toggle":
            aid = request.form.get("announcement_id", type=int)
            ann = db.session.get(Announcement, aid)
            if ann:
                ann.is_active = not ann.is_active
                db.session.commit()
                flash("Announcement status updated.", "info")
        else:
            title = request.form.get("title", "").strip()
            content = request.form.get("content", "").strip()
            target_role = request.form.get("target_role", "all")
            if not title or not content:
                flash("Title and message are required.", "danger")
            else:
                ann = Announcement(
                    title=title,
                    content=content,
                    target_role=target_role if target_role in {"all", "teacher", "student"} else "all",
                    created_by_user_id=admin_user.id,
                    is_active=True,
                )
                db.session.add(ann)
                # Send in-app notifications to matching active users
                user_q = db.session.query(User).filter(User.is_active.is_(True), User.role != "admin")
                if ann.target_role != "all":
                    user_q = user_q.filter(User.role == ann.target_role)
                for target_u in user_q.all():
                    create_notification(
                        user_id=target_u.id,
                        title=f"Announcement: {title}",
                        message=content,
                        category="info",
                    )
                record_audit_log(
                    user_id=admin_user.id,
                    action="ANNOUNCEMENT_PUBLISHED",
                    entity_type="announcement",
                    entity_id=None,
                    details=f"Published '{title}' to {ann.target_role}.",
                )
                db.session.commit()
                flash("Announcement published and notifications delivered.", "success")
        return redirect(url_for("admin.announcements"))

    items = db.session.query(Announcement).order_by(Announcement.created_at.desc()).all()
    return render_template("admin/announcements.html", announcements=items)


@admin_bp.route("/chatbot", methods=["GET", "POST"])
@role_required("admin")
def chatbot():
    """Admin assistant powered by live PostgreSQL queries."""
    user = get_current_user()
    prompt = ""
    response_data = None
    if request.method == "POST":
        prompt = request.form.get("prompt", "").strip()
        response_data = answer_chatbot_query(user, prompt)
    return render_template("admin/chatbot.html", prompt=prompt, response=response_data)


@admin_bp.route("/audit-logs")
@role_required("admin")
def audit_logs():
    """View immutable PostgreSQL audit logs."""
    logs = db.session.query(AuditLog).order_by(AuditLog.created_at.desc()).limit(150).all()
    return render_template("admin/audit_logs.html", logs=logs)


@admin_bp.route("/settings", methods=["GET", "POST"])
@role_required("admin")
def settings():
    """Configure single-institution settings, threshold, QR expiry, and policy."""
    admin_user = get_current_user()
    inst = get_institution_settings()

    if request.method == "POST":
        try:
            threshold = float(request.form.get("attendance_threshold", 75.0))
            qr_minutes = int(request.form.get("qr_expiry_minutes", 10))
            if not (1.0 <= threshold <= 100.0):
                raise ValueError("Attendance threshold must be between 1 and 100.")
            if not (1 <= qr_minutes <= 180):
                raise ValueError("QR expiry must be between 1 and 180 minutes.")

            inst.institution_name = request.form.get("institution_name", "").strip() or inst.institution_name
            inst.institution_code = request.form.get("institution_code", "").strip() or inst.institution_code
            inst.institution_email = request.form.get("institution_email", "").strip()
            inst.institution_phone = request.form.get("institution_phone", "").strip()
            inst.institution_address = request.form.get("institution_address", "").strip()
            inst.attendance_threshold = threshold
            inst.qr_expiry_minutes = qr_minutes
            inst.count_od_as_present = request.form.get("count_od_as_present") == "1"
            inst.count_approved_leave_as_present = (
                request.form.get("count_approved_leave_as_present") == "1"
            )
            inst.current_academic_year_id = (
                request.form.get("current_academic_year_id", type=int) or None
            )
            inst.current_semester_id = (
                request.form.get("current_semester_id", type=int) or None
            )

            record_audit_log(
                user_id=admin_user.id,
                action="SETTINGS_UPDATED",
                entity_type="settings",
                entity_id=inst.id,
                details=f"Updated settings: threshold={threshold}%, qr_expiry={qr_minutes}m.",
            )
            db.session.commit()
            flash("Institution settings saved.", "success")
            return redirect(url_for("admin.settings"))
        except ValueError as exc:
            flash(str(exc), "danger")

    return render_template(
        "admin/settings.html",
        settings=inst,
        academic_years=db.session.query(AcademicYear).order_by(AcademicYear.name.desc()).all(),
        semesters=db.session.query(Semester).order_by(Semester.number).all(),
    )
