#!/usr/bin/env bash
# Stop the Cost Tracking Agent stack
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

PID_FILE="/tmp/cta-agent.pid"

echo "=== Cost Tracking Agent — Stop ==="

# Kill the FastAPI agent
if [ -f "$PID_FILE" ]; then
    PID=$(cat "$PID_FILE")
    if kill -0 "$PID" 2>/dev/null; then
        echo "Stopping FastAPI agent (PID $PID)..."
        kill "$PID" 2>/dev/null || true
        sleep 2
        kill -9 "$PID" 2>/dev/null || true
    fi
    rm -f "$PID_FILE"
else
    echo "No PID file found; agent may not be running."
fi

# Tear down Docker Compose
echo "Tearing down Docker Compose services..."
cd "$PROJECT_DIR"
if command -v docker-compose >/dev/null 2>&1; then
    docker-compose down
else
    docker compose down
fi

echo "=== Stop complete ==="
