"""README.md states numbers; this checks them against the code.

Hand-maintained counts drift, and they did: the status document this guard used to
read claimed 216 tests in its summary and 88 two sections later, and two of its
four mentions of the MCP tool count said eight when the server serves nine; the
roadmap beside it claimed 8 tools, 19 commands and 88 tests, and still listed the
ordering platform as complete after it had been dropped. Both files were retired
on 2026-09-23 — their live content is one "Verified counts" block, now in
README.md — and the numbers that can be derived are read back out of the code
here, so a count that goes stale fails the suite instead of quietly misinforming.

The same applies to a pair of files rather than a number: config/settings.json
is gitignored while config/settings.example.json is shipped, so a setting added
to only one of them goes unnoticed — it either reads its model default here,
or is absent from the file a new install copies. The launchers are guarded the
same way: one value written into two scripts drifts, so the unattended log path
is defined once and every launcher has to call the file that holds it. A launcher
added later joins the tuple below, so this guard covers it too.

Deliberately not checked: counts in the narrative sections, which describe past
states and were true when written, and prose that counts something fuzzy such as
"4 generic connectors".
"""

from __future__ import annotations

import ast
import json
import re
import tempfile
import unittest
from pathlib import Path

from oilwatch.logging_setup import LOG_FILE_ENV
from oilwatch.models import EXCLUDED_REASON, QUOTE_REASONS, QUOTE_STATUSES

ROOT = Path(__file__).resolve().parents[1]
#: The one document the counts are stated in, and so the one they are read from.
#: Until 2026-09-23 they lived in a separate status file, with a roadmap beside it;
#: both were retired, and the counts became one "Verified counts" block in
#: README.md — where a reader meets them without opening a second file.
README = (ROOT / "README.md").read_text(encoding="utf-8")
AGENTS = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
LIVE_SETTINGS = ROOT / "config" / "settings.json"
EXAMPLE_SETTINGS = ROOT / "config" / "settings.example.json"
#: Each unattended launcher family and the one file that defines its log path.
#: The batch family predates this guard (fetch_quotes.bat is the one-click refresh
#: the desktop shortcut targets). The shell family was added on 2026-12-09, when the
#: app moved to running in this WSL checkout: the same three jobs, the same rule that
#: one value is defined once. cmd.exe cannot source a shell script, so the pair is
#: per family rather than shared across both.
LAUNCHERS = {
    "oilwatch_env.bat": ("start_scheduler.bat", "monitor_email.bat", "fetch_quotes.bat"),
    "oilwatch_env.sh": ("start_scheduler.sh", "monitor_email.sh", "fetch_quotes.sh"),
}


def _decorated_tools() -> int:
    """How many functions the MCP server decorates with ``@mcp.tool``."""
    tree = ast.parse((ROOT / "oilwatch" / "mcp_server.py").read_text(encoding="utf-8"))
    count = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        for decorator in node.decorator_list:
            # ``@mcp.tool(...)`` is a call; ``@mcp.tool`` would be the attribute.
            target = decorator.func if isinstance(decorator, ast.Call) else decorator
            if isinstance(target, ast.Attribute) and target.attr == "tool":
                count += 1
    return count


def _subcommands() -> int:
    """How many subcommands the CLI parser defines."""
    tree = ast.parse((ROOT / "oilwatch" / "cli.py").read_text(encoding="utf-8"))
    return sum(
        1
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "add_parser"
    )


def _discovered_tests(tests_dir: Path | None = None, top_level: Path | None = None) -> int:
    """How many tests a fresh discovery run finds, this one included.

    A module that cannot import is replaced by a single placeholder case, so an
    interpreter missing a dependency reports a *smaller* suite rather than an
    unusable one. Measured 2026-12-09: discovery under the editor's 3.14 found
    376 cases against the 850 in the tree, and the caller below blamed README
    and told the reader to write the shortfall into the document. Refuse to
    report a count when a module failed to import, so the red names the cause.
    """
    loader = unittest.TestLoader()
    suite = loader.discover(
        str(tests_dir or ROOT / "tests"), top_level_dir=str(top_level or ROOT)
    )
    if loader.errors:
        # typeshed declares ``TestLoader.errors`` as ``list[type[BaseException]]``,
        # but CPython appends the formatted message string. ``str()`` states what is
        # there at runtime instead of suppressing the checker's reading.
        first_error = str(loader.errors[0]).splitlines()[0]
        raise AssertionError(
            f"test discovery is incomplete: {len(loader.errors)} test module(s) failed to "
            f"import, so README's count cannot be checked against it. "
            f"First: {first_error}"
        )
    return suite.countTestCases()


