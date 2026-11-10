# design

## overview

a fullscreen web app simulates a desktop OS, and a local python process serves it and stores its
logs. the browser is only a runtime: the browser inside the simulation is drawn by the app, and its
websites are simulated too.

browser events are the primary input stream, because the first demo showed they match evdev for
everything but raw counts (see below). sessions also record evdev by default, because pointer
motion trains only on raw counts: the browser sees pixels after the desktop's acceleration, which
no other host shares. `--no-raw` leaves evdev alone, and autoplay and tests always use it.

simulation was chosen over a VM with real applications because the position and size of every
target, the moment every change is drawn, and the expected next action are then always known. it
runs on the host because a VM adds display latency and takes over the user's devices.

## capture

`capture/session.py` serves `app/` on loopback and accepts logs at `/ui` and `/video`. each session
has a random token, because `/ui` controls the input gate.

`capture/recorder.py` reads evdev nodes without grabbing them. rows include each SYN_REPORT, which
marks the end of a hardware report. events are dropped unless the gate is open. the gate is open
only while the app reports focus and has reported in the last 0.5 seconds, so a crashed app closes
it. a few milliseconds of input can land between focus leaving and the app reporting it.

`app/src/log.ts` records pointer, key, wheel, and focus events from the browser. a mutation observer
drives a snapshot of every element once per changed frame, so surfaces need no capture code of their
own. each element has a stable id: its identity and text are logged when they change, and frames
log only boxes that moved, because repeating the whole screen would dwarf the input data. each
`draw` carries `ms`, the time the snapshot took, so its cost can be checked in real sessions.

video is optional, because the element log replaces it for analysis and it costs about 1.2 GB per
hour. it is tab capture through MediaRecorder.

native html drags are cancelled everywhere and file drags use pointer events, because a native drag
takes focus from the app and stops all pointer events until it ends. every drag in the first
sessions has no samples for this reason.

the whole keyboard is locked in fullscreen, so super combinations and the like reach the simulation
rather than GNOME. the shell owns ctrl+letter in the terminal, as a real one does, so ctrl+w deletes
a word there and closes the window elsewhere.

## clocks

all browser streams share the performance clock. evdev is set to the monotonic clock. the offset is found
at the end of a session from presses present in both streams: the most common difference between
them, refined by the median of the pairs that agree with it.

## simulation

`world.ts` holds all state. tasks in `tasks.ts` are checks against that state, so a step completes
however the user reached the result, and surfaces know nothing about tasks. `guide.ts` holds the
exact actions for each step, shown in the checklist for the current step only. a step ends when its
result exists, so reading that follows an opened page starts the next step's actions. `data.ts`
builds the content from a seed, so a seed reproduces a session. `drills.ts` adds chains with a full
screen board of their own, one kind of input at a time, and sessions only include them when named.

## core

`core/` is the one implementation of inference. it runs exported models without a machine learning
runtime, and every primitive sits behind one json request in `core/src/call.rs`, so a binding stays
a few lines and a new primitive does not change the c interface in `core/libhuman.h`.

- python: `import human` loads the shared library with ctypes, so it adds no dependencies.
  `libhuman/trained.py` only adapts it to the interface `drive` expects.
- go: `go/` has one `Model` over two links. `Load` links the static library and needs cgo. `Start`
  runs `human-serve`, a static binary answering the same requests over a pipe, for programs built
  without cgo. `make core-arm` builds it for ARMv7.

a model is the hand tuned behavior in `core/src/heuristic.rs` plus any networks, and each primitive
uses its network if there is one. the heuristic backend is a model with none, and a trained model
falls back for what it lacks, so both have one api. the heuristics follow the baseline model in `BASELINES.md`.

the host stays outside. a caller passes in plain settings such as gain and screen size. libhuman
tracks the position and reacts: `correct` takes where the pointer was seen, learns from how far the
counts went, and returns the fix. finding the pointer is the caller's job, because that depends on
the host. the same split is why the hand should work in counts. a person meets pointer
acceleration by seeing where the pointer went, so it is corrected for and never cancelled.
`correct` decides whether to fix as the user did: always from outside the target, and from inside
it by how far off its middle the hand stopped, 20% in the inner quarter up to 79% in the outer one.
it fixes at most 10 times a reach, the user's p99. a fix up to 128 px is one stroke, eased in and
out over about 22 ms * px^0.52, as the user's were. a longer one is a reach, made by the plan network
or slowed by the heuristic as the correction leg of a reach is. a fix ends without the stillness a
trained plan ends with, so `settle` gives it back.

