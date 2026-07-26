import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from mealplanner import llm_audit
from mealplanner.models import (
    Base, Ingredient, IngredientProductAuditFlag, IngredientProductMatch, PriceObservation, Product, Supermarket,
)


class TestJudgeBatch:
    def test_parses_a_clean_json_array(self, monkeypatch):
        monkeypatch.setattr(
            llm_audit, "_call_ollama",
            lambda prompt, model: json.dumps([
                {"index": 1, "verdict": "YES", "reason": "same food"},
                {"index": 2, "verdict": "NO", "reason": "different food"},
            ]),
        )

        result = llm_audit._judge_batch([("onion", "Morrisons Onions"), ("cinnamon", "Cinnamon Swirls")], "model")

        assert result[1]["verdict"] == "YES"
        assert result[2]["verdict"] == "NO"

    def test_extracts_the_array_from_surrounding_prose(self, monkeypatch):
        # Models don't always follow "respond with ONLY the array" - extraction should
        # tolerate leading/trailing text around the JSON block.
        monkeypatch.setattr(
            llm_audit, "_call_ollama",
            lambda prompt, model: 'Here is my answer:\n[{"index": 1, "verdict": "YES", "reason": "ok"}]\nHope that helps!',
        )

        result = llm_audit._judge_batch([("onion", "Morrisons Onions")], "model")

        assert result[1]["verdict"] == "YES"

    def test_no_json_array_in_response_raises(self, monkeypatch):
        monkeypatch.setattr(llm_audit, "_call_ollama", lambda prompt, model: "I'm not sure how to answer that.")

        with pytest.raises(ValueError, match="No JSON array"):
            llm_audit._judge_batch([("onion", "Morrisons Onions")], "model")


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = tmp_path / "test.db"
    monkeypatch.setattr(llm_audit, "DB_PATH", path)
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    return path


def _seed_one_bad_match(db_path, ingredient_name="cinnamon", product_name="Market Street Cinnamon Swirls"):
    engine = create_engine(f"sqlite:///{db_path}")
    with Session(engine) as session:
        supermarket = Supermarket(slug="testmart", name="TestMart")
        session.add(supermarket)
        session.flush()
        ingredient = Ingredient(name=ingredient_name)
        session.add(ingredient)
        session.flush()
        product = Product(
            supermarket_id=supermarket.id, external_id="1", name=product_name,
            url="https://example.com/p",
        )
        session.add(product)
        session.flush()
        product.price_observations.append(PriceObservation(price=1.99))
        session.add(IngredientProductMatch(ingredient=ingredient, product=product, confidence=90))
        session.commit()
        return ingredient.id, product.id


def _seed_matches(db_path, entries):
    """entries: list of (ingredient_name, supermarket_slug, product_name, confidence).
    Returns a dict mapping (ingredient_name, supermarket_slug) -> (ingredient_id, product_id)
    for the highest-confidence row seeded under that key."""
    engine = create_engine(f"sqlite:///{db_path}")
    with Session(engine) as session:
        ingredients = {}
        supermarkets = {}
        best = {}
        for ingredient_name, supermarket_slug, product_name, confidence in entries:
            if ingredient_name not in ingredients:
                ingredient = Ingredient(name=ingredient_name)
                session.add(ingredient)
                session.flush()
                ingredients[ingredient_name] = ingredient
            if supermarket_slug not in supermarkets:
                supermarket = Supermarket(slug=supermarket_slug, name=supermarket_slug)
                session.add(supermarket)
                session.flush()
                supermarkets[supermarket_slug] = supermarket
            product = Product(
                supermarket_id=supermarkets[supermarket_slug].id, external_id=product_name,
                name=product_name, url="https://example.com/p",
            )
            session.add(product)
            session.flush()
            session.add(IngredientProductMatch(
                ingredient=ingredients[ingredient_name], product=product, confidence=confidence,
            ))
            key = (ingredient_name, supermarket_slug)
            if key not in best or confidence > best[key][1]:
                best[key] = (ingredients[ingredient_name].id, confidence, product.id)
        session.commit()
        return {key: (v[0], v[2]) for key, v in best.items()}


class TestCollectStratifiedTopMatches:
    def test_picks_the_highest_confidence_match_per_ingredient_and_supermarket(self, db_path):
        expected = _seed_matches(db_path, [
            ("onion", "testmart", "Cheap Onion", 40),
            ("onion", "testmart", "Best Match Onion", 95),
        ])
        ingredient_id, product_id = expected[("onion", "testmart")]

        pairs = llm_audit.collect_stratified_top_matches(["testmart"], target_total=10)

        assert pairs == [(ingredient_id, "onion", product_id, "Best Match Onion")]

    def test_respects_target_total_cap(self, db_path):
        entries = [(f"ingredient{i}", "testmart", f"Product {i}", 90) for i in range(20)]
        _seed_matches(db_path, entries)

        pairs = llm_audit.collect_stratified_top_matches(["testmart"], target_total=5)

        assert len(pairs) <= 5

    def test_same_seed_is_deterministic(self, db_path):
        entries = [(f"ingredient{i}", "testmart", f"Product {i}", 90) for i in range(20)]
        _seed_matches(db_path, entries)

        first = llm_audit.collect_stratified_top_matches(["testmart"], target_total=5, seed=42)
        second = llm_audit.collect_stratified_top_matches(["testmart"], target_total=5, seed=42)

        assert first == second


