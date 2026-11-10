// the simulated websites. each renders a page for a url from the shared world.

import { h, ICONS, middleClick } from "./dom.js";
import { pointerDrag } from "./drag.js";
import { log } from "./log.js";
import type { Mail, Product, World } from "./world.js";

const MIN_TYPED_SHARE = 0.9;
const RECEIPT_BASE = 700000;
const ORDER_BASE = 4100;
const BOARD_COLUMNS = ["Todo", "Doing", "Done"];

export interface SiteContext {
  world: World;
  navigate(url: string): void;
  openTab(url: string): void;
  reload(): void;
}

type Page = (route: URL, ctx: SiteContext) => HTMLElement;

function link(ctx: SiteContext, url: string, ...children: (Node | string)[]): HTMLElement {
  const click = (event: Event) => {
    const { ctrlKey, metaKey } = event as MouseEvent;
    event.preventDefault();
    if (ctrlKey || metaKey) ctx.openTab(url);
    else ctx.navigate(url);
  };
  return h("a", { href: "#", target: `link:${url}`, onclick: click, ...middleClick(() => ctx.openTab(url)) }, ...children);
}

function field(label: string, input: HTMLElement): HTMLElement {
  return h("label", { class: "field" }, h("span", {}, label), input);
}

function chooser(name: string, options: string[]): HTMLSelectElement {
  return h("select", { target: name, "aria-label": name }, h("option", { value: "" }, "Choose"), options.map((o) => h("option", { value: o }, o)));
}

const searchSite: Page = (route, ctx) => {
  const query = route.searchParams.get("q") ?? "";
  const box = h("input", { target: "search:query", placeholder: "Search", value: query, onkeydown: (e: Event) => { if ((e as KeyboardEvent).key === "Enter") ctx.navigate(`search.example/?q=${encodeURIComponent(box.value)}`); } });
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  const hits = ctx.world.articles.filter((a) => words.some((w) => a.title.toLowerCase().includes(w) || a.summary.toLowerCase().includes(w)));
  const results = hits.map((a) => h("article", { class: "result" }, link(ctx, `wiki.example/${a.slug}`, a.title), h("cite", {}, `wiki.example/${a.slug}`), h("p", {}, a.summary)));
  const empty = query && results.length === 0 ? h("p", {}, "no results") : null;
  return h("div", { class: "site search" }, h("h1", {}, "Search"), box, h("button", { target: "search:go", onclick: () => ctx.navigate(`search.example/?q=${encodeURIComponent(box.value)}`) }, "Go"), ...results, empty);
};

const wikiSite: Page = (route, ctx) => {
  const article = ctx.world.articles.find((a) => a.slug === route.pathname.slice(1));
  if (!article) return h("div", { class: "site wiki" }, h("h1", {}, "Encyclopedia"), ...ctx.world.articles.map((a) => h("p", {}, link(ctx, `wiki.example/${a.slug}`, a.title))));
  const contents = h("nav", { class: "toc" }, article.sections.map((s, index) =>
    h("button", { target: `wiki:toc:${s.heading}`, onclick: () => document.getElementById(`section-${index}`)?.scrollIntoView() }, s.heading)));
  const sections = article.sections.map((s, index) => h("section", { id: `section-${index}` }, h("h2", {}, s.heading), s.paragraphs.map((p) => h("p", {}, p))));
  return h("div", { class: "site wiki" }, h("h1", {}, article.title), contents, h("p", {}, article.summary), ...sections);
};

function mailRow(ctx: SiteContext, mail: Mail): HTMLElement {
  const flag = h("button", { class: "flag", target: `mail:flag:${mail.id}`, "aria-label": "Flag", onclick: () => { mail.flagged = !mail.flagged; ctx.world.changed(); ctx.reload(); } }, mail.flagged ? ICONS.flagged : ICONS.flag);
  return h("div", { class: `mail-row ${mail.read ? "" : "unread"}` }, flag, link(ctx, `mail.example/read/${mail.id}`, h("b", {}, mail.folder === "sent" ? mail.to : mail.from), ` ${mail.subject}`));
}

