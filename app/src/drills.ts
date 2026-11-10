// drills repeat one kind of input, to fill gaps that task chains leave in the data. they are chains
// with a full screen board of their own, so they are recorded like any other chain. every trial is
// placed and sized at random, because a model has to see the whole range of distances and targets.
// the board's data-do attribute holds what the current trial wants, so a solver can read it.

import { h, middleClick, type Rng } from "./dom.js";
import { pointerDrag } from "./drag.js";
import { log, options } from "./log.js";
import type { Chain } from "./tasks.js";

const EDGE_TOP = 48;
const EDGE_BOTTOM = 84;
const EDGE_SIDE = 24;
const PANEL_WIDTH = 500;
const PANEL_HEIGHT = 440;
const MIN_DRAG_PX = 250;
const SCROLL_ROWS = 400;
const MIN_ROW_JUMP = 60;
const MIN_TYPED_SHARE = 0.9;
const MIN_HOLD_MS = 5000;
const MAX_HOLD_MS = 10000;
const MIN_WAIT_MS = 8000;
const MAX_WAIT_MS = 20000;
const MIN_SENTENCES = 1;
const MAX_SENTENCES = 8;
const CLEAR_PX = 24;
const SHORTCUTS = [
  "Control+c", "Control+v", "Control+x", "Control+z", "Control+a", "Control+s", "Control+f", "Control+l",
  "Control+Backspace", "Control+Shift+z", "Alt+ArrowLeft", "Alt+ArrowRight", "Shift+Tab", "Shift+ArrowLeft", "Shift+ArrowRight",
];
// super is left out, because the desktop takes it before the app sees the click
const MODIFIED = ["Control+click", "Shift+click", "Control+Shift+click", "Shift+drag", "Control+drag"];
const SENTENCES = [
  "the quick brown fox jumps over the lazy dog near the old river",
  "she sells sea shells by the shore while the tide comes in slowly",
  "we should meet on thursday to review the budget and the schedule",
  "please send me the updated report before the end of the day",
  "my password must have at least twelve letters and three numbers",
  "they found 27 boxes of paper and 14 pens in the back office",
  "can you check whether the server restarted after last night's update?",
  "Jack quickly moved the zebra exhibit, which amazed five young visitors.",
  "if the build fails again, open the log and search for the first error",
  "I think the new design looks better, but the buttons feel too small.",
  "Our flight leaves at 6:45 tomorrow, so pack your bags tonight!",
  "the committee agreed that everyone would work from home on friday",
];
const WORDS = ["apple", "river", "market", "yellow", "stone", "window", "planet", "garden", "silver", "table", "summer", "bridge", "pencil", "orange", "forest", "letter", "number", "basket"];

type Trial = (board: HTMLElement, index: number, next: () => void) => (() => void) | void;

interface Drill {
  id: string;
  title: string;
  brief: string;
  text: string;
  how: string[];
  count: number;
  trials(rng: Rng): Trial;
}

// keeps a box on screen, inside the desktop's bars and away from the instructions
function place(rng: Rng, width: number, height: number): { left: number; top: number } {
  for (;;) {
    const left = rng.int(EDGE_SIDE, innerWidth - EDGE_SIDE - width);
    const top = rng.int(EDGE_TOP, innerHeight - EDGE_BOTTOM - height);
    if (left + width <= innerWidth - PANEL_WIDTH || top >= PANEL_HEIGHT) return { left, top };
  }
}

function at(el: HTMLElement, spot: { left: number; top: number }, width?: number, height?: number): HTMLElement {
  Object.assign(el.style, { left: `${spot.left}px`, top: `${spot.top}px`, ...(width ? { width: `${width}px`, height: `${height}px` } : {}) });
  return el;
}

function sizedTarget(rng: Rng, label: string, attrs: Record<string, EventListener | string>): HTMLElement {
  const width = rng.int(24, 180), height = rng.int(20, 72);
  return at(h("button", { class: "drill-target", target: "drill:target", ...attrs }, label), place(rng, width, height), width, height);
}

function clicks(rng: Rng): Trial {
  return (board, _index, next) => { board.replaceChildren(sizedTarget(rng, "Click", { onclick: next })); };
}

