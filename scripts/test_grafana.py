"""Create fresh PostgreSQL datasource and dashboard on clean Grafana."""
import json
import os
import urllib.request
import urllib.error

GRAFANA_URL = "http://localhost:3000"
AUTH = b"YWRtaW46YWRtaW4="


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


# 1. Create datasource
print("=== Creating datasource ===")
ds = {
    "name": "PostgreSQL",
    "type": "postgres",
    "access": "proxy",
    "url": "cta-postgres:5432",
    "user": "cta",
    "database": "cta_db",
    "basicAuth": False,
    "isDefault": True,
    "jsonData": {
        "sslmode": "disable",
        "postgresVersion": 1600,
        "timescaledb": False,
    },
    "secureJsonData": {
        "password": "cta_password",
    },
}
result = grafana_request("POST", "/api/datasources", ds)
print("Datasource:", result.get("message") if result else "None")
DS_UID = result["datasource"]["uid"] if result and "datasource" in result else None
print(f"DS UID: {DS_UID}")

if not DS_UID:
    print("Failed to create datasource")
    exit(1)

# 2. Verify datasource
print("\n=== Verify datasource ===")
datasources = grafana_request("GET", "/api/datasources")
if datasources:
    for ds in datasources:
        print(f"  id={ds['id']} uid={ds['uid']} name={ds['name']} database={ds.get('database')} readOnly={ds.get('readOnly')} isDefault={ds.get('isDefault')}")

# 3. Test query
print("\n=== Test query ===")
result = grafana_request("POST", "/api/ds/query",
                       {"queries": [{"refId": "A",
                                    "datasource": {"type": "postgres", "uid": DS_UID},
                                    "rawSql": "SELECT COUNT(*) AS total FROM findings",
                                    "format": "table"}]})
if result and "results" in result:
    frames = result["results"].get("A", {}).get("frames", [])
    for frame in frames:
        data = frame.get("data", {}).get("values", [])
        print(f"  Query result: {data}")
else:
    print(f"  ERROR: {result}")

# 4. Create dashboard
print("\n=== Creating dashboard ===")
dashboard = {
    "dashboard": {
        "id": None,
        "uid": "cta-final",
        "title": "Cost Tracking Agent — Overview",
        "timezone": "browser",
        "panels": [
            {
                "type": "table",
                "title": "Idle Resources Count",
                "gridPos": {"x": 0, "y": 0, "w": 12, "h": 6},
                "datasource": {"type": "postgres", "uid": DS_UID},
                "targets": [
                    {
                        "refId": "A",
                        "format": "table",
                        "rawSql": "SELECT COUNT(*) AS idle_count FROM findings WHERE category = 'Idle Resource'",
                    }
                ],
            },
            {
                "type": "table",
                "title": "Est. Monthly Savings ($)",
                "gridPos": {"x": 12, "y": 0, "w": 12, "h": 6},
                "datasource": {"type": "postgres", "uid": DS_UID},
                "targets": [
                    {
                        "refId": "A",
                        "format": "table",
                        "rawSql": "SELECT SUM(est_monthly_savings) AS total_monthly_savings FROM findings",
                    }
                ],
            },
            {
                "type": "table",
                "title": "Findings by Category",
                "gridPos": {"x": 0, "y": 6, "w": 24, "h": 8},
                "datasource": {"type": "postgres", "uid": DS_UID},
                "targets": [
                    {
                        "refId": "A",
                        "format": "table",
                        "rawSql": "SELECT category AS metric, COUNT(*) AS value FROM findings GROUP BY category",
                    }
                ],
            },
            {
                "type": "table",
                "title": "Approved vs Pending",
                "gridPos": {"x": 0, "y": 14, "w": 24, "h": 6},
                "datasource": {"type": "postgres", "uid": DS_UID},
                "targets": [
                    {
                        "refId": "A",
                        "format": "table",
                        "rawSql": "SELECT COUNT(*) AS approved FROM findings WHERE approval_status = 'Approved'",
                    },
                    {
                        "refId": "B",
                        "format": "table",
                        "rawSql": "SELECT COUNT(*) AS pending FROM findings WHERE approval_status = 'Pending Approval'",
                    },
                ],
            },
        ],
        "time": {"from": "now-30d", "to": "now"},
        "refresh": "30s",
    },
    "overwrite": True,
}

result = grafana_request("POST", "/api/dashboards/db", dashboard)
print("Dashboard:", result.get("status") if result else "None")

# 5. Save dashboard JSON
print("\n=== Saving dashboard JSON ===")
dash = grafana_request("GET", "/api/dashboards/uid/cta-final")
if dash:
    outdir = os.path.join(os.path.dirname(__file__), "..", "docs")
    outdir = os.path.abspath(outdir)
    with open(os.path.join(outdir, "grafana-dashboard.json"), "w") as f:
        json.dump(dash, f, indent=2)
    print("Saved to docs/grafana-dashboard.json")

print(f"\nDashboard URL: http://127.0.0.1:3000/d/cta-final/cost-tracking-agent-e28094-final")
