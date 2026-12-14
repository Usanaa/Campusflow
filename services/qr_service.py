"""QR code generation, 30-second rotating challenge management, and server-side validation."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path

import cv2
import numpy as np
import qrcode
from flask import current_app
from sqlalchemy.exc import IntegrityError

from database import db
from models import (
    AttendancePolicy,
    AttendanceRecord,
    AttendanceSession,
    QrChallenge,
    Student,
    StudentEnrollment,
)
from services.auth_service import record_audit_log
from services.notification_service import create_notification

DEFAULT_QR_ROTATION_SECONDS = 30


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _to_naive_utc(dt: datetime) -> datetime:
    """Convert timezone-aware datetime to naive UTC for TIMESTAMP WITHOUT TIME ZONE columns."""
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


def get_qr_rotation_seconds(department_id: int | None = None) -> int:
    """Return configured QR rotation interval in seconds (default 30s)."""
    if department_id is not None:
        policy = (
            db.session.query(AttendancePolicy)
            .filter(AttendancePolicy.department_id == department_id)
            .first()
        )
        if policy and policy.qr_rotation_seconds:
            return int(policy.qr_rotation_seconds)
    return DEFAULT_QR_ROTATION_SECONDS


def generate_qr_token() -> str:
    """Generate a high-entropy unique fallback QR token."""
    return f"CFQR-{secrets.token_urlsafe(24)}"


def _sign_challenge(session_id: int, nonce: str, expires_epoch: int) -> str:
    secret = str(current_app.config.get("SECRET_KEY", "campusflow-secret")).encode("utf-8")
    msg = f"{session_id}:{nonce}:{expires_epoch}".encode("utf-8")
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def build_rotating_qr_payload(session_id: int, nonce: str, signature: str) -> str:
    """Build compact QR payload string bound to session and challenge signature."""
    return f"CFQR2.{session_id}.{nonce}.{signature[:16]}"


def create_qr_image_for_session(session_obj: AttendanceSession) -> str:
    """Render QR code PNG image for the attendance session and return filename."""
    qr_dir = Path(current_app.config["QR_FOLDER"])
    qr_dir.mkdir(parents=True, exist_ok=True)
    filename = f"session_{session_obj.id}_{secrets.token_hex(6)}.png"
    filepath = qr_dir / filename

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=4,
    )
    qr.add_data(session_obj.qr_token)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#1E3A8A", back_color="#FFFFFF")
    img.save(str(filepath))

    # Clean up older QR image file for this session to avoid stale PNG accumulation
    old_name = session_obj.qr_image_filename
    if old_name and old_name != filename:
        old_path = qr_dir / old_name
        if old_path.is_file():
            try:
                old_path.unlink()
            except OSError:
                pass

    session_obj.qr_image_filename = filename
    return filename


def get_latest_qr_challenge(session_id: int) -> QrChallenge | None:
    """Return the most recently issued QrChallenge row for a session."""
    return (
        db.session.query(QrChallenge)
        .filter(QrChallenge.session_id == session_id)
        .order_by(QrChallenge.issued_at.desc(), QrChallenge.id.desc())
        .first()
    )


def rotate_qr_challenge(
    session_obj: AttendanceSession,
    *,
    rotation_seconds: int | None = None,
    now_utc: datetime | None = None,
    commit: bool = True,
) -> QrChallenge:
    """Expire any prior QR challenge and issue a new 30-second QR challenge in PostgreSQL."""
    now = now_utc or datetime.now(timezone.utc)
    if rotation_seconds is None:
        dept_id = session_obj.class_group.department_id if session_obj.class_group else None
        rotation_seconds = get_qr_rotation_seconds(dept_id)

    # Immediately expire any still-valid previous challenges for this session
    naive_now = _to_naive_utc(now)
    db.session.query(QrChallenge).filter(
        QrChallenge.session_id == session_obj.id,
        QrChallenge.expires_at > naive_now,
    ).update({"expires_at": naive_now})

    session_exp = _ensure_utc(session_obj.expires_at)
    challenge_exp = now + timedelta(seconds=rotation_seconds)
    if session_exp and challenge_exp > session_exp:
        challenge_exp = session_exp

    nonce = secrets.token_urlsafe(24)
    signature = _sign_challenge(session_obj.id, nonce, int(challenge_exp.timestamp()))
    payload = build_rotating_qr_payload(session_obj.id, nonce, signature)

    challenge = QrChallenge(
        session_id=session_obj.id,
        token_nonce=nonce,
        signature=signature,
        issued_at=naive_now,
        expires_at=_to_naive_utc(challenge_exp),
    )
    db.session.add(challenge)
    session_obj.qr_token = payload
    create_qr_image_for_session(session_obj)
    if commit:
        db.session.commit()
    return challenge


def ensure_active_qr_challenge(
    session_obj: AttendanceSession,
    *,
    rotation_seconds: int = DEFAULT_QR_ROTATION_SECONDS,
    now_utc: datetime | None = None,
) -> tuple[QrChallenge | None, int]:
    """Return active 30s QrChallenge (rotating automatically if expired) and seconds remaining."""
    now = now_utc or datetime.now(timezone.utc)
    session_exp = _ensure_utc(session_obj.expires_at)
    if session_obj.is_finalized or not session_obj.is_active or (session_exp and now >= session_exp):
        return get_latest_qr_challenge(session_obj.id), 0

    latest = get_latest_qr_challenge(session_obj.id)
    latest_exp = _ensure_utc(latest.expires_at) if latest else None
    if latest and latest_exp and now < latest_exp:
        remaining = max(1, int((latest_exp - now).total_seconds()))
        return latest, remaining

    fresh = rotate_qr_challenge(
        session_obj, rotation_seconds=rotation_seconds, now_utc=now, commit=True
    )
    fresh_exp = _ensure_utc(fresh.expires_at)
    remaining = max(1, int((fresh_exp - now).total_seconds())) if fresh_exp else rotation_seconds
    return fresh, remaining


def decode_qr_from_bytes(raw_bytes: bytes) -> str | None:
    """Decode QR code content server-side using OpenCV (no JS required)."""
    if not raw_bytes:
        return None
    arr = np.frombuffer(raw_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        return None

    detector = cv2.QRCodeDetector()
    data, _, _ = detector.detectAndDecode(img)
    if data and data.strip():
        return data.strip()

    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    data, _, _ = detector.detectAndDecode(gray)
    if data and data.strip():
        return data.strip()

    _, thresh = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    data, _, _ = detector.detectAndDecode(thresh)
    if data and data.strip():
        return data.strip()

    resized = cv2.resize(gray, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
    data, _, _ = detector.detectAndDecode(resized)
    if data and data.strip():
        return data.strip()

    return None


def is_student_enrolled_in_class(student: Student, class_id: int | None) -> bool:
    """Check if student belongs to the session's class."""
    if not class_id:
        return False
    if student.class_id == class_id:
        return True
    return (
        db.session.query(StudentEnrollment.id)
        .filter(
            StudentEnrollment.student_id == student.id,
            StudentEnrollment.class_id == class_id,
            StudentEnrollment.is_active.is_(True),
        )
        .first()
        is not None
    )


