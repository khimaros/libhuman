# reference

detailed capture, drill, shortcut, dataset, library, and `human-cdp` reference moved out of `README.md`.

## capture sessions

```sh
make session
make session ARGS="--chains tidy,deploy"
```

this opens the simulated desktop app in Chrome. click Begin, then click Start on each dialog. sessions
alternate between two groups of task chains, and every session has new values.

- `Ctrl+Alt+S` skips a step
- `Ctrl+Alt+Q` ends the session

input comes from the browser, so only what reaches the app is recorded. if focus leaves the app,
recording stops until it comes back.

sessions also record raw evdev device input: mouse counts before pointer acceleration, which the
pointer models train on. input is kept only while the app has focus. raw mode auto-detects mice and
keyboards from `/proc/bus/input/devices` by default; narrow it with `--device-pattern` or name
explicit nodes with `--input-device`. the mouse DPI is stored with each session (`800` unless given
with `--dpi`). `--no-raw` turns raw input off. pass options to `python3 -m capture.session` via
`ARGS`, see `--help`.

## drills

```sh
make drill
make drill ONLY=drill-drag,drill-scroll
make drill ARGS="--trials 40"
make drill-needs
make autoplay ARGS="--chains drill-mix"
```

drills practice specific kinds of input on a full-screen board with targets of random size and
position, filling gaps in the data while recording raw input. `make drill` runs `drill-mix` (225
shuffled trials). `make drill-needs` counts what each behavior has in raw sessions, prints it, and
runs up to 120 trials targeting whatever is furthest short. a hold released before the bar turns
green starts over.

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
- `drill-wait`: 8 pages that load for 8 to 20 seconds with the hand on the mouse, then Done (trains `fidget`)
- `drill-read`: 10 passages of 1 to 8 sentences, then Done when read (trains `read_time` and `read`)

## shortcuts

- desktop: Super, Alt+Tab, Alt+\`, Alt+F4, Super+arrows, Super+H, Super+D, Super+1-9, Ctrl+Alt+T,
  Ctrl+N, Ctrl+W, Ctrl+Q. middle click on the dock opens another window. Super+drag moves a window
  from anywhere inside it, and screen edges tile or maximize it.
- browser: Ctrl+T, Ctrl+W, Ctrl+Shift+T, Ctrl+Tab, Ctrl+PageUp/PageDown, Ctrl+1-9, Ctrl+L, Alt+D, F6,
  Ctrl+R, F5, Alt+arrows, Alt+Home, Ctrl+F, Ctrl+plus, Ctrl+minus, Ctrl+0. middle click or Ctrl+click
  opens a link or bookmark in a background tab, and middle click closes a tab.
- terminal: Ctrl+A, E, B, F, K, U, W, Y, D, L, C, P, N, R, H, Alt+B, Alt+F, Alt+D, Alt+Backspace,
  Ctrl+Shift+C, Ctrl+Shift+V. globs such as `mv *.jpg ~/Pictures` work.
- files: Ctrl+A, C, X, V, Ctrl+Shift+N, F2, Delete, Enter, Backspace, Alt+Up, arrows. Ctrl+click and
  Shift+click select several files.

## session output

each session writes a directory under `data/`:

- `ui.jsonl`: everything the app saw and drew, one JSON event per line. `element` events record id,
  tag, parent, and text when they change; `draw` events record changed boxes with a box per line of
  text and removed ids; input events include the id and bounding box they landed on.
- `session.json`: seed, chains, and pointer settings.
- `video.webm`: screen capture, only with `--video`.
- `input.csv`: raw mode only, evdev events on the monotonic clock, with devices and clock offset
  recorded in `session.json`.

these files hold everything typed during a session. only use the simulated apps while recording.

## training and evaluation

- `make autoplay`: watch the model work through chains in a read-only window (closing the window
  stops it). pass `ARGS="--chains sort,scroll"` to choose chains, or `ARGS="--model heuristic"` for
  the hand-tuned backend.
- `make train`: train a small recurrent model for each behavior (`ARGS=--resume` continues training;
  `ARGS="--held-out <session>"` holds out one session).
- `make evaluate ARGS=data/<session>`: compare generated behavior against a held-out session,
  including pointer `stray_p99` and `last_step_p99`.
- `make check-export`: verify the Rust core matches PyTorch on the exported models.

## library api

Rust, Python (`human`), and Go (`go/`) share one Rust core, so a seed gives the same output across
all three. run `make core` (or `make`) first.

```python
import human

