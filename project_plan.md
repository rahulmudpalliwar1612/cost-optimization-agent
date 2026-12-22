# Cost Tracking Agent — Implementation Plan (v7, AWS-resource tracker per sample table)

**Project:** Cost Tracking Agent  
**Project dir:** `/Users/maheshb/Downloads/Learning/AI-Agent-project` (greenfield)  
**Source roadmap:** `/Users/maheshb/Downloads/Cost_Tracking_Agent_Roadmap_v1.1.docx`  
**Additional input:** `/Users/maheshb/Downloads/Cost Tracking Agent - Plan A Team Setup Guide 1.pdf`  
**Tracker schema:** user-provided 14-column findings table (CTA-001…CTA-004 + TOTAL)  
**Plan file:** `1797914414-cost-tracking-agent-plan-a.md` (final v7)  
**Living roadmap doc:** `cost-tracking-agent-roadmap.md`

---

## Goal

Build a demo-ready Cost Tracking Agent that extracts **AWS cloud resource data** (EC2, EBS, RDS) via boto3 + CloudWatch + Compute Optimizer, detects idle/underutilized resources, computes daily/monthly savings, writes findings to an Excel tracker matching your 14-column table, emails an HTML digest with one-click approval links, and surfaces metrics in Grafana. Develop fully local first (sample JSON mirroring your table, zero cloud accounts, zero API keys), then roll out to AWS Free Tier with minimal spend. Deployable by a single shell script.

**Core scope (in):** AWS cloud-resource monitoring & rightsizing, 14-column Excel tracker, Mailpit email, Ollama reasoning, Grafana (reads Postgres cloud-resource metrics), LangGraph + FastAPI agent, single-script deploy, Docker + optional kind containerization, README, safety guardrails (approval gate, dry-run, audit trail).  
**Out of scope (per team decision):** AI/LLM token spend tracking as core — LiteLLM row in your table is **optional/example only**, not a live data source. Slack is future-only.  
**Optional:** Helm/ArgoCD/kind (kind mentioned in PDF; not in single-script path). Langfuse: local logging default.

**Rollout:** Local sample JSON (mirrors your table) → local live AWS test (boto3) → AWS Free Tier production with $0.01 budget guard.

---

## Tracker schema (14 columns, per your table)

| # | Column | Notes |
|---|---|---|
| 1 | Finding ID | e.g. CTA-001 |
| 2 | Date Detected | ISO date |
| 3 | Source | AWS (primary) / LiteLLM (optional example only) |
| 4 | Team / Owner | Platform, Data, Backend |
| 5 | Resource ID / Model | i-0demo12345, vol-0demo98765, db-demo-free |
| 6 | Description | idle/unattached/underutilized detail |
| 7 | Optimization Category | Idle Resource / Unattached Storage / Underutilized Resource / AI Spend Spike (optional) |
| 8 | Recommended Action | stop/terminate, snapshot+delete, downsize, cache+cap |
| 9 | Current Monthly Cost ($) | from AWS billing/Compute Optimizer or sample |
| 10 | Est. Daily Savings ($) | computed |
| 11 | Est. Monthly Savings ($) | computed |
| 12 | Email Alert Sent | Yes (Email) / No |
| 13 | Approval Status | Pending Approval / Approved |
| 14 | Execution Status | Not Started / Ready to Execute |

Plus a TOTAL row summing Current Monthly Cost, Est. Daily Savings, Est. Monthly Savings.

---

## Data flow (agent run)

1. **Collector** — reads `data/sample_resources.json` (dev, mirrors your table) or boto3 (cloud): EC2 instances (CloudWatch 7-day CPU), EBS volumes (attach state), RDS instances (CloudWatch connections), Compute Optimizer recommendations
2. **Analyzer** — flags Idle Resource (<5% CPU), Unattached Storage, Underutilized DB; computes est. daily/monthly savings; assigns Finding ID, Date Detected, Source=AWS, Approval Status=Pending Approval, Execution Status=Not Started, Email Alert Sent=No
3. **Summarizer (Ollama)** — plain-English executive summary + recommended actions (fallback if LLM down)
4. **Excel & Postgres & Email** — openpyxl writes/updates the 14-column `Cost_Tracking_Agent_PlanA_Report.xlsx` (+ TOTAL row); writes findings to Postgres `findings` table; smtplib HTML digest to Mailpit with `/approve/{finding_id}` links; sets Email Alert Sent=Yes
5. **Approve** — FastAPI `POST /run-agent` trigger; `GET /approve/{finding_id}` flips Approval Status=Approved, Execution Status=Ready to Execute in Excel + Postgres

