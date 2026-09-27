# 0.22.0 — one scaffolding command, no login to use it

Two rounds of work, both folded into the still-unpublished 0.22.0 (neither
registry has it, so shipping an intermediate version would serve nobody).
Git is NOT authorised: implement, verify, stop.

## Round 1 — one entry file (done earlier)

- [x] init and wrap render the entry file through one function; parity tested.
- [x] Framework table gains choose-only `anthropic` / `openai`; `--provider`
      is a deprecated alias. Detection can never return a choose-only key.
- [x] build_agent / buildAgent read GJALLAR_PUBLIC_URL; explicit wins.
- [x] publish hint says `actions=`; a test pins hint kwargs to the signature.
- [x] verify gains a signature-gate rung.

## Round 2 — one command (this round)

- [x] `wrap`'s login gate removed. It existed because wrap uploaded the
      operator's source to a hosted analyzer, removed in 0.19.0; the code
      comment already conceded the gate authorised nothing. `verify` and
      `publish` keep their gates — both already had them, so nothing to add.
- [x] One command: `cmd_init` / `cmdInit` is the only scaffolder. `wrap` is a
      hidden alias sharing one flag set (`--out`, `--force`, `--dry-run` were
      wrap-only; `--dir`, `--force-new` were init-only — all five now work
      under either name).
- [x] `gjallar dev` removed in both languages, with its tests and docs.
- [x] README.md no longer generated.
- [x] Next-steps banner carries the whole path (open the file → run → verify →
      deploy with GJALLAR_PUBLIC_URL → publish). It used to stop at "it runs".
- [x] TypeScript: `resolveTarget` no longer drops the scaffold into a slug
      subdirectory when the cwd is non-empty (Python never did).
- [x] TypeScript: merging an existing package.json no longer adds
      `"type": "module"` — Node reads a missing `type` as CommonJS, so that
      reinterpreted the repo's existing .js files as ESM and broke `require`.
      Entry is written as .mjs instead, with a warning saying why.
- [x] TypeScript: the scaffolder now prints what it wrote/kept, like Python.
- [x] Dead code removed: `_dev_cmd.py`, `dev.ts`, `cmd_wrap`, `cmdWrap`, and
      four orphaned helpers (`_commit_wrap_output`, `_collect_manual_metadata`,
      `_resolve_framework`, `_confirm`) — 200 lines in cli.py alone.
- [x] CHANGELOG rewritten; SDK docs and gjallar-web docs updated (both locales).
- [x] The copy-paste prompt and DeliverableFiles updated — see round 3.

## Verified (idle machine, 2026-09-02)

- [x] Python 645 passed · TypeScript tsc 0, 534 passed
- [x] gjallar-web tsc -b 0, 330 passed (36 files)
- [x] ./publish.sh --check clean; four stamps agree at 0.22.0
- [x] Zero tests skipped or xfailed; zero `gjallar dev` references left
- [x] End-to-end: scaffolds with no token; `wrap` in an existing repo keeps
      the operator's Dockerfile and requirements.txt untouched

## Round 3 — the prompt developers paste into their coding agent

Caught by Mattyu: the code and docs were updated, the artefact was not. It
lives in exactly one place (gjallar-web `AgentPrompt`); the SDK links to it.

- [x] BEFORE YOU START said "Both gjallar wrap and gjallar verify are
      account-gated ... without it wrap exits 1 and writes no file". Both
      halves false. The agent would have refused to start. Now: scaffolding
      needs no account, `verify` in phase 6 does, say so up front anyway.
- [x] WHAT YOU CREATE said "Exactly two new files ... wrap never creates
      requirements.txt". Now up to five, and it does create it.
- [x] PHASE 3 said "omit one and wrap tries to read it from stdin". Only
      `--name` and `--framework` prompt now; the rest write TODOs silently,
      which quietly defeats phase 2. Documented the real trap: headless, a
      missing value exits 130 having written nothing.
- [x] PHASE 3 said "Do not pass --framework" with no recovery path. Still the
      right first move (it keeps the workspace check — verified: passing the
      flag returns before `_auto_detect_framework` runs), but now it can exit
      130 when detection finds nothing. Added the re-run instruction.
