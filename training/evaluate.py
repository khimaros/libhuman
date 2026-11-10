"""compare what trained models generate with a session they never saw.

likelihood says little about whether motion looks right, so this measures the same shapes in real
and generated behavior, alongside the core's hand tuned backend where it has an equivalent.
"""

import argparse
import math
import statistics
from itertools import pairwise
from pathlib import Path

import torch

import human
from training.dataset import LOG_MS_SCALE, SCALE_PX, examples
from training.segments import LOG_COUNT_SCALE, LOG_PX_SCALE, NOTCH_SCALE, segments
from training.shapes import MIN_LONG_PX, hand_tuned, real_steps, shapes
from training.train import (
    DEFAULT_OUTPUT,
    MIN_DISTANCE,
    SHARE_LIMIT,
    SOURCES,
    Mixture,
    new_models,
    row_batch,
    stroke_features,
)

DEFAULT_SAMPLES = 400
DEFAULT_ROWS = 1500
MAX_PLAN_STROKES = 30
HEURISTIC = "heuristic"
HAND_TUNED_SEED = 7

# what each output means, for printing. a name ending in ms is a scaled log of milliseconds
LABELS = {
    "clicks": ("offset_x", "offset_y", "hold_ms", "leave_ms"),
    "doubles": ("first_hold_ms", "up_ms", "second_hold_ms"),
    "drags": ("before_move_ms", "moving_ms", "before_release_ms", "overshoot"),
    "scroll": ("gap_ms", "notches"),
    "pauses": ("pause_ms",),
    "mistakes": ("notice_ms", "erased", "after_ms"),
    "reports": ("report_gap_ms",),
    "spatial": ("notice_ms", "erased", "after_ms"),
    "holds": ("held_ms",),
    "chords": ("lead_ms", "hold_ms", "lag_ms"),
    "modifier_clicks": ("lead_ms", "lag_ms"),
}


def sample_mixture(weights, means, sigmas) -> torch.Tensor:
    choice = torch.multinomial(weights.exp(), 1).item()
    return means[choice] + sigmas[choice] * torch.randn_like(sigmas[choice])


def next_output(model: Mixture, row: torch.Tensor, state) -> tuple:
    """step a model once, returning its sampled output, new state, and its hidden features."""
    hidden, state = model.gru(row.reshape(1, 1, -1), state)
    weights, means, sigmas = model.mixture(hidden)
    return sample_mixture(weights[0, 0], means[0, 0], sigmas[0, 0]), state, hidden


@torch.no_grad()
def generate_stroke(model: Mixture, real: list[list[float]]) -> tuple[list[list[float]], float]:
    """run the model one step at a time toward a real stroke's goal, seeing only what is left."""
    steps = len(real)
    left = torch.tensor(real[0][2:4], dtype=torch.float32)
    state, last, out = None, torch.zeros(2), []
    for step in range(steps):
        distance = left.norm().clamp(min=MIN_DISTANCE)
        unit = left / distance
        remaining = torch.tensor(float(steps - step))
        row = torch.cat((last, stroke_features(remaining, steps, distance)))
        sampled, state, _ = next_output(model, row, state)
        last = sampled.clamp(-SHARE_LIMIT, SHARE_LIMIT)
        need = distance / remaining
        move = torch.stack((unit[0] * last[0] - unit[1] * last[1], unit[1] * last[0] + unit[0] * last[1])) * need
        if step == steps - 1:
            move = left
        left = left - move
        out.append([move[0].item() * SCALE_PX, move[1].item() * SCALE_PX])
    return out, left.norm().item() * SCALE_PX


@torch.no_grad()
def generate_keys(model, run: list) -> list[tuple]:
    state, gap, hold, previous, out = None, 0.0, 0.0, 0, []
    for token, *_ in run:
        keys = model.embedding(torch.tensor([previous, int(token)])).flatten()
        sampled, state, _ = next_output(model, torch.cat((keys, torch.tensor([gap, hold]))), state)
        gap, hold = sampled[0].item(), sampled[1].item()
        out.append((int(token), gap, hold))
        previous = int(token)
    return out


