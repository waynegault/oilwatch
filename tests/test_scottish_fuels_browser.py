"""The Scottish Fuels browser connector (Selenium), driven by a fake driver.

BrowserAuth and the sleeps are patched out; everything else runs for real,
including the fuel-type lookup, which is read through the fake driver's radios
rather than stubbed. The point is the session/quote logic that decides between
an ok quote and each manual fallback.
"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from oilwatch.connectors.suppliers.scottish_fuels_browser import (
    ScottishFuelsBrowserConnector,
)

SUPPLIER = {"id": 3, "name": "Scottish Fuels", "website": "https://scottishfuels.co.uk"}
QUOTE_URL = "https://quote.scottishfuels.co.uk/quote/"


class FakeWebElement:
    def __init__(
        self,
        text: str = "",
        value: str = "",
        *,
        keeps_its_own_value: bool = False,
    ) -> None:
        self.text = text
        self._value = value
        self.cleared = 0
        self.sent: list[str] = []
        #: A control that ignores a scripted write and holds what it had is what
        #: the page's own validation looks like from outside: it clamps to its
        #: min/max/step, so the value we asked for is not the value it quotes.
        self.keeps_its_own_value = keeps_its_own_value

    def clear(self) -> None:
        self.cleared += 1

    def send_keys(self, value: str) -> None:
        self.sent.append(value)

    def get_attribute(self, name: str):
        return self._value if name == "value" else None


class FakeRadio:
    """A ``productSelection`` radio, carrying the label its wrapper renders."""

    def __init__(self, value: str, label: str = "", *, label_lookup_fails: bool = False) -> None:
        self.value = value
        self.label = label
        self.label_lookup_fails = label_lookup_fails

    def get_attribute(self, name: str):
        return self.value if name == "value" else None


class FakeDriver:
    """Just enough Selenium: navigation, the form controls, and the page text."""

    def __init__(
        self,
        *,
        body_text: str = "",
        redirect_to: str | None = None,
        redirect_gets: int | None = None,
        current_url: str = QUOTE_URL,
        radios: list[FakeRadio] | None = None,
        after_quote_url: str | None = None,
        fail_get: bool = False,
    ) -> None:
        self._body_text = body_text
        self._redirect_to = redirect_to
        # None redirects every load; a count lets the sign-in and the second
        # /quote/ load behave differently, which is what the retry path needs.
        self._redirect_gets = redirect_gets
        self._after_quote_url = after_quote_url
        self._fail_get = fail_get
        self.current_url = current_url
        self.urls: list[str] = []
        self.scripts: list[str] = []
        self.gets = 0
        self.quantity = FakeWebElement(value="1000")
        self.radios = radios if radios is not None else [FakeRadio("3302", "Kerosene 28s")]

    def get(self, url: str) -> None:
        if self._fail_get:
            raise RuntimeError("no such window: target window already closed")
        # A redirect target models the 302 the quote page answers with when there
        # is no live session.
        self.urls.append(url)
        self.gets += 1
        redirecting = self._redirect_to and (
            self._redirect_gets is None or self.gets <= self._redirect_gets
        )
        self.current_url = self._redirect_to if redirecting else url

    def execute_script(self, script: str, *args):
        self.scripts.append(script)
        if args and "closest" in script:  # the label lookup
            radio = args[0]
            if radio.label_lookup_fails:
                raise RuntimeError("stale element reference")
            return radio.label
        if args and "arguments[0].value = arguments[1]" in script:
            # The DOM set the connector uses instead of clear()+send_keys(). A
            # control that keeps its own value models the page clamping the
            # write, which is what `set_quantity`'s return exists to report.
            if not args[0].keeps_its_own_value:
                args[0]._value = args[1]
            return None
        if args and "click" in script and self._after_quote_url:
            # Submitting the quote is what bounces a dead session to sign-in.
            self.current_url = self._after_quote_url
        return None

    def find_element(self, by: str, value: str):
        if by == "tag name" and value == "body":
            return FakeWebElement(text=self._body_text)
        if by == "css selector" and "quantity" in value:
            return self.quantity
        return FakeWebElement()

    def find_elements(self, by: str, value: str) -> list[FakeRadio]:
        if "productSelection" in value:
            return list(self.radios)
        return []


class ScottishFuelsBrowserConnectorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.connector = ScottishFuelsBrowserConnector()
        self.auth = MagicMock()
        for patcher in (
            patch("oilwatch.browser_auth.BrowserAuth", return_value=self.auth),
            patch(
                "oilwatch.connectors.suppliers.scottish_fuels_browser.time.sleep", return_value=None
            ),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _quote(self, driver: FakeDriver):
        self.auth.launch.return_value = driver
        return self.connector.quote(SUPPLIER, 1000, {"postcode": "AB00 0AA"})

    def _expired_session(self, **driver_kwargs) -> FakeDriver:
        """A driver whose /quote/ load bounces to the sign-in screen."""
        creds = patch(
            "oilwatch.connectors.suppliers.scottish_fuels_browser.get_supplier_credentials",
            return_value={"email": "owner@example.test", "password": "hunter2"},
        )
        creds.start()
        self.addCleanup(creds.stop)
        return FakeDriver(redirect_to=self.connector.login_url, **driver_kwargs)

    def test_extracts_the_price_and_applies_vat(self) -> None:
        driver = FakeDriver(body_text="Your quote\n101.03p per litre (Excl. VAT)\nLogout")
        result = self._quote(driver)

        self.assertEqual(result.status, "ok")
        self.assertEqual(result.source, "scottish_fuels_browser")
        # 101.03p ex-VAT -> £1.0103 -> +5% VAT -> £1.0608.
        price_per_liter = result.price_per_liter
        assert price_per_liter is not None
        self.assertAlmostEqual(price_per_liter, 1.0608, places=4)
        self.assertEqual(result.raw_payload["product_sku"], "3302")
        self.assertEqual(result.raw_payload["configured_product_sku"], "451")
        # The quantity control arrives pre-filled. Clearing it made the page
        # rewrite it to its own 500 L minimum, so a 1000 L order was quoted as
        # 500 L and still reported as 1000 L. It must be left alone.
        self.assertEqual(driver.quantity.cleared, 0)
        self.assertEqual(driver.quantity.sent, [])
        self.assertEqual(driver.urls[0], QUOTE_URL)
        self.auth.close.assert_called_once()

    def test_a_clamped_quantity_is_priced_against_what_the_site_holds(self) -> None:
        """What the control holds afterwards is what the site will quote.

        ``set_quantity`` returns the value the box holds after the write, because
        the page clamps it to its own min/max/step — and the return was discarded.
        When the full quote row could not be parsed, the fallback therefore
        divided by the quantity we *asked* for, reporting a 500 L price as a
        1000 L one: the same defect the "never clear the control" comment above
        records, in the other direction.
        """
        driver = FakeDriver(body_text="Your quote\n99.50p per litre (Excl. VAT)\nLogout")
        # The page did not take the write: it holds its own 500 L.
        driver.quantity = FakeWebElement(value="500", keeps_its_own_value=True)

        result = self._quote(driver)

        self.assertEqual(result.status, "ok")
        self.assertEqual(result.quantity_liters, 500, "the quantity the site is pricing")
        self.assertIn("asked for 1000L; the site quoted 500L", result.notes)
        price_per_liter = result.price_per_liter
        total_price = result.total_price
        assert price_per_liter is not None and total_price is not None
        self.assertAlmostEqual(total_price, round(price_per_liter * 500, 2), places=2)

    def test_the_sites_own_totals_are_used_for_the_quote(self) -> None:
        """The number reported is what Scottish Fuels quoted, not our sum."""
        driver = FakeDriver(
            body_text=(
                "Your quote\n"
                "Premium Kerosene 1000 116.99p (Excl. VAT) £1169.90 £58.50 £1228.40\n"
                "Logout"
            )
        )
        result = self._quote(driver)

        self.assertEqual(result.status, "ok")
        self.assertEqual(result.quantity_liters, 1000)
        price_per_liter = result.price_per_liter
        total_price = result.total_price
        assert price_per_liter is not None
        assert total_price is not None
        self.assertAlmostEqual(price_per_liter, 1.2284, places=4)
        self.assertAlmostEqual(total_price, 1228.40, places=2)

    def test_a_different_quoted_quantity_is_reported_not_relabelled(self) -> None:
        """If the site quotes 500 L, saying 1000 L would be a wrong answer."""
        driver = FakeDriver(
            body_text="Premium Kerosene 500 116.99p (Excl. VAT) £584.95 £29.25 £614.20\nLogout"
        )
        result = self._quote(driver)

        self.assertEqual(result.status, "ok")
        self.assertEqual(result.quantity_liters, 500)
        total_price = result.total_price
        assert total_price is not None
        self.assertAlmostEqual(total_price, 614.20, places=2)
        self.assertIn("asked for 1000L", result.notes)

    def test_a_prefilled_quantity_that_differs_is_set_through_the_dom(self) -> None:
        driver = FakeDriver(
            body_text="Premium Kerosene 1000 116.99p (Excl. VAT) £1169.90 £58.50 £1228.40\nLogout"
        )
        driver.quantity._value = "500"  # a stale/prefilled value
        result = self._quote(driver)

        self.assertEqual(result.status, "ok")
        self.assertEqual(driver.quantity.get_attribute("value"), "1000")
        self.assertEqual(driver.quantity.cleared, 0)
        self.assertEqual(driver.quantity.sent, [])

    def test_logged_out_page_is_manual(self) -> None:
        result = self._quote(FakeDriver(body_text="Please sign in to continue"))
        self.assertEqual(result.status, "manual_action_required")
        self.assertIn("Not signed in.", result.notes)

    def test_missing_price_is_manual_not_fabricated(self) -> None:
        result = self._quote(FakeDriver(body_text="Your quote\nSorry, no price available"))
        self.assertEqual(result.status, "manual_action_required")
        self.assertIn("Could not find a price", result.notes)
        self.assertIsNone(result.price_per_liter)

    def test_a_login_redirect_without_stored_credentials_is_manual(self) -> None:
        driver = FakeDriver(redirect_to=self.connector.login_url)
        with patch(
            "oilwatch.connectors.suppliers.scottish_fuels_browser.get_supplier_credentials",
            return_value={},
        ):
            result = self._quote(driver)

        self.assertEqual(result.status, "manual_action_required")
        self.assertIn("stored credentials", result.notes)

    def test_the_fuel_type_comes_from_the_form(self) -> None:
        driver = FakeDriver(
            body_text="Your quote\n101.03p (Excl. VAT)\nLogout",
            radios=[
                FakeRadio("3302", "Kerosene 28s"),
                FakeRadio("418", "Heating Oil"),
                FakeRadio("", "unlabelled"),
            ],
        )

        result = self._quote(driver)

        self.assertEqual(result.status, "ok")
        self.assertEqual(
            result.raw_payload["product_options"], {"3302": "Kerosene 28s", "418": "Heating Oil"}
        )
        self.assertEqual(result.raw_payload["product_sku"], "3302")

    def test_a_radio_whose_label_will_not_load_is_still_selectable(self) -> None:
        """A label lookup that fails must not cost the owner the quote."""
        driver = FakeDriver(
            body_text="Your quote\n101.03p (Excl. VAT)\nLogout",
            radios=[FakeRadio("451", label_lookup_fails=True)],
        )

        result = self._quote(driver)

        self.assertEqual(result.status, "ok")
        self.assertEqual(result.raw_payload["product_options"], {"451": ""})
        self.assertEqual(result.raw_payload["product_sku"], "451")

    def test_a_form_with_no_fuel_type_options_is_manual(self) -> None:
        driver = FakeDriver(body_text="Your quote\n101.03p (Excl. VAT)\nLogout", radios=[])

        result = self._quote(driver)

        self.assertEqual(result.status, "manual_action_required")
        self.assertIn("No fuel-type options", result.notes)

    def test_an_expired_session_is_signed_in_again_and_the_quote_continues(self) -> None:
        driver = self._expired_session(
            body_text="Your quote\n101.03p (Excl. VAT)\nLogout", redirect_gets=1
        )
        self.auth.sign_in.return_value = True

        result = self._quote(driver)

        self.assertEqual(result.status, "ok")
        # /quote/ was loaded, bounced to the login screen, then loaded again.
        self.assertEqual(driver.urls, [QUOTE_URL, QUOTE_URL])
        self.auth.sign_in.assert_called_once_with(
            driver, self.connector.login_url, "owner@example.test", "hunter2"
        )
        self.auth.close.assert_called_once()

    def test_a_sign_in_that_does_not_take_is_manual(self) -> None:
        driver = self._expired_session(redirect_gets=1)
        self.auth.sign_in.return_value = False

        result = self._quote(driver)

        self.assertEqual(result.status, "manual_action_required")
        self.assertIn("did not take", result.notes)
        self.assertIn("oilwatch login scottish_fuels", result.notes)

    def test_a_sign_in_that_raises_is_manual(self) -> None:
        driver = self._expired_session(redirect_gets=1)
        self.auth.sign_in.side_effect = RuntimeError("reCAPTCHA challenge")

        result = self._quote(driver)

        self.assertEqual(result.status, "manual_action_required")
        self.assertIn("automatic sign-in failed", result.notes)
        self.assertIn("reCAPTCHA challenge", result.notes)

    def test_a_session_that_expires_again_after_signing_in_is_manual(self) -> None:
        driver = self._expired_session(redirect_gets=2)
        self.auth.sign_in.return_value = True

        result = self._quote(driver)

        self.assertEqual(result.status, "manual_action_required")
        self.assertIn("still redirects to the account page", result.notes)

    def test_a_session_that_expires_mid_quote_is_manual(self) -> None:
        driver = FakeDriver(
            body_text="Your quote\n101.03p (Excl. VAT)\nLogout",
            after_quote_url=self.connector.login_url,
        )

        result = self._quote(driver)

        self.assertEqual(result.status, "manual_action_required")
        self.assertIn("Session expired mid-quote", result.notes)

    def test_a_driver_that_breaks_is_reported_and_the_browser_is_closed(self) -> None:
        driver = FakeDriver(fail_get=True)

        result = self._quote(driver)

        self.assertEqual(result.status, "error")
        self.assertEqual(result.reason, "site_error")
        self.assertIn("Browser automation error", result.notes)
        self.auth.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
