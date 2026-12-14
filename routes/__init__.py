"""Blueprint registration for CampusFlow."""

from routes.admin import admin_bp
from routes.auth import auth_bp
from routes.common import common_bp
from routes.student import student_bp
from routes.teacher import teacher_bp


def register_blueprints(app) -> None:
    """Attach all Flask blueprints to the single CampusFlow app."""
    app.register_blueprint(common_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(teacher_bp)
    app.register_blueprint(student_bp)
