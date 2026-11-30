"""Tests for mealplanner.grocery_order and the Tesco provider.

Everything here runs against an in-memory SQLite DB (the shared conftest
fixtures) and stubbed subprocess calls — no test ever touches a live
supermarket account, a real basket, or the network.

The Tesco provider is exercised through a stub "bridge" script: the provider
invokes ``[node, bridge, ...]`` where ``node`` is injectable, so the tests
pass the Python interpreter and a small Python stub that speaks the same
JSON protocol as ``tesco_bridge.mjs`` (one JSON object on stdout, ``ok`` flag).
The real bridge's own failure paths (no session, unknown command) are covered
separately against the actual ``tesco_bridge.mjs`` with Node — still with no
account, so every call must fail cleanly with a sign-in instruction.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from mealplanner.grocery_order import (
    OrderDraft,
    OrderError,
    ProviderNotAvailableError,
    SubstitutionPolicy,
    build_order_draft,
    check_draft_ready,
    export_draft_csv,
    export_draft_text,
    get_provider,
)
from mealplanner.models import Product
from mealplanner.planner import ShoppingLineItem, WeeklyPlan
from mealplanner.providers.tesco import TescoProvider

BRIDGE_PATH = Path(__file__).resolve().parent.parent / "mealplanner" / "providers" / "tesco_bridge.mjs"

STUB_BRIDGE = '''\
"""Stub for tesco_bridge.mjs: same JSON protocol, state kept in a file."""
import json, os, sys

state_path = os.environ["STUB_BRIDGE_STATE"]
try:
    with open(state_path) as f:
        state = json.load(f)
except (FileNotFoundError, json.JSONDecodeError):
    state = {"basket": {}, "slots": [
        {"id": "slot-1", "start": "2026-12-01T10:00:00", "end": "2026-12-01T11:00:00",
         "status": "Available", "charge": 2.0},
        {"id": "slot-2", "start": "2026-12-01T18:00:00", "end": "2026-12-01T19:00:00",
         "status": "Available", "charge": 4.5},
    ]}

def save():
    with open(state_path, "w") as f:
        json.dump(state, f)

def basket_json():
    return {"guidePrice": sum(v["cost"] for v in state["basket"].values()),
            "items": [{"sku": sku, "quantity": v["quantity"], "cost": v["cost"], "available": True}
                      for sku, v in state["basket"].items()]}

cmd = sys.argv[1]
if cmd == "basket-get":
    print(json.dumps({"ok": True, "basket": basket_json()}))
elif cmd == "basket-set":
    sku, qty = sys.argv[2], int(sys.argv[3])
    if qty == 0:
        state["basket"].pop(sku, None)
    else:
        state["basket"][sku] = {"quantity": qty, "cost": qty * 1.50}
    save()
    print(json.dumps({"ok": True, "basket": basket_json()}))
elif cmd == "slots-list":
    print(json.dumps({"ok": True, "slots": state["slots"], "collection": False}))
elif cmd == "slots-book":
    slot = next((s for s in state["slots"] if s["id"] == sys.argv[2]), None)
    if slot is None:
        print(json.dumps({"ok": False, "error": "slot not found"})); sys.exit(1)
    print(json.dumps({"ok": True, "slot": {**slot, "reservationExpiry": "2026-12-01T09:00:00"}}))
elif cmd == "checkout":
    print(json.dumps({"ok": True, "paymentUrl": "https://www.tesco.com/checkout/pay/abc123",
                      "basket": basket_json()}))
else:
    print(json.dumps({"ok": False, "error": f"unknown command: {cmd}"})); sys.exit(1)
'''


@pytest.fixture
def stub_provider(tmp_path, monkeypatch):
    """A TescoProvider wired to the stub bridge, with per-test basket state."""
    state_file = tmp_path / "basket-state.json"
    monkeypatch.setenv("STUB_BRIDGE_STATE", str(state_file))
    stub = tmp_path / "stub_bridge.py"
    stub.write_text(STUB_BRIDGE)
    provider = TescoProvider(node=sys.executable, bridge_path=stub)
    return provider


def _plan(supermarket="tesco", lines=None, unmatched=None):
    return WeeklyPlan(
        supermarket=supermarket,
        meals=[],
        shopping_list=lines or [],
        unmatched_ingredients=unmatched or [],
        unmatched_ingredient_substitutes={},
        unmatched_ingredient_ids=[],
        total_cost=0.0,
        total_calories=0.0,
        target_calories=0.0,
        ingredient_coverage=1.0,
        leftover_mass_g=0.0,
        leftover_volume_ml=0.0,
        leftover_count=0,
        items_with_unknown_waste=[],
        budget_target=None,
    )


def _line(product_id, packs=2, price=1.50, name="Test product", store_cupboard=False):
    return ShoppingLineItem(
        ingredient_name="test ingredient",
        product_name=name,
        packs=packs,
        unit_price=price,
        line_cost=round(packs * price, 2),
        leftover=0.0,
        aisle="Fresh",
        is_store_cupboard=store_cupboard,
        ingredient_id=1,
        product_id=product_id,
    )


# ---------------------------------------------------------------------------
# build_order_draft
# ---------------------------------------------------------------------------


def test_draft_maps_lines_to_skus(session, supermarket, make_product):
    product = make_product(supermarket, name="Semi Skimmed Milk 2L", price=1.50, external_id="123456789")
    plan = _plan(lines=[_line(product.id, packs=2)])
    draft = build_order_draft(plan, session)
    assert len(draft.lines) == 1
    assert draft.lines[0].sku == "123456789"
    assert draft.lines[0].packs == 2
    assert draft.lines[0].line_cost == 3.00
    assert draft.subtotal == 3.00
    assert draft.supermarket_slug == "tesco"
    assert draft.substitution_policy is SubstitutionPolicy.ASK
    assert draft.skipped == []


def test_draft_excludes_store_cupboard_by_default(session, supermarket, make_product):
    staple = make_product(supermarket, name="Rapeseed Oil 1L", price=3.00, external_id="111")
    fresh = make_product(supermarket, name="Chicken Breast 600g", price=4.00, external_id="222")
    plan = _plan(lines=[
        _line(staple.id, packs=1, price=3.00, name="Rapeseed Oil 1L", store_cupboard=True),
        _line(fresh.id, packs=1, price=4.00, name="Chicken Breast 600g"),
    ])
    draft = build_order_draft(plan, session)
    assert [line.sku for line in draft.lines] == ["222"]
    assert len(draft.skipped) == 1
    assert "store-cupboard" in draft.skipped[0].reason
    # Opt in: staples are ordered too.
    draft2 = build_order_draft(plan, session, include_store_cupboard=True)
    assert [line.sku for line in draft2.lines] == ["111", "222"]
    assert draft2.skipped == []


def test_draft_skips_lines_without_a_sku(session, supermarket, make_product):
    # The make_product fixture coerces a falsy external_id to a counter, so
    # build the no-SKU product directly to test that path honestly.
    from mealplanner.models import PriceObservation

    no_sku = Product(
        supermarket_id=supermarket.id, external_id="", name="Mystery Item",
        url="https://example.com/products/nosku",
    )
    session.add(no_sku)
    session.flush()
    no_sku.price_observations.append(PriceObservation(price=1.00))
    session.flush()
    good = make_product(supermarket, name="Butter 250g", price=2.00, external_id="333")
    plan = _plan(lines=[
        _line(no_sku.id, packs=1, price=1.00, name="Mystery Item"),
        _line(good.id, packs=1, price=2.00, name="Butter 250g"),
        _line(999999, packs=1, price=9.99, name="Ghost product"),
    ])
    draft = build_order_draft(plan, session)
    assert [line.sku for line in draft.lines] == ["333"]
    reasons = [s.reason for s in draft.skipped]
    assert any("no supermarket SKU" in r for r in reasons)
    assert any("no product found" in r for r in reasons)


def test_draft_json_round_trip(session, supermarket, make_product):
    product = make_product(supermarket, external_id="555")
    draft = build_order_draft(_plan(lines=[_line(product.id)]), session, budget_limit=60.0)
    restored = OrderDraft.from_dict(draft.to_dict())
    assert restored.supermarket_slug == "tesco"
    assert restored.lines[0].sku == "555"
    assert restored.budget_limit == 60.0
    assert restored.subtotal == draft.subtotal


# ---------------------------------------------------------------------------
# check_draft_ready / minimum spend / budget guardrail
# ---------------------------------------------------------------------------


def test_draft_minimum_spend(session, supermarket, make_product):
    product = make_product(supermarket, external_id="777")
    draft = build_order_draft(_plan(lines=[_line(product.id, packs=1, price=1.50)]), session)
    assert draft.minimum_spend == 50.0  # Tesco delivery minimum
    assert not draft.meets_minimum
    assert draft.amount_below_minimum == 48.50
    problems = check_draft_ready(draft)
    assert any("under" in p and "minimum" in p for p in problems)


def test_draft_budget_guardrail(session, supermarket, make_product):
    product = make_product(supermarket, external_id="888")
    draft = build_order_draft(
        _plan(lines=[_line(product.id, packs=10, price=5.00)]), session, budget_limit=40.0
    )
    assert draft.subtotal == 50.00
    assert draft.over_budget
    assert any("budget" in p for p in check_draft_ready(draft))


def test_empty_draft_is_blocked(session):
    draft = build_order_draft(_plan(lines=[]), session)
    assert check_draft_ready(draft) == [
        "The order is empty — nothing to buy (everything was skipped or unmatched)."
    ]


# ---------------------------------------------------------------------------
# Basket export
# ---------------------------------------------------------------------------


def test_export_csv_and_text(session, supermarket, make_product):
    product = make_product(supermarket, name="Milk", price=1.50, external_id="123")
    draft = build_order_draft(_plan(lines=[_line(product.id, packs=2, name="Milk")]), session)
    csv_text = export_draft_csv(draft)
    assert "Milk" in csv_text and "123" in csv_text and "3.00" in csv_text
    assert product.url in csv_text
    text = export_draft_text(draft)
    assert "Tesco shopping list" in text
    assert "2 x Milk" in text
    assert "£3.00" in text


# ---------------------------------------------------------------------------
# get_provider
# ---------------------------------------------------------------------------


def test_get_provider_tesco():
    assert isinstance(get_provider("tesco"), TescoProvider)


def test_get_provider_all_six_supermarkets():
    from mealplanner.providers.asda import AsdaProvider
    from mealplanner.providers.morrisons import MorrisonsProvider
    from mealplanner.providers.open_supermarkets import OcadoProvider, SainsburysProvider
    from mealplanner.providers.waitrose import WaitroseProvider

    assert isinstance(get_provider("sainsburys"), SainsburysProvider)
    assert isinstance(get_provider("ocado"), OcadoProvider)
    assert isinstance(get_provider("asda"), AsdaProvider)
    assert isinstance(get_provider("morrisons"), MorrisonsProvider)
    assert isinstance(get_provider("waitrose"), WaitroseProvider)


def test_get_provider_export_only_supermarket():
    with pytest.raises(OrderError, match="no online ordering"):
        get_provider("aldi")


def test_get_provider_unknown_supermarket():
    with pytest.raises(OrderError, match="Unknown supermarket"):
        get_provider("not-a-shop")


# ---------------------------------------------------------------------------
# TescoProvider — dry-run and safety rails (no subprocess at all)
# ---------------------------------------------------------------------------


def test_tesco_fill_dry_run_returns_preview_without_touching_basket(stub_provider):
    draft = OrderDraft.from_dict({
        "supermarket_slug": "tesco", "supermarket_name": "Tesco",
        "lines": [{"ingredient_name": "milk", "product_name": "Milk", "sku": "111", "packs": 2,
                   "unit_price": 1.50, "line_cost": 3.00, "url": "", "aisle": "Fresh"}],
    })
    result = stub_provider.fill_basket(draft, dry_run=True)
    assert result.dry_run
    assert result.added == ["111"]
    assert result.basket.total == 3.00


def test_tesco_live_fill_requires_confirmation(stub_provider):
    draft = OrderDraft.from_dict({
        "supermarket_slug": "tesco", "supermarket_name": "Tesco",
        "lines": [{"ingredient_name": "milk", "product_name": "Milk", "sku": "111", "packs": 1,
                   "unit_price": 1.50, "line_cost": 1.50, "url": "", "aisle": "Fresh"}],
    })
    with pytest.raises(OrderError, match="without an explicit per-order confirmation"):
        stub_provider.fill_basket(draft, dry_run=False, confirm=False)


# ---------------------------------------------------------------------------
# TescoProvider — live paths through the stub bridge
# ---------------------------------------------------------------------------


def test_tesco_fill_sets_quantities_and_verifies(stub_provider):
    draft = OrderDraft.from_dict({
        "supermarket_slug": "tesco", "supermarket_name": "Tesco",
        "lines": [
            {"ingredient_name": "milk", "product_name": "Milk", "sku": "111", "packs": 2,
             "unit_price": 1.50, "line_cost": 3.00, "url": "", "aisle": "Fresh"},
            {"ingredient_name": "bread", "product_name": "Bread", "sku": "222", "packs": 1,
             "unit_price": 1.20, "line_cost": 1.20, "url": "", "aisle": "Bakery"},
        ],
    })
    result = stub_provider.fill_basket(draft, dry_run=False, confirm=True)
    assert not result.dry_run
    assert sorted(result.added) == ["111", "222"]
    assert result.missing == []
    assert result.basket.quantity_for("111") == 2
    assert result.basket.quantity_for("222") == 1
    # Re-running the fill is idempotent (set, not add): quantities stay the same.
    again = stub_provider.fill_basket(draft, dry_run=False, confirm=True)
    assert again.basket.quantity_for("111") == 2


def test_tesco_slots_and_checkout(stub_provider):
    slots = stub_provider.list_slots()
    assert [slot.slot_id for slot in slots] == ["slot-1", "slot-2"]
    assert slots[0].charge == 2.0
    booked = stub_provider.book_slot("slot-1", dry_run=False, confirm=True)
    assert booked.slot_id == "slot-1"
    assert booked.reservation_expiry == "2026-12-01T09:00:00"
    checkout = stub_provider.checkout()
    assert checkout.payment_url == "https://www.tesco.com/checkout/pay/abc123"
    assert checkout.basket.total == 0.0  # fresh stub basket is empty here


def test_tesco_slot_booking_requires_confirmation(stub_provider):
    with pytest.raises(OrderError, match="without an explicit per-order confirmation"):
        stub_provider.book_slot("slot-1", dry_run=False, confirm=False)


def test_tesco_bridge_error_surfaces_as_order_error(tmp_path, monkeypatch):
    bad = tmp_path / "bad_bridge.py"
    bad.write_text("import json, sys; print(json.dumps({'ok': False, 'error': 'boom'})); sys.exit(1)\n")
    provider = TescoProvider(node=sys.executable, bridge_path=bad)
    with pytest.raises(OrderError, match="boom"):
        provider.get_basket()


def test_tesco_session_error_is_provider_not_available(tmp_path):
    expired = tmp_path / "expired_bridge.py"
    expired.write_text(
        "import json, sys; print(json.dumps({'ok': False, 'error': 'Tesco session expired — run npx basketeer login'})); sys.exit(1)\n",
        encoding="utf-8",
    )
    provider = TescoProvider(node=sys.executable, bridge_path=expired)
    with pytest.raises(ProviderNotAvailableError, match="basketeer login"):
        provider.get_basket()


def test_tesco_missing_node_is_provider_not_available(tmp_path):
    stub = tmp_path / "stub.py"
    stub.write_text("pass\n")
    provider = TescoProvider(node="/nonexistent/node", bridge_path=stub)
    with pytest.raises(ProviderNotAvailableError, match="Node.js not found"):
        provider.get_basket()


def test_tesco_missing_bridge_script(tmp_path):
    provider = TescoProvider(node=sys.executable, bridge_path=tmp_path / "nope.mjs")
    with pytest.raises(ProviderNotAvailableError, match="bridge script not found"):
        provider.get_basket()


# ---------------------------------------------------------------------------
# Real bridge script — failure paths only (no Tesco account in this VM).
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not BRIDGE_PATH.is_file(), reason="bridge script not present in this checkout")
def test_real_bridge_reports_missing_session_cleanly(monkeypatch):
    """With no ~/.basketeer/session.json, the real bridge must fail with a
    sign-in instruction — never a traceback, never a hang."""
    monkeypatch.delenv("BASKETEER_DIR", raising=False)
    home = Path.home() / ".basketeer" / "session.json"
    if home.is_file():
        pytest.skip("a real Tesco session exists on this machine; skipping the no-session check")
    proc = subprocess.run(
        ["node", str(BRIDGE_PATH), "basket-get"],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode != 0
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    assert payload["ok"] is False
    assert "basketeer login" in payload["error"]


@pytest.mark.skipif(not BRIDGE_PATH.is_file(), reason="bridge script not present in this checkout")
def test_real_bridge_rejects_unknown_command():
    proc = subprocess.run(
        ["node", str(BRIDGE_PATH), "nonsense-command"],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode != 0
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    assert payload["ok"] is False
