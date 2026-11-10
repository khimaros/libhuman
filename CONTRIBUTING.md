# contributing

- end-to-end tests use fifos as input devices. never inject real input events in tests, because
  they would land on the desktop of whoever runs them.
- new surfaces need no capture code: elements with `data-target`, or standard interactive elements,
  are logged automatically.
- never use native html drag and drop. use pointer events, or the recording loses the whole drag.
- task steps check `World` state and must not reach into surfaces.
- anything random in the simulation comes from the seeded `Rng`.
- how a primitive is composed belongs in `core/src/intent.rs`, never in a binding or in `drive.py`,
  so autoplay keeps playing exactly what devices get. python drives the core through `human` and
  has no behavior of its own.
- every input has a trained form and a heuristic form, fit to the user's recordings where they
  exist. a behavior no recording covers gets a drill, so it can be trained. one with too few
  examples to teach a network is held back with `LEAST_EXAMPLES` in `training/train.py`, so the
  core keeps its heuristic until the drill has recorded enough.
- a trained draw is bounded by what training could have seen, such as the pauses it cuts at, since
  a mixture's widest part reaches far past anything recorded.
- the time between inputs is input too, and can be fingerprinted like the rest. every planned gap
  comes from the core, trained where there is data. only time spent waiting on a caller is not.
- the app has no npm dependencies, and the python side uses only the standard library.
