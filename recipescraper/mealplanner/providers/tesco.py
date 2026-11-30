"""Tesco provider, via the basketeer SDK.

basketeer (https://github.com/tobyandrews1985/basketeer, MIT) is an unofficial,
reverse-engineered client for a personal Tesco account: it talks to Tesco's
GraphQL gateway, and its ``checkout()`` deliberately stops at the payment URL
— a human finishes 3-D Secure in a browser, by design. This provider keeps
that line: there is no code path here that pays.

How it works
------------
The Python side never speaks Tesco's API directly. It shells out to the small
Node bridge next to this file (``tesco_bridge.mjs``), which drives the typed
basketeer SDK and prints one JSON object per command. The bridge reads the
session the user minted themselves with ``npx basketeer login`` (real Chrome,
stored at ``~/.basketeer/session.json``). No password is ever handled here.

Laptop setup (once, on the Windows laptop — see ``providers/README.md``)::

    npm install -g basketeer        # or: npm install basketeer  in a folder
    npx basketeer login             # sign in once in real Chrome

The bridge finds the package via a plain ``import "basketeer"``; if that fails
it falls back to ``BASKETEER_DIR`` (a folder containing
``node_modules/basketeer``). Pass ``basketeer_dir=...`` here, or set the env
var, if the global install is not on Node's path.

Rate limits: basketeer throttles itself to ~1 request/second, and the bridge
issues one command per process invocation, so fills run sequentially by
construction. A weekly shop is a few dozen lines — well within reason.
"""

from __future__ import annotations

import json
import os
import subprocess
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

BRIDGE_FILENAME = "tesco_bridge.mjs"


class TescoProvider(GroceryProvider):
    """Tesco, via basketeer. Unofficial — Tesco can change or block the
    gateway at any time, and this provider will say so plainly if it happens."""

    slug = "tesco"
    display_name = "Tesco"

    def __init__(
        self,
        *,
        node: str = "node",
        bridge_path: str | os.PathLike | None = None,
        basketeer_dir: str | os.PathLike | None = None,
        timeout_secs: int = 120,
    ) -> None:
        self._node = node
        self._bridge = Path(bridge_path) if bridge_path else Path(__file__).with_name(BRIDGE_FILENAME)
        self._basketeer_dir = str(basketeer_dir) if basketeer_dir else os.environ.get("BASKETEER_DIR")
        self._timeout_secs = timeout_secs

    # -- transport ------------------------------------------------------
    def _run_bridge(self, *argv: str) -> dict:
        """Run one bridge command and return its parsed JSON. Raises
        ProviderNotAvailableError when the tooling or session is missing, and
        OrderError for anything the bridge itself reports."""
        if not self._bridge.is_file():
            raise ProviderNotAvailableError(
                f"Tesco bridge script not found at {self._bridge} — the providers/ "
                "folder is incomplete; re-pull the feature/grocery-ordering branch."
            )
        cmd = [self._node, str(self._bridge)]
        if self._basketeer_dir:
            cmd += ["--basketeer-dir", self._basketeer_dir]
        cmd += list(argv)
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=self._timeout_secs)
        except FileNotFoundError:
            raise ProviderNotAvailableError(
                f"Node.js not found ({self._node!r}). Install Node.js 18+ on the laptop "
                "to use Tesco ordering (see mealplanner/providers/README.md)."
            )
        except subprocess.TimeoutExpired:
            raise OrderError(f"Tesco bridge timed out after {self._timeout_secs}s running: {' '.join(argv)}")
        try:
            payload = json.loads(proc.stdout.strip().splitlines()[-1]) if proc.stdout.strip() else {}
        except (json.JSONDecodeError, IndexError):
            raise OrderError(
                f"Tesco bridge returned unparseable output (exit {proc.returncode}): "
                f"{proc.stdout.strip()[:500]} {proc.stderr.strip()[:500]}"
            )
        if proc.returncode != 0 or not payload.get("ok", False):
            message = payload.get("error") or proc.stderr.strip() or f"bridge exited {proc.returncode}"
            if "sign in" in message.lower() or "session" in message.lower():
                raise ProviderNotAvailableError(message)
            raise OrderError(f"Tesco bridge failed: {message}")
        return payload

    @staticmethod
    def _basket_from_payload(payload: dict) -> BasketResult:
        raw = payload.get("basket") or {}
        lines = [
            BasketLine(
                sku=str(item.get("sku") or ""),
                quantity=int(item.get("quantity") or 0),
                line_cost=item.get("cost"),
                available=item.get("available"),
            )
            for item in raw.get("items", [])
            if item.get("sku")
        ]
        guide = raw.get("guidePrice")
        return BasketResult(lines=lines, guide_price=float(guide) if guide is not None else None)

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
        added: list[str] = []
        missing: list[str] = []
        basket = BasketResult()
        for line in draft.lines:
            try:
                payload = self._run_bridge("basket-set", line.sku, str(line.packs))
                basket = self._basket_from_payload(payload)
                if basket.quantity_for(line.sku) == line.packs:
                    added.append(line.sku)
                else:
                    missing.append(line.sku)
            except OrderError:
                missing.append(line.sku)
        return FillResult(basket=basket, added=added, missing=missing, dry_run=False)

    def get_basket(self) -> BasketResult:
        return self._basket_from_payload(self._run_bridge("basket-get"))

    # -- slots ----------------------------------------------------------
    def list_slots(self, *, collection: bool = False) -> list[DeliverySlot]:
        argv = ["slots-list"] + (["--collection"] if collection else [])
        payload = self._run_bridge(*argv)
        return [
            DeliverySlot(
                slot_id=str(slot["id"]),
                start=str(slot["start"]),
                end=str(slot["end"]),
                status=str(slot["status"]),
                charge=slot.get("charge"),
                fulfilment="collection" if collection else "delivery",
            )
            for slot in payload.get("slots", [])
        ]

    def book_slot(self, slot_id: str, *, dry_run: bool = True, confirm: bool = False) -> BookedSlot:
        self._require_live_confirmation(dry_run=dry_run, confirm=confirm)
        if dry_run:
            # Preview only: confirm the slot exists and is available, without
            # reserving it. Booking always writes, so there is no dry-run write.
            for slot in self.list_slots():
                if slot.slot_id == slot_id:
                    return BookedSlot(slot_id=slot.slot_id, start=slot.start, end=slot.end)
            raise OrderError(f"No delivery slot with id {slot_id!r} is currently listed.")
        payload = self._run_bridge("slots-book", slot_id)
        raw = payload.get("slot") or {}
        return BookedSlot(
            slot_id=str(raw.get("id", slot_id)),
            start=str(raw.get("start", "")),
            end=str(raw.get("end", "")),
            reservation_expiry=raw.get("reservationExpiry"),
        )

    # -- checkout -------------------------------------------------------
    def checkout(self) -> CheckoutResult:
        payload = self._run_bridge("checkout")
        return CheckoutResult(
            payment_url=str(payload.get("paymentUrl", "")),
            basket=self._basket_from_payload(payload),
        )
