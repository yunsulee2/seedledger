#!/usr/bin/env python3
"""CLI for SeedLedger AX v3 trusted-policy and commit-before-reveal workflow."""
from __future__ import annotations
import argparse, json, os
from datetime import timedelta
from pathlib import Path
from server.core import ValidationError, analyze_outcome, parse_dt, run_decision
from server.memory import append_event_once, read_events, verify_chain
from server.mcp_server import (bind_outcome, execute_seeding, iso_utc,
                               public_events, trusted_server_now)

ROOT = Path(__file__).resolve().parent
DEFAULT_STATE = Path(os.environ.get("SEEDLEDGER_STATE_DIR", str(ROOT / "data/state"))).expanduser()

def load(path): return json.loads(Path(path).read_text(encoding="utf-8"))
def trusted_events(memory):
    value = verify_chain(memory)
    if not value["valid"]: raise ValidationError(["DECISION_MEMORY_INTEGRITY_FAILURE"] + value["errors"])
    return read_events(memory, limit=1_000_000)
def write(payload, path=None):
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    if path: Path(path).parent.mkdir(parents=True, exist_ok=True); Path(path).write_text(text, encoding="utf-8")
    else: print(text, end="")
def parser():
    p = argparse.ArgumentParser(description="Meditherapy SeedLedger AX v3"); sub = p.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run"); run.add_argument("--input", required=True); run.add_argument("--output"); run.add_argument("--state-dir", default=str(DEFAULT_STATE)); run.add_argument("--no-persist", action="store_true", help="production preview only; assignments and budgets remain hidden")
    demo = sub.add_parser("demo"); demo.add_argument("--output", default=str(ROOT / "examples/demo_output.json"))
    out = sub.add_parser("record-outcome"); out.add_argument("--input", required=True); out.add_argument("--output"); out.add_argument("--state-dir", default=str(DEFAULT_STATE))
    hist = sub.add_parser("history"); hist.add_argument("--state-dir", default=str(DEFAULT_STATE)); hist.add_argument("--decision-id"); hist.add_argument("--limit", type=int, default=100)
    verify = sub.add_parser("verify-memory"); verify.add_argument("--state-dir", default=str(DEFAULT_STATE))
    return p

def main():
    args = parser().parse_args()
    try:
        if args.command == "demo":
            write(run_decision(load(ROOT / "data/demo_input.json")), args.output); return 0
        memory = Path(args.state_dir) / "decision_memory.jsonl"
        events = [] if args.command == "verify-memory" else trusted_events(memory)
        if args.command == "run":
            payload = execute_seeding(load(args.input), not args.no_persist, memory, events)
            write(payload["decision"], args.output); return 0
        if args.command == "record-outcome":
            outcome = load(args.input); matches = [x for x in events if x.get("event_type") == "DECISION" and x.get("payload", {}).get("decision_id") == outcome.get("decision_id")]
            if not matches: raise ValidationError(["decision not found"])
            received = trusted_server_now(); received_iso = iso_utc(received)
            o, plan = bind_outcome(outcome, matches[-1], events, received); analysis = analyze_outcome(o, plan); decision = matches[-1]["payload"]
            committed = parse_dt(decision["server_committed_at"], "server_committed_at"); server_window_end = iso_utc(committed + timedelta(days=decision["portfolio_snapshot"]["campaign"]["attribution_window_days"]))
            analysis["server_receipt_time_gate"] = {"server_committed_at": decision["server_committed_at"], "server_window_end": server_window_end,
                                                     "server_received_at": received_iso, "passed": True,
                                                     "boundary": "prevents caller backdating only; does not authenticate result publisher or business truth"}
            payload = {"decision_id": o["decision_id"], "experiment_id": o["experiment_id"], "campaign_id": decision["campaign_id"], "product_id": decision["product_id"],
                       "server_committed_at": decision["server_committed_at"], "server_window_end": server_window_end,
                       "server_received_at": received_iso, "outcome": o, "analysis": analysis}
            entry, created = append_event_once(memory, "OUTCOME", received_iso, payload, "experiment_id")
            if not created: raise ValidationError(["FINAL_OUTCOME_ALREADY_RECORDED"])
            write({"analysis": analysis, "memory_entry": entry}, args.output); return 0
        if args.command == "history": write({"events": public_events(read_events(memory, args.decision_id, args.limit))}); return 0
        if args.command == "verify-memory":
            value = verify_chain(memory); write(value); return 0 if value["valid"] else 1
    except ValidationError as exc:
        write({"error": "VALIDATION_FAILED", "details": exc.errors}); return 2
    return 1

if __name__ == "__main__": raise SystemExit(main())
