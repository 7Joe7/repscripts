#!/usr/bin/env node
// Evening Najáda supplier stock/price check for a sealedbox checkout. Full description:
// README.md next to this file.
//
//   node najada-check.mjs <sealedbox-checkout>            read-only summary
//   node najada-check.mjs <sealedbox-checkout> --json     the same as a JSON list on stdout
//   node najada-check.mjs <sealedbox-checkout> --apply    also edits <sealedbox-checkout>/src/data/products.ts
//
// Exit codes: 0 no changes needed, 1 changes needed (read-only) or applied,
// 2 error (bad arguments, no sealedbox checkout, products.ts / mapping / price overrides
// unreadable, every Najáda page unreadable, edit failed). Single unreadable products are
// reported and never changed; they do not change the exit code.
//
// Plain Node (22+), no dependencies. Rules and constants: najada-lib.mjs.

import fs from "node:fs";
import path from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import { applyEdits, decide, detectCardPayments, isValidPriceCzk, parseNajadaPage, parseProductsSource, planChecks, visiblePriceCzk } from "./najada-lib.mjs";

const here = import.meta.dirname;
const PRODUCTS_IN_CHECKOUT = "src/data/products.ts";
const USER_AGENT =
  "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";

const HELP = `Usage: node najada-check.mjs <sealedbox-checkout> [options]

  <sealedbox-checkout>    path to a checkout of the sealedbox repo; its
                          ${PRODUCTS_IN_CHECKOUT} is read (and edited by --apply)
  --json                  print a JSON list of per-item results on stdout
  --apply                 edit products.ts in place (availability, maxQty, priceCzk)
  --products <path>       products file, instead of the one in <sealedbox-checkout>
  --mapping <path>        product id -> Najáda URL (default najada-products.json next to the script)
  --overrides-url <url>   admin price overrides (default https://sealedbox.cz/api/orders)
  --feed-url <url>        feed used to detect card payments (default https://sealedbox.cz/feeds/google.xml)
  --card-payments <mode>  auto | on | off (default auto: detect from the feed)
  --delay-ms <n>          pause between Najáda requests (default 700)
  --timeout-ms <n>        per-request timeout (default 20000)
  --fixtures-dir <dir>    offline: read <SKU>.html, orders.json and google.xml from <dir>
  --help

Exit codes: 0 no changes needed, 1 changes needed or applied, 2 error.`;

class UsageError extends Error {}

function parseArgs(argv) {
  const options = {
    json: false,
    apply: false,
    checkout: null,
    products: null,
    mapping: path.join(here, "najada-products.json"),
    overridesUrl: "https://sealedbox.cz/api/orders",
    feedUrl: "https://sealedbox.cz/feeds/google.xml",
    cardPayments: "auto",
    delayMs: 700,
    timeoutMs: 20_000,
    fixturesDir: null,
    help: false,
  };
  const valued = {
    "--products": "products",
    "--mapping": "mapping",
    "--overrides-url": "overridesUrl",
    "--feed-url": "feedUrl",
    "--card-payments": "cardPayments",
    "--delay-ms": "delayMs",
    "--timeout-ms": "timeoutMs",
    "--fixtures-dir": "fixturesDir",
  };
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === "--json") options.json = true;
    else if (arg === "--apply") options.apply = true;
    else if (arg === "--help" || arg === "-h") options.help = true;
    else if (Object.hasOwn(valued, arg)) {
      if (i + 1 >= argv.length) throw new UsageError(`${arg} needs a value`);
      options[valued[arg]] = argv[++i];
    } else if (arg.startsWith("-")) throw new UsageError(`unknown argument ${arg}`);
    else if (options.checkout !== null) throw new UsageError(`unexpected argument ${arg}: only one sealedbox checkout can be given`);
    else options.checkout = arg;
  }
  for (const key of ["delayMs", "timeoutMs"]) {
    const value = Number(options[key]);
    if (!Number.isSafeInteger(value) || value < 0) throw new UsageError(`--${key === "delayMs" ? "delay-ms" : "timeout-ms"} must be a whole number`);
    options[key] = value;
  }
  if (!["auto", "on", "off"].includes(options.cardPayments)) throw new UsageError("--card-payments must be auto, on or off");
  if (!options.help) options.products = resolveProductsFile(options);
  return options;
}

