# Meal-planning enhancements — Herbi-inspired

- **Status:** proposal, for Claude to pick up
- **Date:** 5 December 2026
- **Reference:** Herbi meal-planning app, Facebook reel by Herbi, 15 October 2026 — https://www.facebook.com/reel/2143421879881520/ (caption: "how am I JUST finding this out now???")
- **Verified against:** branch `feature/grocery-ordering` @ `ec9cda67` (30 Nov 2026) — `recipescraper/mealplanner/planner.py`, `models.py`, `meal_balance.py`, `time_inference.py`, `recipe_enrichment.py`, `preferences.py`, `grocery_order.py`, `recipescraper/streamlit_app.py`. Every "already exists" claim below cites the code it was checked against. Do not propose anything in the "already exists" list.

## What Herbi does

Herbi's flow, from the reel transcript: pick a supermarket (Aldi in the demo), set a weekly dinner budget (£45 for two), pick a vibe ("quick and easy, high protein, fakeaway style"), set dietary needs, say how many people you're cooking for (2), pick which days to plan (every weekday), list ingredients to leave out (mushrooms, olives), say what equipment you've got (air fryer, hob, oven, slow cooker) — and it plans a full week of meals with macros (carbs, calories), the ingredients, the full method, meal swaps, and a shopping list.

## What the planner already does

For honest framing: this app already does the harder parts Herbi doesn't. It prices the same plan at every selected supermarket and picks the best-value one (`planner.py: _price_plan_at_supermarket`, `_cheapest_purchase_option`), produces an aisle-grouped shopping list, and goes further — it fills the supermarket basket, books a delivery slot and hands over a payment URL (`mealplanner/grocery_order.py`). Herbi just hands the user a list to shop themselves. The gaps below are all on the *planning* side: what Herbi asks up front that this planner never asks.

Already exists — do not re-propose:

- **Ingredient exclusions.** `generate_plan(excluded_ingredients=...)` substring-matches ingredient names (`planner.py:137,170`), plus the "Allergies / dislikes" text input in the sidebar, persisted in `user_preferences.json` (`streamlit_app.py:480-484`, `preferences.py`). Also `is_disliked` + the "Never again" button, `excluded_cuisines`, `excluded_dietary_flags`.
- **Dietary needs.** `dietary_filters` + the `DIETARY_FLAGS` list (`planner.py:31-33`): vegetarian, vegan, healthy, high protein, low calorie, low fat, high fibre, low salt, nut free, low saturated fat, keto, low carb, dairy free, egg free, gluten free.
- **High protein.** `Recipe.high_protein` flag (`models.py:158`) and a "Protein per person per meal" target input (`streamlit_app.py:454`), scored as a soft nudge in `_WeekBuilder._score` (`planner.py:314-316`) and shown as a plan total.
- **Quick meals.** "Max total cook time in minutes" input (`streamlit_app.py:458`), enforced in `_passes_filters` against `total_time_mins` / `prep_time_mins` + `cook_time_mins` (`planner.py:153-160`), with times inferred from method text where the source publishes none (`time_inference.py`).
- **Household size.** "Family size" input, 1–12 (`streamlit_app.py:433`); quantities scale by `family_size / recipe.serves` (`planner.py:389`).
- **Supermarket choice.** "Restrict to supermarkets" multiselect (`streamlit_app.py:534`); the planner prices at each and picks best value.
- **Meal swap.** `replace_meal()` (`planner.py:1109`), "Swap" button and "Reject & get alternative" in the app (`streamlit_app.py:754,331`), including from scheduled-report email links.
- **Full method.** Shown per meal in the "Ingredients & method" expander (`streamlit_app.py:771-779`); `Recipe.method` is stored.
- **Per-meal calories.** Shown on every meal card as kcal/serving, and as plan totals.
- **Macro data.** `Recipe` already stores `protein_g`, `fat_g`, `carbs_g`, `salt_g`, `saturates_g` per serving (`models.py:122-135`), filled from source data or estimated (`calorie_estimator.py`, flagged by `nutrition_estimated`). The data exists; it is under-surfaced (see P5).

## Gap analysis

| Herbi asks | Planner today | Verdict |
|---|---|---|
| Weekly dinner budget (£45) | Prices the plan *after* selection; only budget is the £200/shop order guardrail in `grocery_order.py` | **Missing — P1** |
| Which days to plan (weekdays) | "Planning period (days)" is a count only; `generate_plan` takes `num_meals`, no dates | **Missing — P2** |
| Kitchen equipment (air fryer, slow cooker…) | No equipment concept anywhere: no field, no extraction, no filter | **Missing — P3** |
| Vibe: quick & easy / high protein / fakeaway | Components exist separately (max time, protein target, cuisine requests); no combined picker, and no fakeaway classification at all | **Partial — P4** |
| Macros per meal | Per-meal card shows kcal only; plan totals show calories + protein (if targeted); no carb/fat targets | **Partial — P5** |
| Dietary needs, exclusions, people, supermarket, swaps, method, shopping list | All exist (see above) | Exists — out of scope |