`core/src/host.rs` holds what is known of the host: pixels per count at nine speeds from 0.05 to
12.8 counts per ms, flat at the configured gain until a sighting says otherwise. the model keeps
every report sent since the last sighting, and a sighting turns them into one equation per axis in
those gains. the curve is the least squares answer over the fading evidence, with neighbors tied
so a speed rarely reached follows the ones that are. a move under 100 counts weighs less, because
a few pixels of error matter more, and one under 15 or a gain no host has teaches nothing. short
moves still count, because they are where slow speeds show. a sighting the screen's edge could have
stopped only says the pointer went at least that far, so it teaches, at less weight, only when the
curve expected less. otherwise a low curve would send every long reach near an edge into it, and
never learn from any of them. `set_position` and `note_desk` clear
the record, because the pointer moved by means the model did not plan. a plan is made at the
curve's gain for 1 count per ms. it is then stretched, each report shifted in proportion to the
distance covered, until the curve carries it to the target. its counts keep their shape and
timing, as a practiced hand moves the same way only farther. a host measures speed by when
reports arrive, so a plan spaced 1 ms apart, played by a device whose sleeps run late, teaches the
curve at the wrong speeds. with `report_ms` set, plans are gathered to the device's interval first,
and then the same lateness is a small share of each wait. each report goes out with the pixels it should move, and `played` trims a plan that was
cut short, so the record holds only what was sent. a flat curve leaves plans as they were.

`core/src/stream.rs` paces typing that arrives one HID report at a time, as a HID forwarder sends it. it
keeps its own clock from the idle time the caller reports, so time already spent counts toward the
next wait. a run ends after a quiet second. mistakes need a run of a few letters, a single letter
held, and nothing but shift, because a mistyped shortcut cannot be undone. the coming text is
unknown, so a mistake is a nearby key or a doubled letter, erased with unshifted backspace at once.
the keys network times each press when there is one, so whole-text typing and the stream share it.

the generator is our own xoshiro256** with box-muller, so a dependency update can never change the
output for a seed. `training/check_export.py` holds the core to torch on real models, and
`tests/test_core.py` holds it to an independent reading of the equations. identical bits are tested
across rust, go by both links, and python, on one x86_64 build. other platforms are not covered,
because `exp`, `ln`, and `cos` come from the platform's math library. evaluation still samples
through torch, so it is a separate path from what ships.

## training behaviors

`training/segments.py` pairs each path with the action it led to, because the log only shares a
clock. it turns every behavior into rows of (inputs, targets), and each is one small network of the
same kind, so the rust core needs a single runtime.

pointer motion is in mouse counts. `training/counts.py` puts each raw report on the browser clock
with the session's offset, places presses where the hand was, and scales target sizes by the
session's pixels per count. only raw sessions train, and reports from before the session's start
event are dropped, so clicking begin and allowing fullscreen are not learned. whether a press was a
drag is still read on screen, and clicks, pauses, and keys keep browser timing. the export also
holds the recorded desktop's pixels per count against hand speed. the core plans in counts as the
hand moved on that desktop, for the pixel distance, and turns the plan into the pixel path the
desktop showed. a reach then spreads any leftover along its path, so it still ends exactly on its
target. `reach` and `stroke` return that path for the simulated desktop when `desktop_curve` is
set. `move_to` sends the counts that draw the same path at the host's gain, because a person aims
by what they see: on a host that shows each count larger, the hand moves less, at the speed the
recorded pointer moved, instead of the recorded counts racing across the screen. a stroke's time
is stretched when its path, wandering included, would cover more than 9 counts a ms.

