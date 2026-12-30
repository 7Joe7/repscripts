import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";

import * as lib from "./najada-lib.mjs";

// Standalone: needs no sealedbox checkout. The catalog is fixtures/products.ts, a trimmed
// copy of sealedbox src/data/products.ts that is only ever read as text.
const here = import.meta.dirname;
const fixtures = path.join(here, "fixtures/najada");
const script = path.join(here, "najada-check.mjs");
const page = (sku) => fs.readFileSync(path.join(fixtures, `${sku}.html`), "utf8");
const fixtureSource = fs.readFileSync(path.join(here, "fixtures/products.ts"), "utf8");
const mapping = JSON.parse(fs.readFileSync(path.join(here, "najada-products.json"), "utf8"));
const view = (p) => [p.id, p.name, p.category, p.availability, p.maxQty, p.priceCzk];

const box = { id: "box", name: "Some Play Booster Box", category: "play-boxes", availability: "supplier", maxQty: 4, priceCzk: 3399 };
const sleeves = { id: "sleeves", name: "Dragon Shield Matte Sleeves – Black (100 pcs)", category: "accessories", availability: "supplier", maxQty: 10, priceCzk: 239 };
const binder = { id: "binder", name: "Ultimate Guard Zipfolio 12-Pocket", category: "accessories", availability: "out_of_stock", maxQty: 0, priceCzk: 799 };
const ok = (stock, priceCzk) => ({ status: "ok", stock, priceCzk });

test("products.ts read as text gives the catalog", () => {
  assert.deepEqual(lib.parseProductsSource(fixtureSource).map(view), [
    ["reality-fracture-collector-booster-box", "Magic: The Gathering – Reality Fracture Collector Booster Box", "collector-boxes", "in_stock", 4, 8864],
    ["the-hobbit-play-booster", "Magic: The Gathering – The Hobbit Play Booster", "play-boosters", "in_stock", 30, 146],
    ["reality-fracture-play-booster-box", "Magic: The Gathering – Reality Fracture Play Booster Box", "play-boxes", "supplier", 4, 3799],
    ["the-hobbit-bundle", "Magic: The Gathering – The Hobbit Bundle", "bundles-decks", "out_of_stock", 0, 1889],
    ["star-trek-play-booster-box", "Magic: The Gathering – Star Trek Play Booster Box", "play-boxes", "supplier", 4, 3399],
    ["lorwyn-eclipsed-play-booster-box", "Magic: The Gathering – Lorwyn Eclipsed Play Booster Box", "play-boxes", "supplier", 2, 3099],
    ["avatar-the-last-airbender-collector-booster-box", "Magic: The Gathering – Avatar: The Last Airbender Collector Booster Box", "collector-boxes", "out_of_stock", 0, 10999],
    // accessory() blocks: the category is implied, and so is "supplier" when there is no availability line.
    ["dragon-shield-matte-black-100", "Dragon Shield Matte Sleeves – Black (100 pcs)", "accessories", "supplier", 10, 239],
    ["dragon-shield-matte-dual-snow-100", "Dragon Shield Matte Dual Sleeves – Snow (100 pcs)", "accessories", "supplier", 10, 269],
    ["dragon-shield-non-glare-black-100", "Dragon Shield Non-Glare Matte Sleeves – Black (100 pcs)", "accessories", "supplier", 10, 269],
    ["ultimate-guard-sidewinder-100-reality-fracture-chandra", "Ultimate Guard Sidewinder 100+ Xenoskin – Reality Fracture: Chandra, Torch of Defiance", "accessories", "supplier", 6, 559],
    ["ultimate-guard-flip-n-tray-133-grey", "Ultimate Guard Flip'n'Tray 133+ Xenoskin (Grey)", "accessories", "supplier", 4, 699],
    ["ultimate-guard-zipfolio-12-pocket-blue", "Ultimate Guard Zipfolio 12-Pocket XenoSkin (Dark Blue)", "accessories", "out_of_stock", 0, 799],
    ["ultimate-guard-boulder-100-simic", "Ultimate Guard Guild Summit – Simic Boulder Deck Case 100+", "accessories", "out_of_stock", 0, 379],
  ]);
});

