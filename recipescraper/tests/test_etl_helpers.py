import math

from mealplanner.etl import (
    _ensure_columns_exist,
    _is_non_food_category,
    _singularize,
    _words,
    build_ingredient_product_matches,
    load_products,
    parse_rating,
    parse_serves,
    parse_time_to_minutes,
    purge_non_food_products,
    reclassify_store_cupboard,
)
from mealplanner.models import Ingredient, IngredientProductCorrection, Product, Recipe, Supermarket


class TestParseTimeToMinutes:
    def test_hours_and_minutes(self):
        assert parse_time_to_minutes("1 hr 30 min") == 90

    def test_minutes_only(self):
        assert parse_time_to_minutes("45 min") == 45

    def test_hours_only(self):
        assert parse_time_to_minutes("2 hr") == 120

    def test_none_returns_none(self):
        assert parse_time_to_minutes(None) is None

    def test_blank_string_returns_none(self):
        assert parse_time_to_minutes("") is None
        assert parse_time_to_minutes("   ") is None

    def test_no_time_pattern_returns_none(self):
        assert parse_time_to_minutes("not a time") is None

    def test_float_input_returns_none(self):
        # Documents real (surprising) behaviour: parse_time_to_minutes treats ANY float
        # input as "missing" (a pandas-NaN proxy), even a legitimate numeric value like
        # 45.0 - callers must fall back to int-coercion themselves for numeric minutes.
        # See load_recipes' `parse_time_to_minutes(x) or _to_int(x)` pattern.
        assert parse_time_to_minutes(45.0) is None

    def test_nan_returns_none(self):
        assert parse_time_to_minutes(float("nan")) is None


class TestParseServes:
    def test_extracts_leading_number(self):
        assert parse_serves("Serves 4") == 4

    def test_extracts_number_from_range(self):
        assert parse_serves("Serves 4-6") == 4

    def test_none_returns_none(self):
        assert parse_serves(None) is None

    def test_no_number_returns_none(self):
        assert parse_serves("Serves several") is None

    def test_plain_int_string(self):
        assert parse_serves("6") == 6


class TestParseRating:
    def test_extracts_rating_out_of_five(self):
        assert parse_rating("A star rating of 4.8 out of 5.") == 4.8

    def test_none_returns_none(self):
        assert parse_rating(None) is None

    def test_no_match_returns_none(self):
        assert parse_rating("no rating here") is None

    def test_empty_rating_string(self):
        assert parse_rating("") is None


class TestSingularize:
    def test_plural_ies_to_y(self):
        assert _singularize("berries") == "berry"

    def test_plural_s(self):
        assert _singularize("onions") == "onion"

    def test_double_s_not_stripped(self):
        assert _singularize("glass") == "glass"

    def test_singular_word_unchanged(self):
        assert _singularize("chicken") == "chicken"

    def test_short_word_not_stripped(self):
        # len(word) > 3 guard - "his", "yes" etc shouldn't be mangled
        assert _singularize("gas") == "gas"

    def test_xes_suffix(self):
        assert _singularize("boxes") == "box"

    def test_shes_suffix(self):
        assert _singularize("dishes") == "dish"

    def test_ches_suffix(self):
        assert _singularize("batches") == "batch"

    def test_ses_suffix_on_double_s_plural(self):
        assert _singularize("glasses") == "glass"

    def test_empty_string_unchanged(self):
        assert _singularize("") == ""

    def test_four_letter_word_ending_in_s_is_stripped(self):
        # len(word) > 3 (not >=) - a 4-letter word is long enough to strip.
        assert _singularize("figs") == "fig"

    def test_non_plural_word_ending_in_single_s_is_still_stripped(self):
        # Known heuristic limitation: "hummus"/"asparagus"/"couscous" aren't plurals,
        # but the "strip trailing s" rule can't tell the difference from a real one.
        # Pinned here as documented behaviour rather than a silent surprise - harmless
        # for matching purposes since _words() applies the exact same transform to both
        # an ingredient's name and a product's name (see
        # TestBuildIngredientProductMatches.test_matches_despite_singularize_quirk_on_non_plural_s_ending_words).
        assert _singularize("hummus") == "hummu"
        assert _singularize("asparagus") == "asparagu"


class TestWords:
    def test_extracts_lowercase_words_of_length_3_plus(self):
        assert _words("Fresh Onions") == {"fresh", "onion"}

    def test_strips_stopwords(self):
        result = _words("lime pickle from a jar")
        assert "from" not in result
        assert "lime" in result
        assert "pickle" in result
        assert "jar" in result

    def test_short_words_excluded(self):
        # "a", "of" etc are under the 3-char minimum and never even reach the stopword set
        result = _words("a bag of rice")
        assert "bag" in result
        assert "rice" in result
        assert "a" not in result
        assert "of" not in result

    def test_empty_string(self):
        assert _words("") == set()

    def test_exactly_three_letters_is_included(self):
        assert "oil" in _words("olive oil")

    def test_digits_are_never_matched_as_words(self):
        # _WORD_RE only matches [a-z]{3,} - a size/quantity like "500g" contributes no
        # word at all (the lone letter "g" is below the 3-char minimum).
        result = _words("500g caster sugar")
        assert "500g" not in result
        assert "g" not in result
        assert "caster" in result
        assert "sugar" in result

    def test_case_insensitive(self):
        assert _words("CHICKEN Breast") == {"chicken", "breast"}

    def test_duplicate_words_collapse_to_one(self):
        assert _words("chicken chicken stock") == {"chicken", "stock"}

    def test_singularization_is_applied(self):
        assert _words("chopped tomatoes") == {"chopped", "tomato"}


