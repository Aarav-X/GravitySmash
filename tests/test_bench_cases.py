import json
from collections import Counter

import pytest

from scripts import bench_cases as pack


def read(root, name):
    return json.loads((root / (name + ".json")).read_bytes())


def rewrite(root, name, data):
    raw = pack.encode(data)
    (root / (name + ".json")).write_bytes(raw)
    manifest = read(root, "manifest")
    manifest[name + "_sha256"] = pack.digest(raw)
    (root / "manifest.json").write_bytes(pack.encode(manifest))


@pytest.fixture(scope="module")
def saved(tmp_path_factory):
    path = tmp_path_factory.mktemp("pack") / "v1"
    pack.build(path, 11)
    return path


def test_reproducible_and_disjoint(saved, tmp_path):
    copy = tmp_path / "second"
    pack.build(copy, 11)
    assert read(copy, "manifest") == read(saved, "manifest")
    rows, labels = pack.validate(saved)
    assert len(rows) == 240 and len({r["frame_sha256"] for r in rows}) == 120
    assert Counter(r["split"] for r in rows) == dict(development=144, regression=48, holdout=48)
    assert all("target" not in r for r in rows)
    assert next(pack.generate(11)) != next(pack.generate(12))
    result = pack.export(rows, labels, "regression")
    assert len(result) == 48 and len({r["family"] for r in result}) == 12
    assert Counter(r["target"] if isinstance(r["target"], str) else "click" for r in result) == {
        "click": 32,
        pack.ABSENT: 8,
        pack.AMBIGUOUS: 8,
    }
    assert {r["id"] for r in result}.isdisjoint(r["id"] for r in pack.export(rows, labels, "development"))


def test_does_not_overwrite_a_pack(saved):
    with pytest.raises(FileExistsError):
        pack.build(saved, 42)


@pytest.fixture
def small(tmp_path, monkeypatch):
    first = [x for i, x in enumerate(pack.generate(11)) if i < 4]
    monkeypatch.setattr(pack, "generate", lambda seed: iter(first))
    root = tmp_path / "tiny"
    pack.build(root, 1)
    return root


@pytest.mark.parametrize(
    "defect,reason",
    [
        ("duplicate", "duplicate"),
        ("leak", "unknown or missing"),
        ("bounds", "bounds"),
        ("overlap", "overlap"),
        ("split", "crosses splits"),
        ("bad_image", "image disagrees"),
        ("missing", "unpaired answer"),
    ],
)
def test_bad_cases_fail_even_with_fresh_manifest_hash(small, defect, reason):
    rows = read(small, "cases")
    row = rows[1]
    if defect == "duplicate":
        row["id"] = rows[0]["id"]
    if defect == "leak":
        row["target"] = 2
    if defect == "bounds":
        row["controls"][0][2] = -1
    if defect == "overlap":
        row["controls"][1][2:] = row["controls"][0][2:]
    if defect == "split":
        row["split"] = "holdout"
    if defect == "bad_image":
        row["controls"][1][3] -= 1
    if defect == "missing":
        rows.pop()
        manifest = read(small, "manifest")
        manifest["rows"] = len(rows)
        (small / "manifest.json").write_bytes(pack.encode(manifest))
    rewrite(small, "cases", rows)
    with pytest.raises(ValueError, match=reason):
        pack.validate(small)


def test_oracle_is_independently_checked(small):
    answers = read(small, "answers")
    answers[next(iter(answers))] = pack.AMBIGUOUS
    rewrite(small, "answers", answers)
    with pytest.raises(ValueError, match="answer disagrees"):
        pack.validate(small)


def test_integrity_and_license(small):
    p = small / "manifest.json"
    manifest = read(small, "manifest")
    p.write_bytes(pack.encode(dict(manifest, license="")))
    with pytest.raises(ValueError, match="license"):
        pack.validate(small)
    p.write_bytes(pack.encode(manifest))
    frame = next((small / "frames").iterdir())
    frame.write_bytes(b"replaced")
    with pytest.raises(ValueError, match="image digest"):
        pack.validate(small)


