// entry point: builds the desktop, then starts capture from the click that fullscreen needs.

import { makeChat, makeEditor, makeSettings, makeSheet } from "./apps.js";
import { makeBrowser } from "./browser.js";
import { makeWorld } from "./data.js";
import { Desktop } from "./desktop.js";
import { h, Rng } from "./dom.js";
import { makeFiles } from "./files.js";
import { drawn, endSession, initLog, log, options, startCapture, startVideo } from "./log.js";
import { makeChains, runCalcTests, Session } from "./tasks.js";
import { makeTerminal } from "./terminal.js";

const root = document.getElementById("root") as HTMLElement;
const rng = new Rng(options.seed);
const { world, params } = makeWorld(rng);
const desktop = new Desktop(rng, world);

function openFile(path: string): void {
  desktop.open(path.endsWith(".py") ? "code" : "notes", path);
}

desktop.factories = {
  browser: () => makeBrowser(world, rng),
  terminal: () => makeTerminal(world, () => runCalcTests(world), openFile, () => { if (desktop.active) desktop.close(desktop.active); }),
  files: () => makeFiles(world, desktop, openFile),
  notes: (path) => makeEditor(world, "notes", path),
  code: (path) => makeEditor(world, "code", path),
  sheet: () => makeSheet(world),
  settings: () => makeSettings(world),
  chat: () => makeChat(world),
};

function applySettings(): void {
  document.body.classList.toggle("dark", world.settings.dark);
  document.body.dataset.wallpaper = world.settings.wallpaper;
  document.documentElement.style.fontSize = `${world.settings.scale}%`;
}

// system shortcuts only reach the page while the keyboard is locked in fullscreen. anything that
// escapes takes focus from the app, which closes the input gate.
async function takeOverDisplay(): Promise<void> {
  try {
    await document.documentElement.requestFullscreen({ navigationUI: "hide" });
    const keyboard = (navigator as unknown as { keyboard?: { lock(): Promise<void> } }).keyboard;
    await keyboard?.lock();
    log("keyboard_lock", { locked: keyboard !== undefined });
  } catch (error) {
    log("fullscreen_error", { error: String(error) });
  }
}

async function begin(cover: HTMLElement): Promise<void> {
  if (!options.watch) await takeOverDisplay();
  startCapture();
  if (options.video) await startVideo().catch((error) => log("video_error", { error: String(error) }));
  cover.remove();
  const known = makeChains(params);
  const chosen = options.chains.length ? known.filter((c) => options.chains.includes(c.id)) : known;
  await new Session(root, { world, desktop, params }, rng, options.interruptDelay).start(rng.shuffle(chosen));
  root.append(h("div", { id: "complete" }, h("h1", {}, "Session complete")));
  await endSession();
}

// synthetic input moves no real cursor, so autoplay draws one to watch
function showCursor(): void {
  const cursor = h("div", { id: "cursor" });
  document.body.append(cursor);
  addEventListener("pointermove", (e) => { cursor.style.transform = `translate(${e.clientX}px, ${e.clientY}px)`; }, { capture: true, passive: true });
}

function main(): void {
  initLog();
  if (options.watch) showCursor();
  root.append(desktop.el);
  world.listen(applySettings);
  applySettings();
  addEventListener("keydown", (event) => {
    if (event.ctrlKey && event.altKey && event.code === "KeyQ") void endSession();
  });
  const cover = h("div", { id: "start" }, h("h1", {}, "libhuman"), h("p", {}, "Your mouse and keyboard are recorded while this window has focus."),
    h("button", { class: "primary", target: "begin", onclick: () => void begin(cover) }, "Begin"));
  root.append(cover);
  Object.assign(window, { libhuman: { world, params, desktop, drawn } });
}

main();
