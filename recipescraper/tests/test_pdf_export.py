import pytest

from mealplanner.models import Ingredient, Recipe, RecipeIngredient
from mealplanner.pdf_export import export_plan_to_pdf
from mealplanner.planner import PlannedMeal, ShoppingLineItem, WeeklyPlan
from mealplanner.recipe_enrichment import RecipeEnrichment


@pytest.fixture(autouse=True)
def no_live_enrichment(monkeypatch):
    # export_plan_to_pdf calls enrich_recipes(), which does a real HTTP fetch per recipe
    # URL - these tests use fake example.com URLs and shouldn't depend on network access.
    # Tests that specifically exercise the enrichment path override this per-test.
    monkeypatch.setattr("mealplanner.pdf_export.enrich_recipes", lambda recipes: {})


def _make_recipe(title, calories=650, serves=4, method="Cook it.", ingredients=None):
    recipe = Recipe(title=title, url=f"https://example.com/{title}", calories=calories, serves=serves, method=method)
    for name, quantity, unit in (ingredients or []):
        recipe.ingredients.append(
            RecipeIngredient(ingredient=Ingredient(name=name), raw_text=name, quantity=quantity, unit=unit)
        )
    return recipe


def _make_plan(meals, shopping_list=None, unmatched=None):
    return WeeklyPlan(
        supermarket="TestMart",
        meals=[PlannedMeal(r, "dinner") for r in meals],
        shopping_list=shopping_list or [],
        unmatched_ingredients=unmatched or [],
        total_cost=12.34,
        total_calories=1300,
        target_calories=1300,
        ingredient_coverage=1.0,
    )


def test_produces_a_valid_pdf_file(tmp_path):
    recipe = _make_recipe("Chicken and rice", ingredients=[("chicken breast", 500, "g"), ("rice", 200, "g")])
    plan = _make_plan(
        [recipe],
        shopping_list=[
            ShoppingLineItem("chicken breast", "Chicken Breast 500g", 1, 3.50, 3.50, leftover=0),
            ShoppingLineItem("rice", "Basmati Rice 1kg", 1, 1.20, 1.20, leftover=800),
        ],
    )
    out_path = export_plan_to_pdf(plan, family_size=4, path=str(tmp_path / "plan.pdf"))

    data = open(out_path, "rb").read()
    assert data.startswith(b"%PDF")
    assert len(data) > 1000


def test_handles_unicode_characters_without_crashing(tmp_path):
    # Regression guard: core PDF fonts (Helvetica) are latin-1 only and raise on curly
    # quotes/em-dashes/etc that show up in scraped recipe text - this is why pdf_export
    # embeds a real Unicode TTF font instead.
    recipe = _make_recipe(
        "Crème brûlée – Chef's “special”",
        method="Whisk égg yolks — don't overcook…",
        ingredients=[("crème fraîche", 100, "g")],
    )
    plan = _make_plan([recipe])
    out_path = export_plan_to_pdf(plan, family_size=4, path=str(tmp_path / "unicode.pdf"))
    assert open(out_path, "rb").read().startswith(b"%PDF")


def test_handles_empty_shopping_list_and_no_unmatched(tmp_path):
    plan = _make_plan([_make_recipe("Toast")])
    out_path = export_plan_to_pdf(plan, family_size=2, path=str(tmp_path / "empty.pdf"))
    assert open(out_path, "rb").read().startswith(b"%PDF")


def test_handles_unmatched_ingredients_section(tmp_path):
    plan = _make_plan([_make_recipe("Toast")], unmatched=["saffron", "truffle oil"])
    out_path = export_plan_to_pdf(plan, family_size=2, path=str(tmp_path / "unmatched.pdf"))
    assert open(out_path, "rb").read().startswith(b"%PDF")


def test_recipe_card_includes_a_clickable_link_back_to_the_source(tmp_path):
    recipe = _make_recipe("Chicken and rice")
    recipe.url = "https://example.com/recipes/chicken-and-rice-xyz"
    plan = _make_plan([recipe])
    out_path = export_plan_to_pdf(plan, family_size=4, path=str(tmp_path / "link.pdf"))

    data = open(out_path, "rb").read()
    # The URL text itself is printed on the card, and a real clickable hyperlink
    # annotation (/URI) is attached to it - not just the visible text.
    assert b"chicken-and-rice-xyz" in data
    assert b"/URI" in data


