package libhuman

import (
	"os"
	"testing"
)

// open uses the helper when the tests name one, so both ways of reaching the core run the same tests.
func open(t *testing.T, path string) *Model {
	t.Helper()
	var model *Model
	var err error
	if helper := os.Getenv("LIBHUMAN_TEST_SERVE"); helper != "" {
		model, err = Start(helper, path, 7)
	} else {
		model, err = Load(path, 7)
	}
	if err != nil {
		t.Fatal(err)
	}
	return model
}

// the model comes from the end-to-end tests, which write one with random weights.
func TestReachEndsOnTarget(t *testing.T) {
	path := os.Getenv("LIBHUMAN_TEST_MODEL")
	if path == "" {
		t.Skip("LIBHUMAN_TEST_MODEL is not set")
	}
	model := open(t, path)
	defer model.Close()
	points, err := model.Reach(100, 200, 900, 640, 80, 30)
	if err != nil {
		t.Fatal(err)
	}
	if len(points) == 0 {
		t.Fatal("reach returned no points")
	}
	last := points[len(points)-1]
	if last.X != 900 || last.Y != 640 {
		t.Fatalf("ended at (%v, %v)", last.X, last.Y)
	}
}

func TestEveryPrimitiveAnswers(t *testing.T) {
	path := os.Getenv("LIBHUMAN_TEST_MODEL")
	if path == "" {
		t.Skip("LIBHUMAN_TEST_MODEL is not set")
	}
	model := open(t, path)
	defer model.Close()
	if _, err := model.Stroke(0, 0, 300, 100, 200); err != nil {
		t.Error(err)
	}
	if _, _, err := model.PressOffset(80, 30); err != nil {
		t.Error(err)
	}
	if _, _, err := model.ClickTimes(80, 30, 0); err != nil {
		t.Error(err)
	}
	if _, err := model.DoubleGap(80); err != nil {
		t.Error(err)
	}
	if first, up, second, err := model.DoubleTimes(80); err != nil || up < 25 || first+up >= 500 || second <= 0 {
		t.Errorf("double times gave %v %v %v, %v", first, up, second, err)
	}
	if _, err := model.DragTimes(400, 80, 30); err != nil {
		t.Error(err)
	}
	if _, err := model.HoldTime(6000, true); err != nil {
		t.Error(err)
	}
	if ms, err := model.CueReaction(false); err != nil || ms <= 0 {
		t.Error(ms, err)
	}
	if _, err := model.Pause("mouse", "key", 3, true); err != nil {
		t.Error(err)
	}
	if waits, err := model.Scroll(12); err != nil || len(waits) != 12 {
		t.Errorf("scroll gave %v, %v", waits, err)
	}
	if events, err := model.Typing("hello there", false); err != nil || len(events) < 22 {
		t.Errorf("typing gave %d events, %v", len(events), err)
	}
}

func TestTheHeuristicBackendNeedsNoFile(t *testing.T) {
	model := open(t, Heuristic)
	defer model.Close()
	if err := model.Configure(map[string]float64{"gain": 0.5, "correction": 0}); err != nil {
		t.Fatal(err)
	}
	if err := model.SetPosition(100, 100); err != nil {
		t.Fatal(err)
	}
	reports, err := model.MoveTo(700, 500, 40, 20, false)
	if err != nil {
		t.Fatal(err)
	}
	x, y := 0, 0
	for _, report := range reports {
		x, y = x+report.DX, y+report.DY
	}
	if x != 1200 || y != 800 {
		t.Fatalf("moved (%v, %v) counts", x, y)
	}
	if fix, err := model.Correct(690, 505, 700, 500, 40, 20); err != nil || len(fix) == 0 {
		t.Errorf("correct gave %v, %v", fix, err)
	}
	if steps, err := model.ScrollSteps(-9); err != nil || len(steps) < 9 {
		t.Errorf("scroll gave %v, %v", steps, err)
	}
	if nudge, err := model.Fidget(); err != nil || len(nudge) == 0 {
		t.Errorf("fidget gave %v, %v", nudge, err)
	}
	if _, _, err := model.ClickDrift(); err != nil {
		t.Error(err)
	}
	if _, err := model.Settle(); err != nil {
		t.Error(err)
	}
	if ms, err := model.ReadTime(120); err != nil || ms <= 0 {
		t.Errorf("read time gave %v, %v", ms, err)
	}
	if path, err := model.ReadPath(420, 310, 400, 300, 1100, 140, 4, 3000); err != nil || len(path) != 1 {
		t.Errorf("read path gave %v, %v", path, err)
	}
	if _, err := model.Read(400, 300, 1100, 140, 4, 3000); err != nil {
		t.Error(err)
	}
	if err := model.SetPositionKeepingRest(710, 500); err != nil {
		t.Error(err)
	}
	if err := model.NoteDesk(40, -20); err != nil {
		t.Error(err)
	}
}

