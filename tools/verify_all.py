"""Run the shipped verification commands and retain their actual results."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

root = Path(__file__).resolve().parent.parent
sys.stdout.reconfigure(encoding="utf-8")
output = root / "验证"
output.mkdir(exist_ok=True)
steps = [
    ("core-and-desktop", [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"]),
    ("demo-export", [sys.executable, "tools/make_demo.py"]),
    ("offline-browser", [sys.executable, "tools/verify_preview.py"]),
    ("desktop-layout", [sys.executable, "tools/verify_desktop.py"]),
    ("forge-compile", [sys.executable, "tools/verify_forge.py"]),
    ("javascript-syntax", ["node", "--check", "ctm_painter/preview.js"]),
]
if "--package" in sys.argv:
    steps.extend([("windows-build", [sys.executable, "tools/build.py"]),
                  ("portable-runtime", [sys.executable, "tools/verify_portable.py"]),
                  ("native-windows-runtime", [sys.executable, "tools/verify_portable.py", "--native"])])
environment = os.environ.copy()
environment["PYTHONIOENCODING"] = "utf-8"
results = []
for name, command in steps:
    print("Running", name, flush=True)
    result = subprocess.run(command, cwd=root, env=environment, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
    (output / f"{name}.log").write_text(result.stdout, encoding="utf-8")
    results.append({"check": name, "status": "PASS" if result.returncode == 0 else "FAIL",
                    "exit_code": result.returncode})
    print(results[-1], flush=True)
    if result.returncode:
        print(result.stdout)
        break
report = {"checked_at": datetime.now().astimezone().isoformat(timespec="seconds"),
          "status": "PASS" if len(results) == len(steps) and all(r["exit_code"] == 0 for r in results) else "FAIL",
          "results": results}
(output / "verification-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(report, ensure_ascii=False, indent=2))
raise SystemExit(0 if report["status"] == "PASS" else 1)
