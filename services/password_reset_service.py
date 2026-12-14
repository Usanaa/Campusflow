"""Forgot Password OTP generation, SMTP email delivery, verification, and password reset."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import smtplib
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

from flask import current_app

from database import db
from models import AuditLog, PasswordResetOTP, User
from services.auth_service import (
    hash_password,
    record_audit_log,
    validate_password_strength,
)


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def is_smtp_configured() -> bool:
    """Return True if non-placeholder SMTP credentials are configured."""
    host = (current_app.config.get("SMTP_HOST") or "").strip()
    username = (current_app.config.get("SMTP_USERNAME") or "").strip()
    password = (current_app.config.get("SMTP_PASSWORD") or "").strip()
    if not all([host, username, password]):
        return False
    if "YOUR_" in password or "your-institution-email" in username:
        return False
    return True


def generate_numeric_otp(length: int = 6) -> str:
    """Generate a cryptographically secure 6-digit numeric OTP."""
    lower = 10 ** (length - 1)
    span = 9 * lower
    return str(lower + secrets.randbelow(span))


def hash_otp(user_id: int, otp_code: str) -> str:
    """Compute keyed HMAC-SHA256 digest of an OTP (never store plaintext OTP)."""
    secret = str(current_app.config.get("SECRET_KEY", "campusflow-otp-secret")).encode("utf-8")
    payload = f"{user_id}:{otp_code.strip()}".encode("utf-8")
    return hmac.new(secret, payload, hashlib.sha256).hexdigest()


def send_otp_email(*, recipient_email: str, full_name: str, otp_code: str) -> tuple[bool, str]:
    """Send password-reset OTP email via configured Python SMTP server."""
    if not is_smtp_configured():
        return (
            False,
            "SMTP credentials are not configured in .env. Configure SMTP_HOST, SMTP_PORT, "
            "SMTP_USERNAME, SMTP_PASSWORD, SMTP_FROM_EMAIL, and SMTP_USE_TLS.",
        )

    host = current_app.config["SMTP_HOST"]
    port = int(current_app.config.get("SMTP_PORT", 587))
    username = current_app.config["SMTP_USERNAME"]
    password = current_app.config["SMTP_PASSWORD"]
    from_email = current_app.config.get("SMTP_FROM_EMAIL") or username
    use_tls = bool(current_app.config.get("SMTP_USE_TLS", True))
    expiry_mins = int(current_app.config.get("OTP_EXPIRY_MINUTES", 10))

    msg = EmailMessage()
    msg["Subject"] = "CampusFlow Password Reset Verification Code (OTP)"
    msg["From"] = from_email
    msg["To"] = recipient_email
    msg.set_content(
        f"Hello {full_name},\n\n"
        f"We received a request to reset your CampusFlow account password.\n"
        f"Your 6-digit verification code (OTP) is: {otp_code}\n\n"
        f"This code expires in {expiry_mins} minutes and can be used only once.\n"
        f"If you did not request a password reset, you can safely ignore this email.\n\n"
        f"— CampusFlow Security"
    )

    try:
        if port == 465 and not use_tls:
            with smtplib.SMTP_SSL(host, port, timeout=15) as server:
                server.login(username, password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=15) as server:
                server.ehlo()
                if use_tls:
                    server.starttls()
                    server.ehlo()
                server.login(username, password)
                server.send_message(msg)
        return True, "OTP email sent."
    except Exception as exc:
        return False, f"SMTP email delivery failed: {type(exc).__name__}"


def _is_rate_limited(user: User | None, ip_address: str, now_utc: datetime) -> bool:
    """Enforce PostgreSQL-backed rate limit per user and per client IP."""
    limit = int(current_app.config.get("OTP_RATE_LIMIT_COUNT", 3))
    window_mins = int(current_app.config.get("OTP_RATE_LIMIT_WINDOW_MINUTES", 15))
    cutoff = now_utc - timedelta(minutes=window_mins)

    if ip_address:
        ip_hits = (
            db.session.query(AuditLog.id)
            .filter(
                AuditLog.ip_address == ip_address,
                AuditLog.event_type.in_(["PASSWORD_OTP_REQUESTED", "PASSWORD_OTP_UNKNOWN_EMAIL"]),
                AuditLog.created_at >= cutoff,
            )
            .count()
        )
        if ip_hits >= limit:
            return True

    if user is not None:
        user_hits = (
            db.session.query(PasswordResetOTP.id)
            .filter(
                PasswordResetOTP.user_id == user.id,
                PasswordResetOTP.created_at >= cutoff,
            )
            .count()
        )
        if user_hits >= limit:
            return True

    return False


def request_password_reset_otp(
    *, email: str, ip_address: str = "127.0.0.1", now_utc: datetime | None = None
) -> dict[str, object]:
    """Generate and email an OTP without ever leaking whether the email exists."""
    now = now_utc or datetime.now(timezone.utc)
    cleaned_email = (email or "").strip().lower()
    user = db.session.query(User).filter(User.email == cleaned_email).first()

    if _is_rate_limited(user if (user and user.is_active) else None, ip_address, now):
        record_audit_log(
            user_id=user.id if user else None,
            action="PASSWORD_OTP_RATE_LIMITED",
            entity_type="user",
            entity_id=user.id if user else None,
            details="Password reset OTP rate limit exceeded.",
            ip_address=ip_address,
            severity="warning",
        )
        db.session.commit()
        return {
            "rate_limited": True,
            "message": "Too many password reset requests. Please wait 15 minutes before trying again.",
        }

    generic_msg = (
        "If an active CampusFlow account matches that email address, a 6-digit OTP "
        "valid for 10 minutes has been sent."
    )

    if not user or not user.is_active:
        record_audit_log(
            user_id=None,
            action="PASSWORD_OTP_UNKNOWN_EMAIL",
            entity_type="user",
            entity_id=None,
            details="Password reset requested for non-matching or inactive email.",
            ip_address=ip_address,
        )
        db.session.commit()
        return {"rate_limited": False, "smtp_sent": False, "smtp_configured": is_smtp_configured(), "message": generic_msg}

    # Invalidate earlier unused OTPs for this user before issuing the fresh one
    db.session.query(PasswordResetOTP).filter(
        PasswordResetOTP.user_id == user.id,
        PasswordResetOTP.is_used.is_(False),
    ).update({"is_used": True})

    otp_code = generate_numeric_otp(6)
    expiry_mins = int(current_app.config.get("OTP_EXPIRY_MINUTES", 10))
    otp_row = PasswordResetOTP(
        user_id=user.id,
        otp_hash=hash_otp(user.id, otp_code),
        request_ip=ip_address,
        attempts=0,
        max_attempts=5,
        is_verified=False,
        is_used=False,
        expires_at=now + timedelta(minutes=expiry_mins),
        created_at=now,
    )
    db.session.add(otp_row)
    record_audit_log(
        user_id=user.id,
        action="PASSWORD_OTP_REQUESTED",
        entity_type="password_reset_otp",
        entity_id=None,
        details=f"Password reset OTP issued for user_id={user.id} ({user.role}).",
        ip_address=ip_address,
    )
    db.session.commit()

    sent_ok, smtp_msg = send_otp_email(
        recipient_email=user.email, full_name=user.full_name, otp_code=otp_code
    )
    if not sent_ok:
        record_audit_log(
            user_id=user.id,
            action="PASSWORD_OTP_EMAIL_FAILED",
            entity_type="password_reset_otp",
            entity_id=otp_row.id,
            details=f"OTP email dispatch not completed: {smtp_msg}",
            ip_address=ip_address,
            severity="warning",
        )
        db.session.commit()

    return {
        "rate_limited": False,
        "smtp_sent": sent_ok,
        "smtp_configured": is_smtp_configured(),
        "smtp_error": None if sent_ok else smtp_msg,
        "message": generic_msg,
    }


def verify_password_reset_otp(
    *,
    email: str,
    otp_code: str,
    ip_address: str = "127.0.0.1",
    now_utc: datetime | None = None,
) -> tuple[bool, str, PasswordResetOTP | None]:
    """Verify submitted OTP against PostgreSQL with expiry, single-use, and attempt limits."""
    now = now_utc or datetime.now(timezone.utc)
    cleaned_email = (email or "").strip().lower()
    cleaned_otp = (otp_code or "").strip()

    if not cleaned_email or not cleaned_otp:
        return False, "Enter both your email address and the 6-digit OTP.", None

    user = db.session.query(User).filter(User.email == cleaned_email).first()
    if not user or not user.is_active:
        return False, "Invalid or expired verification code.", None

    otp_row = (
        db.session.query(PasswordResetOTP)
        .filter(
            PasswordResetOTP.user_id == user.id,
            PasswordResetOTP.is_used.is_(False),
        )
        .order_by(PasswordResetOTP.created_at.desc(), PasswordResetOTP.id.desc())
        .first()
    )
    if not otp_row:
        return False, "No active OTP found, or the code has already been used.", None

    if otp_row.attempts >= otp_row.max_attempts:
        otp_row.is_used = True
        db.session.commit()
        return False, "Maximum OTP verification attempts exceeded. Please request a new code.", None

    expires_at = _ensure_utc(otp_row.expires_at)
    if expires_at and now > expires_at:
        otp_row.is_used = True
        db.session.commit()
        return False, "OTP has expired after 10 minutes. Please request a new code.", None

    expected_hash = hash_otp(user.id, cleaned_otp)
    if not hmac.compare_digest(otp_row.otp_hash, expected_hash):
        otp_row.attempts += 1
        remaining = max(0, otp_row.max_attempts - otp_row.attempts)
        if otp_row.attempts >= otp_row.max_attempts:
            otp_row.is_used = True
        record_audit_log(
            user_id=user.id,
            action="PASSWORD_OTP_VERIFY_FAILED",
            entity_type="password_reset_otp",
            entity_id=otp_row.id,
            details=f"Invalid OTP attempt ({otp_row.attempts}/{otp_row.max_attempts}).",
            ip_address=ip_address,
            severity="warning",
        )
        db.session.commit()
        if remaining == 0:
            return False, "Maximum OTP verification attempts exceeded. Please request a new code.", None
        return False, f"Invalid OTP code. {remaining} attempt(s) remaining.", None

    otp_row.is_verified = True
    otp_row.verified_at = now
    record_audit_log(
        user_id=user.id,
        action="PASSWORD_OTP_VERIFIED",
        entity_type="password_reset_otp",
        entity_id=otp_row.id,
        details=f"OTP verified for user_id={user.id}.",
        ip_address=ip_address,
    )
    db.session.commit()
    return True, "OTP verified. You may now set your new password.", otp_row


def complete_password_reset(
    *,
    otp_id: int,
    user_id: int,
    new_password: str,
    confirm_password: str,
    ip_address: str = "127.0.0.1",
    now_utc: datetime | None = None,
) -> tuple[bool, str]:
    """Reset user password using a verified, unused, unexpired OTP challenge."""
    now = now_utc or datetime.now(timezone.utc)
    otp_row = db.session.get(PasswordResetOTP, otp_id)
    if (
        not otp_row
        or otp_row.user_id != user_id
        or not otp_row.is_verified
        or otp_row.is_used
    ):
        return False, "Invalid or already used password reset session. Request a new OTP."

    expires_at = _ensure_utc(otp_row.expires_at)
    if expires_at and now > expires_at:
        otp_row.is_used = True
        db.session.commit()
        return False, "Your OTP verification window has expired. Please request a new OTP."

    if new_password != confirm_password:
        return False, "New passwords do not match."

    try:
        validate_password_strength(new_password)
    except ValueError as exc:
        return False, str(exc)

    user = db.session.get(User, user_id)
    if not user or not user.is_active:
        return False, "Account is unavailable."

    user.password_hash = hash_password(new_password)
    user.must_change_password = False
    user.session_version = (user.session_version or 1) + 1

    # Invalidate all outstanding OTP challenges for this user
    db.session.query(PasswordResetOTP).filter(
        PasswordResetOTP.user_id == user.id,
        PasswordResetOTP.is_used.is_(False),
    ).update({"is_used": True})

    record_audit_log(
        user_id=user.id,
        action="PASSWORD_RESET_OTP_COMPLETED",
        entity_type="user",
        entity_id=user.id,
        details=f"Password reset via email OTP for user_id={user.id} ({user.role}).",
        ip_address=ip_address,
    )
    db.session.commit()
    return True, "Your password has been reset successfully."
