"""Analytics queries and static Matplotlib chart generation (no JavaScript)."""

from __future__ import annotations

import os
from collections import defaultdict
from pathlib import Path
from typing import Any

os.environ.setdefault("MPLCONFIGDIR", "/tmp/campusflow_mpl")
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from flask import current_app

from ai.predictor import get_cohort_risk_predictions
from database import db
from models import (
    AttendanceRecord,
    AttendanceSession,
    ClassGroup,
    Department,
    Student,
    Subject,
)
from services.attendance_service import is_status_counted_present
from services.auth_service import get_institution_settings


def _ensure_chart_dir() -> Path:
    chart_dir = Path(current_app.config["CHART_FOLDER"])
    chart_dir.mkdir(parents=True, exist_ok=True)
    return chart_dir


def compute_analytics_bundle(
    *,
    department_id: int | None = None,
    class_id: int | None = None,
    allowed_class_ids: set[int] | None = None,
) -> dict[str, Any]:
    """Aggregate PostgreSQL attendance analytics across dimensions."""
    settings = get_institution_settings()

    query = (
        db.session.query(
            AttendanceRecord,
            AttendanceSession,
            Student,
            ClassGroup,
            Subject,
            Department,
        )
        .join(AttendanceSession, AttendanceRecord.session_id == AttendanceSession.id)
        .join(Student, AttendanceRecord.student_id == Student.id)
        .join(ClassGroup, AttendanceSession.class_id == ClassGroup.id)
        .join(Subject, AttendanceSession.subject_id == Subject.id)
        .join(Department, ClassGroup.department_id == Department.id)
    )
    if department_id is not None:
        query = query.filter(Department.id == department_id)
    if class_id is not None:
        query = query.filter(ClassGroup.id == class_id)
    if allowed_class_ids is not None:
        if not allowed_class_ids:
            query = query.filter(ClassGroup.id == -1)
        else:
            query = query.filter(ClassGroup.id.in_(allowed_class_ids))

    rows = query.all()

    total_records = len(rows)
    present_count = 0
    absent_count = 0

    daily_map: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    monthly_map: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    subject_map: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    class_map: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    dept_map: dict[str, list[int]] = defaultdict(lambda: [0, 0])

    for rec, sess, _stu, cls, subj, dept in rows:
        is_pres = is_status_counted_present(rec.status, settings)
        if is_pres:
            present_count += 1
        else:
            absent_count += 1

        day_key = sess.session_date.strftime("%Y-%m-%d")
        month_key = sess.session_date.strftime("%Y-%m")
        subj_key = f"{subj.code} - {subj.name}"
        cls_key = f"{cls.name} ({cls.section})"
        dept_key = f"{dept.code} - {dept.name}"

        for m, key in (
            (daily_map, day_key),
            (monthly_map, month_key),
            (subject_map, subj_key),
            (class_map, cls_key),
            (dept_map, dept_key),
        ):
            m[key][1] += 1
            if is_pres:
                m[key][0] += 1

    def to_rows(mapping: dict[str, list[int]], reverse_sort: bool = False) -> list[dict[str, Any]]:
        out = []
        for label, (pres, tot) in mapping.items():
            pct = round((pres / tot) * 100.0, 2) if tot else 0.0
            out.append(
                {
                    "label": label,
                    "present": pres,
                    "absent": tot - pres,
                    "total": tot,
                    "percentage": pct,
                }
            )
        out.sort(key=lambda r: r["label"], reverse=reverse_sort)
        return out

    daily_rows = to_rows(daily_map, reverse_sort=True)[:14]
    monthly_rows = to_rows(monthly_map)
    subject_rows = to_rows(subject_map)
    class_rows = to_rows(class_map)
    dept_rows = to_rows(dept_map)

    risk_predictions = get_cohort_risk_predictions(
        class_id=class_id, department_id=department_id
    )
    if allowed_class_ids is not None:
        risk_predictions = [
            item for item in risk_predictions if item["student"].class_id in allowed_class_ids
        ]

    low_attendance_rows = [
        item for item in risk_predictions if item["actual"]["is_below_threshold"]
    ]

    overall_pct = round((present_count / total_records) * 100.0, 2) if total_records else 0.0

    # Generate static PNG charts if there is data
    chart_files = _render_charts(
        scope_tag=f"d{department_id or 'all'}_c{class_id or 'all'}",
        present_count=present_count,
        absent_count=absent_count,
        monthly_rows=monthly_rows,
        subject_rows=subject_rows,
        threshold=float(settings.attendance_threshold),
    )

    return {
        "total_records": total_records,
        "present_count": present_count,
        "absent_count": absent_count,
        "overall_percentage": overall_pct,
        "threshold": float(settings.attendance_threshold),
        "daily_rows": daily_rows,
        "monthly_rows": monthly_rows,
        "subject_rows": subject_rows,
        "class_rows": class_rows,
        "dept_rows": dept_rows,
        "low_attendance_rows": low_attendance_rows,
        "risk_predictions": risk_predictions,
        "charts": chart_files,
    }


