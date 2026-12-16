"""The JSON the macOS app decodes, pinned where it is built.

Two payloads cross into Swift and are decoded with `try?`: a shape drift means
Settings silently shows nothing, not an error. Each payload below is produced by
the real builder and checked against the fields its Swift model declares:

- `freefall notes --json` -> app/Sources/FreefallCore/AppNotes.swift, `Answer`:
  ok (Bool), error (String?), app (String?), apps ([String: [String]]), enabled (Bool)
- `freefall update check|download --json` -> app/Sources/FreefallCore/UpdateCheck.swift,
  `Raw`: status (String), current/version/tag/notes_url/releases_url/path/message/error
  (String?), asset (Asset? = name, size, sha256, team_id)
- `freefall models --json` -> catalog.to_json, documented as the shape the app's
  model picker reads: vendor, fetched_at, source, models[] with
  id, name, vision, tools, context

Extra keys are fine (Swift's JSONDecoder ignores them); a missing required key or
a wrong type is what silently breaks the app.
"""

import json
import re
from pathlib import Path
from types import SimpleNamespace


from freefall import cli, update
from freefall.app_notes import AppNotes
from freefall.catalog import Catalog, Model, to_json
from freefall.config import Config

# AppNotes.Answer's declared fields, and the type each must decode from.
ANSWER = {"ok": bool, "error": (str, type(None)), "app": (str, type(None)), "apps": dict, "enabled": bool}
# UpdateCheck.Raw's fields that are always present in an answer.
RAW_ALWAYS = {"status": str, "current": str}
RAW_ASSET = {"name": str, "size": int, "sha256": str}


def _notes(capsys, tmp_path, *, cmd=None, app=None, text=None, notes=None) -> dict:
    store = AppNotes.in_data_dir(tmp_path)
    if notes:
        store.add(*notes)
    args = SimpleNamespace(notes_cmd=cmd, app=app, text=text)
    code = cli._notes_json(args, Config(data_dir=str(tmp_path)), store)
    payload = json.loads(capsys.readouterr().out)
    assert isinstance(payload, dict)
    assert code == (0 if payload["ok"] else 1)
    return payload


def test_notes_list_payload_matches_the_apps_answer_model(capsys, tmp_path):
    payload = _notes(capsys, tmp_path)
    assert set(payload) == set(ANSWER)
    for key, kind in ANSWER.items():
        assert isinstance(payload[key], kind), key
    assert payload["apps"] == {}


def test_notes_add_payload_carries_the_app_name_and_its_lines(capsys, tmp_path):
    payload = _notes(capsys, tmp_path, cmd="add", app="Mail", text="Sign with Best, Sam")
    assert set(payload) == set(ANSWER)
    assert isinstance(payload["app"], str)
    assert payload["apps"] == {"Mail": ["Sign with Best, Sam"]}


def test_notes_error_payload_keeps_the_same_shape(capsys, tmp_path):
    payload = _notes(capsys, tmp_path, cmd="remove", app="NoSuchApp")
    assert set(payload) == set(ANSWER)
    assert payload["ok"] is False
    assert isinstance(payload["error"], str)
    assert payload["app"] is None


def test_notes_clear_payload_still_decodes(capsys, tmp_path):
    payload = _notes(capsys, tmp_path, cmd="clear", notes=("Mail", "one"))
    assert set(payload) == set(ANSWER)
    assert payload["apps"] == {}


def test_update_error_payload_matches_the_apps_raw_model(capsys, monkeypatch):
    def boom(*a, **kw):
        raise update.UpdateError("the feed is unreachable")

    monkeypatch.setattr(update, "check", boom)
    args = SimpleNamespace(json=True, update_cmd="check", current="0.2.0", platform=None, to=None, progress=False)
    assert update.cmd_update(args) == 1
    payload = json.loads(capsys.readouterr().out)
    assert set(payload) <= set(RAW_ALWAYS) | {
        "version",
        "tag",
        "notes_url",
        "releases_url",
        "asset",
        "path",
        "message",
        "error",
    }
    for key, kind in RAW_ALWAYS.items():
        assert isinstance(payload[key], kind), key
    assert payload["status"] == "error"
    assert isinstance(payload["error"], str)
    assert isinstance(payload["releases_url"], str)