test("the mapping covers every supplier item of the catalog and has valid SKUs", () => {
  const plan = lib.planChecks(lib.parseProductsSource(fixtureSource), mapping);
  assert.deepEqual(plan.unmapped, []);
  assert.deepEqual(
    plan.skipped.map((entry) => [entry.product.id, entry.reason]),
    [
      ["reality-fracture-collector-booster-box", "own stock"], // mapped, but in stock
      ["the-hobbit-play-booster", "own stock"],
      ["avatar-the-last-airbender-collector-booster-box", "no Najáda URL in the mapping"],
    ],
  );
  assert.equal(plan.check.length, 11);
  const skus = Object.values(mapping).map((url) => lib.skuFromUrl(url));
  for (const sku of skus) assert.match(sku, /^[A-Z0-9]{6}$/);
  assert.equal(new Set(skus).size, skus.length);
  assert.equal(lib.skuFromUrl(mapping["star-trek-play-booster-box"]), "M522AY");
});

test("price helpers give the shop's card prices", () => {
  // Values of sealedbox visiblePriceCzk / storedPriceForVisibleCzk (2026-12-30): base → visible.
  const visible = {
    1: 9, 9: 19, 10: 19, 146: 149, 239: 249, 269: 279, 379: 389, 559: 569, 699: 719, 799: 819, 1199: 1219, 1399: 1429,
    1889: 1919, 3099: 3149, 3399: 3459, 3410: 3469, 3799: 3859, 8864: 8999, 10999: 11169, 17849: 18129,
  };
  for (const [base, expected] of Object.entries(visible)) assert.equal(lib.visiblePriceCzk(Number(base)), expected, `visible price of ${base}`);
  const stored = { 9: 8, 149: 146, 249: 245, 1919: 1890, 3459: 3407, 8999: 8864, 18129: 17857 };
  for (const [shown, expected] of Object.entries(stored)) assert.equal(lib.storedPriceForVisibleCzk(Number(shown)), expected, `stored price of ${shown}`);
  // The definition, in whole numbers: ceil(base / 0.985) raised to the next price ending in 9,
  // and what /admin stores for a visible price is never below the base price it came from.
  for (let base = 1; base <= 30_000; base++) {
    const grossed = Math.floor((base * 10_000 + 9_849) / 9_850);
    const shown = lib.visiblePriceCzk(base);
    assert.ok(shown % 10 === 9 && shown >= grossed && shown - grossed < 10, `visible price of ${base}: ${shown}`);
    assert.ok(lib.storedPriceForVisibleCzk(shown) >= base, `stored price of ${shown}`);
  }
  assert.equal(lib.roundDownToEnding9(3399), 3399);
  assert.equal(lib.roundDownToEnding9(3400), 3399);
  assert.equal(lib.roundDownToEnding9(3398), 3389);
});

test("Najáda page: stock and price from the page state, cross-checked", () => {
  const star = lib.parseNajadaPage(page("M522AY"), "M522AY");
  assert.deepEqual(
    [star.status, star.stock, star.priceCzk, star.regularPriceCzk, star.storePraha, star.storeBrno, star.statusText],
    ["ok", 9, 3299, 3699, 8, 19, "Skladem > 8 ks"],
  );
  // Online stock is 0 although the Prague store has 2.
  const bundle = lib.parseNajadaPage(page("OD28Y8"), "OD28Y8");
  assert.deepEqual([bundle.status, bundle.stock, bundle.priceCzk, bundle.storePraha, bundle.statusText], ["ok", 0, 1499, 2, "Není skladem"]);
  const dragon = lib.parseNajadaPage(page("1LQFNQ"), "1LQFNQ");
  assert.deepEqual([dragon.status, dragon.stock, dragon.priceCzk], ["ok", 14, 199]);
  // The SKU appears twice in the state (featured list in short form): the full record is used.
  const lorwyn = lib.parseNajadaPage(page("E8VEQ7"), "E8VEQ7");
  assert.deepEqual([lorwyn.status, lorwyn.stock, lorwyn.priceCzk, lorwyn.regularPriceCzk], ["ok", 11, 2999, 3999]);
});

