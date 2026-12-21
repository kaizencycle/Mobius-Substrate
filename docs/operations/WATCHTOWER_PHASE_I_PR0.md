# PROJECT WATCHTOWER — Substrate PR 0 pointer (C-532)

**Status:** documentation only — no broker or schema changes in PR 0.

## Role of Substrate in Phase I

- **Evidence Commons** (`apps/broker-api`) remains the acquisition/reuse authority for immutable evidence packets (PR 2 in Terminal handoff).
- **CPC / MOBIUS.md** authority boundaries unchanged: Watchtower must not append ledger facts without existing reviewed writers.
- **`cycle.json`** may mirror Terminal cycle; Watchtower runs must not treat Substrate mirror as sole cycle source when snapshot-lite is available.

## Cycle authority (remediation pass)

| Source | Observed |
|--------|----------|
| Terminal snapshot-lite @ 2026-12-21T17:35:01.974Z | `cycle=C-532`, `cycle_source=calendar`, `deployment.commit_sha=7c4dc79f…` |
| Substrate [`cycle.json`](../cycle.json) | `current_cycle: C-532` (`last_updated: 2026-12-21T11:42:02Z`) |

Watchtower pilot runs must re-read snapshot-lite at execution time; do not use stale editorial `C-416` handbook metadata as operational cycle truth.

## Baseline

| Item | Value (agent VM, 2026-12-21) |
|------|------------------------------|
| `git rev-parse HEAD` | `c20cdb272814397cfe9ee2fa232dd65aa7df938c` |
| Handoff tree SHA | `c20cdb272814397cfe9ee2fa232dd65aa7df938c` (match) |

## PR 2 expectations (not in this PR)

- Reuse `apps/broker-api/src/routes/v1/evidence.ts` resolve/candidate paths.
- Hermes-specific candidate schema: generalize only via reviewed backward-compatible optional fields.
- Targeted Evidence Commons tests before broker wiring merges.

## Canonical Terminal audit

See mobius-civic-ai-terminal:

- `docs/governance/watchtower/PHASE_I_AUDIT_C532.md`
- `docs/governance/watchtower/THREAT_MODEL.md`
- `docs/governance/watchtower/MIGRATION_MATRIX.md`
- `governance/epicon/intent/C-532-WATCHTOWER-PHASE-I.proposed.json`

*No activation authorization in this document.*