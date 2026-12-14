"""Authentication, single-admin bootstrap, and password management routes."""

from __future__ import annotations

from datetime import datetime, timezone

from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for

from database import db
from models import User
from services.auth_service import (
    admin_exists,
    create_single_admin,
    get_current_user,
    hash_password,
    login_required,
    record_audit_log,
    validate_password_strength,
    verify_password,
)
from services.password_reset_service import (
    complete_password_reset,
    is_smtp_configured,
    request_password_reset_otp,
    verify_password_reset_otp,
)

auth_bp = Blueprint("auth", __name__, url_prefix="/auth")


@auth_bp.route("/setup", methods=["GET", "POST"])
def setup_admin():
    """Initial single-administrator setup (permanently locked once 1 admin exists)."""
    if admin_exists():
        if request.method == "POST":
            abort(403)
        flash(
            "Initial administrator is already configured. Multiple admin accounts are disabled.",
            "warning",
        )
        return redirect(url_for("auth.login"))

    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        username = request.form.get("username", "").strip().lower()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")

        if not all([full_name, username, email, password]):
            flash("All fields are required to initialize the administrator.", "danger")
            return render_template("auth/setup_admin.html")
        if password != confirm:
            flash("Passwords do not match.", "danger")
            return render_template("auth/setup_admin.html")
        try:
            admin = create_single_admin(
                username=username, email=email, full_name=full_name, password=password
            )
            flash(
                f"Administrator '{admin.username}' created successfully. Please sign in.",
                "success",
            )
            return redirect(url_for("auth.login"))
        except ValueError as exc:
            flash(str(exc), "danger")
            return render_template("auth/setup_admin.html")

    return render_template("auth/setup_admin.html")


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    """Centralized single-institution login for Admin, Teacher, and Student."""
    current = get_current_user()
    if current:
        return redirect(url_for("common.index"))

    if not admin_exists():
        return redirect(url_for("auth.setup_admin"))

    if request.method == "POST":
        identifier = request.form.get("identifier", "").strip().lower()
        password = request.form.get("password", "")

        if not identifier or not password:
            flash("Enter your username/email and password.", "danger")
            return render_template("auth/login.html")

        user = (
            db.session.query(User)
            .filter((User.username == identifier) | (User.email == identifier))
            .first()
        )
        if not user or not verify_password(user.password_hash, password):
            record_audit_log(
                user_id=user.id if user else None,
                action="LOGIN_FAILED",
                entity_type="user",
                entity_id=user.id if user else None,
                details=f"Failed login attempt for identifier '{identifier}'.",
            )
            db.session.commit()
            flash("Invalid username/email or password.", "danger")
            return render_template("auth/login.html")

        if not user.is_active:
            flash("Your account has been deactivated. Contact the administrator.", "danger")
            return render_template("auth/login.html")

        session.clear()
        session["user_id"] = user.id
        session["user_role"] = user.role
        session["session_version"] = user.session_version
        session.permanent = True

        user.last_login_at = datetime.now(timezone.utc)
        record_audit_log(
            user_id=user.id,
            action="LOGIN_SUCCESS",
            entity_type="user",
            entity_id=user.id,
            details=f"User {user.username} ({user.role}) logged in.",
        )
        db.session.commit()

        if user.must_change_password:
            flash("Please update your initial password before continuing.", "warning")
            return redirect(url_for("auth.change_password"))

        next_url = request.args.get("next")
        if next_url and next_url.startswith("/") and not next_url.startswith("//"):
            return redirect(next_url)

        if user.role == "admin":
            return redirect(url_for("admin.dashboard"))
        if user.role == "teacher":
            return redirect(url_for("teacher.dashboard"))
        return redirect(url_for("student.dashboard"))

    return render_template("auth/login.html")


@auth_bp.route("/logout", methods=["POST"])
@login_required
def logout():
    """End user session cleanly."""
    user = get_current_user()
    if user:
        record_audit_log(
            user_id=user.id,
            action="LOGOUT",
            entity_type="user",
            entity_id=user.id,
            details=f"User {user.username} logged out.",
        )
        db.session.commit()
    session.clear()
    flash("You have been signed out.", "info")
    return redirect(url_for("auth.login"))