class TestIsNonFoodCategory:
    def test_household_is_non_food(self):
        assert _is_non_food_category("household") is True

    def test_recursive_subcategory_name_is_caught_by_keyword(self):
        # Sainsbury's/Waitrose recurse into subcategories, so the stored category is
        # often a narrower slug like "cleaning-and-laundry", not the top-level
        # "household" seed that was excluded from the crawl.
        assert _is_non_food_category("cleaning-and-laundry") is True

    def test_food_category_is_not_flagged(self):
        assert _is_non_food_category("fruit-veg") is False

    def test_none_category_is_not_flagged(self):
        assert _is_non_food_category(None) is False

    def test_nan_category_is_not_flagged(self):
        assert _is_non_food_category(float("nan")) is False


class TestLoadProductsSkipsZeroPrices:
    def test_zero_price_row_creates_no_price_observation(self, session, supermarket, tmp_path):
        # Regression test: some Tesco premium spirits render "Price unavailable" (age
        # verification) as a literal £0.00 rather than omitting the field - recording
        # that would make a later cheapest-purchase-option comparison treat the
        # product as free.
        csv_path = tmp_path / "products.csv"
        csv_path.write_text(
            "product_name,product_price,product_url,product_size,product_id,category\n"
            "Storywood Anejo Tequila,0.0,https://example.com/p,1L,ext-1,drinks\n",
            encoding="utf-8",
        )
        load_products(session, csv_path, supermarket.slug, supermarket.name)

        product = session.query(Product).filter_by(external_id="ext-1").one()
        assert product.price_observations == []
        assert product.latest_price is None

    def test_positive_price_row_still_creates_a_price_observation(self, session, supermarket, tmp_path):
        csv_path = tmp_path / "products.csv"
        csv_path.write_text(
            "product_name,product_price,product_url,product_size,product_id,category\n"
            "Onions 1kg,1.20,https://example.com/p,1kg,ext-2,fresh-food\n",
            encoding="utf-8",
        )
        load_products(session, csv_path, supermarket.slug, supermarket.name)

        product = session.query(Product).filter_by(external_id="ext-2").one()
        assert product.latest_price == 1.20


class TestLoadProductsPriceHistory:
    def test_reloading_with_unchanged_price_does_not_duplicate_observation(self, session, supermarket, tmp_path):
        # Regression test: load_products used to log a new PriceObservation row on
        # every single reload regardless of whether the price had actually changed -
        # after enough routine reloads this grew each product's history to hundreds of
        # near-duplicate rows, which in turn made every *future* reload dramatically
        # slower (touching that ever-growing collection lazily loads all of it). A
        # reload with the same price should be a no-op for price history.
        csv_path = tmp_path / "products.csv"
        csv_path.write_text(
            "product_name,product_price,product_url,product_size,product_id,category\n"
            "Onions 1kg,1.20,https://example.com/p,1kg,ext-3,fresh-food\n",
            encoding="utf-8",
        )
        load_products(session, csv_path, supermarket.slug, supermarket.name)
        load_products(session, csv_path, supermarket.slug, supermarket.name)
        load_products(session, csv_path, supermarket.slug, supermarket.name)

        product = session.query(Product).filter_by(external_id="ext-3").one()
        assert len(product.price_observations) == 1
        assert product.latest_price == 1.20

    def test_reloading_with_a_changed_price_adds_one_new_observation(self, session, supermarket, tmp_path):
        csv_path = tmp_path / "products.csv"
        csv_path.write_text(
            "product_name,product_price,product_url,product_size,product_id,category\n"
            "Onions 1kg,1.20,https://example.com/p,1kg,ext-4,fresh-food\n",
            encoding="utf-8",
        )
        load_products(session, csv_path, supermarket.slug, supermarket.name)

        csv_path.write_text(
            "product_name,product_price,product_url,product_size,product_id,category\n"
            "Onions 1kg,1.50,https://example.com/p,1kg,ext-4,fresh-food\n",
            encoding="utf-8",
        )
        load_products(session, csv_path, supermarket.slug, supermarket.name)

        product = session.query(Product).filter_by(external_id="ext-4").one()
        assert len(product.price_observations) == 2
        assert product.latest_price == 1.50


class TestPurgeNonFoodProducts:
    def test_removes_non_food_product(self, session, supermarket, make_product):
        product = make_product(supermarket, name="Fabric Conditioner Lime & Mint")
        product.category = "household"
        session.commit()

        removed = purge_non_food_products(session)

        assert removed == 1
        assert session.query(Product).filter_by(id=product.id).one_or_none() is None

    def test_keeps_food_product(self, session, supermarket, make_product):
        product = make_product(supermarket, name="Fresh Limes")
        product.category = "fresh-food"
        session.commit()

        removed = purge_non_food_products(session)

        assert removed == 0
        assert session.query(Product).filter_by(id=product.id).one_or_none() is not None

    def test_removing_product_cascades_ingredient_matches(self, session, supermarket, make_product):
        ingredient = Ingredient(name="lime")
        session.add(ingredient)
        product = make_product(supermarket, name="Fabric Conditioner Lime & Mint")
        product.category = "household"
        session.commit()
        build_ingredient_product_matches(session)
        assert len(ingredient.product_matches) == 1

        purge_non_food_products(session)

        assert ingredient.product_matches == []


