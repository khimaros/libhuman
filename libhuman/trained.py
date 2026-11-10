"""load the model autoplay plays. all of the behavior lives in the rust core, which `human` loads, so
python, rust, and go share one implementation, and this only sets it up for the simulated desktop.
"""

import json
import random
from pathlib import Path

import human

MAX_SEED = 2**64 - 1
HEURISTIC = "heuristic"


def from_export(exported: dict, seed: int | None = None) -> human.Model:
    """load exported networks, or the hand tuned backend, for the simulated desktop. it has no
    pointer acceleration, so it borrows the recorded one, and counts go as far as they did there.
    """
    model = human.from_export(exported, seed if seed is not None else random.randrange(MAX_SEED))
    gain = exported.get("desktop", {}).get("pixels_per_count")
    model.configure(desktop_curve=1, **({"gain": gain} if gain else {}))
    return model


def load_model(path: Path, seed: int | None = None) -> human.Model:
    """load a trained model file, or the hand tuned backend from the path `heuristic`."""
    if str(path) == HEURISTIC:
        return from_export({"backend": HEURISTIC}, seed)
    exported = json.loads(path.read_text(encoding="utf-8"))
    if "models" not in exported:
        raise ValueError(f"{path} is not a trained model. use {HEURISTIC} for the hand tuned backend")
    return from_export(exported, seed)
