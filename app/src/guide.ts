// the exact actions for each step of each chain, listed in step order and shown one step at a time.
// a step ends the moment its result exists, so anything to read after opening a page belongs at the
// start of the next step. snags stay hidden: a line says what to do if one appears, not that it will.

import { type Params, SERVICES } from "./data.js";

const SUPER_KEYS = { browser: 1, terminal: 2, files: 3, notes: 4, code: 5, sheet: 6, settings: 7 };

type AppKey = keyof typeof SUPER_KEYS;

const title = (app: AppKey) => app[0].toUpperCase() + app.slice(1);
const superKey = (app: AppKey) => `Press Super+${SUPER_KEYS[app]} to open ${title(app)}.`;
const dock = (app: AppKey) => `Click the ${title(app)} icon in the dock at the bottom of the screen.`;
const address = (url: string) => `Press Ctrl+L, type ${url}, and press Enter.`;
const run = (command: string) => `Type this and press Enter: ${command}`;
const SEND = "Click Send.";
const REPLY = ["Click Reply. To and Subject are already filled in.", "Click the Message box and type your answer.", SEND];

function saveNote(name: string, text: string): string[] {
  return [
    superKey("notes"),
    `Click the file name box, press Ctrl+A, and type ${name}`,
    `Click the large text area, press Ctrl+A, and type ${text}.`,
    "Press Ctrl+S. The word saved appears beside the Save button.",
  ];
}

function compose(to: string, subject: string, message: string): string[] {
  return [
    superKey("browser"),
    address("mail.example"),
    "Click Compose.",
    `Click the To box and type ${to}`,
    `Click the Subject box and type ${subject}.`,
    `Click the Message box and type ${message}.`,
    SEND,
  ];
}

function orderSteps(): string[][] {
  return [
    [dock("browser"), address("mail.example"), "In the Inbox, click the email titled Supplies for the new desks."],
    [
      "Read the email: it lists the items, how many of each, and the ship to address.",
      "Press Ctrl+T to open a new tab, then press Ctrl+L, type shop.example, and press Enter.",
      "Click the first item's name. If the page says Sold out, do what the email says for that case.",
      "Click the quantity box, set it to the number wanted, and click Add to Cart.",
      "Click Supply Depot at the top left, and do the same for the second item.",
    ],
    [
      "Click Cart at the top right, and then click Checkout.",
      "Press Ctrl+1 to read the address in the email, and press Ctrl+2 to come back.",
      "Click the Ship to box and type the address.",
      "Click the I accept the terms checkbox, and click Place Order.",
    ],
    [
      "Remember the order code on the Thank you page.",
      "Press Ctrl+W to close this tab. The email is back on screen.",
      ...REPLY.map((line) => line.replace("your answer", "the order code")),
    ],
  ];
}

function researchSteps({ article, fact, recipient }: Params["research"]): string[][] {
  return [
    [
      dock("browser"),
      address("search.example"),
      `Click the Search box, type ${article}, and press Enter.`,
      `Click the result titled ${article}.`,
    ],
    [
      `Scroll down with the mouse wheel to the History section, and find the year it was ${fact}.`,
      ...saveNote("research.txt", "the year"),
    ],
    compose(recipient, "Research note", `2 or 3 sentences of your own about the ${article}`),
  ];
}

function invoiceSteps(): string[][] {
  return [
    [dock("browser"), address("mail.example"), "In the Inbox, click the email titled Invoice from, followed by a company name."],
    [
      "Read the Payee, Amount, and Reference in the email.",
      "Press Ctrl+T to open a new tab, then press Ctrl+L, type bank.example, and press Enter.",
      "Click New Transfer.",
      "Click the From list and choose Checking 4471.",
      "Click the Payee list and choose the payee. Press Ctrl+1 to reread the email, and Ctrl+2 to come back.",
      "Click the Amount box and type the amount, without the dollar sign.",
      "Click the Reference box and type the reference as the email shows it.",
      "Click Send Transfer. If a red message appears, change what it asks for and click Send Transfer again.",
    ],
    [
      "Remember the receipt number on the Transfer complete page.",
      "Press Ctrl+W to close this tab.",
      ...saveNote("receipt.txt", "the receipt number"),
    ],
    [superKey("terminal"), "Type this with the receipt number in place of RECEIPT, and press Enter: echo RECEIPT >> ~/ledger.txt"],
  ];
}

function triageSteps(): string[][] {
  return [
    [
      dock("browser"),
      address("mail.example"),
      "Click an email from Newsletter titled Weekly digest.",
      "Click Archive. You return to the Inbox.",
      "Do the same for all 6 Newsletter emails.",
    ],
    [
      "Stay on the Inbox. Find the emails from Billing titled Statement.",
      "Click the flag icon at the left of each one, all 6 of them.",
    ],
    ["Click an email titled Quick question.", ...REPLY, "Do the same for all 3 Quick question emails."],
  ];
}

function deploySteps(): string[][] {
  const [first, ...others] = SERVICES;
  return [
    [superKey("terminal"), run("cd ~/projects/api/logs"), run("grep -c ERROR app.log > ~/errors.txt"), run("cat ~/errors.txt")],
    [
      run(`grep ERROR app.log | grep -c ${first}`),
      "The number printed is that service's error count.",
      `Do the same for ${others.join(", ")}. Press the Up arrow to bring back the last command and edit it.`,
      ...compose("ops@work.example", "Failed deploy", "the name of the service with the highest count"),
    ],
    [superKey("terminal"), run("mkdir archive"), run("mv app.log archive")],
  ];
}

