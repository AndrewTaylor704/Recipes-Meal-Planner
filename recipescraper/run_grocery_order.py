"""Laptop-side grocery-order runner (Topology A).

This is the piece that runs on Andrew's Windows laptop, where the supermarket
sessions live. Marvin (in chat) plans the week and builds the order draft;
this script does the authenticated work — filling the real basket, listing and
booking a delivery slot, and handing back the payment URL — and prints a JSON
summary to stdout so the result can be reported back in chat.

It never pays. ``--checkout`` only prints the supermarket's payment URL; the
human completes payment (including 3-D Secure) in their own browser.

Usage — from the repo's ``recipescraper/`` directory::

    # 1. Build an order draft from a finished WeeklyPlan (see
    #    mealplanner.grocery_order.build_order_draft, or a Streamlit export):
    .venv/Scripts/python.exe -m mealplanner.planner ...   # plan as usual
    #    ... then export the draft to JSON (draft.to_dict()) as order-draft.json

    # 2. Preview only — touches nothing:
    .venv/Scripts/python.exe run_grocery_order.py --draft order-draft.json --dry-run

    # 3. Fill the live basket (only after an explicit per-order confirmation):
    .venv/Scripts/python.exe run_grocery_order.py --draft order-draft.json --fill --confirm

    # 4. Slots and payment handoff:
    .venv/Scripts/python.exe run_grocery_order.py --draft order-draft.json --slots
    .venv/Scripts/python.exe run_grocery_order.py --draft order-draft.json --book-slot <id> --confirm
    .venv/Scripts/python.exe run_grocery_order.py --draft order-draft.json --checkout

    # 5. No-login fallback for any supermarket (Aldi/Lidl included):
    .venv/Scripts/python.exe run_grocery_order.py --draft order-draft.json --export-csv
    .venv/Scripts/python.exe run_grocery_order.py --draft order-draft.json --export-text

Exit codes: 0 = done as asked; 1 = the draft failed its pre-order checks or
the provider reported an error (the message says what to do next); 2 = bad
arguments / unreadable draft file. Nothing is ever charged by this script.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Allow running from the recipescraper/ directory (where streamlit_app.py lives)
# as well as from the repo root.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from mealplanner.grocery_order import (  # noqa: E402
    OrderDraft,
    OrderError,
    check_draft_ready,
    export_draft_csv,
    export_draft_text,
    get_provider,
)


def _load_draft(path: Path) -> OrderDraft:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise OrderError(f"Draft file not found: {path}")
    except json.JSONDecodeError as exc:
        raise OrderError(f"Draft file is not valid JSON ({path}): {exc}")
    try:
        return OrderDraft.from_dict(data)
    except (KeyError, TypeError, ValueError) as exc:
        raise OrderError(f"Draft file is missing required fields ({path}): {exc}")


def _print_json(payload: dict) -> None:
    print(json.dumps(payload, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--draft", required=True, help="Path to an order-draft JSON file (OrderDraft.to_dict()).")
    parser.add_argument("--provider", default=None,
                        help="Supermarket slug (default: the draft's supermarket).")
    parser.add_argument("--dry-run", action="store_true", default=True,
                        help="Preview only; touch nothing (default).")
    parser.add_argument("--no-dry-run", dest="dry_run", action="store_false",
                        help="Allow live writes (still needs --confirm).")
    parser.add_argument("--confirm", action="store_true",
                        help="Explicit per-order confirmation — required for any live write.")
    parser.add_argument("--fill", action="store_true", help="Fill the supermarket basket from the draft.")
    parser.add_argument("--slots", action="store_true", help="List available delivery slots.")
    parser.add_argument("--collection", action="store_true", help="With --slots: list Click+Collect slots instead.")
    parser.add_argument("--book-slot", metavar="SLOT_ID", help="Book a delivery slot (live write; needs --confirm).")
    parser.add_argument("--checkout", action="store_true",
                        help="Prepare checkout and print the payment URL (human pays; nothing is charged here).")
    parser.add_argument("--export-csv", action="store_true", help="Print the no-login basket-export CSV and exit.")
    parser.add_argument("--export-text", action="store_true", help="Print the printable aisle-grouped list and exit.")
    args = parser.parse_args(argv)

    try:
        draft = _load_draft(Path(args.draft))
    except OrderError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.export_csv:
        print(export_draft_csv(draft), end="")
        return 0
    if args.export_text:
        print(export_draft_text(draft), end="")
        return 0

    provider_slug = (args.provider or draft.supermarket_slug).lower()
    try:
        provider = get_provider(provider_slug)
    except OrderError as exc:
        print(f"error: {exc}", file=sys.stderr)
        print("Falling back to the basket export list — rerun with --export-text or --export-csv.", file=sys.stderr)
        return 1

    action_requested = args.fill or args.slots or args.book_slot or args.checkout
    if not action_requested:
        # No action asked for: show the draft and its pre-order checks.
        _print_json({
            "action": "preview",
            "supermarket": draft.supermarket_name,
            "lines": len(draft.lines),
            "skipped": len(draft.skipped),
            "subtotal_gbp": draft.subtotal,
            "minimum_spend_gbp": draft.minimum_spend,
            "meets_minimum": draft.meets_minimum,
            "over_budget": draft.over_budget,
            "problems": check_draft_ready(draft),
            "dry_run": args.dry_run,
        })
        return 0

    problems = check_draft_ready(draft)
    if problems and (args.fill or args.book_slot or args.checkout):
        for problem in problems:
            print(f"blocked: {problem}", file=sys.stderr)
        return 1

    try:
        if args.fill:
            result = provider.fill_basket(draft, dry_run=args.dry_run, confirm=args.confirm)
            _print_json({
                "action": "fill_basket",
                "dry_run": result.dry_run,
                "supermarket": provider.display_name,
                "basket_total_gbp": result.basket.total,
                "lines_added": len(result.added),
                "lines_missing": result.missing,
                "basket": [
                    {"sku": line.sku, "quantity": line.quantity, "line_cost": line.line_cost}
                    for line in result.basket.lines
                ],
            })
        if args.slots:
            slots = provider.list_slots(collection=args.collection)
            _print_json({
                "action": "list_slots",
                "collection": args.collection,
                "slots": [
                    {"id": slot.slot_id, "start": slot.start, "end": slot.end,
                     "status": slot.status, "charge": slot.charge}
                    for slot in slots
                ],
            })
        if args.book_slot:
            booked = provider.book_slot(args.book_slot, dry_run=args.dry_run, confirm=args.confirm)
            _print_json({
                "action": "book_slot",
                "dry_run": args.dry_run,
                "slot_id": booked.slot_id,
                "start": booked.start,
                "end": booked.end,
                "reservation_expiry": booked.reservation_expiry,
            })
        if args.checkout:
            checkout = provider.checkout()
            _print_json({
                "action": "checkout",
                "payment_url": checkout.payment_url,
                "basket_total_gbp": checkout.basket.total,
                "note": "Complete payment in a browser at the payment URL. Nothing has been charged by this script.",
            })
    except OrderError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