class TestBuildIngredientProductMatches:
    def test_matches_ingredient_to_product_sharing_a_word(self, session, supermarket, make_product):
        ingredient = Ingredient(name="onion")
        session.add(ingredient)
        make_product(supermarket, name="Morrisons Onions 1kg")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1
        assert ingredient.product_matches[0].product.name == "Morrisons Onions 1kg"

    def test_no_match_when_no_shared_words(self, session, supermarket, make_product):
        ingredient = Ingredient(name="onion")
        session.add(ingredient)
        make_product(supermarket, name="Chocolate Digestive Biscuits")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_stopword_only_overlap_does_not_match(self, session, supermarket, make_product):
        # Regression guard for the "lime pickle from a jar" -> "Apple Juice from
        # Concentrate" false-positive bug found and fixed this session: sharing only a
        # stopword like "from" must not produce a match.
        ingredient = Ingredient(name="pickle from a jar")
        session.add(ingredient)
        make_product(supermarket, name="Apple Juice from Concentrate")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_confidence_below_min_score_is_not_recorded(self, session, supermarket, make_product):
        ingredient = Ingredient(name="chicken breast fillets diced")
        session.add(ingredient)
        # shares only "chicken" (1 of 4 significant words) -> 25% containment, below the
        # default 60 min_score threshold
        make_product(supermarket, name="Chicken Stock Cubes")
        session.commit()

        build_ingredient_product_matches(session, min_score=60.0)

        assert ingredient.product_matches == []

    def test_negation_does_not_match(self, session, supermarket, make_product):
        # Regression test: "No Sugars" scores 100% word-overlap containment for
        # ingredient "sugar" (the word is right there) despite being the opposite of
        # what's wanted.
        ingredient = Ingredient(name="sugar")
        session.add(ingredient)
        make_product(supermarket, name="Actileaf No Sugars Oat Drink")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_free_suffix_negation_does_not_match(self, session, supermarket, make_product):
        ingredient = Ingredient(name="sugar")
        session.add(ingredient)
        make_product(supermarket, name="Sugar Free Squash")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_packing_preposition_does_not_match(self, session, supermarket, make_product):
        # Regression test: "Anchovies in Olive Oil" isn't a bottle of olive oil - "in"
        # signals olive oil is the packing medium for a different product (anchovies).
        ingredient = Ingredient(name="olive oil")
        session.add(ingredient)
        make_product(supermarket, name="Anchovies in Olive Oil")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_packing_preposition_with_intervening_words_does_not_match(self, session, supermarket, make_product):
        # Regression test: a packing medium is nearly always further qualified
        # ("in Extra Virgin Olive Oil", not just "in Olive Oil") - the guard must allow
        # a few words between the preposition and the ingredient phrase, not require
        # them adjacent.
        ingredient = Ingredient(name="olive oil")
        session.add(ingredient)
        make_product(supermarket, name="Anchovies in Extra Virgin Olive Oil")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_packing_preposition_with_punctuated_intervening_words_does_not_match(
        self, session, supermarket, make_product
    ):
        # Regression test: intervening tokens with attached punctuation ("Chilli,",
        # "&") must still count as intervening words, not break the match - the guard
        # originally used \w+ for intervening tokens, which "Chilli," and "&" don't
        # satisfy, silently letting this one through.
        ingredient = Ingredient(name="paprika")
        session.add(ingredient)
        make_product(supermarket, name="M&S King Prawn Skewers with Chilli, Garlic & Paprika")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_trailing_different_known_food_does_not_match(self, session, supermarket, make_product):
        # Regression test: "All Butter Scones" isn't a pack of butter - "scones" (itself
        # a real, different canonical ingredient in the DB) is what the product actually
        # is; "butter" is just a descriptor of how it's made.
        ingredient = Ingredient(name="butter")
        session.add(Ingredient(name="scones"))
        session.add(ingredient)
        make_product(supermarket, name="All Butter Scones")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_coordinated_different_known_food_does_not_match(self, session, supermarket, make_product):
        # Regression test: a compound spice-mix product name coordinating two food
        # words ("Paprika and Garlic") isn't itself a jar of paprika.
        ingredient = Ingredient(name="paprika")
        session.add(Ingredient(name="garlic"))
        session.add(ingredient)
        make_product(supermarket, name="Mexican Recipe Mix Paprika and Garlic")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_trailing_unrecognised_word_still_matches(self, session, supermarket, make_product):
        # Not every trailing word after a match is a different food - "fillets"/"block"
        # are pack/form descriptors, not distinct ingredients, and no Ingredient named
        # that exists in this DB, so the match should still be accepted.
        ingredient = Ingredient(name="butter")
        session.add(ingredient)
        make_product(supermarket, name="Anchor Butter Block")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

    def test_less_qualifier_does_not_match(self, session, supermarket, make_product):
        # Regression test, found via a broad sweep for other qualifier words following
        # the same pattern as the "no sugar"/"sugar free" cases already fixed - "50%
        # Less Sugar" ketchup isn't sugar.
        ingredient = Ingredient(name="sugar")
        session.add(ingredient)
        make_product(supermarket, name="Heinz Tomato Ketchup 50% Less Sugar 880g")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_scattered_words_in_compound_product_does_not_match(self, session, supermarket, make_product):
        # Regression test: "sticky rice" scores 100% word-overlap containment against
        # "Korean Style Sticky Chicken & Jasmine Rice" since both words appear
        # somewhere in it - but "sticky" describes the chicken and "rice" is a
        # separate, unrelated jasmine rice component of the same ready meal, not one
        # adjacent "sticky rice" ingredient.
        ingredient = Ingredient(name="sticky rice")
        session.add(ingredient)
        make_product(supermarket, name="Tesco Korean Style Sticky Chicken & Jasmine Rice 400g")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_no_products_is_a_noop(self, session):
        ingredient = Ingredient(name="onion")
        session.add(ingredient)
        session.commit()

        build_ingredient_product_matches(session)  # should not raise

    def test_partial_overlap_above_threshold_matches(self, session, supermarket, make_product):
        # 2 of 3 significant words shared -> 66.7% containment, above the 60 threshold.
        ingredient = Ingredient(name="chicken breast fillets")
        session.add(ingredient)
        make_product(supermarket, name="British Chicken Breast Escalopes")
        session.commit()

        build_ingredient_product_matches(session, min_score=60.0)

        assert len(ingredient.product_matches) == 1

    def test_score_exactly_at_threshold_is_included(self, session, supermarket, make_product):
        # "onion garlic" -> 2 words; sharing exactly 1 of 2 ("onion") is precisely 50%.
        ingredient = Ingredient(name="onion garlic")
        session.add(ingredient)
        make_product(supermarket, name="Fresh Onion Net")
        session.commit()

        build_ingredient_product_matches(session, min_score=50.0)

        assert len(ingredient.product_matches) == 1
        assert ingredient.product_matches[0].confidence == 50.0

    def test_score_just_below_threshold_is_excluded(self, session, supermarket, make_product):
        ingredient = Ingredient(name="onion garlic")
        session.add(ingredient)
        make_product(supermarket, name="Fresh Onion Net")
        session.commit()

        build_ingredient_product_matches(session, min_score=50.01)

        assert ingredient.product_matches == []

    def test_confidence_equals_computed_containment_score(self, session, supermarket, make_product):
        ingredient = Ingredient(name="chicken breast fillets diced")
        session.add(ingredient)
        # Shares "chicken" and "breast" (2 of 4 words) -> exactly 50%.
        make_product(supermarket, name="British Chicken Breast Steaks")
        session.commit()

        build_ingredient_product_matches(session, min_score=0.0)

        assert ingredient.product_matches[0].confidence == 50.0

    def test_case_insensitive_matching(self, session, supermarket, make_product):
        ingredient = Ingredient(name="ONION")
        session.add(ingredient)
        make_product(supermarket, name="fresh red onion")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

    def test_plural_ingredient_matches_singular_product_name(self, session, supermarket, make_product):
        ingredient = Ingredient(name="tomatoes")
        session.add(ingredient)
        make_product(supermarket, name="Chopped Tomato 400g")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

    def test_matches_despite_singularize_quirk_on_non_plural_s_ending_words(self, session, supermarket, make_product):
        # _singularize mis-stems "hummus" (see TestSingularize) since it can't tell a
        # genuine plural from a word that just happens to end in "s" - but since the
        # exact same transform is applied to both the ingredient and the product name,
        # matching still works correctly end-to-end.
        ingredient = Ingredient(name="hummus")
        session.add(ingredient)
        make_product(supermarket, name="Reduced Fat Original Hummus 200g")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

    def test_top_n_limits_matches_even_with_more_qualifying_candidates(self, session, supermarket, make_product):
        ingredient = Ingredient(name="chicken")
        session.add(ingredient)
        for i in range(5):
            make_product(supermarket, name=f"Chicken Product {i}", external_id=f"c{i}")
        session.commit()

        build_ingredient_product_matches(session, top_n=3)

        assert len(ingredient.product_matches) == 3

    def test_top_n_keeps_the_highest_scoring_candidates(self, session, supermarket, make_product):
        ingredient = Ingredient(name="chicken breast fillet")
        session.add(ingredient)
        # 3/3 words shared -> 100%
        best = make_product(supermarket, name="Chicken Breast Fillet", external_id="best")
        # 2/3 words shared -> 66.7%
        medium = make_product(supermarket, name="Chicken Breast Thigh", external_id="medium")
        # 1/3 words shared -> 33.3% (below default min_score anyway, but also excluded by top_n)
        worst = make_product(supermarket, name="Chicken Nuggets", external_id="worst")
        session.commit()

        build_ingredient_product_matches(session, min_score=0.0, top_n=2)

        matched_products = {m.product.name for m in ingredient.product_matches}
        assert matched_products == {"Chicken Breast Fillet", "Chicken Breast Thigh"}

    def test_matches_are_idempotent_on_repeated_calls(self, session, supermarket, make_product):
        ingredient = Ingredient(name="onion")
        session.add(ingredient)
        make_product(supermarket, name="Fresh Onions 1kg")
        session.commit()

        build_ingredient_product_matches(session)
        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

    def test_new_product_added_later_is_matched_without_duplicating_existing(self, session, supermarket, make_product):
        ingredient = Ingredient(name="onion")
        session.add(ingredient)
        make_product(supermarket, name="Fresh Onions 1kg", external_id="p1")
        session.commit()
        build_ingredient_product_matches(session)
        assert len(ingredient.product_matches) == 1

        make_product(supermarket, name="Red Onions 500g", external_id="p2")
        session.commit()
        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 2

    def test_multiple_ingredients_are_scored_independently(self, session, supermarket, make_product):
        onion = Ingredient(name="onion")
        garlic = Ingredient(name="garlic")
        session.add_all([onion, garlic])
        make_product(supermarket, name="Fresh Onions 1kg", external_id="p1")
        make_product(supermarket, name="Garlic Bulb", external_id="p2")
        session.commit()

        build_ingredient_product_matches(session)

        assert {m.product.name for m in onion.product_matches} == {"Fresh Onions 1kg"}
        assert {m.product.name for m in garlic.product_matches} == {"Garlic Bulb"}

    def test_empty_ingredient_name_is_skipped_without_error(self, session, supermarket, make_product):
        ingredient = Ingredient(name="")
        session.add(ingredient)
        make_product(supermarket, name="Fresh Onions 1kg")
        session.commit()

        build_ingredient_product_matches(session)  # should not raise

        assert ingredient.product_matches == []

    def test_ingredient_name_of_only_stopwords_is_skipped_without_error(self, session, supermarket, make_product):
        ingredient = Ingredient(name="from the pack")
        session.add(ingredient)
        make_product(supermarket, name="Fresh Onions 1kg")
        session.commit()

        build_ingredient_product_matches(session)  # should not raise

        assert ingredient.product_matches == []

    def test_product_with_blank_name_does_not_crash(self, session, supermarket, make_product):
        # Product.name is NOT NULL at the DB level, so None can't actually be persisted -
        # an empty string is the real-world equivalent (e.g. a CSV row with a blank
        # product_name field) that _words(product.name or "") guards against.
        ingredient = Ingredient(name="onion")
        session.add(ingredient)
        product = make_product(supermarket, name="Fresh Onions 1kg")
        blank_product = make_product(supermarket, name="placeholder", external_id="blank")
        blank_product.name = ""
        session.commit()

        build_ingredient_product_matches(session)  # should not raise

        assert {m.product.id for m in ingredient.product_matches} == {product.id}

    def test_top_n_applies_per_supermarket_not_globally(self, session, supermarket, make_product):
        # Regression test: top_n used to bound the best candidates *across every
        # supermarket's products combined*, so a large-catalogue store could occupy every
        # top_n slot for a common ingredient and leave a comparably-matching product at a
        # different store with no recorded match at all - starving that store's shopping
        # lists even though it genuinely stocks the ingredient. top_n must instead bound
        # each supermarket's own best candidates independently.
        other_supermarket = Supermarket(slug="othermart", name="OtherMart")
        session.add(other_supermarket)
        session.commit()

        ingredient = Ingredient(name="onion")
        session.add(ingredient)
        # supermarket gets 3 equally-perfect matches - more than top_n=2 in one call.
        for i in range(3):
            make_product(supermarket, name=f"Onions Pack {i}", external_id=f"a{i}")
        # other_supermarket gets its own single perfect match.
        make_product(other_supermarket, name="Fresh Onions", external_id="b0")
        session.commit()

        build_ingredient_product_matches(session, min_score=0.0, top_n=2)

        matched_supermarket_ids = {m.product.supermarket_id for m in ingredient.product_matches}
        assert supermarket.id in matched_supermarket_ids
        assert other_supermarket.id in matched_supermarket_ids

    def test_matches_accumulate_across_calls_beyond_top_n(self, session, supermarket, make_product):
        # Documents a real property of the current design: top_n bounds how many
        # candidates a single call *considers*, not a lifetime cap on an ingredient's
        # total matches. A later call can bump a previously-matched, lower-scoring
        # product out of that call's top-N slice (here: C, at 50%) without evicting it -
        # it's already recorded and nothing here removes old rows - while still adding a
        # newly qualifying product that entered the slice instead. Matches only ever
        # accumulate (consistent with this codebase's "never delete, only add/update" ETL
        # philosophy elsewhere); downstream pricing considers every accumulated match,
        # so this gives more purchasing options over time rather than being harmful.
        ingredient = Ingredient(name="chicken breast fillet diced")
        session.add(ingredient)
        make_product(supermarket, name="Chicken Breast Fillet Diced", external_id="a")  # 4/4 = 100%
        make_product(supermarket, name="Chicken Fillet Breast Strips", external_id="b")  # 3/4 = 75%
        make_product(supermarket, name="Chicken Breast Escalope", external_id="c")       # 2/4 = 50%
        session.commit()
        build_ingredient_product_matches(session, min_score=0.0, top_n=3)
        assert len(ingredient.product_matches) == 3

        # Scores 75% too (ties with B, but that doesn't matter - it only needs to
        # outscore C to bump it out of this call's top-3 slice).
        make_product(supermarket, name="Diced Chicken Breast Chunks", external_id="d")
        session.commit()
        build_ingredient_product_matches(session, min_score=0.0, top_n=3)

        matched_external_ids = {m.product.external_id for m in ingredient.product_matches}
        assert matched_external_ids == {"a", "b", "c", "d"}


