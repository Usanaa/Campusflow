"""Database initialization and PostgreSQL connectivity checks for CampusFlow."""

from __future__ import annotations

from typing import Tuple

from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

db = SQLAlchemy()
migrate = Migrate()


def check_db_connection(app) -> Tuple[bool, str]:
    """Verify live PostgreSQL connectivity without modifying or resetting data."""
    uri = app.config.get("SQLALCHEMY_DATABASE_URI", "")
    if "YOUR_PASSWORD" in uri:
        return (
            False,
            "PostgreSQL password placeholder detected in .env (YOUR_PASSWORD). "
            "Update DATABASE_URL in .env with your local PostgreSQL password.",
        )
    try:
        with app.app_context():
            result = db.session.execute(text("SELECT current_database(), version()")).first()
            db.session.rollback()
            if result:
                return True, f"Connected to PostgreSQL database '{result[0]}'."
            return False, "Connected, but database verification query returned no rows."
    except SQLAlchemyError as exc:
        return False, f"PostgreSQL connection failed: {exc}"
    except Exception as exc:  # pragma: no cover - defensive guard
        return False, f"Database check error: {exc}"