- [x] PHASE 5 told the agent to write the Dockerfile. The scaffolder already
      wrote one. Now: read and adapt it, do not replace it.
- [x] PHASE 6 report expected "two created". Corrected.
- [x] The design note above the prompt explained a gate that no longer exists.
- [x] `DeliverableFiles.tsx` had the same staleness in both locales
      ("only that file is created", "never creates requirements.txt", and a
      README that is no longer written).

## Round 4 — stop offering GJALLAR_API_TOKEN as an alternative to logging in

Caught by Mattyu: "where do we ever say how to GET that token?" Answer: nowhere,
and there is no self-service way to get one.

Verified: the API exposes only the device-code flow (no create-token endpoint);
`/settings/cli-sessions` only revokes; the sole source is `gjallar login`, which
writes it to `~/.config/gjallar/credentials.json`. So "run gjallar login OR set
GJALLAR_API_TOKEN" was a false choice — both start with the same command.

Worse, it expires silently: `DEFAULT_TOKEN_TTL_S = 90 * 86400`, while the SDK
reading it from the environment stamps `expires_at = datetime.max` and never
refreshes it (auth.py:145-153). A CI pipeline that has worked for months starts
returning 401 with nothing pointing at the cause.

- [x] The prompt and its wrapper (both locales) now say `gjallar login`, full
      stop. The agent runs on the developer's own machine; a browser is there.
- [x] Removed the scattered "in CI set GJALLAR_API_TOKEN instead" asides from
      the quickstart, the prerequisites block and the discovery step, in both
      locales — they presented the false choice.
- [x] Kept it where it is genuinely needed: the API reference, whose calls are
      raw HTTP. That section now says there is exactly one way to get a token,
      names the file it lands in, and documents the 90-day silent expiry.
- [x] While there, found and fixed more stale gate claims the earlier sweep
      missed (different phrasings): `wrap and verify are account-gated`,
      `wrap and verify will start the device-code flow`, and the zh twins.
      SDK README and guide 07 too.

## Round 5 — /code-review then /simplify

Reviewed the uncommitted diff. gjallar-api's 10 changed files belong to another
session's live work (network chat / pipeline) — scanned for security, not
edited. Findings, all fixed:

Security: clean. No hardcoded credentials, no injection, no unsafe subprocess
or eval in shipped code. `--out` accepts a nested path and creates parents,
which is what `wrap --out` always did — a local CLI writing where its own
operator points it, not a traversal vector.

- [x] HIGH  Dead `readme()` in `_init_templates.py` (89 lines) — zero callers
      after README generation was dropped.
- [x] HIGH  Dead `readme()` in `templates.ts` (76 lines), plus the 27-line test
      that was its only caller — a test proving dead code still worked.
- [x] HIGH  `tests/test_cli.py` kept `_capture_dev_call`, patching
      `gjallar._dev_cmd.subprocess.call` — a module I deleted. It never ran
      (every caller was removed), so the suite stayed green while carrying a
      reference that would have exploded the moment anyone used it.
- [x] MED   `typescript/DESIGN.md` still listed `commands/dev.ts`.
- [x] MED   `adapters.py` hit 894 lines (budget 800) when I added two
      templates. Split: the twelve template strings moved to
      `_adapter_sources.py`, leaving registry + render logic. 894 -> 280 + 644.
