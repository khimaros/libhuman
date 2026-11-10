// the capture log. everything uses the performance clock, the same one input events carry, so a
// press can be compared directly with the frame that came before it.

// sessions before format 2 logged only interactive targets, and only with draw.targets
const LOG_FORMAT = 2;
const FLUSH_MS = 100;
const VIDEO_SLICE_MS = 1000;
const VIDEO_BITS_PER_SECOND = 4_000_000;
const VIDEO_FPS = 30;
const VIDEO_TYPE = "video/webm;codecs=vp9";
const INTERACTIVE = "[data-target],button,a,input,textarea,select";
const AREAS = ".window,#dock,#topbar,#desktop";
// the drawn pointer shown to someone watching autoplay, which real sessions do not have
const OVERLAY = "#cursor";
// training measures what appeared from the end of one action to the start of the next
const ACTION_EVENTS = ["pointerdown", "pointerup", "keydown", "wheel"];

const params = new URLSearchParams(location.search);
const token = params.get("token") ?? "";

let queue: object[] = [];
let focused = document.hasFocus();
let capturing = false;
let flushTimer = 0;
let nextId = 1;
let shownCaret: { start: number; end: number; length: number } | null = null;
let drawnSinceAction = 0;
const ids = new WeakMap<Element, number>();
let stopVideo = (): Promise<void> => Promise.resolve();

export function log(kind: string, fields: object = {}, t = performance.now()): void {
  queue.push({ kind, t, ...fields });
}

function post(route: string, body: BodyInit): Promise<Response> {
  return fetch(route, { method: "POST", headers: { "X-Token": token }, body });
}

function flush(): Promise<Response> {
  const events = queue;
  queue = [];
  return post("/ui", JSON.stringify({ focused: capturing && focused, events }));
}

function targetName(node: EventTarget | null): string | null {
  const el = node instanceof Element ? node.closest<HTMLElement>(INTERACTIVE) : null;
  if (!el) return null;
  return el.dataset.target ?? el.getAttribute("aria-label") ?? el.getAttribute("placeholder") ?? (el.textContent ?? "").trim().slice(0, 40);
}

// a stable number per element, so events and frames can refer to it
function idOf(el: Element): number {
  let id = ids.get(el);
  if (id === undefined) {
    id = nextId++;
    ids.set(el, id);
  }
  return id;
}

export function box(el: Element): object {
  const r = el.getBoundingClientRect();
  return { x: r.x, y: r.y, w: r.width, h: r.height };
}

// what an action landed on, with its bounding box. anything else, such as empty space, reports the
// surface it landed on instead, so every action has a box.
function aimed(node: EventTarget | null): object {
  const el = node instanceof Element ? node : null;
  const hit = el?.closest(INTERACTIVE);
  if (hit) return { id: idOf(hit), target: targetName(hit), rect: box(hit) };
  const area = el?.closest<HTMLElement>(AREAS);
  return area ? { id: el ? idOf(el) : undefined, target: null, area: area.dataset.app ?? area.id, rect: box(area) } : { target: null };
}

function logPointer(event: PointerEvent): void {
  const samples = event.getCoalescedEvents();
  for (const sample of samples.length ? samples : [event]) {
    log("move", { x: sample.clientX, y: sample.clientY, buttons: sample.buttons }, sample.timeStamp);
  }
}

function logButton(kind: string, event: PointerEvent | MouseEvent): void {
  log(kind, { button: event.button, x: event.clientX, y: event.clientY, ...aimed(event.target) }, event.timeStamp);
}

function logKey(kind: string, event: KeyboardEvent): void {
  const held = { ctrl: event.ctrlKey, alt: event.altKey, meta: event.metaKey, shift: event.shiftKey };
  log(kind, { key: event.key, code: event.code, repeat: event.repeat, ...held, ...aimed(event.target) }, event.timeStamp);
}

// where the caret and selection sit in a text field. key presses alone cannot show a fix made in
// the middle of the text, so edits and caret moves are recorded as what they did
function caret(el: Element | null): { start: number; end: number; length: number } | null {
  if (!(el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement)) return null;
  if (el.selectionStart === null || el.selectionEnd === null) return null;
  return { start: el.selectionStart, end: el.selectionEnd, length: el.value.length };
}

