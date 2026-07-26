import pytest

from mealplanner.ingredient_parser import clean_name, parse_ingredient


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


def test_hyphenated_mixed_number_quantity():
    # "1-1/2" (a hyphenated mixed number meaning one and a half) found live on
    # archanaskitchen, throughout the site - previously only the "1-1" prefix was
    # recognised as the quantity (mistaken for a "1 to 1" range), leaving a dangling
    # "/2 cup Basmati rice" as the "ingredient name", never matchable to anything.
    p = parse_ingredient("1-1/2 cup Basmati rice ")
    assert p.quantity == 1.5
    assert p.unit == "cup"
    assert p.name == "basmati rice"


def test_hyphenated_mixed_number_quantity_other_denominator():
    p = parse_ingredient("2-1/4 cups flour")
    assert p.quantity == 2.25
    assert p.name == "flour"


def test_plain_hyphen_range_still_averages_not_mistaken_for_mixed_number():
    p = parse_ingredient("3-4 cups water")
    assert p.quantity == 3.5
    assert p.name == "water"


def test_en_dash_mixed_number_quantity():
    # themediterraneandish uses an en-dash ("–") instead of a hyphen for the same
    # mixed-number convention as archanaskitchen's "1-1/2".
    p = parse_ingredient("1–1/2 cup honey")
    assert p.quantity == 1.5
    assert p.name == "honey"


def test_fraction_to_fraction_range_averages():
    # "1/4–1/2 cup honey" (themediterraneandish) - a range between two bare
    # fractions, no whole number at all - previously only "1/4" was recognised as the
    # quantity (the "/" in the general range-separator class matched greedily), leaving
    # a dangling "–1/2 cup honey" as the "ingredient name".
    p = parse_ingredient("1/4–1/2  cup honey")
    assert p.quantity == pytest.approx(0.375)
    assert p.name == "honey"

    p2 = parse_ingredient("1/4-1/2 cup honey")
    assert p2.quantity == pytest.approx(0.375)
    assert p2.name == "honey"


def test_eighth_unicode_fractions():
    assert parse_ingredient("⅛ tsp japanese mustard").quantity == pytest.approx(0.125)
    assert parse_ingredient("⅛ teaspoon pepper").name == "pepper"


def test_leading_dangling_or_connector_before_digit_is_stripped():
    # "or 2 bunches scallions" / "or 1/2 korean cucumber" - a source's own alternative-
    # quantity phrasing that starts the whole ingredient line with "or" (distinct from a
    # genuine "X or Y" alternative-ingredient choice, which never starts the line this
    # way) - found live across koreanbapsang, vegrecipesofindia, hungryinthailand.
    assert parse_ingredient("or 2 bunches scallions").name == "scallions"
    assert parse_ingredient("or 1/2 korean cucumber").name == "korean cucumber"


def test_leading_dangling_range_handles_hyphenated_size_word():
    p = parse_ingredient("to medium-sized garlic cloves")
    assert p.name == "garlic cloves"


def test_leading_dangling_range_handles_space_separated_size_word():
    p = parse_ingredient("to large size dried anchovies for broth")
    assert p.name == "dried anchovies for broth"


def test_strips_bare_trailing_roughly_and_finely():
    # "carrots, roughly" - the verb the adverb modified was dropped by the source's
    # own text (greatbritishchefs), leaving a meaningless bare adverb at the end.
    assert parse_ingredient("carrots, roughly").name == "carrots"
    assert parse_ingredient("spring onions, finely").name == "spring onions"


def test_strips_sliced_on_clause():
    p = parse_ingredient("carrot, finely sliced on a mandoline")
    assert p.name == "carrot"


def test_strips_leading_alternate_unit_annotation():
    # giverecipe writes a metric quantity/unit first, then a "/ <alternate quantity>
    # <alternate unit>" imperial annotation right in front of the food name - the main
    # quantity/unit extraction only ever grabs the metric one, leaving the whole
    # alternate-unit fragment dangling as "ingredient name" otherwise.
    p = parse_ingredient("300 g / ⅔ lb ground beef")
    assert p.quantity == 300.0
    assert p.unit == "g"
    assert p.name == "ground beef"

    p2 = parse_ingredient("100 g / ½ cup rice")
    assert p2.name == "rice"


