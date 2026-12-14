"""CampusFlow - Single-Institution AI-Powered Smart QR Attendance Management System."""

from __future__ import annotations

import os
from pathlib import Path

import click
from flask import Flask, current_app, g, render_template, request
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from config import Config, validate_postgres_uri
from database import check_db_connection, db, migrate
from models import InstitutionSetting
from routes import register_blueprints
from services.auth_service import (
    admin_exists,
    create_single_admin,
    get_csrf_token,
    get_current_user,
    reset_existing_admin_password,
    validate_csrf,
)
from services.notification_service import get_unread_notification_count


def create_app(test_config: dict | None = None) -> Flask:
    """Create and configure the single CampusFlow Flask application."""
    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.config.from_object(Config)
    if test_config:
        app.config.update(test_config)

    # Strictly forbid SQLite or non-PostgreSQL backends
    app.config["SQLALCHEMY_DATABASE_URI"] = validate_postgres_uri(
        app.config.get("SQLALCHEMY_DATABASE_URI")
    )

    for folder_key in ("UPLOAD_FOLDER", "EXPORT_FOLDER", "QR_FOLDER", "CHART_FOLDER"):
        Path(app.config[folder_key]).mkdir(parents=True, exist_ok=True)

    db.init_app(app)
    migrate.init_app(app, db)
    app.jinja_env.globals["csrf_token"] = get_csrf_token
    register_blueprints(app)

    @app.before_request
    def guard_database_and_csrf():
        if request.endpoint == "static" or request.path == "/health":
            return None

        uri = current_app.config.get("SQLALCHEMY_DATABASE_URI", "")
        if "YOUR_PASSWORD" in uri:
            return (
                render_template(
                    "errors/db_error.html",
                    error_message=(
                        "PostgreSQL password placeholder detected in .env (YOUR_PASSWORD). "
                        "Edit .env and replace YOUR_PASSWORD with your local PostgreSQL password for campusflow_v2."
                    ),
                ),
                503,
            )

        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            if not validate_csrf():
                return render_template("errors/403.html", reason="Invalid or missing CSRF token."), 403
        return None

    @app.context_processor
    def inject_globals():
        user = None
        unread = 0
        inst = None
        try:
            user = get_current_user()
            if user:
                unread = get_unread_notification_count(user.id)
            inst = db.session.query(InstitutionSetting).first()
        except SQLAlchemyError:
            db.session.rollback()
        return {
            "current_user": user,
            "csrf_token": get_csrf_token,
            "unread_notifications": unread,
            "institution": inst,
        }

    @app.errorhandler(403)
    def forbidden(_err):
        return render_template("errors/403.html", reason=None), 403

    @app.errorhandler(404)
    def not_found(_err):
        return render_template("errors/404.html"), 404

    @app.errorhandler(OperationalError)
    def handle_db_operational_error(err):
        db.session.rollback()
        return (
            render_template(
                "errors/db_error.html",
                error_message=f"PostgreSQL connection error: {err.orig if hasattr(err, 'orig') else err}",
            ),
            503,
        )

    @app.errorhandler(500)
    def internal_error(_err):
        db.session.rollback()
        return render_template("errors/500.html"), 500

    @app.cli.command("init-admin")
    @click.option("--username", prompt=True)
    @click.option("--email", prompt=True)
    @click.option("--full-name", prompt="Full Name")
    @click.option("--password", prompt=True, hide_input=True, confirmation_prompt=True)
    def init_admin_command(username: str, email: str, full_name: str, password: str):
        """Initialize the single institutional administrator account."""
        ok, msg = check_db_connection(app)
        if not ok:
            click.echo(f"ERROR: {msg}", err=True)
            raise SystemExit(1)
        if admin_exists():
            click.echo("ERROR: An administrator account already exists (single-admin policy).", err=True)
            raise SystemExit(1)
        admin = create_single_admin(
            username=username, email=email, full_name=full_name, password=password
        )
        click.echo(f"Single administrator '{admin.username}' created successfully.")

    @app.cli.command("reset-admin-password")
    @click.option(
        "--password",
        prompt="New Admin Password",
        hide_input=True,
        confirmation_prompt="Confirm New Admin Password",
    )
    def reset_admin_password_command(password: str):
        """Securely reset the password of the existing single administrator account."""
        ok, msg = check_db_connection(app)
        if not ok:
            click.echo(f"ERROR: {msg}", err=True)
            raise SystemExit(1)
        try:
            admin = reset_existing_admin_password(password)
        except ValueError as exc:
            click.echo(f"ERROR: {exc}", err=True)
            raise SystemExit(1)
        click.echo(
            f"Password reset and verified for existing administrator '{admin.email}' (id={admin.id})."
        )

    return app


app = create_app()


if __name__ == "__main__":
    host = app.config.get("HOST", "127.0.0.1")
    port = int(app.config.get("PORT", 5051))
    ok, message = check_db_connection(app)
    print("=" * 64)
    print(f"CampusFlow Smart QR Attendance System")
    print(f"PostgreSQL Check: {'OK - ' + message if ok else 'WARNING - ' + message}")
    print(f"Local URL: http://{host}:{port}")
    print("=" * 64)
    app.run(host=host, port=port, debug=os.getenv("FLASK_ENV") == "development")
