// the file manager.

import { HOME } from "./data.js";
import { h, ICONS } from "./dom.js";
import type { App, Desktop } from "./desktop.js";
import { pointerDrag } from "./drag.js";
import { baseName, parentDir, type World } from "./world.js";

const SIDEBAR = ["Documents", "Downloads", "Inbox", "Pictures", "projects"];
const FILE_WIDTH = 110;

// shared between windows, so a copy in one can be pasted in another
let clipboard: { paths: string[]; cut: boolean } | null = null;

function copyName(world: World, dir: string, name: string): string {
  if (!world.files.has(`${dir}/${name}`)) return `${dir}/${name}`;
  const dot = name.lastIndexOf(".");
  const [stem, extension] = dot > 0 ? [name.slice(0, dot), name.slice(dot)] : [name, ""];
  return `${dir}/${stem} (copy)${extension}`;
}

class FilesApp {
  private dir = HOME;
  private shown = "";
  private selected = new Set<string>();
  private anchor = "";
  private dragging = false;
  private afterDrag = false;
  private pathBar = h("div", { class: "pathbar" });
  private grid = h("div", { class: "file-grid", "data-drop": HOME });
  private sidebar = h("aside", { class: "sidebar" });
  body = h("div", { class: "files" }, this.sidebar, h("div", { class: "file-main" }, this.pathBar, this.grid));

  constructor(private world: World, private desktop: Desktop, private openFile: (path: string) => void) {
    this.body.addEventListener("contextmenu", (e) => this.menu(e, ""));
    this.grid.addEventListener("click", (e) => { if (e.target === this.grid) this.select(new Set()); });
    world.listen(() => this.refresh());
    this.render();
  }

  // only a change in this folder redraws, as replacing a button mid click would lose the click
  private refresh(): void {
    if (this.dragging || this.body.querySelector(".rename")) return;
    if (this.world.list(this.dir).join("\n") !== this.shown) this.render();
  }

  private go(path: string): void {
    this.dir = path;
    this.selected = new Set();
    this.render();
  }

  private open(path: string): void {
    if (this.world.isDir(path)) this.go(path);
    else this.openFile(path);
  }

  private select(paths: Set<string>): void {
    this.selected = paths;
    for (const el of this.grid.querySelectorAll<HTMLElement>(".file")) el.classList.toggle("selected", paths.has(el.dataset.path ?? ""));
  }

  private removeSelected(): void {
    for (const path of this.selected) this.world.remove(path);
    this.selected = new Set();
  }

  private rename(path: string): void {
    const field = h("input", { class: "rename", target: "files:rename", value: baseName(path) });
    let finished = false;
    const finish = (save: boolean) => {
      if (finished) return;
      finished = true;
      if (save && field.value && field.value !== baseName(path)) this.world.move(path, `${parentDir(path)}/${field.value}`);
      this.render();
    };
    field.addEventListener("keydown", (e) => {
      if (e.key === "Enter") finish(true);
      if (e.key === "Escape") finish(false);
    });
    field.addEventListener("blur", () => finish(true));
    this.grid.querySelector(`[data-path="${CSS.escape(path)}"] span`)?.replaceWith(field);
    field.select();
    field.focus();
  }

  private newFolder(): void {
    let path = `${this.dir}/New Folder`;
    for (let number = 2; this.world.files.has(path); number++) path = `${this.dir}/New Folder ${number}`;
    this.world.mkdir(path);
    this.render();
    this.rename(path);
  }

  private menu(event: MouseEvent, path: string): void {
    event.preventDefault();
    event.stopPropagation();
    if (path && !this.selected.has(path)) this.select(new Set([path]));
    const items = path
      ? [{ label: "Open", run: () => this.open(path) }, { label: "Rename", run: () => this.rename(path) }, { label: "Copy", run: () => this.toClipboard(false) }, { label: "Delete", run: () => this.removeSelected() }]
      : [{ label: "New Folder", run: () => this.newFolder() }, { label: "Paste", run: () => this.paste() }];
    this.desktop.showMenu(event.clientX, event.clientY, items);
  }

  private click(event: MouseEvent, path: string): void {
    if (this.afterDrag) {
      this.afterDrag = false;
      return;
    }
    if (event.shiftKey && this.anchor) {
      const all = this.world.list(this.dir);
      const [low, high] = [all.indexOf(this.anchor), all.indexOf(path)].sort((a, b) => a - b);
      return this.select(new Set(all.slice(low, high + 1)));
    }
    this.anchor = path;
    if (!event.ctrlKey) return this.select(new Set([path]));
    const next = new Set(this.selected);
    if (!next.delete(path)) next.add(path);
    this.select(next);
  }