---

## Postgres schema (cloud-resource metrics, Grafana source)

- `findings(finding_id, date_detected, source, team_owner, resource_id_model, description, category, recommended_action, current_monthly_cost, est_daily_savings, est_monthly_savings, email_alert_sent, approval_status, execution_status, created_at)`
- `approvals(finding_id, approver, approved_at, action_taken, dry_run)`

Grafana data source: Postgres `postgres:5432`, db `cta_db`, user `cta`, password `cta_password`, TLS disable.

---

## Sample JSON (dev) — mirrors your table

`data/sample_resources.json` contains cloud-resource findings only (CTA-001 EC2 idle, CTA-002 EBS unattached, CTA-004 RDS underutilized) plus TOTAL. The LiteLLM row (CTA-003, AI Spend Spike) is included **only as an optional/example row** clearly marked Source=LiteLLM; it is not a live data source and can be excluded via env flag.

---

## Stack decisions (confirmed)

| Decision | Chosen | Notes |
|---|---|---|
| Tracking target | AWS cloud resources (EC2/EBS/RDS) | boto3 + CloudWatch + Compute Optimizer |
| Tracker format | 14 columns + TOTAL row | per your table |
| LLM reasoning | Ollama `llama3.2` local | Swappable to Gemini/Groq via env (optional) |
| Email | Mailpit (local dev) → Gmail SMTP (App Password) | smtplib HTML digests; localhost:8025 |
| Dev data | Sample JSON mirroring your table | no AWS, no keys |
| Cloud rollout | AWS Free Tier + $0.01 Budgets guard | boto3 live |
| Orchestration | LangGraph + FastAPI | Graph: Collect→Analyze→Summarize→Excel&Email→Approve |
| Infra | Docker Compose (Postgres + Mailpit + Grafana) | localhost:5432, :8025, :3000 |
| Visualization | Grafana (required) | Reads Postgres; panels per tracker categories |
| Postgres role | stores findings + audit | LiteLLM not used (optional example row only) |
| Deployment | Single shell script `scripts/deploy.sh` | starts services, installs deps, runs agent |
| Containerization | Dockerfile + optional kind | `docker build`, `kind load` optional |
| Tracking | openpyxl `.xlsx` | `Cost_Tracking_Agent_PlanA_Report.xlsx` |

---

## Phase-by-phase task list

### Phase 0 — Scaffolding & living roadmap
- [ ] Init folders: `agent/`, `scripts/`, `infra/`, `data/`, `docs/`
- [ ] Create `cost-tracking-agent-roadmap.md` (v1.0 from docx); mark cloud-resource-only scope
- [ ] Add `.env.example` (SMTP_HOST, SMTP_PORT, APPROVAL_BASE_URL, OLLAMA_MODEL, DATABASE_URL, INCLUDE_LITELLM_ROW=false) — no real secrets
- [ ] Add `README.md` (placeholder; finalized in Phase 10)
- [ ] Validation: folder tree present; `.env.example` has no secrets

### Phase 1 — Basic local dependencies (PDF Step 1)
- [ ] Install Git + Python 3.11+
- [ ] Install Docker Desktop; verify `docker compose version` and status running
- [ ] Install Ollama; run `ollama pull llama3.2` and `ollama run llama3.2 "Say ready in one word."`
- [ ] Create venv `.venv`; activate it
- [ ] Validation: `python --version`, `docker compose version`, `ollama list` all respond

### Phase 2 — Folder structure & starter files (PDF Step 2)
- [ ] Create `docker-compose.yml` per PDF:
  - `postgres:16`, `cta-postgres`, POSTGRES_USER=cta, POSTGRES_PASSWORD=cta_password, POSTGRES_DB=cta_db, port 5432, volume pgdata
  - `mailpit` axllent/mailpit, `cta-mailpit`, ports 8025 (web) + 1025 (SMTP), MP_SMTP_AUTH_ACCEPT_ANY=1, MP_SMTP_AUTH_ALLOW_INSECURE=1
  - `grafana` grafana/grafana:latest, `cta-grafana`, port 3000, GF_SECURITY_ADMIN_USER=admin, GF_SECURITY_ADMIN_PASSWORD=admin
  - volume pgdata
