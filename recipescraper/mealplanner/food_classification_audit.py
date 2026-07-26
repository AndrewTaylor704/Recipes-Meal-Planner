"""A one-time (or periodic) LLM sweep asking "is this actually food?" for every
product that appears in at least one ingredient match - the set that can actually
reach a real shopping list, as opposed to the full ~112k-product catalog (many of
which never match anything and are harmless either way regardless of what they are).

Distinct from mealplanner.etl's curated non-food category/name keyword filters: those
catch a known, specific pattern (a cigarette brand, a nail polish, a bath towel)
reactively, once it's already been found via some other audit. This asks a model to
judge every matched product fresh, catching whatever kind of non-food item hasn't
been hand-curated yet - cheaper to ask once than to keep discovering keywords one
embarrassing match at a time.

Uses a much larger batch size than mealplanner.llm_audit's pair-judging (which
reasons about culinary substitutability, a harder call) - classifying a bare product
name as food-or-not is a simple enough judgment that the model handles many at once
reliably, which matters here given the much larger item count.

Requires Ollama running locally (https://ollama.com) with DEFAULT_MODEL pulled - see
mealplanner.llm_audit for the same requirement/conventions this reuses.

Usage:
    .venv/Scripts/python.exe -m mealplanner.food_classification_audit
    .venv/Scripts/python.exe -m mealplanner.food_classification_audit --apply
"""

import argparse
import json
import re
import sys
from pathlib import Path

import requests
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from mealplanner.etl import BASE_DIR, DB_PATH
from mealplanner.llm_audit import CONFIRM_MODEL, DEFAULT_MODEL, _call_ollama, is_ollama_available, make_progress_logger
from mealplanner.models import IngredientProductMatch, Product

DEFAULT_BATCH_SIZE = 40

DEFAULT_RESULTS_PATH = BASE_DIR / "refresh_logs" / "food_classification_results.json"

_PROMPT_TEMPLATE = """You are auditing a UK supermarket's product catalog for a recipe/meal-planning app. For each numbered product name below, decide whether it is a genuine FOOD or DRINK item (including alcoholic drinks) that a shopper could cook, eat, or drink.

Say NO for anything that is not actually food/drink even if it mentions a food word in its name or branding - cosmetics/toiletries (nail polish, shampoo), household goods (cleaning products, towels, bedding), tobacco, pet supplies, live/growing plants, kitchenware/equipment, toys, stationery, gift items, electricals.

Respond with ONLY a JSON array covering ALL {n} products below, no other text:
[{{"index": 1, "verdict": "YES"|"NO"}}, ...]

Products:
{items_text}
"""


def _judge_batch(names: list[str], model: str) -> dict[int, str]:
    items_text = "\n".join(f'{i + 1}. "{name}"' for i, name in enumerate(names))
    prompt = _PROMPT_TEMPLATE.format(n=len(names), items_text=items_text)
    raw = _call_ollama(prompt, model)
    match = re.search(r"\[.*\]", raw, re.DOTALL)
    if not match:
        raise ValueError(f"No JSON array found in model response: {raw!r}")
    parsed = json.loads(match.group(0))
    return {item["index"]: item.get("verdict", "YES") for item in parsed if "index" in item}


