# libhuman

records how a person uses a mouse and keyboard across simulated desktop tasks, trains small
recurrent models on those recordings, and plays human-like pointer and keyboard primitives from one
rust core with rust, python, and go bindings plus a `human-cdp` devtools protocol proxy. a hand
tuned backend runs with no model file, so everything works out of the box before recording or
training.

## prerequisites

- `mise` (`mise install` sets up rust, go, node, python, ruff, uv, and typescript from `mise.toml`)
- Linux with read access to `/dev/input/event*` for raw capture (or pass `--no-raw` for browser
  events only)
- Chrome for capture sessions and the autoplay viewer
- Playwright Chromium for `make autoplay` and `make test-e2e`:
  `mise exec -- uv run --no-project --with playwright==1.64.1 playwright install chromium`
  (or set `LIBHUMAN_CHROME` to an existing Chromium binary)
- `Xvfb` for the X11 proxy tests in `tests/test_cdp.py`

## usage

```
make session
```

this opens the app in Chrome. click Begin, then click Start on each dialog. sessions alternate
between two groups of task chains, and every session has new values.

- `Ctrl+Alt+S` skips a step
- `Ctrl+Alt+Q` ends the session

input comes from the browser, so only what reaches the app is recorded. if focus leaves the app,
recording stops until it comes back.

sessions also record raw device input: mouse counts before pointer acceleration, which the pointer
models train on. input is kept only while the app has focus. raw mode auto-detects mice and
keyboards from `/proc/bus/input/devices` by default; narrow it with `--device-pattern` or name
explicit nodes with `--input-device`. the mouse's DPI is stored with each session, 800 unless given
with `--dpi`. `--no-raw` turns raw input off.

options are passed to `python3 -m capture.session`, see `--help`. to run specific chains, use
`make session ARGS="--chains tidy,deploy"`.

## drills

```
make drill
```

drills practice specific kinds of input on a full screen board, with targets of random size and
place. they fill gaps in the data and record raw input. `make drill` runs `drill-mix`, 225 trials of
every kind shuffled together. to practice some kinds on their own, use
`make drill ONLY=drill-drag,drill-scroll`, and for a shorter run use `make drill ARGS="--trials 40"`.
to watch the model do them, use `make autoplay ARGS="--chains drill-mix"`.

`make drill-needs` counts what each behavior has in the raw sessions, prints it, and runs a mix of
up to 120 trials aimed at whatever is furthest short. a hold released before the bar turns green
starts over.

- `drill-click`: 40 clicks
- `drill-double`: 25 double clicks
- `drill-buttons`: 20 right and middle clicks
- `drill-drag`: 25 drags
- `drill-scroll`: 10 scrolls to a row, then a click
- `drill-modclick`: 20 clicks and drags with keys held, such as Ctrl+click and Shift+drag
- `drill-keys`: 20 keyboard shortcuts
- `drill-type`: 8 sentences
- `drill-form`: 15 clicks into a box, then a typed word
- `drill-edit`: 12 sentences with wrong letters to fix in place
- `drill-hold`: 12 holds of 5 to 10 seconds, released when the bar fills
- `drill-wait`: 8 pages that load for 8 to 20 seconds with the hand on the mouse, then Done. the
  resting hand's small nudges train `fidget`
- `drill-read`: 10 passages of 1 to 8 sentences, then Done when read. they train `read_time`, and
  the pointer while reading against where each word and line sits, which trains `read`

## shortcuts