test("Najáda page: anything unclear is unreadable or uncertain, never ok", () => {
  const html = page("M522AY");
  const read = (changed, sku = "M522AY") => lib.parseNajadaPage(changed, sku);
  assert.equal(read(html, "OD28Y8").status, "unreadable"); // another product's page
  assert.equal(read("").status, "unreadable");
  assert.equal(read("<html>blocked</html>").status, "unreadable");
  assert.equal(read(html.replace('"price":3299', '"price":3199')).status, "unreadable"); // JSON-LD price differs
  assert.equal(read(html.replace("schema.org/InStock", "schema.org/OutOfStock")).status, "unreadable");
  assert.equal(read(html.replace("Skladem &gt; 8 ks", "Skladem 3 ks")).status, "unreadable"); // visible text differs
  assert.equal(read(html.replace('"total_availability":9', '"total_availability":"9"')).status, "unreadable");
  assert.equal(read(html.replace('"condition":"NM"', '"condition":"PL"')).status, "unreadable");
  assert.equal(read(html.replace(/<script[^>]*ld\+json[\s\S]*?<\/script>/g, "")).status, "unreadable");
  assert.equal(read(html.replace('"is_presale":b', '"is_presale":c')).status, "uncertain");
  assert.equal(read(html.replace("schema.org/InStock", "schema.org/PreOrder")).status, "uncertain");
  assert.equal(read(html.replace("Skladem &gt; 8 ks", "Na objednávku")).status, "uncertain");
  const lowOrderable = html
    .replace('"total_availability":9', '"total_availability":2')
    .replace('"orderable_from_supplier":b', '"orderable_from_supplier":c')
    .replace("Skladem &gt; 8 ks", "Skladem 2 ks");
  assert.equal(read(lowOrderable).status, "uncertain");
  // Featured copy of the SKU with another stock count.
  assert.equal(lib.parseNajadaPage(page("E8VEQ7").replace('"total_availability":11,"immediate', '"total_availability":2,"immediate'), "E8VEQ7").status, "unreadable");
});

test("Najáda page state is evaluated without access to the process", () => {
  const evil = (code) => `<script>window.__NUXT__=(function(){${code}}());</script>`;
  assert.equal(lib.parseNajadaPage(evil("return process.exit(7)"), "X").status, "unreadable");
  assert.equal(lib.parseNajadaPage(evil('return require("node:fs")'), "X").status, "unreadable");
  assert.equal(lib.parseNajadaPage(evil('return Function("return 1")()'), "X").status, "unreadable");
  assert.equal(lib.parseNajadaPage(evil("for(;;){}"), "X").status, "unreadable");
});

test("rule 1: out of stock online or at most 3 pieces flips a supplier item out", () => {
  for (const stock of [0, 1, 3]) {
    const result = lib.decide(box, ok(stock, 3299));
    assert.equal(result.action, "flip_out");
    assert.deepEqual(result.changes, { availability: "out_of_stock", maxQty: 0 });
  }
  assert.equal(lib.decide(box, ok(4, 3299)).action, "none");
  // Already out of stock: nothing, and no price change either.
  const out = lib.decide({ ...binder, priceCzk: 700 }, ok(3, 729));
  assert.equal(out.action, "none");
  assert.deepEqual(out.changes, {});
});

