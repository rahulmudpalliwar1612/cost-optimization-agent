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
from openpyxl.styles import Font, Alignment, Side, Border, PatternFill
from openpyxl.chart import BarChart, Reference, LineChart
from fastapi import FastAPI, Request, Form, Depends, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from langgraph.graph import StateGraph, END
from langchain_ollama import ChatOllama
from dotenv import load_dotenv
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
import secrets

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent
SAMPLE_JSON_PATH = BASE_DIR / "data" / "sample_resources.json"
EXCEL_PATH = BASE_DIR / os.getenv("EXCEL_PATH", "Cost_Tracking_Agent_PlanA_Report.xlsx")

SMTP_HOST = os.getenv("SMTP_HOST", "localhost")
SMTP_PORT = int(os.getenv("SMTP_PORT", "1025"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASS = os.getenv("SMTP_PASS", "")
GMAIL_SMTP_HOST = os.getenv("GMAIL_SMTP_HOST", "smtp.gmail.com")
GMAIL_SMTP_PORT = int(os.getenv("GMAIL_SMTP_PORT", "587"))
GMAIL_SMTP_USER = os.getenv("GMAIL_SMTP_USER", "")
GMAIL_SMTP_PASS = os.getenv("GMAIL_SMTP_PASS", "")
APPROVAL_BASE_URL = os.getenv("APPROVAL_BASE_URL", "http://localhost:8000")
OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3.2")
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://cta:cta_password@localhost:5433/cta_db")
USE_LIVE_AWS = os.getenv("USE_LIVE_AWS", "false").lower() == "true"
INCLUDE_LITELLM_ROW = os.getenv("INCLUDE_LITELLM_ROW", "false").lower() == "true"
DRY_RUN = os.getenv("DRY_RUN", "true").lower() == "true"

# Scheduling interval: daily | weekly | biweekly | monthly
REPORT_INTERVAL = os.getenv("REPORT_INTERVAL", "daily").lower()

# Confidential dashboard credentials (top-level cost owners only)
CONFIDENTIAL_USER = os.getenv("CONFIDENTIAL_USER", "costowner")
CONFIDENTIAL_PASS = os.getenv("CONFIDENTIAL_PASS", "CostOwner@2026")

# Separate cost-savings Excel for top-level cost owners
SAVINGS_EXCEL_PATH = BASE_DIR / os.getenv("SAVINGS_EXCEL_PATH", "Cost_Tracking_Savings_Report.xlsx")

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
    findings = []

    # Always load mock/dummy data (tagged Mock)
    with open(SAMPLE_JSON_PATH) as f:
        data = json.load(f)
    mock = data.get("findings", [])
    if not INCLUDE_LITELLM_ROW:
        mock = [x for x in mock if x.get("source") != "LiteLLM"]
    for x in mock:
        x["data_source"] = "Mock"

    # Optionally / additionally collect live AWS (tagged AWS Live)
    if USE_LIVE_AWS:
        try:
            live = _collect_live_aws()
            for x in live:
                x["data_source"] = "AWS Live"
            findings = mock + live
        except Exception as e:
            print(f"[WARN] Live AWS collection failed, using mock only: {e}")
            findings = mock
    else:
        findings = mock

    today = date.today().isoformat()
    normalized = []
    for f in findings:
        fid = f.get("finding_id") or f"CTA-{len(normalized)+1:03d}"
        normalized.append({
            "finding_id": fid,
            "date_detected": today,
            "source": f.get("source", "AWS"),
            "data_source": f.get("data_source", "Mock"),
            "region": f.get("region", ""),
            "team_owner": f.get("team_owner", "Platform"),
            "resource_id_model": f.get("resource_id_model", ""),
            "description": f.get("description", ""),
            "category": f.get("category", ""),
            "recommended_action": f.get("recommended_action", ""),
            "current_monthly_cost": float(f.get("current_monthly_cost", 0.0)),
            "est_daily_savings": float(f.get("est_daily_savings", 0.0)),
            "est_monthly_savings": float(f.get("est_monthly_savings", 0.0)),
            "remark": f.get("remark", ""),
            "email_alert_sent": "No",
            "approval_status": "Pending Approval",
            "execution_status": "Not Started",
        })

    return {"raw_data": state.get("raw_data", {}), "findings": normalized, "summary_text": state.get("summary_text", "")}


def _collect_live_aws() -> List[dict]:
    import boto3
    default_region = os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION")
    if not default_region:
        try:
            default_region = boto3.Session().region_name  # honor ~/.aws/config region
        except Exception:
            default_region = None

    # Discover all enabled regions; fall back to the configured/default region
    regions = []
    try:
        discover_kwargs = {"region_name": default_region} if default_region else {}
        ec2_meta = boto3.client("ec2", **discover_kwargs)
        regions = [r["RegionName"] for r in ec2_meta.describe_regions(AllRegions=False)["Regions"]]
    except Exception as e:
        print(f"[WARN] Region discovery failed: {e}")
    if not regions:
        regions = [default_region] if default_region else ["us-east-1"]

    findings = []
    seq = 0

    def add(region_name, **kw):
        nonlocal seq
        seq += 1
        findings.append({
            "finding_id": f"AWS-{seq:03d}",
            "source": "AWS",
            "region": region_name,
            "team_owner": kw.pop("team_owner", "Platform"),
            "resource_id_model": kw.pop("resource_id_model", ""),
            "description": kw.pop("description", ""),
            "category": kw.pop("category", "Cost Opportunity"),
            "recommended_action": kw.pop("recommended_action", "review"),
            "current_monthly_cost": float(kw.pop("current_monthly_cost", 0.0)),
            "est_daily_savings": float(kw.pop("est_daily_savings", 0.0)),
            "est_monthly_savings": float(kw.pop("est_monthly_savings", 0.0)),
            **kw,
        })

    for region_name in regions:
        try:
            ec2 = boto3.client("ec2", region_name=region_name)
            cloudwatch = boto3.client("cloudwatch", region_name=region_name)
            rds = boto3.client("rds", region_name=region_name)
        except Exception as e:
            print(f"[WARN] Cannot init clients for {region_name}: {e}")
            continue

        # EC2: running idle + stopped (EBS storage cost)
        try:
            instances = ec2.describe_instances()
            for reservation in instances.get("Reservations", []):
                for inst in reservation.get("Instances", []):
                    inst_id = inst["InstanceId"]
                    state = inst.get("State", {}).get("Name", "unknown")
                    instance_type = inst.get("InstanceType", "unknown")
                    cpu_avg = _get_cloudwatch_cpu(cloudwatch, inst_id) if state == "running" else None
                    if state == "stopped":
                        vol_cost = 0.0
                        try:
                            vols = ec2.describe_volumes(Filters=[{"Name": "attachment.instance-id", "Values": [inst_id]}])
                            for v in vols.get("Volumes", []):
                                size_gb = float(v.get("Size", 0))
                                cost_per_gb = 0.08 if v.get("VolumeType") == "gp3" else 0.10
                                vol_cost += size_gb * cost_per_gb
                        except Exception:
                            vol_cost = _estimate_ebs_cost(inst)
                        if vol_cost > 0:
                            add(region_name,
                                team_owner="Platform",
                                resource_id_model=inst_id,
                                description=f"[{region_name}] EC2 STOPPED ({instance_type}); attached EBS still incurring storage cost (~{vol_cost:.2f}/mo)",
                                category="Stopped Resource / Storage Cost",
                                recommended_action="review+terminate",
                                current_monthly_cost=round(vol_cost, 2),
                                est_daily_savings=round(vol_cost / 30, 2),
                                est_monthly_savings=round(vol_cost, 2))
                    elif state == "running" and cpu_avg is not None and cpu_avg < 5.0:
                        add(region_name,
                            team_owner="Platform",
                            resource_id_model=inst_id,
                            description=f"[{region_name}] EC2 idle: avg CPU {cpu_avg:.1f}% over 7 days ({instance_type})",
                            category="Idle Resource",
                            recommended_action="stop/terminate",
                            current_monthly_cost=_estimate_instance_cost(instance_type),
                            est_daily_savings=round(_estimate_instance_cost(instance_type) / 30, 2),
                            est_monthly_savings=_estimate_instance_cost(instance_type))
        except Exception as e:
            print(f"[WARN] EC2 describe failed {region_name}: {e}")

        # EBS volumes: available (unattached) = savings
        try:
            volumes = ec2.describe_volumes()
            for vol in volumes.get("Volumes", []):
                vol_id = vol["VolumeId"]
                vol_state = vol.get("State", "unknown")
                size_gb = float(vol.get("Size", 0))
                cost_per_gb = 0.08 if vol.get("VolumeType") == "gp3" else 0.10
                monthly = round(size_gb * cost_per_gb, 2)
                if vol_state == "available":
                    add(region_name,
                        team_owner="Backend",
                        resource_id_model=vol_id,
                        description=f"[{region_name}] EBS volume {vol_id} UNATTACHED ({size_gb:.0f}GB {vol.get('VolumeType','')})",
                        category="Unattached Storage",
                        recommended_action="snapshot+delete",
                        current_monthly_cost=monthly,
                        est_daily_savings=round(monthly / 30, 2),
                        est_monthly_savings=monthly)
        except Exception as e:
            print(f"[WARN] EBS describe failed {region_name}: {e}")

        # RDS: underutilized or stopped
        try:
            dbs = rds.describe_db_instances()
            for db in dbs.get("DBInstances", []):
                db_id = db["DBInstanceIdentifier"]
                db_state = db.get("DBInstanceStatus", "unknown")
                engine = db.get("Engine", "unknown")
                conn_avg = _get_cloudwatch_connections(cloudwatch, db_id) if db_state == "available" else None
                if db_state == "stopped":
                    add(region_name,
                        team_owner="Data",
                        resource_id_model=db_id,
                        description=f"[{region_name}] RDS STOPPED ({engine}); storage still incurring cost",
                        category="Stopped Resource / Storage Cost",
                        recommended_action="review+delete",
                        current_monthly_cost=_estimate_rds_storage_cost(db),
                        est_daily_savings=round(_estimate_rds_storage_cost(db) / 30, 2),
                        est_monthly_savings=_estimate_rds_storage_cost(db))
                elif conn_avg is not None and conn_avg < 10.0:
                    add(region_name,
                        team_owner="Data",
                        resource_id_model=db_id,
                        description=f"[{region_name}] RDS underutilized: connections {conn_avg:.1f} over 7 days ({engine})",
                        category="Underutilized Resource",
                        recommended_action="downsize",
                        current_monthly_cost=_estimate_rds_cost(db),
                        est_daily_savings=round(_estimate_rds_cost(db) / 30, 2),
                        est_monthly_savings=_estimate_rds_cost(db))
        except Exception as e:
            print(f"[WARN] RDS describe failed {region_name}: {e}")

    # S3 is global (single pass, region = "global")
    try:
        s3 = boto3.client("s3")
        findings.extend(_collect_s3_findings(s3, add, region="global"))
    except Exception as e:
        print(f"[WARN] S3 collection failed: {e}")

    return findings


def _collect_s3_findings(s3, add, region: str = "global") -> List[dict]:
    findings = []
    try:
        buckets = s3.list_buckets().get("Buckets", [])
    except Exception:
        return findings
    for b in buckets:
        name = b["Name"]
        try:
            ml = s3.list_multipart_uploads(Bucket=name)
            uploads = ml.get("Uploads", [])
            if uploads:
                est = round(len(uploads) * 0.50, 2)
                add(region,
                    team_owner="Storage",
                    resource_id_model=name,
                    description=f"S3 bucket '{name}' has {len(uploads)} incomplete multipart upload(s) incurring storage cost",
                    category="S3 Incomplete Uploads",
                    recommended_action="abort+cleanup",
                    current_monthly_cost=est,
                    est_daily_savings=round(est / 30, 2),
                    est_monthly_savings=est)
        except Exception:
            pass
        try:
            objs = s3.list_objects_v2(Bucket=name, MaxKeys=1)
            if "Contents" not in objs:
                add(region,
                    team_owner="Storage",
                    resource_id_model=name,
                    description=f"S3 bucket '{name}' is empty (no objects) — candidate for deletion",
                    category="S3 Empty Bucket",
                    recommended_action="delete",
                    current_monthly_cost=0.0,
                    est_daily_savings=0.0,
                    est_monthly_savings=0.0)
        except Exception:
            pass
    return findings


def _estimate_instance_cost(instance_type: str) -> float:
    """Rough on-demand monthly cost estimate for common EC2 types (USD)."""
    table = {
        "t3.micro": 7.50, "t3.small": 15.00, "t3.medium": 30.00, "t3.large": 60.00,
        "t2.micro": 5.00, "m5.large": 70.00, "m5.xlarge": 140.00, "m6i.large": 70.00,
        "c5.large": 45.00, "c5.xlarge": 90.00, "r5.large": 120.00, "r5.xlarge": 240.00,
    }
    return table.get(instance_type, 50.00)


def _estimate_ebs_cost(inst: dict) -> float:
    """Estimate attached EBS storage monthly cost for a stopped/instance."""
    total = 0.0
    try:
        for blk in inst.get("BlockDeviceMappings", []):
            vp = blk.get("Ebs", {})
            size_gb = float(vp.get("VolumeSize", 0))
            total += size_gb * 0.08
    except Exception:
        pass
    return round(total, 2)


def _estimate_rds_cost(db: dict) -> float:
    """Rough RDS monthly cost estimate (instance + storage) in USD."""
    class_map = {"db.t3.micro": 15.00, "db.t3.small": 30.00, "db.t3.medium": 60.00,
                 "db.m5.large": 120.00, "db.r5.large": 240.00, "db.m5.xlarge": 240.00}
    itype = db.get("InstanceClass", "db.t3.micro")
    base = class_map.get(itype, 100.00)
    storage_gb = float(db.get("AllocatedStorage", 20))
    storage_cost = storage_gb * 0.115
    return round(base + storage_cost, 2)


def _estimate_rds_storage_cost(db: dict) -> float:
    """RDS storage-only monthly cost (for stopped instances)."""
    return round(float(db.get("AllocatedStorage", 20)) * 0.115, 2)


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

    # Update separate cost-savings Excel for top-level cost owners
    _update_savings_excel()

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
            region VARCHAR(50) DEFAULT '',
            created_at TIMESTAMP DEFAULT NOW()
        )
    """)
    # Migration: add new columns for existing databases
    cur.execute("ALTER TABLE findings ADD COLUMN IF NOT EXISTS data_source VARCHAR(20) DEFAULT 'Mock'")
    cur.execute("ALTER TABLE findings ADD COLUMN IF NOT EXISTS remark TEXT")
    cur.execute("ALTER TABLE findings ADD COLUMN IF NOT EXISTS region VARCHAR(50) DEFAULT ''")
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
                est_monthly_savings, email_alert_sent, approval_status, execution_status,
                data_source, remark, region)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
                data_source = EXCLUDED.data_source,
                region = EXCLUDED.region,
                created_at = NOW()
        """, (
            f["finding_id"], f["date_detected"], f["source"], f["team_owner"],
            f["resource_id_model"], f["description"], f["category"], f["recommended_action"],
            f["current_monthly_cost"], f["est_daily_savings"], f["est_monthly_savings"],
            f["email_alert_sent"], f["approval_status"], f["execution_status"],
            f.get("data_source", "Mock"), f.get("remark", ""), f.get("region", ""),
        ))
    conn.commit()
    cur.close()
    conn.close()


