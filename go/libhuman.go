// Package libhuman binds the rust core, so go gets the same output as every other language for
// the same seed. Load links the core into the program and needs cgo. Start runs it in a helper, for
// programs built without cgo. both give the same Model.
package libhuman

import (
	"encoding/json"
	"errors"
	"fmt"
)

// link carries one json request to the core and brings back its reply.
type link interface {
	send(request string) (string, error)
	close()
}

// Point is one timed pointer position.
type Point struct {
	WaitMs, X, Y float64
}

// KeyEvent is one key going down or up.
type KeyEvent struct {
	AtMs float64
	Down bool
	Key  string
}

// DragTimes is the timing of a drag.
type DragTimes struct {
	BeforeMoveMs, MovingMs, BeforeReleaseMs float64
}

// Report is one hardware report: the wait before it, whole counts of motion, and the pixels the
// learned host curve expects those counts to move the pointer.
type Report struct {
	WaitMs float64
	DX, DY int
	PX, PY float64
}

// ScrollStep is one wheel notch, with any drift of the hand that comes with it.
type ScrollStep struct {
	WaitMs        float64
	Notch, DX, DY int
}

// Heuristic is the path to give Load or Start for the hand tuned backend, which needs no file.
// every call below works the same with it or with a trained model.
const Heuristic = "heuristic"

// Model holds loaded networks and a generator. it is not safe for concurrent use.
type Model struct {
	link link
}

// Close frees the model. calling it twice is safe.
func (m *Model) Close() {
	if m.link != nil {
		m.link.close()
		m.link = nil
	}
}

// call runs one primitive in the core and decodes its result into out.
func (m *Model) call(request map[string]any, out any) error {
	encoded, err := json.Marshal(request)
	if err != nil {
		return err
	}
	reply, err := m.link.send(string(encoded))
	if err != nil {
		return err
	}
	var answer struct {
		Ok    json.RawMessage `json:"ok"`
		Error string          `json:"error"`
	}
	if err := json.Unmarshal([]byte(reply), &answer); err != nil {
		return err
	}
	if answer.Error != "" {
		return errors.New("libhuman: " + answer.Error)
	}
	return json.Unmarshal(answer.Ok, out)
}

func pointsFrom(rows [][3]float64) []Point {
	points := make([]Point, len(rows))
	for at, row := range rows {
		points[at] = Point{WaitMs: row[0], X: row[1], Y: row[2]}
	}
	return points
}

func reportsFrom(rows [][5]float64) []Report {
	reports := make([]Report, len(rows))
	for at, row := range rows {
		reports[at] = Report{WaitMs: row[0], DX: int(row[1]), DY: int(row[2]), PX: row[3], PY: row[4]}
	}
	return reports
}

// plan runs a primitive that returns reports.
func (m *Model) plan(request map[string]any) ([]Report, error) {
	var rows [][5]float64
	err := m.call(request, &rows)
	return reportsFrom(rows), err
}

// Configure adjusts the host: gain in pixels per count, screen_width, desk_width, wpm, variance,
// and the other tuning names in core/src/heuristic.rs. a gain starts the learned curve over, flat at
// that gain, as for a new host.
func (m *Model) Configure(settings map[string]float64) error {
	var nothing any
	return m.call(map[string]any{"method": "configure", "settings": settings}, &nothing)
}

// See takes a sighting of the pointer. the host curve learns how far the reports sent since the
// last sighting went, and the next plan starts from here.
func (m *Model) See(x, y float64) error {
	var nothing any
	return m.call(map[string]any{"method": "see", "x": x, "y": y}, &nothing)
}

// Played says only the first count reports of the last plan went out, after cutting it short, so
// the tracked position and the next sighting leave out the rest.
func (m *Model) Played(count int) error {
	var nothing any
	return m.call(map[string]any{"method": "played", "count": count}, &nothing)
}

// GainCurve returns [counts per ms, pixels per count] pairs as learned from sightings so far.
func (m *Model) GainCurve() ([][2]float64, error) {
	var curve [][2]float64
	err := m.call(map[string]any{"method": "gain_curve"}, &curve)
	return curve, err
}

// SetPosition says where the pointer was put from outside, in pixels, such as homing to a corner,
// so the next plan starts from there. it teaches the host curve nothing.
func (m *Model) SetPosition(x, y float64) error {
	var nothing any
	return m.call(map[string]any{"method": "set_position", "x": x, "y": y}, &nothing)
}

// SetPositionKeepingRest says where the pointer is without moving the point a resting hand
// fidgets around, for a nudge that was cut short or not allowed.
func (m *Model) SetPositionKeepingRest(x, y float64) error {
	var nothing any
	return m.call(map[string]any{"method": "set_position", "x": x, "y": y, "keep_rest": true}, &nothing)
}

// NoteDesk records counts the mouse moved on its desk that no plan made, such as live relative
// input, so later reaches lift where they should. the pointer went somewhere unknown, so the next
// sighting only says where it is. scroll and press drift are tracked already.
func (m *Model) NoteDesk(dx, dy float64) error {
	var nothing any
	return m.call(map[string]any{"method": "note_desk", "dx": dx, "dy": dy}, &nothing)
}

