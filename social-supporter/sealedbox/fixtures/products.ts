// Test fixture: trimmed copy of sealedbox src/data/products.ts (14 of the 27 products, taken 2026-12-30).
// Read as text by najada-check.test.mjs; never imported or compiled.
import type { Localized } from "@/i18n/config";

/**
 * Josef's real Magic: The Gathering catalog. Prices are whole Czech crowns.
 * Product `id` is the English URL slug used at `/products/<id>`.
 */

export type Availability = "in_stock" | "supplier" | "out_of_stock";

export type Category = "collector-boxes" | "play-boxes" | "play-boosters" | "bundles-decks" | "accessories";

export type GpsrProfile = "wizards" | "dragon-shield" | "ultimate-guard";

export type Product = {
  id: string;
  name: Localized;
  shortName: Localized;
  priceCzk: number;
  category: Category;
  availability: Availability;
  stockQty: number;
  language: Localized | null;
  edition: string;
  setCode: string;
  releaseDate: string | null;
  contents: Localized;
  specs: Localized<string[]>;
  blurb: Localized;
  image: string;
  featured?: boolean;
  maxQty: number;
  gpsr: GpsrProfile;
};

export const categoryIds: Category[] = [
  "collector-boxes",
  "play-boxes",
  "play-boosters",
  "bundles-decks",
  "accessories",
];

export const catalogVersion = "2026-12-25-real-27";

const english: Localized = { cs: "Angličtina", en: "English" };

function product(input: {
  id: string;
  name: Localized;
  shortName: Localized;
  priceCzk: number;
  category: Category;
  availability: Availability;
  stockQty: number;
  edition: string;
  setCode: string;
  releaseDate: string | null;
  contents: Localized;
  blurb: Localized;
  featured?: boolean;
  maxQty: number;
}): Product {
  return {
    ...input,
    language: english,
    image: `/images/products/${input.id}.webp`,
    specs: {
      cs: [input.contents.cs, input.edition, "Anglická verze"],
      en: [input.contents.en, input.edition, "English edition"],
    },
    gpsr: "wizards",
  };
}

function accessory(input: {
  id: string;
  name: Localized;
  shortName: Localized;
  priceCzk: number;
  edition: string;
  contents: Localized;
  specs: Localized<string[]>;
  blurb: Localized;
  gpsr: GpsrProfile;
  maxQty: number;
  availability?: Availability;
}): Product {
  return {
    ...input,
    category: "accessories",
    availability: input.availability ?? "supplier",
    stockQty: 0,
    language: null,
    setCode: "",
    releaseDate: null,
    contents: input.contents,
    image: `/images/products/${input.id}.webp`,
  };
}