def _send_email(findings: List[dict], summary_text: str) -> None:
    # Build crisp professional summary from findings (consistent, not LLM-variant)
    total_cost = sum(f["current_monthly_cost"] for f in findings)
    total_monthly = sum(f["est_monthly_savings"] for f in findings)

    summary_html = f"""
    <div style="background:#f8fafc;border-left:4px solid #4f46e5;padding:14px 18px;border-radius:8px;margin-bottom:18px;">
      <p style="margin:0 0 6px 0;"><strong>Executive Summary</strong></p>
      <p style="margin:0;">Cost optimization scan flagged <b>{len(findings)} resource(s)</b> with an estimated
      monthly savings of <b style="color:#047857;font-size:1.05em;">{_money(total_monthly)}</b>. Flagged resources are
      idle, unattached, or underutilized.</p>
    </div>

    <p style="margin:10px 0 6px 0;"><strong>Please take a look on cost saving findings below and take action to approve or review each resource.</strong></p>
    <p style="margin:10px 0 6px 0;"><strong>Recommended actions:</strong>
      <span style="color:#334155;">{', '.join(sorted(set(f['recommended_action'] for f in findings)))}.</span></p>
    """

    # Limited columns for mail body table (crisp summary, not full sheet)
    MAIL_COLUMNS = [
        "Finding ID", "Resource", "Recommended Action", "Est. Monthly Savings ($)", "Approval Status", "Action",
    ]

    html_rows = ""
    for i, f in enumerate(findings):
        approve_link = f"{APPROVAL_BASE_URL}/approve/{f['finding_id']}"
        bg = "#ffffff" if i % 2 == 0 else "#f8fafc"
        html_rows += f"""
        <tr style="background:{bg};">
            <td style="padding:9px 8px;border-bottom:1px solid #e2e8f0;">{f['finding_id']}</td>
            <td style="padding:9px 8px;border-bottom:1px solid #e2e8f0;font-family:Consolas,monospace;font-size:11px;">{f['resource_id_model']}</td>
            <td style="padding:9px 8px;border-bottom:1px solid #e2e8f0;">{f['recommended_action']}</td>
            <td style="padding:9px 8px;border-bottom:1px solid #e2e8f0;text-align:right;font-weight:bold;color:#047857;">${f['est_monthly_savings']:,.2f}</td>
            <td style="padding:9px 8px;border-bottom:1px solid #e2e8f0;">{_approval_badge(f['approval_status'])}</td>
            <td style="padding:9px 8px;border-bottom:1px solid #e2e8f0;"><a href="{approve_link}" style="color:#4f46e5;font-weight:600;text-decoration:none;">Approve</a></td>
        </tr>
        """

    total_monthly_str = _money(total_monthly)

    # Build findings block with collapsible toggle when more than 10 findings
    if len(findings) > 10:
        findings_block = f"""
        <details style="margin-top:20px;border:1px solid #e2e8f0;border-radius:8px;overflow:hidden;">
          <summary style="background:#f1f5f9;padding:12px 16px;font-weight:700;cursor:pointer;list-style:none;
              display:flex;justify-content:space-between;align-items:center;">
            <span>📋 View {len(findings)} Finding(s) — click to expand</span>
            <span style="font-size:.85rem;color:#64748b;">toggle list</span>
          </summary>
          <div style="padding:0 16px 16px 16px;">
            <table style="border-collapse:collapse;width:100%;font-size:12px;border:1px solid #e2e8f0;border-radius:8px;overflow:hidden;">
              <thead>
                <tr style="background:#1f2937;color:#fff;">
                  {''.join(f'<th style="text-align:left;padding:10px 8px;font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.05em;">{c}</th>' for c in MAIL_COLUMNS)}
                </tr>
              </thead>
              <tbody>
                {html_rows}
                <tr style="background:#eef2ff;">
                  <td colspan="3" style="padding:10px 8px;border-top:2px solid #4f46e5;"><strong>TOTAL</strong></td>
                  <td style="padding:10px 8px;border-top:2px solid #4f46e5;font-weight:bold;color:#047857;">{total_monthly_str}</td>
                  <td colspan="2" style="padding:10px 8px;border-top:2px solid #4f46e5;"></td>
                </tr>
              </tbody>
            </table>
          </div>
        </details>
        """
    else:
        findings_block = f"""
        <div style="margin-top:20px;">
          <table style="border-collapse:collapse;width:100%;font-size:12px;border:1px solid #e2e8f0;border-radius:8px;overflow:hidden;">
            <thead>
              <tr style="background:#1f2937;color:#fff;">
                {''.join(f'<th style="text-align:left;padding:10px 8px;font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.05em;">{c}</th>' for c in MAIL_COLUMNS)}
              </tr>
            </thead>
            <tbody>
              {html_rows}
              <tr style="background:#eef2ff;">
                <td colspan="3" style="padding:10px 8px;border-top:2px solid #4f46e5;"><strong>TOTAL</strong></td>
                <td style="padding:10px 8px;border-top:2px solid #4f46e5;font-weight:bold;color:#047857;">{total_monthly_str}</td>
                <td colspan="2" style="padding:10px 8px;border-top:2px solid #4f46e5;"></td>
              </tr>
            </tbody>
          </table>
        </div>
        """

    html = f"""
    <html><body style="font-family:'Segoe UI',Arial,sans-serif;margin:0;padding:0;background:#f1f5f9;color:#1e293b;line-height:1.6;">
    <div style="max-width:720px;margin:24px auto;background:#ffffff;border-radius:12px;overflow:hidden;box-shadow:0 8px 24px rgba(15,23,42,.08);">
      <div style="background:linear-gradient(135deg,#0f172a 0%,#312e81 100%);color:#fff;padding:24px 28px;">
        <div style="font-size:12px;letter-spacing:.12em;text-transform:uppercase;color:#cbd5e1;margin-bottom:4px;">Cost Tracking Agent</div>
        <h2 style="margin:0;font-size:20px;font-weight:700;">Daily Cost Optimization Report</h2>
        <p style="margin:6px 0 0 0;font-size:12px;color:#cbd5e1;">Generated {date.today().isoformat()} &nbsp;|&nbsp; {len(findings)} finding(s) &nbsp;|&nbsp; AWS cost review</p>
      </div>

      <div style="padding:24px 28px;">
        {summary_html}
        {findings_block}
        <p style="font-size:11px;color:#64748b;margin-top:22px;line-height:1.6;">
          Cost Tracking Agent — Automated report. Findings await your approval via the links above.
          Full details are in the attached Excel sheet.
        </p>
      </div>

      <div style="background:#f8fafc;padding:14px 28px;border-top:1px solid #e2e8f0;font-size:11px;color:#94a3b8;text-align:center;">
        Cost Tracking Agent &nbsp;|&nbsp; Cost Optimization Team &nbsp;|&nbsp; Confidential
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

    def _smtp_send(host, port, user, pw, label):
        try:
            with smtplib.SMTP(host, port) as server:
                server.starttls() if port in (587, 465) else None
                if user and pw:
                    server.login(user, pw)
                server.send_message(msg)
            print(f"[INFO] Email sent via {label} ({host}:{port})")
        except Exception as e:
            print(f"[WARN] Email send via {label} failed: {e}")

    _smtp_send(SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS, "Mailpit")
    if GMAIL_SMTP_USER and GMAIL_SMTP_PASS:
        _smtp_send(GMAIL_SMTP_HOST, GMAIL_SMTP_PORT, GMAIL_SMTP_USER, GMAIL_SMTP_PASS, "Gmail")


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

# ---------- Background scheduler for recurring reports ----------
security = HTTPBasic()
scheduler = BackgroundScheduler()


def _cron_for_interval(interval: str) -> CronTrigger:
    interval = (interval or "daily").lower()
    if interval == "weekly":
        return CronTrigger(day_of_week="mon", hour=9, minute=0)
    if interval == "biweekly":
        return CronTrigger(day="1,15", hour=9, minute=0)
    if interval == "monthly":
        return CronTrigger(day=1, hour=9, minute=0)
    return CronTrigger(hour=9, minute=0)  # daily


def _scheduled_run():
    try:
        result = graph.invoke({
            "raw_data": {},
            "findings": [],
            "summary_text": "",
        })
        print(f"[SCHEDULER] Auto-run complete — {len(result.get('findings', []))} findings")
    except Exception as e:
        print(f"[SCHEDULER] Auto-run failed: {e}")


scheduler.add_job(_scheduled_run, _cron_for_interval(REPORT_INTERVAL), id="report_run", replace_existing=True)
scheduler.start()


@app.on_event("startup")
def _startup_migrate():
    """Ensure findings table schema is up to date before serving requests."""
    try:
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
                region VARCHAR(50) DEFAULT '',
                created_at TIMESTAMP DEFAULT NOW()
            )
        """)
        cur.execute("ALTER TABLE findings ADD COLUMN IF NOT EXISTS data_source VARCHAR(20) DEFAULT 'Mock'")
        cur.execute("ALTER TABLE findings ADD COLUMN IF NOT EXISTS remark TEXT")
        cur.execute("ALTER TABLE findings ADD COLUMN IF NOT EXISTS region VARCHAR(50) DEFAULT ''")
        # Confidential savings tracking table (approved/acted findings)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS approved_savings (
                id SERIAL PRIMARY KEY,
                finding_id VARCHAR(50),
                resource_id_model VARCHAR(200),
                category VARCHAR(100),
                recommended_action VARCHAR(100),
                current_monthly_cost NUMERIC,
                est_monthly_savings NUMERIC,
                actual_monthly_savings NUMERIC DEFAULT 0,
                approved_by VARCHAR(100),
                approved_at TIMESTAMP DEFAULT NOW(),
                action_taken VARCHAR(200),
                status VARCHAR(50) DEFAULT 'Pending Execution',
                created_at TIMESTAMP DEFAULT NOW()
            )
        """)
        cur.execute("ALTER TABLE approved_savings ADD CONSTRAINT IF NOT EXISTS uq_approved_finding UNIQUE (finding_id)")
        conn.commit()
        cur.close()
        conn.close()
    except Exception as e:
        print(f"[WARN] Startup migration failed: {e}")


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


_ALLOWED_SORT_COLS = {
    "finding_id", "date_detected", "source", "team_owner", "resource_id_model",
    "category", "recommended_action", "current_monthly_cost", "est_daily_savings",
    "est_monthly_savings", "email_alert_sent", "approval_status", "execution_status",
    "region",
}


def _fetch_findings(limit=None, offset=None, data_source=None, sort=None, order="asc"):
    sort_col = sort if sort in _ALLOWED_SORT_COLS else "finding_id"
    sort_dir = "DESC" if str(order).lower() == "desc" else "ASC"
    sql = ("SELECT finding_id, date_detected, source, team_owner, resource_id_model, description, "
           "category, recommended_action, current_monthly_cost, est_daily_savings, est_monthly_savings, "
           "email_alert_sent, approval_status, execution_status, data_source, remark, region FROM findings WHERE 1=1")
    params = []
    if data_source:
        sql += " AND data_source = %s"
        params.append(data_source)
    sql += f" ORDER BY {sort_col} {sort_dir}"
    if limit is not None:
        sql += f" LIMIT {int(limit)}"
    if offset is not None:
        sql += f" OFFSET {int(offset)}"
    conn = psycopg2.connect(DATABASE_URL)
    try:
        cur = conn.cursor()
        if params:
            cur.execute(sql, params)
        else:
            cur.execute(sql)
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        cur.close()
        return rows
    finally:
        conn.close()


def _fetch_source_counts():
    conn = psycopg2.connect(DATABASE_URL)
    try:
        cur = conn.cursor()
        cur.execute("SELECT data_source, COUNT(*), COALESCE(SUM(est_monthly_savings),0) FROM findings GROUP BY data_source")
        rows = cur.fetchall()
        cur.close()
        return {src: {"count": int(c), "monthly": float(m)} for src, c, m in rows}
    finally:
        conn.close()


def _finding_row(f, full=False):
    fid = f["finding_id"]
    if f["approval_status"] == "Approved":
        action = '<span class="badge success">Approved</span>'
    else:
        action = f'<a class="btn btn-outline btn-sm" href="/approve/{fid}">Approve</a>'
    src_badge = _badge(f.get("data_source", "Mock"), "info" if f.get("data_source") == "AWS Live" else "neutral")
    remark = f.get("remark") or ""
    if full:
        return (
            f'<tr><td class="mono">{fid}</td><td>{f["date_detected"]}</td>'
            f'<td>{f["source"]} {src_badge}</td>'
            f'<td>{f["team_owner"]}</td><td>{f.get("region") or "-"}</td>'
            f'<td class="mono">{f["resource_id_model"]}</td>'
            f'<td>{f["description"]}</td><td>{f["category"]}</td><td>{f["recommended_action"]}</td>'
            f'<td class="num">{_money(f["current_monthly_cost"])}</td>'
            f'<td class="num">{_money(f["est_daily_savings"])}</td>'
            f'<td class="num">{_money(f["est_monthly_savings"])}</td>'
            f'<td>{f["email_alert_sent"]}</td>'
            f'<td>{_approval_badge(f["approval_status"])}</td>'
            f'<td>{_execution_badge(f["execution_status"])}</td>'
            f'<td class="remark-cell"><form method="post" action="/update_remark/{fid}" class="remark-form">'
            f'<input type="hidden" name="data_source" value="{f.get("data_source","Mock")}" />'
            f'<input type="text" name="remark" value="{remark}" placeholder="Add remark…" />'
            f'<button class="btn btn-primary btn-sm" type="submit">Save</button></form></td>'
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


def _render_page(title, content, active="home"):
    nav = [("home", "Dashboard", "/", "🏠"), ("findings", "Findings", "/findings", "📋"), ("run", "Run Agent", "/run-agent", "▶️")]
    nav_html = "".join(
        f'<a href="{href}" class="{"active" if active == key else ""}"><span class="side-icon">{icon}</span>{label}</a>'
        for key, label, href, icon in nav
    )
    external_html = (
        '<a href="http://127.0.0.1:3000/d/cta-final/cost-tracking-agent-e28094-overview?from=now-30d&to=now&timezone=browser&refresh=5s" target="_blank" rel="noopener"><span class="side-icon">📊</span>Grafana</a>'
        '<a href="http://localhost:8025" target="_blank" rel="noopener"><span class="side-icon">✉️</span>Mail</a>'
        '<a href="/download-excel"><span class="side-icon">📄</span>Excel report</a>'
        '<a href="/confidential/login" style="border-color:rgba(239,68,68,.35);"><span class="side-icon" style="color:#ef4444;">🔐</span>Confidential</a>'
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{title} · Cost Tracking Agent</title>
<link rel="stylesheet" href="/static/style.css">
</head>
<body>
<div class="app-shell">
  <aside class="sidebar">
    <div class="side-brand"><span class="logo">$</span> Cost Tracking Agent</div>
    <nav class="side-nav">{nav_html}</nav>
    <div class="side-external">
      <div class="side-label">External</div>
      {external_html}
    </div>
  </aside>
  <div class="app-main">
    <header class="topbar">
      <div class="topbar-title">{title}</div>
    </header>
    <main class="container">
{content}
    </main>
  </div>
</div>
</body>
</html>"""