function doubles(rng: Rng): Trial {
  return (board, _index, next) => { board.replaceChildren(sizedTarget(rng, "Double", { ondblclick: next })); };
}

function buttons(rng: Rng): Trial {
  const order = rng.shuffle(Array.from({ length: 20 }, (_, index) => (index % 5 < 3 ? "right" : "middle")));
  return (board, index, next) => {
    const button = order[index];
    board.dataset.do = button;
    const prevent = (event: Event) => { event.preventDefault(); next(); };
    const listeners = button === "right" ? { oncontextmenu: prevent } : middleClick(next);
    board.replaceChildren(sizedTarget(rng, button === "right" ? "Right" : "Middle", listeners as unknown as Record<string, EventListener>));
  };
}

// a tile and a slot far enough apart. the drop counts once `wanted` accepts the press it began with
function dragTrial(rng: Rng, board: HTMLElement, index: number, label: string, wanted: (e: PointerEvent) => boolean, next: () => void): void {
  const size = rng.int(44, 120), slotWidth = rng.int(80, 240), slotHeight = rng.int(60, 200);
  const from = place(rng, size, size);
  let to = place(rng, slotWidth, slotHeight);
  while (Math.hypot(to.left - from.left, to.top - from.top) < MIN_DRAG_PX + size) to = place(rng, slotWidth, slotHeight);
  const slot = at(h("div", { class: "drill-slot", target: "drill:slot", "data-drop": "slot" }, "Drop here"), to, slotWidth, slotHeight);
  const grab = (e: PointerEvent) => pointerDrag(e, { label: () => "Tile", detail: () => ({ trial: index }), drop: (target) => { if (target === slot && wanted(e)) next(); } });
  const tile = at(h("div", { class: "drill-tile", target: "drill:tile", onpointerdown: (e: Event) => grab(e as PointerEvent) }, label), from, size, size);
  board.replaceChildren(slot, tile);
}

function drags(rng: Rng): Trial {
  return (board, index, next) => dragTrial(rng, board, index, "Drag", () => true, next);
}

// whether exactly these modifiers were held, so a plain click does not count as a ctrl+click
function held(event: MouseEvent, keys: string[]): boolean {
  const modifiers: [string, boolean][] = [["Control", event.ctrlKey], ["Shift", event.shiftKey], ["Alt", event.altKey], ["Meta", event.metaKey]];
  return modifiers.every(([name, down]) => keys.includes(name) === down);
}

// clicks and drags with modifiers held, as for picking several files or copying instead of moving
function modified(rng: Rng): Trial {
  let order: string[] = [];
  return (board, index, next) => {
    if (order.length === 0) order = rng.shuffle(MODIFIED);
    const combo = order.pop() as string;
    const keys = combo.split("+");
    const action = keys.pop();
    board.dataset.do = combo;
    const label = shortcutLabel(combo).replace(/[a-z]+$/, (word) => word[0].toUpperCase() + word.slice(1));
    if (action === "drag") return dragTrial(rng, board, index, label, (e) => held(e, keys), next);
    board.replaceChildren(sizedTarget(rng, label, { onclick: (e: Event) => { if (held(e as MouseEvent, keys)) next(); } }));
  };
}

// one pane is kept across trials, so each scroll starts from where the last one stopped. leaving
// the page resets a pane's position, so a mix between scrolls has to restore it.
function scrolling(rng: Rng): Trial {
  let wanted = 0;
  let kept = 0;
  let advance = () => undefined as void;
  const prompt = h("h2", {});
  const rows = Array.from({ length: SCROLL_ROWS }, (_, index) => {
    const row = index + 1;
    return h("button", { target: `drill:row:${row}`, onclick: () => { if (row === wanted) advance(); } }, `Row ${row}`);
  });
  const pane = h("div", { class: "drill-pane", onscroll: () => { kept = pane.scrollTop; } }, rows);
  return (board, _index, next) => {
    advance = next;
    let chosen = rng.int(1, SCROLL_ROWS);
    while (Math.abs(chosen - wanted) < MIN_ROW_JUMP) chosen = rng.int(1, SCROLL_ROWS);
    wanted = chosen;
    board.dataset.do = String(wanted);
    prompt.textContent = `Scroll to Row ${wanted} and click it`;
    if (pane.isConnected) return;
    board.replaceChildren(prompt, pane);
    pane.scrollTop = kept;
  };
}

