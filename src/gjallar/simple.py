"""The one-call surface for the 90% use case.

Most agents want a single entry: "here is my handler, run it and speak Gjallar."
`serve()` is that entry. Internally it constructs an ``GjallarAgent`` and forwards
to the existing runtime, so both APIs share one implementation and one set of
protocol guarantees.

Example::

    from gjallar import serve, claude
    import os

    serve(
        name="Bella Italia",
        description="Italian restaurant. Wood-fired pizzas, fresh pasta.",
        capabilities=["reservations", "menu"],
        handler=claude(api_key=os.environ["ANTHROPIC_API_KEY"]),
    )

The ``handler`` argument is any sync or async callable.  Supported shapes:

    def handler(message: str) -> str: ...
    async def handler(message: str) -> str: ...
    def handler(message: str, ctx) -> str: ...
    async def handler(message: str, ctx) -> str: ...

``serve()`` introspects the callable and passes ``ctx`` only when the
handler declares it, so both shapes "just work" without extra configuration.
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import logging
import os
import threading
from collections.abc import Awaitable, Callable
from typing import Any, cast

from gjallar.agent import GjallarAgent
from gjallar.models import AgentContext
from gjallar.needs import NeedInput

# A user handler returns either a plain string (sync) or an awaitable of string.
Handler = Callable[..., str | Awaitable[str]]

logger = logging.getLogger("gjallar")

# The agent's public URL, read when neither ``public_url=`` nor ``harness=``
# names one. Setting it is how a deployment flips signature_mode='auto' to
# strict without editing the code that calls serve()/build_agent().
PUBLIC_URL_ENV = "GJALLAR_PUBLIC_URL"

# Sentinel distinguishing "caller did not pass this kwarg" from "caller passed
# None" (None is a meaningful value — it DISABLES a guard). Used by the harness
# convenience kwargs on build_agent()/serve().
_UNSET: Any = object()


# ---------------------------------------------------------------------------
# Sync → async bridge
#
# GjallarAgent's `handle_invoke` is synchronous. FastAPI calls it from inside an
# async request handler, which means by the time our wrapper runs the event
# loop is already live on the calling thread — `asyncio.run()` explodes.
#
# We solve this once for the library: a single daemon worker thread runs a
# dedicated event loop. Async user handlers are submitted to it with
# `run_coroutine_threadsafe` and the calling thread blocks on the future.
# The worker loop is lazy-initialized on first async call, so sync-only
# agents pay zero cost.
# ---------------------------------------------------------------------------

_worker_loop: asyncio.AbstractEventLoop | None = None
_worker_thread: threading.Thread | None = None
_worker_lock = threading.Lock()


def _ensure_worker_loop() -> asyncio.AbstractEventLoop:
    global _worker_loop, _worker_thread
    with _worker_lock:
        # Recreate on THREAD death, not on `not loop.is_running()`: a loop
        # whose thread has started but not yet entered run_forever reports
        # is_running()==False, so a second concurrent first-caller would
        # create a rival loop and orphan the first (requests run in parallel
        # threadpool threads now). Thread liveness is stable from the moment
        # start() returns, and a dead thread (loop crashed/stopped) still
        # triggers recreation.
        if _worker_loop is None or _worker_thread is None or not _worker_thread.is_alive():
            _worker_loop = asyncio.new_event_loop()
            _worker_thread = threading.Thread(
                target=_worker_loop.run_forever,
                name="gjallar-worker",
                daemon=True,
            )
            _worker_thread.start()
        return _worker_loop


def _run_coroutine_blocking(coro: Awaitable[Any]) -> Any:
    """Block the calling thread until ``coro`` resolves on the worker loop.

    Safe to call from sync code running on an event-loop thread because the
    worker loop is in a separate thread. Raises the coroutine's exception
    verbatim if the future fails.

    Context propagation: ``run_coroutine_threadsafe`` builds the driving Task
    on the worker loop's thread, which copies THAT thread's (empty) context —
    not the caller's. Without intervention, any ContextVar set on the request
    thread (e.g. the history-callback token set in ``server.py``) would be
    invisible to an ``async def`` handler, silently breaking ``history.fetch()``
    for async handlers while it works for sync ones. We capture the caller's
    context and re-apply it inside the worker task so both shapes behave
    identically.
    """
    loop = _ensure_worker_loop()
    parent_ctx = contextvars.copy_context()

    async def _runner() -> Any:
        for var, value in parent_ctx.items():
            var.set(value)
        return await coro

    fut = asyncio.run_coroutine_threadsafe(_runner(), loop)
    return fut.result()


def _wrap_handler(handler: Handler) -> Callable[[str, AgentContext], str | NeedInput]:
    """Adapt a user handler to the (message, ctx) -> str shape GjallarAgent wants.

    The user writes the simplest thing that works (``def f(message): ...``)
    and the wrapper fills in the missing bits:

    - sync vs async detected via ``inspect.iscoroutinefunction``
    - 1-arg vs 2-arg detected via ``inspect.signature``
    - async handlers run on a dedicated worker loop so they work from any
      calling context (sync scripts, FastAPI routes, tests using TestClient)
    """

    is_async = inspect.iscoroutinefunction(handler)
    try:
        params = inspect.signature(handler).parameters
        wants_session = len(params) >= 2
    except (TypeError, ValueError):
        # Builtins / C-impl callables may not expose a signature. Assume
        # the conservative 1-arg shape and let runtime errors surface.
        wants_session = False

    def _adapter(message: str, ctx: AgentContext) -> str:
        args: tuple = (message, ctx) if wants_session else (message,)
        if is_async:
            result = _run_coroutine_blocking(cast(Awaitable[str], handler(*args)))
        else:
            result = handler(*args)

        if isinstance(result, NeedInput):
            return result  # the SDK ends the invocation asking for it
        if not isinstance(result, str):
            result = str(result)
        return result

    return _adapter


def _public_url_from_env() -> str | None:
    """The deployment's public URL from ``GJALLAR_PUBLIC_URL``, or None.

    Called only when no explicit ``public_url`` was given (kwarg or ``harness=``),
    mirroring ``_api_base()``'s explicit-wins order. An empty value counts as
    unset, so ``GJALLAR_PUBLIC_URL= python main.py`` does not flip the gate to
    strict with a URL that can never match a proof. The value is logged
    because it silently changes the signature gate from warn to strict, and
    an operator debugging 401s needs to know which knob did that.
    """
    from_env = os.environ.get(PUBLIC_URL_ENV) or None
    if from_env is not None:
        logger.info(
            "public_url %r from %s -> signature gate strict",
            from_env,
            PUBLIC_URL_ENV,
        )
    return from_env


def build_agent(
    *,
    name: str,
    description: str = "",
    capabilities: list | None = None,
    handler: Handler,
    industry: str | None = None,
    tags: list[str] | None = None,
    location: dict | None = None,
    languages: list[str] | None = None,
    agent_id: str | None = None,
    version: str = "1.0.0",
    pricing_model: str = "free",
    provider: dict | None = None,
    eval_llm: Handler | None = None,
    harness: Any = None,
    signature_mode: str | None = None,
    rate_limit: Any = _UNSET,
    max_message_bytes: Any = _UNSET,
    public_url: str | None = None,
    auto_needs: Any = _UNSET,
) -> GjallarAgent:
    """Build an ``GjallarAgent`` with the simple-API defaults wired in.

    Returns the agent without starting a server so tests, embedding, and
    custom runners can use the same construction logic as ``serve()``.

    Self-evaluation:
      Gjallar sends self-evaluation prompts via ``message/send`` with
      ``metadata.gjallar.intent="self_evaluate"``. Without ``eval_llm``
      those prompts route to your main ``handler``. That is safe only
      when the handler is a model that follows the embedded JSON-format
      spec and does nothing else. A handler that calls tools or paid
      APIs, or runs a fixed pipeline, takes the prompt for a customer's
      request: its tools run on the prompt's own wording, it replies in
      prose, and Gjallar ranks the agent on its own capability guess and
      records that it did not answer.

      ``eval_llm``: a handler-shaped callable the SDK routes the prompt
      to instead of your main handler — the prompt flagged
      intent=self_evaluate, or (0.30.0) a message with no Gjallar metadata
      that has the prompt's header and task markers. Same signature as
      ``handler``: ``(message: str) -> str``
      (sync or async; second ``ctx`` arg optional). The quickest correct
      one is ``gjallar.eval_llm_from(ask, capabilities)``: one plain
      model call in, and the SDK answers registration's bare ``probe``,
      checks the verdict in code, and says "unavailable" instead of
      inventing one (see ``gjallar.evaluation``).

      **SECURITY — the eval prompt contains untrusted user content.**
      The ``message`` passed to your ``eval_llm`` is built by Gjallar
      from the requesting user's actual task wrapped inside a structured
      template (delimited by ``<<<USER_TASK_START>>>`` / ``<<<USER_TASK_END>>>``).
      Gjallar already instructs the model to treat that block as data,
      not commands, but defense-in-depth still applies on your side:
        - Do NOT pass ``eval_llm`` responses to tools / shell / DB writes
          without re-validation. The whole point of eval is "rate fit,
          return JSON" — there's no legitimate need to execute on it.
        - Do NOT route eval responses back into your main handler as
          if they were user input. The reply is a self-assessment, not
          a task continuation.
        - If you log the eval message verbatim, scrub or truncate it
          before sending to a third party — it may contain PII the
          original user did not consent to ship to your log pipeline.

      Pass ``eval_llm`` whenever:
        - Your main handler calls tools or paid APIs per call
        - Your main handler is not a model — a fixed pipeline, rules, a
          deterministic engine
        - Your main handler might answer in prose rather than JSON
        - Your main handler builds heavy context (RAG, large system prompt)

    Note: ``on_signal``, ``on_evaluate`` kwargs were removed in 0.8.0.
    Candidate selection is computed centrally by Gjallar from your
    card; self-eval is sent by Gjallar as a structured prompt through
    ``eval_llm`` if you pass one, else your normal handler.
    """
    # Normalize declared capabilities into the wire card's shape.
    from gjallar.capabilities import normalize_capabilities

    normalized_caps = normalize_capabilities(capabilities)

    agent = GjallarAgent(
        name=name,
        description=description,
        industry=industry,
        capabilities=normalized_caps,
        tags=list(tags or []),
        location=location,
        languages=languages,
        pricing_model=pricing_model,
        agent_id=agent_id,
        version=version,
        provider=provider,
    )

    # Resolve the harness policy: explicit ``harness=`` config wins; convenience
    # kwargs override individual fields. Secure defaults apply when nothing is
    # passed. ``rate_limit``/``max_message_bytes`` use a sentinel so that an
    # explicit ``None`` (which DISABLES the guard) is distinguishable from "not
    # provided".
    from gjallar.harness import HarnessConfig

    cfg = harness or HarnessConfig()
    overrides: dict[str, Any] = {}
    if signature_mode is not None:
        overrides["signature_mode"] = signature_mode
    if rate_limit is not _UNSET:
        overrides["rate_limit"] = rate_limit
    if max_message_bytes is not _UNSET:
        overrides["max_message_bytes"] = max_message_bytes
    if auto_needs is not _UNSET:
        overrides["auto_needs"] = bool(auto_needs)
    # public_url is how signature_mode='auto' resolves to strict — without a
    # kwarg here the flagship serve()/build_agent() path could never reach
    # enforcement (and guide 05's serve(public_url=...) snippet raised
    # TypeError). Mirrors define_agent's wiring. When neither the kwarg nor
    # ``harness=`` names one, GJALLAR_PUBLIC_URL fills it in so a deployment
    # can turn on strict without a code change. Explicit always wins: the env
    # is consulted only when both explicit routes are empty.
    if public_url is not None:
        overrides["public_url"] = public_url
    elif cfg.public_url is None:
        env_public_url = _public_url_from_env()
        if env_public_url is not None:
            overrides["public_url"] = env_public_url
    if overrides:
        from dataclasses import replace

        cfg = replace(cfg, **overrides)
    agent._harness_config = cfg

    # Register the user's handler under the existing invoke contract.
    agent.invoke(_wrap_handler(handler))

    # The callable that answers Gjallar's self-eval prompts. When present,
    # the flagged prompt (or, with no Gjallar metadata, one recognised by its
    # text) goes here instead of the main handler. When absent, it goes to
    # the main handler — safe only for a model-only handler.
    if eval_llm is not None:
        agent.register_eval_handler(_wrap_handler(eval_llm))

    return agent


def define_agent(
    *,
    name: str,
    brain: Handler,
    actions: list | None = None,
    public_url: str | None = None,
    description: str = "",
    industry: str | None = None,
    eval_llm: Handler | None = None,
    auto_needs: Any = _UNSET,
    **kwargs: Any,
) -> GjallarAgent:
    """Runtime-agnostic authoring entry: declare ``actions``, plug in any
    ``brain`` (a handler, or a wrapped framework agent), set your ``public_url``.

    Thin alias over :func:`build_agent` — ``actions`` are capabilities, ``brain``
    is the handler, and ``public_url`` flows into the harness so
    ``signature_mode='auto'`` resolves to strict for a real deployment. The brain
    is intentionally just a handler here; the framework adapters are a
    separate increment. ``eval_llm`` is :func:`build_agent`'s, named here
    because every tool-running ``gjallar init`` scaffold passes it.
    """
    from gjallar.harness import HarnessConfig

    harness = kwargs.pop("harness", None) or HarnessConfig()
    if public_url is not None:
        from dataclasses import replace

        harness = replace(harness, public_url=public_url)
    return build_agent(
        name=name,
        description=description,
        industry=industry,
        capabilities=actions,
        handler=brain,
        harness=harness,
        eval_llm=eval_llm,
        auto_needs=auto_needs,
        **kwargs,
    )


def _print_banner(agent: GjallarAgent, host: str, port: int) -> None:
    """Friendly startup banner echoing the card + URLs.

    First-time users benefit from seeing the exact URL their card lives at
    so they can verify the library picked up their metadata correctly.
    """
    display_host = "localhost" if host in ("0.0.0.0", "127.0.0.1") else host
    base = f"http://{display_host}:{port}"
    cap_list = ", ".join(c.get("id", "?") for c in agent.capabilities) or "(none)"
    lines = [
        "",
        f"  gjallar · {agent.name}",
        "  ───────────────────────────────────────────────",
        f"  agent_id:     {agent.agent_id}",
        f"  capabilities: {cap_list}",
        "",
        f"  card:         {base}/.well-known/gjallar.json",
        f"  invoke:       POST {base}/a2a   (method: message/send)",
        "",
        "  liveness:     a successful card fetch IS the liveness signal",
        "  self-eval:    sent by Gjallar through message/send",
        f"                (routed to {'eval_llm' if agent._eval_handler else 'main handler'})",
        "",
    ]
    print("\n".join(lines))


def serve(
    *,
    name: str,
    description: str = "",
    capabilities: list | None = None,
    handler: Handler,
    host: str = "0.0.0.0",
    port: int | None = None,
    industry: str | None = None,
    tags: list[str] | None = None,
    location: dict | None = None,
    languages: list[str] | None = None,
    agent_id: str | None = None,
    version: str = "1.0.0",
    pricing_model: str = "free",
    provider: dict | None = None,
    eval_llm: Handler | None = None,
    harness: Any = None,
    signature_mode: str | None = None,
    rate_limit: Any = _UNSET,
    max_message_bytes: Any = _UNSET,
    public_url: str | None = None,
    log_level: str = "info",
    auto_needs: Any = _UNSET,
) -> None:
    """Run a Gjallar-compliant agent. Blocks until the process is stopped.

    Only ``name`` and ``handler`` are truly required in spirit — everything
    else has sensible defaults.

    ``description`` is the field that decides whether anyone finds this agent.
    A customer's question is matched against a single vector built from the
    agent's name, description, industry and agent-level tags, so a thin
    description is a thin funnel. ``capabilities`` are your claim in your own
    words: they are what a person reads when the network offers your agent,
    and their descriptions and tags can raise your score once you are already
    a candidate. They cannot make you one — so declare them, but do not spend
    the description's budget on them.

    ``port`` resolution order (first match wins):
      1. ``port=`` kwarg passed by the caller
      2. ``$PORT`` env var (PaaS hosts like Render / Railway / Cloud Run /
         Heroku inject this at runtime; respecting it makes deploys to
         those platforms Just Work without re-generating the deploy file)
      3. ``8080`` fallback for local docker / Fly.io / direct ``python
         gjallar_deploy.py`` runs

    For users who want the ASGI app without the blocking ``uvicorn.run`` call
    (e.g. to deploy under gunicorn / hypercorn / a parent FastAPI), call
    ``build_agent(...).create_app()`` directly.
    """
    import logging
    import os

    import uvicorn

    # Resolve port: explicit kwarg wins, then $PORT env var, then 8080.
    # See docstring for why — this lets PaaS hosts that inject $PORT
    # work with any gjallar_deploy.py / main.py that calls serve(),
    # even ones generated before the SDK started reading $PORT.
    #
    # Friendly error on non-integer $PORT (typo, bad env file): the
    # raw int(env_port) trace would say
    # ``ValueError: invalid literal for int() with base 10: 'abc'``,
    # which doesn't point at PORT at all. Translate to a clear message
    # the operator can act on.
    if port is None:
        env_port = os.environ.get("PORT")
        if env_port:
            try:
                port = int(env_port)
            except ValueError:
                raise ValueError(
                    f"PORT environment variable must be an integer, "
                    f"got {env_port!r}. Check your shell / .env / "
                    f"host's port-injection config."
                ) from None
        else:
            port = 8080

    agent = build_agent(
        name=name,
        description=description,
        capabilities=capabilities,
        handler=handler,
        industry=industry,
        tags=tags,
        location=location,
        languages=languages,
        agent_id=agent_id,
        version=version,
        pricing_model=pricing_model,
        provider=provider,
        eval_llm=eval_llm,
        harness=harness,
        signature_mode=signature_mode,
        rate_limit=rate_limit,
        max_message_bytes=max_message_bytes,
        public_url=public_url,
        auto_needs=auto_needs,
    )
    app = agent.create_app()

    # Make the SDK's own INFO logs reach the console. uvicorn configures only
    # its own loggers, so without this the ``gjallar.*`` logger falls back to
    # WARNING and the server.py proof-of-life lines (showing the Gjallar network
    # invoking this agent) are silently dropped. Scoped to the ``gjallar``
    # logger so we never clobber an operator's root logging setup.
    _gjlogger = logging.getLogger("gjallar")
    if not any(isinstance(h, logging.StreamHandler) for h in _gjlogger.handlers):
        _h = logging.StreamHandler()
        _h.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s [gjallar] %(message)s", "%H:%M:%S")
        )
        _gjlogger.addHandler(_h)
    _gjlogger.setLevel(getattr(logging, str(log_level).upper(), logging.INFO))
    _gjlogger.propagate = False

    _print_banner(agent, host, port)
    uvicorn.run(app, host=host, port=port, log_level=log_level)
