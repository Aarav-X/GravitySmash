"""A capture setting outside its range is refused, not silently degraded.

Each of these used to load without a word and then quietly change what the
model sees: an fps of 0 or less made the capturer sleep for its 0.1 fps floor
period, a jpeg_quality outside 1-100 is ignored by the encoder, a max_edge
below 1 shrank every frame to one pixel, and a negative display index names
no screen.
"""

import pytest

from freefall.config import ConfigError, load_config


@pytest.mark.parametrize("value", ["0", "-4"])
def test_a_frame_rate_that_is_not_positive_is_refused(value, monkeypatch):
    monkeypatch.setenv("FREEFALL_FPS", value)
    with pytest.raises(ConfigError, match="fps must be greater than 0"):
        load_config()


@pytest.mark.parametrize("value", ["0", "101", "999", "-5"])
def test_a_jpeg_quality_outside_one_to_a_hundred_is_refused(value, monkeypatch):
    monkeypatch.setenv("FREEFALL_JPEG_QUALITY", value)
    with pytest.raises(ConfigError, match="jpeg_quality must be between 1 and 100"):
        load_config()


@pytest.mark.parametrize("value", ["0", "-64"])
def test_a_max_edge_below_one_is_refused(value, monkeypatch):
    monkeypatch.setenv("FREEFALL_MAX_EDGE", value)
    with pytest.raises(ConfigError, match="max_edge must be at least 1"):
        load_config()


def test_a_negative_display_index_is_refused(monkeypatch):
    monkeypatch.setenv("FREEFALL_DISPLAY", "-1")
    with pytest.raises(ConfigError, match="display must be 0"):
        load_config()


def test_the_config_file_is_held_to_the_same_ranges(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    path = tmp_path / "freefall.toml"
    path.write_text("fps = inf\n")
    with pytest.raises(ConfigError, match="fps must be greater than 0"):
        load_config(path)
    path.write_text("jpeg_quality = 0\n")
    with pytest.raises(ConfigError, match="jpeg_quality must be between 1 and 100"):
        load_config(path)


def test_a_usable_capture_config_still_loads(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    path = tmp_path / "freefall.toml"
    path.write_text("fps = 4\njpeg_quality = 70\nmax_edge = 1280\ndisplay = 0\n")
    cfg = load_config(path)
    assert (cfg.fps, cfg.jpeg_quality, cfg.max_edge, cfg.display) == (4.0, 70, 1280, 0)


def test_a_negative_change_threshold_is_refused(monkeypatch):
    # A negative threshold reports every frame as changed: the gate inverted.
    monkeypatch.setenv("FREEFALL_CHANGE_THRESHOLD", "-1")
    with pytest.raises(ConfigError, match="change_threshold must be 0 or more"):
        load_config()


def test_a_negative_heartbeat_is_refused(monkeypatch):
    monkeypatch.setenv("FREEFALL_HEARTBEAT_S", "-1")
    with pytest.raises(ConfigError, match="heartbeat_s must be 0 or more"):
        load_config()


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("change_threshold = nan\n", "change_threshold must be 0 or more"),
        ("change_threshold = -0.5\n", "change_threshold must be 0 or more"),
        ("heartbeat_s = nan\n", "heartbeat_s must be 0 or more"),
        ("heartbeat_s = -2\n", "heartbeat_s must be 0 or more"),
    ],
)
def test_the_config_file_cannot_invert_the_change_gate(text, message, tmp_path, monkeypatch):
    # A NaN threshold never reports a change, so a changed screen is never
    # sent; a NaN heartbeat never fires, so a still screen never refreshes.
    monkeypatch.setenv("HOME", str(tmp_path))
    path = tmp_path / "freefall.toml"
    path.write_text(text)
    with pytest.raises(ConfigError, match=message):
        load_config(path)


def test_zero_still_means_keep_every_frame(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    path = tmp_path / "freefall.toml"
    path.write_text("change_threshold = 0\nheartbeat_s = 0\n")
    cfg = load_config(path)
    assert (cfg.change_threshold, cfg.heartbeat_s) == (0.0, 0.0)
