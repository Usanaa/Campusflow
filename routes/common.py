"""Common routes: root redirect, health check, notifications, and authorized media."""

from __future__ import annotations

from pathlib import Path

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    url_for,
)

from database import check_db_connection, db
from models import (
    AttendanceSession,
    LeaveRequest,
    Notification,
    OnDutyRequest,
    TeacherSubjectAssignment,
)
from services.auth_service import admin_exists, get_current_user, login_required

common_bp = Blueprint("common", __name__)


@common_bp.route("/")
def index():
    """Redirect to role dashboard, initial setup, or login."""
    user = get_current_user()
    if user:
        if user.role == "admin":
            return redirect(url_for("admin.dashboard"))
        if user.role == "teacher":
            return redirect(url_for("teacher.dashboard"))
        return redirect(url_for("student.dashboard"))
    if not admin_exists():
        return redirect(url_for("auth.setup_admin"))
    return redirect(url_for("auth.login"))


@common_bp.route("/health")
def health():
    """Health check endpoint verifying PostgreSQL connectivity."""
    ok, msg = check_db_connection(current_app)
    status_code = 200 if ok else 503
    return jsonify({"status": "ok" if ok else "error", "database": msg}), status_code


@common_bp.route("/notifications")
@login_required
def notifications():
    """View all notifications for the signed-in user."""
    user = get_current_user()
    items = (
        db.session.query(Notification)
        .filter(Notification.user_id == user.id)
        .order_by(Notification.created_at.desc())
        .limit(100)
        .all()
    )
    return render_template("common/notifications.html", notifications=items)


@common_bp.route("/notifications/<int:notif_id>/read", methods=["POST"])
@login_required
def mark_notification_read(notif_id: int):
    """Mark one owned notification as read."""
    user = get_current_user()
    notif = db.session.get(Notification, notif_id)
    if not notif or notif.user_id != user.id:
        abort(403)
    notif.is_read = True
    db.session.commit()
    next_url = request.form.get("next") or url_for("common.notifications")
    return redirect(next_url)


@common_bp.route("/notifications/read-all", methods=["POST"])
@login_required
def mark_all_notifications_read():
    """Mark all owned notifications as read."""
    user = get_current_user()
    db.session.query(Notification).filter(
        Notification.user_id == user.id, Notification.is_read.is_(False)
    ).update({"is_read": True})
    db.session.commit()
    flash("All notifications marked as read.", "success")
    return redirect(url_for("common.notifications"))


@common_bp.route("/media/qr/<int:session_id>")
@login_required
def serve_qr_image(session_id: int):
    """Serve generated QR code PNG only to Admin or the session's Teacher."""
    user = get_current_user()
    sess = db.session.get(AttendanceSession, session_id)
    if not sess or not sess.qr_image_filename:
        abort(404)
    if user.role == "student":
        abort(403)
    if user.role == "teacher":
        if not user.teacher_profile or sess.teacher_id != user.teacher_profile.id:
            abort(403)
    resp = send_from_directory(current_app.config["QR_FOLDER"], sess.qr_image_filename)
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    return resp


@common_bp.route("/media/chart/<path:filename>")
@login_required
def serve_chart_image(filename: str):
    """Serve server-generated analytics chart PNGs to Admin or Teachers."""
    user = get_current_user()
    if user.role not in {"admin", "teacher"}:
        abort(403)
    safe_name = Path(filename).name
    return send_from_directory(current_app.config["CHART_FOLDER"], safe_name)


@common_bp.route("/uploads/<path:relpath>")
@login_required
def serve_uploaded_document(relpath: str):
    """Serve uploaded supporting documents strictly to authorized users."""
    user = get_current_user()
    normalized = relpath.replace("\\", "/").lstrip("/")

    leave = db.session.query(LeaveRequest).filter(LeaveRequest.document_path == normalized).first()
    od = db.session.query(OnDutyRequest).filter(OnDutyRequest.document_path == normalized).first()
    target_req = leave or od
    if not target_req:
        abort(404)

    if user.role == "student":
        if not user.student_profile or target_req.student_id != user.student_profile.id:
            abort(403)
    elif user.role == "teacher":
        if not user.teacher_profile:
            abort(403)
        assigned_classes = {
            r[0]
            for r in db.session.query(TeacherSubjectAssignment.class_id)
            .filter(
                TeacherSubjectAssignment.teacher_id == user.teacher_profile.id,
                TeacherSubjectAssignment.is_active.is_(True),
            )
            .all()
        }
        if target_req.student.class_id not in assigned_classes:
            abort(403)
    elif user.role != "admin":
        abort(403)

    upload_root = Path(current_app.config["UPLOAD_FOLDER"]).resolve()
    candidate = (upload_root / normalized).resolve()
    if not str(candidate).startswith(str(upload_root)) or not candidate.is_file():
        abort(404)
    return send_from_directory(str(candidate.parent), candidate.name)
