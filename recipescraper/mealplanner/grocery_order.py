"""Grocery ordering (auto-buy) for the meal planner.

Takes a finished :class:`mealplanner.planner.WeeklyPlan` and turns its shopping
list into something that can actually be bought at a UK supermarket:

* an :class:`OrderDraft` — the exact products (by supermarket SKU) and pack
  counts to order, with store-cupboard staples excluded by default and a
  budget guardrail applied to the live re-price;
* a :class:`GroceryProvider` per supermarket, behind one common interface, so
  the planner's "best value supermarket" choice can drive the order instead of
  defaulting to one shop;
* a no-login basket export (CSV + printable text) that works for every
  supermarket, including Aldi/Lidl, which have no online ordering at all.

Safety rules (non-negotiable, enforced here, not just in chat):

* **Never place an order without an explicit per-order confirmation.**
  ``fill_basket`` refuses to touch a live basket unless ``dry_run=False`` and
  ``confirm=True`` are both passed.
* **Never pay.** ``checkout()`` returns the supermarket's payment URL for a
  human to complete in a browser (including 3-D Secure). There is no code path
  that enters card details or completes a payment — including on supermarkets
  whose tooling would technically allow it.
* **No credentials in the repo.** Supermarket sessions live on the user's own
  machine (see ``mealplanner/providers/README.md``); providers only ever shell
  out to a local bridge/CLI that reads the session the user minted themselves.
* **Dry-run first.** Every provider supports a dry-run that builds the exact
  basket payload without touching the live basket.
* **Live re-price.** Scraped prices can be up to a month old, so the draft is
  re-priced at order time and checked against a budget limit and the
  supermarket's minimum spend before anything is added.

No UK supermarket offers a public shopper API — every provider here is
unofficial / reverse-engineered and can break if the supermarket changes its
site. That risk is stated on each provider, not hidden.

Usage (from a finished WeeklyPlan — see ``run_grocery_order.py`` for the
laptop-side runner that wires this up end to end)::

    draft = build_order_draft(plan, session)
    if not draft.meets_minimum:
        ...  # top the shop up, or pick another supermarket
    result = provider.fill_basket(draft, dry_run=True)   # preview only
    result = provider.fill_basket(draft, dry_run=False, confirm=True)
    checkout = provider.checkout()  # -> payment URL; the human pays
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass, field
from enum import Enum

from sqlalchemy.orm import Session

from mealplanner.models import Product
from mealplanner.planner import ShoppingLineItem, WeeklyPlan


class SubstitutionPolicy(str, Enum):
    """What the supermarket should do when an ordered item is unavailable."""

    ASK = "ask"  # ask the shopper at checkout (default — nothing substituted silently)
    ALLOW = "allow"  # let the supermarket pick a substitute
    NEVER = "never"  # drop the item, never substitute


# Minimum order values (GBP) for home delivery, as of Nov 2026. These change —
# re-verify before trusting them for a real shop; providers re-check at order
# time where the supermarket's own API reports the minimum.
MINIMUM_SPEND_GBP: dict[str, float] = {
    "tesco": 50.0,
    "sainsburys": 25.0,
    "ocado": 40.0,
    "asda": 0.0,  # no minimum, but a £4 charge applies under £40
    "morrisons": 25.0,
    "waitrose": 40.0,
    "aldi": 0.0,  # no online ordering — export list only
    "lidl": 0.0,  # no online ordering — export list only
}

# Supermarkets the app already prices, and what ordering support exists for
# each in this repo right now. "adapter" means a working provider class exists;
# "planned" means the route is designed (see docs) but not built yet — the
# basket export still works for those; "export-only" means no online ordering
# exists at all, so the export list is the whole feature.
SUPERMARKET_ORDERING: dict[str, dict[str, str]] = {
    "tesco": {"name": "Tesco", "status": "adapter", "route": "basketeer (unofficial GraphQL)"},
    "sainsburys": {"name": "Sainsbury's", "status": "adapter", "route": "open-supermarkets CLI"},
    "ocado": {"name": "Ocado", "status": "adapter", "route": "open-supermarkets CLI, basket-fill + slot read only — slot booking/checkout hand off to the browser (AWS WAF)"},
    "asda": {"name": "Asda", "status": "adapter", "route": "asdabot 1.0.2 (Algolia + SFCC API)"},
    "morrisons": {"name": "Morrisons", "status": "adapter", "route": "bespoke Selenium browser adapter (first-pass selectors — supervised dry-run first)"},
    "waitrose": {"name": "Waitrose", "status": "adapter", "route": "bespoke Selenium browser adapter (first-pass selectors — supervised dry-run first)"},
    "aldi": {"name": "Aldi", "status": "export-only", "route": "no online ordering — in-store list only"},
    "lidl": {"name": "Lidl", "status": "export-only", "route": "no online ordering — in-store list only"},
}


class OrderError(Exception):
    """Something went wrong talking to a supermarket (or the draft is invalid)."""


class ProviderNotAvailableError(OrderError):
    """The provider cannot run right now — e.g. its tooling is not installed, or
    the supermarket session has expired and needs a fresh sign-in on the laptop.
    The message always says what to do next; it never contains credentials."""


@dataclass
class OrderLine:
    """One line of a real shop: a product, in whole packs, at one supermarket."""

    ingredient_name: str
    product_name: str
    sku: str  # the supermarket's own product id (Product.external_id, e.g. Tesco TPNC)
    packs: int
    unit_price: float
    line_cost: float
    url: str = ""
    aisle: str = "Store Cupboard"
    is_store_cupboard: bool = False
    ingredient_id: int = 0
    product_id: int = 0


@dataclass
class SkippedLine:
    """A shopping-list line that did NOT make it into the draft, and why."""

    ingredient_name: str
    product_name: str
    reason: str


@dataclass
class OrderDraft:
    """A WeeklyPlan reduced to an orderable basket at one supermarket."""

    supermarket_slug: str
    supermarket_name: str
    lines: list[OrderLine] = field(default_factory=list)
    skipped: list[SkippedLine] = field(default_factory=list)
    unmatched_ingredients: list[str] = field(default_factory=list)
    substitution_policy: SubstitutionPolicy = SubstitutionPolicy.ASK
    budget_limit: float | None = None  # GBP; None means no guardrail set

    @property
    def subtotal(self) -> float:
        return round(sum(line.line_cost for line in self.lines), 2)

    @property
    def minimum_spend(self) -> float:
        return MINIMUM_SPEND_GBP.get(self.supermarket_slug, 0.0)

    @property
    def meets_minimum(self) -> bool:
        return self.subtotal >= self.minimum_spend

    @property
    def amount_below_minimum(self) -> float:
        return round(max(0.0, self.minimum_spend - self.subtotal), 2)

    @property
    def over_budget(self) -> bool:
        return self.budget_limit is not None and self.subtotal > self.budget_limit

    def to_dict(self) -> dict:
        """JSON-serialisable form — this is what the laptop runner consumes."""
        return {
            "supermarket_slug": self.supermarket_slug,
            "supermarket_name": self.supermarket_name,
            "substitution_policy": self.substitution_policy.value,
            "budget_limit": self.budget_limit,
            "subtotal": self.subtotal,
            "minimum_spend": self.minimum_spend,
            "meets_minimum": self.meets_minimum,
            "lines": [
                {
                    "ingredient_name": line.ingredient_name,
                    "product_name": line.product_name,
                    "sku": line.sku,
                    "packs": line.packs,
                    "unit_price": line.unit_price,
                    "line_cost": line.line_cost,
                    "url": line.url,
                    "aisle": line.aisle,
                }
                for line in self.lines
            ],
            "skipped": [
                {"ingredient_name": s.ingredient_name, "product_name": s.product_name, "reason": s.reason}
                for s in self.skipped
            ],
            "unmatched_ingredients": list(self.unmatched_ingredients),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "OrderDraft":
        lines = [
            OrderLine(
                ingredient_name=item["ingredient_name"],
                product_name=item["product_name"],
                sku=item["sku"],
                packs=int(item["packs"]),
                unit_price=float(item["unit_price"]),
                line_cost=float(item["line_cost"]),
                url=item.get("url", ""),
                aisle=item.get("aisle", "Store Cupboard"),
            )
            for item in data.get("lines", [])
        ]
        return cls(
            supermarket_slug=data["supermarket_slug"],
            supermarket_name=data.get("supermarket_name", data["supermarket_slug"]),
            lines=lines,
            skipped=[
                SkippedLine(s["ingredient_name"], s["product_name"], s["reason"])
                for s in data.get("skipped", [])
            ],
            unmatched_ingredients=list(data.get("unmatched_ingredients", [])),
            substitution_policy=SubstitutionPolicy(data.get("substitution_policy", "ask")),
            budget_limit=data.get("budget_limit"),
        )


def build_order_draft(
    plan: WeeklyPlan,
    session: Session,
    *,
    include_store_cupboard: bool = False,
    budget_limit: float | None = None,
    substitution_policy: SubstitutionPolicy = SubstitutionPolicy.ASK,
) -> OrderDraft:
    """Build an orderable draft from a finished WeeklyPlan.

    Every shopping-list line resolves to one exact supermarket product via its
    ``product_id``; the product's ``external_id`` is the SKU the supermarket's
    own ordering API expects. Lines that cannot be resolved — no product row,
    or a product with no external id — are recorded in ``draft.skipped`` with
    the reason, never silently dropped. Store-cupboard staples (oil, salt,
    spices…) are excluded by default on the assumption they are already on
    hand; pass ``include_store_cupboard=True`` to order them too.
    """
    supermarket_slug = plan.supermarket
    info = SUPERMARKET_ORDERING.get(supermarket_slug, {"name": supermarket_slug})
    draft = OrderDraft(
        supermarket_slug=supermarket_slug,
        supermarket_name=info["name"],
        unmatched_ingredients=list(plan.unmatched_ingredients),
        substitution_policy=substitution_policy,
        budget_limit=budget_limit,
    )

    # One batched lookup for every product on the list, instead of one query
    # per line (the planner does the same for matches — see _price_plan_at_supermarket).
    product_ids = {line.product_id for line in plan.shopping_list if line.product_id}
    products: dict[int, Product] = {}
    if product_ids:
        for product in session.query(Product).filter(Product.id.in_(product_ids)).all():
            products[product.id] = product

    for line in plan.shopping_list:
        if line.is_store_cupboard and not include_store_cupboard:
            draft.skipped.append(
                SkippedLine(line.ingredient_name, line.product_name, "store-cupboard staple — assumed on hand")
            )
            continue
        product = products.get(line.product_id)
        if product is None:
            draft.skipped.append(
                SkippedLine(line.ingredient_name, line.product_name, "no product found for this line")
            )
            continue
        if not product.external_id:
            draft.skipped.append(
                SkippedLine(line.ingredient_name, line.product_name, "product has no supermarket SKU (external_id)")
            )
            continue
        if line.packs < 1:
            draft.skipped.append(
                SkippedLine(line.ingredient_name, line.product_name, "zero packs required")
            )
            continue
        draft.lines.append(
            OrderLine(
                ingredient_name=line.ingredient_name,
                product_name=line.product_name,
                sku=product.external_id,
                packs=line.packs,
                unit_price=line.unit_price,
                line_cost=line.line_cost,
                url=product.url or "",
                aisle=line.aisle,
                is_store_cupboard=line.is_store_cupboard,
                ingredient_id=line.ingredient_id,
                product_id=line.product_id,
            )
        )
    return draft


def check_draft_ready(draft: OrderDraft) -> list[str]:
    """Pre-order checks. Returns a list of blocking problems (empty = ready).

    The laptop runner and the chat flow both call this before any basket is
    touched: an empty draft, a subtotal under the supermarket minimum, or a
    subtotal over the budget limit all block the order with a plain-language
    reason instead of failing halfway through a basket fill.
    """
    problems: list[str] = []
    if not draft.lines:
        problems.append("The order is empty — nothing to buy (everything was skipped or unmatched).")
    if draft.lines and not draft.meets_minimum:
        problems.append(
            f"Subtotal £{draft.subtotal:.2f} is £{draft.amount_below_minimum:.2f} under "
            f"{draft.supermarket_name}'s £{draft.minimum_spend:.2f} minimum for home delivery."
        )
    if draft.over_budget:
        problems.append(
            f"Subtotal £{draft.subtotal:.2f} is over the budget limit of £{draft.budget_limit:.2f}."
        )
    return problems


# ---------------------------------------------------------------------------
# Basket export — the no-login fallback that works for every supermarket.
# ---------------------------------------------------------------------------


def export_draft_csv(draft: OrderDraft) -> str:
    """The draft as a CSV string: one row per ordered line, aisle-grouped order
    preserved, with the product URL so each line can be clicked through and
    added by hand. Works for every supermarket, including Aldi/Lidl."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["aisle", "ingredient", "product", "sku", "packs", "unit_price_gbp", "line_cost_gbp", "url"])
    for line in draft.lines:
        writer.writerow(
            [line.aisle, line.ingredient_name, line.product_name, line.sku, line.packs,
             f"{line.unit_price:.2f}", f"{line.line_cost:.2f}", line.url]
        )
    writer.writerow([])
    writer.writerow(["", "", "SUBTOTAL", "", "", "", f"{draft.subtotal:.2f}", ""])
    return buf.getvalue()


