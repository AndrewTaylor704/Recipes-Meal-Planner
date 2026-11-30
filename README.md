# Recipes Meal Planner

A UK meal-planning tool that scrapes recipes from BBC Good Food and ~20 other
recipe sites, scrapes prices/products from 7 UK supermarkets, and generates a
calorie-and-budget-aware weekly meal plan with a matching shopping list - all
through a Streamlit UI.

Given a target calorie count, family size, dietary filters, and cuisine
preferences, it picks a week of dinners (optionally lunches too), works out
which supermarket can supply the most of the week's ingredients in one shop,
and produces a priced shopping list plus a printable PDF (recipe cards +
shopping list).

## How it works

1. **Spiders** (`recipescraper/spiders/`) scrape recipe sites and supermarket
   product/price data into CSV files at the repo root.
2. **ETL** (`mealplanner/etl.py`) loads those CSVs into a local SQLite
   database (`mealplanner.db`), matching each recipe's ingredients to
   supermarket products by fuzzy word-overlap matching, and estimating
   missing nutrition data for recipes whose source never published it.
3. **Planner** (`mealplanner/planner.py`) scores and selects recipes against
   your calorie/budget/dietary constraints, and builds a shopping list priced
   against a single chosen supermarket.
4. **Streamlit app** (`streamlit_app.py`) is the UI for all of the above -
   set your preferences, review meal options, build a plan, export a PDF.

## Setup

Requires Python 3.12+ and Google Chrome (several spiders drive a real/headless
Chrome browser via Selenium to get past anti-bot protection).

```powershell
python -m venv .venv
.venv\Scripts\pip install -r recipescraper\requirements.txt
```

You'll also need `chromedriver` on your `PATH`, matching your installed
Chrome version.

### USDA nutrition data (optional, only needed for `mealplanner.etl`)

The per-ingredient nutrition estimator (`mealplanner/usda_nutrition.py`) uses
USDA FoodData Central's public-domain SR Legacy dataset. Download and extract
both zips into `recipescraper/.usda_cache/`:

```powershell
cd recipescraper
mkdir .usda_cache
curl -o .usda_cache/sr_legacy.zip https://fdc.nal.usda.gov/fdc-datasets/FoodData_Central_sr_legacy_food_csv_2018-04.zip
curl -o .usda_cache/supporting_data.zip https://fdc.nal.usda.gov/fdc-datasets/FoodData_Central_Supporting_Data_csv_2022-10-28.zip
# extract each zip into .usda_cache/sr_legacy/ and .usda_cache/supporting_data/ respectively
```

(`www.usda.gov` mirror links for the same files may not be reachable from
every network - the `fdc.nal.usda.gov` links above are the direct download
host.)

## Running the spiders

From `recipescraper/`, run any individual spider with Scrapy:

```powershell
.venv\Scripts\python.exe -m scrapy crawl aldi
.venv\Scripts\python.exe -m scrapy crawl archanaskitchen
```

Or run everything (every recipe source + every supermarket) via
`run_full_refresh.py`:

```powershell
.venv\Scripts\python.exe run_full_refresh.py
```

This can take several hours. `tesco`, `sainsburys`, `asda`, and `waitrose`
need a **visible** Chrome window and simulated mouse/keyboard input to get
past bot detection, so don't use the machine for anything else while those
run.

**Recipe sources**: `recipes` (BBC Good Food), `jamieoliver`, `olivemagazine`,
plus ~17 single-cuisine specialist sources (`archanaskitchen`,
`vegrecipesofindia`, `hotthaikitchen`, `hungryinthailand`,
`omnivorescookbook`, `rasamalaysia`, `giverecipe`, `spanishsabores`,
`koreanbapsang`, `vickypham`, `panlasangpinoy`, `mygreekdish`,
`sudachirecipes`, `themediterraneandish`, `isabeleats`).

**Supermarkets**: `aldi`, `morrisons`, `ocado`, `sainsburys`, `tesco`,
`asda`, `waitrose`.

## Loading data into the database

