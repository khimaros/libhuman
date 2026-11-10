# requirements

libhuman records one person's real mouse and keyboard behavior while they work through simulated
desktop tasks, trains small recurrent models on those recordings, and runs them from a shared core
library across rust, go, and python.

## use cases

- the end goal: train a model of the user's real input, then ship libhuman as a library for rust,
  go, and python with primitives for typical human input, using those models to mediate behavior.
  recordings must therefore segment cleanly into primitives such as a reach, click, drag, scroll,
  or typed run, with enough context to condition on.
- hardware HID forwarders fit their human input model to this data, replacing a two minute sample of
  one person. that model works in mouse counts, so it needs raw sessions as well as browser data.
- the baseline typing model came from a spec, not from recorded keystrokes. this is the first real data
  for it: speeds, gaps, key holds, mistake rates, and notice pauses.
- the baseline recording has no double clicks, and can only estimate how far the hand travels on a lift.
  double click gaps need measuring here, and reposition distance stays an estimate unless a session
  records it some other way.
- see `BASELINES.md` for the values to compare against.

## capture

1. capture all mouse and keyboard input during a session.
2. capture what is on screen during a session: the position, size, and visibility of every element
   on every changed frame, and the text it holds with a box per line. video is optional and off
   by default.
3. input, screen, and task events must share one clock, so response time can be measured from
   what appeared on screen to the first input that followed.
4. input is recorded from the browser by default: every pointer sample at the rate the browser
   receives it, every button and key press and release, and wheel events.
5. the focused simulated window is recorded alongside input, so it is clear what the pointer and
   keyboard were doing. text fields record each edit and caret move, so a fix made in the middle of
   the text can be seen.
6. capture runs on the host as a fullscreen app. device input is kept only while the app has focus,
   so nothing typed elsewhere on the host can be recorded.
6a. sessions record device level input by default: mouse counts before pointer acceleration, one
    timestamp per hardware report, and wheel notches, with the mouse's dpi. pointer motion trains
    only on these counts. `--no-raw` turns it off, which autoplay and tests always do.

## tasks

7. tasks are given to the user during the session and cover real desktop use: browser use,
   running commands in the terminal, and navigating and interacting with the desktop.
8. sessions string multiple tasks together into chains, so behavior while analyzing a task and
   while moving between tasks can be studied. the start and end of every task and step is
   recorded.
9. these surfaces are simulated, so the position and size of every target, the moment every
   change is drawn, and the expected next action are always known.
10. instructions appear between chains in a modal dialog at a random location. it stays until the
    user clicks it, and the chain starts on that click, which is recorded like any other target.
11. the simulation has the basic shape and behavior of a real desktop OS, in a fullscreen app:
    windows, a dock, an overview, and applications, including simulated browsers and websites.
12. tasks include passages of text to type, so the intended text is known and every mistake and
    correction can be identified, alongside free typing where the user writes their own words.
13. chains cover: office order, research note, pay an invoice, inbox triage, failed deploy, code
    fix, tidy files, compare and arrange, spreadsheet, transcription, long pages, and sort and
    arrange. every session includes the last two, because scrolling and drags are the scarcest
    behaviors. every step names the app to use and gives its exact actions one at a time, including
    which keys to press and what to drag where, so the user never guesses what to do.
14. some steps include a snag that forces hesitation or recovery.
15. chains are interrupted at times by chat messages and system dialogs, and each interruption
    is recorded.
16. the user can run many sessions over time. sessions alternate between groups of chains, and
    each has new values, so data keeps accumulating.
17. every click, key, scroll, drag, and drop records the bounding box of what it landed on. actions
    on empty space record the surface they landed on.
18. the simulation supports the common keyboard shortcuts of a desktop, browser, and terminal, and
    familiar mouse habits such as middle click, so habits carry over into the data.
19. nothing may interrupt pointer data during an action. drags in particular must be fully recorded.
20. the user can watch the model work through the same task chains on the simulated desktop. its
    runs are recorded in the same format as real sessions, so the two can be compared.
21. the first model is hand built from recorded sessions. it sits behind one interface, so a trained
    model that keeps improving with new sessions can replace it.
22. watching is read-only. it takes no input from the user and leaves the keyboard alone.
23. the library core is rust, with rust, python, and go interfaces over the same code, so all three
    give the same output for the same seed. training stays offline in python and exports a portable
    model file that the core runs without any machine learning runtime.
24. drills repeat one kind of input at a time, for the behaviors chains leave scarce: clicks, double
    clicks, right and middle clicks, drags, scrolling, shortcuts, typing, fixing text in place,
    holding for 5 to 10 seconds and releasing on a cue, and moving between mouse and keyboard.
    targets vary in place and size, and a mixed drill shuffles every kind together. drills
    run only when asked for, are recorded like chains, and can be played by the model.
25. training covers every behavior, each linked to what it was aimed at: reach plans, clicks, double
    clicks, drags, holds, scrolling, pauses, mistakes, repairs by backspace, word erase, or moving
    back into the text, and hardware report timing, as well as pointer motion and keys.
26. planning and execution are separate. each primitive is planned as a whole from the model and its
    seed alone, and played on one clock, with the screen checked between plans.
27. a hand tuned backend runs in the rust core for weaker hardware, needing no model file. it has
    the same api as trained models, chosen by what is loaded, and a trained model uses it for any
    behavior it has no network for. output can be whole mouse counts, given a per-host gain.
28. libhuman tracks the pointer and corrects misses from a position the caller reports, and learns
    the gain from it. finding the pointer on screen stays with the caller. the gain is learned
    against hand speed, so reaches land on a host that accelerates the mouse, and a host without
    acceleration keeps a flat gain.
29. typing can also arrive one keyboard report at a time, for a device that forwards keys and cannot
    wait for the whole text. tempo, runs, and mistake odds carry across reports, and the host always
    ends with exactly what was sent.

## behaviors the data must support

recordings must hold enough detail to measure these later. they are examples of what matters,
and the list can grow.

- pointer: stroke duration against distance, speed profile along a stroke, curvature, overshoot
  and correction, report timing.
- hand on the desk: stroke length, lifts and repositioning, seen as gaps in motion.
- aim error: undershoot against overshoot, and the size and timing of corrections after a stroke.
- clicks: settle time before a press, corrections just before it, hold time, double click gaps,
  motion during a click, and time until the pointer leaves after release.
- scrolling: notch timing, flicks and pauses between them, overscroll and return, hand drift.
- idle: small nudges, how often the hand is moving, and how long still periods last.
- typing: speed, key hold, gaps between keys, overlap between keys, pauses at word and sentence
  ends, thinking pauses, burst to burst variation.
- mistakes: wrong and doubled keys, time to notice them, correction with backspace.
- transitions: reading and planning time, first input after a new task, moves between
  applications.
