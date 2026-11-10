"""check that the rust core computes the same numbers as torch, for every exported model.

this ties what runs in every language back to what was trained.
"""

import argparse
import json
from pathlib import Path

import torch

import human
from training.train import DEFAULT_OUTPUT, new_models

TOLERANCE = 1e-4
STEPS = 12


def agrees(model, core, name: str) -> float:
    """return the largest difference over a short random sequence."""
    inputs = torch.randn(1, STEPS, model.gru.input_size)
    with torch.no_grad():
        hidden = model.gru(inputs)[0][0]
        parts = model.head(hidden)
    worst = 0.0
    for step, row in enumerate(core.network(name, inputs[0].tolist())):
        worst = max(worst, max(abs(a - b) for a, b in zip(row["hidden"], hidden[step].tolist(), strict=True)))
        mixed = [value for weight, means, _ in row["mixture"] for value in (weight, *means)]
        wanted = [value for chunk in parts[step].reshape(5, -1).tolist() for value in chunk[: 1 + model.outputs]]
        worst = max(worst, max(abs(a - b) for a, b in zip(mixed, wanted, strict=True)))
    return worst


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    torch.manual_seed(7)
    exported = json.loads(args.checkpoint.with_suffix(".json").read_text(encoding="utf-8"))
    core = human.from_export({"models": exported["models"]})
    saved = torch.load(args.checkpoint)
    failed = False
    for name, model in new_models().items():
        model.load_state_dict(saved[name])
        worst = agrees(model, core, name)
        print(f"{name}: largest difference {worst:.2e}", flush=True)
        failed = failed or worst > TOLERANCE
    if failed:
        raise SystemExit("the core does not match torch")


if __name__ == "__main__":
    main()