## P1 — Weekly dinner budget as a planning constraint

Herbi's whole flow starts from the budget. This planner treats cost as an output: it picks meals, then prices them. Add the budget as an input to selection.

- New optional sidebar input "Weekly dinner budget in £ (0 = no budget)", persisted with the other sidebar inputs in `user_preferences.json`, and a matching `generate_plan(..., weekly_budget_gbp: float | None = None)` parameter.
- Behaviour: after selection and pricing at the priced supermarket (reuse `_price_plan_at_supermarket` and `_cheapest_purchase_option` — do not build a second pricing path), if the priced plan is over budget, re-run selection with cost pressure (for example a score penalty proportional to estimated meal cost, or `replace_meal` swaps toward cheaper candidates) until it fits or the pool is exhausted.
- If no plan in the pool can meet the budget, still return a full plan: the cheapest achievable one, with the total and the shortfall stated plainly in the plan view. Never silently drop meals, shrink the plan, or swap in a recipe that violates another constraint (exclusions, dietary filters, time) to hit the budget.
- Store-cupboard staples stay excluded by default in the costing, as today.

Acceptance criteria:

1. A plan generated with a budget the pool can meet costs at or under the budget at the supermarket it is priced at.
2. An unmeetable budget still returns a full plan, flagged with the cheapest total and the shortfall.
3. Budget 0 (or unset) behaves exactly as today.
4. The £200/shop order guardrail in `grocery_order.py` is unchanged and still enforced at order time; the planning budget is independent of it.
5. Existing tests under `recipescraper/tests` still pass; add a test with a budget the pool can meet and one it cannot.

## P2 — Pick which days to plan

Herbi plans only the days the user picks (weekdays in the demo). This planner plans a count of meals from today.

- Sidebar weekday checkboxes (Mon–Sun), default all checked, persisted like the other sidebar inputs. `generate_plan` gains a `weekdays` parameter (set of weekday numbers, 0 = Monday) or explicit `plan_dates`; `num_meals` derives from the selected days. Keep `num_meals` working as the fallback when no days are given, so the chat and scheduled-plan flows (`scheduled_plans.py`) keep working unchanged.
- The plan needs a start date: anchor on the next occurrence of each selected weekday from the run date, or add an explicit start-date input — either is acceptable, but the plan view must label each meal with its day (e.g. "Mon 7 Dec"), and the PDF export (`pdf_export.py`) must carry the day labels too.
- Lunches, when included, follow the same selected days.

Acceptance criteria:

1. Selecting Mon–Fri only yields exactly 5 dinners for the coming week, labelled with their days.
2. Unselected days produce no meals and no shopping for them.
3. All days selected behaves exactly as today.
4. Scheduled plans with no days specified keep working with defaults.
5. Existing tests still pass; add a test for a weekday-only selection.

## P3 — Equipment-aware filtering

Herbi asks what kit the user has and only plans meals cookable with it. This planner has no equipment data at all — but it has the raw material: `Recipe.method` free text, and the precedent of `time_inference.py`, which extracts timings by scanning method text for duration mentions.

- New `Recipe.equipment` field, pipe-separated like `courses` / `keywords` (`models.py`), populated by a new extractor module (suggest `mealplanner/equipment_inference.py`, next to `time_inference.py`): scan `method` for equipment mentions — air fryer, slow cooker, pressure cooker / Instant Pot, wok, barbecue, blender, food processor, stand mixer, and any others that occur in the corpus. Treat oven and hob as universal: do not store them and do not filter on them.
- New `generate_plan(..., available_equipment: list[str] | None = None)` parameter and a sidebar multiselect "Kitchen equipment I have", persisted like the other sidebar inputs.
- Filter rule, matching the other data-quality gates in `_passes_filters`: a recipe is excluded only if it *positively requires* equipment the user does not have. Recipes with no equipment data pass. Unknown is a pass, never a fail.

Acceptance criteria:

1. A recipe whose method says "air fryer" is excluded when air fryer is unchecked, included when checked.
2. Recipes with no equipment mentions are never excluded by this filter.
3. The extractor has unit tests built from real method snippets in the corpus.
4. Existing plans with the filter unset are unchanged.
5. Backfill stored recipes by running the extractor over them (rescrape/migration step, following `rescrape_control.py`); do not re-scrape recipe sites for this.

