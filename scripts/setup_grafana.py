"""Recreate Grafana dashboard with corrected panel configurations for proper UI rendering."""
import json
import os
import urllib.request
import urllib.error

GRAFANA_URL = "http://localhost:3000"
AUTH = b"YWRtaW46YWRtaW4="
DS_UID = "cg819fot73mkga"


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


def stat_panel(title, x, y, w, h, query, ds_uid, unit="short", decimals=0):
    return {
        "type": "stat",
        "title": title,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "datasource": {"type": "postgres", "uid": ds_uid},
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


def timeseries_panel(title, x, y, w, h, query, ds_uid):
    return {
        "type": "table",
        "title": title,
        "gridPos": {"x": x, "y": y, "w": w, "h": 6},
        "datasource": {"type": "postgres", "uid": ds_uid},
        "targets": [
            {
                "refId": "A",
                "format": "table",
                "rawSql": query,
            }
        ],
        "fieldConfig": {
            "defaults": {},
            "overrides": [],
        },
        "options": {
            "showHeader": True,
            "cellHeight": "sm",
            "footer": {"countRows": False, "fields": ""},
        },
    }


def create_dashboard():
    dashboard = {
        "dashboard": {
            "id": None,
            "uid": "cta-overview",
            "title": "Cost Tracking Agent — Overview",
            "timezone": "browser",
            "panels": [
                stat_panel("Idle Resources Count", 0, 0, 12, 4,
                           "SELECT COUNT(*) FROM findings WHERE category = 'Idle Resource'", DS_UID),
                stat_panel("Est. Monthly Savings ($)", 12, 0, 12, 4,
                           "SELECT SUM(est_monthly_savings) FROM findings", DS_UID,
                           unit="currencyUSD", decimals=2),
                timeseries_panel("Findings by Category", 0, 4, 24, 6,
                                "SELECT category as metric, COUNT(*) as value FROM findings GROUP BY category", DS_UID),
                {
                    "type": "stat",
                    "title": "Approved vs Pending",
                    "gridPos": {"x": 0, "y": 10, "w": 24, "h": 4},
                    "datasource": {"type": "postgres", "uid": DS_UID},
                    "targets": [
                        {
                            "refId": "A",
                            "format": "table",
                            "rawSql": "SELECT COUNT(*) FROM findings WHERE approval_status = 'Approved'",
                            "instant": True,
                            "range": False,
                        },
                        {
                            "refId": "B",
                            "format": "table",
                            "rawSql": "SELECT COUNT(*) FROM findings WHERE approval_status = 'Pending Approval'",
                            "instant": True,
                            "range": False,
                        },
                    ],
                    "fieldConfig": {
                        "defaults": {
                            "unit": "short",
                            "decimals": 0,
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
                },
            ],
            "time": {"from": "now-30d", "to": "now"},
            "refresh": "30s",
        },
        "overwrite": True,
    }

    result = grafana_request("POST", "/api/dashboards/db", dashboard)
    print("Dashboard saved:", result.get("status") if result else "None")

    # Fetch and save full dashboard JSON
    full = grafana_request("GET", "/api/dashboards/uid/cta-overview")
    outdir = os.path.join(os.path.dirname(__file__), "..", "docs")
    outdir = os.path.abspath(outdir)
    with open(os.path.join(outdir, "grafana-dashboard.json"), "w") as f:
        json.dump(full, f, indent=2)
    print("Dashboard JSON saved to docs/grafana-dashboard.json")


if __name__ == "__main__":
    create_dashboard()
