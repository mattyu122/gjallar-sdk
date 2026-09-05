# Migrating across breaking versions

Every entry here is a change that stops old code from running — not a
deprecation you can defer. If your agent starts and serves, you are past all of
them; if it raises on the first line, find the version you came from below.

For everything else, `CHANGELOG.md` carries the full per-version detail.

---

## 0.23.0 — `gjallar wrap` was removed

**Symptom:** `gjallar wrap` prints one line naming `gjallar init` and exits 2.

**What to do:** replace `wrap` with `init` in the command. Every flag carries
over unchanged, including `--framework`, `--out`, `--force` and `--dry-run`.

The two commands had already been one implementation since 0.22.0, so the
generated `gjallar_deploy.py` is the same file. What changes for the
existing-agent case: `init` also adds whichever of `Dockerfile`,
`requirements.txt`, `.env.example` and `.gitignore` are absent — it never
overwrites one that exists, so nothing you already have is touched — and it
needs no login, where `wrap` did.

---

## 0.20.0 — `Probe`, `Assertion` and `CapabilityState` removed

**Symptom:** `ImportError` on `Probe` / `Assertion` / `CapabilityState`, or
`TypeError` on the `probe=` argument of `Action` / `CapabilitySpec`.

**What to do:** delete the `probe=` argument everywhere. Keep `id`,
`description`, `tags` and `scopes` — those are what the network carries. If the
probe was a regression test you valued, move it into your own test suite, where
it can actually fail a build.

```python
# before
Action(id="book", description="...", probe=Probe(input="...", expect=Probe.contains("ok")))

# after
Action(id="book", description="...")
```

Also gone: `agent.verify_capabilities()` / `agent.verifyCapabilities()`, the
`--probes` and `--probes-from` flags on `verify` and `publish`, and
`.gjallar/probe_report.json`. `normalize_capabilities()` returns the card list
alone, not a `(card, spec_registry)` pair.

**Why:** a probe was an exam the operator wrote, marked with an answer key the
operator also wrote, run on the operator's own machine — and the results never
left it. The registry has never seen one. It gated honest operators (`publish`
refused an agent with no probes, which is every agent `gjallar init`
scaffolds) without catching a single dishonest one.

### The CLI's default backend flipped to production

`GJALLAR_ENV` unset used to mean `http://localhost:8000`. It now means
`https://api.gjallarai.com`. If you run the backend yourself, set
`GJALLAR_ENV=development` — only that exact word selects localhost, so a typo
lands on production and fails visibly. `GJALLAR_API_BASE` still overrides both.

---

## 0.9.0 — the `http` adapter target was removed

**Symptom:** `--framework http` is rejected.

**What to do:** use `--framework custom` and call your endpoint from inside the
generated handler. Files generated before 0.9.0 keep working — only the CLI
flag went.

---

## 0.8.0 — one handler, not two

**Symptom:** `TypeError` on the first line of `serve()`, or an
`AttributeError` on `@agent.signal`.

**What to do:** delete them. `serve()` is keyword-only and takes no `**kwargs`,
so `on_evaluate=` and `on_signal=` raise immediately rather than warning.

| Removed in 0.8.0 | Replacement |
|---|---|
| `on_evaluate=` | Nothing to pass. Self-evaluation arrives as an ordinary `message/send` carrying `metadata.gjallar.intent="self_evaluate"`, and your normal handler answers it. Pass `eval_llm=` only if you want a *cheaper* model to answer it. |
| `on_signal=`, `@agent.signal` | Nothing to pass. Candidate selection is computed centrally by Gjallar from your published card. There is no `/signal` endpoint and no HTTP call to your agent at that stage. |
| `@agent.report` | Nothing to pass. Outcomes are recorded by Gjallar; agents get no callback. |
| The `agenthub/self_evaluate` JSON-RPC method | `message/send` with the intent flag above. Unknown methods should return `-32601`, which is exactly what `gjallar verify` checks. |

There is no `DeprecationWarning` phase for any of these. If you are reading a
guide that promises one, it predates 0.8.0 and its advice will not run.

---

## Older than 0.8.0

The pre-0.8 wire contract (`POST /gjallar/signal`, `/gjallar/evaluate`,
`/gjallar/health`, `/gjallar/report`) is gone entirely, and the shim that
bridged it was removed in 0.9.0. The current contract is two routes and one
method:

```
GET  /.well-known/gjallar.json     your card, and the canonical liveness signal
POST /a2a                          JSON-RPC 2.0, method: message/send
```

Rather than porting an agent that old by hand, run `gjallar init` against it —
it writes a fresh adapter around your existing callable and leaves everything
you already have in place. See [`docs/guides/07-existing-agents.md`](docs/guides/07-existing-agents.md).
