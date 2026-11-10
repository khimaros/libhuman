// seeded content for one session. the answers each chain needs are returned as Params, so tasks
// can check results and a new seed gives a session with new values.

import type { Rng } from "./dom.js";
import { type Mail, type Product, type Row, World } from "./world.js";

export const HOME = "/home/me";
const LOG_LINES = 240;
const SHEET_ROWS = 30;
const FILLER_PARAGRAPHS = 5;
const POLICY_PARAGRAPHS = 45;
const INVENTORY_ROWS = 90;
const CHANGELOG_ENTRIES = 160;
const ASSET_KINDS = ["Monitor", "Laptop", "Chair", "Desk", "Printer", "Projector", "Router", "Headset"];
const CARD_TITLES = [
  "Fix login timeout", "Crash on empty cart", "Wrong tax rounding", "Broken export link", "Slow search results", "Date picker offset",
  "Update setup guide", "Write API overview", "Add screenshots", "Review glossary", "Document the CLI", "Refresh the FAQ",
];
const INBOX_FOLDERS = ["Photos", "Reports", "Receipts"];
const INBOX_FILES = [
  ["trip-01.jpg", "Photos"], ["trip-02.jpg", "Photos"], ["party.jpg", "Photos"], ["sunset.jpg", "Photos"],
  ["q1-report.pdf", "Reports"], ["q2-report.pdf", "Reports"], ["q3-report.pdf", "Reports"], ["audit-report.pdf", "Reports"],
  ["receipt-hotel.pdf", "Receipts"], ["receipt-taxi.pdf", "Receipts"], ["receipt-lunch.pdf", "Receipts"], ["receipt-train.pdf", "Receipts"],
];

export const SERVICES = ["billing", "gateway", "auth", "search", "notifier"];
const CATEGORIES = ["Travel", "Meals", "Office", "Software"];
const FIRST_NAMES = ["Dana", "Lee", "Morgan", "Robin", "Alex", "Jordan", "Casey", "Riley", "Quinn", "Avery"];
const CITIES = ["Portland", "Tacoma", "Spokane", "Eugene", "Boise"];
const STREETS = ["Alder St", "Birch Ave", "Cedar Ct", "Dogwood Ln", "Elm Rd"];
const PAYEES = ["Northwind Supply", "Harbor Print Co", "Summit Cleaning", "Lakeside Catering", "Delta Freight"];

const CATALOG: [string, string, number][] = [
  ["Blue Gel Pens (12)", "Writing", 8.5], ["Black Gel Pens (12)", "Writing", 8.5], ["Fine Markers (8)", "Writing", 12],
  ["Stapler", "Desk", 14], ["Mini Stapler", "Desk", 7.25], ["Tape Dispenser", "Desk", 9], ["Desk Organizer", "Desk", 22],
  ["A4 Copy Paper", "Paper", 6.75], ["Legal Pads (6)", "Paper", 11], ["Sticky Notes (10)", "Paper", 5.5],
  ["Hanging Folders", "Filing", 16], ["Binder Clips", "Filing", 4.5], ["Label Maker", "Filing", 39],
  ["USB-C Hub", "Tech", 34], ["Wireless Charger", "Tech", 27], ["HDMI Cable", "Tech", 12.5],
  ["Portable Speaker", "Tech", 29], ["Wireless Mouse", "Tech", 25],
];

const TOPICS: [string, string, string][] = [
  ["kestrel-point-lighthouse", "Kestrel Point Lighthouse", "first lit"],
  ["ostrava-tram-network", "Ostrava Tram Network", "opened"],
  ["lake-wren-dam", "Lake Wren Dam", "completed"],
  ["salt-valley-observatory", "Salt Valley Observatory", "founded"],
];

const FILLER = [
  "Surveys from the period describe a site shaped by weather as much as by planning.",
  "Local records are incomplete, and later accounts often disagree on the details.",
  "Engineers revisited the design several times as materials and budgets changed.",
  "Residents came to treat it as a landmark long before it was formally recognized.",
  "A regional committee took over maintenance after years of informal care.",
  "Visitors today can follow a marked route with panels explaining each stage of the work.",
  "Annual reports show steady use, with brief dips during periods of repair.",
  "Historians have compared it with similar projects along the same stretch of coast.",
];

