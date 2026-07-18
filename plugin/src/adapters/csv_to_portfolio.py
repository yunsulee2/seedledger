#!/usr/bin/env python3
"""Convert a strict creator CSV plus campaign JSON into a production SeedLedger portfolio.

The adapter materializes one immutable JSON source record per stable creator and binds
all signal evidence to the record's real SHA-256 digest. It never invents a user seed.
"""
from __future__ import annotations
import argparse, csv, json, sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from server.core import content_digest, file_sha256, trusted_claim_policy, validate_input  # noqa: E402

SIGNALS = ("audience_fit", "median_views", "median_engagement_rate", "prior_experiments")
REQUIRED_COLUMNS = {
    "candidate_id", "stable_creator_id", "platform", "handle", "follower_band",
    "audience_segment", "hook_id", "hook_text", "claim_id", "draft_caption",
    "commercial_relationship", "disclosure_text", "audience_fit", "median_views",
    "median_engagement_rate", "prior_experiments", "budget_cap", "captured_at",
}

def _read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("campaign config must be a JSON object")
    return value

def _number(raw: str, integer: bool = False) -> int | float:
    return int(raw) if integer else float(raw)

def convert(config_path: Path, csv_path: Path, output_dir: Path) -> dict[str, Any]:
    config = _read_json(config_path)
    allowed = {"schema_version", "as_of", "campaign", "claims"}
    unknown = set(config) - allowed
    if unknown:
        raise ValueError(f"unknown campaign config fields: {sorted(unknown)}")
    if config.get("schema_version") != "2.0":
        raise ValueError("campaign config schema_version must be 2.0")
    campaign = json.loads(json.dumps(config.get("campaign"), ensure_ascii=False))
    if not isinstance(campaign, dict):
        raise ValueError("campaign object required")
    if "randomization_seed" in (campaign.get("experiment") or {}):
        raise ValueError("randomization_seed is server-derived and must not be supplied")

    output_dir = output_dir.resolve()
    records_dir = output_dir / "source_records"
    records_dir.mkdir(parents=True, exist_ok=True)
    roots = list(campaign.get("allowed_input_roots") or [])
    roots.append(str(records_dir))
    campaign["allowed_input_roots"] = list(dict.fromkeys(roots))

    claims, evidence = [], []
    for requested in config.get("claims") or []:
        if not isinstance(requested, dict) or set(requested) != {"claim_id"} or not requested.get("claim_id"):
            raise ValueError("each claim request must contain only claim_id; text/approver/domain are loaded from the trusted registry")
        claim_id = requested["claim_id"]
        policy = trusted_claim_policy(campaign.get("product_id"), claim_id)
        item = {"claim_id": claim_id, "product_id": campaign.get("product_id"), "text": policy["text"], "approved": policy["approved"], "approved_at": policy["approved_at"], "approved_by": policy["approved_by"]}
        claims.append(item)
        evidence.append({
            "evidence_id": f"claim_{claim_id}_official",
            "subject_type": "product_claim",
            "subject_id": claim_id,
            "product_id": campaign.get("product_id"),
            "supports": ["claim.text"],
            "value": policy["text"],
            "content_digest": policy["content_digest"],
            "source_type": "official_product_page",
            "source_label": "trusted product policy snapshot",
            "source_ref": policy["snapshot_ref"],
            "source_sha256": policy["snapshot_sha256"],
            "url": policy["source_url"],
            "captured_at": policy["snapshot_captured_at"],
            "expires_at": None,
            "synthetic": False,
        })
        item["evidence_ids"] = [evidence[-1]["evidence_id"]]

    candidates = []
    with csv_path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        missing = REQUIRED_COLUMNS - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"CSV missing columns: {sorted(missing)}")
        seen_candidate, seen_stable = set(), set()
        for line_no, row in enumerate(reader, start=2):
            candidate_id, stable_id = row["candidate_id"].strip(), row["stable_creator_id"].strip()
            if not candidate_id or candidate_id in seen_candidate:
                raise ValueError(f"line {line_no}: candidate_id must be unique and non-empty")
            if not stable_id or stable_id in seen_stable:
                raise ValueError(f"line {line_no}: stable_creator_id must be unique and non-empty")
            seen_candidate.add(candidate_id); seen_stable.add(stable_id)
            signals = {
                "audience_fit": _number(row["audience_fit"]),
                "median_views": _number(row["median_views"], True),
                "median_engagement_rate": _number(row["median_engagement_rate"]),
                "prior_experiments": _number(row["prior_experiments"], True),
            }
            captured_at = row["captured_at"].strip()
            record = {"stable_creator_id": stable_id, "captured_at": captured_at, "signals": signals}
            record_path = records_dir / f"{stable_id}.json"
            record_path.write_text(json.dumps(record, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
            sha = file_sha256(record_path)
            links = {}
            source_types = {
                "audience_fit": "user_attested",
                "median_views": "platform_export",
                "median_engagement_rate": "platform_export",
                "prior_experiments": "experiment_log",
            }
            for field in SIGNALS:
                eid = f"creator_{stable_id}_{field}"
                links[field] = [eid]
                evidence.append({
                    "evidence_id": eid,
                    "subject_type": "creator",
                    "subject_id": stable_id,
                    "supports": [f"signals.{field}"],
                    "value": signals[field],
                    "content_digest": content_digest(signals[field]),
                    "source_type": source_types[field],
                    "source_label": f"CSV import source record: {stable_id}",
                    "source_ref": str(record_path),
                    "source_sha256": sha,
                    "url": None,
                    "captured_at": captured_at,
                    "expires_at": None,
                    "synthetic": False,
                })
            candidates.append({
                "candidate_id": candidate_id,
                "creator": {
                    "stable_creator_id": stable_id,
                    "platform": row["platform"].strip(),
                    "handle": row["handle"].strip(),
                    "follower_band": row["follower_band"].strip(),
                    "audience_segment": row["audience_segment"].strip(),
                },
                "proposal": {
                    "hook_id": row["hook_id"].strip(),
                    "hook_text": row["hook_text"].strip(),
                    "claim_id": row["claim_id"].strip(),
                    "draft_caption": row["draft_caption"].strip(),
                    "commercial_relationship": row["commercial_relationship"].strip(),
                    "disclosure_text": row["disclosure_text"].strip(),
                },
                "signals": signals,
                "signal_evidence": links,
                "budget_cap": _number(row["budget_cap"], True),
            })
    portfolio = {
        "schema_version": "2.0",
        "mode": "production",
        "as_of": config.get("as_of"),
        "campaign": campaign,
        "claims": claims,
        "evidence": evidence,
        "candidates": candidates,
    }
    return validate_input(portfolio)

def main() -> int:
    parser = argparse.ArgumentParser(description="Strict CSV to SeedLedger production portfolio adapter")
    parser.add_argument("--campaign-config", required=True)
    parser.add_argument("--candidates", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    try:
        portfolio = convert(Path(args.campaign_config), Path(args.candidates), Path(args.output_dir))
        out = Path(args.output); out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(portfolio, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"status": "OK", "output": str(out.resolve()), "candidate_count": len(portfolio["candidates"])}, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({"status": "ERROR", "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False), file=sys.stderr)
        return 2

if __name__ == "__main__":
    raise SystemExit(main())
