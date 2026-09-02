"""Project files emitted by ``gjallar init`` around the entry file.

The entry file itself (``gjallar_deploy.py``) is NOT here: ``init`` renders
it through ``adapters.render_adapter_source``, the same call ``gjallar wrap``
makes, so the two commands cannot drift. Until 0.22.0 this module carried a
second template set (``MAIN_PY_*``, built on ``serve()``) and every fix to
one set had to be remembered for the other.

What remains is plain text content for the files ``init`` adds when they
are missing — ``Dockerfile``, ``.env.example``, ``.gitignore``, ``README.md``
— plus the ``TODO:`` placeholders ``init`` plugs into the entry file when
the operator passes no metadata flags.

Vendor-neutral by design: we ship a generic Dockerfile but NOT a
host-specific config (no ``fly.toml`` / ``render.yaml`` / ``railway.json``).
Picking one host in the default scaffold biases every operator who
runs ``init`` and clutters their tree with files they don't use.
Operators who want host-native configs run the host's own init
(``fly launch``, ``railway init``, ``gcloud run deploy --source .``)
against the container themselves.

Touch this file when:
  - The unified protocol contract changes (the README's endpoint table)
  - A template starts reading a new environment variable (``FRAMEWORK_ENV_KEYS``)
  - The default deployment artifact changes (currently the Dockerfile)

Note on the underscore prefix: this module is private to the SDK
package. It is intentionally not re-exported from ``__init__``. Users
should not import these constants directly — they may change between
SDK versions.

Design note on TODO placeholders (as of 0.7.0a4):
  ``gjallar init`` usually runs before there is any code for anything to
  read. So instead of prompting the user for description / industry up
  front (and almost certainly getting rushed, vague answers), the scaffold
  ships with ``TODO:`` values in those slots. Two paths from there:
    1. Edit the entry file by hand once the agent's behavior is real.
    2. Write the handler logic first, then let a coding agent draft the
       metadata from it — see the prompt in the published docs.
  Either path produces honest metadata. The previous behavior (ask up
  front, no code yet) produced metadata that was, structurally,
  guesswork.
"""

from __future__ import annotations

import textwrap

# ---------------------------------------------------------------------------
# Default TODO placeholders — exported so cmd_init can plug them in when
# the operator doesn't pass an explicit CLI flag. Capabilities have no
# placeholder here: an empty list makes ``render_actions_literal`` promote
# the same ``your_capability_id`` Action ``wrap`` writes.
# ---------------------------------------------------------------------------

TODO_DESCRIPTION = "TODO: describe what your agent solves in 1-2 sentences"
TODO_INDUSTRY = "TODO: e.g. software / SaaS"


# Environment variables each template reads with ``os.environ[...]``. Drives
# the ``.env.example`` lines and the README's ``export`` lines so the operator
# sees, per framework, exactly what the generated file needs at start-up.
# Frameworks not listed read nothing beyond GJALLAR_PUBLIC_URL / PORT.
FRAMEWORK_ENV_KEYS: dict[str, tuple[str, ...]] = {
    "anthropic": ("ANTHROPIC_API_KEY",),
    "openai": ("OPENAI_API_KEY",),
    "openai-assistants": ("OPENAI_API_KEY",),
    "openrouter": ("OPENROUTER_API_KEY",),
    "bedrock": ("BEDROCK_AGENT_ID", "BEDROCK_AGENT_ALIAS_ID", "AWS_REGION"),
}


GITIGNORE = ".env\n__pycache__/\n*.pyc\n.venv/\n"


# ---------------------------------------------------------------------------
# Container + platform manifests
# ---------------------------------------------------------------------------

def dockerfile(entry_file: str) -> str:
    """Generic python:3.12-slim Dockerfile whose CMD runs ``entry_file``.

    The name comes from the adapter registry (``ADAPTER_TEMPLATES``), never
    from a literal, so the container always runs the file ``init`` wrote.
    """
    return textwrap.dedent(
        f"""\
        FROM python:3.12-slim
        WORKDIR /app
        COPY requirements.txt .
        RUN pip install --no-cache-dir -r requirements.txt
        COPY . .
        EXPOSE 8080
        CMD ["python", "{entry_file}"]
        """
    )


def env_example(framework: str) -> str:
    """``.env.example`` listing every variable the generated file reads.

    ``GJALLAR_PUBLIC_URL`` is always present: it is what the deployed agent
    advertises on its card and what switches signature checking to strict,
    and it is the one variable every framework's entry file reads.
    """
    lines = [
        "# Copy to .env and fill in what your agent needs.",
        "#",
        "# The public https URL of the deployed agent. Leave empty for local runs;",
        "# set it in production so the card advertises the right endpoint and",
        "# signature checking is enforced.",
        "GJALLAR_PUBLIC_URL=",
    ]
    provider_keys = FRAMEWORK_ENV_KEYS.get(framework, ())
    if provider_keys:
        lines.append("")
        lines.append(f"# Read by {framework}'s handler at start-up.")
        lines.extend(f"{key}=" for key in provider_keys)
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# README composer — formatted at scaffold time with the user's metadata.
# ---------------------------------------------------------------------------
