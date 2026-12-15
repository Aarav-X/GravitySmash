#!/bin/sh
# One loop round after its Claude data exists: build data, train throttled, score. Usage: ./run_round.sh N PRACTICE_SET
set -e
N=$1; PRACTICE=$2
M=mlx-community/Qwen3-0.6B-4bit
LOW="nice -n 19 taskpolicy -b"
uv run python gen_data.py > results/data_r$N.log 2>&1
$LOW uv run python train.py $M adapters/0.6B-r$N --epochs 1 --batch 8 --lr 5e-5 --duty 0.75 > results/train_0.6B-r$N.log 2>&1
E="nice -n 10 uv run python evaluate.py $M --adapter adapters/0.6B-r$N"
$E --set $PRACTICE --out results/r${N}_practice.json > results/r${N}_practice.log 2>&1
$E --set natural_score --hide-failures --out results/r${N}_score.json > results/r${N}_score.log 2>&1
$E --set test_template --out results/r${N}_template.json > results/r${N}_template.log 2>&1
echo done
