"""Tests for the Morrisons and Waitrose bespoke browser adapters.

Everything here runs against a fake Selenium driver — a dict of pages
mapping (by, selector) to elements — so no test ever opens a real browser,
touches a live account, or needs the network. The adapters' selectors are
first-pass and unverified against live signed-in accounts (see the module
docstrings); these tests prove the *flow* — dry-run reporting, live-fill
confirmation, trolley verification, slot booking, checkout handoff — and
that each selector list is consulted in order.
"""

import pytest
from selenium.common.exceptions import NoSuchElementException

from mealplanner.grocery_order import (
    OrderDraft,
    OrderError,
    ProviderNotAvailableError,
    get_provider,
)
from mealplanner.providers.browser_base import BrowserProvider
from mealplanner.providers.morrisons import MorrisonsProvider
from mealplanner.providers.waitrose import WaitroseProvider


class FakeElement:
    def __init__(self, *, text="", attributes=None, children=None):
        self.text = text
        self._attributes = attributes or {}
        self.children = children or {}
        self.clicks = 0
        self.cleared = False
        self.sent_keys = []

    def click(self):
        self.clicks += 1

    def clear(self):
        self.cleared = True

    def send_keys(self, value):
        self.sent_keys.append(value)

    def get_attribute(self, name):
        return self._attributes.get(name)

    def find_element(self, by, value):
        element = self.children.get((by, value))
        if element is None:
            raise NoSuchElementException(f"no child {(by, value)}")
        return element

    def find_elements(self, by, value):
        element = self.children.get((by, value))
        if element is None:
            return []
        return element if isinstance(element, list) else [element]


class FakeDriver:
    """Pages keyed by URL; each page maps (by, selector) -> element(s)."""

    def __init__(self, pages):
        self.pages = pages
        self.current_url = None
        self.visited = []
        self.quit_called = False

    def get(self, url):
        self.current_url = url
        self.visited.append(url)

    def _page(self):
        return self.pages.get(self.current_url, {})

    def find_element(self, by, value):
        element = self._page().get((by, value))
        if element is None:
            raise NoSuchElementException(f"no element {(by, value)} on {self.current_url}")
        if isinstance(element, list):
            return element[0]
        return element

    def find_elements(self, by, value):
        element = self._page().get((by, value))
        if element is None:
            return []
        return element if isinstance(element, list) else [element]

    def execute_script(self, script, element):
        element.click()

    def quit(self):
        self.quit_called = True


def _css(selector):
    return ("css selector", selector)


def _draft(lines=None):
    return OrderDraft.from_dict({
        "supermarket_slug": "morrisons", "supermarket_name": "Morrisons",
        "lines": lines or [
            {"ingredient_name": "milk", "product_name": "Milk", "sku": "111", "packs": 2,
             "unit_price": 1.50, "line_cost": 3.00, "url": "https://groceries.morrisons.com/products/milk/111",
             "aisle": "Fresh"},
            {"ingredient_name": "bread", "product_name": "Bread", "sku": "222", "packs": 1,
             "unit_price": 1.20, "line_cost": 1.20, "url": "https://groceries.morrisons.com/products/bread/222",
             "aisle": "Bakery"},
        ],
    })


def _trolley_page(provider, lines):
    """The trolley page for a provider: it carries the signed-in marker
    (both adapters point sign_in_url at the trolley page — signed out, the
    site redirects to login; signed in, this is the trolley) plus the given
    trolley lines."""
    return {
        _css(provider.signed_in_markers[0]): FakeElement(),
        _css(provider.trolley_line_candidates[0][0]): lines,
    }


def _signed_in_pages(provider):
    """A signed-in world: the trolley page shows the sign-in marker and no
    lines; the slots page shows no slots; each product page shows the first
    add-control selector."""
    pages = {
        provider.trolley_url: _trolley_page(provider, []),
        provider.slots_url: {
            _css(provider.slot_candidates[0][0]): [],
        },
    }
    for line in _draft().lines:
        pages[line.url] = {_css(provider.add_control_selectors[0]): FakeElement()}
    return pages


def _trolley_line_fop(sku, qty):
    """A Morrisons fop trolley line: SKU from the product link href, quantity
    from the quantity control inside the line."""
    qty_el = FakeElement(text=str(qty), attributes={"value": str(qty)})
    link = FakeElement(attributes={"href": f"https://groceries.morrisons.com/products/x/{sku}"})
    return FakeElement(children={
        ("css selector", '[data-test*="quantity"]'): qty_el,
        ("tag name", "a"): link,
    })