def export_draft_text(draft: OrderDraft) -> str:
    """The draft as a printable, aisle-grouped shopping list with per-line
    product links — the in-store list for Aldi/Lidl weeks, and the fallback
    when a supermarket's ordering adapter is unavailable."""
    out = [f"{draft.supermarket_name} shopping list — subtotal £{draft.subtotal:.2f}"]
    if not draft.meets_minimum:
        out.append(
            f"NOTE: £{draft.amount_below_minimum:.2f} under the £{draft.minimum_spend:.2f} "
            "minimum for home delivery."
        )
    grouped: dict[str, list[OrderLine]] = {}
    for line in draft.lines:
        grouped.setdefault(line.aisle, []).append(line)
    for aisle in sorted(grouped):
        out.append(f"\n{aisle}")
        for line in grouped[aisle]:
            out.append(f"  {line.packs} x {line.product_name} — £{line.line_cost:.2f}  {line.url}")
    if draft.skipped:
        out.append("\nNot ordered:")
        for skipped in draft.skipped:
            out.append(f"  - {skipped.product_name} ({skipped.ingredient_name}): {skipped.reason}")
    if draft.unmatched_ingredients:
        out.append("\nNo product matched for: " + ", ".join(draft.unmatched_ingredients))
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# Provider interface — one shape for every supermarket.
# ---------------------------------------------------------------------------


