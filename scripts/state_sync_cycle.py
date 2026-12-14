#!/usr/bin/env python3
"""
Layer-1 deterministic cycle writer logic (mobius-bot-state-sync).

Quorum / sentinel verification is out of scope — this module only witnesses
Civic Ledger /pulse/state (and optional /health) for journals/cycles/*.json.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any

DEFAULT_LEDGER_BASE_URL = "https://civic-protocol-core-ledger.onrender.com"
DEFAULT_TERMINAL_SNAPSHOT_LITE_URL = (
    "https://mobius-civic-ai-terminal.vercel.app/api/terminal/snapshot-lite"
)
DEFAULT_TERMINAL_CYCLE_STATE_URL = (
    "https://raw.githubusercontent.com/kaizencycle/mobius-civic-ai-terminal/"
    "main/ledger/cycle-state.json"
)

ANCHOR_CYCLE = 288
ANCHOR_DATE = date(2026, 4, 21)

# Terminal publish-cycle-state cron is */10; federation consumer SLA (seconds).
DEFAULT_TERMINAL_PUBLICATION_MAX_AGE_S = 900
MAX_PUBLICATION_CLOCK_SKEW_S = 120

# Replaced wholesale on each ledger refresh (avoids stale failure fields after retry).
LEDGER_JOURNAL_KEYS = (
    "ledger_verified",
    "ledger_snapshot",
    "ledger_snapshot_at",
    "ledger_witness_url",
    "ledger_gi_attested",
    "ledger_withheld_reason",
    "ledger_gi_withheld_reason",
    "ledger_fetch_error",
    "ledger_health_ephemeral",
)


@dataclass
class TerminalCycleFetchResult:
    verified: bool
    cycle: str | None
    source: str | None
    as_of: str | None
    fetched_at: str
    withheld_reason: str | None
    error: str | None
    payload: dict[str, Any] | None


@dataclass
class OperationalCycleResolution:
    cycle: str | None
    stale: bool
    regression_pending: bool
    fail_closed: bool
    withheld_reason: str | None
    source: str | None
    as_of: str | None
    fetched_at: str
    publication_age_seconds: float | None


@dataclass
class LedgerFetchResult:
    verified: bool
    withheld_reason: str | None
    snapshot: dict[str, Any] | None
    health: dict[str, Any] | None
    witness_url: str | None
    error: str | None


def compute_cycle_id(today: date | None = None) -> str:
    """Calendar fallback only — federation writers must prefer Terminal publication."""
    today = today or datetime.now(timezone.utc).date()
    cycle_n = ANCHOR_CYCLE + (today - ANCHOR_DATE).days
    return f"C-{cycle_n}"


def cycle_number(cycle_id: str | None) -> int | None:
    if not cycle_id:
        return None
    m = re.match(r"^C-(\d+)$", cycle_id.strip())
    return int(m.group(1)) if m else None


def _http_json(url: str, timeout: float = 15.0) -> dict[str, Any]:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        payload = json.load(r)
    if not isinstance(payload, dict):
        raise json.JSONDecodeError("expected JSON object", url, 0)
    return payload


def _parse_publication_ts(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _validate_snapshot_lite(body: dict[str, Any]) -> tuple[str | None, str | None]:
    if body.get("ok") is False:
        return None, "SNAPSHOT_LITE_NOT_OK"
    cycle = body.get("cycle") or body.get("scan_cycle")
    if not cycle or cycle_number(str(cycle)) is None:
        return None, "SNAPSHOT_LITE_CYCLE_MISSING"
    schema = body.get("schema_version")
    if schema is not None and schema != "MOBIUS_SNAPSHOT_LITE_1":
        return None, "SNAPSHOT_LITE_SCHEMA_MISMATCH"
    as_of = body.get("timestamp")
    if not as_of:
        return None, "PUBLICATION_TIMESTAMP_MISSING"
    return str(cycle), str(as_of)


def _validate_cycle_state_v2(body: dict[str, Any]) -> tuple[str | None, str | None]:
    if body.get("schema") != "MOBIUS_CYCLE_STATE_V2":
        return None, "CYCLE_STATE_SCHEMA_MISMATCH"
    cycle = body.get("cycle")
    if not cycle or cycle_number(str(cycle)) is None:
        return None, "CYCLE_STATE_CYCLE_MISSING"
    as_of = body.get("as_of") or body.get("fetched_at")
    if not as_of:
        return None, "PUBLICATION_TIMESTAMP_MISSING"
    return str(cycle), str(as_of)


def _publication_freshness(
    as_of: str,
    *,
    fetched_at: str,
    max_age_s: float,
) -> tuple[bool, str | None, float | None]:
    pub = _parse_publication_ts(as_of)
    now = _parse_publication_ts(fetched_at)
    if pub is None or now is None:
        return False, "PUBLICATION_TIMESTAMP_INVALID", None
    age = (now - pub).total_seconds()
    if age < -MAX_PUBLICATION_CLOCK_SKEW_S:
        return False, "PUBLICATION_TIMESTAMP_FUTURE", age
    if age > max_age_s:
        return False, "PUBLICATION_STALE", age
    return True, None, age


def fetch_terminal_operational_cycle(
    snapshot_lite_url: str,
    cycle_state_url: str,
    *,
    timeout: float = 15.0,
    fetched_at: str | None = None,
    max_age_s: float | None = None,
) -> TerminalCycleFetchResult:
    """Resolve operational Cycle from Terminal snapshot-lite, then cycle-state mirror."""
    fetched_at = fetched_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    max_age_s = (
        float(max_age_s)
        if max_age_s is not None
        else float(os.environ.get("TERMINAL_PUBLICATION_MAX_AGE_SECONDS") or DEFAULT_TERMINAL_PUBLICATION_MAX_AGE_S)
    )
    snap_url = (snapshot_lite_url or "").strip() or DEFAULT_TERMINAL_SNAPSHOT_LITE_URL
    state_url = (cycle_state_url or "").strip() or DEFAULT_TERMINAL_CYCLE_STATE_URL
    last_error = "all sources failed"

    for label, url, validator in (
        ("snapshot-lite", snap_url, _validate_snapshot_lite),
        ("cycle-state-json", state_url, _validate_cycle_state_v2),
    ):
        if not url:
            continue
        try:
            body = _http_json(url, timeout=timeout)
        except (
            urllib.error.URLError,
            urllib.error.HTTPError,
            json.JSONDecodeError,
            TimeoutError,
            OSError,
        ) as e:
            last_error = str(e)[:500]
            continue
        cycle, as_of = validator(body)
        if not cycle:
            last_error = as_of or f"invalid {label} payload"
            continue
        fresh, fresh_reason, _age = _publication_freshness(
            as_of, fetched_at=fetched_at, max_age_s=max_age_s
        )
        if not fresh:
            last_error = fresh_reason or "publication not fresh"
            continue
        return TerminalCycleFetchResult(
            verified=True,
            cycle=cycle,
            source=label,
            as_of=as_of,
            fetched_at=fetched_at,
            withheld_reason=None,
            error=None,
            payload=body,
        )

    withheld = "TERMINAL_CYCLE_UNREACHABLE"
    if last_error in (
        "PUBLICATION_STALE",
        "PUBLICATION_TIMESTAMP_MISSING",
        "PUBLICATION_TIMESTAMP_INVALID",
        "PUBLICATION_TIMESTAMP_FUTURE",
    ):
        withheld = last_error

    return TerminalCycleFetchResult(
        verified=False,
        cycle=None,
        source=None,
        as_of=None,
        fetched_at=fetched_at,
        withheld_reason=withheld,
        error=last_error,
        payload=None,
    )


def resolve_operational_cycle(
    previous_cycle: str | None,
    terminal: TerminalCycleFetchResult,
    *,
    max_age_s: float | None = None,
) -> OperationalCycleResolution:
    """Apply Terminal-backed operational Cycle; never invent or locally increment."""
    fetched_at = terminal.fetched_at
    pub_age: float | None = None
    if terminal.verified and terminal.cycle and terminal.as_of:
        fresh, fresh_reason, pub_age = _publication_freshness(
            terminal.as_of,
            fetched_at=fetched_at,
            max_age_s=float(
                max_age_s
                if max_age_s is not None
                else float(
                    os.environ.get("TERMINAL_PUBLICATION_MAX_AGE_SECONDS")
                    or DEFAULT_TERMINAL_PUBLICATION_MAX_AGE_S
                )
            ),
        )
        if not fresh:
            terminal = TerminalCycleFetchResult(
                verified=False,
                cycle=terminal.cycle,
                source=terminal.source,
                as_of=terminal.as_of,
                fetched_at=fetched_at,
                withheld_reason=fresh_reason,
                error=fresh_reason,
                payload=terminal.payload,
            )

    if terminal.verified and terminal.cycle:
        prev_n = cycle_number(previous_cycle)
        new_n = cycle_number(terminal.cycle)
        if prev_n is not None and new_n is not None and new_n < prev_n:
            return OperationalCycleResolution(
                cycle=previous_cycle,
                stale=True,
                regression_pending=True,
                fail_closed=True,
                withheld_reason="CYCLE_REGRESSION_PENDING_RECONCILIATION",
                source=terminal.source,
                as_of=terminal.as_of,
                fetched_at=terminal.fetched_at,
                publication_age_seconds=pub_age,
            )
        return OperationalCycleResolution(
            cycle=terminal.cycle,
            stale=False,
            regression_pending=False,
            fail_closed=False,
            withheld_reason=None,
            source=terminal.source,
            as_of=terminal.as_of,
            fetched_at=terminal.fetched_at,
            publication_age_seconds=pub_age,
        )

    if previous_cycle:
        return OperationalCycleResolution(
            cycle=previous_cycle,
            stale=True,
            regression_pending=False,
            fail_closed=False,
            withheld_reason=terminal.withheld_reason or "TERMINAL_CYCLE_UNREACHABLE",
            source=None,
            as_of=None,
            fetched_at=terminal.fetched_at,
            publication_age_seconds=None,
        )

    return OperationalCycleResolution(
        cycle=None,
        stale=True,
        regression_pending=False,
        fail_closed=True,
        withheld_reason=terminal.withheld_reason or "TERMINAL_CYCLE_UNREACHABLE",
        source=None,
        as_of=None,
        fetched_at=terminal.fetched_at,
        publication_age_seconds=None,
    )


def operational_cycle_date(
    resolution: OperationalCycleResolution,
    *,
    existing_date: str | None = None,
) -> date | None:
    if resolution.stale and existing_date:
        try:
            return date.fromisoformat(existing_date[:10])
        except ValueError:
            pass
    if resolution.as_of and not resolution.stale:
        parsed = _parse_publication_ts(resolution.as_of)
        if parsed:
            return parsed.date()
    if existing_date and not resolution.stale:
        try:
            return date.fromisoformat(existing_date[:10])
        except ValueError:
            pass
    return None


def fetch_ledger_pulse(base_url: str, timeout: float = 15.0) -> LedgerFetchResult:
    base = (base_url or "").strip().rstrip("/")
    if not base:
        return LedgerFetchResult(
            verified=False,
            withheld_reason="LEDGER_URL_UNCONFIGURED",
            snapshot=None,
            health=None,
            witness_url=None,
            error="LEDGER_BASE_URL empty",
        )

    pulse_url = f"{base}/pulse/state"
    health_url = f"{base}/health"
    snapshot: dict[str, Any] | None = None
    health: dict[str, Any] | None = None

    try:
        with urllib.request.urlopen(pulse_url, timeout=timeout) as r:
            snapshot = json.load(r)
    except (
        urllib.error.URLError,
        urllib.error.HTTPError,
        json.JSONDecodeError,
        TimeoutError,
        OSError,
    ) as e:
        return LedgerFetchResult(
            verified=False,
            withheld_reason="LEDGER_PULSE_UNREACHABLE",
            snapshot=None,
            health=None,
            witness_url=pulse_url,
            error=str(e)[:500],
        )

    try:
        with urllib.request.urlopen(health_url, timeout=timeout) as r:
            health = json.load(r)
    except (urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError, TimeoutError):
        health = None

    return LedgerFetchResult(
        verified=True,
        withheld_reason=None,
        snapshot=snapshot,
        health=health,
        witness_url=pulse_url,
        error=None,
    )


def is_atlas_cycle_journal(data: dict[str, Any] | None) -> bool:
    """Full ATLAS/issue-compiled journal (meta/signals/seal) — not Layer-1 writer stub."""
    return bool(data and isinstance(data.get("meta"), dict))


def gi_attestation_status(snapshot: dict[str, Any] | None) -> tuple[bool, str | None]:
    if not snapshot:
        return False, "NO_LEDGER_SNAPSHOT"
    gi = snapshot.get("gi")
    if gi is None:
        return False, "GI_NULL_IN_PULSE"
    return True, None


def build_ledger_journal_fields(
    fetch: LedgerFetchResult,
    fetched_at: str,
) -> dict[str, Any]:
    gi_ok, gi_reason = gi_attestation_status(fetch.snapshot)
    fields: dict[str, Any] = {
        "ledger_verified": fetch.verified,
        "ledger_snapshot": fetch.snapshot if fetch.verified else None,
        "ledger_snapshot_at": fetched_at if fetch.verified else None,
        "ledger_witness_url": fetch.witness_url,
        "ledger_gi_attested": gi_ok if fetch.verified else False,
    }
    if fetch.withheld_reason:
        fields["ledger_withheld_reason"] = fetch.withheld_reason
    elif fetch.verified and not gi_ok and gi_reason:
        fields["ledger_gi_withheld_reason"] = gi_reason
    if fetch.error:
        fields["ledger_fetch_error"] = fetch.error
    if fetch.health:
        ephemeral = fetch.health.get("ephemeral_storage")
        if isinstance(ephemeral, bool):
            fields["ledger_health_ephemeral"] = ephemeral
    return fields


def merge_journal_record(
    existing: dict[str, Any] | None,
    cycle: str,
    today: date,
    ledger_fields: dict[str, Any],
) -> dict[str, Any]:
    base = existing or {
        "cycle": cycle,
        "date": today.isoformat(),
        "writer": "mobius-bot/state-sync",
        "narrative": None,
    }
    base["cycle"] = cycle
    base["date"] = today.isoformat()
    base.setdefault("writer", "mobius-bot/state-sync")
    base.setdefault("narrative", None)
    for key in LEDGER_JOURNAL_KEYS:
        base.pop(key, None)
    base.update(ledger_fields)
    return base


def should_refresh_ledger_fields(existing: dict[str, Any] | None) -> bool:
    """Re-fetch when pulse unverified, or verified but GI not yet attested in journal."""
    if is_atlas_cycle_journal(existing):
        return False
    if not existing:
        return True
    if existing.get("ledger_verified") is not True:
        return True
    if existing.get("ledger_gi_attested") is not True:
        return True
    return False


CYCLE_SCOPED_RECONCILIATION_KEYS = (
    "operational_pulse",
    "competing_projections",
    "superseded_fields",
    "editorial_pointer",
    "gi_status",
    "gi_editorial_class",
    "mode_status",
)


def is_cycle_scoped_open_flag(flag: str) -> bool:
    return bool(re.match(r"^c\d+-", flag, re.IGNORECASE))


def apply_cycle_writer_hygiene(
    cycle_doc: dict[str, Any],
    *,
    previous_cycle: str | None,
    new_cycle: str,
    fetch: LedgerFetchResult,
) -> None:
    """Keep mobius-bot writer from leaving stale reconciliation metadata behind."""
    if previous_cycle and previous_cycle != new_cycle:
        for key in CYCLE_SCOPED_RECONCILIATION_KEYS:
            cycle_doc.pop(key, None)
        cycle_doc["open_flags"] = [
            flag
            for flag in cycle_doc.get("open_flags", [])
            if not is_cycle_scoped_open_flag(flag)
        ]
        cycle_doc["previous_cycle"] = previous_cycle
        cycle_doc["updated_by"] = "mobius-bot-state-sync"

    if fetch.verified and fetch.snapshot and fetch.snapshot.get("gi") is not None:
        cycle_doc["gi"] = fetch.snapshot["gi"]
        cycle_doc["gi_attested_at"] = new_cycle
        cycle_doc["gi_attested_this_cycle"] = True
        for key in ("gi_status", "gi_editorial_class", "mode_status", "gi_withheld_reason"):
            cycle_doc.pop(key, None)
        mode = fetch.snapshot.get("mode")
        if mode in ("green", "yellow", "red"):
            cycle_doc["mode"] = mode
    elif cycle_doc.get("gi_attested_at") == new_cycle:
        # GI was already attested earlier in this same cycle (e.g. the
        # scheduled run succeeded); mobius-bot-state-sync.yml also allows
        # workflow_dispatch catch-up runs, so a later same-day rerun whose
        # own ledger fetch fails must not retroactively mark that earlier,
        # still-current attestation as stale. Leave gi/gi_attested_this_cycle
        # as the prior successful run set them.
        pass
    else:
        # cycle.json's own `gi` field is carried forward unchanged from the
        # last cycle where the ledger pulse actually attested a value. That
        # carry-forward was previously silent (visible only as a CI log
        # warning and a per-cycle journal field); surface it durably here so
        # a reader of cycle.json alone — not just the day's Actions log or
        # journals/cycles/<cycle>.json — can see the value is stale. This is
        # not GI calculation: no numeric value is invented or averaged.
        cycle_doc["gi_attested_this_cycle"] = False
        _, gi_reason = gi_attestation_status(fetch.snapshot)
        cycle_doc["gi_withheld_reason"] = (
            fetch.withheld_reason or gi_reason or "LEDGER_PULSE_UNVERIFIED"
        )
