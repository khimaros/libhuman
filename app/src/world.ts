// the simulated machine's state. every surface reads and changes it, and tasks are complete when
// it reaches the right shape, so no surface needs to know about tasks.

export interface Mail {
  id: string;
  from: string;
  to: string;
  subject: string;
  body: string;
  folder: "inbox" | "sent" | "archive";
  read: boolean;
  flagged: boolean;
  replied: boolean;
}

export interface Product {
  id: string;
  name: string;
  category: string;
  price: number;
  stock: number;
  specs: Record<string, string>;
}

export interface Article {
  slug: string;
  title: string;
  summary: string;
  sections: { heading: string; paragraphs: string[] }[];
}

export interface Order {
  code: string;
  items: Map<string, number>;
  address: string;
}

export interface Transfer {
  payee: string;
  amount: string;
  reference: string;
  receipt: string;
}

export type Row = [date: string, category: string, item: string, amount: string];

export interface Card {
  id: string;
  title: string;
  label: string;
}

export interface ChatMessage {
  from: string;
  text: string;
}

export class World {
  files = new Map<string, string | null>();
  mail: Mail[] = [];
  products: Product[] = [];
  articles: Article[] = [];
  passages: string[] = [];
  cart = new Map<string, number>();
  orders: Order[] = [];
  transfers: Transfer[] = [];
  payees: string[] = [];
  visited = new Set<string>();
  typed = new Map<number, string>();
  sheet: Row[] = [];
  summary = "";
  chat: ChatMessage[] = [];
  testRuns = 0;
  testsPassed = false;
  policyAccepted = false;
  assets: string[] = [];
  marked = new Set<string>();
  changelog: string[] = [];
  policy: string[] = [];
  cards: Card[] = [];
  board = new Map<string, string>();
  settings = { dark: true, notifications: true, scale: 100, wallpaper: "blue" };
  private listeners: (() => void)[] = [];

  listen(listener: () => void): void {
    this.listeners.push(listener);
  }

  changed(): void {
    for (const listener of this.listeners) listener();
  }

  isDir(path: string): boolean {
    return this.files.has(path) && this.files.get(path) === null;
  }

  list(dir: string): string[] {
    const prefix = dir === "/" ? "/" : `${dir}/`;
    return [...this.files.keys()]
      .filter((path) => path.startsWith(prefix) && path !== prefix && !path.slice(prefix.length).includes("/"))
      .sort();
  }

  write(path: string, text: string): void {
    this.files.set(path, text);
    this.changed();
  }

  mkdir(path: string): void {
    this.files.set(path, null);
    this.changed();
  }

  remove(path: string): void {
    for (const key of [...this.files.keys()]) {
      if (key === path || key.startsWith(`${path}/`)) this.files.delete(key);
    }
    this.changed();
  }

  move(from: string, to: string): void {
    const target = this.isDir(to) ? `${to}/${baseName(from)}` : to;
    for (const [key, value] of [...this.files]) {
      if (key !== from && !key.startsWith(`${from}/`)) continue;
      this.files.delete(key);
      this.files.set(target + key.slice(from.length), value);
    }
    this.changed();
  }

  copy(from: string, to: string): void {
    const target = this.isDir(to) ? `${to}/${baseName(from)}` : to;
    for (const [key, value] of [...this.files]) {
      if (key === from || key.startsWith(`${from}/`)) this.files.set(target + key.slice(from.length), value);
    }
    this.changed();
  }

  send(to: string, subject: string, body: string, replyTo?: Mail): void {
    const id = `sent${this.mail.length}`;
    this.mail.push({ id, from: "me@work.example", to, subject, body, folder: "sent", read: true, flagged: false, replied: false });
    if (replyTo) replyTo.replied = true;
    this.changed();
  }
}

export function baseName(path: string): string {
  return path.slice(path.lastIndexOf("/") + 1);
}

export function parentDir(path: string): string {
  return path.slice(0, path.lastIndexOf("/")) || "/";
}

// resolve follows . and .. the way a shell does, relative to a working directory
export function resolvePath(cwd: string, path: string, home: string): string {
  const full = path === "~" || path.startsWith("~/") ? home + path.slice(1) : path.startsWith("/") ? path : `${cwd}/${path}`;
  const parts: string[] = [];
  for (const part of full.split("/")) {
    if (part === "..") parts.pop();
    else if (part && part !== ".") parts.push(part);
  }
  return `/${parts.join("/")}`;
}