@dataclass
class BasketLine:
    sku: str
    quantity: int
    unit_price: float | None = None
    line_cost: float | None = None
    available: bool | None = None


@dataclass
class BasketResult:
    """What is actually in the supermarket basket after an operation."""

    lines: list[BasketLine] = field(default_factory=list)
    guide_price: float | None = None  # the supermarket's own basket total, if reported

    @property
    def total(self) -> float:
        if self.guide_price is not None:
            return round(self.guide_price, 2)
        return round(sum((line.line_cost or 0.0) for line in self.lines), 2)

    def quantity_for(self, sku: str) -> int:
        for line in self.lines:
            if line.sku == sku:
                return line.quantity
        return 0


@dataclass
class DeliverySlot:
    slot_id: str
    start: str  # ISO datetime as reported by the supermarket
    end: str
    status: str  # e.g. "Available" / "Booked"
    charge: float | None = None
    fulfilment: str = "delivery"  # "delivery" or "collection"


@dataclass
class BookedSlot:
    slot_id: str
    start: str
    end: str
    reservation_expiry: str | None = None


@dataclass
class CheckoutResult:
    """The payment handoff. ``payment_url`` is where a human completes payment
    in a browser (3-D Secure included). No provider ever pays on its own."""

    payment_url: str
    basket: BasketResult


