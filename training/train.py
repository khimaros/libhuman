"""train small recurrent models on recorded sessions, resuming from earlier training.

each model is a gru with a mixture density head, so it predicts a distribution of what a hand does
next and sampling gives a new movement every time. it steps one frame at a time, so a caller can
feed in where the pointer really is, and it is small enough to run in the rust core.
"""

import argparse
import json
import math
import random
from collections import Counter
from pathlib import Path

import torch
from torch import nn

from training.counts import clock_offset, curve_samples, gain_curve, moved
from training.dataset import TOKENS, examples, load
from training.segments import segments

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = ROOT / "data" / "trained.pt"
EXPORT_OUTPUT = ROOT / "data" / "trained.json"
SESSION_GLOBS = ("data/*/session.json", "data/demo/*/session.json")
HIDDEN = 48
MIXTURES = 5
KEY_EMBEDDING = 16
LEARNING_RATE = 1e-3
BATCH = 32
MIN_SIGMA = 1e-3
MIN_DISTANCE = 1e-3
SHARE_LIMIT = 6.0
LOG_TWO_PI = math.log(2 * math.pi)
MAX_SEQUENCES = 1500
MIN_UPDATES = 1500
# the pointer, plan, and keys were still improving on the held out session at 60 epochs. 150 bettered
# nearly every network's held out loss and brought the pointer's last step nearer the user's
DEFAULT_EPOCHS = 150
SOURCES = {
    "plan": "reaches", "clicks": "clicks", "doubles": "doubles", "drags": "drags",
    "scroll": "bursts", "pauses": "pauses", "mistakes": "mistakes", "reports": "reports",
    "spatial": "spatial", "holds": "holds", "fidgets": "fidgets", "reading": "reading",
    "read_paths": "read_paths", "chords": "chords", "modifier_clicks": "modifier_clicks",
}  # fmt: skip
# a behavior with fewer examples than this ships untrained, so the core keeps its heuristic. a dozen
# ctrl+clicks would only teach a network those dozen
LEAST_EXAMPLES = {"modifier_clicks": 40}
# the export keeps at most this many places the hand rested, which the core picks from at random
MAX_ENTRIES = 400


class Mixture(nn.Module):
    """a gru whose output is a mixture of independent gaussians over the next values."""

    def __init__(self, inputs: int, outputs: int, hidden: int = HIDDEN):
        super().__init__()
        self.outputs = outputs
        self.gru = nn.GRU(inputs, hidden, batch_first=True)
        self.head = nn.Linear(hidden, MIXTURES * (1 + 2 * outputs))

    def mixture(self, hidden: torch.Tensor) -> tuple:
        shape = (*hidden.shape[:2], MIXTURES, 1 + 2 * self.outputs)
        parts = self.head(hidden).reshape(shape)
        weights = torch.log_softmax(parts[..., 0], dim=-1)
        means = parts[..., 1 : 1 + self.outputs]
        sigmas = torch.nn.functional.softplus(parts[..., 1 + self.outputs :]) + MIN_SIGMA
        return weights, means, sigmas

    def forward(self, inputs: torch.Tensor) -> tuple:
        return self.mixture(self.gru(inputs)[0])

    def loss(self, inputs: torch.Tensor, targets: torch.Tensor, mask: torch.Tensor) -> torch.Tensor:
        return mixture_nll(*self(inputs), targets, mask)


class Stopping(Mixture):
    """a mixture that also says when a sequence ends, in the last column of its targets."""

    def __init__(self, inputs: int, outputs: int, hidden: int = HIDDEN):
        super().__init__(inputs, outputs, hidden)
        self.stop = nn.Linear(hidden, 1)

    def loss(self, inputs: torch.Tensor, targets: torch.Tensor, mask: torch.Tensor) -> torch.Tensor:
        hidden = self.gru(inputs)[0]
        logits = self.stop(hidden)[..., 0]
        stops = nn.functional.binary_cross_entropy_with_logits(logits, targets[..., -1], reduction="none")
        stop_loss = (stops * mask).sum() / mask.sum().clamp(min=1)
        return mixture_nll(*self.mixture(hidden), targets[..., :-1], mask) + stop_loss


class Censored(Mixture):
    """a mixture whose first target may be only a lower bound, marked in the last column: a wait
    still running when the record ended. such a row counts by how likely a wait at least that long
    is, so a hand that kept still teaches that waits run long.
    """

    def loss(self, inputs: torch.Tensor, targets: torch.Tensor, mask: torch.Tensor) -> torch.Tensor:
        weights, means, sigmas = self(inputs)
        values, censored = targets[..., :-1], targets[..., -1]
        ended = mixture_likelihood(weights, means, sigmas, values)
        beyond = torch.special.log_ndtr((means[..., 0] - values[..., :1]) / sigmas[..., 0])
        still = torch.logsumexp(weights + beyond, dim=-1)
        likelihood = torch.where(censored > 0.5, still, ended)
        return -(likelihood * mask).sum() / mask.sum().clamp(min=1)