/** The products file to read: --products when given, otherwise the one inside the sealedbox checkout. */
function resolveProductsFile({ checkout, products }) {
  if (checkout === null && products === null) throw new UsageError("no sealedbox checkout given: pass the path to a sealedbox checkout as the first argument");
  if (checkout !== null) {
    if (checkout === "") throw new UsageError("the sealedbox checkout path is empty");
    const dir = path.resolve(checkout);
    const stat = fs.statSync(dir, { throwIfNoEntry: false });
    if (!stat) throw new UsageError(`sealedbox checkout not found: ${dir}`);
    if (!stat.isDirectory()) throw new UsageError(`sealedbox checkout is not a directory: ${dir}`);
    const file = path.join(dir, PRODUCTS_IN_CHECKOUT);
    if (!fs.statSync(file, { throwIfNoEntry: false })?.isFile()) throw new UsageError(`not a sealedbox checkout: ${dir} has no ${PRODUCTS_IN_CHECKOUT}`);
    if (products === null) return file;
  }
  return path.resolve(products);
}

const log = (message) => process.stderr.write(`${message}\n`);

/** GET as text: browser User-Agent, timeout, one retry on a network error, 429 or 5xx. fetch decodes gzip/br itself. */
async function fetchText(url, { timeoutMs, accept }) {
  let lastError;
  for (let attempt = 0; attempt < 2; attempt++) {
    if (attempt > 0) await sleep(2000);
    try {
      const response = await fetch(url, {
        headers: { "User-Agent": USER_AGENT, Accept: accept, "Accept-Language": "cs,en;q=0.8" },
        redirect: "follow",
        signal: AbortSignal.timeout(timeoutMs),
      });
      if (response.status === 429 || response.status >= 500) {
        lastError = new Error(`HTTP ${response.status}`);
        continue;
      }
      if (!response.ok) throw Object.assign(new Error(`HTTP ${response.status}`), { final: true });
      return { text: await response.text(), finalUrl: response.url };
    } catch (error) {
      if (error.final) throw error;
      lastError = error;
    }
  }
  throw lastError;
}

async function loadOverrides(options) {
  const text = options.fixturesDir
    ? fs.readFileSync(path.join(options.fixturesDir, "orders.json"), "utf8")
    : (await fetchText(options.overridesUrl, { timeoutMs: options.timeoutMs, accept: "application/json" })).text;
  const data = JSON.parse(text);
  const prices = data?.prices;
  if (!prices || typeof prices !== "object" || Array.isArray(prices)) throw new Error('no "prices" object in the answer');
  for (const [id, value] of Object.entries(prices)) {
    if (!isValidPriceCzk(value)) throw new Error(`override of ${id} is not a valid price: ${JSON.stringify(value)}`);
  }
  return prices;
}

async function loadCardPayments(options, products, overrides) {
  if (options.cardPayments !== "auto") return options.cardPayments;
  try {
    const xml = options.fixturesDir
      ? fs.readFileSync(path.join(options.fixturesDir, "google.xml"), "utf8")
      : (await fetchText(options.feedUrl, { timeoutMs: options.timeoutMs, accept: "application/xml,text/xml,*/*" })).text;
    const state = detectCardPayments(xml, products, overrides);
    if (state === "unknown") log("warning: the feed prices fit neither base nor card prices; card payments state unknown");
    return state;
  } catch (error) {
    log(`warning: cannot read the feed (${error.message}); card payments state unknown`);
    return "unknown";
  }
}

async function loadPage(options, { url, sku }) {
  if (!sku) return { status: "unreadable", reason: "no SKU at the end of the mapped URL" };
  try {
    if (options.fixturesDir) return parseNajadaPage(fs.readFileSync(path.join(options.fixturesDir, `${sku}.html`), "utf8"), sku);
    const { text, finalUrl } = await fetchText(url, { timeoutMs: options.timeoutMs, accept: "text/html,application/xhtml+xml" });
    if (!new URL(finalUrl).pathname.endsWith(`-${sku}`)) return { status: "unreadable", reason: `redirected to ${finalUrl}` };
    return parseNajadaPage(text, sku);
  } catch (error) {
    return { status: "unreadable", reason: `cannot fetch the page: ${error.message}` };
  }
}

const kc = (value) => (value == null ? "?" : `${String(value).replace(/\B(?=(\d{3})+(?!\d))/g, " ")} Kč`);

function describe(item) {
  const najada = item.najadaStock == null ? "Najáda: not read" : `Najáda ${item.najadaStock} ks online @ ${kc(item.najadaPriceCzk)}`;
  const ours =
    `ours ${item.availability} maxQty ${item.maxQty}, base ${kc(item.ourBasePriceCzk)}` +
    `${item.overridden ? " (admin override)" : ""} / card ${kc(item.ourVisiblePriceCzk)}` +
    (item.marginCzk == null ? "" : `, margin ${item.marginCzk >= 0 ? "+" : ""}${item.marginCzk}`);
  const lines = [`${item.action.toUpperCase().padEnd(20)}${item.id}`, `    ${najada} | ${ours}`];
  const changes = Object.entries(item.changes).map(([key, value]) => `${key} → ${key === "priceCzk" ? `${kc(value)} base (card ${kc(item.newVisiblePriceCzk)})` : value}`);
  if (changes.length > 0) lines.push(`    change: ${changes.join(", ")}`);
  if (item.suggestedAdminPrice) {
    const s = item.suggestedAdminPrice;
    lines.push(`    suggest: enter ${kc(s.visibleCzk)} in /admin → Cena (customer-visible price; stores base ${kc(s.storesBaseCzk)}); products.ts price is not changed`);
  }
  if (item.reason) lines.push(`    why: ${item.reason}`);
  if (item.error) lines.push(`    NOT CHECKED (${item.status}): ${item.error}`);
  for (const note of item.notes) lines.push(`    note: ${note}`);
  return lines.join("\n");
}

