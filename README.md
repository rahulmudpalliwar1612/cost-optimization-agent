# Cost Tracking Agent

Demo-ready Cost Tracking Agent that extracts AWS cloud resource data (EC2, EBS, RDS) via boto3 + CloudWatch + Compute Optimizer, detects idle/underutilized resources, computes daily/monthly savings, writes findings to a 14-column Excel tracker, emails an HTML digest with one-click approval links, and surfaces metrics in Grafana.

Develops fully local first (sample JSON mirroring the tracker table, zero cloud accounts, zero API keys), then rolls out to AWS Free Tier with minimal spend. Deployable by a single shell script.

## Stack

- LangGraph + FastAPI (orchestration)
- openpyxl (14-column Excel tracker + TOTAL row)
- Postgres (findings + audit trail)
- Mailpit / smtplib (HTML email digests)
- Ollama llama3.2 (executive summarizer; plain-text fallback)
- Grafana (Postgres data source, dashboards)
- Docker Compose (Postgres + Mailpit + Grafana)
- boto3 + CloudWatch + Compute Optimizer (AWS live rollout)

## Prerequisites

- Git
- Python 3.11+
- Docker Desktop (docker compose)
- Ollama (`ollama pull llama3.2`)

## Quick start

```
cp .env.example .env
# edit .env as needed
./scripts/deploy.sh
```

- FastAPI: http://localhost:8000
- Mailpit: http://localhost:8025
- Grafana: http://localhost:3000 (admin/admin)

## Folder structure

```
agent/          LangGraph + FastAPI agent
scripts/        deploy.sh, stop.sh, run-agent.sh
infra/          Dockerfile, kind manifests
data/           sample_resources.json
docs/           grafana-dashboard.json
```

## Safety guardrails

- Explicit Approval Gate: only Approved findings execute
- Dry-Run First: logs `[DRY-RUN] <action>`; separate confirmation before real cloud API calls
- Audit Trail: timestamp, approver, finding ID, post-action status in Excel + Postgres `approvals` table
- No real secrets committed; `.env.example` only
- $0.01 AWS Budgets guard for cloud rollout

## 14-column tracker

`Cost_Tracking_Agent_PlanA_Report.xlsx` with columns: Finding ID, Date Detected, Source, Team/Owner, Resource ID/Model, Description, Optimization Category, Recommended Action, Current Monthly Cost ($), Est. Daily Savings ($), Est. Monthly Savings ($), Email Alert Sent, Approval Status, Execution Status — plus a TOTAL row.

## Roadmap

See `cost-tracking-agent-roadmap.md` (living document, updated per phase).
