"""how to complete each chain. solvers state what to do, and the app decides how it is done."""

HOME = "/home/me"
SUMMARY = "It is an old regional landmark with a long and well documented past. Most of its story is about repairs."
TERMINAL = "terminal"


def order(app):
    wanted = app.params("order")
    app.go("mail.example/read/order")
    for product, count in wanted["wanted"]:
        app.go(f"shop.example/p/{product}")
        app.fill("shop:quantity", str(count))
        app.click("shop:add")
    app.go("shop.example/cart")
    app.click_and_settle("shop:checkout")
    app.fill("shop:address", wanted["address"])
    app.click("shop:terms")
    app.click_and_settle("shop:place")
    code = app.text("#order-code")
    app.go("mail.example/read/order")
    app.click_and_settle("mail:reply")
    app.fill("mail:body", f"The order code is {code}.")
    app.click_and_settle("mail:send")


def research(app):
    wanted = app.params("research")
    app.go(f"search.example/?q={wanted['article'].split()[0]}")
    slug = wanted["article"].lower().replace(" ", "-")
    app.click_and_settle(f"link:wiki.example/{slug}")
    app.note("research.txt", wanted["year"])
    app.mail(wanted["recipient"], "summary", SUMMARY)


def invoice(app):
    wanted = app.params("invoice")
    app.go("mail.example/read/invoice")
    app.go("bank.example/transfer")
    app.select("bank:from", "Checking 4471")
    app.select("bank:payee", wanted["payee"])
    app.fill("bank:amount", wanted["amount"])
    app.fill("bank:reference", wanted["rawRef"])
    app.click("bank:submit")
    app.fill("bank:reference", wanted["reference"])
    app.click_and_settle("bank:submit")
    receipt = app.text("#receipt")
    app.note("receipt.txt", receipt)
    app.run(f"echo {receipt} >> ~/ledger.txt")


def triage(app):
    wanted = app.params("triage")
    for mail in wanted["archive"]:
        app.go(f"mail.example/read/{mail}")
        app.click_and_settle("mail:archive")
    for mail in wanted["flag"]:
        app.go(f"mail.example/read/{mail}")
        app.click("mail:flag")
    for mail in wanted["reply"]:
        app.go(f"mail.example/read/{mail}")
        app.click_and_settle("mail:reply")
        app.fill("mail:body", "yes")
        app.click_and_settle("mail:send")


def deploy(app):
    app.run("cd ~/projects/api/logs")
    app.run("grep -c ERROR app.log > ~/errors.txt")
    app.mail("ops@work.example", "deploy", app.params("deploy.service"))
    app.run("mkdir archive")
    app.run("mv app.log archive")


def codefix(app):
    app.run("cd ~/projects/calc")
    app.run("make")
    app.run("edit stats.py")
    app.page.wait_for_selector("[data-target='code:text']")
    app.fill("code:text", app.value("code:text").replace(" + 1", ""))
    app.click("code:save")
    app.run("make")
    app.show("code")
    app.fill("code:text", app.value("code:text").replace("> limit", ">= limit"))
    app.click("code:save")
    app.run("make")


def tidy(app):
    app.run("mkdir ~/Pictures/Photos")
    app.run("mv ~/Downloads/*.jpg ~/Pictures/Photos")
    app.show("files")
    app.click("files:side:Downloads")
    app.click("files:item:report_final(2).pdf", button="right")
    app.click("menu:Rename")
    app.fill("files:rename", "report.pdf")
    app.press("Enter")
    app.run("rm ~/Downloads/*.tmp")
    app.show("settings")
    app.click("settings:notifications")


def compare(app):
    wanted = app.params("compare")
    products = app.world("products")
    for name in (wanted["a"], wanted["b"]):
        app.go(f"shop.example/p/{next(p['id'] for p in products if p['name'] == name)}")
    app.show("notes")
    app.press("Meta+ArrowLeft")
    app.show("browser")
    app.press("Meta+ArrowRight")
    app.note("compare.txt", wanted["winner"])


