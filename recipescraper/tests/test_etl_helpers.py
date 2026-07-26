import math

from mealplanner.etl import (
    _ensure_columns_exist,
    _is_non_food_category,
    _is_non_food_product_name,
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
from mealplanner.models import (
    Ingredient,
    IngredientProductCorrection,
    IngredientProductMatch,
    MealHistory,
    Product,
    Recipe,
    Supermarket,
)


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

    def test_naming_variant_synonyms_normalize_to_the_uk_supermarket_spelling(self):
        # Regression test from the no-match investigation: these are the same food
        # under a different regional name/spelling, not stocked under their own name
        # by any UK supermarket.
        assert _words("brinjal curry") == {"aubergine", "curry"}
        assert _words("eggplant parmesan") == {"aubergine", "parmesan"}
        assert _words("fresh cilantro") == {"fresh", "coriander"}
        assert _words("arugula salad") == {"rocket", "salad"}
        assert _words("garbanzo beans") == {"chickpea", "bean"}
        assert _words("tub of houmous") == {"tub", "hummus"}
        assert _words("confectioners sugar") == {"icing", "sugar"}
        assert _words("sooji halwa") == {"semolina", "halwa"}
        assert _words("jowar roti") == {"sorghum", "roti"}
        assert _words("urad dal") == {"urid", "dal"}
        assert _words("moong beans") == {"mung", "bean"}
        assert _words("asafetida powder") == {"asafoetida", "ground"}
        assert _words("asaofetida powder") == {"asafoetida", "ground"}

    def test_multi_word_synonym_expands_into_separately_matchable_words(self):
        # Regression test: "besan" -> "gram flour" is a one-word-to-TWO-word mapping
        # - _normalize_word used to return a bare string, so this produced one token
        # with an embedded space ("gram flour") that could never equal either "gram"
        # or "flour" in a product's own tokenized word list.
        assert _words("besan") == {"gram", "flour"}
        assert _words("besan flour") == {"gram", "flour"}

    def test_us_only_brand_names_stripped_as_noise(self):
        # Found live: a US/non-UK-only brand name prefixing an otherwise perfectly
        # generic, matchable ingredient - stripping the brand reveals the real food.
        assert _words("Reynolds Wrap® heavy duty foil") == {"heavy", "duty", "foil"}
        assert _words("Jet-Puffed marshmallows") == {"marshmallow"}
        assert _words("Becel® original margarine") == {"original", "margarine"}
        assert _words("Simply Nature fresh organic whole chicken") == {
            "fresh", "organic", "whole", "chicken",
        }
        assert _words("Pete and Gerry's organic eggs") == {"organic", "egg"}
        assert _words("Lady's Choice chicken sandwich spread") == {"chicken", "sandwich", "spread"}

    def test_brand_names_are_stripped_even_when_genuinely_uk_stocked(self):
        # Any equivalent product is a fine substitute for meal planning - brand is
        # never a signal worth requiring an exact match on, even for a brand that
        # genuinely is sold in the UK under the same name.
        assert _words("Knorr chicken cubes") == {"chicken", "cube"}
        assert _words("Philadelphia cream cheese") == {"cream", "cheese"}
        assert _words("Del Monte pineapple chunks") == {"pineapple", "chunk"}
        assert _words("KC Masterpiece® BBQ sauce") == {"bbq", "sauce"}
        assert _words("Morton coarse kosher salt") == {"coarse", "kosher", "salt"}
        assert _words("Jiffy corn muffin mix") == {"corn", "muffin", "mix"}
        assert _words("V&V Supremo shredded chihuahua cheese") == {"shredded", "chihuahua", "cheese"}
        assert _words("Bush's traditional refried beans") == {"traditional", "refried", "bean"}
        assert _words("Carnation evaporated milk") == {"evaporated", "milk"}
        assert _words("Best Foods mayonnaise") == {"mayonnaise"}
        assert _words("Hellmann's mayonnaise") == {"mayonnaise"}
        assert _words("CDO holiday ham") == {"holiday", "ham"}
        assert _words("Pine Brand mung bean starch") == {"mung", "bean", "starch"}
        assert _words("Athenos traditional chunk feta") == {"traditional", "chunk", "feta"}
        assert _words("Red Boat fish sauce") == {"fish", "sauce"}

    def test_bare_brand_name_ingredient_falls_back_rather_than_becoming_unmatchable(self):
        # Regression test: an ingredient that IS just a bare brand name with nothing
        # else ("jiffy", no "corn muffin mix" alongside it) would otherwise strip to
        # an empty word set, making it permanently unmatchable even against a real,
        # correctly-branded product - stripping only makes sense when there's still
        # something left to match on afterwards.
        assert _words("jiffy") == {"jiffy"}
        assert _words("Jiffy") == {"jiffy"}
        # But "jiffy corn muffin mix" still strips normally, since other words survive.
        assert _words("jiffy corn muffin mix") == {"corn", "muffin", "mix"}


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

    def test_gift_beauty_newsagent_categories_are_non_food(self):
        # Regression test: found live during a real Waitrose crawl - curated food hub
        # pages cross-link to these entirely unrelated, non-food top-level sections
        # ("shop_by_occasion/gifts/lego", "organic_shop/beauty/hair_and_skincare",
        # "home/newsagent_and_tobacconist/newspapers") that the original keyword list
        # didn't catch (fixed at the spider level too - see waitrose.py/sainsburys.py's
        # is_seeded_category - this is the belt-and-suspenders backstop for whatever
        # already made it into a CSV before that fix existed).
        assert _is_non_food_category("shop_by_occasion/gifts/lego") is True
        assert _is_non_food_category("organic_shop/beauty/hair_and_skincare") is True
        assert _is_non_food_category("home/newsagent_and_tobacconist/newspapers") is True

    def test_bare_pet_category_is_non_food(self):
        # Waitrose's actual excluded top-level category is literally "pet" (singular,
        # no suffix) - see waitrose.py's SEED_CATEGORIES comment.
        assert _is_non_food_category("pet") is True
        assert _is_non_food_category("pet/dog-treats") is True


class TestIsNonFoodProductName:
    def test_cosmetics_products_flagged_regardless_of_category(self):
        # Regression test: found live via the LLM audit - an ASDA "Essie Original
        # Nail Polish" carried the category "pepper" (a scraping/category-assignment
        # bug on ASDA's own side) and was confidently matched to ingredient
        # "apple, green" purely on shared words - no category-keyword check could
        # ever catch this, since the category itself claimed to be food.
        assert _is_non_food_product_name("Essie Original Nail Polish 99 Mint Candy Apple Green") is True
        assert _is_non_food_product_name("Nivea Shower Gel") is True
        assert _is_non_food_product_name("Colgate Toothpaste") is True

    def test_growing_plant_products_flagged(self):
        # Same shape, different bug: a live potted herb plant (category "herbs") was
        # matched to "a few sprigs of thyme or rosemary" as if it were the culinary
        # herb itself.
        assert _is_non_food_product_name("ASDA Delightfully Fragrant Growing Rosemary") is True
        assert _is_non_food_product_name("Growing Basil") is True

    def test_tobacco_products_flagged_regardless_of_category(self):
        # Regression test: found live via the LLM audit - "Silk Cut Purple" (a
        # cigarette brand) was categorised under "beer-wine-spirits", a real
        # supermarket category that's otherwise legitimately food/drink, and got
        # confidently matched to "purple or green cabbage" purely on shared colour
        # words. No category-keyword check could catch a tobacco product bucketed
        # alongside alcohol like this.
        assert _is_non_food_product_name("Silk Cut Purple") is True
        assert _is_non_food_product_name("Marlboro Gold 20 Cigarettes") is True

    def test_real_food_product_name_not_flagged(self):
        assert _is_non_food_product_name("Morrisons British Carrots 500g") is False

    def test_non_string_input_not_flagged(self):
        assert _is_non_food_product_name(None) is False

    def test_petit_pois_is_not_flagged_as_non_food(self):
        # Regression test: a plain substring check for "pet" would also match "petit"
        # ("petit-pois"/"petit fours" are real category-name-shaped words) - word-
        # boundary matching is what lets bare "pet" be a safe keyword at all.
        assert _is_non_food_category("petit-pois") is False
        assert _is_non_food_category("petit fours") is False

    def test_plural_form_of_a_singular_keyword_is_still_caught(self):
        # Regression test: found live - "gifts"/"diffusers" (real Waitrose category
        # slugs, plural) weren't caught by the singular keywords "gift"/"diffuser",
        # the same gap "pet" had against "pets" before that was hand-fixed - allowing
        # an optional trailing "s" on every keyword closes this for all of them at
        # once instead of one at a time.
        assert _is_non_food_category("shop_by_occasion/gifts/candles_and_diffusers") is True
        assert _is_non_food_category("shop_by_occasion/gifts/chocolate_gifts") is True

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

    def test_removes_duck_egg_towel_by_category(self, session, supermarket, make_product):
        # Regression test: found live via the LLM audit - "duck egg" is a common
        # paint/textile colour name, and an ASDA bath towel/sheet in that colour
        # (correctly categorised "towels", which wasn't in the keyword list yet)
        # matched the "eggs" ingredient purely on that shared word.
        product = make_product(supermarket, name="Ultra Soft Bath Sheet 160x90 Duck Egg")
        product.category = "towels"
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

    def test_removes_non_food_product_by_name_even_with_a_food_category(
        self, session, supermarket, make_product,
    ):
        # Regression test: category alone isn't a reliable signal when the
        # supermarket's own category assignment is wrong - the product's name is
        # checked too, specifically for this case.
        product = make_product(supermarket, name="Essie Original Nail Polish 99 Mint Candy Apple Green")
        product.category = "pepper"
        session.commit()

        removed = purge_non_food_products(session)

        assert removed == 1
        assert session.query(Product).filter_by(id=product.id).one_or_none() is None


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

    def test_accented_ingredient_matches_a_plain_ascii_product(self, session, supermarket, make_product):
        # Regression test: _WORD_RE only matches [a-z]{3,} - "purée" used to lose
        # everything past the accented character, tokenizing to just ["pur"], nowhere
        # near "tomato puree" - stripping accents before tokenizing fixes this both
        # ways, whichever side happens to spell it with the accent.
        ingredient = Ingredient(name="tomato purée")
        session.add(ingredient)
        make_product(supermarket, name="Morrisons Tomato Puree 200g")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

    def test_plain_ascii_ingredient_matches_an_accented_product(self, session, supermarket, make_product):
        ingredient = Ingredient(name="creme fraiche")
        session.add(ingredient)
        make_product(supermarket, name="Sainsbury's British Crème Fraîche 300ml")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

    def test_powdered_synonym_matches_a_ground_labelled_product(self, session, supermarket, make_product):
        # Regression test: "powdered fenugreek" had zero matches even though "Schwartz
        # Ground Fenugreek Jar" is exactly that - "powdered"/"ground" are the same prep
        # state described with different words, UK shelves overwhelmingly say "ground".
        ingredient = Ingredient(name="powdered fenugreek")
        session.add(ingredient)
        make_product(supermarket, name="Schwartz Ground Fenugreek Jar")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

    def test_powdered_synonym_matches_a_trailing_powder_labelled_product(
        self, session, supermarket, make_product,
    ):
        # The noun form ("Paprika Powder") is just as common as the adjective form -
        # both should normalise to the same word regardless of position/part of speech.
        ingredient = Ingredient(name="powdered paprika")
        session.add(ingredient)
        make_product(supermarket, name="Rajah Paprika Powder")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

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

    def test_baby_food_product_does_not_match_baby_variety_ingredient(
        self, session, supermarket, make_product,
    ):
        # Regression test: "baby" means small/young in a recipe's "baby spinach", but
        # a product literally labelled "Baby Food" is the specific commercial infant-
        # feeding category, not a word-overlap coincidence worth matching on.
        ingredient = Ingredient(name="baby spinach")
        session.add(ingredient)
        make_product(supermarket, name="HiPP Organic Cheesy Potato & Spinach Bake Baby Food Jar 6+ Months")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_jar_trailing_word_still_matches(self, session, supermarket, make_product):
        # Regression test: "jar" ended up in known_food_head_words purely because some
        # ingredients are parsed as "roasted red peppers from a jar" (last word "jar"
        # after "from"/"a" are stripped) - not because "jar" is itself a food. That
        # wrongly rejected "Schwartz Fennel Seed Jar" for ingredient "fennel seeds".
        ingredient = Ingredient(name="fennel seeds")
        session.add(Ingredient(name="roasted red peppers from a jar"))
        session.add(ingredient)
        make_product(supermarket, name="Schwartz Fennel Seed Jar")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

    def test_fillet_trailing_word_still_matches(self, session, supermarket, make_product):
        # Regression test: "fillet" is explicitly the kind of pack/form descriptor this
        # check is meant to tolerate (see the module docstring's own example), but it
        # ended up in known_food_head_words anyway since plenty of ingredients are
        # themselves canonically named "chicken fillets"/"salmon fillets" - wrongly
        # rejecting "Boneless Chicken Thigh Fillets" for ingredient "chicken thighs".
        ingredient = Ingredient(name="chicken thighs")
        session.add(Ingredient(name="salmon fillets"))
        session.add(ingredient)
        make_product(supermarket, name="Morrisons British Boneless Chicken Thigh Fillets 600g")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

    def test_skinless_absence_does_not_block_a_default_skinless_cut_product(
        self, session, supermarket, make_product,
    ):
        # Regression test: chicken fillets are sold skinless by default without ever
        # saying so on the label - requiring the literal word "skinless" wrongly
        # dragged a perfectly good match below min_score. Scoped to ingredients that
        # also name a specific cut ("breasts") - see test below for why a bare
        # "skinless chicken" with no cut deliberately does NOT get this relief.
        ingredient = Ingredient(name="skinless chicken breasts")
        session.add(ingredient)
        make_product(supermarket, name="ASHFIELDS Chicken Breast Fillets")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

    def test_bare_skinless_chicken_does_not_get_the_scoring_relief(self, session, supermarket, make_product):
        # Regression test found while generalising the fix above: unconditionally
        # dropping "skinless" from scoring leaves a bare "skinless chicken" ingredient
        # (no cut specified) scoring 100% against ANY product merely mentioning
        # chicken - verified live this pulls in chicken nuggets/dippers/katsu/ready
        # meals and even a vegan "chicken" substitute. Without a cut word to keep
        # scoring specific, "skinless" must still appear literally in the product name.
        ingredient = Ingredient(name="skinless chicken")
        session.add(ingredient)
        make_product(supermarket, name="Tesco Breaded Chicken Poppers 300g")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_soya_yogurt_matches_regular_yogurt(self, session, supermarket, make_product):
        # Regression test, per explicit user instruction: a dairy-free qualifier the
        # user doesn't care about for shopping shouldn't block a match to the regular
        # dairy equivalent when nothing soya-specific is stocked - found live, this
        # ingredient only ever matched soya *drink* cartons (no soya yogurt existed in
        # the catalog at all).
        ingredient = Ingredient(name="unsweetened soya yogurt")
        session.add(ingredient)
        make_product(supermarket, name="Sainsbury's Greek Style Natural Yogurt 500g")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

    def test_kosher_salt_matches_regular_salt(self, session, supermarket, make_product):
        # Regression test: found live in a stratified non-match sample - every real
        # "kosher" hit in the catalog is a kosher-certified meat/cheese product, not a
        # coarse "kosher salt" product (not stocked at all), so the word was only ever
        # costing a match against plain salt, a fine shopping substitute.
        ingredient = Ingredient(name="kosher salt")
        session.add(ingredient)
        make_product(supermarket, name="Saxa Table Salt")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

    def test_chili_synonym_matches_chilli_products(self, session, supermarket, make_product):
        # Regression test: US-spelling recipes ("chili powder") vs UK shelf spelling -
        # verified live, "chili" had 40 real hits (mostly unrelated "chili crisp"/
        # "chili oil" imports) vs 1737 for "chilli".
        ingredient = Ingredient(name="chili powder")
        session.add(ingredient)
        make_product(supermarket, name="Schwartz Chilli Powder")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

    def test_phyllo_synonym_matches_filo_products(self, session, supermarket, make_product):
        # Regression test: zero real stock under "phyllo" (the US spelling), 16 under
        # "filo" (verified live).
        ingredient = Ingredient(name="phyllo pastry")
        session.add(ingredient)
        make_product(supermarket, name="Jus-Rol Filo Pastry")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

    def test_jaggary_typo_matches_jaggery_products(self, session, supermarket, make_product):
        # Regression test: a scrape-source typo (found live in harighotra's own
        # ingredient text) - zero hits for "jaggary", 2 for the correct "jaggery".
        ingredient = Ingredient(name="jaggary")
        session.add(ingredient)
        make_product(supermarket, name="Natco Jaggery Goor 500g")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

    def test_bajra_synonym_matches_millet_products(self, session, supermarket, make_product):
        # Regression test: "bajra" is the Hindi name for pearl millet - zero real stock
        # under "bajra" itself, 11 under plain "millet" (verified live).
        ingredient = Ingredient(name="bajra flour")
        session.add(ingredient)
        make_product(supermarket, name="Millet Flour")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

    def test_cornstarch_synonym_matches_cornflour_products(self, session, supermarket, make_product):
        # Regression test: "cornstarch" (US spelling) has zero real stock, "cornflour"
        # (UK spelling) has 14 - verified live in a stratified non-match sample.
        ingredient = Ingredient(name="cornstarch")
        session.add(ingredient)
        make_product(supermarket, name="Morrisons Cornflour")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

    def test_grainy_synonym_matches_wholegrain_mustard_products(self, session, supermarket, make_product):
        # Regression test: "grainy mustard" has zero real stock under that name, 19
        # under "wholegrain mustard" - verified live in the same sample.
        ingredient = Ingredient(name="grainy mustard")
        session.add(ingredient)
        make_product(supermarket, name="Colman's Wholegrain Mustard")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

    def test_whole_eggs_matches_a_real_egg_carton(self, session, supermarket, make_product):
        # Regression test: found live via mealplanner.quantity_fidelity's stratified
        # sample - "whole eggs" only ever matched a liquid-egg product (which happens
        # to share the word "whole" too), never a real egg carton, since no site
        # bothers writing "whole" on one ("Morrisons Large Free Range Eggs 6 Pack").
        # The already-well-matched plain "eggs" ingredient proves real stock exists;
        # "whole eggs" just couldn't reach it without also requiring "whole" verbatim.
        ingredient = Ingredient(name="whole eggs")
        session.add(ingredient)
        make_product(supermarket, name="Morrisons Large Free Range Eggs 6 Pack")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

    def test_whole_chicken_does_not_get_the_egg_scoring_relief(self, session, supermarket, make_product):
        # Regression test found while scoping the fix above: "whole" is only safe to
        # drop from scoring for its specific anchor (egg) - unlike a shell egg, chicken
        # is routinely sold in cuts, so a bare "whole chicken" dropping to just
        # "chicken" would wrongly match breast fillets/nuggets/ready meals, not the
        # whole bird a recipe actually wants.
        ingredient = Ingredient(name="whole chicken")
        session.add(ingredient)
        make_product(supermarket, name="ASHFIELDS Chicken Breast Fillets")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_dried_pappardelle_matches_a_pappardelle_product_that_omits_dried(
        self, session, supermarket, make_product,
    ):
        # Regression test: found live, no real pappardelle product says "dried" (it's
        # the unstated default for packet pasta) - "dried pappardelle" only had 0
        # matches while plain "pappardelle" had 8, for the same reason "whole eggs"
        # and "unsweetened soya yogurt" needed their own qualifier relief.
        ingredient = Ingredient(name="dried pappardelle")
        session.add(ingredient)
        make_product(supermarket, name="No.1 Italian Egg Pappardelle")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

    def test_dried_apricots_does_not_get_the_pasta_scoring_relief(self, session, supermarket, make_product):
        # Regression test found while scoping the fix above: "dried" is only safe to
        # drop for pasta/noodle shapes - "dried apricots" dropping to bare "apricots"
        # would wrongly match fresh apricots, a genuinely different product (different
        # hydration, flavour, shelf life) from what the recipe actually asked for.
        ingredient = Ingredient(name="dried apricots")
        session.add(ingredient)
        make_product(supermarket, name="Morrisons Fresh Apricots")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_food_colouring_rejects_a_different_colour(self, session, supermarket, make_product):
        # Regression test: "red food colouring" matched "Tesco Blue Food Colouring" at
        # 66.7% containment ("food"+"colouring" alone clears min_score) - unlike "red
        # onion"/"red pepper" where colour is an incidental variant of the same food,
        # colour IS the entire identity of a colour-defined product like food dye.
        ingredient = Ingredient(name="red food colouring")
        session.add(ingredient)
        make_product(supermarket, name="Tesco Blue Food Colouring 60ml")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_food_colouring_still_matches_the_same_colour(self, session, supermarket, make_product):
        ingredient = Ingredient(name="red food colouring")
        session.add(ingredient)
        make_product(supermarket, name="Tesco Red Food Colouring 60ml")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

    def test_skin_on_contradicts_a_skinless_ingredient(self, session, supermarket, make_product):
        # Unlike a plain absence, a product that explicitly says "skin-on" is a genuine
        # contradiction, not a harmless omission - shouldn't satisfy "skinless chicken
        # thighs" just because they share the words "chicken"/"thighs".
        ingredient = Ingredient(name="skinless chicken thighs")
        session.add(ingredient)
        make_product(supermarket, name="Waitrose Chicken Thighs, Skin-on & Bone-in")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_meat_cut_trailing_word_still_matches(self, session, supermarket, make_product):
        # Regression test: "breast"/"thigh" etc. are legitimate meat-cut pack/form
        # words (the same category as "fillet") but ended up in known_food_head_words
        # anyway since plenty of ingredients are canonically named "chicken breast" -
        # wrongly rejecting a specific-cut product for a broader generic ingredient.
        ingredient = Ingredient(name="skinless chicken")
        session.add(Ingredient(name="chicken breast"))
        session.add(ingredient)
        make_product(supermarket, name="Taste Inc. Skinless Chicken Breast Fillets 1kg")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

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

    def test_optional_descriptor_word_does_not_block_an_otherwise_perfect_match(
        self, session, supermarket, make_product,
    ):
        # Regression test: real fennel-the-vegetable products are just named "Fennel" -
        # no store spells out "bulb" - so requiring it in the score denominator dragged
        # a genuinely perfect match (score 50%, one of two words) below min_score,
        # leaving the ingredient with zero matches despite the product existing.
        ingredient = Ingredient(name="fennel bulb")
        session.add(ingredient)
        make_product(supermarket, name="Morrisons Fresh Fennel")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

    def test_optional_descriptor_word_does_not_blind_the_packing_framing_check(
        self, session, supermarket, make_product,
    ):
        # Regression test found while auditing the fix above: once "bulb" no longer
        # blocks the score, "Salsicciamo Sausage with Hint Wild Fennel" newly reached
        # the confidence check - but the packing-framing regex still required the full
        # "fennel bulb" phrase (with "bulb") to appear, so it silently stopped
        # recognising "with ... fennel" framing at all. The framing phrase must drop
        # optional descriptors the same way scoring does.
        ingredient = Ingredient(name="fennel bulb")
        session.add(ingredient)
        make_product(supermarket, name="Salsicciamo Sausage with Hint Wild Fennel")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_optional_descriptor_word_still_rejects_a_real_competing_product(
        self, session, supermarket, make_product,
    ):
        # The optional-descriptor scoring relief shouldn't reopen the door to a
        # genuinely different product - "fennel bulb" still isn't a jar of fennel
        # seeds, caught the same way "All Butter Scones" is (via the trailing
        # different-known-food check, using ingredient_words unchanged for that check).
        ingredient = Ingredient(name="fennel bulb")
        session.add(Ingredient(name="fennel seeds"))
        session.add(ingredient)
        make_product(supermarket, name="Schwartz Fennel Seed Jar")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_marketing_word_further_along_a_trailing_phrase_does_not_match(self, session, supermarket, make_product):
        # Regression test: only the word immediately after the match ("sea") used to be
        # checked against known-different-foods, missing "croutons" two words later -
        # these croutons aren't a bottle of olive oil, just flavoured with it.
        ingredient = Ingredient(name="olive oil")
        session.add(Ingredient(name="croutons"))
        session.add(ingredient)
        make_product(supermarket, name="Morrisons Olive Oil & Sea Salt Croutons 95g")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_wellness_shot_branding_word_does_not_match(self, session, supermarket, make_product):
        # Regression test: "Turmeric Defence"/"Turmeric Recovery" are branded juice
        # shots, not a jar of the spice - "defence"/"recovery" aren't themselves foods,
        # so known_food_head_words alone can't catch them the way "scones" does.
        ingredient = Ingredient(name="turmeric")
        session.add(ingredient)
        make_product(supermarket, name="Plenish Cold-Pressed Turmeric Defence")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_non_food_novelty_item_does_not_match(self, session, supermarket, make_product):
        # Regression test: a scented candle scores a clean word-overlap match against
        # "tomatoes" - "candle" isn't itself a food ingredient's head word, so
        # known_food_head_words alone can't catch it.
        ingredient = Ingredient(name="large tomatoes")
        session.add(ingredient)
        make_product(supermarket, name="Daylesford Vine Tomato Large Scented Candle")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_novelty_word_still_rejected_when_also_in_the_ingredients_own_words(
        self, session, supermarket, make_product,
    ):
        # Regression test found via a live post-fix audit sweep: "a glass of red wine"
        # uses "glass" as a serving-quantity unit, so it's one of the ingredient's own
        # words - but that still matched "Wine Glasses" (actual drinkware), unlike
        # _DESSERT_FORM_WORDS/_PREPARED_DISH_WORDS where a word also being the
        # ingredient's own is a sign it's genuinely wanted, "glass"/"candle"/
        # "mouthwash" in an ingredient's text never actually means the non-food object.
        ingredient = Ingredient(name="small glass white wine")
        session.add(ingredient)
        make_product(supermarket, name="Villeroy & Boch White Wine Glasses 356ml")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_baby_food_brand_without_the_phrase_baby_food_does_not_match(
        self, session, supermarket, make_product,
    ):
        # Regression test: _BABY_FOOD_RE only catches the literal phrase "baby food",
        # but most real baby-food products never say it on the label - only
        # identifiable by brand.
        ingredient = Ingredient(name="sweet potatoes")
        session.add(ingredient)
        make_product(supermarket, name="Hipp Organic Sweet Potato 190g")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_meat_free_substitute_does_not_match_a_plain_meat_ingredient(
        self, session, supermarket, make_product,
    ):
        ingredient = Ingredient(name="sausages")
        session.add(ingredient)
        make_product(supermarket, name="PLANT MENU Onion & Rosemary Sausages 6 Pack")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_meat_free_substitute_still_matches_a_vegan_ingredient(
        self, session, supermarket, make_product,
    ):
        ingredient = Ingredient(name="vegan sausages")
        session.add(ingredient)
        make_product(supermarket, name="PLANT MENU Vegan Sausages 6 Pack")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

    def test_alternative_to_branding_does_not_match(self, session, supermarket, make_product):
        # Regression test: Elmlea is explicitly branded as an "Alternative To Cream",
        # not cream itself.
        ingredient = Ingredient(name="double cream")
        session.add(ingredient)
        make_product(supermarket, name="Elmlea Double Alternative To Cream")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_dessert_form_word_does_not_match_a_plain_ingredient(
        self, session, supermarket, make_product,
    ):
        ingredient = Ingredient(name="lemon")
        session.add(ingredient)
        make_product(supermarket, name="Sainsbury's Fruit Fool Lemon 114g")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_prepared_dish_word_does_not_match_a_raw_protein_ingredient(
        self, session, supermarket, make_product,
    ):
        ingredient = Ingredient(name="haddock")
        session.add(ingredient)
        make_product(supermarket, name="Tesco Smoked Haddock Mornay 360g")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_prepared_dish_word_sandwiched_between_two_shared_words_does_not_match(
        self, session, supermarket, make_product,
    ):
        # Regression test found via live spot-check after the fix above: "frozen" is
        # itself shared with the ingredient AND sits after "mornay" in the product name,
        # so "mornay" ends up sandwiched between two shared words ("haddock" and
        # "frozen") rather than strictly trailing the last one - a trailing-only scan
        # never looks at it at all.
        ingredient = Ingredient(name="frozen smoked haddock")
        session.add(ingredient)
        make_product(supermarket, name="M&S Haddock Mornay Frozen")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_spring_onion_does_not_match_a_plain_onion_ingredient(
        self, session, supermarket, make_product,
    ):
        ingredient = Ingredient(name="onions")
        session.add(ingredient)
        make_product(supermarket, name="Tesco Bunched Spring Onions 100g")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_scotch_egg_does_not_match_a_plain_eggs_ingredient(
        self, session, supermarket, make_product,
    ):
        # Regression test found live: "eggs" matched "Morrisons 18 Mini Scotch Eggs"
        # at full confidence, since "eggs" is literally the LAST (trailing) word of
        # the product name - the usual trailing-known-food-head-word check only
        # rejects a DIFFERENT trailing food, but here the trailing word IS the
        # ingredient's own word, so it passed straight through even though a Scotch
        # egg is a distinct savoury snack, not a real egg.
        ingredient = Ingredient(name="eggs")
        session.add(ingredient)
        make_product(supermarket, name="Morrisons 18 Mini Scotch Eggs")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_chocolate_egg_does_not_match_a_plain_eggs_ingredient(self, session, supermarket, make_product):
        ingredient = Ingredient(name="eggs")
        session.add(ingredient)
        make_product(supermarket, name="Kinder Surprise Milk Chocolate Single Egg")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_kinder_surprise_egg_without_the_word_chocolate_does_not_match(
        self, session, supermarket, make_product,
    ):
        # Regression test: found live via the LLM audit AFTER the "chocolate"-based
        # fix above - "Kinder Surprise Egg 3 X 20G" has no "chocolate" in its name at
        # all, so it slipped through until "kinder"/"surprise" were added too.
        ingredient = Ingredient(name="eggs")
        session.add(ingredient)
        make_product(supermarket, name="Kinder Surprise Egg 3 X 20G")
        make_product(supermarket, name="Character Surprise Egg 10G")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_savoury_egg_does_not_match_a_plain_eggs_ingredient(self, session, supermarket, make_product):
        # Regression test: "Mini Savoury Eggs" is another name for a Scotch-egg-style
        # snack that doesn't contain the word "scotch" at all.
        ingredient = Ingredient(name="eggs")
        session.add(ingredient)
        make_product(supermarket, name="Tesco Mini Savoury Eggs 65g")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_real_eggs_still_match(self, session, supermarket, make_product):
        ingredient = Ingredient(name="eggs")
        session.add(ingredient)
        make_product(supermarket, name="Morrisons Large Free Range Eggs 6 Pack")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

    def test_a_pre_existing_stale_bad_match_is_pruned_on_rebuild(self, session, supermarket, make_product):
        # Regression test: products/matches upsert by external_id and are never
        # wiped between reloads, so a match recorded under an OLDER version of
        # _is_confident_product_match (before the Scotch Egg fix existed) would
        # otherwise survive forever - build_ingredient_product_matches only ever
        # ADDED new matches, never re-checked already-recorded ones. Simulates that
        # stale state directly (bypassing scoring) rather than needing to actually
        # roll back the code to reproduce the original bug.
        ingredient = Ingredient(name="eggs")
        session.add(ingredient)
        stale_product = make_product(supermarket, name="Morrisons 18 Mini Scotch Eggs")
        session.add(IngredientProductMatch(ingredient=ingredient, product=stale_product, confidence=100.0))
        session.commit()

        build_ingredient_product_matches(session)

        assert stale_product.id not in {m.product_id for m in ingredient.product_matches}

    def test_a_still_valid_pre_existing_match_survives_rebuild(self, session, supermarket, make_product):
        ingredient = Ingredient(name="eggs")
        session.add(ingredient)
        product = make_product(supermarket, name="Morrisons Large Free Range Eggs 6 Pack")
        session.add(IngredientProductMatch(ingredient=ingredient, product=product, confidence=100.0))
        session.commit()

        build_ingredient_product_matches(session)

        assert product.id in {m.product_id for m in ingredient.product_matches}

    def test_sweet_potato_does_not_match_a_plain_potato_ingredient(
        self, session, supermarket, make_product,
    ):
        ingredient = Ingredient(name="potatoes")
        session.add(ingredient)
        make_product(supermarket, name="Ocado Sweet Potatoes")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_dried_herb_does_not_match_a_fresh_sprig_ingredient(
        self, session, supermarket, make_product,
    ):
        ingredient = Ingredient(name="thyme sprig")
        session.add(ingredient)
        make_product(supermarket, name="Ocado Dried Thyme")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_stock_cube_matches_only_the_same_type_of_stock(
        self, session, supermarket, make_product,
    ):
        # Locks in existing (already correct) behaviour: a stock cube is a fine
        # real-world substitute for liquid stock (the word-overlap blocking step
        # already requires the type word itself to be shared), but must not cross
        # protein types.
        ingredient = Ingredient(name="chicken stock")
        session.add(ingredient)
        make_product(supermarket, name="Bovril Stock Cubes Beef 12s")
        make_product(supermarket, name="Kallo Organic Chicken Stock Cubes")
        session.commit()

        build_ingredient_product_matches(session)

        assert [m.product.name for m in ingredient.product_matches] == ["Kallo Organic Chicken Stock Cubes"]

    def test_different_protein_type_does_not_match(self, session, supermarket, make_product):
        # Regression test: shared pack/form words ("fillet", "piece") inflated the
        # word-overlap score enough to pass min_score even though "beef" and "chicken"
        # never overlap at all.
        ingredient = Ingredient(name="beef fillet")
        session.add(ingredient)
        make_product(supermarket, name="Crisp Up Love Me Tenders Chicken Breast Fillet Pieces 330g")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_same_protein_type_still_matches(self, session, supermarket, make_product):
        ingredient = Ingredient(name="chicken thighs")
        session.add(ingredient)
        make_product(supermarket, name="Morrisons British Boneless Chicken Thigh Fillets 600g")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

    def test_pet_food_does_not_match_a_human_ingredient(self, session, supermarket, make_product):
        ingredient = Ingredient(name="chicken gravy")
        session.add(ingredient)
        make_product(supermarket, name="Gourmet Gold Chunks in Gravy Salmon and Chicken Wet Cat Food 85g")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_category_mismatch_rejects_an_outlier_match(self, session, supermarket, make_product):
        # Regression test: "Longley Farm Greek Style Yogurt Honey" scores a clean word-
        # overlap match against "honey" (no negation/packing framing, no different-food
        # trailing/leading word either) - but it's really a yogurt, not honey. Word
        # shape alone can't tell these apart (confirmed separately: a blanket leading-
        # word check would reject ~149k good matches like "Ground Cumin"/"Semi Skimmed
        # Milk"), so this needs the category signal: honey's other candidates
        # overwhelmingly live in "food-cupboard"/"world-foods" (pantry), while this one
        # is "fresh-foods" (chilled dairy) - a clear majority-vs-outlier mismatch.
        ingredient = Ingredient(name="honey")
        session.add(ingredient)
        make_product(supermarket, name="Rowse Pure Runny Honey", category="food-cupboard")
        make_product(supermarket, name="Rowse Squeezy Honey", category="food-cupboard")
        make_product(supermarket, name="Morrisons Pure Clear Honey", category="food-cupboard")
        make_product(supermarket, name="Yeo Valley Pure Honey", category="world-foods")
        make_product(supermarket, name="Longley Farm Greek Style Yogurt Honey", category="fresh-foods")
        session.commit()

        build_ingredient_product_matches(session)

        matched_names = {m.product.name for m in ingredient.product_matches}
        assert "Longley Farm Greek Style Yogurt Honey" not in matched_names
        assert "Rowse Pure Runny Honey" in matched_names

    def test_category_mismatch_is_ignored_without_a_clear_majority(self, session, supermarket, make_product):
        # A thinly-matched or genuinely cross-category ingredient shouldn't get forced
        # into one bucket on flimsy evidence - below the minimum sample size, the
        # category check should stay inert and fall back to the other content checks.
        ingredient = Ingredient(name="honey")
        session.add(ingredient)
        make_product(supermarket, name="Rowse Pure Runny Honey", category="food-cupboard")
        make_product(supermarket, name="Longley Farm Greek Style Yogurt Honey", category="fresh-foods")
        session.commit()

        build_ingredient_product_matches(session)

        matched_names = {m.product.name for m in ingredient.product_matches}
        assert matched_names == {"Rowse Pure Runny Honey", "Longley Farm Greek Style Yogurt Honey"}

    def test_leading_coordinated_food_does_not_match(self, session, supermarket, make_product):
        # Regression test: the reverse order of the paprika/garlic case above - "Onion"
        # comes before the ingredient phrase here, coordinated via "and", so these chips
        # aren't a bottle of balsamic vinegar.
        ingredient = Ingredient(name="balsamic vinegar")
        session.add(Ingredient(name="onion"))
        session.add(ingredient)
        make_product(supermarket, name="Eat Real Hummus Chips Caramelised Onion And Balsamic Vinegar")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_leading_word_without_conjunction_still_matches(self, session, supermarket, make_product):
        # A leading word that's itself a known food shouldn't reject the match when
        # there's no explicit "and"/"&" coordinating it with the ingredient - "Vegetable
        # Oil" is still oil, "Coconut Milk" is still milk; only an explicit conjunction
        # ("X and/& INGREDIENT") signals a genuinely separate coordinated food.
        ingredient = Ingredient(name="oil")
        session.add(Ingredient(name="vegetable"))
        session.add(ingredient)
        make_product(supermarket, name="SOLESTA Vegetable Oil")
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


class TestBuildIngredientProductMatchesOrAlternatives:
    def test_product_matching_only_one_alternative_still_matches(
        self, session, supermarket, make_product,
    ):
        # Regression test: "pecans or walnuts" scored against a product naming only
        # one alternative used to score well under min_score (containment required
        # both alternatives' words), so neither ever got recorded as a match at all.
        ingredient = Ingredient(name="pecans or walnuts")
        session.add(ingredient)
        make_product(supermarket, name="Morrisons Walnuts 200g")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1
        assert ingredient.product_matches[0].product.name == "Morrisons Walnuts 200g"

    def test_both_alternatives_can_match_different_products(
        self, session, supermarket, make_product,
    ):
        ingredient = Ingredient(name="pecans or walnuts")
        session.add(ingredient)
        make_product(supermarket, name="Morrisons Walnuts 200g", external_id="w")
        make_product(supermarket, name="Morrisons Pecans 150g", external_id="p")
        session.commit()

        build_ingredient_product_matches(session)

        matched_names = {m.product.name for m in ingredient.product_matches}
        assert matched_names == {"Morrisons Walnuts 200g", "Morrisons Pecans 150g"}

    def test_a_product_matching_both_alternatives_is_only_recorded_once(
        self, session, supermarket, make_product,
    ):
        ingredient = Ingredient(name="pecans or walnuts")
        session.add(ingredient)
        make_product(supermarket, name="Mixed Pecans And Walnuts 300g")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1

    def test_non_food_content_checks_still_apply_per_alternative(
        self, session, supermarket, make_product,
    ):
        # A wellness-branding word matching one alternative shouldn't slip through
        # just because it was scored against a shorter, single-word alternative
        # phrase rather than the whole "X or Y" ingredient.
        ingredient = Ingredient(name="turmeric or ginger")
        session.add(ingredient)
        make_product(supermarket, name="Plenish Cold-Pressed Turmeric Defence")
        session.commit()

        build_ingredient_product_matches(session)

        assert ingredient.product_matches == []

    def test_plain_ingredient_without_or_is_unaffected(self, session, supermarket, make_product):
        ingredient = Ingredient(name="onion")
        session.add(ingredient)
        make_product(supermarket, name="Morrisons Onions 1kg")
        session.commit()

        build_ingredient_product_matches(session)

        assert len(ingredient.product_matches) == 1
        assert ingredient.product_matches[0].product.name == "Morrisons Onions 1kg"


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


class TestLoadRecipesSkipsNonIngredientEntries:
    def test_kitchen_equipment_and_section_headers_are_not_created_as_ingredients(
        self, session, tmp_path,
    ):
        import pandas as pd
        from mealplanner.etl import load_recipes

        csv_path = tmp_path / "recipes.csv"
        pd.DataFrame([{
            "title": "Test recipe", "recipe_url": "https://example.com/r",
            "calories": 500, "serves": 4,
            "ingredients_json": (
                '[{"quantity_text": "", "name": "kitchen string", "note": ""}, '
                '{"quantity_text": "", "name": "you\'ll need", "note": ""}, '
                '{"quantity_text": "1 tbsp", "name": "olive oil", "note": ""}]'
            ),
        }]).to_csv(csv_path, index=False)
        load_recipes(session, csv_path)

        names = {i.name for i in session.query(Ingredient).all()}
        assert names == {"olive oil"}

    def test_second_round_equipment_entries_are_not_created_as_ingredients(self, session, tmp_path):
        import pandas as pd
        from mealplanner.etl import load_recipes

        csv_path = tmp_path / "recipes.csv"
        pd.DataFrame([{
            "title": "Test recipe", "recipe_url": "https://example.com/r2",
            "calories": 500, "serves": 4,
            "ingredients_json": (
                '[{"quantity_text": "", "name": "roasting pan", "note": ""}, '
                '{"quantity_text": "", "name": "wooden skewers", "note": ""}, '
                '{"quantity_text": "1 tbsp", "name": "olive oil", "note": ""}]'
            ),
        }]).to_csv(csv_path, index=False)
        load_recipes(session, csv_path)

        names = {i.name for i in session.query(Ingredient).all()}
        assert names == {"olive oil"}

    def test_third_round_equipment_entries_are_not_created_as_ingredients(self, session, tmp_path):
        import pandas as pd
        from mealplanner.etl import load_recipes

        csv_path = tmp_path / "recipes.csv"
        pd.DataFrame([{
            "title": "Test recipe", "recipe_url": "https://example.com/r3",
            "calories": 500, "serves": 4,
            "ingredients_json": (
                '[{"quantity_text": "", "name": "kitchen gloves", "note": ""}, '
                '{"quantity_text": "", "name": "butcher\'s twine", "note": ""}, '
                '{"quantity_text": "1 tbsp", "name": "olive oil", "note": ""}]'
            ),
        }]).to_csv(csv_path, index=False)
        load_recipes(session, csv_path)

        names = {i.name for i in session.query(Ingredient).all()}
        assert names == {"olive oil"}


class TestLoadRecipesPrunesStaleRecipes:
    def test_recipe_missing_from_a_fresh_csv_is_deleted(self, session, tmp_path):
        # Regression test: a recipe upserts by URL but was never deleted once its URL
        # stopped appearing in a fresh re-scrape of the same source - found live via
        # archanaskitchen.py's Hindi-language filter (a previously-loaded Hindi recipe
        # just lingered in the database, unaffected by the fresh CSV no longer listing it).
        import pandas as pd
        from mealplanner.etl import load_recipes

        csv_path = tmp_path / "recipes.csv"
        pd.DataFrame([
            {"title": "Recipe A", "recipe_url": "https://example.com/a", "calories": 500, "serves": 4},
            {"title": "Recipe B", "recipe_url": "https://example.com/b", "calories": 500, "serves": 4},
        ]).to_csv(csv_path, index=False)
        load_recipes(session, csv_path, source="testsource")
        assert session.query(Recipe).filter_by(source="testsource").count() == 2

        # Re-scrape "removes" recipe B (e.g. a language filter now excludes it).
        pd.DataFrame([
            {"title": "Recipe A", "recipe_url": "https://example.com/a", "calories": 500, "serves": 4},
        ]).to_csv(csv_path, index=False)
        load_recipes(session, csv_path, source="testsource")

        remaining = {r.url for r in session.query(Recipe).filter_by(source="testsource").all()}
        assert remaining == {"https://example.com/a"}

    def test_pruning_a_recipe_with_meal_history_does_not_raise(self, session, tmp_path):
        # Regression test: this crashed for real against the live database with
        # "FOREIGN KEY constraint failed" - a bulk Recipe delete relying on the model's
        # declared ondelete="CASCADE" for meal_history.recipe_id, but the live DB's
        # on-disk schema (created before that constraint existed) doesn't actually have
        # it, so the delete must not depend on DB-level cascade at all.
        import pandas as pd
        from mealplanner.etl import load_recipes

        csv_path = tmp_path / "recipes.csv"
        pd.DataFrame([
            {"title": "Recipe A", "recipe_url": "https://example.com/a", "calories": 500, "serves": 4},
            {"title": "Recipe B", "recipe_url": "https://example.com/b", "calories": 500, "serves": 4},
        ]).to_csv(csv_path, index=False)
        load_recipes(session, csv_path, source="testsource")
        recipe_b = session.query(Recipe).filter_by(url="https://example.com/b").one()
        recipe_b_id = recipe_b.id
        session.add(MealHistory(recipe_id=recipe_b_id, meal_type="dinner", family_size=4))
        session.commit()

        pd.DataFrame([
            {"title": "Recipe A", "recipe_url": "https://example.com/a", "calories": 500, "serves": 4},
        ]).to_csv(csv_path, index=False)
        load_recipes(session, csv_path, source="testsource")

        assert session.query(Recipe).filter_by(url="https://example.com/b").count() == 0
        assert session.query(MealHistory).filter_by(recipe_id=recipe_b_id).count() == 0

    def test_recipe_from_a_different_source_is_never_pruned(self, session, tmp_path):
        # Reloading source A's CSV must never touch source B's recipes, even if B's
        # recipe URL simply isn't in A's CSV (which is true of every recipe not from A).
        import pandas as pd
        from mealplanner.etl import load_recipes

        other_recipe = Recipe(
            url="https://example.com/other-source-recipe", source="othersource",
            title="Other", calories=500, serves=4,
        )
        session.add(other_recipe)
        session.commit()

        csv_path = tmp_path / "recipes.csv"
        pd.DataFrame([
            {"title": "Recipe A", "recipe_url": "https://example.com/a", "calories": 500, "serves": 4},
        ]).to_csv(csv_path, index=False)
        load_recipes(session, csv_path, source="testsource")

        assert session.query(Recipe).filter_by(url="https://example.com/other-source-recipe").count() == 1

    def test_engaged_recipe_dropped_by_the_max_recipes_cap_is_not_pruned(self, session, tmp_path):
        # A recipe excluded from this run purely by the max_recipes sampling cap is
        # still genuinely present in the source's full CSV - pruning must be based on
        # the full, uncapped URL set, not just what happened to be sampled this run.
        import pandas as pd
        from mealplanner.etl import load_recipes

        csv_path = tmp_path / "recipes.csv"
        pd.DataFrame([
            {"title": "Recipe A", "recipe_url": "https://example.com/a", "calories": 500, "serves": 4},
            {"title": "Recipe B", "recipe_url": "https://example.com/b", "calories": 500, "serves": 4},
        ]).to_csv(csv_path, index=False)
        load_recipes(session, csv_path, source="testsource")

        load_recipes(session, csv_path, source="testsource", max_recipes=1)

        remaining = {r.url for r in session.query(Recipe).filter_by(source="testsource").all()}
        assert remaining == {"https://example.com/a", "https://example.com/b"}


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
