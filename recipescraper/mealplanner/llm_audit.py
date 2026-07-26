"""Offline LLM-based auditor for ingredient-product matches, using a locally-hosted
Ollama model (no external API calls, no per-run token cost) to catch matches the
heuristic word-overlap matcher in mealplanner.etl accepts but that don't actually make
culinary sense - the same kind of judgment call a human reviewing the shopping list
would make (this session's bug reports - "Chicken Tonight isn't white wine", "cinnamon
swirls aren't cinnamon", a baby food jar isn't spinach leaves - were all found exactly
this way, by hand). Rather than trying to hand-code every such pattern into the
matcher, this samples real generated shopping lists, asks a local LLM to judge each
(ingredient, product) pair, and routes anything it flags as wrong through the existing
correction system (mealplanner.corrections) - so a flagged pair is deleted immediately
and never re-added by a future rebuild, exactly as if a user had flagged it from the UI.

Requires Ollama running locally (https://ollama.com) with a model pulled - defaults to
qwen2.5:14b.

Defaults to report-only (nothing is corrected unless --apply is passed): tested live
against real data, the model's judgment is useful but imperfect - alongside solid
catches (a scented candle matched to "tomatoes", cat food matched to "chicken gravy"),
it also flagged a plain cut-mint product as "a ready meal" purely because its own-
brand name ("READY, SET...COOK!") contains the word "ready" - a hallucinated reason
for a wrong verdict. Review the report before running with --apply, the same way a
human-flagged correction from the UI is meant to be a considered call, not a rubber
stamp.

The prompt (_PROMPT_TEMPLATE) explicitly tells the model NOT to flag a set of
defensible real-world substitutes found via a live large-scale audit (semi-skimmed
milk for "milk", a stock cube for liquid stock of the same protein type, dark/light
soy sauce, pack-size/brand differences, an unconfirmed "large"/"skinless"/"fresh") -
without this, roughly a quarter of every audit's flags were this kind of over-strict
noise rather than a genuine matcher bug, drowning out the real signal.

Usage:
    .venv/Scripts/python.exe -m mealplanner.llm_audit --limit 200
    .venv/Scripts/python.exe -m mealplanner.llm_audit --supermarkets aldi,tesco --apply
"""

import argparse
import json
import random
import re
import sys
import time

import requests
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from mealplanner.corrections import record_correction
from mealplanner.etl import DB_PATH
from mealplanner.models import Base, Ingredient, IngredientProductAuditFlag, IngredientProductMatch, Product, Supermarket
from mealplanner.planner import build_plan_from_selection, generate_shortlist

OLLAMA_URL = "http://localhost:11434/api/chat"
DEFAULT_MODEL = "qwen2.5:14b"
DEFAULT_BATCH_SIZE = 10

# Deliberately no "format": "json" - tested live, it biases the model toward
# completing just one object instead of the full requested array. An explicit
# instruction to cover every numbered pair, followed by permissive extraction of the
# first [...] block in the raw response, proved both more complete and more reliable.
_PROMPT_TEMPLATE = """You are auditing a UK supermarket shopping-list generator. For each numbered pair below, decide whether the PRODUCT genuinely satisfies what a recipe means by the INGREDIENT - i.e. could a home cook use this product as that ingredient without changing what the dish fundamentally is?

Say NO if the product is a genuinely different food that merely mentions/contains the ingredient (a ready meal, a flavoured snack, baby food, pet food, a drink, a dessert), a different vegetable/meat/fish species (spring onion is not onion, sweet potato is not potato, salmon is not chicken), or a meat-free/plant-based substitute when the recipe didn't ask for one.

Say YES (these are NOT errors, even though the label looks different) for:
- a different fat content, processing form, or preparation of the SAME food: semi-skimmed/UHT/whole milk for "milk", spray oil for "oil", dark/light soy sauce for "soy sauce", dried herbs for a plain herb mention
- a colour or cultivar variant of the SAME vegetable: red/white/brown onion for "onion", new/baby potatoes for "potatoes" (but NOT a genuinely different vegetable like spring onion or sweet potato)
- a stock cube, pot, or powder standing in for liquid stock of the SAME protein type (a chicken stock cube for "chicken stock") - only say NO here if the protein type itself doesn't match (a beef stock cube for "chicken stock")
- a different pack size, quantity, or brand of the same food (a 6-pack of eggs for "an egg", a 5kg bag for "a small potato")
- the product simply not restating every adjective from the ingredient ("large", "skinless", "boneless", "fresh") when that's the standard default for that product

Respond with ONLY a JSON array covering ALL {n} pairs below, no other text:
[{{"index": 1, "verdict": "YES"|"NO", "reason": "<one short sentence>"}}, ...]

Pairs:
{pairs_text}
"""


