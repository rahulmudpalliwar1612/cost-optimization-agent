"""Recreate the cta-final Grafana dashboard with stat panels, a detailed findings table, and bar charts."""
import json
import os
import urllib.request
import urllib.error

GRAFANA_URL = "http://localhost:3000"
AUTH = b"YWRtaW46YWRtaW4="
DS_UID = "fg81mh2jwwohsc"


def grafana_request(method, path, data=None):
    url = GRAFANA_URL + path
    body = json.dumps(data).encode() if data else None
    req = urllib.request.Request(url, method=method, data=body)
    req.add_header("Authorization", "Basic " + AUTH.decode())
    req.add_header("Content-Type", "application/json")
    try:
        resp = urllib.request.urlopen(req, timeout=30)
        return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode() if e.fp else ""
        print(f"HTTP {e.code} for {method} {path}: {body[:500]}")
        return None


def stat_panel(title, x, y, w, h, query, unit="short", decimals=0):
    return {
        "type": "stat",
        "title": title,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "datasource": {"type": "postgres", "uid": DS_UID},
        "targets": [
            {
                "refId": "A",
                "format": "table",
                "rawSql": query,
                "instant": True,
                "range": False,
            }
        ],
        "fieldConfig": {
            "defaults": {
                "unit": unit,
                "decimals": decimals,
                "colorMode": "value",
                "graphMode": "none",
                "textMode": "auto",
                "orientation": "auto",
                "justifyMode": "auto",
            },
            "overrides": [],
        },
        "options": {
            "reduceOptions": {
                "calcs": ["lastNotNull"],
                "fields": "",
                "values": False,
            },
            "colorMode": "value",
            "graphMode": "none",
            "textMode": "auto",
            "orientation": "auto",
            "justifyMode": "auto",
        },
    }


def barchart_panel(title, x, y, w, h, query, unit="short", decimals=0):
    return {
        "type": "barchart",
        "title": title,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "datasource": {"type": "postgres", "uid": DS_UID},
        "targets": [
            {
                "refId": "A",
                "format": "table",
                "rawSql": query,
            }
        ],
        "fieldConfig": {
            "defaults": {
                "unit": unit,
                "decimals": decimals,
                "custom": {
                    "lineWidth": 1,
                    "fillOpacity": 80,
                    "barRadius": 0,
                    "showPoints": "never",
                    "spanNulls": False,
                },
            },
            "overrides": [],
        },
        "options": {
            "displayMode": "list",
            "legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
            "tooltip": {"mode": "single", "sort": "none"},
        },
    }


def findings_table_panel(x, y, w, h):
    columns = [
        "finding_id", "date_detected", "source", "team_owner", "resource_id_model",
        "description", "category", "recommended_action", "current_monthly_cost",
        "est_daily_savings", "est_monthly_savings", "email_alert_sent",
        "approval_status", "execution_status",
    ]
    select_cols = ",\n               ".join(columns)
    return {
        "type": "table",
        "title": "Detailed Findings",
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "datasource": {"type": "postgres", "uid": DS_UID},
        "targets": [
            {
                "refId": "A",
                "format": "table",
                "rawSql": f"SELECT\n               {select_cols}\n               FROM findings\n               ORDER BY finding_id",
            }
        ],
        "fieldConfig": {
            "defaults": {},
            "overrides": [
                {
                    "matcher": {"id": "byName", "options": "current_monthly_cost"},
                    "properties": [{"id": "unit", "value": "currencyUSD"}, {"id": "decimals", "value": 2}],
                },
                {
                    "matcher": {"id": "byName", "options": "est_daily_savings"},
                    "properties": [{"id": "unit", "value": "currencyUSD"}, {"id": "decimals", "value": 2}],
                },
                {
                    "matcher": {"id": "byName", "options": "est_monthly_savings"},
                    "properties": [{"id": "unit", "value": "currencyUSD"}, {"id": "decimals", "value": 2}],
                },
                {
                    "matcher": {"id": "byName", "options": "description"},
                    "properties": [{"id": "custom.cellOptions", "value": {"type": "text"}}, {"id": "displayName", "value": "Description"}],
                },
                {
                    "matcher": {"id": "byName", "options": "recommended_action"},
                    "properties": [{"id": "displayName", "value": "Recommended Action"}],
                },
            ],
        },
        "options": {
            "showHeader": True,
            "cellHeight": "sm",
            "footer": {"countRows": False, "fields": ""},
            "sortBy": [{"desc": False, "displayName": "Finding ID"}],
        },
    }


def create_dashboard():
    dashboard = {
        "dashboard": {
            "id": None,
            "uid": "cta-final",
            "title": "Cost Tracking Agent — Overview",
            "timezone": "browser",
            "panels": [
                stat_panel("Total Findings", 0, 0, 4, 4,
                           "SELECT COUNT(*) AS value FROM findings"),
                stat_panel("Current Monthly Cost ($)", 4, 0, 4, 4,
                           "SELECT SUM(current_monthly_cost) AS value FROM findings",
                           unit="currencyUSD", decimals=2),
                stat_panel("Est. Daily Savings ($)", 8, 0, 4, 4,
                           "SELECT SUM(est_daily_savings) AS value FROM findings",
                           unit="currencyUSD", decimals=2),
                stat_panel("Est. Monthly Savings ($)", 12, 0, 4, 4,
                           "SELECT SUM(est_monthly_savings) AS value FROM findings",
                           unit="currencyUSD", decimals=2),
                stat_panel("Approved", 16, 0, 4, 4,
                           "SELECT COUNT(*) AS value FROM findings WHERE approval_status = 'Approved'"),
                stat_panel("Pending", 20, 0, 4, 4,
                           "SELECT COUNT(*) AS value FROM findings WHERE approval_status = 'Pending Approval'"),
                findings_table_panel(0, 4, 24, 16),
                barchart_panel("Est. Monthly Savings by Category ($)", 0, 20, 12, 8,
                               "SELECT category AS metric, SUM(est_monthly_savings) AS value FROM findings GROUP BY category ORDER BY category",
                               unit="currencyUSD", decimals=2),
                barchart_panel("Findings by Category", 12, 20, 12, 8,
                               "SELECT category AS metric, COUNT(*) AS value FROM findings GROUP BY category ORDER BY category"),
            ],
            "time": {"from": "now-30d", "to": "now"},
            "refresh": "30s",
        },
        "overwrite": True,
    }

    result = grafana_request("POST", "/api/dashboards/db", dashboard)
    print("Dashboard saved:", result.get("status") if result else "None")

    full = grafana_request("GET", "/api/dashboards/uid/cta-final")
    if full:
        outdir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "docs"))
        with open(os.path.join(outdir, "grafana-dashboard.json"), "w") as f:
            json.dump(full, f, indent=2)
        print("Dashboard JSON saved to docs/grafana-dashboard.json")
    else:
        print("Failed to fetch dashboard JSON")


if __name__ == "__main__":
    create_dashboard()