// task chains and the session that runs them. a step is complete when the world reaches the right
// shape, however the user got there. each step names its app, and guide.ts gives its exact actions.

import { HOME, type Params } from "./data.js";
import { type Child, h, type Rng } from "./dom.js";
import type { Desktop, Win } from "./desktop.js";
import { makeDrills } from "./drills.js";
import { makeGuide } from "./guide.js";
import { log } from "./log.js";
import type { World } from "./world.js";

const TOPBAR_HEIGHT = 32;
const CHECK_INTERVAL_MS = 500;
const MIN_SUMMARY_CHARS = 80;
const MIN_SIDE_SHARE = 0.3;
const INTERRUPT_CHANCE = 0.5;
const INTERRUPT_MIN_S = 20;
const INTERRUPT_MAX_S = 70;
const TOAST_TIMEOUT_MS = 15000;
const CHATTERS = ["Sam", "Robin", "Quinn"];
const QUESTIONS = ["do you have a minute later today?", "which room is the review in?", "did you see my last message?"];
const DIALOGS: [string, string, string[]][] = [
  ["Software Update", "Updates are ready to install.", ["Later", "Install Tonight"]],
  ["Storage Almost Full", "Your disk is nearly full.", ["Ignore", "Remind Me Tomorrow"]],
  ["Network Changed", "You are now connected to a new network.", ["OK"]],
];
const REMINDERS = ["Standup in 5 minutes", "Dentist appointment tomorrow", "Backup finished"];

interface Check {
  world: World;
  desktop: Desktop;
  params: Params;
}

interface Step {
  text: string;
  how: string[];
  done(check: Check): boolean;
}

export interface Chain {
  id: string;
  title: string;
  brief: string;
  steps: Step[];
  board?(rng: Rng): HTMLElement;
}

function hasFile(world: World, path: string, text: string): boolean {
  return (world.files.get(path) ?? "").includes(text);
}

function sentTo(world: World, to: string): { subject: string; body: string }[] {
  return world.mail.filter((m) => m.folder === "sent" && m.to.toLowerCase() === to.toLowerCase());
}

function sideBySide(desktop: Desktop, first: string, second: string): boolean {
  const open = (id: string) => desktop.windows.find((w) => w.id === id && !w.minimized);
  const [a, b] = [open(first), open(second)];
  if (!a || !b) return false;
  const apart = (x: Win, y: Win) => x.rect.x + x.rect.w <= y.rect.x + 1;
  const wide = (w: Win) => w.rect.w >= innerWidth * MIN_SIDE_SHARE;
  return (apart(a, b) || apart(b, a)) && wide(a) && wide(b);
}

// the code fix chain has two bugs, and the second only shows once the first is gone
export function runCalcTests(world: World): string {
  const source = world.files.get(`${HOME}/projects/calc/stats.py`) ?? "";
  world.testRuns++;
  const failure = source.match(/len\(values\)\s*\+\s*1/)
    ? "test_mean: expected 2.0, got 3.0"
    : source.match(/value\s*>\s*limit/)
      ? "test_over_limit: expected [2, 3], got [3]"
      : "";
  world.testsPassed = failure === "";
  world.changed();
  return failure ? `collected 2 tests\nFAILED ${failure}\n1 failed\nmake: *** [test] Error 1\n` : "collected 2 tests\n2 passed\n";
}

type Draft = Omit<Chain, "steps"> & { steps: Omit<Step, "how">[] };

export function makeChains(params: Params): Chain[] {
  const guide = makeGuide(params);
  const chains = draftChains(params).map((chain) => ({ ...chain, steps: chain.steps.map((step, index) => ({ ...step, how: guide[chain.id][index] })) }));
  return [...chains, ...makeDrills()];
}