- desktop: Super, Alt+Tab, Alt+\`, Alt+F4, Super+arrows, Super+H, Super+D, Super+1-9, Ctrl+Alt+T,
  Ctrl+N, Ctrl+W, Ctrl+Q. middle click on the dock opens another window. Super+drag moves a window
  from anywhere inside it, and the screen edges tile or maximize it.
- browser: Ctrl+T, Ctrl+W, Ctrl+Shift+T, Ctrl+Tab, Ctrl+PageUp/PageDown, Ctrl+1-9, Ctrl+L, Alt+D, F6,
  Ctrl+R, F5, Alt+arrows, Alt+Home, Ctrl+F, Ctrl+plus, Ctrl+minus, Ctrl+0. middle click or Ctrl+click
  opens a link or bookmark in a background tab, and middle click closes a tab.
- terminal: Ctrl+A, E, B, F, K, U, W, Y, D, L, C, P, N, R, H, Alt+B, Alt+F, Alt+D, Alt+Backspace,
  Ctrl+Shift+C, Ctrl+Shift+V. globs such as `mv *.jpg ~/Pictures` work.
- files: Ctrl+A, C, X, V, Ctrl+Shift+N, F2, Delete, Enter, Backspace, Alt+Up, arrows. Ctrl+click and
  Shift+click select several files.

## output

each session writes a directory under `data/`:

- `ui.jsonl`: everything the app saw and drew, one event per line. `element` events give each
  element's id, tag, parent, and text, and repeat when those change. `draw` events give the boxes
  that changed on a frame, with a box per line of text, and the ids that left the screen. input
  events give the id and bounding box of what they landed on
- `session.json`: seed, chains, and pointer settings
- `video.webm`: only with `--video`, the screen
- `input.csv`: raw mode only, evdev events on the monotonic clock, with the devices and the clock
  offset between streams added to `session.json`

these files hold everything typed during a session. only use the simulated apps while recording.

## models

- `make autoplay`: watch the model work through chains in a read-only window. closing the window
  stops it. use `ARGS="--chains sort,scroll"` to choose chains.
- `make train`: train a small recurrent model for each behavior. `ARGS=--resume` continues from
  earlier training. autoplay uses them once they exist. use `ARGS="--model heuristic"` to watch the
  core's hand tuned backend instead. every model plays the same intents a device gets, so autoplay
  shows what ships.
- `make evaluate ARGS=data/<session>`: compare generated behavior with a session left out of training.
  for the pointer, `stray_p99` and `last_step_p99` show the rare bad strokes that a held out loss
  hides. pass the same session to `make train ARGS="--held-out <session>"`.

## library

all three languages run the same rust core, so a seed gives the same output in each. run `make core`
first.

```python
import human

model = human.load("data/trained.json", seed=7)
model.set_position(100, 100)
events, then = model.click(900, 400, 80, 30, idle_ms=idle)  # a target's middle and size
while then == "glance":
    play(events)
    model.observe(pointer=find_pointer())     # optional
    events, then = model.next()