function mailRead(ctx: SiteContext, id: string): HTMLElement {
  const mail = ctx.world.mail.find((m) => m.id === id);
  if (!mail) return h("p", {}, "message not found");
  if (!mail.read) {
    mail.read = true;
    ctx.world.changed();
  }
  const archive = () => { mail.folder = "archive"; ctx.world.changed(); ctx.navigate("mail.example"); };
  return h("div", { class: "mail-read" }, h("h2", {}, mail.subject), h("p", {}, h("b", {}, mail.from)),
    h("div", { class: "actions" }, h("button", { target: "mail:reply", onclick: () => ctx.navigate(`mail.example/compose?reply=${mail.id}`) }, "Reply"),
      h("button", { target: "mail:archive", onclick: archive }, "Archive"),
      h("button", { target: "mail:flag", onclick: () => { mail.flagged = !mail.flagged; ctx.world.changed(); ctx.reload(); } }, mail.flagged ? "Unflag" : "Flag")),
    h("pre", { class: "mail-body" }, mail.body));
}

function mailCompose(ctx: SiteContext, replyId: string | null): HTMLElement {
  const original = ctx.world.mail.find((m) => m.id === replyId);
  const address = original?.from.match(/<(.*)>/)?.[1] ?? "";
  const to = h("input", { target: "mail:to", value: address });
  const subject = h("input", { target: "mail:subject", value: original ? `Re: ${original.subject}` : "" });
  const body = h("textarea", { target: "mail:body", rows: 12 });
  const send = () => {
    ctx.world.send(to.value.trim(), subject.value, body.value, original);
    ctx.navigate("mail.example");
  };
  return h("div", { class: "form" }, h("h2", {}, "New Message"), field("To", to), field("Subject", subject), field("Message", body), h("button", { class: "primary", target: "mail:send", onclick: send }, "Send"));
}

const mailSite: Page = (route, ctx) => {
  const [section, id] = route.pathname.split("/").filter(Boolean);
  const folder = section === "folder" ? id : "inbox";
  const unread = ctx.world.mail.filter((m) => m.folder === "inbox" && !m.read).length;
  const side = h("aside", { class: "mail-side" }, h("button", { class: "primary", target: "mail:compose", onclick: () => ctx.navigate("mail.example/compose") }, "Compose"),
    link(ctx, "mail.example", `Inbox (${unread})`), link(ctx, "mail.example/folder/archive", "Archive"), link(ctx, "mail.example/folder/sent", "Sent"));
  const rows = () => h("div", { class: "mail-list" }, ctx.world.mail.filter((m) => m.folder === folder).map((m) => mailRow(ctx, m)));
  const main = section === "read" ? mailRead(ctx, id) : section === "compose" ? mailCompose(ctx, route.searchParams.get("reply")) : rows();
  return h("div", { class: "site mail" }, side, h("div", { class: "mail-main" }, main));
};

function shopHeader(ctx: SiteContext, query = ""): HTMLElement {
  const count = [...ctx.world.cart.values()].reduce((a, b) => a + b, 0);
  const box = h("input", { target: "shop:search", placeholder: "Search products", value: query, onkeydown: (e: Event) => { if ((e as KeyboardEvent).key === "Enter") ctx.navigate(`shop.example/?q=${encodeURIComponent(box.value)}`); } });
  return h("header", { class: "shop-head" }, link(ctx, "shop.example", h("b", {}, "Supply Depot")), box, link(ctx, "shop.example/cart", `Cart (${count})`));
}

function productCard(ctx: SiteContext, product: Product): HTMLElement {
  return h("article", { class: "product" }, link(ctx, `shop.example/p/${product.id}`, product.name), h("p", {}, product.stock ? `$${product.price.toFixed(2)}` : "Sold out"));
}

function productPage(ctx: SiteContext, product: Product): HTMLElement {
  const quantity = h("input", { type: "number", min: 1, value: 1, target: "shop:quantity", "aria-label": "Quantity" });
  const add = () => {
    ctx.world.cart.set(product.id, (ctx.world.cart.get(product.id) ?? 0) + Number(quantity.value));
    ctx.world.changed();
    ctx.reload();
  };
  const specs = Object.entries(product.specs).map(([key, value]) => h("tr", {}, h("th", {}, key), h("td", {}, value)));
  return h("div", {}, h("h2", {}, product.name), h("p", {}, `$${product.price.toFixed(2)}`), h("table", { class: "specs" }, specs),
    product.stock ? h("p", {}, quantity, h("button", { class: "primary", target: "shop:add", onclick: add }, "Add to Cart")) : h("p", { class: "error" }, "Sold out"));
}

