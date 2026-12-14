"""Academic structure, assignments, enrollments, and timetable models aligned with campusflow_v2."""

from __future__ import annotations

from sqlalchemy import CheckConstraint, UniqueConstraint

from database import db
from models.user import utcnow


class Department(db.Model):
    """Academic department within the single CampusFlow institution."""

    __tablename__ = "departments"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), unique=True, nullable=False)
    code = db.Column(db.String(20), unique=True, nullable=False, index=True)
    description = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    courses = db.relationship("Course", back_populates="department", lazy="dynamic")
    classes = db.relationship("ClassGroup", back_populates="department", lazy="dynamic")
    subjects = db.relationship("Subject", back_populates="department", lazy="dynamic")
    teachers = db.relationship("Teacher", back_populates="department", lazy="dynamic")
    students = db.relationship("Student", back_populates="department", lazy="dynamic")


class Course(db.Model):
    """Degree or academic programme belonging to a department."""

    __tablename__ = "courses"

    id = db.Column(db.Integer, primary_key=True)
    department_id = db.Column(
        db.Integer, db.ForeignKey("departments.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    code = db.Column(db.String(30), unique=True, nullable=False, index=True)
    name = db.Column(db.String(150), nullable=False)
    duration_years = db.Column(db.Integer, nullable=False, default=4)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    department = db.relationship("Department", back_populates="courses")
    classes = db.relationship("ClassGroup", back_populates="course", lazy="dynamic")
    subjects = db.relationship("Subject", back_populates="course", lazy="dynamic")
    students = db.relationship("Student", back_populates="course", lazy="dynamic")


class AcademicYear(db.Model):
    """Institutional academic year."""

    __tablename__ = "academic_years"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(30), unique=True, nullable=False)
    start_date = db.Column(db.Date, nullable=True)
    end_date = db.Column(db.Date, nullable=True)
    is_current = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    semesters = db.relationship("Semester", back_populates="academic_year", lazy="dynamic")


class Semester(db.Model):
    """Academic semester inside an academic year."""

    __tablename__ = "semesters"

    id = db.Column(db.Integer, primary_key=True)
    academic_year_id = db.Column(
        db.Integer, db.ForeignKey("academic_years.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    number = db.Column(db.Integer, nullable=False)
    name = db.Column(db.String(40), nullable=False)
    start_date = db.Column(db.Date, nullable=True)
    end_date = db.Column(db.Date, nullable=True)
    is_current = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=True, default=utcnow)

    academic_year = db.relationship("AcademicYear", back_populates="semesters")

    __table_args__ = (
        CheckConstraint("number >= 1 AND number <= 8", name="semesters_number_check"),
    )


class ClassGroup(db.Model):
    """Class / Section stored in existing `classes` table."""

    __tablename__ = "classes"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(60), nullable=False)
    section = db.Column(db.String(20), nullable=False, default="A")
    department_id = db.Column(
        db.Integer, db.ForeignKey("departments.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    year = db.Column(db.Integer, nullable=False, default=1)
    semester = db.Column(db.Integer, nullable=False, default=1)
    academic_year = db.Column(db.String(20), nullable=False, default="2026-2027")
    batch_year = db.Column(db.Integer, nullable=False, default=2026)
    course_id = db.Column(
        db.Integer, db.ForeignKey("courses.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    semester_id = db.Column(
        db.Integer, db.ForeignKey("semesters.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    department = db.relationship("Department", back_populates="classes")
    course = db.relationship("Course", back_populates="classes")
    semester_ref = db.relationship("Semester", foreign_keys=[semester_id])
    students = db.relationship("Student", back_populates="class_group", lazy="dynamic")

    __table_args__ = (
        CheckConstraint("year >= 1 AND year <= 4", name="classes_year_check"),
        CheckConstraint("semester >= 1 AND semester <= 8", name="classes_semester_check"),
        UniqueConstraint(
            "name", "section", "department_id", "academic_year", name="uq_class_sec_dept_ay"
        ),
    )


class Subject(db.Model):
    """Academic subject stored in existing `subjects` table."""

    __tablename__ = "subjects"

    id = db.Column(db.Integer, primary_key=True)
    subject_name = db.Column(db.String(150), nullable=False)
    subject_code = db.Column(db.String(30), unique=True, nullable=False, index=True)
    department_id = db.Column(
        db.Integer, db.ForeignKey("departments.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    class_id = db.Column(
        db.Integer, db.ForeignKey("classes.id", ondelete="SET NULL"), nullable=True, index=True
    )
    teacher_id = db.Column(
        db.Integer, db.ForeignKey("teachers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    semester = db.Column(db.Integer, nullable=False, default=1)
    academic_year = db.Column(db.String(20), nullable=False, default="2026-2027")
    credits = db.Column(db.Integer, nullable=False, default=3)
    course_id = db.Column(
        db.Integer, db.ForeignKey("courses.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    semester_id = db.Column(
        db.Integer, db.ForeignKey("semesters.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    department = db.relationship("Department", back_populates="subjects")
    course = db.relationship("Course", back_populates="subjects")
    semester_ref = db.relationship("Semester", foreign_keys=[semester_id])

    __table_args__ = (
        CheckConstraint("semester >= 1 AND semester <= 8", name="subjects_semester_check"),
    )

    @property
    def name(self) -> str:
        return self.subject_name

    @name.setter
    def name(self, value: str) -> None:
        self.subject_name = value

    @property
    def code(self) -> str:
        return self.subject_code

    @code.setter
    def code(self, value: str) -> None:
        self.subject_code = value


class TeacherSubjectAssignment(db.Model):
    """Maps a teacher to an assigned subject and class in existing `teacher_assignments`."""

    __tablename__ = "teacher_assignments"

    id = db.Column(db.Integer, primary_key=True)
    teacher_id = db.Column(
        db.Integer, db.ForeignKey("teachers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    subject_id = db.Column(
        db.Integer, db.ForeignKey("subjects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    class_id = db.Column(
        db.Integer, db.ForeignKey("classes.id", ondelete="CASCADE"), nullable=True, index=True
    )
    semester_id = db.Column(
        db.Integer, db.ForeignKey("semesters.id", ondelete="SET NULL"), nullable=True
    )
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    assigned_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    teacher = db.relationship("Teacher", back_populates="assignments")
    subject = db.relationship("Subject")
    class_group = db.relationship("ClassGroup")
    semester = db.relationship("Semester")

    __table_args__ = (
        UniqueConstraint("teacher_id", "subject_id", name="uq_teacher_subject_assign"),
    )


class Enrollment(db.Model):
    """Existing subject enrollment table (`enrollments`)."""

    __tablename__ = "enrollments"

    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(
        db.Integer, db.ForeignKey("students.id", ondelete="CASCADE"), nullable=False, index=True
    )
    subject_id = db.Column(
        db.Integer, db.ForeignKey("subjects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    enrolled_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    __table_args__ = (
        UniqueConstraint("student_id", "subject_id", name="uq_enrollment_student_subject"),
    )


class StudentEnrollment(db.Model):
    """Tracks student enrollment into classes and semesters."""

    __tablename__ = "student_enrollments"

    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(
        db.Integer, db.ForeignKey("students.id", ondelete="CASCADE"), nullable=False, index=True
    )
    class_id = db.Column(
        db.Integer, db.ForeignKey("classes.id", ondelete="CASCADE"), nullable=False, index=True
    )
    academic_year_id = db.Column(
        db.Integer, db.ForeignKey("academic_years.id", ondelete="SET NULL"), nullable=True
    )
    semester_id = db.Column(
        db.Integer, db.ForeignKey("semesters.id", ondelete="SET NULL"), nullable=True
    )
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    enrolled_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    student = db.relationship("Student", back_populates="enrollments")
    class_group = db.relationship("ClassGroup")
    academic_year = db.relationship("AcademicYear")
    semester = db.relationship("Semester")

    __table_args__ = (
        UniqueConstraint("student_id", "class_id", "semester_id", name="uq_student_enrollment"),
    )


class TimetableEntry(db.Model):
    """Class timetable entry stored in existing `timetables` table."""

    __tablename__ = "timetables"

    id = db.Column(db.Integer, primary_key=True)
    subject_id = db.Column(
        db.Integer, db.ForeignKey("subjects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    class_id = db.Column(
        db.Integer, db.ForeignKey("classes.id", ondelete="CASCADE"), nullable=True, index=True
    )
    teacher_id = db.Column(
        db.Integer, db.ForeignKey("teachers.id", ondelete="CASCADE"), nullable=True, index=True
    )
    semester_id = db.Column(
        db.Integer, db.ForeignKey("semesters.id", ondelete="SET NULL"), nullable=True
    )
    day_of_week = db.Column(db.Integer, nullable=False)
    period_number = db.Column(db.Integer, nullable=False, default=1)
    start_time = db.Column(db.String(10), nullable=False)
    end_time = db.Column(db.String(10), nullable=False)
    room = db.Column(db.String(40), nullable=False, default="Room 101")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    class_group = db.relationship("ClassGroup")
    subject = db.relationship("Subject")
    teacher = db.relationship("Teacher")
    semester = db.relationship("Semester")

    __table_args__ = (
        CheckConstraint("day_of_week >= 0 AND day_of_week <= 6", name="timetables_day_of_week_check"),
    )

    @property
    def room_number(self) -> str:
        return self.room

    @room_number.setter
    def room_number(self, value: str) -> None:
        self.room = value