function draftChains(params: Params): Draft[] {
  const { order, research, invoice, triage, deploy, sheet, compare, scroll, sort } = params;
  const inboxRead = (w: World, id: string) => w.mail.some((m) => m.id === id && m.read);
  const articleUrl = `wiki.example/${research.article.toLowerCase().replaceAll(" ", "-")}`;
  const log_ = `${HOME}/projects/api/logs`;
  return [
    { id: "order", title: "Office order", brief: "A colleague emailed you a supply request. Take care of it.", steps: [
      { text: "Browser: open the supply request email", done: ({ world }) => inboxRead(world, "order") },
      { text: "Browser: add the items to the Supply Depot cart", done: ({ world }) => order.wanted.every(([id, count]) => world.cart.get(id) === count) },
      { text: "Browser: place the order", done: ({ world }) => world.orders.length > 0 },
      { text: "Browser: reply with the order code", done: ({ world }) => sentTo(world, order.requester).some((m) => world.orders.some((o) => m.body.includes(o.code))) },
    ] },
    { id: "research", title: "Research note", brief: `Look up the ${research.article} and share what you learn.`, steps: [
      { text: `Browser: open the ${research.article} article`, done: ({ world }) => world.visited.has(articleUrl) },
      { text: `Notes: save the year it was ${research.fact} as research.txt`, done: ({ world }) => hasFile(world, `${HOME}/Documents/research.txt`, research.year) },
      { text: `Browser: email ${research.recipient} a 2-3 sentence summary in your own words`, done: ({ world }) => sentTo(world, research.recipient).some((m) => m.body.length >= MIN_SUMMARY_CHARS) },
    ] },
    { id: "invoice", title: "Pay an invoice", brief: "Accounts sent an invoice that is due today.", steps: [
      { text: "Browser: open the invoice email", done: ({ world }) => inboxRead(world, "invoice") },
      { text: "Browser: pay it on bank.example", done: ({ world }) => world.transfers.some((t) => t.payee === invoice.payee && Number(t.amount) === Number(invoice.amount) && t.reference === invoice.reference) },
      { text: "Notes: save the receipt number as receipt.txt", done: ({ world }) => world.transfers.some((t) => hasFile(world, `${HOME}/Documents/receipt.txt`, t.receipt)) },
      { text: "Terminal: add the receipt number to ~/ledger.txt", done: ({ world }) => world.transfers.some((t) => hasFile(world, `${HOME}/ledger.txt`, t.receipt)) },
    ] },
    { id: "triage", title: "Inbox triage", brief: "Clear your inbox with these rules.", steps: [
      { text: "Browser: archive every newsletter", done: ({ world }) => triage.archive.every((id) => world.mail.find((m) => m.id === id)?.folder === "archive") },
      { text: "Browser: flag every billing statement", done: ({ world }) => triage.flag.every((id) => world.mail.find((m) => m.id === id)?.flagged) },
      { text: "Browser: reply to each Quick question email", done: ({ world }) => triage.reply.every((id) => world.mail.find((m) => m.id === id)?.replied) },
    ] },
    { id: "deploy", title: "Failed deploy", brief: "The API deploy failed. The logs are in ~/projects/api/logs.", steps: [
      { text: "Terminal: write the number of ERROR lines in app.log to ~/errors.txt", done: ({ world }) => (world.files.get(`${HOME}/errors.txt`) ?? "").trim() === String(deploy.errors) },
      { text: "Terminal and Browser: email ops@work.example the service with the most errors", done: ({ world }) => sentTo(world, "ops@work.example").some((m) => `${m.subject} ${m.body}`.toLowerCase().includes(deploy.service)) },
      { text: "Terminal: move app.log into a new logs/archive folder", done: ({ world }) => world.files.has(`${log_}/archive/app.log`) },
    ] },
    { id: "codefix", title: "Code fix", brief: "The tests in ~/projects/calc are failing. Run them with make.", steps: [
      { text: "Terminal: run the tests", done: ({ world }) => world.testRuns > 0 },
      { text: "Code and Terminal: fix stats.py until the tests pass", done: ({ world }) => world.testsPassed },
    ] },
    { id: "tidy", title: "Tidy files", brief: "Your Downloads folder has become a mess.", steps: [
      { text: "Terminal: move the photos into a new Photos folder under Pictures", done: ({ world }) => ["beach", "family", "garden"].every((n) => world.files.has(`${HOME}/Pictures/Photos/${n}.jpg`)) },
      { text: "Files: rename report_final(2).pdf to report.pdf", done: ({ world }) => world.files.has(`${HOME}/Downloads/report.pdf`) },
      { text: "Files: delete the .tmp files", done: ({ world }) => !world.list(`${HOME}/Downloads`).some((p) => p.endsWith(".tmp")) },
      { text: "Settings: turn off notifications", done: ({ world }) => !world.settings.notifications },
    ] },
    { id: "compare", title: "Compare and arrange", brief: `Choose between the ${compare.a} and the ${compare.b}.`, steps: [
      { text: "Browser: open both products in the shop", done: ({ world }) => world.products.filter((p) => p.name === compare.a || p.name === compare.b).every((p) => world.visited.has(`shop.example/p/${p.id}`)) },
      { text: "Notes and Browser: arrange side by side", done: ({ desktop }) => sideBySide(desktop, "browser", "notes") },
      { text: `Notes: save the cheaper one with at least ${compare.minBattery} hours of battery as compare.txt`, done: ({ world }) => hasFile(world, `${HOME}/Documents/compare.txt`, compare.winner) },
    ] },
    { id: "sheet", title: "Spreadsheet", brief: "Finance emailed changes for the October expenses.", steps: [
      { text: "Browser: open the email from Finance", done: ({ world }) => inboxRead(world, "sheet") },
      { text: "Sheet: add the new rows and fix the wrong one", done: ({ world }) => sheet.added.every((item) => world.sheet.some((r) => r[2] === item)) && world.sheet.some((r) => r[2] === sheet.fixItem && r[3] === sheet.fixAmount) },
      { text: "Sheet: sort by category and enter the total in Summary", done: ({ world }) => world.summary.replace("$", "").trim() === sheet.total && world.sheet.every((r, i, all) => i === 0 || all[i - 1][1] <= r[1]) },
    ] },
    { id: "scroll", title: "Long pages", brief: "Work through the long pages on docs.example.", steps: [
      { text: "Browser: read to the end of the company policy and accept it", done: ({ world }) => world.policyAccepted },
      { text: "Browser: mark the listed items in the inventory", done: ({ world }) => scroll.assets.every((asset) => world.marked.has(asset)) },
      { text: "Browser and Notes: save the oldest changelog version as version.txt", done: ({ world }) => hasFile(world, `${HOME}/Documents/version.txt`, scroll.oldest) },
    ] },
    { id: "sort", title: "Sort and arrange", brief: "Tidy the team board on board.example, then your Inbox folder.", steps: [
      { text: "Browser: drag every bug card to Doing", done: ({ world }) => sort.bugs.every((id) => world.board.get(id) === "Doing") },
      { text: "Browser: drag every docs card to Done", done: ({ world }) => sort.docs.every((id) => world.board.get(id) === "Done") },
      { text: "Files: drag each file in ~/Inbox into its folder", done: ({ world }) => sort.files.every(([name, folder]) => world.files.has(`${HOME}/Inbox/${folder}/${name}`)) },
      { text: "Files and Terminal: arrange side by side", done: ({ desktop }) => sideBySide(desktop, "files", "terminal") },
    ] },
    { id: "transcribe", title: "Transcription", brief: "Copy three passages on type.example as accurately as you can.", steps: [0, 1, 2].map((index) => (
      { text: `Browser: type passage ${index + 1}`, done: ({ world }: Check) => world.typed.has(index) }
    )) },
  ];
}

