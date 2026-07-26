"""Reports, per recipe source, what fraction of the ingredients actually used in a
real recipe have zero product matches anywhere - the "no-match" problem (distinct from
the wrong-match problem mealplanner.llm_audit deals with). Meant to be re-run after
each fix in the no-match investigation to show the rate moving, the same query used
to find archanaskitchen's language-contamination bug and the shared parser's gaps.

Usage:
    .venv/Scripts/python.exe -m mealplanner.match_coverage
"""

import argparse
import random
import sys

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from mealplanner.etl import DB_PATH
from mealplanner.models import Ingredient, IngredientProductMatch, Recipe, RecipeIngredient


def coverage_by_source(session: Session) -> dict[str, dict]:
    """{source: {"total_used": int, "unmatched": int, "rate": float}}, sorted by
    caller as needed - a source with zero used ingredients (shouldn't happen in
    practice) is simply omitted rather than dividing by zero."""
    matched_ids = {row[0] for row in session.query(IngredientProductMatch.ingredient_id).distinct().all()}

    used_by_source: dict[str, set[int]] = {}
    rows = (
        session.query(Recipe.source, RecipeIngredient.ingredient_id)
        .join(RecipeIngredient, RecipeIngredient.recipe_id == Recipe.id)
        .distinct()
        .all()
    )
    for source, ingredient_id in rows:
        used_by_source.setdefault(source, set()).add(ingredient_id)

    result = {}
    for source, ids in used_by_source.items():
        if not ids:
            continue
        unmatched = len(ids - matched_ids)
        result[source] = {
            "total_used": len(ids), "unmatched": unmatched, "rate": unmatched / len(ids),
        }
    return result


def sample_unmatched_stratified_by_source(
    session: Session, target_total: int = 800, seed: int = 0,
) -> list[tuple[str, str]]:
    """Samples unmatched-but-used ingredient names, giving every recipe source a
    fair, roughly equal share of the sample instead of plain random sampling -
    which just reflects each source's raw volume and lets a big source like
    archanaskitchen/bbcgoodfood drown out a small source's own patterns.

    Sources are allocated by max-min fairness: split target_total evenly across
    the sources still short of their available unmatched count, then repeat with
    whatever's left over among the sources that still have more to give, until
    the target is met or every source is exhausted.

    Returns a list of (source, ingredient_name) tuples, shuffled."""
    matched_ids = {row[0] for row in session.query(IngredientProductMatch.ingredient_id).distinct().all()}

    used_by_source: dict[str, set[int]] = {}
    rows = (
        session.query(Recipe.source, RecipeIngredient.ingredient_id)
        .join(RecipeIngredient, RecipeIngredient.recipe_id == Recipe.id)
        .distinct()
        .all()
    )
    for source, ingredient_id in rows:
        used_by_source.setdefault(source, set()).add(ingredient_id)

    unmatched_by_source = {
        source: sorted(ids - matched_ids) for source, ids in used_by_source.items()
    }
    unmatched_by_source = {source: ids for source, ids in unmatched_by_source.items() if ids}
    if not unmatched_by_source:
        return []

    shares: dict[str, int] = dict.fromkeys(unmatched_by_source, 0)
    active_sources = list(unmatched_by_source.keys())
    remaining_target = target_total
    while remaining_target > 0 and active_sources:
        equal_share = max(1, remaining_target // len(active_sources))
        exhausted = []
        for source in active_sources:
            available = len(unmatched_by_source[source]) - shares[source]
            take = min(equal_share, available, remaining_target)
            shares[source] += take
            remaining_target -= take
            if take >= available:
                exhausted.append(source)
            if remaining_target <= 0:
                break
        if not exhausted:
            break
        for source in exhausted:
            active_sources.remove(source)

    rng = random.Random(seed)
    sample_ids: list[tuple[str, int]] = []
    for source, count in shares.items():
        if count <= 0:
            continue
        chosen = rng.sample(unmatched_by_source[source], count)
        sample_ids.extend((source, ingredient_id) for ingredient_id in chosen)
    rng.shuffle(sample_ids)

    names = {
        row.id: row.name
        for row in session.query(Ingredient).filter(Ingredient.id.in_({i for _, i in sample_ids})).all()
    }
    return [(source, names[ingredient_id]) for source, ingredient_id in sample_ids if ingredient_id in names]


def main() -> None:
    # Ingredient names can contain Unicode fraction characters (e.g. "⅛") that
    # Windows' default console codepage (cp1252) can't encode - crashing print() rather
    # than the actual sampling logic. Only reconfigure when the stream supports it (a
    # redirected-to-file stdout still has it; some test/CI harnesses replace stdout with
    # an object that doesn't).
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--sample", type=int, default=0,
        help="print a stratified-by-source sample of this many unmatched ingredient names instead of the coverage table",
    )
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()

    engine = create_engine(f"sqlite:///{DB_PATH}")
    with Session(engine) as session:
        if args.sample:
            sample = sample_unmatched_stratified_by_source(session, target_total=args.sample, seed=args.seed)
            for source, name in sample:
                print(f"{source:25s} {name}")
            return
        coverage = coverage_by_source(session)

    print(f"{'source':25s} {'total used':>10s} {'unmatched':>10s} {'rate':>7s}")
    for source, stats in sorted(coverage.items(), key=lambda kv: -kv[1]["total_used"]):
        print(f"{source:25s} {stats['total_used']:>10d} {stats['unmatched']:>10d} {stats['rate']*100:>6.1f}%")


if __name__ == "__main__":
    main()