## P4 — Vibe presets, including fakeaway

Herbi's "vibe" is one tap that sets several things at once. The planner has the components but no combined picker, and no fakeaway concept at all.

- Sidebar "Vibe" selector (single-select, optional, persisted): Quick & easy / High protein / Fakeaway / None. A vibe is a shortcut that sets the existing granular inputs — not a parallel system. If the user changes a granular input after picking a vibe, the granular value wins and the vibe shows as "custom".
  - **Quick & easy** → `max_total_time` ≤ 30, and only `difficulty == "Easy"`. Note: `difficulty` is stored and displayed today but never used as a filter — this preset needs a difficulty filter in `_passes_filters`.
  - **High protein** → reuse the existing machinery: reserve slots for `high_protein` recipes (the `dietary_requests` mechanism) and set a protein target if none is set. Do not duplicate it.
  - **Fakeaway** → new classification. Add a `fakeaway` flag on `Recipe`, derived from cuisine + title/keyword matching (curry, pizza, burger, kebab, noodles, fried chicken, Chinese/Indian takeaway-style dishes, …), following the heuristic-classifier pattern in `meal_balance.py`. Expose it the same way the other dietary flags are exposed: as a slot reservation (`dietary_requests`-style) and as a hard filter option.
- The flag must be visible on the recipe (shown with the other dietary pills in the plan view, `streamlit_app.py:238-260`) so a fakeaway pick is inspectable, not magic.

Acceptance criteria:

1. Each preset produces a plan in which every dinner matches the preset, within the existing soft-fallback behaviour: if the pool is thin, fall back to other recipes and say so, exactly as `cuisine_requests` does today.
2. The fakeaway classifier has unit tests and is visible on the recipe in the UI.
3. Presets compose with the existing inputs (exclusions, budget, days, equipment) rather than overriding them.
4. Selecting "None" behaves exactly as today.
5. Existing tests still pass.

## P5 — Per-meal macros in the plan view

The macro data already exists on `Recipe`; the plan view just doesn't show it. Meal cards show kcal/serving only, and the plan metric row shows total calories and (if targeted) total protein.

- Meal cards show protein / carbs / fat per serving alongside kcal (e.g. "650 kcal · P 42g · C 55g · F 22g"). Where `nutrition_estimated` is True, mark the values as estimated in the UI — do not present estimates as source data.
- Plan metric row adds total carbs and total fat alongside the existing calories and protein totals.
- Optional carbs and fat per-person targets as sidebar inputs, mirroring `protein_target`: soft scoring nudges in `_WeekBuilder._score`, not hard cutoffs — same as the protein target today.
- Meals with no macro data show "macros n/a", never zeros.

Acceptance criteria:

1. Displayed per-meal values match `Recipe.protein_g` / `carbs_g` / `fat_g` per serving.
2. Estimated values are marked as estimated in the UI.
3. Meals with no macro data show "macros n/a", not zeros.
4. Carb/fat targets behave like the protein target (soft nudge; the plan still generates when unmeetable).
5. PDF export includes the per-meal macros.
6. Existing tests still pass.

## Out of scope — do not touch

- Ordering, payments, credentials, supermarket adapters, the £200/shop order guardrail, the shopping-list format. The safety rules stand: never order without a per-order yes, never pay, dry-run first, £200/shop cap.
- Anything in the "already exists" list above (exclusions, dietary flags, high protein, max time, family size, supermarket comparison, meal swap, full method, per-meal calories).
- The chat surface: the Streamlit sidebar is the implementation surface for these proposals. Chat parity (e.g. "plan quick high-protein dinners, £45 budget, weekdays only, no mushrooms") is a follow-on, not part of this spec.

## Implementation notes

- Files expected to change: `mealplanner/planner.py` (new parameters, `_passes_filters`, `_WeekBuilder._score`), `mealplanner/models.py` plus a migration for the new `equipment` and `fakeaway` fields, `recipescraper/streamlit_app.py` (sidebar inputs, meal cards, metric row), `mealplanner/preferences.py` (persist the new sidebar inputs — extend `_PERSISTED_KEYS`), `mealplanner/pdf_export.py` (day labels, macros), plus new `mealplanner/equipment_inference.py` and the fakeaway classifier (suggest alongside `meal_balance.py`).
- Keep the soft-fallback philosophy throughout: a preference that can't be met falls back and says so; it never fails the plan.
- Run the existing suite under `recipescraper/tests` before and after; add tests as specified in each proposal's acceptance criteria.
