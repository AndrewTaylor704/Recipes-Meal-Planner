"""Interactive UI for the meal planner (any planning period - a few days to several weeks).

Run from the recipescraper/ directory:
    .venv/Scripts/streamlit.exe run streamlit_app.py
"""

import streamlit as st
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from mealplanner.etl import DB_PATH
from mealplanner.models import Recipe, Supermarket
from mealplanner.pdf_export import export_plan_to_pdf
from mealplanner.planner import DIETARY_FLAGS, generate_plan, mark_plan_cooked, replace_meal

st.set_page_config(page_title="Meal Planner", layout="wide")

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


def get_engine():
    return create_engine(f"sqlite:///{DB_PATH}")


def set_recipe_flag(recipe_id: int, field: str, value: bool) -> None:
    with Session(get_engine()) as session:
        recipe = session.get(Recipe, recipe_id)
        setattr(recipe, field, value)
        session.commit()


def available_supermarkets() -> list[tuple[str, str]]:
    with Session(get_engine()) as session:
        return [(s.slug, s.name) for s in session.query(Supermarket).all()]


def available_cuisines() -> list[str]:
    with Session(get_engine()) as session:
        rows = session.query(Recipe.cuisine).filter(Recipe.cuisine.isnot(None)).distinct().all()
        return sorted({r[0] for r in rows if r[0]})


def parse_cuisine_text(text: str) -> dict[str, int]:
    result = {}
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        name, _, count = part.partition(":")
        result[name.strip().lower()] = int(count) if count.strip().isdigit() else 1
    return result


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


st.title("Meal Planner")

with st.sidebar:
    st.header("Preferences")
    family_size = st.number_input("Family size", 1, 12, 4)

    period_label = st.selectbox("Planning period", options=list(PERIOD_PRESETS.keys()), index=2)
    if PERIOD_PRESETS[period_label] is None:
        num_meals = st.number_input("Number of meals", 1, 60, 7)
    else:
        num_meals = PERIOD_PRESETS[period_label]
        st.caption(f"{num_meals} meals (one dinner/day)")

    calories = st.number_input("Calories per person per dinner", 200, 2000, 650, step=50)

    include_lunches = st.checkbox("Also plan and buy lunches")
    if include_lunches:
        lunch_calories = st.number_input("Calories per person per lunch", 200, 2000, 450, step=50)
        st.caption(f"{num_meals} lunches (one per dinner-day)")
    else:
        lunch_calories = None
    st.caption("Calorie targets are approximate - the planner aims close, not exact.")

    protein_target = st.number_input("Protein per person per meal in grams (0 = no target)", 0, 150, 0, step=5)
    max_time = st.number_input("Max total cook time in minutes (0 = no limit)", 0, 240, 0, step=5)
    avoid_recent_days = st.number_input(
        "Don't repeat a meal planned within this many days (0 = no limit)", 0, 90, 21, step=7
    )

    st.subheader("Dietary filters")
    dietary_filters = {}
    cols = st.columns(2)
    for i, flag in enumerate(DIETARY_FLAGS):
        with cols[i % 2]:
            dietary_filters[flag] = st.checkbox(flag.replace("_", " ").title(), key=f"diet_{flag}")

    exclude_dietary_flags = st.multiselect(
        "Never these (optional) - e.g. exclude vegetarian to guarantee meat/fish every meal",
        options=list(DIETARY_FLAGS),
        format_func=lambda flag: flag.replace("_", " ").title(),
    )

    st.subheader("Allergies / dislikes")
    exclude_text = st.text_input("Ingredients to avoid, comma-separated", placeholder="lamb, mushroom")

    st.subheader("Style requests")
    cuisine_text = st.text_input(
        "Cuisine requests, e.g. italian:1, curry:2", placeholder="italian:1, curry:1"
    )
    dietary_request_text = st.text_input(
        "Dietary requests, e.g. vegetarian:1 for one veg meal this week", placeholder="vegetarian:1"
    )

    cuisine_options = available_cuisines()
    include_cuisines = st.multiselect(
        "Only these cuisines (optional - leave empty to allow any)",
        options=cuisine_options,
    )
    exclude_cuisines = st.multiselect(
        "Never these cuisines (optional)",
        options=[c for c in cuisine_options if c not in include_cuisines],
    )

    supermarket_options = available_supermarkets()
    supermarket_names = dict(supermarket_options)
    chosen_supermarkets = st.multiselect(
        "Restrict to supermarkets (optional)",
        options=list(supermarket_names.keys()),
        format_func=lambda slug: supermarket_names[slug],
    )

    seed = st.number_input("Random seed (0 = random each time)", value=0, step=1)
    allow_repeats = st.checkbox("Allow repeat meals within this plan")

    generate_clicked = st.button("Generate plan", type="primary", width="stretch")