def _render_charts(
    *,
    scope_tag: str,
    present_count: int,
    absent_count: int,
    monthly_rows: list[dict[str, Any]],
    subject_rows: list[dict[str, Any]],
    threshold: float,
) -> dict[str, str | None]:
    """Render static PNG charts via Matplotlib for non-JS rendering."""
    chart_dir = _ensure_chart_dir()
    charts: dict[str, str | None] = {
        "present_absent": None,
        "monthly_trend": None,
        "subject_bar": None,
    }

    if present_count + absent_count == 0:
        return charts

    # 1. Present vs Absent Donut Chart
    fig, ax = plt.subplots(figsize=(5.2, 3.6), dpi=130)
    ax.pie(
        [present_count, absent_count],
        labels=[f"Present ({present_count})", f"Absent ({absent_count})"],
        colors=["#0D9488", "#E11D48"],
        autopct="%1.1f%%",
        startangle=140,
        wedgeprops={"width": 0.45, "edgecolor": "white"},
    )
    ax.set_title("Present vs Absent Distribution", fontsize=11, fontweight="bold", color="#1E293B")
    pa_name = f"pa_{scope_tag}.png"
    fig.tight_layout()
    fig.savefig(chart_dir / pa_name, transparent=False, facecolor="white")
    plt.close(fig)
    charts["present_absent"] = pa_name

    # 2. Monthly Attendance Trend
    if monthly_rows:
        fig, ax = plt.subplots(figsize=(6.0, 3.6), dpi=130)
        labels = [r["label"] for r in monthly_rows]
        values = [r["percentage"] for r in monthly_rows]
        ax.plot(labels, values, marker="o", linewidth=2.5, color="#4F46E5")
        ax.axhline(threshold, linestyle="--", color="#E11D48", linewidth=1.2, label=f"Threshold ({threshold}%)")
        ax.set_ylim(0, 105)
        ax.set_title("Monthly Attendance Trend (%)", fontsize=11, fontweight="bold", color="#1E293B")
        ax.grid(axis="y", linestyle=":", alpha=0.6)
        ax.legend(loc="lower right", fontsize=8)
        plt.xticks(rotation=25, ha="right", fontsize=8)
        mt_name = f"monthly_{scope_tag}.png"
        fig.tight_layout()
        fig.savefig(chart_dir / mt_name, facecolor="white")
        plt.close(fig)
        charts["monthly_trend"] = mt_name

    # 3. Subject-wise Bar Chart
    if subject_rows:
        top_subjects = subject_rows[:10]
        fig, ax = plt.subplots(figsize=(6.4, 3.8), dpi=130)
        labels = [r["label"][:18] for r in top_subjects]
        values = [r["percentage"] for r in top_subjects]
        colors = ["#0D9488" if v >= threshold else "#E11D48" for v in values]
        ax.bar(labels, values, color=colors, width=0.55)
        ax.axhline(threshold, linestyle="--", color="#1E3A8A", linewidth=1.2)
        ax.set_ylim(0, 105)
        ax.set_title("Subject-Wise Attendance (%)", fontsize=11, fontweight="bold", color="#1E293B")
        ax.grid(axis="y", linestyle=":", alpha=0.6)
        plt.xticks(rotation=25, ha="right", fontsize=8)
        sb_name = f"subject_{scope_tag}.png"
        fig.tight_layout()
        fig.savefig(chart_dir / sb_name, facecolor="white")
        plt.close(fig)
        charts["subject_bar"] = sb_name

    return charts
