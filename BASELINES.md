# baselines

values from an earlier hand tuned HID input model, to compare against what these
sessions measure. the mouse values come from about 107 seconds of one person on a 1 kHz optical mouse:
183 strokes, 57 clicks, 16 scroll bursts, and 160 wheel notches. they are mouse counts, and the DPI
is unknown, so trust shapes and ratios over absolute speeds. the typing model was not fit to
recorded keystrokes. none of the final motion has been judged as human yet.

## strokes

- stroke time: T = 0.107 * log2(D/30 + 1) seconds, D in counts
- peak speed is about 3x the average. strokes over 300 counts peak at a median of 5700 counts/s (p10
  3100, p90 8500)
- the peak falls 41% of the way through a stroke (p10 0.11, p90 0.79)
- reports about every 1 ms. 55% of deltas are a single count, and the largest was 26
- net distance over path length is 0.915 for long strokes
- angle from horizontal: p10 3, p50 43, p90 80 degrees

## desk and lifts

- reach: 90% of long strokes under 1600 counts, median 651, max 2721
- pause between same direction strokes: median 148 ms (p10 62, p90 343)
- reposition distance is an estimate, because lifts only appear as gaps in motion

## aim error

- 31 of 90 long strokes were followed by a correction about 102 ms later (p10 71, p90 299), of about
  39 counts (p90 115)
- 58% of corrections continued forward, so undershoot is more common than overshoot

## clicks

- hold: median 96 ms (p10 77, p90 122)
- pause from the pointer stopping to the press: median 98 ms (p10 19, p90 239)
- 7 of 53 clicks moved at all, at most 5 counts, net 1 or less
- first motion after release: median 105 ms (p10 34, p90 262)
- 23 of 57 clicks had a small correction just before the press
- double click gaps were not measured

## scrolling

- a finger stroke is about 5-8 notches (max 13), then a reset of about 205 ms (mostly 180-330)
- gaps within a stroke are bell shaped: 9-12 ms in the middle, 17-30 ms at the ends
- one notch at a time. bursts ran from 1 to 46 notches
- 5 of 16 bursts changed direction
- 10 of 16 bursts moved during the scroll, a median net of 10 counts, 67% vertical. scrolling
  started a median of 3 ms after the last motion

## idle

- 15 micro nudges in about 2 minutes: path median 8 counts, about 25 ms long, spaced a median of 4 s
  (p10 0.3, p90 28)
- the hand moved about 44% of the time. still periods over 300 ms: median 394 ms

## typing, not measured

- median gap from WPM at 5 keystrokes per word, 40 WPM by default, log-normal sigma 0.35, clamped to
  1/4x-4x
- 1.5x after a space, 3x after . ! ? and newline, a 2% chance of an extra 5x thinking pause
- key hold: uniform 40-110 ms
- mistakes at 1% per letter: 70% neighboring key, 30% doubled, then a 3x notice pause and backspace
