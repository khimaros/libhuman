// a scripted shell over the simulated filesystem, with enough of a real one to keep typing habits
// intact: pipes, redirects, history, tab completion, and the usual line editing keys.

import { h } from "./dom.js";
import { HOME } from "./data.js";
import type { App } from "./desktop.js";
import { baseName, parentDir, resolvePath, type World } from "./world.js";

const MAX_OUTPUT_LINES = 500;
const DEFAULT_LINES = 10;
const PROMPT = "me@box";

type Result = { out: string; err?: boolean };
type Command = (args: string[], input: string) => Result;

export function makeTerminal(world: World, runTests: () => string, openEditor: (path: string) => void, exit: () => void): App {
  let cwd = HOME;
  const history: string[] = [];
  let historyIndex = 0;
  let killed = "";
  let searching = false;
  const output = h("pre", { class: "output" });
  const promptEl = h("span", { class: "prompt" });
  const line = h("input", { class: "line", target: "terminal:line", spellcheck: "false", autocomplete: "off" });
  const body = h("div", { class: "terminal", onclick: () => { if (!getSelection()?.toString()) line.focus(); } }, output, h("div", { class: "input-row" }, promptEl, line));

  const shown = (path: string) => (path === HOME ? "~" : path.startsWith(`${HOME}/`) ? `~${path.slice(HOME.length)}` : path);
  const setPrompt = () => { promptEl.textContent = `${PROMPT}:${shown(cwd)}$ `; };
  const abs = (path: string) => resolvePath(cwd, path, HOME);

  const print = (text: string) => {
    output.textContent += text;
    const lines = output.textContent?.split("\n") ?? [];
    if (lines.length > MAX_OUTPUT_LINES) output.textContent = lines.slice(-MAX_OUTPUT_LINES).join("\n");
    body.scrollTop = body.scrollHeight;
  };

  const readFile = (path: string): string | null => {
    const text = world.files.get(abs(path));
    return text === undefined || text === null ? null : text;
  };

  const eachFile = (name: string, args: string[], input: string, run: (text: string) => string): Result => {
    if (args.length === 0) return { out: run(input) };
    let out = "";
    for (const arg of args) {
      const text = readFile(arg);
      if (text === null) return { out: `${name}: ${arg}: No such file or directory\n`, err: true };
      out += run(text);
    }
    return { out };
  };

  const grep: Command = (args, input) => {
    const flags = args.filter((a) => a.startsWith("-")).join("");
    const [pattern, ...paths] = args.filter((a) => !a.startsWith("-"));
    if (!pattern) return { out: "usage: grep [-civ] pattern [file]\n", err: true };
    const needle = flags.includes("i") ? pattern.toLowerCase() : pattern;
    return eachFile("grep", paths, input, (text) => {
      const hits = text.split("\n").filter((l) => l && (flags.includes("i") ? l.toLowerCase() : l).includes(needle) !== flags.includes("v"));
      return flags.includes("c") ? `${hits.length}\n` : hits.map((l) => `${l}\n`).join("");
    });
  };

  const ends = (name: string, take: (lines: string[], count: number) => string[]): Command => (args, input) => {
    const flag = args.indexOf("-n");
    const count = flag >= 0 ? Number(args[flag + 1]) : DEFAULT_LINES;
    const paths = args.filter((_, i) => flag < 0 || (i !== flag && i !== flag + 1));
    return eachFile(name, paths, input, (text) => take(text.trimEnd().split("\n"), count).map((l) => `${l}\n`).join(""));
  };

  const pathing = (name: string, run: (from: string, to: string) => void): Command => (args) => {
    const paths = args.filter((a) => !a.startsWith("-"));
    if (paths.length < 2) return { out: `${name}: missing operand\n`, err: true };
    const sources = paths.slice(0, -1);
    const to = abs(paths[paths.length - 1]);
    if (sources.length > 1 && !world.isDir(to)) return { out: `${name}: target '${paths[paths.length - 1]}' is not a directory\n`, err: true };
    const missing = sources.find((from) => !world.files.has(abs(from)));
    if (missing) return { out: `${name}: ${missing}: No such file or directory\n`, err: true };
    for (const from of sources) run(abs(from), to);
    return { out: "" };
  };

  // like a shell, a glob with no match stays as typed, so the command reports the error itself
  const expand = (word: string): string[] => {
    if (!/[*?]/.test(word)) return [word];
    const slash = word.lastIndexOf("/");
    const prefix = word.slice(0, slash + 1);
    const pattern = new RegExp(`^${word.slice(slash + 1).replace(/[.+^${}()|[\]\\]/g, "\\$&").replaceAll("*", ".*").replaceAll("?", ".")}$`);
    const names = world.list(abs(prefix || ".")).map(baseName).filter((name) => pattern.test(name) && !name.startsWith("."));
    return names.length ? names.map((name) => prefix + name) : [word];
  };

  const words = (text: string): string[] => (text.trim().match(/"[^"]*"|'[^']*'|\S+/g) ?? [""]).flatMap((token) => (/^["']/.test(token) ? [token.slice(1, -1)] : expand(token)));

  const commands: Record<string, Command> = {
    pwd: () => ({ out: `${cwd}\n` }),
    clear: () => { output.textContent = ""; return { out: "" }; },
    echo: (args) => ({ out: `${args.join(" ")}\n` }),
    history: () => ({ out: history.map((c, i) => `${String(i + 1).padStart(4)}  ${c}\n`).join("") }),
    ls: (args) => {
      const target = abs(args.find((a) => !a.startsWith("-")) ?? ".");
      if (!world.isDir(target)) return { out: `ls: ${target}: No such file or directory\n`, err: true };
      return { out: world.list(target).map((p) => baseName(p) + (world.isDir(p) ? "/" : "")).join("  ") + "\n" };
    },
    cd: ([path = "~"]) => {
      const target = abs(path);
      if (!world.isDir(target)) return { out: `cd: ${path}: No such file or directory\n`, err: true };
      cwd = target;
      return { out: "" };
    },
    cat: (args, input) => eachFile("cat", args, input, (text) => text),
    grep,
    head: ends("head", (lines, count) => lines.slice(0, count)),
    tail: ends("tail", (lines, count) => lines.slice(-count)),
    wc: (args, input) => eachFile("wc", args.filter((a) => !a.startsWith("-")), input, (text) => `${text.split("\n").length - 1}\n`),
    sort: (args, input) => eachFile("sort", args, input, (text) => text.trimEnd().split("\n").sort().map((l) => `${l}\n`).join("")),
    uniq: (args, input) => eachFile("uniq", args.filter((a) => !a.startsWith("-")), input, (text) => {
      const counts = new Map<string, number>();
      for (const l of text.trimEnd().split("\n")) counts.set(l, (counts.get(l) ?? 0) + 1);
      return [...counts].map(([l, n]) => (args.includes("-c") ? `${String(n).padStart(7)} ${l}\n` : `${l}\n`)).join("");
    }),
    mkdir: (args) => { for (const a of args.filter((x) => !x.startsWith("-"))) world.mkdir(abs(a)); return { out: "" }; },
    touch: (args) => { for (const a of args) if (!world.files.has(abs(a))) world.write(abs(a), ""); return { out: "" }; },
    rm: (args) => { for (const a of args.filter((x) => !x.startsWith("-"))) world.remove(abs(a)); return { out: "" }; },
    mv: pathing("mv", (from, to) => world.move(from, to)),
    cp: pathing("cp", (from, to) => world.copy(from, to)),
    exit: () => { exit(); return { out: "" }; },
    edit: ([path]) => { openEditor(abs(path ?? "untitled.txt")); return { out: "" }; },
    make: () => (cwd.endsWith("/calc") ? { out: runTests() } : { out: "make: *** No targets specified and no makefile found.  Stop.\n", err: true }),
  };

  const runOne = (text: string, input: string): Result => {
    const [name, ...args] = words(text);
    const command = commands[name];
    return command ? command(args, input) : { out: `${name}: command not found\n`, err: true };
  };

  const execute = (text: string) => {
    const redirect = text.match(/^(.*?)(>>?)\s*(\S+)\s*$/);
    let piped: Result = { out: "" };
    for (const stage of (redirect ? redirect[1] : text).split("|")) piped = runOne(stage, piped.out);
    if (!redirect || piped.err) return print(piped.out);
    const path = abs(redirect[3]);
    world.write(path, (redirect[2] === ">>" ? (world.files.get(path) ?? "") : "") + piped.out);
  };

  const complete = () => {
    const words = line.value.split(" ");
    const word = words[words.length - 1];
    const dir = word.includes("/") ? abs(parentDir(word) || "/") : cwd;
    const stem = baseName(word);
    const names = world.list(dir).map(baseName).filter((n) => n.startsWith(stem));
    if (names.length === 0) return;
    if (names.length > 1) return print(`${names.join("  ")}\n`);
    const prefix = word.includes("/") ? word.slice(0, word.lastIndexOf("/") + 1) : "";
    words[words.length - 1] = prefix + names[0] + (world.isDir(`${dir}/${names[0]}`) ? "/" : " ");
    line.value = words.join(" ");
  };

  const recall = (step: number) => {
    historyIndex = Math.min(Math.max(historyIndex + step, 0), history.length);
    line.value = history[historyIndex] ?? "";
  };

  const submit = () => {
    const text = line.value;
    print(`${promptEl.textContent}${text}\n`);
    line.value = "";
    if (text.trim()) {
      history.push(text);
      execute(text);
    }
    historyIndex = history.length;
    setPrompt();
  };

  const cursor = () => line.selectionStart ?? 0;
  const moveTo = (at: number) => line.setSelectionRange(at, at);

  const wordEnd = (from: number) => from + (line.value.slice(from).match(/^\s*\S+/)?.[0].length ?? line.value.length - from);
  const wordStart = (from: number) => line.value.slice(0, from).replace(/\S+\s*$/, "").length;

  // removes a span of the line, keeping it for ctrl+y
  const kill = (start: number, end: number) => {
    killed = line.value.slice(start, end);
    line.value = line.value.slice(0, start) + line.value.slice(end);
    moveTo(start);
  };

  const interrupt = () => {
    print(`${promptEl.textContent}${line.value}^C\n`);
    line.value = "";
    endSearch();
  };

  const endSearch = () => {
    searching = false;
    setPrompt();
  };

  const startSearch = () => {
    searching = true;
    line.value = "";
    promptEl.textContent = "(reverse-i-search)`': ";
  };

  const searchKey = (event: KeyboardEvent): boolean => {
    if (!searching) return false;
    if (event.key === "Enter") {
      const found = history.findLast((text) => text.includes(line.value));
      endSearch();
      line.value = found ?? "";
      submit();
      return true;
    }
    if (event.key === "Escape") { line.value = ""; endSearch(); return true; }
    return false;
  };

  const ctrlKeys: Record<string, () => void> = {
    a: () => moveTo(0),
    e: () => moveTo(line.value.length),
    b: () => moveTo(Math.max(cursor() - 1, 0)),
    f: () => moveTo(cursor() + 1),
    h: () => kill(Math.max(cursor() - 1, 0), cursor()),
    k: () => kill(cursor(), line.value.length),
    u: () => kill(0, cursor()),
    w: () => kill(wordStart(cursor()), cursor()),
    y: () => line.setRangeText(killed, cursor(), cursor(), "end"),
    d: () => { if (line.value) kill(cursor(), cursor() + 1); else exit(); },
    l: () => { output.textContent = ""; },
    c: interrupt,
    p: () => recall(-1),
    n: () => recall(1),
    r: startSearch,
  };
  const altKeys: Record<string, () => void> = {
    b: () => moveTo(wordStart(cursor())),
    f: () => moveTo(wordEnd(cursor())),
    d: () => kill(cursor(), wordEnd(cursor())),
    Backspace: () => kill(wordStart(cursor()), cursor()),
  };
  const plainKeys: Record<string, () => void> = { Enter: submit, Tab: complete, ArrowUp: () => recall(-1), ArrowDown: () => recall(1) };

  line.addEventListener("keydown", (event) => {
    if (searchKey(event)) return event.preventDefault();
    if (event.ctrlKey && event.shiftKey) return;
    const action = (event.ctrlKey ? ctrlKeys : event.altKey ? altKeys : plainKeys)[event.key];
    if (action) {
      event.preventDefault();
      action();
    }
  });
  setPrompt();
  return {
    body, title: "Terminal", width: 820, height: 500, focus: () => line.focus(),
    // the shell owns ctrl+letter, as it does in a real terminal, so ctrl+w must not close the window
    key: (e) => {
      if (e.ctrlKey && e.shiftKey && e.key.toLowerCase() === "c") {
        document.execCommand("copy");
        return true;
      }
      return e.ctrlKey && !e.shiftKey && !e.altKey && e.key.length === 1;
    },
  };
}
