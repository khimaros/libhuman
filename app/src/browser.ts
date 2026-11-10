// the simulated browser: tabs, history, an address bar, bookmarks, find, and zoom. pages come from
// sites.ts.

import { h, ICONS, middleClick, type Rng } from "./dom.js";
import type { App } from "./desktop.js";
import { log } from "./log.js";
import { renderSite } from "./sites.js";
import type { World } from "./world.js";

const HOMEPAGE = "search.example";
const LOAD_MIN_MS = 120;
const LOAD_MAX_MS = 480;
const ZOOM_STEP = 0.1;
const ZOOM_MIN = 0.5;
const ZOOM_MAX = 2;
const LAST_TAB_DIGIT = "9";
const BOOKMARKS: [string, string][] = [["Search", "search.example"], ["Mail", "mail.example"], ["Shop", "shop.example"], ["Bank", "bank.example"], ["Typing", "type.example"]];

interface Tab {
  history: string[];
  index: number;
  scroll: number;
  view?: HTMLElement;
}

// keeps every tab's page alive between switches, so half filled forms survive like in a real browser
export function makeBrowser(world: World, rng: Rng): App {
  const blank = (target = HOMEPAGE): Tab => ({ history: [target], index: 0, scroll: 0 });
  const tabs: Tab[] = [blank()];
  const closed: Tab[] = [];
  let current = tabs[0];
  let loading = 0;
  let zoom = 1;
  const tabBar = h("div", { class: "tabs" });
  const address = h("input", { class: "address", target: "browser:address", spellcheck: "false", "aria-label": "Address" });
  const page = h("div", { class: "page", tabindex: "-1" });
  const progress = h("div", { class: "progress", hidden: true });
  const url = () => current.history[current.index];

  const renderTabs = () => {
    tabBar.replaceChildren(...tabs.map((tab, index) => h("div", { class: `tab ${tab === current ? "current" : ""}`, ...middleClick(() => closeTab(tab)) },
      h("button", { class: "tab-title", target: `browser:tab:${index}`, onclick: () => select(tab) }, tab.history[tab.index].split("/")[0]),
      h("button", { class: "tab-close", target: `browser:tab-close:${index}`, "aria-label": "Close tab", onclick: () => closeTab(tab) }, ICONS.close))),
    h("button", { class: "tab-new", target: "browser:tab-new", "aria-label": "New tab", onclick: newTab }, "+"));
  };

  const show = () => {
    current.view ??= renderSite(url(), { world, navigate, openTab, reload: render });
    page.replaceChildren(current.view);
    page.scrollTop = current.scroll;
    if (document.activeElement !== address) address.value = url();
    renderTabs();
  };

  const render = () => {
    current.view = undefined;
    show();
  };

  // opens behind the current tab, and only the tab bar redraws so a half filled form survives
  const openTab = (target: string) => {
    tabs.push(blank(target));
    world.visited.add(target);
    log("tab_open", { url: target });
    renderTabs();
    world.changed();
  };

  // a short random load, so each page is a fresh stimulus the way a real one is
  const load = () => {
    const ticket = ++loading;
    progress.hidden = false;
    setTimeout(() => {
      if (ticket !== loading) return;
      progress.hidden = true;
      world.visited.add(url());
      log("page_load", { url: url() });
      render();
      world.changed();
    }, rng.int(LOAD_MIN_MS, LOAD_MAX_MS));
  };

  const navigate = (target: string) => {
    current.history = [...current.history.slice(0, current.index + 1), target];
    current.index++;
    current.scroll = 0;
    address.value = target;
    load();
  };

  const select = (tab: Tab) => {
    current.scroll = page.scrollTop;
    current = tab;
    address.value = url();
    show();
  };

  const newTab = () => {
    const tab = blank();
    tabs.push(tab);
    select(tab);
    focusAddress();
  };

  const closeTab = (tab: Tab) => {
    if (tabs.length === 1) return;
    const index = tabs.indexOf(tab);
    tabs.splice(index, 1);
    closed.push(tab);
    if (current === tab) {
      current = tabs[Math.max(index - 1, 0)];
      address.value = url();
    }
    show();
  };

  const reopenTab = () => {
    const tab = closed.pop();
    if (!tab) return;
    tabs.push(tab);
    select(tab);
  };

  const step = (delta: number) => {
    const next = current.index + delta;
    if (next < 0 || next >= current.history.length) return;
    current.index = next;
    current.scroll = 0;
    address.value = url();
    load();
  };

  const shiftTab = (delta: number) => select(tabs[(tabs.indexOf(current) + delta + tabs.length) % tabs.length]);

  const focusAddress = () => {
    address.focus();
    address.select();
  };

  const setZoom = (value: number) => {
    zoom = Math.round(Math.min(Math.max(value, ZOOM_MIN), ZOOM_MAX) * 10) / 10;
    page.style.zoom = String(zoom);
  };

  const find = makeFind(page);

  address.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      navigate(address.value.trim().replace(/^https?:\/\//, "").replace(/\/$/, ""));
      page.focus();
    }
    if (e.key === "Escape") {
      address.value = url();
      page.focus();
    }
  });
  address.addEventListener("focus", () => address.select());
  page.addEventListener("scroll", () => { current.scroll = page.scrollTop; }, { passive: true });

  const nav = (name: string, label: string, run: () => void) => h("button", { target: `browser:${name}`, "aria-label": name, onclick: run }, label);
  const toolbar = h("div", { class: "toolbar" }, nav("back", ICONS.back, () => step(-1)), nav("forward", ICONS.forward, () => step(1)), nav("reload", ICONS.reload, load), address);
  const bookmarks = h("div", { class: "bookmarks" }, BOOKMARKS.map(([label, target]) => h("button", {
    target: `browser:bookmark:${label}`, ...middleClick(() => openTab(target)),
    onclick: (e: Event) => { if ((e as MouseEvent).ctrlKey) openTab(target); else navigate(target); },
  }, label)));

  const ctrl: Record<string, () => void> = {
    t: newTab, w: () => closeTab(current), r: load, l: focusAddress, f: find.open,
    "=": () => setZoom(zoom + ZOOM_STEP), "+": () => setZoom(zoom + ZOOM_STEP), "-": () => setZoom(zoom - ZOOM_STEP), "0": () => setZoom(1),
    PageUp: () => shiftTab(-1), PageDown: () => shiftTab(1),
  };
  const alt: Record<string, () => void> = {
    ArrowLeft: () => step(-1), ArrowRight: () => step(1), d: focusAddress, Home: () => navigate(HOMEPAGE),
  };
  const plain: Record<string, () => void> = { F5: load, F6: focusAddress };

  const shortcut = (e: KeyboardEvent): (() => void) | undefined => {
    if (e.ctrlKey && e.key === "Tab") return () => shiftTab(e.shiftKey ? -1 : 1);
    if (e.ctrlKey && e.shiftKey) return e.key.toLowerCase() === "t" ? reopenTab : undefined;
    if (e.ctrlKey && /^[1-9]$/.test(e.key)) return () => select(tabs[e.key === LAST_TAB_DIGIT ? tabs.length - 1 : Math.min(Number(e.key), tabs.length) - 1]);
    if (e.ctrlKey) return ctrl[e.key];
    if (e.altKey) return alt[e.key];
    return plain[e.key];
  };

  render();
  load();
  return {
    body: h("div", { class: "browser" }, tabBar, toolbar, bookmarks, progress, find.bar, page), title: "Browser", width: 1100, height: 760,
    focus: () => page.focus(),
    key: (e) => {
      const action = shortcut(e);
      action?.();
      return action !== undefined;
    },
  };
}

