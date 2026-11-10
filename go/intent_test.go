package libhuman

import "testing"

var button = Target{X: 900, Y: 500, Width: 60, Height: 44}

func inside(x, y float64, target Target) bool {
	return x >= target.X-target.Width/2 && x <= target.X+target.Width/2 &&
		y >= target.Y-target.Height/2 && y <= target.Y+target.Height/2
}

// a click glances after its reach, takes a sighting there, and presses once with nothing to fix.
func TestAClickReachesLooksAndPresses(t *testing.T) {
	model := open(t, Heuristic)
	defer model.Close()
	if err := model.SetPosition(200, 200); err != nil {
		t.Fatal(err)
	}
	chunk, err := model.Click(button, 0, 1)
	if err != nil || chunk.Then != "glance" || len(chunk.Events) == 0 {
		t.Fatalf("click gave %v, %v", chunk, err)
	}
	last := chunk.Events[len(chunk.Events)-1]
	if last.Kind != "move" || !inside(last.X, last.Y, button) {
		t.Fatalf("reach ended with %+v", last)
	}
	if err := model.ObservePointer(last.X, last.Y); err != nil {
		t.Fatal(err)
	}
	chunk, err = model.Next()
	if err != nil || chunk.Then != "done" {
		t.Fatalf("next gave %v, %v", chunk, err)
	}
	downs := 0
	for _, event := range chunk.Events {
		if event.Kind == "down" && event.Button == 0 && event.Count == 1 {
			downs++
		}
	}
	if downs != 1 {
		t.Fatalf("pressed %d times in %+v", downs, chunk.Events)
	}
}

// a ctrl+click holds control from before the press until after the release.
func TestAModifiedClickHoldsItsKeyAroundThePress(t *testing.T) {
	model := open(t, Heuristic)
	defer model.Close()
	if err := model.SetPosition(200, 200); err != nil {
		t.Fatal(err)
	}
	var kinds []string
	chunk, err := model.Click(button, 0, 1, Pace{Keys: []string{"Control"}})
	for err == nil {
		for _, event := range chunk.Events {
			if event.Kind != "move" && event.Kind != "wait" {
				kinds = append(kinds, event.Kind+" "+event.Key)
			}
		}
		if chunk.Then != "glance" {
			break
		}
		chunk, err = model.Next()
	}
	want := []string{"key_down Control", "down ", "up ", "key_up Control"}
	if err != nil || len(kinds) != len(want) {
		t.Fatalf("ctrl+click gave %v, %v", kinds, err)
	}
	for at := range want {
		if kinds[at] != want[at] {
			t.Fatalf("ctrl+click gave %v", kinds)
		}
	}
}

func TestEveryIntentAnswers(t *testing.T) {
	model := open(t, Heuristic)
	defer model.Close()
	if chunk, err := model.Chord([]string{"Control", "l"}); err != nil || len(chunk.Events) != 4 || chunk.Events[0].Key != "Control" {
		t.Errorf("chord gave %+v, %v", chunk, err)
	}
	if chunk, err := model.Type("ok", false, false, Pace{IdleMs: 0, NewStep: true}); err != nil || chunk.Events[0].WaitMs <= 0 {
		t.Errorf("a paced key after a chord gave %+v, %v", chunk, err)
	}
	if chunk, err := model.RestSince(60000, 5000, 10); err != nil || chunk.Then != "done" {
		t.Errorf("rest since gave %+v, %v", chunk, err)
	}
	if chunk, err := model.FindPointer(); err != nil || chunk.Then != "glance" {
		t.Errorf("find pointer gave %+v, %v", chunk, err)
	}
	if err := model.ObservePointer(640, 400); err != nil {
		t.Error(err)
	}
	if chunk, err := model.Next(); err != nil || chunk.Then != "done" {
		t.Errorf("a seen pointer gave %+v, %v", chunk, err)
	}
	if chunk, err := model.Type("hello", false, false); err != nil || chunk.Then != "done" || len(chunk.Events) < 10 {
		t.Errorf("type gave %+v, %v", chunk, err)
	}
	if chunk, err := model.Wheel(-5, &button); err != nil || chunk.Then != "done" {
		t.Errorf("wheel gave %+v, %v", chunk, err)
	}
	if chunk, err := model.HoldKey("space", 1000); err != nil || len(chunk.Events) != 2 {
		t.Errorf("hold key gave %+v, %v", chunk, err)
	}
	if chunk, err := model.Rest(5000); err != nil || chunk.Then != "done" {
		t.Errorf("rest gave %+v, %v", chunk, err)
	}
	if chunk, err := model.ReadWords(400, 300, 1100, 140, 4, 40); err != nil || chunk.Then != "done" {
		t.Errorf("read words gave %+v, %v", chunk, err)
	}
	if _, err := model.Hold(button, 1000); err != nil {
		t.Error(err)
	}
	if chunk, err := model.Held(5000); err != nil || chunk.Then != "done" {
		t.Errorf("held gave %+v, %v", chunk, err)
	}
	if _, err := model.Move(button); err != nil {
		t.Error(err)
	}
	if _, err := model.Drag(button, 1500, 300, 200, 120); err != nil {
		t.Error(err)
	}
	if err := model.ObserveTarget(Target{X: 1200, Y: 700, Width: 60, Height: 44}); err != nil {
		t.Error(err)
	}
	if err := model.ObserveOnTarget(true); err != nil {
		t.Error(err)
	}
	if err := model.ObserveTargetGone(); err != nil {
		t.Error(err)
	}
	if chunk, err := model.Next(); err != nil || chunk.Then != "lost" {
		t.Errorf("a gone target gave %+v, %v", chunk, err)
	}
	if err := model.TakenOver(0); err != nil {
		t.Error(err)
	}
	if _, err := model.Next(); err == nil {
		t.Error("next after the intent ended should fail")
	}
}