const PASSAGES = [
  "The ferry left an hour late because the morning fog would not lift. Most of the passengers stayed below with their coffee, but a few stood at the rail and watched the harbor disappear. By the time the sun broke through, the islands were already in sight, low and green against the water.",
  "Invoice #48213 (due 2026-03-14): 12 units @ $19.95 = $239.40; shipping $14.75; tax 8.25% = $19.75. Total: $274.90! Call (503) 555-0142, ext. 77, or email ap@northwind.example & quote ref: NW/2026/0091.",
  "def retry(call, attempts=3, delay=0.5):\n    for attempt in range(attempts):\n        try:\n            return call()\n        except TimeoutError as err:\n            if attempt == attempts - 1:\n                raise err\n            time.sleep(delay * 2 ** attempt)",
];

export interface Params {
  order: { requester: string; wanted: [string, number][]; address: string; soldOut: string; substitute: string };
  research: { article: string; fact: string; year: string; recipient: string };
  invoice: { payee: string; amount: string; rawRef: string; reference: string };
  triage: { archive: string[]; flag: string[]; reply: string[] };
  deploy: { errors: number; service: string };
  sheet: { total: string; added: string[]; fixItem: string; fixAmount: string };
  compare: { a: string; b: string; winner: string; minBattery: number };
  scroll: { assets: string[]; oldest: string };
  sort: { bugs: string[]; docs: string[]; files: [string, string][] };
}

function addDocs(world: World, rng: Rng): Params["scroll"] {
  world.policy = Array.from({ length: POLICY_PARAGRAPHS }, () => rng.shuffle(FILLER).slice(0, 5).join(" "));
  world.assets = Array.from({ length: INVENTORY_ROWS }, (_, i) => `Asset ${1000 + i} ${rng.pick(ASSET_KINDS)}`);
  const newest = rng.int(40, 60);
  world.changelog = Array.from({ length: CHANGELOG_ENTRIES }, (_, i) => `v${newest - Math.floor(i / 10)}.${9 - (i % 10)}.${rng.int(0, 9)}`);
  const count = rng.int(4, 6);
  const assets = rng.shuffle(world.assets).slice(0, count);
  return { assets, oldest: world.changelog[world.changelog.length - 1] };
}

function addBoard(world: World, rng: Rng): Pick<Params["sort"], "bugs" | "docs"> {
  const titles = rng.shuffle(CARD_TITLES);
  world.cards = titles.map((title, index) => ({ id: `c${index}`, title, label: index % 2 ? "docs" : "bug" }));
  world.cards = rng.shuffle(world.cards);
  for (const card of world.cards) world.board.set(card.id, "Todo");
  const ids = (label: string) => world.cards.filter((card) => card.label === label).map((card) => card.id);
  return { bugs: ids("bug"), docs: ids("docs") };
}

function addInbox(world: World, rng: Rng): [string, string][] {
  const inbox = `${HOME}/Inbox`;
  world.files.set(inbox, null);
  for (const folder of INBOX_FOLDERS) world.files.set(`${inbox}/${folder}`, null);
  const files = INBOX_FILES.map(([name, folder]): [string, string] => [name, folder]);
  for (const [name] of files) world.files.set(`${inbox}/${name}`, `contents of ${name}\n`);
  return rng.shuffle(files);
}

function makeProducts(rng: Rng): Product[] {
  const products = CATALOG.map(([name, category, price], index): Product => ({
    id: `p${index}`, name, category, price, stock: rng.int(4, 40),
    specs: { Weight: `${rng.int(50, 900)} g`, Warranty: `${rng.int(1, 3)} years` },
  }));
  return products;
}

function addArticles(world: World, rng: Rng): { title: string; verb: string; year: string } {
  const years = TOPICS.map(() => String(rng.int(1871, 1964)));
  world.articles = TOPICS.map(([slug, title, verb], index) => {
    const filler = () => Array.from({ length: FILLER_PARAGRAPHS }, () => rng.shuffle(FILLER).slice(0, 4).join(" "));
    return {
      slug, title, summary: `${title} is a regional landmark with a long and well documented past.`,
      sections: [
        { heading: "Overview", paragraphs: filler() },
        { heading: "Construction", paragraphs: filler() },
        { heading: "History", paragraphs: [...filler().slice(0, 3), `It was ${verb} in ${years[index]}, after several delays.`, ...filler().slice(0, 2)] },
        { heading: "Legacy", paragraphs: filler() },
      ],
    };
  });
  const chosen = rng.int(0, TOPICS.length - 1);
  return { title: TOPICS[chosen][1], verb: TOPICS[chosen][2], year: years[chosen] };
}