- [x] MED   `cmd_init` was 97 lines. Extracted `_resolve_metadata` (which also
      gives Python the twin of TypeScript's `resolveMetadata`) and
      `_write_entry_file`. Now 73 lines, 56 of them code.
- [x] LOW   Two imports orphaned by deleting `cmd_wrap` (`subprocess`,
      `render_adapter_source`) and the mid-file import the split introduced.
      ruff: 53 errors at HEAD -> 44 now. The remaining F401s in cli.py are
      deliberate re-exports the tests import; a blanket --fix would break them.

Not changed, with reasons:
- `cmd_init` is still 56 code lines. What remains is a straight-line pipeline
  with no nesting; extracting further would create single-use helpers that hide
  the flow, which is what /simplify warns against.
- `tests/test_cli.py` (1721) and `Docs.tsx` (7907) exceed 800, but both are
  SMALLER than at HEAD (1875 / 7984). `test_wrap_detection.py` went 795 -> 876
  because of the choose-only regression tests; splitting it for 76 lines is
  churn.

## Deliberately NOT done — needs your call

- Telemetry is now unreachable. Its events fired from `cmd_wrap`, which was
  gated and so had an account to attribute them to. The open command is
  silent. The machinery is kept, not deleted; wiring it to `publish` (gated,
  and the real conversion event) is the obvious next home. Flagged, not chosen.
- `wrap` still appears in `gjallar --help`'s choices line (argparse lists
  subcommand names even when the description is suppressed). It has no
  description. Hiding it fully needs a custom formatter.
- Carried over from round 1: TypeScript has no `openrouter` adapter and no
  `--system` flag; `verify`'s smoke probe is unsigned, so against a genuinely
  strict agent that rung FAILs while the new gate rung PASSes.

## Review

Round 2 was done solo (no workflow — ultracode off, no opt-in). Two mistakes I
made and caught:

1. A blunt regex stripping `"README.md"` from tests also ate arguments out of
   multi-line calls, leaving `read("x")` reading a directory (EISDIR). The
   tests caught it; every site was repaired individually. Lesson: never
   regex-edit test files across line boundaries.
2. A backtick inside a TypeScript template literal silently terminated the
   usage string — the same trap hit earlier in this session.

Git state: gjallar-sdk and gjallar-web both UNCOMMITTED. Nothing published.
0.21.0 is half-published (PyPI has it, npm stops at 0.20.0). publish.sh does
NOT resume it: it derives the version from the working tree's four stamps, so
it only ever ships 0.22.0. npm therefore goes 0.20.0 -> 0.22.0. That gap is
harmless — 0.21.0 never existed on npm, so nothing can be pinned to it — and
closing it would mean checking out the old tree just to publish a version
nobody asked for.

## Round 6 — 0.29.0: an agent can say what it needs (2026-09-25)

Spec: gjallar-api `docs/design/specs/2026-09-25-agent-input-required.md`.
The network side (Gjallar fills a need from a certain fact, asks the user the
rest attributed to the agent, routes the answer back on the same task) shipped
first; this round is the SDK primitive, both languages at once.

- [x] `gjallar.needs`: `need_input(...)` / `.also(...)` → `NeedInput`, bounded
      at construction (field slug, question ≤200, options ≤6×60, confirm = 2,
      ≤5 needs); `parse_answers`; the tool form `need_input_tool()` with a
      per-invocation record opened by the server before dispatch
- [x] `AgentContext.answers` + `ctx.answer(field)`; `Answer(value, source)`
- [x] the sentinel survives `_wrap_handler`, the class-based adapter and the
      harness (returned before the output guard); packaged by
      `a2a_wire.build_input_required_task` (status.message + artifacts +
      metadata.gjallar.needs); the direct `{message}` shape says state + needs
- [x] `gjallar verify` reads `status.message`; `"metadata": null` is no metadata
- [x] TypeScript mirror: `needs.ts`, `models.ts` (`answers?`, `answerFor`),
      `a2aWire.ts`, `simple.ts`, `agent.ts`, `harness/pipeline.ts`,
      `server.ts`, `commands/verify.ts`, `index.ts`; DESIGN.md deviations noted
- [x] tests mirrored: `tests/test_needs.py` (14) ↔ `typescript/tests/needs.test.ts` (13)
- [x] versions 0.29.0 in all four places + lockfile; CHANGELOG; docs
      (`03-examples.md`, `GJALLAR-spec.md`)