async function main() {
  const options = parseArgs(process.argv.slice(2));
  if (options.help) {
    console.log(HELP);
    return 0;
  }
  const out = options.json ? log : (message) => console.log(message);

  const source = fs.readFileSync(options.products, "utf8");
  const products = parseProductsSource(source);
  const mapping = JSON.parse(fs.readFileSync(options.mapping, "utf8"));
  for (const id of Object.keys(mapping)) {
    if (!products.some((p) => p.id === id)) log(`warning: mapping has ${id}, which is not in products.ts`);
  }

  let overrides;
  try {
    overrides = await loadOverrides(options);
  } catch (error) {
    throw new Error(`cannot read the admin price overrides (${error.message}); nothing checked or applied`);
  }
  const cardPayments = await loadCardPayments(options, products, overrides);

  const plan = planChecks(products, mapping);
  const items = [];
  for (const [index, entry] of plan.check.entries()) {
    if (index > 0 && !options.fixturesDir) await sleep(options.delayMs);
    log(`[${index + 1}/${plan.check.length}] ${entry.product.id}`);
    const page = await loadPage(options, entry);
    items.push({ ...decide(entry.product, page, overrides), sku: entry.sku, url: entry.url, najada: page });
  }
  for (const entry of plan.unmapped) items.push({ ...decide(entry.product, null, overrides), sku: null, url: null, najada: null });
  for (const item of items) {
    item.cardPayments = cardPayments;
    item.ourCustomerPriceCzk = cardPayments === "on" ? item.ourVisiblePriceCzk : cardPayments === "off" ? item.ourBasePriceCzk : null;
    if (item.changes.priceCzk !== undefined) item.newVisiblePriceCzk = visiblePriceCzk(item.changes.priceCzk);
  }

  const actionable = items.filter((item) => item.action !== "none");
  const unchecked = items.filter((item) => item.error);
  const edits = items.filter((item) => Object.keys(item.changes).length > 0).map((item) => ({ id: item.id, ...item.changes }));
  const allUnreadable = plan.check.length > 0 && items.every((item) => item.status !== "ok");

  let applied = false;
  if (options.apply && edits.length > 0 && !allUnreadable) {
    const next = applyEdits(source, edits);
    const temp = `${options.products}.najada-tmp`;
    fs.writeFileSync(temp, next);
    fs.renameSync(temp, options.products);
    applied = true;
  }

  if (options.json) {
    console.log(JSON.stringify(items, null, 2));
  }
  out(`Najáda check: ${plan.check.length} checked, ${plan.unmapped.length} unmapped, ${plan.skipped.length} skipped`);
  out(`Card payments on the live site: ${cardPayments}${options.cardPayments === "auto" ? " (from the feed)" : " (--card-payments)"}; admin overrides: ${Object.keys(overrides).length}`);
  out("Margins compare our BASE price (bank-transfer price, the least we receive) with Najáda's price.\n");
  for (const item of items) out(`${describe(item)}\n`);
  for (const entry of plan.skipped) out(`skipped: ${entry.product.id} (${entry.product.availability}; ${entry.reason})`);
  const count = (action) => items.filter((item) => item.action === action).length;
  out(
    `\nSummary: ${count("flip_out")} flip_out, ${count("restore")} restore, ${count("reprice")} reprice, ` +
      `${count("suggest_admin_price")} suggest_admin_price, ${count("none")} none; ${unchecked.length} not checked`,
  );
  if (unchecked.length > 0) out(`Not checked: ${unchecked.map((item) => item.id).join(", ")}`);
  if (applied) out(`Applied ${edits.length} product edit(s) to ${options.products}`);
  else if (options.apply) out("Nothing to apply.");
  else if (edits.length > 0) out("Read-only run: nothing was written. Use --apply to edit products.ts.");

  if (allUnreadable) {
    log("error: no Najáda page could be read");
    return 2;
  }
  return actionable.length > 0 ? 1 : 0;
}

try {
  process.exitCode = await main();
} catch (error) {
  log(`error: ${error.message}`);
  if (error instanceof UsageError) log(HELP);
  process.exitCode = 2;
}