function logCaret(): void {
  const now = caret(document.activeElement);
  if (now && (now.start !== shownCaret?.start || now.end !== shownCaret?.end || now.length !== shownCaret?.length)) log("caret", now);
  shownCaret = now;
}

function logEdit(event: InputEvent): void {
  const now = caret(event.target as Element);
  if (now) log("edit", { type: event.inputType, data: event.data, ...now, ...aimed(event.target) });
}

function setFocus(value: boolean): void {
  focused = value;
  log("focus", { focused: value });
  void flush();
}

function listenInput(): void {
  const options = { capture: true, passive: true };
  addEventListener("pointerrawupdate", (e) => logPointer(e as PointerEvent), options);
  addEventListener("pointerdown", (e) => logButton("press", e), options);
  addEventListener("pointerup", (e) => logButton("release", e), options);
  addEventListener("dblclick", (e) => logButton("dblclick", e), options);
  addEventListener("wheel", (e) => log("wheel", { dx: e.deltaX, dy: e.deltaY, mode: e.deltaMode, x: e.clientX, y: e.clientY, ...aimed(e.target) }, e.timeStamp), options);
  addEventListener("keydown", (e) => {
    if (!e.repeat) log("press", { key: e.key, code: e.code, ...aimed(e.target) }, e.timeStamp);
    logKey("keydown", e);
  }, options);
  addEventListener("keyup", (e) => logKey("keyup", e), options);
  for (const kind of ["copy", "cut", "paste"]) addEventListener(kind, (e) => log(kind, aimed(e.target)), options);
  addEventListener("input", (e) => logEdit(e as InputEvent), options);
  document.addEventListener("selectionchange", logCaret);
  addEventListener("focus", () => setFocus(true));
  addEventListener("blur", () => setFocus(false));
  document.addEventListener("visibilitychange", () => log("visibility", { state: document.visibilityState }));
  document.addEventListener("fullscreenchange", () => log("fullscreen", { active: document.fullscreenElement !== null }));
}

function ownText(el: Element): string {
  if (el instanceof HTMLInputElement && (el.type === "checkbox" || el.type === "radio")) return String(el.checked);
  if (el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement || el instanceof HTMLSelectElement) return el.value;
  let text = "";
  for (const node of el.childNodes) if (node.nodeType === Node.TEXT_NODE) text += node.textContent;
  return text.trim();
}

// one box per rendered line of the element's own text, which is where the text really sits on
// screen. the element's box is often far wider than its text.
function textLines(el: Element): number[][] {
  const lines: number[][] = [];
  const range = document.createRange();
  for (const node of el.childNodes) {
    if (node.nodeType !== Node.TEXT_NODE || !node.textContent?.trim()) continue;
    range.selectNodeContents(node);
    for (const r of range.getClientRects()) lines.push([r.x, r.y, r.width, r.height]);
  }
  return lines;
}

function isVisible(el: Element, r: DOMRect): boolean {
  const top = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
  return top !== null && (el === top || el.contains(top) || top.contains(el));
}

// an element's identity and text are logged once and again when they change, and only boxes that
// moved are logged per frame, because a whole screen on every frame would dwarf the input data
function snapshot(identities: Map<number, string>, boxes: Map<number, string>): void {
  const started = performance.now();
  const shown: object[] = [];
  const seen = new Set<number>();
  for (const el of document.querySelectorAll("body *")) {
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0 || r.right < 0 || r.bottom < 0 || r.left > innerWidth || r.top > innerHeight || el.matches(OVERLAY)) continue;
    const id = idOf(el);
    seen.add(id);
    const fields = { id, tag: el.localName, parent: el.parentElement ? idOf(el.parentElement) : null, target: el.matches(INTERACTIVE) ? targetName(el) : undefined, text: ownText(el) || undefined };
    const identity = JSON.stringify(fields);
    if (identities.get(id) !== identity) {
      identities.set(id, identity);
      log("element", fields);
    }
    const lines = textLines(el);
    const entry = { id, x: r.x, y: r.y, w: r.width, h: r.height, visible: isVisible(el, r), lines: lines.length ? lines : undefined };
    const place = JSON.stringify(entry);
    if (boxes.get(id) !== place) {
      boxes.set(id, place);
      shown.push(entry);
    }
  }
  const gone = [...boxes.keys()].filter((id) => !seen.has(id));
  for (const id of gone) boxes.delete(id);
  drawnSinceAction += shown.length;
  // stamped with the start, because the frame was on screen before the snapshot read it
  if (shown.length || gone.length) log("draw", { shown, gone, ms: performance.now() - started }, started);
}