test("rule 2: an out-of-stock item is restored at 4 pieces with the restore maxQty", () => {
  const restored = lib.decide(binder, ok(4, 729));
  assert.equal(restored.action, "restore");
  assert.deepEqual(restored.changes, { availability: "supplier", maxQty: 3 });
  assert.equal(lib.decide({ ...sleeves, availability: "out_of_stock", maxQty: 0 }, ok(20, 199)).changes.maxQty, 4);
  for (const category of ["collector-boxes", "play-boxes", "bundles-decks"]) {
    assert.equal(lib.decide({ ...box, category, availability: "out_of_stock", maxQty: 0 }, ok(5, 3299)).changes.maxQty, 2);
  }
  // Restore with a price that is too low: both changes, the price by the margin rule.
  const both = lib.decide({ ...box, availability: "out_of_stock", maxQty: 0, priceCzk: 3299 }, ok(5, 3299));
  assert.equal(both.action, "restore");
  assert.equal(both.priceAction, "reprice");
  assert.deepEqual(both.changes, { availability: "supplier", maxQty: 2, priceCzk: 3399 });
  // … and with an override: restore, price only suggested.
  const overridden = lib.decide({ ...box, availability: "out_of_stock", maxQty: 0 }, ok(5, 3299), { box: 3250 });
  assert.equal(overridden.action, "restore");
  assert.equal(overridden.priceAction, "suggest_admin_price");
  assert.deepEqual(overridden.changes, { availability: "supplier", maxQty: 2 });
});

test("rule 3: squeeze on the base price", () => {
  // Within 20 Kč of Najáda's price, or below it.
  assert.equal(lib.decide({ ...box, priceCzk: 3319 }, ok(9, 3299)).changes.priceCzk, 3399);
  assert.equal(lib.decide({ ...box, priceCzk: 3199 }, ok(9, 3299)).changes.priceCzk, 3399);
  assert.equal(lib.decide({ ...box, priceCzk: 3329 }, ok(9, 3299)).action, "none"); // +30, at or above 2 500 Kč
  // Under 2 500 Kč: below Najáda + 89 Kč shipping.
  const deck = { ...box, category: "bundles-decks", priceCzk: 1379 };
  assert.equal(lib.decide(deck, ok(9, 1299)).reason, "base price 1379 Kč is below Najáda's 1299 Kč + 89 Kč shipping");
  assert.equal(lib.decide(deck, ok(9, 1299)).changes.priceCzk, 1399);
  assert.equal(lib.decide({ ...deck, priceCzk: 1389 }, ok(9, 1299)).action, "none"); // +90
  // Accessories: the shipping clause does not apply; +40 is healthy and stays.
  const healthy = lib.decide(sleeves, ok(14, 199));
  assert.equal(healthy.action, "none");
  assert.match(healthy.notes[0], /below the 89 Kč supplier shipping/);
  assert.equal(lib.decide({ ...sleeves, priceCzk: 219 }, ok(14, 199)).changes.priceCzk, 239);
  assert.equal(lib.decide({ ...binder, availability: "supplier", maxQty: 3, priceCzk: 739 }, ok(14, 729)).changes.priceCzk, 799);
  // A higher margin is reported, never lowered.
  const high = lib.decide({ ...box, priceCzk: 3999 }, ok(9, 3299));
  assert.equal(high.action, "none");
  assert.match(high.notes[0], /never lowered/);
});

test("rule 3 is stable: a repriced item is not squeezed again, and the margin stays within the rule", () => {
  for (const product of [box, sleeves]) {
    for (let najada = 20; najada <= 20_000; najada++) {
      const target = lib.targetPriceCzk(product, najada);
      assert.equal(target % 10, 9);
      assert.equal(lib.squeezeReason(product, target, najada), null, `${product.id} at ${najada}`);
      const margin = target - najada;
      assert.ok(margin <= (product === box ? 100 : 70) && margin > (product === box ? 90 : 30), `${product.id} at ${najada}: +${margin}`);
      assert.equal(lib.decide({ ...product, priceCzk: target }, ok(10, najada)).action, "none");
    }
  }
});

test("the catalog's accessory margins are what the rule would set", () => {
  // Najáda prices on 2026-12-30.
  const najada = {
    "dragon-shield-matte-black-100": 199,
    "dragon-shield-matte-dual-snow-100": 229,
    "dragon-shield-non-glare-black-100": 229,
    "ultimate-guard-boulder-100-simic": 329,
    "ultimate-guard-sidewinder-100-reality-fracture-chandra": 499,
    "ultimate-guard-flip-n-tray-133-grey": 639,
    "ultimate-guard-zipfolio-12-pocket-blue": 729,
  };
  const parsed = lib.parseProductsSource(fixtureSource);
  for (const [id, price] of Object.entries(najada)) {
    const product = parsed.find((p) => p.id === id);
    assert.equal(lib.targetPriceCzk(product, price), product.priceCzk, id);
    assert.equal(lib.squeezeReason(product, product.priceCzk, price), null, id);
  }
});

