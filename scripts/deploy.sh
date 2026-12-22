#!/usr/bin/env bash
# Single-script deploy for Cost Tracking Agent
# Starts Docker Compose (Postgres + Mailpit + Grafana), installs Python deps,
# runs the FastAPI agent, triggers /run-agent, prints access URLs.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

PID_FILE="/tmp/cta-agent.pid"

echo "=== Cost Tracking Agent — Deploy ==="
echo "Project dir: $PROJECT_DIR"

# 1. Start Docker Compose services
echo "[1/4] Starting Docker Compose services (Postgres + Mailpit + Grafana)..."
cd "$PROJECT_DIR"
if command -v docker-compose >/dev/null 2>&1; then
    docker-compose up -d
else
    docker compose up -d
fi

# Wait for Postgres to be ready
echo "Waiting for Postgres to be ready..."
for i in $(seq 1 30); do
    if docker exec cta-postgres pg_isready -U cta -d cta_db >/dev/null 2>&1; then
        echo "Postgres ready."
        break
    fi
    sleep 2
done

# 2. Install Python dependencies
echo "[2/4] Installing Python dependencies..."
if [ ! -d "$PROJECT_DIR/.venv" ]; then
    python3.11 -m venv "$PROJECT_DIR/.venv"
fi
"$PROJECT_DIR/.venv/bin/pip" install -q -r "$PROJECT_DIR/requirements.txt"

# 3. Run FastAPI agent in background
echo "[3/4] Starting FastAPI agent on :8000..."
if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
    echo "Agent already running (PID $(cat "$PID_FILE")). Stopping first."
    kill "$(cat "$PID_FILE")" 2>/dev/null || true
    sleep 2
fi
nohup "$PROJECT_DIR/.venv/bin/python" "$PROJECT_DIR/agent/app.py" > /tmp/cta-agent.log 2>&1 &
echo $! > "$PID_FILE"

# Wait for agent to be ready
echo "Waiting for agent to be ready on :8000..."
for i in $(seq 1 30); do
    if curl -sf http://localhost:8000/ >/dev/null 2>&1; then
        echo "Agent ready."
        break
    fi
    sleep 1
done

# 4. Trigger agent run
echo "[4/4] Triggering agent run (POST /run-agent)..."
curl -s -X POST http://localhost:8000/run-agent
echo ""

echo ""
echo "=== Deploy complete ==="
echo "FastAPI agent:   http://localhost:8000"
echo "Mailpit UI:      http://localhost:8025"
echo "Grafana UI:      http://localhost:3000 (admin/admin)"
echo "Excel report:    $PROJECT_DIR/Cost_Tracking_Agent_PlanA_Report.xlsx"
echo "Agent PID:       $(cat "$PID_FILE")"
echo "Agent log:       /tmp/cta-agent.log"
echo ""
echo "Next: approve findings at http://localhost:8000/approve/CTA-001"