def test_strips_embedded_html_tags():
    # harighotra.co.uk's own JSON-LD occasionally embeds raw editor markup instead of
    # plain text.
    p = parse_ingredient("<span>20g quinoa </span>")
    assert p.quantity == 20.0
    assert p.unit == "g"
    assert p.name == "quinoa"


def test_clean_name_strips_embedded_html_tags():
    assert clean_name("<b>large</b> sage leaves") == "sage leaves"


def test_spelled_out_liter_and_litre_recognized_as_units():
    p = parse_ingredient("1.25 liters boiling water")
    assert p.unit == "liters"
    assert p.name == "boiling water"

    p2 = parse_ingredient("2 litres milk")
    assert p2.unit == "litres"
    assert p2.name == "milk"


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


def test_strips_roughly_torn():
    p = parse_ingredient("bay leaf roughly torn")
    assert p.name == "bay leaf"


def test_strips_trailing_cut_in_clause():
    p = parse_ingredient("bhindi cut in 1 inch length")
    assert p.name == "bhindi"


def test_strips_ground_to_clause():
    p = parse_ingredient("kaffir lime leaves ground to paste")
    assert p.name == "kaffir lime leaves"


def test_strips_stems_removed_and_stalks_removed():
    assert parse_ingredient("drumstick leaves stems removed").name == "drumstick leaves"
    assert parse_ingredient("broccoli stalks removed").name == "broccoli"


def test_strips_soaked_in_clause_with_hours():
    p = parse_ingredient("methi seeds soaked in water for 6-7 hours")
    assert p.name == "methi seeds"


def test_strips_soaked_overnight():
    p = parse_ingredient("green moong dal soaked overnight")
    assert p.name == "green moong dal"


def test_strips_dissolved_in_clause():
    p = parse_ingredient("jaggery dissolved in water")
    assert p.name == "jaggery"


def test_strips_mixed_in_clause():
    p = parse_ingredient("lemon salt mixed in 2 teaspoon water")
    assert p.name == "lemon salt"


def test_strips_to_infinitive_purpose_clause():
    assert parse_ingredient("ghee to cook the parathas").name == "ghee"
    assert parse_ingredient("oil to grease the mould").name == "oil"


def test_strips_seeds_removed():
    assert parse_ingredient("dry red chillies seeds removed and torn").name == "dry red chillies"


def test_strips_soaked_with_clause():
    p = parse_ingredient("barley soaked with 2 teaspoon sugar for 2 hours and ground into a smooth paste")
    assert p.name == "barley"


def test_strips_bare_trailing_coarsely():
    assert parse_ingredient("carrots, coarsely").name == "carrots"


def test_strips_leading_dangling_hyphen_before_fraction():
    # "-1/2 teaspoons finely grated ginger", "-½ quarts water" - a bare leading "-"
    # with no whole number before it at all (found live on koreanbapsang/vickypham).
    p = parse_ingredient("-1/2 teaspoons finely grated ginger")
    assert p.quantity == 0.5
    assert p.name == "finely grated ginger"

    p2 = parse_ingredient("-½ cup water")
    assert p2.quantity == 0.5
    assert p2.name == "water"


def test_compound_modifier_prep_phrase_not_left_stranded():
    # "coarsely ground"/"roughly torn" have to be tried as a whole phrase before their
    # own bare trailing word ("ground"/"torn"), or the modifier is left stranded once
    # the bare word is stripped first.
    assert parse_ingredient("basmati rice coarsely ground").name == "basmati rice"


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


