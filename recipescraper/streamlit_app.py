"""Interactive UI for the meal planner (any planning period - a few days to several weeks).

Run from the recipescraper/ directory:
    .venv/Scripts/streamlit.exe run streamlit_app.py
"""

from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from mealplanner.corrections import record_correction
from mealplanner.cuisines import cuisine_options_by_region
from mealplanner.etl import DB_PATH, reload_database
from mealplanner.models import Base, Recipe, Supermarket
from mealplanner.pdf_export import export_plan_to_pdf
from mealplanner.planner import (
    DEFAULT_BRITISH_FRACTION,
    DIETARY_FLAGS,
    build_plan_from_selection,
    generate_shortlist,
    mark_plan_cooked,
    replace_meal,
)
from mealplanner.preferences import load_preferences, save_preferences
from mealplanner.rescrape_control import rescrape_status, start_rescrape
from mealplanner.substitutes import find_substitute

st.set_page_config(page_title="Meal Planner", page_icon="🍲", layout="wide")

# Layered on top of .streamlit/config.toml's colour theme - config.toml can't touch
# typography, spacing, or per-element styling, so the rest of the visual identity
# (the heading font, card treatment for each planned meal, metric styling, ...) lives
# here instead. Targets Streamlit's own stable data-testid hooks rather than guessing
# at generated class names, so this survives Streamlit version bumps better than most
# CSS-injection approaches.
st.markdown(
    """
    <style>
    @import url('https://fonts.googleapis.com/css2?family=Fraunces:opsz,wght@9..144,500;9..144,600&display=swap');

    h1, h2, h3 { font-family: 'Fraunces', Georgia, serif; font-weight: 600; letter-spacing: -0.01em; }
    h1 { font-size: 2.4rem; }

    /* Each planned meal's st.container(border=True) - the only bordered container in
       the app, so this selector is safe to style globally rather than needing a
       per-instance key. */
    [data-testid="stVerticalBlockBorderWrapper"] {
        border-radius: 14px;
        border: 1px solid rgba(193, 101, 47, 0.18);
        box-shadow: 0 1px 3px rgba(46, 38, 32, 0.06);
        transition: box-shadow 0.15s ease, transform 0.15s ease;
    }
    [data-testid="stVerticalBlockBorderWrapper"]:hover {
        box-shadow: 0 4px 14px rgba(46, 38, 32, 0.10);
        transform: translateY(-1px);
    }

    /* st.metric cards (total cost / calories / coverage / protein) - plain text by
       default, given a card treatment to match the meal cards below them. */
    [data-testid="stMetric"] {
        background: #FFFFFF;
        border: 1px solid rgba(193, 101, 47, 0.15);
        border-radius: 12px;
        padding: 0.9rem 1rem 0.7rem;
    }
    [data-testid="stMetricLabel"] { font-size: 0.8rem; opacity: 0.75; }

    button[kind="primary"] { border-radius: 8px; font-weight: 600; }
    [data-testid="stSidebar"] button { border-radius: 8px; }

    [data-testid="stSidebar"] h2 { font-family: 'Fraunces', Georgia, serif; }
    </style>
    """,
    unsafe_allow_html=True,
)

# Recipes are all dinner-focused (one meal/day), so a planning period maps straight to a
# number of meals - "1 week" needs 7 dinners, "3 days" needs 3. Custom falls back to
# letting the user pick an exact meal count directly, for anything the presets don't cover.
PERIOD_PRESETS = {
    "3 days": 3,
    "5 days": 5,
    "1 week": 7,
    "10 days": 10,
    "2 weeks": 14,
    "3 weeks": 21,
    "4 weeks": 28,
    "Custom": None,
}


@st.cache_resource
def get_engine():
    engine = create_engine(f"sqlite:///{DB_PATH}")
    Base.metadata.create_all(engine)
    return engine


