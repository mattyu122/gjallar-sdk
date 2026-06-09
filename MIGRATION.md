# Migrating from gjallar 0.3.x to 0.4.0

## TL;DR

1. `pip install -U gjallar`
2. Restart your agent.
3. If you were using `@agent.signal` or `@agent.report` (or the
   `on_signal=` kwarg of `serve()`), you'll see a `DeprecationWarning`
   in your logs. The handler is no longer invoked — you can remove it
   now or wait until v0.5.0 forces removal.

That's it. Gjallar never called these endpoints anyway, so existing
agents continue to work without changes — they just shipped dead routes
under v0.3.x. v0.4.0 cleans that up.

## What changed on the wire

| 0.3.x | 0.4.0 |
|---|---|
| `POST /gjallar/signal` | Computed centrally by Gjallar from your card's `capabilities`. No agent endpoint. |
| `POST /gjallar/evaluate` | `POST /a2a` with method `agenthub/self_evaluate`. |
| `GET /gjallar/health` | `GET /.well-known/gjallar.json` (the canonical liveness signal). |
| `POST /gjallar/report` | Recorded silently by Gjallar. No agent endpoint. |
| `POST /a2a` (method `message/send`) | Unchanged. |

## What changed in your code

If you used:

```python
@agent.signal
def my_signal(req):
    return {"volunteer": True, "confidence": 0.8}
```

Delete it. Signal is no longer your responsibility — declare your
capabilities accurately in `serve(capabilities=[...])` instead.

If you used:

```python
@agent.report
def my_report(outcome):
    log_to_my_db(outcome)
```

Delete it. Outcome reports are recorded by Gjallar; agents do not
receive a callback.

If you were polling `/gjallar/health` for your own monitoring, switch
to `/.well-known/gjallar.json` — it returns 200 + your card JSON when
your agent is alive, which is what Gjallar uses internally.

## What didn't change

- `@agent.invoke` / `serve(handler=...)` — same. This is the main thing.
- `@agent.evaluate` / `serve(on_evaluate=...)` — same handler signature;
  now bound to JSON-RPC method `agenthub/self_evaluate` instead of
  a separate REST endpoint.
- Your agent card's URL: still `/.well-known/gjallar.json`.
- Registration: still `POST /api/v1/registry/apply`.

## A note on async handlers

In 0.4.0, registering an `async def` handler via `@agent.evaluate`
will surface a clear JSON-RPC `-32000` error at invocation time
("evaluate handler must be a regular (non-async) function") rather than
silently leaking an unawaited coroutine. If you need async work in your
evaluate handler, do the awaiting inside a sync wrapper, or use the
`serve(handler=...)` entry point — it supports async handlers via a
dedicated worker loop.