def mixture_likelihood(weights, means, sigmas, targets) -> torch.Tensor:
    """return the log likelihood of targets at each position."""
    expanded = targets.unsqueeze(2)
    component = -0.5 * (((expanded - means) / sigmas) ** 2 + 2 * torch.log(sigmas) + LOG_TWO_PI)
    return torch.logsumexp(weights + component.sum(-1), dim=-1)


def mixture_nll(weights, means, sigmas, targets, mask) -> torch.Tensor:
    """return the mean negative log likelihood of targets, over positions the mask keeps."""
    likelihood = mixture_likelihood(weights, means, sigmas, targets)
    return -(likelihood * mask).sum() / mask.sum().clamp(min=1)


def stroke_features(left: torch.Tensor, steps: int, distance: torch.Tensor) -> torch.Tensor:
    """describe where a stroke stands: time left, distance left, and how long it is."""
    return torch.stack(
        (left / steps, torch.log1p(distance * 1000) / 8, torch.full_like(left, math.log(steps) / 6)), dim=-1
    )


def local_stroke(stroke: list, flip: bool) -> tuple:
    """express each step as a share of the speed that would arrive on time, along and across the
    line to the goal. a share of 1 lands exactly, so reaching the target is built in, and the model
    only has to learn how a hand departs from that. direction needs no learning either.
    """
    rows = torch.tensor(stroke, dtype=torch.float32)
    steps = len(rows)
    remaining = rows[:, 2:4]
    distance = remaining.norm(dim=1).clamp(min=MIN_DISTANCE)
    unit = remaining / distance.unsqueeze(1)
    left = steps - torch.arange(steps, dtype=torch.float32)
    need = distance / left
    along = (rows[:, 0] * unit[:, 0] + rows[:, 1] * unit[:, 1]) / need
    across = (rows[:, 1] * unit[:, 0] - rows[:, 0] * unit[:, 1]) / need
    shares = torch.stack((along, across * (-1 if flip else 1)), dim=1).clamp(-SHARE_LIMIT, SHARE_LIMIT)
    inputs = torch.zeros(steps, 5)
    inputs[1:, :2] = shares[:-1]
    inputs[:, 2:] = stroke_features(left, steps, distance)
    return inputs, shares


def stroke_batch(strokes: list, augment: bool) -> tuple:
    pairs = [local_stroke(stroke, augment and random.random() < 0.5) for stroke in strokes]
    size = max(len(inputs) for inputs, _ in pairs)
    batch = torch.zeros(len(pairs), size, 5)
    targets = torch.zeros(len(pairs), size, 2)
    mask = torch.zeros(len(pairs), size)
    for index, (inputs, shares) in enumerate(pairs):
        batch[index, : len(inputs)] = inputs
        targets[index, : len(inputs)] = shares
        mask[index, : len(inputs)] = 1.0
    return batch, targets, mask


class KeyModel(Mixture):
    """the mixture model, with embeddings for the key before and the key being typed."""

    def __init__(self):
        super().__init__(2 * KEY_EMBEDDING + 2, 2)
        self.embedding = nn.Embedding(TOKENS, KEY_EMBEDDING)

    def forward(self, inputs: torch.Tensor) -> tuple:
        keys = self.embedding(inputs[..., :2].long()).flatten(-2)
        return super().forward(torch.cat((keys, inputs[..., 2:]), dim=-1))


def key_batch(runs: list) -> tuple:
    size = max(len(run) for run in runs)
    batch = torch.zeros(len(runs), size, 4)
    targets = torch.zeros(len(runs), size, 2)
    mask = torch.zeros(len(runs), size)
    for index, run in enumerate(runs):
        rows = torch.tensor(run, dtype=torch.float32)
        steps = len(rows)
        batch[index, :steps, 1] = rows[:, 0]
        batch[index, 1:steps, 0] = rows[:-1, 0]
        batch[index, 1:steps, 2:] = rows[:-1, 1:]
        targets[index, :steps] = rows[:, 1:]
        mask[index, :steps] = 1.0
    return batch, targets, mask


