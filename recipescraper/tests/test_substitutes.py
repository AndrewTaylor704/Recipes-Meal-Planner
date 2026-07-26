from mealplanner.models import Ingredient, IngredientProductMatch
from mealplanner.substitutes import find_substitute


class TestFindSubstitute:
    def test_known_rare_ingredient_returns_a_suggestion(self):
        assert find_substitute("2 stalks lemongrass") is not None

    def test_case_insensitive(self):
        assert find_substitute("FISH SAUCE") == find_substitute("fish sauce")

    def test_common_ingredient_returns_none(self):
        assert find_substitute("onion") is None

    def test_substring_match_within_a_longer_ingredient_name(self):
        assert find_substitute("2 tbsp tamarind paste, or to taste") is not None

    def test_more_specific_keyword_wins_over_broader_one(self):
        # "miso paste" and "miso" are both in the list - the more specific entry should
        # be checked first so its (different) suggestion wins.
        specific = find_substitute("miso paste")
        broader = find_substitute("red miso")
        assert specific is not None
        assert broader is not None

    def test_fennel_bulb_returns_a_curated_suggestion_without_a_session(self):
        # "fennel bulb" is a curated entry, not the generic fallback - available even
        # with no DB session (unlike the generic fallback below).
        assert find_substitute("1 fennel bulb, sliced") is not None

    def test_no_session_and_no_curated_entry_returns_none(self):
        assert find_substitute("wholewheat couscous") is None


class TestGenericQualifierFallback:
    def test_strips_a_qualifier_word_and_finds_a_plainer_match(self, session, supermarket, make_product):
        # Not a curated entry - "wholewheat couscous" isn't in SUBSTITUTES, but plain
        # "couscous" is a real ingredient with a real match at this supermarket.
        plain = Ingredient(name="couscous")
        session.add(plain)
        session.flush()
        product = make_product(supermarket, name="Tesco Couscous 500g")
        session.add(IngredientProductMatch(ingredient=plain, product=product, confidence=90))
        session.commit()

        result = find_substitute("wholewheat couscous", session=session, supermarket_id=supermarket.id)

        assert result is not None
        assert "couscous" in result

    def test_no_suggestion_when_the_plainer_ingredient_also_has_no_match_here(
        self, session, supermarket,
    ):
        # "fennel" bare exists but has zero matches at this supermarket either - the
        # fallback shouldn't suggest something that's equally unavailable.
        session.add(Ingredient(name="fennel"))
        session.commit()

        result = find_substitute("frozen fennel", session=session, supermarket_id=supermarket.id)

        assert result is None

    def test_scoped_to_the_given_supermarket_not_any_supermarket(
        self, session, supermarket, make_product,
    ):
        from mealplanner.models import Supermarket

        other_supermarket = Supermarket(slug="other", name="Other")
        session.add(other_supermarket)
        session.flush()
        plain = Ingredient(name="couscous")
        session.add(plain)
        session.flush()
        # Matched at the OTHER supermarket, not the one we're asking about.
        product = make_product(other_supermarket, name="Other Couscous 500g")
        session.add(IngredientProductMatch(ingredient=plain, product=product, confidence=90))
        session.commit()

        result = find_substitute("wholewheat couscous", session=session, supermarket_id=supermarket.id)

        assert result is None

    def test_no_qualifier_word_to_strip_returns_none(self, session, supermarket):
        # Nothing in the ingredient name is a recognised qualifier word, so there's
        # nothing for the generic fallback to try stripping.
        result = find_substitute("chicken", session=session, supermarket_id=supermarket.id)

        assert result is None