play(events)
```

```go
model, err := libhuman.Load("data/trained.json", 7)
chunk, err := model.Click(libhuman.Target{X: 900, Y: 400, Width: 80, Height: 30}, 0, 1)
```

an intent is a whole primitive: `move`, `click` (any button, any number of clicks), `drag`, `hold`,
`wheel` (given the pane, the hand moves into it first), `type` (with `mistakes=False` for exact
typing), `hold_key`, `chord` such as `["Control", "l"]`, `rest` for a resting hand, `read_words` for
the hand while a passage is read, `held` for the hand wavering while the caller keeps its own
press down, called again for as long as it stays down, and `find_pointer`. it comes back in chunks of `(wait_ms, kind,
...)` events: a move has whole counts and the absolute pixels after it, so play whichever the host
takes, and the rest are button, wheel, and key events and waits. a chunk ending in `glance` is
where a person would look. report what was seen with `observe`: `pointer=(x, y)`,
`target=(x, y, w, h)` where it is now or `None` once gone, `on_target=False` when something else is
under the pointer, all optional, then call `next`. the hand fixes a miss as the recorded user did,
reaches again for a moved target, and ends `lost` for a gone one. `find_pointer` nudges until a
pointer is observed. a person who takes over the mouse is `observe(taken_over=count)`, how many
events of the last chunk went out. if that left a key or button down, `next` lets go of it, and so
does the next intent.

`move`, `click`, `drag`, and `hold` take `keys=["Control"]` for modifiers held through them, as in
a ctrl+click or a super+drag: they go down during the reach and come up after the release, timed as
the user held them. a pointer never placed with `set_position` or a sighting starts where the
user's hand rested as a task began, or with the hand tuned backend just inside a screen edge.
`configure(accents="dead")` types accented letters with us international dead keys, `"compose"`
with a compose key, and `"option"` as macOS does. otherwise such a character, and anything with no
way to type it such as an emoji, goes as a single key event after a pause to recall it.

the time between inputs is planned too. pass `idle_ms`, the time since the last chunk finished
including any thinking, and the first event waits whatever is left of the user's pause between the
last kind of action and this one, longer with `new_step=True` or more `shown`. `rest` keeps the
mouse still when the hand is on the keys, by the last intent or by `since_key_ms` and
`since_mouse_ms`, and once 20 s have passed since the mouse was used, the longest rest recorded.
a caller that sends a double click's presses itself gets their timing from `double_times`. `configure(leash=10)` keeps a resting hand within that many pixels, and
`configure(double_click_ms=400)` fits double clicks to a host's window. the calls below stay for
callers that compose their own.

`human-cdp` puts the core's hand under any browser automation that speaks the Chrome devtools
protocol, with no change to the client. start Chrome with `--remote-debugging-port=9222`, run
`target/release/human-cdp` after `make core`, and point Playwright, Puppeteer, or playwright-mcp at
it, as in `connect_over_cdp("http://127.0.0.1:9223")`. clicks, hovers, drags, scrolls, typing, and
fills are played as a hand makes them, glancing at the page between chunks, and everything else
passes through. one hand plays every page and connection, so tabs take turns as they would under
one person's hand, and a press the client holds open, as on a press and hold wall, wavers as the
user's held presses did until it lets go. `--listen`, `--upstream`, `--model`, and `--seed` change
the defaults, and the model is `data/trained.json` when it exists, else the hand tuned backend.
`--output x11 --display :88` plays the input as real X events on that display's own pointer and
keyboard instead, through XTEST, starting each reach wherever the pointer was left and stopping
where a person takes it over. start Chrome on that display with `--ozone-platform=x11`. a fill
clicks its field first unless the hand's last click was in it, and selects old text with Ctrl+A
before typing over it. `--pipe 5,6` reaches a browser started with `--remote-debugging-pipe`, so
it opens no port, through the fds this process inherited to read it from and write it to. the proxy
then answers `/json/version` and `/json/list` itself, and clients connect to the browser and attach
to its pages.

the proxy is also the `human-cdp` rust crate: `Hand::start` takes a model, which the host may share
to move the same pointer itself, and an `Output`, which plays each action at page pixels, may say
where the pointer really is and what the screen is in a page's pixels, and raises a page when input
moves to it. each action comes with its `Page`, naming its session and target, or none for the
host's own gestures, which `Hand::act` plays at screen pixels in turn with every client and answers
once played, with `Stop::TakenOver` when a person took the pointer, or when the output's
`taken_over` says a person acted, which a host that sees its viewers' input can tell even before
the pointer moves. a client's command is never failed for a takeover: the hand waits until the
person has left the pointer alone for 2 s, then plays it again from where they left it, and gives
up after 55 s, which `Hand::patient` sets with a `Patience`. `Hand::hold_until(target, cue, cap_ms)`
presses and holds until a `Cue` closure returns true, then lets go after the user's reaction to a
cue, and its `Hold` says whether the cue came or the cap ran out. a client that holds a press over a
second gets the same reaction before its release. `serve` relays one client
connection through the hand, and `serve_pipe` one over a `Pipe`.

go programs built without cgo use `libhuman.Start("human-serve", "data/trained.json", 7)`, which runs
the same core in a small helper. `make core-arm` builds it as a static ARMv7 binary.

load `heuristic` instead of a file for the hand tuned backend, for hardware too weak for networks.
every call is the same, and a trained model uses the heuristic for anything it has no network for.
to watch it, use `make autoplay ARGS="--model heuristic"`.

`move_to` returns reports in whole mouse counts for driving hardware. each report also comes with
the pixels it should move the pointer. set the host with `configure(gain=...)`, which also starts
over what was learned about it. to act on what is on screen, find the pointer yourself and pass it
to `correct`, which fixes a miss, or to `see`, which needs no fix. either one teaches the model how
far the pointer moves for each count at each hand speed, so reaches land on a host that accelerates
the mouse. `correct` takes the target's size, always fixes a pointer outside it, and inside it
sometimes aims again, as the recorded user did. press once it returns nothing. `configure(reaim=0)`
never aims again from inside the target and `reaim=1` always does, for repeatable tests.

a host times each report by when it arrives, so set `report_ms` to the device's report interval:
plans then send no report sooner than that, and a late sleep becomes a small error. `set_position`
is for a pointer put somewhere from outside and teaches nothing. a caller that
stops a plan partway tells `played` how many reports went out. `move_direct` gives plain reports
at a steady pace, for live input. `note_desk` reports mouse motion the model did not plan.
`gain_curve` shows what has been learned. `fidget` returns one nudge of a hand resting on the
mouse, for idle moments such as waiting for a page, and `read_time` says how long a passage of so
many words takes to read. `read` moves the pointer as a reader's hand moves over a passage on
screen for that long, and `read_path` gives the same path in pixels.

a device that forwards keys one at a time passes each HID keyboard report to `key_report`, with the
milliseconds since its last step went out, and sends back what it returns. the steps keep a typing
tempo and may add a mistake and its repair, and the host always ends with what was sent.

## development

- `make`: build the app
- `make core`: build the rust core, which `human` and the go package in `go/` use
- `make check-export`: check the core against torch on the trained models
- `make test-e2e`: run the end-to-end tests in headless chromium
- `make precommit`: run static analysis
- `make clean-build`: remove the compiled app, cargo output and python caches. `data/` is never touched
- `make clean-intermediates`: remove cargo output but the release binaries and `libhuman.so`
- `make clean-deps`: nothing to remove; dependencies live in shared caches
- `make clean`: both of the above

## license

GPL-3.0, see `LICENSE`.
