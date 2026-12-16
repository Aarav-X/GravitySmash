import json
from datetime import date

import pytest

from freefall import catalog
from scripts import bench_model_card as cards


TODAY = date(2026, 1, 4)


def save(root, data, name="report.json"):
    path = root / name
    raw = json.dumps(data).encode()
    path.write_bytes(raw)
    return dict(file=name, sha256=cards.sha(raw))


def click(n=2):
    return dict(
        schema="click-v1",
        suite_sha256="a" * 64,
        prompt_sha256="b" * 64,
        runs=1,
        summary={"openrouter:example": dict(trials=n)},
        trials=[
            dict(
                provider="openrouter:example",
                family=str(i),
                case_id=str(i),
                repeat=1,
                status="passed",
                scripted=False,
                space="pixels",
                first_hit_ms=20 + i,
            )
            for i in range(n)
        ],
    )


def manifest(root, data):
    return dict(
        provider="openrouter:example",
        revision="1",
        gateway="standard",
        role="planner",
        client="headless",
        device="unit",
        checkout="c" * 40,
        coordinate_space="pixels",
        policy="v1",
        source="model",
        recorded_on="2026-01-02",
        prompt_sha256="b" * 64,
        dataset_sha256="a" * 64,
        report=save(root, data),
    )


def test_catalog_is_read_only_and_no_automatic_certification(tmp_path):
    before = catalog.TESTED_FILE.read_bytes()
    d = cards.build(manifest(tmp_path, click()), tmp_path, TODAY)
    assert d["decision"] == "manual_review_required" and not d["flags"]
    assert d["measured"]["wilson95"] is None
    assert catalog.TESTED_FILE.read_bytes() == before


@pytest.mark.parametrize(
    "field,value", [("gateway", "other"), ("revision", "2"), ("device", "new"), ("policy", "v2"), ("source", "control")]
)
def test_identity_changes_do_not_carry_evidence(tmp_path, field, value):
    m = manifest(tmp_path, click())
    previous = cards.build(m, tmp_path, TODAY)
    assert cards.build(m, tmp_path, TODAY, previous)["prior_identity_matches"]
    m[field] = value
    assert not cards.build(m, tmp_path, TODAY, previous)["prior_identity_matches"]


def test_mislabeled_scripted_control_is_flagged(tmp_path):
    a = click()
    a["trials"][0]["scripted"] = True
    m = manifest(tmp_path, a)
    m.update(revision="latest", expires_on="2026-01-03")
    assert set(cards.build(m, tmp_path, TODAY)["flags"]) == {"control_only", "incomplete_identity", "expired"}


def test_missing_and_failed_coverage(tmp_path):
    d = click(4)
    d["trials"].pop()
    d["trials"][0].update(status="timeout", first_hit_ms=None)
    card = cards.build(manifest(tmp_path, d), tmp_path, TODAY)
    assert card["measured"]["observed_success_rate"] == 2 / 3
    assert card["measured"]["planned_completion_rate"] == 0.5
    assert set(card["flags"]) == {"incomplete_run", "review_failures"}


def test_only_independent_groups_get_interval(tmp_path):
    data = click(20)
    d = cards.build(manifest(tmp_path, data), tmp_path, TODAY)
    low, high = d["measured"]["wilson95"]
    assert 0 < low < 1 and high == 1
    data["trials"][1]["family"] = "0"
    assert cards.build(manifest(tmp_path, data), tmp_path, TODAY)["measured"]["wilson95"] is None


def test_damaged_report_or_changed_prompt_rejected(tmp_path):
    meta = manifest(tmp_path, click())
    with pytest.raises(ValueError):
        cards.build(dict(meta, prompt_sha256="c" * 64), tmp_path, TODAY)
    (tmp_path / "report.json").write_text("{}")
    with pytest.raises(ValueError):
        cards.build(meta, tmp_path, TODAY)
    with pytest.raises(ValueError):
        cards.read(tmp_path, {"file": "../private"})


def test_cannot_count_same_trial_twice(tmp_path):
    data = click()
    data["trials"][1] = data["trials"][0]
    with pytest.raises(ValueError):
        cards.build(manifest(tmp_path, data), tmp_path, TODAY)


def test_legacy_provider_is_a_caller_assertion(tmp_path):
    data = dict(
        runs=[
            dict(mode="planner", run=1, client="headless", ok=True, end_to_verified_ms=30, notes=["private test text"])
        ],
        summary=[dict(mode="planner", runs=1, client="headless")],
    )
    card = cards.build(manifest(tmp_path, data), tmp_path, TODAY)
    assert "provider_from_manifest_only" in card["flags"]
    assert card["measured"]["clock"] == "end_to_verified_ms" and "private test text" not in json.dumps(card)


def test_adapter_report_cannot_be_the_only_evidence(tmp_path):
    with pytest.raises(KeyError):
        cards.build(manifest(tmp_path, dict(schema="provider-contract-v1")), tmp_path, TODAY)
    meta = manifest(tmp_path, click())
    meta["supporting"] = {"adapter": save(tmp_path, dict(schema="provider-contract-v1"), "adapter.json")}
    card = cards.build(meta, tmp_path, TODAY)
    assert card["supporting"]["adapter"]["scope"] == "context_only"


def test_prior_change_requires_matching_identity_and_complete_runs(tmp_path):
    prior = cards.build(manifest(tmp_path, click()), tmp_path, TODAY)
    d = click()
    d["trials"][1].update(status="miss", first_hit_ms=None)
    current = manifest(tmp_path, d)
    card = cards.build(current, tmp_path, TODAY, prior)
    assert card["descriptive_change_pp"] == -50
    assert card["measured"]["failures"] == {"miss": 1}
    assert card["coverage"]["tools"] == "untested"
    assert "descriptive_change_pp" not in cards.build(dict(current, revision="2"), tmp_path, TODAY, prior)
    d["trials"].pop()
    assert "descriptive_change_pp" not in cards.build(manifest(tmp_path, d), tmp_path, TODAY, prior)
