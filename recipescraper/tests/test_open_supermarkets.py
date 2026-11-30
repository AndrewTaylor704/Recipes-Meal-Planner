"""Tests for the Sainsbury's and Ocado providers (open-supermarkets CLI).

Everything here runs against a stub ``supermarket`` CLI — a small Python
script that speaks the same command surface as open-supermarkets 3.0.0
(``-p <provider> basket --json``, ``add --batch -``, ``update <item-id>
<qty>``, ``slots --json``, ``book <slot-id>``) with state kept in a file.
No test ever touches a live supermarket account, a real basket, or the
network.

One test also runs the *real* installed CLI's ``providers`` command (no
account needed) when it is available on PATH, to catch the day the CLI's
capability table changes underneath these adapters. It skips when the CLI
is not installed.
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from mealplanner.grocery_order import (
    OrderDraft,
    OrderError,
    ProviderNotAvailableError,
    get_provider,
)
from mealplanner.providers.open_supermarkets import (
    OCADO_CHECKOUT_URL,
    SAINSBURYS_TROLLEY_URL,
    OcadoProvider,
    SainsburysProvider,
)

STUB_CLI = '''\
"""Stub for the open-supermarkets `supermarket` CLI. State in a file."""
import json, os, sys

state_path = os.environ["STUB_OSM_STATE"]
try:
    with open(state_path) as f:
        state = json.load(f)
except (FileNotFoundError, json.JSONDecodeError):
    state = {"basket": {}, "slots": [
        {"slot_id": "slot-1", "start_time": "09:00", "end_time": "10:00",
         "date": "2026-12-02", "price": 2.0, "available": True},
        {"slot_id": "slot-2", "start_time": "18:00", "end_time": "19:00",
         "date": "2026-12-02", "price": 4.5, "available": True},
    ], "booked": None}

def save():
    with open(state_path, "w") as f:
        json.dump(state, f)

def basket_json():
    items = [{"item_id": f"line-{sku}", "product_uid": sku, "name": v["name"],
              "quantity": v["qty"], "unit_price": v["price"],
              "total_price": round(v["qty"] * v["price"], 2)}
             for sku, v in state["basket"].items()]
    return {"items": items, "total_quantity": sum(v["qty"] for v in state["basket"].values()),
            "total_cost": round(sum(v["qty"] * v["price"] for v in state["basket"].values()), 2),
            "provider": sys.argv[2]}

# argv: -p <provider> <command> [args...]
assert sys.argv[1] == "-p"
provider = sys.argv[2]
cmd = sys.argv[3]
rest = sys.argv[4:]

if cmd == "basket" and "--json" in rest:
    print(json.dumps(basket_json()))
elif cmd == "add" and "--batch" in rest:
    raw = sys.stdin.read() if rest[rest.index("--batch") + 1] == "-" else open(rest[rest.index("--batch") + 1]).read()
    results = []
    for entry in json.loads(raw):
        sku, qty = str(entry["id"]), int(entry["qty"])
        state["basket"][sku] = {"name": f"Product {sku}", "qty": qty, "price": 1.50}
        results.append({"id": sku, "ok": True})
    save()
    print(json.dumps({"provider": provider, "added": len(results), "total": len(results), "results": results}))
elif cmd == "add":
    sku, qty = rest[0], 1
    if "-q" in rest:
        qty = int(rest[rest.index("-q") + 1])
    cur = state["basket"].get(sku, {"name": f"Product {sku}", "qty": 0, "price": 1.50})
    cur["qty"] += qty
    state["basket"][sku] = cur
    save()
    print(f"Added to {provider} basket")
elif cmd == "update":
    item_id, qty = rest[0], int(rest[1])
    sku = item_id.removeprefix("line-")
    if sku not in state["basket"]:
        print("item not found", file=sys.stderr); sys.exit(1)
    if qty == 0:
        del state["basket"][sku]
    else:
        state["basket"][sku]["qty"] = qty
    save()
elif cmd == "slots" and "--json" in rest:
    print(json.dumps({"slots": state["slots"]}))
elif cmd == "book":
    slot = next((s for s in state["slots"] if s["slot_id"] == rest[0]), None)
    if slot is None:
        print("slot not found", file=sys.stderr); sys.exit(1)
    state["booked"] = slot["slot_id"]
    save()
    print(f"Slot booked with {provider}")
elif cmd == "status" and "--json" in rest:
    print(json.dumps({"provider": provider, "logged_in": True}))
else:
    print(f"unknown command: {cmd}", file=sys.stderr); sys.exit(1)
'''


@pytest.fixture
def stub_cli(tmp_path, monkeypatch):
    state_file = tmp_path / "osm-state.json"
    monkeypatch.setenv("STUB_OSM_STATE", str(state_file))
    stub = tmp_path / "stub_supermarket.py"
    stub.write_text(STUB_CLI)
    return stub


@pytest.fixture
def sainsburys(stub_cli, tmp_path, monkeypatch):
    # Wrapper so the provider can invoke [wrapper, -p, sainsburys, ...]
    # and the wrapper runs the Python stub with the same argv.
    wrapper = tmp_path / "supermarket"
    wrapper.write_text(
        "#!/bin/sh\n"
        f'exec "{sys.executable}" "{stub_cli}" "$@"\n'
    )
    wrapper.chmod(0o755)
    monkeypatch.setenv("STUB_OSM_STATE", str(tmp_path / "osm-state.json"))
    return SainsburysProvider(cli=str(wrapper))


@pytest.fixture
def ocado(stub_cli, tmp_path, monkeypatch):
    wrapper = tmp_path / "supermarket"
    wrapper.write_text(
        "#!/bin/sh\n"
        f'exec "{sys.executable}" "{stub_cli}" "$@"\n'
    )
    wrapper.chmod(0o755)
    monkeypatch.setenv("STUB_OSM_STATE", str(tmp_path / "osm-state.json"))
    return OcadoProvider(cli=str(wrapper))


def _draft(slug="sainsburys", name="Sainsbury's", lines=None):
    return OrderDraft.from_dict({
        "supermarket_slug": slug, "supermarket_name": name,
        "lines": lines or [
            {"ingredient_name": "milk", "product_name": "Milk", "sku": "111", "packs": 2,
             "unit_price": 1.50, "line_cost": 3.00, "url": "", "aisle": "Fresh"},
            {"ingredient_name": "bread", "product_name": "Bread", "sku": "222", "packs": 1,
             "unit_price": 1.20, "line_cost": 1.20, "url": "", "aisle": "Bakery"},
        ],
    })


# ---------------------------------------------------------------------------
# get_provider wiring
# ---------------------------------------------------------------------------


def test_get_provider_sainsburys_and_ocado():
    assert isinstance(get_provider("sainsburys"), SainsburysProvider)
    assert isinstance(get_provider("ocado"), OcadoProvider)


# ---------------------------------------------------------------------------
# Basket
# ---------------------------------------------------------------------------


def test_fill_dry_run_returns_preview_without_touching_basket(sainsburys):
    result = sainsburys.fill_basket(_draft(), dry_run=True)
    assert result.dry_run
    assert sorted(result.added) == ["111", "222"]
    assert result.basket.total == 4.20
    # The stub basket is still empty — the dry run wrote nothing.
    assert sainsburys.get_basket().lines == []


def test_live_fill_requires_confirmation(sainsburys):
    with pytest.raises(OrderError, match="without an explicit per-order confirmation"):
        sainsburys.fill_basket(_draft(), dry_run=False, confirm=False)


def test_live_fill_adds_new_lines_and_verifies(sainsburys):
    result = sainsburys.fill_basket(_draft(), dry_run=False, confirm=True)
    assert not result.dry_run
    assert sorted(result.added) == ["111", "222"]
    assert result.missing == []
    assert result.basket.quantity_for("111") == 2
    assert result.basket.quantity_for("222") == 1


def test_live_fill_is_idempotent_and_corrects_quantities(sainsburys):
    sainsburys.fill_basket(_draft(), dry_run=False, confirm=True)
    # Change the wanted quantities: 111 down to 1, 222 up to 3.
    draft = _draft(lines=[
        {"ingredient_name": "milk", "product_name": "Milk", "sku": "111", "packs": 1,
         "unit_price": 1.50, "line_cost": 1.50, "url": "", "aisle": "Fresh"},
        {"ingredient_name": "bread", "product_name": "Bread", "sku": "222", "packs": 3,
         "unit_price": 1.20, "line_cost": 3.60, "url": "", "aisle": "Bakery"},
    ])
    result = sainsburys.fill_basket(draft, dry_run=False, confirm=True)
    assert result.missing == []
    assert result.basket.quantity_for("111") == 1
    assert result.basket.quantity_for("222") == 3
    # Re-running the same fill changes nothing (update-to-same-quantity).
    again = sainsburys.fill_basket(draft, dry_run=False, confirm=True)
    assert again.basket.quantity_for("111") == 1
    assert again.basket.quantity_for("222") == 3


def test_ocado_fill_works_the_same_way(ocado):
    result = ocado.fill_basket(_draft(slug="ocado", name="Ocado"), dry_run=False, confirm=True)
    assert sorted(result.added) == ["111", "222"]
    assert result.basket.quantity_for("111") == 2


# ---------------------------------------------------------------------------
# Slots
# ---------------------------------------------------------------------------


def test_list_slots(sainsburys):
    slots = sainsburys.list_slots()
    assert [s.slot_id for s in slots] == ["slot-1", "slot-2"]
    assert slots[0].start == "2026-12-02T09:00:00"
    assert slots[0].end == "2026-12-02T10:00:00"
    assert slots[0].charge == 2.0
    assert slots[0].status == "Available"


def test_collection_slots_raise(sainsburys):
    with pytest.raises(OrderError, match="Click\\+Collect"):
        sainsburys.list_slots(collection=True)


def test_book_slot_dry_run_previews_without_booking(sainsburys):
    booked = sainsburys.book_slot("slot-1", dry_run=True)
    assert booked.slot_id == "slot-1"
    assert booked.start == "2026-12-02T09:00:00"


def test_book_slot_unknown_id_raises(sainsburys):
    with pytest.raises(OrderError, match="No delivery slot"):
        sainsburys.book_slot("nope", dry_run=True)


def test_book_slot_live_requires_confirmation(sainsburys):
    with pytest.raises(OrderError, match="without an explicit per-order confirmation"):
        sainsburys.book_slot("slot-1", dry_run=False, confirm=False)


def test_book_slot_live_books(sainsburys):
    booked = sainsburys.book_slot("slot-2", dry_run=False, confirm=True)
    assert booked.slot_id == "slot-2"


def test_ocado_book_slot_raises_waf_handoff(ocado):
    # Even a dry-run preview must not pretend Ocado slot booking works.
    with pytest.raises(OrderError, match="AWS WAF"):
        ocado.book_slot("slot-1", dry_run=True)
    with pytest.raises(OrderError, match="ocado.com"):
        ocado.book_slot("slot-1", dry_run=False, confirm=True)


def test_ocado_slots_are_readable(ocado):
    assert [s.slot_id for s in ocado.list_slots()] == ["slot-1", "slot-2"]


# ---------------------------------------------------------------------------
# Checkout (handoff — never places an order)
# ---------------------------------------------------------------------------


def test_sainsburys_checkout_returns_trolley_url(sainsburys):
    # Basket must clear the £25 minimum to reach the handoff.
    draft = _draft(lines=[
        {"ingredient_name": "milk", "product_name": "Milk", "sku": "111", "packs": 10,
         "unit_price": 1.50, "line_cost": 15.00, "url": "", "aisle": "Fresh"},
        {"ingredient_name": "bread", "product_name": "Bread", "sku": "222", "packs": 10,
         "unit_price": 1.20, "line_cost": 12.00, "url": "", "aisle": "Bakery"},
    ])
    sainsburys.fill_basket(draft, dry_run=False, confirm=True)
    checkout = sainsburys.checkout()
    assert checkout.payment_url == SAINSBURYS_TROLLEY_URL
    # The stub prices every product at £1.50, so the live basket is
    # 10 × £1.50 + 10 × £1.50 = £30.00, not the draft's £27.00.
    assert checkout.basket.total == 30.00


def test_ocado_checkout_returns_checkout_url(ocado):
    # Basket must clear Ocado's £40 minimum to reach the handoff.
    draft = _draft(slug="ocado", name="Ocado", lines=[
        {"ingredient_name": "milk", "product_name": "Milk", "sku": "111", "packs": 20,
         "unit_price": 1.50, "line_cost": 30.00, "url": "", "aisle": "Fresh"},
        {"ingredient_name": "bread", "product_name": "Bread", "sku": "222", "packs": 10,
         "unit_price": 1.20, "line_cost": 12.00, "url": "", "aisle": "Bakery"},
    ])
    ocado.fill_basket(draft, dry_run=False, confirm=True)
    checkout = ocado.checkout()
    assert checkout.payment_url == OCADO_CHECKOUT_URL


def test_checkout_empty_basket_raises(sainsburys):
    with pytest.raises(OrderError, match="basket is empty"):
        sainsburys.checkout()


def test_checkout_under_minimum_raises(sainsburys):
    # Sainsbury's minimum is £25; a £4.50 basket must not check out.
    sainsburys.fill_basket(_draft(), dry_run=False, confirm=True)
    with pytest.raises(OrderError, match="under the £25.00 minimum"):
        sainsburys.checkout()


# ---------------------------------------------------------------------------
# CLI / session failures
# ---------------------------------------------------------------------------


def test_missing_cli_is_provider_not_available(tmp_path):
    provider = SainsburysProvider(cli="/nonexistent/supermarket")
    with pytest.raises(ProviderNotAvailableError, match="open-supermarkets CLI not found"):
        provider.get_basket()


def test_cli_error_surfaces_as_order_error(tmp_path):
    bad = tmp_path / "bad_cli.py"
    bad.write_text("import sys; print('boom', file=sys.stderr); sys.exit(1)\n")
    provider = SainsburysProvider(cli=f"{sys.executable} {bad}")
    with pytest.raises(OrderError, match="boom"):
        provider.get_basket()


def test_session_error_is_provider_not_available(tmp_path):
    expired = tmp_path / "expired_cli.py"
    expired.write_text(
        "import sys; print('No session found. Please login first.', file=sys.stderr); sys.exit(1)\n"
    )
    provider = SainsburysProvider(cli=f"{sys.executable} {expired}")
    with pytest.raises(ProviderNotAvailableError, match="login"):
        provider.get_basket()


# ---------------------------------------------------------------------------
# Real CLI — capability table smoke test (no account needed; skips if the
# CLI is not installed). Catches the day the CLI's Sainsbury's/Ocado
# capabilities change underneath these adapters.
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not shutil.which("supermarket"), reason="open-supermarkets CLI not installed")
def test_real_cli_still_lists_sainsburys_and_ocado():
    proc = subprocess.run(
        ["supermarket", "providers", "--country", "GB"],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0
    assert "Sainsbury" in proc.stdout
    assert "Ocado" in proc.stdout