export const products: Product[] = [
  product({
    id: "reality-fracture-collector-booster-box",
    name: {
      cs: "Magic: The Gathering – Reality Fracture Collector Booster Box",
      en: "Magic: The Gathering – Reality Fracture Collector Booster Box",
    },
    shortName: { cs: "Reality Fracture Collector Booster Box", en: "Reality Fracture Collector Booster Box" },
    priceCzk: 8864,
    category: "collector-boxes",
    availability: "in_stock",
    stockQty: 4,
    edition: "Reality Fracture",
    setCode: "FRA",
    releaseDate: "2026-10-02",
    contents: {
      cs: "12 Collector Boosterů (po 15 kartách + 1 art card nebo tradiční foilový oboustranný token)",
      en: "12 Collector Boosters (15 cards each + 1 art card or traditional foil double-sided token)",
    },
    blurb: {
      cs: "Displej 12 Collector Boosterů Reality Fracture (po 15 kartách + 1 art card nebo tradiční foilový oboustranný token). Prémiové balíčky s foilovými kartami, extended-art kartami a šancí na ultra-rare Headliner kartu Bloodline Recollector (serialized /500).",
      en: "Box of 12 Reality Fracture Collector Boosters (15 cards each + 1 art card or traditional foil double-sided token). Premium packs with foils, extended-art cards and a chance at the ultra-rare serialized Headliner Bloodline Recollector (/500).",
    },
    featured: true,
    maxQty: 4,
  }),
  product({
    id: "the-hobbit-play-booster",
    name: {
      cs: "Magic: The Gathering – The Hobbit Play Booster",
      en: "Magic: The Gathering – The Hobbit Play Booster",
    },
    shortName: { cs: "The Hobbit Play Booster", en: "The Hobbit Play Booster" },
    priceCzk: 146,
    category: "play-boosters",
    availability: "in_stock",
    stockQty: 30,
    edition: "The Hobbit",
    setCode: "HOB",
    releaseDate: "2026-08-14",
    contents: {
      cs: "1 Play Booster, 14 karet (včetně alespoň 1 Traditional Foil a 1–3 karet Rare nebo vyšší)",
      en: "1 Play Booster, 14 cards (incl. at least 1 Traditional Foil and 1–3 Rare or better)",
    },
    blurb: {
      cs: "Jeden Play Booster The Hobbit se 14 kartami, včetně alespoň 1 Traditional Foil karty a 1–3 karet vzácnosti Rare nebo vyšší. Návrat do Středozemě s Bilbem, Gandalfem a drakem Šmakem.",
      en: "One The Hobbit Play Booster with 14 cards, including at least 1 Traditional Foil card and 1–3 Rare or better cards. Return to Middle-earth with Bilbo, Gandalf and Smaug.",
    },
    featured: true,
    maxQty: 30,
  }),
  product({
    id: "reality-fracture-play-booster-box",
    name: {
      cs: "Magic: The Gathering – Reality Fracture Play Booster Box",
      en: "Magic: The Gathering – Reality Fracture Play Booster Box",
    },
    shortName: { cs: "Reality Fracture Play Booster Box", en: "Reality Fracture Play Booster Box" },
    priceCzk: 3799,
    category: "play-boxes",
    availability: "supplier",
    stockQty: 0,
    edition: "Reality Fracture",
    setCode: "FRA",
    releaseDate: null,
    contents: {
      cs: "30 Play Boosterů (po 14 kartách + 1 punch-out counter nebo oboustranný token)",
      en: "30 Play Boosters (14 cards each + 1 punch-out counter or double-sided token)",
    },
    blurb: {
      cs: "Displej 30 Play Boosterů Reality Fracture (po 14 kartách + 1 punch-out counter nebo oboustranný token). Každý booster obsahuje legendární karty a jejich alternativní Echoverze.",
      en: "Box of 30 Reality Fracture Play Boosters (14 cards each + 1 punch-out counter or double-sided token). Each booster contains legendary cards and their alternate Echoverse versions.",
    },
    maxQty: 4,
  }),
  product({
    id: "the-hobbit-bundle",
    name: {
      cs: "Magic: The Gathering – The Hobbit Bundle",
      en: "Magic: The Gathering – The Hobbit Bundle",
    },
    shortName: { cs: "The Hobbit Bundle", en: "The Hobbit Bundle" },
    priceCzk: 1889,
    category: "bundles-decks",
    availability: "out_of_stock",
    stockQty: 0,
    edition: "The Hobbit",
    setCode: "HOB",
    releaseDate: null,
    contents: {
      cs: "9 Play Boosterů, 1 tradiční foilová promo karta s alternativním artem, 34 zemí (včetně 4 sezónních foilových zemí), krabička, počítadlo životů, 2 referenční karty",
      en: "9 Play Boosters, 1 traditional foil alt-art promo, 34 lands (incl. 4 seasonal foil lands), storage box, spindown, 2 reference cards",
    },
    blurb: {
      cs: "Bundle The Hobbit: 9 Play Boosterů, foilová promo karta, 34 zemí včetně full-art, krabička a počítadlo životů.",
      en: "The Hobbit Bundle: 9 Play Boosters, a foil promo, 34 lands including seasonal foil lands, storage box and spindown.",
    },
    maxQty: 0,
  }),
  product({
    id: "star-trek-play-booster-box",
    name: {
      cs: "Magic: The Gathering – Star Trek Play Booster Box",
      en: "Magic: The Gathering – Star Trek Play Booster Box",
    },
    shortName: { cs: "Star Trek Play Booster Box", en: "Star Trek Play Booster Box" },
    priceCzk: 3399,
    category: "play-boxes",
    availability: "supplier",
    stockQty: 0,
    edition: "Star Trek",
    setCode: "TRK",
    releaseDate: "2026-11-13",
    contents: {
      cs: "30 Play Boosterů, po 14 kartách",
      en: "30 Play Boosters, 14 cards each",
    },
    blurb: {
      cs: "Displej 30 Play Boosterů Star Trek, nejnovější Universes Beyond edice (vyšla 13. 11. 2026).",
      en: "Box of 30 Star Trek Play Boosters, the newest Universes Beyond set (released 13 Nov 2026).",
    },
    maxQty: 4,
  }),
  product({
    id: "lorwyn-eclipsed-play-booster-box",
    name: {
      cs: "Magic: The Gathering – Lorwyn Eclipsed Play Booster Box",
      en: "Magic: The Gathering – Lorwyn Eclipsed Play Booster Box",
    },
    shortName: { cs: "Lorwyn Eclipsed Play Booster Box", en: "Lorwyn Eclipsed Play Booster Box" },
    priceCzk: 3099,
    category: "play-boxes",
    availability: "supplier",
    stockQty: 0,
    edition: "Lorwyn Eclipsed",
    setCode: "ECL",
    releaseDate: "2026-01-23",
    contents: {
      cs: "30 Play Boosterů, po 14 kartách",
      en: "30 Play Boosters, 14 cards each",
    },
    blurb: {
      cs: "Displej 30 Play Boosterů Lorwyn Eclipsed (po 14 kartách). Návrat do Lorwynu rozštěpeného na dvě poloviny.",
      en: "Box of 30 Lorwyn Eclipsed Play Boosters (14 cards each). Lorwyn returns, split in two.",
    },
    maxQty: 2,
  }),
  product({
    id: "avatar-the-last-airbender-collector-booster-box",
    name: {
      cs: "Magic: The Gathering – Avatar: The Last Airbender Collector Booster Box",
      en: "Magic: The Gathering – Avatar: The Last Airbender Collector Booster Box",
    },
    shortName: { cs: "Avatar Collector Booster Box", en: "Avatar Collector Booster Box" },
    priceCzk: 10999,
    category: "collector-boxes",
    availability: "out_of_stock",
    stockQty: 0,
    edition: "Avatar: The Last Airbender",
    setCode: "TLA",
    releaseDate: "2025-11-21",
    contents: {
      cs: "12 Collector Boosterů, po 15 kartách",
      en: "12 Collector Boosters, 15 cards each",
    },
    blurb: {
      cs: "Displej 12 Collector Boosterů Avatar: The Last Airbender (po 15 kartách).",
      en: "Box of 12 Avatar: The Last Airbender Collector Boosters (15 cards each).",
    },
    maxQty: 0,
  }),
  accessory({
    id: "dragon-shield-matte-black-100",
    name: {
      cs: "Dragon Shield Matte Sleeves – Black (100 ks)",
      en: "Dragon Shield Matte Sleeves – Black (100 pcs)",
    },
    shortName: { cs: "Dragon Shield Matte Black (100 ks)", en: "Dragon Shield Matte Black (100)" },
    priceCzk: 239,
    edition: "Dragon Shield",
    contents: {
      cs: "100 obalů standardní velikosti 63 × 88 mm, matný černý rub",
      en: "100 standard-size sleeves, 63 × 88 mm, matte black backs",
    },
    specs: {
      cs: ["100 obalů", "Standardní velikost 63 × 88 mm", "Matný černý rub, čiré čelo", "Tloušťka 120 μm"],
      en: ["100 sleeves", "Standard size 63 × 88 mm", "Matte black back, clear front", "120 μm thickness"],
    },
    blurb: {
      cs: "Klasické matné obaly Dragon Shield v černé barvě. 100 kusů standardní velikosti pro Magic: The Gathering a další TCG.",
      en: "Classic Dragon Shield matte sleeves in black. 100 standard-size sleeves for Magic: The Gathering and other TCGs.",
    },
    gpsr: "dragon-shield",
    maxQty: 10,
  }),
  accessory({
    id: "dragon-shield-matte-dual-snow-100",
    name: {
      cs: "Dragon Shield Matte Dual Sleeves – Snow (100 ks)",
      en: "Dragon Shield Matte Dual Sleeves – Snow (100 pcs)",
    },
    shortName: { cs: "Dragon Shield Matte Dual Snow (100 ks)", en: "Dragon Shield Matte Dual Snow (100)" },
    priceCzk: 269,
    edition: "Dragon Shield",
    contents: {
      cs: "100 obalů standardní velikosti 63 × 88 mm, matný bílý rub a černý vnitřek",
      en: "100 standard-size sleeves, 63 × 88 mm, matte white backs with a black interior",
    },
    specs: {
      cs: ["100 obalů", "Standardní velikost 63 × 88 mm", "Matte Dual: bílý rub, černý vnitřek", "Tloušťka 120 μm"],
      en: ["100 sleeves", "Standard size 63 × 88 mm", "Matte Dual: white back, black interior", "120 μm thickness"],
    },
    blurb: {
      cs: "Obaly Dragon Shield Matte Dual Snow: čiré čelo, matný bílý rub a plně neprůhledný černý vnitřek. 100 kusů.",
      en: "Dragon Shield Matte Dual Snow sleeves: clear front, matte white back and a fully opaque black interior. 100 sleeves.",
    },
    gpsr: "dragon-shield",
    maxQty: 10,
  }),
  accessory({
    id: "dragon-shield-non-glare-black-100",
    name: {
      cs: "Dragon Shield Non-Glare Matte Sleeves – Black (100 ks)",
      en: "Dragon Shield Non-Glare Matte Sleeves – Black (100 pcs)",
    },
    shortName: { cs: "Dragon Shield Non-Glare Black (100 ks)", en: "Dragon Shield Non-Glare Black (100)" },
    priceCzk: 269,
    edition: "Dragon Shield",
    contents: {
      cs: "100 obalů standardní velikosti 63 × 88 mm, matný černý rub a nereflexní čelo",
      en: "100 standard-size sleeves, 63 × 88 mm, matte black backs and a non-glare front",
    },
    specs: {
      cs: ["100 obalů", "Standardní velikost 63 × 88 mm", "Non-Glare čelo, matný černý rub", "Tloušťka 120 μm"],
      en: ["100 sleeves", "Standard size 63 × 88 mm", "Non-glare front, matte black back", "120 μm thickness"],
    },
    blurb: {
      cs: "Obaly Dragon Shield Non-Glare Matte Black omezují odlesky na kartách. 100 kusů standardní velikosti.",
      en: "Dragon Shield Non-Glare Matte Black sleeves reduce glare on the cards. 100 standard-size sleeves.",
    },
    gpsr: "dragon-shield",
    maxQty: 10,
  }),
  accessory({
    id: "ultimate-guard-sidewinder-100-reality-fracture-chandra",
    name: {
      cs: "Ultimate Guard Sidewinder 100+ Xenoskin – Reality Fracture: Chandra, Torch of Defiance",
      en: "Ultimate Guard Sidewinder 100+ Xenoskin – Reality Fracture: Chandra, Torch of Defiance",
    },
    shortName: {
      cs: "Sidewinder 100+ Reality Fracture: Chandra, Torch of Defiance",
      en: "Sidewinder 100+ Reality Fracture: Chandra, Torch of Defiance",
    },
    priceCzk: 559,
    edition: "Ultimate Guard",
    contents: {
      cs: "Krabička na 100+ dvakrát obalených karet, motiv Chandra, Torch of Defiance z Reality Fracture",
      en: "Deck box for 100+ double-sleeved cards, Reality Fracture Chandra, Torch of Defiance artwork",
    },
    specs: {
      cs: [
        "Kapacita 100+ dvakrát obalených karet",
        "Materiál Xenoskin",
        "Magnetické zavírání",
        "Oficiální motiv Reality Fracture: Chandra, Torch of Defiance",
      ],
      en: [
        "Holds 100+ double-sleeved cards",
        "Xenoskin material",
        "Magnetic closure",
        "Official Reality Fracture Chandra, Torch of Defiance artwork",
      ],
    },
    blurb: {
      cs: "Boční krabička Ultimate Guard Sidewinder 100+ s oficiálním motivem Chandry, Torch of Defiance z edice Reality Fracture.",
      en: "Ultimate Guard Sidewinder 100+ deck box with official Chandra, Torch of Defiance artwork from Reality Fracture.",
    },
    gpsr: "ultimate-guard",
    maxQty: 6,
  }),
  accessory({
    id: "ultimate-guard-flip-n-tray-133-grey",
    name: {
      cs: "Ultimate Guard Flip'n'Tray 133+ Xenoskin (Grey)",
      en: "Ultimate Guard Flip'n'Tray 133+ Xenoskin (Grey)",
    },
    shortName: { cs: "Flip'n'Tray 133+ Grey", en: "Flip'n'Tray 133+ Grey" },
    priceCzk: 699,
    edition: "Ultimate Guard",
    contents: {
      cs: "Krabička se dvěma přihrádkami: 133+ dvakrát obalených karet a přihrádka na kostky",
      en: "Two-tray deck box: 133+ double-sleeved cards plus a dice and accessory tray",
    },
    specs: {
      cs: ["Kapacita 133+ dvakrát obalených karet", "Samostatná přihrádka na kostky", "Materiál Xenoskin", "Šedá"],
      en: ["Holds 133+ double-sleeved cards", "Separate dice tray", "Xenoskin material", "Grey"],
    },
    blurb: {
      cs: "Šedá krabička Ultimate Guard Flip'n'Tray 133+ se dvěma přihrádkami, vhodná i na Commander.",
      en: "Grey Ultimate Guard Flip'n'Tray 133+ with two trays, suitable for Commander decks.",
    },
    gpsr: "ultimate-guard",
    maxQty: 4,
  }),
  accessory({
    id: "ultimate-guard-zipfolio-12-pocket-blue",
    name: {
      cs: "Ultimate Guard Zipfolio 12-Pocket XenoSkin (Dark Blue)",
      en: "Ultimate Guard Zipfolio 12-Pocket XenoSkin (Dark Blue)",
    },
    shortName: { cs: "Zipfolio 12-Pocket Dark Blue", en: "Zipfolio 12-Pocket Dark Blue" },
    priceCzk: 799,
    edition: "Ultimate Guard",
    contents: {
      cs: "Album se zipem, 20 oboustranných stran (12 kapes na každé straně = 480 karet)",
      en: "Zippered album, 20 double-sided pages (12 pockets per side = 480 cards)",
    },
    specs: {
      cs: ["20 oboustranných stran", "12 kapes na každé straně, až 480 karet", "Materiál XenoSkin", "Tmavě modrá"],
      en: ["20 double-sided pages", "12 pockets per side, up to 480 cards", "XenoSkin material", "Dark blue"],
    },
    blurb: {
      cs: "Tmavě modré album Ultimate Guard Zipfolio s 20 oboustrannými stranami (12 kapes na každé straně = 480 karet) a zapínáním na zip.",
      en: "Dark blue Ultimate Guard Zipfolio album with 20 double-sided pages (12 pockets per side = 480 cards) and a zipper closure.",
    },
    gpsr: "ultimate-guard",
    // Supplier item temporarily out of stock: low Najáda stock (<= 3 ks). Najáda sync restores "supplier" at >= 4 ks.
    availability: "out_of_stock",
    maxQty: 0,
  }),
  accessory({
    id: "ultimate-guard-boulder-100-simic",
    name: {
      cs: "Ultimate Guard Guild Summit – Simic Boulder Deck Case 100+",
      en: "Ultimate Guard Guild Summit – Simic Boulder Deck Case 100+",
    },
    shortName: { cs: "Boulder 100+ Guild Summit Simic", en: "Boulder 100+ Guild Summit Simic" },
    priceCzk: 379,
    edition: "Ultimate Guard",
    contents: {
      cs: "Pevná krabička Boulder na 100+ dvakrát obalených karet, motiv Simic",
      en: "Rigid Boulder deck case for 100+ double-sleeved cards, Simic artwork",
    },
    specs: {
      cs: ["Kapacita 100+ dvakrát obalených karet", "Pevné pouzdro Boulder", "Motiv Guild Summit: Simic", "Měkčený povrch"],
      en: ["Holds 100+ double-sleeved cards", "Rigid Boulder case", "Guild Summit Simic artwork", "Soft-touch finish"],
    },
    blurb: {
      cs: "Krabička Ultimate Guard Boulder 100+ z řady Guild Summit v barvách gildy Simic.",
      en: "Ultimate Guard Boulder 100+ from the Guild Summit series in Simic colours.",
    },
    gpsr: "ultimate-guard",
    // Supplier item temporarily out of stock: low Najáda stock (<= 3 ks). Najáda sync restores "supplier" at >= 4 ks.
    availability: "out_of_stock",
    maxQty: 0,
  }),
];

