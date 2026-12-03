# Conversation history as a model tool (2026-11-17, unreleased)

`read_current_conversation_history`: an agent's model can read its stored
exchanges with Gjallar in the current conversation. Committed as df17065 and
merged into main on 2026-12-04 (the branch `history-fetch-tool` and its worktree
are removed). Not released, and its version is not chosen: main is 0.36.0,
which the owner decided (2026-11-26) is the accountability change alone.

- [x] Read history.py, tool_formats.py, server.py and the TypeScript twins.
- [x] Tests first for the executor: scope, positions, budgets, failures.
- [x] Python: `history_tool.py`, a per-invocation read ledger in `history.py`,
      `fetch_tool` in `tool_formats.py`.
- [x] TypeScript: `historyTool.ts`, the same ledger, `fetchTool`, exports.
- [x] Shared vectors: 26 cases both suites replay byte for byte.
- [x] Docs: README (both), guides, examples, glossary, bundled skill (both
      copies), `typescript/DESIGN.md`, CHANGELOG "Unreleased".
- [x] Independent review; its five findings fixed and pinned by vectors.

## Verification

- `pytest tests/ -q`: 2174 passed. `ruff check .` and `ruff format --check .` clean.
- `npx tsc --noEmit` clean; `npx vitest run`: 44 files, 1814 passed.
- `typescript/scripts/cross_check.py` from the gjallar-api venv: OK, wire-aligned
  (run after `npm run build` in the worktree).
- Real path against gjallar-api's own callback route and token:
  `gjallar-api/tests/test_history_tool_callback.py` (skipped there until the
  pin has the tool).

## Review

- No wire change. `history.fetch()` is unchanged; `_set_callback` now returns
  a pair, which only `server.py` and the tests hold.
- Still open: the owner decides which version carries the tool (0.36.0 is
  taken: `releases/0.36.0.json` is the accountability change's notice and does
  not name the tool). Then date the CHANGELOG "Unreleased" section, write that
  version's release notice and run the release skill. Each needs its own request.
- Found then, fixed since: `GJALLAR-spec.md` (three copies) described the
  older transcript; main 74e2fc1 rewrote them to what the network sends.
  Found, not fixed here: `_loops.py` says
  `run_coroutine_threadsafe` does not carry the caller's context; on CPython
  3.12 it does.

# Authorized production release completed — 2026-10-06

Publication evidence: ../gjallar-api/tasks/coordinated-release-2026-10-06.md.
SDK7d9a916/main+v0.32.4+ts-v0.32.4 publishedbothregistries; bothreleasepipelines
successafterreconcilednotificationretry. Mandatory Consoleprompt andoperator
emails verified. Web205cc57 deployedVercelproduction, canonicalassets/auth/API
origins checked andauthenticatednotice/renderedprompt confirmed. Liveclipboard
byteparity unavailable; priorChromiumcopytests passed. No secondcommit/push.

# SDK 0.32.4 release preparation (2026-10-06)

Owner authorized committing/pushing all repositories and publishing the SDK if
needed. Registry checks found Python and npm both at 0.32.3; 0.32.4 absent.
The updated bundled developer skill requires a new paired package distribution.
Root release coordinator owns all publication, tags, notifications and deployment.

- [x] Read instructions, publication rules and complete release skill.
- [x] Verify actual PyPI/npm availability before choosing a paired patch.
- [x] Prepare paired version stamps/lockfile, shared changelog and packaged notes.
- [x] Prepare canonical 0.32.4 console/email record with reviewed upgrade prompt.
- [x] Run fresh Python gates, npm gates, wheel/sdist and tarball checks.
- [x] Verify skill bytes in both built packages and Python/npm wire parity.
- [x] Independent review and record evidence for root publication coordinator.

## Verification — SDK 0.32.4 preparation

- Public registry checks: PyPI gjallar and npm gjallar-sdk were both 0.32.3;
  Python 0.32.4 was absent before preparation. No upload was performed here.
- `.venv/bin/python -m pytest tests/ -q`: 1774 passed, one existing warning.
- Fresh `/tmp/gjallar-sdk-0324-fresh` environment with editable `[dev]`:
  1774 passed, two dependency deprecation warnings, 14.79 seconds.
- `.venv/bin/ruff check .`: all checks passed;
  `.venv/bin/ruff format --check .`: 100 files already formatted.
- npm `typecheck`, `build` passed; `npm test`: 1593 passed, 40 test files.
- `uv build --out-dir /tmp/gjallar-sdk-0324-dist`: wheel and sdist built.
- `uvx --from twine twine check` on wheel and sdist: both passed.
- Release preparation accepts exact Python `v0.32.4` source/wheel and
  TypeScript `ts-v0.32.4` metadata; both prepared notices retain canonical prompt.
- Actual wheel installed in an isolated smoke environment reports 0.32.4.
  Actual npm tarball exports VERSION 0.32.4; both CLI `skill show` outputs
  preserve the bundled skill plus the existing CLI print newline.
- Source skills, wheel, sdist and npm tarball skills are byte-identical.
- API-venv `typescript/scripts/cross_check.py`: signed A2A dialects, card parity,
  evaluation dispatch, unsigned/replay/lifted-proof rejection all passed.
- Review corrected a nonexistent TypeScript changelog reference, source-only
  future-release wording, and unsafe custom-skill preservation claims. Matching
  frontmatter copies are overwritten, so docs/prompt now require inspection,
  backup and manual merging of custom copies. Bundled mirrors remain equal.
- Independent code and Python reviewers approved the final source, canonical
  prompt and built package contents; no remaining critical/high findings.
- No runtime/wire changes. Existing containers remain compatible with 0.32.3;
  no support deadline or blanket fleet update is required by this patch.
- Publication, remote tags, console visibility and email outcomes remain owned
  by the root release coordinator. Migration 00082 and matching API/web builds
  are prerequisites to notifying with the new reviewed prompt field.

# Developer SDK upgrade prompts and skill (2026-10-05)

Request: every future release includes a reviewed coding-agent upgrade prompt,
and the existing developer skill helps upgrade an agent to the released SDK.
No runtime changes, version bump, publication, commits, pushes or deployment.

- [x] Read SDK instructions, seam rules, existing skill packaging and release paths.
- [x] Baseline: focused release/skill tests 92 passed.
- [x] Require reviewed coding_agent_prompt in future release preparation.
- [x] Update release example, release workflow and install/source-copy docs.
- [x] Add upgrade mode to existing gjallar-agent skill and identical npm mirror.
- [x] Verify Python tooling/skill tests, npm tests/build and skill validation.
- [x] Independent code/Python review approved; record verification evidence.

