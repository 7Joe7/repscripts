// Pure logic of the Najáda supplier check: no network, no file access. Used by
// najada-check.mjs and tested by najada-check.test.mjs.
// Rules and their interpretation are documented in README.md next to this file.

import vm from "node:vm";

// ---------------------------------------------------------------------------
// Rules. Everything adjustable lives here.
// ---------------------------------------------------------------------------
export const RULES = {
  /** Najáda online pieces at or below this: a "supplier" item goes out of stock. */
  lowStockMax: 3,
  /** Najáda online pieces at or above this: a flipped item is restored. */
  restoreStockMin: 4,
  /** maxQty written when an item is restored. */
  restoreMaxQty: { standard: 2, accessory: 3, sleeves: 4 },
  /** Squeeze clause 1: our base price minus Najáda's price is at most this (or negative). */
  squeezeWithinCzk: 20,
  /** Squeeze clause 2: our base price is below Najáda's price plus this, for cheap items. */
  supplierShippingCzk: 89,
  /** Clause 2 only applies while Najáda's price is below this (above it shipping is free). */
  shippingClauseBelowCzk: 2500,
  /**
   * Margin classes. A repriced item gets the highest price ending in 9 that is at most
   * Najáda + the margin of the first tier whose `najadaBelowCzk` is above Najáda's price.
   * `shippingClause` says whether squeeze clause 2 applies. It is off for accessories:
   * their intended margin (+40 to +70 Kč) is below the 89 Kč shipping, so with it on every
   * accessory would be repriced on every run.
   * The accessory tiers are the margins the catalog has today (199/229 → +40, 329 → +50,
   * 499/639 → +60, 729 → +70).
   */
  margin: {
    standard: { shippingClause: true, tiers: [{ najadaBelowCzk: Infinity, marginCzk: 100 }] },
    accessory: {
      shippingClause: false,
      tiers: [
        { najadaBelowCzk: 300, marginCzk: 40 },
        { najadaBelowCzk: 400, marginCzk: 50 },
        { najadaBelowCzk: 700, marginCzk: 60 },
        { najadaBelowCzk: Infinity, marginCzk: 70 },
      ],
    },
  },
};

/** Card fee share the visible price is grossed up by; mirrors checkout.qrDiscount.percent (1.5 %). */
const CARD_FEE_BPS = 150;
const MAX_PRICE_CZK = 1_000_000;

const FLIP_COMMENT =
  '// Supplier item temporarily out of stock: low Najáda stock (<= 3 ks). Najáda sync restores "supplier" at >= 4 ks.';

// ---------------------------------------------------------------------------
// Prices
// ---------------------------------------------------------------------------

/** Mirror of visiblePriceCzk in sealedbox src/lib/card-price.ts: ceil(P / 0.985) raised to the next price ending in 9. */
export function visiblePriceCzk(baseCzk) {
  if (!(baseCzk > 0)) return baseCzk;
  const kept = 10_000 - CARD_FEE_BPS;
  const numerator = baseCzk * 10_000;
  const remainder = numerator % kept;
  const grossed = (numerator - remainder) / kept + (remainder > 0 ? 1 : 0);
  return grossed + ((9 - (grossed % 10) + 10) % 10);
}

/** Mirror of storedPriceForVisibleCzk in sealedbox src/lib/effective-price.ts: floor(V × 0.985). */
export function storedPriceForVisibleCzk(visibleCzk) {
  return Math.floor((visibleCzk * (10_000 - CARD_FEE_BPS)) / 10_000);
}

/** The highest whole price ending in 9 that is not above `czk`. */
export function roundDownToEnding9(czk) {
  const whole = Math.floor(czk);
  return whole - ((((whole - 9) % 10) + 10) % 10);
}

export function isValidPriceCzk(value) {
  return typeof value === "number" && Number.isSafeInteger(value) && value > 0 && value <= MAX_PRICE_CZK;
}