def _esc(s) -> str:
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def _cost_vs_savings_chart(findings: List[dict]) -> str:
    """Grouped bar chart: current monthly cost vs estimated monthly savings, by category."""
    agg: dict = {}
    for f in findings:
        c = f.get("category") or "Other"
        a = agg.setdefault(c, {"cost": 0.0, "savings": 0.0})
        a["cost"] += float(f.get("current_monthly_cost") or 0)
        a["savings"] += float(f.get("est_monthly_savings") or 0)
    if not agg:
        return '<p class="muted">No data to chart yet. Run the agent to generate findings.</p>'
    cats = sorted(agg.items(), key=lambda kv: kv[1]["cost"], reverse=True)[:8]
    max_cost = max((v["cost"] for _, v in cats), default=1) or 1
    max_sav = max((v["savings"] for _, v in cats), default=1) or 1
    bars = ""
    for cat, v in cats:
        cw = max(2, min(100, (v["cost"] / max_cost) * 100))
        sw = max(2, min(100, (v["savings"] / max_sav) * 100))
        tip = f"{cat}: cost {_money(v['cost'])}, est. savings {_money(v['savings'])}"
        bars += (
            f'<a class="bar-group" href="/findings" title="{_esc(tip)}">'
            f'<div class="bar-col"><div class="bar cost" style="height:{cw}%"></div>'
            f'<div class="bar save" style="height:{sw}%"></div></div>'
            f'<div class="bar-label">{_esc(cat)[:22]}</div></a>'
        )
    return (
        '<div class="chart">'
        '<div class="chart-legend">'
        '<span><span class="swatch cost"></span>Current Monthly Cost</span>'
        '<span><span class="swatch save"></span>Est. Monthly Savings</span>'
        '</div>'
        f'<div class="chart-bars">{bars}</div>'
        '</div>'
    )