def set_recipe_flag(recipe_id: int, field: str, value: bool) -> None:
    with Session(get_engine()) as session:
        recipe = session.get(Recipe, recipe_id)
        setattr(recipe, field, value)
        session.commit()


def report_wrong_match(ingredient_id: int, product_id: int, suggested_ingredient_name: str) -> None:
    with Session(get_engine()) as session:
        record_correction(session, ingredient_id, product_id, suggested_ingredient_name or None)


def available_supermarkets() -> list[tuple[str, str]]:
    with Session(get_engine()) as session:
        return [(s.slug, s.name) for s in session.query(Supermarket).all()]


def cuisine_groups() -> dict[str, list[str]]:
    """Canonical cuisine names grouped by region (South Asian, East Asian, ...) -
    restricted to ones with at least one matching recipe currently in the database.
    See mealplanner.cuisines for why the raw scraped cuisine field can't be used directly."""
    with Session(get_engine()) as session:
        rows = session.query(Recipe.cuisine).filter(Recipe.cuisine.isnot(None)).distinct().all()
        raw_values = {r[0] for r in rows if r[0]}
    return cuisine_options_by_region(raw_values)


def flat_cuisine_options(groups: dict[str, list[str]]) -> list[str]:
    """Region-then-name ordering so a plain st.multiselect's dropdown reads as visually
    grouped blocks, without needing native optgroup support."""
    return [name for region in sorted(groups) for name in groups[region]]


def cuisine_label(name: str, groups: dict[str, list[str]]) -> str:
    for region, names in groups.items():
        if name in names:
            return f"{region} — {name}"
    return name


def counts_editor(label: str, options: list[str], format_func=str, key: str = "") -> dict[str, int]:
    """A "pick some, then set a count for each" widget - replaces the old free-text
    "name:count, name:count" inputs (which the comma/colon syntax made easy to typo and
    hard to discover) with a multiselect followed by an editable little table, one row
    per selection, defaulting each to a count of 1."""
    chosen = st.multiselect(label, options=options, format_func=format_func, key=f"{key}_select")
    if not chosen:
        return {}
    rows = pd.DataFrame({"Item": [format_func(c) for c in chosen], "Meals": [1] * len(chosen)})
    edited = st.data_editor(
        rows, hide_index=True, width="stretch", key=f"{key}_editor",
        disabled=["Item"],
        column_config={"Meals": st.column_config.NumberColumn(min_value=1, max_value=28, step=1)},
    )
    label_to_name = {format_func(c): c for c in chosen}
    return {
        label_to_name[row["Item"]]: int(row["Meals"])
        for _, row in edited.iterrows()
        if row["Item"] in label_to_name
    }


def parse_exclude_text(text: str) -> list[str]:
    return [t.strip().lower() for t in text.split(",") if t.strip()]


def swap_meal(
    plan, index, family_size, dietary_filters, exclude_text, max_time, avoid_recent_days,
    include_cuisines, exclude_cuisines, exclude_dietary_flags,
):
    return replace_meal(
        plan, index, family_size, dietary_filters, parse_exclude_text(exclude_text),
        max_total_time=max_time or None, avoid_recent_days=avoid_recent_days or None,
        included_cuisines=include_cuisines or None, excluded_cuisines=exclude_cuisines or None,
        excluded_dietary_flags=exclude_dietary_flags or None,
    )


MEAL_TYPE_LABELS = {"dinner": "Dinner", "lunch": "Lunch"}

# Every sidebar preference persisted between sessions (see mealplanner.preferences) is
# read into st.session_state before its widget is created (only when the key isn't
# already set - i.e. only on the very first run of a fresh session, never overriding a
# value the user has already changed this session) via these small helpers, then written
# straight from st.session_state each rerun, keyed by the same name as the widget's key=.
_prefs = load_preferences()


def _restore(key: str, default):
    st.session_state.setdefault(key, _prefs.get(key, default))


def _restore_choice(key: str, options, default):
    saved = _prefs.get(key, default)
    st.session_state.setdefault(key, saved if saved in options else default)


