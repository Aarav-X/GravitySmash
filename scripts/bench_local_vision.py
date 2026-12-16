#!/usr/bin/env python3
"""Measure local Freefall vision calls against fixed UI screenshots.

This never captures a live screen or sends input. It asks a provider for target
coordinates, parses its answer with Freefall's command parser, and scores the
point against fixed target rectangles.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import statistics
import time
from pathlib import Path

from PIL import Image, ImageDraw

from freefall.config import Config
from freefall.live.resolve import ProviderGrounder
from freefall.types import Frame

CONTROLS = [
    ("permissions", "Start listening button", (644, 1039, 884, 1115)),
    ("connect", "Permissions tab", (348, 196, 613, 262)),
    ("preferences", "Slower mouse movement checkbox", (844, 664, 877, 697)),
    ("gemini", "Get a key link", (750, 463, 884, 490)),
    ("openrouter", "Skip for now button", (100, 922, 275, 957)),
    ("command", "Settings sliders icon", (768, 67, 800, 98)),
    ("listening", "Stop button with the square icon", (750, 49, 818, 116)),
]
SCREENSHOT_SOURCE = "https://github.com/saadkamal/opensky/tree/main/docs/benchmarks/screenshots"


def prepare(image: Image.Image, edge: int) -> tuple[Frame, tuple[int, int]]:
    width, height = image.size
    canvas = image.convert("RGB")
    canvas.thumbnail((edge, edge), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    canvas.save(buffer, "JPEG", quality=82)
    return Frame(buffer.getvalue(), *canvas.size, 0.0), (width, height)


def inside(point: tuple[int, int] | None, box: tuple[int, int, int, int]) -> bool:
    if point is None:
        return False
    x, y = point
    left, top, right, bottom = box
    return left <= x <= right and top <= y <= bottom


def percentile_median(values: list[int]) -> int:
    return round(statistics.median(values))


async def run(model: str, screenshots: Path, edges: list[int]) -> None:
    spec = model if model.startswith(("ollama:", "lmstudio:", "openai-compatible:", "vllm:")) else f"ollama:{model}"
    config = Config(base_urls={"ollama": "http://127.0.0.1:11434/v1"}, decider="local")
    grounder = ProviderGrounder(spec, config)

    # Warm the server with an unrelated synthetic frame, matching the published
    # Opensky point benchmark's cold/warm separation.
    warm_image = Image.new("RGB", (900, 580), "#f1f5f9")
    draw = ImageDraw.Draw(warm_image)
    draw.rounded_rectangle((110, 205, 590, 267), 10, fill="white", outline="#2563eb", width=4)
    draw.text((669, 220), "Search", fill="white", stroke_width=1, stroke_fill="white")
    warm_frame, _ = prepare(warm_image, 1280)
    warm_start = time.perf_counter()
    await grounder.locate("Search button", warm_frame)
    print(json.dumps({"model": spec, "warmup_ms": round((time.perf_counter() - warm_start) * 1000),
                      "screenshot_source": SCREENSHOT_SOURCE}), flush=True)

    for edge in edges:
        durations: list[int] = []
        hits = 0
        for scene, target, box in CONTROLS:
            image_path = screenshots / f"{scene}.png"
            if not image_path.is_file():
                raise FileNotFoundError(f"missing screenshot: {image_path}")
            with Image.open(image_path) as image:
                frame, original_size = prepare(image, edge)
            start = time.perf_counter()
            point = await grounder.locate(target, frame)
            elapsed = round((time.perf_counter() - start) * 1000)
            mapped = (
                round(point[0] * original_size[0] / frame.width),
                round(point[1] * original_size[1] / frame.height),
            ) if point else None
            hit = inside(mapped, box)
            hits += int(hit)
            durations.append(elapsed)
            print(json.dumps({
                "model": spec, "edge": edge, "scene": scene, "target": target,
                "point": mapped, "hit": hit, "ms": elapsed,
            }), flush=True)
        print(json.dumps({
            "model": spec, "edge": edge, "samples": len(CONTROLS), "hits": hits,
            "median_ms": percentile_median(durations),
        }), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", help="Ollama model tag or Freefall provider spec")
    parser.add_argument("--screenshots", type=Path, required=True,
                        help="Opensky docs/benchmarks/screenshots directory")
    parser.add_argument("--edges", type=int, nargs="+", default=[1280, 768])
    args = parser.parse_args()
    asyncio.run(run(args.model, args.screenshots, args.edges))


if __name__ == "__main__":
    main()