class TestBuildIngredientProductMatchesHonoursCorrections:
    def test_rejected_pair_is_never_re_added(self, session, supermarket, make_product):
        # Regression test: a user-flagged bad match must survive a full rebuild, not
        # just the one-off deletion record_correction() does at flagging time - the
        # word-overlap score alone would otherwise put it right back on the next reload.
        ingredient = Ingredient(name="onion")
        session.add(ingredient)
        product = make_product(supermarket, name="Morrisons Onions 1kg")
        session.add(IngredientProductCorrection(ingredient_id=ingredient.id, product_id=product.id))
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_suggested_pair_is_always_present_even_if_it_would_never_score(self, session, supermarket, make_product):
        # "porridge" shares no words at all with "Actileaf No Sugars Oat Drink" - a
        # normal word-overlap pass would never discover this pairing on its own, so a
        # match appearing here can only have come from the correction.
        ingredient = Ingredient(name="porridge")
        session.add(ingredient)
        product = make_product(supermarket, name="Actileaf No Sugars Oat Drink")
        correction = IngredientProductCorrection(ingredient_id=ingredient.id, product_id=product.id)
        session.add(correction)
        session.commit()
        # Set directly to bypass record_correction() (already tested separately in
        # test_corrections.py) and isolate just the rebuild-side wiring here.
        correction.suggested_ingredient_id = ingredient.id
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1
        assert ingredient.product_matches[0].confidence == 100.0


