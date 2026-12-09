#!/usr/bin/env python3
"""Run every runner in this directory (run_*.py except this file); exit 1 if any fails.

  pip install -r translations/openlit/tests/requirements.txt
  python3 translations/openlit/tests/run_all.py
"""
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
failed = []
for runner in sorted(HERE.glob("run_*.py")):
    if runner.name == Path(__file__).name:
        continue
    print(f"=== {runner.name}", flush=True)
    if subprocess.run([sys.executable, str(runner)]).returncode != 0:
        failed.append(runner.name)
print(f"\n{'FAILED: ' + ', '.join(failed) if failed else 'all runners passed'}")
sys.exit(1 if failed else 0)
