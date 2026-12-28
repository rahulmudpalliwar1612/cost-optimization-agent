import os, sys, subprocess
venv_python = "/mnt/c/Users/RahulM/cost-tracking-agent/.venv/bin/python"
print("venv python exists:", os.path.exists(venv_python))
if os.path.exists(venv_python):
    print("version:", subprocess.run([venv_python, "--version"], capture_output=True, text=True).stdout.strip())
    r = subprocess.run([venv_python, "-c", "import fastapi; print('fastapi ok')"], capture_output=True, text=True)
    print("fastapi import rc:", r.returncode)
    print("fastapi stdout:", r.stdout)
    print("fastapi stderr:", r.stderr[:500])