a resting hand nudges the mouse now and then. `fidget_rows` takes the motion between a mouse
action and the next action, leaving out a second on either side. bursts of motion within 150 ms
of each other are one nudge. a rest ends at the first one over 60 counts, because that is a move
with a purpose, such as underlining words while reading. each nudge's targets are the wait before
it, how far it reached, which way, and how long it took. its inputs are the hand's offset from where
it came to rest. every rest ends with one more row, how long the hand had kept still when the rest
ended, marked as a wait still running. most rests have no nudge at all, so without these rows the
network would learn only the waits that ended in one, which are the short ones. the network trains
those rows on the chance of a wait at least that long. the core keeps the network's state through
one rest and holds it to a 25 px leash, and `configure(trained_fidgets=0)` keeps the hand tuned
nudges. a reading trial is left out, because a hand that moves while its owner reads is
reading, and reading trains on its own. `reading` learns the time a passage of so many words took.
when a passage appears the page logs each line's and word's box, and `read_paths` learns the
pointer every 50 ms in shares of the passage: where it is against the text, how far into the
reading, and how many lines there are, then where it goes next. a reader's hand follows the text,
so the path is made in the passage's own units and lands on any passage the caller names. the
core keeps it within a quarter of the passage, and with no network the hand keeps still.

the networks:

- pointer: motion within a stroke, 10 ms at a time.
- plan: the strokes of a reach, given what is left to cover and the target's size. each stroke has a
  duration, a landing, and a pause after it, and the plan decides when to stop. a last stroke ends on
  the target by definition.
- reports: when the hardware sends the next report, given how fast the hand is moving.
- clicks, doubles, drags, holds, scroll, pauses, mistakes, spatial, fidgets, reading, read_paths,
  chords, modifier_clicks, keys: one model each.

a plan's pause between strokes stays under 800 ms, because training cuts a reach at any longer one.
each pointer step covers a share of what is left, so a step away lengthens every later one. a stroke
stays within 1.5 times its length of where it lands, just past the user's 99th percentile of 1.43,
or one the network keeps turning back on would run off without end. the last step lands exactly, so
a stroke that falls behind is kept close enough to finish in steps no longer than the user's longest
last step, 0.4 of the stroke or 100 counts, rather than jumping onto its end. a host stops the pointer
at the edge of the screen, so a trained path stops there too, or its reports would carry the pointer
back from where it never went.

a mixture's widest part reaches minutes, so the core draws a click again until its hold is under
400 ms, where android starts a long press, and the hand leaves within the 5 s training cuts leaves
at. a double click gap stays under the 500 ms that defines one. a drag waits under 5 s to move and
to let go. presses on the hold drill train holds only, since their length comes from the cue, and a
hold stays under twice its cue: the recorded ones never passed 1.65 times it, and every cue asked for
5 to 10 s, so a shorter one is past what the network saw. a held button wavers as 20 of the user's
22 recorded mouse holds did: bursts of about 16 counts over 70 ms, a still of about 600 ms between
them, heading back once they stray 110 counts from the press, or past a host's leash. the waver is
hand tuned for now, fit to those 102 bursts. `held` plays it for a caller that holds its own press
down, a slice at a time, near where the last press went down.

a pause runs from the end of one action to when the hand sets off for the next, given the two kinds
of action, how many boxes were drawn meanwhile, and whether a new step or drill trial began. keys or
notches in a row within one step belong to their own flow, so the pauses model never sees them and
the core gives them no pause. the page counts drawn boxes since the last action the same way the log
does, and the player reads that count, so training and playback measure the same thing.

network sizes follow the data, and scarce behaviors get more passes so they reach a minimum number
of updates. mistake kinds are counted from what was erased and what replaced it. repairs are also
counted by method: backspace, word erase, arrows, and clicking back into the text. a repair in the
middle of text needs `edit` and `caret` events, so older sessions show it only through key presses.

## plan and execute

`core/src/intent.rs` plans whole primitives, so every caller plays the same composition: move,
click, drag, hold, wheel, type, hold a key, and chords. an intent is planned from the model and its
seed alone, one chunk at a time. a chunk ends where a person would glance, such as when a reach
stops or a carried drag nears its drop, and the caller may report what it saw there: the pointer,
the target's new box, that the target is gone, or that something else is under the pointer. a seen
pointer goes through `correct`'s decision, a moved target gets a reaction pause and a new reach, and
a gone or covered one is given up as `lost`. no report means the hand trusts its own tracking, so a
caller that cannot look still gets a whole primitive. each move carries counts and the absolute
pixels after it, for devices and for screens. a takeover says how many events of the last chunk
went out, and ends the intent where the pointer was left. the core tracks what the device holds
down from the chunks it hands out, so after a takeover `next` lets go of any key or button left
down, and a new intent does the same first, rather than leave a modifier stuck under the person.