test("overrides: the override is the base price, and products.ts keeps its price", () => {
  const result = lib.decide(box, ok(9, 3299), { box: 3309 });
  assert.equal(result.overridden, true);
  assert.equal(result.ourBasePriceCzk, 3309);
  assert.equal(result.action, "suggest_admin_price");
  assert.deepEqual(result.changes, {});
  // /admin takes the customer-visible price; what it stores is at least the target base price.
  assert.deepEqual(result.suggestedAdminPrice, { visibleCzk: 3459, storesBaseCzk: 3407, targetBaseCzk: 3399 });
  // A healthy override hides a squeezed catalog price.
  assert.equal(lib.decide({ ...box, priceCzk: 3299 }, ok(9, 3299), { box: 3399 }).action, "none");
  // Stock flips still apply.
  assert.equal(lib.decide(box, ok(0, 3299), { box: 3309 }).action, "flip_out");
});

test("unreadable, uncertain and unmapped products are reported and never changed", () => {
  for (const pageResult of [{ status: "unreadable", reason: "HTTP 503" }, { status: "uncertain", reason: "presale", stock: 0, priceCzk: 9999 }, null]) {
    const result = lib.decide({ ...box, priceCzk: 100 }, pageResult);
    assert.equal(result.action, "none");
    assert.deepEqual(result.changes, {});
    assert.ok(result.error);
  }
});

const SOURCE = `export const products: Product[] = [
  product({
    id: "star-trek-play-booster-box",
    name: {
      cs: "Star Trek Play Booster Box",
      en: "Star Trek Play Booster Box",
    },
    priceCzk: 3309,
    category: "play-boxes",
    availability: "supplier",
    stockQty: 0,
    maxQty: 4,
  }),
  product({
    id: "the-hobbit-bundle",
    name: {
      cs: "The Hobbit Bundle",
      en: "The Hobbit Bundle",
    },
    priceCzk: 1889,
    category: "bundles-decks",
    availability: "supplier",
    maxQty: 4,
  }),
  product({
    id: "lorwyn-eclipsed-play-booster-box",
    name: {
      cs: "Lorwyn Eclipsed Play Booster Box",
      en: "Lorwyn Eclipsed Play Booster Box",
    },
    priceCzk: 3099,
    category: "play-boxes",
    availability: "in_stock",
    maxQty: 2,
  }),
  accessory({
    id: "dragon-shield-matte-black-100",
    name: {
      cs: "Dragon Shield Matte Sleeves – Black (100 ks)",
      en: "Dragon Shield Matte Sleeves – Black (100 pcs)",
    },
    priceCzk: 209,
    specs: {
      cs: ["priceCzk: 1,", "maxQty: 9,"],
      en: ["100 sleeves"],
    },
    // Supplier item temporarily out of stock: low Najáda stock (<= 3 ks). Najáda sync restores "supplier" at >= 4 ks.
    availability: "out_of_stock",
    maxQty: 0,
  }),
  accessory({
    id: "unmapped-deck-box",
    name: {
      cs: "Deck Box",
      en: "Deck Box",
    },
    priceCzk: 379,
    maxQty: 6,
  }),
];
`;

