// the desktop shell: top bar, dock, windows, overview, and app switching.

import { h, ICONS, middleClick, type Rng } from "./dom.js";
import { log } from "./log.js";
import type { World } from "./world.js";

const TOPBAR_HEIGHT = 32;
const DOCK_HEIGHT = 72;
const MIN_WIDTH = 320;
const MIN_HEIGHT = 200;
const SNAP_EDGE = 8;
const OVERVIEW_MARGIN = 80;

export type AppId = "browser" | "terminal" | "files" | "notes" | "code" | "sheet" | "settings" | "chat";

export const APP_NAMES: Record<AppId, string> = {
  browser: "Browser", terminal: "Terminal", files: "Files", notes: "Notes", code: "Code", sheet: "Sheet", settings: "Settings", chat: "Chat",
};

const APP_ICONS: Record<AppId, string> = {
  browser: ICONS.globe, terminal: ">_", files: ICONS.folder, notes: ICONS.edit, code: "{}", sheet: ICONS.sheet, settings: ICONS.settings, chat: ICONS.chat,
};

export interface App {
  body: HTMLElement;
  title: string;
  width: number;
  height: number;
  focus?(): void;
  key?(event: KeyboardEvent): boolean;
}

export type AppFactory = (arg?: string) => App;

interface MenuItem {
  label: string;
  run: () => void;
}

export class Win {
  el: HTMLElement;
  titleEl: HTMLElement;
  rect = { x: 0, y: 0, w: 0, h: 0 };
  minimized = false;
  maximized = false;
  private restore = this.rect;

  constructor(public id: AppId, public app: App, private desktop: Desktop) {
    this.titleEl = h("span", { class: "title" }, app.title);
    const control = (name: string, label: string, run: () => void) =>
      h("button", { class: `control ${name}`, target: `window:${id}:${name}`, "aria-label": label, onclick: (e: Event) => { e.stopPropagation(); run(); } }, label);
    const bar = h("div", { class: "titlebar", target: `window:${id}:titlebar`, onpointerdown: (e: Event) => this.drag(e as PointerEvent), ondblclick: () => this.toggleMaximize() },
      this.titleEl, control("minimize", "_", () => desktop.minimize(this)), control("maximize", ICONS.maximize, () => this.toggleMaximize()), control("close", ICONS.close, () => desktop.close(this)));
    const edges = ["e", "s", "w", "se", "sw"].map((edge) =>
      h("div", { class: `edge edge-${edge}`, target: `window:${id}:resize-${edge}`, onpointerdown: (e: Event) => this.resize(e as PointerEvent, edge) }));
    this.el = h("section", { class: "window", "data-app": id, onpointerdown: () => desktop.focus(this) }, bar, app.body, ...edges);
    this.el.addEventListener("pointerdown", (e) => this.superDrag(e), true);
    this.el.addEventListener("mousedown", (e) => { if (e.metaKey) e.preventDefault(); }, true);
  }

  place(x: number, y: number, w: number, h: number): void {
    this.rect = { x, y, w, h };
    Object.assign(this.el.style, { left: `${x}px`, top: `${y}px`, width: `${w}px`, height: `${h}px` });
  }

  setTitle(title: string): void {
    this.titleEl.textContent = title;
    this.desktop.refresh();
  }

  toggleMaximize(): void {
    if (this.maximized) {
      this.maximized = false;
      this.place(this.restore.x, this.restore.y, this.restore.w, this.restore.h);
    } else {
      this.restore = this.rect;
      this.maximized = true;
      const area = this.desktop.workArea();
      this.place(area.x, area.y, area.w, area.h);
    }
    this.desktop.windowChanged();
  }

  private track(event: PointerEvent, move: (dx: number, dy: number, e: PointerEvent) => void, end?: (e: PointerEvent) => void): void {
    const startX = event.clientX, startY = event.clientY;
    const el = this.el;
    el.setPointerCapture(event.pointerId);
    const onMove = (e: PointerEvent) => move(e.clientX - startX, e.clientY - startY, e);
    const onUp = (e: PointerEvent) => {
      el.removeEventListener("pointermove", onMove);
      el.removeEventListener("pointerup", onUp);
      end?.(e);
      this.desktop.windowChanged();
    };
    el.addEventListener("pointermove", onMove);
    el.addEventListener("pointerup", onUp);
  }

  // super+drag grabs the window from anywhere, so the press must never reach what is under it
  private superDrag(event: PointerEvent): void {
    if (!event.metaKey || event.button !== 0 || this.desktop.el.classList.contains("in-overview")) return;
    event.preventDefault();
    event.stopPropagation();
    this.desktop.superHeld();
    this.desktop.focus(this);
    this.moveWith(event);
  }

