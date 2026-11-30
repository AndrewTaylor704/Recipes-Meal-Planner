// Tesco bridge: a thin JSON wrapper around the basketeer SDK.
//
// The Python side (mealplanner/providers/tesco.py) shells out to this script
// because the basketeer CLI prints human-readable text, not JSON. This script
// speaks the typed SDK directly and prints exactly one JSON object to stdout.
//
//   node tesco_bridge.mjs <command> [args]
//
// Commands:
//   basket-get                       -> { basket: { guidePrice, items: [{sku, quantity, cost, available}] } }
//   basket-set <sku> <qty>           -> sets the line to an exact quantity (0 removes it), returns the basket
//   slots-list [--collection]        -> { slots: [{id, start, end, status, charge}] }
//   slots-book <slot-id>             -> { slot: {id, status, start, end, reservationExpiry} }
//   checkout                         -> { paymentUrl, basket }  (human pays at the URL; never pays here)
//
// Authentication: the script calls Basketeer.resume(), which reads the session
// the user minted themselves with `npx basketeer login` (real Chrome) and
// stored at ~/.basketeer/session.json. This script never asks for, reads, or
// stores any password. If the session is missing or expired it exits non-zero
// with {"ok": false, "error": "...sign in again..."}.
//
// Finding the basketeer package: `import "basketeer"` works when the package
// is installed where Node can see it from this file (e.g. a global install, or
// node_modules next to this script). Otherwise pass --basketeer-dir <dir> (or
// set BASKETEER_DIR) pointing at a directory containing node_modules/basketeer,
// or at the package directory itself.
import { pathToFileURL } from "node:url";
import { join, resolve } from "node:path";
import { existsSync } from "node:fs";

function printResult(obj) {
  process.stdout.write(JSON.stringify(obj) + "\n");
}

function fail(message) {
  printResult({ ok: false, error: String(message) });
  process.exit(1);
}

async function loadBasketeer() {
  const candidates = [];
  const dir = process.env.BASKETEER_DIR;
  if (dir) {
    candidates.push(join(resolve(dir), "node_modules", "basketeer", "dist", "index.js"));
    candidates.push(join(resolve(dir), "dist", "index.js"));
  }
  for (const path of candidates) {
    if (existsSync(path)) return import(pathToFileURL(path).href);
  }
  try {
    return await import("basketeer");
  } catch (err) {
    fail(
      "basketeer package not found. Install it once on this machine " +
        "(`npm install -g basketeer` or `npm install basketeer` in a folder) " +
        "and set BASKETEER_DIR to that folder if needed. " +
        `(${err.message})`
    );
  }
}

function basketJson(basket) {
  return {
    guidePrice: basket.guidePrice ?? null,
    items: (basket.items ?? []).map((line) => ({
      sku: line.sku,
      quantity: line.quantity,
      cost: line.cost ?? null,
      available: line.available ?? null,
    })),
  };
}

function slotJson(slot) {
  return {
    id: slot.id,
    start: slot.start,
    end: slot.end,
    status: slot.status,
    charge: slot.charge ?? null,
  };
}

async function main() {
  const args = process.argv.slice(2);
  let basketeerDir = null;
  const commandArgs = [];
  for (let i = 0; i < args.length; i++) {
    if (args[i] === "--basketeer-dir" && i + 1 < args.length) {
      basketeerDir = args[++i];
    } else if (args[i].startsWith("--basketeer-dir=")) {
      basketeerDir = args[i].slice("--basketeer-dir=".length);
    } else {
      commandArgs.push(args[i]);
    }
  }
  if (basketeerDir) process.env.BASKETEER_DIR = basketeerDir;

  const [command, ...rest] = commandArgs;
  if (!command) fail("usage: node tesco_bridge.mjs <basket-get|basket-set|slots-list|slots-book|checkout> [args]");

  const { Basketeer } = await loadBasketeer();
  let client;
  try {
    client = await Basketeer.resume();
  } catch (err) {
    fail(
      "No usable Tesco session. Run `npx basketeer login` once in a real " +
        `Chrome on this machine to sign in, then retry. (${err.message})`
    );
  }

  try {
    if (command === "basket-get") {
      printResult({ ok: true, basket: basketJson(await client.basket.get()) });
    } else if (command === "basket-set") {
      const [sku, qtyRaw] = rest;
      const qty = Number(qtyRaw);
      if (!sku || !Number.isInteger(qty) || qty < 0) fail("usage: basket-set <sku> <qty>=0");
      const basket = await client.basket.set(sku, qty);
      printResult({ ok: true, basket: basketJson(basket) });
    } else if (command === "slots-list") {
      const collection = rest.includes("--collection");
      const slots = collection ? await client.slots.listCollection() : await client.slots.list();
      printResult({ ok: true, slots: slots.map(slotJson), collection });
    } else if (command === "slots-book") {
      const [slotId] = rest;
      if (!slotId) fail("usage: slots-book <slot-id>");
      const slot = await client.slots.book(slotId);
      printResult({
        ok: true,
        slot: {
          id: slot.id,
          status: slot.status,
          start: slot.start,
          end: slot.end,
          reservationExpiry: slot.reservationExpiry ?? null,
        },
      });
    } else if (command === "checkout") {
      const { basket, url } = await client.checkout();
      printResult({ ok: true, paymentUrl: url, basket: basketJson(basket) });
    } else {
      fail(`unknown command: ${command}`);
    }
  } catch (err) {
    const message = err && err.message ? err.message : String(err);
    // Session expiry is the common failure: say so plainly, with the fix.
    if (/auth|expired|session|sign[- ]?in|unauthori[sz]ed/i.test(message)) {
      fail(`Tesco session expired or invalid — run \`npx basketeer login\` to sign in again. (${message})`);
    }
    fail(message);
  }
}

main();