def submit_student_qr_attendance(
    *,
    student: Student,
    qr_token: str,
    now_utc: datetime | None = None,
) -> tuple[bool, str, AttendanceRecord | None]:
    """Validate rotating QR challenge, session, enrollment, and duplicates; save to PostgreSQL."""
    cleaned_token = (qr_token or "").strip()
    if not cleaned_token:
        return False, "No QR token was found. Upload a clear QR image or enter the QR code token.", None

    now = now_utc or datetime.now(timezone.utc)
    session_obj: AttendanceSession | None = None

    if cleaned_token.startswith("CFQR2."):
        parts = cleaned_token.split(".")
        if len(parts) != 4:
            return False, "Malformed QR token.", None
        _, sess_id_str, nonce, sig_prefix = parts
        try:
            sess_id = int(sess_id_str)
        except ValueError:
            return False, "Invalid QR session reference.", None

        challenge = (
            db.session.query(QrChallenge)
            .filter(
                QrChallenge.session_id == sess_id,
                QrChallenge.token_nonce == nonce,
            )
            .first()
        )
        if not challenge or not hmac.compare_digest(challenge.signature[:16], sig_prefix):
            return False, "Invalid QR code. No matching active QR challenge exists.", None

        latest = get_latest_qr_challenge(sess_id)
        if latest and latest.id != challenge.id:
            return False, "Expired QR code: a newer 30-second QR code has already been issued.", None

        challenge_exp = _ensure_utc(challenge.expires_at)
        if challenge_exp and now > challenge_exp:
            return False, "QR code has expired (30-second window ended). Scan the refreshed QR code.", None

        session_obj = db.session.get(AttendanceSession, sess_id)
    else:
        session_obj = (
            db.session.query(AttendanceSession)
            .filter(AttendanceSession.qr_token == cleaned_token)
            .first()
        )

    if not session_obj:
        return False, "Invalid QR code. No matching attendance session exists.", None

    if session_obj.is_finalized or not session_obj.is_active or session_obj.status != "active":
        return False, "This attendance session has already been closed or finalized.", None

    expires_at = _ensure_utc(session_obj.expires_at)
    if expires_at and now > expires_at:
        return False, "Attendance session QR window has expired.", None

    if not is_student_enrolled_in_class(student, session_obj.class_id):
        return False, "Access denied: you are not enrolled in this class for the selected session.", None

    existing = (
        db.session.query(AttendanceRecord)
        .filter(
            AttendanceRecord.session_id == session_obj.id,
            AttendanceRecord.student_id == student.id,
        )
        .first()
    )
    if existing:
        return False, "Duplicate submission blocked: your attendance for this session is already recorded.", existing

    record = AttendanceRecord(
        session_id=session_obj.id,
        student_id=student.id,
        subject_id=session_obj.subject_id,
        attendance_date=session_obj.session_date,
        status="Present",
        marked_via="qr",
        marked_by_user_id=student.user_id,
    )
    try:
        db.session.add(record)
        db.session.flush()
        record_audit_log(
            user_id=student.user_id,
            action="QR_ATTENDANCE_MARKED",
            entity_type="attendance_record",
            entity_id=record.id,
            details=(
                f"Student {student.register_number} marked PRESENT via rotating QR for "
                f"Session {session_obj.id} ({session_obj.subject.code}, "
                f"{session_obj.session_date} P{session_obj.period_number})."
            ),
        )
        create_notification(
            user_id=student.user_id,
            title="Attendance Marked via QR",
            message=(
                f"Marked PRESENT for {session_obj.subject.code} - {session_obj.subject.name} "
                f"on {session_obj.session_date} (Period {session_obj.period_number})."
            ),
            category="success",
            link_url="/student/attendance",
        )
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return False, "Duplicate submission blocked: attendance already recorded.", None

    return (
        True,
        f"Attendance marked PRESENT for {session_obj.subject.code} (Period {session_obj.period_number}).",
        record,
    )