model = human.load("data/trained.json", seed=7)  # or "heuristic"
model.set_position(100, 100)
events, then = model.click(900, 400, 80, 30, idle_ms=idle)  # target center and size
while then == "glance":
    play(events)
    model.observe(pointer=find_pointer())  # optional
    events, then = model.next()
play(events)
```

```go
model, err := libhuman.Load("data/trained.json", 7)
chunk, err := model.Click(libhuman.Target{X: 900, Y: 400, Width: 80, Height: 30}, 0, 1)
```

Go programs built without cgo use `libhuman.Start("human-serve", "data/trained.json", 7)`, which
runs the same core over stdin/stdout. `make core-arm` builds a static ARMv7 binary.

### intents and observations

an intent plans a whole primitive: `move`, `click` (any button and click count), `drag`, `hold`,
`wheel` (moves into the pane first), `type` (`mistakes=False` for exact typing), `hold_key`, `chord`
(e.g. `["Control", "l"]`), `rest`, `read_words`, `held` (wavering while a caller holds a press down),
and `find_pointer`. chunks contain `(wait_ms, kind, ...)` events; moves carry both whole counts and
absolute pixels.

a chunk ending in `glance` marks where a person would look. pass optional observations via `observe`:
`pointer=(x, y)`, `target=(x, y, w, h)` or `None`, `on_target=False`, or `taken_over=count` (how
many events of the last chunk went out), then call `next`. misses are fixed, moved targets are
re-reached, gone targets return `lost`, and interrupted holds/modifiers are released cleanly.

- `move`, `click`, `drag`, and `hold` accept `keys=["Control"]` for modifiers held around the action.
- `configure(accents="dead"|"compose"|"option")` composes accented letters with US international
  dead keys, a compose key, or macOS Option chords; unmapped characters (such as emoji) go as a
  single key event after a recall pause.
- `idle_ms`, `new_step=True`, and `shown` pace inter-action pauses; `rest` respects `since_key_ms`,
  `since_mouse_ms`, and `configure(leash=10)`; `configure(double_click_ms=400)` fits double clicks
  to a host window; `double_times` returns double-click timings directly.

### low-level hardware and HID calls

- `move_to` returns reports in whole mouse counts and expected pixels; `configure(gain=...)` sets
  initial host gain and resets learned curves.
- `correct` and `see` learn host acceleration from observed pointer positions; `configure(reaim=0|1)`
  controls re-aiming inside the target for deterministic tests; `gain_curve` inspects the learned
  curve.
- `report_ms` paces reports to a device's report interval; `set_position` sets an external position
  without learning; `played` trims interrupted plans; `move_direct` emits steady reports;
  `note_desk` logs unmodelled desk motion.
- `fidget`, `read_time`, `read`, and `read_path` plan idle nudges and passage reading paths.
- `key_report` paces streamed HID keyboard reports one at a time, preserving tempo and optional
  mistakes/repairs while guaranteeing the host ends with the sent text.

## human-cdp proxy and crate

`human-cdp` sits between any CDP automation client (Playwright, Puppeteer, playwright-mcp) and Chrome
with no client changes:

```sh
google-chrome --remote-debugging-port=9222
human-cdp --listen 127.0.0.1:9223 --upstream 127.0.0.1:9222 --model heuristic
```

- model defaults to `data/trained.json` when present, else `heuristic`; `--seed` sets the RNG seed.
- one hand serves every page and connection in turn; held presses waver until release.
- `--output x11 --display :88` injects real X events via XTEST on that display (start Chrome with
  `--ozone-platform=x11`), starting reaches from the real pointer and yielding when a person takes
  over.
- `--pipe 5,6` speaks to a browser launched with `--remote-debugging-pipe` over inherited fds and
  answers `/json/version` and `/json/list` itself.
- as a Rust crate (`human-cdp`), `Hand::start` accepts a shared `Model` and custom `Output`,
  `Hand::act` runs host gestures in turn with clients (`Stop::TakenOver` on takeover),
  `Hand::patient` tunes `Patience` (2 s quiet wait, 55 s timeout by default), `Hand::hold_until`
  releases after a `Cue` plus human reaction time, and `serve` / `serve_pipe` relay connections.
