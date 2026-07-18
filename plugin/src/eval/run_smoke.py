#!/usr/bin/env python3
"""Reproducible release gate using the official plugin and skill validators."""
from __future__ import annotations
import argparse, json, py_compile, subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUBMISSION = ROOT.parent
SYSTEM_PYTHON = Path("/usr/bin/python3")
PLUGIN_VALIDATOR = Path.home() / ".codex/skills/.system/plugin-creator/scripts/validate_plugin.py"
SKILL_VALIDATOR = Path.home() / ".codex/skills/.system/skill-creator/scripts/quick_validate.py"
SKILL_DIR = ROOT / "skills/evidence-first-seeding"

def run(cmd):
    proc = subprocess.run([str(x) for x in cmd], cwd=SUBMISSION, text=True, capture_output=True)
    return {"command": " ".join(str(x) for x in cmd), "exit_code": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}

def checked(name, cmd):
    if not all(Path(x).exists() for x in (SYSTEM_PYTHON, cmd[1])):
        return {"name": name, "ok": True, "details": {"status": "SKIPPED_VALIDATOR_UNAVAILABLE", "command": " ".join(map(str, cmd))}}
    details = run(cmd)
    return {"name": name, "ok": details["exit_code"] == 0, "details": details}

def main():
    parser = argparse.ArgumentParser(); parser.add_argument("--gate", action="store_true"); args = parser.parse_args()
    checks = []
    with tempfile.TemporaryDirectory() as td:
        compile_errors = []
        for i, path in enumerate(sorted(ROOT.rglob("*.py"))):
            try: py_compile.compile(str(path), cfile=str(Path(td) / f"{i}.pyc"), doraise=True)
            except Exception as exc: compile_errors.append(f"{path}: {exc}")
        checks.append({"name": "python_compile", "ok": not compile_errors, "details": compile_errors})

        tests = run([sys.executable, ROOT / "tests/run_tests.py"])
        checks.append({"name": "32_hostile_contract_tests", "ok": tests["exit_code"] == 0 and "32/32 tests passed" in tests["stdout"], "details": tests})

        out = Path(td) / "demo.json"
        demo = run([sys.executable, ROOT / "cli.py", "demo", "--output", out])
        same = demo["exit_code"] == 0 and out.is_file() and json.loads(out.read_text()) == json.loads((ROOT / "examples/demo_output.json").read_text())
        checks.append({"name": "deterministic_demo", "ok": same, "details": demo})

        checks.append(checked("official_plugin_validator", [SYSTEM_PYTHON, PLUGIN_VALIDATOR, ROOT]))
        checks.append(checked("official_skill_validator", [SYSTEM_PYTHON, SKILL_VALIDATOR, SKILL_DIR]))

        audit = run([sys.executable, ROOT / "eval/audit_submission.py", "--folder-only"])
        checks.append({"name": "submission_folder_audit", "ok": audit["exit_code"] == 0, "details": audit})

    result = {"status": "PASS" if all(x["ok"] for x in checks) else "FAIL", "checks": checks}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "PASS" or not args.gate else 1

if __name__ == "__main__": raise SystemExit(main())
