# -*- coding: utf-8 -*-
"""Compare a second CLI export to delivered artifact hashes, ignoring manifest time."""
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
results = {}
for fmt in ("csv", "parquet"):
    folder = ROOT / "reports/round2"
    result = subprocess.run([sys.executable, "-X", "utf8", "-m", "crtds", "--config", "configs/round2_demo.yaml",
                             "export", "--format", fmt, "--output", str(folder / ("repeat_" + fmt))],
                            cwd=ROOT, capture_output=True, encoding="utf-8")
    if result.returncode:
        raise RuntimeError(result.stdout + result.stderr)
    before = json.loads((folder / fmt / "manifest.json").read_text(encoding="utf-8"))
    after = json.loads(result.stdout)
    results[fmt] = before["outputs"] == after["outputs"]
(folder / "reproducibility.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
print(results)
if not all(results.values()):
    raise SystemExit(1)