@auth_bp.route("/change-password", methods=["GET", "POST"])
@login_required
def change_password():
    """Secure password change for the signed-in user."""
    user = get_current_user()
    if request.method == "POST":
        current_pw = request.form.get("current_password", "")
        new_pw = request.form.get("new_password", "")
        confirm_pw = request.form.get("confirm_password", "")

        if not verify_password(user.password_hash, current_pw):
            flash("Current password is incorrect.", "danger")
            return render_template("auth/change_password.html")
        try:
            validate_password_strength(new_pw)
        except ValueError as exc:
            flash(str(exc), "danger")
            return render_template("auth/change_password.html")
        if new_pw != confirm_pw:
            flash("New passwords do not match.", "danger")
            return render_template("auth/change_password.html")

        user.password_hash = hash_password(new_pw)
        user.must_change_password = False
        user.session_version = (user.session_version or 1) + 1
        session["session_version"] = user.session_version
        record_audit_log(
            user_id=user.id,
            action="PASSWORD_CHANGED",
            entity_type="user",
            entity_id=user.id,
            details=f"Password updated for {user.username}.",
        )
        db.session.commit()
        flash("Password updated successfully.", "success")
        return redirect(url_for("common.index"))

    return render_template("auth/change_password.html")


@auth_bp.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    """Step 1: Request an email OTP for password recovery."""
    if get_current_user():
        return redirect(url_for("common.index"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        if not email:
            flash("Please enter your registered institutional email address.", "danger")
            return render_template("auth/forgot_password.html", smtp_configured=is_smtp_configured())

        res = request_password_reset_otp(
            email=email, ip_address=request.remote_addr or "127.0.0.1"
        )
        if res.get("rate_limited"):
            flash(str(res["message"]), "danger")
            return render_template("auth/forgot_password.html", smtp_configured=is_smtp_configured()), 429

        session["pwd_reset_email"] = email
        session.pop("pwd_reset_otp_id", None)
        session.pop("pwd_reset_user_id", None)
        flash(str(res["message"]), "info")
        if not res.get("smtp_configured"):
            flash(
                "Notice: SMTP email credentials are not configured in .env yet, so no real email could be sent.",
                "warning",
            )
        elif not res.get("smtp_sent") and res.get("smtp_error"):
            flash("Email dispatch encountered an SMTP error. Verify SMTP settings in .env.", "warning")
        return redirect(url_for("auth.verify_otp"))

    return render_template("auth/forgot_password.html", smtp_configured=is_smtp_configured())


@auth_bp.route("/forgot-password/verify", methods=["GET", "POST"])
def verify_otp():
    """Step 2: Verify the 6-digit email OTP."""
    if get_current_user():
        return redirect(url_for("common.index"))

    prefill_email = session.get("pwd_reset_email", "")
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower() or prefill_email
        otp_code = request.form.get("otp_code", "").strip()
        ok, message, otp_row = verify_password_reset_otp(
            email=email,
            otp_code=otp_code,
            ip_address=request.remote_addr or "127.0.0.1",
        )
        if not ok or not otp_row:
            flash(message, "danger")
            return render_template("auth/verify_otp.html", email=email)

        session["pwd_reset_email"] = email
        session["pwd_reset_otp_id"] = otp_row.id
        session["pwd_reset_user_id"] = otp_row.user_id
        flash(message, "success")
        return redirect(url_for("auth.reset_password"))

    return render_template("auth/verify_otp.html", email=prefill_email)


@auth_bp.route("/forgot-password/reset", methods=["GET", "POST"])
def reset_password():
    """Step 3: Set a strong new password after verified OTP."""
    if get_current_user():
        return redirect(url_for("common.index"))

    otp_id = session.get("pwd_reset_otp_id")
    user_id = session.get("pwd_reset_user_id")
    if not otp_id or not user_id:
        flash("Please request and verify an email OTP before resetting your password.", "warning")
        return redirect(url_for("auth.forgot_password"))

    if request.method == "POST":
        new_pw = request.form.get("new_password", "")
        confirm_pw = request.form.get("confirm_password", "")
        ok, message = complete_password_reset(
            otp_id=int(otp_id),
            user_id=int(user_id),
            new_password=new_pw,
            confirm_password=confirm_pw,
            ip_address=request.remote_addr or "127.0.0.1",
        )
        if not ok:
            flash(message, "danger")
            return render_template("auth/reset_password.html")

        session.pop("pwd_reset_email", None)
        session.pop("pwd_reset_otp_id", None)
        session.pop("pwd_reset_user_id", None)
        session["pwd_reset_done"] = True
        flash(message, "success")
        return redirect(url_for("auth.reset_success"))

    return render_template("auth/reset_password.html")


@auth_bp.route("/forgot-password/success")
def reset_success():
    """Step 4: Confirmation page after password reset."""
    session.pop("pwd_reset_done", None)
    return render_template("auth/reset_success.html")
