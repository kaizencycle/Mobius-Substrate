# Watchtower Phase I — PR2 (Evidence Commons)

**Cycle:** C-532  
**Status:** Schema extension only — no production Watchtower activation.

## Broker change

`POST /v1/evidence/candidates` accepts `producer: "WATCHTOWER"` in addition to `"HERMES"`.
Claim-class rules are unchanged: only `OBSERVED` / `REPORTED` (default) — no `INFERRED` or `CORROBORATED`.

Terminal PR2 uses:

1. `POST /v1/evidence/resolve` — cache decision before fetch  
2. Gateway `web.fetch` (when not dry-run) — registered hosts only  
3. `POST /v1/evidence/candidates` — provisional intake  
4. `POST /v1/evidence/packets/:id/mock-acquire` — `FREE` acquisition (not auto-promote)