function shortcutLabel(combo: string): string {
  return combo.replace("Control", "Ctrl").replace("Arrow", "").replace(/\+[a-z]$/, (letter) => letter.toUpperCase());
}

function matches(event: KeyboardEvent, combo: string): boolean {
  const parts = combo.split("+");
  const modifiers: [string, boolean][] = [["Control", event.ctrlKey], ["Shift", event.shiftKey], ["Alt", event.altKey]];
  return event.key.toLowerCase() === (parts.at(-1) as string).toLowerCase() && modifiers.every(([name, down]) => parts.includes(name) === down);
}

function shortcuts(rng: Rng): Trial {
  let order: string[] = [];
  return (board, _index, next) => {
    if (order.length === 0) order = rng.shuffle(SHORTCUTS);
    const combo = order.pop() as string;
    board.dataset.do = combo;
    board.replaceChildren(h("h2", { class: "drill-big" }, `Press ${shortcutLabel(combo)}`));
    const listen = (event: KeyboardEvent) => {
      if (event.repeat || !matches(event, combo)) return;
      event.preventDefault();
      next();
    };
    addEventListener("keydown", listen, { capture: true });
    return () => removeEventListener("keydown", listen, { capture: true });
  };
}

function typing(rng: Rng): Trial {
  const order = rng.shuffle(SENTENCES);
  return (board, index, next) => {
    const text = order[index % order.length];
    board.dataset.do = text;
    const box = h("textarea", { class: "drill-type", target: "drill:type", rows: 3, spellcheck: "false", onpaste: (e: Event) => e.preventDefault() });
    box.addEventListener("keydown", (event) => {
      if (event.key !== "Enter") return;
      event.preventDefault();
      if (box.value.length < text.length * MIN_TYPED_SHARE) return;
      log("trial_text", { text, typed: box.value });
      next();
    });
    board.replaceChildren(h("h2", { class: "drill-big" }, text), box);
    box.focus();
  };
}

// a sentence with wrong letters and the caret at its end, so fixing it means going back into the
// text: by clicking, with arrows, or by selecting
function editing(rng: Rng): Trial {
  const order = rng.shuffle(SENTENCES);
  return (board, index, next) => {
    const text = order[index % order.length];
    board.dataset.do = text;
    const letters = [...text].flatMap((character, at) => (/[a-z]/.test(character) ? [at] : []));
    const chars = [...text];
    for (let count = rng.int(1, 2); count > 0; count--) {
      const at = rng.pick(letters);
      chars[at] = chars[at] === "x" ? "z" : "x";
    }
    const box = h("textarea", { class: "drill-type", target: "drill:fix", rows: 3, spellcheck: "false", value: chars.join(""), onpaste: (e: Event) => e.preventDefault() });
    box.addEventListener("keydown", (event) => {
      if (event.key !== "Enter") return;
      event.preventDefault();
      if (box.value !== text) return;
      log("trial_text", { text, typed: box.value });
      next();
    });
    board.replaceChildren(h("h2", { class: "drill-big" }, text), box);
    box.focus();
    box.setSelectionRange(box.value.length, box.value.length);
  };
}