def _package_modules() -> int:
    """How many Python files the package holds."""
    return len(list((ROOT / "oilwatch").rglob("*.py")))


def _cli_commands() -> set[str]:
    """Every subcommand name the CLI parser defines."""
    tree = ast.parse((ROOT / "oilwatch" / "cli.py").read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr == "add_parser"):
            continue
        argument = node.args[0] if node.args else None
        if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
            names.add(argument.value)
    return names


def _mcp_tool_names() -> set[str]:
    """Every function name the MCP server decorates with ``@mcp.tool``."""
    tree = ast.parse((ROOT / "oilwatch" / "mcp_server.py").read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        for decorator in node.decorator_list:
            target = decorator.func if isinstance(decorator, ast.Call) else decorator
            if isinstance(target, ast.Attribute) and target.attr == "tool":
                names.add(node.name)
    return names


def _stated(pattern: str, *, what: str, document: str = README) -> int:
    match = re.search(pattern, document, re.MULTILINE)
    if match is None:
        raise AssertionError(f"nothing in the document matches {what}")
    return int(match.group(1))


class CountTests(unittest.TestCase):
    def test_the_mcp_tool_count_matches_the_server(self) -> None:
        self.assertEqual(
            _stated(r"^\| MCP tools \| (\d+)", what="the MCP tools row"),
            _decorated_tools(),
        )

    def test_the_cli_command_count_matches_the_parser(self) -> None:
        self.assertEqual(
            _stated(r"^\| CLI commands \| (\d+)", what="the CLI commands row"),
            _subcommands(),
        )

    def test_the_test_count_matches_a_discovery_run(self) -> None:
        expected = _discovered_tests()
        self.assertEqual(
            _stated(r"^\| Tests \| (\d+)", what="the Tests row"),
            expected,
            "README.md's test count is stale; run the suite and update it",
        )
        self.assertEqual(
            _stated(r"— (\d+) tests, all offline", what="the Tests section count"),
            expected,
            "README.md's test count is stale; run the suite and update it",
        )

    def test_the_module_count_matches_the_package(self) -> None:
        self.assertEqual(
            _stated(r"^\| Modules under `oilwatch/` \| (\d+)", what="the modules row"),
            _package_modules(),
        )


class DiscoveryCompletenessTests(unittest.TestCase):
    """A module that cannot import must not read as a slightly smaller suite."""

    def test_an_unimportable_module_refuses_the_count(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = _probe_package(root)
            (package / "test_ok.py").write_text(
                "import unittest\n\n"
                "class T(unittest.TestCase):\n"
                "    def test_it(self):\n"
                "        pass\n",
                encoding="utf-8",
            )
            (package / "test_broken.py").write_text(
                "import a_module_that_does_not_exist\n", encoding="utf-8"
            )
            with self.assertRaises(AssertionError) as caught:
                _discovered_tests(package, root)
        message = str(caught.exception)
        self.assertIn("failed to import", message)
        self.assertIn("test_broken", message)

    def test_a_complete_tree_still_counts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = _probe_package(root)
            (package / "test_ok.py").write_text(
                "import unittest\n\n"
                "class T(unittest.TestCase):\n"
                "    def test_one(self):\n"
                "        pass\n"
                "    def test_two(self):\n"
                "        pass\n",
                encoding="utf-8",
            )
            self.assertEqual(_discovered_tests(package, root), 2)


def _probe_package(root: Path) -> Path:
    """A throwaway importable package, named uniquely so two probes cannot collide.

    Discovery imports the modules it finds and leaves them in ``sys.modules``, so
    a fixed name would make the second probe in one process import the first
    probe's (deleted) tree.
    """
    package = root / f"probe_{root.name.replace('-', '_')}"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    return package


class ReferenceTests(unittest.TestCase):
    """README is the tool reference, so it has to name every tool and command.

    ``AGENTS.md`` points an agent at it for the tool reference, which only works
    if it is complete: a command that exists but is documented nowhere is worse
    than one that does not exist, because the reader concludes the app cannot do
    the thing. Seven of the twenty-one commands were missing on 2026-09-18, which
    is the same drift the count guards above exist to catch - so this reads both
    lists out of the code rather than trusting the prose.
    """

    def test_every_cli_command_is_named_in_the_readme(self) -> None:
        missing = sorted(
            name
            for name in _cli_commands()
            # In a command position, so the prose word "quote" cannot stand in
            # for the `quote` command.
            if not re.search(rf"oilwatch(?:\.cli)? {re.escape(name)}\b", README)
        )
        self.assertEqual(missing, [], f"README.md does not name these commands: {missing}")

    def test_every_mcp_tool_is_named_in_the_readme(self) -> None:
        missing = sorted(
            name for name in _mcp_tool_names() if not re.search(rf"\b{re.escape(name)}\b", README)
        )
        self.assertEqual(missing, [], f"README.md does not name these tools: {missing}")

    def test_every_cli_command_is_named_in_agents_md(self) -> None:
        """The contract lists them too, so it drifts the same way.

        AGENTS.md is what an agent reads first; a list there that has fallen
        behind the parser is the same failure as one in the README. Names must
        appear in backticks here, which is how the file writes code, so the word
        "quote" in a sentence cannot stand in for the command.
        """
        missing = sorted(name for name in _cli_commands() if f"`{name}`" not in AGENTS)
        self.assertEqual(missing, [], f"AGENTS.md does not name these commands: {missing}")

    def test_every_mcp_tool_is_named_in_agents_md(self) -> None:
        missing = sorted(name for name in _mcp_tool_names() if f"`{name}`" not in AGENTS)
        self.assertEqual(missing, [], f"AGENTS.md does not name these tools: {missing}")

    def test_every_quote_status_is_documented(self) -> None:
        """The vocabulary a consumer branches on has to be written down.

        ``QUOTE_STATUSES`` is a closed set, and the nullability is part of the
        contract — the price fields are set only for ``ok``. A consumer that has
        to guess either of those reads the wrong thing out of a row, so this
        checks the docs against the constant rather than against a list copied
        into this file.
        """
        for document, name in ((README, "README.md"), (AGENTS, "AGENTS.md")):
            missing = sorted(value for value in QUOTE_STATUSES if value not in document)
            with self.subTest(document=name, vocabulary="status"):
                self.assertEqual(missing, [], f"{name} does not name these statuses: {missing}")

    def test_every_quote_reason_is_documented(self) -> None:
        """Same contract, same failure mode: each reason is a different action.

        A reason a consumer has never been told about is one it cannot act on,
        which is how ``quote_by_request`` sat undocumented and got reported as
        "no quote page" for the five suppliers that have a quote form.
        """
        for document, name in ((README, "README.md"), (AGENTS, "AGENTS.md")):
            missing = sorted(value for value in QUOTE_REASONS if value not in document)
            with self.subTest(document=name, vocabulary="reason"):
                self.assertEqual(missing, [], f"{name} does not name these reasons: {missing}")

    def test_the_excluded_suppliers_reason_is_documented(self) -> None:
        """A supplier the window drops says why, so the docs have to name the value.

        ``excluded_suppliers`` is a list a reader acts on — "not re-quoted yet" means
        refresh — and a row naming only a supplier leaves open whether it was dropped
        or disqualified. One value, so one word to look for in each document.
        """
        for document, name in ((README, "README.md"), (AGENTS, "AGENTS.md")):
            with self.subTest(document=name, vocabulary="excluded reason"):
                self.assertIn(
                    EXCLUDED_REASON,
                    document,
                    f"{name} does not name the excluded-suppliers reason {EXCLUDED_REASON!r}",
                )


#: Settings objects whose keys are schema. Every other object in the file is
#: either a scalar or a map whose entries are data, and those legitimately differ
#: between an install and the shipped example (login_urls names this owner's
#: supplier, the example ships an empty map), so their entries are not compared.
_FIXED_OBJECTS = ("home", "scheduler")


def _settings_keys(document: object) -> set[str]:
    """The configurable keys a settings document offers, nested ones as ``a.b``."""
    if not isinstance(document, dict):
        return set()
    keys = set(document)
    for name in _FIXED_OBJECTS:
        nested = document.get(name)
        if isinstance(nested, dict):
            keys |= {f"{name}.{key}" for key in nested}
    return keys


def _settings_document_keys() -> set[str]:
    """The settings schema, nested as ``a.b`` and excluding supplier policy."""
    from oilwatch.config import HomeConfig, SchedulerConfig, Settings

    keys = set(Settings.model_fields) - {"excluded_domains"}
    keys |= {f"home.{name}" for name in HomeConfig.model_fields}
    keys |= {f"scheduler.{name}" for name in SchedulerConfig.model_fields}
    return keys


@unittest.skipUnless(
    LIVE_SETTINGS.exists(),
    "config/settings.json is gitignored, so a fresh clone has nothing to compare",
)
class SettingsDriftTests(unittest.TestCase):
    """The shipped example and the live settings must offer the same keys."""

    def test_the_example_and_the_live_settings_agree_on_keys(self) -> None:
        live = _settings_keys(json.loads(LIVE_SETTINGS.read_text(encoding="utf-8")))
        example = _settings_keys(json.loads(EXAMPLE_SETTINGS.read_text(encoding="utf-8")))
        self.assertEqual(
            example - live,
            set(),
            "settings.example.json documents keys the live settings.json lacks",
        )
        self.assertEqual(
            live - example,
            set(),
            "settings.json sets keys settings.example.json does not document",
        )


class SettingsExampleTests(unittest.TestCase):
    """The shipped example must document every setting the loader reads.

    SettingsDriftTests compares the example with the *live* settings, which asks
    a different question and - being skipped without settings.json - cannot be
    asked at all on a fresh clone. Neither guard sees a setting absent from
    *both* files, and that is how fuel_mail_min_probability arrived: a model
    field with a default, read back with the same default, named in no file a
    user reads. Measured against the loader instead, the omission is a failure
    rather than a default.
    """

    def test_the_example_documents_every_setting_the_loader_reads(self) -> None:
        example = _settings_keys(json.loads(EXAMPLE_SETTINGS.read_text(encoding="utf-8")))
        read = _settings_document_keys()
        self.assertEqual(
            sorted(read - example),
            [],
            "load_settings reads these settings and settings.example.json does not document them",
        )
        self.assertEqual(
            sorted(example - read),
            [],
            "settings.example.json documents these keys and load_settings never reads them",
        )


class LogPathSourceTests(unittest.TestCase):
    """The unattended log path is defined once, in the file every launcher calls.

    It was a literal ``set`` in each launcher until 2026-09-13: two copies of one
    value, which is the drift the settings pair above is guarded against.
    """

    def test_the_shared_env_file_is_where_the_log_path_lives(self) -> None:
        for shared in LAUNCHERS:
            with self.subTest(env=shared):
                self.assertIn(
                    LOG_FILE_ENV,
                    (ROOT / shared).read_text(encoding="utf-8"),
                    f"{shared} is where the log path is meant to be defined",
                )

    def test_a_launcher_calls_the_shared_file_rather_than_redefining_it(self) -> None:
        for shared, names in LAUNCHERS.items():
            for name in names:
                text = (ROOT / name).read_text(encoding="utf-8")
                with self.subTest(launcher=name):
                    self.assertIn(shared, text, f"{name} must call {shared}")
                    for line in text.splitlines():
                        stripped = line.strip()
                        # cmd.exe spells an assignment `set VAR=...`; sh spells it
                        # `VAR=...` (and `export VAR=...`). Both are the copy the
                        # shared env file exists to prevent.
                        defines = (
                            stripped.lower().startswith("set") and LOG_FILE_ENV in stripped
                        ) or stripped.startswith(f"{LOG_FILE_ENV}=")
                        self.assertFalse(
                            defines,
                            f"{name} defines the log path itself; it belongs in {shared}",
                        )


if __name__ == "__main__":
    unittest.main()
