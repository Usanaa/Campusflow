"""Authentication, RBAC, CSRF protection, audit logging, and upload helpers."""

from __future__ import annotations

import secrets
import uuid
from functools import wraps
from pathlib import Path
from typing import Iterable

from flask import abort, current_app, flash, g, redirect, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

from database import db
from models import AuditLog, InstitutionSetting, Student, StudentEnrollment, User


def validate_password_strength(raw_password: str) -> None:
    """Enforce strong password rules (min 8 chars, upper, lower, digit)."""
    pw = raw_password or ""
    if len(pw) < 8:
        raise ValueError("Password must be at least 8 characters long.")
    if not any(ch.isupper() for ch in pw):
        raise ValueError("Password must include at least one uppercase letter.")
    if not any(ch.islower() for ch in pw):
        raise ValueError("Password must include at least one lowercase letter.")
    if not any(ch.isdigit() for ch in pw):
        raise ValueError("Password must include at least one number.")


def hash_password(raw_password: str) -> str:
    """Hash a plaintext password using Werkzeug PBKDF2/scrypt."""
    return generate_password_hash(raw_password)


def verify_password(password_hash: str, raw_password: str) -> bool:
    """Verify plaintext password against stored hash."""
    return check_password_hash(password_hash, raw_password)


def get_csrf_token() -> str:
    """Return or initialize per-session CSRF token."""
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


def validate_csrf() -> bool:
    """Validate submitted CSRF token against session token."""
    session_token = session.get("_csrf_token")
    submitted = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
    if not session_token or not submitted:
        return False
    return secrets.compare_digest(str(session_token), str(submitted))


def get_current_user() -> User | None:
    """Load the authenticated active user from PostgreSQL."""
    if hasattr(request, "_cached_current_user"):
        return request._cached_current_user
    user_id = session.get("user_id")
    if not user_id:
        request._cached_current_user = None
        return None
    user = db.session.get(User, user_id)
    if not user or not user.is_active:
        session.pop("user_id", None)
        request._cached_current_user = None
        return None
    sess_ver = session.get("session_version")
    if sess_ver is not None and sess_ver != user.session_version:
        session.clear()
        request._cached_current_user = None
        return None
    request._cached_current_user = user
    return user


def login_required(view):
    """Require an authenticated active CampusFlow session."""

    @wraps(view)
    def wrapped(*args, **kwargs):
        user = get_current_user()
        if not user:
            flash("Please sign in to access CampusFlow.", "warning")
            return redirect(url_for("auth.login", next=request.path))
        return view(*args, **kwargs)

    return wrapped


def role_required(*roles: str):
    """Restrict access to specific CampusFlow roles."""

    allowed: set[str] = set(roles)

    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            user = get_current_user()
            if not user:
                flash("Please sign in to continue.", "warning")
                return redirect(url_for("auth.login", next=request.path))
            if user.role not in allowed:
                abort(403)
            return view(*args, **kwargs)

        return wrapped

    return decorator


def admin_exists() -> bool:
    """Return True if the single institutional administrator already exists."""
    return db.session.query(User.id).filter(User.role == "admin").first() is not None


def create_single_admin(
    *, username: str, email: str, full_name: str, password: str
) -> User:
    """Create the single institutional administrator if none exists."""
    if admin_exists():
        raise ValueError(
            "An administrator account already exists. CampusFlow allows only one administrator."
        )
    validate_password_strength(password)

    admin = User(
        username=username.strip().lower(),
        email=email.strip().lower(),
        full_name=full_name.strip(),
        password_hash=hash_password(password),
        role="admin",
        is_active=True,
        must_change_password=False,
    )
    db.session.add(admin)
    db.session.flush()
    record_audit_log(
        user_id=admin.id,
        action="ADMIN_INITIALIZED",
        entity_type="user",
        entity_id=admin.id,
        details=f"Initial single administrator created: {admin.username}",
    )
    db.session.commit()
    return admin


def reset_existing_admin_password(new_password: str) -> User:
    """Reset the single existing Admin account password safely without modifying identity."""
    admin = db.session.query(User).filter(User.role == "admin").first()
    if not admin:
        raise ValueError("No existing administrator account was found in PostgreSQL.")

    validate_password_strength(new_password)
    admin.password_hash = hash_password(new_password)
    admin.must_change_password = False
    admin.session_version = (admin.session_version or 1) + 1

    record_audit_log(
        user_id=admin.id,
        action="ADMIN_PASSWORD_RESET_CLI",
        entity_type="user",
        entity_id=admin.id,
        details=(
            f"Password reset via CLI for existing administrator "
            f"(id={admin.id}, email={admin.email})."
        ),
    )
    db.session.commit()
    db.session.refresh(admin)

    if not verify_password(admin.password_hash, new_password):
        raise RuntimeError("Password verification failed immediately after hash update.")
    return admin