class TestLoadRecipesTotalTime:
    """Regression tests for the bug where total_time_mins = (prep + cook) or None
    conflated a genuine zero (a real, known no-extra-cook-time recipe) with "unknown",
    verified against the live DB to silently exclude ~31% of recipes from any
    cook-time-limited plan."""

    def _load(self, session, tmp_path, prep_time, cook_time):
        import pandas as pd
        from mealplanner.etl import load_recipes

        csv_path = tmp_path / "recipes.csv"
        pd.DataFrame([{
            "title": "Test recipe", "recipe_url": "https://example.com/r",
            "calories": 500, "serves": 4, "prep_time": prep_time, "cook_time": cook_time,
            "ingredients_json": "[]",
        }]).to_csv(csv_path, index=False)
        load_recipes(session, csv_path)
        return session.query(Recipe).filter_by(url="https://example.com/r").one()

    def test_both_zero_is_a_real_zero_not_none(self, session, tmp_path):
        recipe = self._load(session, tmp_path, prep_time=0, cook_time=0)
        assert recipe.total_time_mins == 0

    def test_both_missing_is_none(self, session, tmp_path):
        import numpy as np
        recipe = self._load(session, tmp_path, prep_time=np.nan, cook_time=np.nan)
        assert recipe.total_time_mins is None

    def test_one_zero_one_missing_sums_the_known_one(self, session, tmp_path):
        import numpy as np
        recipe = self._load(session, tmp_path, prep_time=0, cook_time=np.nan)
        assert recipe.total_time_mins == 0

    def test_normal_values_sum_correctly(self, session, tmp_path):
        recipe = self._load(session, tmp_path, prep_time=10, cook_time=20)
        assert recipe.total_time_mins == 30