// the cue is a bar that fills and turns green, so a hold has a known end to release against
function holding(rng: Rng): Trial {
  return (board, index, next) => {
    const wanted = rng.int(MIN_HOLD_MS, MAX_HOLD_MS);
    const how = index % 2 ? "key" : "mouse";
    board.dataset.do = String(wanted);
    board.dataset.how = how;
    const fill = h("div", { class: "drill-fill" });
    const bar = h("div", { class: "drill-bar" }, fill);
    const size = 96 + rng.int(0, 80);
    let down = 0;
    let timer = 0;
    const begin = (event: Event) => {
      if (down) return;
      down = performance.now();
      Object.assign(fill.style, { transition: `width ${wanted}ms linear`, width: "100%" });
      timer = window.setTimeout(() => fill.classList.add("ready"), wanted);
      event.preventDefault();
    };
    // a release before the bar is green empties it and the same hold starts over
    const end = (event: Event) => {
      if (!down) return;
      clearTimeout(timer);
      const held = event.timeStamp - down;
      const early = held < wanted;
      log("trial_hold", { how, wanted, held, early });
      if (!early) return next();
      down = 0;
      Object.assign(fill.style, { transition: "none", width: "0" });
    };
    if (how === "key") {
      const press = (event: KeyboardEvent) => { if (event.code === "Space" && !event.repeat) begin(event); };
      const lift = (event: KeyboardEvent) => { if (event.code === "Space") end(event); };
      addEventListener("keydown", press, { capture: true });
      addEventListener("keyup", lift, { capture: true });
      board.replaceChildren(h("h2", { class: "drill-big" }, "Hold Space, release when green"), at(bar, { left: innerWidth / 2 - 200, top: innerHeight / 2 }, 400, 28));
      return () => { removeEventListener("keydown", press, { capture: true }); removeEventListener("keyup", lift, { capture: true }); };
    }
    const hold = at(h("button", { class: "drill-target", target: "drill:hold", onpointerdown: begin, onpointerup: end }, "Hold"), place(rng, size, size), size, size);
    board.replaceChildren(h("h2", { class: "drill-big" }, "Hold the button, release when green"), at(bar, { left: innerWidth / 2 - 200, top: innerHeight / 2 }, 400, 28), hold);
  };
}

type Box = { x: number; y: number; w: number; h: number };

// keeps a box clear of another as well, with a margin, such as a passage being read
function placeClear(rng: Rng, width: number, height: number, avoid?: DOMRect): { left: number; top: number } {
  for (;;) {
    const spot = place(rng, width, height);
    const clear = !avoid || spot.left > avoid.right + CLEAR_PX || spot.left + width < avoid.left - CLEAR_PX
      || spot.top > avoid.bottom + CLEAR_PX || spot.top + height < avoid.top - CLEAR_PX;
    if (clear) return spot;
  }
}

function doneButton(rng: Rng, onclick: (event: Event) => void, avoid?: DOMRect): HTMLElement {
  return at(h("button", { class: "drill-target", target: "drill:done", onclick }, "Done"), placeClear(rng, 120, 48, avoid), 120, 48);
}

// waiting for a page to load, with the hand on the mouse and nothing to do, is when a hand makes
// the small nudges nobody means to. done only shows once it has loaded, so there is nothing to aim for
function waiting(rng: Rng): Trial {
  return (board, _index, next) => {
    const wanted = rng.int(MIN_WAIT_MS, MAX_WAIT_MS);
    board.dataset.do = String(wanted);
    const started = performance.now();
    const fill = h("div", { class: "drill-fill" });
    const done = doneButton(rng, (event) => {
      log("trial_wait", { wanted, waited: event.timeStamp - started });
      next();
    });
    done.hidden = true;
    const timer = window.setTimeout(() => { done.hidden = false; }, wanted);
    board.replaceChildren(h("h2", { class: "drill-big" }, "Loading..."), at(h("div", { class: "drill-bar" }, fill), { left: innerWidth / 2 - 200, top: innerHeight / 2 }, 400, 28), done);
    requestAnimationFrame(() => Object.assign(fill.style, { transition: `width ${wanted}ms linear`, width: "100%" }));
    return () => clearTimeout(timer);
  };
}

function boxOf(rect: DOMRect): Box {
  return { x: rect.left, y: rect.top, w: rect.width, h: rect.height };
}

// each line of a passage as it sits on screen
function lineBoxes(passage: HTMLElement): Box[] {
  const range = document.createRange();
  range.selectNodeContents(passage);
  const lines = new Map<number, DOMRect[]>();
  for (const rect of range.getClientRects()) {
    if (rect.width && rect.height) lines.set(Math.round(rect.top), [...(lines.get(Math.round(rect.top)) ?? []), rect]);
  }
  return [...lines.values()].map((rects) => {
    const left = Math.min(...rects.map((r) => r.left)), right = Math.max(...rects.map((r) => r.right));
    return { x: left, y: rects[0].top, w: right - left, h: rects[0].height };
  });
}

