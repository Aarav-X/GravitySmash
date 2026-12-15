"""FREEFALL_POINTER, FREEFALL_DEXTER_URL, FREEFALL_POINTER_GUARD_BOX and
FREEFALL_DEXTER_ALLOW_CLEARTEXT apply only when set to a value.

Before: the generic FREEFALL_<FIELD> loop applied them first, empty values
included, so an empty FREEFALL_POINTER (as left by `export FREEFALL_POINTER=`
or an empty line in a launcher) wiped the pointer chosen in the config file.
Found in review of #257.
"""

import pytest

from freefall.config import FREEFALL_ENVS, load_config

CONFIG = {
    "pointer": ('pointer = "dexter"', "dexter"),
    "dexter_url": ('dexter_url = "ws://127.0.0.1:8770/ws"', "ws://127.0.0.1:8770/ws"),
    "pointer_guard_box": ('pointer_guard_box = "10,10,200,120"', "10,10,200,120"),
    "dexter_allow_cleartext": ("dexter_allow_cleartext = true", True),
}


@pytest.fixture(autouse=True)
def no_pointer_env(monkeypatch):
    for env in FREEFALL_ENVS:
        monkeypatch.delenv(env, raising=False)


def write(tmp_path, line: str):
    path = tmp_path / "config.toml"
    path.write_text(line + "\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("env, name", sorted(FREEFALL_ENVS.items()))
def test_an_empty_variable_keeps_the_config_value(tmp_path, monkeypatch, env, name):
    line, value = CONFIG[name]
    monkeypatch.setenv(env, "")
    assert getattr(load_config(write(tmp_path, line)), name) == value


@pytest.mark.parametrize(
    "env, name, raw, value",
    [
        ("FREEFALL_POINTER", "pointer", "dexter:ws://127.0.0.1:9000/ws", "dexter:ws://127.0.0.1:9000/ws"),
        ("FREEFALL_DEXTER_URL", "dexter_url", "ws://127.0.0.1:9000/ws", "ws://127.0.0.1:9000/ws"),
        ("FREEFALL_POINTER_GUARD_BOX", "pointer_guard_box", "0,0,50,50", "0,0,50,50"),
        ("FREEFALL_DEXTER_ALLOW_CLEARTEXT", "dexter_allow_cleartext", "0", False),
    ],
)
def test_a_set_variable_still_wins_over_the_config(tmp_path, monkeypatch, env, name, raw, value):
    monkeypatch.setenv(env, raw)
    assert getattr(load_config(write(tmp_path, CONFIG[name][0])), name) == value
