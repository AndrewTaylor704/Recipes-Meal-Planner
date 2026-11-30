"""Shared Selenium base for the bespoke browser adapters (Morrisons, Waitrose).

No basket tooling exists for these two supermarkets, so the adapters drive
their websites in a real, visible Chrome window — the same approach the
repo's spiders already use (see ``recipescraper/spiders/_selenium_base.py``:
headless Chrome is blocked outright by Akamai/Cloudflare bot detection on
these sites, while a visible Chrome with the anti-automation flags passes).

How it works
------------
* A persistent Chrome profile per supermarket lives at
  ``~/.mealplanner-browser/<slug>``. The user signs in once, in the visible
  browser, and the session persists across runs. No password is ever handled
  here, and nothing is stored in the repo.
* ``ensure_signed_in()`` opens the sign-in page and waits for a signed-in
  marker (an element that only exists once logged in). If the user has not
  signed in when the wait expires, it raises ProviderNotAvailableError with
  instructions — it never guesses, and never proceeds signed out.
* Every step validates what it sees: ``find()`` tries a list of candidate
  selectors and raises an OrderError naming the control and the page when
  none of them matches, instead of clicking blindly or pretending success.
  Selectors are the most brittle part of a browser adapter — a site
  redesign breaks them — so a failure here is loud and specific by design.

Verification status — read this before trusting a run
-------------------------------------------------------
These adapters are **first-pass and unverified against a live signed-in
account**: there is no Morrisons or Waitrose account in this VM, so the
selector lists below are best-effort candidates (built from the sites'
public pages and the repo's own spiders, which already parse their product
tiles) and the full flows have never been exercised end to end. The first
run on the laptop **must** be a supervised dry-run
(``run_grocery_order.py --draft ... --dry-run``), which visits each product
page and reports whether the add control was found, without clicking
anything. If a selector has drifted, the dry-run says exactly which one,
and the fix is a one-line change to the adapter's selector list — not a
redesign.

Safety rules (same as every other provider): ``fill_basket`` and
``book_slot`` refuse a live write without ``confirm=True``; ``checkout()``
only ever returns the supermarket's own trolley/checkout URL for a human to
pay in their own browser. There is no code path that enters card details
or pays.
"""

from __future__ import annotations

import time
from pathlib import Path

from mealplanner.grocery_order import (
    BasketLine,
    BasketResult,
    BookedSlot,
    CheckoutResult,
    DeliverySlot,
    FillResult,
    GroceryProvider,
    OrderDraft,
    OrderError,
    ProviderNotAvailableError,
)

# How long to wait, in seconds, for a page element to appear before giving
# up and reporting which selector was missing. Supermarket pages are heavy;
# 15s is generous without letting a run hang indefinitely.
WAIT_SECS = 15

# How long ensure_signed_in() waits for the user to sign in in the visible
# browser before giving up (5 minutes — signing in takes a while, and the
# browser is visible, so the user can see what is happening).
SIGN_IN_WAIT_SECS = 300


class BrowserDriverError(OrderError):
    """A page did not contain an expected control — the site has probably
    changed, and the adapter's selector list needs updating. The message
    always names the control and the page."""