// ---------------------------------------------------------------------------
// Product classes
// ---------------------------------------------------------------------------

export function isSleeves(product) {
  return product.category === "accessories" && /sleeves|obaly/i.test(product.name);
}

export function marginClass(product) {
  return product.category === "accessories" ? "accessory" : "standard";
}

/** maxQty for a restored item: 4 sleeves, 3 other accessories (binders, deck boxes), 2 boxes, decks, bundles, scene boxes. */
export function restoreMaxQty(product, rules = RULES) {
  if (isSleeves(product)) return rules.restoreMaxQty.sleeves;
  return product.category === "accessories" ? rules.restoreMaxQty.accessory : rules.restoreMaxQty.standard;
}

// ---------------------------------------------------------------------------
// Squeeze and repricing
// ---------------------------------------------------------------------------

/** Why a base price is squeezed against Najáda's price, or null when it is healthy. */
export function squeezeReason(product, baseCzk, najadaCzk, rules = RULES) {
  if (baseCzk - najadaCzk <= rules.squeezeWithinCzk) return "within_20";
  const cls = rules.margin[marginClass(product)];
  if (cls.shippingClause && najadaCzk < rules.shippingClauseBelowCzk && baseCzk < najadaCzk + rules.supplierShippingCzk) {
    return "below_najada_plus_shipping";
  }
  return null;
}

/** The margin over Najáda's price that the rules give this product. */
export function ruleMarginCzk(product, najadaCzk, rules = RULES) {
  return rules.margin[marginClass(product)].tiers.find((tier) => najadaCzk < tier.najadaBelowCzk).marginCzk;
}

/** New base price for a squeezed item: the highest price ending in 9 at most Najáda + the rule margin. */
export function targetPriceCzk(product, najadaCzk, rules = RULES) {
  return roundDownToEnding9(Math.ceil(najadaCzk) + ruleMarginCzk(product, najadaCzk, rules));
}

// ---------------------------------------------------------------------------
// products.ts as text
// ---------------------------------------------------------------------------

/**
 * Reads the product blocks of sealedbox src/data/products.ts without evaluating it. Relies on the
 * file's layout: `  product({` / `  accessory({` … `  }),` with one field per line.
 * Throws when a block does not look like that, so a layout change is an error, not a guess.
 */
export function parseProductsSource(text) {
  const lines = text.split("\n");
  const products = [];
  let block = null;
  let inName = false;
  const bare = (line) => (line.endsWith("\r") ? line.slice(0, -1) : line);
  for (let i = 0; i < lines.length; i++) {
    const line = bare(lines[i]);
    if (!block) {
      const start = /^ {2}(product|accessory)\(\{$/.exec(line);
      if (start) block = { helper: start[1], startLine: i, lines: {} };
      continue;
    }
    if (line === "  }),") {
      products.push(finishBlock(block, i));
      block = null;
      inName = false;
      continue;
    }
    if (/^ {2}\S/.test(line)) throw new Error(`products.ts line ${i + 1}: unexpected end of a product block`);
    if (line === "    name: {") inName = true;
    else if (inName && line === "    },") inName = false;
    else if (inName) {
      const en = /^ {6}en: "((?:[^"\\]|\\.)*)",$/.exec(line);
      if (en) setField(block, "name", JSON.parse(`"${en[1]}"`), i);
    }
    let m;
    if ((m = /^ {4}id: "([^"]+)",$/.exec(line))) setField(block, "id", m[1], i);
    else if ((m = /^ {4}priceCzk: (\d+),$/.exec(line))) setField(block, "priceCzk", Number(m[1]), i);
    else if ((m = /^ {4}maxQty: (\d+),$/.exec(line))) setField(block, "maxQty", Number(m[1]), i);
    else if ((m = /^ {4}category: "([^"]+)",$/.exec(line))) setField(block, "category", m[1], i);
    else if ((m = /^ {4}availability: "([^"]+)",$/.exec(line))) setField(block, "availability", m[1], i);
    else if (/^ {4}(id|priceCzk|maxQty|category|availability):/.test(line)) {
      throw new Error(`products.ts line ${i + 1}: cannot read "${line.trim()}"`);
    }
  }
  if (block) throw new Error("products.ts: a product block is not closed");
  if (products.length === 0) throw new Error("products.ts: no product blocks found");
  const ids = new Set();
  for (const p of products) {
    if (ids.has(p.id)) throw new Error(`products.ts: duplicate id ${p.id}`);
    ids.add(p.id);
  }
  return products;
}