  private drag(event: PointerEvent): void {
    if (event.button !== 0 || (event.target as HTMLElement).closest(".control")) return;
    this.moveWith(event);
  }

  private moveWith(event: PointerEvent): void {
    const start = this.rect;
    this.track(event, (dx, dy) => this.place(start.x + dx, Math.max(TOPBAR_HEIGHT, start.y + dy), start.w, start.h), (e) => this.snap(e));
  }

  // dropping on a screen edge fills half the screen, and the top edge fills all of it
  private snap(event: PointerEvent): void {
    if (event.clientY <= TOPBAR_HEIGHT + SNAP_EDGE && !this.maximized) this.toggleMaximize();
    else if (event.clientX <= SNAP_EDGE) this.tile("left");
    else if (event.clientX >= innerWidth - SNAP_EDGE) this.tile("right");
  }

  tile(side: "left" | "right"): void {
    const area = this.desktop.workArea();
    this.maximized = false;
    this.place(side === "left" ? area.x : area.x + area.w / 2, area.y, area.w / 2, area.h);
    this.desktop.windowChanged();
  }

  private resize(event: PointerEvent, edge: string): void {
    event.stopPropagation();
    const start = this.rect;
    this.track(event, (dx, dy) => {
      const west = edge.includes("w");
      const w = Math.max(MIN_WIDTH, start.w + (west ? -dx : edge.includes("e") ? dx : 0));
      const height = Math.max(MIN_HEIGHT, start.h + (edge.includes("s") ? dy : 0));
      this.place(west ? start.x + start.w - w : start.x, start.y, w, height);
    });
  }
}

export class Desktop {
  windows: Win[] = [];
  el: HTMLElement;
  private layer = h("div", { id: "windows" });
  private dock = h("nav", { id: "dock" });
  private clock = h("span", { id: "clock" });
  private activeTitle = h("span", { id: "active-title" });
  private overlay = h("div", { id: "overview" });
  private switcher = h("div", { id: "switcher", hidden: true });
  private menu: HTMLElement | null = null;
  private inOverview = false;
  private switchIndex = -1;
  private switchOnly: AppId | null = null;
  private superUsed = false;
  private shown: Win[] = [];
  active: Win | null = null;
  factories = {} as Record<AppId, AppFactory>;

  constructor(private rng: Rng, private world: World) {
    const activities = h("button", { target: "topbar:activities", onclick: () => this.toggleOverview() }, "Activities");
    const top = h("header", { id: "topbar" }, activities, this.activeTitle, this.clock);
    this.el = h("main", { id: "desktop", oncontextmenu: (e: Event) => this.desktopMenu(e as MouseEvent) }, top, this.layer, this.overlay, this.switcher, this.dock);
    this.tick();
    setInterval(() => this.tick(), 1000);
    this.refresh();
    addEventListener("keydown", (e) => this.keydown(e));
    addEventListener("keyup", (e) => this.keyup(e));
    addEventListener("pointerdown", (e) => { if (!(e.target as Element).closest?.(".menu")) this.closeMenu(); }, true);
    // a native drag takes focus from the app and stops every pointer event until it ends
    addEventListener("dragstart", (e) => e.preventDefault());
  }

  private tick(): void {
    this.clock.textContent = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }

  workArea(): { x: number; y: number; w: number; h: number } {
    return { x: 0, y: TOPBAR_HEIGHT, w: innerWidth, h: innerHeight - TOPBAR_HEIGHT - DOCK_HEIGHT };
  }

  open(id: AppId, arg?: string): Win {
    const app = this.factories[id](arg);
    const win = new Win(id, app, this);
    const area = this.workArea();
    const width = Math.min(app.width, area.w), height = Math.min(app.height, area.h);
    win.place(area.x + this.rng.int(0, area.w - width), area.y + this.rng.int(0, area.h - height), width, height);
    this.windows.push(win);
    this.layer.append(win.el);
    log("window_open", { app: id });
    this.focus(win);
    return win;
  }

  launch(id: AppId): void {
    const running = this.windows.filter((w) => w.id === id);
    if (running.length === 0) this.open(id);
    else if (this.active?.id === id && !this.active.minimized) this.minimize(this.active);
    else this.focus(running[running.length - 1]);
  }

  focus(win: Win): void {
    if (this.active === win && !win.minimized) return;
    win.minimized = false;
    win.el.hidden = false;
    this.active = win;
    this.windows = [...this.windows.filter((w) => w !== win), win];
    this.windows.forEach((w, index) => { w.el.style.zIndex = String(index + 1); });
    win.app.focus?.();
    log("window_focus", { app: win.id });
    this.refresh();
  }