def _category_breakdown_chart(findings: List[dict]) -> str:
    agg: dict = {}
    for f in findings:
        c = f.get("category") or "Other"
        agg[c] = agg.get(c, 0) + float(f.get("est_monthly_savings") or 0)
    if not agg:
        return '<p class="muted">No data to chart yet. Run the agent to generate findings.</p>'
    items = sorted(agg.items(), key=lambda kv: kv[1], reverse=True)[:7]
    maxv = max((v for _, v in items), default=1) or 1
    rows = ""
    for cat, v in items:
        w = max(2, min(100, (v / maxv) * 100))
        rows += (
            f'<div class="hbar-row">'
            f'<div class="hbar-label" title="{_esc(cat)}">{_esc(cat)}</div>'
            f'<div class="hbar-track"><div class="hbar-fill" style="width:{w}%"></div></div>'
            f'<div class="hbar-val">{_money(v)}</div></div>'
        )
    return f'<div class="hbar-list">{rows}</div>'


@app.get("/download-excel")
def download_excel():
    if not EXCEL_PATH.exists():
        findings = _fetch_findings()
        if findings:
            _write_excel(findings)
    if not EXCEL_PATH.exists():
        return RedirectResponse("/run-agent?status=error", status_code=303)
    return FileResponse(str(EXCEL_PATH), media_type=
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=f"Cost_Tracking_Findings_{date.today().isoformat()}.xlsx")


@app.get("/download-savings-excel")
def download_savings_excel():
    if not SAVINGS_EXCEL_PATH.exists():
        _update_savings_excel()
    if not SAVINGS_EXCEL_PATH.exists():
        return RedirectResponse("/confidential/dashboard", status_code=303)
    return FileResponse(str(SAVINGS_EXCEL_PATH), media_type=
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=f"Cost_Tracking_Savings_{date.today().isoformat()}.xlsx")


@app.get("/", response_class=HTMLResponse)
def home(approved: str = None, error: str = None, fid: str = None):
    k = _fetch_kpis()
    recent = _fetch_findings(limit=8)
    src_counts = _fetch_source_counts()
    all_rows = _fetch_findings()
    rows = "".join(_finding_row(f, full=False) for f in recent) if recent else (
        '<tr><td colspan="8" class="empty">No findings yet. Run the agent to generate findings.</td></tr>'
    )
    chart = _cost_vs_savings_chart(all_rows)
    mock_n = src_counts.get("Mock", {}).get("count", 0)
    aws_n = src_counts.get("AWS Live", {}).get("count", 0)

    alert = ""
    if approved:
        alert = f'<div class="alert alert-success">Finding <b>{approved}</b> approved — marked as Approved and Ready to Execute.</div>'
    if error == "not_found":
        alert = f'<div class="alert alert-error">Finding <b>{fid}</b> not found.</div>'

    content = f"""
    {alert}
    <section class="hero">
      <h1>Cost Tracking Agent</h1>
      <p>Automated AWS cost-optimization monitoring that detects idle and underutilized resources,
         estimates savings, and routes findings for approval. Suggestions are indicative and should be
         validated against usage before execution.</p>
      <div class="row">
        <form action="/run-agent" method="post" style="margin:0"><button class="btn btn-primary" type="submit">Run Agent</button></form>
        <a class="btn btn-secondary" href="/findings">View All Findings</a>
        <a class="btn btn-secondary" href="/download-excel">Download Excel Report</a>
      </div>
    </section>

    <div class="kpi-grid">
      <div class="kpi accent">
        <div class="icon">📊</div>
        <div class="label">Total Findings</div>
        <div class="value">{k['total']}</div>
        <div class="sub">Active optimization opportunities</div>
      </div>
      <div class="kpi">
        <div class="icon">💰</div>
        <div class="label">Current Monthly Cost</div>
        <div class="value">{_money(k['cost'])}</div>
        <div class="sub">Total identified resource cost</div>
      </div>
      <div class="kpi success">
        <div class="icon">✅</div>
        <div class="label">Est. Monthly Savings</div>
        <div class="value">{_money(k['monthly'])}</div>
        <div class="sub">Projected if all approved</div>
      </div>
      <div class="kpi">
        <div class="icon">📅</div>
        <div class="label">Est. Daily Savings</div>
        <div class="value">{_money(k['daily'])}</div>
        <div class="sub">Projected per day</div>
      </div>
    </div>

    <div class="section cols-2">
      <div class="card">
      <div class="card-head">
        <h2>📊 Cost vs Estimated Savings</h2>
        <small>By category · all sources</small>
      </div>
        {chart}
      </div>
      <div class="card">
        <div class="card-head">
          <h2>📈 Savings by Category</h2>
          <small>Estimated monthly savings</small>
        </div>
        {_category_breakdown_chart(all_rows)}
      </div>
    </div>

    <div class="section cols-2">
      <div class="card">
        <div class="card-head">
          <h2>🔗 Data Sources</h2>
          <small>Mock and live AWS findings</small>
        </div>
        <div class="src-row">
          <div class="src-item"><span class="src-dot mock"></span><b>Mock / Dummy</b><span class="src-count">{mock_n} findings · {_money(src_counts.get('Mock', {}).get('monthly', 0))} / mo</span></div>
          <div class="src-item"><span class="src-dot aws"></span><b>AWS Live</b><span class="src-count">{aws_n} findings · {_money(src_counts.get('AWS Live', {}).get('monthly', 0))} / mo</span></div>
        </div>
        <p class="muted" style="margin:14px 0 0 0">Switch between Mock and AWS Live on the Findings page using the tabs.</p>
        <div class="row" style="margin-top:12px">
          <a class="btn btn-outline btn-sm" href="/findings?data_source=Mock">Mock tab</a>
          <a class="btn btn-outline btn-sm" href="/findings?data_source=AWS%20Live">AWS Live tab</a>
        </div>
      </div>
      <div class="card">
        <div class="card-head"><h3>⚙️ How it works</h3></div>
        <div class="steps">
          <div class="step"><div class="stext"><strong>Collect</strong><span>Sample or live AWS resource data across regions.</span></div></div>
          <div class="step"><div class="stext"><strong>Analyze</strong><span>LLM identifies idle/underutilized resources and estimates savings.</span></div></div>
          <div class="step"><div class="stext"><strong>Report</strong><span>Excel + Postgres updated; email sent via Mailpit (and Gmail if configured).</span></div></div>
          <div class="step"><div class="stext"><strong>Approve</strong><span>Review findings, approve to mark ready to execute.</span></div></div>
        </div>
      </div>
    </div>

    <div class="section">
      <div class="card">
        <div class="card-head">
          <h2>📋 Recent Findings</h2>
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

    <div class="section">
      <div class="card quick-actions">
        <div class="card-head"><h3>⚡ Quick Actions</h3></div>
        <div class="qa-row">
          <form action="/run-agent" method="post" style="margin:0"><button class="btn btn-primary" type="submit">Run Agent Now</button></form>
          <a class="btn btn-outline" href="/findings">Review Findings</a>
          <a class="btn btn-outline" href="/download-excel">Export Excel Report</a>
          <a class="btn btn-outline" href="http://localhost:8025" target="_blank" rel="noopener">Open Mail</a>
          <a class="btn btn-outline" href="http://127.0.0.1:3000/d/cta-final/cost-tracking-agent-e28094-overview?from=now-30d&to=now&timezone=browser&refresh=5s" target="_blank" rel="noopener">Open Grafana</a>
        </div>
      </div>
    </div>
    """
    return _render_page("Home", content, active="home")