class TestLoadRecipesClassifiesNewIngredients:
    def test_new_ingredient_is_classified_on_insert(self, session, tmp_path):
        import pandas as pd
        from mealplanner.etl import load_recipes

        csv_path = tmp_path / "recipes.csv"
        pd.DataFrame([{
            "title": "Test recipe", "recipe_url": "https://example.com/r",
            "calories": 500, "serves": 4,
            "ingredients_json": '[{"quantity_text": "1 tbsp", "name": "olive oil", "note": ""}]',
        }]).to_csv(csv_path, index=False)
        load_recipes(session, csv_path)

        ingredient = session.query(Ingredient).filter_by(name="olive oil").one()
        assert ingredient.is_store_cupboard is True


class TestLoadRecipesMaxRecipes:
    """Regression tests for capping a source's recipes via random sampling at load time
    (not at crawl time) - crawl/sitemap order tends to follow publish date or category,
    so capping there would silently bias which recipes get in."""

    def _make_csv(self, tmp_path, count):
        import pandas as pd

        csv_path = tmp_path / "recipes.csv"
        pd.DataFrame([
            {
                "title": f"Test recipe {i}", "recipe_url": f"https://example.com/r{i}",
                "calories": 500, "serves": 4, "ingredients_json": "[]",
            }
            for i in range(count)
        ]).to_csv(csv_path, index=False)
        return csv_path

    def test_under_cap_loads_everything(self, session, tmp_path):
        from mealplanner.etl import load_recipes

        csv_path = self._make_csv(tmp_path, count=10)
        load_recipes(session, csv_path, max_recipes=50)

        assert session.query(Recipe).count() == 10

    def test_over_cap_samples_down_to_exactly_the_cap(self, session, tmp_path):
        from mealplanner.etl import load_recipes

        csv_path = self._make_csv(tmp_path, count=100)
        load_recipes(session, csv_path, max_recipes=20)

        assert session.query(Recipe).count() == 20

    def test_no_cap_loads_everything_regardless_of_size(self, session, tmp_path):
        from mealplanner.etl import load_recipes

        csv_path = self._make_csv(tmp_path, count=100)
        load_recipes(session, csv_path, max_recipes=None)

        assert session.query(Recipe).count() == 100

    def test_sampling_is_deterministic_and_reloads_dont_accumulate(self, session, tmp_path):
        # Reloading the same, unchanged CSV should pick the identical subset each time
        # (a fixed random seed) and upsert those same rows again - not silently grow
        # past the cap by adding a fresh random 20 on top of the previous 20.
        from mealplanner.etl import load_recipes

        csv_path = self._make_csv(tmp_path, count=100)
        load_recipes(session, csv_path, max_recipes=20)
        first_urls = {r.url for r in session.query(Recipe).all()}

        load_recipes(session, csv_path, max_recipes=20)
        second_urls = {r.url for r in session.query(Recipe).all()}

        assert first_urls == second_urls
        assert len(second_urls) == 20

    def test_favourited_recipe_always_kept_despite_cap(self, session, tmp_path):
        # Pre-existing recipe the user has favourited - must never be silently dropped
        # by a re-sample just because the cap is smaller than the full catalogue.
        from mealplanner.etl import load_recipes

        csv_path = self._make_csv(tmp_path, count=100)
        session.add(Recipe(
            url="https://example.com/r7", title="Test recipe 7", calories=500, serves=4,
            is_favorite=True,
        ))
        session.commit()

        load_recipes(session, csv_path, max_recipes=10)

        urls = {r.url for r in session.query(Recipe).all()}
        assert "https://example.com/r7" in urls
        assert len(urls) == 10  # the favourite fills one of the 10 slots, not extra

    def test_disliked_recipe_always_kept_so_never_again_persists(self, session, tmp_path):
        from mealplanner.etl import load_recipes

        csv_path = self._make_csv(tmp_path, count=100)
        session.add(Recipe(
            url="https://example.com/r3", title="Test recipe 3", calories=500, serves=4,
            is_disliked=True,
        ))
        session.commit()

        load_recipes(session, csv_path, max_recipes=10)

        kept = session.query(Recipe).filter_by(url="https://example.com/r3").one()
        assert kept.is_disliked is True

    def test_rated_recipe_always_kept(self, session, tmp_path):
        from mealplanner.etl import load_recipes

        csv_path = self._make_csv(tmp_path, count=100)
        session.add(Recipe(
            url="https://example.com/r9", title="Test recipe 9", calories=500, serves=4,
            user_rating=5,
        ))
        session.commit()

        load_recipes(session, csv_path, max_recipes=10)

        assert session.query(Recipe).filter_by(url="https://example.com/r9").count() == 1

    def test_cooked_recipe_always_kept(self, session, tmp_path):
        from datetime import datetime, timezone
        from mealplanner.etl import load_recipes

        csv_path = self._make_csv(tmp_path, count=100)
        session.add(Recipe(
            url="https://example.com/r1", title="Test recipe 1", calories=500, serves=4,
            last_planned_at=datetime.now(timezone.utc),
        ))
        session.commit()

        load_recipes(session, csv_path, max_recipes=10)

        assert session.query(Recipe).filter_by(url="https://example.com/r1").count() == 1

    def test_engaged_recipes_can_exceed_the_cap(self, session, tmp_path):
        # If the user has engaged with more recipes than the cap, none get dropped -
        # the cap is a soft target for how much extra variety to pull in, never a hard
        # ceiling that would sacrifice user data.
        from mealplanner.etl import load_recipes

        csv_path = self._make_csv(tmp_path, count=100)
        for i in range(15):
            session.add(Recipe(
                url=f"https://example.com/r{i}", title=f"Test recipe {i}", calories=500,
                serves=4, is_favorite=True,
            ))
        session.commit()

        load_recipes(session, csv_path, max_recipes=10)

        assert session.query(Recipe).count() == 15


