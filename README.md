# libhuman

records real mouse and keyboard input in a simulated desktop, trains compact recurrent models offline, and plays human-like pointer and keyboard primitives from one Rust core.

```text
simulated desktop + evdev  ->  offline PyTorch GRU  ->  Rust core (zero ML deps)
                                                           |
                                  Rust / Python / Go  <----+---->  human-cdp (CDP / X11 / pipe)
```

status: active | tags: ai, desktop

synthetic pointer splines and fixed typing delays miss aim corrections, hesitations, resting nudges, and host pointer acceleration. libhuman pairs raw mouse counts with exact UI bounding boxes during simulated desktop work, exports plain JSON weights to a deterministic Rust core, and includes a hand-tuned backend so every API works out of the box with no model file.

## features

- **drop-in browser proxy**: `human-cdp` sits in front of Chrome for Playwright, Puppeteer, or playwright-mcp, playing clicks, hovers, drags, scrolls, and fills through one shared hand over CDP, X11 XTEST, or `--remote-debugging-pipe`.
- **one core across languages**: Rust, Python (`human`), Go (`go/` via cgo or `human-serve`), and C (`core/libhuman.h`) share the same seeded engine, producing identical event sequences for a seed.
- **closed-loop intents**: plans reaches, clicks, drags, holds, chords, typing with realistic mistakes/repairs, idle fidgets, and reading motion, glancing between chunks to fix misses, follow moved targets, or yield when a person takes over.
- **host acceleration learning**: `move_to`, `correct`, and `see` learn a host's pixels-per-count curve across hand speeds instead of fighting OS pointer acceleration, alongside `key_report` for streamed HID keyboards.
- **built-in capture gym**: fullscreen simulated desktop (browser, terminal, files, mail, editor, drills) records browser events and raw Linux evdev counts only while focused, then trains small GRU mixture models offline.

## quick start

install prebuilt static Linux binaries with `reap` (or download archives + `SHA256SUMS` from GitHub releases):

```sh
reap install -a 'human-cdp-*' github.com/khimaros/libhuman
reap install -a 'human-serve-*' github.com/khimaros/libhuman
```

verify and proxy Chrome with the built-in hand-tuned backend (no trained model required):

```sh
human-cdp --version
google-chrome --remote-debugging-port=9222
human-cdp --model heuristic
# point Playwright or Puppeteer at http://127.0.0.1:9223
```

## usage

record your own sessions or targeted drills, train models offline, and watch playback:

```sh
make session                         # fullscreen capture in Chrome (pass --no-raw to skip evdev)
make drill                           # 225 shuffled input drills; use make drill-needs for gaps
make train                           # train PyTorch GRU models and export data/trained.json
make evaluate ARGS=data/<session>    # compare generated strokes against a held-out session
make autoplay                        # watch the model solve chains in a read-only viewer
```

call the Rust core directly from Python (after `make`):

```python
import human

model = human.load("heuristic", seed=7)  # or "data/trained.json"
model.set_position(100, 100)
events, then = model.click(900, 400, 80, 30)
```

see [docs/reference.md](docs/reference.md) for the full drill list, simulated desktop shortcuts, session log schema, Go/Rust/Python intent API, HID streaming calls, and `human-cdp` X11/pipe options.

## architecture

```text
capture/ + app/ (TS)  -->  data/<session>/{ui.jsonl,input.csv}  -->  training/ (PyTorch)
                                                                            |
                                                                     data/trained.json
                                                                            v
  clients (CDP/X11/Python/Go/Rust)  <-->  cdp/ (human-cdp)  <-->  core/ (libhuman-core)
```

`app/` simulates desktop apps so every target box and frame time is known without VM overhead; `capture/` gates Linux evdev capture on app focus and aligns browser and monotonic clocks. `training/` segments sessions into behavior rows and exports plain JSON weights read by `core/` (which has only `serde_json` as a dependency and falls back to `core/src/heuristic.rs` for any untrained behavior). `cdp/` wraps `core/` in a single-hand proxy with handwritten HTTP, WebSocket, and X11 XTEST protocols.

caveats:
- Linux-first: raw capture reads `/proc/bus/input/devices` and `/dev/input/event*`, Python loads `libhuman.so`, and X11 injection targets XTEST displays.
- no personal trained weights ship in this repository; callers use `--model heuristic` until they record and train their own model.
- bit-identical output across Rust, Python, and Go is verified on x86_64 Linux (transcendental math functions depend on the platform libm).

## development

toolchains are pinned in [mise.toml](mise.toml). capture requires Chrome; `make autoplay` and `make test-e2e` require Playwright Chromium (`mise exec -- uv run --no-project --with playwright==1.64.1 playwright install chromium`, or `LIBHUMAN_CHROME`) and `Xvfb` for X11 proxy tests:

```sh
mise install
make                      # build web app (app/dist) and Rust core + binaries (target/release)
make lint                 # ruff, cargo fmt, clippy -D warnings, go vet, gofmt
make test                 # Rust, Go, and release workflow tests
make test-e2e             # end-to-end tests in headless Chromium + Xvfb
make precommit            # full pre-commit gate (build + lint + test)
make bump                 # file-only version bump (LEVEL=minor default; patch|major|VERSION)
make release              # package dist/*.tar.gz + SHA256SUMS locally
make clean                # remove build, dist, and cache outputs (never touches data/)
make clean-intermediates  # prune target/debug and intermediates, keep target/release binaries
```

see [docs/reference.md](docs/reference.md), [REQUIREMENTS.md](REQUIREMENTS.md), [DESIGN.md](DESIGN.md), [BASELINES.md](BASELINES.md), and [CONTRIBUTING.md](CONTRIBUTING.md). license: GPL-3.0 ([LICENSE](LICENSE)).