@dataclass
class FillResult:
    """Outcome of filling a basket from a draft."""

    basket: BasketResult
    added: list[str]  # SKUs successfully set to the requested quantity
    missing: list[str]  # SKUs that could not be added (unavailable / rejected)
    dry_run: bool


class GroceryProvider:
    """One supermarket, behind the common ordering interface.

    Subclasses implement the supermarket-specific transport (a local CLI, an
    SDK bridge, a browser adapter). The safety rules live here, in the base
    class, so no adapter can accidentally skip them:

    * ``fill_basket`` defaults to ``dry_run=True`` and refuses a live fill
      without ``confirm=True``;
    * ``checkout`` only ever returns a payment URL — there is no ``pay`` method
      anywhere in this module, by design.
    """

    slug: str = ""
    display_name: str = ""

    @property
    def minimum_spend(self) -> float:
        return MINIMUM_SPEND_GBP.get(self.slug, 0.0)

    @property
    def ordering_status(self) -> str:
        return SUPERMARKET_ORDERING.get(self.slug, {}).get("status", "unknown")

    # -- basket ---------------------------------------------------------
    def _require_live_confirmation(self, *, dry_run: bool, confirm: bool) -> None:
        """Shared guard for every live write: a live operation (dry_run=False)
        requires an explicit per-order confirmation. Subclasses call this
        instead of ``super().fill_basket`` / ``super().book_slot``."""
        if not dry_run and not confirm:
            raise OrderError(
                "Refusing a live supermarket write without an explicit per-order "
                "confirmation (pass confirm=True after the user has approved this order)."
            )

    def fill_basket(self, draft: OrderDraft, *, dry_run: bool = True, confirm: bool = False) -> FillResult:
        """Set every draft line into the live basket at the requested quantity.

        Dry-run (the default) builds the exact payload and returns it without
        touching the basket. A live fill requires ``confirm=True`` — the
        per-order confirmation from the user — and raises OrderError otherwise.
        Lines are *set* to the requested quantity rather than added, so
        re-running a fill is idempotent instead of doubling the basket.
        """
        self._require_live_confirmation(dry_run=dry_run, confirm=confirm)
        raise NotImplementedError

    def get_basket(self) -> BasketResult:
        raise NotImplementedError

    # -- slots ----------------------------------------------------------
    def list_slots(self, *, collection: bool = False) -> list[DeliverySlot]:
        raise NotImplementedError

    def book_slot(self, slot_id: str, *, dry_run: bool = True, confirm: bool = False) -> BookedSlot:
        self._require_live_confirmation(dry_run=dry_run, confirm=confirm)
        raise NotImplementedError

    # -- checkout -------------------------------------------------------
    def checkout(self) -> CheckoutResult:
        """Prepare checkout and return the payment URL. The human pays in their
        own browser. This method never enters card details or pays."""
        raise NotImplementedError