export const productById = Object.assign(
  Object.create(null) as Record<string, Product>,
  Object.fromEntries(products.map((product) => [product.id, product])),
);

const productMap = new Map(products.map((product) => [product.id, product]));

export function getProduct(id: string): Product | undefined {
  return productMap.get(id);
}

function ownStock(stock: Record<string, number>, productId: string): number | undefined {
  return Object.hasOwn(stock, productId) ? stock[productId] : undefined;
}

/** Not sold out in the catalog, or stocked by the admin (see `liveAvailability`). */
export function isPurchasable(product: Product, stock: Record<string, number> = {}): boolean {
  return product.availability !== "out_of_stock" || (ownStock(stock, product.id) ?? 0) > 0;
}

export function isAccessory(product: Product): boolean {
  return product.category === "accessories";
}

export function isPlayBoosterBox(product: Product): boolean {
  return product.category === "play-boxes";
}

export const trackedStock = Object.fromEntries(
  products.filter((product) => product.availability === "in_stock").map((product) => [product.id, product.stockQty]),
) as Record<string, number>;

/** Highest quantity the admin can set for one product. */
export const MAX_STOCK_QTY = 9999;

/**
 * `stock` is the live stock map from the server (`getStock`): the quantity of every
 * catalog in-stock product, plus every other product the admin has stocked above zero.
 *
 * A positive entry makes any product in stock, whatever the catalog says. Without one,
 * a catalog in-stock product is sold out and the others keep their catalog availability.
 */
export function liveStockQty(product: Product, stock: Record<string, number> = {}): number {
  const entry = ownStock(stock, product.id);
  if (product.availability !== "in_stock") return Math.max(0, entry ?? 0);
  return entry ?? product.stockQty;
}

export function liveAvailability(product: Product, stock: Record<string, number> = {}): Availability {
  if (liveStockQty(product, stock) > 0) return "in_stock";
  return product.availability === "in_stock" ? "out_of_stock" : product.availability;
}

export function purchaseLimit(product: Product, stock: Record<string, number> = {}): number {
  const availability = liveAvailability(product, stock);
  if (availability === "out_of_stock") return 0;
  if (availability === "in_stock") return liveStockQty(product, stock);
  return product.maxQty;
}