def make_progress_logger(label: str):
    """Returns an on_progress(done, total) callback that prints elapsed time and a
    credible ETA (extrapolated from the observed rate so far), every call, with
    flush=True. Found live this session: every long-running Ollama sweep
    (mealplanner.food_classification_audit, this module's own --auto-triage) only ever
    printed a single line at the very end, and stdout redirected to a log file is fully
    block-buffered rather than line-buffered - together that made "is it stuck or just
    slow?" impossible to answer from the log alone for many hours at a stretch. This is
    the fix: a caller doing real per-batch work (not a quick DB-only query) should wire
    this in via judge_pairs'/classify_products' own on_progress hook rather than stay
    silent until done."""
    start = time.monotonic()

    def _on_progress(done: int, total: int) -> None:
        elapsed = time.monotonic() - start
        rate = done / elapsed if elapsed > 0 else 0
        eta = f"{(total - done) / rate / 60:.1f}m remaining" if rate > 0 else "ETA unknown"
        pct = 100 * done / total if total else 0
        print(f"[{label}] {done}/{total} ({pct:.1f}%) - elapsed {elapsed / 60:.1f}m, {eta}", flush=True)

    return _on_progress


def is_ollama_available(model: str = DEFAULT_MODEL, timeout: float = 2.0) -> bool:
    """Cheap reachability check for a caller (the Streamlit UI) that wants to show a
    friendly "start Ollama first" message instead of letting a request blow up
    mid-audit - checks the model is actually pulled, not just that Ollama is running,
    since a wrong/unpulled model tag fails in the same unhelpful way otherwise."""
    try:
        response = requests.get("http://localhost:11434/api/tags", timeout=timeout)
        response.raise_for_status()
    except requests.RequestException:
        return False
    names = {m.get("name") for m in response.json().get("models", [])}
    return model in names


def _call_ollama(prompt: str, model: str) -> str:
    response = requests.post(
        OLLAMA_URL,
        json={"model": model, "messages": [{"role": "user", "content": prompt}], "stream": False},
        timeout=180,
    )
    response.raise_for_status()
    return response.json()["message"]["content"]


def _judge_batch(pairs: list[tuple[str, str]], model: str) -> dict[int, dict]:
    """Returns {1-based index within this batch: {"verdict": ..., "reason": ...}}."""
    pairs_text = "\n".join(
        f'{i + 1}. INGREDIENT: "{ing}" | PRODUCT: "{prod}"' for i, (ing, prod) in enumerate(pairs)
    )
    prompt = _PROMPT_TEMPLATE.format(n=len(pairs), pairs_text=pairs_text)
    raw = _call_ollama(prompt, model)
    match = re.search(r"\[.*\]", raw, re.DOTALL)
    if not match:
        raise ValueError(f"No JSON array found in model response: {raw!r}")
    parsed = json.loads(match.group(0))
    return {item["index"]: item for item in parsed if "index" in item}