- [x] zero config (owner: "developer 越少 config 越好"): `claude()`/`openai()`
      brains send the `ask_for_detail` tool on every call (`ask_for_details=`
      to turn off; the operator's system prompt is sent as written); the tool
      is defined once (`needs.NEED_INPUT_*`, pinned across builds) and
      rendered by `tool_formats.need_input_tool_spec(target)`; the text
      protocol `auto_needs` (harness appends one instruction, reads a
      `GJALLAR_NEED {...}` reply line) — off by default, on in every framework
      scaffold `gjallar init` writes; `serve()`/`build_agent()`/`define_agent()`
      take `auto_needs=`; TS mirror (`needInputToolSpec`, `parseMarked`,
      `autoNeeds`, scaffolds) — no `llm.ts`, so no always-on tool there
- [x] gate: `pytest tests/ -q` 802 passed; `npm run typecheck` clean;
      `vitest` 612 passed; `npm run build` ok; `cross_check.py` OK
- [x] docs say it too: `README.md` (handler comment, `AgentContext` now
      three fields, new "Asking for a detail you cannot go on without"),
      `01-quickstart.md`, `07-existing-agents.md` (ctx table gains `answers`)
- [x] `skills/gjallar-agent/SKILL.md`: the website's "hand it to your coding
      agent" prompt as an Agent Skill (frontmatter `name`/`description`), with
      a reference block for the missing-detail contract; pinned by
      `tests/test_docs_sync.py::test_skill_names_the_missing_detail_contract_the_sdk_exports`
      to the names `gjallar` exports. Single source for a future
      `gjallar skill install` / plugin; the website prompt mirrors it by hand
      until a sync check exists across repos
- [x] gate after the docs + skill: `pytest tests/ -q` 803 passed; ruff clean
- [x] 2026-09-26: committed `cc4d577`, tags `v0.29.0` + `ts-v0.29.0` pushed to
      gitlab; npm 0.29.0 via the GitLab pipeline (job npm:publish), PyPI 0.29.0
      via `./publish.sh` (both registries verified by its poll)
- [x] the skill ships: `gjallar skill install [--global] [--dir] [--only]` /
      `show` (`_skill_cmd.py` ↔ `commands/skill.ts`); `gjallar init` writes it
      with the project files, refreshing only its own earlier copy; bundled in
      the wheel (force-include from `skills/`) and in npm (`files`, with
      `typescript/skills/` a byte-identical copy pinned by tests). Codex reads
      `.agents/skills` per its current docs (not `~/.codex/skills`, which the
      third-party guides still say). Tests: `tests/test_skill.py` (11) ↔
      `tests/skill.test.ts` (10). Gate: pytest 814, vitest 622, typecheck +
      build clean, wheel and `npm pack` both list `skills/gjallar-agent/SKILL.md`

## 0.29.1 — review round (2026-09-26)

- [x] four-repo review of the 0.29.0 change; SDK findings fixed in `1952808`:
      a model asking for six details no longer fails the request (bound
      checked before `also()` in `llm.py`); TypeScript truncates by code point;
      `google-adk-handler` scaffold carries `auto_needs=True`; root exports
      match; options refused as given before cleaning (both packages);
      `replyShapes.ts` builds the input-required reply for both request shapes
      (`server.ts` 774 lines)
- [x] tags `v0.29.1` + `ts-v0.29.1` pushed to gitlab; npm 0.29.1 via the
      pipeline (job npm:publish), PyPI 0.29.1 via `./publish.sh`; both
      registries verified by its poll
- [x] simplify pass on the 0.29 code (no wire change): `needs_from_tool_calls`
      holds "skip a malformed call, first question per field, at most five"
      for the text protocol and the provider brains; the two built-in tools
      declared side by side in `tool_formats`; `skill` and `verify` handle
      their error path once. Found on the way and fixed: the tool form failed
      the request when a model asked for the same field twice — the first
      question stands now. Released as 0.29.2 (pytest 830, vitest 633,
      typecheck, build, cross_check OK, `publish.sh --check` OK)
- [x] lint debt cleared (`2b5ed2e`): ruff check 38 → 0, ruff format 52
      files → 0, ruff pinned to 0.15.14 in the dev extra, `python:lint` job in
      `.gitlab-ci.yml` (MRs, main, `v*` tags) and the same steps in the GitHub
      mirror; behaviour unchanged (pytest 830, vitest 633, cross_check OK).
      Nine `cli.py` re-exports have no consumer anywhere — a follow-up may
      drop them
