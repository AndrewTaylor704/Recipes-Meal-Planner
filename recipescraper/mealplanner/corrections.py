"""Lets a user flag a specific (ingredient, product) match from the shopping list as
wrong, optionally suggesting what the product should actually match to instead - see
mealplanner.models.IngredientProductCorrection for the storage/persistence design.

Usage (from streamlit_app.py):
    from mealplanner.corrections import record_correction
    record_correction(session, ingredient_id, product_id, suggested_ingredient_name)
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from mealplanner.models import Ingredient, IngredientProductCorrection, IngredientProductMatch


def record_correction(
    session: Session,
    ingredient_id: int,
    product_id: int,
    suggested_ingredient_name: str | None = None,
) -> IngredientProductCorrection:
    """Records that (ingredient_id, product_id) is a false match, applying the fix
    immediately (not just for the next full rebuild): the bad match is deleted right
    away, and if a suggestion was given, a new, confidence=100 match to that ingredient
    is created right away too. Re-flagging the same (ingredient_id, product_id) pair
    updates the existing correction (e.g. changing the suggestion) rather than creating
    a duplicate."""
    correction = (
        session.query(IngredientProductCorrection)
        .filter_by(ingredient_id=ingredient_id, product_id=product_id)
        .one_or_none()
    )
    if correction is None:
        correction = IngredientProductCorrection(ingredient_id=ingredient_id, product_id=product_id)
        session.add(correction)

    suggested_ingredient_id = None
    name = (suggested_ingredient_name or "").strip().lower()
    if name:
        suggested = session.query(Ingredient).filter_by(name=name).one_or_none()
        if suggested is None:
            suggested = Ingredient(name=name)
            session.add(suggested)
            session.flush()
        suggested_ingredient_id = suggested.id
    correction.suggested_ingredient_id = suggested_ingredient_id
    session.flush()

    # Applied immediately, not just on the next build_ingredient_product_matches run -
    # a correction should fix the very next plan generated, not require a reload first.
    session.query(IngredientProductMatch).filter_by(
        ingredient_id=ingredient_id, product_id=product_id
    ).delete()
    if suggested_ingredient_id is not None:
        existing = (
            session.query(IngredientProductMatch)
            .filter_by(ingredient_id=suggested_ingredient_id, product_id=product_id)
            .one_or_none()
        )
        if existing is None:
            session.add(
                IngredientProductMatch(
                    ingredient_id=suggested_ingredient_id, product_id=product_id, confidence=100.0
                )
            )
        else:
            existing.confidence = 100.0

    session.commit()
    return correction