def judge_pairs(
    pairs: list[tuple[int, str, int, str]],
    model: str = DEFAULT_MODEL,
    batch_size: int = DEFAULT_BATCH_SIZE,
    on_progress=None,
) -> list[dict]:
    """Judges an already-collected list of (ingredient_id, ingredient_name, product_id,
    product_name) pairs - no DB access, no corrections applied, just the model's
    verdicts. Callers (the CLI's audit() below, or the Streamlit "check this shopping
    list" button) decide separately whether/how to apply anything via
    mealplanner.corrections.record_correction, since the model's judgment is useful but
    imperfect (see the module docstring) and shouldn't be auto-applied unreviewed.

    on_progress(audited_so_far, total), if given, is called after each batch - lets a
    caller show a progress indicator without this function needing to know about
    Streamlit/CLI output.

    Returns every flagged pair as {ingredient_id, product_id, ingredient_name,
    product_name, reason}."""
    flagged = []
    for batch_start in range(0, len(pairs), batch_size):
        batch = pairs[batch_start:batch_start + batch_size]
        batch_pairs = [(p[1], p[3]) for p in batch]
        try:
            verdicts = _judge_batch(batch_pairs, model)
        except (requests.RequestException, ValueError, json.JSONDecodeError):
            if on_progress:
                on_progress(min(batch_start + batch_size, len(pairs)), len(pairs))
            continue

        for i, (ingredient_id, ingredient_name, product_id, product_name) in enumerate(batch):
            verdict = verdicts.get(i + 1)
            if verdict is None or verdict.get("verdict") != "NO":
                continue
            flagged.append({
                "ingredient_id": ingredient_id, "product_id": product_id,
                "ingredient_name": ingredient_name, "product_name": product_name,
                "reason": verdict.get("reason", ""),
            })
        if on_progress:
            on_progress(min(batch_start + batch_size, len(pairs)), len(pairs))
    return flagged


def collect_candidate_pairs(
    supermarket_slugs: list[str], seeds: list[int], family_sizes: list[int],
) -> list[tuple[int, str, int, str]]:
    """Generates real shopping lists (the same way a user would) across every given
    supermarket/seed/family-size combination and returns every distinct (ingredient_id,
    ingredient_name, product_id, product_name) pair that appeared on one - the actual
    matches a user would see, not a synthetic sample."""
    seen: dict[tuple[int, int], tuple[int, str, int, str]] = {}
    for supermarket_slug in supermarket_slugs:
        for seed in seeds:
            for family_size in family_sizes:
                try:
                    slug, shortlist = generate_shortlist(
                        family_size=family_size, num_meals=14, supermarkets=[supermarket_slug],
                        seed=seed, shortlist_size=40,
                    )
                except ValueError:
                    continue
                recipe_ids = [item.recipe.id for item in shortlist][:14]
                if not recipe_ids:
                    continue
                try:
                    plan = build_plan_from_selection(recipe_ids, family_size=family_size, supermarket_slug=slug)
                except Exception:
                    continue
                for item in plan.shopping_list:
                    key = (item.ingredient_id, item.product_id)
                    if key not in seen:
                        seen[key] = (item.ingredient_id, item.ingredient_name, item.product_id, item.product_name)
    return list(seen.values())


def _confidence_band(confidence: float) -> str:
    if confidence >= 100:
        return "100"
    if confidence >= 80:
        return "80-99"
    return "below-80"


