#!/usr/bin/env python3
"""Append-only, hash-chained decision memory."""

from __future__ import annotations

import fcntl
import json
from pathlib import Path
from typing import Any

from .core import canonical_json, digest


def _load_lines(handle) -> list[dict[str, Any]]:
    handle.seek(0)
    rows = []
    for line_number, line in enumerate(handle, 1):
        if line.strip():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"invalid decision memory JSON at line {line_number}") from exc
    return rows


def _verify_rows(rows: list[dict[str, Any]]) -> list[str]:
    previous_hash = "GENESIS"
    errors = []
    for index, row in enumerate(rows, 1):
        if row.get("sequence") != index:
            errors.append(f"line {index}: sequence mismatch")
        if row.get("previous_hash") != previous_hash:
            errors.append(f"line {index}: previous_hash mismatch")
        candidate = {key: value for key, value in row.items() if key != "entry_hash"}
        if digest(candidate) != row.get("entry_hash"):
            errors.append(f"line {index}: entry_hash mismatch")
        if digest(row.get("payload")) != row.get("payload_digest"):
            errors.append(f"line {index}: payload_digest mismatch")
        previous_hash = row.get("entry_hash")
    return errors


def append_event(path: Path, event_type: str, occurred_at: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Append one immutable event under an exclusive lock; never truncate."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        rows = _load_lines(handle)
        chain_errors = _verify_rows(rows)
        if chain_errors:
            raise ValueError(f"refusing to append to invalid decision memory: {chain_errors[0]}")
        previous_hash = rows[-1]["entry_hash"] if rows else "GENESIS"
        entry = {
            "sequence": len(rows) + 1,
            "event_type": event_type,
            "occurred_at": occurred_at,
            "payload_digest": digest(payload),
            "payload": payload,
            "previous_hash": previous_hash,
        }
        entry["entry_hash"] = digest(entry)
        handle.seek(0, 2)
        handle.write(canonical_json(entry) + "\n")
        handle.flush()
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    return entry


def append_event_once(path: Path, event_type: str, occurred_at: str, payload: dict[str, Any], unique_field: str) -> tuple[dict[str, Any], bool]:
    """Atomically append once for event_type + payload[unique_field], or return the existing event."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        rows = _load_lines(handle)
        chain_errors = _verify_rows(rows)
        if chain_errors:
            raise ValueError(f"refusing to append to invalid decision memory: {chain_errors[0]}")
        unique_value = payload.get(unique_field)
        existing = [row for row in rows if row.get("event_type") == event_type and row.get("payload", {}).get(unique_field) == unique_value]
        if existing:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            return existing[-1], False
        previous_hash = rows[-1]["entry_hash"] if rows else "GENESIS"
        entry = {"sequence": len(rows) + 1, "event_type": event_type, "occurred_at": occurred_at, "payload_digest": digest(payload), "payload": payload, "previous_hash": previous_hash}
        entry["entry_hash"] = digest(entry)
        handle.seek(0, 2); handle.write(canonical_json(entry) + "\n"); handle.flush()
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    return entry, True


def read_events(path: Path, decision_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8") as handle:
        rows = _load_lines(handle)
    if decision_id:
        rows = [row for row in rows if row.get("payload", {}).get("decision_id") == decision_id]
    return rows[-max(1, min(limit, 1000000)):]


def verify_chain(path: Path) -> dict[str, Any]:
    rows = read_events(path, limit=1000000)
    errors = _verify_rows(rows)
    previous_hash = rows[-1].get("entry_hash") if rows else "GENESIS"
    return {"valid": not errors, "event_count": len(rows), "errors": errors, "head_hash": previous_hash}