def _restore_multi(key: str, options) -> None:
    if key not in st.session_state:
        saved = _prefs.get(key, [])
        st.session_state[key] = [v for v in saved if v in options]


st.title("🍲 Meal Planner")

with st.expander("📡 Data & scraping"):
    status = rescrape_status()
    if status:
        started = datetime.fromtimestamp(status["started_at"]).strftime("%H:%M:%S on %d %b")
        st.info(
            f"Full rescrape running since {started} (PID {status['pid']}) - this can take "
            "several hours. Some supermarket spiders need a visible Chrome window and will "
            "take over your mouse/keyboard while they run."
        )
        if st.button("Refresh status"):
            st.rerun()
        log_path = Path(status["log_path"])
        if log_path.exists():
            with st.expander("Progress log"):
                st.code(log_path.read_text(encoding="utf-8", errors="replace")[-4000:])
    else:
        col1, col2 = st.columns(2)
        with col1:
            if st.button("Reload database from latest scrapes"):
                with st.spinner("Reloading from whatever's already been scraped ..."):
                    log_lines = reload_database()
                st.success("Database reloaded.")
                with st.expander("Reload log", expanded=True):
                    st.code("\n".join(log_lines))
        with col2:
            if st.button("Start full rescrape (background)"):
                try:
                    start_rescrape()
                except RuntimeError as exc:
                    st.error(str(exc))
                else:
                    st.rerun()
        st.caption(
            "**Reload** just re-reads whatever's already been scraped into the CSVs on "
            "disk - fast (seconds), safe, no network calls. **Start full rescrape** fetches "
            "fresh data from every recipe site and supermarket - can take several hours, "
            "and 4 supermarket spiders need a visible Chrome window that takes over your "
            "mouse and keyboard while they run, so don't start it if you need this computer "
            "for a while."
        )