// find in page. matches use the highlight api, so the page's own elements are never touched.
function makeFind(page: HTMLElement): { bar: HTMLElement; open(): void } {
  let matches: Range[] = [];
  let index = 0;
  const count = h("output", {});
  const input = h("input", { target: "browser:find", placeholder: "Find in page" });

  const search = (text: string): Range[] => {
    const walker = document.createTreeWalker(page, NodeFilter.SHOW_TEXT);
    const found: Range[] = [];
    while (text && walker.nextNode()) {
      const node = walker.currentNode;
      const value = (node.textContent ?? "").toLowerCase();
      for (let at = value.indexOf(text); at >= 0; at = value.indexOf(text, at + text.length)) {
        const range = new Range();
        range.setStart(node, at);
        range.setEnd(node, at + text.length);
        found.push(range);
      }
    }
    return found;
  };

  const show = () => {
    count.textContent = matches.length ? `${index + 1} of ${matches.length}` : "0 of 0";
    CSS.highlights.set("find", new Highlight(...matches));
    matches[index]?.startContainer.parentElement?.scrollIntoView({ block: "center" });
  };

  const move = (delta: number) => {
    if (matches.length) index = (index + delta + matches.length) % matches.length;
    show();
  };

  const close = () => {
    bar.hidden = true;
    CSS.highlights.delete("find");
    page.focus();
  };

  input.addEventListener("input", () => {
    matches = search(input.value.toLowerCase());
    index = 0;
    show();
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") move(e.shiftKey ? -1 : 1);
    if (e.key === "Escape") close();
  });
  const bar = h("div", { class: "find", hidden: true }, input, count, h("button", { target: "browser:find-close", "aria-label": "Close find", onclick: close }, ICONS.close));
  return {
    bar,
    open: () => {
      bar.hidden = false;
      input.focus();
      input.select();
    },
  };
}
