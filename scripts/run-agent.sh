#!/usr/bin/env bash
# Single agent run end-to-end (assumes Docker Compose services are up)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

echo "=== Cost Tracking Agent — Single Run ==="

# Ensure agent is running
if curl -sf http://localhost:8000/ >/dev/null 2>&1; then
    echo "Agent already running on :8000."
else
    echo "Starting agent on :8000..."
    nohup "$PROJECT_DIR/.venv/bin/python" "$PROJECT_DIR/agent/app.py" > /tmp/cta-agent.log 2>&1 &
    echo $! > /tmp/cta-agent.pid
    for i in $(seq 1 30); do
        if curl -sf http://localhost:8000/ >/dev/null 2>&1; then
            echo "Agent ready."
            break
        fi
        sleep 1
    done
fi

# Trigger agent run
echo "Triggering agent run (POST /run-agent)..."
curl -s -X POST http://localhost:8000/run-agent
echo ""

echo ""
echo "=== Run complete ==="
echo "Mailpit UI:      http://localhost:8025"
echo "Grafana UI:      http://localhost:3000 (admin/admin)"
echo "Excel report:    $PROJECT_DIR/Cost_Tracking_Agent_PlanA_Report.xlsx"
