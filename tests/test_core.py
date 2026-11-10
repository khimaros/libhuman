"""end-to-end tests of the rust core and its go and python bindings, on a model with random weights.

`training/check_export.py` holds the core to torch on real models. `reference_step` here is a second,
independent reading of the same equations, so the core can be checked without torch.
"""

import json
import math
import os
import random
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

import human

ROOT = Path(__file__).resolve().parent.parent
PROBE = ROOT / "target" / "release" / "examples" / "probe"
SERVE = ROOT / "target" / "release" / "human-serve"
MISE = ["mise", "exec", "--"]
MIXTURES = 5
SHAPES = {
    "pointer": (5, 2, 12), "plan": (7, 4, 10, True), "clicks": (5, 4, 6), "doubles": (1, 3, 4), "drags": (3, 4, 4),
    "scroll": (3, 2, 4), "pauses": (8, 1, 4), "mistakes": (1, 3, 4), "fidgets": (3, 5, 4), "read_paths": (4, 2, 4),
    "chords": (4, 3, 6), "modifier_clicks": (2, 2, 4), "holds": (2, 1, 4),
    "keys": (34, 2, 6, False, True),
}  # fmt: skip
TOKENS = 72
EMBEDDING = 16
TOLERANCE = 1e-5
SEQUENCE_STEPS = 16
REACH = ["100", "200", "1400", "900", "80", "30"]
WEIGHT_SCALE = 0.4


def dot(row, values):
    return sum(a * b for a, b in zip(row, values, strict=True))


def sigmoid(value):
    return 1 / (1 + math.exp(-value))


def reference_step(weights, inputs, hidden):
    """advance a gru as torch documents it: reset, update, then the new state."""
    size = len(weights["gru.weight_hh_l0"]) // 3

    def parts(gate):
        rows = range(gate * size, (gate + 1) * size)
        first = [dot(weights["gru.weight_ih_l0"][r], inputs) + weights["gru.bias_ih_l0"][r] for r in rows]
        second = [dot(weights["gru.weight_hh_l0"][r], hidden) + weights["gru.bias_hh_l0"][r] for r in rows]
        return first, second

    reset = [sigmoid(a + b) for a, b in zip(*parts(0), strict=True)]
    update = [sigmoid(a + b) for a, b in zip(*parts(1), strict=True)]
    fresh = [math.tanh(a + r * b) for a, b, r in zip(*parts(2), reset, strict=True)]
    return [(1 - u) * n + u * h for u, n, h in zip(update, fresh, hidden, strict=True)]


def reference_means(weights, hidden, outputs):
    """return each component's weight and means, which is all the head does before squashing."""
    parts = [dot(row, hidden) + bias for row, bias in zip(weights["head.weight"], weights["head.bias"], strict=True)]
    width = 1 + 2 * outputs
    return [parts[start : start + 1 + outputs] for start in range(0, len(parts), width)]


def random_weights(rng, inputs, outputs, hidden, stopping=False, embedded=False):
    """return weights in the exported shape, small enough that gates do not all saturate."""

    def matrix(rows, columns):
        return [[rng.gauss(0, WEIGHT_SCALE) for _ in range(columns)] for _ in range(rows)]

    def vector(size):
        return [rng.gauss(0, WEIGHT_SCALE) for _ in range(size)]

    head = MIXTURES * (1 + 2 * outputs)
    weights = {
        "gru.weight_ih_l0": matrix(3 * hidden, inputs),
        "gru.weight_hh_l0": matrix(3 * hidden, hidden),
        "gru.bias_ih_l0": vector(3 * hidden),
        "gru.bias_hh_l0": vector(3 * hidden),
        "head.weight": matrix(head, hidden),
        "head.bias": vector(head),
    }
    if embedded:
        weights["embedding.weight"] = matrix(TOKENS, EMBEDDING)
    return weights | ({"stop.weight": matrix(1, hidden), "stop.bias": vector(1)} if stopping else {})


def float_bits(value):
    return struct.pack(">d", value).hex()


def run(command):
    return subprocess.run(command, cwd=ROOT, check=True, capture_output=True, text=True).stdout


def rust_reach(model, seed):
    return run([str(PROBE), "reach", str(model), str(seed), *REACH]).split()


def go_reach(model, seed, environment):
    command = [*MISE, "go", "run", "./cmd/reachbits", str(model), str(seed), *REACH]
    done = subprocess.run(command, cwd=ROOT / "go", check=True, capture_output=True, text=True, env=environment)
    return done.stdout.split()


def python_reach(model, seed):
    numbers = [float(value) for value in REACH]
    return [float_bits(value) for point in human.load(model, seed).reach(*numbers) for value in point]


class CoreTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        run([*MISE, "cargo", "build", "--release", "--workspace", "--lib", "--bins", "--examples"])
        cls.dir = tempfile.TemporaryDirectory()
        cls.model = Path(cls.dir.name) / "model.json"
        rng = random.Random(11)
        cls.exported = {"models": {name: random_weights(rng, *shape) for name, shape in SHAPES.items()}}
        cls.exported["mistakes"] = {"printed": 40, "by_backspace": 3, "by_word": 2, "by_arrows": 2}
        cls.model.write_text(json.dumps(cls.exported), encoding="utf-8")
        # go does not notice a changed static library, so a shared cache could link a stale core
        cls.environment = {**os.environ, "GOCACHE": str(Path(cls.dir.name) / "go-cache")}

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def assert_close(self, a, b):
        self.assertEqual(len(a), len(b))
        for left, right in zip(a, b, strict=True):
            self.assertAlmostEqual(left, right, delta=TOLERANCE)

    def compare_network(self, name, inputs):
        rng = random.Random(5)
        sequence = [[rng.gauss(0, 1) for _ in range(inputs)] for _ in range(SEQUENCE_STEPS)]
        path = Path(self.dir.name) / f"{name}-inputs.json"
        path.write_text(json.dumps(sequence), encoding="utf-8")
        rows = human.load(self.model).network(name, sequence)
        weights = self.exported["models"][name]
        hidden = [0.0] * (len(weights["gru.weight_hh_l0"]) // 3)
        for step, row in zip(sequence, rows, strict=True):
            hidden = reference_step(weights, step, hidden)
            self.assert_close(hidden, row["hidden"])
            for wanted, (weight, means, _) in zip(
                reference_means(weights, hidden, SHAPES[name][1]), row["mixture"], strict=True
            ):
                self.assert_close(wanted, [weight, *means])

    def test_every_network_matches_the_reference(self):
        for name, shape in SHAPES.items():
            with self.subTest(network=name):
                self.compare_network(name, shape[0])

    def test_the_stop_chance_matches_its_formula(self):
        path = Path(self.dir.name) / "stop-inputs.json"
        path.write_text(json.dumps([[0.1] * 7]), encoding="utf-8")
        row = json.loads(run([str(PROBE), "network", str(self.model), "plan", str(path)]))[0]
        weights = self.exported["models"]["plan"]
        logit = sum(a * b for a, b in zip(weights["stop.weight"][0], row["hidden"], strict=True))
        logit += weights["stop.bias"][0]
        self.assertAlmostEqual(row["stop"], 1 / (1 + math.exp(-logit)), delta=TOLERANCE)

    def test_the_same_seed_gives_identical_bits_from_rust_go_and_python(self):
        first = rust_reach(self.model, 7)
        self.assertGreater(len(first), 0)
        self.assertEqual(first, rust_reach(self.model, 7))
        self.assertEqual(first, go_reach(self.model, 7, self.environment))
        self.assertEqual(first, python_reach(self.model, 7))

    def test_go_without_cgo_gets_identical_bits_through_the_helper(self):
        environment = {**self.environment, "CGO_ENABLED": "0", "LIBHUMAN_TEST_SERVE": str(SERVE)}
        self.assertEqual(rust_reach(self.model, 7), go_reach(self.model, 7, environment))
        go_test = [*MISE, "go", "test", "./..."]
        environment["LIBHUMAN_TEST_MODEL"] = str(self.model)
        subprocess.run(go_test, cwd=ROOT / "go", check=True, capture_output=True, env=environment)

    def test_python_has_no_implementation_of_its_own(self):
        source = (ROOT / "libhuman" / "trained.py").read_text(encoding="utf-8")
        for sign in ("class Network", "softplus", "def sigmoid", ".step("):
            self.assertNotIn(sign, source)

    def test_typing_from_the_core_repeats_for_a_seed(self):
        text = "the quick brown fox"
        self.assertEqual(human.load(self.model, 3).typing(text), human.load(self.model, 3).typing(text))
        self.assertNotEqual(human.load(self.model, 3).typing(text), human.load(self.model, 4).typing(text))

    def test_an_unknown_method_is_an_error_and_not_a_crash(self):
        with self.assertRaises(ValueError):
            human.load(self.model).call("no_such_primitive")

    def test_a_different_seed_gives_a_different_reach(self):
        self.assertNotEqual(rust_reach(self.model, 7), rust_reach(self.model, 8))

    def test_a_reach_ends_exactly_on_its_target(self):
        for seed in range(1, 21):
            self.assertEqual(rust_reach(self.model, seed)[-2:], [float_bits(1400.0), float_bits(900.0)])

    def test_the_go_package_passes_its_own_tests(self):
        environment = {**self.environment, "LIBHUMAN_TEST_MODEL": str(self.model)}
        subprocess.run(
            [*MISE, "go", "test", "./..."], cwd=ROOT / "go", check=True, capture_output=True, env=environment
        )

    def test_a_model_without_the_plan_network_is_refused(self):
        broken = Path(self.dir.name) / "broken.json"
        broken.write_text(json.dumps({"models": {}}), encoding="utf-8")
        done = subprocess.run(
            [str(PROBE), "reach", str(broken), "1", *REACH], cwd=ROOT, capture_output=True, text=True, check=False
        )
        self.assertNotEqual(done.returncode, 0)


if __name__ == "__main__":
    unittest.main()
