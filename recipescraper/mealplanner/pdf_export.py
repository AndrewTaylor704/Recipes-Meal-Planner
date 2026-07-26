"""Renders a WeeklyPlan as a printable PDF: a shopping list to take to the shop, followed
by one recipe card per meal with ingredients scaled to the plan's family size.

Usage:
    from mealplanner.pdf_export import export_plan_to_pdf
    export_plan_to_pdf(plan, family_size=4, path="weekly_plan.pdf")
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from fpdf import FPDF

from mealplanner.models import Recipe
from mealplanner.planner import WeeklyPlan
from mealplanner.recipe_enrichment import RecipeEnrichment, enrich_recipes
from mealplanner.shopping_categories import AISLE_ORDER
from mealplanner.units import format_quantity

_MARGIN = 15
_WINDOWS_ARIAL = Path(r"C:\Windows\Fonts\arial.ttf")
_WINDOWS_ARIAL_BOLD = Path(r"C:\Windows\Fonts\arialbd.ttf")
_WINDOWS_ARIAL_ITALIC = Path(r"C:\Windows\Fonts\ariali.ttf")


class _PlanPDF(FPDF):
    def __init__(self):
        super().__init__(format="A4")
        # Core PDF fonts (Helvetica etc.) are latin-1 only and choke on curly quotes,
        # accents, and other characters that show up in scraped recipe text. Arial as a
        # real embedded TTF gives full Unicode support instead.
        self.unicode_font = _WINDOWS_ARIAL.exists()
        if self.unicode_font:
            self.add_font("Body", "", str(_WINDOWS_ARIAL))
            self.add_font("Body", "B", str(_WINDOWS_ARIAL_BOLD))
            self.add_font("Body", "I", str(_WINDOWS_ARIAL_ITALIC))
            self.font_name = "Body"
        else:
            self.font_name = "Helvetica"

    def header(self):
        pass

    def footer(self):
        self.set_y(-12)
        self.set_font(self.font_name, "I", 8)
        self.set_text_color(140, 140, 140)
        self.cell(0, 8, f"Page {self.page_no()}", align="C")


def _scaled_ingredient_lines(recipe: Recipe, family_size: int) -> list[str]:
    scale = family_size / recipe.serves if recipe.serves else 1
    lines = []
    for ri in recipe.ingredients:
        if ri.quantity is not None:
            scaled = ri.quantity * scale
            qty_str = f"{scaled:g}"
            unit = f"{ri.unit} " if ri.unit else ""
            lines.append(f"{qty_str} {unit}{ri.ingredient.name}".strip())
        else:
            lines.append(ri.raw_text)
    return lines


def export_plan_to_pdf(plan: WeeklyPlan, family_size: int, path: str) -> str:
    pdf = _PlanPDF()
    pdf.set_auto_page_break(auto=True, margin=_MARGIN)
    pdf.set_margins(_MARGIN, _MARGIN, _MARGIN)

    # Best-effort live fetch of each recipe's original page for a faithful, step-by-step
    # method and a hero photo - never stored in the DB (see recipe_enrichment.py), so a
    # network hiccup or an unparseable page just falls back to the flattened DB method
    # and no photo below, rather than failing the export.
    enrichments = enrich_recipes([pm.recipe for pm in plan.meals])

    # --- Shopping list page(s) ---
    pdf.add_page()
    pdf.set_font(pdf.font_name, "B", 18)
    pdf.cell(0, 10, "Shopping List", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font(pdf.font_name, "", 11)
    pdf.set_text_color(90, 90, 90)
    pdf.cell(
        0, 7,
        f"{plan.supermarket} - {len(plan.meals)} meals - family of {family_size} - total ~£{plan.total_cost:.2f}",
        new_x="LMARGIN", new_y="NEXT",
    )
    pdf.ln(4)
    pdf.set_text_color(0, 0, 0)

    fresh_items = [i for i in plan.shopping_list if not i.is_store_cupboard]
    staple_items = [i for i in plan.shopping_list if i.is_store_cupboard]

    def _list_section(title, items):
        if not items:
            return
        pdf.set_font(pdf.font_name, "B", 12)
        pdf.cell(0, 8, title, new_x="LMARGIN", new_y="NEXT")

        items_by_aisle: dict[str, list] = {}
        for item in items:
            items_by_aisle.setdefault(item.aisle, []).append(item)

        for aisle in AISLE_ORDER:
            aisle_items = items_by_aisle.get(aisle)
            if not aisle_items:
                continue
            pdf.set_font(pdf.font_name, "B", 10)
            pdf.set_text_color(90, 90, 90)
            pdf.cell(0, 6, aisle, new_x="LMARGIN", new_y="NEXT")
            pdf.set_text_color(0, 0, 0)
            pdf.set_font(pdf.font_name, "", 10)
            for item in sorted(aisle_items, key=lambda i: i.ingredient_name.lower()):
                needed = format_quantity(item.needed_amount, item.needed_dimension)
                to_buy = f"{item.packs}x {item.product_name}"
                price = f"£{item.line_cost:.2f}"
                pdf.cell(6, 6, "[ ]")
                pdf.cell(24, 6, needed)
                pdf.cell(120, 6, to_buy)
                pdf.cell(0, 6, price, new_x="LMARGIN", new_y="NEXT")
            pdf.ln(1)
        pdf.ln(2)

    _list_section("Fresh / this plan's meals", fresh_items)
    _list_section("Store cupboard staples (you may already have these)", staple_items)

    if plan.unmatched_ingredients:
        pdf.ln(4)
        pdf.set_font(pdf.font_name, "I", 10)
        pdf.set_text_color(160, 60, 60)
        pdf.multi_cell(
            0, 6,
            "Couldn't find a product match for: " + ", ".join(plan.unmatched_ingredients),
        )
        pdf.set_text_color(0, 0, 0)

    # --- One recipe card per meal ---
    for planned_meal in plan.meals:
        recipe = planned_meal.recipe
        enrichment = enrichments.get(recipe.id) or RecipeEnrichment()
        pdf.add_page()
        pdf.set_font(pdf.font_name, "B", 16)
        pdf.multi_cell(0, 9, f"{recipe.title}  ({planned_meal.meal_type.title()})", new_x="LMARGIN", new_y="NEXT")

        if enrichment.image_bytes:
            try:
                pdf.image(BytesIO(enrichment.image_bytes), w=90)
                pdf.ln(2)
            except Exception:
                # A malformed/unsupported image shouldn't sink the whole recipe card.
                pass

        pdf.set_font(pdf.font_name, "", 10)
        pdf.set_text_color(90, 90, 90)
        meta_bits = []
        if recipe.calories:
            cal_est = " (est.)" if recipe.nutrition_estimated else ""
            meta_bits.append(f"{recipe.calories:.0f} kcal/serving{cal_est}")
        if recipe.prep_time_mins or recipe.cook_time_mins:
            est = " (est.)" if recipe.times_inferred else ""
            meta_bits.append(f"Prep {recipe.prep_time_mins or 0} min + Cook {recipe.cook_time_mins or 0} min{est}")
        if recipe.difficulty:
            meta_bits.append(recipe.difficulty.title())
        pdf.cell(0, 6, "  |  ".join(meta_bits), new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(0, 0, 0)

        if recipe.url:
            pdf.set_font(pdf.font_name, "", 9)
            pdf.set_text_color(60, 90, 160)
            pdf.cell(0, 6, recipe.url, new_x="LMARGIN", new_y="NEXT", link=recipe.url)
            pdf.set_text_color(0, 0, 0)

        pdf.ln(3)

        pdf.set_font(pdf.font_name, "B", 12)
        pdf.cell(0, 7, f"Ingredients (serves {family_size})", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font(pdf.font_name, "", 10)
        for line in _scaled_ingredient_lines(recipe, family_size):
            pdf.set_x(pdf.l_margin + 4)
            pdf.multi_cell(0, 6, f"- {line}", new_x="LMARGIN", new_y="NEXT")
        pdf.ln(3)

        pdf.set_font(pdf.font_name, "B", 12)
        pdf.cell(0, 7, "Method", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font(pdf.font_name, "", 10)
        if enrichment.steps:
            # A real numbered list from the live-fetched original page, rather than the
            # DB's flattened, comma-stripped method string - faithfully reproduces
            # step-by-step instructions instead of one run-on paragraph.
            for i, step in enumerate(enrichment.steps, start=1):
                pdf.set_x(pdf.l_margin + 4)
                pdf.multi_cell(0, 6, f"{i}. {step}", new_x="LMARGIN", new_y="NEXT")
        else:
            pdf.multi_cell(0, 6, recipe.method or "(no method recorded)")

    pdf.output(path)
    return path
