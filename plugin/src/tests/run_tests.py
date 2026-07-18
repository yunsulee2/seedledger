#!/usr/bin/env python3
"""Adversarial v3 contract tests: trust boundaries, commitment, statistics, lifecycle."""
from __future__ import annotations
import copy, csv, json, os, subprocess, sys, tempfile
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import server.core as core_module  # noqa: E402
from adapters.csv_to_portfolio import convert  # noqa: E402
from server.core import (ValidationError, allocate_largest_remainder, analyze_outcome,
                         content_digest, digest, file_sha256, parse_dt, run_decision)  # noqa: E402
from server.mcp_server import execute_seeding  # noqa: E402
from server.memory import append_event, read_events, verify_chain  # noqa: E402

FIX = ROOT / "tests" / "fixtures"
DEMO = ROOT / "data" / "demo_input.json"
TESTS = []

def test(name):
    def decorate(fn): TESTS.append((name, fn)); return fn
    return decorate

def load(path): return json.loads(Path(path).read_text(encoding="utf-8"))
def clone(value): return copy.deepcopy(value)
def expect_validation(fn, needle=None):
    try: fn()
    except ValidationError as exc:
        if needle is not None: assert any(needle in x for x in exc.errors), exc.errors
        return exc.errors
    raise AssertionError("expected ValidationError")
def row_by_stable(decision): return {x["stable_creator_id"]: x for x in decision["candidates"]}
def committed_decision(raw, prior_learning=None, tag="test"):
    context = {"commitment_id": f"commit_{tag}", "server_campaign_id": f"campaign_{tag}", "server_entropy": digest({"test_entropy": tag}), "entropy_commit": digest({"test_commit": tag})}
    return run_decision(raw, prior_learning, randomization_context=context, reveal_assignments=True)