function codefixSteps(): string[][] {
  return [
    [superKey("terminal"), run("cd ~/projects/calc"), run("make")],
    [
      run("edit stats.py"),
      "Code opens the file. In the mean function, delete the + 1 at the end of the return line.",
      "Press Ctrl+S.",
      superKey("terminal"),
      run("make"),
      "If test_over_limit fails: press Super+5, change > to >= in over_limit, press Ctrl+S, press Super+2, and run make.",
      "The step ends when make prints 2 passed.",
    ],
  ];
}

function tidySteps(): string[][] {
  return [
    [superKey("terminal"), run("mkdir ~/Pictures/Photos"), run("mv ~/Downloads/*.jpg ~/Pictures/Photos")],
    [
      dock("files"),
      "Click Downloads in the sidebar.",
      "Right click report_final(2).pdf and click Rename.",
      "Press Ctrl+A, type report.pdf, and press Enter.",
    ],
    ["Click cache1.tmp.", "Hold Ctrl and click cache2.tmp, then let go of Ctrl.", "Press the Delete key."],
    [superKey("settings"), "Click the Notifications switch."],
  ];
}

function compareSteps({ a, b, minBattery }: Params["compare"]): string[][] {
  return [
    [
      dock("browser"),
      address("shop.example"),
      `Scroll down with the mouse wheel and click ${a}.`,
      "Press Alt+Left to go back.",
      `Scroll down with the mouse wheel and click ${b}.`,
    ],
    [superKey("notes"), "Press Super+Left to fill the left half of the screen.", superKey("browser"), "Press Super+Right to fill the right half."],
    [
      `In Browser, read the price and Battery of ${b}.`,
      `Press Alt+Left, click ${a}, and read its price and Battery.`,
      `Pick the cheaper one with at least ${minBattery} hours of battery.`,
      ...saveNote("compare.txt", "its full product name"),
    ],
  ];
}

function sheetSteps({ fixItem, fixAmount }: Params["sheet"]): string[][] {
  return [
    [dock("browser"), address("mail.example"), "In the Inbox, click the email titled October expenses."],
    [
      "Read the 5 new rows and the total in the email. Press Alt+Tab to switch between it and Sheet.",
      superKey("sheet"),
      "Click Add Row. The cursor lands in the new row's Date cell.",
      "Type the date, press Tab, type the category, press Tab, type the item, press Tab, and type the amount.",
      "Do the same for all 5 rows.",
      `Scroll with the mouse wheel to the row for ${fixItem}. Click its Amount cell, press Ctrl+A, and type ${fixAmount}.`,
    ],
    [
      "Click the Category column heading to sort.",
      "Click the Summary box at the top of Sheet.",
      "Type the total from the email, without the dollar sign.",
    ],
  ];
}

function scrollSteps({ assets }: Params["scroll"]): string[][] {
  return [
    [dock("browser"), address("docs.example/policy"), "Scroll to the bottom with the mouse wheel.", "Click Accept."],
    [
      address("docs.example/inventory"),
      "Scroll with the mouse wheel, and click Mark beside each of these, in order:",
      ...assets,
    ],
    [
      address("docs.example/changelog"),
      "Scroll to the very bottom with the mouse wheel. The last line is the oldest version.",
      ...saveNote("version.txt", "that version, such as v41.0.3"),
    ],
  ];
}

function sortSteps(): string[][] {
  const drop = "press and hold the left mouse button on it, move it onto";
  return [
    [
      dock("browser"),
      address("board.example"),
      `For each card labeled bug: ${drop} the Doing column, and release.`,
      "Leave docs cards in place for now.",
    ],
    [`For each card labeled docs: ${drop} the Done column, and release.`, "Leave the bug cards where they are."],
    [
      dock("files"),
      "Click Inbox in the sidebar.",
      `For each file: ${drop} its folder icon, and release.`,
      "Names ending .jpg go in Photos, report files in Reports, and receipt files in Receipts.",
    ],
    [
      "Press and hold on the Files title bar, move the pointer to the left edge of the screen, and release.",
      superKey("terminal"),
      "Press and hold on the Terminal title bar, move the pointer to the right edge of the screen, and release.",
    ],
  ];
}

function transcribeSteps(): string[][] {
  const type = ["Click the large box under the passage, and type the whole passage as shown. Paste is turned off.", "Click Submit."];
  return [
    [dock("browser"), address("type.example"), ...type],
    ["Passage 2 is on screen now.", ...type],
    ["Passage 3 is code. Press Enter for each new line, and Tab for each indent.", ...type],
  ];
}

export function makeGuide(params: Params): Record<string, string[][]> {
  return {
    order: orderSteps(),
    research: researchSteps(params.research),
    invoice: invoiceSteps(),
    triage: triageSteps(),
    deploy: deploySteps(),
    codefix: codefixSteps(),
    tidy: tidySteps(),
    compare: compareSteps(params.compare),
    sheet: sheetSteps(params.sheet),
    scroll: scrollSteps(params.scroll),
    sort: sortSteps(),
    transcribe: transcribeSteps(),
  };
}