function inbox(id: string, from: string, subject: string, body: string): Mail {
  return { id, from, to: "me@work.example", subject, body, folder: "inbox", read: false, flagged: false, replied: false };
}

function addFiles(world: World, rng: Rng): Params["deploy"] {
  for (const dir of ["/home", HOME, `${HOME}/Documents`, `${HOME}/Downloads`, `${HOME}/Pictures`, `${HOME}/projects`, `${HOME}/projects/api`, `${HOME}/projects/api/logs`, `${HOME}/projects/calc`]) {
    world.files.set(dir, null);
  }
  const lines: string[] = [];
  const counts = new Map<string, number>();
  const favorite = rng.pick(SERVICES);
  for (let i = 0; i < LOG_LINES; i++) {
    const failing = rng.next() < 0.2;
    const service = failing && rng.next() < 0.6 ? favorite : rng.pick(SERVICES);
    const stamp = `12:${String(Math.floor(i / 60)).padStart(2, "0")}:${String(i % 60).padStart(2, "0")}`;
    if (failing) counts.set(service, (counts.get(service) ?? 0) + 1);
    lines.push(`${stamp} ${failing ? "ERROR" : "INFO"} ${service}: ${failing ? "request failed" : "request ok"}`);
  }
  world.files.set(`${HOME}/projects/api/logs/app.log`, `${lines.join("\n")}\n`);
  world.files.set(`${HOME}/ledger.txt`, "date,payee,receipt\n");
  for (const name of ["beach.jpg", "family.jpg", "garden.jpg", "report_final(2).pdf", "cache1.tmp", "cache2.tmp", "notes-old.txt"]) {
    world.files.set(`${HOME}/Downloads/${name}`, `contents of ${name}\n`);
  }
  world.files.set(`${HOME}/projects/calc/stats.py`, BUGGY_STATS);
  const service = [...counts].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))[0][0];
  return { errors: [...counts.values()].reduce((a, b) => a + b, 0), service };
}

const BUGGY_STATS = `def mean(values):
    return sum(values) / len(values) + 1


def over_limit(values, limit):
    return [value for value in values if value > limit]
`;

function addOrder(world: World, rng: Rng): Params["order"] {
  const requester = rng.pick(FIRST_NAMES);
  const soldOut = world.products[3];
  const substitute = world.products[4];
  soldOut.stock = 0;
  const other = world.products[rng.int(5, 11)];
  const count = rng.int(2, 5);
  const wanted: [string, number][] = [[substitute.id, 2], [other.id, count]];
  const address = `${rng.int(100, 9899)} ${rng.pick(STREETS)}, ${rng.pick(CITIES)}, ${rng.int(97000, 97999)}`;
  world.mail.push(inbox("order", `${requester} <${requester.toLowerCase()}@work.example>`, "Supplies for the new desks",
    `Hi,\n\nCould you order these for me?\n\n  2 x ${soldOut.name}\n  ${count} x ${other.name}\n\nIf the ${soldOut.name} is sold out, the ${substitute.name} is fine instead.\n\nShip to: ${address}\n\nPlease reply with the order code.\n\nThanks,\n${requester}`));
  return { requester: `${requester.toLowerCase()}@work.example`, wanted, address, soldOut: soldOut.id, substitute: substitute.id };
}

function addInvoice(world: World, rng: Rng): Params["invoice"] {
  world.payees = PAYEES;
  const payee = rng.pick(PAYEES);
  const amount = `${rng.int(120, 980)}.${rng.int(10, 99)}`;
  const number = rng.int(20000, 29999);
  world.mail.push(inbox("invoice", "Accounts <accounts@work.example>", `Invoice from ${payee}`,
    `Please pay this today.\n\nPayee: ${payee}\nAmount: $${amount}\nReference: inv ${number}\n\nSave the receipt number in a note called receipt.txt and add it to ~/ledger.txt when done.`));
  return { payee, amount, rawRef: `inv ${number}`, reference: `INV${number}` };
}

