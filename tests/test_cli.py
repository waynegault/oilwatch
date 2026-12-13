"""The CLI's argument surface and the mappings into the app.

These are the places a change can quietly alter behaviour - a flag that stops
defaulting, an option wired to the wrong keyword, a guard that stops guarding -
so each one asserts a contract rather than restating a one-line handler.
"""

from __future__ import annotations

import contextlib
import io
import sys
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from oilwatch.cli import HANDLERS, build_parser, main

#: The identity a `submit-requests` run is made in, passed explicitly rather than
#: left to the parser's `contact.json` defaults. `submit-requests` now refuses an
#: incomplete contact — a form filled with a blank name is an enquiry nobody can
#: answer — so without this a machine with no contact.json would turn a
#: pass-through test into a failure about identity.
TEST_NAME = "A Person"
TEST_EMAIL = "owner@example.test"
TEST_POSTCODE = "AB00 0AA"
IDENTITY_FLAGS = ["--name", TEST_NAME, "--email", TEST_EMAIL, "--postcode", TEST_POSTCODE]

COMMANDS = [
    ["init"],
    ["discover"],
    ["suppliers"],
    ["duplicates"],
    ["cheapest"],
    ["current-prices"],
    ["status"],
    ["chart"],
    ["time-series"],
    ["quote", "2"],
    ["quote-all", "--postcode", "AB00 0AA", "--browser"],
    ["purchases"],
    ["update-brent"],
    ["monitor-email"],
    ["login-email"],
    ["schedule", "--postcode", "AB00 0AA"],
    ["api-discover", "--url", "https://example.co.uk"],
    ["register"],
    ["login", "scottish_fuels"],
    ["submit-requests", "--suppliers", "gleaner_oils,oilfast", *IDENTITY_FLAGS],
    ["import-spreadsheet", "--path", "P:/Oil Prices.xls"],
    ["record-purchase", "Scottish Fuels", "--price-per-liter", "1.0894"],
]