  minimize(win: Win): void {
    win.minimized = true;
    win.el.hidden = true;
    this.active = [...this.windows].reverse().find((w) => !w.minimized) ?? null;
    this.refresh();
  }

  close(win: Win): void {
    win.el.remove();
    this.windows = this.windows.filter((w) => w !== win);
    this.active = this.windows[this.windows.length - 1] ?? null;
    log("window_close", { app: win.id });
    this.refresh();
    this.world.changed();
  }

  windowChanged(): void {
    this.world.changed();
  }

  // super was part of a combination, so releasing it must not open the overview
  superHeld(): void {
    this.superUsed = true;
  }

  refresh(): void {
    this.activeTitle.textContent = this.active ? APP_NAMES[this.active.id] : "";
    const ids = Object.keys(APP_NAMES) as AppId[];
    this.dock.replaceChildren(...ids.map((id) => h("button", {
      class: this.windows.some((w) => w.id === id) ? "running" : "", target: `dock:${id}`, "aria-label": APP_NAMES[id], title: APP_NAMES[id],
      ...middleClick(() => this.open(id)),
      onclick: (e: Event) => { if ((e as MouseEvent).ctrlKey) this.open(id); else this.launch(id); },
    }, APP_ICONS[id])));
  }

  private toggleOverview(): void {
    this.inOverview = !this.inOverview;
    log("overview", { open: this.inOverview });
    this.el.classList.toggle("in-overview", this.inOverview);
    if (this.inOverview) this.showOverview();
    else this.hideOverview();
  }

  private showOverview(): void {
    const search = h("input", { target: "overview:search", placeholder: "Type to search apps", oninput: (e: Event) => this.renderApps(grid, (e.target as HTMLInputElement).value), onkeydown: (e: Event) => this.overviewKey(e as KeyboardEvent, grid) });
    const grid = h("div", { class: "app-grid" });
    this.renderApps(grid, "");
    this.overlay.replaceChildren(search, grid);
    search.focus();
    const shown = this.windows.filter((w) => !w.minimized);
    const columns = Math.ceil(Math.sqrt(shown.length));
    const rows = Math.ceil(shown.length / Math.max(columns, 1));
    const area = this.workArea();
    const cellW = (area.w - 2 * OVERVIEW_MARGIN) / Math.max(columns, 1);
    const cellH = (area.h - 2 * OVERVIEW_MARGIN - 180) / Math.max(rows, 1);
    shown.forEach((win, index) => {
      const scale = Math.min(cellW / win.rect.w, cellH / win.rect.h, 0.8) * 0.9;
      const x = OVERVIEW_MARGIN + (index % columns) * cellW - win.rect.x;
      const y = area.y + 90 + Math.floor(index / columns) * cellH - win.rect.y;
      win.el.style.transformOrigin = "top left";
      win.el.style.transform = `translate(${x}px, ${y}px) scale(${scale})`;
      win.el.addEventListener("pointerup", () => this.pickWindow(win), { once: true, capture: true });
    });
  }

  private pickWindow(win: Win): void {
    if (!this.inOverview) return;
    this.toggleOverview();
    this.focus(win);
  }

  private hideOverview(): void {
    for (const win of this.windows) win.el.style.transform = "";
    this.overlay.replaceChildren();
    this.active?.app.focus?.();
  }

  private matches(query: string): AppId[] {
    return (Object.keys(APP_NAMES) as AppId[]).filter((id) => APP_NAMES[id].toLowerCase().includes(query.toLowerCase()));
  }

  private renderApps(grid: HTMLElement, query: string): void {
    grid.replaceChildren(...this.matches(query).map((id) =>
      h("button", { target: `overview:app:${id}`, onclick: () => { this.toggleOverview(); this.launch(id); } }, h("b", {}, APP_ICONS[id]), APP_NAMES[id])));
  }

  private overviewKey(event: KeyboardEvent, grid: HTMLElement): void {
    if (event.key === "Enter") grid.querySelector("button")?.click();
  }

  private switchList(): Win[] {
    return [...this.windows].reverse().filter((win) => !this.switchOnly || win.id === this.switchOnly);
  }

  private showSwitcher(step: number): void {
    const list = this.switchList();
    if (list.length === 0) return;
    this.switchIndex = (Math.max(this.switchIndex, 0) + step + list.length) % list.length;
    this.switcher.hidden = false;
    this.switcher.replaceChildren(...list.map((win, index) => h("div", { class: index === this.switchIndex ? "picked" : "" }, h("b", {}, APP_ICONS[win.id]), APP_NAMES[win.id])));
  }