function cartPage(ctx: SiteContext): HTMLElement {
  const rows = [...ctx.world.cart].map(([id, count]) => {
    const product = ctx.world.products.find((p) => p.id === id);
    const remove = () => { ctx.world.cart.delete(id); ctx.world.changed(); ctx.reload(); };
    const edit = (e: Event) => { ctx.world.cart.set(id, Number((e.target as HTMLInputElement).value)); ctx.world.changed(); };
    return h("tr", {}, h("td", {}, product?.name), h("td", {}, h("input", { type: "number", min: 1, value: count, target: `shop:cart-quantity:${id}`, onchange: edit })), h("td", {}, h("button", { target: `shop:remove:${id}`, onclick: remove }, "Remove")));
  });
  return h("div", {}, h("h2", {}, "Cart"), h("table", { class: "specs" }, rows), h("button", { class: "primary", target: "shop:checkout", disabled: rows.length === 0, onclick: () => ctx.navigate("shop.example/checkout") }, "Checkout"));
}

function checkoutPage(ctx: SiteContext): HTMLElement {
  const address = h("textarea", { target: "shop:address", rows: 3 });
  const speed = h("select", { target: "shop:shipping" }, ["Standard", "Express"].map((o) => h("option", {}, o)));
  const terms = h("input", { type: "checkbox", target: "shop:terms" });
  const error = h("p", { class: "error" });
  const place = () => {
    if (!address.value.trim() || !terms.checked) { error.textContent = "enter an address and accept the terms"; return; }
    const code = `SD-${ORDER_BASE + ctx.world.orders.length}`;
    ctx.world.orders.push({ code, items: new Map(ctx.world.cart), address: address.value });
    ctx.world.cart.clear();
    ctx.world.changed();
    ctx.navigate(`shop.example/order/${code}`);
  };
  return h("div", { class: "form" }, h("h2", {}, "Checkout"), field("Ship to", address), field("Shipping", speed), h("label", { class: "row" }, terms, " I accept the terms"), error, h("button", { class: "primary", target: "shop:place", onclick: place }, "Place Order"));
}

const shopSite: Page = (route, ctx) => {
  const [section, id] = route.pathname.split("/").filter(Boolean);
  const query = route.searchParams.get("q") ?? "";
  const product = ctx.world.products.find((p) => p.id === id);
  const listing = () => h("div", { class: "product-grid" }, ctx.world.products.filter((p) => p.name.toLowerCase().includes(query.toLowerCase())).map((p) => productCard(ctx, p)));
  const pages: Record<string, () => HTMLElement> = {
    p: () => (product ? productPage(ctx, product) : h("p", {}, "not found")),
    cart: () => cartPage(ctx),
    checkout: () => checkoutPage(ctx),
    order: () => h("div", {}, h("h2", {}, "Thank you"), h("p", {}, "Your order code is ", h("b", { id: "order-code" }, id))),
  };
  return h("div", { class: "site shop" }, shopHeader(ctx, query), (pages[section] ?? listing)());
};

function bankTransfer(ctx: SiteContext): HTMLElement {
  const from = chooser("bank:from", ["Checking 4471", "Savings 9023"]);
  const payee = chooser("bank:payee", ctx.world.payees);
  const amount = h("input", { target: "bank:amount", inputmode: "decimal" });
  const reference = h("input", { target: "bank:reference" });
  const error = h("p", { class: "error" });
  const submit = () => {
    if (!from.value || !payee.value || !amount.value) { error.textContent = "complete every field"; return; }
    if (!/^[A-Z]{3}\d+$/.test(reference.value)) { error.textContent = "reference must be capital letters and digits with no spaces"; return; }
    const receipt = String(RECEIPT_BASE + ctx.world.transfers.length);
    ctx.world.transfers.push({ payee: payee.value, amount: amount.value, reference: reference.value, receipt });
    ctx.world.changed();
    ctx.navigate(`bank.example/receipt/${receipt}`);
  };
  return h("div", { class: "form" }, h("h2", {}, "Transfer"), field("From", from), field("Payee", payee), field("Amount", amount), field("Reference", reference), error, h("button", { class: "primary", target: "bank:submit", onclick: submit }, "Send Transfer"));
}

const bankSite: Page = (route, ctx) => {
  const [section, id] = route.pathname.split("/").filter(Boolean);
  const pages: Record<string, () => HTMLElement> = {
    transfer: () => bankTransfer(ctx),
    receipt: () => h("div", {}, h("h2", {}, "Transfer complete"), h("p", {}, "Receipt number ", h("b", { id: "receipt" }, id))),
  };
  const home = () => h("div", {}, h("h2", {}, "Accounts"), h("p", {}, "Checking 4471: $12,408.17"), h("p", {}, "Savings 9023: $40,112.03"), h("button", { class: "primary", target: "bank:transfer", onclick: () => ctx.navigate("bank.example/transfer") }, "New Transfer"));
  return h("div", { class: "site bank" }, h("header", {}, link(ctx, "bank.example", h("b", {}, "Harbor Credit Union"))), (pages[section] ?? home)());
};

