import subprocess, sys
r = subprocess.run(["/home/rahul/cta-venv/bin/pip", "install", "apscheduler", "-q"], capture_output=True, text=True, timeout=120)
print("rc:", r.returncode)
print(r.stdout[-500:])
print(r.stderr[-500:])