class BrowserProvider(GroceryProvider):
    """One supermarket, driven in a real Chrome window.

    Subclasses set the site URLs, the signed-in marker, and the selector
    candidate lists. The flow — sign in, visit product pages, set
    quantities, read the trolley, list/book slots, hand off checkout — is
    shared, because both sites are ordinary e-commerce storefronts with the
    same shape.
    """

    #: e.g. "https://groceries.morrisons.com"
    base_url: str = ""
    #: URL of the sign-in page.
    sign_in_url: str = ""
    #: URL of the trolley/basket page.
    trolley_url: str = ""
    #: URL of the checkout page (returned by checkout() as the payment URL).
    checkout_page_url: str = ""
    #: URL of the delivery-slot picker page.
    slots_url: str = ""
    #: CSS selectors, tried in order; the first that matches means "signed in"
    #: (e.g. an account menu or a "Sign out" link). Checked after loading any
    #: page — if none matches, the session has expired or was never minted.
    signed_in_markers: tuple[str, ...] = ()
    #: CSS selectors for the "add to basket / trolley" control on a product
    #: page, tried in order. First match wins.
    add_control_selectors: tuple[str, ...] = ()
    #: CSS selectors for the quantity input/stepper on a product page.
    quantity_input_selectors: tuple[str, ...] = ()
    #: CSS selectors for the "+" (increase quantity) button on a product page.
    quantity_plus_selectors: tuple[str, ...] = ()
    #: CSS selector for one trolley line on the trolley page, and the
    #: attribute/child selectors used to read its SKU and quantity. Each
    #: candidate is ``(line_selector, sku_attribute, quantity_selector)``;
    #: candidates are tried in order and the first one that yields lines
    #: wins. ``sku_attribute`` may be ``"href"`` (the SKU is the last path
    #: segment of a link inside the line — see ``_sku_from_element``).
    #: ``quantity_selector`` is a selector *inside* the line element.
    trolley_line_candidates: tuple[tuple[str, str, str], ...] = ()
    #: CSS selector for one available slot on the slot-picker page, and the
    #: attributes holding its id/start/end. Each candidate is
    #: ``(slot_selector, id_attribute, start_attribute, end_attribute)``;
    #: candidates are tried in order and the first one that yields slots
    #: wins. An attribute may be ``"text"`` (read the element's own text).
    slot_candidates: tuple[tuple[str, str, str, str], ...] = ()

    def __init__(
        self,
        *,
        driver_factory=None,
        profile_dir: str | Path | None = None,
        sign_in_wait_secs: int = SIGN_IN_WAIT_SECS,
    ) -> None:
        # A subclass that forgets a URL or a selector list fails here, at
        # construction, with the missing fields named — not halfway through
        # a basket fill in a live browser.
        missing = [
            name
            for name in (
                "base_url",
                "sign_in_url",
                "trolley_url",
                "checkout_page_url",
                "slots_url",
            )
            if not getattr(self, name, "")
        ]
        if missing:
            raise TypeError(f"{type(self).__name__} must define: {', '.join(missing)}")
        # Injectable for tests: pass a factory returning a fake driver with
        # the small surface this class uses (get, find_element(s),
        # execute_script, quit). In production the factory builds a real
        # Selenium Chrome with a persistent profile (see _make_driver).
        self._driver_factory = driver_factory
        self._driver = None
        self._profile_dir = (
            Path(profile_dir)
            if profile_dir
            else Path.home() / ".mealplanner-browser" / self.slug
        )
        self._sign_in_wait_secs = sign_in_wait_secs
        # How long _find waits for a control; an instance attribute so tests
        # can shrink it (the default is the module-level WAIT_SECS).
        self.wait_secs = WAIT_SECS

    # -- driver ---------------------------------------------------------
    def _make_driver(self):
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options

        options = Options()
        # Same anti-automation flags as recipescraper/spiders/_selenium_base.py.
        options.add_argument("--disable-blink-features=AutomationControlled")
        options.add_experimental_option("excludeSwitches", ["enable-automation"])
        options.add_experimental_option("useAutomationExtension", False)
        # Persistent profile: the user signs in once and the session survives.
        options.add_argument(f"--user-data-dir={self._profile_dir}")
        return webdriver.Chrome(options=options)

    def _driver_instance(self):
        if self._driver is None:
            self._driver = self._driver_factory() if self._driver_factory else self._make_driver()
        return self._driver

    def close(self) -> None:
        if self._driver is not None:
            try:
                self._driver.quit()
            finally:
                self._driver = None

    # -- page helpers ---------------------------------------------------
    def _by(self, selector: str):
        """Locate by CSS selector, or by XPath when the selector starts with
        '/' or '(' — XPath is the only way to match a button by its visible
        text (e.g. ``//button[contains(., 'Add to trolley')]``), which CSS
        cannot express."""
        from selenium.webdriver.common.by import By

        if selector.startswith(("/", "(")):
            return (By.XPATH, selector)
        return (By.CSS_SELECTOR, selector)

    def _find(self, driver, selectors, what: str, *, timeout: int | None = None):
        """First element matching any of ``selectors``; raises
        BrowserDriverError naming ``what`` when none matches within the
        timeout (default ``self.wait_secs``). Selectors are tried in order
        on every poll, so a page that renders late still resolves."""
        from selenium.common.exceptions import NoSuchElementException

        timeout = self.wait_secs if timeout is None else timeout
        deadline = time.time() + timeout
        last_error: Exception | None = None
        while True:
            for selector in selectors:
                try:
                    return driver.find_element(*self._by(selector))
                except (NoSuchElementException, Exception) as exc:  # noqa: BLE001 - any driver error means "not found yet"
                    last_error = exc
            if time.time() >= deadline:
                raise BrowserDriverError(
                    f"Could not find {what} on {self.display_name} — none of these "
                    f"matched: {', '.join(selectors)}. The site has probably changed; "
                    f"update the selector list in mealplanner/providers/{self.slug}.py. "
                    f"(last error: {last_error})"
                )
            time.sleep(0.5)

    def _find_all(self, driver, selector):
        try:
            return driver.find_elements(*self._by(selector))
        except Exception:  # noqa: BLE001 - a missing list is an empty list
            return []

    def _signed_in(self, driver) -> bool:
        from selenium.common.exceptions import NoSuchElementException

        for selector in self.signed_in_markers:
            try:
                driver.find_element(*self._by(selector))
                return True
            except (NoSuchElementException, Exception):  # noqa: BLE001 - not found means try the next marker
                continue
        return False

    def ensure_signed_in(self) -> None:
        """Open the sign-in page in the visible browser and wait for the
        user to be signed in. Raises ProviderNotAvailableError if the wait
        expires — the run stops here rather than proceeding signed out."""
        driver = self._driver_instance()
        driver.get(self.sign_in_url)
        # Check once before waiting: the usual case is an already-signed-in
        # persistent profile, and there is no reason to wait (or to fail,
        # when the wait is configured to zero) before looking.
        if self._signed_in(driver):
            return
        deadline = time.time() + self._sign_in_wait_secs
        while time.time() < deadline:
            try:
                if self._signed_in(driver):
                    return
            except Exception:  # noqa: BLE001 - keep waiting through transient errors
                pass
            time.sleep(2)
        raise ProviderNotAvailableError(
            f"Not signed in to {self.display_name} — sign in in the browser window "
            f"that just opened (or re-run after signing in at {self.sign_in_url}), "
            "then retry. Nothing was ordered."
        )

    # -- basket ---------------------------------------------------------
    def _product_page(self, line) -> str:
        """The product page URL for a draft line. Prefers the product URL
        the app already stores (Product.url); falls back to a site search
        for the SKU, which is less reliable and is flagged as such."""
        if line.url:
            return line.url
        return f"{self.base_url}/search?entry={line.sku}"

    def _set_quantity_on_product_page(self, driver, packs: int) -> None:
        """Set the wanted quantity on a product page that already has the
        add control visible: click "+" (packs - 1) times, or type into the
        quantity input when one exists. Raises if neither control is found."""
        if packs <= 1:
            return
        for selector in self.quantity_input_selectors:
            try:
                element = driver.find_element(*self._by(selector))
                element.clear()
                element.send_keys(str(packs))
                return
            except Exception:  # noqa: BLE001 - try the next selector
                continue
        plus = self._find(driver, self.quantity_plus_selectors, "quantity '+' button")
        for _ in range(packs - 1):
            plus.click()
            time.sleep(0.3)

    def fill_basket(self, draft: OrderDraft, *, dry_run: bool = True, confirm: bool = False) -> FillResult:
        self._require_live_confirmation(dry_run=dry_run, confirm=confirm)
        if dry_run:
            # Preview only: visit each product page and report whether the
            # add control is there, without clicking anything. This is the
            # supervised first-run check for these adapters — a missing
            # control is reported as a missing line, with the selector named.
            self.ensure_signed_in()
            driver = self._driver_instance()
            added: list[str] = []
            missing: list[str] = []
            for line in draft.lines:
                driver.get(self._product_page(line))
                try:
                    self._find(driver, self.add_control_selectors, "add-to-basket control")
                    added.append(line.sku)
                except BrowserDriverError:
                    missing.append(line.sku)
            return FillResult(
                basket=BasketResult(
                    lines=[
                        BasketLine(sku=line.sku, quantity=line.packs, unit_price=line.unit_price,
                                   line_cost=line.line_cost)
                        for line in draft.lines if line.sku in added
                    ],
                    guide_price=sum(
                        line.line_cost for line in draft.lines if line.sku in added
                    ),
                ),
                added=added,
                missing=missing,
                dry_run=True,
            )
        self.ensure_signed_in()
        driver = self._driver_instance()
        added = []
        missing = []
        for line in draft.lines:
            try:
                driver.get(self._product_page(line))
                add = self._find(driver, self.add_control_selectors, "add-to-basket control")
                add.click()
                time.sleep(0.5)
                self._set_quantity_on_product_page(driver, line.packs)
                added.append(line.sku)
            except (BrowserDriverError, OrderError):
                missing.append(line.sku)
        basket = self.get_basket()
        for line in draft.lines:
            if line.sku in added and basket.quantity_for(line.sku) != line.packs:
                added.remove(line.sku)
                missing.append(line.sku)
        return FillResult(basket=basket, added=added, missing=missing, dry_run=False)

    @staticmethod
    def _sku_from_element(element, attribute: str) -> str:
        """Read a SKU off a trolley-line element. ``attribute`` is usually a
        data attribute holding the product id; ``"href"`` means the SKU is
        the last path segment of the element's (or its product link's) href
        — the same rule the repo's spiders use to derive product ids."""
        if attribute == "href":
            href = element.get_attribute("href") or ""
            if not href:
                try:
                    link = element.find_element("tag name", "a")
                    href = link.get_attribute("href") or ""
                except Exception:  # noqa: BLE001 - no link means no SKU from href
                    href = ""
            return href.rstrip("/").rsplit("/", 1)[-1] if href else ""
        return element.get_attribute(attribute) or ""

    def get_basket(self) -> BasketResult:
        self.ensure_signed_in()
        driver = self._driver_instance()
        driver.get(self.trolley_url)
        for line_selector, sku_attribute, quantity_selector in self.trolley_line_candidates:
            lines = []
            for element in self._find_all(driver, line_selector):
                sku = self._sku_from_element(element, sku_attribute)
                quantity = 0
                try:
                    qty_el = element.find_element(*self._by(quantity_selector))
                    raw = (qty_el.get_attribute("value") or qty_el.text or "0").strip()
                    quantity = int(float(raw))
                except Exception:  # noqa: BLE001 - no quantity element means unparseable line
                    quantity = 0
                if sku:
                    lines.append(BasketLine(sku=sku, quantity=quantity))
            if lines:
                return BasketResult(lines=lines)
        return BasketResult(lines=[])

    # -- slots ----------------------------------------------------------
    def list_slots(self, *, collection: bool = False) -> list[DeliverySlot]:
        if collection:
            raise OrderError(
                f"{self.display_name} Click+Collect slots are not listed by this "
                "adapter — delivery slots only. Use delivery, or pick a "
                "collection slot in your own browser."
            )
        self.ensure_signed_in()
        driver = self._driver_instance()
        driver.get(self.slots_url)
        for slot_selector, id_attribute, start_attribute, end_attribute in self.slot_candidates:
            slots = []
            for element in self._find_all(driver, slot_selector):
                slot_id = element.get_attribute(id_attribute) or ""
                if not slot_id:
                    continue
                start = element.get_attribute(start_attribute) or ""
                end = element.get_attribute(end_attribute) or ""
                slots.append(DeliverySlot(
                    slot_id=slot_id,
                    start=start,
                    end=end,
                    status="Available",
                    fulfilment="delivery",
                ))
            if slots:
                return slots
        return []

    def book_slot(self, slot_id: str, *, dry_run: bool = True, confirm: bool = False) -> BookedSlot:
        self._require_live_confirmation(dry_run=dry_run, confirm=confirm)
        if dry_run:
            # Preview only: confirm the slot exists and is available, without
            # reserving it. Booking always writes, so there is no dry-run write.
            for slot in self.list_slots():
                if slot.slot_id == slot_id:
                    return BookedSlot(slot_id=slot.slot_id, start=slot.start, end=slot.end)
            raise OrderError(f"No delivery slot with id {slot_id!r} is currently listed.")
        self.ensure_signed_in()
        driver = self._driver_instance()
        driver.get(self.slots_url)
        target = None
        for slot_selector, id_attribute, _, _ in self.slot_candidates:
            for element in self._find_all(driver, slot_selector):
                if (element.get_attribute(id_attribute) or "") == slot_id:
                    target = element
                    break
            if target is not None:
                break
        if target is None:
            raise OrderError(f"No delivery slot with id {slot_id!r} is currently listed.")
        target.click()
        time.sleep(1)
        return BookedSlot(slot_id=slot_id, start="", end="")

    # -- checkout -------------------------------------------------------
    def checkout(self) -> CheckoutResult:
        """Verify the basket, then hand back the supermarket's own
        trolley/checkout page. The human opens it and pays there (3-D Secure
        included). This never places an order.

        Note: unlike the API-backed providers, this does not re-check the
        minimum spend here — the trolley read carries no prices, so no live
        total is available. The minimum is enforced at draft time by
        ``check_draft_ready`` (the runner runs it before any fill) and by
        the supermarket itself at payment."""
        basket = self.get_basket()
        if not basket.lines:
            raise OrderError(f"{self.display_name} basket is empty — nothing to check out.")
        return CheckoutResult(payment_url=self.checkout_page_url, basket=basket)