def test_update_offer_payload_matches_the_asset_the_app_requires(capsys, monkeypatch):
    """An `available` answer: the app refuses it unless tag == "v" + version and
    the asset carries a positive size and a 64-character sha256."""
    offer = {
        "status": "available",
        "current": "0.2.0",
        "version": "0.3.0",
        "tag": "v0.3.0",
        "notes_url": "https://example.invalid/notes",
        "releases_url": "https://example.invalid/releases",
        "asset": {
            "name": "Freefall-0.3.0.dmg",
            "size": 1234,
            "sha256": "a" * 64,
            "team_id": "ABCDEFGHIJ",
            "publisher": "Freefall contributors",
        },
    }
    monkeypatch.setattr(update, "check", lambda *a, **kw: dict(offer))
    args = SimpleNamespace(json=True, update_cmd="check", current="0.2.0", platform=None, to=None, progress=False)
    assert update.cmd_update(args) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["tag"] == "v" + payload["version"]
    asset = payload["asset"]
    for key, kind in RAW_ASSET.items():
        assert isinstance(asset[key], kind), key
    assert asset["size"] > 0
    assert len(asset["sha256"]) == 64
    assert isinstance(asset.get("team_id", ""), str)


def test_models_payload_matches_the_documented_shape():
    cat = Catalog(
        vendor="openrouter",
        models=[Model("acme/one", "Acme One", True, True, 200000, tested=True)],
        fetched_at=1_700_000_000.0,
        source="network",
    )
    payload = to_json(cat, cat.models)
    assert set(payload) == {"vendor", "fetched_at", "source", "models"}
    assert isinstance(payload["vendor"], str)
    assert isinstance(payload["fetched_at"], str)
    assert isinstance(payload["source"], str)
    (model,) = payload["models"]
    assert set(model) == {"id", "name", "vision", "tools", "context", "tested"}
    assert isinstance(model["id"], str)
    assert isinstance(model["name"], str)
    assert isinstance(model["vision"], bool)
    assert isinstance(model["tools"], bool)
    assert isinstance(model["context"], int)


def test_notes_payload_is_ascii_so_any_pipe_can_carry_it(capsys, tmp_path):
    """_notes_json promises ASCII (\\u escapes) so a locale's stdout encoding
    cannot break the app's read."""
    store = AppNotes.in_data_dir(tmp_path)
    store.add("Courrier", "Réponds en français")
    cli._notes_json(SimpleNamespace(notes_cmd=None, app=None, text=None), Config(data_dir=str(tmp_path)), store)
    raw = capsys.readouterr().out
    assert raw.isascii()
    assert json.loads(raw)["apps"] == {"Courrier": ["Réponds en français"]}


# ------------------------------------------------------- against the Swift source
def swift_fields(relative: str, struct: str) -> list[str]:
    """The `var NAME: TYPE` fields Swift declares in `struct struct`.

    Read from the app's own source so this fails on a drift from either side:
    a renamed payload key, or a field added to the model the brain never sends.
    """
    text = (Path(__file__).resolve().parent.parent / relative).read_text(encoding="utf-8")
    start = text.index(f"struct {struct}")
    end = text.index("\n    }", start)
    # A computed property (`var appNames: [String] {`) is not a decoded field.
    return re.findall(r"^\s+(?:public )?var (\w+): [^\n{]*$", text[start:end], re.M)


def test_notes_payload_sends_every_field_the_swift_answer_declares(capsys, tmp_path):
    payload = _notes(capsys, tmp_path, cmd="add", app="Mail", text="one")
    declared = swift_fields("app/Sources/FreefallCore/AppNotes.swift", "Answer")
    assert declared == ["ok", "error", "app", "apps", "enabled"]  # the model this was pinned against
    assert set(declared) == set(payload)


def test_update_payload_sends_every_field_the_swift_raw_declares(capsys, monkeypatch):
    def boom(*a, **kw):
        raise update.UpdateError("nope")

    monkeypatch.setattr(update, "check", boom)
    args = SimpleNamespace(json=True, update_cmd="check", current="0.2.0", platform=None, to=None, progress=False)
    update.cmd_update(args)
    payload = json.loads(capsys.readouterr().out)
    declared = swift_fields("app/Sources/FreefallCore/UpdateCheck.swift", "Raw")
    assert set(declared) <= set(payload) | {"version", "tag", "notes_url", "asset", "path", "message"}
    assert {"status", "current", "error", "releases_url"} <= set(declared)