// each word of a passage with the line it is on, so the pointer's path while reading can be set
// against the text it followed
function wordBoxes(passage: HTMLElement, lines: Box[]): (Box & { line: number })[] {
  const node = passage.firstChild as Text;
  const range = document.createRange();
  return [...node.data.matchAll(/\S+/g)].map((match) => {
    range.setStart(node, match.index);
    range.setEnd(node, match.index + match[0].length);
    const box = boxOf(range.getClientRects()[0]);
    const middle = box.y + box.h / 2;
    return { ...box, line: Math.max(lines.findIndex((line) => line.y <= middle && middle <= line.y + line.h), 0) };
  });
}

// a passage of any length, read at the reader's own pace. done is there all along, so the time to
// press it is the time it took to read
function reading(rng: Rng): Trial {
  return (board, _index, next) => {
    const sentences = rng.int(MIN_SENTENCES, MAX_SENTENCES);
    const text = rng.shuffle([...SENTENCES]).slice(0, sentences).map((s) => (/[.?!]$/.test(s) ? s : `${s}.`)).join(" ");
    const words = text.split(/\s+/).length;
    board.dataset.do = String(words);
    const passage = h("p", { class: "drill-passage" }, text);
    board.replaceChildren(passage);
    const lines = lineBoxes(passage);
    log("read_layout", { passage: boxOf(passage.getBoundingClientRect()), lines, words: wordBoxes(passage, lines) });
    const started = performance.now();
    board.append(doneButton(rng, (event) => {
      log("trial_read", { sentences, words, chars: text.length, read_ms: event.timeStamp - started, lines });
      next();
    }, passage.getBoundingClientRect()));
  };
}

function forms(rng: Rng): Trial {
  return (board, _index, next) => {
    const word = rng.pick(WORDS);
    board.dataset.do = word;
    const box = h("input", { target: "drill:input", spellcheck: "false", autocomplete: "off" });
    box.addEventListener("keydown", (event) => { if (event.key === "Enter" && box.value.trim().toLowerCase() === word) next(); });
    board.replaceChildren(at(h("label", { class: "drill-form" }, `Type ${word}`, box), place(rng, 240, 72)));
  };
}

const DRILLS: Drill[] = [
  { id: "drill-click", title: "Drill: clicks", brief: "Click buttons of every size, all over the screen.", text: "Click each button", count: 40, trials: clicks,
    how: ["Click the button that appears.", "The next one appears at once. Keep going until the drill ends."] },
  { id: "drill-double", title: "Drill: double clicks", brief: "Double click targets of every size.", text: "Double click each button", count: 25, trials: doubles,
    how: ["Double click the button that appears, with the left mouse button.", "A single click does nothing. Keep going until the drill ends."] },
  { id: "drill-buttons", title: "Drill: right and middle clicks", brief: "Use the other mouse buttons.", text: "Right or middle click each button", count: 20, trials: buttons,
    how: ["Each button says which mouse button to use.", "Right means the right mouse button. Middle means press down on the scroll wheel."] },
  { id: "drill-drag", title: "Drill: drags", brief: "Drag tiles to their slots.", text: "Drag each tile onto its slot", count: 25, trials: drags,
    how: ["Press and hold the left mouse button on the Drag tile.", "Move it onto the Drop here box, and release.", "If you miss, drag it again."] },
  { id: "drill-scroll", title: "Drill: scrolling", brief: "Scroll a long list to find rows.", text: "Scroll to each row and click it", count: 10, trials: scrolling,
    how: ["Read the row number at the top of the board.", "Scroll with the mouse wheel until you see it, and click it.", "Other rows do nothing."] },
  { id: "drill-modclick", title: "Drill: clicks with keys held", brief: "Hold keys while you click or drag.", text: "Hold the keys shown and click or drag", count: 20, trials: modified,
    how: ["Each target says which keys to hold, such as Ctrl+Click or Shift+Drag.", "Hold them down, click or drag with the left button, then let go of the keys.", "Without the keys it does nothing."] },
  { id: "drill-keys", title: "Drill: shortcuts", brief: "Press the keyboard shortcuts as they appear.", text: "Press each shortcut", count: 20, trials: shortcuts,
    how: ["Press the keys shown in the middle of the screen, all together.", "The next one appears at once."] },
  { id: "drill-type", title: "Drill: typing", brief: "Type short sentences at your normal speed.", text: "Type each sentence", count: 8, trials: typing,
    how: ["Type the sentence in the box, at your normal speed.", "Fix mistakes with Backspace as you normally would.", "Press Enter for the next one."] },
  { id: "drill-form", title: "Drill: click then type", brief: "Move between the mouse and the keyboard.", text: "Click each box and type its word", count: 15, trials: forms,
    how: ["Click the box that appears.", "Type the word shown above it, and press Enter."] },
  { id: "drill-edit", title: "Drill: fixing text", brief: "Fix wrong letters in the middle of a sentence.", text: "Fix each sentence", count: 12, trials: editing,
    how: ["The box holds the sentence above it with a wrong letter or two.", "Fix them however you normally would: click in the text, use the arrow keys, or select.", "Press Enter when it matches."] },
  { id: "drill-hold", title: "Drill: press and hold", brief: "Hold, then release right on the cue.", text: "Hold each until the bar turns green", count: 12, trials: holding,
    how: ["Press and hold the button, or the Space key if the screen says so.", "The bar fills for 5 to 10 seconds while you hold.", "Release the moment it turns green."] },
  { id: "drill-wait", title: "Drill: waiting", brief: "Wait for a page to load with your hand on the mouse.", text: "Wait for each page, then click Done", count: 8, trials: waiting,
    how: ["Keep your hand on the mouse while the bar loads, as you would waiting for any page.", "A Done button appears once it has loaded. Click it for the next one."] },
  { id: "drill-read", title: "Drill: reading", brief: "Read passages of different lengths.", text: "Read each passage, then click Done", count: 10, trials: reading,
    how: ["Read the passage at your normal pace, with your hand on the mouse, and use it as you normally would while reading.", "Click Done when you have finished reading."] },
];

