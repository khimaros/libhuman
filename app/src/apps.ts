// the desktop's smaller applications: the text editors, the spreadsheet, settings, and chat.

import { HOME } from "./data.js";
import { h, ICONS } from "./dom.js";
import type { App } from "./desktop.js";
import type { Row, World } from "./world.js";

const SHEET_COLUMNS = ["Date", "Category", "Item", "Amount"];

// the notes and code editors are one component: a titled file with a save action
export function makeEditor(world: World, kind: "notes" | "code", path?: string): App {
  const start = path ?? "";
  const name = h("input", { class: "filename", target: `${kind}:name`, placeholder: "file name", value: start ? start.replace(`${HOME}/`, "") : "" });
  const text = h("textarea", { class: `editor ${kind}`, target: `${kind}:text`, spellcheck: "false", value: start ? (world.files.get(start) ?? "") : "" });
  const status = h("span", { class: "status" });
  const fullPath = () => (name.value.startsWith("/") ? name.value : `${HOME}/${name.value.includes("/") || kind === "code" ? "" : "Documents/"}${name.value}`);
  const save = () => {
    if (!name.value.trim()) { status.textContent = "enter a file name"; name.focus(); return; }
    world.write(fullPath(), text.value);
    status.textContent = "saved";
  };
  const button = h("button", { target: `${kind}:save`, onclick: save }, "Save");
  text.addEventListener("input", () => { status.textContent = ""; });
  text.addEventListener("keydown", (e) => {
    if (e.key === "Tab") {
      e.preventDefault();
      text.setRangeText("    ", text.selectionStart, text.selectionEnd, "end");
    }
  });
  const body = h("div", { class: "editor-app" }, h("div", { class: "toolbar" }, name, button, status), text);
  return {
    body, title: kind === "code" ? "Code" : "Notes", width: 640, height: 480, focus: () => text.focus(),
    key: (e) => { if (e.ctrlKey && e.key === "s") { save(); return true; } return false; },
  };
}

export function makeSheet(world: World): App {
  const table = h("table", { class: "sheet" });
  const summary = h("input", { target: "sheet:summary", "aria-label": "Summary", value: world.summary, oninput: (e: Event) => { world.summary = (e.target as HTMLInputElement).value; world.changed(); } });
  const total = h("output", { class: "total" });

  const move = (row: number, column: number) => {
    table.querySelector<HTMLInputElement>(`[data-target="sheet:cell:${row}:${column}"]`)?.focus();
  };

  const cellKey = (event: KeyboardEvent, row: number, column: number) => {
    const steps: Record<string, [number, number]> = { ArrowUp: [-1, 0], ArrowDown: [1, 0], Enter: [1, 0], Tab: [0, event.shiftKey ? -1 : 1] };
    const step = steps[event.key];
    if (!step) return;
    event.preventDefault();
    move(row + step[0], column + step[1]);
  };

  const sortBy = (column: number) => {
    world.sheet.sort((a, b) => a[column].localeCompare(b[column], undefined, { numeric: true }));
    render();
    world.changed();
  };

  const cell = (row: number, column: number) => h("td", {}, h("input", {
    target: `sheet:cell:${row}:${column}`, value: world.sheet[row][column],
    oninput: (e: Event) => { world.sheet[row][column] = (e.target as HTMLInputElement).value; showTotal(); world.changed(); },
    onkeydown: (e: Event) => cellKey(e as KeyboardEvent, row, column),
  }));

  const showTotal = () => {
    total.textContent = `Sum of Amount: ${world.sheet.reduce((sum, row) => sum + (Number(row[3]) || 0), 0).toFixed(2)}`;
  };

  const render = () => {
    const head = h("tr", {}, SHEET_COLUMNS.map((label, column) => h("th", {}, h("button", { target: `sheet:sort:${label}`, onclick: () => sortBy(column) }, `${label} ${ICONS.sort}`))));
    table.replaceChildren(head, ...world.sheet.map((_, row) => h("tr", {}, [0, 1, 2, 3].map((column) => cell(row, column)))));
    showTotal();
  };

  const addRow = () => {
    world.sheet.push(["", "", "", ""] as Row);
    render();
    move(world.sheet.length - 1, 0);
  };

  render();
  const toolbar = h("div", { class: "toolbar" }, h("button", { target: "sheet:add-row", onclick: addRow }, "Add Row"), total, h("label", {}, "Summary ", summary));
  return { body: h("div", { class: "sheet-app" }, toolbar, h("div", { class: "sheet-scroll" }, table)), title: "Sheet", width: 860, height: 600 };
}

export function makeSettings(world: World): App {
  const toggle = (label: string, key: "dark" | "notifications") => h("label", { class: "row" }, label, h("input", {
    type: "checkbox", role: "switch", target: `settings:${key}`, checked: world.settings[key],
    onchange: (e: Event) => { world.settings[key] = (e.target as HTMLInputElement).checked; world.changed(); },
  }));
  const scale = h("input", { type: "range", min: 75, max: 150, step: 25, target: "settings:scale", value: world.settings.scale, oninput: (e: Event) => { world.settings.scale = Number((e.target as HTMLInputElement).value); world.changed(); } });
  const wallpaper = h("select", { target: "settings:wallpaper", onchange: (e: Event) => { world.settings.wallpaper = (e.target as HTMLSelectElement).value; world.changed(); } },
    ["blue", "green", "gray"].map((name) => h("option", { value: name }, name)));
  const body = h("div", { class: "settings" }, toggle("Dark mode", "dark"), toggle("Notifications", "notifications"), h("label", { class: "row" }, "Text size", scale), h("label", { class: "row" }, "Wallpaper", wallpaper));
  return { body, title: "Settings", width: 480, height: 340 };
}

export function makeChat(world: World): App {
  const list = h("div", { class: "chat-log" });
  const field = h("input", { target: "chat:message", placeholder: "Message" });
  const send = () => {
    if (!field.value.trim()) return;
    world.chat.push({ from: "me", text: field.value });
    field.value = "";
    world.changed();
  };
  field.addEventListener("keydown", (e) => { if (e.key === "Enter") send(); });
  const render = () => {
    list.replaceChildren(...world.chat.map((m) => h("p", { class: m.from === "me" ? "mine" : "" }, h("b", {}, m.from), " ", m.text)));
    list.scrollTop = list.scrollHeight;
  };
  world.listen(render);
  render();
  const body = h("div", { class: "chat" }, list, h("div", { class: "toolbar" }, field, h("button", { target: "chat:send", onclick: send }, "Send")));
  return { body, title: "Chat", width: 420, height: 460, focus: () => field.focus() };
}