// copying a passage has a known intended text. pasting is blocked so the sample stays typed.
const typeSite: Page = (route, ctx) => {
  const index = Number(route.pathname.split("/").filter(Boolean)[0] ?? 0);
  const passage = ctx.world.passages[index];
  if (passage === undefined) return h("div", { class: "site typing" }, h("h1", {}, "All passages done"));
  const box = h("textarea", { target: "type:input", rows: 10, spellcheck: "false", onpaste: (e: Event) => e.preventDefault() });
  const submit = () => {
    if (box.value.length < passage.length * MIN_TYPED_SHARE) return;
    log("passage", { index, passage, typed: box.value });
    ctx.world.typed.set(index, box.value);
    ctx.world.changed();
    ctx.navigate(`type.example/${index + 1}`);
  };
  box.addEventListener("keydown", (e) => { if (e.key === "Tab") { e.preventDefault(); box.setRangeText("    ", box.selectionStart, box.selectionEnd, "end"); } });
  return h("div", { class: "site typing" }, h("h1", {}, `Passage ${index + 1} of ${ctx.world.passages.length}`), h("pre", { class: "passage" }, passage), box, h("button", { class: "primary", target: "type:submit", onclick: submit }, "Submit"));
};

// long pages, so the pointer and wheel have real distance to cover
const docsSite: Page = (route, ctx) => {
  const { world } = ctx;
  const accept = () => { world.policyAccepted = true; world.changed(); ctx.reload(); };
  const mark = (asset: string) => { world.marked.add(asset); world.changed(); ctx.reload(); };
  const pages: Record<string, () => HTMLElement> = {
    "/policy": () => h("div", {}, h("h1", {}, "Company Policy"), world.policy.map((text, i) => h("p", {}, `${i + 1}. ${text}`)),
      h("button", { class: "primary", target: "docs:accept", disabled: world.policyAccepted, onclick: accept }, world.policyAccepted ? "Accepted" : "Accept")),
    "/inventory": () => h("div", {}, h("h1", {}, "Inventory"), h("table", { class: "specs" }, world.assets.map((asset) => h("tr", {}, h("td", {}, asset),
      h("td", {}, h("button", { target: `docs:mark:${asset}`, disabled: world.marked.has(asset), onclick: () => mark(asset) }, world.marked.has(asset) ? "Marked" : "Mark")))))),
    "/changelog": () => h("div", {}, h("h1", {}, "Changelog, newest first"), world.changelog.map((version) => h("p", {}, `${version}: maintenance release`))),
  };
  const index = () => h("div", {}, h("h1", {}, "Docs"), ...["policy", "inventory", "changelog"].map((name) => h("p", {}, link(ctx, `docs.example/${name}`, name))));
  return h("div", { class: "site docs" }, (pages[route.pathname] ?? index)());
};

const boardSite: Page = (_route, ctx) => {
  const { world } = ctx;
  const card = (id: string, title: string, label: string) => h("article", {
    class: `card ${label}`, target: `board:card:${id}`,
    onpointerdown: (e: Event) => pointerDrag(e as PointerEvent, {
      label: () => title,
      detail: () => ({ card: id }),
      drop: (target) => {
        if (target?.dataset.drop) world.board.set(id, target.dataset.drop);
        world.changed();
        ctx.reload();
      },
    }),
  }, h("b", {}, label), " ", title);
  const column = (name: string) => h("section", { class: "column", target: `board:column:${name}`, "data-drop": name }, h("h2", {}, name),
    world.cards.filter((c) => world.board.get(c.id) === name).map((c) => card(c.id, c.title, c.label)));
  return h("div", { class: "site board" }, BOARD_COLUMNS.map(column));
};

const SITES: Record<string, Page> = {
  "search.example": searchSite, "wiki.example": wikiSite, "mail.example": mailSite, "shop.example": shopSite, "bank.example": bankSite, "type.example": typeSite,
  "docs.example": docsSite, "board.example": boardSite,
};

export function renderSite(url: string, ctx: SiteContext): HTMLElement {
  const route = new URL(`http://${url}`);
  const site = SITES[route.hostname];
  return site ? site(route, ctx) : h("div", { class: "site" }, h("h1", {}, "This site can't be reached"), h("p", {}, `${route.hostname} did not respond.`));
}