def record_audit_log(
    *,
    user_id: int | None,
    action: str,
    entity_type: str,
    entity_id: int | None,
    details: str,
    ip_address: str | None = None,
    severity: str = "info",
) -> AuditLog:
    """Append an immutable audit log entry to the current transaction."""
    ip = ip_address
    if ip is None:
        try:
            ip = request.remote_addr
        except RuntimeError:
            ip = "cli"
    entry = AuditLog(
        actor_user_id=user_id,
        event_type=action[:64],
        severity=severity if severity in {"info", "warning", "critical"} else "info",
        entity_type=entity_type,
        entity_id=entity_id,
        details=details,
        ip_address=ip,
    )
    db.session.add(entry)
    return entry


def get_institution_settings() -> InstitutionSetting:
    """Fetch or initialize the single InstitutionSetting row."""
    setting = db.session.query(InstitutionSetting).first()
    if setting is None:
        setting = InstitutionSetting(
            institution_name="CampusFlow Institute of Technology",
            institution_code="CFIT",
            attendance_threshold=current_app.config.get("DEFAULT_ATTENDANCE_THRESHOLD", 75.0),
            qr_expiry_minutes=current_app.config.get("DEFAULT_QR_EXPIRY_MINUTES", 10),
        )
        db.session.add(setting)
        db.session.commit()
    return setting


def save_uploaded_file(
    file_storage, subfolder: str, allowed_extensions: Iterable[str]
) -> str | None:
    """Validate and store an uploaded file safely inside UPLOAD_FOLDER."""
    if not file_storage or not file_storage.filename:
        return None
    original = secure_filename(file_storage.filename)
    if "." not in original:
        raise ValueError("Uploaded file must have a valid file extension.")
    ext = original.rsplit(".", 1)[1].lower()
    allowed = {e.lower() for e in allowed_extensions}
    if ext not in allowed:
        raise ValueError(
            f"Unsupported file type '.{ext}'. Allowed types: {', '.join(sorted(allowed))}."
        )

    target_dir = Path(current_app.config["UPLOAD_FOLDER"]) / subfolder
    target_dir.mkdir(parents=True, exist_ok=True)
    stored_name = f"{uuid.uuid4().hex}_{original}"
    full_path = target_dir / stored_name
    file_storage.save(str(full_path))
    return f"{subfolder}/{stored_name}"


def create_student_account(
    *,
    full_name: str,
    email: str,
    username: str,
    register_number: str,
    password: str,
    department_id: int | None,
    course_id: int | None = None,
    class_id: int | None = None,
    semester_id: int | None = None,
    phone: str = "",
    guardian_name: str = "",
    guardian_phone: str = "",
    actor_user_id: int | None = None,
    audit_action: str = "STUDENT_CREATED",
) -> Student:
    """Create a centralized Student user account and profile in PostgreSQL."""
    cleaned_name = full_name.strip()
    cleaned_email = email.strip().lower()
    cleaned_username = username.strip().lower()
    cleaned_reg = register_number.strip().upper()

    if not all([cleaned_name, cleaned_email, cleaned_username, cleaned_reg, password]):
        raise ValueError("All mandatory student account fields must be completed.")
    if len(password) < 6:
        raise ValueError("Initial password must be at least 6 characters long.")

    user = User(
        full_name=cleaned_name,
        email=cleaned_email,
        username=cleaned_username,
        password_hash=hash_password(password),
        role="student",
        is_active=True,
    )
    db.session.add(user)
    db.session.flush()

    student = Student(
        user_id=user.id,
        roll_number=cleaned_reg,
        department_id=department_id,
        course_id=course_id,
        class_id=class_id,
        semester_id=semester_id,
        phone=phone.strip(),
        guardian_name=guardian_name.strip(),
        guardian_phone=guardian_phone.strip(),
    )
    db.session.add(student)
    db.session.flush()

    if class_id:
        db.session.add(
            StudentEnrollment(
                student_id=student.id,
                class_id=class_id,
                semester_id=semester_id,
                is_active=True,
            )
        )

    record_audit_log(
        user_id=actor_user_id,
        action=audit_action,
        entity_type="student",
        entity_id=student.id,
        details=f"Created student {cleaned_reg} ({cleaned_name}).",
    )
    db.session.commit()
    return student