class ParserTests(unittest.TestCase):
    def setUp(self) -> None:
        self.parser = build_parser()

    def test_the_documented_commands_all_parse(self) -> None:
        # The command surface is a contract with the README and the user's own
        # habits; a renamed flag or dropped subcommand should fail here.
        for argv in COMMANDS:
            with self.subTest(argv=argv):
                self.assertTrue(self.parser.parse_args(argv).command)

    def test_a_command_is_required(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.parser.parse_args([])

    def test_browser_quoting_is_opt_in(self) -> None:
        self.assertFalse(self.parser.parse_args(["quote-all"]).browser)

    def test_the_dispatch_table_covers_every_documented_command(self) -> None:
        """The parser and the handler table are two lists that must agree.

        A command with no handler is a KeyError at the owner's terminal, and a
        handler with no command is unreachable code the suite would otherwise
        pass over.
        """
        self.assertEqual(set(HANDLERS), {argv[0] for argv in COMMANDS})


class DispatchTests(unittest.TestCase):
    def setUp(self) -> None:
        app = MagicMock()
        app.settings.login_urls = {"scottish_fuels": "https://scottishfuels.example/login"}
        patcher = patch("oilwatch.cli.OilWatchApp", return_value=app)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _run(self, argv: list[str]):
        app = MagicMock()
        app.suppliers.return_value = []
        # The service reports a sweep's failure as data, and the handler reads
        # that: a bare MagicMock would answer `result.get("error")` with a truthy
        # mock and read as a failed sweep.
        app.monitor_email.return_value = {"recorded": []}
        out = io.StringIO()
        with (
            patch("oilwatch.cli.OilWatchApp", return_value=app),
            patch.object(sys, "argv", ["oilwatch", *argv]),
            contextlib.redirect_stdout(out),
        ):
            main()
        return app, out.getvalue()

    def test_every_read_only_command_reaches_the_app(self) -> None:
        """One pass over the commands that only talk to the service.

        What each one calls is pinned by the tests below; this is the sweep that
        catches a handler that has been left pointing at nothing.
        """
        for argv in (
            ["init"],
            ["discover"],
            ["suppliers", "--include-inactive"],
            ["cheapest"],
            ["current-prices"],
            ["status"],
            ["chart"],
            ["time-series"],
            ["quote", "2", "--postcode", "AB1 1AA"],
            ["quote-all"],
            ["purchases"],
            ["update-brent"],
            ["monitor-email"],
            ["import-spreadsheet", "--path", "P:/Oil Prices.xls"],
        ):
            with self.subTest(argv=argv):
                app, _ = self._run(argv)
                self.assertTrue(app.mock_calls, f"{argv[0]} reached nothing on the app")

    def test_quote_forwards_its_positional_id_and_both_options(self) -> None:
        app, _ = self._run(["quote", "2", "--postcode", "AB1 1AA", "--browser"])
        app.quote_supplier.assert_called_once_with(2, postcode="AB1 1AA", prefer_browser=True)

    def test_api_discover_prints_what_the_tool_found(self) -> None:
        run = AsyncMock(return_value={"total_requests": 3})
        out = io.StringIO()
        with (
            patch("oilwatch.cli_handlers.discover_supplier_api", new=run),
            patch.object(
                sys, "argv", ["oilwatch", "api-discover", "--url", "https://example.co.uk"]
            ),
            contextlib.redirect_stdout(out),
        ):
            main()

        awaited = run.await_args
        assert awaited is not None
        self.assertEqual(awaited.args[0], "https://example.co.uk")
        self.assertIn("total_requests", out.getvalue())

    def test_quote_all_forwards_the_postcode_and_the_browser_flag(self) -> None:
        app, _ = self._run(["quote-all", "--postcode", "AB00 0AA", "--browser"])
        app.quote_all.assert_called_once_with(
            postcode="AB00 0AA", prefer_browser=True, started_by="cli"
        )

    def test_record_purchase_forwards_the_price_and_the_code(self) -> None:
        app, _ = self._run(
            [
                "record-purchase",
                "Scottish Fuels",
                "--price-per-liter",
                "1.0894",
                "--code",
                "autumn25",
            ]
        )
        args, kwargs = app.record_purchase.call_args
        self.assertEqual(args[0], "Scottish Fuels")
        self.assertEqual(kwargs["price_per_liter"], 1.0894)
        self.assertEqual(kwargs["code"], "autumn25")

    def test_api_discover_without_a_url_reports_instead_of_guessing(self) -> None:
        out = io.StringIO()
        with (
            patch("oilwatch.cli.OilWatchApp"),
            patch.object(sys, "argv", ["oilwatch", "api-discover"]),
            contextlib.redirect_stdout(out),
            self.assertRaises(SystemExit) as raised,
        ):
            main()

        self.assertIn("Error", out.getvalue())
        self.assertEqual(raised.exception.code, 1, "a command that could not run is a failure")

    def test_login_rejects_a_supplier_it_has_no_url_for(self) -> None:
        out = io.StringIO()
        with (
            patch("oilwatch.browser_auth.BrowserAuth") as auth_cls,
            patch.object(sys, "argv", ["oilwatch", "login", "unknown_supplier"]),
            contextlib.redirect_stdout(out),
            self.assertRaises(SystemExit) as raised,
        ):
            main()

        auth_cls.assert_not_called()
        self.assertIn("Error", out.getvalue())
        self.assertEqual(raised.exception.code, 1)

    def test_login_uses_the_suppliers_own_url_and_always_closes(self) -> None:
        auth = MagicMock()
        with (
            patch("oilwatch.browser_auth.BrowserAuth", return_value=auth) as auth_cls,
            patch.object(sys, "argv", ["oilwatch", "login", "scottish_fuels"]),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            main()

        auth_cls.assert_called_once_with("scottish_fuels")
        self.assertIn("scottishfuels", auth.interactive_login.call_args.args[0])
        auth.close.assert_called_once()

    def test_submit_requests_splits_the_supplier_list_and_closes_the_browser(self) -> None:
        auth = MagicMock()
        submit = MagicMock(return_value=[])
        with (
            patch("oilwatch.browser_auth.BrowserAuth", return_value=auth),
            patch("oilwatch.form_submit.submit_all", new=submit),
            patch.object(
                sys,
                "argv",
                [
                    "oilwatch",
                    "submit-requests",
                    "--suppliers",
                    "gleaner_oils, oilfast",
                    *IDENTITY_FLAGS,
                ],
            ),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            main()

        self.assertEqual(submit.call_args.args[1], ["gleaner_oils", "oilfast"])
        self.assertEqual(submit.call_args.kwargs["postcode"], TEST_POSTCODE)
        auth.launch.assert_called_once_with(headless=True)
        auth.close.assert_called_once()

    def test_submit_requests_refuses_an_incomplete_contact(self) -> None:
        """An enquiry needs a name, an email and a postcode to be answerable.

        None of the three has a literal default in source — they come from
        contact.json or the OILWATCH_* variables — so an install with neither
        used to fill six suppliers' forms with blanks and file the results as
        requests still owed a reply.
        """
        auth = MagicMock()
        out = io.StringIO()
        with (
            patch("oilwatch.browser_auth.BrowserAuth", return_value=auth),
            patch.object(
                sys,
                "argv",
                [
                    "oilwatch",
                    "submit-requests",
                    "--suppliers",
                    "gleaner_oils",
                    "--name",
                    "",
                    "--email",
                    "",
                    "--postcode",
                    "",
                ],
            ),
            contextlib.redirect_stdout(out),
            self.assertRaises(SystemExit) as raised,
        ):
            main()

        auth.launch.assert_not_called()
        self.assertEqual(raised.exception.code, 1)
        # And it names which of the three is missing, so the fix is obvious.
        self.assertIn("name, email, postcode", out.getvalue())

    def test_submit_requests_defaults_to_the_supplier_register(self) -> None:
        """No --suppliers falls back to the register, not to a literal in the CLI.

        The list used to live in the gitignored settings.json, so the suppliers
        to chase were neither reviewable in the repository nor shared with it.
        """
        auth = MagicMock()
        submit = MagicMock(return_value=[])
        app = MagicMock()
        registry = {
            "excluded_domains": [],
            "suppliers": [
                {"name": "Gleaner Oils", "quote_request": {"form": "gleaner_oils"}},
                {"name": "Oilfast Insch", "quote_request": {"form": "oilfast"}},
            ],
        }
        with (
            patch("oilwatch.cli.OilWatchApp", return_value=app),
            patch("oilwatch.config.load_supplier_registry", return_value=registry),
            patch("oilwatch.browser_auth.BrowserAuth", return_value=auth),
            patch("oilwatch.form_submit.submit_all", new=submit),
            patch.object(sys, "argv", ["oilwatch", "submit-requests", *IDENTITY_FLAGS]),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            main()

        self.assertEqual(submit.call_args.args[1], ["gleaner_oils", "oilfast"])

    def test_a_supplier_with_no_form_and_no_address_is_reported_as_not_asked(self) -> None:
        """The gap is reported as *not asked*, never as a number to ring.

        The app asks by form or by email and never telephones, so a supplier it
        cannot reach must not come back reading as one it has approached - and
        the phone number on the record is contact data, not a route to print.
        """
        auth = MagicMock()
        monitor = MagicMock()
        app = MagicMock()
        registry = {
            "excluded_domains": [],
            "suppliers": [
                {
                    "name": "Nowhere Fuels",
                    "phone": "01224 000000",
                    "quote_request": {"no_form": True},
                },
            ],
        }
        out = io.StringIO()
        with (
            patch("oilwatch.cli.OilWatchApp", return_value=app),
            patch("oilwatch.config.load_supplier_registry", return_value=registry),
            patch("oilwatch.graph_email.GraphEmailMonitor", return_value=monitor),
            patch("oilwatch.browser_auth.BrowserAuth", return_value=auth),
            patch.object(
                sys, "argv", ["oilwatch", "submit-requests", "--by-email", *IDENTITY_FLAGS]
            ),
            contextlib.redirect_stdout(out),
        ):
            main()

        monitor.send.assert_not_called()
        auth.launch.assert_not_called()
        printed = out.getvalue()
        self.assertIn("Nowhere Fuels", printed)
        self.assertIn("Not asked", printed)
        self.assertNotIn("01224 000000", printed)

    def test_submit_requests_reports_when_there_is_nothing_to_submit(self) -> None:
        auth = MagicMock()
        app = MagicMock()
        out = io.StringIO()
        with (
            patch("oilwatch.cli.OilWatchApp", return_value=app),
            patch(
                "oilwatch.config.load_supplier_registry",
                return_value={"suppliers": [], "excluded_domains": []},
            ),
            patch("oilwatch.browser_auth.BrowserAuth", return_value=auth),
            patch.object(sys, "argv", ["oilwatch", "submit-requests", *IDENTITY_FLAGS]),
            contextlib.redirect_stdout(out),
            self.assertRaises(SystemExit) as raised,
        ):
            main()

        auth.launch.assert_not_called()
        self.assertIn("Error", out.getvalue())
        self.assertEqual(raised.exception.code, 1)

    def test_a_submitted_form_is_recorded_as_a_request_owed_an_answer(self) -> None:
        """A form is answered later, by a person, so the ask has to be written down.

        The form key is what the submission reports, and the register is what
        says which supplier that key belongs to, so the request is filed against
        the row the price would later arrive for.
        """
        app = MagicMock()
        app.db.list_suppliers.return_value = [
            {"id": 23, "name": "Gleaner Oils", "website": "https://www.gleaner.co.uk/"}
        ]
        registry = {
            "excluded_domains": [],
            "suppliers": [
                {
                    "name": "Gleaner Oils",
                    "website": "https://www.gleaner.co.uk/",
                    "quote_request": {"form": "gleaner_oils"},
                }
            ],
        }
        submit = MagicMock(
            return_value=[
                {
                    "supplier": "gleaner_oils",
                    "status": "submitted",
                    "message": "Form submitted; awaiting email reply.",
                }
            ]
        )
        with (
            patch("oilwatch.cli.OilWatchApp", return_value=app),
            patch("oilwatch.config.load_supplier_registry", return_value=registry),
            patch("oilwatch.browser_auth.BrowserAuth"),
            patch("oilwatch.form_submit.submit_all", new=submit),
            patch.object(sys, "argv", ["oilwatch", "submit-requests", *IDENTITY_FLAGS]),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            main()

        app.db.record_quote_request.assert_called_once()
        args, kwargs = app.db.record_quote_request.call_args
        self.assertEqual(args[0], 23, "the request is filed against the supplier row")
        self.assertEqual(args[1], "form")
        self.assertEqual(kwargs["note"], "Form submitted; awaiting email reply.")

    def test_a_quote_request_by_email_is_recorded_as_asked(self) -> None:
        """Asked by email is still asked, so it belongs in the ledger too.

        The form path records what it submits. Without the same here, an email
        request would leave no trace and `awaiting_reply` would under-report by
        exactly the suppliers it cannot see inside a browser - which is why a
        supplier with a form is left to the form path, and one with no form and
        an address on record is asked this way.
        """
        app = MagicMock()
        app.db.list_suppliers.return_value = [
            {"id": 54, "name": "Carnegie Fuels", "status": "active"}
        ]
        registry = {
            "excluded_domains": [],
            "suppliers": [
                {
                    "name": "Carnegie Fuels",
                    "website": "https://carnegiefuels.co.uk/",
                    "status": "active",
                    "phone": "01356 648 648",
                    "email": "info@carnegiefuels.co.uk",
                    "quote_request": {"no_form": True},
                },
                {
                    "name": "Gleaner Oils",
                    "website": "https://www.gleaner.co.uk/",
                    "status": "active",
                    "quote_request": {"form": "gleaner_oils"},
                },
            ],
        }
        monitor = MagicMock()
        with (
            patch("oilwatch.cli.OilWatchApp", return_value=app),
            patch("oilwatch.config.load_supplier_registry", return_value=registry),
            patch("oilwatch.graph_email.GraphEmailMonitor", return_value=monitor),
            patch.object(
                sys, "argv", ["oilwatch", "submit-requests", "--by-email", *IDENTITY_FLAGS]
            ),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            main()

        send = monitor.send
        send.assert_called_once()
        address, subject, body = send.call_args.args
        self.assertEqual(address, "info@carnegiefuels.co.uk")
        self.assertIn("oilwatch quote request", subject)
        self.assertIn("1000", body)
        app.db.record_quote_request.assert_called_once()
        recorded = app.db.record_quote_request.call_args.args
        self.assertEqual(recorded[0], 54)
        self.assertEqual(recorded[1], "email")

    def test_register_passes_headless_as_the_inverse_of_visible(self) -> None:
        register = AsyncMock(return_value=[])
        for argv, expected in ((["register"], True), (["register", "--visible"], False)):
            with self.subTest(argv=argv):
                with (
                    patch("oilwatch.cli.OilWatchApp"),
                    patch("oilwatch.cli_handlers.register_all", new=register),
                    patch.object(sys, "argv", ["oilwatch", *argv]),
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    main()
                awaited = register.await_args
                assert awaited is not None
                self.assertEqual(awaited.kwargs["headless"], expected)

    def test_schedule_passes_the_postcode_to_the_scheduler(self) -> None:
        app = MagicMock()
        with (
            patch("oilwatch.cli.OilWatchApp", return_value=app),
            patch("oilwatch.cli_handlers.OilWatchScheduler") as scheduler,
            patch.object(sys, "argv", ["oilwatch", "schedule", "--postcode", "AB00 0AA"]),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            main()

        scheduler.assert_called_once_with(app, postcode="AB00 0AA")
        scheduler.return_value.run_forever.assert_called_once_with()


class TerminalSummaryTests(unittest.TestCase):
    """`quote-all` and `monitor-email` must say what happened, not dump records.

    Both printed their records as JSON, which is the machine form: whoever
    watched the one-click launcher got several hundred lines of it. The shape of
    the run is what a terminal is for, and `--json` keeps the raw form for
    anything scripted.
    """

    def _run(self, argv: list[str], app: MagicMock) -> str:
        captured = io.StringIO()
        with (
            patch("oilwatch.cli.OilWatchApp", return_value=app),
            patch.object(sys, "argv", ["oilwatch", *argv]),
            contextlib.redirect_stdout(captured),
        ):
            main()
        return captured.getvalue()

    def _records(self) -> list[dict[str, object]]:
        return [
            {
                "supplier_name": "ValueOils",
                "status": "ok",
                "price_per_liter": 1.2096,
                "quantity_liters": 1000,
                "source": "valueoils_browser",
                "reason": None,
                "raw_payload": {"quote_url": "https://www.valueoils.com/"},
            },
            {
                "supplier_name": "Fueltool",
                "status": "ok",
                "price_per_liter": 1.1751,
                "quantity_liters": 1000,
                "source": "fueltool",
                "reason": None,
                "raw_payload": {"url": "https://www.fueltool.co.uk/", "kind": "uk_average"},
            },
            {
                "supplier_name": "Carnegie Fuels",
                "status": "manual_action_required",
                "price_per_liter": None,
                "quantity_liters": 1000,
                "source": "manual",
                "reason": "no_quote_page",
                "raw_payload": {},
            },
        ]

    def test_quote_all_says_what_it_fetched_rather_than_printing_records(self) -> None:
        app = MagicMock()
        app.quote_all.return_value = self._records()

        output = self._run(["quote-all"], app)

        self.assertIn("Fetched from 3 suppliers: 2 gave a price, 1 did not", output)
        self.assertIn("1 read with a browser", output)
        self.assertIn("ask by email", output)
        self.assertNotIn("{", output)
        self.assertNotIn('"status"', output)

    def test_the_benchmark_is_named_as_one_and_never_wins(self) -> None:
        """Fueltool's UK average is the cheaper figure here, and is still not a
        supplier: presenting it as the cheapest is the mistake that matters."""
        app = MagicMock()
        app.quote_all.return_value = self._records()

        output = self._run(["quote-all"], app)

        self.assertIn("a benchmark, not a supplier: Fueltool", output)
        self.assertIn("cheapest: ValueOils", output)
        self.assertNotIn("Fueltool", output.split("cheapest: ")[1].splitlines()[0])

    def test_json_is_still_available_for_anything_scripted(self) -> None:
        app = MagicMock()
        app.quote_all.return_value = self._records()

        output = self._run(["quote-all", "--json"], app)

        self.assertIn('"status": "ok"', output)

    def test_monitor_email_says_which_supplier_replied_and_with_what(self) -> None:
        app = MagicMock()
        app.monitor_email.return_value = {
            "recorded": [{"supplier_name": "Rix", "price_per_liter": 1.3057}]
        }

        output = self._run(["monitor-email"], app)

        self.assertIn("Mailbox: 1 reply recorded", output)
        self.assertIn("Rix: £1.3057/L", output)
        self.assertNotIn("{", output)

    def test_a_sweep_that_found_nothing_says_so_rather_than_an_empty_list(self) -> None:
        app = MagicMock()
        app.monitor_email.return_value = {"recorded": []}

        output = self._run(["monitor-email"], app)

        self.assertIn("no supplier replies to record", output)
        self.assertNotIn("[]", output)


if __name__ == "__main__":
    unittest.main()
