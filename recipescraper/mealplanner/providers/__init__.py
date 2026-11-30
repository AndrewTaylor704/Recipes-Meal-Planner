"""Supermarket ordering providers — one adapter per supermarket, behind the
common :class:`mealplanner.grocery_order.GroceryProvider` interface.

All six in-scope supermarkets have adapters: Tesco (basketeer), Sainsbury's
and Ocado (open-supermarkets CLI), Asda (asdabot), Morrisons and Waitrose
(bespoke Selenium browser adapters — first-pass selectors, supervised
dry-run first). See ``mealplanner.grocery_order`` for the safety rules that
apply to every provider, and ``providers/README.md`` for the per-supermarket
routes, setup, and verification status.
"""

from mealplanner.providers.asda import AsdaProvider
from mealplanner.providers.morrisons import MorrisonsProvider
from mealplanner.providers.open_supermarkets import OcadoProvider, SainsburysProvider
from mealplanner.providers.tesco import TescoProvider
from mealplanner.providers.waitrose import WaitroseProvider

__all__ = [
    "AsdaProvider",
    "MorrisonsProvider",
    "OcadoProvider",
    "SainsburysProvider",
    "TescoProvider",
    "WaitroseProvider",
]