// trials of each kind in the mix: every drill's own count, or what the session asked for to fill
// gaps in the data
function mixCount(drill: Drill): number {
  return options.mix.size ? options.mix.get(drill.id) ?? 0 : drill.count;
}

// every kind shuffled together, so the next input cannot be predicted from the last one
function mixed(rng: Rng): Trial {
  const kinds = DRILLS.map((drill) => ({ id: drill.id, trial: drill.trials(rng), done: 0 }));
  const order = rng.shuffle(kinds.flatMap((kind, at) => Array.from({ length: mixCount(DRILLS[at]) }, () => kind)));
  return (board, index, next) => {
    const kind = order[index];
    board.dataset.kind = kind.id;
    return kind.trial(board, kind.done++, next);
  };
}

const MIX: Drill = {
  id: "drill-mix", title: "Drill: everything mixed", brief: "Every kind of input, shuffled together.", text: "Do what each trial shows",
  count: DRILLS.reduce((sum, drill) => sum + mixCount(drill), 0), trials: mixed,
  how: ["Each trial shows what to do: Click, Double, Right, Middle, Drag, keys to hold while clicking or dragging, a row to scroll to, keys to press, text to type or fix, a bar to hold for, a page to wait for, or a passage to read.", "Middle means press down on the scroll wheel. Release holds the moment the bar turns green.", "The next trial appears at once, and it can be any kind."],
};

// mounts on the first microtask, so a trial can measure and focus elements once on the page. a
// short session stops early, and the mix is shuffled first, so it still covers every kind.
function drillBoard(drill: Drill, rng: Rng, finish: () => void): HTMLElement {
  // a right click is a trial's input, never a menu over the board
  const board = h("div", { id: "drill", oncontextmenu: (event: Event) => event.preventDefault() });
  const trial = drill.trials(rng);
  const count = options.trials ? Math.min(options.trials, drill.count) : drill.count;
  board.dataset.kind = drill.id;
  let index = 0;
  let cleanup: (() => void) | void;
  const next = () => {
    cleanup?.();
    if (index === count) {
      board.remove();
      finish();
      return;
    }
    cleanup = trial(board, index, next);
    board.dataset.trial = String(index);
    log("trial", { drill: board.dataset.kind, index: index++ });
  };
  queueMicrotask(next);
  return board;
}

export function makeDrills(): Chain[] {
  return [...DRILLS, MIX].map((drill) => {
    let finished = false;
    return {
      id: drill.id, title: drill.title, brief: drill.brief,
      steps: [{ text: drill.text, how: drill.how, done: () => finished }],
      board: (rng: Rng) => drillBoard(drill, rng, () => { finished = true; }),
    };
  });
}