def test_cli_export_and_bad_digest(small, capsys):
    assert pack.main(["export", str(small), "--split", "development"]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 4
    (small / "cases.json").write_bytes(b"[]")
    with pytest.raises(SystemExit) as exc:
        pack.main(["validate", str(small)])
    assert exc.value.code == 2 and "digest mismatch" in capsys.readouterr().err


def test_rejects_external_path(tmp_path):
    p = tmp_path / "pack"
    p.mkdir()
    with pytest.raises(ValueError, match="escapes"):
        pack.read(p, "../outside")


def test_validate_handwritten_list_and_cropped_geometry(tmp_path, capsys):
    # A downscaled 1280x720 crop with its last control touching both edges.
    row = dict(
        id="edge",
        family="crop",
        task="Next",
        size=[640, 360],
        controls=[["button", "Next", 560, 316, 640, 360], ["icon", "+", 5, 10, 25, 30]],
        target=0,
    )
    path = tmp_path / "manual.json"
    path.write_text(json.dumps([row]))
    assert pack.main(["validate", str(path)]) == 0
    assert json.loads(capsys.readouterr().out)["scope"] == "geometry_and_references"
    with pytest.raises(ValueError, match="bounds"):
        pack.validate_input_list([dict(row, size=[639, 360])])
    with pytest.raises(ValueError, match="target"):
        pack.validate_input_list([dict(row, target=2)])
    with pytest.raises(ValueError, match="duplicate"):
        pack.validate_input_list([row, row])
    with pytest.raises(ValueError, match="case"):
        pack.validate_input_list([dict(row, id="bad id")])


def test_derive_changes_both_geometry_and_target_index(saved, capsys):
    args = [
        "derive",
        str(saved),
        "--id",
        "layout-36-en-0",
        "--crop",
        "971",
        "514",
        "1271",
        "594",
        "--size",
        "225",
        "60",
    ]
    assert pack.main(args) == 0
    (row,) = json.loads(capsys.readouterr().out)
    assert row["family"] == "layout-36" and row["target"] == 1
    assert row["controls"] == [["button", "Close", 6, 6, 108, 42], ["button", "Edit", 123, 6, 225, 42]]
    assert pack.main(args + ["--cover", "1135", "522", "1136", "523"]) == 0
    (hidden,) = json.loads(capsys.readouterr().out)
    assert hidden["id"] != row["id"] and hidden["family"] == row["family"]
    assert hidden["target"] == pack.ABSENT and hidden["controls"] == row["controls"][:1]


def test_cutting_through_target_cannot_leave_a_positive_answer(saved):
    row = read(saved, "cases")[144]
    out = pack.derive(row, [971, 514, 1270, 594], [299, 80])
    assert out["target"] == pack.ABSENT
    # Touching the right edge is not overlap under half-open bounds.
    out = pack.derive(row, [971, 514, 1271, 594], [300, 80], [1271, 522, 1272, 523])
    assert out["target"] == 1


def test_covering_one_of_two_candidates_makes_the_other_unique(saved):
    row = read(saved, "cases")[40]
    label = pack.requested_label(row)
    a, b = [c for c in row["controls"] if c[1] == label]
    out = pack.derive(row, [0, 0, *row["size"]], row["size"], a[2:])
    assert out["controls"][out["target"]] == b


@pytest.mark.parametrize(
    "crop,size",
    [
        ([-1, 0, 1271, 594], [600, 100]),
        ([0, 0, 300, 100], [300, 100]),
        ([971, 514, 1271, 594], [30, 8]),
        ([971, 514, 1271, 594], [4800, 60]),
    ],
)
def test_bad_projection_is_rejected(saved, crop, size):
    with pytest.raises(ValueError):
        pack.derive(read(saved, "cases")[144], crop, size)