def collect_stratified_top_matches(
    supermarket_slugs: list[str], target_total: int = 18000, seed: int = 0,
) -> list[tuple[int, str, int, str]]:
    """Directly enumerates every real (ingredient, supermarket) top-match - the single
    highest-confidence candidate per ingredient per supermarket, i.e. the actual pairing
    a user would see on a real shopping list - then draws a stratified random sample
    across (supermarket, confidence-band) cells.

    Unlike collect_candidate_pairs (which only surfaces pairs lucky enough to appear in
    a randomly-generated 14-meal shortlist, and hits diminishing returns fast since the
    same popular ingredients keep reappearing across seeds), this samples directly from
    the full match space - every ingredient/supermarket combination gets a real chance
    of being audited, not just the ones that happen to show up in a sampled meal plan."""
    engine = create_engine(f"sqlite:///{DB_PATH}")
    with Session(engine) as session:
        rows = (
            session.query(
                IngredientProductMatch.ingredient_id, Ingredient.name,
                IngredientProductMatch.product_id, Product.name,
                Product.supermarket_id, IngredientProductMatch.confidence,
            )
            .join(Ingredient, Ingredient.id == IngredientProductMatch.ingredient_id)
            .join(Product, Product.id == IngredientProductMatch.product_id)
            .join(Supermarket, Supermarket.id == Product.supermarket_id)
            .filter(Supermarket.slug.in_(supermarket_slugs))
            .all()
        )

    # Reduce to the single highest-confidence match per (ingredient, supermarket).
    best: dict[tuple[int, int], tuple] = {}
    for ingredient_id, ingredient_name, product_id, product_name, supermarket_id, confidence in rows:
        key = (ingredient_id, supermarket_id)
        if key not in best or confidence > best[key][-1]:
            best[key] = (ingredient_id, ingredient_name, product_id, product_name, supermarket_id, confidence)

    strata: dict[tuple[int, str], list[tuple]] = {}
    for entry in best.values():
        supermarket_id, confidence = entry[4], entry[5]
        strata.setdefault((supermarket_id, _confidence_band(confidence)), []).append(entry)

    rng = random.Random(seed)
    total_available = sum(len(entries) for entries in strata.values())
    sample: list[tuple] = []
    for entries in strata.values():
        share = round(target_total * len(entries) / total_available) if total_available else 0
        sample.extend(rng.sample(entries, min(share, len(entries))))

    rng.shuffle(sample)
    return [(e[0], e[1], e[2], e[3]) for e in sample[:target_total]]


CONFIRM_MODEL = "qwen2.5:32b-instruct-q4_K_M"

# Per explicit user instruction, after manually reviewing a number of split-verdict
# (primary NO, confirm YES) pairs: the confirm model is almost always right when it
# reverses the primary's rejection, with one recurring exception - a flavoured yogurt
# product proposed for an ingredient that just says "yogurt"/"yoghurt" with no flavour
# of its own, where a recipe almost always means the plain/natural kind. Kept as a
# small hand-curated override rather than trusted to the confirm model, the same way
# mealplanner.etl's own curated non-food/non-match checks exist precisely for the
# patterns a general-purpose scoring/judging pass keeps getting wrong.
_YOGURT_FLAVOUR_WORDS = {
    "strawberry", "raspberry", "blueberry", "blackberry", "cherry", "vanilla",
    "toffee", "caramel", "mango", "peach", "banana", "coconut", "honey", "lemon",
    "apricot", "fruit", "forest", "rhubarb", "passionfruit", "gooseberry", "apple",
    "pineapple", "cranberry", "blackcurrant", "chocolate", "salted caramel",
}
_YOGURT_RE = re.compile(r"\byog(?:h)?urt\b", re.IGNORECASE)
_WORD_RE = re.compile(r"[a-z]+")


def _is_flavoured_yogurt_mismatch(ingredient_name: str, product_name: str) -> bool:
    """True when a plain/unflavoured "yogurt"/"yoghurt" ingredient (the recipe itself
    names no flavour) has been proposed a flavoured yogurt product - the one known
    pattern where the confirm model's YES verdict shouldn't be trusted."""
    ingredient_lower = (ingredient_name or "").lower()
    if not _YOGURT_RE.search(ingredient_lower):
        return False
    ingredient_words = set(_WORD_RE.findall(ingredient_lower))
    if ingredient_words & _YOGURT_FLAVOUR_WORDS:
        return False  # the recipe itself asked for a flavoured yogurt
    product_words = set(_WORD_RE.findall((product_name or "").lower()))
    return bool(product_words & _YOGURT_FLAVOUR_WORDS)


