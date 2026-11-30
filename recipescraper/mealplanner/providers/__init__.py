"""Supermarket ordering providers — one adapter per supermarket, behind the
common :class:`mealplanner.grocery_order.GroceryProvider` interface.

Phase 1 ships Tesco only (via basketeer). Sainsbury's, Ocado and Asda are
designed and documented in ``providers/README.md``; Morrisons and Waitrose
need bespoke browser adapters (Phase 2/3). See ``mealplanner.grocery_order``
for the safety rules that apply to every provider.
"""

from mealplanner.providers.tesco import TescoProvider

__all__ = ["TescoProvider"]
