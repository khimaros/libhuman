// small helpers shared by every surface: element construction and seeded randomness.

// code points keep the source files ascii
export const ICONS = Object.fromEntries(Object.entries({
  back: 0x2190, chat: 0x25c9, close: 0xd7, edit: 0x270e, file: 0x25a1, flag: 0x2606, flagged: 0x2605, folder: 0x25a4, forward: 0x2192,
  globe: 0x25ce, maximize: 0x25a1, reload: 0x21bb, settings: 0x2699, sheet: 0x25a6, sort: 0x2195, up: 0x2191,
}).map(([name, point]) => [name, String.fromCodePoint(point)]));

type Attr = string | number | boolean | EventListener | undefined;
export type Child = Node | string | number | null | undefined | false;

// h builds an element. keys starting with "on" attach listeners, and "target" names the element
// in the capture log.
export function h<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  attrs: Record<string, Attr> = {},
  ...children: (Child | Child[])[]
): HTMLElementTagNameMap[K] {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === false) continue;
    if (key.startsWith("on")) el.addEventListener(key.slice(2), value as EventListener);
    else if (key === "target") el.dataset.target = String(value);
    else if (key === "class") el.className = String(value);
    else if (key === "value" || key === "checked") (el as unknown as Record<string, Attr>)[key] = value;
    else el.setAttribute(key, value === true ? "" : String(value));
  }
  el.append(...children.flat().filter((c): c is Node | string | number => c !== null && c !== undefined && c !== false).map((c) => (typeof c === "number" ? String(c) : c)));
  return el;
}

// listeners for a middle click. the press is cancelled, or chrome starts its autoscroll.
export function middleClick(run: () => void): { onmousedown: EventListener; onauxclick: EventListener } {
  const middle = (event: Event) => (event as MouseEvent).button === 1;
  return {
    onmousedown: (event) => { if (middle(event)) event.preventDefault(); },
    onauxclick: (event) => {
      if (!middle(event)) return;
      event.preventDefault();
      run();
    },
  };
}

export class Rng {
  constructor(private state: number) {}

  // mulberry32, so a seed reproduces a session on any machine
  next(): number {
    this.state = (this.state + 0x6d2b79f5) | 0;
    let t = Math.imul(this.state ^ (this.state >>> 15), 1 | this.state);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  }

  int(low: number, high: number): number {
    return low + Math.floor(this.next() * (high - low + 1));
  }

  pick<T>(items: readonly T[]): T {
    return items[this.int(0, items.length - 1)];
  }

  shuffle<T>(items: readonly T[]): T[] {
    const out = [...items];
    for (let i = out.length - 1; i > 0; i--) {
      const j = this.int(0, i);
      [out[i], out[j]] = [out[j], out[i]];
    }
    return out;
  }
}