def _slot_element(slot_id, start="09:00", end="10:00"):
    return FakeElement(attributes={
        "data-slot-id": slot_id, "data-start": start, "data-end": end,
    })


def _make_provider(cls, pages):
    """A provider wired to a fake driver, with the sign-in wait and the
    element wait shrunk so missing-selector paths fail fast in tests."""
    driver = FakeDriver(pages)
    provider = cls(sign_in_wait_secs=0, driver_factory=lambda: driver)
    provider.wait_secs = 0.05
    provider._fake_driver = driver
    return provider


@pytest.fixture
def provider():
    return _make_provider(MorrisonsProvider, _signed_in_pages(MorrisonsProvider()))


# ---------------------------------------------------------------------------
# Wiring
# ---------------------------------------------------------------------------


def test_get_provider_morrisons_and_waitrose():
    assert isinstance(get_provider("morrisons"), MorrisonsProvider)
    assert isinstance(get_provider("waitrose"), WaitroseProvider)


def test_browser_base_requires_subclass_fields():
    class Empty(BrowserProvider):
        slug = "empty"

    with pytest.raises(TypeError, match="must define"):
        Empty()


# ---------------------------------------------------------------------------
# Dry-run fill
# ---------------------------------------------------------------------------


def test_fill_dry_run_reports_found_controls_without_clicking(provider):
    result = provider.fill_basket(_draft(), dry_run=True)
    assert result.dry_run
    assert sorted(result.added) == ["111", "222"]
    assert result.missing == []
    assert result.basket.total == 4.20
    # Nothing was clicked: the dry run never touches the page controls.
    for page in provider._fake_driver.pages.values():
        for element in page.values():
            if isinstance(element, FakeElement):
                assert element.clicks == 0


def test_fill_dry_run_reports_missing_control(provider):
    # Remove the add control from the bread product page.
    provider._fake_driver.pages[_draft().lines[1].url] = {}
    result = provider.fill_basket(_draft(), dry_run=True)
    assert result.added == ["111"]
    assert result.missing == ["222"]


def test_fill_dry_run_all_missing_reports_both(provider):
    for line in _draft().lines:
        provider._fake_driver.pages[line.url] = {}
    result = provider.fill_basket(_draft(), dry_run=True)
    assert result.added == []
    assert sorted(result.missing) == ["111", "222"]


def test_waitrose_dry_run_reports_missing_control():
    # The same dry-run contract on the other adapter: a product page with
    # no add control is reported as missing, not raised.
    provider = _make_provider(WaitroseProvider, _signed_in_pages(WaitroseProvider()))
    provider._fake_driver.pages[_draft().lines[0].url] = {}
    result = provider.fill_basket(_draft(), dry_run=True)
    assert result.added == ["222"]
    assert result.missing == ["111"]


# ---------------------------------------------------------------------------
# Live fill (requires confirmation; verified by re-reading the trolley)
# ---------------------------------------------------------------------------


def test_live_fill_requires_confirmation(provider):
    with pytest.raises(OrderError, match="without an explicit per-order confirmation"):
        provider.fill_basket(_draft(), dry_run=False, confirm=False)


def test_live_fill_clicks_add_sets_quantity_and_verifies(provider):
    # After the fill, the trolley shows both lines at the wanted quantities.
    provider._fake_driver.pages[provider.trolley_url] = _trolley_page(provider, [
        _trolley_line_fop("111", 2),
        _trolley_line_fop("222", 1),
    ])
    # The product pages need a quantity input for the 2-pack milk line.
    qty_input = FakeElement()
    milk_page = provider._fake_driver.pages[_draft().lines[0].url]
    milk_page[_css(provider.quantity_input_selectors[0])] = qty_input
    result = provider.fill_basket(_draft(), dry_run=False, confirm=True)
    assert not result.dry_run
    assert sorted(result.added) == ["111", "222"]
    assert result.missing == []
    assert result.basket.quantity_for("111") == 2
    assert result.basket.quantity_for("222") == 1
    # The add control was clicked on both product pages, and the quantity
    # input was used for the 2-pack line.
    assert milk_page[_css(provider.add_control_selectors[0])].clicks == 1
    assert qty_input.sent_keys == ["2"]


