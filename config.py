"""Application configuration for CampusFlow (PostgreSQL-only)."""

from __future__ import annotations

import os
from datetime import timedelta
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


class ConfigurationError(RuntimeError):
    """Raised when required configuration violates CampusFlow database rules."""


def validate_postgres_uri(uri: str | None) -> str:
    """Ensure the configured database URI strictly targets PostgreSQL campusflow_v2."""
    if not uri or not uri.strip():
        raise ConfigurationError(
            "DATABASE_URL is not set. Configure PostgreSQL in .env, e.g. "
            "DATABASE_URL=postgresql://postgres:YOUR_PASSWORD@localhost:5432/campusflow_v2"
        )
    cleaned = uri.strip()
    lowered = cleaned.lower()
    if lowered.startswith("sqlite"):
        raise ConfigurationError(
            "SQLite is strictly prohibited. CampusFlow requires PostgreSQL (campusflow_v2)."
        )
    if not (lowered.startswith("postgresql://") or lowered.startswith("postgresql+psycopg2://")):
        raise ConfigurationError(
            "Unsupported database backend. Only PostgreSQL (postgresql://) is permitted."
        )
    if lowered.startswith("postgresql://"):
        return "postgresql+psycopg2://" + cleaned[len("postgresql://") :]
    return cleaned


class Config:
    """Base configuration for single-institution CampusFlow."""

    APP_NAME = "CampusFlow"
    BASE_DIR = BASE_DIR

    SECRET_KEY = os.getenv("SECRET_KEY") or "dev-insecure-fallback-change-in-env"
    SQLALCHEMY_DATABASE_URI = os.getenv(
        "DATABASE_URL",
        "postgresql://postgres:YOUR_PASSWORD@localhost:5432/campusflow_v2",
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {
        "pool_pre_ping": True,
        "pool_recycle": 300,
    }

    # Session & Cookie Security
    PERMANENT_SESSION_LIFETIME = timedelta(hours=8)
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.getenv("FLASK_ENV") == "production"

    # File Uploads & Exports
    UPLOAD_FOLDER = str(BASE_DIR / "uploads")
    EXPORT_FOLDER = str(BASE_DIR / "exports")
    QR_FOLDER = str(BASE_DIR / "static" / "images" / "qr")
    CHART_FOLDER = str(BASE_DIR / "static" / "images" / "charts")
    MAX_CONTENT_LENGTH = 5 * 1024 * 1024  # 5 MB max upload
    ALLOWED_DOC_EXTENSIONS = {"pdf", "png", "jpg", "jpeg"}
    ALLOWED_QR_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}

    # Server
    PORT = int(os.getenv("PORT", "5051"))
    HOST = os.getenv("HOST", "127.0.0.1")

    # Optional external AI configuration
    OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
    OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip()

    # Attendance defaults (overridden by PostgreSQL InstitutionSetting table)
    DEFAULT_ATTENDANCE_THRESHOLD = 75.0
    DEFAULT_QR_EXPIRY_MINUTES = 10

    # SMTP Email Configuration (for Forgot Password OTP)
    SMTP_HOST = os.getenv("SMTP_HOST", "").strip()
    SMTP_PORT = int(os.getenv("SMTP_PORT", "587") or "587")
    SMTP_USERNAME = os.getenv("SMTP_USERNAME", "").strip()
    SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "").strip()
    SMTP_FROM_EMAIL = os.getenv("SMTP_FROM_EMAIL", "").strip()
    SMTP_USE_TLS = os.getenv("SMTP_USE_TLS", "true").strip().lower() in {"1", "true", "yes", "on"}

    # Password Recovery OTP Policy
    OTP_EXPIRY_MINUTES = 10
    OTP_RATE_LIMIT_COUNT = 3
    OTP_RATE_LIMIT_WINDOW_MINUTES = 15
