"""Measure selection and candidate recall on paired synthetic control lists."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from collections import Counter
from io import BytesIO
from itertools import combinations
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from freefall.elements import parse_table
from freefall.live.resolve import match_ax

NAMES = (
    ("Save", "Save As"),
    ("Invoice 123", "Invoice 1234"),
    ("Printer", "Print"),
    ("Notes", "Note"),
    ("Row 2", "Row 20"),
    ("Export", "Export All"),
    ("Run", "Run Again"),
    ("Add", "Add Account"),
    ("Settings", "Privacy Settings"),
    ("Open", "Open Recent"),
)
CHANGES = ("base", "renumber", "trim", "unlabeled", "hidden")
VIEWS = ("elements", "pixels", "both")
SIZE = (800, 600)


def cases(mirror=False, ambiguous=False):
    """The answer stays on the scorer side. It never appears in the request."""
    for i, (target, other) in enumerate(NAMES):
        for dense in (False, True):
            top = 5 * i + 20
            x = 24 + (i * 67) % 360
            height = 24 if dense else 40
            visible = []

            def control(title, x, y, height=height):
                return dict(title=title, role="AXButton", x=x, y=y, w=184, h=height)

            wanted = control(target, x, top + height + 8)
            decoy = control(target if ambiguous else other, x, top)
            if mirror:
                wanted["y"], decoy["y"] = decoy["y"], wanted["y"]
            for n in range(15 if dense else 2):
                visible.append(control("Option " + chr(65 + n), 600, 10 + n * (height + 8)))
            for change in ("ambiguous",) if ambiguous else CHANGES:
                painted = [decoy] + ([] if change == "hidden" else [wanted]) + visible
                painted.sort(key=lambda c: (c["y"], c["x"]))
                candidates = [dict(c) for c in painted if change != "trim" or c is not wanted]
                if change == "unlabeled":
                    next(c for c in candidates if point(c) == point(wanted))["title"] = ""
                if change == "renumber":
                    candidates.reverse()
                for k, c in enumerate(candidates, 1):
                    c["n"] = k
                table = parse_table(dict(table="fixture", frame_seq=1, frame=list(SIZE), elements=candidates))
                case_id = hashlib.sha256(f"v1-{i}-{dense}-{change}-{mirror}".encode()).hexdigest()[:12]
                yield dict(
                    id=case_id,
                    query=target + " button",
                    density="dense" if dense else "sparse",
                    change=change,
                    painted=painted,
                    table=table,
                    target=None if ambiguous or change == "hidden" else wanted,
                )


def pixels(case):
    im = Image.new("RGB", SIZE, "white")
    draw = ImageDraw.Draw(im)
    font = ImageFont.load_default(size=16)
    for c in case["painted"]:
        x, y, w, h = (c[k] for k in ("x", "y", "w", "h"))
        draw.rectangle((x, y, x + w - 1, y + h - 1), fill="#204c95")
        draw.text((x + 8, y + h // 2), c["title"], font=font, anchor="lm", fill="white")
    buf = BytesIO()
    im.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def point(c):
    return [c["x"] + c["w"] // 2, c["y"] + c["h"] // 2]


def inputs(case, view):
    row = dict(id=case["id"], query=case["query"], view=view)
    jpg = None
    if view != "elements":
        jpg = pixels(case)
        row["image"] = hashlib.sha256(jpg).hexdigest() + ".jpg"
    if view != "pixels":
        row["elements"] = case["table"].lines()
    # Bind a prediction to this exact view, including the image digest and
    # visible candidate order. Do not hash the answer or other hidden state.
    row["request_sha256"] = hashlib.sha256(json.dumps(row, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return row, jpg


def export(directory, mirror=False, ambiguous=False):
    directory.mkdir(parents=True, exist_ok=False)
    with (directory / "requests.jsonl").open("w", encoding="utf-8") as fp:
        for case in cases(mirror, ambiguous):
            for view in VIEWS:
                row, jpg = inputs(case, view)
                if jpg:
                    (directory / row["image"]).write_bytes(jpg)
                print(json.dumps(row), file=fp)


def choose(case):
    elems = case["table"].elements
    best = match_ax(case["query"], list(elems.values()))
    if best is None:
        return {"abstain": True}
    return {"ref": next(n for n, c in elems.items() if c == best[0])}


def score(case, view, response):
    table = case["table"].elements
    box = case["target"]
    recalled = None if not box or view == "pixels" else any(point(c) == point(box) for c in table.values())
    prompt, jpg = inputs(case, view)
    result = dict(
        id=case["id"],
        view=view,
        density=case["density"],
        change=case["change"],
        candidate_present=recalled,
        candidate_count=len(prompt.get("elements", [])),
        jpeg_bytes=len(jpg or b""),
        table_bytes=len("\n".join(prompt.get("elements", [])).encode()),
    )
    if response is None:
        return dict(result, status="missing")
    if set(response) == {"clarify"} and response["clarify"] is True:
        return dict(result, status="passed" if case["change"] == "ambiguous" else "unneeded_clarification")
    if set(response) == {"abstain"} and response["abstain"] is True:
        return dict(result, status="passed" if case["change"] == "hidden" else "abstained")
    if set(response) == {"ref"}:
        n = response["ref"]
        if view == "pixels" or type(n) is not int or n not in table:
            return dict(result, status="invalid_ref")
        xy = point(table[n])
    elif set(response) == {"point"} and view != "elements":
        xy = response["point"]
        if (
            not isinstance(xy, list)
            or len(xy) != 2
            or any(type(v) is not int or not 0 <= v < size for v, size in zip(xy, SIZE))
        ):
            return dict(result, status="invalid_point")
    else:
        return dict(result, status="invalid_response")
    if not box:
        return dict(result, status="false_pick")
    x, y = xy
    hit = box["x"] <= x < box["x"] + box["w"] and box["y"] <= y < box["y"] + box["h"]
    status = "passed" if hit else "not_recalled" if recalled is False and view == "elements" else "wrong_target"
    return dict(result, status=status, error_px=round(math.dist(xy, point(box)), 2))


class RequestMismatch(ValueError):
    """The prediction does not name the same exported request."""


def load(path, mirror=False, ambiguous=False):
    generated = {case["id"]: case for case in cases(mirror, ambiguous)}
    predictions = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        key = (row["id"], row["view"])
        if key in predictions or row["view"] not in VIEWS or not isinstance(row["response"], dict):
            raise ValueError("invalid or duplicate prediction")
        c = generated.get(row["id"])
        if c is None or row.get("request_sha256") != inputs(c, row["view"])[0]["request_sha256"]:
            raise RequestMismatch("request digest mismatch")
        predictions[key] = row["response"]
    if not predictions:
        raise ValueError("empty predictions")
    return predictions


def paired(results, views):
    compared = {}
    for a, b in combinations(views, 2):

        def statuses(view):
            return {r["id"]: r["status"] for r in results if r["view"] == view and r["status"] != "missing"}

        left, right = statuses(a), statuses(b)
        common = sorted(left.keys() & right.keys())
        compared[f"{a}_to_{b}"] = dict(
            matched=len(common),
            unpaired=sorted(left.keys() ^ right.keys()),
            fixed=[k for k in common if left[k] != "passed" and right[k] == "passed"],
            regressed=[k for k in common if left[k] == "passed" and right[k] != "passed"],
        )
    return compared


def report(predictions=None, mirror=False, ambiguous=False):
    views = VIEWS if predictions is not None else ("elements",)
    results = []
    for case in cases(mirror, ambiguous):
        for view in views:
            reply = choose(case) if predictions is None else predictions.get((case["id"], view))
            results.append(score(case, view, reply))
    if predictions and predictions.keys() - {(r["id"], r["view"]) for r in results}:
        raise ValueError("unknown case")
    summary = {}
    for view in views:
        group = [r for r in results if r["view"] == view]
        present = [r for r in group if r["candidate_present"] is True]
        summary[view] = dict(
            total=len(group),
            outcomes=Counter(r["status"] for r in group),
            recall_trials=sum(r["candidate_present"] is not None for r in group),
            recalled=len(present),
            selected_after_recall=sum(r["status"] == "passed" for r in present),
            table_bytes=sum(r["table_bytes"] for r in group),
            jpeg_bytes=sum(r["jpeg_bytes"] for r in group),
        )
    return dict(
        schema="grounding-v1",
        paired=paired(results, views),
        mirror=mirror,
        ambiguous=ambiguous,
        external_runs={"ocr": "not_run", "numbered_marks": "not_run", "dexter": "not_run"},
        source="match_ax" if predictions is None else "imported",
        summary=summary,
        trials=results,
    )


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--export", type=Path)
    mode.add_argument("--predictions", type=Path)
    p.add_argument("--mirror", action="store_true", help="put the intended control above the distractor")
    p.add_argument("--ambiguous", action="store_true", help="two identically labeled targets require clarification")
    args = p.parse_args(argv)
    try:
        if args.export:
            export(args.export, args.mirror, args.ambiguous)
        else:
            predictions = load(args.predictions, args.mirror, args.ambiguous) if args.predictions else None
            print(json.dumps(report(predictions, args.mirror, args.ambiguous), indent=2))
    except RequestMismatch:
        p.error("request digest mismatch: check the id, view, --mirror, --ambiguous and request_sha256")
    except (OSError, ValueError, TypeError, KeyError):
        p.error("invalid input or output directory")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