## Verification — developer upgrade prompts and skill

- Baseline focused tests: 92 passed.
- `.venv/bin/python -m pytest tests/test_prepare_release_notice.py tests/test_skill.py -q`: 99 passed.
- `.venv/bin/python -m pytest tests/ -q`: 1774 passed, one existing Pydantic deprecation warning.
- `.venv/bin/ruff check .`: all checks passed.
- `.venv/bin/ruff format --check .`: 100 files already formatted.
- npm `typecheck`, `build`: passed; focused skill suite 15 passed; full `npm test`: 1593 passed across 40 files.
- skill-creator `quick_validate.py`: gjallar-agent and gjallar-sdk-release valid.
- Python/npm skill copies byte-identical; onboarding prompt marker block byte-identical to HEAD, so the web onboarding prompt needs no sync.
- New preparation gate rejects missing/null/blank/non-text/oversized prompts; accepts 12000 Unicode characters and preserves leading whitespace, internal blank lines and a trailing newline.
- `git diff --check`: passed.

Runtime source and SDK package versions remain unchanged. The updated bundled
skill reaches external installations with the next authorized package release;
source-copy instructions allow earlier use by developers with source access.
API migration 00082 and matching API/web consumers must precede SDK CI rollout.
No package was published, no remote was changed, no agent was deployed, and no
release email was sent. Independent code and Python reviewers approved the implementation. The API task
coordinates final cross-repo evidence; this SDK verification does not prove
production rollout.

# Integration — every parallel worktree into main (2026-10-01)

