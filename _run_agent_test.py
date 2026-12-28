import subprocess, time, os
proj = "/mnt/c/Users/RahulM/cost-tracking-agent"
p = subprocess.Popen(
    [proj + "/.venv/bin/python", "agent/app.py"],
    cwd=proj,
    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
)
time.sleep(6)
# check if still running
alive = p.poll() is None
print("alive after 6s:", alive)
out = ""
try:
    # read available output without blocking
    import select
    # just terminate and capture
    p.terminate()
    out, _ = p.communicate(timeout=5)
except Exception as e:
    print("term err:", e)
print("=== OUTPUT ===")
print(out[-3000:] if out else "(none)")
