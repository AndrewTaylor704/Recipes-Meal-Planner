"""Morrisons provider — bespoke Selenium browser adapter.

No basket tooling exists for Morrisons, so this adapter drives
groceries.morrisons.com in a real, visible Chrome window (see
``mealplanner/providers/browser_base.py`` for the shared flow).

What is known for certain (verified 30 Nov 2026)
--------------------------------------------------
* The catalogue is public and renders product tiles with ``fop-*``
  data-test attributes — the same commerce platform (and the same tile
  markup) as Ocado: title ``[data-test="fop-title"]``, price
  ``[data-test="fop-price"]``, link ``[data-test="fop-product-link"]``.
  The repo's Morrisons spider already harvests these tiles, and the
  product id is the last segment of the product link's href.
* Headless Chrome is **not** blocked for catalogue pages (unlike
  Tesco/Sainsbury's/Asda/Waitrose), but the adapter still uses a visible
  Chrome window: signing in and the basket/checkout steps are the parts
  most likely to trip bot detection, and a visible browser is what the
  repo's spiders use for the same reason.

Verification status — read this before trusting a run
-------------------------------------------------------
The selector lists below are **first-pass and unverified against a live
signed-in account**: there is no Morrisons account in this VM, so the
add-to-basket control, trolley lines and slot picker have never been
exercised end to end. The first run on the laptop **must** be a supervised
dry-run (``run_grocery_order.py --draft ... --dry-run``), which visits each
product page and reports whether the add control was found, without
clicking anything. If a selector has drifted, the dry-run names exactly
which control was missing, and the fix is a one-line change to the lists
below — not a redesign. ``get_basket()`` also verifies every live fill by
re-reading the trolley, so a silently-wrong fill cannot pass unnoticed.

Sign-in: ``sign_in_url`` points at the trolley page on purpose — when
signed out, the site redirects to its own login page, the user signs in
there in the visible browser, and ``ensure_signed_in()`` waits for the
signed-in marker to appear.
"""

from __future__ import annotations

from mealplanner.providers.browser_base import BrowserProvider

BASE = "https://groceries.morrisons.com"


class MorrisonsProvider(BrowserProvider):
    """Morrisons, via a real Chrome window. Unofficial — Morrisons can
    change its site at any time, and this adapter will say so plainly if
    its selectors stop matching (see the verification note above)."""

    slug = "morrisons"
    display_name = "Morrisons"

    base_url = BASE
    # Deliberately the trolley page: signed out, Morrisons redirects to its
    # login page; signed in, this is the trolley. Either way the
    # signed-in markers below decide whether to proceed.
    sign_in_url = f"{BASE}/basket"
    trolley_url = f"{BASE}/basket"
    checkout_page_url = f"{BASE}/checkout"
    slots_url = f"{BASE}/checkout/delivery"

    signed_in_markers = (
        'a[href*="sign-out"]',
        'a[href*="logout"]',
        '[data-test*="account"]',
        '[aria-label*="Account"]',
    )

    # Add-to-basket control on a product page. The fop platform's add button
    # is tried by data-test first, then by accessible name, then by visible
    # text (XPath). First match wins; if none matches, the dry-run reports
    # the line as missing and the live fill raises.
    add_control_selectors = (
        '[data-test="fop-add"]',
        '[data-test*="add-to-basket"]',
        '[data-test*="add-to-trolley"]',
        'button[aria-label*="Add to basket"]',
        'button[aria-label*="Add to trolley"]',
        "//button[contains(., 'Add to basket')]",
        "//button[contains(., 'Add to trolley')]",
        "//button[contains(., 'Add')]",
    )
    quantity_input_selectors = (
        'input[aria-label*="quantity"]',
        'input[data-test*="quantity"]',
        'input[inputmode="numeric"]',
    )
    quantity_plus_selectors = (
        'button[aria-label*="Increase quantity"]',
        'button[aria-label*="Add one"]',
        '[data-test*="quantity-increase"]',
        "[aria-label*='+']",
    )

    # Trolley lines: the trolley reuses the fop tile markup, so the first
    # candidate reads the SKU off the product link's href (last segment)
    # and the quantity off the tile's quantity control.
    trolley_line_candidates = (
        ('[data-test^="fop-wrapper"]', "href", '[data-test*="quantity"]'),
        ('[data-test*="trolley-item"]', "data-product-id", 'input[inputmode="numeric"]'),
        ('[data-testid*="trolley"]', "data-product-id", 'input[inputmode="numeric"]'),
    )

    # Delivery slots on the checkout slot-picker page.
    slot_candidates = (
        ('[data-test*="slot"]', "data-slot-id", "data-start", "data-end"),
        ('button[data-slot-id]', "data-slot-id", "data-start", "data-end"),
    )
