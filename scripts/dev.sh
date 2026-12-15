#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

EXPECTED_VENV="$ROOT_DIR/.venv"

# Check if the project virtual environment is already activated; activate it if not.
if [[ -z "${VIRTUAL_ENV:-}" ]]; then
  echo "Python virtual environment is not active. Checking $EXPECTED_VENV..."
  if [[ ! -f "$EXPECTED_VENV/bin/activate" ]]; then
    echo "Error: $EXPECTED_VENV/bin/activate not found. Create .venv and install dependencies first." >&2
    exit 1
  fi
  # shellcheck disable=SC1091
  source "$EXPECTED_VENV/bin/activate"
  echo "Activated virtual environment: $VIRTUAL_ENV"
elif [[ "$VIRTUAL_ENV" != "$EXPECTED_VENV" ]]; then
  echo "Warning: Active VIRTUAL_ENV ($VIRTUAL_ENV) differs from $EXPECTED_VENV." >&2
fi

if [[ -z "${VIRTUAL_ENV:-}" ]] || ! command -v uvicorn >/dev/null 2>&1; then
  echo "Error: Virtual environment is not properly activated or uvicorn is missing." >&2
  exit 1
fi

if [[ ! -d "$ROOT_DIR/apps/web/node_modules" ]]; then
  echo "Error: apps/web/node_modules not found. Run 'npm --prefix apps/web install' first." >&2
  exit 1
fi

# Prevent ChunkLoadError when next dev starts over a production `next build` .next directory.
if [[ -f "$ROOT_DIR/apps/web/.next/BUILD_ID" ]]; then
  echo "Clearing production .next build cache before starting next dev..."
  rm -rf "$ROOT_DIR/apps/web/.next"
fi

BACKEND_PID=""
FRONTEND_PID=""

cleanup() {
  echo ""
  echo "Shutting down backend and frontend servers..."
  if [[ -n "$BACKEND_PID" ]] && kill -0 "$BACKEND_PID" 2>/dev/null; then
    kill "$BACKEND_PID" 2>/dev/null || true
  fi
  if [[ -n "$FRONTEND_PID" ]] && kill -0 "$FRONTEND_PID" 2>/dev/null; then
    kill "$FRONTEND_PID" 2>/dev/null || true
  fi
  wait 2>/dev/null || true
}

trap cleanup INT TERM EXIT

echo "Starting FastAPI backend on http://localhost:8000 ..."
uvicorn apps.api.main:app --reload --host 0.0.0.0 --port 8000 &
BACKEND_PID=$!

echo "Starting Next.js frontend on http://localhost:3000 ..."
npm --prefix apps/web run dev &
FRONTEND_PID=$!

wait "$BACKEND_PID" "$FRONTEND_PID"