def materialize(raw, root: Path):
    """Move creator source records under a temp allowed root and rebind real digests."""
    value = clone(raw); root = root.resolve(); root.mkdir(parents=True, exist_ok=True)
    value["campaign"]["allowed_input_roots"] = [str(root)]
    by_stable = {c["creator"]["stable_creator_id"]: c for c in value["candidates"]}
    for stable, candidate in by_stable.items():
        linked = {eid for ids in candidate["signal_evidence"].values() for eid in ids}
        evs = [e for e in value["evidence"] if e["evidence_id"] in linked]
        captured = evs[0]["captured_at"]
        path = root / f"{stable}.json"
        record = {"stable_creator_id": stable, "captured_at": captured, "signals": candidate["signals"]}
        path.write_text(json.dumps(record, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        sha = file_sha256(path)
        for evidence in evs:
            evidence["source_ref"] = str(path); evidence["source_sha256"] = sha
    return value

def outcome_for(decision, root: Path, measured_at=None, mutate_arms=None, filename="outcome.json"):
    plan = decision["experiment_plan"]
    measured = measured_at or (parse_dt(plan["window_end"], "x") + timedelta(seconds=1)).isoformat()
    arms = {
        "treatment": {"unit_ids": sorted(k for k, v in plan["assignment"].items() if v == "SEED_NOW"), "events": 0},
        "control": {"unit_ids": sorted(k for k, v in plan["assignment"].items() if v == "WAITLIST_CONTROL"), "events": 0},
    }
    if mutate_arms: mutate_arms(arms)
    source = {"decision_id": decision["decision_id"], "experiment_id": plan["experiment_id"], "measured_at": measured,
              "metric_name": plan["primary_metric"], "final": True, "arms": arms}
    path = root / filename
    path.write_text(json.dumps(source, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return {**source, "measurement_source_uri": str(path), "measurement_source_sha256": file_sha256(path)}

def mcp_batch(calls, env):
    requests = [{"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": args}} for i, name, args in calls]
    proc = subprocess.run([sys.executable, str(ROOT / "server/mcp_server.py")], input="".join(json.dumps(x) + "\n" for x in requests), text=True, capture_output=True, env=env, check=True)
    assert not proc.stderr
    return [json.loads(x) for x in proc.stdout.splitlines()]

def state_env(state_dir: Path, now: str | None = None):
    """Isolate MCP state and expose the deterministic clock only through its process gate."""
    env = os.environ.copy()
    env["SEEDLEDGER_STATE_DIR"] = str(state_dir)
    env.pop("SEEDLEDGER_MEMORY_PATH", None)
    env.pop("SEEDLEDGER_ALLOW_TEST_CLOCK", None)
    env.pop("SEEDLEDGER_TEST_NOW", None)
    if now is not None:
        env["SEEDLEDGER_ALLOW_TEST_CLOCK"] = "1"
        env["SEEDLEDGER_TEST_NOW"] = now
    return env

@test("demo_is_deterministic_labeled_and_gated_before_priority")
def _():
    raw = load(DEMO); first = run_decision(raw); second = run_decision(raw)
    assert first == second and raw["mode"] == "demo" and "합성" in raw["demo_disclosure"]
    rows = {x["candidate_id"]: x for x in first["candidates"]}
    for cid, gate in [("demo_candidate_06", "HOLD_EVIDENCE"), ("demo_candidate_07", "BLOCK_COMPLIANCE"), ("demo_candidate_08", "BLOCK_COMPLIANCE")]:
        assert rows[cid]["gate"] == gate and rows[cid]["priority"] is None and rows[cid]["gate_executed_before_priority"]

@test("claim_content_digest_mismatch_blocks")
def _():
    raw = load(FIX / "held_out_valid.json"); raw["evidence"][0]["content_digest"] = "0" * 64
    assert all(x["gate"] == "BLOCK_COMPLIANCE" for x in run_decision(raw)["candidates"])

@test("claim_exact_value_mismatch_blocks_even_with_recomputed_digest")
def _():
    raw = load(FIX / "held_out_valid.json"); raw["evidence"][0]["value"] = "다른 주장"; raw["evidence"][0]["content_digest"] = content_digest("다른 주장")
    assert all(x["gate"] == "BLOCK_COMPLIANCE" for x in run_decision(raw)["candidates"])

@test("claim_product_approval_and_approver_bindings_fail_closed")
def _():
    raw = load(FIX / "held_out_valid.json"); raw["claims"][0]["product_id"] = "wrong"; expect_validation(lambda: run_decision(raw), "product_id")
    raw = load(FIX / "held_out_valid.json"); raw["claims"][0]["approved_at"] = "2027-01-01T00:00:00+09:00"; expect_validation(lambda: run_decision(raw), "future approval")
    raw = load(FIX / "held_out_valid.json"); raw["claims"][0]["approved_by"] = ""; expect_validation(lambda: run_decision(raw), "approver")

@test("official_domain_allowlist_rejects_suffix_confusion")
def _():
    raw = load(FIX / "held_out_valid.json"); url = "https://meditherapy.co.kr.evil.example/product"
    raw["evidence"][0]["url"] = url; raw["evidence"][0]["source_ref"] = url
    assert all(x["gate"] == "BLOCK_COMPLIANCE" for x in run_decision(raw)["candidates"])
    raw = load(FIX / "held_out_valid.json"); raw["evidence"][0]["source_sha256"] = "0" * 64
    assert all(x["gate"] == "BLOCK_COMPLIANCE" for x in run_decision(raw)["candidates"])

@test("caller_cannot_self_approve_attacker_claim_domain_or_snapshot")
def _():
    raw = load(FIX / "held_out_valid.json")
    raw["campaign"]["official_claim_domains"] = ["attacker.invalid"]
    raw["claims"][0]["text"] = "공격자가 승인한 만능 치료 주장"
    raw["claims"][0]["approved_by"] = "attacker_self_approver"
    raw["evidence"][0].update({"value": raw["claims"][0]["text"], "content_digest": content_digest(raw["claims"][0]["text"]), "url": "https://attacker.invalid/product", "source_ref": "https://attacker.invalid/product", "source_sha256": "a" * 64})
    errors = expect_validation(lambda: run_decision(raw))
    assert any("unknown fields" in x for x in errors)
    raw = load(FIX / "held_out_valid.json")
    raw["claims"][0]["text"] = "공격자가 승인한 만능 치료 주장"; raw["claims"][0]["approved_by"] = "attacker_self_approver"
    raw["evidence"][0].update({"value": raw["claims"][0]["text"], "content_digest": content_digest(raw["claims"][0]["text"]), "url": "https://attacker.invalid/product", "source_ref": "https://attacker.invalid/product", "source_sha256": "a" * 64})
    errors = expect_validation(lambda: run_decision(raw))
    assert any("trusted product registry" in x for x in errors)

@test("future_evidence_rejected")
def _():
    raw = load(FIX / "held_out_valid.json"); raw["evidence"][1]["captured_at"] = "2027-01-01T00:00:00+09:00"
    expect_validation(lambda: run_decision(raw), "future evidence")

@test("creator_subject_and_value_bindings_hold")
def _():
    raw = load(FIX / "held_out_subject_mismatch.json"); decision = run_decision(raw)
    assert row_by_stable(decision)["holdout_alpha"]["gate"] == "HOLD_EVIDENCE"
    raw = load(FIX / "held_out_valid.json"); raw["candidates"][0]["signals"]["median_views"] += 1
    assert row_by_stable(run_decision(raw))["holdout_alpha"]["gate"] == "HOLD_EVIDENCE"

@test("creator_source_sha_path_and_file_content_bindings_hold")
def _():
    with tempfile.TemporaryDirectory() as td:
        raw = materialize(load(FIX / "held_out_valid.json"), Path(td))
        raw["evidence"][1]["source_sha256"] = "0" * 64
        assert row_by_stable(run_decision(raw))["holdout_alpha"]["gate"] == "HOLD_EVIDENCE"
    raw = load(FIX / "held_out_valid.json"); raw["evidence"][1]["source_ref"] = "/etc/hosts"
    assert row_by_stable(run_decision(raw))["holdout_alpha"]["gate"] == "HOLD_EVIDENCE"
    with tempfile.TemporaryDirectory() as td:
        raw = materialize(load(FIX / "held_out_valid.json"), Path(td)); path = Path(raw["evidence"][1]["source_ref"])
        record = json.loads(path.read_text()); record["signals"]["audience_fit"] = 0.01; path.write_text(json.dumps(record), encoding="utf-8")
        for e in raw["evidence"]:
            if e.get("subject_id") == "holdout_alpha": e["source_sha256"] = file_sha256(path)
        assert row_by_stable(run_decision(raw))["holdout_alpha"]["gate"] == "HOLD_EVIDENCE"

@test("stable_creator_deduplication_is_mandatory")
def _():
    raw = load(FIX / "held_out_valid.json"); raw["candidates"][1]["creator"]["stable_creator_id"] = raw["candidates"][0]["creator"]["stable_creator_id"]
    expect_validation(lambda: run_decision(raw), "unique stable ID")

@test("production_synthetic_and_negated_disclosure_fail")
def _():
    raw = load(FIX / "held_out_production_synthetic.json"); assert row_by_stable(run_decision(raw))["holdout_beta"]["gate"] == "HOLD_EVIDENCE"
    raw = load(FIX / "held_out_valid.json"); raw["candidates"][0]["proposal"]["draft_caption"] = "광고 아님, 정말 좋아요"; raw["candidates"][0]["proposal"]["disclosure_text"] = "광고"
    row = row_by_stable(run_decision(raw))["holdout_alpha"]
    assert row["gate"] == "BLOCK_COMPLIANCE" and "NEGATED_OR_CONTRADICTORY_DISCLOSURE" in row["compliance_failures"]

@test("particle_inserted_negated_disclosure_blocks")
def _():
    raw = load(FIX / "held_out_valid.json"); raw["candidates"][0]["proposal"]["draft_caption"] = "제품을 제공받지 않았습니다, 솔직 후기"; raw["candidates"][0]["proposal"]["disclosure_text"] = "제품을 제공받지 않았습니다"
    row = row_by_stable(run_decision(raw))["holdout_alpha"]
    assert row["gate"] == "BLOCK_COMPLIANCE" and "NEGATED_OR_CONTRADICTORY_DISCLOSURE" in row["compliance_failures"]

@test("medical_expression_blocked")
def _():
    assert row_by_stable(run_decision(load(FIX / "held_out_noncompliant.json")))["holdout_alpha"]["gate"] == "BLOCK_COMPLIANCE"

@test("allocation_spends_exact_total_with_caps_and_integers")
def _():
    raw = load(DEMO); d = run_decision(raw); treatment = [x for x in d["candidates"] if x["assignment"] == "SEED_NOW"]
    assert d["portfolio_status"] == "READY" and sum(x["allocated_budget"] for x in treatment) == raw["campaign"]["total_budget"]
    assert all(isinstance(x["allocated_budget"], int) and x["allocated_budget"] <= min(x["budget_cap"], int(raw["campaign"]["total_budget"] * raw["campaign"]["max_creator_share"])) for x in treatment)

@test("allocation_is_permutation_and_candidate_id_rename_invariant")
def _():
    raw = load(DEMO); base = run_decision(raw)
    perm = clone(raw); perm["candidates"].reverse(); perm["evidence"].reverse(); changed = run_decision(perm)
    renamed = clone(raw)
    for i, c in enumerate(renamed["candidates"]): c["candidate_id"] = f"renamed_{i}"
    renamed_d = run_decision(renamed)
    def contract(d): return {k: (v["assignment"], v["allocated_budget"]) for k, v in row_by_stable(d).items()}
    assert contract(base) == contract(changed) == contract(renamed_d)
    with tempfile.TemporaryDirectory() as td:
        cross_process = []
        for hash_seed in ("1", "987654"):
            out = Path(td) / f"{hash_seed}.json"; env = os.environ.copy(); env["PYTHONHASHSEED"] = hash_seed
            subprocess.run([sys.executable, str(ROOT / "cli.py"), "demo", "--output", str(out)], env=env, check=True)
            cross_process.append(contract(load(out)))
        assert cross_process == [contract(base), contract(base)]

@test("largest_remainder_is_simultaneous_and_order_independent")
def _():
    rows = [{"stable_creator_id": "z", "candidate_id": "c1", "budget_cap": 10, "priority": {"score": 1}}, {"stable_creator_id": "a", "candidate_id": "c2", "budget_cap": 10, "priority": {"score": 1}}]
    s1, a1, _ = allocate_largest_remainder(rows, 5, 1, 1); rows.reverse(); rows[0]["candidate_id"] = "renamed"
    s2, a2, _ = allocate_largest_remainder(rows, 5, 1, 1)
    assert s1 == s2 == "READY" and a1 == a2 == {"a": 3, "z": 2}

@test("infeasible_budget_exposes_no_assignment_or_plan")
def _():
    raw = load(FIX / "held_out_valid.json"); raw["campaign"]["total_budget"] = 100000
    d = committed_decision(raw, tag="infeasible_total"); assert d["portfolio_status"] == "STOP_INFEASIBLE" and d["experiment_plan"] is None and d["summary"]["allocated_budget"] == 0
    assert d["randomization_preflight"]["status"] == "STOP_INFEASIBLE_NO_COMMIT" and d["randomization_proof"]["status"] == "PREFLIGHT_STOP_NO_COMMIT"
    assert all(x["assignment"] != "SEED_NOW" for x in d["candidates"])
    raw = load(FIX / "held_out_valid.json")
    for candidate in raw["candidates"]: candidate["budget_cap"] = 300000
    d = committed_decision(raw, tag="infeasible_cap")
    assert d["portfolio_status"] == "STOP_INFEASIBLE" and "PREFLIGHT_WORST_CASE_TREATMENT_CAPS_CANNOT_ABSORB_TOTAL_BUDGET" in d["stop_reasons"]

@test("max_randomized_units_stops_without_experiment")
def _():
    raw = load(DEMO); raw["campaign"]["experiment"]["max_randomized_units"] = 2
    d = run_decision(raw); assert d["portfolio_status"] == "STOP_INFEASIBLE" and d["experiment_plan"] is None and "ELIGIBLE_UNITS_EXCEED_MAX_RANDOMIZED_UNITS" in d["stop_reasons"]

@test("canonical_seed_is_server_derived")
def _():
    raw = load(DEMO); raw["campaign"]["experiment"]["randomization_seed"] = "shop-this-seed"
    expect_validation(lambda: run_decision(raw), "unknown")
    assert run_decision(load(DEMO))["decision_contract"]["commit_before_assignment_reveal"] and run_decision(load(DEMO))["decision_contract"]["caller_campaign_id_excluded_from_seed"]

@test("underpowered_highly_significant_result_is_always_pilot_only")
def _():
    outcome = {"decision_id": "d", "experiment_id": "e", "measured_at": "2026-08-01T00:00:00Z", "metric_name": "paid_order_event", "measurement_source_uri": "/tmp/x", "measurement_source_sha256": "0" * 64, "final": True,
               "arms": {"treatment": {"unit_ids": [f"t{i}" for i in range(5)], "events": 5}, "control": {"unit_ids": [f"c{i}" for i in range(5)], "events": 0}}}
    a = analyze_outcome(outcome, {"power_status": "PILOT_ONLY_INSUFFICIENT_POWER", "alpha": .05})
    assert a["p_value"] < .05 and a["test_method"] == "fisher_exact_two_sided" and a["interpretation"] == "PILOT_ONLY_DO_NOT_CLAIM" and not a["causal_claim_allowed"]
    assert len(a["difference_interval_95_newcombe"]) == 2

@test("unbound_outcome_never_claims")
def _():
    outcome = {"decision_id": "d", "experiment_id": "e", "measured_at": "2026-08-01T00:00:00Z", "metric_name": "m", "measurement_source_uri": "/tmp/x", "measurement_source_sha256": "0" * 64, "final": True,
               "arms": {"treatment": {"unit_ids": ["t"], "events": 1}, "control": {"unit_ids": ["c"], "events": 0}}}
    assert analyze_outcome(outcome)["interpretation"] == "UNBOUND_ANALYSIS_DO_NOT_CLAIM"

@test("csv_adapter_materializes_real_sha_bound_sources")
def _():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td); base = load(FIX / "held_out_valid.json")
        config = {"schema_version": "2.0", "as_of": base["as_of"], "campaign": base["campaign"], "claims": [{"claim_id": base["claims"][0]["claim_id"]}]}
        (td / "config.json").write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
        fields = sorted(REQUIRED_CSV_COLUMNS)
        with (td / "candidates.csv").open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fields); w.writeheader()
            for c in base["candidates"]:
                w.writerow({"candidate_id": c["candidate_id"], "stable_creator_id": c["creator"]["stable_creator_id"], **{k: c["creator"][k] for k in ("platform", "handle", "follower_band", "audience_segment")}, **{k: c["proposal"][k] for k in ("hook_id", "hook_text", "claim_id", "draft_caption", "commercial_relationship", "disclosure_text")}, **c["signals"], "budget_cap": c["budget_cap"], "captured_at": "2026-06-30T09:00:00+09:00"})
        portfolio = convert(td / "config.json", td / "candidates.csv", td / "generated")
        assert portfolio["mode"] == "production" and committed_decision(portfolio, tag="csv_adapter")["portfolio_status"] == "READY"
        creator_evidence = [e for e in portfolio["evidence"] if e["subject_type"] == "creator"]
        assert all(Path(e["source_ref"]).is_file() and file_sha256(Path(e["source_ref"])) == e["source_sha256"] for e in creator_evidence)

REQUIRED_CSV_COLUMNS = {"candidate_id", "stable_creator_id", "platform", "handle", "follower_band", "audience_segment", "hook_id", "hook_text", "claim_id", "draft_caption", "commercial_relationship", "disclosure_text", "audience_fit", "median_views", "median_engagement_rate", "prior_experiments", "budget_cap", "captured_at"}

@test("memory_hash_chain_detects_tampering_and_blocks_append")
def _():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "memory.jsonl"; append_event(p, "DECISION", "2026-07-10T00:00:00Z", {"decision_id": "d"}); append_event(p, "OUTCOME", "2026-07-11T00:00:00Z", {"value": 1})
        assert verify_chain(p)["valid"] and [x["sequence"] for x in read_events(p)] == [1, 2]
        p.write_text(p.read_text().replace('"value":1', '"value":2'))
        assert not verify_chain(p)["valid"]
        try: append_event(p, "DECISION", "2026-07-12T00:00:00Z", {"decision_id": "d2"})
        except ValueError: pass
        else: raise AssertionError("tampered chain accepted append")

@test("commit_before_reveal_defeats_caller_campaign_id_assignment_search")
def _():
    with tempfile.TemporaryDirectory() as td_raw:
        td = Path(td_raw); choice0 = materialize(load(FIX / "held_out_valid.json"), td / "inputs"); choice0["campaign"]["campaign_id"] = "caller_choice_0"
        choice1 = clone(choice0); choice1["campaign"]["campaign_id"] = "caller_choice_1"
        env = state_env(td / "state")
        preview = mcp_batch([(1, "run_seeding_decision", {"portfolio": choice0, "persist": False}), (2, "run_seeding_decision", {"portfolio": choice1, "persist": False})], env)
        for line in preview:
            decision = line["result"]["structuredContent"]["decision"]
            assert decision["portfolio_status"] == "PREVIEW_COMMIT_REQUIRED" and decision["experiment_plan"] is None and decision["randomization_proof"]["assignment_revealed"] is False
            assert all(x["assignment"] != "SEED_NOW" and x["allocated_budget"] == 0 for x in decision["candidates"])
        committed = mcp_batch([(3, "run_seeding_decision", {"portfolio": choice0, "persist": True}), (4, "run_seeding_decision", {"portfolio": choice1, "persist": True}), (5, "verify_decision_memory", {})], env)
        first = committed[0]["result"]["structuredContent"]; replay = committed[1]["result"]["structuredContent"]
        assert first["committed"] and not first["replayed"] and replay["replayed"]
        assert first["decision"]["campaign_id"].startswith("campaign_") and first["decision"]["campaign_id"] == replay["decision"]["campaign_id"]
        assert first["decision"]["experiment_plan"]["assignment"] == replay["decision"]["experiment_plan"]["assignment"]
        assert first["decision"]["input_digest"] == replay["decision"]["input_digest"] and first["decision"]["randomization_proof"]["caller_campaign_id_excluded_from_seed"]
        assert committed[2]["result"]["structuredContent"]["valid"] and committed[2]["result"]["structuredContent"]["event_count"] == 2

@test("infeasible_preflight_writes_nothing_and_corrected_retry_gets_first_commit")
def _():
    with tempfile.TemporaryDirectory() as td_raw:
        td = Path(td_raw); valid = materialize(load(FIX / "held_out_valid.json"), td / "inputs")
        invalid = clone(valid); invalid["campaign"]["total_budget"] = 100000
        env = state_env(td / "state", "2026-07-10T00:00:00Z")
        stopped, empty = mcp_batch([
            (1, "run_seeding_decision", {"portfolio": invalid, "persist": True}),
            (2, "verify_decision_memory", {}),
        ], env)
        result0 = stopped["result"]["structuredContent"]
        assert result0["preflight_stopped"] and not result0["committed"] and result0["commitment"] is None
        assert result0["decision"]["randomization_proof"]["status"] == "PREFLIGHT_STOP_NO_COMMIT"
        assert result0["decision"]["experiment_plan"] is None and result0["memory_entry"] is None
        assert empty["result"]["structuredContent"]["valid"] and empty["result"]["structuredContent"]["event_count"] == 0
        committed, chain = mcp_batch([
            (3, "run_seeding_decision", {"portfolio": valid, "persist": True}),
            (4, "verify_decision_memory", {}),
        ], env)
        result1 = committed["result"]["structuredContent"]
        assert result1["committed"] and not result1["replayed"]
        assert result1["commitment"]["commit_sequence"] == 1 and result1["commitment"]["decision_sequence"] == 2
        assert chain["result"]["structuredContent"]["valid"] and chain["result"]["structuredContent"]["event_count"] == 2

        # If allocation fails unexpectedly after a valid preflight, the consumed
        # lifecycle remains replay-locked and cannot buy replacement entropy.
        fault_memory = td / "fault_state" / "decision_memory.jsonl"
        original_allocator = core_module.allocate_largest_remainder
        try:
            core_module.allocate_largest_remainder = lambda treatment, total, minimum, max_share: (
                "STOP_INFEASIBLE", {row["stable_creator_id"]: 0 for row in treatment}, ["INJECTED_POST_COMMIT_ALLOCATION_FAILURE"]
            )
            post_commit_stop = execute_seeding(valid, True, fault_memory, [])
        finally:
            core_module.allocate_largest_remainder = original_allocator
        assert post_commit_stop["committed"] and post_commit_stop["decision"]["portfolio_status"] == "STOP_INFEASIBLE"
        assert post_commit_stop["decision"]["randomization_proof"]["status"] == "POST_COMMIT_INFEASIBLE_LOCKED"
        replayed_stop = execute_seeding(valid, True, fault_memory)
        assert replayed_stop["replayed"] and replayed_stop["decision"] == post_commit_stop["decision"]
        materially_changed = clone(valid); materially_changed["campaign"]["total_budget"] += 1
        expect_validation(lambda: execute_seeding(materially_changed, True, fault_memory), "RANDOMIZATION_NAMESPACE_INPUT_CONFLICT")
        locked_events = read_events(fault_memory, limit=100)
        assert len(locked_events) == 2 and sum(event["event_type"] == "RANDOMIZATION_COMMIT" for event in locked_events) == 1

@test("one_hundred_metric_aliases_are_rejected_without_persisting_events")
def _():
    with tempfile.TemporaryDirectory() as td_raw:
        td = Path(td_raw); base = materialize(load(FIX / "held_out_valid.json"), td / "inputs")
        variants = (
            ["paid_order_event" + " " * (i + 1) for i in range(25)]
            + [" " * (i + 1) + "paid_order_event" for i in range(25)]
            + ["PAID_ORDER_EVENT" + " " * i for i in range(25)]
            + [f"paid-order-event-alias-{i}" for i in range(25)]
        )
        assert len(variants) == 100 and all(value != "paid_order_event" for value in variants)
        calls = []
        for i, value in enumerate(variants, 1):
            portfolio = clone(base)
            portfolio["campaign"]["campaign_id"] = f"metric_alias_attack_{i}"
            portfolio["campaign"]["primary_metric"] = value
            calls.append((i, "run_seeding_decision", {"portfolio": portfolio, "persist": True}))
        calls.append((101, "verify_decision_memory", {}))
        lines = mcp_batch(calls, state_env(td / "state", "2026-07-10T00:00:00Z"))
        assert all("campaign.primary_metric: exact trusted metric required" in " ".join(line["error"]["data"]) for line in lines[:100])
        integrity = lines[100]["result"]["structuredContent"]
        assert integrity["valid"] and integrity["event_count"] == 0

@test("active_namespace_excludes_presentation_metadata_and_reuses_one_entropy")
def _():
    with tempfile.TemporaryDirectory() as td_raw:
        td = Path(td_raw); base = materialize(load(FIX / "held_out_valid.json"), td / "inputs")
        variants = []
        for i in range(3):
            value = clone(base); value["campaign"]["campaign_id"] = f"caller_choice_{i}"; value["campaign"]["objective"] = f"presentation objective {i}"
            value["demo_disclosure"] = f"presentation note {i}"
            for j, evidence in enumerate(value["evidence"]): evidence["source_label"] = f"renamed source {i}-{j}"
            for j, candidate in enumerate(value["candidates"]):
                candidate["candidate_id"] = f"renamed_candidate_{i}_{j}"; candidate["creator"]["handle"] = f"renamed_handle_{i}_{j}"
                candidate["creator"]["follower_band"] = f"renamed_band_{i}_{j}"; candidate["creator"]["audience_segment"] = f"renamed_segment_{i}_{j}"
                candidate["proposal"]["hook_id"] = f"renamed_hook_{i}_{j}"
            variants.append(value)
        env = state_env(td / "state")
        calls = [(1, "run_seeding_decision", {"portfolio": base, "persist": True})]
        calls += [(i + 2, "run_seeding_decision", {"portfolio": value, "persist": True}) for i, value in enumerate(variants)]
        calls.append((9, "verify_decision_memory", {}))
        lines = mcp_batch(calls, env); first = lines[0]["result"]["structuredContent"]
        for line in lines[1:4]:
            replay = line["result"]["structuredContent"]
            assert replay["replayed"] and replay["replay_basis"] == "SAME_NAMESPACE_SAME_DECISION_INPUT_VALID_APPEND_ONLY_CHAIN"
            assert replay["decision"]["input_digest"] == first["decision"]["input_digest"]
            assert replay["decision"]["experiment_plan"]["assignment"] == first["decision"]["experiment_plan"]["assignment"]
            assert replay["commitment"]["commitment_id"] == first["commitment"]["commitment_id"]
        assert lines[4]["result"]["structuredContent"]["valid"] and lines[4]["result"]["structuredContent"]["event_count"] == 2

@test("active_lifecycle_rejects_decision_input_cohort_and_window_shopping")
def _():
    with tempfile.TemporaryDirectory() as td_raw:
        td = Path(td_raw); base = materialize(load(FIX / "held_out_valid.json"), td / "inputs")
        budget = clone(base); budget["campaign"]["total_budget"] += 1
        cohort_raw = load(FIX / "held_out_valid.json")
        old_stable = cohort_raw["candidates"][1]["creator"]["stable_creator_id"]
        new_stable = old_stable + "_changed"
        cohort_raw["candidates"][1]["creator"]["stable_creator_id"] = new_stable
        for evidence in cohort_raw["evidence"]:
            if evidence.get("subject_type") == "creator" and evidence.get("subject_id") == old_stable:
                evidence["subject_id"] = new_stable
        cohort = materialize(cohort_raw, td / "cohort_inputs")
        later_window = clone(base); later_window["as_of"] = "2026-07-15T09:00:00+09:00"
        env = state_env(td / "state")
        lines = mcp_batch([
            (1, "run_seeding_decision", {"portfolio": base, "persist": True}),
            (2, "run_seeding_decision", {"portfolio": budget, "persist": True}),
            (3, "run_seeding_decision", {"portfolio": cohort, "persist": True}),
            (4, "run_seeding_decision", {"portfolio": later_window, "persist": True}),
            (5, "verify_decision_memory", {}),
        ], env)
        assert "RANDOMIZATION_NAMESPACE_INPUT_CONFLICT" in " ".join(lines[1]["error"]["data"])
        assert "ACTIVE_RANDOMIZATION_LIFECYCLE_CONFLICT" in " ".join(lines[2]["error"]["data"])
        assert "ACTIVE_RANDOMIZATION_LIFECYCLE_CONFLICT" in " ".join(lines[3]["error"]["data"])
        assert lines[4]["result"]["structuredContent"]["valid"] and lines[4]["result"]["structuredContent"]["event_count"] == 2

@test("raw_mcp_rejects_untrusted_claim_but_holds_only_bad_creator")
def _():
    with tempfile.TemporaryDirectory() as td_raw:
        td = Path(td_raw); base = materialize(load(FIX / "held_out_valid.json"), td / "inputs")
        attacker = clone(base); attacker["claims"][0]["text"] = "공격자 자가승인 치료 문구"; attacker["claims"][0]["approved_by"] = "attacker"
        attacker["evidence"][0].update({"value": attacker["claims"][0]["text"], "content_digest": content_digest(attacker["claims"][0]["text"]), "url": "https://attacker.invalid/product", "source_ref": "https://attacker.invalid/product", "source_sha256": "a" * 64})
        one_bad_creator = clone(base); one_bad_creator["candidates"][0]["signals"]["median_views"] += 1
        env = state_env(td / "state")
        lines = mcp_batch([
            (1, "run_seeding_decision", {"portfolio": attacker, "persist": False}),
            (2, "run_seeding_decision", {"portfolio": one_bad_creator, "persist": False}),
        ], env)
        assert "trusted product registry" in " ".join(lines[0]["error"]["data"])
        rows = row_by_stable(lines[1]["result"]["structuredContent"]["decision"])
        assert rows["holdout_alpha"]["gate"] == "HOLD_EVIDENCE"
        assert all(row["gate"] == "ELIGIBLE" for stable, row in rows.items() if stable != "holdout_alpha")

@test("backdated_as_of_and_self_written_outcome_cannot_close_server_receipt_window")
def _():
    with tempfile.TemporaryDirectory() as td_raw:
        td = Path(td_raw); base = load(FIX / "held_out_valid.json"); base["as_of"] = "2026-05-01T09:00:00+09:00"
        for evidence in base["evidence"]:
            if evidence["subject_type"] == "creator": evidence["captured_at"] = "2026-04-30T08:00:00+09:00"
        portfolio = materialize(base, td / "inputs")
        portfolio["campaign"]["allowed_input_roots"].append(str(td / "results")); (td / "results").mkdir()
        env = state_env(td / "state", "2026-07-10T00:00:00Z")
        first = mcp_batch([(1, "run_seeding_decision", {"portfolio": portfolio, "persist": True})], env)[0]["result"]["structuredContent"]
        decision = first["decision"]; outcome = outcome_for(decision, td / "results", filename="self_written_backdated.json")
        assert first["commitment"]["server_committed_at"] == "2026-07-10T00:00:00+00:00"
        readback = mcp_batch([(2, "read_decision_memory", {"limit": 10})], env)[0]["result"]["structuredContent"]["events"]
        assert len(readback) == 2 and all(event["occurred_at"] == "2026-07-10T00:00:00+00:00" for event in readback)
        calls = []
        for i in range(8):
            calls.append((10 + i * 2, "run_seeding_decision", {"portfolio": portfolio, "persist": True}))
            calls.append((11 + i * 2, "record_experiment_outcome", {"outcome": outcome}))
        calls.append((99, "verify_decision_memory", {}))
        lines = mcp_batch(calls, env)
        for i in range(8):
            assert lines[i * 2]["result"]["structuredContent"]["replayed"] is True
            errors = " ".join(lines[i * 2 + 1]["error"]["data"])
            assert "OUTCOME_BEFORE_SERVER_RECEIPT_WINDOW_END" in errors and "MEASURED_AT_BEFORE_SERVER_RECEIPT_WINDOW_END" in errors
        integrity = lines[-1]["result"]["structuredContent"]
        assert integrity["valid"] and integrity["event_count"] == 2

@test("mcp_enforces_campaign_outcome_lifecycle_and_prior_learning")
def _():
    with tempfile.TemporaryDirectory() as td_raw:
        td = Path(td_raw); base = load(FIX / "held_out_valid.json"); base["as_of"] = "2026-05-01T09:00:00+09:00"
        for evidence in base["evidence"]:
            if evidence["subject_type"] == "creator": evidence["captured_at"] = "2026-04-30T08:00:00+09:00"
        portfolio = materialize(base, td / "inputs")
        portfolio["campaign"]["allowed_input_roots"].append(str(td / "results")); (td / "results").mkdir()
        initial_env = state_env(td / "state", "2026-05-01T00:00:00Z")
        initial = mcp_batch([(1, "run_seeding_decision", {"portfolio": portfolio, "persist": True})], initial_env)[0]["result"]["structuredContent"]
        decision = initial["decision"]; assert initial["committed"] and decision["portfolio_status"] == "READY"
        before = outcome_for(decision, td / "results", measured_at=portfolio["as_of"], filename="before.json")
        future = outcome_for(decision, td / "results", measured_at="2035-01-01T00:00:00Z", filename="future.json")
        bad_sha = outcome_for(decision, td / "results", filename="bad_sha.json"); bad_sha["measurement_source_sha256"] = "0" * 64
        def wrong(arms): arms["treatment"]["unit_ids"] = ["not-assigned"]
        wrong_ids = outcome_for(decision, td / "results", mutate_arms=wrong, filename="wrong_ids.json")
        good = outcome_for(decision, td / "results", filename="good.json")
        presentation_only = clone(portfolio); presentation_only["campaign"]["objective"] = "changed-after-randomization"; presentation_only["evidence"][1]["source_label"] = "renamed only"
        decision_conflict = clone(portfolio); decision_conflict["campaign"]["total_budget"] += 1
        future_lifecycle = clone(portfolio); future_lifecycle["as_of"] = "2026-05-20T09:00:00+09:00"
        next_campaign = clone(portfolio); next_campaign["campaign"]["campaign_id"] = "heldout_next_campaign"; next_campaign["campaign"]["objective"] = "next_product_learning_cycle"; next_campaign["as_of"] = "2026-06-01T09:00:00+09:00"

        # Process 1: the trusted receipt clock has not reached either attribution boundary.
        phase1 = mcp_batch([
            (2, "run_seeding_decision", {"portfolio": portfolio, "persist": True}),
            (3, "run_seeding_decision", {"portfolio": presentation_only, "persist": True}),
            (4, "run_seeding_decision", {"portfolio": decision_conflict, "persist": True}),
            (5, "run_seeding_decision", {"portfolio": future_lifecycle, "persist": True}),
            (6, "record_experiment_outcome", {"outcome": before}),
            (7, "record_experiment_outcome", {"outcome": future}),
            (8, "verify_decision_memory", {}),
        ], initial_env)
        assert phase1[0]["result"]["structuredContent"]["replayed"] is True
        assert phase1[1]["result"]["structuredContent"]["replayed"] is True
        assert "RANDOMIZATION_NAMESPACE_INPUT_CONFLICT" in " ".join(phase1[2]["error"]["data"])
        assert "ACTIVE_RANDOMIZATION_LIFECYCLE_CONFLICT" in " ".join(phase1[3]["error"]["data"])
        assert "OUTCOME_BEFORE" in " ".join(phase1[4]["error"]["data"])
        assert "FUTURE_OUTCOME" in " ".join(phase1[5]["error"]["data"])
        assert phase1[6]["result"]["structuredContent"]["event_count"] == 2

        # Process 2: advance the trusted process clock past the server-bound window.
        after_window_env = state_env(td / "state", "2026-05-16T00:00:00Z")
        phase2 = mcp_batch([
            (9, "record_experiment_outcome", {"outcome": bad_sha}),
            (10, "record_experiment_outcome", {"outcome": wrong_ids}),
            (11, "record_experiment_outcome", {"outcome": good}),
            (12, "run_seeding_decision", {"portfolio": portfolio, "persist": True}),
            (13, "record_experiment_outcome", {"outcome": good}),
            (14, "verify_decision_memory", {}),
        ], after_window_env)
        assert "SHA-256 mismatch" in " ".join(phase2[0]["error"]["data"])
        assert "unit_ids differ" in " ".join(phase2[1]["error"]["data"])
        analysis = phase2[2]["result"]["structuredContent"]["analysis"]
        assert analysis["interpretation"] == "PILOT_ONLY_DO_NOT_CLAIM" and not analysis["causal_claim_allowed"] and analysis["measurement_provenance"]["source_authenticity_verified"] is False
        assert analysis["server_receipt_time_gate"]["passed"] and analysis["server_receipt_time_gate"]["server_received_at"] == "2026-05-16T00:00:00+00:00"
        assert "does not authenticate" in analysis["server_receipt_time_gate"]["boundary"]
        assert phase2[3]["result"]["structuredContent"]["replayed"] is True
        assert "FINAL_OUTCOME_ALREADY_RECORDED" in " ".join(phase2[4]["error"]["data"])
        assert phase2[5]["result"]["structuredContent"]["event_count"] == 3

        # Process 3: only a later window can create the next lifecycle generation.
        next_env = state_env(td / "state", "2026-06-01T00:00:00Z")
        phase3 = mcp_batch([
            (15, "run_seeding_decision", {"portfolio": next_campaign, "persist": True}),
            (16, "verify_decision_memory", {}),
        ], next_env)
        next_decision = phase3[0]["result"]["structuredContent"]["decision"]; prior = next_decision["prior_learning"]
        assert prior["outcome_count"] == 1 and prior["status"] == "PRIOR_PILOT_OR_INCONCLUSIVE"
        first_scores = {k: v["priority"]["score"] for k, v in row_by_stable(decision).items() if v["priority"]}; next_scores = {k: v["priority"]["score"] for k, v in row_by_stable(next_decision).items() if v["priority"]}
        assert first_scores != next_scores and all(v["priority"]["prior_learning_adjustment"]["product_outcomes_used"] == 1 for v in row_by_stable(next_decision).values() if v["priority"])
        assert phase3[1]["result"]["structuredContent"]["valid"] and phase3[1]["result"]["structuredContent"]["event_count"] == 5

@test("manifest_mcp_schemas_and_public_sources_are_consistent")
def _():
    manifest = load(ROOT / ".codex-plugin/plugin.json"); mcp = load(ROOT / ".mcp.json")
    assert manifest["version"] == "3.0.0" and manifest["name"] in mcp["mcpServers"] and manifest["mcpServers"] == "./.mcp.json"
    production_env = mcp["mcpServers"][manifest["name"]]["env"]
    assert production_env["SEEDLEDGER_TRUSTED_PRODUCT_REGISTRY"] == "${PLUGIN_ROOT}/references/trusted_product_registry.json"
    assert "SEEDLEDGER_ALLOW_TEST_CLOCK" not in production_env and "SEEDLEDGER_TEST_NOW" not in production_env
    assert (ROOT / "skills/evidence-first-seeding/SKILL.md").is_file()
    registry = load(ROOT / "references/trusted_product_registry.json"); product = registry["products"]["meditherapy_retinal_skinbooster_cream"]
    assert product["allowed_primary_metrics"] == ["paid_order_event"]
    policy = product["approved_claims"]["claim_retinal_usage"]
    snapshot = Path(policy["snapshot_ref"].replace("${PLUGIN_ROOT}", str(ROOT))).resolve(); assert snapshot.is_file() and file_sha256(snapshot) == policy["snapshot_sha256"]
    schemas = {path.name: load(path) for path in (ROOT / "schemas").glob("*.json")}
    assert schemas["portfolio-input.schema.json"]["$defs"]["campaign"]["properties"]["primary_metric"]["enum"] == ["paid_order_event"]
    assert schemas["experiment-outcome.schema.json"]["properties"]["metric_name"]["enum"] == ["paid_order_event"]
    assert all(x["url"].startswith("https://") and x["supports"] and x["does_not_support"] for x in load(ROOT / "references/public_sources.json")["sources"])

def main():
    failures = []
    for name, fn in TESTS:
        try: fn(); print("PASS", name)
        except Exception as exc: failures.append((name, exc)); print("FAIL", name, type(exc).__name__, exc)
    print(f"\n{len(TESTS)-len(failures)}/{len(TESTS)} tests passed")
    return 1 if failures else 0

if __name__ == "__main__": raise SystemExit(main())
