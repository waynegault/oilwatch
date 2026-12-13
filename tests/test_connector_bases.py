"""The shared connector base classes.

Their behaviour is exercised through the concrete connectors; these pin the
contracts directly, so a change to a base is caught here rather than only through
a supplier connector's expectations.
"""

from __future__ import annotations

import asyncio
import os
import unittest
from contextlib import nullcontext
from typing import Any
from unittest.mock import patch

from oilwatch.connectors.browser_base import BrowserConnector
from oilwatch.connectors.sync_browser import SyncBrowserConnector, sync_page
from oilwatch.models import QuoteResult
from tests.fake_async_page import FakeAsyncPage, FakeElement

SUPPLIER = {"id": 1, "name": "Test Supplier", "website": "https://example.test"}


class StubSyncConnector(SyncBrowserConnector):
    source = "stub"
    price_description = "Stub page"
    no_price_note = "No price on the stub page."

    def __init__(self, price: float | None) -> None:
        self._price = price

    def collect_price(self, page: Any, supplier: dict, quantity_liters: int, context: dict):
        return self._price, {"quote_url": "https://example.test"}


class SyncBrowserConnectorTests(unittest.TestCase):
    def setUp(self) -> None:
        browser = patch(
            "oilwatch.connectors.sync_browser.sync_page", return_value=nullcontext(None)
        )
        browser.start()
        self.addCleanup(browser.stop)

    def test_quote_shapes_an_ok_result(self) -> None:
        result = StubSyncConnector(1.10).quote(SUPPLIER, 1000, {"postcode": "AB00 0AA"})

        self.assertEqual(result.status, "ok")
        self.assertEqual(result.source, "stub")
        price_per_liter = result.price_per_liter
        assert price_per_liter is not None
        self.assertAlmostEqual(price_per_liter, 1.155, places=4)  # 1.10 + 5% VAT
        total_price = result.total_price
        assert total_price is not None
        self.assertAlmostEqual(total_price, 1155.0, places=2)
        self.assertIn("Stub page", result.notes)
        self.assertIn("AB00 0AA", result.notes)

    def test_no_price_falls_back_to_manual(self) -> None:
        result = StubSyncConnector(None).quote(SUPPLIER, 1000, {})
        self.assertEqual(result.status, "manual_action_required")
        self.assertEqual(result.reason, "no_price_found")
        self.assertEqual(result.source, "stub")
        self.assertIn("No price on the stub page.", result.notes)
        self.assertIn("Contact: https://example.test", result.notes)

    def test_a_collect_error_becomes_an_error_quote(self) -> None:
        """A driver that threw is an ``error``, not a supplier with nothing to say.

        The row carried ``reason="site_error"`` beside a status of
        ``manual_action_required``, which contradict: the reason says the attempt
        raised, and the status files it among the suppliers that answered with no
        price — the opposite reading for anyone branching on it.
        """

        class Boom(StubSyncConnector):
            def collect_price(self, *args: Any, **kwargs: Any):
                raise RuntimeError("boom")

        result = Boom(None).quote(SUPPLIER, 1000, {})
        self.assertEqual(result.status, "error")
        self.assertEqual(result.reason, "site_error")
        self.assertIn("Browser automation error: boom", result.notes)

    def test_sync_page_yields_a_page_and_closes_the_browser(self) -> None:
        closed: list[bool] = []

        class FakeBrowser:
            def new_page(self):
                return "PAGE"

            def close(self) -> None:
                closed.append(True)

        class FakeChromium:
            def launch(self, **kwargs: Any) -> FakeBrowser:
                return FakeBrowser()

        class FakePlaywright:
            def __init__(self) -> None:
                self.chromium = FakeChromium()

        class FakeCM:
            def __enter__(self) -> FakePlaywright:
                return FakePlaywright()

            def __exit__(self, *exc: Any) -> bool:
                return False

        with (
            patch("playwright.sync_api.sync_playwright", side_effect=lambda: FakeCM()),
            sync_page() as page,
        ):
            self.assertEqual(page, "PAGE")

        self.assertTrue(closed)


class StubBrowserConnector(BrowserConnector):
    def __init__(self) -> None:
        super().__init__()
        self.supplier_key = "stub"
        self.supplier_name = "Stub Fuels"
        self.base_url = "https://example.test"
        self.login_url = "https://example.test/login"

    async def login(self, page: Any, email: str, password: str) -> bool:
        return True

    async def get_quote_with_browser(
        self, supplier: dict, quantity_liters: int, context: dict, page: Any
    ):
        return QuoteResult(
            supplier_id=1,
            supplier_name="Test Supplier",
            observed_at=self.now(),
            quantity_liters=quantity_liters,
            status="ok",
            price_per_liter=1.0,
            total_price=quantity_liters,
            source="stub",
        )


class BrowserConnectorBaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.connector = StubBrowserConnector()
        self.creds = {"email": "owner@example.test", "password": "Secret!123"}

    def test_login_is_required_when_a_browser_connector_is_instantiated(self) -> None:
        class MissingLoginConnector(BrowserConnector):
            async def get_quote_with_browser(
                self,
                supplier: dict[str, Any],
                quantity_liters: int,
                context: dict[str, Any],
                page: Any,
            ) -> QuoteResult:
                raise AssertionError("not used")

        with self.assertRaisesRegex(TypeError, "login"):
            # The instantiation IS the assertion — an abstract ``login`` exists so
            # that this refuses — hence the deliberate static-usage suppression,
            # which has to sit on this line to reach the diagnostic.
            MissingLoginConnector()  # type: ignore[abstract] - the raise is the test

    def test_registration_is_offered_when_a_register_link_exists(self) -> None:
        page = FakeAsyncPage(elements=[("Register", FakeElement())])
        result = asyncio.run(
            self.connector._handle_registration_or_error(SUPPLIER, 1000, {}, page, self.creds)
        )

        self.assertEqual(result.status, "manual_action_required")
        self.assertIn("owner@example.test", result.notes)
        self.assertIn(self.connector.login_url, result.notes)
        # This note is returned to the caller, saved with the quote and logged,
        # so the password must never be in it — and the owner must still be told
        # where to read it. A password here leaked into all three at once.
        self.assertNotIn(self.creds["password"], result.notes)
        self.assertIn("supplier_credentials.json", result.notes)

    def test_no_register_link_becomes_an_error(self) -> None:
        result = asyncio.run(
            self.connector._handle_registration_or_error(
                SUPPLIER, 1000, {}, FakeAsyncPage(), self.creds, "login failed"
            )
        )

        self.assertEqual(result.status, "error")
        self.assertIn("login failed", result.notes)

    def test_the_password_lookup_names_this_box_interpreter(self) -> None:
        """The command in the note has to run on the box that wrote it.

        The app runs on two boxes and this note is written wherever it is
        running, so a Windows-only ``.venv\\Scripts\\python`` fails on WSL as
        "no such file" — which reads like a missing credential rather than a
        wrong interpreter. The expected path comes from the platform the suite is
        running on, not from the code under test.
        """
        windows_path = ".venv\\Scripts\\python"
        posix_path = ".venv/bin/python"
        expected, absent = (
            (windows_path, posix_path) if os.name == "nt" else (posix_path, windows_path)
        )

        note = self.connector._build_registration_instructions(self.creds)

        self.assertIn(expected, note)
        self.assertNotIn(absent, note)


if __name__ == "__main__":
    unittest.main()