function setField(block, key, value, lineIndex) {
  if (key in block.lines) throw new Error(`products.ts line ${lineIndex + 1}: second "${key}" in one product block`);
  block[key] = value;
  block.lines[key] = lineIndex;
}

function finishBlock(block, endLine) {
  const where = `products.ts block at line ${block.startLine + 1}`;
  for (const key of ["id", "name", "priceCzk", "maxQty"]) {
    if (!(key in block.lines)) throw new Error(`${where}: no ${key}`);
  }
  if (block.helper === "accessory") {
    if ("category" in block.lines) throw new Error(`${where}: accessory with a category`);
    block.category = "accessories";
    // accessory() defaults availability to "supplier".
    if (!("availability" in block.lines)) block.availability = "supplier";
  } else if (!("category" in block.lines) || !("availability" in block.lines)) {
    throw new Error(`${where}: no category or availability`);
  }
  if (!["in_stock", "supplier", "out_of_stock"].includes(block.availability)) {
    throw new Error(`${where}: unknown availability "${block.availability}"`);
  }
  return { ...block, endLine };
}

/**
 * Applies edits ({ id, availability?, maxQty?, priceCzk? }) to the products.ts text and
 * returns the new text. Only the value on the field's own line inside the product's block
 * changes. Two exceptions, both on the availability line: an accessory without one gets
 * the line inserted above maxQty, and the "temporarily out of stock" comment is added on a
 * flip to out_of_stock and removed on a restore, so that it stays true.
 * The result is parsed again and compared with the request; any other difference throws.
 */
