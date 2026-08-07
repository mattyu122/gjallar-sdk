# Harness Engineering — Principles Reference (for the gjallar-sdk roadmap)

Distilled from the full **Learn Harness Engineering** course (12 lectures +
Projects/Resources/Skills), studied 2026-06-22. This is the durable model the
SDK roadmap is measured against. Source:
<https://walkinglabs.github.io/learn-harness-engineering/en/>

> Why this file exists: the course's own lecture-03 principle — *"the repository
> is the single source of truth; anything not written into the repo does not
> exist for the agent."* This captures the model so future sessions inherit it
> instead of re-deriving it.

---

## The one inversion everything rests on

**Model capability and execution reliability are independent variables.** The
same model goes from broken to fully working purely by changing the *harness*
around it. So: **fix the harness before swapping the model**, and attribute
every failure to a specific harness layer rather than to "the model isn't good
enough."

A **harness** is everything outside the model weights, structured as **five
subsystems**:

| Subsystem | What it is | gjallar-sdk owner |
|---|---|---|
| **Instructions** | routing entry file + on-demand topic docs | `gjallar init` scaffolding (later) |
| **Tools** | least-privilege action access, registry | Pillar 4 (toolkit) |
| **Environment** | reproducible runtime, hardening | **Iteration 1** (security core) |
| **State** | cross-session persistence (why, not just what) | Pillar 4 / init scaffolding |
| **Feedback** | executable verification, completion gating | **Iteration 1** (verifiable capabilities) |

Missing any one subsystem degrades the whole. **Iteration 1 builds Feedback +
the security slice of Environment.** Instructions, Tools, and State are
explicitly later.

---

## The 13 unified principles

1. **Capability ⟂ reliability** — fix the harness before swapping the model.
2. **A complete harness is exactly five subsystems** — refuse to deploy with an empty one.
3. **The repository is the single source of truth** — externalize decisions/constraints/state/verification; pass the Fresh Session Test.
4. **Instructions are a router, not an encyclopedia** — short prioritized entry file (≤200 lines, ≤15 hard constraints, critical rules top/bottom), detail on demand.
5. **Define Done as machine-verifiable evidence the harness owns** — never let the agent self-certify; the harness performs the `passing` transition.
6. **Only an end-to-end run of the full pipeline counts as real verification** — unit-test mocking structurally hides boundary defects.
7. **Enforce WIP=1 + a machine-readable scope surface that gates new work** — overreach and under-finish are one failure mode.
8. **Treat sessions as wiped-memory shift handoffs** — persist the *why*; clock-in/clock-out routines.
9. **Initialization is a separate phase** — yields verified, self-describing, runnable infrastructure before any feature work.
10. **Every session exits verified-clean** — entropy compounds by default; sessions are transactions (commit clean or roll back).
11. **Make architectural invariants executable checks; make failure feedback actionable (What/Why/Fix)** — promote recurring review comments into automated checks.
12. **Observability is architectural and harness-owned** — runtime signals (OTel traces) + process artifacts (sprint contracts, rubrics); evidence-backed, reproducible.
13. **Build the harness as independently-testable layers; package as reusable, validated artifacts** — draft → test → evaluate → iterate.

---

## "How to build a reliable AI agent" — the 28-item checklist

> The course's master checklist, verbatim in intent. Items map to roadmap
> pillars; **[I1]** = belongs to iteration 1.

**Harness completeness & instructions**
1. Confirm all five subsystems are populated before deploy; init fails loudly if any is empty.
2. Routing entry file at repo root (50–200 lines, ≤15 hard constraints, links to topic docs).
3. Critical constraints at top/bottom, never the middle; distinguish hard vs soft vs lessons.
4. Detailed rules in trigger-indexed topic docs (50–150 lines, co-located).
5. Fresh Session Test: clean agent answers what/how-organized/how-run/how-verify/progress; knowledge-gap < 10%.

**Initialization**
6. Dedicated init phase: runnable env, test framework + ≥1 passing example test, startup-readiness doc, ordered task breakdown, clean git checkpoint.
7. Verify init with a cold fresh-agent probe; `make setup` + `make test` succeed before feature work.

