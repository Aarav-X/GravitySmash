"""LoRA fine-tune of a 4-bit MLX model on streaming-intent data, with the loss only on action tokens.

Usage: python train.py MODEL OUT_DIR [--epochs 2] [--batch 8] [--lr 2e-4] [--rank 16] [--layers -1] [--duty 1]
OUT_DIR gets adapters.safetensors and adapter_config.json, loadable with mlx_lm.load(MODEL, adapter_path=OUT_DIR).

Sharing the Mac: --duty is the share of wall time the GPU may train (0.5 = rest as long as each step took).
While it runs, write a number to the file `throttle` next to this script to change the duty without
restarting; 0 pauses until the number is raised. Run under `nice -n 19` so the rest of the Mac comes first.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import time
from pathlib import Path

import mlx.core as mx
import mlx.nn as nn
import mlx.optimizers as optim
from mlx.utils import tree_flatten
from mlx_lm import load
from mlx_lm.tuner.utils import linear_to_lora_layers

from encoding import encode_example
from gen_data import from_json

HERE = Path(__file__).parent


def batches(rows, size, rng=None):
    order = list(range(len(rows)))
    if rng:
        rng.shuffle(order)
    # Group similar lengths to waste less padding, then shuffle the groups.
    chunks = [order[i:i + size * 16] for i in range(0, len(order), size * 16)]
    out = []
    for chunk in chunks:
        chunk.sort(key=lambda i: len(rows[i][0]))
        out += [chunk[i:i + size] for i in range(0, len(chunk), size)]
    if rng:
        rng.shuffle(out)
    for idx in out:
        width = max(len(rows[i][0]) for i in idx)
        ids = [rows[i][0] + [0] * (width - len(rows[i][0])) for i in idx]
        mask = [rows[i][1] + [0] * (width - len(rows[i][1])) for i in idx]
        yield mx.array(ids), mx.array(mask)


THROTTLE = HERE / "throttle"


def duty_now(default: float) -> float:
    if not THROTTLE.exists():
        return default
    text = THROTTLE.read_text().strip()
    try:
        value = float(text)
    except ValueError:
        raise SystemExit(f"{THROTTLE} must hold a number between 0 and 1, got {text!r}")
    if not 0 <= value <= 1:
        raise SystemExit(f"{THROTTLE} must hold a number between 0 and 1, got {value}")
    return value


def rest(worked: float, default_duty: float) -> None:
    """Sleep so training uses at most `duty` of wall time; duty 0 waits until the throttle file is raised."""
    duty = duty_now(default_duty)
    while duty == 0:
        time.sleep(2)
        duty = duty_now(default_duty)
    if duty < 1:
        time.sleep(worked * (1 / duty - 1))


def loss_fn(model, ids, mask):
    logits = model(ids[:, :-1])
    targets, m = ids[:, 1:], mask[:, 1:].astype(mx.float32)
    ce = nn.losses.cross_entropy(logits, targets) * m
    return ce.astype(mx.float32).sum() / m.sum()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("model")
    ap.add_argument("out")
    ap.add_argument("--epochs", type=float, default=2)
    ap.add_argument("--batch", type=int, default=8)
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--rank", type=int, default=16)
    ap.add_argument("--layers", type=int, default=-1, help="how many last blocks get LoRA; -1 = all")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--duty", type=float, default=1.0, help="share of time spent training; the file `throttle` overrides")
    ap.add_argument("--memory-gb", type=float, default=8.0, help="MLX memory limit")
    args = ap.parse_args()
    mx.set_memory_limit(int(args.memory_gb * 2**30))
    mx.set_cache_limit(2**30)

    mx.random.seed(args.seed)
    model, tok = load(args.model)
    model.freeze()
    n_layers = len(model.layers) if args.layers < 0 else args.layers
    lora = {"rank": args.rank, "scale": 20.0, "dropout": 0.0}
    linear_to_lora_layers(model, n_layers, lora)
    trainable = sum(v.size for _, v in tree_flatten(model.trainable_parameters()))
    print(f"{args.model}: LoRA on {n_layers} blocks, {trainable / 1e6:.1f}M trainable parameters")

    def rows(name):
        return [encode_example(tok, from_json(l)) for l in (HERE / "data" / f"{name}.jsonl").read_text().splitlines()]

    train, valid = rows("train"), rows("valid")
    steps_per_epoch = math.ceil(len(train) / args.batch)
    total = int(steps_per_epoch * args.epochs)
    warmup = min(50, total // 10)
    schedule = optim.join_schedules([optim.linear_schedule(1e-7, args.lr, warmup),
                                     optim.cosine_decay(args.lr, total - warmup, args.lr * 0.05)], [warmup])
    opt = optim.AdamW(learning_rate=schedule, weight_decay=0.0)
    step_fn = nn.value_and_grad(model, loss_fn)

    def validate():
        model.eval()
        losses = []
        for i, m in batches(valid, args.batch):
            started = time.perf_counter()
            losses.append(loss_fn(model, i, m).item())
            rest(time.perf_counter() - started, args.duty)
        model.train()
        return sum(losses) / len(losses)

    rng = random.Random(args.seed)
    model.train()
    step, t0, toks, running = 0, time.perf_counter(), 0, []
    print(f"{len(train)} examples, {total} steps; valid loss before training {validate():.3f}", flush=True)
    while step < total:
        for ids, mask in batches(train, args.batch, rng):
            started = time.perf_counter()
            loss, grads = step_fn(model, ids, mask)
            opt.update(model, grads)
            mx.eval(model.parameters(), opt.state, loss)
            rest(time.perf_counter() - started, args.duty)
            running.append(loss.item())
            toks += ids.size
            step += 1
            if step % 50 == 0 or step == total:
                rate = toks / (time.perf_counter() - t0)
                msg = f"step {step}/{total} loss {sum(running) / len(running):.4f} {rate:.0f} tok/s"
                if step % 250 == 0 or step == total:
                    msg += f" valid {validate():.4f}"
                print(msg, flush=True)
                running = []
            if step >= total:
                break

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    mx.save_safetensors(str(out / "adapters.safetensors"), dict(tree_flatten(model.trainable_parameters())))
    (out / "adapter_config.json").write_text(json.dumps(
        {"fine_tune_type": "lora", "num_layers": n_layers, "lora_parameters": lora, "base_model": args.model}, indent=1))
    print(f"saved {out} after {(time.perf_counter() - t0) / 60:.1f} min")


if __name__ == "__main__":
    main()
