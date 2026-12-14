"""Backward-compatible additive reconciliation with existing campusflow_v2 PostgreSQL schema.

Revision ID: 0001_reconcile_campusflow_v2
Revises:
Create Date: 2026-12-13 20:15:00
"""

from alembic import op
import sqlalchemy as sa
from database import db
import models


revision = "0001_reconcile_campusflow_v2"
down_revision = None
branch_labels = None
depends_on = None


def _has_table(insp, name: str) -> bool:
    return insp.has_table(name)


def _has_col(insp, table: str, col: str) -> bool:
    return any(c["name"] == col for c in insp.get_columns(table))


def _has_index(insp, table: str, index_name: str) -> bool:
    return any(ix["name"] == index_name for ix in insp.get_indexes(table))


def upgrade():
    bind = op.get_bind()

    # Create any missing model tables without deleting existing data
    db.metadata.create_all(bind=bind)

    insp = sa.inspect(bind)

    # 1. Reconcile `users` (preserve existing admin user & password_hash)
    if _has_table(insp, "users"):
        if not _has_col(insp, "users", "username"):
            op.add_column("users", sa.Column("username", sa.String(length=80), nullable=True))
            bind.execute(sa.text("UPDATE users SET username = LOWER(email) WHERE username IS NULL"))
        if not _has_col(insp, "users", "must_change_password"):
            op.add_column(
                "users",
                sa.Column(
                    "must_change_password",
                    sa.Boolean(),
                    nullable=False,
                    server_default=sa.text("false"),
                ),
            )
        if not _has_col(insp, "users", "updated_at"):
            op.add_column(
                "users",
                sa.Column(
                    "updated_at",
                    sa.DateTime(timezone=True),
                    nullable=False,
                    server_default=sa.text("CURRENT_TIMESTAMP"),
                ),
            )
        if not _has_col(insp, "users", "last_login_at"):
            op.add_column(
                "users", sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True)
            )
        insp = sa.inspect(bind)
        if not _has_index(insp, "users", "ix_users_username"):
            op.create_index("ix_users_username", "users", ["username"], unique=True)
        if not _has_index(insp, "users", "uq_single_admin_role"):
            op.create_index(
                "uq_single_admin_role",
                "users",
                ["role"],
                unique=True,
                postgresql_where=sa.text("role = 'admin'"),
            )

    # 2. Reconcile `audit_logs`
    if _has_table(insp, "audit_logs"):
        if not _has_col(insp, "audit_logs", "entity_type"):
            op.add_column("audit_logs", sa.Column("entity_type", sa.String(length=60), nullable=True))
        if not _has_col(insp, "audit_logs", "entity_id"):
            op.add_column("audit_logs", sa.Column("entity_id", sa.Integer(), nullable=True))

    # 3. Reconcile `departments`
    if _has_table(insp, "departments") and not _has_col(insp, "departments", "description"):
        op.add_column("departments", sa.Column("description", sa.Text(), nullable=True))

    # 4. Create `courses` table (missing in original schema)
    if not _has_table(insp, "courses"):
        op.create_table(
            "courses",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "department_id",
                sa.Integer(),
                sa.ForeignKey("departments.id", ondelete="RESTRICT"),
                nullable=False,
            ),
            sa.Column("code", sa.String(length=30), nullable=False, unique=True),
            sa.Column("name", sa.String(length=150), nullable=False),
            sa.Column("duration_years", sa.Integer(), nullable=False, server_default="4"),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            ),
        )
        op.create_index("ix_courses_department_id", "courses", ["department_id"], unique=False)
        op.create_index("ix_courses_code", "courses", ["code"], unique=True)

    # 5. Reconcile `academic_years`
    if _has_table(insp, "academic_years"):
        if not _has_col(insp, "academic_years", "start_date"):
            op.add_column("academic_years", sa.Column("start_date", sa.Date(), nullable=True))
        if not _has_col(insp, "academic_years", "end_date"):
            op.add_column("academic_years", sa.Column("end_date", sa.Date(), nullable=True))

    # 6. Reconcile `semesters`
    if _has_table(insp, "semesters"):
        if not _has_col(insp, "semesters", "start_date"):
            op.add_column("semesters", sa.Column("start_date", sa.Date(), nullable=True))
        if not _has_col(insp, "semesters", "end_date"):
            op.add_column("semesters", sa.Column("end_date", sa.Date(), nullable=True))
        if not _has_col(insp, "semesters", "created_at"):
            op.add_column(
                "semesters",
                sa.Column(
                    "created_at",
                    sa.DateTime(timezone=True),
                    nullable=True,
                    server_default=sa.text("CURRENT_TIMESTAMP"),
                ),
            )

    # 7. Reconcile `classes`
    if _has_table(insp, "classes"):
        if not _has_col(insp, "classes", "batch_year"):
            op.add_column(
                "classes", sa.Column("batch_year", sa.Integer(), nullable=False, server_default="2026")
            )
        if not _has_col(insp, "classes", "course_id"):
            op.add_column(
                "classes",
                sa.Column(
                    "course_id",
                    sa.Integer(),
                    sa.ForeignKey("courses.id", ondelete="RESTRICT"),
                    nullable=True,
                ),
            )
        if not _has_col(insp, "classes", "semester_id"):
            op.add_column(
                "classes",
                sa.Column(
                    "semester_id",
                    sa.Integer(),
                    sa.ForeignKey("semesters.id", ondelete="SET NULL"),
                    nullable=True,
                ),
            )

    # 8. Reconcile `teachers`
    if _has_table(insp, "teachers"):
        if not _has_col(insp, "teachers", "designation"):
            op.add_column(
                "teachers",
                sa.Column(
                    "designation",
                    sa.String(length=80),
                    nullable=False,
                    server_default="Assistant Professor",
                ),
            )
        if not _has_col(insp, "teachers", "phone"):
            op.add_column("teachers", sa.Column("phone", sa.String(length=30), nullable=True))

    # 9. Reconcile `subjects`
    if _has_table(insp, "subjects"):
        if not _has_col(insp, "subjects", "credits"):
            op.add_column(
                "subjects", sa.Column("credits", sa.Integer(), nullable=False, server_default="3")
            )
        if not _has_col(insp, "subjects", "course_id"):
            op.add_column(
                "subjects",
                sa.Column(
                    "course_id",
                    sa.Integer(),
                    sa.ForeignKey("courses.id", ondelete="RESTRICT"),
                    nullable=True,
                ),
            )
        if not _has_col(insp, "subjects", "semester_id"):
            op.add_column(
                "subjects",
                sa.Column(
                    "semester_id",
                    sa.Integer(),
                    sa.ForeignKey("semesters.id", ondelete="SET NULL"),
                    nullable=True,
                ),
            )

    # 10. Reconcile `students`
    if _has_table(insp, "students"):
        if not _has_col(insp, "students", "course_id"):
            op.add_column(
                "students",
                sa.Column(
                    "course_id",
                    sa.Integer(),
                    sa.ForeignKey("courses.id", ondelete="RESTRICT"),
                    nullable=True,
                ),
            )
        if not _has_col(insp, "students", "semester_id"):
            op.add_column(
                "students",
                sa.Column(
                    "semester_id",
                    sa.Integer(),
                    sa.ForeignKey("semesters.id", ondelete="SET NULL"),
                    nullable=True,
                ),
            )
        if not _has_col(insp, "students", "phone"):
            op.add_column("students", sa.Column("phone", sa.String(length=30), nullable=True))
        if not _has_col(insp, "students", "guardian_name"):
            op.add_column(
                "students", sa.Column("guardian_name", sa.String(length=120), nullable=True)
            )
        if not _has_col(insp, "students", "guardian_phone"):
            op.add_column(
                "students", sa.Column("guardian_phone", sa.String(length=30), nullable=True)
            )

    # 11. Reconcile `teacher_assignments`
    if _has_table(insp, "teacher_assignments"):
        if not _has_col(insp, "teacher_assignments", "semester_id"):
            op.add_column(
                "teacher_assignments",
                sa.Column(
                    "semester_id",
                    sa.Integer(),
                    sa.ForeignKey("semesters.id", ondelete="SET NULL"),
                    nullable=True,
                ),
            )
        if not _has_col(insp, "teacher_assignments", "is_active"):
            op.add_column(
                "teacher_assignments",
                sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            )

    # 12. Create `student_enrollments` if missing
    if not _has_table(insp, "student_enrollments"):
        op.create_table(
            "student_enrollments",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "student_id",
                sa.Integer(),
                sa.ForeignKey("students.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "class_id",
                sa.Integer(),
                sa.ForeignKey("classes.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "academic_year_id",
                sa.Integer(),
                sa.ForeignKey("academic_years.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "semester_id",
                sa.Integer(),
                sa.ForeignKey("semesters.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column(
                "enrolled_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            ),
            sa.UniqueConstraint("student_id", "class_id", "semester_id", name="uq_student_enrollment"),
        )
        op.create_index("ix_se_student_id", "student_enrollments", ["student_id"], unique=False)
        op.create_index("ix_se_class_id", "student_enrollments", ["class_id"], unique=False)

    # 13. Reconcile `timetables`
    if _has_table(insp, "timetables"):
        if not _has_col(insp, "timetables", "teacher_id"):
            op.add_column(
                "timetables",
                sa.Column(
                    "teacher_id",
                    sa.Integer(),
                    sa.ForeignKey("teachers.id", ondelete="CASCADE"),
                    nullable=True,
                ),
            )
        if not _has_col(insp, "timetables", "semester_id"):
            op.add_column(
                "timetables",
                sa.Column(
                    "semester_id",
                    sa.Integer(),
                    sa.ForeignKey("semesters.id", ondelete="SET NULL"),
                    nullable=True,
                ),
            )
        if not _has_col(insp, "timetables", "period_number"):
            op.add_column(
                "timetables",
                sa.Column("period_number", sa.Integer(), nullable=False, server_default="1"),
            )
        if not _has_col(insp, "timetables", "created_at"):
            op.add_column(
                "timetables",
                sa.Column(
                    "created_at",
                    sa.DateTime(timezone=True),
                    nullable=False,
                    server_default=sa.text("CURRENT_TIMESTAMP"),
                ),
            )

    # 14. Reconcile `attendance_sessions`
    if _has_table(insp, "attendance_sessions"):
        for col_name, col_def in [
            (
                "class_id",
                sa.Column(
                    "class_id",
                    sa.Integer(),
                    sa.ForeignKey("classes.id", ondelete="RESTRICT"),
                    nullable=True,
                ),
            ),
            (
                "semester_id",
                sa.Column(
                    "semester_id",
                    sa.Integer(),
                    sa.ForeignKey("semesters.id", ondelete="SET NULL"),
                    nullable=True,
                ),
            ),
            ("period_number", sa.Column("period_number", sa.Integer(), nullable=False, server_default="1")),
            ("qr_token", sa.Column("qr_token", sa.String(length=128), nullable=True)),
            ("qr_image_filename", sa.Column("qr_image_filename", sa.String(length=200), nullable=True)),
            ("expires_at", sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True)),
            ("is_active", sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true"))),
            ("is_finalized", sa.Column("is_finalized", sa.Boolean(), nullable=False, server_default=sa.text("false"))),
            ("finalized_at", sa.Column("finalized_at", sa.DateTime(timezone=True), nullable=True)),
            (
                "created_at",
                sa.Column(
                    "created_at",
                    sa.DateTime(timezone=True),
                    nullable=False,
                    server_default=sa.text("CURRENT_TIMESTAMP"),
                ),
            ),
        ]:
            if not _has_col(insp, "attendance_sessions", col_name):
                op.add_column("attendance_sessions", col_def)
        insp = sa.inspect(bind)
        if not _has_index(insp, "attendance_sessions", "ix_as_qr_token"):
            op.create_index("ix_as_qr_token", "attendance_sessions", ["qr_token"], unique=True)

    # 15. Reconcile `attendance_records` (additive columns + backward-compatible check constraint widening)
    if _has_table(insp, "attendance_records"):
        if not _has_col(insp, "attendance_records", "marked_by_user_id"):
            op.add_column(
                "attendance_records",
                sa.Column(
                    "marked_by_user_id",
                    sa.Integer(),
                    sa.ForeignKey("users.id", ondelete="SET NULL"),
                    nullable=True,
                ),
            )
        if not _has_col(insp, "attendance_records", "updated_at"):
            op.add_column(
                "attendance_records",
                sa.Column(
                    "updated_at",
                    sa.DateTime(timezone=True),
                    nullable=False,
                    server_default=sa.text("CURRENT_TIMESTAMP"),
                ),
            )
        if not _has_col(insp, "attendance_records", "correction_reason"):
            op.add_column(
                "attendance_records", sa.Column("correction_reason", sa.Text(), nullable=True)
            )
        # Widen check constraints safely so existing Title-Case values and OD/Late/policy values both pass
        bind.execute(
            sa.text(
                "ALTER TABLE attendance_records DROP CONSTRAINT IF EXISTS attendance_records_status_check"
            )
        )
        bind.execute(
            sa.text(
                "ALTER TABLE attendance_records ADD CONSTRAINT attendance_records_status_check "
                "CHECK (status IN ('Present', 'Absent', 'Late', 'OD', 'Excused', 'present', 'absent', 'late', 'od', 'excused'))"
            )
        )
        bind.execute(
            sa.text(
                "ALTER TABLE attendance_records DROP CONSTRAINT IF EXISTS attendance_records_marked_via_check"
            )
        )
        bind.execute(
            sa.text(
                "ALTER TABLE attendance_records ADD CONSTRAINT attendance_records_marked_via_check "
                "CHECK (marked_via IN ('qr', 'manual', 'leave_policy', 'od_policy'))"
            )
        )

    # 16. Create missing tables: leave_requests, on_duty_requests, notifications, announcements, settings
    if not _has_table(insp, "leave_requests"):
        op.create_table(
            "leave_requests",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("student_id", sa.Integer(), sa.ForeignKey("students.id", ondelete="CASCADE"), nullable=False),
            sa.Column("start_date", sa.Date(), nullable=False),
            sa.Column("end_date", sa.Date(), nullable=False),
            sa.Column("leave_type", sa.String(length=40), nullable=False, server_default="Medical / Personal"),
            sa.Column("reason", sa.Text(), nullable=False),
            sa.Column("document_path", sa.String(length=255), nullable=True),
            sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
            sa.Column("reviewed_by_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
            sa.Column("review_remarks", sa.Text(), nullable=True),
            sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.CheckConstraint("status IN ('pending', 'approved', 'rejected')", name="ck_leave_status"),
            sa.CheckConstraint("end_date >= start_date", name="ck_leave_dates"),
        )
        op.create_index("ix_leave_student_id", "leave_requests", ["student_id"], unique=False)
        op.create_index("ix_leave_status", "leave_requests", ["status"], unique=False)

    if not _has_table(insp, "on_duty_requests"):
        op.create_table(
            "on_duty_requests",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("student_id", sa.Integer(), sa.ForeignKey("students.id", ondelete="CASCADE"), nullable=False),
            sa.Column("start_date", sa.Date(), nullable=False),
            sa.Column("end_date", sa.Date(), nullable=False),
            sa.Column("event_name", sa.String(length=160), nullable=False),
            sa.Column("organizer", sa.String(length=160), nullable=True),
            sa.Column("reason", sa.Text(), nullable=False),
            sa.Column("document_path", sa.String(length=255), nullable=True),
            sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
            sa.Column("reviewed_by_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
            sa.Column("review_remarks", sa.Text(), nullable=True),
            sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.CheckConstraint("status IN ('pending', 'approved', 'rejected')", name="ck_od_status"),
            sa.CheckConstraint("end_date >= start_date", name="ck_od_dates"),
        )
        op.create_index("ix_od_student_id", "on_duty_requests", ["student_id"], unique=False)
        op.create_index("ix_od_status", "on_duty_requests", ["status"], unique=False)

    if not _has_table(insp, "notifications"):
        op.create_table(
            "notifications",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("title", sa.String(length=160), nullable=False),
            sa.Column("message", sa.Text(), nullable=False),
            sa.Column("category", sa.String(length=40), nullable=False, server_default="info"),
            sa.Column("link_url", sa.String(length=255), nullable=True),
            sa.Column("is_read", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        )
        op.create_index("ix_notif_user_id", "notifications", ["user_id"], unique=False)
        op.create_index("ix_notif_is_read", "notifications", ["is_read"], unique=False)

    if not _has_table(insp, "announcements"):
        op.create_table(
            "announcements",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("title", sa.String(length=180), nullable=False),
            sa.Column("content", sa.Text(), nullable=False),
            sa.Column("target_role", sa.String(length=20), nullable=False, server_default="all"),
            sa.Column("created_by_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.CheckConstraint("target_role IN ('all', 'teacher', 'student')", name="ck_announcement_target"),
        )

    if not _has_table(insp, "settings"):
        op.create_table(
            "settings",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("institution_name", sa.String(length=180), nullable=False, server_default="CampusFlow Institute of Technology"),
            sa.Column("institution_code", sa.String(length=40), nullable=False, server_default="CFIT"),
            sa.Column("institution_email", sa.String(length=150), nullable=True),
            sa.Column("institution_phone", sa.String(length=40), nullable=True),
            sa.Column("institution_address", sa.Text(), nullable=True),
            sa.Column("attendance_threshold", sa.Float(), nullable=False, server_default="75.0"),
            sa.Column("qr_expiry_minutes", sa.Integer(), nullable=False, server_default="10"),
            sa.Column("count_od_as_present", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("count_approved_leave_as_present", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("current_academic_year_id", sa.Integer(), sa.ForeignKey("academic_years.id", ondelete="SET NULL"), nullable=True),
            sa.Column("current_semester_id", sa.Integer(), sa.ForeignKey("semesters.id", ondelete="SET NULL"), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.CheckConstraint("attendance_threshold >= 1 AND attendance_threshold <= 100", name="ck_settings_threshold"),
            sa.CheckConstraint("qr_expiry_minutes >= 1 AND qr_expiry_minutes <= 180", name="ck_settings_qr_expiry"),
        )


def downgrade():
    # Intentionally non-destructive: never drop existing campusflow_v2 tables or data.
    pass