  private showDesktop(): void {
    const open = this.windows.filter((win) => !win.minimized);
    if (open.length) {
      this.shown = open;
      for (const win of open) this.minimize(win);
    } else {
      for (const win of this.shown) this.focus(win);
      if (this.shown.length === 0 && this.windows.length) this.focus(this.windows[this.windows.length - 1]);
    }
  }

  private superKey(event: KeyboardEvent): (() => void) | undefined {
    const win = this.active;
    const dock = (Object.keys(APP_NAMES) as AppId[])[Number(event.key) - 1];
    if (/^[1-9]$/.test(event.key)) return dock ? () => this.launch(dock) : undefined;
    const keys: Record<string, () => void> = {
      ArrowLeft: () => win?.tile("left"),
      ArrowRight: () => win?.tile("right"),
      ArrowUp: () => { if (win && !win.maximized) win.toggleMaximize(); },
      ArrowDown: () => { if (win?.maximized) win.toggleMaximize(); else if (win) this.minimize(win); },
      h: () => { if (win) this.minimize(win); },
      d: () => this.showDesktop(),
      Tab: () => this.showSwitcher(event.shiftKey ? -1 : 1),
    };
    return keys[event.key];
  }

  private systemKey(event: KeyboardEvent): (() => void) | undefined {
    const win = this.active;
    if (event.metaKey && event.key !== "Meta") {
      this.superUsed = true;
      return this.superKey(event);
    }
    if (event.key === "Escape" && this.inOverview) return () => this.toggleOverview();
    if (event.altKey && event.key === "Tab") return () => this.showSwitcher(event.shiftKey ? -1 : 1);
    if (event.altKey && event.code === "Backquote" && win) {
      return () => {
        this.switchOnly = win.id;
        this.showSwitcher(event.shiftKey ? -1 : 1);
      };
    }
    if (event.altKey && event.key === "F4" && win) return () => this.close(win);
    if (event.ctrlKey && event.altKey && event.key.toLowerCase() === "t") return () => this.open("terminal");
    return undefined;
  }

  private windowKey(event: KeyboardEvent): (() => void) | undefined {
    const win = this.active;
    if (!win || !event.ctrlKey || event.altKey) return undefined;
    const keys: Record<string, () => void> = {
      w: () => this.close(win),
      q: () => { for (const other of this.windows.filter((w) => w.id === win.id)) this.close(other); },
      n: () => this.open(win.id),
    };
    return keys[event.key.toLowerCase()];
  }

  private keydown(event: KeyboardEvent): void {
    const system = this.systemKey(event);
    if (system) {
      event.preventDefault();
      system();
    } else if (this.active?.app.key?.(event)) {
      event.preventDefault();
    } else {
      const action = this.windowKey(event);
      if (action || blocksChrome(event)) event.preventDefault();
      action?.();
    }
  }

  // super alone opens the overview on release, so super+arrow never flashes it
  private keyup(event: KeyboardEvent): void {
    if (event.key === "Meta" || event.key === "OS") {
      if (!this.superUsed) this.toggleOverview();
      this.superUsed = false;
    }
    if ((event.key !== "Alt" && event.key !== "Meta") || this.switcher.hidden) return;
    this.switcher.hidden = true;
    const win = this.switchList()[this.switchIndex];
    this.switchIndex = -1;
    this.switchOnly = null;
    if (win) this.focus(win);
  }

  showMenu(x: number, y: number, items: MenuItem[]): void {
    this.closeMenu();
    this.menu = h("div", { class: "menu", style: `left:${x}px;top:${y}px` }, items.map((item) =>
      h("button", { target: `menu:${item.label}`, onclick: () => { this.closeMenu(); item.run(); } }, item.label)));
    this.el.append(this.menu);
  }

  private closeMenu(): void {
    this.menu?.remove();
    this.menu = null;
  }

  private desktopMenu(event: MouseEvent): void {
    event.preventDefault();
    if ((event.target as HTMLElement).closest(".window")) return;
    this.showMenu(event.clientX, event.clientY, [
      { label: "Open Terminal", run: () => this.open("terminal") },
      { label: "Open Files", run: () => this.open("files") },
      { label: "Settings", run: () => this.launch("settings") },
    ]);
  }
}

// chrome's own shortcuts would leave the simulation, so they are stopped. text editing shortcuts
// such as ctrl+backspace and ctrl+arrows stay native.
function blocksChrome(event: KeyboardEvent): boolean {
  if (/^F\d+$/.test(event.key)) return true;
  if (!event.ctrlKey && !event.metaKey) return false;
  const letter = event.key.length === 1 && !"acvxyz".includes(event.key.toLowerCase());
  return letter || ["Tab", "PageUp", "PageDown"].includes(event.key);
}