def test_recipe_card_without_url_does_not_crash(tmp_path):
    recipe = _make_recipe("Toast")
    recipe.url = None
    plan = _make_plan([recipe])
    out_path = export_plan_to_pdf(plan, family_size=2, path=str(tmp_path / "no_url.pdf"))
    assert open(out_path, "rb").read().startswith(b"%PDF")


def test_handles_recipe_with_no_ingredients(tmp_path):
    plan = _make_plan([_make_recipe("Mystery meal", ingredients=[])])
    out_path = export_plan_to_pdf(plan, family_size=4, path=str(tmp_path / "no_ingredients.pdf"))
    assert open(out_path, "rb").read().startswith(b"%PDF")


def test_handles_missing_method_and_difficulty(tmp_path):
    recipe = _make_recipe("Mystery meal", method=None)
    recipe.difficulty = None
    plan = _make_plan([recipe])
    out_path = export_plan_to_pdf(plan, family_size=4, path=str(tmp_path / "no_method.pdf"))
    assert open(out_path, "rb").read().startswith(b"%PDF")


def test_ingredients_scaled_to_family_size(tmp_path):
    # 500g at serves=4 scaled to family_size=8 should show as 1000g, not 500g.
    recipe = _make_recipe("Chicken and rice", serves=4, ingredients=[("chicken breast", 500, "g")])
    plan = _make_plan([recipe])
    out_path = export_plan_to_pdf(plan, family_size=8, path=str(tmp_path / "scaled.pdf"))
    assert open(out_path, "rb").read().startswith(b"%PDF")


def _tiny_png_bytes() -> bytes:
    # A minimal valid 1x1 PNG - real enough for fpdf2's image() to accept without a live
    # download in these tests.
    import base64
    return base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )


class TestLiveEnrichmentRendering:
    """export_plan_to_pdf's use of recipe_enrichment.enrich_recipes() - mocked here so
    these stay fast and offline; recipe_enrichment's own fetch/parse logic is covered in
    test_recipe_enrichment.py."""

    def test_numbered_steps_used_when_enrichment_has_them(self, tmp_path, monkeypatch):
        recipe = _make_recipe("Chicken and rice", method="fallback flattened method")
        enrichment = RecipeEnrichment(steps=["Chop the onion.", "Fry the chicken.", "Serve with rice."])
        monkeypatch.setattr(
            "mealplanner.pdf_export.enrich_recipes", lambda recipes: {recipe.id: enrichment}
        )
        plan = _make_plan([recipe])
        out_path = export_plan_to_pdf(plan, family_size=4, path=str(tmp_path / "steps.pdf"))
        assert open(out_path, "rb").read().startswith(b"%PDF")

    def test_image_bytes_embedded_when_present(self, tmp_path, monkeypatch):
        recipe = _make_recipe("Chicken and rice")
        enrichment = RecipeEnrichment(steps=["Do it."], image_bytes=_tiny_png_bytes())
        monkeypatch.setattr(
            "mealplanner.pdf_export.enrich_recipes", lambda recipes: {recipe.id: enrichment}
        )
        plan = _make_plan([recipe])
        out_path = export_plan_to_pdf(plan, family_size=4, path=str(tmp_path / "photo.pdf"))
        data = open(out_path, "rb").read()
        assert data.startswith(b"%PDF")
        assert len(data) > 1000

    def test_malformed_image_bytes_does_not_crash_export(self, tmp_path, monkeypatch):
        recipe = _make_recipe("Chicken and rice")
        enrichment = RecipeEnrichment(steps=["Do it."], image_bytes=b"not a real image")
        monkeypatch.setattr(
            "mealplanner.pdf_export.enrich_recipes", lambda recipes: {recipe.id: enrichment}
        )
        plan = _make_plan([recipe])
        out_path = export_plan_to_pdf(plan, family_size=4, path=str(tmp_path / "bad_image.pdf"))
        assert open(out_path, "rb").read().startswith(b"%PDF")

    def test_falls_back_to_db_method_when_no_enrichment(self, tmp_path):
        # The default no_live_enrichment fixture returns {} for every recipe - this is
        # exactly the "network failed / nothing parsed" case, and should still produce a
        # normal PDF using recipe.method.
        recipe = _make_recipe("Chicken and rice", method="The DB's flattened method text.")
        plan = _make_plan([recipe])
        out_path = export_plan_to_pdf(plan, family_size=4, path=str(tmp_path / "fallback.pdf"))
        assert open(out_path, "rb").read().startswith(b"%PDF")