def triage_stratified_sample(
    target_total: int = 1500,
    primary_model: str = DEFAULT_MODEL,
    confirm_model: str = CONFIRM_MODEL,
    seed: int = 0,
    supermarket_slugs: list[str] | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> dict:
    """Automated match-quality triage, meant to run as part of every full refresh (see
    run_full_refresh.py) rather than requiring someone to remember to run an audit and
    read a report: samples target_total real (ingredient, supermarket) top-matches
    (collect_stratified_top_matches), judges each with the fast primary model, then
    re-judges only what it flagged with the slower, stronger confirm model as a tie-
    breaker - live testing this session found the two models agree on roughly 63% of
    flags, and the confirm model correctly reverses known hallucinations (e.g. a
    "READY, SET...COOK!" branded fresh-herb product misread as "a ready meal") on the
    rest.

    - Both models agree it's wrong -> auto-corrected immediately via
      mealplanner.corrections.record_correction (deletes the bad match, and persists
      the rejection so it survives a future rebuild).
    - The confirm model reverses the primary's rejection (says the match is fine) ->
      trusted and left alone, no review needed - per explicit user instruction, after
      manually reviewing a number of these the confirm model was found almost always
      right. The one known exception (_is_flavoured_yogurt_mismatch) is auto-corrected
      the same as a double-NO instead of trusted, since the confirm model keeps getting
      that specific pattern wrong.

    Returns {"audited", "auto_excluded", "auto_accepted", "skipped_ollama_unavailable"}.
    Never raises just because Ollama isn't reachable - this is one optional stage of a
    much longer refresh pipeline, and shouldn't fail the whole thing over it."""
    if not is_ollama_available(primary_model):
        return {"audited": 0, "auto_excluded": 0, "auto_accepted": 0, "skipped_ollama_unavailable": True}

    engine = create_engine(f"sqlite:///{DB_PATH}")
    # IngredientProductAuditFlag is a new table - a DB file created before this feature
    # existed won't have it yet, and unlike mealplanner.etl.reload_database this module
    # otherwise never calls create_all itself.
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        if supermarket_slugs is None:
            supermarket_slugs = [s.slug for s in session.query(Supermarket).all()]

    pairs = collect_stratified_top_matches(supermarket_slugs, target_total=target_total, seed=seed)
    print(f"Collected {len(pairs)} pairs - starting primary pass ({primary_model}) ...", flush=True)
    primary_flagged = judge_pairs(
        pairs, model=primary_model, batch_size=batch_size, on_progress=make_progress_logger("primary")
    )
    result = {
        "audited": len(pairs), "auto_excluded": 0, "auto_accepted": 0,
        "skipped_ollama_unavailable": False,
    }
    if not primary_flagged:
        return result

    print(
        f"Primary pass flagged {len(primary_flagged)} pairs - starting confirm pass ({confirm_model}) ...",
        flush=True,
    )
    # _judge_batch directly (not judge_pairs) for the confirm pass - judge_pairs only
    # returns NO verdicts, but a disputed pair's review-queue entry needs the confirm
    # model's YES reasoning too, not just whether it agreed.
    confirm_progress = make_progress_logger("confirm")
    confirm_verdicts: dict[tuple[int, int], dict] = {}
    for batch_start in range(0, len(primary_flagged), batch_size):
        batch = primary_flagged[batch_start:batch_start + batch_size]
        batch_pairs = [(item["ingredient_name"], item["product_name"]) for item in batch]
        try:
            verdicts = _judge_batch(batch_pairs, confirm_model)
        except (requests.RequestException, ValueError, json.JSONDecodeError):
            confirm_progress(min(batch_start + batch_size, len(primary_flagged)), len(primary_flagged))
            continue
        for i, item in enumerate(batch):
            verdict = verdicts.get(i + 1)
            if verdict is not None:
                confirm_verdicts[(item["ingredient_id"], item["product_id"])] = verdict
        confirm_progress(min(batch_start + batch_size, len(primary_flagged)), len(primary_flagged))

    engine = create_engine(f"sqlite:///{DB_PATH}")
    with Session(engine) as session:
        for item in primary_flagged:
            key = (item["ingredient_id"], item["product_id"])
            confirm_verdict = confirm_verdicts.get(key)
            if confirm_verdict is None:
                continue  # confirm model errored on this pair - too uncertain to act on
            confirm_says_no = confirm_verdict.get("verdict") == "NO"
            flavoured_yogurt_exception = not confirm_says_no and _is_flavoured_yogurt_mismatch(
                item["ingredient_name"], item["product_name"]
            )
            if confirm_says_no or flavoured_yogurt_exception:
                record_correction(session, item["ingredient_id"], item["product_id"])
                result["auto_excluded"] += 1
            else:
                # Confirm model reversed the primary's rejection and isn't the one known
                # exception - trusted, match left alone, nothing to do.
                result["auto_accepted"] += 1
        session.commit()

    return result


def resolve_outstanding_flags(session: Session) -> dict:
    """One-off cleanup applying triage_stratified_sample's new split-verdict policy
    (see that function's docstring) to whatever IngredientProductAuditFlag rows were
    still outstanding when the policy changed - since new runs no longer create these,
    without this they'd sit in the Streamlit review queue forever. Each flag's own
    already-recorded reasons are enough to decide it (no new Ollama calls needed): the
    confirm model's original YES is trusted (match kept, flag just deleted) unless it's
    the flavoured-yogurt exception, in which case the match is corrected out the same
    as a fresh double-NO would be. Returns {"auto_accepted", "auto_excluded"}."""
    result = {"auto_accepted": 0, "auto_excluded": 0}
    for flag in session.query(IngredientProductAuditFlag).all():
        if _is_flavoured_yogurt_mismatch(flag.ingredient.name, flag.product.name):
            record_correction(session, flag.ingredient_id, flag.product_id)
            result["auto_excluded"] += 1
        else:
            result["auto_accepted"] += 1
        session.delete(flag)
    session.commit()
    return result


def audit(
    supermarket_slugs: list[str] | None = None,
    seeds: list[int] | None = None,
    family_sizes: list[int] | None = None,
    model: str = DEFAULT_MODEL,
    batch_size: int = DEFAULT_BATCH_SIZE,
    limit: int | None = None,
    apply: bool = False,
    stratified_target: int | None = None,
    stratified_seed: int = 0,
) -> list[dict]:
    """Runs the full audit and returns every flagged pair as
    {ingredient_name, product_name, reason, corrected: bool}.

    stratified_target switches sampling mode: instead of collect_candidate_pairs'
    random-shopping-list sampling, it draws a stratified random sample of
    stratified_target real (ingredient, supermarket) top-matches directly from the
    match table - see collect_stratified_top_matches."""
    engine = create_engine(f"sqlite:///{DB_PATH}")
    with Session(engine) as session:
        if supermarket_slugs is None:
            supermarket_slugs = [s.slug for s in session.query(Supermarket).all()]

    if stratified_target is not None:
        pairs = collect_stratified_top_matches(supermarket_slugs, target_total=stratified_target, seed=stratified_seed)
    else:
        seeds = seeds or [1, 2, 3]
        family_sizes = family_sizes or [4]
        pairs = collect_candidate_pairs(supermarket_slugs, seeds, family_sizes)
    if limit is not None:
        pairs = pairs[:limit]
    print(f"Collected {len(pairs)} distinct (ingredient, product) pairs to audit", flush=True)

    flagged = judge_pairs(pairs, model=model, batch_size=batch_size, on_progress=make_progress_logger("audit"))
    for item in flagged:
        print(f"  FLAGGED: {item['ingredient_name']!r} -> {item['product_name']!r} ({item['reason']})")
        item["corrected"] = False

    if apply:
        engine = create_engine(f"sqlite:///{DB_PATH}")
        with Session(engine) as session:
            for item in flagged:
                record_correction(session, item["ingredient_id"], item["product_id"])
                item["corrected"] = True
            session.commit()

    return flagged


def main() -> None:
    # Redirecting stdout to a file on Windows defaults to the cp1252 console codepage,
    # which can't encode ingredient names containing e.g. a Unicode fraction slash
    # ("1⁄2 tsp") - that crashed a real run mid-report, after every pair had already
    # been judged, losing the tail of the report and the final summary line.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--supermarkets", help="Comma-separated slugs (default: all)")
    parser.add_argument("--seeds", default="1,2,3", help="Comma-separated random seeds (default: 1,2,3)")
    parser.add_argument("--family-sizes", default="4", help="Comma-separated family sizes (default: 4)")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Ollama model tag (default: {DEFAULT_MODEL})")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    parser.add_argument("--limit", type=int, default=None, help="Cap total pairs audited (useful for a quick test run)")
    parser.add_argument(
        "--stratified", type=int, default=None,
        help="Sample this many real (ingredient, supermarket) top-matches directly from the match table, "
        "stratified across supermarket/confidence bands, instead of the default random-shopping-list "
        "sampling - use for much broader coverage (see collect_stratified_top_matches).",
    )
    parser.add_argument("--stratified-seed", type=int, default=0)
    parser.add_argument(
        "--apply", action="store_true",
        help="Apply flagged corrections (default: report only, nothing is changed - review the model's "
        "reasoning first, it isn't always right, see the module docstring)",
    )
    parser.add_argument(
        "--auto-triage", action="store_true",
        help="Run triage_stratified_sample instead of the report-only audit: a fast primary-model pass "
        "flags candidates, a slower confirm-model pass decides them - both models agreeing it's wrong "
        "auto-corrects it, the confirm model reversing the primary auto-accepts it (except the known "
        "flavoured-yogurt exception, see _is_flavoured_yogurt_mismatch). Meant for the automated "
        "refresh pipeline (run_full_refresh.py), not everyday manual use.",
    )
    parser.add_argument("--confirm-model", default=CONFIRM_MODEL, help=f"--auto-triage's confirm model (default: {CONFIRM_MODEL})")
    args = parser.parse_args()

    if args.auto_triage:
        result = triage_stratified_sample(
            target_total=args.stratified or 1500,
            primary_model=args.model,
            confirm_model=args.confirm_model,
            seed=args.stratified_seed,
            supermarket_slugs=args.supermarkets.split(",") if args.supermarkets else None,
            batch_size=args.batch_size,
        )
        if result["skipped_ollama_unavailable"]:
            print("Ollama isn't reachable - skipping the audit triage step.")
        else:
            print(
                f"Audited {result['audited']} pairs: {result['auto_excluded']} auto-corrected, "
                f"{result['auto_accepted']} auto-accepted (confirm model trusted over primary)."
            )
        return

    flagged = audit(
        supermarket_slugs=args.supermarkets.split(",") if args.supermarkets else None,
        seeds=[int(s) for s in args.seeds.split(",")],
        family_sizes=[int(s) for s in args.family_sizes.split(",")],
        model=args.model,
        batch_size=args.batch_size,
        limit=args.limit,
        apply=args.apply,
        stratified_target=args.stratified,
        stratified_seed=args.stratified_seed,
    )
    print(f"\n{len(flagged)} pairs flagged" + (" and corrected" if args.apply else " (report only - nothing corrected, pass --apply to correct)"))


if __name__ == "__main__":
    main()