@app.get("/findings", response_class=HTMLResponse)
def findings_page(request: Request, data_source: str = None, sort: str = None, order: str = "asc",
                  page: int = 1, per_page: int = 20):
    allowed = {None, "Mock", "AWS Live"}
    if data_source not in allowed:
        data_source = None
    page = max(1, int(page or 1))
    per_page = int(per_page) if per_page in (10, 20, 50, 100, 200) else 20
    offset = (page - 1) * per_page

    findings = _fetch_findings(limit=per_page, offset=offset, data_source=data_source,
                               sort=sort, order=order)
    k = _fetch_kpis()

    # Total count for pagination (all matching rows)
    conn = psycopg2.connect(DATABASE_URL)
    try:
        cur = conn.cursor()
        if data_source:
            cur.execute("SELECT COUNT(*) FROM findings WHERE data_source = %s", (data_source,))
        else:
            cur.execute("SELECT COUNT(*) FROM findings")
        total_count = cur.fetchone()[0]
        cur.close()
    finally:
        conn.close()

    total_pages = max(1, (total_count + per_page - 1) // per_page)

    # Per-source KPIs
    def kpi_for(src):
        rows = _fetch_findings(data_source=src) if src else _fetch_findings()
        total = len(rows)
        monthly = sum(r["est_monthly_savings"] for r in rows)
        approved = sum(1 for r in rows if r["approval_status"] == "Approved")
        pending = total - approved
        return total, monthly, approved, pending

    all_total, all_monthly, all_approved, all_pending = kpi_for(None)
    mock_total, mock_monthly, mock_approved, mock_pending = kpi_for("Mock")
    aws_total, aws_monthly, aws_approved, aws_pending = kpi_for("AWS Live")

    def tab_link(label, src, count):
        active_cls = "active" if (src or None) == data_source else ""
        href = "/findings" + (f"?data_source={urllib.parse.quote(src)}" if src else "")
        return f'<a class="tab {active_cls}" href="{href}">{label} <span class="tab-count">{count}</span></a>'

    def sort_link(col, label):
        is_current = sort == col
        next_order = "desc" if (is_current and order == "asc") else "asc"
        arrow = " ▲" if (is_current and order == "asc") else (" ▼" if is_current else "")
        qs = f"data_source={urllib.parse.quote(data_source)}&" if data_source else ""
        qs += f"sort={col}&order={next_order}&page={page}&per_page={per_page}"
        return f'<a href="/findings?{qs}" class="sort-link">{label}{arrow}</a>'

    rows = "".join(_finding_row(f, full=True) for f in findings) if findings else (
        '<tr><td colspan="17" class="empty">No findings found. Run the agent to generate findings.</td></tr>'
    )

    # Pagination controls
    pag_html = ""
    if total_pages > 1:
        page_items = []
        per_page_items = []
        for p in range(1, total_pages + 1):
            p_active = "active" if p == page else ""
            p_qs = f"data_source={urllib.parse.quote(data_source)}&" if data_source else ""
            p_qs += f"sort={sort or ''}&order={order}&page={p}&per_page={per_page}"
            page_items.append(f'<a class="pag-btn {p_active}" href="/findings?{p_qs}">{p}</a>')
        for pp in (10, 20, 50, 100, 200):
            pp_active = "active" if per_page == pp else ""
            pp_qs = f"data_source={urllib.parse.quote(data_source)}&" if data_source else ""
            pp_qs += f"sort={sort or ''}&order={order}&page={page}&per_page={pp}"
            per_page_items.append(f'<a class="pag-btn {pp_active}" href="/findings?{pp_qs}">{pp}</a>')
        pag_html = f"""
        <div class="row" style="margin-top:14px;justify-content:center;gap:6px;">
          <div class="muted" style="margin-right:10px;">Showing page <b>{page}</b> of <b>{total_pages}</b> ({total_count} records)</div>
          <div class="pag-wrap">{''.join(page_items)}</div>
          <div style="margin-left:10px;">Per page: {' '.join(per_page_items)}</div>
        </div>
        """

    content = f"""
    <div class="row" style="margin-bottom:14px">
      <div class="spacer"><h1>Findings</h1></div>
      <form action="/run-agent" method="post" style="margin:0"><button class="btn btn-primary" type="submit">Run Agent</button></form>
    </div>

    <div class="tabs">
      {tab_link("All", None, all_total)}
      {tab_link("Mock", "Mock", mock_total)}
      {tab_link("AWS Live", "AWS Live", aws_total)}
    </div>

    <div class="kpi-grid">
      <div class="kpi accent"><div class="label">Total</div><div class="value">{all_total}</div><div class="sub">All sources</div></div>
      <div class="kpi"><div class="label">Current Monthly Cost</div><div class="value">{_money(k['cost'])}</div></div>
      <div class="kpi success"><div class="label">Est. Monthly Savings</div><div class="value">{_money(k['monthly'])}</div></div>
      <div class="kpi warning"><div class="label">Pending</div><div class="value">{all_pending}</div></div>
      <div class="kpi success"><div class="label">Approved</div><div class="value">{all_approved}</div></div>
    </div>

    <div class="section">
      <div class="card">
        <div class="card-head">
          <h2>All Findings</h2>
          <small>{len(findings)} record(s) · add a Remark, then Approve to mark ready to execute · sortable columns</small>
        </div>
        <div class="table-wrap">
          <table class="data">
            <thead><tr>
              <th>{sort_link('finding_id', 'Finding ID')}</th>
              <th>{sort_link('date_detected', 'Date Detected')}</th>
              <th>{sort_link('source', 'Source')}</th>
              <th>{sort_link('team_owner', 'Owner')}</th>
              <th>{sort_link('region', 'Region')}</th>
              <th>{sort_link('resource_id_model', 'Resource ID / Model')}</th>
              <th>{sort_link('description', 'Description')}</th>
              <th>{sort_link('category', 'Optimization Category')}</th>
              <th>{sort_link('recommended_action', 'Recommended Action')}</th>
              <th class="num">{sort_link('current_monthly_cost', 'Current Cost ($)')}</th>
              <th class="num">{sort_link('est_daily_savings', 'Daily Savings ($)')}</th>
              <th class="num">{sort_link('est_monthly_savings', 'Monthly Savings ($)')}</th>
              <th>{sort_link('email_alert_sent', 'Email Sent')}</th>
              <th>{sort_link('approval_status', 'Approval Status')}</th>
              <th>{sort_link('execution_status', 'Execution Status')}</th>
              <th>Remark / Comment</th>
              <th class="actions">Action</th>
            </tr></thead>
            <tbody>{rows}</tbody>
          </table>
        </div>
        {pag_html}
      </div>
    </div>
    """
    return _render_page("Findings", content, active="findings")


@app.post("/update_remark/{finding_id}")
def update_remark(finding_id: str, remark: str = Form(""), data_source: str = Form("Mock")):
    conn = psycopg2.connect(DATABASE_URL)
    try:
        cur = conn.cursor()
        cur.execute("UPDATE findings SET remark = %s WHERE finding_id = %s", (remark, finding_id))
        conn.commit()
        cur.close()
    finally:
        conn.close()
    # Preserve the current tab filter if it is valid
    if data_source in ("Mock", "AWS Live"):
        return RedirectResponse(f"/findings?data_source={urllib.parse.quote(data_source)}", status_code=303)
    return RedirectResponse("/findings", status_code=303)


@app.get("/logs", response_class=HTMLResponse)
def view_logs():
    log_path = "/tmp/cta-agent.log"
    try:
        with open(log_path) as f:
            lines = f.readlines()
        tail = "".join(lines[-80:])
    except Exception:
        tail = "(no log file found)"
    content = f"""
    <div class="card">
      <div class="card-head"><h2>📜 Agent Process Log (tail)</h2><a class="btn btn-outline btn-sm" href="/">Back</a></div>
      <pre style="background:#0f172a;color:#e2e8f0;padding:16px;border-radius:8px;overflow:auto;max-height:70vh;font-size:.8rem;line-height:1.4;">{_esc(tail)}</pre>
    </div>
    """
    return _render_page("Logs", content, active="run")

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
          <a class="btn btn-outline btn-sm" href="http://127.0.0.1:3000/d/cta-final/cost-tracking-agent-e28094-overview?from=now-30d&to=now&timezone=browser&refresh=5s" target="_blank" rel="noopener">Grafana</a>
        </div>
      </div>
    </div>
    """
    content += """
    <script>
      (function(){
        const form = document.querySelector('form[action="/run-agent"]');
        if (!form) return;
        form.addEventListener('submit', function(){
          const ov = document.getElementById('run-overlay');
          if (ov) ov.style.display = 'flex';
        });
      })();
    </script>
    <div id="run-overlay" style="display:none;position:fixed;inset:0;background:rgba(15,23,42,.65);backdrop-filter:blur(4px);z-index:9999;align-items:center;justify-content:center;flex-direction:column;gap:16px;color:#fff;">
      <div style="font-size:2rem;">⚙️</div>
      <div style="font-size:1.1rem;font-weight:700;">Running Cost Tracking Agent…</div>
      <div style="font-size:.9rem;color:#cbd5e1;">Collecting data, analyzing, updating Excel/Postgres, sending email. This may take 1–2 minutes.</div>
      <a href="/logs" target="_blank" class="btn btn-outline btn-sm" style="color:#fff;border-color:rgba(255,255,255,.4);">View live process log ↗</a>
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


def _update_savings_excel() -> None:
    """Generate separate cost-savings Excel for top-level cost owners.
    Tab 1: 'Total Cost Saving' monthly summary table + chart with grand total.
    Monthly tabs: Jan 2026, Feb 2026, ... with per-finding detail."""
    try:
        conn = psycopg2.connect(DATABASE_URL)
        cur = conn.cursor()
        cur.execute("""
            SELECT finding_id, resource_id_model, category, recommended_action,
                   current_monthly_cost, est_monthly_savings, actual_monthly_savings,
                   approved_by, approved_at, status
            FROM approved_savings ORDER BY approved_at DESC
        """)
        rows = cur.fetchall()
        cur.close(); conn.close()
    except Exception:
        rows = []

    from collections import defaultdict, OrderedDict
    monthly = OrderedDict()
    for r in rows:
        try:
            m = r[8].strftime("%b %Y") if r[8] else "Unknown"
        except Exception:
            m = "Unknown"
        monthly.setdefault(m, []).append(r)

    # sort months chronologically
    def _sort_key(k):
        if k == "Unknown":
            return datetime.min
        try:
            return datetime.strptime(k, "%b %Y")
        except Exception:
            return datetime.min
    sorted_months = sorted(monthly.keys(), key=_sort_key)

    wb = openpyxl.Workbook()

    # ---------- Tab 1: Total Cost Saving (monthly summary) ----------
    ws1 = wb.active
    ws1.title = "Total Cost Saving"

    thin = Side(style="thin", color="D1D5DB")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    header_fill = PatternFill(start_color="4F46E5", end_color="4F46E5", fill_type="solid")
    total_fill = PatternFill(start_color="FBBF24", end_color="FBBF24", fill_type="solid")
    alt_fill = PatternFill(start_color="F3F4F6", end_color="F3F4F6", fill_type="solid")

    ws1["A1"] = "Total Cost Saving — Monthly Summary"
    ws1["A1"].font = Font(bold=True, size=16, color="1F2937")
    ws1.merge_cells("A1:D1")
    ws1["A2"] = "Aggregated savings across all approved findings, grouped by month"
    ws1["A2"].font = Font(italic=True, size=10, color="6B7280")
    ws1.merge_cells("A2:D2")

    headers = ["Month", "Est. Savings ($)", "Actual Savings ($)", "Approved Findings"]
    for ci, h in enumerate(headers, start=1):
        cell = ws1.cell(row=4, column=ci, value=h)
        cell.font = Font(bold=True, color="FFFFFF", size=11)
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = border
    ws1.row_dimensions[4].height = 22

    ridx = 5
    grand_est = 0.0
    grand_actual = 0.0
    grand_count = 0
    month_labels = []
    month_est = []
    for m in sorted_months:
        mrows = monthly[m]
        est = round(float(sum(r[5] if r[5] else 0 for r in mrows)), 2)
        actual = round(float(sum(r[6] if r[6] else 0 for r in mrows)), 2)
        cnt = len(mrows)
        grand_est += est
        grand_actual += actual
        grand_count += cnt
        ws1.cell(row=ridx, column=1, value=m)
        ws1.cell(row=ridx, column=2, value=est)
        ws1.cell(row=ridx, column=3, value=actual)
        ws1.cell(row=ridx, column=4, value=cnt)
        for ci in range(1, 5):
            c = ws1.cell(row=ridx, column=ci)
            c.border = border
            if ci > 1:
                c.alignment = Alignment(horizontal="right")
                c.number_format = '#,##0.00'
        if ridx % 2 == 0:
            for ci in range(1, 5):
                ws1.cell(row=ridx, column=ci).fill = alt_fill
        month_labels.append(m)
        month_est.append(est)
        ridx += 1

    # Grand total row (highlighted)
    ws1.cell(row=ridx, column=1, value="GRAND TOTAL")
    ws1.cell(row=ridx, column=2, value=round(grand_est, 2))
    ws1.cell(row=ridx, column=3, value=round(grand_actual, 2))
    ws1.cell(row=ridx, column=4, value=grand_count)
    for ci in range(1, 5):
        c = ws1.cell(row=ridx, column=ci)
        c.font = Font(bold=True, size=11, color="1F2937")
        c.fill = total_fill
        c.border = border
        if ci > 1:
            c.alignment = Alignment(horizontal="right")
            c.number_format = '#,##0.00'
    grand_row = ridx
    ridx += 2

    # KPI summary block
    ws1.cell(row=ridx, column=1, value="Key Metrics").font = Font(bold=True, size=12, color="1F2937")
    ridx += 1
    kpis = [
        ("Total Estimated Monthly Savings ($)", round(grand_est, 2)),
        ("Total Actual Savings Realized ($)", round(grand_actual, 2)),
        ("Total Approved Findings", grand_count),
        ("Months Covered", len(sorted_months)),
    ]
    for label, val in kpis:
        ws1.cell(row=ridx, column=1, value=label)
        ws1.cell(row=ridx, column=2, value=val)
        ws1.cell(row=ridx, column=1).font = Font(size=10, color="374151")
        ws1.cell(row=ridx, column=2).font = Font(bold=True, size=10, color="1F2937")
        if isinstance(val, float):
            ws1.cell(row=ridx, column=2).number_format = '#,##0.00'
        ws1.cell(row=ridx, column=2).alignment = Alignment(horizontal="right")
        ridx += 1

    # Column widths
    ws1.column_dimensions["A"].width = 26
    ws1.column_dimensions["B"].width = 20
    ws1.column_dimensions["C"].width = 20
    ws1.column_dimensions["D"].width = 20

    # Chart: monthly saving vs month
    if month_labels:
        chart = BarChart()
        chart.type = "col"
        chart.title = "Monthly Estimated Savings"
        chart.y_axis.title = "Savings ($)"
        chart.x_axis.title = "Month"
        chart.height = 10
        chart.width = 20
        data = Reference(ws1, min_col=2, min_row=4, max_row=4 + len(sorted_months))
        cats = Reference(ws1, min_col=1, min_row=5, max_row=4 + len(sorted_months))
        chart.add_data(data, titles_from_data=True)
        chart.set_categories(cats)
        ws1.add_chart(chart, f"F4")

        # Line chart overlay for trend
        line = LineChart()
        line.title = "Savings Trend"
        line.y_axis.title = "Savings ($)"
        line.x_axis.title = "Month"
        line.height = 10
        line.width = 20
        line.add_data(Reference(ws1, min_col=2, min_row=4, max_row=4 + len(sorted_months)), titles_from_data=True)
        line.set_categories(Reference(ws1, min_col=1, min_row=5, max_row=4 + len(sorted_months)))
        ws1.add_chart(line, f"F22")

    # ---------- Monthly detail tabs ----------
    for month in sorted_months:
        mrows = monthly[month]
        ws = wb.create_sheet(title=month[:31])
        ws["A1"] = f"Cost Savings — {month}"
        ws["A1"].font = Font(bold=True, size=14, color="1F2937")
        ws.merge_cells("A1:H1")
        ws["A2"] = f"{len(mrows)} approved finding(s) — Est. ${sum(r[5] or 0 for r in mrows):,.2f} / Actual ${sum(r[6] or 0 for r in mrows):,.2f}"
        ws["A2"].font = Font(italic=True, size=10, color="6B7280")
        ws.merge_cells("A2:H2")

        headers = ["Finding ID", "Resource", "Category", "Recommended Action",
                   "Monthly Cost ($)", "Est. Savings ($)", "Actual Savings ($)", "Status"]
        for ci, h in enumerate(headers, start=1):
            cell = ws.cell(row=4, column=ci, value=h)
            cell.font = Font(bold=True, color="FFFFFF", size=10)
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = border
        ws.row_dimensions[4].height = 20

        for ri, r in enumerate(mrows, start=5):
            vals = [r[0], r[1], r[2], r[3], round(r[4] or 0, 2), round(r[5] or 0, 2), round(r[6] or 0, 2), r[9]]
            for ci, v in enumerate(vals, start=1):
                cell = ws.cell(row=ri, column=ci, value=v)
                cell.border = border
                if ci >= 5:
                    cell.alignment = Alignment(horizontal="right")
                    cell.number_format = '#,##0.00'
                if ci == 4:
                    cell.alignment = Alignment(wrap_text=True)
            if ri % 2 == 0:
                for ci in range(1, 9):
                    ws.cell(row=ri, column=ci).fill = alt_fill

        # month subtotal
        sub_row = 5 + len(mrows)
        ws.cell(row=sub_row, column=1, value="MONTH TOTAL").font = Font(bold=True, color="1F2937")
        ws.cell(row=sub_row, column=5, value=round(sum(r[4] or 0 for r in mrows), 2))
        ws.cell(row=sub_row, column=6, value=round(sum(r[5] or 0 for r in mrows), 2))
        ws.cell(row=sub_row, column=7, value=round(sum(r[6] or 0 for r in mrows), 2))
        for ci in range(1, 9):
            c = ws.cell(row=sub_row, column=ci)
            c.font = Font(bold=True, color="1F2937")
            c.fill = total_fill
            c.border = border
            if ci in (5, 6, 7):
                c.alignment = Alignment(horizontal="right")
                c.number_format = '#,##0.00'

        widths = [14, 22, 16, 40, 14, 14, 14, 12]
        for ci, w in enumerate(widths, start=1):
            ws.column_dimensions[openpyxl.utils.get_column_letter(ci)].width = w

    if not sorted_months:
        ws1.cell(row=6, column=1, value="No approved savings yet.").font = Font(italic=True, color="6B7280")

    wb.save(str(SAVINGS_EXCEL_PATH))


def _require_confidential(request: Request):
    import base64
    # Check session cookie first (set by /confidential/login form)
    token = request.cookies.get("cta_conf_session")
    if token:
        try:
            decoded = base64.b64decode(token).decode("utf-8")
            username, _, password = decoded.partition(":")
            if (secrets.compare_digest(username, CONFIDENTIAL_USER) and
                    secrets.compare_digest(password, CONFIDENTIAL_PASS)):
                return username
        except Exception:
            pass

    # Fall back to HTTP Basic Auth header
    auth = request.headers.get("authorization")
    if auth:
        try:
            scheme, token = auth.split(" ", 1)
            decoded = base64.b64decode(token).decode("utf-8")
            username, _, password = decoded.partition(":")
        except Exception:
            raise HTTPException(
                status_code=401,
                detail="Invalid auth header",
                headers={"WWW-Authenticate": 'Basic realm="Confidential Cost Dashboard"'},
            )
        if not (secrets.compare_digest(username, CONFIDENTIAL_USER) and secrets.compare_digest(password, CONFIDENTIAL_PASS)):
            raise HTTPException(
                status_code=401,
                detail="Invalid credentials",
                headers={"WWW-Authenticate": 'Basic realm="Confidential Cost Dashboard"'},
            )
        return username

    raise HTTPException(
        status_code=401,
        detail="Authentication required",
        headers={"WWW-Authenticate": 'Basic realm="Confidential Cost Dashboard"'},
    )


@app.get("/confidential/login", response_class=HTMLResponse)
def confidential_login():
    content = """
    <!DOCTYPE html>
    <html lang="en">
    <head>
      <meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">
      <title>Confidential Cost Dashboard — Login</title>
      <link rel="stylesheet" href="/static/style.css">
    </head>
    <body style="background:var(--bg);font-family:var(--font);display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;">
      <div style="background:var(--surface);border:1px solid var(--border);border-radius:var(--radius-lg);padding:40px 48px;max-width:420px;width:100%;box-shadow:var(--shadow-lg);">
        <div style="display:flex;align-items:center;gap:10px;margin-bottom:24px;">
          <div style="width:36px;height:36px;border-radius:10px;background:linear-gradient(135deg,#6366f1,#0ea5e9);display:grid;place-items:center;color:#fff;font-weight:800;">$</div>
          <div><div style="font-weight:700;color:var(--text);">Confidential Cost Dashboard</div><div style="font-size:.8rem;color:var(--muted);">Top-level cost owners only</div></div>
        </div>
        <form method="post" action="/confidential/login">
          <div style="margin-bottom:16px;">
            <label style="display:block;font-size:.85rem;font-weight:600;color:var(--text-2);margin-bottom:6px;">Username</label>
            <input name="username" style="width:100%;padding:10px 12px;border:1px solid var(--border);border-radius:var(--radius-sm);font-size:.95rem;" required />
          </div>
          <div style="margin-bottom:24px;">
            <label style="display:block;font-size:.85rem;font-weight:600;color:var(--text-2);margin-bottom:6px;">Password</label>
            <input name="password" type="password" style="width:100%;padding:10px 12px;border:1px solid var(--border);border-radius:var(--radius-sm);font-size:.95rem;" required />
          </div>
          <button type="submit" class="btn btn-primary" style="width:100%;">Sign in</button>
        </form>
        <p style="font-size:.78rem;color:var(--muted);margin-top:16px;text-align:center;">
          Access restricted to authorized cost-owner team. All data is confidential.
        </p>
      </div>
    </body>
    </html>
    """
    return HTMLResponse(content)


@app.post("/confidential/login")
def confidential_login_post(request: Request, username: str = Form(...), password: str = Form(...)):
    if not (secrets.compare_digest(username, CONFIDENTIAL_USER) and secrets.compare_digest(password, CONFIDENTIAL_PASS)):
        return HTMLResponse(
            content="<html><body style='padding:24px;font-family:var(--font);'><p style='color:red;font-weight:600;'>Invalid credentials.</p>"
                    "<a href='/confidential/login' style='color:var(--primary);'>Try again</a></body></html>",
            status_code=401,
        )
    resp = RedirectResponse("/confidential/dashboard", status_code=303)
    # Set a simple session cookie
    import base64
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    resp.set_cookie("cta_conf_session", token, httponly=True, max_age=8*3600, path="/")
    return resp


@app.get("/confidential/dashboard", response_class=HTMLResponse)
def confidential_dashboard(request: Request, sort: str = None, order: str = "desc",
                          page: int = 1, per_page: int = 10, month: str = None):
    username = _require_confidential(request)
    page = max(1, int(page or 1))
    per_page = int(per_page) if per_page in (10, 20, 50, 100) else 10

    # Map sort column to SQL column
    sort_map = {
        "finding_id": "finding_id",
        "resource": "resource_id_model",
        "category": "category",
        "action": "recommended_action",
        "cost": "current_monthly_cost",
        "est": "est_monthly_savings",
        "actual": "actual_monthly_savings",
        "approved_by": "approved_by",
        "approved_at": "approved_at",
        "status": "status",
    }
    sort_col = sort_map.get(sort, "approved_at")
    order_dir = "DESC" if (order or "desc").lower() == "desc" else "ASC"

    conn = psycopg2.connect(DATABASE_URL)
    try:
        cur = conn.cursor()
        # All approved savings for KPI totals (unfiltered)
        cur.execute("SELECT COALESCE(SUM(est_monthly_savings),0), COALESCE(SUM(actual_monthly_savings),0), COUNT(*) FROM approved_savings")
        total_est_all, total_actual_all, total_count_all = cur.fetchone()
        # Monthly aggregation for month buttons and chart
        cur.execute("""
            SELECT to_char(date_trunc('month', approved_at), 'Mon YYYY') as month_label,
                   COUNT(*), COALESCE(SUM(est_monthly_savings),0), COALESCE(SUM(actual_monthly_savings),0)
            FROM approved_savings
            WHERE approved_at IS NOT NULL
            GROUP BY 1 ORDER BY MIN(approved_at)
        """)
        monthly_rows = cur.fetchall()
        monthly_labels = [m[0] for m in monthly_rows]
        monthly_est = [float(m[2] or 0) for m in monthly_rows]
        monthly_act = [float(m[3] or 0) for m in monthly_rows]
        monthly_cnt = [m[1] for m in monthly_rows]
        grand_est = round(sum(monthly_est), 2)
        grand_act = round(sum(monthly_act), 2)
        grand_cnt = sum(monthly_cnt)

        # Filtered rows for the records table
        where_clause = ""
        params = [per_page, offset if False else 0]
        if month:
            where_clause = "WHERE to_char(date_trunc('month', approved_at), 'Mon YYYY') = %s"
            params = [month]
        # Rebuild params for count + data
        if where_clause:
            cur.execute(f"SELECT COUNT(*) FROM approved_savings {where_clause}", params)
            total_count = cur.fetchone()[0]
            offset = (page - 1) * per_page
            cur.execute(f"""
                SELECT finding_id, resource_id_model, category, recommended_action,
                       current_monthly_cost, est_monthly_savings, actual_monthly_savings,
                       approved_by, approved_at, action_taken, status
                FROM approved_savings {where_clause} ORDER BY {sort_col} {order_dir} LIMIT %s OFFSET %s
            """, params + [per_page, offset])
        else:
            cur.execute("SELECT COUNT(*) FROM approved_savings")
            total_count = cur.fetchone()[0]
            offset = (page - 1) * per_page
            cur.execute(f"""
                SELECT finding_id, resource_id_model, category, recommended_action,
                       current_monthly_cost, est_monthly_savings, actual_monthly_savings,
                       approved_by, approved_at, action_taken, status
                FROM approved_savings ORDER BY {sort_col} {order_dir} LIMIT %s OFFSET %s
            """, (per_page, offset))
        rows = cur.fetchall()

        # Chart data (by finding)
        cur.execute("SELECT finding_id, est_monthly_savings, actual_monthly_savings FROM approved_savings ORDER BY finding_id")
        chart_rows = cur.fetchall()
        chart_labels = [r[0] for r in chart_rows]
        chart_est = [float(r[1] or 0) for r in chart_rows]
        chart_act = [float(r[2] or 0) for r in chart_rows]
        cur.close()
    finally:
        conn.close()

    total_pages = max(1, (total_count + per_page - 1) // per_page)

    def qs(extra=""):
        parts = []
        if sort: parts.append(f"sort={sort}")
        parts.append(f"order={order}")
        parts.append(f"page={page}")
        parts.append(f"per_page={per_page}")
        if month: parts.append(f"month={urllib.parse.quote(month)}")
        if extra: parts.append(extra)
        return "&".join(parts)

    def sort_link(col, label):
        is_current = sort == col
        next_order = "asc" if (is_current and order == "desc") else "desc"
        arrow = " ▼" if (is_current and order == "desc") else (" ▲" if is_current else "")
        qs_str = f"sort={col}&order={next_order}&page={page}&per_page={per_page}"
        if month: qs_str += f"&month={urllib.parse.quote(month)}"
        return f'<a href="/confidential/dashboard?{qs_str}" class="sort-link" style="color:inherit;text-decoration:none;">{label}{arrow}</a>'

    rows_html = ""
    for r in rows:
        fid, res, cat, action, cost, est_sav, act_sav, appr_by, appr_at, action_taken, status = r
        rows_html += f"""
        <tr>
          <td class="mono">{fid}</td><td class="mono">{res}</td><td>{cat}</td>
          <td>{action}</td><td class="num">{_money(cost)}</td>
          <td class="num">{_money(est_sav)}</td><td class="num">{_money(act_sav)}</td>
          <td>{appr_by}</td><td>{str(appr_at)[:16] if appr_at else '-'}</td>
          <td>{status}</td><td>{action_taken or '-'}</td>
        </tr>
        """

    # Pagination controls
    pag_html = ""
    if total_pages > 1:
        page_items = []
        per_page_items = []
        for p in range(1, total_pages + 1):
            p_active = "active" if p == page else ""
            p_qs = f"page={p}&per_page={per_page}&order={order}"
            if sort: p_qs = f"sort={sort}&{p_qs}"
            if month: p_qs += f"&month={urllib.parse.quote(month)}"
            page_items.append(f'<a class="pag-btn {p_active}" href="/confidential/dashboard?{p_qs}">{p}</a>')
        for pp in (10, 20, 50, 100):
            pp_active = "active" if per_page == pp else ""
            pp_qs = f"per_page={pp}&page={page}&order={order}"
            if sort: pp_qs = f"sort={sort}&{pp_qs}"
            if month: pp_qs += f"&month={urllib.parse.quote(month)}"
            per_page_items.append(f'<a class="pag-btn {pp_active}" href="/confidential/dashboard?{pp_qs}">{pp}</a>')
        pag_html = f"""
        <div class="row" style="margin-top:14px;justify-content:center;gap:6px;flex-wrap:wrap;">
          <div class="muted" style="margin-right:10px;">Page <b>{page}</b> of <b>{total_pages}</b> ({total_count} records)</div>
          <div class="pag-wrap">{''.join(page_items)}</div>
          <div style="margin-left:10px;">Per page: {' '.join(per_page_items)}</div>
        </div>
        """

    # Month filter buttons
    month_btns = ""
    for ml in monthly_labels:
        active_cls = "active" if month == ml else ""
        m_qs = f"month={urllib.parse.quote(ml)}&order={order}&page={page}&per_page={per_page}"
        if sort: m_qs = f"sort={sort}&{m_qs}"
        month_btns += f'<a class="month-btn {active_cls}" href="/confidential/dashboard?{m_qs}">{ml}</a>'

    # Precompute monthly table rows (avoid nested f-strings)
    total_table_rows = ""
    for ml, ma in zip(monthly_labels, monthly_act):
        total_table_rows += f'<tr><td class="mono">{ml}</td><td class="num">{_money(ma)}</td></tr>'
    if not total_table_rows:
        total_table_rows = '<tr><td colspan="2" class="empty">No monthly savings data yet.</td></tr>'

    content = f"""
    <style>
      @keyframes fadeInUp {{ from {{ opacity:0; transform:translateY(18px); }} to {{ opacity:1; transform:translateY(0); }} }}
      @keyframes pulseGlow {{ 0%,100% {{ box-shadow:0 0 0 0 rgba(99,102,241,.35); }} 50% {{ box-shadow:0 0 0 8px rgba(99,102,241,0); }} }}
      .conf-anim {{ animation: fadeInUp .6s ease both; }}
      .conf-anim-delay1 {{ animation-delay:.12s; }}
      .conf-anim-delay2 {{ animation-delay:.28s; }}
      .conf-anim-delay3 {{ animation-delay:.42s; }}
      .conf-anim-delay4 {{ animation-delay:.55s; }}
      .kpi.accent {{ animation: pulseGlow 2.4s ease-in-out infinite; }}
      .table-wrap table.data tbody tr {{ transition: background .2s ease, transform .15s ease; }}
      .table-wrap table.data tbody tr:hover {{ background: rgba(99,102,241,.08); transform: scale(1.005); }}
      .month-filter-wrap {{ display:flex; gap:8px; flex-wrap:wrap; margin-bottom:10px; }}
      .month-btn {{
        padding:7px 14px; border:1px solid var(--border); border-radius:var(--radius-full);
        background:#fff; color:var(--text); font-size:.82rem; font-weight:600;
        cursor:pointer; transition:all .2s; white-space:nowrap;
      }}
      .month-btn:hover {{ border-color:var(--primary); color:var(--primary); }}
      .month-btn.active {{ background:var(--primary); color:#fff; border-color:var(--primary); }}
      .badge.pill {{ background:#eef2ff; color:#4338ca; border-radius:20px; padding:4px 12px; font-size:.78rem; font-weight:700; }}
    </style>
    <div class="row conf-anim" style="margin-bottom:16px;align-items:center;">
      <div class="spacer"><h1>🔐 Confidential Cost Savings Dashboard</h1></div>
      <span class="badge info">Signed in as <b>{username}</b></span>
      <a class="btn btn-outline btn-sm" href="/download-savings-excel">Download Savings Excel</a>
      <a class="btn btn-outline btn-sm" href="/confidential/logout">Sign out</a>
    </div>

    <div class="kpi-grid conf-anim conf-anim-delay2">
      <div class="kpi accent">
        <div class="icon">💰</div>
        <div class="label">GRAND TOTAL COST SAVINGS</div>
        <div class="value">{_money(grand_act)}</div>
        <div class="sub">Sum of actual monthly savings across all months</div>
      </div>
      <div class="kpi success">
        <div class="icon">📅</div>
        <div class="label">Months Covered</div>
        <div class="value">{len(monthly_labels)}</div>
        <div class="sub">With approved savings</div>
      </div>
      <div class="kpi warning">
        <div class="icon">⏳</div>
        <div class="label">Pending Execution</div>
        <div class="value">{sum(1 for r in rows if r[10]=='Pending Execution')}</div>
        <div class="sub">Awaiting team action</div>
      </div>
    </div>

    <div class="section conf-anim conf-anim-delay3">
      <div class="card">
        <div class="card-head" style="background:linear-gradient(135deg,#4f46e5,#0ea5e9);color:#fff;">
          <h2 style="margin:0;">📊 TOTAL COST SAVINGS DASHBOARD</h2>
          <small style="opacity:.9;">Monthly cost savings performance and grand total</small>
        </div>
        <div style="padding:18px 20px;">
          <div class="table-wrap" style="margin-bottom:16px;">
            <table class="data" style="width:100%;max-width:720px;">
              <thead><tr>
                <th>Month</th><th class="num">Monthly Savings ($)</th>
              </tr></thead>
              <tbody>
                {total_table_rows}
                <tr style="background:#FBBF24;font-weight:700;">
                  <td>GRAND TOTAL</td><td class="num">{_money(grand_act)}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <canvas id="confTotalChart" height="150"></canvas>
          <div style="margin-top:16px;">
            <div class="card-head" style="padding:0 0 10px 0;">
              <h2 style="margin:0;font-size:1.1rem;">📅 Month Filter</h2>
            </div>
            <div class="month-filter-wrap">{month_btns if month_btns else '<span class="muted">No months available yet.</span>'}</div>
          </div>
        </div>
      </div>
    </div>

    <div class="section conf-anim conf-anim-delay4">
      <div class="card">
        <div class="card-head">
          <h2>📅 Monthly Savings Summary</h2><small>Actual savings by month</small>
        </div>
        <div style="padding:16px;">
          <canvas id="confMonthlyChart" height="150"></canvas>
        </div>
      </div>
    </div>

    <div class="section conf-anim conf-anim-delay4">
      <div class="card">
        <div class="card-head">
          <h2>📋 Approved Savings Records</h2>
          <small>Confidential — click column headers to sort. {total_count} total records.</small>
        </div>
        <div class="table-wrap">
          <table class="data">
            <thead><tr>
              <th>{sort_link("finding_id", "Finding ID")}</th>
              <th>{sort_link("resource", "Resource")}</th>
              <th>{sort_link("category", "Category")}</th>
              <th>{sort_link("action", "Recommended Action")}</th>
              <th class="num">{sort_link("cost", "Monthly Cost ($)")}</th>
              <th class="num">{sort_link("est", "Est. Savings ($)")}</th>
              <th class="num">{sort_link("actual", "Actual Savings ($)")}</th>
              <th>{sort_link("approved_by", "Approved By")}</th>
              <th>{sort_link("approved_at", "Approved At")}</th>
              <th>{sort_link("status", "Status")}</th>
              <th>Action Taken</th>
            </tr></thead>
            <tbody>{rows_html if rows_html else '<tr><td colspan="11" class="empty">No approved savings records yet.</td></tr>'}</tbody>
          </table>
        </div>
        {pag_html}
      </div>
    </div>
    <script src="https://cdn.jsdelivr.net/npm/chart.js@4/dist/chart.umd.min.js"></script>
    <script src="https://cdn.jsdelivr.net/npm/chartjs-plugin-datalabels@2"></script>
    <script>
      (function(){{
        const ctx = document.getElementById('confTotalChart');
        if (!ctx) return;
        const labels = {monthly_labels};
        const data = {monthly_act};
        new Chart(ctx, {{
          type: 'bar',
          data: {{
            labels: labels,
            datasets: [{{
              label: 'Monthly Savings ($)',
              data: data,
              backgroundColor: 'rgba(99,102,241,.85)',
              borderColor: 'rgba(79,70,229,1)',
              borderWidth: 1,
              borderRadius: 4,
              datalabels: {{ display: true, align: 'end', anchor: 'end', formatter: (v) => '$' + Number(v).toLocaleString(), font: {{ weight: 'bold', size: 11 }} }}
            }}]
          }},
          options: {{
            responsive: true,
            plugins: {{
              legend: {{ position: 'top' }},
              title: {{ display: true, text: 'Monthly Cost Savings Performance (Sep\'25 - Present)', font: {{ size: 14, weight: 'bold' }} }},
              datalabels: {{ color: '#111' }}
            }},
            scales: {{
              y: {{ beginAtZero: true, max: 10000, ticks: {{ stepSize: 1000, callback: (v) => '$' + v.toLocaleString() }}, title: {{ display: true, text: 'Monthly Savings ($)' }}, grid: {{ borderDash: [2,4], color: '#e5e7eb' }} }},
              x: {{ grid: {{ display: false }}, title: {{ display: true, text: 'Month' }} }}
            }}
          }}
        }});
      }})();
    </script>
    <script src="https://cdn.jsdelivr.net/npm/chart.js@4/dist/chart.umd.min.js"></script>
    <script>
      (function(){{
        const ctx = document.getElementById('confMonthlyChart');
        if (!ctx) return;
        const labels = {monthly_labels};
        const actData = {monthly_act};
        new Chart(ctx, {{
          type: 'bar',
          data: {{
            labels: labels,
            datasets: [{{
              label: 'Actual Savings ($)',
              data: actData,
              backgroundColor: 'rgba(16,185,129,.8)',
              borderColor: 'rgba(5,150,105,1)',
              borderWidth: 1,
              borderRadius: 4
            }}]
          }},
          options: {{
            responsive: true,
            plugins: {{ legend: {{ position: 'top' }}, title: {{ display: true, text: 'Actual Savings by Month' }} }},
            scales: {{ y: {{ beginAtZero: true, title: {{ display: true, text: 'Actual Savings ($)' }} }}, x: {{ grid: {{ display: false }} }} }}
          }}
        }});
      }})();
    </script>
    """
    return _render_page("Confidential Dashboard", content, active="confidential")


@app.get("/confidential/logout")
def confidential_logout():
    resp = RedirectResponse("/confidential/login", status_code=303)
    resp.delete_cookie("cta_conf_session", path="/")
    return resp


@app.post("/confidential/approve/{finding_id}")
def confidential_approve_action(request: Request, finding_id: str, action_taken: str = Form("")):
    _require_confidential(request)
    conn = psycopg2.connect(DATABASE_URL)
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT finding_id, resource_id_model, category, recommended_action, current_monthly_cost, est_monthly_savings FROM findings WHERE finding_id = %s",
            (finding_id,),
        )
        row = cur.fetchone()
        if not row:
            cur.close(); conn.close()
            raise HTTPException(status_code=404, detail="Finding not found")
        fid, res, cat, action, cost, est_sav = row
        # Actual savings = estimated savings (no manual override)
        act_sav = float(est_sav or 0.0)
        cur.execute("""
            INSERT INTO approved_savings (finding_id, resource_id_model, category, recommended_action,
                current_monthly_cost, est_monthly_savings, actual_monthly_savings,
                approved_by, action_taken, status)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'Executed')
            ON CONFLICT (finding_id) DO UPDATE SET
                actual_monthly_savings = EXCLUDED.actual_monthly_savings,
                action_taken = EXCLUDED.action_taken,
                status = 'Executed',
                approved_at = NOW()
        """, (fid, res, cat, action, cost, est_sav, act_sav, "cost-owner", action_taken or "Approved & executed"))
        # Mark finding executed
        cur.execute(
            "UPDATE findings SET execution_status = 'Executed', approval_status = 'Approved' WHERE finding_id = %s",
            (finding_id,),
        )
        conn.commit()
        cur.close()
    finally:
        conn.close()
    # Update savings excel
    _update_savings_excel()
    return RedirectResponse("/confidential/dashboard", status_code=303)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("APP_PORT", "8000")))
