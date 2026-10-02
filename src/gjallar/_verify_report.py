"""What ``gjallar verify`` prints once its checks have run.

The summary line, the "Not tested" note, the hint for an agent that is not
running, and the "ready to publish" footer. The checks themselves, and the
decision of which of these to print, stay in ``_verify_cmd.py``; this module
only renders. Mirrors ``typescript/src/commands/verify-report.ts``.
"""

from __future__ import annotations

import shlex

from gjallar import _urls
from gjallar._card_choice import card_url


def summary_line(results: list[tuple[str, str, str]]) -> str:
    """The run's last line, ``results`` being ``(status, name, detail)``.

    The verdict word comes first: the last line of a long run is the one a
    tired reader actually sees, and a bare tally makes them do arithmetic to
    find out whether they are in trouble.
    """

    def count(status: str) -> int:
        return sum(1 for s, _, _ in results if s == status)

    n_pass, n_warn, n_fail, n_skip = count("PASS"), count("WARN"), count("FAIL"), count("SKIP")
    verdict = "PROBLEMS FOUND" if n_fail else "worth a look" if n_warn else "no problems found"
    counts = f"{n_pass} ok"
    if n_skip:
        counts += f", {n_skip} not tested"
    if n_warn:
        counts += f", {n_warn} worth a look"
    counts += f", {n_fail} failed"
    return f"verify: {verdict} · {counts}"


def print_not_tested_note() -> None:
    """Said when the agent's own gate kept verify from its handler: the right
    setting for a deployed agent, and also why nothing above proves the
    handler answers."""
    print()
    print("  Not tested: your agent accepts only calls signed by the Gjallar")
    print("  network, and this command has no signing key — so our message")
    print("  never reached your handler. That is the correct setting for a")
    print("  deployed agent. But nothing above tells you whether your handler")
    print("  actually answers; do not read the ok's as if it did.")
    print()
    print("  To prove that yourself, run the same build with no public URL,")
    print("  which leaves the signature requirement off:")
    print("    PORT=8088 python gjallar_deploy.py")
    print("    gjallar verify http://localhost:8088")


def print_agent_not_running_hint(base: str, html_404_seen: list[bool]) -> None:
    """Said when the card fetch and the real message BOTH failed: the
    operator's agent almost certainly isn't running at the URL they passed.

    Distinguishes "nothing on port" (a transport failure) from "wrong server
    on port" (a real HTTP 404 with an HTML body — a process IS there, it just
    isn't the agent), because the fixes differ: start the agent vs. find and
    kill the squatter first.

    Every user-controlled URL shown in a copy-pasteable command is
    shell-quoted — defense-in-depth so ``http://h$(evil)`` does not display
    as if it were a live shell substitution. ``print`` itself never executes
    anything, but an operator could copy-paste the hint and run it.
    """
    print()
    base_q = shlex.quote(base)
    # The port from the URL, so the lsof example names the one being
    # targeted. A port that is not a number from 0 to 65535 names nothing.
    display_port = _urls.port(base) or 8080
    if any(html_404_seen):
        # One HTML 404 is enough — a real Gjallar agent would never return
        # that on any of our routes.
        print(f"  hint: a process IS listening at {base}, but it's NOT your agent.")
        print("        every check got HTTP 404 with an HTML body — that's a")
        print("        web server / proxy / stale dev server, not a Gjallar agent.")
        print()
        print("        find the squatter and kill it (or use a different port):")
        print(f"          lsof -i :{display_port}                # what's on the port?")
        print("          kill <pid>                   # stop the squatter")
        print("          # then in your agent's directory:")
        print("          python gjallar_deploy.py")
        print()
        print("        prefer to use a different port for your agent?")
        print("          PORT=8081 python gjallar_deploy.py    # in agent terminal")
        print("          gjallar verify http://localhost:8081  # in this terminal")
    else:
        print(f"  hint: nothing Gjallar-shaped is responding at {base}.")
        print("        your agent runs as a long-lived foreground process — if")
        print("        you closed that terminal or Ctrl-C'd it, the agent died.")
        print()
        print("        in your agent's project directory, open a SECOND terminal")
        print("        and start it there (leave it running):")
        print("          python gjallar_deploy.py     # or python main.py")
        print()
        print("        single-terminal alternative (background the process):")
        print("          python gjallar_deploy.py > /tmp/agent.log 2>&1 &")
        print(f"          sleep 2 && gjallar verify {base_q}")


def print_ready_to_publish(base: str, *, a2a_card_complete: bool) -> None:
    """Hand back the card URL in the shape the publish form wants, and the
    base URL the publish command wants.

    The card URL is the one ``gjallar publish`` would submit: the standard A2A
    card when check 6 passed, gjallar.json otherwise (``_card_choice``).
    """
    print()
    print("  ready to publish")
    print()
    print("    paste this card URL at https://gjallarai.com/connect")
    print(f"      {card_url(base, a2a_card_complete=a2a_card_complete)}")
    print()
    print("    or from this terminal — note this puts you live:")
    print(f"      gjallar publish {shlex.quote(base)} --email you@example.com")
    print()
    print("    (the form wants the card URL above; the command wants the")
    print("     base URL — they are deliberately different)")
