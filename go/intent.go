package libhuman

import "fmt"

// Target is a target on screen: its middle and its size, in pixels.
type Target struct {
	X, Y, Width, Height float64
}

// Event is one thing an intent does, WaitMs after the one before. Kind is move, down, up, wheel,
// key_down, key_up, or wait. a move carries whole counts DX, DY and the absolute pixels X, Y the
// pointer is at after it, so a caller can play either. down and up carry Button, 0 left, 1 middle,
// and 2 right, and Count, 2 for the second press of a double click. wheel carries Notches, positive
// scrolling down, and keys carry Key.
type Event struct {
	WaitMs                 float64
	Kind                   string
	DX, DY                 int
	X, Y                   float64
	Button, Count, Notches int
	Key                    string
}

// Pace is what a caller knows about the time before an intent: IdleMs since its last chunk finished
// playing, thinking included, whether a new step of the task began, and how much was just shown.
// the intent's first event then waits what is left of the user's pause between the last kind of
// action and this one. an intent given no Pace adds no pause. Keys, on a pointer intent, are
// modifiers such as Control held through it, for a ctrl+click or a super+drag.
type Pace struct {
	IdleMs  float64
	NewStep bool
	Shown   int
	Keys    []string
}

// paced adds the pace, if any, to a request.
func paced(request map[string]any, pace []Pace) map[string]any {
	for _, p := range pace {
		request["idle_ms"], request["new_step"], request["shown"] = p.IdleMs, p.NewStep, p.Shown
		if len(p.Keys) > 0 {
			request["keys"] = p.Keys
		}
	}
	return request
}

// Chunk is part of an intent. Then is glance where a person would look, so report what was seen
// with the Observe calls and ask Next for the rest, done once the intent is finished, or lost once
// it was given up.
type Chunk struct {
	Events []Event
	Then   string
}

func eventFrom(row []any) (Event, error) {
	number := func(at int) float64 {
		if at < len(row) {
			if value, ok := row[at].(float64); ok {
				return value
			}
		}
		return 0
	}
	if len(row) < 2 {
		return Event{}, fmt.Errorf("libhuman: bad event %v", row)
	}
	wait, okWait := row[0].(float64)
	kind, okKind := row[1].(string)
	if !okWait || !okKind {
		return Event{}, fmt.Errorf("libhuman: bad event %v", row)
	}
	event := Event{WaitMs: wait, Kind: kind}
	switch kind {
	case "move":
		event.DX, event.DY, event.X, event.Y = int(number(2)), int(number(3)), number(4), number(5)
	case "down", "up":
		event.Button, event.Count = int(number(2)), int(number(3))
	case "wheel":
		event.Notches = int(number(2))
	case "key_down", "key_up":
		event.Key, _ = row[2].(string)
	}
	return event, nil
}

func (m *Model) chunk(request map[string]any) (Chunk, error) {
	var answer struct {
		Events [][]any `json:"events"`
		Then   string  `json:"then"`
	}
	if err := m.call(request, &answer); err != nil {
		return Chunk{}, err
	}
	chunk := Chunk{Events: make([]Event, len(answer.Events)), Then: answer.Then}
	for at, row := range answer.Events {
		event, err := eventFrom(row)
		if err != nil {
			return Chunk{}, err
		}
		chunk.Events[at] = event
	}
	return chunk, nil
}

func aimed(method string, target Target) map[string]any {
	return map[string]any{"method": method, "x": target.X, "y": target.Y, "width": target.Width,
		"height": target.Height}
}

// Move starts reaching a target without pressing it, from the tracked position. every intent takes
// an optional Pace.
func (m *Model) Move(target Target, pace ...Pace) (Chunk, error) {
	return m.chunk(paced(aimed("move", target), pace))
}

// Click starts reaching a target and pressing it clicks times with a button.
func (m *Model) Click(target Target, button, clicks int, pace ...Pace) (Chunk, error) {
	request := aimed("click", target)
	request["button"], request["clicks"] = button, clicks
	return m.chunk(paced(request, pace))
}

// Drag starts gripping a target near its top, carrying it to toX, toY, and letting go over a drop
// area that size, which may be zero.
func (m *Model) Drag(target Target, toX, toY, dropWidth, dropHeight float64, pace ...Pace) (Chunk, error) {
	request := aimed("drag", target)
	request["to_x"], request["to_y"] = toX, toY
	request["drop_width"], request["drop_height"] = dropWidth, dropHeight
	return m.chunk(paced(request, pace))
}

