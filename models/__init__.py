"""Central export of all CampusFlow SQLAlchemy models."""

from models.academic import (
    AcademicYear,
    ClassGroup,
    Course,
    Department,
    Enrollment,
    Semester,
    StudentEnrollment,
    Subject,
    TeacherSubjectAssignment,
    TimetableEntry,
)
from models.attendance import (
    AttendanceCorrection,
    AttendanceRecord,
    AttendanceSession,
    QrChallenge,
)
from models.people import Student, Teacher
from models.requests import LeaveRequest, OnDutyRequest
from models.system import (
    Announcement,
    AttendancePolicy,
    InstitutionSetting,
    Notification,
    PredictionHistory,
)
from models.user import AuditLog, PasswordResetOTP, User, UserPreference

__all__ = [
    "AcademicYear",
    "Announcement",
    "AttendanceCorrection",
    "AttendancePolicy",
    "AttendanceRecord",
    "AttendanceSession",
    "AuditLog",
    "ClassGroup",
    "Course",
    "Department",
    "Enrollment",
    "InstitutionSetting",
    "LeaveRequest",
    "Notification",
    "OnDutyRequest",
    "PasswordResetOTP",
    "PredictionHistory",
    "QrChallenge",
    "Semester",
    "Student",
    "StudentEnrollment",
    "Subject",
    "Teacher",
    "TeacherSubjectAssignment",
    "TimetableEntry",
    "User",
    "UserPreference",
]