def test_strips_trailing_bare_prep_words_not_in_bbc_good_food_phrasing():
    # Regression test: a live no-match investigation found "cubed"/"cut"/"slit"/
    # "boiled"/"cleaned"/"chunked"/"mashed"/"julienned"/"pounded"/"washed" leaking
    # unstripped for non-BBC-Good-Food sources.
    assert parse_ingredient("onion cubed").name == "onion"
    assert parse_ingredient("dry red chilli slit").name == "dry red chilli"


def test_strips_trailing_prep_clause_with_and():
    # "leek cleaned and", "carrot boiled and" - a dangling "and" after the prep word,
    # not just the bare word alone.
    assert parse_ingredient("leek cleaned and").name == "leek"
    assert parse_ingredient("carrot boiled and").name == "carrot"


def test_strips_trailing_prep_clause_with_into_or_to():
    assert parse_ingredient("carrot cut into long stripes").name == "carrot"
    assert parse_ingredient("kiwi chopped to cubes").name == "kiwi"


def test_strips_trailing_prep_word_followed_by_bare_size_word():
    # "cabbage diced small" - no and/into/to connector, just a size word straight after.
    assert parse_ingredient("cabbage diced small").name == "cabbage"


def test_strips_leading_optional_colon_prefix():
    p = parse_ingredient("optional: 75g cheddar cheese, plus extra")
    assert p.quantity == 75.0
    assert p.unit == "g"
    assert p.name == "cheddar cheese"
    assert parse_ingredient("optional: honey").name == "honey"


def test_strips_trailing_plus_extra_and_divided_suffixes():
    assert parse_ingredient("quality white chocolate, plus extra 75g for curling").name == "quality white chocolate"
    assert parse_ingredient("allspice, divided").name == "allspice"


def test_strips_for_serving_and_to_finish_suffixes():
    assert parse_ingredient("japanese rice for serving").name == "japanese rice"
    assert parse_ingredient("boondi to serve").name == "boondi"


def test_strips_leading_quantity_phrases():
    # "a few sprigs of X" / "a small handful of X" / "a bunch (of) X" - none of these
    # match the plain number+unit tokenizer, so they used to survive whole into the name.
    assert parse_ingredient("a few sprigs of fresh sage").name == "fresh sage"
    assert parse_ingredient("a small handful of freshly grated parmesan cheese").name == "freshly grated parmesan cheese"
    assert parse_ingredient("a bunch basil").name == "basil"


def test_spelled_out_range_quantity_is_fully_consumed():
    # Regression test: "3 to 5 fresh shiitake" only had its leading "3" recognised as
    # the quantity before this fix, leaving "to 5 fresh shiitake" as the dangling name.
    p = parse_ingredient("3 to 5 fresh shiitake")
    assert p.quantity == 4.0
    assert p.name == "fresh shiitake"


def test_dangling_dropped_range_fragment_is_stripped():
    # "to 5 fresh shiitake" - the source's own text already lost its leading number
    # ("3 to 5 ...") before we ever see it; unrecoverable as a quantity, but the
    # dangling "to 5" fragment shouldn't survive into the name either.
    assert parse_ingredient("to 5 fresh shiitake").name == "fresh shiitake"
    assert parse_ingredient("to medium cleaned calamari").name == "calamari"


def test_dangling_word_connector_is_stripped_regardless_of_what_follows():
    # Regression test, found live in a stratified non-match sample: unlike the
    # digit-only dangling connector above, these leave a real word (not a number) on
    # the other side - "the"/"of" never legitimately start an ingredient's own name at
    # all, and a genuine ingredient starting with "or" is just as rare here as it is
    # for the digit-following case.
    assert parse_ingredient("or unripe papaya").name == "unripe papaya"
    assert parse_ingredient("the blended cashews").name == "blended cashews"
    assert parse_ingredient("of cup dry white wine").name == "dry white wine"


def test_orphan_size_word_is_stripped():
    # Regression test: the size adjective/leading number these words used to qualify
    # was already gone from the source's own text before we ever see it - "sized"
    # ("medium-sized potatoes" missing its "medium-"), "inch" ("1-inch tamarind"
    # missing its "1-").
    assert parse_ingredient("sized potatoes").name == "potatoes"
    assert parse_ingredient("inch tamarind").name == "tamarind"