export function applyEdits(text, edits) {
  const before = parseProductsSource(text);
  const byId = new Map(before.map((p) => [p.id, p]));
  const lines = text.split("\n");
  const insertions = []; // { at, line } and removals { at, remove: true }, applied bottom-up
  for (const edit of edits) {
    const block = byId.get(edit.id);
    if (!block) throw new Error(`applyEdits: no product ${edit.id}`);
    const replace = (key, pattern, value) => {
      const i = block.lines[key];
      const next = lines[i].replace(pattern, `$1${value}$3`);
      if (next === lines[i] && String(block[key]) !== String(value)) throw new Error(`applyEdits: cannot edit ${key} of ${edit.id}`);
      lines[i] = next;
    };
    if (edit.priceCzk !== undefined) {
      if (!isValidPriceCzk(edit.priceCzk)) throw new Error(`applyEdits: invalid price for ${edit.id}`);
      replace("priceCzk", /^( {4}priceCzk: )(\d+)(,\r?)$/, edit.priceCzk);
    }
    if (edit.maxQty !== undefined) replace("maxQty", /^( {4}maxQty: )(\d+)(,\r?)$/, edit.maxQty);
    if (edit.availability !== undefined) {
      const eol = lines[block.lines.maxQty].endsWith("\r") ? "\r" : "";
      const comment = `    ${FLIP_COMMENT}${eol}`;
      if ("availability" in block.lines) {
        const i = block.lines.availability;
        replace("availability", /^( {4}availability: ")([^"]+)(",\r?)$/, edit.availability);
        const hasComment = lines[i - 1] === comment;
        if (edit.availability === "out_of_stock" && !hasComment) insertions.push({ at: i, add: [comment] });
        if (edit.availability !== "out_of_stock" && hasComment) insertions.push({ at: i - 1, remove: true });
      } else if (edit.availability !== "supplier") {
        insertions.push({ at: block.lines.maxQty, add: [comment, `    availability: "${edit.availability}",${eol}`] });
      }
    }
  }
  insertions.sort((a, b) => b.at - a.at);
  for (const change of insertions) {
    if (change.remove) lines.splice(change.at, 1);
    else lines.splice(change.at, 0, ...change.add);
  }
  const result = lines.join("\n");

  // Self-check: the new file must differ from the old one in the requested values only.
  const after = parseProductsSource(result);
  const wanted = new Map(edits.map((e) => [e.id, e]));
  if (after.length !== before.length) throw new Error("applyEdits: product count changed");
  after.forEach((p, index) => {
    const old = before[index];
    const edit = wanted.get(old.id) ?? {};
    for (const key of ["id", "name", "category", "availability", "maxQty", "priceCzk"]) {
      const expected = edit[key] !== undefined ? edit[key] : old[key];
      if (p[key] !== expected) throw new Error(`applyEdits: ${old.id}.${key} is ${p[key]}, expected ${expected}`);
    }
  });
  return result;
}

// ---------------------------------------------------------------------------
// Najáda product page
// ---------------------------------------------------------------------------

export function skuFromUrl(url) {
  const match = /-([A-Z0-9]{4,})\/?$/.exec(new URL(url).pathname);
  return match ? match[1] : null;
}

/**
 * Evaluates the page's `window.__NUXT__=(function(a,b,…){return {…}}(…));` in an empty vm
 * context (no require, no process, no code generation from strings, 2 s limit) and returns
 * it as plain JSON data, so no object of the page's script reaches this process.
 */
export function evaluateNuxtState(html) {
  const start = html.indexOf("window.__NUXT__=");
  if (start < 0) throw new Error("no window.__NUXT__ in the page");
  const end = html.indexOf("</script>", start);
  if (end < 0) throw new Error("window.__NUXT__ script is not closed");
  const source = html.slice(start, end);
  const context = vm.createContext(Object.create(null), { codeGeneration: { strings: false, wasm: false } });
  const json = vm.runInContext(`var window = {};\n${source}\n;JSON.stringify(window.__NUXT__)`, context, { timeout: 2000 });
  if (typeof json !== "string") throw new Error("window.__NUXT__ is empty");
  return JSON.parse(json);
}

function findBySku(root, sku) {
  const hits = [];
  const stack = [root];
  let visited = 0;
  while (stack.length > 0) {
    const value = stack.pop();
    if (!value || typeof value !== "object") continue;
    if (++visited > 2_000_000) throw new Error("page state is too large");
    if (!Array.isArray(value) && value.sku === sku && "total_availability" in value) hits.push(value);
    for (const child of Array.isArray(value) ? value : Object.values(value)) stack.push(child);
  }
  return hits;
}

function jsonLdProduct(html) {
  for (const match of html.matchAll(/<script[^>]*type="application\/ld\+json"[^>]*>([\s\S]*?)<\/script>/g)) {
    let data;
    try {
      data = JSON.parse(match[1]);
    } catch {
      continue;
    }
    for (const node of Array.isArray(data) ? data : [data]) {
      if (node && node["@type"] === "Product") return node;
    }
  }
  return null;
}

function jsonLdOffer(product) {
  const offer = Array.isArray(product.offers) ? product.offers[0] : product.offers;
  if (!offer || typeof offer !== "object") return null;
  const specs = Array.isArray(offer.priceSpecification) ? offer.priceSpecification : offer.priceSpecification ? [offer.priceSpecification] : [];
  const spec = specs.find((s) => /SalePrice$/.test(String(s.priceType ?? ""))) ?? specs[0];
  const price = Number(offer.price ?? spec?.price);
  const currency = offer.priceCurrency ?? spec?.priceCurrency;
  return { availability: String(offer.availability ?? "").replace(/^https?:\/\/schema\.org\//, ""), price, currency };
}

/** Text of the main product's status line ("Skladem > 8 ks", "Není skladem"); not the carousels'. */
function mainStatusText(html) {
  const match = /class="Status[^"]*\bDetail__status"[^>]*>([\s\S]{0,600}?)<\/div>/.exec(html);
  if (!match) return null;
  return match[1].replace(/<[^>]*>/g, " ").replace(/&gt;/g, ">").replace(/&nbsp;/g, " ").replace(/\s+/g, " ").trim();
}

const unreadable = (reason) => ({ status: "unreadable", reason });

/**
 * Reads online stock and price of the mapped product from a Najáda product page.
 * Returns { status: "ok", stock, priceCzk, … }, or status "unreadable" (cannot be read, is
 * another product, or the sources disagree) or "uncertain" (read, but it is unclear
 * whether the item can be bought online: presale, supplier-orderable). Only "ok" may lead
 * to a change.
 */
export function parseNajadaPage(html, sku) {
  if (typeof html !== "string" || html.length === 0) return unreadable("empty page");
  if (html.length > 8_000_000) return unreadable("page is too large");

  let state;
  try {
    state = evaluateNuxtState(html);
  } catch (error) {
    return unreadable(`cannot read page state: ${error.message}`);
  }
  let hits;
  try {
    hits = findBySku(state, sku);
  } catch (error) {
    return unreadable(error.message);
  }
  if (hits.length === 0) return unreadable(`no product with SKU ${sku} in the page state`);
  // The page's own product is the full record; carousels may repeat the SKU in a short form.
  const model = hits.find((hit) => "is_presale" in hit && "condition" in hit && "orderable_from_supplier" in hit);
  if (!model) return unreadable(`no full product record for SKU ${sku} in the page state`);
  for (const other of hits) {
    if (other.total_availability !== model.total_availability || other.effective_price_czk !== model.effective_price_czk) {
      return unreadable(`page state holds SKU ${sku} with different stock or price`);
    }
  }
  const stock = model.total_availability;
  const price = model.effective_price_czk;
  if (!Number.isSafeInteger(stock) || stock < 0) return unreadable(`total_availability is ${JSON.stringify(stock)}`);
  if (typeof price !== "number" || !Number.isFinite(price) || price <= 0) return unreadable(`effective_price_czk is ${JSON.stringify(price)}`);

  const ld = jsonLdProduct(html);
  if (!ld) return unreadable("no JSON-LD Product in the page");
  if (ld.sku !== sku) return unreadable(`JSON-LD Product is SKU ${JSON.stringify(ld.sku)}, not ${sku}`);
  const offer = jsonLdOffer(ld);
  if (!offer) return unreadable("JSON-LD Product has no offer");

  const statusText = mainStatusText(html);
  const info = {
    stock,
    priceCzk: price,
    regularPriceCzk: typeof model.regular_price_czk === "number" ? model.regular_price_czk : null,
    storePraha: model.immediate_availability_praha ?? null,
    storeBrno: model.immediate_availability_brno ?? null,
    isPresale: model.is_presale === true,
    orderableFromSupplier: model.orderable_from_supplier === true,
    condition: model.condition ?? null,
    languageCode: model.language_code ?? null,
    jsonLdAvailability: offer.availability,
    statusText,
  };
  const uncertain = (reason) => ({ status: "uncertain", reason, ...info });
  const inconsistent = (reason) => ({ status: "unreadable", reason, ...info });

  if (model.condition !== "NM") return inconsistent(`condition is ${JSON.stringify(model.condition)}, not NM`);
  if (model.is_presale !== false) return uncertain("presale item: not clear that it can be bought online now");
  if (model.allowed_on_najada === false) return uncertain("not offered on najada.games");
  if (typeof model.orderable_from_supplier !== "boolean") return inconsistent("orderable_from_supplier is missing");
  if (model.orderable_from_supplier && stock <= RULES.lowStockMax) {
    return uncertain(`${stock} ks online but orderable from Najáda's supplier: not clear whether it can be bought`);
  }

  if (offer.currency !== "CZK" || offer.price !== price) {
    return inconsistent(`JSON-LD price ${offer.price} ${offer.currency} differs from page state ${price} CZK`);
  }
  const availabilityAgrees = { InStock: stock > 0, OutOfStock: stock === 0, SoldOut: stock === 0 };
  if (!Object.hasOwn(availabilityAgrees, offer.availability)) return uncertain(`JSON-LD availability is "${offer.availability}"`);
  if (!availabilityAgrees[offer.availability]) {
    return inconsistent(`JSON-LD says ${offer.availability} but page state has ${stock} ks online`);
  }

  // Visible status line, when the page has one. Counts are exact up to 4 and "> N" above.
  if (statusText !== null) {
    const counted = /^Skladem (> )?(\d+) ks$/.exec(statusText);
    const agrees = counted ? (counted[1] ? stock > Number(counted[2]) : stock === Number(counted[2])) : statusText === "Není skladem" ? stock === 0 : null;
    if (agrees === null) return uncertain(`unknown status text "${statusText}"`);
    if (!agrees) return inconsistent(`page shows "${statusText}" but page state has ${stock} ks online`);
  }
  return { status: "ok", ...info };
}

// ---------------------------------------------------------------------------
// Which products to check
// ---------------------------------------------------------------------------

/**
 * Splits the catalog: `check` (supplier items, and out-of-stock items that are in the
 * mapping), `unmapped` (supplier items without a Najáda URL) and `skipped` (own stock and
 * out-of-stock items that are not Najáda's).
 */
export function planChecks(products, mapping) {
  const check = [];
  const unmapped = [];
  const skipped = [];
  for (const product of products) {
    const url = Object.hasOwn(mapping, product.id) ? mapping[product.id] : null;
    if (product.availability === "in_stock") skipped.push({ product, reason: "own stock" });
    else if (!url) (product.availability === "supplier" ? unmapped : skipped).push({ product, reason: "no Najáda URL in the mapping" });
    else check.push({ product, url, sku: skuFromUrl(url) });
  }
  return { check, unmapped, skipped };
}

// ---------------------------------------------------------------------------
// Decision
// ---------------------------------------------------------------------------

/**
 * Decides what to do with one product. `page` is the result of parseNajadaPage (or
 * null for an unmapped product); `overrides` is the admin's map of id → base price.
 */
export function decide(product, page, overrides = {}, rules = RULES) {
  const override = Object.hasOwn(overrides, product.id) ? overrides[product.id] : undefined;
  const overridden = isValidPriceCzk(override);
  const baseCzk = overridden ? override : product.priceCzk;
  const result = {
    id: product.id,
    name: product.name,
    status: page ? page.status : "unmapped",
    najadaStock: page?.stock ?? null,
    najadaPriceCzk: page?.priceCzk ?? null,
    availability: product.availability,
    maxQty: product.maxQty,
    catalogPriceCzk: product.priceCzk,
    overridden,
    ourBasePriceCzk: baseCzk,
    ourVisiblePriceCzk: visiblePriceCzk(baseCzk),
    marginCzk: page?.priceCzk != null ? baseCzk - page.priceCzk : null,
    action: "none",
    priceAction: null,
    changes: {},
    suggestedAdminPrice: null,
    reason: null,
    error: null,
    notes: [],
  };
  if (!page) {
    result.error = "no Najáda URL in the mapping: not checked";
    return result;
  }
  if (page.status !== "ok") {
    result.error = page.reason;
    return result;
  }
  if (product.availability !== "supplier" && product.availability !== "out_of_stock") {
    result.error = `availability "${product.availability}" is not handled`;
    result.status = "skipped";
    return result;
  }

  const stock = page.stock;
  const najadaCzk = page.priceCzk;
  if (stock <= rules.lowStockMax) {
    if (product.availability === "supplier") {
      result.action = "flip_out";
      result.changes = { availability: "out_of_stock", maxQty: 0 };
      result.reason = stock === 0 ? "Najáda is out of stock online" : `Najáda has only ${stock} ks online`;
    } else {
      result.reason = `stays out of stock (Najáda ${stock} ks online)`;
    }
    return result;
  }

  if (product.availability === "out_of_stock") {
    result.action = "restore";
    result.changes = { availability: "supplier", maxQty: restoreMaxQty(product, rules) };
    result.reason = `Najáda is back at ${stock} ks online`;
  }

  const squeezed = squeezeReason(product, baseCzk, najadaCzk, rules);
  if (squeezed) {
    const target = targetPriceCzk(product, najadaCzk, rules);
    const why =
      squeezed === "within_20"
        ? `base price ${baseCzk} Kč is within ${rules.squeezeWithinCzk} Kč of or below Najáda's ${najadaCzk} Kč`
        : `base price ${baseCzk} Kč is below Najáda's ${najadaCzk} Kč + ${rules.supplierShippingCzk} Kč shipping`;
    if (target <= baseCzk) {
      // Cannot happen with the default rules; never lower a price.
      result.notes.push(`${why}, but the margin rule gives ${target} Kč, which would not raise it`);
    } else {
      result.priceAction = overridden ? "suggest_admin_price" : "reprice";
      if (result.action === "none") result.action = result.priceAction;
      result.reason = result.reason ? `${result.reason}; ${why}` : why;
      if (overridden) {
        const visibleCzk = visiblePriceCzk(target);
        result.suggestedAdminPrice = { visibleCzk, storesBaseCzk: storedPriceForVisibleCzk(visibleCzk), targetBaseCzk: target };
      } else {
        result.changes.priceCzk = target;
      }
    }
  } else {
    const cls = rules.margin[marginClass(product)];
    if (!cls.shippingClause && najadaCzk < rules.shippingClauseBelowCzk && baseCzk < najadaCzk + rules.supplierShippingCzk) {
      result.notes.push(`margin +${baseCzk - najadaCzk} Kč is below the ${rules.supplierShippingCzk} Kč supplier shipping (accepted for accessories)`);
    }
    const ruleMargin = ruleMarginCzk(product, najadaCzk, rules);
    if (baseCzk - najadaCzk > ruleMargin) {
      result.notes.push(`margin +${baseCzk - najadaCzk} Kč is above the +${ruleMargin} Kč rule (prices are never lowered automatically)`);
    }
  }
  return result;
}

// ---------------------------------------------------------------------------
// Card payments on the live site
// ---------------------------------------------------------------------------

/**
 * Tells from the shop's Google feed whether the live site shows card prices: "on" when
 * the feed prices are visiblePriceCzk(base), "off" when they are the base prices, and
 * "unknown" when the feed fits neither or both.
 */
export function detectCardPayments(feedXml, products, overrides = {}) {
  const feed = new Map();
  for (const item of String(feedXml).matchAll(/<item>([\s\S]*?)<\/item>/g)) {
    // The link carries the product id; g:id is shortened for long ids.
    const id = /<g:link>[^<]*\/products\/([^<\/?#]+)<\/g:link>/.exec(item[1]);
    const price = /<g:price>(\d+)(?:\.\d+)? CZK<\/g:price>/.exec(item[1]);
    if (id && price) feed.set(id[1].trim(), Number(price[1]));
  }
  let on = 0;
  let off = 0;
  for (const product of products) {
    if (!feed.has(product.id)) continue;
    const override = Object.hasOwn(overrides, product.id) ? overrides[product.id] : undefined;
    const base = isValidPriceCzk(override) ? override : product.priceCzk;
    const visible = visiblePriceCzk(base);
    if (base === visible) continue;
    if (feed.get(product.id) === visible) on++;
    else if (feed.get(product.id) === base) off++;
  }
  if (on > 0 && off === 0) return "on";
  if (off > 0 && on === 0) return "off";
  return "unknown";
}
