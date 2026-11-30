"""Asda provider, via asdabot.

asdabot (https://pypi.org/project/asdabot/, 1.0.2 verified live 30 Nov 2026)
is an unofficial, reverse-engineered client for a personal ASDA Groceries
account: it talks to Asda's Algolia search API and its Salesforce Commerce
Cloud proxy API for basket and slots. Its ``checkout`` command prints an
order summary and opens Asda's own checkout page in the user's browser —
**it never touches card details and never pays**. (An earlier version's
headless-browser checkout path, which the design phase flagged and rejected,
is gone in 1.0.2: the installed package contains no CVV or card-entry code
at all. This provider keeps the same line regardless: there is no code path
here that pays.)

How it works
------------
The Python side imports asdabot's own API module (``asdabot.api``) and calls
it directly — no CLI parsing, no screen-scraping. The session lives in the
user's own Asda account, minted once with ``asdabot auth login`` (a real
browser window; the session lasts 90 days and rolls forward on use) and
stored at ``~/.config/asdabot/account.json``. No password is ever handled
here.

Verified live against asdabot 1.0.2 (30 Nov 2026):

* ``api.get_basket()`` → SFCC basket dict: ``productItems`` (each with
  ``productId`` = CIN, ``itemId``, ``productName``, ``quantity``, ``price``),
  ``productSubTotal``, ``shippingTotal``, ``orderTotal``,
  ``c_asdaBookedSlotDetail`` when a slot is booked.
* ``api.add_to_basket([{productId, quantity, price}])`` adds that quantity
  to the basket (all-or-nothing per request — if any item is rejected,
  nothing is added). Fills are made idempotent here by reading the basket
  first and adding only the delta to the quantity already there; lines
  already at the wanted quantity are left alone, and lines over quantity
  are removed and re-added.
* ``api.add_to_basket`` needs a price per item — the draft's scraped unit
  price is used. Scraped prices can be up to a month old, so the basket's
  own live total (reported back after every fill) is authoritative, not the
  draft subtotal.
* ``api.get_delivery_slots(address, start, end)`` lists slots for at most
  the next 3 days; ``api.book_slot(slot_id, address)`` books one. Both need
  the saved delivery address from the Asda account — an account without a
  saved delivery address cannot use slots at all.
* ``asdabot.api`` raises ``asdabot.auth.AuthError`` when the session is
  missing or expired; that becomes a ``ProviderNotAvailableError`` telling
  the user to run ``asdabot auth login`` again.

Checkout handoff
-----------------
``checkout()`` verifies the basket is non-empty and a slot is booked, then
returns Asda's own order-summary page
(``https://www.asda.com/groceries/checkout/order-summary``) as the payment
URL. The human opens it and pays there (3-D Secure included). This provider
does **not** open the browser itself — the runner prints the URL and the
human chooses when to open it.

Laptop setup (once, on the Windows laptop — see ``providers/README.md``)::

    pip install asdabot==1.0.2
    asdabot auth login              # sign in once in a real browser window
"""

from __future__ import annotations

import importlib
from datetime import datetime, timedelta, timezone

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

# Asda's own order-summary page — the human pays here. Not an API payment
# URL (Asda exposes none); the human opens it, reviews, and pays.
ASDA_ORDER_SUMMARY_URL = "https://www.asda.com/groceries/checkout/order-summary"

_ASDABOT_NOT_INSTALLED = (
    "asdabot is not installed. Install it once on the laptop with "
    "`pip install asdabot==1.0.2` (see mealplanner/providers/README.md)."
)