```powershell
.venv\Scripts\python.exe -m mealplanner.etl
```

Reads every CSV currently on disk, loads/updates recipes and products,
re-estimates missing nutrition data, and rebuilds ingredient-to-product
matches. Safe to re-run at any time - it's a full reload, not incremental,
and never overwrites nutrition values a source actually provided.

## Running the app

```powershell
cd recipescraper
.venv\Scripts\streamlit.exe run streamlit_app.py
```

Opens in your browser (usually `http://localhost:8501`). The sidebar has a
"Data & scraping" panel that can trigger a reload or a full background
rescrape without leaving the UI.

## Grocery ordering (auto-buy)

Takes a finished weekly plan and turns its shopping list into a real shop at
a UK supermarket — basket fill, delivery slot, and a payment URL for a human
to complete checkout. See `recipescraper/mealplanner/grocery_order.py` and
`recipescraper/mealplanner/providers/README.md`.

- **All six online supermarkets work now** — Tesco (Phase 1, via
  [basketeer](https://github.com/tobyandrews1985/basketeer), unofficial Tesco
  GraphQL client, MIT), Sainsbury's and Ocado (Phase 1b, via the
  open-supermarkets CLI), Asda (Phase 2, via asdabot 1.0.2), Morrisons and
  Waitrose (Phase 2, bespoke Selenium browser adapters — first-pass
  selectors, supervised dry-run first). Aldi/Lidl have no online ordering —
  they get a priced in-store list instead. Ocado is partial by design:
  basket fill and slot reading work, but slot booking and checkout are
  blocked by AWS WAF bot detection, so those steps hand off to the browser.
- **It never pays.** `checkout()` returns the supermarket's payment URL; a
  human finishes 3-D Secure in a browser. There is no code path that enters
  card details or completes a payment.
- **Safety rails:** live basket fills need an explicit per-order confirmation
  (`--confirm`); dry-run is the default; store-cupboard staples are excluded
  by default; substitutions default to "ask"; the draft is re-priced live and
  checked against a budget limit and the supermarket's minimum spend.
- **Laptop setup (once):** Node.js 18+ and `npm install -g basketeer` +
  `npx basketeer login` for Tesco; `npm install -g open-supermarkets` +
  `supermarket -p sainsburys login` / `supermarket -p ocado login` for
  Sainsbury's/Ocado; `pip install asdabot==1.0.2` + `asdabot auth login` for
  Asda; Chrome + `selenium` for Morrisons/Waitrose (sign in once in the
  visible browser window). Sessions live on the laptop only. No credentials
  ever go in the repo.
- **Runner:** `recipescraper/run_grocery_order.py --draft order-draft.json`
  (preview with `--dry-run`, fill with `--fill --confirm`, `--slots`,
  `--book-slot <id>`, `--checkout`, or `--export-csv` / `--export-text` for
  the no-login fallback). The runner prints JSON so the result can be
  reported back in chat.

## Running tests

```powershell
cd recipescraper
.venv\Scripts\python.exe -m pytest tests/
```

## Project layout

```
recipescraper/
  recipescraper/spiders/   Scrapy spiders (one per recipe/supermarket source)
  mealplanner/              ETL, database models, planner, nutrition estimation, Streamlit helpers
  tests/                    pytest suite
  streamlit_app.py          the UI
  run_full_refresh.py       orchestrates a full spider run + reload, for scheduled/manual refreshes
  *.csv                     scraped data (one file per source)
  mealplanner.db            SQLite database (git-ignored)
```

## Known limitations

- Nutrition values for recipes whose source doesn't publish them are
  estimated (from USDA per-ingredient data first, then a mass-weighted
  similarity fallback) and flagged `(est.)` in the UI - typically within
  ~50% of the real value, not exact.
- Ingredient-to-product matching is fuzzy word-overlap based; it's tuned
  against several real false-positive patterns found in testing (negations,
  packing mediums, compound products) but won't catch every edge case.
- A full spider run can take several hours, and four supermarket spiders
  require an interactive session with a visible browser window.