a pointer intent may hold modifiers through it, as for a ctrl+click, a shift+click, or a super+drag.
the last one goes down its lead before the press, timed back from the end of the reach and the
stillness drawn with it, so a long lead puts it down before the reach begins, as the user often
did. they come up in reverse, the first its lag after the release, and a given up intent lets go of
them once the person sees the target is gone. `modifier_clicks` learns the lead and lag from the
recordings, but there were only 12, so the export leaves a behavior with fewer than 40 examples
untrained and the core uses lognormals fit to those 12. `drill-modclick` records more.

a pointer the caller never placed starts where one first shows up: a place the user's hand rested
when a step or drill trial began, as shares of the screen exported with the model, or with no
model just inside the left, right, or bottom edge, away from the corners, as a hand coming in from
outside. a pointer that always starts in the same place is a tell.

a character the keyboard lacks takes a pause to recall how it is made, then the presses the host
makes it with, chosen by `configure(accents=...)`: us international dead keys, a compose key, or
macOS option chords. with no setting, or no way to make it, such as an emoji, it goes as one key.
nothing recorded types such characters, so the pause and the gaps between the presses are guesses.

the gaps between intents are planned too, because timing fingerprints as well as motion does. the
core keeps the kind of the last action, and an intent given the caller's idle time waits what is
left of the trained pause between the two kinds, counting the hand lingering at the end of the last
chunk as spent, since pauses were measured from a release. only time waiting on the caller, such
as an agent deciding, is outside it. `rest` and `read_words` cover a hand that waits or reads, and
`find_pointer` strokes a lost pointer toward the middle of the screen, because the reach that lost
it may have run into an edge the tracked position knows nothing of, then nudges it at once until it
is seen, from the same networks as a resting hand. a double click is timed from recorded double clicks, holds and time up alike, fit to the
host's window. chords are timed from recorded shortcuts, the key always released first.

`cdp/` is `human-cdp`, a devtools protocol proxy with no behavior of its own, and a library a host
builds its own proxy from. one hand plays every page and every connection on one model, in order on
a thread of its own, since a person has one pointer, and each connection relays everything else on
threads of its own, so a long reach never holds up other traffic. the hand plays through an
`Output`: the devtools protocol's own input by default, real X events through XTEST, or a host's
own. an output gives the screen as each page sees it, so the model's points are screen points and
pages are only where they get turned into page pixels, and may report where the pointer really is.
the hand then starts each reach from there, and a pointer read off where the hand sent it mid chunk
is a takeover: the model hears how much went out and lets go of what was left down. so is an
output saying a person acted, asked before every event, the first included, since a host may see a
viewer's keys or a move during the pause before a reach. clients retry a failed command whole, or
not at all, so a client's command a person interrupts waits for them instead of failing: once the
pointer has stayed put and the output has said nothing for the quiet spell, it plays again from
wherever they left the pointer, re-aimed at the element under the client's point. a takeover with
the button down lets it go, so that press has landed, and the client's release only answers, which
keeps it to one click. a host's intent still stops, since a host can tell its own caller. each action
names its page session and target, from the browser's attach events, so an output can find the
window and raise it when input moves to another page. a host's own intents go through the same
queue with no page, at screen pixels, glancing only at the pointer. over a pipe, the one browser
connection is shared: each command's id is made unique on the way in and given back on the way out,
and an event goes to the client that owns its session, found from the commands it sends and the
attaches it is answered, or to every client. what a client turns on for the whole browser is kept
per client, so each sees what a connection of its own would: the browser announces targets only to
the first to turn on auto-attach or discovery, so the first owns the sessions auto-attach makes and
the proxy attaches each later client to the same targets, or lists them to it as created, before
the browser answers it. a client turning off what another still uses is answered by the proxy, and
one that leaves has its sessions detached and what only it had on turned off. mouse commands
become intents aimed at the element under the client's point, found with `DOM.getNodeForLocation`,
and a press plays through its button going down, keeping the rest of the click for the client's
release. while the client holds a press open, the hand plays `held` a slice at a time, cut short
by the client's next command. a release after a press held past a second, longer than any click
holds, waits the user's reaction to a hold's cue before the button goes up, since the client lets go
on something it has just seen, as the user did when the hold drill's bar turned green. a host holds
on a cue of its own with `Hand::hold_until`, which asks the cue between the waver's events and lets
go a reaction after it shows, or at once at a cap, and says which. wheel commands become `wheel`. a fill becomes `type`, after a click
on the focused field unless the hand's last click was in it, and the select all chord when it holds
text, since a client focuses and selects with script, which no hand does. streams of keys go through
`key_report` as HID reports, so a client typing one key at a time still keeps a tempo. a played key
makes its own character, so the `char` event some clients send after it is answered and dropped,
and one with no key before it passes through. the client is
answered only once its input has played, so it waits as it would on Chrome. at each glance the proxy
reports the pointer, which is exact in a browser, and the element's box found again by its node.
the proxy's own command ids sit above 2^30 and their answers never reach the client. the websocket,
HTTP, and X11 code are written by hand, so the proxy needs only the core and `serde_json`. the X
output finds a page on screen from its window's place and size as the page reports them, which
holds for chrome's own frame and a window manager that adds none.

