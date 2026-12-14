# CampusFlow – AI-Powered Smart QR Attendance Management System

CampusFlow is a single-institution college attendance management ERP built with **Python (Flask)**, **SQLAlchemy**, **PostgreSQL (`campusflow_v2`)**, and **pure HTML5 + CSS3 + Jinja2** (zero JavaScript).

---

## Core Architecture & Non-Negotiable Principles

- **Single Institution / Single App**: One institution, one database (`campusflow_v2`), one centralized login system.
- **Role-Based Access Control (RBAC)**:
  - **Admin** (strictly limited to **one** administrator account enforced both in application logic and via PostgreSQL partial unique index `uq_single_admin_role`)
  - **Teacher** (strictly scoped to assigned classes and subjects)
  - **Student** (strictly scoped to their own attendance, timetable, leave/OD, and AI insights)
- **No Public Signup**: Accounts are created exclusively by the Administrator.
- **Frontend**: HTML5 + CSS3 + Jinja2 only. No JavaScript files, no inline JS, no JS CDNs.
- **Database**: PostgreSQL only (`psycopg2-binary`). SQLite is explicitly rejected by configuration validation.

---

## Key Features

1. **Admin Portal**: Live dashboard KPIs, Student & Teacher CRUD, Academic structure (Departments, Courses, Academic Years, Semesters, Classes, Subjects, Teacher Assignments, Student Enrollments), Conflict-free Timetable management, Attendance filtering & audit-logged corrections, Leave/OD approvals, Analytics & AI Risk predictions, PDF & Excel exports, Announcements, Audit Logs, and Institution Settings.
2. **Teacher Portal**: Assigned classes & subjects, Today's timetable, Start Attendance Session with unique expiring QR PNG generation, Live submissions, Bulk manual attendance, Session finalization (applying institutional Leave/OD policy), Attendance corrections with mandatory audit reason, Student attendance lists, Leave/OD reviews, Class Analytics, and PDF/Excel reports.
3. **Student Portal**: Attendance summary & warning alerts, Subject-wise & monthly breakdown, Server-side QR attendance submission (upload QR PNG/JPG decoded by OpenCV or submit QR token), Weekly timetable, Leave & On-Duty applications with document uploads, AI Attendance Projection & recovery calculator, and role-scoped AI Assistant.
4. **AI & Analytics**: Real PostgreSQL-backed attendance risk classification (`Critical`, `High Risk`, `Moderate Watch`, `Safe`), trend detection, recovery class calculation, and static Matplotlib PNG charts.
5. **Reports**: Live PostgreSQL exports in **PDF** (ReportLab) and **Excel `.xlsx`** (OpenPyXL).

---

## macOS Setup & Running Locally

### 1. Prerequisites
- Python 3.11+ (tested on Python 3.14)
- PostgreSQL 16 running on `localhost:5432`
- An existing PostgreSQL database named `campusflow_v2`:
  ```sql
  CREATE DATABASE campusflow_v2;
  ```

### 2. Configure `.env`
Copy `.env.example` to `.env` (or edit the existing `.env`) and set your real PostgreSQL password:
```env
FLASK_ENV=development
SECRET_KEY=replace-with-a-long-random-secret
PORT=5051
HOST=127.0.0.1
DATABASE_URL=postgresql://postgres:YOUR_PASSWORD@localhost:5432/campusflow_v2
```
> **Security Note**: Never commit `.env` or hardcode database passwords in source files.

### 3. Install Dependencies & Apply Migrations
```zsh
cd /Users/usana/Desktop/Campusfloww
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
flask --app app.py db upgrade
```

### 4. Initialize or Reset the Single Administrator
Option A (CLI — initial setup if no admin exists):
```zsh
flask --app app.py init-admin
```
Option B (CLI — reset existing Admin password securely without creating a second admin):
```zsh
flask --app app.py reset-admin-password
```
Option C (Web Browser):
Start the app and open `http://127.0.0.1:5051` — if no administrator exists yet, CampusFlow routes to `/auth/setup`. Once created, `/auth/setup` is permanently locked.

### 5. Configure Gmail SMTP for Forgot Password OTP (Optional for Email Delivery)
Add these variables to `.env` (using a Gmail App Password, never your primary Google password):
```env
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USERNAME=your-email@gmail.com
SMTP_PASSWORD=your-16-char-gmail-app-password
SMTP_FROM_EMAIL=your-email@gmail.com
SMTP_USE_TLS=true
```

### 5. Run the Application
Using Terminal:
```zsh
source .venv/bin/activate
python app.py
```
Or double-click / run:
```zsh
./START_MAC.command
```
Open **`http://127.0.0.1:5051`** in your web browser.

---

## Running Tests (PostgreSQL Only)

Static & security checks (no DB required):
```zsh
.venv/bin/pytest tests/test_app_static.py -v
```
Full PostgreSQL end-to-end integration tests (uses `TEST_DATABASE_URL` or `.env` `DATABASE_URL` pointing to PostgreSQL):
```zsh
.venv/bin/pytest -v
```
*(Database integration tests refuse SQLite and report cleanly if PostgreSQL credentials are not yet configured in `.env`.)*