test("applyEdits changes only the requested values of the requested product", () => {
  const edited = lib.applyEdits(SOURCE, [
    { id: "star-trek-play-booster-box", priceCzk: 3399 },
    { id: "the-hobbit-bundle", availability: "out_of_stock", maxQty: 0 },
    { id: "dragon-shield-matte-black-100", availability: "supplier", maxQty: 4, priceCzk: 239 },
    { id: "unmapped-deck-box", availability: "out_of_stock", maxQty: 0 },
  ]);
  const comment = '    // Supplier item temporarily out of stock: low Najáda stock (<= 3 ks). Najáda sync restores "supplier" at >= 4 ks.\n';
  const expected = SOURCE.replace("priceCzk: 3309,", "priceCzk: 3399,")
    .replace("priceCzk: 209,", "priceCzk: 239,")
    .replace(`${comment}    availability: "out_of_stock",\n    maxQty: 0,`, '    availability: "supplier",\n    maxQty: 4,')
    .replace('    availability: "supplier",\n    maxQty: 4,\n  }),\n  product({\n    id: "lorwyn', `${comment}    availability: "out_of_stock",\n    maxQty: 0,\n  }),\n  product({\n    id: "lorwyn`)
    .replace("    maxQty: 6,", `${comment}    availability: "out_of_stock",\n    maxQty: 0,`);
  assert.equal(edited, expected);
  assert.equal(lib.applyEdits(SOURCE, []), SOURCE);
  assert.equal(lib.applyEdits(SOURCE.replaceAll("\n", "\r\n"), [{ id: "star-trek-play-booster-box", priceCzk: 3399 }]), SOURCE.replaceAll("\n", "\r\n").replace("3309", "3399"));
  assert.throws(() => lib.applyEdits(SOURCE, [{ id: "nope", maxQty: 1 }]));
  assert.throws(() => lib.parseProductsSource(SOURCE.replace("priceCzk: 3309,", "priceCzk: 3_309,")));
});

test("card payments are detected from the feed", () => {
  const feed = (price) => `<item><g:id>short-1234abcd</g:id><g:link>https://sealedbox.cz/products/box</g:link><g:price>${price}.00 CZK</g:price></item>`;
  assert.equal(lib.detectCardPayments(feed(3459), [box]), "on");
  assert.equal(lib.detectCardPayments(feed(3399), [box]), "off");
  assert.equal(lib.detectCardPayments(feed(3000), [box]), "unknown");
  assert.equal(lib.detectCardPayments("", [box]), "unknown");
  assert.equal(lib.detectCardPayments(feed(3469), [box], { box: 3410 }), "on");
});

const MAPPING = {
  "star-trek-play-booster-box": "https://www.najada.games/produkt/star-trek-play-booster-box-M522AY",
  "the-hobbit-bundle": "https://www.najada.games/produkt/the-hobbit-fat-pack-bundle-OD28Y8",
  "lorwyn-eclipsed-play-booster-box": "https://www.najada.games/produkt/lorwyn-eclipsed-play-booster-box-E8VEQ7",
  "dragon-shield-matte-black-100": "https://www.najada.games/produkt/dragon-shield-matte-obaly-black-matne-cerne-100-ks-1LQFNQ",
};

/** A temp directory with a stand-in sealedbox checkout (only src/data/products.ts) and offline pages. */
function sandbox(t, source) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "najada-check-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const checkout = path.join(dir, "sealedbox");
  const productsFile = path.join(checkout, "src/data/products.ts");
  fs.mkdirSync(path.dirname(productsFile), { recursive: true });
  fs.writeFileSync(productsFile, source);
  const pages = path.join(dir, "pages");
  fs.mkdirSync(pages);
  for (const file of fs.readdirSync(fixtures)) fs.copyFileSync(path.join(fixtures, file), path.join(pages, file));
  // Run from the temp directory: the script must not depend on the working directory.
  const exec = (...args) => spawnSync(process.execPath, [script, ...args], { encoding: "utf8", cwd: dir });
  return { dir, checkout, productsFile, pages, exec };
}