def sheet(app):
    app.go("mail.example/read/sheet")
    body = next(mail["body"] for mail in app.world("mail") if mail["id"] == "sheet")
    rows = [line.strip().split(", ") for line in body.splitlines() if line.startswith("  ")]
    app.show("sheet")
    for row in rows:
        app.click("sheet:add-row")
        index = app.world("sheet.length") - 1
        for column, value in enumerate(row):
            app.fill(f"sheet:cell:{index}:{column}", value)
    wanted = app.params("sheet")
    index = [row[2] for row in app.world("sheet")].index(wanted["fixItem"])
    app.fill(f"sheet:cell:{index}:3", wanted["fixAmount"])
    app.click("sheet:sort:Category")
    app.fill("sheet:summary", wanted["total"])


def scroll(app):
    wanted = app.params("scroll")
    app.go("docs.example/policy")
    app.click("docs:accept")
    app.go("docs.example/inventory")
    for asset in wanted["assets"]:
        app.click(f"docs:mark:{asset}")
    app.go("docs.example/changelog")
    app.note("version.txt", wanted["oldest"])


def sort(app):
    wanted = app.params("sort")
    app.go("board.example")
    for column, cards in (("Doing", wanted["bugs"]), ("Done", wanted["docs"])):
        for card in cards:
            app.drag(f"board:card:{card}", f"board:column:{column}")
    app.show("files")
    app.click("files:side:Inbox")
    for name, folder in wanted["files"]:
        app.drag(f"files:item:{name}", f"files:item:{folder}")
    app.snap("files", 2)
    app.show(TERMINAL)
    app.snap(TERMINAL, app.page.evaluate("innerWidth") - 2)


def transcribe(app):
    app.go("type.example")
    for passage in app.world("passages"):
        app.fill("type:input", passage)
        app.click_and_settle("type:submit")


def type_and_enter(app, name, text):
    app.fill(name, text)
    app.press("Enter")


def hold(app, wanted):
    if app.page.locator("#drill").get_attribute("data-how") == "key":
        app.hold_key("Space", wanted)
    else:
        app.hold("drill:hold", wanted)


def modified(app, combo):
    *keys, action = combo.split("+")
    if action == "drag":
        app.drag("drill:tile", "drill:slot", keys=keys)
    else:
        app.click("drill:target", keys=keys)


DRILL_ACTIONS = {
    "drill-click": lambda app, _: app.click("drill:target"),
    "drill-double": lambda app, _: app.double_click("drill:target"),
    "drill-buttons": lambda app, button: app.click("drill:target", button=button),
    "drill-drag": lambda app, _: app.drag("drill:tile", "drill:slot"),
    "drill-scroll": lambda app, row: app.click(f"drill:row:{row}"),
    "drill-modclick": modified,
    "drill-keys": lambda app, combo: app.press(combo),
    "drill-type": lambda app, text: type_and_enter(app, "drill:type", text),
    "drill-form": lambda app, word: type_and_enter(app, "drill:input", word),
    "drill-edit": lambda app, text: type_and_enter(app, "drill:fix", text),
    "drill-hold": lambda app, wanted: hold(app, float(wanted)),
    "drill-wait": lambda app, wanted: app.rest("drill:done", float(wanted)),
    "drill-read": lambda app, words: app.read("drill:done", int(words)),
}


def drill(app):
    """act on each trial until the board goes away. the board says what kind it is and what it wants."""
    board = app.page.locator("#drill")
    while board.count():
        DRILL_ACTIONS[board.get_attribute("data-kind")](app, board.get_attribute("data-do"))


SOLVERS = {
    "order": order, "research": research, "invoice": invoice, "triage": triage,
    "deploy": deploy, "codefix": codefix, "tidy": tidy, "compare": compare,
    "sheet": sheet, "scroll": scroll, "sort": sort, "transcribe": transcribe,
    **dict.fromkeys(DRILL_ACTIONS, drill), "drill-mix": drill,
}  # fmt: skip
