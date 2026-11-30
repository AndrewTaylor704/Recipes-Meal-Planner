# Grocery ordering providers

One adapter per supermarket, all behind the common interface in
`mealplanner/grocery_order.py` (`GroceryProvider`). The planner's shopping
list already resolves every line to one exact product (`Product.external_id`
is the supermarket's own SKU), so an adapter's job is only: take an
`OrderDraft`, set those SKUs into the real basket in the right quantities,
list/book a delivery slot, and hand back the payment URL for a human to pay.

**No provider ever pays.** `checkout()` returns a payment URL; a human
completes 3-D Secure in their own browser. There is no code path that enters
card details or completes a payment, including on supermarkets whose tooling
would technically allow it.

## Status

| Supermarket | Status | Route |
|---|---|---|
| Tesco | ✅ Built (Phase 1) | basketeer 0.5.0 — unofficial Tesco GraphQL client (MIT) |
| Sainsbury's | ✅ Built (Phase 1b) | open-supermarkets 3.0.0 CLI — basket/slots/checkout (dry-run default; slot booking opens a visible browser, supervised) |
| Ocado | ✅ Built (Phase 1b, partial) | open-supermarkets 3.0.0 CLI — basket-fill + slot read only; slot booking + checkout are blocked by AWS WAF bot detection, so those steps hand off to the browser (see below) |
| Asda | ✅ Built (Phase 2) | asdabot 1.0.2 — basket/slots via Algolia + Salesforce Commerce Cloud; no CVV/card path exists in 1.0.2, and none is used — checkout returns Asda's own order-summary page |
| Morrisons | ✅ Built (Phase 2, first-pass) | Bespoke Selenium browser adapter — selectors unverified against a live signed-in account; supervised dry-run first |
| Waitrose | ✅ Built (Phase 2, first-pass) | Bespoke Selenium browser adapter — selectors unverified against a live signed-in account; supervised dry-run first |
| Aldi / Lidl | Export list only | No online ordering exists in the UK |

No UK supermarket offers a public shopper API. Every route above is
unofficial / reverse-engineered and can break if the supermarket changes its
site. That is the main maintenance cost of this feature — the same kind of
breakage the spiders already deal with.

## Tesco setup (laptop, once)

The authenticated work runs on Andrew's Windows laptop, not in the cloud —
the Tesco session lives in a real Chrome profile there.

1. Install Node.js 18+ (https://nodejs.org) if it is not already installed.
   Check with `node --version`.
2. Install basketeer once:
   ```
   npm install -g basketeer
   ```
   (Or `npm install basketeer` in a folder, and set `BASKETEER_DIR` to that
   folder so the bridge can find it.)
3. Sign in once in a real Chrome window — this mints the session (~30 days):
   ```
   npx basketeer login
   ```
   The session is stored at `%USERPROFILE%\.basketeer\session.json`. It
   refreshes through the same browser path; when it expires, run the login
   command again. **Never put the session file, or any password, in the repo,
   in chat, or in any file that gets synced.**
4. Dry-run first, from the repo root (`recipescraper/`):
   ```
   .venv/Scripts/python.exe run_grocery_order.py --draft order-draft.json --provider tesco --dry-run
   ```
   That prints the exact basket payload without touching the live basket.
   Only after a dry-run looks right, and only after an explicit per-order
   confirmation, run it with `--fill` (and `--book-slot <id>`, `--checkout`
   for the payment URL).

## How the Tesco adapter works

`mealplanner/providers/tesco.py` shells out to `tesco_bridge.mjs`, a small
Node script that drives the typed basketeer SDK (`Basketeer.resume()`,
`basket.set()`, `slots.list()/book()`, `checkout()`) and prints one JSON
object per command. The bridge is used instead of the basketeer CLI because
the CLI prints human-readable text, not JSON. Basket lines are **set** to the
requested quantity (not added), so re-running a fill is idempotent instead of
doubling the basket. basketeer throttles itself to ~1 request/second.

## Sainsbury's + Ocado setup (laptop, once)

Both run through the open-supermarkets CLI, installed once on the laptop:

1. Install Node.js 18+ if it is not already installed (`node --version`).
2. Install the CLI and the browser Sainsbury's slot listing needs:
   ```
   npm install -g open-supermarkets
   npx playwright install chromium
   ```
3. Sign in once per supermarket (interactive — email + password, or an
   imported browser session for Ocado):
   ```
   supermarket -p sainsburys login
   supermarket -p ocado login
   ```
   Sessions live at `%USERPROFILE%\.sainsburys\session.json` and
   `%USERPROFILE%\.ocado\session.json`. When one expires, the provider says
   so plainly and the fix is to run the login command again. **Never put a
   session file, or any password, in the repo, in chat, or in any file that
   gets synced.**
4. Dry-run first, from the repo root (`recipescraper/`):
   ```
   .venv/Scripts/python.exe run_grocery_order.py --draft order-draft.json --provider sainsburys --dry-run
   ```
   Only after a dry-run looks right, and only after an explicit per-order
   confirmation, run it with `--fill`.

How it works: `mealplanner/providers/open_supermarkets.py` shells out to the
CLI and parses its `--json` output. The CLI's `add` increments, so fills are
made idempotent here by reading the basket first and using
`update <item_id> <qty>` (exact set) for lines already present, and
`add --batch` for new lines. Sainsbury's slot listing uses a headless
Playwright browser; booking a Sainsbury's slot opens a **visible** browser
window, so it is a supervised step on the laptop.

**Ocado — the WAF limit, stated plainly.** Ocado basket fill and slot
*reading* work the same way, but slot booking and checkout are blocked by
AWS WAF bot detection (confirmed in open-supermarkets 3.0.0's own source and
capability manifest, 30 Nov 2026: its `bookSlot`/`checkout` throw
`NOT_IMPLEMENTED_YET`). `OcadoProvider.book_slot` and `checkout` therefore
raise a plain-language error telling the user to book the slot and pay in
their own browser at ocado.com, with the basket already filled. That is a
limitation of the route, not a bug to work around by automating the browser
harder.

## Asda setup (laptop, once)

1. Install asdabot (Python — it is a normal dependency in
   `requirements.txt`, `asdabot==1.0.2`):
   ```
   .venv/Scripts/python.exe -m pip install asdabot==1.0.2
   ```
2. Sign in once in a real browser window — this mints a session that lasts
   90 days and rolls forward on use:
   ```
   asdabot auth login
   ```
   The session lives at `%USERPROFILE%\.config\asdabot\account.json`.
   Asda slots also need a delivery address saved on the Asda account — an
   account without one cannot use slots at all, and the provider says so
   plainly. **Never put the session file, or any password, in the repo, in
   chat, or in any file that gets synced.**
3. Dry-run first, from the repo root (`recipescraper/`):
   ```
   .venv/Scripts/python.exe run_grocery_order.py --draft order-draft.json --provider asda --dry-run
   ```

How it works: `mealplanner/providers/asda.py` imports `asdabot.api`
directly (no CLI parsing, no screen-scraping) and calls `get_basket`,
`add_to_basket`, `remove_from_basket`, `get_delivery_slots` and `book_slot`.
Fills are idempotent: the basket is read first, only the delta to the
quantity already there is added, lines already at the wanted quantity are
left alone, and lines over quantity are removed and re-added. The basket's
own live total (SFCC `orderTotal`, which includes delivery) is
authoritative, not the draft subtotal. Asda has no minimum order, but a £4
delivery charge applies under £40 — that charge shows in the SFCC total.

**Checkout — no CVV path.** asdabot 1.0.2's `checkout` prints an order
summary and opens Asda's own checkout page in the user's browser; it never
touches card details and never pays. (An earlier version's headless-browser
checkout path, which the design phase flagged and rejected, is gone in
1.0.2: the installed package contains no CVV or card-entry code at all.)
This provider goes one step further and does not open the browser itself —
`checkout()` verifies the basket is non-empty and a slot is booked, then
returns Asda's order-summary page as the payment URL, and the runner prints
it for the human to open when ready.

## Morrisons + Waitrose setup (laptop, once)

These two have no basket tooling, so the adapters drive the supermarket
websites in a real, visible Chrome window
(`mealplanner/providers/browser_base.py`, with
`mealplanner/providers/morrisons.py` and `waitrose.py`). The only setup is
the laptop's Chrome plus the `selenium` dependency (already in
`requirements.txt`):

1. Sign in once, in the visible browser window, when the adapter first
   opens it. The persistent Chrome profile at
   `%USERPROFILE%\.mealplanner-browser\<slug>` keeps the session across
   runs. **No password is ever handled here, and nothing is stored in the
   repo.**
2. **Supervised dry-run first — mandatory for these two.** The selector
   lists are first-pass and unverified against a live signed-in account
   (there was no Morrisons or Waitrose account available when they were
   written):
   ```
   .venv/Scripts/python.exe run_grocery_order.py --draft order-draft.json --provider morrisons --dry-run
   ```
   The dry-run visits each product page and reports whether the
   add-to-basket control was found, without clicking anything. If a selector
   has drifted, the dry-run names exactly which control was missing, and the
   fix is a one-line change to the selector list in the adapter module —
   not a redesign. Every live fill is also verified by re-reading the
   trolley, so a silently-wrong fill cannot pass unnoticed: lines that did
   not reach the wanted quantity are reported as missing.
3. Only after a dry-run looks right, and only after an explicit per-order
   confirmation, run it with `--fill`.

Known facts the adapters are built on (verified 30 Nov 2026): Morrisons'
catalogue renders `fop-*` product tiles (the same platform as Ocado) and
headless Chrome is not blocked for catalogue pages; Waitrose renders
`article[data-testid="product-pod"]` with `data-product-id`, and headless
Chrome is blocked outright by Akamai (a plain fetch returns 403) — which is
why both adapters use a visible Chrome window. The minimum spend is
enforced at draft time (`check_draft_ready`, run by the runner before any
fill) and by the supermarket at payment — the browser checkout does not
re-check it, because the trolley read carries no prices.

## Adding a provider

1. Subclass `GroceryProvider` in `mealplanner/providers/<slug>.py`.
2. Implement `fill_basket` (dry-run default, live fill requires
   `confirm=True`), `get_basket`, `list_slots`, `book_slot`, `checkout`.
3. Register the slug in `SUPERMARKET_ORDERING` in `grocery_order.py` and in
   `get_provider()`.
4. Add tests in `tests/test_grocery_order.py` with the provider's transport
   stubbed — tests must never touch a live supermarket account.
5. Document the route, its status and its risks in the table above.