// Hold starts reaching a target and holding it down for about ms.
func (m *Model) Hold(target Target, ms float64, pace ...Pace) (Chunk, error) {
	request := aimed("hold", target)
	request["ms"] = ms
	return m.chunk(paced(request, pace))
}

// Wheel turns the wheel by signed notches, with overscroll and drift of the hand. a pane, which may
// be nil, is moved into first if the hand is outside it.
func (m *Model) Wheel(notches int, pane *Target, pace ...Pace) (Chunk, error) {
	request := map[string]any{"method": "wheel"}
	if pane != nil {
		request = aimed("wheel", *pane)
	}
	request["notches"] = notches
	return m.chunk(paced(request, pace))
}

// Type types text, always ending with exactly it. mistakes false leaves out typos and repairs.
func (m *Model) Type(text string, terminal, mistakes bool, pace ...Pace) (Chunk, error) {
	request := map[string]any{"method": "type", "text": text, "terminal": terminal, "mistakes": mistakes}
	return m.chunk(paced(request, pace))
}

// HoldKey holds one key down for about ms.
func (m *Model) HoldKey(key string, ms float64, pace ...Pace) (Chunk, error) {
	return m.chunk(paced(map[string]any{"method": "hold_key", "key": key, "ms": ms}, pace))
}

// Chord presses keys together, such as Control and l: the last is tapped while the rest are held.
func (m *Model) Chord(keys []string, pace ...Pace) (Chunk, error) {
	return m.chunk(paced(map[string]any{"method": "chord", "keys": keys}, pace))
}

// FindPointer nudges a pointer whose place is unknown, as a resting hand does but at once, with a
// glance after each nudge. observe the pointer once it is seen.
func (m *Model) FindPointer(pace ...Pace) (Chunk, error) {
	return m.chunk(paced(map[string]any{"method": "find_pointer"}, pace))
}

// Rest leaves the hand resting for ms, nudging the mouse unless the hand is on the keys, judged by
// the last intent.
func (m *Model) Rest(ms float64) (Chunk, error) {
	return m.chunk(map[string]any{"method": "rest", "ms": ms})
}

// RestSince is Rest for a caller that knows how long ago its last key and mouse input went out:
// the hand is on whichever was used last.
func (m *Model) RestSince(ms, sinceKeyMs, sinceMouseMs float64) (Chunk, error) {
	return m.chunk(map[string]any{"method": "rest", "ms": ms, "since_key_ms": sinceKeyMs,
		"since_mouse_ms": sinceMouseMs})
}

// Held keeps the hand on a button the caller pressed and still holds, wavering for ms as the user's
// held presses did. call it again for as long as the button stays down.
func (m *Model) Held(ms float64) (Chunk, error) {
	return m.chunk(map[string]any{"method": "held", "ms": ms})
}

// ReadWords reads a passage of this many words at left, top, width, height with this many lines,
// the hand moving over it as a reader's does, for as long as reading it takes.
func (m *Model) ReadWords(left, top, width, height float64, lines, words int) (Chunk, error) {
	return m.chunk(map[string]any{"method": "read_words", "left": left, "top": top, "width": width,
		"height": height, "lines": lines, "words": words})
}

// Next returns the next chunk of the intent under way, reacting to what was observed since the last.
func (m *Model) Next() (Chunk, error) {
	return m.chunk(map[string]any{"method": "next"})
}

func (m *Model) observe(facts map[string]any) error {
	facts["method"] = "observe"
	var nothing any
	return m.call(facts, &nothing)
}

// ObservePointer reports where the pointer was seen. it teaches the host curve, as See does.
func (m *Model) ObservePointer(x, y float64) error {
	return m.observe(map[string]any{"pointer": []float64{x, y}})
}

// ObserveTarget reports where the target is now. once a drag is carrying, it is the drop area.
func (m *Model) ObserveTarget(target Target) error {
	return m.observe(map[string]any{"target": []float64{target.X, target.Y, target.Width, target.Height}})
}

// ObserveTargetGone reports the target is gone, so the intent is given up.
func (m *Model) ObserveTargetGone() error {
	return m.observe(map[string]any{"target": nil})
}

// ObserveOnTarget reports whether the thing under the pointer is the target. false gives it up.
func (m *Model) ObserveOnTarget(on bool) error {
	return m.observe(map[string]any{"on_target": on})
}

// TakenOver says a person took the mouse after count events of the last chunk went out. it ends the
// intent and keeps the tracked position honest. if a key or button was left down, Next lets go of
// it, and so does the next intent.
func (m *Model) TakenOver(count int) error {
	return m.observe(map[string]any{"taken_over": count})
}
