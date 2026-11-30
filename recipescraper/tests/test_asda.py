"""Tests for the Asda provider (asdabot).

Everything here runs against a stub ``asdabot.api`` module injected into
``sys.modules`` — no test ever touches a live Asda account, a real basket,
or the network. The stub mirrors the real 1.0.2 API surface verified
against the installed package: ``get_basket()`` (SFCC dict), ``add_to_basket``,
``remove_from_basket`` (all-or-nothing), ``get_delivery_slots()``,
``book_slot()``, ``get_delivery_address()`` and ``AuthError``.
"""

import pytest

from mealplanner.grocery_order import (
    OrderDraft,
    OrderError,
    ProviderNotAvailableError,
    get_provider,
)
from mealplanner.providers.asda import ASDA_ORDER_SUMMARY_URL, AsdaProvider


class _StubApi:
    """Minimal stand-in for asdabot.api."""

    def __init__(self, *, basket=None, slots=None, raise_auth=False):
        self.basket = basket or {}  # sku -> {"name": str, "qty": int, "price": float}
        self.slots = slots if slots is not None else [
            {"slot_id": "slot-1", "start_time": "09:00", "end_time": "10:00",
             "final_price": 2.5, "available": True},
            {"slot_id": "slot-2", "start_time": "18:00", "end_time": "19:00",
             "final_price": 4.0, "available": True},
        ]
        self.booked_slot = None
        self.raise_auth = raise_auth
        self.calls = []

    def _guard(self):
        if self.raise_auth:
            from asdabot.api import AuthError

            raise AuthError("Session expired")

    def get_basket(self):
        self._guard()
        items = [
            {"productId": sku, "itemId": f"item-{sku}", "productName": v["name"],
             "quantity": v["qty"], "price": v["price"]}
            for sku, v in self.basket.items()
        ]
        subtotal = sum(v["qty"] * v["price"] for v in self.basket.values())
        return {"productItems": items, "productSubTotal": round(subtotal, 2),
                "shippingTotal": 2.5, "orderTotal": round(subtotal + 2.5, 2),
                "c_asdaBookedSlotDetail": self.booked_slot or ""}

    def add_to_basket(self, items):
        self._guard()
        self.calls.append(("add_to_basket", items))
        for item in items:
            sku = item["productId"]
            cur = self.basket.get(sku, {"name": f"Product {sku}", "qty": 0, "price": 1.50})
            cur["qty"] += item["quantity"]
            self.basket[sku] = cur
        return {"status": "OK"}

    def remove_from_basket(self, item_id):
        # The real API takes a single item id string (not a list).
        self._guard()
        self.calls.append(("remove_from_basket", item_id))
        sku = item_id.removeprefix("item-")
        self.basket.pop(sku, None)
        return {"status": "OK"}

    def get_delivery_slots(self, address=None, start=None, end=None):
        self._guard()
        return {"c_deliverySlotsData": {"slot_days": [
            {"slot_date": "2026-12-02", "slots": self.slots},
        ]}}

    def book_slot(self, slot_id, address=None):
        self._guard()
        if slot_id not in {s["slot_id"] for s in self.slots}:
            raise ValueError(f"slot {slot_id!r} not found")
        self.booked_slot = slot_id
        return {"status": "OK", "slot_id": slot_id}


class _StubConfig:
    """Minimal stand-in for asdabot.config — the saved delivery address."""

    def __init__(self, address=None):
        # The provider requires address1; an empty dict means "no address".
        self.address = address if address is not None else {"address1": "1 Hazelwood Drive, St Albans"}

    def load_account(self):
        return {"address": self.address}


def _draft(lines=None):
    return OrderDraft.from_dict({
        "supermarket_slug": "asda", "supermarket_name": "Asda",
        "lines": lines or [
            {"ingredient_name": "milk", "product_name": "Milk", "sku": "111", "packs": 2,
             "unit_price": 1.50, "line_cost": 3.00, "url": "", "aisle": "Fresh"},
            {"ingredient_name": "bread", "product_name": "Bread", "sku": "222", "packs": 1,
             "unit_price": 1.20, "line_cost": 1.20, "url": "", "aisle": "Bakery"},
        ],
    })


@pytest.fixture
def config():
    return _StubConfig()


@pytest.fixture
def api(monkeypatch):
    stub = _StubApi()
    # The provider imports asdabot.api lazily; make its AuthError importable
    # by registering both the package and the module in sys.modules.
    import sys
    import types

    class AuthError(Exception):
        pass

    package = types.ModuleType("asdabot")
    package.__path__ = []
    module = types.ModuleType("asdabot.api")
    module.AuthError = AuthError
    monkeypatch.setitem(sys.modules, "asdabot", package)
    monkeypatch.setitem(sys.modules, "asdabot.api", module)
    return stub


def _provider(api, config=None):
    return AsdaProvider(api=api, config=config or _StubConfig())


def test_get_provider_asda():
    assert isinstance(get_provider("asda"), AsdaProvider)


def test_fill_dry_run_returns_preview_without_touching_basket(api):
    provider = _provider(api)
    result = provider.fill_basket(_draft(), dry_run=True)
    assert result.dry_run
    assert sorted(result.added) == ["111", "222"]
    assert api.basket == {}


def test_live_fill_requires_confirmation(api):
    provider = _provider(api)
    with pytest.raises(OrderError, match="without an explicit per-order confirmation"):
        provider.fill_basket(_draft(), dry_run=False, confirm=False)


