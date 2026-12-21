# EPICON C-532 — Broker WATCHTOWER candidate producer (PR2 companion)

## Intent publication

```intent
epicon_id: EPICON_C-532_broker_watchtower-producer-pr2_v1
ledger_id: kaizencycle
scope: core
mode: normal
issued_at: 2026-12-21T19:30:00Z
expires_at: 2027-01-25T23:59:59Z

justification:
  VALUES INVOKED: Federation cache integrity; provisional facts; schema-before-runtime.
  REASONING: Terminal Evidence Commons (#716) submits provisional candidates with producer WATCHTOWER. Broker must accept that producer in HermesCandidateSubmissionSchema without widening claim classes or auto-promote paths.
  ANCHORS:
    - apps/broker-api (HermesCandidateSubmissionSchema)
    - docs/operations/WATCHTOWER_PHASE_I_PR2.md
  BOUNDARIES: Schema widen only; no Watchtower activation; no CPC auto-promote; HERMES behavior unchanged.
  COUNTERFACTUAL: If producer union breaks existing HERMES validation or permits non-OBSERVED/REPORTED claim classes, revert.

counterfactuals:
  - If Terminal enables live acquisition before this merges, broker will reject WATCHTOWER producers — hold activation per Terminal ACTIVATION_HOLD_C532.md.
  - If consensus or Sentinel lanes remain failed, do not merge until genuine governance passes.
```