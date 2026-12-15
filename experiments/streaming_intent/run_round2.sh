#!/bin/sh
# Round 2: retrain the 0.6B on the broader data at low priority, then score it. Duty: edit ./throttle (0-1).
set -e
M=mlx-community/Qwen3-0.6B-4bit
LOW="nice -n 19 taskpolicy -b"
$LOW uv run python evaluate.py $M --adapter adapters/0.6B --set natural_v2 --out results/r1_0.6B-natural_v2.json > results/r1_0.6B-natural_v2.log 2>&1
$LOW uv run python train.py $M adapters/0.6B-r2 --epochs 1 --batch 4 --lr 5e-5 --duty 0.5 > results/train_0.6B-r2.log 2>&1
for SET in natural_v2 natural test_template; do
  $LOW uv run python evaluate.py $M --adapter adapters/0.6B-r2 --set $SET --out results/r2_0.6B-$SET.json > results/r2_0.6B-$SET.log 2>&1
done
echo done