def _write_results(results_path: Path, records: dict[int, dict]) -> None:
    """Overwrites results_path with the current state of every record (product_id,
    product_name, is_food - None while a product's verdict is still pending). Called
    after every batch in both passes, not just at the end - found live, a run that
    takes the better part of a day and only ever printed a final summary count left
    nothing to actually review or recover from if anything went wrong (or, as
    happened, if the user wanted to see WHAT would be deleted before running
    --apply). Re-running this whole sweep from scratch takes about as long as the
    original did, so losing partial results to a crash is exactly the kind of
    multi-hour setback this exists to prevent."""
    results_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = results_path.with_suffix(".tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(list(records.values()), f, indent=2)
    tmp_path.replace(results_path)


def collect_matched_product_ids(session: Session) -> list[int]:
    """Every distinct product that appears in at least one IngredientProductMatch -
    the only products that could ever actually show up on a real shopping list."""
    return [row[0] for row in session.query(IngredientProductMatch.product_id).distinct().all()]


def classify_products(
    session: Session,
    product_ids: list[int],
    model: str = DEFAULT_MODEL,
    confirm_model: str = CONFIRM_MODEL,
    batch_size: int = DEFAULT_BATCH_SIZE,
    on_progress=None,
    results_path: Path | None = None,
) -> dict[int, bool]:
    """Returns {product_id: is_food} for every id in product_ids. A quick live test of
    the single-pass version against real data (this session, 120 real matched products)
    found it flags genuine food at a surprisingly high rate - watermelon, mango, "Savers
    Fruit & Nuts", "Snack Apple & Grape Bag" were all wrongly called non-food, and the
    exact set of false positives changed between identical re-runs (the model isn't
    deterministic here). A single fast-model pass is nowhere near reliable enough to
    delete real products on, so this mirrors mealplanner.llm_audit's auto-triage
    pattern: only a NO from the primary model AND a second NO from the slower confirm
    model counts as flagged; anything the primary calls NO but the confirm model calls
    YES is left as food. A batch either model fails to parse defaults every item in it
    to YES (food) - a false negative here just leaves one more product for a future
    sweep or the existing keyword filters, whereas a false positive would wrongly
    delete a real product. This must also survive a slow/timed-out Ollama call, not
    just a malformed response - found live, running this concurrently with another
    Ollama-heavy job (mealplanner.llm_audit's own stratified auto-triage) made a single
    confirm-model batch exceed _call_ollama's 180s timeout, and since only
    ValueError/JSONDecodeError were originally caught here, that one slow batch raised
    requests.exceptions.ReadTimeout uncaught and killed the entire multi-hour run with
    nothing to show for it - the exact "false negative is fine, crashing isn't"
    resilience this docstring already claimed but the except clause didn't actually
    provide.

    on_progress(phase, done, total), if given, is called after each batch in both the
    "primary" and "confirm" phases - lets a caller print a credible ETA instead of this
    function staying silent for hours (found live: with no progress output at all, a
    genuinely-still-working multi-hour run was indistinguishable from a silently hung
    one, purely from the log).

    results_path, if given, is overwritten (via _write_results) after every batch in
    both passes with every product's current verdict (product_id, product_name,
    is_food - None while still pending) - see _write_results' docstring for why."""
    # Not a single `Product.id.in_(product_ids)` filter - SQLite caps the number of bind
    # variables in one statement (found live: "too many SQL variables" against the real
    # ~64k-id matched-product set), so the id list is queried in fixed-size chunks well
    # under that cap instead.
    products: list[Product] = []
    id_chunk_size = 500
    for i in range(0, len(product_ids), id_chunk_size):
        chunk = product_ids[i : i + id_chunk_size]
        products.extend(session.query(Product).filter(Product.id.in_(chunk)).all())
    records: dict[int, dict] = {
        p.id: {"product_id": p.id, "product_name": p.name, "is_food": None} for p in products
    }
    is_food: dict[int, bool] = {}
    primary_no: list = []
    for i in range(0, len(products), batch_size):
        batch = products[i : i + batch_size]
        try:
            verdicts = _judge_batch([p.name or "" for p in batch], model)
        except (ValueError, json.JSONDecodeError, requests.exceptions.RequestException):
            verdicts = {}
        for j, product in enumerate(batch):
            verdict = verdicts.get(j + 1, "YES")
            if verdict.upper() == "NO":
                primary_no.append(product)
            else:
                is_food[product.id] = True
                records[product.id]["is_food"] = True
        if on_progress:
            on_progress("primary", min(i + batch_size, len(products)), len(products))
        if results_path:
            _write_results(results_path, records)

    if primary_no:
        print(f"Primary pass flagged {len(primary_no)} products - starting confirm pass ({confirm_model}) ...", flush=True)
    for i in range(0, len(primary_no), batch_size):
        batch = primary_no[i : i + batch_size]
        try:
            verdicts = _judge_batch([p.name or "" for p in batch], confirm_model)
        except (ValueError, json.JSONDecodeError, requests.exceptions.RequestException):
            verdicts = {}
        for j, product in enumerate(batch):
            verdict = verdicts.get(j + 1, "YES")
            is_food[product.id] = verdict.upper() != "NO"
            records[product.id]["is_food"] = is_food[product.id]
        if on_progress:
            on_progress("confirm", min(i + batch_size, len(primary_no)), len(primary_no))
        if results_path:
            _write_results(results_path, records)

    return is_food


def run_food_classification_sweep(
    model: str = DEFAULT_MODEL,
    confirm_model: str = CONFIRM_MODEL,
    batch_size: int = DEFAULT_BATCH_SIZE,
    apply: bool = False,
    results_path: Path | None = DEFAULT_RESULTS_PATH,
) -> dict:
    if not is_ollama_available(model) or not is_ollama_available(confirm_model):
        return {"skipped_ollama_unavailable": True}

    engine = create_engine(f"sqlite:///{DB_PATH}")
    with Session(engine) as session:
        product_ids = collect_matched_product_ids(session)
        print(f"Auditing {len(product_ids)} matched products - starting primary pass ({model}) ...", flush=True)
        if results_path:
            print(f"Results (updated after every batch): {results_path}", flush=True)
        progress_loggers = {"primary": make_progress_logger("primary"), "confirm": make_progress_logger("confirm")}
        _on_progress = lambda phase, done, total: progress_loggers[phase](done, total)  # noqa: E731

        results = classify_products(
            session, product_ids, model=model, confirm_model=confirm_model, batch_size=batch_size,
            on_progress=_on_progress, results_path=results_path,
        )
        non_food_ids = [pid for pid, is_food in results.items() if not is_food]
        removed = 0
        if apply and non_food_ids:
            for i in range(0, len(non_food_ids), 500):
                chunk = non_food_ids[i : i + 500]
                removed += (
                    session.query(Product)
                    .filter(Product.id.in_(chunk))
                    .delete(synchronize_session=False)
                )
            session.commit()

    return {
        "audited": len(product_ids),
        "flagged_non_food": len(non_food_ids),
        "removed": removed,
        "flagged_product_ids": non_food_ids,
    }


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--confirm-model", default=CONFIRM_MODEL)
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    parser.add_argument("--apply", action="store_true", help="delete flagged non-food products (default: report only)")
    parser.add_argument(
        "--results-path", default=str(DEFAULT_RESULTS_PATH),
        help="Where to write per-product verdicts, updated after every batch (default: %(default)s)",
    )
    args = parser.parse_args()

    result = run_food_classification_sweep(
        model=args.model, confirm_model=args.confirm_model, batch_size=args.batch_size, apply=args.apply,
        results_path=Path(args.results_path),
    )
    if result.get("skipped_ollama_unavailable"):
        print("Ollama isn't available/model isn't pulled - skipped.")
        return

    mode = "removed" if args.apply else "would remove (pass --apply to actually delete)"
    print(f"Audited {result['audited']} matched products: {result['flagged_non_food']} flagged non-food, {mode}.")
    print(f"Full per-product results: {args.results_path}")


if __name__ == "__main__":
    main()
