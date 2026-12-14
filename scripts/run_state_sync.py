#!/usr/bin/env python3
"""Entrypoint for mobius-bot-state-sync (GitHub Actions)."""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(_SCRIPTS))

from state_sync_cycle import (  # noqa: E402
    DEFAULT_LEDGER_BASE_URL,
    DEFAULT_TERMINAL_CYCLE_STATE_URL,
    DEFAULT_TERMINAL_SNAPSHOT_LITE_URL,
    apply_cycle_writer_hygiene,
    build_ledger_journal_fields,
    fetch_ledger_pulse,
    fetch_terminal_operational_cycle,
    is_atlas_cycle_journal,
    merge_journal_record,
    operational_cycle_date,
    resolve_operational_cycle,
    should_refresh_ledger_fields,
)

ROOT = _SCRIPTS.parent


def main() -> int:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    cycle_path = ROOT / "cycle.json"
    with cycle_path.open() as f:
        c = json.load(f)

    snapshot_url = (
        os.environ.get("TERMINAL_SNAPSHOT_LITE_URL", "").strip()
        or str(c.get("snapshot_lite") or "").strip()
        or DEFAULT_TERMINAL_SNAPSHOT_LITE_URL
    )
    cycle_state_url = (
        os.environ.get("TERMINAL_CYCLE_STATE_URL", "").strip()
        or DEFAULT_TERMINAL_CYCLE_STATE_URL
    )
    terminal_fetch = fetch_terminal_operational_cycle(
        snapshot_url, cycle_state_url, fetched_at=now
    )
    prev = c.get("current_cycle")
    existing_date = c.get("date")
    resolution = resolve_operational_cycle(prev, terminal_fetch)

    if resolution.fail_closed:
        reason = resolution.withheld_reason or "OPERATIONAL_CYCLE_FAIL_CLOSED"
        if resolution.regression_pending:
            print(
                "::error::Terminal cycle regression pending reconciliation "
                f"(previous={prev}, terminal={terminal_fetch.cycle})"
            )
        else:
            print(f"::error::Operational cycle writer fail-closed: {reason}")
        return 1

    cycle = resolution.cycle
    if not cycle:
        print("::error::Operational cycle writer has no cycle pointer — aborting")
        return 1

    today = operational_cycle_date(resolution, existing_date=existing_date)
    if today is None:
        print("::error::Cannot derive operational cycle date without prior date")
        return 1

    base = (
        os.environ.get("LEDGER_BASE_URL", "").strip()
        or os.environ.get("LEDGER_BASE_URL_FALLBACK", "").strip()
        or DEFAULT_LEDGER_BASE_URL
    )
    fetch = fetch_ledger_pulse(base)
    ledger_fields = build_ledger_journal_fields(fetch, now)

    c["current_cycle"] = cycle
    if not resolution.stale:
        c["date"] = today.isoformat()
    c["last_updated"] = now
    c["last_state_snapshot"] = cycle
    c["operational_cycle_source"] = resolution.source
    c["operational_cycle_fetched_at"] = resolution.fetched_at
    c["operational_cycle_stale"] = resolution.stale
    if resolution.publication_age_seconds is not None:
        c["operational_cycle_publication_age_s"] = round(
            resolution.publication_age_seconds, 3
        )
    else:
        c.pop("operational_cycle_publication_age_s", None)
    if resolution.as_of:
        c["operational_cycle_as_of"] = resolution.as_of
    else:
        c.pop("operational_cycle_as_of", None)
    if resolution.withheld_reason:
        c["operational_cycle_withheld_reason"] = resolution.withheld_reason
    else:
        c.pop("operational_cycle_withheld_reason", None)

    apply_cycle_writer_hygiene(c, previous_cycle=prev, new_cycle=cycle, fetch=fetch)
    if prev != cycle and resolution.source and not resolution.stale:
        advance_note = f"Synchronized {prev} -> {cycle} from Terminal ({resolution.source})."
    elif resolution.stale:
        advance_note = (
            f"Retained operational cycle {cycle} (stale). "
            f"Terminal publication withheld: {resolution.withheld_reason}."
        )
    else:
        advance_note = f"Operational cycle {cycle} unchanged (Terminal {resolution.source})."
    note = (
        f"Auto-sync by mobius-bot (deterministic, no LLM). {advance_note} "
        + (
            "GI refreshed from ledger /pulse/state."
            if fetch.verified and fetch.snapshot and fetch.snapshot.get("gi") is not None
            else "Ledger pulse fetched; GI not updated (unreachable, absent, or null in pulse)."
        )
    )
    c["notes"] = note

    with cycle_path.open("w") as f:
        json.dump(c, f, indent=2)
        f.write("\n")

    (ROOT / "STATE" / "CYCLE.txt").write_text(cycle + "\n")

    journal_dir = ROOT / "journals" / "cycles"
    journal_dir.mkdir(parents=True, exist_ok=True)
    journal_path = journal_dir / f"{cycle}.json"

    existing = None
    if journal_path.exists():
        with journal_path.open() as f:
            existing = json.load(f)

    if existing is not None and is_atlas_cycle_journal(existing):
        print(
            "::warning::skipping ledger witness write — ATLAS cycle journal present "
            f"({journal_path.name}); Layer-1 fields must not overwrite meta/signals journal"
        )
    elif not journal_path.exists() or should_refresh_ledger_fields(existing):
        record = merge_journal_record(existing, cycle, today, ledger_fields)
        with journal_path.open("w") as f:
            json.dump(record, f, indent=2)
            f.write("\n")

    health = {
        "writer": "mobius-bot-state-sync",
        "last_run_at": now,
        "last_cycle": cycle,
        "status": "ok",
        "ledger_verified": fetch.verified,
        "ledger_witness_url": fetch.witness_url,
        "gi_attested_this_cycle": c.get("gi_attested_this_cycle", False),
        "operational_cycle_stale": resolution.stale,
    }
    if fetch.withheld_reason:
        health["ledger_withheld_reason"] = fetch.withheld_reason
    if c.get("gi_withheld_reason"):
        health["gi_withheld_reason"] = c["gi_withheld_reason"]
    if resolution.withheld_reason:
        health["operational_cycle_withheld_reason"] = resolution.withheld_reason

    with (ROOT / "STATE" / "writer-health.json").open("w") as f:
        json.dump(health, f, indent=2)
        f.write("\n")

    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write(f"cycle={cycle}\n")
            f.write(f"ledger_verified={'true' if fetch.verified else 'false'}\n")

    if not fetch.verified:
        print(f"::warning::ledger pulse not verified: {fetch.withheld_reason} ({fetch.error})")
    elif fetch.snapshot and fetch.snapshot.get("gi") is None:
        print("::warning::ledger /pulse/state returned gi=null — ledger_verified true, gi not attested in cycle.json")

    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    raise SystemExit(main())