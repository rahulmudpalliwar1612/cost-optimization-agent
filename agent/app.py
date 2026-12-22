import os
import json
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from datetime import date, datetime
from typing import TypedDict, List, Optional
from pathlib import Path

import psycopg2
import openpyxl
from openpyxl.styles import Font, Alignment
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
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
    html_rows = ""
    for f in findings:
        approve_link = f"{APPROVAL_BASE_URL}/approve/{f['finding_id']}"
        html_rows += f"""
        <tr>
            <td>{f['finding_id']}</td><td>{f['date_detected']}</td><td>{f['source']}</td>
            <td>{f['team_owner']}</td><td>{f['resource_id_model']}</td><td>{f['description']}</td>
            <td>{f['category']}</td><td>{f['recommended_action']}</td>
            <td>${f['current_monthly_cost']:.2f}</td><td>${f['est_daily_savings']:.2f}</td>
            <td>${f['est_monthly_savings']:.2f}</td><td>{f['email_alert_sent']}</td>
            <td>{f['approval_status']}</td><td>{f['execution_status']}</td>
            <td><a href="{approve_link}">Approve</a></td>
        </tr>
        """

    total_cost = sum(f["current_monthly_cost"] for f in findings)
    total_daily = sum(f["est_daily_savings"] for f in findings)
    total_monthly = sum(f["est_monthly_savings"] for f in findings)

    html = f"""
    <html><body>
    <h2>Cost Tracking Agent — Daily Findings</h2>
    <p>{summary_text}</p>
    <table border="1" cellpadding="5">
    <tr>
        {''.join(f'<th>{c}</th>' for c in COLUMNS)}<th>Action</th>
    </tr>
    {html_rows}
    <tr>
        <td><b>TOTAL</b></td><td colspan="7"></td>
        <td><b>${total_cost:.2f}</b></td><td><b>${total_daily:.2f}</b></td>
        <td><b>${total_monthly:.2f}</b></td><td colspan="3"></td>
    </tr>
    </table>
    <p>Approve findings via the links above or at {APPROVAL_BASE_URL}</p>
    </body></html>
    """

    msg = MIMEMultipart("alternative")
    msg["Subject"] = "Cost Tracking Agent — Daily Findings"
    msg["From"] = SMTP_USER or "cost-agent@localhost"
    msg["To"] = "team@localhost"
    msg.attach(MIMEText(html, "html"))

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


@app.get("/", response_class=HTMLResponse)
def home():
    return """
    <html><body>
    <h2>Cost Tracking Agent</h2>
    <p><a href="/run-agent" method="post">Run Agent</a></p>
    <form action="/run-agent" method="post"><button type="submit">Run Agent</button></form>
    <p>Mailpit: <a href="http://localhost:8025">http://localhost:8025</a></p>
    <p>Grafana: <a href="http://localhost:3000">http://localhost:3000</a></p>
    </body></html>
    """


@app.post("/run-agent")
def run_agent():
    result = graph.invoke({
        "raw_data": {},
        "findings": [],
        "summary_text": "",
    })
    return {
        "status": "ok",
        "findings_count": len(result["findings"]),
        "summary": result["summary_text"],
    }


@app.get("/approve/{finding_id}")
def approve_finding(finding_id: str, approver: str = "demo-user"):
    conn = psycopg2.connect(DATABASE_URL)
    cur = conn.cursor()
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

    return RedirectResponse(url="/", status_code=303)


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