def test_live_fill_verification_mismatch_reported_as_missing(provider):
    # The trolley still shows the old quantity for milk after the fill.
    # The mismatch is reported as a missing line — the fill does not raise,
    # so the runner can show exactly which line failed and the user can
    # re-run just that line.
    provider._fake_driver.pages[provider.trolley_url] = _trolley_page(provider, [
        _trolley_line_fop("111", 1),
        _trolley_line_fop("222", 1),
    ])
    qty_input = FakeElement()
    provider._fake_driver.pages[_draft().lines[0].url][
        _css(provider.quantity_input_selectors[0])] = qty_input
    result = provider.fill_basket(_draft(), dry_run=False, confirm=True)
    assert result.added == ["222"]
    assert result.missing == ["111"]


# ---------------------------------------------------------------------------
# Basket / slots / checkout
# ---------------------------------------------------------------------------


def test_get_basket_reads_fop_lines(provider):
    provider._fake_driver.pages[provider.trolley_url] = _trolley_page(provider, [
        _trolley_line_fop("111", 2),
        _trolley_line_fop("222", 1),
    ])
    basket = provider.get_basket()
    assert basket.quantity_for("111") == 2
    assert basket.quantity_for("222") == 1


def test_list_slots(provider):
    provider._fake_driver.pages[provider.slots_url] = {
        _css(provider.slot_candidates[0][0]): [
            _slot_element("slot-1", "09:00", "10:00"),
            _slot_element("slot-2", "18:00", "19:00"),
        ],
    }
    slots = provider.list_slots()
    assert [s.slot_id for s in slots] == ["slot-1", "slot-2"]
    assert slots[0].start == "09:00"
    assert slots[0].end == "10:00"


def test_collection_slots_raise(provider):
    with pytest.raises(OrderError, match="Click\\+Collect"):
        provider.list_slots(collection=True)


def test_book_slot_dry_run_previews_without_clicking(provider):
    slot = _slot_element("slot-1")
    provider._fake_driver.pages[provider.slots_url] = {
        _css(provider.slot_candidates[0][0]): [slot],
    }
    booked = provider.book_slot("slot-1", dry_run=True)
    assert booked.slot_id == "slot-1"
    assert slot.clicks == 0


def test_book_slot_live_requires_confirmation(provider):
    with pytest.raises(OrderError, match="without an explicit per-order confirmation"):
        provider.book_slot("slot-1", dry_run=False, confirm=False)


def test_book_slot_live_clicks_the_slot(provider):
    slot = _slot_element("slot-1")
    provider._fake_driver.pages[provider.slots_url] = {
        _css(provider.slot_candidates[0][0]): [slot],
    }
    booked = provider.book_slot("slot-1", dry_run=False, confirm=True)
    assert booked.slot_id == "slot-1"
    assert slot.clicks == 1


def test_book_slot_unknown_id_raises(provider):
    with pytest.raises(OrderError, match="No delivery slot"):
        provider.book_slot("nope", dry_run=True)


def test_checkout_returns_checkout_page_url(provider):
    provider._fake_driver.pages[provider.trolley_url] = _trolley_page(provider, [
        _trolley_line_fop("111", 2),
        _trolley_line_fop("222", 1),
    ])
    checkout = provider.checkout()
    assert checkout.payment_url == provider.checkout_page_url
    assert checkout.basket.quantity_for("111") == 2


def test_checkout_empty_basket_raises(provider):
    with pytest.raises(OrderError, match="basket is empty"):
        provider.checkout()


def test_checkout_does_not_block_on_minimum(provider):
    # The browser trolley read carries no prices, so no live total is
    # available and checkout does not re-check the minimum — that check
    # happens at draft time (check_draft_ready) and at payment. A small
    # basket still hands off to the checkout page.
    provider._fake_driver.pages[provider.trolley_url] = _trolley_page(provider, [
        _trolley_line_fop("111", 2),
    ])
    checkout = provider.checkout()
    assert checkout.payment_url == provider.checkout_page_url


# ---------------------------------------------------------------------------
# Sign-in / driver failures
# ---------------------------------------------------------------------------


def test_not_signed_in_is_provider_not_available(provider):
    provider._fake_driver.pages[provider.sign_in_url] = {}
    with pytest.raises(ProviderNotAvailableError, match="sign in"):
        provider.get_basket()
