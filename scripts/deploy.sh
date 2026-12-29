#!/usr/bin/env bash
# Single-script deploy for Cost Tracking Agent
# Starts Docker Compose (Postgres + Mailpit + Grafana), installs Python deps (only missing),
# runs the FastAPI agent, triggers /run-agent, prints access URLs.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

PID_FILE="/tmp/cta-agent.pid"
LOG_FILE="/tmp/cta-agent.log"

# ---------- pretty helpers ----------
BOLD=$'\033[1m'; DIM=$'\033[2m'; GREEN=$'\033[32m'; BLUE=$'\033[34m'
YELLOW=$'\033[33m'; RED=$'\033[31m'; CYAN=$'\033[36m'; RESET=$'\033[0m'

step() { echo; echo "${BOLD}${BLUE}[$1/$TOTAL_STEPS] $2${RESET}"; }
ok()   { echo "${GREEN}  ✔ $1${RESET}"; }
warn() { echo "${YELLOW}  ⚠ $1${RESET}"; }
fail() { echo "${RED}  ✖ $1${RESET}"; }
info() { echo "${DIM}  · $1${RESET}"; }

TOTAL_STEPS=5

echo "${BOLD}${CYAN}"
echo "╔══════════════════════════════════════════════════════╗"
echo "║        Cost Tracking Agent — Deploy                   ║"
echo "╚══════════════════════════════════════════════════════╝"
echo "${RESET}"
echo "Project dir: $PROJECT_DIR"

# 1. Start Docker Compose services
step 1 "Starting Docker Compose services (Postgres + Mailpit + Grafana)..."
cd "$PROJECT_DIR"
if command -v docker-compose >/dev/null 2>&1; then
    docker-compose up -d
else
    docker compose up -d
fi
echo "Waiting for Postgres to be ready..."
for i in $(seq 1 30); do
    if docker exec cta-postgres pg_isready -U cta -d cta_db >/dev/null 2>&1; then
        ok "Postgres ready."
        break
    fi
    printf "."
    sleep 2
done
echo ""

# 2. Python venv + smart dependency install
step 2 "Preparing Python environment (install only missing packages)..."
if [ ! -d "$PROJECT_DIR/.venv" ]; then
    info "Creating .venv with python3.11..."
    python3.11 -m venv "$PROJECT_DIR/.venv"
fi
PY="$PROJECT_DIR/.venv/bin/python"
PIP="$PROJECT_DIR/.venv/bin/pip"

MISSING=()
while IFS= read -r line; do
    # skip blanks and comments
    line="${line%%#*}"
    line="$(echo "$line" | xargs)"
    [ -z "$line" ] && continue
    # package name without version specifiers
    pkg="$(echo "$line" | sed -E 's/[<>=!~].*//; s/\[.*\]//')"
    if "$PY" -c "import ${pkg//-/_}" >/dev/null 2>&1; then
        info "$pkg already installed"
    else
        MISSING+=("$line")
    fi
done < "$PROJECT_DIR/requirements.txt"

if [ ${#MISSING[@]} -gt 0 ]; then
    info "Installing missing: ${MISSING[*]}"
    "$PIP" install -q "${MISSING[@]}"
    ok "Installed ${#MISSING[@]} package(s)."
else
    ok "All requirements already satisfied — skipping install."
fi

# 3. Run FastAPI agent in background
step 3 "Starting FastAPI agent on :8000..."
if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
    info "Agent already running (PID $(cat "$PID_FILE")). Stopping first."
    kill "$(cat "$PID_FILE")" 2>/dev/null || true
    sleep 2
fi
nohup "$PY" "$PROJECT_DIR/agent/app.py" > "$LOG_FILE" 2>&1 &
echo $! > "$PID_FILE"

echo "Waiting for agent to be ready on :8000..."
for i in $(seq 1 40); do
    if curl -sf http://localhost:8000/ >/dev/null 2>&1; then
        ok "Agent ready (PID $(cat "$PID_FILE"))."
        break
    fi
    printf "."
    sleep 1
done
echo ""

# 4. Trigger agent run
step 4 "Triggering agent run (POST /run-agent) — this may take ~1-2 min..."
echo "${DIM}  (LLM summarization over all findings)${RESET}"
START=$(date +%s)
HTTP_CODE=$(curl -s -o /tmp/cta-run.out -w "%{http_code}" --max-time 300 -X POST http://localhost:8000/run-agent)
END=$(date +%s)
if [ "$HTTP_CODE" = "303" ] || [ "$HTTP_CODE" = "200" ]; then
    ok "Agent run complete (HTTP $HTTP_CODE, $((END-START))s)."
else
    warn "Agent run returned HTTP $HTTP_CODE. Check $LOG_FILE"
fi

# 5. Done
step 5 "Deploy complete"
echo ""
echo "${BOLD}Access URLs:${RESET}"
echo "  FastAPI agent:   http://localhost:8000"
echo "  Mailpit UI:      http://localhost:8025"
echo "  Grafana UI:      http://127.0.0.1:3000/d/cta-final/cost-tracking-agent-e28094-overview?from=now-30d&to=now&timezone=browser&refresh=5s"
echo "  Excel report:    $PROJECT_DIR/Cost_Tracking_Agent_PlanA_Report.xlsx"
echo ""
echo "${BOLD}Next:${RESET} approve findings at http://localhost:8000/approve/CTA-001"
echo "Agent PID: $ (cat $PID_FILE)  |  Log: $LOG_FILE"
echo "${DIM}Tip: mail appears in Mailpit after the agent run above completes.${RESET}"