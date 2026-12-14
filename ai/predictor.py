"""AI Attendance Prediction & Risk Analysis module backed by PostgreSQL records."""

from __future__ import annotations

from typing import Any

from database import db
from models import AttendanceRecord, AttendanceSession, Student
from services.attendance_service import (
    compute_student_attendance_summary,
    is_status_counted_present,
)
from services.auth_service import get_institution_settings


def analyze_student_attendance_risk(
    student: Student,
    *,
    projection_horizon: int = 10,
    settings=None,
) -> dict[str, Any]:
    """Compute actual metrics plus clearly distinguished AI trend predictions for a student."""
    if settings is None:
        settings = get_institution_settings()

    summary = compute_student_attendance_summary(student.id, settings=settings)
    threshold = summary["threshold"]

    # Fetch chronological records for trend analysis
    rows = (
        db.session.query(AttendanceRecord, AttendanceSession)
        .join(AttendanceSession, AttendanceRecord.session_id == AttendanceSession.id)
        .filter(AttendanceRecord.student_id == student.id)
        .order_by(AttendanceSession.session_date.asc(), AttendanceSession.period_number.asc())
        .all()
    )

    if not rows:
        return {
            "student": student,
            "actual": summary,
            "has_sufficient_data": False,
            "recent_rate": None,
            "trend_direction": "Insufficient Data",
            "predicted_percentage": None,
            "risk_level": "No Data",
            "consecutive_absences": 0,
            "safe_buffer_classes": 0,
            "classes_needed_to_recover": 0,
            "suggestions": [
                "No conducted attendance sessions recorded yet. Predictions will appear once classes begin."
            ],
        }

    # Weighted recent trajectory (last 10 vs overall)
    binary_series = [
        1.0 if is_status_counted_present(rec.status, settings) else 0.0 for rec, _ in rows
    ]
    recent_window = binary_series[-min(10, len(binary_series)) :]
    recent_rate = round((sum(recent_window) / len(recent_window)) * 100.0, 2)
    overall_rate = summary["percentage"]
    delta = recent_rate - overall_rate

    if delta >= 4.0:
        trend_direction = "Improving"
    elif delta <= -4.0:
        trend_direction = "Declining"
    else:
        trend_direction = "Stable"

    # Consecutive trailing absences
    consecutive_absences = 0
    for val in reversed(binary_series):
        if val == 0.0:
            consecutive_absences += 1
        else:
            break

    # Projected percentage if recent rate persists over next `projection_horizon` classes
    projected_rate_prob = (sum(recent_window) / len(recent_window))
    projected_present = summary["present_periods"] + (projected_rate_prob * projection_horizon)
    projected_total = summary["total_conducted"] + projection_horizon
    predicted_percentage = round((projected_present / projected_total) * 100.0, 2)

    # Safe buffer classes (max consecutive absences allowed while staying >= threshold)
    t = threshold / 100.0
    safe_buffer = 0
    if t > 0 and overall_rate >= threshold:
        max_total = summary["present_periods"] / t
        safe_buffer = max(0, int(max_total - summary["total_conducted"]))

    classes_needed = summary["shortage_classes_needed"]

    # Risk classification
    if overall_rate < (threshold - 10.0) or (overall_rate < threshold and trend_direction == "Declining"):
        risk_level = "Critical"
    elif overall_rate < threshold or predicted_percentage < threshold:
        risk_level = "High Risk"
    elif overall_rate < (threshold + 5.0) or consecutive_absences >= 2:
        risk_level = "Moderate Watch"
    else:
        risk_level = "Safe"

    suggestions: list[str] = []
    if overall_rate < threshold:
        suggestions.append(
            f"Attend the next {classes_needed} consecutive periods without absence to reach {threshold}%."
        )
    elif safe_buffer <= 2:
        suggestions.append(
            f"Attendance margin is narrow ({safe_buffer} buffer period(s) above {threshold}%). Avoid unplanned absences."
        )
    else:
        suggestions.append(
            f"On track above {threshold}% with a buffer of {safe_buffer} period(s)."
        )

    if consecutive_absences >= 2:
        suggestions.append(
            f"Detected {consecutive_absences} consecutive recent absence(s). Submit valid Leave/OD documentation if applicable."
        )
    if trend_direction == "Declining":
        suggestions.append(
            f"Recent attendance ({recent_rate}%) is trailing overall attendance ({overall_rate}%). Schedule a faculty check-in."
        )

    return {
        "student": student,
        "actual": summary,
        "has_sufficient_data": True,
        "recent_rate": recent_rate,
        "trend_direction": trend_direction,
        "predicted_percentage": predicted_percentage,
        "projection_horizon": projection_horizon,
        "risk_level": risk_level,
        "consecutive_absences": consecutive_absences,
        "safe_buffer_classes": safe_buffer,
        "classes_needed_to_recover": classes_needed,
        "suggestions": suggestions,
    }


def get_cohort_risk_predictions(
    *, class_id: int | None = None, department_id: int | None = None
) -> list[dict[str, Any]]:
    """Run AI risk analysis across all matching students in PostgreSQL."""
    settings = get_institution_settings()
    query = db.session.query(Student)
    if class_id is not None:
        query = query.filter(Student.class_id == class_id)
    if department_id is not None:
        query = query.filter(Student.department_id == department_id)

    students = query.order_by(Student.roll_number.asc()).all()
    results = [
        analyze_student_attendance_risk(student, settings=settings) for student in students
    ]

    priority = {"Critical": 0, "High Risk": 1, "Moderate Watch": 2, "Safe": 3, "No Data": 4}
    results.sort(
        key=lambda item: (
            priority.get(item["risk_level"], 9),
            item["actual"]["percentage"],
        )
    )
    return results
