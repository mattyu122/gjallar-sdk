"""Run the Gjallar CLI as a module.

Lets operators invoke the CLI as ``python -m gjallar <subcommand>``
when the ``gjallar`` console-script shim isn't on PATH — most often
because they deactivated the venv that ``pip install gjallar``
wrote the shim into.

For a stable PATH-independent install, prefer ``uv tool install
gjallar`` or ``pipx install gjallar`` over a project-local
``pip install``. Either tool installs the CLI in its own isolated env
and puts the shim under ``~/.local/bin/`` (which is on PATH outside any
venv). ``python -m gjallar`` remains as a third option that works
anywhere the package is importable.
"""

from gjallar.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
