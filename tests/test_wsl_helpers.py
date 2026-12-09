"""The WSL scripts run from the checkout, so their bytes and their target matter.

The repo is developed on Windows and run in WSL, so these POSIX scripts are read
by a shell on this side: a CRLF shebang is not a shebang, and the installed file
then fails to exec with ``execvpe(...) failed: No such file or directory``, which
reads like a missing file rather than a corrupt one — and that happened on
2026-09-24, when one of these was rewritten from the Windows side.

Two different routes produce it, so two different things are pinned here: the
bytes in the worktree (what an editor or a writer without ``newline="\\n"``
leaves behind) and the ``.gitattributes`` rule (what a ``core.autocrlf=true``
checkout would otherwise convert on the way out). The third test is the shebang
itself, because the whole point of the file is that the shell can start it.

What is left is the *target*: until 2026-12-09 these scripts started a Windows
process through interop, so the helpers named ``/mnt/c/...``, ``Scripts/python.exe``,
``netstat.exe`` and ``taskkill.exe``. The server is now a process in this distro,
and a helper that still reaches across the boundary would be broken in a way no
line-ending check would see — so the absence of that route is pinned too.
"""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HELPERS = (
    "oil-mcp-up.sh",
    "oil-mcp-down.sh",
    "install-wsl-helpers.sh",
    "oilwatch_env.sh",
    "start_scheduler.sh",
    "monitor_email.sh",
    "fetch_quotes.sh",
)
GITATTRIBUTES = ROOT / ".gitattributes"


def _code(text: str) -> str:
    """The script's lines without its comments.

    The Windows-tool pins below are about what a helper *runs*. A comment that
    names the old command is how a reader learns why it is gone, so matching the
    whole file flagged the explanation instead of an invocation.
    """
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


class WslHelperScriptTests(unittest.TestCase):
    def test_no_helper_carries_a_carriage_return(self) -> None:
        """A CR anywhere breaks the installed file, not just in the shebang.

        The installers strip CRs on the way in, but the repo copy is the one a
        reader and an editor see, and ``oil-mcp-down.sh`` parses pids out of
        Windows ``netstat`` output — the one place a stray ``\\r`` would be read
        as part of a value rather than as whitespace.
        """
        for name in HELPERS:
            with self.subTest(helper=name):
                raw = (ROOT / name).read_bytes()
                self.assertNotIn(b"\r", raw, f"{name} carries a carriage return")

    def test_gitattributes_pins_shell_scripts_to_lf(self) -> None:
        """Without this rule a Windows checkout hands WSL a CRLF script.

        ``* text=auto`` with this repo's ``core.autocrlf=true`` converts to CRLF
        on checkout for any type it does not name, which is how a file that is
        LF in the index arrives in the worktree with CRLF — and the worktree copy
        is what ``install-wsl-helpers.sh`` copies.
        """
        rules = GITATTRIBUTES.read_text(encoding="utf-8")
        self.assertIn("*.sh text eol=lf", rules)

    def test_no_helper_opens_with_anything_but_a_sh_shebang(self) -> None:
        for name in HELPERS:
            with self.subTest(helper=name):
                first_line = (ROOT / name).read_bytes().split(b"\n", 1)[0]
                self.assertEqual(first_line, b"#!/bin/sh", f"{name} starts with {first_line!r}")

    def test_the_stop_script_decides_by_the_port_not_by_its_kill_count(self) -> None:
        """Two overlapping stops must both succeed.

        They see the same pid; the first removes it, and the second's kill fails
        for having nothing left to kill. Deciding the exit status on that count made
        the second run exit 1, and systemd recorded it as a failed transient unit —
        two of them on 2026-09-24 at 17:14, both having done their job. What is
        pinned is that the rule is still written down: success is the port being
        clear, failure is a listener remaining. The listener is now asked of the
        kernel, not of a Windows ``netstat.exe``, and the pid is signalled directly.
        """
        script = (ROOT / "oil-mcp-down.sh").read_text(encoding="utf-8")

        self.assertNotIn(
            '[ "$stopped" -gt 0 ] || exit 1',
            script,
            "success must not be decided by the kill count",
        )
        self.assertIn("remaining=$(listening_pids)", script, "the port must be re-probed")
        self.assertIn("still has a listener", script, "a listener left over means failure")
        self.assertIn("ss -ltnpH", _code(script), "the kernel is asked who is listening")
        self.assertNotIn("netstat.exe", _code(script), "no Windows netstat is invoked")
        self.assertNotIn("taskkill.exe", _code(script), "no Windows taskkill is invoked")

    def test_the_start_script_asks_whether_a_stop_is_already_scheduled(self) -> None:
        """A second start can lose the race for the transient unit's name.

        systemd answers "Unit oil-mcp-ttl.timer was already loaded or has a fragment
        file", which is not a failure of the arrangement — the stop is scheduled, by
        the other invocation. The old wording reported that as "could NOT schedule
        the stop", and redirected systemd's own message to /dev/null so the reason
        was invisible too.
        """
        script = (ROOT / "oil-mcp-up.sh").read_text(encoding="utf-8")

        self.assertIn("is-active --quiet oil-mcp-ttl.timer", script, "ask the condition")
        self.assertIn("run_error=$(systemd-run", script, "keep systemd's own message")

        # The server is this checkout's own process now. A Windows interpreter path
        # cannot exist in WSL, and the old /mnt/c checkout name is the Windows box's,
        # not this repo's — either one would start nothing and read like a crash.
        for name in ("oil-mcp-up.sh", "oil-mcp-down.sh", "install-wsl-helpers.sh"):
            code = _code((ROOT / name).read_text(encoding="utf-8"))
            with self.subTest(helper=name):
                self.assertNotIn("Scripts/python", code, "the venv interpreter is .venv/bin/python")
                self.assertNotIn("/mnt/c/Users", code, "the checkout is inside WSL")
                self.assertNotIn("WSLENV", code, "nothing has to cross the boundary")


if __name__ == "__main__":
    unittest.main()
