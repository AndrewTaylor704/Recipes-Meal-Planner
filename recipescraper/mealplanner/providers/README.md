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
| Sainsbury's | Planned | open-supermarkets — basket/slots/checkout (dry-run default) |
| Ocado | Planned | open-supermarkets — basket-fill + slot read only; slot booking + checkout are blocked by AWS WAF bot detection, so those steps hand off to the browser |
| Asda | Planned | asdabot 0.1.1 — basket/slots via Algolia + Salesforce Commerce Cloud; its checkout path (headless browser + CVV) is deliberately **not** used |
| Morrisons | Planned (Phase 2) | No basket tooling found — bespoke browser adapter |
| Waitrose | Planned (Phase 2) | No basket tooling found — bespoke browser adapter |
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

## Adding a provider

1. Subclass `GroceryProvider` in `mealplanner/providers/<slug>.py`.
2. Implement `fill_basket` (dry-run default, live fill requires
   `confirm=True`), `get_basket`, `list_slots`, `book_slot`, `checkout`.
3. Register the slug in `SUPERMARKET_ORDERING` in `grocery_order.py` and in
   `get_provider()`.
4. Add tests in `tests/test_grocery_order.py` with the provider's transport
   stubbed — tests must never touch a live supermarket account.
5. Document the route, its status and its risks in the table above.