test("the script end to end on fixtures: read-only, --json, --apply on a copy, exit codes", (t) => {
  const { dir, checkout, productsFile, pages, exec } = sandbox(t, SOURCE);
  const mappingFile = path.join(dir, "mapping.json");
  fs.writeFileSync(mappingFile, JSON.stringify(MAPPING));
  const run = (...args) => exec(checkout, "--fixtures-dir", pages, "--mapping", mappingFile, ...args);

  // Without the overrides nothing is decided or applied.
  const noOverrides = run("--apply");
  assert.equal(noOverrides.status, 2);
  assert.match(noOverrides.stderr, /cannot read the admin price overrides/);
  assert.equal(fs.readFileSync(productsFile, "utf8"), SOURCE);

  fs.writeFileSync(path.join(pages, "orders.json"), JSON.stringify({ stock: {}, removed: [], prices: {} }));
  fs.writeFileSync(path.join(pages, "google.xml"), "<item><g:link>https://sealedbox.cz/products/the-hobbit-bundle</g:link><g:price>1919.00 CZK</g:price></item>");

  const json = run("--json");
  assert.equal(json.status, 1);
  const items = JSON.parse(json.stdout);
  assert.deepEqual(
    items.map((item) => [item.id, item.action, item.changes, item.najadaStock, item.najadaPriceCzk, item.cardPayments]),
    [
      ["star-trek-play-booster-box", "reprice", { priceCzk: 3399 }, 9, 3299, "on"],
      ["the-hobbit-bundle", "flip_out", { availability: "out_of_stock", maxQty: 0 }, 0, 1499, "on"],
      ["dragon-shield-matte-black-100", "restore", { availability: "supplier", maxQty: 4, priceCzk: 239 }, 14, 199, "on"],
      ["unmapped-deck-box", "none", {}, null, null, "on"],
    ],
  );
  assert.equal(items[3].status, "unmapped");
  assert.equal(fs.readFileSync(productsFile, "utf8"), SOURCE); // read-only

  const human = run();
  assert.equal(human.status, 1);
  assert.match(human.stdout, /REPRICE\s+star-trek-play-booster-box/);
  assert.match(human.stdout, /skipped: lorwyn-eclipsed-play-booster-box \(in_stock; own stock\)/);

  // An override: the stored price stays, /admin gets a suggestion.
  fs.writeFileSync(path.join(pages, "orders.json"), JSON.stringify({ prices: { "star-trek-play-booster-box": 3300 } }));
  const applied = run("--apply", "--json");
  assert.equal(applied.status, 1);
  const star = JSON.parse(applied.stdout)[0];
  assert.deepEqual([star.action, star.changes, star.suggestedAdminPrice.visibleCzk], ["suggest_admin_price", {}, 3459]);
  const after = fs.readFileSync(productsFile, "utf8");
  assert.equal(after, lib.applyEdits(SOURCE, [
    { id: "the-hobbit-bundle", availability: "out_of_stock", maxQty: 0 },
    { id: "dragon-shield-matte-black-100", availability: "supplier", maxQty: 4, priceCzk: 239 },
  ]));
  assert.match(after, /priceCzk: 3309,/);

  // The next run finds nothing more to write; with the override gone and the price fixed it is quiet.
  assert.deepEqual(JSON.parse(run("--apply", "--json").stdout).map((item) => item.changes), [{}, {}, {}, {}]);
  fs.writeFileSync(path.join(pages, "orders.json"), JSON.stringify({ prices: { "star-trek-play-booster-box": 3399 } }));
  assert.equal(run().status, 0);

  assert.equal(run("--bogus").status, 2);
  assert.deepEqual(fs.readdirSync(path.dirname(productsFile)), ["products.ts"]); // no temp file left behind
});