with st.sidebar:
    st.header("⚙️ Preferences")
    _restore("family_size", 4)
    family_size = st.number_input("Family size", 1, 12, key="family_size")

    period_options = list(PERIOD_PRESETS.keys())
    _restore_choice("period_label", period_options, "1 week")
    period_label = st.selectbox("Planning period", options=period_options, key="period_label")
    if PERIOD_PRESETS[period_label] is None:
        _restore("num_meals_custom", 7)
        num_meals = st.number_input("Number of meals", 1, 60, key="num_meals_custom")
    else:
        num_meals = PERIOD_PRESETS[period_label]
        st.caption(f"{num_meals} meals (one dinner/day)")

    _restore("calories", 650)
    calories = st.number_input("Calories per person per dinner", 200, 2000, step=50, key="calories")

    _restore("include_lunches", False)
    include_lunches = st.checkbox("Also plan and buy lunches", key="include_lunches")
    if include_lunches:
        _restore("lunch_calories", 450)
        lunch_calories = st.number_input("Calories per person per lunch", 200, 2000, step=50, key="lunch_calories")
        st.caption(f"{num_meals} lunches (one per dinner-day)")
    else:
        lunch_calories = None
    st.caption("Calorie targets are approximate - the planner aims close, not exact.")

    _restore("protein_target", 0)
    protein_target = st.number_input(
        "Protein per person per meal in grams (0 = no target)", 0, 150, step=5, key="protein_target"
    )
    _restore("max_time", 0)
    max_time = st.number_input("Max total cook time in minutes (0 = no limit)", 0, 240, step=5, key="max_time")
    _restore("avoid_recent_days", 21)
    avoid_recent_days = st.number_input(
        "Don't repeat a meal planned within this many days (0 = no limit)", 0, 90, step=7, key="avoid_recent_days"
    )

    st.subheader("Dietary filters")
    dietary_filters = {}
    cols = st.columns(2)
    for i, flag in enumerate(DIETARY_FLAGS):
        with cols[i % 2]:
            _restore(f"diet_{flag}", False)
            dietary_filters[flag] = st.checkbox(flag.replace("_", " ").title(), key=f"diet_{flag}")

    _restore_multi("exclude_dietary_flags", list(DIETARY_FLAGS))
    exclude_dietary_flags = st.multiselect(
        "Never these (optional) - e.g. exclude vegetarian to guarantee meat/fish every meal",
        options=list(DIETARY_FLAGS),
        format_func=lambda flag: flag.replace("_", " ").title(),
        key="exclude_dietary_flags",
    )

    st.subheader("Allergies / dislikes")
    _restore("exclude_text", "")
    exclude_text = st.text_input(
        "Ingredients to avoid, comma-separated", placeholder="lamb, mushroom", key="exclude_text"
    )

    st.subheader("Style requests")

    # Not persisted like the rest - its sensible default depends on num_meals, which can
    # differ between sessions, so it's recomputed fresh each time rather than restoring a
    # raw meal count that might no longer make sense (or exceed the new num_meals).
    default_british = round(num_meals * DEFAULT_BRITISH_FRACTION)
    british_meal_target = st.number_input(
        "British recipes (BBC Good Food, Jamie Oliver, Olive Magazine)",
        min_value=0, max_value=num_meals, value=min(default_british, num_meals), step=1,
        help="Reserves this many dinner slots for a British site by default - set to 0 "
             "to turn that bias off, or raise/lower it for this plan.",
    )

    groups = cuisine_groups()
    cuisine_options = flat_cuisine_options(groups)
    label_func = lambda name: cuisine_label(name, groups)  # noqa: E731

    # Only the cuisine/dietary-flag selections are restored, not the per-row meal
    # counts from counts_editor's data_editor table (that widget's session_state is a
    # diff structure, not a simple persistable value) - a restored selection just starts
    # back at the default count of 1, quick to adjust.
    st.caption("At least N meals of a cuisine this week (falls back gracefully if the pool's thin):")
    _restore_multi("cuisine_req_select", cuisine_options)
    cuisine_requests = counts_editor(
        "Cuisine requests", cuisine_options, format_func=label_func, key="cuisine_req",
    )
    st.caption("At least N meals matching a dietary flag this week:")
    _restore_multi("dietary_req_select", list(DIETARY_FLAGS))
    dietary_requests = counts_editor(
        "Dietary requests", list(DIETARY_FLAGS),
        format_func=lambda flag: flag.replace("_", " ").title(), key="dietary_req",
    )

    _restore_multi("include_cuisines", cuisine_options)
    include_cuisines = st.multiselect(
        "Only these cuisines (optional - leave empty to allow any)",
        options=cuisine_options, format_func=label_func, key="include_cuisines",
    )
    exclude_cuisine_options = [c for c in cuisine_options if c not in include_cuisines]
    _restore_multi("exclude_cuisines", exclude_cuisine_options)
    exclude_cuisines = st.multiselect(
        "Never these cuisines (optional)",
        options=exclude_cuisine_options, format_func=label_func, key="exclude_cuisines",
    )

    supermarket_options = available_supermarkets()
    supermarket_names = dict(supermarket_options)
    _restore_multi("chosen_supermarkets", list(supermarket_names.keys()))
    chosen_supermarkets = st.multiselect(
        "Restrict to supermarkets (optional)",
        options=list(supermarket_names.keys()),
        format_func=lambda slug: supermarket_names[slug],
        key="chosen_supermarkets",
    )

    _restore("seed", 0)
    seed = st.number_input("Random seed (0 = random each time)", step=1, key="seed")

    find_options_clicked = st.button("Find meal options", type="primary", width="stretch")

    _PERSISTED_KEYS = [
        "family_size", "period_label", "num_meals_custom", "calories", "include_lunches",
        "lunch_calories", "protein_target", "max_time", "avoid_recent_days",
        "exclude_dietary_flags", "exclude_text", "cuisine_req_select", "dietary_req_select",
        "include_cuisines", "exclude_cuisines", "chosen_supermarkets", "seed",
    ] + [f"diet_{flag}" for flag in DIETARY_FLAGS]
    # Merged into (rather than replacing) the previously-saved prefs, so a value from a
    # widget that isn't rendered this run (e.g. lunch_calories while include_lunches is
    # unchecked) isn't dropped from the file just because it's temporarily out of view.
    _updated_prefs = dict(_prefs)
    for _key in _PERSISTED_KEYS:
        if _key in st.session_state:
            _updated_prefs[_key] = st.session_state[_key]
    save_preferences(_updated_prefs)

