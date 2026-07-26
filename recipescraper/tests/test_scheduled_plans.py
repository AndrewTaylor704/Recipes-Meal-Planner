import pytest

from mealplanner import scheduled_plans
from mealplanner.scheduled_plans import ScheduledPlanState, delete_scheduled_plan, load_scheduled_plan, save_scheduled_plan


@pytest.fixture(autouse=True)
def isolated_plans_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(scheduled_plans, "SCHEDULED_PLANS_DIR", tmp_path / "scheduled_plans")


class TestScheduledPlanRoundTrip:
    def test_save_then_load_returns_equivalent_state(self):
        state = ScheduledPlanState(
            recipe_ids=[1, 2, 3], family_size=4, supermarket_slug="aldi",
            dietary_filters={"vegetarian": True}, excluded_ingredients=["lamb"],
            cuisine_requests={"italian": 1},
        )

        save_scheduled_plan(state)
        loaded = load_scheduled_plan(state.id)

        assert loaded == state

    def test_each_state_gets_a_distinct_id_by_default(self):
        state1 = ScheduledPlanState(recipe_ids=[1], family_size=4, supermarket_slug="aldi")
        state2 = ScheduledPlanState(recipe_ids=[1], family_size=4, supermarket_slug="aldi")

        assert state1.id != state2.id

    def test_load_unknown_id_returns_none(self):
        assert load_scheduled_plan("does-not-exist") is None

    def test_load_corrupt_file_returns_none(self, tmp_path):
        scheduled_plans.SCHEDULED_PLANS_DIR.mkdir(parents=True, exist_ok=True)
        (scheduled_plans.SCHEDULED_PLANS_DIR / "broken.json").write_text("not json", encoding="utf-8")

        assert load_scheduled_plan("broken") is None

    def test_delete_removes_the_file(self):
        state = ScheduledPlanState(recipe_ids=[1], family_size=4, supermarket_slug="aldi")
        save_scheduled_plan(state)

        delete_scheduled_plan(state.id)

        assert load_scheduled_plan(state.id) is None

    def test_delete_unknown_id_does_not_raise(self):
        delete_scheduled_plan("does-not-exist")

    def test_updating_recipe_ids_and_resaving_overwrites(self):
        state = ScheduledPlanState(recipe_ids=[1, 2], family_size=4, supermarket_slug="aldi")
        save_scheduled_plan(state)

        state.recipe_ids = [1, 99]
        save_scheduled_plan(state)

        assert load_scheduled_plan(state.id).recipe_ids == [1, 99]
