# Cost Tracking Agent — Living Roadmap (v1.0)

**Project:** Cost Tracking Agent  
**Scope:** AWS cloud-resource tracking only (EC2, EBS, RDS). LiteLLM/AI-spend row is optional/example only, not a live data source. Slack is future-only.

## Phase checklist

### Phase 0 — Scaffolding & living roadmap
- [x] Init folders: `agent/`, `scripts/`, `infra/`, `data/`, `docs/`
- [x] Create `cost-tracking-agent-roadmap.md` (v1.0); mark cloud-resource-only scope
- [x] Add `.env.example` (no real secrets)
- [x] Add `README.md` (placeholder; finalized in Phase 10)
- [x] Validation: folder tree present; `.env.example` has no secrets

### Phase 1 — Basic local dependencies
- [x] Install Git + Python 3.11+
- [x] Install Docker Desktop; verify `docker compose version` (docker-compose v1 available)
- [x] Install Ollama; run `ollama pull llama3.2`
- [x] Create venv `.venv`; activate it
- [x] Validation: `python --version`, `docker compose version`, `ollama list`

### Phase 2 — Folder structure & starter files
- [x] Create `docker-compose.yml` (Postgres + Mailpit + Grafana)
- [x] Create `data/sample_resources.json` (CTA-001/002/004 + TOTAL; CTA-003 optional)
- [x] `docker-compose up -d`; verify containers + UIs reachable

### Phase 3 — Python deps
- [x] `requirements.txt` (langgraph, langchain-ollama, openpyxl, fastapi, uvicorn, python-dotenv, boto3, requests, psycopg2-binary)
- [x] `pip install -r requirements.txt` in venv (WSL-native at ~/cta-venv; /mnt/c drive too slow for pip)
- [x] Validation: imports cleanly

### Phase 4 — Agent creation: LangGraph + Excel + Postgres + Mailpit + Approval server
- [x] `agent/app.py` (collect→analyze→summarize→Excel/Postgres/email; FastAPI `/run-agent` + `/approve/{id}`)
- [x] Validation: FastAPI starts on :8000

### Phase 5 — End-to-end local test
- [x] Run agent; verify Excel (14 cols + TOTAL), Mailpit email (1 message), Postgres rows inserted
- [x] `/approve/CTA-001` flips Approval Status=Approved + Execution Status=Ready to Execute in Excel + Postgres

### Phase 6 — Grafana dashboard
- [x] Add PostgreSQL data source (cta-postgres:5432, cta_db, cta/cta_password, TLS disable) — fixed via secureJsonData password storage
- [x] Create dashboard "Cost Tracking Agent — Overview" with panels: Idle Resources count, Savings Pipeline, Findings by Category, Approved vs Pending
- [x] All panel queries verified returning data; dashboard JSON saved to docs/grafana-dashboard.json

### Phase 7 — Containerization: Docker + optional kind
- [x] `infra/Dockerfile` (python:3.11-slim, pip install, COPY . , EXPOSE 8000, CMD python agent/app.py)
- [x] `docker build -t cost-tracking-agent:v1.0 .` builds cleanly (260MB)
- [ ] Optional kind: `kind create cluster --name cta-local`, `kind load docker-image`, deploy manifest
- [ ] Helm/ArgoCD noted as optional out-of-band (not in single-script path)

### Phase 8 — Single-script deploy + stop
- [x] `scripts/deploy.sh` — starts Docker Compose, installs deps, runs agent, triggers /run-agent, prints URLs
- [x] `scripts/stop.sh` — kills agent PID, docker compose down
- [x] `scripts/run-agent.sh` — single agent run (assumes services up)
- [x] Validation: run-agent.sh produces Excel (14 cols + TOTAL) + Mailpit email + Postgres rows

### Phase 9 — Cloud rollout (AWS Free Tier, $0.01 budget)
- [ ] AWS Free Tier signup + IAM + Budgets guard
- [ ] Live boto3 collector; Gmail SMTP

### Phase 10 — README update (final)
- [ ] Rewrite README; new-user e2e validation

### Phase 11 — Safety guardrails
- [ ] Approval gate, dry-run first, audit trail

### Phase 12 — Demo + final presentation
- [ ] 10-min demo; final deck; roadmap vFinal

## Changelog

- v1.0: Initial roadmap from project plan v7; cloud-resource-only scope confirmed.