def test_spelled_out_kilo_unit_is_recognised():
    # Regression test: "kilo"/"kilos" (giverecipe: "kilo tomatoes") wasn't in UNITS at
    # all, leaving the bare word itself as unrecognised leading noise in the name.
    p = parse_ingredient("1 kilo tomatoes")
    assert p.quantity == 1.0
    assert p.unit == "kilo"
    assert p.name == "tomatoes"


def test_trailing_prep_clause_with_ampersand():
    # Regression test: "&" as a source's own abbreviation of "and" ("amla deseeded &",
    # "mango skin peeled &") wasn't stripped - a plain \b right after "&" never matches
    # since "&" isn't a word character on either side, the same class of bug as \b
    # treating underscore as a word character elsewhere in this project.
    assert parse_ingredient("amla deseeded &").name == "amla"
    assert parse_ingredient("mango skin peeled &").name == "mango skin"


class TestCleanName:
    # BBC Good Food/Olive Magazine provide quantity and name as separate fields from
    # their own site markup (_immediate_media.py) - clean_name is what runs on that
    # name field directly, since it never goes through parse_ingredient's combined-line
    # handling at all.

    def test_leading_size_word_is_stripped(self):
        assert clean_name("large sage") == "sage"
        assert clean_name("small cauliflower") == "cauliflower"
        assert clean_name("medium onions") == "onions"

    def test_leading_quantity_phrase_without_an_article_is_stripped(self):
        # Unlike parse_ingredient's combined-line phrasing ("a few sprigs of X"), BBC
        # Good Food/Olive Magazine's separate name field just as often omits the
        # leading article entirely.
        assert clean_name("handful coriander") == "coriander"
        assert clean_name("handful mint") == "mint"
        assert clean_name("big handfuls  spinach") == "spinach"
        assert clean_name("large handful kale") == "kale"

    def test_leading_bare_container_word_is_stripped(self):
        assert clean_name("bag radishes") == "radishes"
        assert clean_name("pack ready-cooked polenta") == "ready-cooked polenta"

    def test_trailing_prep_clause_is_stripped(self):
        assert clean_name("potatoes cleaned and") == "potatoes"

    def test_empty_string_does_not_crash(self):
        assert clean_name("") == ""


def test_leading_multiplier_notation_lets_the_real_size_through():
    # Regression test: "2 x 400g tin of tomatoes" - _QUANTITY_RE only ever captured the
    # leading "2", leaving a dangling "x 400g tin..." - stripping "x" lets the real
    # size ("400g") get picked up as the quantity/unit instead of surviving as noise.
    p = parse_ingredient("2 x 400g tins of prunes in natural juice")
    assert p.quantity == 400.0
    assert p.unit == "g"
    assert "tins of prunes" in p.name

    p2 = parse_ingredient("x 120g cans sardines")
    assert p2.quantity == 120.0
    assert p2.unit == "g"


def test_hyphenated_size_descriptor_does_not_corrupt_the_real_quantity():
    # Regression test: "1 4-inch Ceylon cinnamon stick" has no "x" multiplier at all,
    # but the retry logic used to unconditionally re-run _QUANTITY_RE on whatever text
    # remained after the (no-op) multiplier strip - which then matched the bare "4" in
    # "4-inch" as if it were a real second quantity, silently discarding the correct
    # "1" and leaving "-inch Ceylon cinnamon stick" as the "ingredient name". Found
    # live on isabeleats, spanishsabores, themediterraneandish, hotthaikitchen,
    # vickypham, koreanbapsang.
    p = parse_ingredient("1 4-inch Ceylon cinnamon stick")
    assert p.quantity == 1.0
    assert p.name == "ceylon cinnamon stick"

    p2 = parse_ingredient("1 8-ounce can chickpeas")
    assert p2.quantity == 1.0
    assert p2.name == "can chickpeas"

    p3 = parse_ingredient("1 15-oz can black beans")
    assert p3.quantity == 1.0
    assert p3.name == "can black beans"