  private drop(target: HTMLElement | null): void {
    this.dragging = false;
    this.afterDrag = true;
    const to = target?.dataset.drop;
    if (to) {
      for (const path of this.selected) {
        if (path !== to && parentDir(path) !== to && !to.startsWith(`${path}/`)) this.world.move(path, to);
      }
    }
    this.selected = new Set();
    this.render();
  }

  private press(event: PointerEvent, path: string): void {
    if (event.button !== 0) return;
    pointerDrag(event, {
      begin: () => {
        this.dragging = true;
        if (!this.selected.has(path)) this.select(new Set([path]));
      },
      label: () => (this.selected.size > 1 ? `${this.selected.size} items` : baseName(path)),
      detail: () => ({ paths: [...this.selected] }),
      drop: (target) => this.drop(target),
    });
  }

  private item(path: string): HTMLElement {
    const isDir = this.world.isDir(path);
    return h("div", {
      class: `file ${this.selected.has(path) ? "selected" : ""}`, target: `files:item:${baseName(path)}`, "data-path": path, "data-drop": isDir ? path : undefined,
      onpointerdown: (e: Event) => this.press(e as PointerEvent, path),
      onclick: (e: Event) => this.click(e as MouseEvent, path),
      ondblclick: () => this.open(path),
      oncontextmenu: (e: Event) => this.menu(e as MouseEvent, path),
    }, h("b", {}, isDir ? ICONS.folder : ICONS.file), h("span", {}, baseName(path)));
  }

  private render(): void {
    this.sidebar.replaceChildren(...["", ...SIDEBAR].map((name) => {
      const path = name ? `${HOME}/${name}` : HOME;
      return h("button", { class: path === this.dir ? "current" : "", target: `files:side:${name || "Home"}`, "data-drop": path, onclick: () => this.go(path) }, name || "Home");
    }));
    const parts = this.dir.slice(HOME.length).split("/").filter(Boolean);
    this.pathBar.replaceChildren(
      h("button", { target: "files:up", "aria-label": "Up", disabled: this.dir === HOME, onclick: () => this.up() }, ICONS.up),
      h("span", {}, ["Home", ...parts].join(" / ")),
      h("button", { target: "files:new-folder", onclick: () => this.newFolder() }, "New Folder"),
    );
    this.grid.dataset.drop = this.dir;
    const paths = this.world.list(this.dir);
    this.shown = paths.join("\n");
    this.grid.replaceChildren(...paths.map((path) => this.item(path)));
  }

  private up(): void {
    if (this.dir !== HOME) this.go(parentDir(this.dir));
  }

  private toClipboard(cut: boolean): void {
    clipboard = { paths: [...this.selected], cut };
  }

  private paste(): void {
    if (!clipboard) return;
    for (const path of clipboard.paths) {
      if (clipboard.cut) this.world.move(path, this.dir);
      else this.world.copy(path, copyName(this.world, this.dir, baseName(path)));
    }
    if (clipboard.cut) clipboard = null;
  }

  private stepSelection(delta: number): void {
    const all = this.world.list(this.dir);
    if (all.length === 0) return;
    const from = this.anchor ? all.indexOf(this.anchor) : -1;
    this.anchor = all[Math.min(Math.max(from + delta, 0), all.length - 1)];
    this.select(new Set([this.anchor]));
  }

  private shortcut(e: KeyboardEvent): (() => void) | undefined {
    const only = this.selected.size === 1 ? [...this.selected][0] : "";
    const columns = Math.max(Math.floor(this.grid.clientWidth / FILE_WIDTH), 1);
    if (e.ctrlKey && e.shiftKey) return e.key.toLowerCase() === "n" ? () => this.newFolder() : undefined;
    if (e.ctrlKey) {
      const keys: Record<string, () => void> = {
        a: () => this.select(new Set(this.world.list(this.dir))),
        c: () => this.toClipboard(false),
        x: () => this.toClipboard(true),
        v: () => this.paste(),
      };
      return keys[e.key];
    }
    if (e.altKey) return e.key === "ArrowUp" ? () => this.up() : undefined;
    const keys: Record<string, () => void> = {
      Backspace: () => this.up(),
      Delete: () => this.removeSelected(),
      F2: () => { if (only) this.rename(only); },
      Enter: () => { if (only) this.open(only); },
      ArrowLeft: () => this.stepSelection(-1),
      ArrowRight: () => this.stepSelection(1),
      ArrowUp: () => this.stepSelection(-columns),
      ArrowDown: () => this.stepSelection(columns),
    };
    return keys[e.key];
  }

  key(event: KeyboardEvent): boolean {
    if ((event.target as Element).closest("input")) return false;
    const action = this.shortcut(event);
    action?.();
    return action !== undefined;
  }
}

export function makeFiles(world: World, desktop: Desktop, openFile: (path: string) => void): App {
  const files = new FilesApp(world, desktop, openFile);
  return { body: files.body, title: "Files", width: 760, height: 480, key: (e) => files.key(e) };
}
