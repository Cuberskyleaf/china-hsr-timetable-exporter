# -*- coding: utf-8 -*-
"""Record offline acceptance evidence without modifying legacy project data."""
from pathlib import Path
import hashlib
import importlib.metadata
import json
import sqlite3
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
BACKUP = ROOT / "backups/pre_crtds_20261023_160720"


def run():
    report_dir = ROOT / "reports"
    report_dir.mkdir(exist_ok=True)
    results = {"scope": "First-round offline foundation; synthetic data only", "python": sys.version,
               "packages": {name: importlib.metadata.version(name) for name in
                            ("typer", "rich", "pydantic", "PyYAML", "duckdb", "pytest")}}
    commands = {
        "new_tests": [sys.executable, "-X", "utf8", "-m", "pytest", "tests/crtds", "-q"],
        "legacy_tests": [sys.executable, "-X", "utf8", "-m", "unittest", "discover", "-s", "tests", "-v"],
        "cli_sources": [sys.executable, "-X", "utf8", "-m", "crtds", "sources", "list"],
        "cli_jobs": [sys.executable, "-X", "utf8", "-m", "crtds", "jobs", "status"],
    }
    for label, command in commands.items():
        result = subprocess.run(command, cwd=ROOT, capture_output=True, encoding="utf-8", errors="replace")
        (report_dir / (label + ".txt")).write_text(result.stdout + result.stderr, encoding="utf-8")
        results[label] = {"exit_code": result.returncode, "log": label + ".txt"}
    manifest = json.loads((BACKUP / "manifest.json").read_text(encoding="utf-8"))
    changed = []
    for name, digest in manifest.items():
        path = ROOT / name
        if path.suffix == ".py" or path.name in ("AGENTS.md", "requirements.txt"):
            if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                changed.append(name)
    results["legacy_source_changes"] = changed
    results["legacy_databases"] = {}
    for source, backup in ((ROOT / "高铁数据_v2.db", BACKUP / "root_database.db"),
                           (ROOT / "dist/高铁数据_v2.db", BACKUP / "dist_database.db")):
        if not backup.exists():
            continue
        # SQL values compared to the consistent pre-development backup, not raw WAL bytes.
        current = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)
        saved = sqlite3.connect(backup.as_uri() + "?mode=ro", uri=True)
        try:
            schema = current.execute("SELECT name,sql FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
            before = saved.execute("SELECT name,sql FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
            same = schema == before
            for table, _ in schema:
                escaped = '"' + table.replace('"', '""') + '"'
                same = same and current.execute(f"SELECT * FROM {escaped} ORDER BY rowid").fetchall() == saved.execute(f"SELECT * FROM {escaped} ORDER BY rowid").fetchall()
            results["legacy_databases"][str(source.relative_to(ROOT))] = {
                "unchanged": same, "backup_integrity": saved.execute("PRAGMA integrity_check").fetchone()[0]}
        finally:
            current.close()
            saved.close()
    results["source_hashes"] = {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
                                for path in sorted((ROOT / "src/crtds").glob("*.py"))}
    results["fixture_sha256"] = hashlib.sha256((ROOT / "tests/fixtures/sample.json").read_bytes()).hexdigest()
    results["config_sha256"] = hashlib.sha256((ROOT / "configs/default.yaml").read_bytes()).hexdigest()
    results["passed"] = (all(results[key]["exit_code"] == 0 for key in commands) and not changed
                         and all(value["unchanged"] and value["backup_integrity"] == "ok"
                                 for value in results["legacy_databases"].values()))
    (report_dir / "first_round_validation.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: value for key, value in results.items() if key != "source_hashes"}, ensure_ascii=False, indent=2))
    return 0 if results["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(run())