if find_options_clicked:
    try:
        slug, shortlist = generate_shortlist(
            family_size=family_size,
            num_meals=num_meals,
            calories_per_person_per_meal=calories,
            max_total_time=max_time or None,
            dietary_filters=dietary_filters,
            supermarkets=chosen_supermarkets or None,
            seed=seed or None,
            excluded_ingredients=parse_exclude_text(exclude_text),
            cuisine_requests=cuisine_requests,
            avoid_recent_days=avoid_recent_days or None,
            protein_per_person_per_meal=protein_target or None,
            included_cuisines=include_cuisines or None,
            excluded_cuisines=exclude_cuisines or None,
            excluded_dietary_flags=exclude_dietary_flags or None,
            dietary_requests=dietary_requests,
            british_meal_target=british_meal_target,
        )
    except ValueError as exc:
        st.error(str(exc))
    else:
        st.session_state.shortlist_supermarket = slug
        st.session_state.shortlist = shortlist
        st.session_state.plan = None

plan = st.session_state.get("plan")
shortlist = st.session_state.get("shortlist")

if plan is None and shortlist is None:
    st.info("Set your preferences in the sidebar and click **Find meal options** to get started.")
elif plan is None:
    # A wider, oversampled pool of candidate dinners rather than one auto-picked set -
    # avoids generate_plan's old hard "no supermarket could cover..." failure by letting
    # the user pick their own num_meals from a shortlist annotated with how buyable each
    # one actually is, instead of hoping a single algorithm-picked set clears the bar.
    supermarket_names = dict(available_supermarkets())
    supermarket_name = supermarket_names.get(st.session_state.shortlist_supermarket, st.session_state.shortlist_supermarket)
    st.subheader(f"🛍️ Meal options at {supermarket_name}")
    st.caption(
        f"Pick {num_meals} to build your plan - \"Buyable\" is the share of *that recipe's own* "
        "ingredients available here (not the whole week's), so it's a per-recipe hint, not a guarantee."
    )

    shortlist_rows = pd.DataFrame({
        "Select": [False] * len(shortlist),
        "Recipe": [item.recipe.title for item in shortlist],
        "Cuisine": [item.recipe.cuisine or "" for item in shortlist],
        "Calories": [round(item.recipe.calories) for item in shortlist],
        "Buyable": [round(item.buyable_fraction * 100) for item in shortlist],
    })
    edited_shortlist = st.data_editor(
        shortlist_rows, hide_index=True, width="stretch", key="shortlist_editor",
        disabled=["Recipe", "Cuisine", "Calories", "Buyable"],
        column_config={
            "Select": st.column_config.CheckboxColumn(),
            "Buyable": st.column_config.ProgressColumn(min_value=0, max_value=100, format="%.0f%%"),
        },
    )
    selected_positions = edited_shortlist.index[edited_shortlist["Select"]].tolist()
    st.caption(f"Selected: {len(selected_positions)} / {num_meals}")

    if st.button("Build my plan from selection", type="primary"):
        if not selected_positions:
            st.error("Select at least one recipe first.")
        else:
            selected_ids = [shortlist[i].recipe.id for i in selected_positions]
            try:
                st.session_state.plan = build_plan_from_selection(
                    selected_ids,
                    family_size=family_size,
                    supermarket_slug=st.session_state.shortlist_supermarket,
                    include_lunches=include_lunches,
                    lunch_calories_per_person_per_meal=lunch_calories,
                    protein_per_person_per_meal=protein_target or None,
                    avoid_recent_days=avoid_recent_days or None,
                    seed=seed or None,
                )
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.rerun()
else:
    num_dinners = sum(1 for pm in plan.meals if pm.meal_type == "dinner")
    num_lunches = len(plan.meals) - num_dinners
    meal_count_bit = f"{num_dinners} dinners" + (f" + {num_lunches} lunches" if num_lunches else "")
    st.subheader(f"📋 Plan: {plan.supermarket} · {meal_count_bit}")
    cols = st.columns(4) if plan.target_protein_g else st.columns(3)
    cols[0].metric("Total cost", f"£{plan.total_cost:.2f}")
    cols[1].metric("Calories (combined)", f"{plan.total_calories:.0f} / ~{plan.target_calories:.0f}")
    cols[2].metric("Ingredient coverage", f"{plan.ingredient_coverage:.0%}")
    if plan.target_protein_g:
        cols[3].metric("Protein", f"{plan.total_protein_g:.0f}g / {plan.target_protein_g:.0f}g")

    button_cols = st.columns([1, 1, 3])
    if button_cols[0].button("Mark these meals as planned"):
        mark_plan_cooked(plan, family_size)
        st.success("Recorded - these won't be suggested again for a while.")
    if st.session_state.get("shortlist") is not None and button_cols[1].button("Choose different meals"):
        st.session_state.plan = None
        st.rerun()

    st.markdown("### 🍽️ Meals")
    for i, planned_meal in enumerate(plan.meals):
        recipe = planned_meal.recipe
        with st.container(border=True):
            cols = st.columns([5, 1.2, 1, 1.4])
            cuisine_bit = f" · {recipe.cuisine}" if recipe.cuisine else ""
            meal_type_bit = MEAL_TYPE_LABELS[planned_meal.meal_type]
            history_bit = (
                f" · cooked {len(recipe.history)}x, last {recipe.history[0].planned_at:%d %b %Y}"
                if recipe.history else ""
            )
            cal_est_bit = " (est.)" if recipe.nutrition_estimated else ""
            cols[0].markdown(
                f"**{meal_type_bit}: {recipe.title}**  \n{recipe.calories:.0f} kcal/serving{cal_est_bit} · {recipe.difficulty or 'n/a'}{cuisine_bit}{history_bit}"
            )

            fav_key = f"fav_{recipe.id}_{i}"
            fav = cols[1].checkbox("Favourite", value=recipe.is_favorite, key=fav_key)
            if fav != recipe.is_favorite:
                set_recipe_flag(recipe.id, "is_favorite", fav)
                recipe.is_favorite = fav

            rating_key = f"rating_{recipe.id}_{i}"
            rating_index = st.feedback(
                "stars", key=rating_key,
                default=(recipe.user_rating - 1) if recipe.user_rating else None,
            )
            new_rating = (rating_index + 1) if rating_index is not None else None
            if new_rating != recipe.user_rating:
                set_recipe_flag(recipe.id, "user_rating", new_rating)
                recipe.user_rating = new_rating

            if cols[2].button("Swap", key=f"swap_{recipe.id}_{i}"):
                st.session_state.plan = swap_meal(
                    plan, i, family_size, dietary_filters, exclude_text, max_time, avoid_recent_days,
                    include_cuisines, exclude_cuisines, exclude_dietary_flags,
                )
                st.rerun()

            if cols[3].button("Never again", key=f"dislike_{recipe.id}_{i}"):
                set_recipe_flag(recipe.id, "is_disliked", True)
                st.session_state.plan = swap_meal(
                    plan, i, family_size, dietary_filters, exclude_text, max_time, avoid_recent_days,
                    include_cuisines, exclude_cuisines, exclude_dietary_flags,
                )
                st.rerun()

            with st.expander("Ingredients & method"):
                scale = family_size / recipe.serves if recipe.serves else 1
                for ri in recipe.ingredients:
                    if ri.quantity is not None:
                        unit = f"{ri.unit} " if ri.unit else ""
                        st.write(f"- {ri.quantity * scale:g} {unit}{ri.ingredient.name}")
                    else:
                        st.write(f"- {ri.raw_text}")
                st.write(recipe.method or "_(no method recorded)_")

    def _rows(items):
        return [
            {
                "Item": item.product_name,
                "Qty": item.packs,
                "Cost": f"£{item.line_cost:.2f}",
                "For": item.ingredient_name,
                "Deal?": "cheaper than usual" if item.is_deal else "",
            }
            for item in sorted(items, key=lambda i: -i.line_cost)
        ]

    fresh_items = [i for i in plan.shopping_list if not i.is_store_cupboard]
    staple_items = [i for i in plan.shopping_list if i.is_store_cupboard]

    st.markdown("### 🛒 Shopping list")
    st.markdown(f"**Fresh / this plan's meals** ({len(fresh_items)} items)")
    st.dataframe(_rows(fresh_items), width="stretch", hide_index=True)

    if staple_items:
        st.markdown(f"**Store cupboard staples** ({len(staple_items)} items) — you may already have these")
        st.dataframe(_rows(staple_items), width="stretch", hide_index=True)

    if plan.unmatched_ingredients:
        st.warning("Couldn't find a product match for these ingredients:")
        for name in plan.unmatched_ingredients:
            substitute = find_substitute(name)
            if substitute:
                st.markdown(f"- **{name}** — try instead: {substitute}")
            else:
                st.markdown(f"- **{name}**")

    with st.expander("🚩 Report a wrong match"):
        st.caption(
            "See a product on the shopping list that isn't really that ingredient? "
            "Flag it here - it won't be suggested for that ingredient again, on this "
            "list or any future one."
        )
        flaggable_items = fresh_items + staple_items
        if not flaggable_items:
            st.caption("Nothing on the shopping list to flag yet.")
        else:
            option_labels = [
                f'{item.product_name}  →  matched to "{item.ingredient_name}"' for item in flaggable_items
            ]
            chosen_index = st.selectbox(
                "Which shopping list item is wrong?",
                options=range(len(flaggable_items)),
                format_func=lambda i: option_labels[i],
                index=None,
                placeholder="Choose an item...",
                key="flag_item_select",
            )
            if chosen_index is not None:
                flagged_item = flaggable_items[chosen_index]
                suggestion = st.text_input(
                    "What should this product actually match to instead? "
                    "(optional - leave blank to just flag it as wrong)",
                    key="flag_suggestion_text",
                )
                if st.button("Submit correction", key="flag_submit_button"):
                    report_wrong_match(flagged_item.ingredient_id, flagged_item.product_id, suggestion)
                    # Re-price the same meals at the same supermarket so the fix shows
                    # up on this shopping list right away, not just on the next
                    # "Find meal options" regenerate.
                    dinner_ids = [pm.recipe.id for pm in plan.meals if pm.meal_type == "dinner"]
                    st.session_state.plan = build_plan_from_selection(
                        dinner_ids,
                        family_size=family_size,
                        supermarket_slug=st.session_state.shortlist_supermarket,
                        include_lunches=include_lunches,
                        lunch_calories_per_person_per_meal=lunch_calories,
                        protein_per_person_per_meal=protein_target or None,
                        avoid_recent_days=avoid_recent_days or None,
                        seed=seed or None,
                    )
                    st.success("Correction saved - your shopping list has been refreshed.")
                    st.rerun()

    pdf_path = export_plan_to_pdf(plan, family_size, "streamlit_plan.pdf")
    with open(pdf_path, "rb") as f:
        st.download_button(
            "Download printable PDF", f, file_name="meal_plan.pdf", mime="application/pdf"
        )
