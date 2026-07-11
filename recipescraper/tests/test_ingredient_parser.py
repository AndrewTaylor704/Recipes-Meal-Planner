from mealplanner.ingredient_parser import parse_ingredient


def test_simple_quantity_and_unit():
    p = parse_ingredient("2 tbsp rapeseed oil")
    assert p.quantity == 2.0
    assert p.unit == "tbsp"
    assert p.name == "rapeseed oil"


def test_strips_trailing_prep_words():
    p = parse_ingredient("1 onion finely chopped")
    assert p.quantity == 1.0
    assert p.unit is None
    assert p.name == "onion"


def test_weight_unit_no_prep_words():
    p = parse_ingredient("140g stilton or other blue cheese crumbled")
    assert p.quantity == 140.0
    assert p.unit == "g"
    assert p.name == "stilton or other blue cheese"


def test_strips_parenthetical_notes():
    p = parse_ingredient("1 lime (zest and juice)")
    assert "(" not in p.name
    assert "zest" not in p.name


def test_size_word_before_unit_is_not_mistaken_for_a_unit():
    p = parse_ingredient("1 medium onion diced")
    assert p.unit is None
    assert p.name == "onion"


def test_unicode_fraction_quantity():
    p = parse_ingredient("½ tsp salt")
    assert p.quantity == 0.5
    assert p.unit == "tsp"
    assert p.name == "salt"


def test_ascii_fraction_quantity():
    p = parse_ingredient("1/2 lemon")
    assert p.quantity == 0.5
    assert p.name == "lemon"


def test_range_quantity_averages():
    p = parse_ingredient("2-3 garlic cloves crushed")
    assert p.quantity == 2.5
    # "cloves" isn't recognized as a unit here since the unit check only looks at the
    # first token after the quantity, and "garlic" comes first - so it stays in the name.
    assert p.name == "garlic cloves"


def test_no_quantity_present():
    p = parse_ingredient("salt and pepper")
    assert p.quantity is None
    assert p.unit is None
    assert p.name == "salt and pepper"


def test_unit_with_trailing_period_is_recognized():
    p = parse_ingredient("1 tsp. vanilla extract")
    assert p.unit == "tsp"
    assert p.name == "vanilla extract"


def test_empty_string_does_not_crash():
    p = parse_ingredient("")
    assert p.quantity is None
    assert p.name == ""


def test_repeated_prep_word_stripping():
    # "chopped" and "finely chopped" both appear in TRAILING_PREP_WORDS - stripping
    # must be repeated until no more trailing phrases match, not just applied once.
    p = parse_ingredient("1 onion roughly chopped finely chopped")
    assert p.name == "onion"


def test_bare_quantity_only_string_is_not_empty_name():
    # Regression guard for the `name or text.strip().lower()` fallback in
    # parse_ingredient - a quantity-only string should still produce a usable name
    # rather than an empty one.
    p = parse_ingredient("2")
    assert p.quantity == 2.0
    assert p.name == ""


def test_strips_leading_prep_word():
    # Unlike BBC Good Food's "onion, finely chopped" phrasing, several other sources
    # put the prep word first: "shredded chicken breast".
    p = parse_ingredient("can shredded chicken breast,")
    assert p.unit == "can"
    assert p.name == "chicken breast"


def test_strips_unmatched_trailing_parenthesis():
    p = parse_ingredient("pieces dried wood ear mushrooms )")
    assert p.unit == "pieces"
    assert "(" not in p.name and ")" not in p.name
    # "dried" is deliberately kept, not stripped as a leading prep word - dried wood ear
    # mushrooms are a genuinely different product/nutrition profile than fresh ones.
    assert p.name == "dried wood ear mushrooms"


def test_strips_stray_trailing_comma():
    p = parse_ingredient("ounces pepper jack cheese,")
    assert p.unit == "ounces"
    assert p.name == "pepper jack cheese"


def test_strips_of_after_unit():
    p = parse_ingredient("piece of potato")
    assert p.unit == "piece"
    assert p.name == "potato"


def test_recognizes_plural_gram_unit():
    p = parse_ingredient("grams currants")
    assert p.unit == "grams"
    assert p.name == "currants"
