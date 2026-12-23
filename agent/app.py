import os
import urllib.parse
import json
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.mime.application import MIMEApplication
from datetime import date, datetime
from typing import TypedDict, List, Optional
from pathlib import Path

import psycopg2
import openpyxl
from openpyxl.styles import Font, Alignment
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from langgraph.graph import StateGraph, END
from langchain_ollama import ChatOllama
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent
SAMPLE_JSON_PATH = BASE_DIR / "data" / "sample_resources.json"
EXCEL_PATH = BASE_DIR / os.getenv("EXCEL_PATH", "Cost_Tracking_Agent_PlanA_Report.xlsx")

SMTP_HOST = os.getenv("SMTP_HOST", "localhost")
SMTP_PORT = int(os.getenv("SMTP_PORT", "1025"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASS = os.getenv("SMTP_PASS", "")
APPROVAL_BASE_URL = os.getenv("APPROVAL_BASE_URL", "http://localhost:8000")
OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3.2")
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://cta:cta_password@localhost:5433/cta_db")
USE_LIVE_AWS = os.getenv("USE_LIVE_AWS", "false").lower() == "true"
INCLUDE_LITELLM_ROW = os.getenv("INCLUDE_LITELLM_ROW", "false").lower() == "true"
DRY_RUN = os.getenv("DRY_RUN", "true").lower() == "true"

FINDING_IDS = ["CTA-001", "CTA-002", "CTA-004"]
if INCLUDE_LITELLM_ROW:
    FINDING_IDS.append("CTA-003")

COLUMNS = [
    "Finding ID", "Date Detected", "Source", "Team / Owner", "Resource ID / Model",
    "Description", "Optimization Category", "Recommended Action",
    "Current Monthly Cost ($)", "Est. Daily Savings ($)", "Est. Monthly Savings ($)",
    "Email Alert Sent", "Approval Status", "Execution Status",
]


class AgentState(TypedDict):
    raw_data: dict
    findings: List[dict]
    summary_text: str


def collect_data_node(state: AgentState) -> AgentState:
    if USE_LIVE_AWS:
        import boto3
        findings = _collect_live_aws()
    else:
        with open(SAMPLE_JSON_PATH) as f:
            data = json.load(f)
        findings = data.get("findings", [])
        if not INCLUDE_LITELLM_ROW:
            findings = [f for f in findings if f.get("source") != "LiteLLM"]

    today = date.today().isoformat()
    normalized = []
    for f in findings:
        normalized.append({
            "finding_id": f["finding_id"],
            "date_detected": today,
            "source": f.get("source", "AWS"),
            "team_owner": f.get("team_owner", "Platform"),
            "resource_id_model": f.get("resource_id_model", ""),
            "description": f.get("description", ""),
            "category": f.get("category", ""),
            "recommended_action": f.get("recommended_action", ""),
            "current_monthly_cost": float(f.get("current_monthly_cost", 0.0)),
            "est_daily_savings": float(f.get("est_daily_savings", 0.0)),
            "est_monthly_savings": float(f.get("est_monthly_savings", 0.0)),
            "email_alert_sent": "No",
            "approval_status": "Pending Approval",
            "execution_status": "Not Started",
        })

    return {"raw_data": state.get("raw_data", {}), "findings": normalized, "summary_text": state.get("summary_text", "")}


def _collect_live_aws() -> List[dict]:
    import boto3
    ec2 = boto3.client("ec2")
    cloudwatch = boto3.client("cloudwatch")
    rds = boto3.client("rds")
    compute = boto3.client("compute-optimizer")

    findings = []

    instances = ec2.describe_instances()
    for reservation in instances["Reservations"]:
        for inst in reservation["Instances"]:
            inst_id = inst["InstanceId"]
            cpu_avg = _get_cloudwatch_cpu(cloudwatch, inst_id)
            if cpu_avg is not None and cpu_avg < 5.0:
                findings.append({
                    "finding_id": f"CTA-{len(findings)+1:03d}",
                    "source": "AWS",
                    "team_owner": "Platform",
                    "resource_id_model": inst_id,
                    "description": f"EC2 instance idle: average CPU {cpu_avg:.1f}% over 7 days",
                    "category": "Idle Resource",
                    "recommended_action": "stop/terminate",
                    "current_monthly_cost": 85.00,
                    "est_daily_savings": 2.80,
                    "est_monthly_savings": 85.00,
                })

    volumes = ec2.describe_volumes()
    for vol in volumes["Volumes"]:
        vol_id = vol["VolumeId"]
        if vol["State"] == "available":
            findings.append({
                "finding_id": f"CTA-{len(findings)+1:03d}",
                "source": "AWS",
                "team_owner": "Backend",
                "resource_id_model": vol_id,
                "description": f"EBS volume unattached for 14+ days",
                "category": "Unattached Storage",
                "recommended_action": "snapshot+delete",
                "current_monthly_cost": 20.00,
                "est_daily_savings": 0.67,
                "est_monthly_savings": 20.00,
            })

    dbs = rds.describe_db_instances()
    for db in dbs["DBInstances"]:
        db_id = db["DBInstanceIdentifier"]
        conn_avg = _get_cloudwatch_connections(cloudwatch, db_id)
        if conn_avg is not None and conn_avg < 10.0:
            findings.append({
                "finding_id": f"CTA-{len(findings)+1:03d}",
                "source": "AWS",
                "team_owner": "Data",
                "resource_id_model": db_id,
                "description": f"RDS instance underutilized: connections {conn_avg:.1f} over 7 days",
                "category": "Underutilized Resource",
                "recommended_action": "downsize",
                "current_monthly_cost": 150.00,
                "est_daily_savings": 5.00,
                "est_monthly_savings": 150.00,
            })

    return findings


def _get_cloudwatch_cpu(cw, instance_id: str) -> Optional[float]:
    try:
        end = datetime.utcnow()
        start = __import__("datetime").timedelta(days=7)
        resp = cw.get_metric_statistics(
            Namespace="AWS/EC2",
            MetricName="CPUUtilization",
            Dimensions=[{"Name": "InstanceId", "Value": instance_id}],
            StartTime=end - __import__("datetime").timedelta(days=7),
            EndTime=end,
            Period=3600,
            Statistics=["Average"],
        )
        points = resp.get("Datapoints", [])
        if points:
            return sum(p["Average"] for p in points) / len(points)
    except Exception:
        pass
    return None


def _get_cloudwatch_connections(cw, db_id: str) -> Optional[float]:
    try:
        end = datetime.utcnow()
        resp = cw.get_metric_statistics(
            Namespace="AWS/RDS",
            MetricName="DatabaseConnections",
            Dimensions=[{"Name": "DBInstanceIdentifier", "Value": db_id}],
            StartTime=end - __import__("datetime").timedelta(days=7),
            EndTime=end,
            Period=3600,
            Statistics=["Average"],
        )
        points = resp.get("Datapoints", [])
        if points:
            return sum(p["Average"] for p in points) / len(points)
    except Exception:
        pass
    return None


def summarize_node(state: AgentState) -> AgentState:
    findings = state["findings"]
    try:
        llm = ChatOllama(model=OLLAMA_MODEL, base_url=OLLAMA_HOST)
        prompt = f"""
        You are a cost optimization analyst. Summarize the following AWS cloud resource findings
        into a plain-English executive summary with recommended actions.

        Findings:
        {json.dumps(findings, indent=2)}

        Include: total resources flagged, estimated monthly savings, top actions recommended.
        Keep it under 200 words.
        """
        response = llm.invoke(prompt)
        summary_text = response.content if hasattr(response, "content") else str(response)
    except Exception:
        total_cost = sum(f["current_monthly_cost"] for f in findings)
        total_savings = sum(f["est_monthly_savings"] for f in findings)
        categories = {}
        for f in findings:
            categories[f["category"]] = categories.get(f["category"], 0) + 1
        cat_str = "; ".join(f"{k} ({v})" for k, v in categories.items())
        summary_text = (
            f"Executive Summary: {len(findings)} cloud resource(s) flagged for optimization. "
            f"Total current monthly cost: ${total_cost:.2f}. "
            f"Estimated monthly savings: ${total_savings:.2f}. "
            f"Categories: {cat_str}. "
            "Review each finding and approve via the /approve/{finding_id} endpoint before execution."
        )

    return {"raw_data": state.get("raw_data", {}), "findings": findings, "summary_text": summary_text}


def excel_postgres_email_node(state: AgentState) -> AgentState:
    findings = state["findings"]
    summary_text = state["summary_text"]

    _write_excel(findings)
    _write_postgres(findings)
    _send_email(findings, summary_text)

    for f in findings:
        f["email_alert_sent"] = "Yes"

    _write_excel(findings)
    _write_postgres(findings)

    return {"raw_data": state.get("raw_data", {}), "findings": findings, "summary_text": summary_text}


def _write_excel(findings: List[dict]) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Findings"

    header_font = Font(bold=True)
    for col_idx, col_name in enumerate(COLUMNS, start=1):
        cell = ws.cell(row=1, column=col_idx, value=col_name)
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center")

    total_cost = 0.0
    total_daily = 0.0
    total_monthly = 0.0

    for row_idx, f in enumerate(findings, start=2):
        values = [
            f["finding_id"], f["date_detected"], f["source"], f["team_owner"],
            f["resource_id_model"], f["description"], f["category"], f["recommended_action"],
            f["current_monthly_cost"], f["est_daily_savings"], f["est_monthly_savings"],
            f["email_alert_sent"], f["approval_status"], f["execution_status"],
        ]
        for col_idx, val in enumerate(values, start=1):
            ws.cell(row=row_idx, column=col_idx, value=val)
        total_cost += f["current_monthly_cost"]
        total_daily += f["est_daily_savings"]
        total_monthly += f["est_monthly_savings"]

    total_row = len(findings) + 2
    ws.cell(row=total_row, column=1, value="TOTAL")
    ws.cell(row=total_row, column=9, value=round(total_cost, 2))
    ws.cell(row=total_row, column=10, value=round(total_daily, 2))
    ws.cell(row=total_row, column=11, value=round(total_monthly, 2))
    for col_idx in range(1, len(COLUMNS) + 1):
        cell = ws.cell(row=total_row, column=col_idx)
        cell.font = Font(bold=True)

    for col_idx in range(1, len(COLUMNS) + 1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(col_idx)].width = 30

    wb.save(str(EXCEL_PATH))


def _write_postgres(findings: List[dict]) -> None:
    conn = psycopg2.connect(DATABASE_URL)
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS findings (
            finding_id VARCHAR(50) PRIMARY KEY,
            date_detected DATE,
            source VARCHAR(50),
            team_owner VARCHAR(100),
            resource_id_model VARCHAR(200),
            description TEXT,
            category VARCHAR(100),
            recommended_action VARCHAR(100),
            current_monthly_cost NUMERIC,
            est_daily_savings NUMERIC,
            est_monthly_savings NUMERIC,
            email_alert_sent VARCHAR(10),
            approval_status VARCHAR(50),
            execution_status VARCHAR(50),
            created_at TIMESTAMP DEFAULT NOW()
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS approvals (
            id SERIAL PRIMARY KEY,
            finding_id VARCHAR(50),
            approver VARCHAR(100),
            approved_at TIMESTAMP DEFAULT NOW(),
            action_taken VARCHAR(200),
            dry_run BOOLEAN DEFAULT TRUE
        )
    """)
    conn.commit()

    for f in findings:
        cur.execute("""
            INSERT INTO findings (finding_id, date_detected, source, team_owner, resource_id_model,
                description, category, recommended_action, current_monthly_cost, est_daily_savings,
                est_monthly_savings, email_alert_sent, approval_status, execution_status)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (finding_id) DO UPDATE SET
                date_detected = EXCLUDED.date_detected,
                source = EXCLUDED.source,
                team_owner = EXCLUDED.team_owner,
                resource_id_model = EXCLUDED.resource_id_model,
                description = EXCLUDED.description,
                category = EXCLUDED.category,
                recommended_action = EXCLUDED.recommended_action,
                current_monthly_cost = EXCLUDED.current_monthly_cost,
                est_daily_savings = EXCLUDED.est_daily_savings,
                est_monthly_savings = EXCLUDED.est_monthly_savings,
                email_alert_sent = EXCLUDED.email_alert_sent,
                approval_status = EXCLUDED.approval_status,
                execution_status = EXCLUDED.execution_status,
                created_at = NOW()
        """, (
            f["finding_id"], f["date_detected"], f["source"], f["team_owner"],
            f["resource_id_model"], f["description"], f["category"], f["recommended_action"],
            f["current_monthly_cost"], f["est_daily_savings"], f["est_monthly_savings"],
            f["email_alert_sent"], f["approval_status"], f["execution_status"],
        ))
    conn.commit()
    cur.close()
    conn.close()


def _send_email(findings: List[dict], summary_text: str) -> None:
    # Build crisp professional summary from findings (consistent, not LLM-variant)
    total_cost = sum(f["current_monthly_cost"] for f in findings)
    total_monthly = sum(f["est_monthly_savings"] for f in findings)
    item_descs = []
    action_lines = []
    for f in findings:
        res = f["resource_id_model"] or f["finding_id"]
        item_descs.append(f"{f['category']} ({f['resource_id_model']})")
        action_lines.append(
            f"{f['recommended_action']} — {f['resource_id_model']} — save {_money(f['est_monthly_savings'])} per month"
        )
    item_str = "; ".join(item_descs)

    summary_html = f"""
    <p><strong>Executive Summary</strong></p>
    <p>As a cost optimization analyst, we have identified the following flagged AWS resources:</p>
    <p>{len(findings)} resource(s) with estimated monthly savings: {item_str}.</p>
    <p><strong>Total estimated monthly savings: <b>{_money(total_monthly)}</b>.</strong></p>
    <p>The flagged resources are idle, unattached, or underutilized, providing opportunities for cost optimization.
    We recommend taking the following actions:</p>
    <ul style="margin: 8px 0 8px 20px; padding: 0;">
        {''.join(f"<li>{a}</li>" for a in action_lines)}
    </ul>
    <p>These actions can be executed to reduce our AWS spend and align with the company's cost optimization goals.
    We recommend moving these actions forward with the necessary approvals to achieve the estimated monthly savings.</p>
    <p>Please refer to the attached Excel sheet for complete details.</p>
    <p>Thanks!</p>
    """

    # Limited columns for mail body table
    MAIL_COLUMNS = [
        "Finding ID", "Date Detected", "Source", "Team / Owner",
        "Recommended Action", "Est. Monthly Savings ($)", "Approval Status", "Action",
    ]

    html_rows = ""
    for f in findings:
        approve_link = f"{APPROVAL_BASE_URL}/approve/{f['finding_id']}"
        html_rows += f"""
        <tr>
            <td>{f['finding_id']}</td><td>{f['date_detected']}</td><td>{f['source']}</td>
            <td>{f['team_owner']}</td><td>{f['recommended_action']}</td>
            <td class="num">${f['est_monthly_savings']:,.2f}</td>
            <td>{_approval_badge(f['approval_status'])}</td>
            <td class="actions"><a href="{approve_link}" style="color:#2563eb;font-weight:600">Approve</a></td>
        </tr>
        """

    total_monthly_str = _money(total_monthly)
    html = f"""
    <html><body style="font-family: Arial, sans-serif; margin: 20px; color: #1f2937; line-height: 1.5;">
    <div style="max-width: 700px; margin: 0 auto;">
        <div style="background: #1f2937; color: #fff; padding: 20px 24px; border-radius: 8px 8px 0 0;">
            <h2 style="margin: 0; font-size: 18px;">Cost Tracking Agent — Daily Findings</h2>
            <p style="margin: 4px 0 0 0; font-size: 12px; color: #cbd5e1;">Generated {date.today().isoformat()} &nbsp;|&nbsp; {len(findings)} finding(s)</p>
        </div>

        <div style="border: 1px solid #e5e7eb; border-top: none; border-radius: 0 0 8px 8px; padding: 22px 24px; background: #ffffff;">
            <div style="margin-bottom: 18px;">
                {summary_html}
            </div>

            <div style="margin-top: 22px;">
                <table style="border-collapse: collapse; width: 100%; font-size: 12px; border: 1px solid #e5e7eb;">
                    <thead>
                        <tr style="background: #f3f4f6;">
                            {''.join(f'<th style="text-align:left;padding:8px 6px;border:1px solid #e5e7eb;font-size:11px;color:#4b5563;">{c}</th>' for c in MAIL_COLUMNS)}
                        </tr>
                    </thead>
                    <tbody>
                        {html_rows}
                        <tr style="background: #e5e7eb;">
                            <td colspan="5"><strong>TOTAL</strong></td>
                            <td style="border:1px solid #e5e7eb;font-weight:bold;">{total_monthly_str}</td>
                            <td colspan="2" style="border:1px solid #e5e7eb;"></td>
                        </tr>
                    </tbody>
                </table>
            </div>

            <p style="font-size: 11px; color: #6b7280; margin-top: 22px;">
                Cost Tracking Agent — Automated daily report. Findings await your approval via the links above.
                Full details are in the attached Excel sheet.
            </p>
        </div>
    </div>
    </body></html>
    """

    msg = MIMEMultipart("mixed")
    msg["Subject"] = "Cost Tracking Agent — Daily Findings"
    msg["From"] = SMTP_USER or "cost-agent@localhost"
    msg["To"] = "team@localhost"

    # HTML body part
    body_part = MIMEMultipart("alternative")
    body_part.attach(MIMEText(html, "html"))
    msg.attach(body_part)

    # Excel attachment
    attach_name = f"Cost_Tracking_Findings_{date.today().isoformat()}.xlsx"
    if EXCEL_PATH.exists():
        try:
            with open(EXCEL_PATH, "rb") as fh:
                att = MIMEApplication(fh.read(), _subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            att.add_header("Content-Disposition", "attachment", filename=attach_name)
            msg.attach(att)
        except Exception as e:
            print(f"[WARN] Excel attachment failed: {e}")

    try:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as server:
            if SMTP_USER and SMTP_PASS:
                server.login(SMTP_USER, SMTP_PASS)
            server.send_message(msg)
    except Exception as e:
        print(f"[WARN] Email send failed: {e}")


def build_graph():
    workflow = StateGraph(AgentState)
    workflow.add_node("collect_and_analyze", collect_data_node)
    workflow.add_node("summarize", summarize_node)
    workflow.add_node("excel_postgres_email", excel_postgres_email_node)
    workflow.set_entry_point("collect_and_analyze")
    workflow.add_edge("collect_and_analyze", "summarize")
    workflow.add_edge("summarize", "excel_postgres_email")
    workflow.add_edge("excel_postgres_email", END)
    return workflow.compile()


app = FastAPI(title="Cost Tracking Agent")
graph = build_graph()

STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _money(v):
    return f"${float(v):,.2f}"


def _badge(text, kind):
    return f'<span class="badge {kind}">{text}</span>'


def _approval_badge(status):
    s = (status or "").lower()
    if s == "approved":
        return _badge("Approved", "success")
    if "pending" in s:
        return _badge("Pending Approval", "warning")
    return _badge(status or "Unknown", "neutral")


def _execution_badge(status):
    s = (status or "").lower()
    if "ready to execute" in s:
        return _badge("Ready to Execute", "info")
    if "not started" in s:
        return _badge("Not Started", "neutral")
    return _badge(status or "Unknown", "neutral")


def _fetch_kpis():
    conn = psycopg2.connect(DATABASE_URL)
    try:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*), COALESCE(SUM(current_monthly_cost),0), COALESCE(SUM(est_daily_savings),0), COALESCE(SUM(est_monthly_savings),0) FROM findings")
        total, cost, daily, monthly = cur.fetchone()
        cur.execute("SELECT COUNT(*) FROM findings WHERE approval_status = 'Approved'")
        approved = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM findings WHERE approval_status = 'Pending Approval'")
        pending = cur.fetchone()[0]
        cur.close()
        return {"total": int(total), "cost": float(cost), "daily": float(daily),
                "monthly": float(monthly), "approved": int(approved), "pending": int(pending)}
    finally:
        conn.close()


def _fetch_findings(limit=None):
    sql = ("SELECT finding_id, date_detected, source, team_owner, resource_id_model, description, "
           "category, recommended_action, current_monthly_cost, est_daily_savings, est_monthly_savings, "
           "email_alert_sent, approval_status, execution_status FROM findings ORDER BY finding_id")
    if limit:
        sql += f" LIMIT {int(limit)}"
    conn = psycopg2.connect(DATABASE_URL)
    try:
        cur = conn.cursor()
        cur.execute(sql)
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        cur.close()
        return rows
    finally:
        conn.close()


def _finding_row(f, full=False):
    fid = f["finding_id"]
    if f["approval_status"] == "Approved":
        action = '<span class="badge success">Approved</span>'
    else:
        action = f'<a class="btn btn-outline btn-sm" href="/approve/{fid}">Approve</a>'
    if full:
        return (
            f'<tr><td class="mono">{fid}</td><td>{f["date_detected"]}</td><td>{f["source"]}</td>'
            f'<td>{f["team_owner"]}</td><td class="mono">{f["resource_id_model"]}</td>'
            f'<td>{f["description"]}</td><td>{f["category"]}</td><td>{f["recommended_action"]}</td>'
            f'<td class="num">{_money(f["current_monthly_cost"])}</td>'
            f'<td class="num">{_money(f["est_daily_savings"])}</td>'
            f'<td class="num">{_money(f["est_monthly_savings"])}</td>'
            f'<td>{f["email_alert_sent"]}</td>'
            f'<td>{_approval_badge(f["approval_status"])}</td>'
            f'<td>{_execution_badge(f["execution_status"])}</td>'
            f'<td class="actions">{action}</td></tr>'
        )
    return (
        f'<tr><td class="mono">{fid}</td><td>{f["resource_id_model"]}</td><td>{f["category"]}</td>'
        f'<td class="num">{_money(f["current_monthly_cost"])}</td>'
        f'<td class="num">{_money(f["est_monthly_savings"])}</td>'
        f'<td>{_approval_badge(f["approval_status"])}</td>'
        f'<td>{_execution_badge(f["execution_status"])}</td>'
        f'<td class="actions">{action}</td></tr>'
    )


def _render_page(title, content, active=""):
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{title} · Cost Tracking Agent</title>
<link rel="stylesheet" href="/static/style.css">
</head>
<body>
<header class="navbar">
  <div class="navbar-inner">
    <a class="brand" href="/"><span class="logo">$</span> Cost Tracking Agent</a>
    <nav class="nav-links">
      <a href="/" class="{'active' if active=='home' else ''}">Home</a>
      <a href="/findings" class="{'active' if active=='findings' else ''}">Findings</a>
      <a href="/run-agent" class="{'active' if active=='run' else ''}">Run Agent</a>
      <span class="sep"></span>
      <a href="http://localhost:3000" target="_blank" rel="noopener">Grafana</a>
      <a href="http://localhost:8025" target="_blank" rel="noopener">Mailpit</a>
    </nav>
  </div>
</header>
<main class="container">
{content}
</main>
<footer class="footer">
  <div class="inner">
    <span>Cost Tracking Agent · Local monitoring demo</span>
    <span>Data stored in PostgreSQL · Reports emailed via Mailpit</span>
  </div>
</footer>
</body>
</html>"""


@app.get("/", response_class=HTMLResponse)
def home(approved: str = None, error: str = None, fid: str = None):
    k = _fetch_kpis()
    recent = _fetch_findings(limit=8)
    rows = "".join(_finding_row(f, full=False) for f in recent) if recent else (
        '<tr><td colspan="8" class="empty">No findings yet. Run the agent to generate findings.</td></tr>'
    )
    alert = ""
    if approved:
        alert = f'<div class="alert alert-success">✅ Finding <b>{approved}</b> approved — marked as Approved and Ready to Execute.</div>'
    if error == "not_found":
        alert = f'<div class="alert alert-error">❌ Finding <b>{fid}</b> not found.</div>'
    content = f"""
    {alert}
    <section class="hero">
      <h1>Cost Tracking Agent</h1>
      <p>Automated AWS cost-optimization monitoring that detects idle and underutilized resources,
         estimates savings, and routes findings for approval.</p>
      <div class="row">
        <form action="/run-agent" method="post" style="margin:0"><button class="btn btn-primary" type="submit">Run Agent</button></form>
        <a class="btn btn-secondary" href="/findings">View All Findings</a>
        <a class="btn btn-secondary" href="http://localhost:3000" target="_blank" rel="noopener">Open Grafana Dashboard</a>
      </div>
    </section>

    <div class="kpi-grid">
      <div class="kpi accent"><div class="label">Total Findings</div><div class="value">{k['total']}</div><div class="sub">Active optimization opportunities</div></div>
      <div class="kpi"><div class="label">Current Monthly Cost</div><div class="value">{_money(k['cost'])}</div><div class="sub">Total identified resource cost</div></div>
      <div class="kpi success"><div class="label">Est. Monthly Savings</div><div class="value">{_money(k['monthly'])}</div><div class="sub">Projected monthly savings</div></div>
      <div class="kpi"><div class="label">Est. Daily Savings</div><div class="value">{_money(k['daily'])}</div><div class="sub">Projected per day</div></div>
      <div class="kpi success"><div class="label">Approved</div><div class="value">{k['approved']}</div><div class="sub">Ready to execute</div></div>
      <div class="kpi warning"><div class="label">Pending Approval</div><div class="value">{k['pending']}</div><div class="sub">Awaiting action</div></div>
    </div>

    <div class="section">
      <div class="card">
        <div class="card-head">
          <h2>Recent Findings</h2>
          <a class="btn btn-outline btn-sm" href="/findings">View all →</a>
        </div>
        <div class="table-wrap">
          <table class="data">
            <thead><tr>
              <th>Finding ID</th><th>Resource</th><th>Category</th>
              <th class="num">Monthly Cost</th><th class="num">Monthly Savings</th>
              <th>Approval</th><th>Execution</th><th class="actions">Action</th>
            </tr></thead>
            <tbody>{rows}</tbody>
          </table>
        </div>
      </div>
    </div>

    <div class="section cols-3">
      <div class="card">
        <div class="card-head"><h3>Run Agent</h3></div>
        <p class="muted">Collect resources, analyze with the LLM, update Excel/Postgres, and email the daily report.</p>
        <form action="/run-agent" method="post" style="margin:0"><button class="btn btn-primary" type="submit">Run Agent Now</button></form>
      </div>
      <div class="card">
        <div class="card-head"><h3>Reports &amp; Inbox</h3></div>
        <div class="row" style="margin-top:4px">
          <a class="btn btn-outline btn-sm" href="http://localhost:8025" target="_blank" rel="noopener">Open Mailpit</a>
        </div>
        <p class="muted" style="margin-top:14px; margin-bottom:0">Daily findings land in the Mailpit inbox; dashboards live in Grafana.</p>
      </div>
      <div class="card">
        <div class="card-head"><h3>How it works</h3></div>
        <div class="steps">
          <div class="step"><div class="stext"><strong>Collect</strong><span>Sample or live AWS resource data.</span></div></div>
          <div class="step"><div class="stext"><strong>Analyze</strong><span>LLM identifies idle/underutilized resources and savings.</span></div></div>
          <div class="step"><div class="stext"><strong>Report</strong><span>Excel + Postgres updated; email sent via Mailpit.</span></div></div>
        </div>
      </div>
    </div>
    """
    return _render_page("Home", content, active="home")


@app.get("/findings", response_class=HTMLResponse)
def findings_page():
    findings = _fetch_findings()
    k = _fetch_kpis()
    rows = "".join(_finding_row(f, full=True) for f in findings) if findings else (
        '<tr><td colspan="15" class="empty">No findings yet. Run the agent to generate findings.</td></tr>'
    )
    content = f"""
    <div class="row" style="margin-bottom:18px">
      <div class="spacer"><h1>Findings</h1></div>
      <form action="/run-agent" method="post" style="margin:0"><button class="btn btn-primary" type="submit">Run Agent</button></form>
    </div>
    <div class="kpi-grid">
      <div class="kpi accent"><div class="label">Total</div><div class="value">{k['total']}</div></div>
      <div class="kpi"><div class="label">Current Monthly Cost</div><div class="value">{_money(k['cost'])}</div></div>
      <div class="kpi success"><div class="label">Est. Monthly Savings</div><div class="value">{_money(k['monthly'])}</div></div>
      <div class="kpi warning"><div class="label">Pending</div><div class="value">{k['pending']}</div></div>
      <div class="kpi success"><div class="label">Approved</div><div class="value">{k['approved']}</div></div>
    </div>
    <div class="section">
      <div class="card">
        <div class="card-head">
          <h2>All Findings</h2>
          <small>{len(findings)} record(s) · click Approve to mark approved &amp; ready to execute</small>
        </div>
        <div class="table-wrap">
          <table class="data">
            <thead><tr>
              <th>Finding ID</th><th>Date Detected</th><th>Source</th><th>Team / Owner</th>
              <th>Resource ID / Model</th><th>Description</th><th>Optimization Category</th>
              <th>Recommended Action</th><th class="num">Current Monthly Cost ($)</th>
              <th class="num">Est. Daily Savings ($)</th><th class="num">Est. Monthly Savings ($)</th>
              <th>Email Alert Sent</th><th>Approval Status</th><th>Execution Status</th><th class="actions">Action</th>
            </tr></thead>
            <tbody>{rows}</tbody>
          </table>
        </div>
      </div>
    </div>
    """
    return _render_page("Findings", content, active="findings")


@app.get("/run-agent", response_class=HTMLResponse)
def run_agent_page(status: str = None, count: int = 0):
    alerts = ""
    if status == "success":
        alerts = f'<div class="alert alert-success">Agent run complete — {count} finding(s) processed, Excel/Postgres updated, and email sent to Mailpit.</div>'
    elif status == "error":
        alerts = '<div class="alert alert-error">Agent run failed. Check the server log for details.</div>'
    content = f"""
    {alerts}
    <div class="run-hero">
      <h1>Run the Cost Tracking Agent</h1>
      <p>Execute a full analysis cycle: collect resource data, generate optimization findings,
         update the Excel/Postgres records, and email the daily report.</p>
      <form action="/run-agent" method="post" style="margin:0"><button class="btn btn-primary" type="submit" style="font-size:1rem;padding:14px 28px">Run Agent Now</button></form>
    </div>
    <div class="section cols-2">
      <div class="card">
        <div class="card-head"><h3>What happens when you run</h3></div>
        <div class="steps">
          <div class="step"><div class="stext"><strong>Collect data</strong><span>Load sample resources or live AWS (if enabled).</span></div></div>
          <div class="step"><div class="stext"><strong>Analyze with LLM</strong><span>Identify idle/underutilized resources and estimate savings.</span></div></div>
          <div class="step"><div class="stext"><strong>Persist results</strong><span>Update Excel and Postgres (approval/execution status).</span></div></div>
          <div class="step"><div class="stext"><strong>Send email</strong><span>Deliver the formatted daily report via Mailpit.</span></div></div>
        </div>
      </div>
      <div class="card">
        <div class="card-head"><h3>Latest status</h3></div>
        <p class="muted">Use the Findings page to review results and approve individual findings. Emails appear in Mailpit; charts are in Grafana.</p>
        <div class="row">
          <a class="btn btn-outline btn-sm" href="/findings">Go to Findings</a>
          <a class="btn btn-outline btn-sm" href="http://localhost:8025" target="_blank" rel="noopener">Mailpit</a>
          <a class="btn btn-outline btn-sm" href="http://localhost:3000" target="_blank" rel="noopener">Grafana</a>
        </div>
      </div>
    </div>
    """
    return _render_page("Run Agent", content, active="run")


@app.post("/run-agent")
def run_agent():
    try:
        result = graph.invoke({
            "raw_data": {},
            "findings": [],
            "summary_text": "",
        })
        count = len(result["findings"])
        return RedirectResponse(f"/run-agent?status=success&count={count}", status_code=303)
    except Exception as e:
        print(f"[ERROR] Run failed: {e}")
        return RedirectResponse("/run-agent?status=error", status_code=303)


@app.get("/approve/{finding_id}")
def approve_finding(finding_id: str, approver: str = "demo-user"):
    conn = psycopg2.connect(DATABASE_URL)
    cur = conn.cursor()
    cur.execute(
        "SELECT finding_id, description, category, current_monthly_cost, est_monthly_savings FROM findings WHERE finding_id = %s",
        (finding_id,),
    )
    row = cur.fetchone()
    if row is None:
        cur.close()
        conn.close()
        return RedirectResponse("/?error=not_found&fid=" + urllib.parse.quote(finding_id), status_code=303)
    fid, description, category, cost, savings = row
    cur.execute(
        "UPDATE findings SET approval_status = 'Approved', execution_status = 'Ready to Execute' WHERE finding_id = %s",
        (finding_id,),
    )
    cur.execute(
        "INSERT INTO approvals (finding_id, approver, action_taken, dry_run) VALUES (%s, %s, %s, %s)",
        (finding_id, approver, "Approved via GET /approve", DRY_RUN),
    )
    conn.commit()
    cur.close()
    conn.close()

    _update_excel_approval(finding_id)

    return RedirectResponse(f"/?approved={finding_id}", status_code=303)


def _update_excel_approval(finding_id: str) -> None:
    if not EXCEL_PATH.exists():
        return
    wb = openpyxl.load_workbook(str(EXCEL_PATH))
    ws = wb.active
    for row in range(2, ws.max_row + 1):
        if ws.cell(row=row, column=1).value == finding_id:
            ws.cell(row=row, column=13, value="Approved")
            ws.cell(row=row, column=14, value="Ready to Execute")
            break
    wb.save(str(EXCEL_PATH))


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("APP_PORT", "8000")))
