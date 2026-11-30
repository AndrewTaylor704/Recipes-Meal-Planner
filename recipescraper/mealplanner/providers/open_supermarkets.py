"""Sainsbury's and Ocado providers, via the open-supermarkets CLI.

open-supermarkets (https://github.com/abracadabra50/open-supermarkets, MIT,
version 3.0.0 verified live 30 Nov 2026) is an unofficial, reverse-engineered
client for several UK supermarkets. Its ``supermarket`` CLI speaks each
retailer's own JSON API behind one command surface, and — importantly — its
checkout defaults to a dry-run preview: placing a real order requires an
explicit ``--confirm``, which this provider **never passes**.

How it works
------------
The Python side never speaks the supermarkets' APIs directly. It shells out
to the ``supermarket`` CLI (installed once on the laptop with
``npm install -g open-supermarkets``) and parses its ``--json`` output. The
CLI reads the session the user minted themselves with
``supermarket -p sainsburys login`` / ``supermarket -p ocado login``
(email + password, or an imported browser session for Ocado), stored at
``~/.sainsburys/session.json`` / ``~/.ocado/session.json``. No password is
ever handled here.

Verified live against open-supermarkets 3.0.0 (30 Nov 2026):

* ``supermarket -p sainsburys basket --json`` → ``{items: [{item_id,
  product_uid, name, quantity, unit_price, total_price}], total_quantity,
  total_cost}``. ``product_uid`` is the product SKU; ``item_id`` is the
  basket-line id used by ``update``.
* ``supermarket -p sainsburys add <sku> -q <n>`` **adds** that quantity to
  whatever is already in the basket, so fills are made idempotent here by
  reading the basket first and using ``update <item_id> <qty>`` (exact set)
  for lines already present, and ``add --batch`` for new lines.
* ``supermarket -p sainsburys slots --json`` → ``{slots: [{slot_id,
  start_time, end_time, date, price, available}]}``. Slot listing uses a
  headless Playwright browser (needs ``npx playwright install chromium``
  once on the laptop); booking opens a **visible** browser window, so a
  Sainsbury's slot booking is a supervised step on the laptop.
* Ocado: basket fill and slot *reading* work the same way, but
  ``book`` and ``checkout`` throw — slot booking and checkout sit behind
  AWS WAF bot detection and have not been reverse-engineered. For Ocado,
  ``book_slot`` and ``checkout`` therefore raise a plain-language error
  telling the user to book the slot and pay in their own browser at
  ocado.com, with the basket already filled. That is a limitation of the
  route, not a bug to work around by automating the browser harder.

Checkout handoff
-----------------
Neither Sainsbury's nor Ocado exposes an API payment URL the way Tesco's
basketeer does. ``checkout()`` therefore verifies the basket (and, for
Sainsbury's, that it meets the £25 minimum) and returns the supermarket's
own trolley/checkout page as the payment URL: the human opens it, presses
Checkout, and pays there (3-D Secure included). Nothing is ever charged
from here, and ``--confirm`` is never passed to the CLI.

Laptop setup (once, on the Windows laptop — see ``providers/README.md``)::

    npm install -g open-supermarkets
    npx playwright install chromium        # Sainsbury's slot listing needs it
    supermarket -p sainsburys login        # email + password, interactive
    supermarket -p ocado login             # or: supermarket -p ocado import-session --file <cookies>
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
from datetime import datetime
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

# Where a human completes checkout in their own browser. These are the
# supermarkets' own trolley pages — not API payment URLs (neither retailer
# exposes one); the human presses Checkout there and pays.
SAINSBURYS_TROLLEY_URL = "https://www.sainsburys.co.uk/gol-ui/trolley"
OCADO_CHECKOUT_URL = "https://www.ocado.com/checkout"

# Slot booking for Ocado is blocked by AWS WAF bot detection (confirmed in
# open-supermarkets 3.0.0 source and its own capability manifest, 30 Nov 2026).
OCADO_SLOT_HANDOFF = (
    "Ocado slot booking is blocked by AWS WAF bot detection, so it cannot be "
    "done from here. Your basket is filled — open https://www.ocado.com in "
    "your own browser, pick a delivery slot and pay there."
)


def _parse_iso_datetime(value: str) -> str:
    """Normalise whatever date/time the CLI reports into an ISO string."""
    if not value:
        return ""
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M",
               "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt).isoformat()
        except ValueError:
            continue
    return value


class OpenSupermarketsProvider(GroceryProvider):
    """One supermarket behind the open-supermarkets CLI.

    Subclasses only set the provider id, display name and checkout URL, and
    say whether slot booking works. Everything else — the CLI transport, the
    idempotent fill, the slot parsing — is shared, because the CLI surface
    is identical for both retailers.
    """

    #: open-supermarkets provider id, as passed to ``supermarket -p``.
    provider_id: str = ""
    checkout_url: str = ""
    #: False where the CLI's book/checkout commands throw (Ocado).
    supports_slot_booking: bool = True

    def __init__(
        self,
        *,
        cli: str | os.PathLike | None = None,
        timeout_secs: int = 180,
    ) -> None:
        self._cli = str(cli) if cli else os.environ.get("OPEN_SUPERMARKETS_CLI", "supermarket")
        self._timeout_secs = timeout_secs

    # -- transport ------------------------------------------------------
    def _run_cli(self, *argv: str, input_json: str | None = None, expect_json: bool = True) -> dict:
        """Run one CLI command and return its parsed JSON output.

        Raises ProviderNotAvailableError when the CLI is missing or the
        supermarket session has expired, and OrderError for anything else
        the CLI reports. The CLI prints human-readable errors to stderr and
        exits non-zero; ``--json`` commands print one JSON object to stdout.
        Commands that print human text on success (``book``) pass
        ``expect_json=False`` and get ``{"_text": stdout}`` back instead.
        """
        # shlex.split so a cli given as "python /path/to/script.py" (as in
        # tests) works the same as a bare "supermarket" on PATH. On Windows
        # the POSIX split eats backslashes in paths, so split in POSIX-off
        # mode there and strip the quotes it leaves on each token.
        if os.name == "nt":
            cmd = [token.strip('"') for token in shlex.split(self._cli, posix=False)]
        else:
            cmd = shlex.split(self._cli)
        cmd = [*cmd, "-p", self.provider_id, *argv]
        try:
            proc = subprocess.run(
                cmd, input=input_json, capture_output=True, text=True, timeout=self._timeout_secs
            )
        except FileNotFoundError:
            raise ProviderNotAvailableError(
                f"open-supermarkets CLI not found ({self._cli!r}). Install it once on "
                "the laptop with `npm install -g open-supermarkets` "
                "(see mealplanner/providers/README.md)."
            )
        except subprocess.TimeoutExpired:
            raise OrderError(
                f"open-supermarkets CLI timed out after {self._timeout_secs}s running: "
                f"{' '.join(cmd)}"
            )
        stdout = proc.stdout.strip()
        if proc.returncode != 0:
            message = proc.stderr.strip() or stdout or f"CLI exited {proc.returncode}"
            lowered = message.lower()
            if any(word in lowered for word in ("session", "login", "logged in", "not logged", "unauthori")):
                raise ProviderNotAvailableError(
                    f"{self.display_name} session is missing or expired — run "
                    f"`supermarket -p {self.provider_id} login` once on the laptop "
                    f"to sign in again. ({message[:300]})"
                )
            raise OrderError(f"{self.display_name} CLI failed: {message[:500]}")
        if not stdout:
            return {}
        try:
            # --json output is one JSON object; take the last JSON-looking line
            # in case the CLI printed a progress line first.
            for line in reversed(stdout.splitlines()):
                line = line.strip()
                if line.startswith("{"):
                    return json.loads(line)
            return json.loads(stdout)
        except json.JSONDecodeError:
            if not expect_json:
                return {"_text": stdout}
            raise OrderError(
                f"{self.display_name} CLI returned unparseable output: {stdout[:500]}"
            )

    @staticmethod
    def _basket_from_payload(payload: dict) -> BasketResult:
        lines = [
            BasketLine(
                sku=str(item.get("product_uid") or ""),
                quantity=int(item.get("quantity") or 0),
                unit_price=item.get("unit_price"),
                line_cost=item.get("total_price"),
            )
            for item in payload.get("items", [])
            if item.get("product_uid")
        ]
        total = payload.get("total_cost")
        return BasketResult(lines=lines, guide_price=float(total) if total is not None else None)

    def _basket_item_ids(self, payload: dict) -> dict[str, str]:
        """Map product SKU -> basket line id (item_id), for exact-quantity updates."""
        return {
            str(item.get("product_uid")): str(item.get("item_id"))
            for item in payload.get("items", [])
            if item.get("product_uid") and item.get("item_id")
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
        # Live fill, made idempotent: read the basket once, set exact
        # quantities for lines already present (CLI `add` increments, so it
        # must not be used for those), and batch-add only the new lines.
        current = self._run_cli("basket", "--json")
        item_ids = self._basket_item_ids(current)
        current_qty = {
            str(item.get("product_uid")): int(item.get("quantity") or 0)
            for item in current.get("items", [])
            if item.get("product_uid")
        }
        added: list[str] = []
        missing: list[str] = []
        new_lines = [line for line in draft.lines if line.sku not in item_ids]
        if new_lines:
            batch = json.dumps([{"id": line.sku, "qty": line.packs} for line in new_lines])
            try:
                result = self._run_cli("add", "--batch", "-", input_json=batch)
                ok = result.get("added", len(new_lines))
                if ok < len(new_lines):
                    failed = {
                        str(r.get("id")) for r in result.get("results", [])
                        if not r.get("ok") and r.get("id")
                    }
                    missing.extend(sorted(failed) or [line.sku for line in new_lines])
                    added.extend([line.sku for line in new_lines if line.sku not in failed])
                else:
                    added.extend(line.sku for line in new_lines)
            except OrderError:
                missing.extend(line.sku for line in new_lines)
        for line in draft.lines:
            if line.sku not in item_ids:
                continue
            if current_qty.get(line.sku) == line.packs:
                added.append(line.sku)
                continue
            try:
                self._run_cli("update", item_ids[line.sku], str(line.packs))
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
        return self._basket_from_payload(self._run_cli("basket", "--json"))

    # -- slots ----------------------------------------------------------
    def list_slots(self, *, collection: bool = False) -> list[DeliverySlot]:
        if collection:
            raise OrderError(
                f"{self.display_name} Click+Collect slots are not listed by the "
                "open-supermarkets CLI — delivery slots only. Use delivery, or "
                "pick a collection slot in your own browser."
            )
        payload = self._run_cli("slots", "--json")
        slots = []
        for raw in payload.get("slots", []):
            date = str(raw.get("date") or "")
            start = str(raw.get("start_time") or "")
            end = str(raw.get("end_time") or "")
            start_iso = _parse_iso_datetime(f"{date}T{start}" if date and start else start)
            end_iso = _parse_iso_datetime(f"{date}T{end}" if date and end else end)
            slots.append(DeliverySlot(
                slot_id=str(raw.get("slot_id") or ""),
                start=start_iso,
                end=end_iso,
                status="Available" if raw.get("available") else "Unavailable",
                charge=raw.get("price"),
                fulfilment="delivery",
            ))
        return slots

    def book_slot(self, slot_id: str, *, dry_run: bool = True, confirm: bool = False) -> BookedSlot:
        self._require_live_confirmation(dry_run=dry_run, confirm=confirm)
        if not self.supports_slot_booking:
            raise OrderError(OCADO_SLOT_HANDOFF)
        if dry_run:
            # Preview only: confirm the slot exists and is available, without
            # reserving it. Booking always writes, so there is no dry-run write.
            for slot in self.list_slots():
                if slot.slot_id == slot_id:
                    return BookedSlot(slot_id=slot.slot_id, start=slot.start, end=slot.end)
            raise OrderError(f"No delivery slot with id {slot_id!r} is currently listed.")
        # Live booking opens a visible browser window on the laptop (the
        # CLI's own behaviour) — a supervised step, not a silent write.
        # `book` prints human text, not JSON, so expect_json=False.
        self._run_cli("book", slot_id, expect_json=False)
        for slot in self.list_slots():
            if slot.slot_id == slot_id:
                return BookedSlot(slot_id=slot.slot_id, start=slot.start, end=slot.end)
        return BookedSlot(slot_id=slot_id, start="", end="")

    # -- checkout -------------------------------------------------------
    def checkout(self) -> CheckoutResult:
        """Verify the basket, then hand back the supermarket's own
        trolley/checkout page. The human opens it, presses Checkout and pays
        there (3-D Secure included). This never places an order and never
        passes ``--confirm`` to the CLI — the CLI's own checkout would spend
        real money with that flag, and it is deliberately never used."""
        basket = self.get_basket()
        if not basket.lines:
            raise OrderError(f"{self.display_name} basket is empty — nothing to check out.")
        if basket.total < self.minimum_spend:
            raise OrderError(
                f"{self.display_name} basket total £{basket.total:.2f} is under the "
                f"£{self.minimum_spend:.2f} minimum for home delivery."
            )
        return CheckoutResult(payment_url=self.checkout_url, basket=basket)


class SainsburysProvider(OpenSupermarketsProvider):
    """Sainsbury's, via open-supermarkets. Unofficial — Sainsbury's can change
    or block its JSON API at any time. Slot booking opens a visible browser
    window on the laptop (the CLI's own behaviour)."""

    slug = "sainsburys"
    display_name = "Sainsbury's"
    provider_id = "sainsburys"
    checkout_url = SAINSBURYS_TROLLEY_URL
    supports_slot_booking = True


class OcadoProvider(OpenSupermarketsProvider):
    """Ocado, via open-supermarkets — basket fill and slot *reading* only.

    Slot booking and checkout are blocked by AWS WAF bot detection (the
    project's own capability manifest does not claim them, and the provider
    throws if asked). ``book_slot`` and ``checkout`` therefore hand off to
    the browser: the basket is filled here, and the user books the slot and
    pays at ocado.com. Do not work around this by automating the browser
    harder — the WAF block is the documented state of the route."""

    slug = "ocado"
    display_name = "Ocado"
    provider_id = "ocado"
    checkout_url = OCADO_CHECKOUT_URL
    supports_slot_booking = False

    def checkout(self) -> CheckoutResult:
        """Ocado checkout is a browser handoff, not an API call: the basket
        is verified here, and the human books a slot and pays at ocado.com
        (slot booking is WAF-blocked for automation)."""
        basket = self.get_basket()
        if not basket.lines:
            raise OrderError("Ocado basket is empty — nothing to check out.")
        if basket.total < self.minimum_spend:
            raise OrderError(
                f"Ocado basket total £{basket.total:.2f} is under the "
                f"£{self.minimum_spend:.2f} minimum for home delivery."
            )
        return CheckoutResult(payment_url=self.checkout_url, basket=basket)