class TestTriageStratifiedSample:
    def test_ollama_unavailable_skips_cleanly(self, monkeypatch, db_path):
        monkeypatch.setattr(llm_audit, "is_ollama_available", lambda *a, **k: False)

        result = llm_audit.triage_stratified_sample(supermarket_slugs=["testmart"])

        assert result == {
            "audited": 0, "auto_excluded": 0, "auto_accepted": 0, "skipped_ollama_unavailable": True,
        }

    def test_double_no_auto_corrects_and_deletes_the_match(self, monkeypatch, db_path):
        ingredient_id, product_id = _seed_one_bad_match(db_path)
        monkeypatch.setattr(llm_audit, "is_ollama_available", lambda *a, **k: True)
        monkeypatch.setattr(
            llm_audit, "collect_stratified_top_matches",
            lambda *a, **k: [(ingredient_id, "cinnamon", product_id, "Market Street Cinnamon Swirls")],
        )
        monkeypatch.setattr(
            llm_audit, "_judge_batch",
            lambda pairs, model: {1: {"verdict": "NO", "reason": f"wrong per {model}"}},
        )

        result = llm_audit.triage_stratified_sample(supermarket_slugs=["testmart"])

        assert result["auto_excluded"] == 1
        assert result["auto_accepted"] == 0
        engine = create_engine(f"sqlite:///{db_path}")
        with Session(engine) as session:
            assert session.query(IngredientProductMatch).filter_by(ingredient_id=ingredient_id).count() == 0

    def test_split_verdict_trusts_the_confirm_model_and_keeps_the_match(self, monkeypatch, db_path):
        # Per explicit user instruction: after manually reviewing a number of these,
        # the confirm model reversing the primary's rejection is almost always right,
        # so this should just be trusted (match kept, nothing flagged) rather than
        # routed to a human review queue.
        ingredient_id, product_id = _seed_one_bad_match(db_path)
        monkeypatch.setattr(llm_audit, "is_ollama_available", lambda *a, **k: True)
        monkeypatch.setattr(
            llm_audit, "collect_stratified_top_matches",
            lambda *a, **k: [(ingredient_id, "cinnamon", product_id, "Market Street Cinnamon Swirls")],
        )

        def fake_judge_batch(pairs, model):
            if model == llm_audit.DEFAULT_MODEL:
                return {1: {"verdict": "NO", "reason": "looks like pastries"}}
            return {1: {"verdict": "YES", "reason": "cut cinnamon swirls are fine"}}

        monkeypatch.setattr(llm_audit, "_judge_batch", fake_judge_batch)

        result = llm_audit.triage_stratified_sample(supermarket_slugs=["testmart"])

        assert result["auto_excluded"] == 0
        assert result["auto_accepted"] == 1
        engine = create_engine(f"sqlite:///{db_path}")
        with Session(engine) as session:
            assert session.query(IngredientProductMatch).filter_by(ingredient_id=ingredient_id).count() == 1

    def test_flavoured_yogurt_exception_is_auto_corrected_not_trusted(self, monkeypatch, db_path):
        # Regression test for the one known exception: the confirm model reversing the
        # primary's rejection shouldn't be trusted when a plain "yogurt" ingredient has
        # been proposed a flavoured yogurt product - the recipe almost always means
        # plain/natural.
        ingredient_id, product_id = _seed_one_bad_match(db_path, ingredient_name="yogurt")
        monkeypatch.setattr(llm_audit, "is_ollama_available", lambda *a, **k: True)
        monkeypatch.setattr(
            llm_audit, "collect_stratified_top_matches",
            lambda *a, **k: [(ingredient_id, "yogurt", product_id, "Muller Corner Strawberry Yogurt")],
        )

        def fake_judge_batch(pairs, model):
            if model == llm_audit.DEFAULT_MODEL:
                return {1: {"verdict": "NO", "reason": "flavoured, not plain"}}
            return {1: {"verdict": "YES", "reason": "still yogurt"}}

        monkeypatch.setattr(llm_audit, "_judge_batch", fake_judge_batch)

        result = llm_audit.triage_stratified_sample(supermarket_slugs=["testmart"])

        assert result["auto_excluded"] == 1
        assert result["auto_accepted"] == 0
        engine = create_engine(f"sqlite:///{db_path}")
        with Session(engine) as session:
            assert session.query(IngredientProductMatch).filter_by(ingredient_id=ingredient_id).count() == 0

    def test_no_primary_flags_does_nothing(self, monkeypatch, db_path):
        ingredient_id, product_id = _seed_one_bad_match(db_path)
        monkeypatch.setattr(llm_audit, "is_ollama_available", lambda *a, **k: True)
        monkeypatch.setattr(
            llm_audit, "collect_stratified_top_matches",
            lambda *a, **k: [(ingredient_id, "cinnamon", product_id, "Market Street Cinnamon Swirls")],
        )
        monkeypatch.setattr(
            llm_audit, "_judge_batch",
            lambda pairs, model: {1: {"verdict": "YES", "reason": "fine"}},
        )

        result = llm_audit.triage_stratified_sample(supermarket_slugs=["testmart"])

        assert result == {
            "audited": 1, "auto_excluded": 0, "auto_accepted": 0, "skipped_ollama_unavailable": False,
        }