- [ ] Create `data/sample_resources.json` — cloud-resource findings mirroring your 14-column table (CTA-001/002/004 + TOTAL); LiteLLM row CTA-003 optional/example only
- [ ] `docker compose up -d`; `docker compose ps`; open `http://localhost:8025` (Mailpit) and `http://localhost:3000` (Grafana)
- [ ] Validation: Postgres + Mailpit + Grafana containers running; both UIs reachable

### Phase 3 — Python deps (PDF Step 2.3)
- [ ] `requirements.txt`: langgraph, langchain-ollama, openpyxl, fastapi, uvicorn, python-dotenv, boto3, requests, psycopg2-binary
- [ ] `pip install -r requirements.txt` in active venv
- [ ] Validation: `python -c "import langgraph, fastapi, openpyxl, psycopg2"` imports cleanly

### Phase 4 — Agent creation: LangGraph + Excel(14-col) + Postgres + Mailpit + Approval server (PDF Step 3)
- [ ] `agent/app.py`:
  - `AgentState` TypedDict: raw_data, findings, summary_text
  - `collect_and_analyze_node`: read `data/sample_resources.json` (dev) or boto3 (cloud); build 14-column findings; flag Idle (<5% CPU), Unattached EBS, Underutilized RDS; set Date Detected, Source=AWS, Approval Status=Pending Approval, Execution Status=Not Started, Email Alert Sent=No
  - Ollama `ChatOllama` (model llama3.2) generates `summary_text`; fallback plain text if LLM unavailable
  - openpyxl writes/updates `Cost_Tracking_Agent_PlanA_Report.xlsx` with all 14 columns + TOTAL row
  - psycopg2 inserts/upserts findings into Postgres `findings` table
  - smtplib HTML email to Mailpit (localhost:1025) with findings table (14 cols) + Approve links (`APPROVAL_BASE_URL/approve/{finding_id}`); set Email Alert Sent=Yes
  - FastAPI app: `POST /run-agent` triggers graph; `GET /approve/{finding_id}` flips Approval Status=Approved, Execution Status=Ready to Execute in Excel + Postgres; HTMLResponse home
- [ ] Validation: `python agent/app.py` starts FastAPI on :8000

### Phase 5 — End-to-end local test (PDF Step 4)
- [ ] Terminal 1: `python agent/app.py`
- [ ] Terminal 2: `curl -X POST http://localhost:8000/run-agent`
- [ ] Open `http://localhost:8025`; verify HTML email with 14-col findings table + Approve links
- [ ] Click Approve (or `curl http://localhost:8000/approve/CTA-001`); verify Excel Approval Status=Approved + Execution Status=Ready to Execute for CTA-001 and Postgres row updated; TOTAL row recomputes
- [ ] Validation: Excel file created with 14 cols + TOTAL; CTA-001 Approved/Ready to Execute; Mailpit email received; Postgres row updated

### Phase 6 — Grafana dashboard (PDF Step 6; required, reads Postgres)
- [ ] Grafana login admin/admin at localhost:3000; add PostgreSQL data source (postgres:5432, cta_db, cta/cta_password, TLS disable)
- [ ] Create dashboard "Cost Tracking Agent — Overview" with panels: Idle Resources count/cost, Savings Pipeline (est. daily/monthly $), Approved vs Pending Savings, Optimization Category breakdown
- [ ] Save dashboard JSON to `docs/grafana-dashboard.json`
- [ ] Validation: Grafana :3000 panels render Postgres data after an agent run

### Phase 7 — Containerization: Docker + optional kind (PDF Step 7)
- [ ] `infra/Dockerfile`: `FROM python:3.11-slim`, WORKDIR /app, COPY requirements.txt, RUN pip install, COPY . , EXPOSE 8000, CMD ["python","agent/app.py"]
- [ ] `docker build -t cost-tracking-agent:v1.0 .`
- [ ] Note: container reaches host Ollama via `host.docker.internal:11434`
- [ ] Optional kind: `kind create cluster --name cta-local`, `kind load docker-image cost-tracking-agent:v1.0 --name cta-local`, deploy manifest
- [ ] Helm/ArgoCD noted as optional out-of-band (not in single-script path)
- [ ] Validation: image builds cleanly; `docker run cost-tracking-agent:v1.0` executes agent

