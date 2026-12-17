"""A command that offers --json answers a failure in JSON too.

A script that runs `freefall models --json` reads one object from stdout and
the exit code. When the config or the catalog failed, the message went to
stderr and stdout stayed empty, so the script had nothing to parse. `notes
--json` already answers in JSON on failure; these two paths now do as well.
"""

from __future__ import annotations

import json

from freefall.cli import main


def _missing_config(tmp_path):
    return str(tmp_path / "missing.toml")


def test_a_json_command_answers_a_config_error_in_json(tmp_path, capsys):
    code = main(["models", "--provider", "vercel", "--json", "--config", _missing_config(tmp_path)])
    assert code == 2
    out, err = capsys.readouterr()
    assert err == ""
    payload = json.loads(out)  # exactly one object, nothing else on stdout
    assert payload["ok"] is False
    assert "cannot read config" in payload["error"]


def test_the_same_error_without_json_stays_on_stderr(tmp_path, capsys):
    code = main(["models", "--provider", "vercel", "--config", _missing_config(tmp_path)])
    assert code == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert err.startswith("error: cannot read config")


def _offline_catalog(monkeypatch):
    """A catalog fetch that fails with no cached copy, as a 503 would."""
    from freefall import catalog

    def offline(url, transport=None):
        raise catalog.CatalogError(
            "could not fetch the vercel catalog (ConnectError) and there is no cached copy"
        )

    monkeypatch.setattr(catalog, "fetch", offline)


def _empty_data_dir(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text('data_dir = "' + str(tmp_path / "data") + '"\n', encoding="utf-8")
    return str(cfg)


def test_models_json_answers_a_catalog_error_in_json(tmp_path, capsys, monkeypatch):
    _offline_catalog(monkeypatch)
    code = main(["models", "--provider", "vercel", "--json", "--refresh", "--config", _empty_data_dir(tmp_path)])
    assert code == 1
    out, err = capsys.readouterr()
    assert err == ""
    payload = json.loads(out)
    assert payload["ok"] is False
    assert "no cached copy" in payload["error"]


def test_models_without_json_keeps_the_catalog_error_on_stderr(tmp_path, capsys, monkeypatch):
    _offline_catalog(monkeypatch)
    code = main(["models", "--provider", "vercel", "--refresh", "--config", _empty_data_dir(tmp_path)])
    assert code == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert err.startswith("error: could not fetch the vercel catalog")
