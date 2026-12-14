# CampusFlow Deployment Guide

## 1. Environment Requirements
- **OS**: macOS or Linux server
- **Python**: 3.11+
- **Database**: PostgreSQL 15/16 (`campusflow_v2`)
- **WSGI Server (Production)**: Gunicorn (Linux/macOS) or Waitress behind Nginx/Caddy TLS termination

## 2. Production Configuration
Set the following environment variables in `.env` (never commit `.env` to version control):
```env
FLASK_ENV=production
SECRET_KEY=<64-char-cryptographic-random-string>
PORT=5051
HOST=0.0.0.0
DATABASE_URL=postgresql://campusflow_user:<STRONG_PASSWORD>@localhost:5432/campusflow_v2
```

> **Strict Database Guard**: `config.py` validates `DATABASE_URL` on startup and raises `ConfigurationError` if SQLite or any non-PostgreSQL URI is supplied.

## 3. Safe Database Schema Migrations
Always back up `campusflow_v2` before applying schema changes:
```bash
pg_dump -U postgres -d campusflow_v2 -F c -f campusflow_v2_backup.dump
flask --app app.py db upgrade
```
Never run `DROP DATABASE`, `TRUNCATE`, or destructive table resets in production.

## 4. Single Administrator Bootstrap
Run once on initial deployment:
```bash
flask --app app.py init-admin
```
The PostgreSQL partial unique index `uq_single_admin_role` guarantees only one user row with `role = 'admin'` can exist.

## 5. Health Check
Monitor `GET /health` — returns HTTP `200` when PostgreSQL `campusflow_v2` is reachable, or HTTP `503` otherwise.
