"""Base browser connector for supplier automation using Playwright."""

from __future__ import annotations

import asyncio
import os
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from typing import Any

from playwright.async_api import Browser, BrowserContext, Page, Playwright, async_playwright

from oilwatch.connectors.base import BaseConnector
from oilwatch.connectors.protocols import PageLike
from oilwatch.credentials import get_supplier_credentials, store_supplier_credentials
from oilwatch.identity import load_contact
from oilwatch.logging_setup import get_logger
from oilwatch.models import QuoteResult
from oilwatch.pricing import inclusive_price_and_total

log = get_logger("connectors.browser")


class BrowserConnector(BaseConnector, ABC):
    """
    Base class for browser-based supplier connectors.
    
    Provides:
    - Automatic browser management
    - Login functionality with credential storage
    - Optional API request interception (off by default; see `_intercept_requests`)
    - Screenshot capture for debugging
    """
    
    #: Whether to route every request through Python, for API discovery.
    #:
    #: Off by default, because nothing in the app consumes the capture:
    #: ``discover_api``'s only caller is its own test — ``oilwatch api-discover``
    #: uses :mod:`oilwatch.api_discovery` — so a connector that leaves this on
    #: pays a Python round-trip per request on every quote for a reader that does
    #: not exist. ValueOils had to opt out for a stronger reason: its SSL
    #: handshake stalls when its requests are re-fetched this way, even though a
    #: plain browser loads them. A connector that wants the traffic for a
    #: deliberate discovery run can still turn it on.
    _intercept_requests: bool = False

    def __init__(self) -> None:
        self.supplier_key = ""
        self.supplier_name = ""
        self.login_url = ""
        self.base_url = ""
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self._page: PageLike | None = None
        self._api_requests: list[dict[str, Any]] = []
        self._api_responses: list[dict[str, Any]] = []
    
    @abstractmethod
    async def get_quote_with_browser(
        self,
        supplier: dict[str, Any],
        quantity_liters: int,
        context: dict[str, Any],
        page: PageLike,
    ) -> QuoteResult:
        """
        Get a quote using browser automation.
        
        Override this method to implement supplier-specific quote logic.
        """
        raise NotImplementedError
    
    @abstractmethod
    async def login(self, page: PageLike, email: str, password: str) -> bool:
        """
        Log in to the supplier website.

        Override this method to implement supplier-specific login logic. The
        implementation is expected to navigate to the sign-in page itself, so
        :meth:`quote` does not pre-navigate.

        Returns:
            True if login successful, False otherwise
        """
        # Default implementation - override in subclasses
        raise NotImplementedError

    async def _optional_login(self, page: PageLike, email: str, password: str) -> bool:
        """Best-effort sign-in for a supplier whose quotes work signed-out.

        Returns True regardless — these suppliers do not need a session to quote
        — but a failure is logged rather than swallowed, so a broken login
        surfaces here instead of later as an unexplained missing price.
        """
        try:
            await page.goto(self.login_url, wait_until="domcontentloaded")
            await page.wait_for_timeout(2000)

            if await page.query_selector("a.logout"):
                return True  # already signed in

            email_field = await page.query_selector('input[name="email"], input[type="email"]')
            password_field = await page.query_selector('input[name="password"], input[type="password"]')
            login_button = await page.query_selector('button:has-text("Login"), input[value*="Login"]')

            if email_field and password_field and login_button:
                await email_field.fill(email)
                await password_field.fill(password)
                await login_button.click()
                await page.wait_for_timeout(3000)

            return True  # no login form: quoting works signed-out
        except Exception as exc:  # noqa: BLE001 - login is optional; never block the quote
            log.warning("%s optional login failed: %s", self.supplier_name, exc)
            return True

    async def _wait_for(
        self,
        page: PageLike,
        ready: Callable[[], Awaitable[Any]],
        *,
        timeout_ms: int = 15000,
        interval_ms: int = 500,
        what: str = "the page",
    ) -> bool:
        """Poll ``ready`` until it is truthy, bounded by ``timeout_ms``.

        Replaces a flat ``wait_for_timeout``: it returns as soon as the page is
        ready, so a fast response is not padded with dead time, and keeps
        waiting up to the bound so a slow one is not cut off. A condition that
        never holds is given up on quietly — the caller falls back to its manual
        quote — rather than raising. ``ready`` is an async callable; a lookup
        for an element not yet in the DOM is expected to return falsy or raise,
        and neither is fatal.
        """
        waited = 0
        while waited < timeout_ms:
            try:
                if await ready():
                    return True
            except Exception as exc:  # noqa: BLE001 - "not ready yet" is the normal case here
                log.debug("%s not ready yet: %s", what, exc)
            await page.wait_for_timeout(interval_ms)
            waited += interval_ms
        log.debug("gave up waiting for %s after %d ms", what, timeout_ms)
        return False

    def _quote_from_ex_vat(
        self,
        supplier: dict[str, Any],
        quantity_liters: int,
        ex_vat_price: float,
        *,
        source: str,
        notes: str,
        raw_payload: dict[str, Any] | None = None,
    ) -> QuoteResult:
        """Build an ``ok`` quote from an ex-VAT per-litre price.

        Every browser connector that reads an ex-VAT figure otherwise repeats
        the same uplift-plus-``QuoteResult`` block; this is that block in one
        place, so the stored per-litre price is inclusive of the domestic 5% and
        the total is always ``price_per_liter * quantity_liters``.
        """
        price_per_liter, total_price = inclusive_price_and_total(ex_vat_price, quantity_liters)
        return QuoteResult(
            supplier_id=int(supplier["id"]),
            supplier_name=supplier["name"],
            observed_at=self.now(),
            quantity_liters=quantity_liters,
            status="ok",
            price_per_liter=price_per_liter,
            total_price=total_price,
            source=source,
            notes=notes,
            raw_payload=raw_payload or {},
        )

    async def _setup_browser(self, headless: bool = True) -> Page:
        """Set up browser and return a new page."""
        self._playwright = await async_playwright().start()
        
        self._browser = await self._playwright.chromium.launch(
            headless=headless,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
            ],
        )
        
        # Claim the installed Chrome rather than a frozen version: a UA saying
        # Chrome/122 next to a real 140+ build is itself a fingerprint, and it
        # ages out of date every time Chrome updates. Imported lazily so this
        # module does not depend on the Selenium side at import time.
        from oilwatch.browser_auth import detect_chrome_major_version

        chrome_major = detect_chrome_major_version() or 122
        self._context = await self._browser.new_context(
            viewport={"width": 1920, "height": 1080},
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                f"(KHTML, like Gecko) Chrome/{chrome_major}.0.0.0 Safari/537.36"
            ),
        )
        
        # Enable request interception for API discovery, unless the connector
        # opted out because routing every request stalls the site.
        if self._intercept_requests:
            await self._context.route("**/*", self._intercept_request)
        
        # The attribute holds the protocol; the local keeps this method's own
        # return type the real Page it has just built.
        page = await self._context.new_page()
        self._page = page
        return page
    
    async def _intercept_request(self, route):
        """Intercept requests to discover APIs."""
        request = route.request
        url = request.url
        
        # Log API requests (filter for JSON/API endpoints)
        if "/api/" in url.lower() or "/json" in url.lower() or ".json" in url.lower():
            self._api_requests.append({
                "method": request.method,
                "url": url,
                "headers": dict(request.headers),
                "post_data": request.post_data,
            })
        
        # Forward the request. A request still in flight when the context comes
        # down lands here after teardown, where fetch() raises "Request context
        # disposed"; that is a race, not a page failure, so it is logged at debug
        # instead of escaping as a traceback that hides the real error.
        try:
            response = await route.fetch()
        except Exception as exc:  # noqa: BLE001
            log.debug("could not forward intercepted request %s: %s", url, exc)
            return
        
        # Log API responses
        if "/api/" in url.lower() or "/json" in url.lower() or ".json" in url.lower():
            try:
                body = await response.text()
                self._api_responses.append({
                    "url": url,
                    "status": response.status,
                    "body": body[:5000],  # Limit size
                })
            except Exception as exc:  # noqa: BLE001
                log.debug("could not read intercepted response body: %s", exc)

        await route.fulfill(response=response)
    
    async def _close_browser(self) -> None:
        """Close browser and clean up."""
        if self._context:
            # Drop in-flight route callbacks first: without this, a request still
            # being handled as the context closes raises inside the callback.
            await self._context.unroute_all(behavior="ignoreErrors")
            await self._context.close()
        if self._browser:
            await self._browser.close()
        if self._playwright:
            await self._playwright.stop()
        self._page = None
        self._context = None
        self._browser = None
        self._playwright = None
    
    def _get_or_create_credentials(
        self,
        supplier: dict[str, Any],
    ) -> dict[str, str]:
        """Get existing credentials or generate new ones."""
        creds = get_supplier_credentials(self.supplier_key)
        if not creds:
            # Generate new password
            from oilwatch.credentials import generate_supplier_password
            password = generate_supplier_password(self.supplier_name)
            store_supplier_credentials(
                supplier_key=self.supplier_key,
                password=password,
                supplier_name=self.supplier_name,
            )
            creds = {"email": load_contact().email, "password": password}
        return creds
    
    def quote(
        self,
        supplier: dict[str, Any],
        quantity_liters: int,
        context: dict[str, Any],
    ) -> QuoteResult:
        """
        Get a quote using browser automation.
        
        This is the synchronous entry point that runs async browser code.
        """
        async def _run() -> QuoteResult:
            try:
                page = await self._setup_browser(headless=True)
                
                # Get credentials
                creds = self._get_or_create_credentials(supplier)

                # login() navigates to the sign-in page itself, so navigating
                # here first would only load that page twice.
                try:
                    login_success = await self.login(page, creds["email"], creds["password"])
                    if not login_success:
                        # Login failed - may need to register
                        return await self._handle_registration_or_error(
                            supplier, quantity_liters, context, page, creds
                        )
                except Exception as e:  # noqa: BLE001 - a sign-in that throws is a manual quote
                    # Login threw exception - may need registration
                    return await self._handle_registration_or_error(
                        supplier, quantity_liters, context, page, creds, str(e)
                    )
                
                # Get quote using browser
                result = await self.get_quote_with_browser(supplier, quantity_liters, context, page)
                return result

            except Exception as e:  # noqa: BLE001 - every browser fault becomes an error quote
                return QuoteResult(
                    supplier_id=int(supplier["id"]),
                    supplier_name=supplier["name"],
                    observed_at=self.now(),
                    quantity_liters=quantity_liters,
                    status="error",
                    reason="site_error",
                    source=f"{self.supplier_key}_browser",
                    notes=f"Browser automation error: {e!s}",
                )
            finally:
                await self._close_browser()
        
        return asyncio.run(_run())
    
    async def _handle_registration_or_error(
        self,
        supplier: dict[str, Any],
        quantity_liters: int,
        context: dict[str, Any],
        page: PageLike,
        creds: dict[str, str],
        error: str = "",
    ) -> QuoteResult:
        """Handle registration flow or return error with instructions."""
        # Check if there's a registration link
        register_link = await page.query_selector('a:has-text("Register"), a:has-text("Sign Up"), a:has-text("Create Account")')
        
        if register_link:
            # Registration available - return instructions
            return QuoteResult(
                supplier_id=int(supplier["id"]),
                supplier_name=supplier["name"],
                observed_at=self.now(),
                quantity_liters=quantity_liters,
                status="manual_action_required",
                # The portal wants an account before it will quote, and this run
                # has none: registering or signing in is the fix.
                reason="login_not_confirmed",
                source=f"{self.supplier_key}_browser",
                notes=self._build_registration_instructions(creds, error),
            )

        # No registration - return error
        return QuoteResult(
            supplier_id=int(supplier["id"]),
            supplier_name=supplier["name"],
            observed_at=self.now(),
            quantity_liters=quantity_liters,
            status="error",
            reason="site_error",
            source=f"{self.supplier_key}_browser",
            notes=f"Login failed: {error}. Manual action required.",
        )
    
    def _build_registration_instructions(self, creds: dict[str, str], error: str = "") -> str:
        """Instructions for manual registration, without repeating the password.

        This note is returned to the caller, written into the quotes table and
        logged, so it is a broadcast surface rather than a private channel: a
        password in it leaks into tool output, the database and the log file at
        once. The generated password therefore stays in the encrypted credential
        store and only its location is named here. The email is the owner's own
        configured address, not a secret, so it stays for the "which account is
        this?" answer.
        """
        return (
            f"{self.supplier_name.upper()} - Account Registration Required\n\n"
            f"LOGIN ATTEMPT FAILED: {error}\n\n"
            f"REGISTRATION STEPS:\n"
            f"1. Go to: {self.login_url}\n"
            f"2. Click 'Register' or 'Sign Up'\n"
            f"3. Use email: {creds['email']}\n"
            f"4. Set the generated password:\n"
            f"   {self._credential_lookup_hint()}\n"
            f"5. Complete registration form\n"
            f"6. Verify email if required\n"
            f"7. Log in and get quote for 1000L\n\n"
            f"Credentials have been saved for future automated access. The "
            f"password is not repeated in this note: it is saved with every quote "
            f"and may be logged, so read it from the encrypted credential store "
            f"(config/supplier_credentials.json) only when registering by hand."
        )

    def _credential_lookup_hint(self) -> str:
        """The command that reads this supplier's stored password on demand.

        The interpreter is this platform's, resolved the way the rest of the app
        resolves it: ``.venv\\Scripts\\python`` exists only on Windows, and this
        note is written on whichever box is running, so pasting the Windows path
        on WSL fails with "no such file" — which reads like a missing credential
        rather than a wrong interpreter.
        """
        interpreter = ".venv\\Scripts\\python" if os.name == "nt" else ".venv/bin/python"
        return (
            f"{interpreter} -c \"from oilwatch.credentials import "
            f"get_supplier_credentials as g; print(g('{self.supplier_key}')['password'])\""
        )
    
    async def discover_api(self) -> dict[str, Any]:
        """
        Discover API endpoints by browsing the site.
        
        Returns:
            Dict with discovered API endpoints and patterns
        """
        await self._setup_browser(headless=True)
        try:
            if self._page:
                await self._page.goto(self.base_url, wait_until="domcontentloaded")
                await self._page.wait_for_timeout(3000)  # Let JS load
                
                return {
                    "requests": self._api_requests,
                    "responses": self._api_responses,
                    "base_url": self.base_url,
                }
        finally:
            await self._close_browser()
        return {}
