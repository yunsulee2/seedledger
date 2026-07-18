#!/usr/bin/env python3
"""Dependency-free MCP server with trusted-policy and commit-before-reveal controls."""
from __future__ import annotations
import json, os, secrets, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN_ROOT))
from server.core import (ValidationError, analyze_outcome, digest, file_sha256, parse_dt,
                         randomization_namespace, resolve_path, run_decision,
                         validate_outcome, within)  # noqa: E402
from server.memory import append_event_once, read_events, verify_chain  # noqa: E402

STATE_DIR = Path(os.environ.get("SEEDLEDGER_STATE_DIR", str(PLUGIN_ROOT / "data/state"))).expanduser().resolve()
MEMORY_PATH = Path(os.environ.get("SEEDLEDGER_MEMORY_PATH", str(STATE_DIR / "decision_memory.jsonl"))).expanduser().resolve()

def trusted_server_now() -> datetime:
    """Server receipt clock; deterministic override exists only behind an explicit process env gate."""
    if os.environ.get("SEEDLEDGER_ALLOW_TEST_CLOCK") == "1":
        raw = os.environ.get("SEEDLEDGER_TEST_NOW")
        value = parse_dt(raw, "SEEDLEDGER_TEST_NOW")
        if value is None:
            raise ValidationError(["SEEDLEDGER_TEST_NOW: valid timezone-aware server test clock required"])
        return value
    return datetime.now(timezone.utc)

def iso_utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()

def result(payload: Any) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, sort_keys=True)}], "structuredContent": payload, "isError": False}