// KeyStep is one keyboard report to send, and the wait before it.
type KeyStep struct {
	WaitMs float64
	Report []byte
}

// KeyReport takes one HID boot keyboard report as it arrives and returns the steps to send, which
// may add a mistake and its repair. idleMs is the time since the last step went out, and counts
// toward the next wait. live passes the report through while keeping track of what is held.
func (m *Model) KeyReport(report []byte, idleMs float64, live bool) ([]KeyStep, error) {
	bytes := make([]int, len(report))
	for at, value := range report {
		bytes[at] = int(value)
	}
	var rows [][2]json.RawMessage
	err := m.call(map[string]any{"method": "key_report", "report": bytes, "idle_ms": idleMs, "live": live}, &rows)
	if err != nil {
		return nil, err
	}
	steps := make([]KeyStep, len(rows))
	for at, row := range rows {
		var values []int
		if err := json.Unmarshal(row[0], &steps[at].WaitMs); err != nil {
			return nil, err
		}
		if err := json.Unmarshal(row[1], &values); err != nil {
			return nil, err
		}
		steps[at].Report = make([]byte, len(values))
		for index, value := range values {
			steps[at].Report[index] = byte(value)
		}
	}
	return steps, nil
}

// Position returns where the model believes the pointer is.
func (m *Model) Position() (x, y float64, err error) {
	var pair [2]float64
	err = m.call(map[string]any{"method": "position"}, &pair)
	return pair[0], pair[1], err
}

// MoveTo returns reports in whole counts from the tracked position to a target, fitted to the
// learned host curve. carrying means a button is down, so the hand cannot lift or miss. to change
// target partway, stop sending, call Played with how many went out, and call this again.
func (m *Model) MoveTo(x, y, width, height float64, carrying bool) ([]Report, error) {
	return m.plan(map[string]any{"method": "move_to", "x": x, "y": y, "width": width, "height": height,
		"carrying": carrying})
}

// MoveDirect returns plain reports straight to a point, at most counts an axis every reportMs, for
// live input that should not be humanized. the host curve at that pace sets how many it takes.
func (m *Model) MoveDirect(x, y float64, counts int, reportMs float64) ([]Report, error) {
	return m.plan(map[string]any{"method": "move_direct", "x": x, "y": y, "counts": counts, "report_ms": reportMs})
}

// Correct reacts to a look at the screen: it takes seen as a sighting, as See does, and returns the
// reports that fix a miss of the width by height target around x, y, or none when the hand presses
// from there. it always fixes from outside the target, and from inside as often as the recorded
// user did, or as the reaim setting says. the caller does the looking.
func (m *Model) Correct(seenX, seenY, x, y, width, height float64) ([]Report, error) {
	return m.plan(map[string]any{"method": "correct", "seen_x": seenX, "seen_y": seenY, "x": x, "y": y,
		"width": width, "height": height})
}

// Settle returns the wait between stopping and pressing.
func (m *Model) Settle() (ms float64, err error) {
	err = m.call(map[string]any{"method": "settle"}, &ms)
	return ms, err
}

// ClickDrift returns the counts a hand moves during a press, usually none.
func (m *Model) ClickDrift() (dx, dy int, err error) {
	var pair [2]int
	err = m.call(map[string]any{"method": "click_drift"}, &pair)
	return pair[0], pair[1], err
}

// Fidget returns one nudge of a resting hand, and its first wait is the gap since the last one.
// the caller decides when a nudge is allowed.
func (m *Model) Fidget() ([]Report, error) {
	return m.plan(map[string]any{"method": "fidget"})
}

// ScrollSteps returns the notches of a signed scroll, with any overscroll and drift of the hand.
func (m *Model) ScrollSteps(notches int) ([]ScrollStep, error) {
	var rows [][4]float64
	if err := m.call(map[string]any{"method": "scroll_steps", "notches": notches}, &rows); err != nil {
		return nil, err
	}
	steps := make([]ScrollStep, len(rows))
	for at, row := range rows {
		steps[at] = ScrollStep{WaitMs: row[0], Notch: int(row[1]), DX: int(row[2]), DY: int(row[3])}
	}
	return steps, nil
}

// Reach returns the path from one point to a target of the given size, ending exactly on it.
func (m *Model) Reach(x0, y0, x1, y1, width, height float64) ([]Point, error) {
	var rows [][3]float64
	err := m.call(map[string]any{"method": "reach", "x0": x0, "y0": y0, "x1": x1, "y1": y1,
		"width": width, "height": height}, &rows)
	return pointsFrom(rows), err
}

// Stroke returns one motion lasting about ms, ending exactly on the point. use it inside a drag.
func (m *Model) Stroke(x0, y0, x1, y1, ms float64) ([]Point, error) {
	var rows [][3]float64
	err := m.call(map[string]any{"method": "stroke", "x0": x0, "y0": y0, "x1": x1, "y1": y1, "ms": ms}, &rows)
	return pointsFrom(rows), err
}