class TestLoadRecipesSalt:
    def test_salt_g_loaded_from_csv(self, session, tmp_path):
        import pandas as pd
        from mealplanner.etl import load_recipes

        csv_path = tmp_path / "recipes.csv"
        pd.DataFrame([{
            "title": "Test recipe", "recipe_url": "https://example.com/r",
            "calories": 500, "serves": 4, "salt_g": 1.2,
            "ingredients_json": "[]",
        }]).to_csv(csv_path, index=False)
        load_recipes(session, csv_path)

        recipe = session.query(Recipe).filter_by(url="https://example.com/r").one()
        assert recipe.salt_g == 1.2

    def test_missing_salt_column_is_none(self, session, tmp_path):
        import pandas as pd
        from mealplanner.etl import load_recipes

        csv_path = tmp_path / "recipes.csv"
        pd.DataFrame([{
            "title": "Test recipe", "recipe_url": "https://example.com/r",
            "calories": 500, "serves": 4, "ingredients_json": "[]",
        }]).to_csv(csv_path, index=False)
        load_recipes(session, csv_path)

        recipe = session.query(Recipe).filter_by(url="https://example.com/r").one()
        assert recipe.salt_g is None

    def test_saturates_g_loaded_from_csv(self, session, tmp_path):
        import pandas as pd
        from mealplanner.etl import load_recipes

        csv_path = tmp_path / "recipes.csv"
        pd.DataFrame([{
            "title": "Test recipe", "recipe_url": "https://example.com/r",
            "calories": 500, "serves": 4, "saturates_g": 3.5,
            "ingredients_json": "[]",
        }]).to_csv(csv_path, index=False)
        load_recipes(session, csv_path)

        recipe = session.query(Recipe).filter_by(url="https://example.com/r").one()
        assert recipe.saturates_g == 3.5

    def test_nut_free_flag_loaded_from_csv(self, session, tmp_path):
        import pandas as pd
        from mealplanner.etl import load_recipes

        csv_path = tmp_path / "recipes.csv"
        pd.DataFrame([{
            "title": "Test recipe", "recipe_url": "https://example.com/r",
            "calories": 500, "serves": 4, "nut_free": True,
            "ingredients_json": "[]",
        }]).to_csv(csv_path, index=False)
        load_recipes(session, csv_path)

        recipe = session.query(Recipe).filter_by(url="https://example.com/r").one()
        assert recipe.nut_free is True


