"""
ML training test job: data-parallel gradient descent on a small neural
network, in pure Python so the VMs need no extra packages.

    python3 -B -m scripts.train WORKERS EPOCHS

The work per epoch is fixed and split across the workers, so the job
behaves like real training: more cores means each epoch finishes sooner.
"""

import math
import multiprocessing
import random
import sys
import time

FEATURES = 16
HIDDEN = 12
SAMPLES = 4000
LEARNING_RATE = 0.5

_data = None


def make_data():
    """A fixed, learnable binary classification problem."""

    rng = random.Random(7)
    truth = [rng.uniform(-1, 1) for _ in range(FEATURES)]
    data = []

    for _ in range(SAMPLES):
        x = [rng.uniform(-1, 1) for _ in range(FEATURES)]
        score = sum(w * v for w, v in zip(truth, x)) + 0.5 * x[0] * x[1]
        data.append((x, 1.0 if score > 0 else 0.0))

    return data


def load_data():
    global _data
    _data = make_data()


def gradient(task):
    """Forward and backward pass over one worker's shard."""

    hidden, output, start, step = task
    hidden_grad = [[0.0] * (FEATURES + 1) for _ in range(HIDDEN)]
    output_grad = [0.0] * (HIDDEN + 1)
    loss = 0.0

    for x, label in _data[start::step]:
        inputs = x + [1.0]
        activations = [math.tanh(sum(w * v for w, v in zip(row, inputs))) for row in hidden] + [1.0]
        z = sum(w * a for w, a in zip(output, activations))
        prediction = 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))
        loss -= label * math.log(prediction + 1e-12) + (1 - label) * math.log(1 - prediction + 1e-12)
        error = prediction - label

        for j, a in enumerate(activations):
            output_grad[j] += error * a

        for j, row_grad in enumerate(hidden_grad):
            delta = error * output[j] * (1.0 - activations[j] ** 2)
            for i, v in enumerate(inputs):
                row_grad[i] += delta * v

    return loss, hidden_grad, output_grad


def main():
    workers, epochs = int(sys.argv[1]), int(sys.argv[2])
    rng = random.Random(1)
    hidden = [[rng.uniform(-0.5, 0.5) for _ in range(FEATURES + 1)] for _ in range(HIDDEN)]
    output = [rng.uniform(-0.5, 0.5) for _ in range(HIDDEN + 1)]
    started = time.time()
    first_loss = loss = None

    with multiprocessing.Pool(workers, initializer=load_data) as pool:
        for _ in range(epochs):
            parts = pool.map(gradient, [(hidden, output, k, workers) for k in range(workers)])
            loss = sum(part[0] for part in parts) / SAMPLES
            first_loss = loss if first_loss is None else first_loss
            scale = LEARNING_RATE / SAMPLES

            for _, hidden_grad, output_grad in parts:
                output = [w - scale * g for w, g in zip(output, output_grad)]
                hidden = [[w - scale * g for w, g in zip(row, grads)] for row, grads in zip(hidden, hidden_grad)]

    print(f"trained {epochs} epochs on {workers} worker(s) in {time.time() - started:.1f}s, "
          f"loss {first_loss:.3f} -> {loss:.3f}")


if __name__ == "__main__":
    main()
