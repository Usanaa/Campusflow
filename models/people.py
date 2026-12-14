"""Teacher and Student profile models aligned with campusflow_v2."""

from __future__ import annotations

from database import db
from models.user import utcnow


class Teacher(db.Model):
    """Faculty / Teacher profile (`teachers` table)."""

    __tablename__ = "teachers"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    employee_code = db.Column(db.String(40), unique=True, nullable=False, index=True)
    department_id = db.Column(
        db.Integer, db.ForeignKey("departments.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    designation = db.Column(db.String(80), nullable=False, default="Assistant Professor")
    phone = db.Column(db.String(30), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    user = db.relationship("User", back_populates="teacher_profile")
    department = db.relationship("Department", back_populates="teachers")
    assignments = db.relationship(
        "TeacherSubjectAssignment",
        back_populates="teacher",
        lazy="dynamic",
        cascade="all, delete-orphan",
    )

    @property
    def employee_id(self) -> str:
        return self.employee_code

    @employee_id.setter
    def employee_id(self, value: str) -> None:
        self.employee_code = value

    def __repr__(self) -> str:
        return f"<Teacher {self.employee_code}>"


class Student(db.Model):
    """Student profile (`students` table)."""

    __tablename__ = "students"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    roll_number = db.Column(db.String(40), unique=True, nullable=False, index=True)
    department_id = db.Column(
        db.Integer, db.ForeignKey("departments.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    course_id = db.Column(
        db.Integer, db.ForeignKey("courses.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    class_id = db.Column(
        db.Integer, db.ForeignKey("classes.id", ondelete="SET NULL"), nullable=True, index=True
    )
    semester_id = db.Column(
        db.Integer, db.ForeignKey("semesters.id", ondelete="SET NULL"), nullable=True, index=True
    )
    phone = db.Column(db.String(30), nullable=True)
    guardian_name = db.Column(db.String(120), nullable=True)
    guardian_phone = db.Column(db.String(30), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    user = db.relationship("User", back_populates="student_profile")
    department = db.relationship("Department", back_populates="students")
    course = db.relationship("Course", back_populates="students")
    class_group = db.relationship("ClassGroup", back_populates="students")
    semester = db.relationship("Semester")
    enrollments = db.relationship(
        "StudentEnrollment",
        back_populates="student",
        lazy="dynamic",
        cascade="all, delete-orphan",
    )

    @property
    def register_number(self) -> str:
        return self.roll_number

    @register_number.setter
    def register_number(self, value: str) -> None:
        self.roll_number = value

    def __repr__(self) -> str:
        return f"<Student {self.roll_number}>"
