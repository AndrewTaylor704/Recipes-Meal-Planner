"""Waitrose provider — bespoke Selenium browser adapter.

No basket tooling exists for Waitrose, so this adapter drives
waitrose.com in a real, visible Chrome window (see
``mealplanner/providers/browser_base.py`` for the shared flow).

What is known for certain (verified 30 Nov 2026)
--------------------------------------------------
* The catalogue renders product pods as
  ``article[data-testid="product-pod"]`` with ``data-product-id`` and
  ``data-product-name`` attributes. The repo's Waitrose spider already
  harvests these, and the product id is that ``data-product-id``.
* Headless Chrome is blocked outright by Akamai on waitrose.com (a plain
  fetch returns 403, confirmed live) — a visible Chrome window with the
  repo's anti-automation flags is required, exactly as the spider uses.

Verification status — read this before trusting a run
-------------------------------------------------------
The selector lists below are **first-pass and unverified against a live
signed-in account**: there is no Waitrose account in this VM, so the
add-to-trolley control, trolley lines and slot picker have never been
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

BASE = "https://www.waitrose.com"


class WaitroseProvider(BrowserProvider):
    """Waitrose, via a real Chrome window. Unofficial — Waitrose can change
    its site at any time, and this adapter will say so plainly if its
    selectors stop matching (see the verification note above)."""

    slug = "waitrose"
    display_name = "Waitrose"

    base_url = BASE
    # Deliberately the trolley page: signed out, Waitrose redirects to its
    # login page; signed in, this is the trolley. Either way the
    # signed-in markers below decide whether to proceed.
    sign_in_url = f"{BASE}/ecom/shop/trolley"
    trolley_url = f"{BASE}/ecom/shop/trolley"
    checkout_page_url = f"{BASE}/ecom/shop/checkout"
    slots_url = f"{BASE}/ecom/shop/checkout/slots"

    signed_in_markers = (
        'a[href*="sign-out"]',
        'a[href*="logout"]',
        '[data-testid*="account"]',
        '[aria-label*="Account"]',
        'a[href*="my-account"]',
    )

    # Add-to-trolley control on a product page. Waitrose's own test ids use
    # "add-to-trolley" naming; aria-label and visible-text candidates cover
    # the same control if the test ids change.
    add_control_selectors = (
        '[data-testid*="add-to-trolley"]',
        '[data-testid*="add-to-basket"]',
        'button[aria-label*="Add to trolley"]',
        'button[aria-label*="Add to basket"]',
        "//button[contains(., 'Add to trolley')]",
        "//button[contains(., 'Add to basket')]",
        "//button[contains(., 'Add')]",
    )
    quantity_input_selectors = (
        'input[aria-label*="quantity"]',
        'input[data-testid*="quantity"]',
        'input[inputmode="numeric"]',
    )
    quantity_plus_selectors = (
        'button[aria-label*="Increase quantity"]',
        'button[aria-label*="Add one"]',
        '[data-testid*="quantity-increase"]',
        "[aria-label*='+']",
    )

    # Trolley lines: the trolley reuses the product-pod markup, so the
    # first candidate reads the SKU off data-product-id.
    trolley_line_candidates = (
        ('article[data-testid="product-pod"]', "data-product-id", 'input[inputmode="numeric"]'),
        ('[data-testid*="trolley-item"]', "data-product-id", 'input[inputmode="numeric"]'),
        ('[data-testid*="trolley-line"]', "data-product-id", 'input[aria-label*="quantity"]'),
    )

    # Delivery slots on the checkout slot-picker page.
    slot_candidates = (
        ('[data-testid*="slot"]', "data-slot-id", "data-start", "data-end"),
        ('button[data-slot-id]', "data-slot-id", "data-start", "data-end"),
    )