def key_shapes(runs: list) -> dict:
    gaps = [row for run in runs for row in run[1:]]

    def ms(value: float) -> float:
        return math.expm1(value * LOG_MS_SCALE)

    after = {}
    for run in runs:
        for a, b in pairwise(run):
            after.setdefault("space" if a[0] == 0 else "other", []).append(ms(b[1]))
    values = sorted(ms(row[1]) for row in gaps)
    return {
        "keys": len(gaps),
        "gap_p10": values[len(values) // 10],
        "gap_p50": values[len(values) // 2],
        "gap_p90": values[len(values) * 9 // 10],
        "hold_p50": statistics.median(ms(row[2]) for row in gaps),
        "space_ratio": statistics.median(after["space"]) / statistics.median(after["other"])
        if after.get("space")
        else None,
    }


@torch.no_grad()
def free_reach(model, first: list[float]) -> dict:
    """run the plan with nothing from the real reach but where it started and what it aimed at.

    the model chooses each stroke's time, landing, and pause, and decides when it is done. a last
    stroke ends on the target by definition, so what matters is how far away it decided to stop.
    """
    left = math.expm1(first[0] * LOG_PX_SCALE)
    start, across, state, previous, strokes, total = left, 0.0, None, [0.0] * 4, 0, 0.0
    final, stopped = 0.0, False
    for strokes in range(1, MAX_PLAN_STROKES + 1):
        final = math.hypot(left, across)
        row = torch.tensor([math.log1p(final) / LOG_PX_SCALE, first[1], first[2], *previous])
        sampled, state, hidden = next_output(model, row, state)
        previous = sampled.tolist()
        left, across = left - previous[1] * final, across - previous[2] * final
        total += log_to_ms(previous[0]) + log_to_ms(previous[3])
        stopped = torch.bernoulli(torch.sigmoid(model.stop(hidden)[0, 0, 0])).item() > 0
        if stopped:
            break
    return {"strokes": strokes, "ms": total, "final": final, "start": start, "stopped": stopped}


def log_to_ms(value: float) -> float:
    return max(math.expm1(value * LOG_MS_SCALE), 0.0)


def real_reach(rows: list) -> dict:
    total = sum(log_to_ms(target[0]) + log_to_ms(target[3]) for _, target in rows)
    final = math.expm1(rows[-1][0][0] * LOG_PX_SCALE)
    return {
        "strokes": len(rows),
        "ms": total,
        "final": final,
        "start": math.expm1(rows[0][0][0] * LOG_PX_SCALE),
        "stopped": True,
    }


def reach_shapes(reaches: list[dict]) -> dict:
    far = [reach for reach in reaches if reach["start"] >= MIN_LONG_PX]
    finals = sorted(reach["final"] for reach in reaches)
    return {
        "reaches": len(reaches),
        "strokes_p50": statistics.median(reach["strokes"] for reach in reaches),
        "strokes_p90": sorted(reach["strokes"] for reach in reaches)[len(reaches) * 9 // 10],
        "far_ms_p50": statistics.median(reach["ms"] for reach in far) if far else 0.0,
        "last_stroke_p50": finals[len(finals) // 2],
        "last_stroke_p90": finals[len(finals) * 9 // 10],
        "stopped": sum(reach["stopped"] for reach in reaches) / len(reaches),
    }


def spread(values: list[float]) -> str:
    ordered = sorted(values)
    return (
        f"{ordered[len(ordered) // 10]:.2f} / {ordered[len(ordered) // 2]:.2f} / {ordered[len(ordered) * 9 // 10]:.2f}"
    )


def readable(name: str, label: str, value: float) -> float:
    if label in ("report_gap_ms", "erased"):
        return max(math.expm1(value * LOG_COUNT_SCALE), 0.0)
    if label == "notches":
        return value * NOTCH_SCALE
    return log_to_ms(value) if label.endswith("_ms") else value


@torch.no_grad()
def compare_rows(name: str, model: Mixture, rows: list) -> None:
    """sample every output given the real inputs, and print p10 / p50 / p90 beside the real values."""
    inputs, targets, mask = row_batch(rows)
    weights, means, sigmas = model(inputs)
    kept = mask.bool()
    picks = torch.distributions.Categorical(logits=weights[kept]).sample()
    index = torch.arange(len(picks))
    made = means[kept][index, picks] + sigmas[kept][index, picks] * torch.randn_like(means[kept][index, picks])
    print(f"{name}, {int(mask.sum())} examples (p10 / p50 / p90)")
    for column, label in enumerate(LABELS[name]):
        real = [readable(name, label, value) for value in targets[kept][:, column].tolist()]
        fake = [readable(name, label, value) for value in made[:, column].tolist()]
        print(f"  {label:<18} real {spread(real):<26} trained {spread(fake)}")


def show(name: str, rows: dict) -> None:
    print(name)
    for label, measures in rows.items():
        text = "  ".join(
            f"{key}={value:.3f}" if isinstance(value, float) else f"{key}={value}" for key, value in measures.items()
        )
        print(f"  {label:<11}{text}")


def compare_pointer(models: dict, found: dict, samples: int) -> None:
    long_ones = [s for s in found["strokes"] if math.hypot(s[0][2], s[0][3]) * SCALE_PX >= MIN_LONG_PX][:samples]
    made = [generate_stroke(models["pointer"], stroke) for stroke in long_ones]
    tuned = human.load(HEURISTIC, HAND_TUNED_SEED)
    show(
        "pointer, same goals as the real strokes",
        {
            "real": shapes([real_steps(stroke) for stroke in long_ones]),
            "trained": shapes([stroke for stroke, _ in made]),
            "hand tuned": shapes([hand_tuned(tuned, stroke) for stroke in long_ones]),
        },
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=Path, help="a session left out of training")
    parser.add_argument("--checkpoint", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--samples", type=int, default=DEFAULT_SAMPLES)
    args = parser.parse_args()
    torch.manual_seed(7)
    saved = torch.load(args.checkpoint)
    # a checkpoint from before a behavior existed has no network for it to compare
    models = {name: model for name, model in new_models().items() if name in saved}
    for name, model in models.items():
        model.load_state_dict(saved[name])
        model.eval()
    found = examples(args.session) | segments(args.session)
    compare_pointer(models, found, args.samples)
    show("keys, same text as the real runs", {
        "real": key_shapes(found["runs"]),
        "trained": key_shapes([generate_keys(models["keys"], run) for run in found["runs"]]),
    })  # fmt: skip
    show("reaches, trained plan running free from the same start and target", {
        "real": reach_shapes([real_reach(rows) for rows in found["reaches"]]),
        "trained": reach_shapes([free_reach(models["plan"], rows[0][0]) for rows in found["reaches"]]),
    })  # fmt: skip
    for name in [name for name in LABELS if name in models]:
        rows = found[SOURCES[name]][:DEFAULT_ROWS]
        if rows:
            compare_rows(name, models[name], rows)


if __name__ == "__main__":
    main()