### Phase 8 — Single-script deploy + stop (replaces Helm/ArgoCD)
- [ ] `scripts/deploy.sh`: starts Docker Compose (Postgres+Mailpit+Grafana), installs Python deps, runs `python agent/app.py` in background (write PID to `/tmp/cta-agent.pid`), triggers `curl -X POST /run-agent`, prints Mailpit + Excel + Grafana URLs
- [ ] `scripts/stop.sh`: `docker compose down`, kills PID from `/tmp/cta-agent.pid`
- [ ] `scripts/run-agent.sh`: single agent run end-to-end (assumes services up)
- [ ] Validation: `./scripts/deploy.sh` produces Excel (14 cols + TOTAL) + Mailpit email + Postgres rows without manual steps

### Phase 9 — Cloud rollout (PDF "Transition to Plan B"; very low spend)
- [ ] Sign up AWS Free Tier; Day-1 safety: root MFA, IAM alias, billing access, $0.01 Budgets alert, enable Cost Explorer + Compute Optimizer
- [ ] IAM user `cost-agent-dev` with least-privilege read: ec2:Describe*, rds:Describe*, cloudwatch:GetMetricStatistics, compute-optimizer:Get*, budgets:ViewBudget
- [ ] Switch collector sample JSON → live boto3 (env flag `USE_LIVE_AWS=true`)
- [ ] Switch email Mailpit → Gmail SMTP (App Password, 2FA)
- [ ] Validation: live boto3 describe returns EC2/EBS/RDS + CloudWatch metrics; budget alert active; real email sends

### Phase 10 — README update (final)
- [ ] Rewrite `README.md`: goal, stack, folder structure, prerequisites, `./scripts/deploy.sh` usage, e2e test steps, Grafana access (localhost:3000), Docker/kind steps, cloud rollout steps, zero-spend rules, no-secrets rule, safety guardrails (approval gate, dry-run first, audit trail), 14-column tracker format
- [ ] Validation: README complete; new user can follow end-to-end

### Phase 11 — Safety guardrails (PDF Step 8)
- [ ] Explicit Approval Gate: only process findings where Approval Status == "Approved" for execution
- [ ] Dry-Run First: log `[DRY-RUN] <action>`; require separate confirmation flag before real cloud API call (stop/terminate/delete/resize)
- [ ] Audit Trail: record timestamp, approver name, finding ID, post-action status in Excel + Postgres `approvals` table after remediation
- [ ] Validation: dry-run logs present; no auto-delete without approval

### Phase 12 — Demo (10 min) + final presentation (PDF Step 9)
- [ ] Demo script per PDF timeline: Problem & Evolution → Architecture & $0 Stack → Live Agent Trigger → Email Alert & Approval → Grafana Dashboard → Plan B Roadmap & Q&A
- [ ] Final deck + recorded walkthrough
- [ ] Update living roadmap to vFinal with per-phase changelog
- [ ] Validation: 10-min demo runs clean on local

---

## Failure modes & rollback

- **AWS spend:** $0.01 Budgets alert + hard Free Tier protection; stop/terminate test EC2 right after testing (stopped instances still burn EBS)
- **Email spam:** Mailpit for all local/dev; Gmail SMTP only at cloud rollout; 2FA + App Password
- **Ollama unavailable:** Summarizer degrades gracefully (plain fallback text)
- **Script drift:** pin versions; `docker compose down -v` to reset local stack

---

## Validation gates (before demo / rollout)

- [ ] Agent runs end-to-end on sample JSON (no real AWS, no keys) producing 14-col Excel + TOTAL row
- [ ] Excel tracker updates; HTML email lands in Mailpit (:8025)
- [ ] `/approve/{finding_id}` flips Approval Status=Approved + Execution Status=Ready to Execute in Excel + Postgres
- [ ] Grafana dashboard renders Postgres data at localhost:3000
- [ ] `./scripts/deploy.sh` executes without manual fixes
- [ ] `docker build` succeeds; `docker run` executes agent
- [ ] Cloud rollout: live boto3 + $0.01 budget + Gmail SMTP verified

---

## Notes for implementer

- Do NOT commit real AWS keys, Gmail App Passwords, or secrets. `.env.example` only.
- Keep `cost-tracking-agent-roadmap.md` updated at end of every phase (version + changelog) — it is the presentation artifact.
- LiteLLM/AI-spend row (CTA-003) remains optional/example only per team decision; not a live data source.
- This plan is implementation-ready; another agent can execute the task list directly.
