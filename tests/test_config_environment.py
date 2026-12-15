import pytest

from freefall.cli import main


@pytest.mark.parametrize(
    ("env", "value"),
    [
        ("FREEFALL_MAX_TURNS", "invalid-int-value"),
        ("FREEFALL_FPS", "invalid-float-value"),
    ],
)
def test_invalid_number_names_the_env_setting_without_echoing_its_value(monkeypatch, capsys, env, value):
    monkeypatch.setenv(env, value)

    def unexpected_permissions():
        pytest.fail("invalid config must stop before checking permissions")

    monkeypatch.setattr("freefall.cli._perm_checks", unexpected_permissions)
    assert main(["doctor"]) == 2
    error = capsys.readouterr().err
    assert env in error
    assert value not in error