class TestLoadRecipesInfersMissingTimes:
    """Regression tests for filling prep_time_mins/cook_time_mins gaps (e.g. Jamie Oliver
    recipes with no structured prepTime) by scanning the method text - see
    time_inference.py. Should never override a real scraped value, and should flag
    inferred recipes via times_inferred."""

    def _load(self, session, tmp_path, method, prep_time=None, cook_time=None):
        import numpy as np
        import pandas as pd
        from mealplanner.etl import load_recipes

        csv_path = tmp_path / "recipes.csv"
        pd.DataFrame([{
            "title": "Test recipe", "recipe_url": "https://example.com/r",
            "calories": 500, "serves": 4,
            "prep_time": prep_time if prep_time is not None else np.nan,
            "cook_time": cook_time if cook_time is not None else np.nan,
            "method": method, "ingredients_json": "[]",
        }]).to_csv(csv_path, index=False)
        load_recipes(session, csv_path)
        return session.query(Recipe).filter_by(url="https://example.com/r").one()

    def test_missing_cook_time_inferred_from_method(self, session, tmp_path):
        recipe = self._load(session, tmp_path, method="Fry the onions for 10 minutes until soft.")
        assert recipe.cook_time_mins == 10
        assert recipe.times_inferred is True

    def test_scraped_value_is_never_overridden(self, session, tmp_path):
        recipe = self._load(
            session, tmp_path, prep_time=5, cook_time=99,
            method="Fry the onions for 10 minutes until soft.",
        )
        assert recipe.cook_time_mins == 99
        assert recipe.times_inferred is False

    def test_no_inferrable_duration_leaves_times_inferred_false(self, session, tmp_path):
        recipe = self._load(session, tmp_path, method="Season with salt and pepper to taste.")
        assert recipe.cook_time_mins is None
        assert recipe.times_inferred is False


class TestReclassifyStoreCupboard:
    def test_updates_stale_classification_to_match_current_list(self, session):
        # Simulates an ingredient inserted under an older/different curated list -
        # reclassify_store_cupboard should bring it in line with the current one.
        stale = Ingredient(name="olive oil", is_store_cupboard=False)
        session.add(stale)
        session.commit()

        updated = reclassify_store_cupboard(session)

        assert updated == 1
        assert stale.is_store_cupboard is True

    def test_already_correct_is_not_counted_as_updated(self, session):
        ingredient = Ingredient(name="chicken breast", is_store_cupboard=False)
        session.add(ingredient)
        session.commit()

        updated = reclassify_store_cupboard(session)

        assert updated == 0
        assert ingredient.is_store_cupboard is False


class TestEnsureColumnsExist:
    def test_backfills_missing_columns_on_a_pre_migration_database(self, tmp_path):
        from sqlalchemy import create_engine

        db_path = tmp_path / "old.db"
        engine = create_engine(f"sqlite:///{db_path}")
        with engine.connect() as conn:
            # Bare-bones tables as they'd exist before any of these columns were added.
            conn.exec_driver_sql("CREATE TABLE recipe (id INTEGER PRIMARY KEY, title TEXT)")
            conn.exec_driver_sql("CREATE TABLE ingredient (id INTEGER PRIMARY KEY, name TEXT)")
            conn.commit()

        _ensure_columns_exist(engine)

        with engine.connect() as conn:
            recipe_cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(recipe)")}
            ingredient_cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(ingredient)")}
        assert {"times_inferred", "salt_g", "saturates_g", "nut_free", "user_rating"} <= recipe_cols
        assert "is_store_cupboard" in ingredient_cols

    def test_is_idempotent_when_columns_already_exist(self, tmp_path):
        from sqlalchemy import create_engine

        db_path = tmp_path / "already_migrated.db"
        engine = create_engine(f"sqlite:///{db_path}")
        with engine.connect() as conn:
            conn.exec_driver_sql("CREATE TABLE recipe (id INTEGER PRIMARY KEY, title TEXT)")
            conn.exec_driver_sql("CREATE TABLE ingredient (id INTEGER PRIMARY KEY, name TEXT)")
            conn.commit()

        _ensure_columns_exist(engine)
        _ensure_columns_exist(engine)  # should not raise on the second pass