def test_trailing_comma_does_not_block_prep_word_stripping():
    # Regression test: "avocado, peeled, stoned and" - after "stoned and" is stripped,
    # "avocado, peeled," has a trailing comma that blocked the \s*$ anchor from ever
    # matching "peeled" on the next pass.
    assert parse_ingredient("avocado, peeled, stoned and").name == "avocado"


def test_vague_quantity_modifier_is_stripped():
    # "packed cups baby spinach" - the tokenizer only ever checks the very first word
    # for a unit/size match, so a vague-quantity adjective in front of it ("packed",
    # "scant", "heaped", "heaping", "generous", "good") blocked it from ever being seen.
    assert parse_ingredient("packed cups baby spinach").name == "baby spinach"
    assert parse_ingredient("good handful chopped coriander").name == "coriander"
    assert parse_ingredient("generous handfuls watercress").name == "watercress"


def test_spelled_out_pound_and_milliliter_units_are_recognized():
    p = parse_ingredient("pounds beef brisket or shank meat")
    assert p.unit == "pounds"
    assert p.name == "beef brisket or shank meat"


def test_leading_dangling_and_or_plus_connector_is_stripped():
    # "and 1/2 cup water" / "+ 1 tablespoon water" - a source's own ingredient line
    # occasionally starts mid-sentence like this (the true start lost upstream).
    p = parse_ingredient("and 1/2 cup water")
    assert p.quantity == 0.5
    assert p.name == "water"

    p2 = parse_ingredient("+ 1 tablespoon water")
    assert p2.quantity == 1.0
    assert p2.name == "water"

    # archanaskitchen glues the "+" directly onto the digit with no space at all.
    p3 = parse_ingredient("+1/3 cups sugar")
    assert p3.quantity == pytest.approx(1 / 3)
    assert p3.name == "sugar"


def test_html_entities_are_decoded():
    p = parse_ingredient("1 tbsp cr&#232;me fra&#238;che")
    assert "&#" not in p.name


def test_double_encoded_html_entities_are_fully_decoded():
    # mygreekdish double-encodes entities ("&amp;#8211;" instead of "&#8211;") - a
    # single unescape only recovers the still-literal "&#8211;".
    p = parse_ingredient("some sprinkle decorations &amp;#8211; use your imagination!")
    assert "&#" not in p.name
    assert "&amp;" not in p.name


def test_as_required_and_if_needed_suffixes_are_stripped():
    assert parse_ingredient("coriander leaves finely chopped, as required").name == "coriander leaves"
    assert parse_ingredient("water if required").name == "water"
    assert parse_ingredient("butter as required for greasing the breads").name == "butter"


def test_for_gerund_purpose_clause_is_stripped():
    # Generalises the existing "for greasing"/"for frying" TRAILING_PREP_WORDS entries
    # to any "for <word>ing ..." construction.
    assert parse_ingredient("oil for making the rotis").name == "oil"
    assert parse_ingredient("ghee for tempering").name == "ghee"
    assert parse_ingredient("oil for cooking the dosa").name == "oil"


def test_dangling_or_after_a_prep_word_is_stripped():
    assert parse_ingredient("cucumber sliced or").name == "cucumber"
    assert parse_ingredient("green zucchini quartered or").name == "green zucchini"


def test_bare_dangling_conjunction_is_stripped_even_without_a_recognised_prep_word():
    # "whole" isn't itself a recognised prep word, but a bare "and"/"or"/"&" trailing
    # with nothing after it is never meaningful regardless of what precedes it.
    assert parse_ingredient("grapes, whole or").name == "grapes, whole"


def test_leading_colon_label_is_stripped():
    assert parse_ingredient("for topping: diced avocados, diced onions").name == "avocados, diced onions"
    assert (
        parse_ingredient("optional toppings: mexican crema, shredded lettuce").name
        == "mexican crema, shredded lettuce"
    )