class TestAudit:
    def test_report_only_by_default_does_not_apply_corrections(self, monkeypatch, db_path):
        ingredient_id, product_id = _seed_one_bad_match(db_path)

        monkeypatch.setattr(
            llm_audit, "collect_candidate_pairs",
            lambda *a, **k: [(ingredient_id, "cinnamon", product_id, "Market Street Cinnamon Swirls")],
        )
        monkeypatch.setattr(
            llm_audit, "_judge_batch",
            lambda pairs, model: {1: {"verdict": "NO", "reason": "these are pastries, not cinnamon"}},
        )

        flagged = llm_audit.audit(supermarket_slugs=["testmart"])

        assert len(flagged) == 1
        assert flagged[0]["corrected"] is False
        engine = create_engine(f"sqlite:///{db_path}")
        with Session(engine) as session:
            assert session.query(IngredientProductMatch).filter_by(ingredient_id=ingredient_id).count() == 1

    def test_apply_flag_applies_the_correction(self, monkeypatch, db_path):
        ingredient_id, product_id = _seed_one_bad_match(db_path)

        monkeypatch.setattr(
            llm_audit, "collect_candidate_pairs",
            lambda *a, **k: [(ingredient_id, "cinnamon", product_id, "Market Street Cinnamon Swirls")],
        )
        monkeypatch.setattr(
            llm_audit, "_judge_batch",
            lambda pairs, model: {1: {"verdict": "NO", "reason": "these are pastries, not cinnamon"}},
        )

        flagged = llm_audit.audit(supermarket_slugs=["testmart"], apply=True)

        assert flagged[0]["corrected"] is True
        engine = create_engine(f"sqlite:///{db_path}")
        with Session(engine) as session:
            assert session.query(IngredientProductMatch).filter_by(ingredient_id=ingredient_id).count() == 0


class TestResolveOutstandingFlags:
    # Per explicit user instruction: applies the new split-verdict policy to whatever
    # IngredientProductAuditFlag rows were already sitting in the review queue when the
    # policy changed, so they don't need a human to work through them one by one.
    def test_ordinary_flag_is_accepted_and_the_match_kept(self, db_path):
        ingredient_id, product_id = _seed_one_bad_match(db_path)
        engine = create_engine(f"sqlite:///{db_path}")
        with Session(engine) as session:
            session.add(IngredientProductAuditFlag(
                ingredient_id=ingredient_id, product_id=product_id,
                reason_primary="looks like pastries", reason_secondary="cut cinnamon swirls are fine",
            ))
            session.commit()

            result = llm_audit.resolve_outstanding_flags(session)

            assert result == {"auto_accepted": 1, "auto_excluded": 0}
            assert session.query(IngredientProductAuditFlag).count() == 0
            assert session.query(IngredientProductMatch).filter_by(ingredient_id=ingredient_id).count() == 1

    def test_flavoured_yogurt_flag_is_excluded_and_the_match_removed(self, db_path):
        ingredient_id, product_id = _seed_one_bad_match(
            db_path, ingredient_name="yogurt", product_name="Muller Corner Strawberry Yogurt",
        )
        engine = create_engine(f"sqlite:///{db_path}")
        with Session(engine) as session:
            session.add(IngredientProductAuditFlag(
                ingredient_id=ingredient_id, product_id=product_id,
                reason_primary="flavoured, not plain", reason_secondary="still yogurt",
            ))
            session.commit()

            result = llm_audit.resolve_outstanding_flags(session)

            assert result == {"auto_accepted": 0, "auto_excluded": 1}
            assert session.query(IngredientProductAuditFlag).count() == 0
            assert session.query(IngredientProductMatch).filter_by(ingredient_id=ingredient_id).count() == 0
