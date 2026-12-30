# Najáda supplier stock/price check

`najada-check.mjs` does the evening check of the sealedbox shop's supplier items against najada.games: it reads Najáda's online stock and price of every mapped product and says which of our products should go out of stock, come back, or be repriced. It is tooling only: it never deploys and, without `--apply`, writes nothing.

The script lives in this repo, not in the sealedbox repo. It takes the path to a sealedbox checkout as its first argument and reads `<sealedbox-checkout>/src/data/products.ts` there. From the root of this repo:

```sh
node social-supporter/sealedbox/najada-check.mjs <sealedbox-checkout>            # read-only summary
node social-supporter/sealedbox/najada-check.mjs <sealedbox-checkout> --json     # JSON list on stdout, diagnostics on stderr
node social-supporter/sealedbox/najada-check.mjs <sealedbox-checkout> --apply    # also edits <sealedbox-checkout>/src/data/products.ts
```

Plain Node 22+ (macOS and Linux), no dependencies. `products.ts` is read as text, not imported, and nothing else in the checkout is read or needed (no `npm install` there).

| File | |
| --- | --- |
| `najada-check.mjs` | CLI: fetching, output, `--apply` |
| `najada-lib.mjs` | rules (`RULES` at the top), page parsing, decision, text edit of `products.ts` |
| `najada-products.json` | our product id → Najáda product URL; the SKU is the last token of the URL |
| `najada-check.test.mjs` | unit tests (`node:test`) |
| `fixtures/najada/` | trimmed Najáda product pages |
| `fixtures/products.ts` | trimmed copy of sealedbox `src/data/products.ts` (14 of 27 products); read as text only |
| `package.json` | only makes `node --test social-supporter/sealedbox/` work, see [Tests](#tests) |

## Tests

From the root of this repo, on Node 22 or 24:

```sh
node --test social-supporter/sealedbox/
```

The tests run offline on the fixtures and need neither a sealedbox checkout nor its test setup. With `SEALEDBOX_CHECKOUT=<sealedbox-checkout>` set, one more test checks that the mapping and `fixtures/products.ts` still fit that checkout's real `products.ts` (every supplier item mapped, every mapped or fixture product still in the catalog); without it that test is skipped.

Node 22 and 24 take a directory given to `--test` as a file to run, not as a folder to search, so `package.json` here names the test file as the folder's `main`. `node --test "social-supporter/sealedbox/*.test.mjs"` works without it.

## Flags

| Flag | Default | |
| --- | --- | --- |
| `--json` | off | per-item JSON list on stdout (see below) |
| `--apply` | off | edit the products file in place |
| `--products <path>` | `<sealedbox-checkout>/src/data/products.ts` | another products file, e.g. a copy to try `--apply`; with it the checkout argument may be left out |
| `--mapping <path>` | `najada-products.json` next to the script | |
| `--overrides-url <url>` | `https://sealedbox.cz/api/orders` | admin price overrides (`prices`) |
| `--feed-url <url>` | `https://sealedbox.cz/feeds/google.xml` | used to detect card payments |
| `--card-payments auto\|on\|off` | `auto` | see [Prices](#prices-base-and-visible) |
| `--delay-ms <n>` | `700` | pause between Najáda requests |
| `--timeout-ms <n>` | `20000` | per request |
| `--fixtures-dir <dir>` | – | offline: `<SKU>.html`, `orders.json`, `google.xml` from the directory |

Requests are sequential, with a browser User-Agent, a timeout and one retry (network error, 429, 5xx).

## Exit codes

- `0` – no changes needed.
- `1` – changes needed (read-only), or applied (`--apply`). A `suggest_admin_price` counts.
- `2` – error: bad arguments, the sealedbox checkout is missing, does not exist, is not a directory or has no `src/data/products.ts`, `products.ts` or the mapping cannot be read, the price overrides cannot be fetched (then nothing is decided and nothing applied, because it is unknown which prices are overridden), no Najáda page at all could be read, or the edit of `products.ts` failed its self-check (nothing is written).

A single product that cannot be read does not change the exit code: it is listed as `NOT CHECKED` (JSON: `status` other than `"ok"`, `error` set, `action: "none"`) and is never changed. The other products are still decided and applied.

## Which products are checked

- every product with `availability: "supplier"` (an accessory without an `availability` line is `"supplier"`, the default of `accessory()`);
- `"out_of_stock"` products that are in the mapping, so that they can come back;
- never `"in_stock"` products (own stock), even when mapped, and not out-of-stock products outside the mapping. Both are listed as `skipped`;
- a `"supplier"` product without a mapping is reported as unmapped (`NOT CHECKED`).

## How Najáda is read

The product page embeds `window.__NUXT__=(function(a,b,…){return {…}}(…));`. It is evaluated in an empty `vm` context (no `require`, no `process`, code generation from strings off, 2 s limit) and taken out as JSON. The product is the full record with `sku` equal to the mapped SKU:

- `total_availability` – pieces online. Store stock (`immediate_availability_praha/_brno`) is shown but does not count;
- `effective_price_czk` – the current price (the sale price when discounted).

It has to agree with the page's JSON-LD `Product` (same SKU, same price, `InStock`/`OutOfStock` matching the count), with any other copy of the SKU in the page state, and with the product's visible status line (`Skladem N ks`, `Skladem > N ks`, `Není skladem`) when the page has one. The "Skladem" texts of the related-product carousels are not read.

- **unreadable** – the page cannot be fetched or parsed, is another product, the condition is not `NM`, or the sources disagree.
- **uncertain** – read, but it is not clear that the item can be bought online: presale, at most 3 pieces but orderable from Najáda's supplier, an availability or status text the script does not know.

Neither is ever flipped or repriced.

## Prices: base and visible

`priceCzk` in `products.ts` and the admin overrides (`GET /api/orders` → `prices`) are **base** prices: what a QR-transfer buyer pays, the least we receive for the item. While card payments are on, the shop shows the **visible** (card) price `visiblePriceCzk(base)` = `ceil(base / 0.985)` raised to the next price ending in 9 (sealedbox `src/lib/card-price.ts`; 239 → 249 Kč).

- **The squeeze check and the margin use the base price** (the override when there is one, otherwise the catalog price) against Najáda's price. The margin has to hold for the buyer who pays least, and that way the result does not depend on whether card payments are on.
- The output shows both: `base` and `card` (JSON: `ourBasePriceCzk`, `ourVisiblePriceCzk`), plus `ourCustomerPriceCzk`, the price the live site shows now.
- Whether card payments are on is detected from the live Google feed: its prices are either the visible or the base prices (JSON: `cardPayments`: `on`/`off`/`unknown`). `--card-payments on|off` sets it by hand. It only affects `ourCustomerPriceCzk`, never a decision.
- New prices are written as base prices ending in 9.

## Rules

Constants are in `RULES` at the top of `najada-lib.mjs`.

1. **flip_out** – Najáda has 0–3 pieces online and we are `"supplier"`: `availability: "out_of_stock"`, `maxQty: 0`. Already out of stock: nothing.
2. **restore** – we are `"out_of_stock"`, the product is mapped and Najáda has 4 or more: `availability: "supplier"` and `maxQty` 2 (boxes, bundles, decks, scene boxes), 3 (binders, deck boxes and other accessories) or 4 (sleeves: an accessory with "Sleeves" in its name). The price is checked as in rule 3.
3. **reprice** – for items that are or become `"supplier"`, the base price is squeezed when
   - it is within 20 Kč of Najáda's price, or below it (`base − Najáda ≤ 20`), or
   - Najáda's price is under 2 500 Kč and `base < Najáda + 89` (Najáda's shipping) – **boxes, bundles, decks and scene boxes only**.

   The new base price is the highest price ending in 9 that is at most Najáda + the rule margin: +100 Kč for boxes, bundles, decks and scene boxes; for accessories +40 Kč (Najáda under 300 Kč), +50 (under 400), +60 (under 700), +70 (above). With Najáda prices ending in 9 that is exactly the margin.

**Overrides.** A product with an admin override never gets its `priceCzk` changed. When its override is squeezed the action is **suggest_admin_price**: the number to type into `/admin` → Cena. That field takes the **customer-visible** price (ending in 9) and stores `floor(V × 0.985)` as the base price, so the suggestion is `visiblePriceCzk(new base)`; the output also shows the base price it will store, which is the new base price or a few Kč above it. Stock flips apply to overridden products as to any other.

**Both at once.** A restore with a squeezed price is one item with action `restore`, `priceAction` `reprice` (or `suggest_admin_price`) and all values in `changes`; `--apply` writes all of them.

**Prices are never lowered.** A margin above the rule is only noted.

### Interpretation of the 89 Kč clause

Taken literally ("below Najáda + 89 Kč for items under 2 500 Kč"), the clause flags every accessory on every run: their margins are +40 to +70 Kč on purpose, and repricing them to +40…+70 would leave them flagged again. So:

- the clause applies to boxes, bundles, decks and scene boxes, where the +100 Kč margin is above 89 Kč. There it is stable: the new price is at least Najáda + 91;
- accessories are held to the 20 Kč clause only and are repriced to the margins the catalog has today (the tiers above). A healthy accessory is left alone and gets a note that its margin is below the 89 Kč supplier shipping, i.e. a single accessory ordered alone does not cover Najáda's shipping;
- "under 2 500 Kč" is Najáda's price: it is their order that pays or does not pay the 89 Kč.

`najada-check.test.mjs` checks that for every Najáda price from 20 to 20 000 Kč a repriced item is not squeezed on the next run, and that the accessory prices of 2026-12-30 (in `fixtures/products.ts`) are exactly what the rule would set. To change the interpretation, edit `RULES.margin` (`shippingClause`, `tiers`), `supplierShippingCzk`, `squeezeWithinCzk`.

## `--apply`

Edits only the product block with the matching `id`, and in it only the values on the `priceCzk`, `availability` and `maxQty` lines; everything else stays byte for byte. Two additions keep the file truthful: an accessory without an `availability` line gets one inserted above `maxQty` when it goes out of stock, and the comment `// Supplier item temporarily out of stock: low Najáda stock …` is added above `availability` on a flip and removed on a restore. Before writing, the new text is parsed again and compared with the old one; any difference other than the requested values aborts with exit 2. The file is replaced atomically.

`--apply` does not commit, build or deploy.

## `--json`

A list with one object per checked or unmapped product:

| Field | |
| --- | --- |
| `id`, `name`, `sku`, `url` | |
| `status` | `ok`, `unreadable`, `uncertain`, `unmapped` |
| `error` | why it was not checked (`null` when `ok`) |
| `najadaStock`, `najadaPriceCzk` | online pieces and current price (`null` when not read) |
| `najada` | everything read from the page (regular price, store stock, presale, status text, …) |
| `availability`, `maxQty`, `catalogPriceCzk` | from `products.ts` |
| `overridden` | whether an admin override sets the price |
| `ourBasePriceCzk`, `ourVisiblePriceCzk`, `ourCustomerPriceCzk`, `cardPayments` | see [Prices](#prices-base-and-visible) |
| `marginCzk` | `ourBasePriceCzk − najadaPriceCzk` |
| `action` | `none`, `flip_out`, `restore`, `reprice`, `suggest_admin_price` |
| `priceAction` | `null`, `reprice` or `suggest_admin_price` (also set next to a `restore`) |
| `changes` | new values for `products.ts`: `availability`, `maxQty`, `priceCzk` (base) |
| `newVisiblePriceCzk` | the card price of `changes.priceCzk` |
| `suggestedAdminPrice` | `{ visibleCzk, storesBaseCzk, targetBaseCzk }`: type `visibleCzk` into `/admin` |
| `reason`, `notes` | |