if generate_clicked:
    try:
        st.session_state.plan = generate_plan(
            family_size=family_size,
            num_meals=num_meals,
            calories_per_person_per_meal=calories,
            max_total_time=max_time or None,
            dietary_filters=dietary_filters,
            supermarkets=chosen_supermarkets or None,
            allow_repeats=allow_repeats,
            seed=seed or None,
            excluded_ingredients=parse_exclude_text(exclude_text),
            cuisine_requests=parse_cuisine_text(cuisine_text),
            avoid_recent_days=avoid_recent_days or None,
            protein_per_person_per_meal=protein_target or None,
            include_lunches=include_lunches,
            lunch_calories_per_person_per_meal=lunch_calories,
            included_cuisines=include_cuisines or None,
            excluded_cuisines=exclude_cuisines or None,
            excluded_dietary_flags=exclude_dietary_flags or None,
            dietary_requests=parse_cuisine_text(dietary_request_text),
        )
    except ValueError as exc:
        st.error(str(exc))

plan = st.session_state.get("plan")

if plan is None:
    st.info("Set your preferences in the sidebar and click **Generate plan** to get started.")
else:
    num_dinners = sum(1 for pm in plan.meals if pm.meal_type == "dinner")
    num_lunches = len(plan.meals) - num_dinners
    meal_count_bit = f"{num_dinners} dinners" + (f" + {num_lunches} lunches" if num_lunches else "")
    st.subheader(f"Plan: {plan.supermarket} · {meal_count_bit}")
    cols = st.columns(4) if plan.target_protein_g else st.columns(3)
    cols[0].metric("Total cost", f"£{plan.total_cost:.2f}")
    cols[1].metric("Calories (combined)", f"{plan.total_calories:.0f} / ~{plan.target_calories:.0f}")
    cols[2].metric("Ingredient coverage", f"{plan.ingredient_coverage:.0%}")
    if plan.target_protein_g:
        cols[3].metric("Protein", f"{plan.total_protein_g:.0f}g / {plan.target_protein_g:.0f}g")

    if st.button("Mark these meals as planned"):
        mark_plan_cooked(plan, family_size)
        st.success("Recorded - these won't be suggested again for a while.")

    st.markdown("### Meals")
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
            cols[0].markdown(
                f"**{meal_type_bit}: {recipe.title}**  \n{recipe.calories:.0f} kcal/serving · {recipe.difficulty or 'n/a'}{cuisine_bit}{history_bit}"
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

    st.markdown("### Shopping list")
    st.markdown(f"**Fresh / this plan's meals** ({len(fresh_items)} items)")
    st.dataframe(_rows(fresh_items), width="stretch", hide_index=True)

    if staple_items:
        st.markdown(f"**Store cupboard staples** ({len(staple_items)} items) — you may already have these")
        st.dataframe(_rows(staple_items), width="stretch", hide_index=True)

    if plan.unmatched_ingredients:
        st.warning("Couldn't find a product match for: " + ", ".join(plan.unmatched_ingredients))

    pdf_path = export_plan_to_pdf(plan, family_size, "streamlit_plan.pdf")
    with open(pdf_path, "rb") as f:
        st.download_button(
            "Download printable PDF", f, file_name="meal_plan.pdf", mime="application/pdf"
        )