// a host that turns each count into half a pixel, against a configured gain of one: a sighting
// teaches the curve, a plan cut short teaches only what went out, and reports say where they go.
func TestTheHostCurveLearnsFromSightings(t *testing.T) {
	model := open(t, Heuristic)
	defer model.Close()
	if err := model.Configure(map[string]float64{"gain": 1, "correction": 0, "desk_width": 0}); err != nil {
		t.Fatal(err)
	}
	if err := model.SetPosition(0, 500); err != nil {
		t.Fatal(err)
	}
	reports, err := model.MoveTo(1000, 500, 40, 20, false)
	if err != nil || len(reports) < 2 {
		t.Fatalf("move gave %v, %v", reports, err)
	}
	half, counts := len(reports)/2, 0
	for _, report := range reports[:half] {
		counts += report.DX
	}
	if err := model.Played(half); err != nil {
		t.Fatal(err)
	}
	if err := model.See(float64(counts)/2, 500); err != nil {
		t.Fatal(err)
	}
	curve, err := model.GainCurve()
	if err != nil || len(curve) == 0 {
		t.Fatalf("curve gave %v, %v", curve, err)
	}
	for _, point := range curve {
		if point[1] < 0.48 || point[1] > 0.52 {
			t.Fatalf("learned %v, not half a pixel per count", curve)
		}
	}
	direct, err := model.MoveDirect(float64(counts)/2+100, 500, 6, 10)
	if err != nil {
		t.Fatal(err)
	}
	moved := 0.0
	for _, report := range direct {
		moved += report.PX
	}
	if moved < 99 || moved > 101 {
		t.Fatalf("direct move expects %v pixels", moved)
	}
}

// a letter pressed and released comes back as at least those two reports, unchanged at the end.
func TestKeyReportsAreStreamedOneAtATime(t *testing.T) {
	model := open(t, Heuristic)
	defer model.Close()
	press := []byte{0, 0, 0x04, 0, 0, 0, 0, 0}
	release := make([]byte, 8)
	for _, report := range [][]byte{press, release} {
		steps, err := model.KeyReport(report, 0, false)
		if err != nil || len(steps) == 0 {
			t.Fatalf("key report gave %v, %v", steps, err)
		}
		if last := steps[len(steps)-1].Report; string(last) != string(report) {
			t.Fatalf("ended with %v, not %v", last, report)
		}
	}
	steps, err := model.KeyReport(press, 5, true)
	if err != nil || len(steps) != 1 || steps[0].WaitMs != 0 {
		t.Fatalf("live input gave %v, %v", steps, err)
	}
}

func TestLoadReportsAMissingFile(t *testing.T) {
	if _, err := Load("/no/such/model.json", 1); err == nil {
		t.Fatal("expected an error")
	}
}

func TestStartReportsAMissingModel(t *testing.T) {
	helper := os.Getenv("LIBHUMAN_TEST_SERVE")
	if helper == "" {
		t.Skip("LIBHUMAN_TEST_SERVE is not set")
	}
	if _, err := Start(helper, "/no/such/model.json", 1); err == nil {
		t.Fatal("expected an error")
	}
}