// shows a dialog somewhere random on screen, so reaching its button is a fresh aimed movement.
// it has to be on the page to be measured before it can be placed.
function showModal(root: HTMLElement, rng: Rng, title: string, content: Child[], buttons: [label: string, target: string][], closed: () => void, id?: string): void {
  const actions = buttons.map(([label, target]) => h("button", { class: "primary", target, onclick: () => { shade.remove(); closed(); } }, label));
  const dialog = h("div", { class: "dialog", id }, h("h3", {}, title), ...content, h("div", { class: "actions" }, actions));
  const shade = h("div", { class: "dialog-shade" }, dialog);
  root.append(shade);
  const left = rng.int(0, innerWidth - dialog.offsetWidth);
  const top = rng.int(TOPBAR_HEIGHT, innerHeight - dialog.offsetHeight);
  Object.assign(dialog.style, { left: `${left}px`, top: `${top}px` });
}

// interruptions arrive mid chain, the way real ones do, and end when the user deals with them
class Interruptions {
  private timer = 0;

  constructor(private root: HTMLElement, private rng: Rng, private world: World, private desktop: Desktop, private delayS: number) {}

  schedule(): void {
    if (this.delayS === 0) return;
    if (this.delayS < 0 && this.rng.next() > INTERRUPT_CHANCE) return;
    const seconds = this.delayS > 0 ? this.delayS : this.rng.int(INTERRUPT_MIN_S, INTERRUPT_MAX_S);
    this.timer = window.setTimeout(() => this.fire(), seconds * 1000);
  }

  private track(kind: string, detail: string): () => void {
    log("interrupt_start", { interrupt: kind, detail });
    let ended = false;
    return () => {
      if (ended) return;
      ended = true;
      log("interrupt_end", { interrupt: kind });
    };
  }