def specs():
    return [
        {"name": "run_seeding_decision", "description": "Require the exact trusted product metric and validate raw claims against the trusted registry. A commit-free preflight proves every possible treatment subset can absorb the budget; infeasible requests write no event or entropy. Production persist=false is non-revealing. persist=true allows one COMMIT/entropy per active product+metric lifecycle; same namespace and decision input replay, while material conflicts fail closed until a final outcome and later window.", "inputSchema": {"type": "object", "required": ["portfolio"], "properties": {"portfolio": {"type": "object"}, "persist": {"type": "boolean", "default": True}}, "additionalProperties": False}},
        {"name": "record_experiment_outcome", "description": "Append one final, file-integrity-bound outcome only after both the caller-planned attribution window and the trusted server-receipt window. The server clock prevents caller backdating; SHA-256 proves file integrity but neither control authenticates the publisher or business truth.", "inputSchema": {"type": "object", "required": ["outcome"], "properties": {"outcome": {"type": "object"}}, "additionalProperties": False}},
        {"name": "read_decision_memory", "description": "Read redacted append-only COMMIT/DECISION/OUTCOME history.", "inputSchema": {"type": "object", "properties": {"decision_id": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 1000}}, "additionalProperties": False}},
        {"name": "verify_decision_memory", "description": "Verify the complete sequence and SHA-256 hash chain.", "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    ]

def learning_summary(events: list[dict[str, Any]], product_id: str) -> dict[str, Any]:
    rows = [x for x in events if x.get("event_type") == "OUTCOME" and x.get("payload", {}).get("product_id") == product_id]
    if not rows:
        return {"status": "NO_PRIOR_OUTCOMES", "outcome_count": 0, "priority_policy": "NO_PRODUCT_OUTCOME_ADJUSTMENT"}
    last = rows[-1]["payload"]["analysis"]
    validated = sum(x["payload"]["analysis"].get("causal_claim_allowed") is True for x in rows)
    return {"status": "PRIOR_VALIDATED_SIGNAL_AVAILABLE" if validated else "PRIOR_PILOT_OR_INCONCLUSIVE", "outcome_count": len(rows), "validated_outcome_count": validated, "latest_experiment_id": last["experiment_id"], "latest_interpretation": last["interpretation"], "priority_policy": "ADD_CAPPED_PRODUCT_OUTCOME_COUNT_TO_LEARNING_SATURATION"}

def all_events(memory_path: Path = MEMORY_PATH) -> list[dict[str, Any]]:
    integrity = verify_chain(memory_path)
    if not integrity["valid"]:
        raise ValidationError(["DECISION_MEMORY_INTEGRITY_FAILURE"] + integrity["errors"])
    return read_events(memory_path, limit=1_000_000)

def persisted_decisions(events):
    return [x for x in events if x.get("event_type") == "DECISION"]

def public_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    visible = json.loads(json.dumps(events, ensure_ascii=False))
    for event in visible:
        if event.get("event_type") == "RANDOMIZATION_COMMIT":
            payload = event.get("payload") or {}
            if "server_entropy" in payload:
                payload["server_entropy"] = "REDACTED_COMMITTED_SECRET"
    return visible

def _decision_for_commit(events: list[dict[str, Any]], commitment_id: str):
    matches = [x for x in persisted_decisions(events) if x.get("payload", {}).get("commitment_id") == commitment_id]
    return matches[-1] if matches else None

def _namespace_for_commit(commit: dict[str, Any]) -> dict[str, Any]:
    payload = commit.get("payload") or {}
    stored = payload.get("randomization_namespace")
    if isinstance(stored, dict) and stored.get("randomization_namespace_id"):
        return stored
    return randomization_namespace(payload["portfolio_snapshot"])

def _outcomes_for_product_metric(events: list[dict[str, Any]], product_id: str, primary_metric: str) -> list[dict[str, Any]]:
    return [x for x in events if x.get("event_type") == "OUTCOME"
            and x.get("payload", {}).get("product_id") == product_id
            and x.get("payload", {}).get("outcome", {}).get("metric_name") == primary_metric]

def _lifecycle_lock_id(product_id: str, primary_metric: str, completed_outcomes: int) -> str:
    material = {"protocol": "seedledger-lifecycle-lock-v1", "product_id": product_id,
                "primary_metric": primary_metric, "completed_outcomes": completed_outcomes}
    return "lifecycle_" + digest(material)[:24]

def _latest_lifecycle_close(events: list[dict[str, Any]], outcomes: list[dict[str, Any]]):
    closes = []
    for event in outcomes:
        payload = event.get("payload") or {}; outcome = payload.get("outcome") or {}
        measured = parse_dt(outcome.get("measured_at"), "measured_at")
        if measured: closes.append(measured)
        received = parse_dt(payload.get("server_received_at") or event.get("occurred_at"), "server_received_at")
        if received: closes.append(received)
        decision = next((x for x in persisted_decisions(events)
                         if x.get("payload", {}).get("decision_id") == payload.get("decision_id")), None)
        window_end = (((decision or {}).get("payload") or {}).get("decision") or {}).get("experiment_plan") or {}
        ended = parse_dt(window_end.get("window_end"), "window_end") if window_end.get("window_end") else None
        if ended: closes.append(ended)
    return max(closes) if closes else None

def _replay(commit_entry: dict[str, Any], decision_entry: dict[str, Any], preview: dict[str, Any]) -> dict[str, Any]:
    payload = commit_entry["payload"]
    return {"decision": decision_entry["payload"]["decision"], "memory_entry": None,
            "commitment": {"commitment_id": payload["commitment_id"], "entropy_commit": payload["entropy_commit"],
                           "server_campaign_id": payload["server_campaign_id"],
                           "server_committed_at": payload.get("server_committed_at"),
                           "randomization_namespace_id": _namespace_for_commit(commit_entry)["randomization_namespace_id"],
                           "lifecycle_generation": payload.get("lifecycle_generation")},
            "requested_client_campaign_id": preview["client_campaign_id"],
            "requested_caller_input_digest": preview["caller_input_digest"],
            "replay_basis": "SAME_NAMESPACE_SAME_DECISION_INPUT_VALID_APPEND_ONLY_CHAIN",
            "replayed": True, "committed": True, "preview_only": False}

def execute_seeding(portfolio: Any, persist: bool, memory_path: Path = MEMORY_PATH, events: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    events = all_events(memory_path) if events is None else events
    if not isinstance(portfolio, dict):
        raise ValidationError(["portfolio: object required"])
    product_id = (portfolio.get("campaign") or {}).get("product_id", "")
    learning = learning_summary(events, product_id)
    preview = run_decision(portfolio, learning, reveal_assignments=False)
    if portfolio.get("mode") == "demo":
        return {"decision": run_decision(portfolio, learning), "memory_entry": None, "commitment": None, "replayed": False, "committed": False, "preview_only": False}
    if preview["portfolio_status"] == "STOP_INFEASIBLE":
        return {"decision": preview, "memory_entry": None, "commitment": None, "replayed": False,
                "committed": False, "preview_only": not persist, "preflight_stopped": True,
                "stop_contract": "NO_COMMIT_NO_ENTROPY_CALLER_MAY_CORRECT_AND_RETRY"}
    if not persist:
        return {"decision": preview, "memory_entry": None, "commitment": None, "replayed": False, "committed": False, "preview_only": True}

    server_received_at = trusted_server_now()
    server_received_iso = iso_utc(server_received_at)
    fingerprint = preview["input_digest"]
    client_id = preview["client_campaign_id"]
    namespace = preview["randomization_proof"]["randomization_namespace"]
    namespace_id = namespace["randomization_namespace_id"]
    primary_metric = portfolio["campaign"]["primary_metric"]
    commits = [x for x in events if x.get("event_type") == "RANDOMIZATION_COMMIT"]
    same_namespace = [x for x in commits if _namespace_for_commit(x)["randomization_namespace_id"] == namespace_id]

    if same_namespace:
        commit_entry = same_namespace[-1]
        if commit_entry["payload"].get("portfolio_fingerprint") != fingerprint:
            raise ValidationError(["RANDOMIZATION_NAMESPACE_INPUT_CONFLICT: decision-affecting input changed; use a later window after the final outcome"])
        decision_entry = _decision_for_commit(events, commit_entry["payload"]["commitment_id"])
        if decision_entry:
            return _replay(commit_entry, decision_entry, preview)
    else:
        outcomes = _outcomes_for_product_metric(events, product_id, primary_metric)
        generation = len(outcomes)
        lifecycle_lock_id = _lifecycle_lock_id(product_id, primary_metric, generation)
        same_generation = [x for x in commits if x.get("payload", {}).get("lifecycle_lock_id") == lifecycle_lock_id]
        if same_generation:
            locked = same_generation[-1]
            locked_namespace = _namespace_for_commit(locked)["randomization_namespace_id"]
            if locked_namespace != namespace_id:
                raise ValidationError(["ACTIVE_RANDOMIZATION_LIFECYCLE_CONFLICT: final outcome required before changing cohort or measurement window"])
            if locked["payload"].get("portfolio_fingerprint") != fingerprint:
                raise ValidationError(["RANDOMIZATION_NAMESPACE_INPUT_CONFLICT: decision-affecting input changed"])
            commit_entry = locked
        else:
            latest_close = _latest_lifecycle_close(events, outcomes)
            window_start = parse_dt(namespace["window_start"], "window_start")
            if latest_close and window_start <= latest_close:
                raise ValidationError(["NEW_EXPERIMENT_REQUIRES_WINDOW_START_AFTER_FINAL_OUTCOME"])
            server_entropy = secrets.token_hex(32)
            entropy_commit = digest({"protocol": "seedledger-commit-reveal-v3", "server_entropy": server_entropy})
            server_campaign_id = "campaign_" + digest({"randomization_namespace_id": namespace_id, "portfolio_fingerprint": fingerprint, "server_entropy": server_entropy})[:20]
            commitment_id = "commit_" + digest({"randomization_namespace_id": namespace_id, "portfolio_fingerprint": fingerprint, "entropy_commit": entropy_commit, "server_campaign_id": server_campaign_id})[:20]
            commit_payload = {"commitment_id": commitment_id, "randomization_namespace": namespace,
                              "lifecycle_lock_id": lifecycle_lock_id, "lifecycle_generation": generation,
                              "portfolio_fingerprint": fingerprint, "client_campaign_id": client_id,
                              "product_id": product_id, "primary_metric": primary_metric,
                              "server_campaign_id": server_campaign_id, "entropy_commit": entropy_commit,
                              "server_entropy": server_entropy, "portfolio_snapshot": portfolio,
                              "server_committed_at": server_received_iso,
                              "prior_learning": learning, "caller_campaign_id_excluded_from_seed": True,
                              "presentation_only_metadata_excluded_from_fingerprint": True,
                              "assignment_disclosed": False}
            commit_entry, _ = append_event_once(memory_path, "RANDOMIZATION_COMMIT", server_received_iso, commit_payload, "lifecycle_lock_id")
            returned_namespace = _namespace_for_commit(commit_entry)["randomization_namespace_id"]
            if returned_namespace != namespace_id:
                raise ValidationError(["ACTIVE_RANDOMIZATION_LIFECYCLE_CONFLICT: concurrent commit already locked this lifecycle"])
            if commit_entry["payload"].get("portfolio_fingerprint") != fingerprint:
                raise ValidationError(["RANDOMIZATION_NAMESPACE_INPUT_CONFLICT: concurrent decision-affecting input already committed"])

    decision_entry = _decision_for_commit(events, commit_entry["payload"]["commitment_id"])
    if decision_entry:
        return _replay(commit_entry, decision_entry, preview)

    if "server_entropy" not in commit_entry["payload"]:
        raise ValidationError(["RANDOMIZATION_COMMIT_MISSING_SERVER_ENTROPY"])
    if commit_entry["payload"].get("portfolio_fingerprint") != fingerprint:
        raise ValidationError(["RANDOMIZATION_NAMESPACE_INPUT_CONFLICT"])

    commit_payload = commit_entry["payload"]
    committed_portfolio = commit_payload["portfolio_snapshot"]
    context = {"commitment_id": commit_payload["commitment_id"], "server_campaign_id": commit_payload["server_campaign_id"],
               "server_entropy": commit_payload["server_entropy"], "entropy_commit": commit_payload["entropy_commit"],
               "randomization_namespace_id": _namespace_for_commit(commit_entry)["randomization_namespace_id"]}
    committed_learning = commit_payload.get("prior_learning", learning)
    decision = run_decision(committed_portfolio, committed_learning, randomization_context=context, reveal_assignments=True)
    decision_payload = {"decision_id": decision["decision_id"], "commitment_id": context["commitment_id"],
                        "campaign_id": decision["campaign_id"], "client_campaign_id": committed_portfolio["campaign"]["campaign_id"],
                        "product_id": decision["product_id"], "primary_metric": committed_portfolio["campaign"]["primary_metric"],
                        "input_digest": decision["input_digest"], "randomization_namespace": _namespace_for_commit(commit_entry),
                        "server_committed_at": commit_payload.get("server_committed_at"),
                        "server_decided_at": server_received_iso,
                        "lifecycle_lock_id": commit_payload.get("lifecycle_lock_id"),
                        "lifecycle_generation": commit_payload.get("lifecycle_generation"),
                        "portfolio_snapshot": committed_portfolio, "decision": decision}
    decision_entry, decision_created = append_event_once(memory_path, "DECISION", server_received_iso, decision_payload, "commitment_id")
    final_decision = decision_entry["payload"]["decision"]
    return {"decision": final_decision, "memory_entry": decision_entry if decision_created else None,
            "commitment": {"commitment_id": context["commitment_id"], "entropy_commit": context["entropy_commit"],
                           "server_campaign_id": context["server_campaign_id"],
                           "server_committed_at": commit_payload.get("server_committed_at"),
                           "randomization_namespace_id": context["randomization_namespace_id"],
                           "lifecycle_generation": commit_payload.get("lifecycle_generation"),
                           "commit_sequence": commit_entry["sequence"], "decision_sequence": decision_entry["sequence"]},
            "replayed": not decision_created, "committed": True, "preview_only": False}

def bind_outcome(outcome: dict[str, Any], decision_event: dict[str, Any], events: list[dict[str, Any]], server_received_at: datetime | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    o = validate_outcome(outcome); payload = decision_event["payload"]; decision = payload["decision"]; portfolio = payload["portfolio_snapshot"]; plan = decision.get("experiment_plan"); errors = []
    server_now = server_received_at or trusted_server_now(); measured_at = parse_dt(o["measured_at"], "measured_at")
    commit_event = next((x for x in events if x.get("event_type") == "RANDOMIZATION_COMMIT" and x.get("payload", {}).get("commitment_id") == payload.get("commitment_id")), None)
    server_committed_raw = payload.get("server_committed_at") or ((commit_event or {}).get("payload") or {}).get("server_committed_at")
    server_committed_at = parse_dt(server_committed_raw, "server_committed_at")
    server_window_end = server_committed_at + timedelta(days=portfolio["campaign"]["attribution_window_days"]) if server_committed_at else None
    if not server_committed_at: errors.append("TRUSTED_SERVER_COMMIT_TIME_MISSING")
    if decision.get("portfolio_status") != "READY" or not plan: errors.append("decision has no executable experiment")
    if any(x.get("event_type") == "OUTCOME" and x.get("payload", {}).get("experiment_id") == o["experiment_id"] for x in events): errors.append("FINAL_OUTCOME_ALREADY_RECORDED")
    if o["decision_id"] != decision["decision_id"] or o["experiment_id"] != (plan or {}).get("experiment_id"): errors.append("decision_id/experiment_id mismatch")
    if o["metric_name"] != (plan or {}).get("primary_metric"): errors.append("metric_name differs from preregistered primary metric")
    if plan and measured_at < parse_dt(plan["window_end"], "window_end"): errors.append("OUTCOME_BEFORE_ATTRIBUTION_WINDOW_END")
    if server_window_end and server_now < server_window_end: errors.append("OUTCOME_BEFORE_SERVER_RECEIPT_WINDOW_END")
    if server_window_end and measured_at < server_window_end: errors.append("MEASURED_AT_BEFORE_SERVER_RECEIPT_WINDOW_END")
    if measured_at > server_now: errors.append("FUTURE_OUTCOME_FORBIDDEN")
    if plan:
        expected_t = {x for x, value in plan["assignment"].items() if value == "SEED_NOW"}; expected_c = {x for x, value in plan["assignment"].items() if value == "WAITLIST_CONTROL"}
        actual_t = set(o["arms"]["treatment"]["unit_ids"]); actual_c = set(o["arms"]["control"]["unit_ids"])
        if actual_t != expected_t: errors.append("treatment unit_ids differ from randomized assignment")
        if actual_c != expected_c: errors.append("control unit_ids differ from randomized assignment")
        if actual_t & actual_c: errors.append("assigned unit IDs overlap")
    path = resolve_path(o["measurement_source_uri"]); roots = [resolve_path(x) for x in portfolio["campaign"]["allowed_input_roots"]]
    if not within(path, roots): errors.append("measurement result file outside preregistered allowed_input_roots")
    elif not path.is_file(): errors.append("measurement result file missing")
    elif file_sha256(path) != o["measurement_source_sha256"]: errors.append("measurement result file SHA-256 mismatch")
    else:
        try: source = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError): errors.append("measurement result file invalid JSON")
        else:
            expected = {key: o[key] for key in ("decision_id", "experiment_id", "measured_at", "metric_name", "final", "arms")}
            if source != expected: errors.append("measurement result file content differs from submitted final outcome")
    if errors: raise ValidationError(errors)
    return o, plan

def call(name: str, args: dict[str, Any]):
    events = all_events()
    if name == "run_seeding_decision":
        return result(execute_seeding(args.get("portfolio"), args.get("persist", True), MEMORY_PATH, events))
    if name == "record_experiment_outcome":
        outcome = args.get("outcome"); decision_id = outcome.get("decision_id") if isinstance(outcome, dict) else None
        matching = [x for x in persisted_decisions(events) if x.get("payload", {}).get("decision_id") == decision_id]
        if not matching: raise ValidationError(["decision_id not found in persisted memory"])
        server_received_at = trusted_server_now(); server_received_iso = iso_utc(server_received_at)
        o, plan = bind_outcome(outcome, matching[-1], events, server_received_at); analysis = analyze_outcome(o, plan); decision_payload = matching[-1]["payload"]
        server_committed_at = parse_dt(decision_payload["server_committed_at"], "server_committed_at")
        server_window_end = iso_utc(server_committed_at + timedelta(days=decision_payload["portfolio_snapshot"]["campaign"]["attribution_window_days"]))
        analysis["server_receipt_time_gate"] = {"server_committed_at": decision_payload["server_committed_at"], "server_window_end": server_window_end,
                                                 "server_received_at": server_received_iso, "passed": True,
                                                 "boundary": "prevents caller backdating only; does not authenticate result publisher or business truth"}
        event = {"decision_id": o["decision_id"], "experiment_id": o["experiment_id"], "campaign_id": decision_payload["campaign_id"], "product_id": decision_payload["product_id"],
                 "server_committed_at": decision_payload["server_committed_at"], "server_window_end": server_window_end,
                 "server_received_at": server_received_iso, "outcome": o, "analysis": analysis}
        entry, created = append_event_once(MEMORY_PATH, "OUTCOME", server_received_iso, event, "experiment_id")
        if not created: raise ValidationError(["FINAL_OUTCOME_ALREADY_RECORDED"])
        return result({"analysis": analysis, "memory_entry": entry})
    if name == "read_decision_memory":
        return result({"events": public_events(read_events(MEMORY_PATH, args.get("decision_id"), args.get("limit", 100)))})
    if name == "verify_decision_memory": return result(verify_chain(MEMORY_PATH))
    raise ValidationError([f"unknown tool: {name}"])

def handle(req):
    rid = req.get("id"); method = req.get("method")
    if rid is None: return None
    if method == "initialize": payload = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {"listChanged": False}}, "serverInfo": {"name": "meditherapy-seedledger-ax", "version": "3.0.0"}}
    elif method == "ping": payload = {}
    elif method == "tools/list": payload = {"tools": specs()}
    elif method == "tools/call":
        params = req.get("params") or {}; payload = call(params.get("name", ""), params.get("arguments") or {})
    else: return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "Method not found"}}
    return {"jsonrpc": "2.0", "id": rid, "result": payload}

def main():
    for line in sys.stdin:
        if not line.strip(): continue
        rid = None
        try:
            req = json.loads(line); rid = req.get("id"); response = handle(req)
        except ValidationError as exc: response = {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "Input validation failed", "data": exc.errors}}
        except Exception as exc: response = {"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": f"{type(exc).__name__}: {exc}"}}
        if response is not None: print(json.dumps(response, ensure_ascii=False, separators=(",", ":")), flush=True)
    return 0

if __name__ == "__main__": raise SystemExit(main())