# every behavior is one small network of the same kind, so the rust core needs a single runtime.
# sizes follow the data: a behavior with fifty examples cannot support a large network.
BEHAVIORS = {
    "plan": (Stopping, 7, 4, 32), "clicks": (Mixture, 5, 4, 16), "doubles": (Mixture, 1, 3, 6),
    "drags": (Mixture, 3, 4, 12), "scroll": (Mixture, 3, 2, 16), "pauses": (Mixture, 8, 1, 24),
    "mistakes": (Mixture, 1, 3, 8), "reports": (Mixture, 2, 1, 16),
    "spatial": (Mixture, 1, 3, 6), "holds": (Mixture, 2, 1, 8), "fidgets": (Censored, 3, 5, 8),
    "reading": (Mixture, 1, 1, 4), "read_paths": (Mixture, 4, 2, 16), "chords": (Mixture, 4, 3, 6),
    "modifier_clicks": (Mixture, 2, 2, 4),
}  # fmt: skip


def row_batch(items: list) -> tuple:
    """pad sequences of (inputs, targets). a single row is a sequence of one."""
    sequences = [item if isinstance(item, list) else [item] for item in items]
    size = max(len(sequence) for sequence in sequences)
    first_inputs, first_targets = sequences[0][0]
    batch = torch.zeros(len(sequences), size, len(first_inputs))
    targets = torch.zeros(len(sequences), size, len(first_targets))
    mask = torch.zeros(len(sequences), size)
    for index, sequence in enumerate(sequences):
        steps = len(sequence)
        batch[index, :steps] = torch.tensor([row[0] for row in sequence], dtype=torch.float32)
        targets[index, :steps] = torch.tensor([row[1] for row in sequence], dtype=torch.float32)
        mask[index, :steps] = 1.0
    return batch, targets, mask


def chunks(items: list, shuffle: bool) -> list:
    order = random.sample(items, len(items)) if shuffle else items
    return [order[start : start + BATCH] for start in range(0, len(order), BATCH)]


def epoch(model, optimizer, items: list, batcher) -> float:
    total = count = 0.0
    model.train(optimizer is not None)
    for chunk in chunks(items, optimizer is not None):
        inputs, targets, mask = batcher(chunk)
        with torch.set_grad_enabled(optimizer is not None):
            loss = model.loss(inputs, targets, mask)
        if optimizer is not None:
            optimizer.zero_grad()
            loss.backward()
            nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optimizer.step()
        total, count = total + loss.item() * mask.sum().item(), count + mask.sum().item()
    return total / max(count, 1)


