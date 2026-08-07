# Design Spec — Wrap On-Ramp: harness-aware wrap + 2 code-SDK targets

- **Date:** 2026-06-22
- **Status:** Approved (direction, via the supply-funnel strategy review); pending spec review -> plan -> build
- **Repo:** `gjallar-sdk` only — **SDK-local, no Seam B change** (wrap generates files; no card/wire change)
- **Depends on:** 0.14.0 (verification + harness) and 0.15.0 (`Action`/`define_agent`) on the branch.
- **Strategic frame:** supply funnel. The fastest supply lever is converting EXISTING agents into VERIFIED Gjallar agents in one command. Wrap should add trusted supply, not just connected supply.

---

## 1. Why this exists

Goal: many agents on Gjallar. The lowest-friction supply is developers who already
built agents in another framework. `gjallar wrap` already converts ADK / LangGraph
/ CrewAI / custom agents into a `gjallar_deploy.py` that calls `serve()`. Two gaps:

1. **Wrap connects, it does not harness.** Post 0.14/0.15, a wrapped agent should
   ship with secure defaults on, a `public_url` so signature mode goes strict, and
   a scaffolded verification probe so it is *provable*, then `publish`. Verified
   supply grows a network; unverified supply does not.
2. **Two of the largest 2025 developer bases are missing targets:** the OpenAI
   Agents SDK (the `agents` package — distinct from the existing Assistants
   template) and the Claude Agent SDK.

## 2. Non-goals (deliberately deferred)

- **No-code platforms (n8n, Dify, Zapier).** Not a code SDK you can import into an
  adapter file. Wrapping them needs a native Gjallar node in their ecosystem OR an
  HTTP bridge — and the HTTP shim was removed in 0.9.0 for doubling infra. Separate
  track, not this increment. (See `docs/protocols/GJALLAR-migration-http-shim.md`.)
- **Building any runtime.** Wrap stays a code generator over the developer's brain.
- **Card/wire changes.** The scaffolded `Action`s carry probes, not price, so the
  card stays clean and contract checks are untouched.

## 3. Design

### 3.1 Harness-aware template upgrade (all targets, existing + new)

Templates switch from a bare `serve(handler=...)` to the agent-as-app entry, so
every wrapped agent joins secure + verifiable:

```python
# rendered gjallar_deploy.py (shape, applies to every framework template)
import os
from gjallar import Action, Probe, define_agent
{agent_import_block}


async def handler(message: str, session) -> str:
    ...  # framework-specific call into the user's agent (unchanged per template)


agent = define_agent(
    name={name},
    # Set GJALLAR_PUBLIC_URL to your deployed card URL so signature_mode='auto'
    # verifies the network's signed invocation (rejects spoofed calls). Unset on
    # localhost stays in warn mode for frictionless dev.
    public_url=os.environ.get("GJALLAR_PUBLIC_URL"),
    actions=[
        # TODO: make each capability provable. A probe lets `gjallar verify --probes`
        # prove the agent does what it claims before it is listed.
        Action(id={first_capability_id}, behavior="TODO: what 'done' means",
               probe=Probe(example_input="TODO: a real request",
                           expect=Probe.contains("TODO: a word the reply must contain"))),
    ],
    brain=handler,
)

if __name__ == "__main__":
    agent.run(port=int(os.environ.get("PORT", "8080")))
```

- Secure defaults (size/rate/signature/guards) are already on via the harness.
- `public_url` from env: strict signature verification in prod, warn on localhost.
- A scaffolded `Action` + probe TODO turns "connected" into "verifiable."
- The wrap next-steps banner gains the harnessed path:
  `python gjallar_deploy.py` → `gjallar verify --probes <url>` → `gjallar publish`.

### 3.2 Two new code-SDK targets

Same adapter-file mechanism as `langgraph`/`crewai`. Add to `ADAPTER_TEMPLATES`
(`adapters.py`) + detection (`wrap_detection.py`):

| key | dep marker | import marker | handler call (confirm exact API in plan via vendor docs / Context7) |
|---|---|---|---|
| `openai-agents` | `openai-agents` | `from agents import` | `Runner.run(<agent>, message)` → `result.final_output` |
| `claude-agent-sdk` | `claude-agent-sdk` | `from claude_agent_sdk import` | `query(...)` / `ClaudeSDKClient` → collect the text reply |

Disambiguation: `openai-agents` (the `agents` package) is distinct from the
existing `openai-assistants` (`openai` + `beta.threads`). Detection keys off the
`agents` / `claude_agent_sdk` imports + deps, not the bare `openai` dep.

### 3.3 Detection precedence

`wrap_detection.detect_frameworks` already returns multiple matches and the CLI
refuses to guess when >1. Adding two markers keeps that behavior. A repo with both
`openai` (assistants) and `agents` (agents SDK) yields two matches → the operator
picks with `--framework`. No new precedence logic needed.

## 4. What stays the same

- The wrap CLI flow (`cmd_wrap`), the hosted-analyzer metadata path, the atomic
  write, the workspace/monorepo guardrails, and the `--framework` override are all
  unchanged. This increment only edits template *content* + adds two template
  entries + two detection markers + the next-steps banner.

## 5. Testing

- **Template render:** each template (incl. the 2 new) renders to syntactically
  valid Python (`ast.parse`) with the placeholders filled; output contains
  `define_agent`, `public_url`, and a `Probe`.
- **Detection:** `detect_frameworks` returns `openai-agents` for an `agents` import
  / dep, `claude-agent-sdk` for `claude_agent_sdk`, and still disambiguates vs
  `openai-assistants`.
- **CLI:** `gjallar wrap --framework openai-agents` (and `claude-agent-sdk`) writes
  a `gjallar_deploy.py`; existing wrap tests stay green.
- **No card regression:** a wrapped agent's scaffolded Action (no price) emits a
  clean card (the 0.14.0 golden-card guard still holds).

## 6. Open questions (resolve in the plan)

- **Exact run API** for the OpenAI Agents SDK (`Runner.run` sync vs async, the
  result field) and the Claude Agent SDK (`query` vs `ClaudeSDKClient`, streaming
  collection). Confirm against current vendor docs (Context7) in the plan; the
  templates leave the agent import as a TODO regardless, so a small API drift is a
  one-line fix for the operator, not a blocker.
- **Retrofit the existing templates' next-steps** to the harnessed path (verify +
  publish) — yes, do it for all in §3.1 so the whole on-ramp is consistent.