def test_live_fill_adds_lines_and_verifies(api):
    provider = _provider(api)
    result = provider.fill_basket(_draft(), dry_run=False, confirm=True)
    assert not result.dry_run
    assert result.missing == []
    assert result.basket.quantity_for("111") == 2
    assert result.basket.quantity_for("222") == 1
    # Guide price is the SFCC order total, which includes the £2.50
    # shipping: 2 × £1.50 + 1 × £1.50 + £2.50 = £7.00. (The stub prices
    # every product at £1.50, so the subtotal is £4.50, not the draft's
    # £4.20.)
    assert result.basket.total == 7.00


def test_live_fill_is_idempotent_and_corrects_quantities(api):
    provider = _provider(api)
    provider.fill_basket(_draft(), dry_run=False, confirm=True)
    # 111 down to 1 (remove + re-add), 222 up to 3 (delta add of 2).
    draft = _draft(lines=[
        {"ingredient_name": "milk", "product_name": "Milk", "sku": "111", "packs": 1,
         "unit_price": 1.50, "line_cost": 1.50, "url": "", "aisle": "Fresh"},
        {"ingredient_name": "bread", "product_name": "Bread", "sku": "222", "packs": 3,
         "unit_price": 1.20, "line_cost": 3.60, "url": "", "aisle": "Bakery"},
    ])
    result = provider.fill_basket(draft, dry_run=False, confirm=True)
    assert result.missing == []
    assert result.basket.quantity_for("111") == 1
    assert result.basket.quantity_for("222") == 3
    # Re-running the same fill changes nothing.
    again = provider.fill_basket(draft, dry_run=False, confirm=True)
    assert again.basket.quantity_for("111") == 1
    assert again.basket.quantity_for("222") == 3


def test_fill_surplus_line_is_left_alone(api):
    # A line already in the basket that is not in the draft is never removed.
    provider = _provider(api)
    api.basket["999"] = {"name": "Sweets", "qty": 1, "price": 2.00}
    provider.fill_basket(_draft(), dry_run=False, confirm=True)
    assert provider.get_basket().quantity_for("999") == 1


def test_list_slots(api):
    provider = _provider(api)
    slots = provider.list_slots()
    assert [s.slot_id for s in slots] == ["slot-1", "slot-2"]
    assert slots[0].start == "2026-12-02T09:00"
    assert slots[0].end == "2026-12-02T10:00"
    assert slots[0].charge == 2.5


def test_collection_slots_raise(api):
    provider = _provider(api)
    with pytest.raises(OrderError, match="Click\\+Collect"):
        provider.list_slots(collection=True)


def test_list_slots_without_address_is_provider_not_available(api):
    provider = _provider(api, config=_StubConfig(address={}))
    with pytest.raises(ProviderNotAvailableError, match="delivery address"):
        provider.list_slots()


def test_book_slot_dry_run_previews_without_booking(api):
    provider = _provider(api)
    booked = provider.book_slot("slot-1", dry_run=True)
    assert booked.slot_id == "slot-1"
    assert api.booked_slot is None


def test_book_slot_unknown_id_raises(api):
    provider = _provider(api)
    with pytest.raises(OrderError, match="No delivery slot"):
        provider.book_slot("nope", dry_run=True)


def test_book_slot_live_requires_confirmation(api):
    provider = _provider(api)
    with pytest.raises(OrderError, match="without an explicit per-order confirmation"):
        provider.book_slot("slot-1", dry_run=False, confirm=False)


def test_book_slot_live_books(api):
    provider = _provider(api)
    booked = provider.book_slot("slot-2", dry_run=False, confirm=True)
    assert booked.slot_id == "slot-2"
    assert api.booked_slot == "slot-2"


def test_checkout_returns_order_summary_url(api):
    provider = _provider(api)
    provider.fill_basket(_draft(), dry_run=False, confirm=True)
    provider.book_slot("slot-1", dry_run=False, confirm=True)
    checkout = provider.checkout()
    assert checkout.payment_url == ASDA_ORDER_SUMMARY_URL
    assert checkout.basket.total == 7.00  # subtotal £4.50 + £2.50 shipping


def test_checkout_empty_basket_raises(api):
    provider = _provider(api)
    with pytest.raises(OrderError, match="basket is empty"):
        provider.checkout()


def test_checkout_without_booked_slot_raises(api):
    provider = _provider(api)
    provider.fill_basket(_draft(), dry_run=False, confirm=True)
    with pytest.raises(OrderError, match="No delivery slot booked"):
        provider.checkout()


def test_checkout_succeeds_on_a_small_basket(api):
    # Asda has no minimum order (MINIMUM_SPEND_GBP["asda"] == 0.0); the only
    # small-basket consequence is a £4 delivery charge under £40, which
    # shows in the SFCC order total. A £4.50 basket must still check out.
    provider = _provider(api)
    provider.fill_basket(_draft(), dry_run=False, confirm=True)
    provider.book_slot("slot-1", dry_run=False, confirm=True)
    checkout = provider.checkout()
    assert checkout.payment_url == ASDA_ORDER_SUMMARY_URL
    # The SFCC order total includes the £2.50 shipping in the stub.
    assert checkout.basket.total == 7.00


def test_auth_error_is_provider_not_available(api):
    provider = _provider(api)
    api.raise_auth = True
    with pytest.raises(ProviderNotAvailableError, match="sign in again"):
        provider.get_basket()


def test_asdabot_not_installed_is_provider_not_available(monkeypatch):
    import importlib

    real_import = importlib.import_module

    def _broken(name, *args, **kwargs):
        if name.startswith("asdabot"):
            raise ImportError("No module named 'asdabot'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(importlib, "import_module", _broken)
    provider = AsdaProvider()
    with pytest.raises(ProviderNotAvailableError, match="asdabot is not installed"):
        provider.get_basket()
