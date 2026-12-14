"""PDF (ReportLab) and Excel (OpenPyXL) attendance report generation."""

from __future__ import annotations

from datetime import datetime, timezone
from io import BytesIO
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from database import db
from models import (
    AttendanceRecord,
    AttendanceSession,
    ClassGroup,
    Department,
    Student,
    Subject,
)
from services.attendance_service import (
    compute_student_attendance_summary,
    is_status_counted_present,
)
from services.auth_service import get_institution_settings


def build_report_dataset(
    *,
    report_type: str,
    class_id: int | None = None,
    subject_id: int | None = None,
    month_str: str | None = None,
    semester_id: int | None = None,
    allowed_class_ids: set[int] | None = None,
) -> tuple[str, list[str], list[list[Any]]]:
    """Build report title, headers, and rows directly from PostgreSQL."""
    settings = get_institution_settings()
    threshold = float(settings.attendance_threshold)

    if report_type in {"student", "low_attendance"}:
        q = db.session.query(Student).order_by(Student.roll_number.asc())
        if class_id:
            q = q.filter(Student.class_id == class_id)
        if semester_id:
            q = q.filter(Student.semester_id == semester_id)
        if allowed_class_ids is not None:
            q = q.filter(Student.class_id.in_(allowed_class_ids)) if allowed_class_ids else q.filter(Student.id == -1)

        students = q.all()
        headers = [
            "Register No",
            "Student Name",
            "Department",
            "Class",
            "Conducted",
            "Present",
            "Absent",
            "Attendance %",
            "Status",
        ]
        rows = []
        for s in students:
            summary = compute_student_attendance_summary(s.id, subject_id=subject_id, settings=settings)
            if report_type == "low_attendance" and not summary["is_below_threshold"]:
                continue
            cls_label = f"{s.class_group.name}-{s.class_group.section}" if s.class_group else "Unassigned"
            rows.append(
                [
                    s.register_number,
                    s.user.full_name,
                    s.department.code,
                    cls_label,
                    summary["total_conducted"],
                    summary["present_periods"],
                    summary["absent_periods"],
                    f"{summary['percentage']}%",
                    summary["eligibility_status"],
                ]
            )
        title = (
            f"Low Attendance Report (< {threshold}%)"
            if report_type == "low_attendance"
            else "Student-Wise Attendance Summary Report"
        )
        return title, headers, rows

    # Session-level aggregations for class, subject, monthly, semester
    q = (
        db.session.query(AttendanceRecord, AttendanceSession, Student, ClassGroup, Subject, Department)
        .join(AttendanceSession, AttendanceRecord.session_id == AttendanceSession.id)
        .join(Student, AttendanceRecord.student_id == Student.id)
        .join(ClassGroup, AttendanceSession.class_id == ClassGroup.id)
        .join(Subject, AttendanceSession.subject_id == Subject.id)
        .join(Department, ClassGroup.department_id == Department.id)
    )
    if class_id:
        q = q.filter(ClassGroup.id == class_id)
    if subject_id:
        q = q.filter(Subject.id == subject_id)
    if semester_id:
        q = q.filter(AttendanceSession.semester_id == semester_id)
    if allowed_class_ids is not None:
        q = q.filter(ClassGroup.id.in_(allowed_class_ids)) if allowed_class_ids else q.filter(ClassGroup.id == -1)

    records = q.all()
    if month_str:
        records = [r for r in records if r[1].session_date.strftime("%Y-%m") == month_str]

    grouped: dict[str, dict[str, Any]] = {}
    for rec, sess, _stu, cls, subj, dept in records:
        if report_type == "class":
            key = f"{cls.id}"
            label = f"{cls.name} ({cls.section}) - {dept.code}"
        elif report_type == "subject":
            key = f"{subj.id}"
            label = f"{subj.code} - {subj.name}"
        elif report_type == "monthly":
            key = sess.session_date.strftime("%Y-%m")
            label = key
        else:  # semester / detailed
            key = f"{sess.session_date}|{cls.id}|{subj.id}|{sess.period_number}"
            label = f"{sess.session_date} | P{sess.period_number} | {cls.name}-{cls.section} | {subj.code}"

        bucket = grouped.setdefault(key, {"label": label, "conducted": 0, "present": 0})
        bucket["conducted"] += 1
        if is_status_counted_present(rec.status, settings):
            bucket["present"] += 1

    headers = ["Category / Dimension", "Total Records", "Present", "Absent", "Attendance %", "Threshold Check"]
    rows = []
    for item in sorted(grouped.values(), key=lambda x: x["label"]):
        tot = item["conducted"]
        pres = item["present"]
        pct = round((pres / tot) * 100.0, 2) if tot else 0.0
        rows.append(
            [
                item["label"],
                tot,
                pres,
                tot - pres,
                f"{pct}%",
                "Below Threshold" if pct < threshold else "Satisfactory",
            ]
        )

    title_map = {
        "class": "Class-Wise Attendance Report",
        "subject": "Subject-Wise Attendance Report",
        "monthly": f"Monthly Attendance Report ({month_str or 'All Months'})",
        "semester": "Semester / Session Attendance Report",
    }
    return title_map.get(report_type, "CampusFlow Attendance Report"), headers, rows


def generate_pdf_report(title: str, headers: list[str], rows: list[list[Any]]) -> BytesIO:
    """Create a formatted PDF report buffer using ReportLab."""
    settings = get_institution_settings()
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=landscape(A4),
        leftMargin=28,
        rightMargin=28,
        topMargin=28,
        bottomMargin=28,
    )
    styles = getSampleStyleSheet()
    elements = [
        Paragraph(f"<b>{settings.institution_name}</b> ({settings.institution_code})", styles["Title"]),
        Paragraph(f"<b>{title}</b>", styles["Heading2"]),
        Paragraph(
            f"Generated UTC: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')} | "
            f"Threshold: {settings.attendance_threshold}%",
            styles["Normal"],
        ),
        Spacer(1, 14),
    ]

    table_data = [headers] + (rows if rows else [["No matching PostgreSQL attendance records found."] + [""] * (len(headers) - 1)])
    table = Table(table_data, repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E3A8A")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 9),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F1F5F9")]),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("PADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    elements.append(table)
    doc.build(elements)
    buffer.seek(0)
    return buffer


def generate_excel_report(title: str, headers: list[str], rows: list[list[Any]]) -> BytesIO:
    """Create a styled Excel (.xlsx) workbook buffer using OpenPyXL."""
    settings = get_institution_settings()
    wb = Workbook()
    ws = wb.active
    ws.title = "Attendance Report"

    ws.append([settings.institution_name, settings.institution_code])
    ws.append([title, f"Threshold: {settings.attendance_threshold}%"])
    ws.append([f"Generated UTC: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')}"])
    ws.append([])

    header_row_idx = 5
    ws.append(headers)
    header_fill = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=header_row_idx, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center")

    for row in rows:
        ws.append(row)

    for col in ws.columns:
        max_len = max((len(str(c.value or "")) for c in col), default=10)
        ws.column_dimensions[col[0].column_letter].width = min(max_len + 4, 42)

    buffer = BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    return buffer