**Scope discipline**
8. Machine-readable scope surface: each item = behavior + executable verification command + state ∈ {not_started, active, blocked, passing} + evidence. **[I1: per-capability]**
9. WIP=1: refuse a 2nd active task; reject prompts starting concurrent features.
10. Completion is harness-owned: only the harness promotes active → passing when the probe exits 0; passing is terminal. **[I1]**
11. Block new activation while Verified Completion Rate < 1.0.

**Verification & completion gating**
12. Cheapest-first cascade: L1 unit/static → L2 runtime → L3 end-to-end; never advance past a failing level. **[I1: probes are L3]**
13. End-to-end mandatory when a change crosses a component/transport boundary; actually run the pipeline. **[I1]**
14. Capture objective runtime signals: ready state, critical paths executed, side effects correct, resources cleaned up. **[I1: partial — see known limit]**
15. Separate worker from an independent checker; route self-eval to the evaluator path. **[I1: probe runner ≠ handler]**
16. Convert every architectural invariant into an executable CI check; promote recurring review comments. **[I1: golden card snapshot + golden vector]**
17. Emit every guardrail/probe failure as a structured **What/Why/Fix** with file:line + remediation. **[I1]**

**State & continuity**
18. Auto-persist cross-session state: PROGRESS.md + append-only DECISIONS.md.
19. Enforce clock-in / clock-out routines every session.
20. Prepare the handoff artifact at ~60% context; choose reset vs compaction by model.
21. Gate session exit on the five-condition clean state.
22. Idempotent cleanup at exit + re-verification.

**Observability**
23. Instrument with OpenTelemetry: one trace/session, one span/task, sub-spans per verification step. *(Pillar 3)*
24. Negotiate a Sprint Contract; score acceptance against a quantified Evaluator Rubric (fail any dimension → reject). *(Pillar 4/5; iteration 1 seeds via optional Probe rubric)*

**Tools, diagnosis, packaging**
25. Least-privilege tools through a registry with safety + concurrency control. *(Pillar 4)*
26. Attribute each failure to one of five layers; fix that layer; re-run the Diagnostic Loop 3–5×; never default to a model upgrade.
27. Periodically ablate each harness component against a benchmark; keep/remove/lighten to match current model capability.
28. Validate each capability/feature declaration against a JSON Schema in CI; ship harness as testable artifacts. **[I1: CapabilitySpec + golden vectors]**

---

## Iteration → pillar map (the SDK's harness roadmap)

- **Iteration 1 (now):** Feedback subsystem — verifiable capabilities, harness-owned completion gating, end-to-end probes; Environment-security — invocationProof verification, size/rate guards. Checklist: 8,10,12,13,15,16,17,28 (+14 partial).
- **Pillar 3 (reliability):** timeouts/retries/circuit-breakers, OpenTelemetry runtime observability, distributed rate limiting. Checklist: 23, signal-directed retry.
- **Pillar 4 (agent toolkit):** Tools/function-calling, memory, model fallback, least-privilege registry; plus operator-repo Instructions + State scaffolding via `gjallar init` (routing AGENTS.md, PROGRESS/DECISIONS/feature_list, clock-in/out, clean-state gate). Checklist: 1–7, 18–22, 25.
- **Pillar 4/5 (process observability):** Sprint Contracts + Evaluator Rubrics as reusable artifacts. Checklist: 24.
- **Cross-cutting (coordinated, gjallar-api):** `verify_invocation_proof()` embedded-key hardening.

---

## Known limit consciously accepted in iteration 1

Per **lecture-10**, real verification asks "did the *side effect* happen?"
(was the reservation actually written?). Iteration-1 probes assert only on the
agent's reply **string** (`contains`/`regex`/`predicate`/`json_schema`). An
agent that *says* "booked!" without writing the reservation still reaches
`passing`. This is a deliberate scope boundary — side-effect assertions
(probing a downstream store / a `verify` hook the agent exposes) are a Pillar-3
extension — and it is documented in the spec's known-limits so it stays a
conscious choice, not an oversight.