Owner request: fold every worktree and `claude/*` branch of gjallar-api,
gjallar-sdk and gjallar-web into main and remove them ("fully review and
do"). Backups first (`~/gjallar-backups/2026-10-01-worktree-consolidation/`),
five read-only reviews, one commit per worktree with the full gate between
(pytest, ruff, tsc, vitest, build + cross_check). Nothing pushed; 0.31.0
unpublished. The full record is gjallar-api progress.md, "integration".

- [x] ad6fda6 the main checkout's SKILL.md edit (from the website copy review), with the npm copy synced
- [x] 5efbb33 interesting-kapitsa: docs say self-evaluation answers no longer rank; reworded to the shipped feat-035 (a readable yes ranks ahead of silent agents, a silent agent is never handed the task)
- [x] d4a8468 card-profile: both SDKs serve a standard A2A card; verify checks it (SDK-facing "feat-035" replaced by a description)
- [x] 35ccdfa the skill counts verify's seventh check

- [x] 9766a6a released 0.31.0 on 2026-10-02, after gjallar-api went live (Fly v39): PyPI by twine from a git-archive build (served sha256 matches), npm by the ts-v0.31.0 pipeline (dist-tag latest); gjallar-api pins it (87de819, contract 7/7)
- [x] df7e150 0.32.0 (publish submits the standard A2A card, falling back to gjallar.json): gate green (pytest 1653 on 3.11/3.12/3.14, vitest 1542, tsc, ruff + format, build, cross_check); wheel + sdist built from a git-archive, smoke-tested in isolation, `twine check` passed; uploaded to PyPI 2026-10-02
- [x] npm 0.32.0: tags v0.32.0 / ts-v0.32.0 on df7e150 pushed 2026-10-02 with the owner's named approval; the ts-v pipeline published it (`latest` 0.32.0 about 260 s later), closing the PyPI/npm split; gjallar-web ca8bd95 then deployed
- [x] 0117492 the npm `gjallar publish` reads the registry's answer as pip does (a 200 with an error is a refusal, 409 says why, filed is not live, unreadable body, already-registered verdict); output held to transcripts captured from the pip CLI
- [x] b824be0 released 0.32.1 (npm-only change; pip identical to 0.32.0): gate green (pytest 1653, ruff + format, tsc, vitest 1560, build, cross_check OK); tags v0.32.1 / ts-v0.32.1 on b824be0; npm 0.32.1 published by the ts-v pipeline after 0.32.0 had (`latest` 0.32.1); PyPI 0.32.1 by twine from a git-archive build, served sha256 matches (wheel 263f0af9…, sdist 5a99dee1…)

# Integration — every parallel worktree into main (2026-09-30)

Owner request: fold every gjallar-sdk / gjallar-api / gjallar-web worktree and
`claude/*` branch into main, then remove them ("fully review and do"). Every
worktree's uncommitted work was backed up outside the repos first
(`~/gjallar-backups/worktree-consolidation-2026-09-30/`), each owning
session's last message was read, overlapping worktrees were proven contained
by a 3-way replay, and each commit passed the full gate (ruff check + format,
pytest, tsc, vitest) before the next. Nothing pushed; 0.31.0 unpublished.

- [x] 91a04da pip init / skill install keep a skill file that is not UTF-8 (interesting-keller; fast-forward)
- [x] 08a678d cross_check.py ruff-formatted: main's lint gate was red from 68b9d00 (frosty-shaw; elastic-kare had left the fix to it)
- [x] 32d2afd worst-replies cost check counts CPU time (goofy-wilson; replayed onto today's main)
- [x] 3d8fd2e LF on every OS, a CRLF skill copy is ours (practical-shaw; its drafted "(b) + keep endings" option, the owner had not picked one; keller's Windows test dropped as superseded)
- [x] c46ad22 init says the same things in npm as in pip (unruffled-perlman, which had already integrated unruffled-jepsen, objective-dewdney and amazing-bell; each proven contained by replay over it, residuals only its reviewed rewordings)
- [x] 36f5135 npm langchain scaffold sends no object it found no text in (busy-clarke; the 0.31.0 sentence corrected in place)
- [x] 0a58628 langgraph scaffold sends the reply's text in both SDKs (fervent-cori)
- [x] 72fd510 an /a2a body nested too deep is a 400 bad_json (modest-swirles)
- [x] a502f49 credentials dir 0700 / file 0600; the file's bytes an accepted deviation (nostalgic-perlman)
- [x] a2c1b0f CI runs pytest on 3.11-3.14 in both pipelines; 3.13/3.14 supported (elated-darwin)
- [x] 4a7da54 langchain / langgraph TypeScript entries compiled by the typecheck test (trusting-ellis)
- [x] 46771ab Claude typecheck stand-in is a .ts file (wizardly-rosalind; mutation re-proven on the merged file)

Already in main and removed without a commit: pensive-nash (its spec is
byte-identical to ecf4038), elastic-kare (clean), init-eval-llm (it held only
the 2026-09-29 record below, folded in here).

## Review — integration (2026-09-30)

Final tree: pytest 1472 passed on 3.11, 3.12, 3.13 and 3.14; ruff check and
format clean; tsc clean; vitest 1349 passed; npm run build ok;
typescript/scripts/cross_check.py OK against gjallar-api. CHANGELOG 0.31.0
carries every operator-visible change; the test-only commits (32d2afd,
4a7da54, 46771ab) add none.

Open for the owner: practical-shaw was waiting on a choice between (a)
document the difference, (b) both write LF, (b) + keep endings and (c) npm
writes CRLF, and its drafted (b) + keep endings is what landed (revert 3d8fd2e
to choose again). The serial-tasks design (ecf4038) still awaits its three
decisions. The `card-profile` worktrees in all three repos belonged to the
feat-035 session running during this integration and were not touched.

# Integration — every parallel worktree into main (2026-09-29)

Owner request: fold every gjallar-sdk / gjallar-api / gjallar-web worktree
into main, then remove the worktrees and `claude/*` branches. Each worktree's
uncommitted patch was proven in or out of main by replay, backed up to
`.git/claude-worktree-backups-2026-09-29/`, integrated one per commit with the
full gates in between, then removed. Nothing pushed; 0.31.0 unpublished.

- [x] d4f8594 npm anthropic/openai scaffolds compile under tsc strict (magical-noether)
- [x] d5e74c4 dead wrap-era helpers out of scaffold.ts (ecstatic-kare; header fixes applied)
- [x] 254a139 CrewAI scaffold runs a copy of the crew per request (musing-wu)
- [x] 97f988c npm .env.example runs a TS entry with tsx (clever-wright)
- [x] 4f013a6 npm init writes the entry file atomically (trusting-lamport)
- [x] 26dbcf3 skill + DESIGN.md describe .mjs/.mts; skill floor 0.31; package.json deviation recorded (elastic-austin)
- [x] ae419ea pip import TODOs ask for what the handler uses (charming-snyder stopped at RED; GREEN written here)
- [x] 7f5e986 task health: decline while tasks keep failing, in 0.31.0 not 0.32.0; security option A (documented in the glossary); BREAKING npm direct `session_id` -> `context_id` (compassionate-shtern)
- [x] ae09a7d retired --framework keys reach their message in pip; argparse choices removed (happy-fermat, found the bug in main's retirement)
- [x] 7fc341b npm langchain scaffold keeps memory per conversation (determined-knuth)
- [x] 4c03626 every file init writes is written atomically (happy-lichterman; replaces the private init.ts helper)
- [x] 81a6dcb Claude scaffold keeps each task's tools; refuses options that mix customers (goofy-brahmagupta)
- [x] b418417 pip init reads and writes UTF-8 (zealous-curie)
- [x] 0bee55c init reports every file it changes, and which write failed (mystifying-shirley; merged with the two above, raise-expecting tests now assert the report)
- [x] ecf4038 design only: one conversation's tasks one at a time (pensive-nash; awaiting three owner decisions, worktree kept)
- [x] b77e76e deep-JSON verify test deep enough on Python 3.12/3.13 (fervent-bun; proven failing before / passing after on 3.12)
- [x] b6150d7 pip init --dry-run leaves no directory behind (keen-sammet; one mkdir, after the dry-run return, inside writing())
- [x] gjallar-web bf7f8d3 agentPrompt.ts re-synced with the SDK skill
- [x] 0428ea4 npm langchain scaffold sends the reply, not the serialized thread (trusting-allen; plus a null guard written here)
- [x] 68b9d00 + gjallar-api 779a855 A2A 1.0 method names and wire shapes, legacy dialect kept (feat-034, the "Dots vs Gjallar" session; cross_check 18/18, api 6192 passed)
- [x] goofy-wilson (evaluation cost test under load) — landed 2026-09-30 as 32d2afd, below

## Review — integration (2026-09-29)

Already in main and removed without a commit: busy-clarke, peaceful-hamilton,
vigorous-kilby, heuristic-rhodes (+ its `rebased` scratch), interesting-mayer.
Open for the owner: whether task health belongs in 0.31.0 (merged there) and
security option A; the three decisions in the serial-tasks design (ecf4038,
not built). gjallar-web's agentPrompt.ts is re-synced (bf7f8d3): deploy the
site only after the SDK release it describes.

# Self-evaluation never waits for a task (follow-up to 0.31.0; version set at integration)

Owner request 2026-09-29: an `async def` eval_llm ran on the one worker loop —
and so the one default thread pool — every async task handler shares. Measured
with google-adk 2.10 and boto3 1.43: a blocking ADK tool held an async
evaluator 25.1 s; sixteen Bedrock tasks in `asyncio.to_thread` left one no
thread (unavailable after 10 s, 0 model calls). Fix it without breaking async
clients shared across loops; tests first; document the concurrency model in
typescript/DESIGN.md. Git is NOT authorised: implement, verify, stop.

Built in `.claude/worktrees/heuristic-rhodes-8894c5` on the then-uncommitted
0.31.0 diff; when 0.31.0 (6682870) and the openai-assistants retirement
(c8cead7) landed on main, rebased by applying this change's patch 3-way onto
c8cead7 in a detached scratch worktree (the auto-mode classifier refused
discarding the old worktree's copy; it is left as it was). Conflicts: the
retired template (dropped this change's openai-assistants ask with it) and one
docstring. Per the 0.31.0 session's coordination note (six sibling tasks, one
integrator): no version bump and no versioned CHANGELOG heading here — the
paragraph goes in the final report.

- [x] Found a third shared resource: the handler slots. With
      `GJALLAR_HANDLER_CONCURRENCY=1` (the documented escape hatch) a question
      waited for the running task whatever kind of function answered it — in
      npm too (one semaphore)
- [x] RED first: tests/test_evaluation_concurrency.py — blocked loop 1.56 s,
      full pool 2.00 s, one slot 2.01 s (def) / 2.00 s (async def), all vs a
      0.5 s budget; two guards that pass by design (no eval_llm → the question
      still takes a task slot; =1 → questions take turns). npm mirror in
      typescript/tests/server.test.ts "self-evaluation slots": 1.97 / 2.00 s RED
- [x] Design divergence (ADHD, 5 isolated frames, 30 ideas) — separate lanes
      at every layer won; traps recorded (process/port split changes the wire,
      asyncio.run per request breaks every task handler's module-level client,
      stall-triggered failover makes the client hazard appear only under load)
- [x] GREEN, Python: `_BackgroundLoop` (one class, two instances: loop
      `gjallar-worker` for task handlers, `gjallar-eval` for an async
      eval_llm, each with its own named default pool); `_get_eval_limiter()`
      (same token count, never the tasks'), chosen in the one dispatch helper
      by the pipeline's own routing rule
- [x] GREEN, npm: `getEvalLimiter()` + `dispatchLimiter`, same rule
- [x] One routing predicate per SDK (`routes_to_evaluator` /
      `routesToEvaluator`) for the pipeline, the slots and the error label: a
      focus agent caught npm's slot choice using `!== null` where the pipeline
      used `!= null`, so an `evalHandler` plain JS set to `undefined` ran the
      handler from the question's slots (peak 2 at =1). RED first
- [x] Question slots follow the task slots after any reset (RED: stale 64)
- [x] DESIGN.md "Concurrency model": where each call runs, both SDKs; what is
      NOT isolated (GIL / one JS loop; Node's libuv pool behind dns.lookup)
- [x] Research agents on the real packages, local mocks, two persistent
      loops: one `AsyncOpenAI` shared across loops failed 30/30 on openai 3.20
      (raw RuntimeError, no retry) and on 2.54 was retried — billed twice —
      and left customer tasks hanging for good in every concurrent run;
      openai-agents shares a module-global pool (`shared_http_client`);
      CrewAI (per-LLM clients) and claude-agent-sdk (per-call subprocess) are
      safe as written
- [x] Scaffolds: `tests/test_scaffold.py` — no async `ask` reaches an object
      the handler reaches (RED on openai-assistants' `_client` before its
      retirement); openai-agents' ask on its own client (`async with
      AsyncOpenAI(max_retries=0)`, `MultiProvider(openai_client=...)`, model
      objects rebuilt on the same API: the name alone moved Chat Completions
      to Responses) — 0 failures in 16 scenarios on 0.20 and 0.22
- [x] Crossed-loop notice, Python only (`_loops.py`): asyncio's own refusal
      anywhere in a failure's chain → one fixed WARNING per process, then
      DEBUG; never the error's text. Real `httpx.AsyncClient` shared against a
      keep-alive server reproduces it both ways (question after task, task
      after question). Mutation-checked: each of its two call sites is caught
- [x] LangGraph: its ask shared langchain-openai's cached pool with the
      graph's ChatOpenAI (0.3.35 and 1.6.6): on a mock the evaluator failed
      30/30 interleaved, and bursts beside it failed 11-14/45 tasks (openai
      3.20) or hung a whole wave of 15 (2.54). Now `http_async_client=
      httpx.AsyncClient()` where the model has that field and OPENAI_PROXY is
      unset (another provider fails every call on the unknown kwarg; a proxy
      refuses it and already gets a private pool): 0 failures, 0 hangs.
      Still exposed, and said so in the template: langchain-anthropic has no
      way to give a model its own pool
- [x] Gates on the rebased tree: pytest 1021, ruff, tsc, vitest 885, build,
      cross_check.py ("npm gjallar-sdk is wire-aligned")
- [x] Code review (code-reviewer agent): 0 critical, 0 high; acted on:
  - the crossed-loop notice's check-then-set raced — four failures at once
    logged four WARNINGs (reviewer reproduced 12/300 at a 1 µs switch
    interval); now one lock, RED first with a flag that is slow to read
  - openai-agents' ask opened a client per call: now built once and kept,
    like the other templates', since every evaluation runs on one loop — and
    a background loop that has to be started again now says so, because
    clients kept from the old one stop working (RED first)
  - not acted on here: the 0.31.0 CHANGELOG lines this makes false (the
    integrator owns CHANGELOG; replacement text in the report); an unbounded
    wait in `_BackgroundLoop.run`, carried over unchanged (follow-up)
- [x] End-to-end on this SDK (verification agent; real packages, both
      stacks, local keep-alive mock, through each file's own /a2a): fixed
      langgraph 720/720 tasks and 720/720 questions; openai-agents with its
      kept client 1230/1230 each (1 connection where per-call used 20, same
      latency, no exit noise); 0 hangs, 0 retries, 0 notices. c8cead7's
      templates on the same SDK: up to 20/20 tasks or questions failed per
      run, 8/30 tasks stuck until unrelated traffic woke their loop, the
      notice once per affected run; on openai 2.54 retries hid it as 79
      requests for 40 calls
- [x] Final gates: pytest 1023, ruff, tsc, vitest 885, build, cross_check.py
- [ ] Commit / tag / publish — owner's call, through the integrating session
- [x] Handover to the integrating session and the owner: the patch against
      c8cead7 (tasks/todo.md left out — the integrator owns it), the CHANGELOG
      paragraph, the 0.31.0 sentences this makes false, the ADK/Bedrock
      recommendation (stay plain defs)
# npm `gjallar init`: a CommonJS TypeScript project gets `.mts`

Owner request 2026-09-29: the entry file `init` writes into a CommonJS
TypeScript project (`"type": "commonjs"` or no `type`) is `gjallar_deploy.ts`,
which fails `tsc` (TS1470 + TS1309) and `npx tsx` ("Top-level await is
currently not supported with the "cjs" output format"). Write `.mts` there, as
the JavaScript path writes `.mjs`. Git is NOT authorised.

Reproduced before any change (scratch projects, tsc 5.9.3 and 7.0.2, tsx
4.23.15): every CommonJS setup fails under tsx; tsc fails under `nodenext`
(TS1470/TS1309) and `module: commonjs` (TS1343/TS1378). Renaming to `.mts`
fixes tsx everywhere and tsc under `nodenext` / `bundler`; a tsconfig with
`"module": "commonjs"` still rejects it (it ignores the extension).

- [x] Tests first, each RED for the missing behaviour (7 RED on the first
      run, every one for the missing behaviour):
  - [x] `inspectProject`: type-less and `"commonjs"` TS projects → `.mts`;
        the `.ts` pin moves to an ESM TS project (it pinned the bug)
  - [x] `cmdInit` in a CommonJS TS project: writes `gjallar_deploy.mts`,
        never `.ts`; banner, Dockerfile CMD and `.env.example` name it;
        package.json gains no `main` / `start`
  - [x] `mergePackageJson`: the CommonJS warnings name `.mts` / `.ts` for
        TypeScript (they said `.mjs` / `.js` whatever the language)
  - [x] `--out` on a fresh scaffold: package.json `main` / `start` name the
        file written (pre-existing: they named `gjallar_deploy.js`)
  - [x] a workspace child holding only `gjallar_deploy.mts` is an agent
- [x] Implement: one `adapterExtension(lang, moduleKind)` rule used by the
      detector, the fresh package.json and the warnings; mutation check: 8
      realistic regressions, each turns the suite red
- [x] npm README: the scaffold sentence names `.mjs` / `.mts`
- [x] No DESIGN.md deviation: Python has no module system to choose for
- [x] Gates: tsc clean, vitest 840/840, build, pytest 943 passed (1 known
      warning), cross_check OK; the scratch matrix again (below); also green
      on top of the uncommitted 0.31.0 worktree (889/889)
- [ ] Version bump + versioned CHANGELOG heading: deferred to the 0.31.0
      integrator (coordination note from that session); paragraph in report

## Review — CommonJS TypeScript entry (2026-09-29)

- End to end, 15 scratch projects (custom / anthropic / openai in five
  setups), tsc 5.9.3 and 7.0.2, tsx 4.23.15. Before: 12 of 15 crashed under
  tsx; tsc failed under `nodenext` (TS1470, TS1309) and `module: commonjs`
  (TS1343, TS1378). After: all 15 start under tsx; CommonJS projects under
  `nodenext` and `bundler` type-check clean; ESM projects still get `.ts`.
- Not fixed, by design: a tsconfig with `"module": "commonjs"` still reports
  TS1343 / TS1378 on the `.mts` entry, because that setting ignores the
  extension. tsx runs the file either way.
- Code review (code-reviewer subagent): approve, no findings.
- Found on the way and filed as follow-ups, not changed here: the TS
  `anthropic` template fails tsc strict in every project (TS2769, the
  `x-api-key` header is `string | undefined`); `.env.example` suggests
  `node --env-file` for a TypeScript entry; dead wrap-era helpers in
  `commands/scaffold.ts`; DESIGN.md's "always sets `type: module`" and the
  skill's "gjallar_deploy.ts / .js" line.
- Left as is: `verify`'s troubleshooting hints say `node gjallar_deploy.js`
  whatever the project — fixed text by design (pip transcript parity), and
  `verify` only has a URL, not the project.

## Handoff to the release integrator

No version bump and no versioned CHANGELOG heading here, at the 0.31.0
session's request (it bumps once for the sibling tasks). A message carrying
this expired unapproved, so it is recorded here instead.

- Fits on top of the uncommitted init-eval-llm worktree: `git diff --
  typescript` passes `git apply --check` there (one 4-line offset in
  scaffoldCommand.test.ts); that tree plus this patch: tsc clean, vitest
  889/889.
- `mergePackageJson(existing, lang)` gained a required parameter (internal;
  only init.ts calls it). New `adapterExtension(lang, moduleKind)` in
  project-detection.ts, not re-exported from index.ts.
- The owner started four follow-up sessions from this task, none bumping a
  version: the TS `anthropic` template failing tsc strict (TS2769) in
  adapters.ts; the `.env.example` run hint (`envExample` in templates.ts and
  its init.ts caller); the dead helpers in commands/scaffold.ts; and the docs —
  typescript/DESIGN.md line 48 ("always sets `type: module`", stale since
  0.22.0, next to init-eval-llm's line-49 edit) and both SKILL.md copies, which
  the "init now writes eval_llm" skill session also edits.

CHANGELOG paragraph for the release that carries this:

**`gjallar init` (npm) writes `gjallar_deploy.mts` in a CommonJS TypeScript
project.** A TypeScript project whose package.json declares no `type`, or
`"type": "commonjs"`, got `gjallar_deploy.ts`. tsc and tsx read a `.ts` file
there as CommonJS, where the entry's top-level `await` and `import.meta` are
errors: `tsc` failed with TS1470 and TS1309, and the documented
`npx tsx gjallar_deploy.ts` stopped at "Top-level await is currently not
supported with the "cjs" output format". `.mts` is ESM whatever the package
says, as `.mjs` already was for JavaScript, and the next-steps banner, the
Dockerfile `CMD`, `.env.example` and the package.json warning all name it.
One setup still objects: a tsconfig with `"module": "commonjs"` applies
CommonJS rules whatever the extension, so its `tsc` reports the file (TS1343,
TS1378). Exclude it there or give it a tsconfig of its own; tsx runs it either
way. Also: `--out` on a fresh scaffold now reaches package.json's `main` and
`start`, which named `gjallar_deploy.js` whatever was written. The Python
package writes `.py` and is unchanged. Nothing on the wire changes.
# Security — the Claude Agent SDK scaffold hands a customer's text to Claude Code as typed input

Owner report 2026-09-29: unless verbatim prompts are on, Claude Code expands
`@/path` in the prompt into that file's contents before the model sees it, even
with `tools=[]`; the generated task handler (pip `query(prompt=message)`, npm
`options: myAgent`) serves real customer tasks that way. Git is NOT authorised:
implement, verify, stop. Coordination (peer session "Wire eval_llm into gjallar
init scaffolds", integrating six sibling tasks into one release): no version
bump and no versioned CHANGELOG heading (the paragraph goes in the report);
built on main c8cead7 (0.31.0 and the openai-assistants retirement, both
committed there mid-task); this change also does the sibling task "Pass the
operator's options in the Python Claude scaffold" (same line).

- [x] Reproduce end to end (scratch harness: real CLI 2.1.284 via SDK 0.2.161 /
      0.3.284, mock Messages API, planted traps). Unfixed pip and npm scaffolds:
      the secret file reached the model; user + project CLAUDE.md, skills and
      commands reached it; user, project and local hooks and both MCP servers
      ran; pip never passed the operator's options. Also found: a customer
      message `/name` ran that project slash command's shell line.
- [x] Decide the "consider" items by evidence: `setting_sources=["project"]`
      when the operator set none (drops ~/.claude, ~/.claude.json MCP servers
      and settings.local.json, keeps the agent's own project config);
      `strict_mcp_config` stays the operator's (it would drop the project's own
      .mcp.json); `[]` would drop the project CLAUDE.md.
- [x] Tests first, RED: pip tests/test_claude_agent_sdk_scaffold.py (runs the
      rendered handler against a stand-in SDK; 9 of 9 RED, "query() got no
      options"), npm typescript/tests/claudeAgentSdkScaffold.test.ts (the
      rendered JS, and the TS with types stripped; 6 RED, 10 green guards of
      what npm already did). The duplicate-line test also exposed an old bug:
      `claude_agent_sdk==0.2.160` got a second `claude-agent-sdk` appended.
- [x] Both templates: `for_customers` / `forCustomers` merged under the
      operator's options; pip passes `my_agent` at all; import TODO names the
      options; pip requirement floor `claude-agent-sdk>=0.2.158`
      (`_ensure_requirement` compares PEP 503 names, not whole specifiers)
- [x] Guide 07 (the risk, what the scaffold does and costs, what an existing
      file must change, the CLI a SDK version brings), npm README note,
      DESIGN.md accepted deviation (pip cannot see an explicit
      `verbatim_prompts=False`; the vendors find their CLI differently)
- [x] Harness re-run on the fixed scaffolds, pre- and post-rebase: no secret,
      no `~/.claude` context, no customer shell line, operator options used,
      only the project's hooks and MCP. TS variant compiles against the real
      0.3.284 types (untyped literal, typed Options, `{}`); against 0.2.117 it
      fails with TS2353/TS2339 naming `verbatimPrompts`, as the docs say.
- [x] Rebased onto main c8cead7 in a scratch clone first (two conflicts: the
      template's import block, this file), then into the worktree; the
      stand-ins gained the names 0.31.0 imports (`ResultMessage`,
      `evalLlmFrom`)
- [x] Gates on c8cead7: pytest 1010, ruff clean, tsc 0, vitest 895, build 0
- [x] Review round (security + code/parity reviewers, both approve, no
      critical/high): acted on the CLI-fallback caveat, the TS comment that
      said "ignore" where TypeScript fails to compile, and the missing check
      that verbatim stays on beside explicit setting sources (mutation-checked:
      coupling the two now fails 3 pip and 6 npm cases)
- [x] Compose with the sibling "operator's options" patch (worktree
      peaceful-hamilton-779a5c): take this template, docstring and import
      TODO (theirs says to delete `options=my_agent`, which would drop the
      defaults; both add a `claude-agent-sdk` dict key, which ruff flags as
      F601), keep their tests. Checked on c8cead7 with this patch plus only
      their tests: pytest 1012, tsc 0, vitest 898, their 2 + 3 cases green.
- [x] cross_check.py from the gjallar-api venv: "OK — npm gjallar-sdk is
      wire-aligned" (no wire shape changed)
- [ ] Owner: version bump (asked for; the integrator asked every task not to)

# 0.31.0 — `gjallar init` answers self-evaluation in every tool-running scaffold

Owner request 2026-09-29: 0.30.0 shipped `eval_llm_from` and docs saying a
handler that runs tools needs `eval_llm`, but `gjallar init` still writes
tool-running agents without one, so Gjallar's "can you do this?" question
reaches the tools. Each scaffold whose handler runs tools gets
`eval_llm=eval_llm_from(ask, actions)` (npm: `evalLlm: evalLlmFrom(...)`), an
`ask(system, prompt)` that is one plain, tool-free call on the framework's own
model client, and a one-line comment saying why. Both SDKs, tests first. Git is
NOT authorised: implement, verify, stop.

Worked in `.claude/worktrees/init-eval-llm` (branch `claude/init-eval-llm`):
the main checkout holds another session's uncommitted 0.30.0 review round,
about to be published, which a 0.31.0 version stamp must not reach.

- [x] Every framework call confirmed against the vendor's current release by
      a research agent per framework, each `ask` run against a local mock
      provider: one request, no tools, the timeout fires (claude-agent-sdk
      pending)
- [x] Tests first, RED before any template changes (pip: test_scaffold.py;
      npm: scaffoldOutput.test.ts), 40 + 30 RED on the first run:
  - [x] every template is classified: tool-running, provider-backed, custom
  - [x] tool-running → `eval_llm_from(ask, actions)` with a comment above it;
        the rest → no `eval_llm`
  - [x] `ask` is one module-level function of (system, prompt), never drives
        the wrapped agent, passes no tools; `eval_llm_from` is imported
  - [x] each framework's confirmed model call is emitted; new packages reach
        requirements.txt / the install hint; every env var a file names
        reaches .env.example
- [x] `define_agent(eval_llm=...)` is a named parameter (it was **kwargs
      only, which test_adapters' signature guard rejects), RED first
- [x] Two older guards amended, not bypassed: "no optional kwargs" allows
      exactly `eval_llm=eval_llm_from(ask, actions)`; "no system prompt in a
      wrapping template" exempts ask(), whose `system` is Gjallar's prompt
- [x] Templates (pip `_adapter_sources.py`, npm `adapters.ts`) + both design
      notes (a third documented exception: `eval_llm` is code, settable
      nowhere else) — all but claude-agent-sdk
- [x] ADK guide: `gjallar init` now writes the `eval_llm` it shows; the
      snippet builds the client on first use, uses gemini-3.5-flash
- [x] langgraph's StrOutputParser variant (not the researched `reply.text`,
      a method on langchain-core 0.3) run against langchain 0.3 AND 1.x: str
      on both, one request, 10 s cut on a silent and a trickled body, two
      evaluations through the agent's own /a2a
- [ ] RELEASE-BLOCKING (corrected 2026-09-29): skill phase 4h ("then pass
      eval_llm=...") must ship in the SAME release. The skill is packaged in
      the wheel and the npm tarball and `init` writes it into the project,
      so an agent following it adds a second eval_llm next to the
      scaffold's: SyntaxError in Python, TS1117 in .ts, a silent override in
      .js. Sibling session "Tell the gjallar-agent skill init now writes
      eval_llm" owns it (with gjallar-web's generated `agentPrompt.ts`: set
      GJALLAR_SDK_DIR to the SDK worktree for sync-agent-prompt.mjs and
      agentPromptSync.test.ts, or the drift check silently skips).
- [x] DESIGN.md module-map row (no accepted deviation: the rule is the same
      in both SDKs); CHANGELOG 0.31.0; version 0.31.0 in the four stamps +
      package-lock (its two version fields, nothing else)
- [x] Gates (2026-09-29): pytest 1009 passed (941 before; 2 warnings, the
      same Pydantic deprecation as before); ruff check + format clean; tsc
      clean; vitest 872 passed (829 before); npm run build; cross_check.py
      from gjallar-api against this worktree's build: "OK — npm gjallar-sdk
      is wire-aligned", every check passing
- [x] Every generated file run end to end against the real framework
      packages, through the agent's own /a2a, by verification agents (mocked
      providers on loopback, egress blocked, a recording tool on the
      operator's agent, and a control run with eval_llm removed that DID run
      the tools): key unset → unavailable; verdict ×2 at one request each;
      `probe` → decline with no model call; silent and trickled replies →
      unavailable. npm .ts variants typecheck on TS 5.9, 6.0 and 7.0
- [x] Owner 2026-09-29: merge every worktree into main locally (no push),
      then remove all worktrees and claude/* branches; wait for the busy
      follow-up sessions rather than merge their half-done edits; retire the
      openai-assistants template. This commit lands first (rebased onto
      1cf9f8c; only tasks/todo.md conflicted), the follow-ups join 0.31.0
      as they finish.
- [ ] Tag / publish — needs the owner's go-ahead AND the skill fix (phase
      4h) in the same release

## Review — 0.31.0 (2026-09-29)

- What the verification changed, each time for a measured reason:
  - Bedrock `retries={"max_attempts": 1}` was two tries (botocore counts
    retries); `total_max_attempts` is one.
  - A per-read client timeout let a trickled reply run 20-31 s, so the async
    asks carry a wall-clock deadline (wait_for / asyncio.timeout; npm abort
    signals). Making ADK and Bedrock async for the same reason put their ask
    on the worker loop async handlers share, where a blocking ADK tool held
    it 25 s and 16 busy Bedrock tasks starved it — so those two went back to
    plain defs (the v1 code, verified code-identical, 0.00 s under the same
    contention). test_ask_is_bounded_without_waiting_behind_task_handlers
    pins the split.
  - CrewAI's eval LLM built on first use (code review); the Claude stream
    closed with contextlib.aclosing (no stray aclose errors).
  - The ADK guide snippet it copied built the client at import (crashes
    without a key) on gemini-2.5-flash (limited since 2026-09-18).
- Code review: 0 critical, 0 high; both mediums acted on.
- Spawned, out of scope: Python Claude handler ignores `my_agent` (npm
  passes it); `.ts` in CommonJS TS projects; the openai-assistants template
  drives an API OpenAI shut down 2026-08-26 (owner's call); the skill's
  phase 4h + gjallar-web's generated prompt; async evaluators sharing the
  task loop (an SDK design question with a cross-loop client hazard).
- Not verified: real providers (mocks only — no credentials), the Bedrock
  IAM wording, LangChain with a non-OpenAI provider.

# 0.30.0 (cont.) — review round before publishing

Owner request 2026-09-29: fold the worktrees into main, commit and push every
repo, redeploy gjallar-api and gjallar-web, republish the SDK if needed, and
"fully review and fix". Three independent reviewers read the unpublished
0.30.0 (Python SDK; the npm port; the docs across all three repos). Every
finding was reproduced before acting on it.

- [x] pip `verify` stops passing a `null` card and stops raising on a card,
      reply, `error`, URL or body of the wrong shape (tests first: 31 of 34
      RED in tests/test_verify_malformed.py); npm mirror
      typescript/tests/verify-malformed.test.ts (35). `gjallar publish` shared
      the crash through the gate probe.
- [x] `eval_llm_from`: a reply carrying two different verdicts has none (the
      Python reviewer's decoy and a draft-then-correction, RED first in both
      packages); the same verdict twice still counts.
- [x] npm `pyRawDecode` refuses an integer literal over 4,300 digits as
      CPython's `int()` does (the npm reviewer's parity break: different
      verdicts from the same reply).
- [x] npm verify: an invoke URL that is not a string names no origin, as in
      pip (a list holding the right URL passed; a deeply nested one threw
      outside every check).
- [x] Docs round (writer subagent, reviewed): the three GJALLAR-spec copies
      re-synced — the packaged two had lacked the input-required section
      since 0.29.0 — plus tests/test_spec_copies.py; migration shim, npm
      README verify section, guides 04/07 counts and budget, cli.ts comment.
- [x] Differential checks, Python vs Node: 12,000 generated replies (no
      outcome differs; the one logged-reason difference is DESIGN.md's), and
      7,000 well-formed and broken URLs through the verify helpers (0 differ).
- [x] Not changed, by design (raised by both code reviewers): a message with
      no Gjallar metadata that carries the question's header and markers goes
      to `eval_llm`. A deployed agent refuses unsigned callers and every
      signed Gjallar call carries metadata, so only a caller who pasted the
      markers reaches it, for their own request, and the eval path does less
      than the handler (one model call, no tools).
- [x] Commit / tag / publish: d183808 tagged `v0.30.0` and `ts-v0.30.0`;
      npm published 14:47:46Z by the GitLab pipeline; PyPI via twine from
      `git archive d183808` (served digests equal the built files);
      gjallar-api pinned in d8248e0, contract check 5/5 at 0.30.0

# 0.30.0 (cont.) — the npm `gjallar verify` behaves like the pip one

Owner request 2026-09-28: `typescript/src/commands/verify.ts` must behave like
`src/gjallar/_verify_cmd.py` (the ground truth); the four differences found in
the review round below are not accepted deviations. Git is NOT authorised:
implement, verify, stop. Expectations come from the real Python `cmd_verify`
run on the same scenarios, pasted as literals.

- [x] Tests first (verify.test.ts, cli.test.ts), each RED before its fix
      (53 RED on the first run, every one for the missing behaviour):
  - [x] the reply check SKIPs an agent whose own gate names `missing_proof`
  - [x] the signature gate passes only `missing_proof`; another reason or no
        Gjallar envelope fails; the probe reads the reason from the body
  - [x] reader-facing check names, the detail column (55), the 62-wide rule
  - [x] summary line, "Not tested" block, "ready to publish" footer, hint and
        gate wording (publish's warning shares the accepted-calls hint;
        publish.test.ts now pins the words, as test_publish.py does)
  - [x] detail text echoing the agent: `None` for an absent error member,
        Python's repr of the unknown-method body, code-point counts, Python
        whitespace, a non-text part fails the artifact like Python's join
  - [x] URLs compared as written (`urllib.parse`), not WHATWG-normalised:
        origin check, localhost test, the squatter hint's port
- [x] Implement until green; mutation check: 14 realistic regressions, each
      turns the suite red
- [x] DESIGN.md "Accepted deviations": what stays different, and why
- [x] CHANGELOG 0.30.0: the npm verify now grades like the pip one
- [x] Gates: pytest, ruff, tsc, vitest, build, cross_check; both CLIs run
      against the same live agents and their output diffed
- [x] Commit / tag / publish — done 2026-09-29 (review round above)

## Review — npm verify parity (2026-09-28)

- Review round (code-reviewer, APPROVE, 0 critical/high), every finding
  acted on: the end-of-run printing moved to `commands/verify-report.ts`
  (verify.ts 760 → 655 lines); a misconfigured gate (a refusal naming
  another reason) and a running agent with no card are now transcript
  tests; DESIGN.md records the unreadable-port crash. Mutation check: 16
  realistic regressions, each turns the suite red.
- Gates, after the review round: pytest 902 passed (1 warning, the same
  Pydantic deprecation as before); ruff check clean, ruff format 70 files
  clean; tsc exit 0; vitest 22 files / 789 passed (750 before); build exit
  0; cross_check "OK — npm gjallar-sdk is wire-aligned" incl. "unsigned
  rejected (401, missing_proof)".
- Live: the pip and npm CLIs verified the same four real agents (pip open,
  pip strict, npm open, npm strict) — output identical byte for byte after
  normalising only the card timing and `python`→`node` in the run commands;
  exit codes equal. The strict agents: 2 not tested, exit 0 (npm used to
  print `[FAIL] message/send status 401`, exit 1).
- Found, not fixed (Python side, out of scope): Python's verify passes an
  agent whose card is the JSON literal `null` — no card line, "no problems
  found", exit 0 — and raises a traceback on several malformed replies
  (recorded in DESIGN.md). Commit 593d001's message says the footer is
  "suppressed on localhost and while the gate still accepts unsigned calls";
  the Python code never suppressed it, and the port follows the code.
  `docs/protocols/GJALLAR-migration-http-shim.md` still lists five old check
  names.

# 0.30.0 — say when the default self-evaluation breaks, and ship a ready evaluator

Owner decision 2026-09-28 ("即刻做"), from the deploy_agents investigation: five
of six production agents sent Gjallar's "can you do this?" question to a
handler that ran tools on it and replied in prose, so Gjallar routed them on
its own guess. Git is NOT authorised: implement, verify, stop.

- [x] Docs: without `eval_llm` the question reaches the normal handler, which is
      safe only for a model that does nothing else — said wherever developers
      read it: README, TS README, docs/README, glossary, guides 01/02/03/04/07
      + guides/README, a2a-protocol, broadcast-discovery-pattern, all three
      GJALLAR-spec copies (packaged two still byte-identical), both SKILL.md
      copies (new phase 4h + report line + reference; "Install 0.30 or
      later"). Website (gjallar-web, en + zh-TW): Docs, Deploy, landing,
      dashboard guide, the registration panel (a JSON-RPC error fails it),
      agentPrompt.ts re-synced. gjallar-api: its "how to register" help text
      and the EvaluateRequest docstring stopped saying "no extra code".
- [x] `gjallar.evaluation`: `eval_llm_from(ask, capabilities)` — answers the
      registration `probe`, reads only the task, checks the verdict in code,
      says "unavailable" instead of inventing one. Tests first
      (tests/test_evaluation.py: RED on import, then green). Partial-fit
      scoring is left to Gjallar's own question, not hard-coded.
- [x] Router: a question arriving with NO Gjallar metadata (header + both
      markers) is routed like a flagged one; a message that carries Gjallar
      metadata is routed by the flag alone, and a customer quoting the header
      is still a customer (tests first — the unflagged test RED, the guards
      green before the change)
- [x] Python docstrings (agent.py, simple.py, server.py, package docstring)
- [x] TypeScript parity: evaluation.ts, pyRawDecode (CPython raw_decode port),
      server.ts routing, root exports, vitest mirror, DESIGN.md deviations
      (1000-level depth cap, non-ASCII digits, huge integers, TS awaits any
      thenable). Fuzzed: 7,109 replies, 0 Python/TS mismatches.
- [x] Robustness round (found by the port's fuzzing): the evaluator never
      raises — RecursionError (3.11), OverflowError, non-text replies, async
      ask; replies read to MAX_REPLY_CHARS=8000 (100 KB of braces: 36 s →
      0.04 s). Tests first (9 RED).
- [x] 0.29.2 → 0.30.0 in all four stamps + package-lock (only its two
      version lines moved); one CHANGELOG (the repo has no separate npm one)
- [x] Gates (2026-09-28): pytest 872 passed; ruff check + format clean (70
      files); tsc exit 0; vitest 22 files / 720 passed; build exit 0;
      cross_check "OK — npm gjallar-sdk is wire-aligned" incl. self-eval
      routing
- [x] Review round, every finding fixed. Code: text recognition narrowed to
      messages with no Gjallar metadata (a Gjallar task that quotes the
      question stays a task). Docs: evaluation_task wording (word-matching vs
      model evaluators), the 03-examples evaluate note, leftover "cheap path"
      comments in agent/simple (both languages), MIGRATION's 0.8.0 row, the
      website's Deploy label + a zh sentence + the landing sample, gjallar-api's
      internal docs + invoker docstring + help-bot seed text.
- [x] `gjallar verify` sends registration's own self-evaluation call — a new
      third check in both languages, graded as registration.py grades it, on
      its 20 s budget (tests first: Python 26 RED, TS 28 RED). Proven on a
      served agent: an eval_llm that raises now FAILS verify (exit 1) where it
      used to print "ready to publish". Every doc that counted or listed
      verify's checks updated, sample outputs replaced with a real run.
- [x] Commit / tag / publish — done 2026-09-29 (review round above)

## Review — final gates (2026-09-28, after the review round)

- SDK: pytest 902 passed (1 warning: Pydantic deprecation at
  capabilities.py:140, a file this change does not touch); ruff check clean,
  ruff format 70 files clean; tsc exit 0; vitest 22 files / 750 passed;
  build exit 0; cross_check "OK — npm gjallar-sdk is wire-aligned".
- gjallar-web: typecheck 0, lint 0, vitest 74 files / 693 passed,
  agentPrompt.ts current with SKILL.md.
- gjallar-api: 6101 passed, 16 deselected (eval); lint findings in the three
  touched Python files unchanged from HEAD (0 / 8 / 2).
- Real verify run against a served agent: no eval_llm and eval_llm_from both
  pass the new check; a raising eval_llm fails it, exit 1.
- Found, not fixed (out of scope, offered as a separate task): the npm
  `verify` fails a signed-only agent's reply check ("status 401") where
  Python marks it not tested, passes any 401/403 at the signature gate, and
  prints different check names and summary wording. Not recorded in
  DESIGN.md.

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

## Review — action consent receipts (2026-10-06)

- [x] Implemented per gjallar-api docs/design/specs/2026-10-06-action-consent-receipts.md
  (worktree ~/gjallar-worktrees/consent-sdk, branch feat/consent-receipts, uncommitted).
- [x] SDK py 2013 / ts 1682 tests; spec copies and skill copies byte-identical; CHANGELOG Unreleased entry; version not bumped.
- [x] Independent review findings fixed; cross-repo e2e with the api passes.
- [ ] Commit, release and deploy — each needs explicit permission.