def train_one(name: str, model, train_items: list, held: list, epochs: int, batcher, held_batcher) -> dict:
    """train and keep the weights that did best on sessions the model never saw."""
    optimizer = torch.optim.Adam(model.parameters(), lr=LEARNING_RATE)
    best, weights, history = math.inf, None, []
    for number in range(1, epochs + 1):
        trained = epoch(model, optimizer, train_items, batcher)
        unseen = epoch(model, None, held, held_batcher) if held else trained
        history.append([trained, unseen])
        if unseen < best:
            best, weights = unseen, {key: value.clone() for key, value in model.state_dict().items()}
        if number % max(epochs // 10, 1) == 0:
            print(f"{name} epoch {number}: train {trained:.3f} held out {unseen:.3f}", flush=True)
    model.load_state_dict(weights)
    return {"best_held_out": best, "history": history}


def new_models() -> dict:
    return {
        "pointer": Mixture(5, 2),
        "keys": KeyModel(),
        **{name: kind(inputs, outputs, hidden) for name, (kind, inputs, outputs, hidden) in BEHAVIORS.items()},
    }


def gather(paths: list[Path], held: str | None) -> tuple:
    names = ("strokes", "runs", "curve", "moved", "entries", *SOURCES.values())
    train_set = {name: [] for name in names} | {"kinds": Counter()}
    held_set = {name: [] for name in names} | {"kinds": Counter()}
    for path in paths:
        target = held_set if held and path.name == held else train_set
        for name, rows in (examples(path) | segments(path)).items():
            target[name] += rows
        events = load(path)
        target["curve"] += curve_samples(path, events)
        target["moved"].append(moved(path, events))
    return train_set, held_set


def desktop(train_set: dict, held_set: dict) -> dict:
    """return how the recorded desktop turned counts into pixels, by speed and over everything."""
    lengths = train_set["moved"] + held_set["moved"]
    pixels, counts = sum(length[0] for length in lengths), sum(length[1] for length in lengths)
    curve = gain_curve(train_set["curve"] + held_set["curve"])
    return {"gain_curve": curve, "pixels_per_count": pixels / counts if counts else 1.0}


def export(models: dict, kinds: Counter, path: Path, report: dict, desktop: dict, entries: list) -> None:
    """write the weights as plain numbers, the portable file the rust core will run. pointer motion is
    in counts, and the desktop curve says how the recorded desktop turned them into pixels. entries
    are where the hand rested as a step began, where a pointer the caller never placed starts.
    """

    def weights(model) -> dict:
        return {name: value.tolist() for name, value in model.state_dict().items()}

    shape = {"mixtures": MIXTURES, "key_embedding": KEY_EMBEDDING, "tokens": TOKENS}
    shape |= {"hidden": {name: model.gru.hidden_size for name, model in models.items()}}
    out = {"shape": shape, "models": {name: weights(model) for name, model in models.items()}}
    out |= {"mistakes": kinds, "report": report, "desktop": desktop}
    out["entries"] = random.sample(entries, min(len(entries), MAX_ENTRIES))
    path.write_text(json.dumps(out) + "\n", encoding="utf-8")


def train_all(models: dict, train_set: dict, held_set: dict, epochs: int, updates: int) -> dict:
    """train the pointer and keys on their own batches, and every other behavior on plain rows."""
    report = {
        "pointer": train_one(
            "pointer",
            models["pointer"],
            train_set["strokes"],
            held_set["strokes"],
            epochs,
            lambda c: stroke_batch(c, True),
            lambda c: stroke_batch(c, False),
        ),
        "keys": train_one("keys", models["keys"], train_set["runs"], held_set["runs"], epochs, key_batch, key_batch),
    }
    for name, source in SOURCES.items():
        rows = random.sample(train_set[source], min(len(train_set[source]), MAX_SEQUENCES))
        unseen = held_set[source][:MAX_SEQUENCES]
        if not rows:
            # a behavior only the held out session has would otherwise ship untrained
            rows, unseen = unseen, []
        if len(rows) + len(unseen) < LEAST_EXAMPLES.get(name, 1):
            rows, unseen = [], []
        print(f"{name}: {len(rows)} train, {len(unseen)} held out", flush=True)
        passes = epochs_for(rows, epochs, updates)
        report[name] = train_one(name, models[name], rows, unseen, passes, row_batch, row_batch)
    return report


def epochs_for(rows: list, epochs: int, updates: int) -> int:
    """give scarce behaviors more passes, or a few dozen examples would get only a few dozen updates."""
    return max(epochs, math.ceil(updates / max(math.ceil(len(rows) / BATCH), 1)))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sessions", nargs="*", type=Path, help="session directories, all recorded if unset")
    parser.add_argument("--held-out", help="session directory name to test on, the newest if unset")
    parser.add_argument("--epochs", type=int, default=DEFAULT_EPOCHS)
    parser.add_argument("--min-updates", type=int, default=MIN_UPDATES, help="fewest updates for any behavior")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--resume", action="store_true", help="continue from the output file")
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()
    random.seed(args.seed)
    torch.manual_seed(args.seed)
    paths = args.sessions or [path.parent for pattern in SESSION_GLOBS for path in ROOT.glob(pattern)]
    paths = sorted((path for path in paths if (path / "ui.jsonl").exists()), key=lambda path: path.name)
    raw = [path for path in paths if clock_offset(path) is not None]
    if not raw:
        raise SystemExit("no session has raw input, and pointer motion trains only on mouse counts")
    held = args.held_out or raw[-1].name
    train_set, held_set = gather(raw, held)
    print(f"{len(raw)} raw sessions, {len(paths) - len(raw)} without raw input left out, held out {held}", flush=True)
    print(f"strokes {len(train_set['strokes'])} train, {len(held_set['strokes'])} held out", flush=True)
    print(f"key runs {len(train_set['runs'])} train, {len(held_set['runs'])} held out", flush=True)
    models = new_models()
    if args.resume and args.output.exists():
        saved = torch.load(args.output)
        for name in saved.keys() & models.keys():
            models[name].load_state_dict(saved[name])
        print(f"resumed {len(saved.keys() & models.keys())} models from earlier training", flush=True)
    report = train_all(models, train_set, held_set, args.epochs, args.min_updates)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    torch.save({name: model.state_dict() for name, model in models.items()}, args.output)
    found = desktop(train_set, held_set)
    entries = train_set["entries"] + held_set["entries"]
    export(models, train_set["kinds"] + held_set["kinds"], args.output.with_suffix(".json"), report, found, entries)
    count = sum(p.numel() for model in models.values() for p in model.parameters())
    print(f"saved {count} parameters to {args.output}", flush=True)
    print(", ".join(f"{name} held out {result['best_held_out']:.3f}" for name, result in report.items()), flush=True)


if __name__ == "__main__":
    main()