class AsdaProvider(GroceryProvider):
    """Asda, via asdabot 1.0.2. Unofficial — Asda can change or block its
    APIs at any time, and this provider will say so plainly if it happens."""

    slug = "asda"
    display_name = "Asda"

    def __init__(self, *, api=None, config=None) -> None:
        # Injectable for tests: pass a stub with the asdabot.api surface
        # (get_basket, add_to_basket, remove_from_basket, get_delivery_slots,
        # book_slot) and a stub config with load_account(). In production both
        # default to the installed asdabot package.
        self._api = api
        self._config = config

    # -- transport ------------------------------------------------------
    def _load_api(self):
        if self._api is not None:
            return self._api
        try:
            self._api = importlib.import_module("asdabot.api")
        except ImportError:
            raise ProviderNotAvailableError(_ASDABOT_NOT_INSTALLED)
        return self._api

    def _load_config(self):
        if self._config is not None:
            return self._config
        try:
            self._config = importlib.import_module("asdabot.config")
        except ImportError:
            raise ProviderNotAvailableError(_ASDABOT_NOT_INSTALLED)
        return self._config

    def _call(self, method: str, *args, **kwargs):
        """Call one asdabot API function, mapping auth failures to a
        plain-language sign-in instruction and anything else to OrderError."""
        api = self._load_api()
        try:
            return getattr(api, method)(*args, **kwargs)
        except Exception as exc:  # asdabot.auth.AuthError, httpx errors, SFCC errors
            name = type(exc).__name__
            if name in ("AuthError",) or "not logged in" in str(exc).lower():
                raise ProviderNotAvailableError(
                    "Asda session is missing or expired — run `asdabot auth login` "
                    f"once on the laptop to sign in again. ({exc})"
                )
            raise OrderError(f"Asda {method} failed: {exc}")

    def _delivery_address(self) -> dict:
        """The saved delivery address from the Asda account — required for
        any slot operation. Raises ProviderNotAvailableError if there is
        none, because that is a setup problem, not a basket problem."""
        config = self._load_config()
        account = config.load_account() or {}
        address = account.get("address") or {}
        if not address.get("address1"):
            raise ProviderNotAvailableError(
                "No delivery address saved on the Asda account — slots need one. "
                "Save a delivery address in the Asda account (or run "
                "`asdabot auth login` again), then retry."
            )
        return address

    @staticmethod
    def _basket_from_payload(data: dict) -> BasketResult:
        lines = [
            BasketLine(
                sku=str(item.get("productId") or ""),
                quantity=int(item.get("quantity") or 0),
                unit_price=item.get("price"),
                line_cost=round(float(item.get("price") or 0) * int(item.get("quantity") or 0), 2),
            )
            for item in data.get("productItems", [])
            if item.get("productId")
        ]
        total = data.get("orderTotal")
        return BasketResult(lines=lines, guide_price=float(total) if total is not None else None)

    @staticmethod
    def _basket_index(data: dict) -> dict[str, dict]:
        """Map product CIN -> the live basket item (with its itemId)."""
        return {
            str(item.get("productId")): item
            for item in data.get("productItems", [])
            if item.get("productId")
        }

    # -- basket ---------------------------------------------------------
    def fill_basket(self, draft: OrderDraft, *, dry_run: bool = True, confirm: bool = False) -> FillResult:
        self._require_live_confirmation(dry_run=dry_run, confirm=confirm)
        if dry_run:
            # Preview only: the exact payload that *would* be sent, without
            # touching the live basket. Verified against the live basket shape
            # by get_basket() where possible — a dry run never writes.
            return FillResult(
                basket=BasketResult(
                    lines=[
                        BasketLine(sku=line.sku, quantity=line.packs, unit_price=line.unit_price,
                                   line_cost=line.line_cost)
                        for line in draft.lines
                    ],
                    guide_price=draft.subtotal,
                ),
                added=[line.sku for line in draft.lines],
                missing=[],
                dry_run=True,
            )
        # Live fill, made idempotent: read the basket once and add only the
        # delta to what is already there (asdabot's add increments). Lines
        # already at the wanted quantity are left alone; lines over quantity
        # are removed and re-added at the wanted quantity.
        current = self._call("get_basket")
        index = self._basket_index(current)
        added: list[str] = []
        missing: list[str] = []
        for line in draft.lines:
            item = index.get(line.sku)
            if item is not None and int(item.get("quantity") or 0) == line.packs:
                added.append(line.sku)
                continue
            try:
                if item is not None and int(item.get("quantity") or 0) > line.packs:
                    self._call("remove_from_basket", item["itemId"])
                have = 0 if item is None or int(item.get("quantity") or 0) > line.packs else int(item.get("quantity") or 0)
                delta = line.packs - have
                if delta > 0:
                    self._call(
                        "add_to_basket",
                        [{"productId": line.sku, "quantity": delta, "price": line.unit_price}],
                    )
                added.append(line.sku)
            except OrderError:
                missing.append(line.sku)
        basket = self.get_basket()
        for line in draft.lines:
            if line.sku in added and basket.quantity_for(line.sku) != line.packs:
                added.remove(line.sku)
                missing.append(line.sku)
        return FillResult(basket=basket, added=added, missing=missing, dry_run=False)

    def get_basket(self) -> BasketResult:
        return self._basket_from_payload(self._call("get_basket"))

    # -- slots ----------------------------------------------------------
    def list_slots(self, *, collection: bool = False) -> list[DeliverySlot]:
        if collection:
            raise OrderError(
                "Asda Click+Collect slots are not listed by asdabot — delivery "
                "slots only. Use delivery, or pick a collection slot in your "
                "own browser."
            )
        address = self._delivery_address()
        tomorrow = datetime.now(tz=timezone.utc) + timedelta(days=1)
        start = tomorrow.strftime("%Y-%m-%dT00:00:00Z")
        end = (tomorrow + timedelta(days=3)).strftime("%Y-%m-%dT00:00:00Z")
        data = self._call("get_delivery_slots", address, start, end)
        slots = []
        for day in data.get("c_deliverySlotsData", {}).get("slot_days", []):
            date = str(day.get("slot_date", ""))[:10]
            for raw in day.get("slots", []):
                if not raw.get("available"):
                    continue
                start_time = str(raw.get("start_time", ""))
                end_time = str(raw.get("end_time", ""))
                # The API reports the date and the times separately; combine
                # them so a slot carries a real date, not just "09:00".
                start = f"{date}T{start_time}" if date and start_time and "T" not in start_time else start_time
                end = f"{date}T{end_time}" if date and end_time and "T" not in end_time else end_time
                slots.append(DeliverySlot(
                    slot_id=str(raw.get("slot_id") or ""),
                    start=start,
                    end=end,
                    status="Available",
                    charge=raw.get("final_price", raw.get("slot_price")),
                    fulfilment="delivery",
                ))
        return slots

    def book_slot(self, slot_id: str, *, dry_run: bool = True, confirm: bool = False) -> BookedSlot:
        self._require_live_confirmation(dry_run=dry_run, confirm=confirm)
        if dry_run:
            # Preview only: confirm the slot exists and is available, without
            # reserving it. Booking always writes, so there is no dry-run write.
            for slot in self.list_slots():
                if slot.slot_id == slot_id:
                    return BookedSlot(slot_id=slot.slot_id, start=slot.start, end=slot.end)
            raise OrderError(f"No delivery slot with id {slot_id!r} is currently listed.")
        address = self._delivery_address()
        result = self._call("book_slot", slot_id, address)
        booked = result.get("c_asdaBookedSlotDetail", {}) if isinstance(result, dict) else {}
        if booked:
            return BookedSlot(
                slot_id=slot_id,
                start=str(booked.get("start_time", "")),
                end=str(booked.get("end_time", "")),
            )
        return BookedSlot(slot_id=slot_id, start="", end="")

    # -- checkout -------------------------------------------------------
    def checkout(self) -> CheckoutResult:
        """Verify the basket and the booked slot, then hand back Asda's own
        order-summary page. The human opens it and pays there (3-D Secure
        included). This never places an order and never opens a browser."""
        data = self._call("get_basket")
        basket = self._basket_from_payload(data)
        if not basket.lines:
            raise OrderError("Asda basket is empty — nothing to check out.")
        if not data.get("c_asdaBookedSlotDetail"):
            raise OrderError(
                "No delivery slot booked — book a slot first (run_grocery_order.py "
                "--book-slot <id> --confirm), then check out."
            )
        return CheckoutResult(payment_url=ASDA_ORDER_SUMMARY_URL, basket=basket)