// PressOffset returns where in a target to press, as shares of its size from the middle.
func (m *Model) PressOffset(width, height float64) (x, y float64, err error) {
	var pair [2]float64
	err = m.call(map[string]any{"method": "press_offset", "width": width, "height": height}, &pair)
	return pair[0], pair[1], err
}

// ClickTimes returns how long a press is held and how long the hand stays after release. button
// is 0 for left, 1 for middle, and 2 for right.
func (m *Model) ClickTimes(width, height float64, button int) (holdMs, leaveMs float64, err error) {
	var pair [2]float64
	err = m.call(map[string]any{"method": "click_times", "width": width, "height": height, "button": button}, &pair)
	return pair[0], pair[1], err
}

// DoubleGap returns the time from the first press of a double click to the second.
func (m *Model) DoubleGap(width float64) (ms float64, err error) {
	err = m.call(map[string]any{"method": "double_gap", "width": width}, &ms)
	return ms, err
}

// DoubleTimes returns a double click's first hold, the time the button is up between its presses,
// and its second hold, for a caller that sends the presses itself. they fit the host's double click
// window, set with the double_click_ms setting.
func (m *Model) DoubleTimes(width float64) (firstMs, upMs, secondMs float64, err error) {
	var times [3]float64
	err = m.call(map[string]any{"method": "double_times", "width": width}, &times)
	return times[0], times[1], times[2], err
}

// DragTimes returns the timing of a drag over a distance, onto a target of the given size.
func (m *Model) DragTimes(distance, width, height float64) (DragTimes, error) {
	var times [3]float64
	err := m.call(map[string]any{"method": "drag_times", "distance": distance, "width": width, "height": height}, &times)
	return DragTimes{times[0], times[1], times[2]}, err
}

// ReadTime returns how long reading a passage of this many words takes, in milliseconds.
func (m *Model) ReadTime(words int) (ms float64, err error) {
	err = m.call(map[string]any{"method": "read_time", "words": words}, &ms)
	return ms, err
}

// ReadPath returns the pointer's path while a passage at left, top, width, height with this many
// lines is read for ms, from x0, y0. a hand that keeps still stays put.
func (m *Model) ReadPath(x0, y0, left, top, width, height float64, lines int, ms float64) ([]Point, error) {
	var rows [][3]float64
	err := m.call(map[string]any{"method": "read_path", "x0": x0, "y0": y0, "left": left, "top": top,
		"width": width, "height": height, "lines": lines, "ms": ms}, &rows)
	return pointsFrom(rows), err
}

// Read returns reports that move the pointer as a reader's hand does over a passage for ms, from
// the tracked position.
func (m *Model) Read(left, top, width, height float64, lines int, ms float64) ([]Report, error) {
	return m.plan(map[string]any{"method": "read", "left": left, "top": top, "width": width,
		"height": height, "lines": lines, "ms": ms})
}

// HoldTime returns how long a hold really lasts when asked to last wanted milliseconds.
func (m *Model) HoldTime(wanted float64, key bool) (ms float64, err error) {
	err = m.call(map[string]any{"method": "hold_time", "wanted": wanted, "key": key}, &ms)
	return ms, err
}

// CueReaction returns how long after a cue a hold is let go of, as the user reacted to one.
func (m *Model) CueReaction(key bool) (ms float64, err error) {
	err = m.call(map[string]any{"method": "cue_reaction", "key": key}, &ms)
	return ms, err
}

// Pause returns the wait between two kinds of action, which are mouse, key, and wheel. shown is
// how many things just appeared, and newStep says a new task just began.
func (m *Model) Pause(before, after string, shown int, newStep bool) (ms float64, err error) {
	err = m.call(map[string]any{"method": "pause", "before": before, "after": after,
		"shown": shown, "new_step": newStep}, &ms)
	return ms, err
}

// Scroll returns the wait in milliseconds before each wheel notch.
func (m *Model) Scroll(notches int) ([]float64, error) {
	var waits []float64
	err := m.call(map[string]any{"method": "scroll", "notches": notches}, &waits)
	return waits, err
}

// Typing returns timed key events that always end with exactly this text, mistakes and repairs
// included. terminal selects ctrl+w over ctrl+backspace for erasing a word.
func (m *Model) Typing(text string, terminal bool) ([]KeyEvent, error) {
	var rows [][]any
	if err := m.call(map[string]any{"method": "typing", "text": text, "terminal": terminal}, &rows); err != nil {
		return nil, err
	}
	events := make([]KeyEvent, len(rows))
	for at, row := range rows {
		moment, okTime := row[0].(float64)
		action, okAction := row[1].(string)
		key, okKey := row[2].(string)
		if !okTime || !okAction || !okKey {
			return nil, fmt.Errorf("libhuman: bad key event %v", row)
		}
		events[at] = KeyEvent{AtMs: moment, Down: action == "down", Key: key}
	}
	return events, nil
}