`HumanApp` plays chunks with `execute` on one clock. it may drop a late move, because the next one
covers it, and never anything else. before each intent it reports how long it was idle, whether a
new step began, and how much was drawn. at each glance it reports the pointer, the target's fresh
box, and whether something covers the target under the pointer, and starts over from a fresh look
when the core gives up. a primitive covers one target because later ones cannot be known yet.

chains start from a modal at a random location, which makes each start a new aimed movement. the
time on the modal measures reading and planning. interruptions are chat messages, dialogs, and
reminders that arrive mid chain.

## the gym and the models

the library core is rust, with rust, python, and go interfaces over the same code, so all three give
the same output for a seed. everything else in python here is offline tooling:

- `libhuman/solvers.py` says how to finish each chain, and `libhuman/drive.py` says how to act. `App`
  acts instantly for tests and `HumanApp` acts through a model, so one set of solvers serves both.
- python has no behavior of its own. autoplay loads a trained file or the core's hand tuned backend
  through `human`, and `training/evaluate.py` compares trained networks with that backend.
- `HumanApp` works closed loop: look, move, glance, fix. it waits for a target to stop moving,
  reports what it sees at each glance, and reads back what it typed. acting open loop misclicked on
  moving pages and typed into dialogs.
- `libhuman/autoplay.py` runs the model headless and streams its screen to a window that holds only
  an image. chrome cannot tell a person's input from automation, so a separate view is what makes
  watching read-only, and it leaves the keyboard alone. model runs record the same format as real
  sessions, under `data/autoplay`, so they can be compared.
- `training/` trains small recurrent mixture models with pytorch, offline, and can resume as sessions
  accumulate. they step one frame at a time and see how far is left, so a caller can feed in where
  the pointer really is. training exports plain weights for the rust core to run.

the pointer model takes a planned duration as input, so duration still comes from a simple law.

## measured from the first complete session

10 minutes, every step done with none skipped: element snapshots took 2.9 ms at the median and 8.9
ms at most, under the 16 ms of a frame at 60 Hz. `ui.jsonl` grew about 90 MB per hour. draw events
in that session are stamped at the end of the snapshot, so subtract `ms` from their `t`. events in
`ui.jsonl` are in arrival order, so sort by `t` before use.

## measured from the first demo

browser and evdev streams, same session, 1 kHz optical mouse:

- pointer samples: 60209 browser against about 59000 evdev reports, both with a 1.0 ms median gap
- presses: 0.25 ms median difference once aligned
- wheel: every notch accounted for, though 2 of 23 pairs arrived merged
- clicks: 11 of 11 small drifts produced browser pointer events
- raw counts are the real gap. pixels per count ran from 0.38 to 0.84 with speed, and rebuilding
  counts from pixels with that curve gave a 7.6% median error over 20 ms windows