function addTriage(world: World, rng: Rng): Params["triage"] {
  const archive = Array.from({ length: 6 }, (_, i) => `news${i}`);
  const flag = Array.from({ length: 6 }, (_, i) => `bill${i}`);
  const reply = Array.from({ length: 3 }, (_, i) => `ask${i}`);
  const mails = [
    ...archive.map((id, i) => inbox(id, "Newsletter <news@digest.example>", `Weekly digest #${100 + i + rng.int(0, 50)}`, "This week in the industry: a roundup of the stories you may have missed.")),
    ...flag.map((id, i) => inbox(id, "Billing <billing@vendor.example>", `Statement ${rng.int(1000, 9999)}-${i}`, "Your statement is ready for review.")),
    ...reply.map((id, i) => inbox(id, `${FIRST_NAMES[i]} <${FIRST_NAMES[i].toLowerCase()}@work.example>`, "Quick question", ["Are you free on Thursday?", "Can you review my draft?", "Did the client call back?"][i])),
  ];
  world.mail.push(...rng.shuffle(mails));
  return { archive, flag, reply };
}

function addSheet(world: World, rng: Rng): Params["sheet"] {
  const items = ["Taxi", "Lunch", "Printer ink", "Hotel", "Train", "Dinner", "Licenses", "Parking", "Coffee", "Stamps"];
  const money = () => `${rng.int(5, 240)}.${rng.int(10, 99)}`;
  const row = (index: number, item: string, amount: string): Row => [`2026-10-${String(1 + (index % 28)).padStart(2, "0")}`, rng.pick(CATEGORIES), item, amount];
  world.sheet = Array.from({ length: SHEET_ROWS }, (_, i) => row(i, `${rng.pick(items)} ${i + 1}`, money()));
  const fixIndex = rng.int(4, SHEET_ROWS - 4);
  const fixItem = world.sheet[fixIndex][2];
  const fixAmount = money();
  const fresh = Array.from({ length: 5 }, (_, i) => row(SHEET_ROWS + i, `${rng.pick(items)} extra ${i + 1}`, money()));
  const final = [...world.sheet.map((r, i) => (i === fixIndex ? fixAmount : r[3])), ...fresh.map((r) => r[3])];
  const total = final.reduce((sum, value) => sum + Number(value), 0).toFixed(2);
  world.mail.push(inbox("sheet", "Finance <finance@work.example>", "October expenses",
    `Please update the October expenses sheet.\n\nAdd these rows:\n${fresh.map((r) => `  ${r.join(", ")}`).join("\n")}\n\nThe total should come to $${total}. One existing row is wrong: ${fixItem} should be ${fixAmount}.\n\nSort by category, then put the total in the summary cell.`));
  return { total, added: fresh.map((r) => r[2]), fixItem, fixAmount };
}

function addCompare(world: World, rng: Rng): Params["compare"] {
  const [a, b] = world.products.slice(16, 18);
  const batteries = rng.shuffle([28, 36, 44]);
  a.specs.Battery = `${batteries[0]} hours`;
  b.specs.Battery = `${batteries[1]} hours`;
  [a.price, b.price] = batteries[0] > batteries[1] ? [31, 24] : [24, 31];
  const minBattery = Math.min(batteries[0], batteries[1]);
  return { a: a.name, b: b.name, winner: a.price < b.price ? a.name : b.name, minBattery };
}

export function makeWorld(rng: Rng): { world: World; params: Params } {
  const world = new World();
  world.products = makeProducts(rng);
  world.passages = PASSAGES;
  const deploy = addFiles(world, rng);
  const article = addArticles(world, rng);
  const recipient = `${rng.pick(FIRST_NAMES).toLowerCase()}@work.example`;
  const params: Params = {
    order: addOrder(world, rng),
    research: { article: article.title, fact: article.verb, year: article.year, recipient },
    invoice: addInvoice(world, rng),
    triage: addTriage(world, rng),
    deploy,
    sheet: addSheet(world, rng),
    compare: addCompare(world, rng),
    scroll: addDocs(world, rng),
    sort: { ...addBoard(world, rng), files: addInbox(world, rng) },
  };
  world.mail = rng.shuffle(world.mail);
  return { world, params };
}