// logs what is on screen once per changed frame. the second frame is the one that shows a change
// made during the first, so its timestamp is the closest the page can get to when it was drawn.
function watchDraws(): void {
  const identities = new Map<number, string>();
  const boxes = new Map<number, string>();
  let pending = false;
  const schedule = () => {
    if (pending) return;
    pending = true;
    requestAnimationFrame(() => requestAnimationFrame(() => {
      pending = false;
      snapshot(identities, boxes);
    }));
  };
  new MutationObserver(schedule).observe(document.documentElement, { subtree: true, childList: true, attributes: true, characterData: true });
  for (const kind of ["scroll", "input", "transitionend", "animationend"]) addEventListener(kind, schedule, { capture: true, passive: true });
  addEventListener("resize", schedule);
  for (const kind of ACTION_EVENTS) addEventListener(kind, () => { drawnSinceAction = 0; }, { capture: true, passive: true });
}

// how many boxes were drawn since the last action, the measure the pauses model was trained on
export function drawn(): number {
  return drawnSinceAction;
}

export async function startVideo(): Promise<void> {
  const size = { width: { ideal: screen.width }, height: { ideal: screen.height }, frameRate: VIDEO_FPS };
  const stream = await navigator.mediaDevices.getDisplayMedia({ video: size, preferCurrentTab: true } as DisplayMediaStreamOptions);
  const recorder = new MediaRecorder(stream, { mimeType: VIDEO_TYPE, videoBitsPerSecond: VIDEO_BITS_PER_SECOND });
  let sending = Promise.resolve();
  // chunks are chained to stay in order, and a failed one must not take the rest down with it
  recorder.ondataavailable = (event) => {
    const body = event.data;
    sending = sending.then(() => post("/video", body)).then(() => undefined, (error) => log("video_error", { error: String(error) }));
  };
  const track = stream.getVideoTracks()[0];
  track.addEventListener("ended", () => log("video_end"));
  recorder.onstart = () => log("video", { width: track.getSettings().width, fps: VIDEO_FPS });
  stopVideo = () => new Promise((resolve) => {
    if (recorder.state === "inactive") return resolve();
    recorder.onstop = () => void sending.then(resolve);
    recorder.stop();
  });
  recorder.start(VIDEO_SLICE_MS);
}

export function startCapture(): void {
  capturing = true;
  log("start", { format: LOG_FORMAT, width: innerWidth, height: innerHeight, dpr: devicePixelRatio, origin: performance.timeOrigin, agent: navigator.userAgent });
}

export function initLog(): void {
  listenInput();
  watchDraws();
  flushTimer = window.setInterval(() => void flush().catch((error) => log("log_error", { error: String(error) })), FLUSH_MS);
}

export async function endSession(): Promise<void> {
  capturing = false;
  clearInterval(flushTimer);
  await stopVideo();
  await flush();
  await post("/done", "");
}

export const options = {
  seed: Number(params.get("seed") ?? 1),
  chains: (params.get("chains") ?? "").split(",").filter(Boolean),
  interruptDelay: Number(params.get("interrupt") ?? -1),
  trials: Number(params.get("trials") ?? 0),
  video: params.get("video") === "1",
  watch: params.get("watch") === "1",
  // trials per drill kind in the mix, such as drill-hold:12, when the data is short of some kinds
  mix: new Map((params.get("mix") ?? "").split(",").filter(Boolean).map((part) => {
    const [id, count] = part.split(":");
    return [id, Number(count)] as [string, number];
  })),
};
