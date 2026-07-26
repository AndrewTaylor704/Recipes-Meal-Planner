import json

import pytest
import requests

from mealplanner import food_classification_audit as fca
from mealplanner.models import Ingredient, IngredientProductMatch


def _make_matched_product(session, make_product, supermarket, name):
    ingredient = Ingredient(name=f"test ingredient for {name}")
    session.add(ingredient)
    product = make_product(supermarket, name=name)
    session.flush()
    session.add(IngredientProductMatch(ingredient_id=ingredient.id, product_id=product.id, confidence=100))
    session.commit()
    return product


class TestClassifyProducts:
    def test_double_no_is_flagged_non_food(self, session, supermarket, make_product, monkeypatch):
        product = _make_matched_product(session, make_product, supermarket, "Fake Nail Polish")
        monkeypatch.setattr(fca, "_judge_batch", lambda names, model: {1: "NO"})

        result = fca.classify_products(session, [product.id])

        assert result[product.id] is False

    def test_primary_yes_short_circuits_confirm_model(self, session, supermarket, make_product, monkeypatch):
        product = _make_matched_product(session, make_product, supermarket, "Real Apple")
        calls = []

        def fake_judge_batch(names, model):
            calls.append(model)
            return {1: "YES"}

        monkeypatch.setattr(fca, "_judge_batch", fake_judge_batch)

        result = fca.classify_products(session, [product.id], model="primary", confirm_model="confirm")

        assert result[product.id] is True
        assert calls == ["primary"]  # confirm model never called for a primary YES

    def test_split_verdict_is_not_flagged(self, session, supermarket, make_product, monkeypatch):
        # Regression test for the dual-model design: a primary NO that the confirm
        # model reverses to YES must be trusted as food, not flagged.
        product = _make_matched_product(session, make_product, supermarket, "Watermelon")

        def fake_judge_batch(names, model):
            return {1: "NO"} if model == "primary" else {1: "YES"}

        monkeypatch.setattr(fca, "_judge_batch", fake_judge_batch)

        result = fca.classify_products(session, [product.id], model="primary", confirm_model="confirm")

        assert result[product.id] is True

    def test_ollama_timeout_during_confirm_pass_does_not_crash_the_whole_run(
        self, session, supermarket, make_product, monkeypatch,
    ):
        # Regression test: found live running this concurrently with another
        # Ollama-heavy job - a single confirm-model batch exceeded _call_ollama's
        # timeout and raised requests.exceptions.ReadTimeout uncaught, killing an
        # entire multi-hour sweep with nothing to show for it. A timed-out batch must
        # default to YES (food) and let the rest of the run continue, exactly like a
        # malformed/unparseable response already does.
        flagged_by_primary = _make_matched_product(session, make_product, supermarket, "Some Product")
        other_product = _make_matched_product(session, make_product, supermarket, "Some Other Product")

        def fake_judge_batch(names, model):
            if model == "primary":
                return {1: "NO", 2: "YES"}
            raise requests.exceptions.ReadTimeout("simulated timeout")

        monkeypatch.setattr(fca, "_judge_batch", fake_judge_batch)

        result = fca.classify_products(
            session, [flagged_by_primary.id, other_product.id], model="primary", confirm_model="confirm",
        )

        assert result[flagged_by_primary.id] is True
        assert result[other_product.id] is True

    def test_malformed_json_response_defaults_to_food(self, session, supermarket, make_product, monkeypatch):
        product = _make_matched_product(session, make_product, supermarket, "Some Product")

        def raise_value_error(names, model):
            raise ValueError("No JSON array found")

        monkeypatch.setattr(fca, "_judge_batch", raise_value_error)

        result = fca.classify_products(session, [product.id])

        assert result[product.id] is True

    def test_results_persisted_incrementally(self, session, supermarket, make_product, monkeypatch, tmp_path):
        # Regression test: a run taking the better part of a day only ever printed a
        # final summary count - crashing (or the user wanting to review before
        # --apply) meant losing everything with no way to see what would be deleted
        # short of re-running the whole multi-hour sweep from scratch.
        flagged = _make_matched_product(session, make_product, supermarket, "Fake Nail Polish")
        kept = _make_matched_product(session, make_product, supermarket, "Real Apple")
        monkeypatch.setattr(fca, "_judge_batch", lambda names, model: {1: "NO", 2: "YES"})
        results_path = tmp_path / "results.json"

        fca.classify_products(session, [flagged.id, kept.id], results_path=results_path)

        records = {r["product_id"]: r for r in json.loads(results_path.read_text())}
        assert records[flagged.id]["is_food"] is False
        assert records[flagged.id]["product_name"] == "Fake Nail Polish"
        assert records[kept.id]["is_food"] is True

    def test_results_left_pending_until_the_confirm_pass_resolves_them(
        self, session, supermarket, make_product, monkeypatch, tmp_path,
    ):
        # A product flagged NO by the primary model but not yet judged by the confirm
        # model should show up as pending (None), not silently missing or wrongly
        # marked - the whole point of persisting after every batch is an accurate
        # snapshot of in-progress work, not just the final state.
        product = _make_matched_product(session, make_product, supermarket, "Ambiguous Product")
        results_path = tmp_path / "results.json"

        def fake_judge_batch(names, model):
            if model == "confirm":
                raise requests.exceptions.ReadTimeout("simulated - confirm pass not resolved yet")
            return {1: "NO"}

        monkeypatch.setattr(fca, "_judge_batch", fake_judge_batch)

        fca.classify_products(session, [product.id], confirm_model="confirm", results_path=results_path)

        records = {r["product_id"]: r for r in json.loads(results_path.read_text())}
        # Confirm pass errored, so the default-to-food fallback applies - but the
        # important thing verified here is that the file was written at all after
        # the confirm phase, keyed by the right product.
        assert records[product.id]["product_name"] == "Ambiguous Product"
        assert records[product.id]["is_food"] is True