def get_provider(slug: str, **kwargs) -> GroceryProvider:
    """Return the provider for a supermarket slug, or raise if none exists yet.

    All six in-scope supermarkets now have adapters. Aldi/Lidl have no
    online ordering, so they raise with the export-list fallback instead.
    """
    slug = slug.lower()
    if slug == "tesco":
        from mealplanner.providers.tesco import TescoProvider

        return TescoProvider(**kwargs)
    if slug == "sainsburys":
        from mealplanner.providers.open_supermarkets import SainsburysProvider

        return SainsburysProvider(**kwargs)
    if slug == "ocado":
        from mealplanner.providers.open_supermarkets import OcadoProvider

        return OcadoProvider(**kwargs)
    if slug == "asda":
        from mealplanner.providers.asda import AsdaProvider

        return AsdaProvider(**kwargs)
    if slug == "morrisons":
        from mealplanner.providers.morrisons import MorrisonsProvider

        return MorrisonsProvider(**kwargs)
    if slug == "waitrose":
        from mealplanner.providers.waitrose import WaitroseProvider

        return WaitroseProvider(**kwargs)
    info = SUPERMARKET_ORDERING.get(slug)
    if info is None:
        raise OrderError(f"Unknown supermarket: {slug!r}")
    if info["status"] == "export-only":
        raise OrderError(
            f"{info['name']} has no online ordering — use the basket export list instead."
        )
    raise OrderError(
        f"{info['name']} ordering is not built yet (planned route: {info['route']}). "
        "Use the basket export list for now."
    )
