#!/bin/zsh
# CampusFlow macOS Startup Script (PostgreSQL-only, Port 5051)
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

echo "============================================================"
echo "  CampusFlow - AI-Powered Smart QR Attendance System"
echo "============================================================"

if [ ! -d ".venv" ]; then
  echo "[1/4] Creating Python virtual environment (.venv)..."
  python3 -m venv .venv
fi

source .venv/bin/activate

echo "[2/4] Verifying Python dependencies..."
python -m pip install -q -r requirements.txt

if [ ! -f ".env" ]; then
  echo "ERROR: .env file not found."
  echo "Copy .env.example to .env and set your PostgreSQL password:"
  echo "  cp .env.example .env"
  exit 1
fi

if grep -q "YOUR_PASSWORD" .env; then
  echo "ERROR: .env still contains the placeholder 'YOUR_PASSWORD'."
  echo "Edit .env and replace YOUR_PASSWORD with your local PostgreSQL password for campusflow_v2."
  exit 1
fi

echo "[3/4] Checking PostgreSQL connectivity (campusflow_v2)..."
python - <<'PY'
from app import app
from database import check_db_connection

ok, msg = check_db_connection(app)
print(msg)
if not ok:
    raise SystemExit(1)
PY

echo "[4/4] Applying safe incremental database migrations..."
flask --app app.py db upgrade

echo "Starting CampusFlow on http://127.0.0.1:5051 ..."
python app.py