  private fire(): void {
    this.rng.pick([() => this.chat(), () => this.dialog(), () => this.reminder()])();
  }

  private toast(text: string, target: string, onClick: () => void, onTimeout: () => void): void {
    const el = h("button", { class: "toast", target, onclick: () => { el.remove(); onClick(); } }, text);
    this.root.append(el);
    setTimeout(() => { if (el.isConnected) { el.remove(); onTimeout(); } }, TOAST_TIMEOUT_MS);
  }

  private chat(): void {
    const from = this.rng.pick(CHATTERS), text = this.rng.pick(QUESTIONS);
    const end = this.track("chat", text);
    const count = this.world.chat.length + 1;
    this.world.chat.push({ from, text });
    this.world.changed();
    const replied = () => { if (this.world.chat.length > count) end(); };
    this.world.listen(replied);
    this.toast(`${from}: ${text}`, "toast:chat", () => this.desktop.launch("chat"), () => undefined);
  }

  private dialog(): void {
    const [title, text, buttons] = this.rng.pick(DIALOGS);
    const end = this.track("dialog", title);
    showModal(this.root, this.rng, title, [h("p", {}, text)], buttons.map((label) => [label, `dialog:${label}`]), end);
  }

  private reminder(): void {
    const text = this.rng.pick(REMINDERS);
    const end = this.track("reminder", text);
    this.toast(text, "toast:reminder", end, end);
  }

  cancel(): void {
    clearTimeout(this.timer);
  }
}

export class Session {
  private checklist = h("aside", { id: "checklist" });
  private interruptions: Interruptions;

  constructor(private root: HTMLElement, private check: Check, private rng: Rng, interruptDelay: number) {
    this.interruptions = new Interruptions(root, rng, check.world, check.desktop, interruptDelay);
  }

  // waits for the click, so the time on this dialog is the time spent reading and planning
  private brief(chain: Chain): Promise<void> {
    log("brief", { chain: chain.id });
    const content = [h("p", {}, chain.brief), h("ol", {}, chain.steps.map((s) => h("li", {}, s.text))), h("p", { class: "hint" }, "The exact actions for each step appear at the top right after you click Start. Ctrl+Alt+S skips a step. Ctrl+Alt+Q ends the session.")];
    return new Promise((resolve) => {
      showModal(this.root, this.rng, chain.title, content, [["Start", "brief:start"]], resolve, "brief");
      (document.getElementById("brief") as HTMLElement).dataset.chain = chain.id;
    });
  }

  private showSteps(chain: Chain, index: number): void {
    const actions = chain.steps[index]?.how ?? [];
    this.checklist.replaceChildren(
      h("h2", {}, chain.title),
      h("ol", {}, chain.steps.map((step, i) => h("li", { class: i < index ? "done" : i === index ? "current" : "" }, step.text))),
      h("div", { class: "how" }, h("h3", {}, "Do this now"), h("ol", {}, actions.map((action) => h("li", {}, action)))),
    );
  }

  // waits until every step is done or skipped. steps can finish together, since people often do
  // several things before the next check runs.
  private async run(chain: Chain): Promise<void> {
    let index = 0;
    log("chain_start", { chain: chain.id });
    this.root.append(this.checklist);
    if (chain.board) this.root.append(chain.board(this.rng));
    this.showSteps(chain, index);
    log("step_start", { chain: chain.id, step: index });
    await new Promise<void>((resolve) => {
      const advance = (skipped: boolean) => {
        log(skipped ? "step_skip" : "step_done", { chain: chain.id, step: index });
        index++;
        if (index < chain.steps.length) log("step_start", { chain: chain.id, step: index });
      };
      const check = () => {
        while (index < chain.steps.length && chain.steps[index].done(this.check)) advance(false);
        this.showSteps(chain, index);
        if (index === chain.steps.length) finish();
      };
      const skip = (event: KeyboardEvent) => {
        if (event.ctrlKey && event.altKey && event.code === "KeyS") { advance(true); check(); }
      };
      const timer = setInterval(check, CHECK_INTERVAL_MS);
      const finish = () => { clearInterval(timer); removeEventListener("keydown", skip); resolve(); };
      addEventListener("keydown", skip);
    });
    this.interruptions.cancel();
    this.checklist.remove();
    log("chain_end", { chain: chain.id });
  }

  async start(chains: Chain[]): Promise<void> {
    for (const chain of chains) {
      await this.brief(chain);
      this.interruptions.schedule();
      await this.run(chain);
    }
  }
}