test("the sealedbox checkout is a required argument: missing or invalid is exit 2 with a clear message", (t) => {
  const { dir, checkout, productsFile, pages, exec } = sandbox(t, SOURCE);
  fs.writeFileSync(path.join(pages, "orders.json"), JSON.stringify({ prices: {} }));
  const offline = ["--fixtures-dir", pages, "--card-payments", "off"];
  const fails = (args, message) => {
    const result = exec(...args, ...offline);
    assert.equal(result.status, 2, args.join(" "));
    assert.match(result.stderr, message);
    assert.equal(result.stdout, "");
  };
  fails([], /error: no sealedbox checkout given/);
  fails(["--json"], /error: no sealedbox checkout given/);
  fails([""], /error: the sealedbox checkout path is empty/);
  fails([path.join(dir, "nowhere")], /error: sealedbox checkout not found: .*nowhere/);
  fails([productsFile], /error: sealedbox checkout is not a directory/);
  fails([pages], /error: not a sealedbox checkout: .* has no src\/data\/products\.ts/);
  fails([checkout, checkout], /error: unexpected argument .*only one sealedbox checkout/);
  fails([checkout, "--products", path.join(dir, "missing.ts")], /error: ENOENT/);
  assert.equal(fs.readFileSync(productsFile, "utf8"), SOURCE);

  // The default mapping is the one next to the script; the checkout may be given as a relative path.
  const relative = exec("sealedbox", ...offline, "--json");
  assert.equal(relative.status, 1);
  assert.deepEqual(JSON.parse(relative.stdout).map((item) => [item.id, item.action]), [
    ["star-trek-play-booster-box", "reprice"],
    ["the-hobbit-bundle", "flip_out"],
    ["dragon-shield-matte-black-100", "restore"],
    ["unmapped-deck-box", "none"],
  ]);
  // --products overrides the file inside the checkout, and works without a checkout.
  const copy = path.join(dir, "copy.ts");
  fs.writeFileSync(copy, SOURCE.replace("priceCzk: 3309,", "priceCzk: 3399,"));
  for (const args of [[checkout, "--products", copy], ["--products", copy]]) {
    const result = exec(...args, ...offline, "--json");
    assert.equal(result.status, 1);
    assert.equal(JSON.parse(result.stdout)[0].action, "none");
  }
  assert.equal(exec("--help").status, 0);
});

test("the script on the catalog fixture: healthy items stay, unreadable pages are reported, --apply writes nothing", (t) => {
  const { checkout, productsFile, pages, exec } = sandbox(t, fixtureSource);
  fs.writeFileSync(path.join(pages, "orders.json"), JSON.stringify({ prices: {} }));
  const result = exec(checkout, "--fixtures-dir", pages, "--card-payments", "on", "--apply", "--json");
  assert.equal(result.status, 0, result.stderr);
  const items = JSON.parse(result.stdout);
  assert.deepEqual(
    items.filter((item) => item.status === "ok").map((item) => [item.id, item.action, item.najadaStock, item.marginCzk, item.ourCustomerPriceCzk]),
    [
      ["the-hobbit-bundle", "none", 0, 390, 1919], // stays out of stock
      ["star-trek-play-booster-box", "none", 9, 100, 3459],
      ["lorwyn-eclipsed-play-booster-box", "none", 11, 100, 3149],
      ["dragon-shield-matte-black-100", "none", 14, 40, 249],
    ],
  );
  // No page fixture for the other seven: not checked, not changed.
  const unread = items.filter((item) => item.status !== "ok");
  assert.equal(unread.length, 7);
  for (const item of unread) assert.deepEqual([item.status, item.action, item.changes, typeof item.error], ["unreadable", "none", {}, "string"]);
  assert.equal(fs.readFileSync(productsFile, "utf8"), fixtureSource);
});

const realCheckout = process.env.SEALEDBOX_CHECKOUT;
test("optional: the mapping and the fixture fit the real catalog in SEALEDBOX_CHECKOUT", { skip: realCheckout ? false : "SEALEDBOX_CHECKOUT is not set" }, () => {
  const real = lib.parseProductsSource(fs.readFileSync(path.join(realCheckout, "src/data/products.ts"), "utf8"));
  const plan = lib.planChecks(real, mapping);
  assert.deepEqual(plan.unmapped.map((entry) => entry.product.id), []);
  for (const id of Object.keys(mapping)) assert.ok(real.some((p) => p.id === id), `${id} is in the mapping but not in the catalog`);
  // The fixture is a trimmed copy: its products exist in the real catalog, in the same class.
  for (const product of lib.parseProductsSource(fixtureSource)) {
    const now = real.find((p) => p.id === product.id);
    assert.ok(now, `${product.id} is in fixtures/products.ts but not in the catalog`);
    assert.deepEqual([now.name, now.category], [product.name, product.category], product.id);
  }
});
