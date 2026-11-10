"""plan a mixed drill around what the recordings lack. it counts the rows each behavior has in the
raw sessions, the only ones pointer training uses, and asks for trials of the drill that makes
the scarcest ones. it prints the mix for `capture.session --mix` and a table on stderr.
"""

import argparse
import json
import sys
from pathlib import Path

from training.dataset import examples
from training.segments import segments

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
# behavior: (the drill that records it, rows wanted, rows a trial gives). the wanted rows are a rough
# amount below which a network of this size is starved, so they are a judgment, not a measurement
NEEDS = {
    "holds": ("drill-hold", 60, 1.0),
    "fidgets": ("drill-wait", 100, 1.0),
    "reading": ("drill-read", 60, 1.0),
    "read_paths": ("drill-read", 60, 1.0),
    "spatial": ("drill-edit", 60, 1.0),
    "bursts": ("drill-scroll", 150, 1.0),
    "doubles": ("drill-double", 150, 1.0),
    "drags": ("drill-drag", 200, 1.0),
    "mistakes": ("drill-type", 200, 0.5),
    "runs": ("drill-type", 150, 1.0),
    "clicks": ("drill-click", 1000, 1.0),
    "reaches": ("drill-click", 1000, 1.0),
    "pauses": ("drill-form", 1500, 2.0),
    "modifier_clicks": ("drill-modclick", 60, 1.0),
}
MAX_MIX_TRIALS = 120


def raw_sessions(data_dir: Path) -> list[Path]:
    sessions = sorted(path.parent for path in data_dir.glob("*/session.json"))
    return [path for path in sessions if json.loads((path / "session.json").read_text()).get("raw")]


def count_rows(sessions: list[Path]) -> dict[str, int]:
    counts = dict.fromkeys(NEEDS, 0)
    for session in sessions:
        found = segments(session) | examples(session)
        for behavior in NEEDS:
            counts[behavior] += len(found.get(behavior, []))
    return counts


def plan_mix(counts: dict[str, int]) -> dict[str, int]:
    """return trials per drill for one session. each trial goes to the behavior furthest short of
    what it wants, as a share, so the scarcest fill first and a big target cannot crowd them out.
    """
    have = {behavior: float(counts.get(behavior, 0)) for behavior in NEEDS}
    mix: dict[str, int] = {}
    for _ in range(MAX_MIX_TRIALS):
        behavior = min(NEEDS, key=lambda name: have[name] / NEEDS[name][1])
        drill, target, _ = NEEDS[behavior]
        if have[behavior] >= target:
            break
        mix[drill] = mix.get(drill, 0) + 1
        for other, (other_drill, _, per_trial) in NEEDS.items():
            if other_drill == drill:
                have[other] += per_trial
    return mix


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR)
    counts = count_rows(raw_sessions(parser.parse_args().data_dir))
    for behavior, (drill, target, _) in NEEDS.items():
        print(f"{behavior:9} {counts[behavior]:6} of {target:5}  {drill}", file=sys.stderr)
    print(",".join(f"{drill}:{trials}" for drill, trials in plan_mix(counts).items()))


if __name__ == "__main__":
    main()
