#!/usr/bin/python3
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

SCRIPT = Path(__file__).resolve()
ROOT = SCRIPT.parents[3]
sys.path.insert(0, str(ROOT / "src"))

from freefall import linux_desktop as desktop  # noqa: E402

VENV_PY = ROOT / ".venv" / "bin" / "python"
LAUNCHER = ROOT / "clients" / "linux" / "packaging" / "freefall-launcher.sh"
VOICE = ROOT / "clients" / "linux" / "packaging" / "freefall_voice.py"

MODE_ORDER = ("dry-run", "guide", "background", "drive")
MODE_LABELS = {"dry-run": "Dry run", "guide": "Guide", "background": "Background", "drive": "Drive"}
MODE_DESCRIPTIONS = {
    "dry-run": "Plans every step and shows the commands. Nothing is clicked or typed.",
    "guide": "Explains what to do and where to click. Nothing is clicked or typed.",
    "background": "Works inside one app through accessibility, without moving the pointer.",
    "drive": "Moves your pointer, clicks and types in the focused app. Stop with SUPER + SHIFT + Esc.",
}


def palette(dark: bool) -> dict[str, str]:
    if dark:
        return {
            "ink": "#F3F4F7",
            "ink2": "#B4B9C4",
            "surface": "#17191F",
            "card": "#22252D",
            "card2": "#1C1F26",
            "line": "#3A3E48",
            "ok": "#4FD39A",
            "warn": "#F0B35A",
            "err": "#FF8A7A",
            "action": "#C93C12",
            "action_hover": "#B2350F",
            "action_down": "#9E2F0D",
            "accent": "#FF9A78",
            "select": "#3A2620",
            "warn_bg": "#33261C",
            "warn_border": "#7A4A1E",
        }
    return {
        "ink": "#15171C",
        "ink2": "#50555F",
        "surface": "#FFFFFF",
        "card": "#F6F7F9",
        "card2": "#EEF0F3",
        "line": "#D5D8DE",
        "ok": "#137A50",
        "warn": "#9A5B00",
        "err": "#B3261E",
        "action": "#C93C12",
        "action_hover": "#B2350F",
        "action_down": "#9E2F0D",
        "accent": "#B33A10",
        "select": "#FFF3EE",
        "warn_bg": "#FFF3EE",
        "warn_border": "#E8B48A",
    }


def build_css(dark: bool) -> str:
    c = palette(dark)
    return f"""
@define-color accent_bg_color {c["action"]};
@define-color accent_fg_color #FFFFFF;
@define-color accent_color {c["accent"]};

window.ff-window {{ background-color: {c["surface"]}; color: {c["ink"]}; }}
.ff-hero-title {{ font-size: 28px; font-weight: 700; color: {c["ink"]}; }}
.ff-hero-sub {{ font-size: 15px; color: {c["ink2"]}; }}
.ff-eyebrow {{ font-size: 12px; font-weight: 700; color: {c["ink2"]}; }}
.ff-hint {{ font-size: 13px; color: {c["ink2"]}; }}
.ff-row-title {{ font-weight: 700; color: {c["ink"]}; }}
.ff-error {{ font-size: 13px; color: {c["err"]}; }}
.ff-card {{ background-color: {c["card"]}; border: 1px solid {c["line"]}; border-radius: 16px; }}
.ff-composer {{ background-color: {c["card"]}; border: 1px solid {c["line"]}; border-radius: 16px; }}
.ff-status-card {{ background-color: {c["card"]}; border: 1px solid {c["line"]}; border-radius: 14px; }}
.ff-status-warn {{ background-color: {c["warn_bg"]}; border: 1px solid {c["warn_border"]}; }}
.ff-status-title {{ font-weight: 700; color: {c["ink"]}; }}
.ff-dot {{ min-width: 9px; min-height: 9px; border-radius: 99px; background-color: {c["ink2"]}; }}
.ff-dot-ok {{ background-color: {c["ok"]}; }}
.ff-dot-warn {{ background-color: {c["warn"]}; }}
.ff-dot-err {{ background-color: {c["err"]}; }}
.ff-dot-muted {{ background-color: {c["ink2"]}; }}
entry.ff-request-entry {{
  font-size: 16px; padding: 12px 14px; border-radius: 10px;
  background-color: {c["card2"]}; border: 1px solid {c["line"]}; color: {c["ink"]};
}}
entry.ff-request-entry:focus {{ border-color: {c["action"]}; }}
entry.ff-small-entry {{
  padding: 9px 12px; border-radius: 10px;
  background-color: {c["card2"]}; border: 1px solid {c["line"]}; color: {c["ink"]};
}}
entry.ff-small-entry:focus {{ border-color: {c["action"]}; }}
entry.ff-search {{
  padding: 8px 12px; border-radius: 10px; min-height: 22px;
  background-color: {c["card2"]}; border: 1px solid {c["line"]}; color: {c["ink"]};
}}
entry.ff-search:focus {{ border-color: {c["action"]}; }}
row.ff-model-row:selected {{ background-color: {c["select"]}; }}
button.ff-primary {{
  background-color: {c["action"]}; color: #FFFFFF; border-radius: 10px;
  padding: 10px 20px; font-weight: 700; min-height: 20px;
}}
button.ff-primary:hover {{ background-color: {c["action_hover"]}; }}
button.ff-primary:active {{ background-color: {c["action_down"]}; }}
button.ff-primary:disabled {{ opacity: 0.42; }}
button.ff-secondary {{
  background-color: {c["card2"]}; color: {c["ink"]}; border: 1px solid {c["line"]};
  border-radius: 10px; padding: 10px 18px; font-weight: 600; min-height: 20px;
}}
button.ff-secondary:hover {{ border-color: {c["action"]}; }}
button.ff-secondary:checked {{ background-color: {c["select"]}; border-color: {c["action"]}; color: {c["ink"]}; }}
button.ff-secondary:disabled {{ opacity: 0.42; }}
button.ff-mode {{
  background-color: transparent; color: {c["ink2"]}; border: 1px solid {c["line"]};
  border-radius: 10px; padding: 7px 14px; font-weight: 600; min-height: 18px;
}}
button.ff-mode:hover {{ border-color: {c["accent"]}; }}
button.ff-mode:checked {{
  background-color: {c["select"]}; color: {c["ink"]}; border-color: {c["action"]};
}}
button.ff-mode:disabled {{ opacity: 0.45; }}
button.ff-chip {{
  background-color: {c["card2"]}; color: {c["ink"]}; border: 1px solid {c["line"]};
  border-radius: 999px; padding: 5px 12px; font-size: 13px; min-height: 16px;
}}
button.ff-chip:hover {{ border-color: {c["action"]}; }}
button.ff-stop {{
  background-color: {c["action"]}; color: #FFFFFF; border-radius: 10px;
  padding: 6px 14px; font-weight: 700; min-height: 16px;
}}
button.ff-stop:hover {{ background-color: {c["action_hover"]}; }}
button.ff-stop:disabled {{ opacity: 0.5; }}
.ff-answer {{ background-color: {c["select"]}; border: 1px solid {c["line"]}; border-radius: 12px; }}
.ff-answer-text {{ font-size: 15px; color: {c["ink"]}; }}
.ff-log-frame {{ background-color: {c["card2"]}; border: 1px solid {c["line"]}; border-radius: 10px; }}
scrolledwindow.ff-log-scroll, scrolledwindow.ff-log-scroll viewport {{ background-color: transparent; }}
textview.ff-log {{ background-color: transparent; color: {c["ink2"]}; font-family: monospace; font-size: 12px; }}
.ff-mode-chip {{
  font-size: 12px; font-weight: 600; color: {c["ink2"]};
  background-color: {c["card2"]}; border: 1px solid {c["line"]};
  border-radius: 999px; padding: 3px 10px;
}}
.ff-activity-title {{ font-size: 15px; font-weight: 700; color: {c["ink"]}; }}
.ff-keybox {{ background-color: {c["card2"]}; border: 1px solid {c["line"]}; border-radius: 10px; }}
.ff-doctor-text {{ background-color: {c["card2"]}; color: {c["ink"]}; font-family: monospace; font-size: 12px; }}
.ff-toast-ok {{ color: {c["ok"]}; }}
"""


def child_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    env["NO_COLOR"] = "1"
    return env


def current_stt() -> str:
    try:
        data = desktop.load_raw_config()
    except desktop.DesktopError:
        return "whisper:small"
    spec = data.get("stt")
    return spec if isinstance(spec, str) and spec.strip() else "whisper:small"


def speech_ready(spec: str) -> bool:
    code = "import sys; from freefall.audio.local_speech import installed; sys.exit(0 if installed(sys.argv[1]) else 1)"
    try:
        proc = subprocess.run(
            [str(VENV_PY), "-c", code, spec],
            capture_output=True,
            timeout=10,
            env=child_env(),
            cwd=str(ROOT),
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def redact_ui(text: str) -> str:
    return desktop.redact(text, desktop.known_secret_values())


def icon_label(icon_name: str, text: str) -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
    box.set_halign(Gtk.Align.CENTER)
    box.set_valign(Gtk.Align.CENTER)
    icon = Gtk.Image.new_from_icon_name(icon_name)
    icon.set_pixel_size(16)
    box.append(icon)
    label = Gtk.Label(label=text)
    box.append(label)
    return box


class OutputDialog(Adw.Dialog):
    def __init__(self, parent: Gtk.Widget, title: str, text: str):
        super().__init__()
        self.set_title(title)
        self.set_content_width(680)
        self.set_content_height(540)
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title=title))
        close_button = Gtk.Button.new_with_label("Close")
        close_button.connect("clicked", lambda *_: self.close())
        header.pack_end(close_button)
        toolbar.add_top_bar(header)
        view = Gtk.TextView()
        view.set_editable(False)
        view.set_cursor_visible(False)
        view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        view.set_monospace(True)
        view.set_left_margin(14)
        view.set_right_margin(14)
        view.set_top_margin(12)
        view.set_bottom_margin(12)
        view.add_css_class("ff-doctor-text")
        view.get_buffer().set_text(text)
        scroll = Gtk.ScrolledWindow()
        self.scroll = scroll
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_hexpand(True)
        scroll.set_vexpand(True)
        scroll.set_child(view)
        toolbar.set_content(scroll)
        self.set_child(toolbar)
        self.present(parent)


class SettingsWindow(Adw.PreferencesWindow):
    def __init__(self, parent_window, prefs, on_config_changed, on_closed):
        super().__init__()
        self.parent_window = parent_window
        self.prefs = prefs
        self.on_config_changed = on_config_changed
        self.on_closed = on_closed
        self.set_title("Settings")
        self.set_transient_for(parent_window)
        self.set_modal(False)
        self.set_default_size(840, 700)
        self.set_search_enabled(False)
        self.pages = {}
        self.model_timer = 0
        self.language_timer = 0
        self.prefs_timer = 0
        self.loading = False
        self.test_busy = False
        self.voice_busy = False
        self.voice_proc = None
        self.voice_download_error = ""
        self.voice_check_cache: dict[str, bool] = {}
        self.model_value = ""
        self.model_popover = None
        self.model_search = None
        self.model_list = None
        self.model_hint = None
        self.model_rows: list[Gtk.ListBoxRow] = []
        self.model_matches: list[str] = []
        self.model_catalog: dict[str, list[dict]] = {}
        self.model_catalog_error: dict[str, str] = {}
        self.model_catalog_busy: set[str] = set()
        try:
            self.cfg = desktop.load_raw_config()
            self.config_error = None
        except desktop.DesktopError as exc:
            self.cfg = {}
            self.config_error = str(exc)
        self._build_models_page()
        self._build_voice_page()
        self._build_general_page()
        self._refresh_key_ui()
        self._refresh_voice_ui()
        self.connect("close-request", self._on_close)

    def _toast(self, message: str) -> None:
        toast = Adw.Toast.new(message)
        toast.set_timeout(3)
        self.add_toast(toast)

    def _save_config(self, updates: dict) -> bool:
        try:
            desktop.update_config(updates)
        except desktop.DesktopError as exc:
            self._toast(f"Could not save settings: {exc}")
            return False
        for key, value in updates.items():
            if value is None:
                self.cfg.pop(key, None)
            else:
                self.cfg[key] = value
        if self.on_config_changed:
            self.on_config_changed()
        return True

    def _current_provider(self) -> dict:
        idx = self.provider_row.get_selected()
        if idx == Gtk.INVALID_LIST_POSITION or idx >= len(desktop.PROVIDERS):
            return desktop.PROVIDERS[0]
        return desktop.PROVIDERS[idx]

    def _current_spec(self) -> str:
        provider = self._current_provider()
        model = self.model_value.strip() or provider["default_model"]
        return desktop.provider_spec(provider["vendor"], model)

    def _set_model_value(self, value: str) -> None:
        self.model_value = value.strip()
        if hasattr(self, "model_value_label"):
            self.model_value_label.set_text(self.model_value or "Choose model")

    def _build_models_page(self) -> None:
        page = Adw.PreferencesPage(title="Models", icon_name="emblem-system-symbolic")
        self.pages["models"] = page

        raw_spec = self.cfg.get("provider", "openrouter:google/gemini-3.1-flash-lite")
        vendor, model = desktop.split_spec(str(raw_spec))
        preset = desktop.provider_for(vendor)
        if preset is not None:
            index = next(i for i, p in enumerate(desktop.PROVIDERS) if p["vendor"] == preset["vendor"])
        else:
            index = 0

        model_group = Adw.PreferencesGroup(
            title="Model",
            description="Screenshots and requests go to this model while a run is active. The safety checker stays offline.",
        )
        self.provider_row = Adw.ComboRow(title="Provider")
        self.provider_row.set_model(Gtk.StringList.new([p["name"] for p in desktop.PROVIDERS]))
        self.loading = True
        self.provider_row.set_selected(index)
        self.model_row = Adw.ActionRow(title="Model")
        self.model_row.set_activatable(True)
        self.model_row.set_tooltip_text("Search and choose a model")
        preset_default = desktop.PROVIDERS[index]["default_model"]
        self._set_model_value(model or preset_default)
        model_suffix = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        model_suffix.set_valign(Gtk.Align.CENTER)
        self.model_value_label = Gtk.Label(label=self.model_value)
        self.model_value_label.add_css_class("ff-hint")
        self.model_value_label.set_max_width_chars(42)
        self.model_value_label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        model_suffix.append(self.model_value_label)
        model_suffix.append(Gtk.Image.new_from_icon_name("pan-down-symbolic"))
        self.model_row.add_suffix(model_suffix)
        self.model_row.connect("activated", self._on_model_row_activated)
        self.loading = False
        self.provider_row.connect("notify::selected", self._on_provider_selected)
        model_group.add(self.provider_row)
        model_group.add(self.model_row)
        page.add(model_group)

        key_group = Adw.PreferencesGroup(title="API key")
        self.key_group = key_group
        self.key_status_row = Adw.ActionRow(title="Key status")
        self.key_icon = Gtk.Image()
        self.key_status_row.add_prefix(self.key_icon)
        self.remove_key_button = Gtk.Button.new_with_label("Remove")
        self.remove_key_button.add_css_class("flat")
        self.remove_key_button.set_valign(Gtk.Align.CENTER)
        self.remove_key_button.connect("clicked", self._on_remove_key)
        self.key_status_row.add_suffix(self.remove_key_button)
        key_group.add(self.key_status_row)

        self.no_key_row = Adw.ActionRow(title="No API key needed")
        self.no_key_icon = Gtk.Image.new_from_icon_name("object-select-symbolic")
        self.no_key_row.add_prefix(self.no_key_icon)
        key_group.add(self.no_key_row)

        self.key_row = Adw.PreferencesRow()
        self.key_row.set_activatable(False)
        key_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        key_box.set_margin_top(10)
        key_box.set_margin_bottom(12)
        key_box.set_margin_start(12)
        key_box.set_margin_end(12)
        self.key_title = Gtk.Label(xalign=0)
        self.key_title.add_css_class("ff-row-title")
        self.key_hint = Gtk.Label(xalign=0)
        self.key_hint.set_wrap(True)
        self.key_hint.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.key_hint.set_hexpand(True)
        self.key_hint.set_max_width_chars(64)
        self.key_hint.add_css_class("ff-hint")
        key_line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.key_entry = Gtk.PasswordEntry()
        self.key_entry.set_show_peek_icon(True)
        self.key_entry.set_hexpand(True)
        self.key_entry.update_property([Gtk.AccessibleProperty.LABEL], ["API key"])
        self.key_entry.connect("notify::text", self._on_key_entry_changed)
        self.key_entry.connect("activate", lambda *_: self._on_save_key())
        self.save_key_button = Gtk.Button.new_with_label("Save key")
        self.save_key_button.add_css_class("suggested-action")
        self.save_key_button.connect("clicked", lambda *_: self._on_save_key())
        self.save_key_button.set_sensitive(False)
        key_line.append(self.key_entry)
        key_line.append(self.save_key_button)
        key_box.append(self.key_title)
        key_box.append(self.key_hint)
        key_box.append(key_line)
        self.key_row.set_child(key_box)
        key_group.add(self.key_row)
        page.add(key_group)

        check_group = Adw.PreferencesGroup(title="Check")
        self.test_row = Adw.ActionRow(
            title="Test the model",
            subtitle="Sends a tiny request to check the key and the model name.",
        )
        self.test_spinner = Gtk.Spinner()
        self.test_spinner.set_valign(Gtk.Align.CENTER)
        self.test_spinner.set_visible(False)
        self.test_row.add_prefix(self.test_spinner)
        self.test_button = Gtk.Button.new_with_label("Test")
        self.test_button.set_valign(Gtk.Align.CENTER)
        self.test_button.connect("clicked", lambda *_: self._on_test_model())
        self.test_row.add_suffix(self.test_button)
        check_group.add(self.test_row)
        page.add(check_group)

        self.add(page)

    def _on_provider_selected(self, row, _pspec) -> None:
        if self.loading:
            return
        idx = row.get_selected()
        if idx == Gtk.INVALID_LIST_POSITION or idx >= len(desktop.PROVIDERS):
            return
        if self.model_timer:
            GLib.source_remove(self.model_timer)
            self.model_timer = 0
        provider = desktop.PROVIDERS[idx]
        self._set_model_value(provider["default_model"])
        spec = desktop.provider_spec(provider["vendor"], provider["default_model"])
        self._save_config({"provider": spec})
        self.key_entry.set_text("")
        self.test_row.set_subtitle("Sends a tiny request to check the key and the model name.")
        self.test_row.set_tooltip_text("")
        if self.model_popover is not None and self.model_popover.get_visible():
            self._refresh_model_list()
            self._maybe_fetch_catalog(provider["vendor"])
        self._refresh_key_ui()

    def _save_model_timer(self):
        self.model_timer = 0
        self._save_model_now()
        return False

    def _save_model_now(self) -> None:
        if self.model_timer:
            GLib.source_remove(self.model_timer)
            self.model_timer = 0
        spec = self._current_spec()
        if self.cfg.get("provider") != spec:
            self._save_config({"provider": spec})
        self.test_row.set_subtitle("Sends a tiny request to check the key and the model name.")
        self.test_row.set_tooltip_text("")
        self._refresh_key_ui()

    def _ensure_model_popover(self) -> None:
        if self.model_popover is not None:
            return
        popover = Gtk.Popover()
        popover.set_parent(self.model_row)
        popover.set_has_arrow(True)
        popover.set_position(Gtk.PositionType.BOTTOM)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)
        box.set_size_request(460, -1)
        self.model_search = Gtk.SearchEntry()
        self.model_search.add_css_class("ff-search")
        self.model_search.set_placeholder_text("Search models")
        self.model_search.set_hexpand(True)
        self.model_search.update_property([Gtk.AccessibleProperty.LABEL], ["Search models"])
        self.model_search.connect("search-changed", lambda *_: self._refresh_model_list())
        self.model_search.connect("activate", lambda *_: self._on_model_search_activate())
        keys = Gtk.EventControllerKey.new()
        keys.connect("key-pressed", self._on_model_search_key)
        self.model_search.add_controller(keys)
        box.append(self.model_search)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_min_content_height(220)
        scroll.set_max_content_height(300)
        scroll.set_propagate_natural_height(False)
        self.model_list = Gtk.ListBox()
        self.model_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.model_list.set_activate_on_single_click(True)
        self.model_list.connect("row-activated", self._on_model_list_activated)
        scroll.set_child(self.model_list)
        box.append(scroll)
        self.model_hint = Gtk.Label(xalign=0)
        self.model_hint.add_css_class("ff-hint")
        self.model_hint.set_wrap(True)
        self.model_hint.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        box.append(self.model_hint)
        popover.set_child(box)
        self.model_popover = popover

    def _on_model_row_activated(self, *_args) -> None:
        self._ensure_model_popover()
        self.model_search.set_text("")
        self._refresh_model_list()
        self.model_popover.popup()
        self.model_search.grab_focus()
        self._maybe_fetch_catalog(self._current_provider()["vendor"])

    def _on_model_search_key(self, _controller, keyval, _keycode, _state) -> bool:
        rows = [r for r in self.model_rows if r.get_visible() and r.get_sensitive()]
        if not rows:
            return False
        selected = self.model_list.get_selected_row()
        current = rows.index(selected) if selected in rows else -1
        if keyval == Gdk.KEY_Down:
            self.model_list.select_row(rows[min(current + 1, len(rows) - 1)])
            return True
        if keyval == Gdk.KEY_Up:
            self.model_list.select_row(rows[max(current - 1, 0)])
            return True
        if keyval == Gdk.KEY_Escape and self.model_popover is not None:
            self.model_popover.popdown()
            return True
        return False

    def _on_model_search_activate(self) -> None:
        if self.model_list is None:
            return
        selected = self.model_list.get_selected_row()
        if selected is not None and getattr(selected, "model_id", None):
            self._choose_model(selected.model_id)
            return
        rows = [r for r in self.model_rows if r.get_visible() and getattr(r, "model_id", None)]
        if rows:
            self._choose_model(rows[0].model_id)

    def _on_model_list_activated(self, _listbox, row) -> None:
        model_id = getattr(row, "model_id", None)
        if model_id:
            self._choose_model(model_id)

    def _choose_model(self, model_id: str) -> None:
        model_id = model_id.strip()
        if not model_id:
            return
        self._set_model_value(model_id)
        if self.model_popover is not None:
            self.model_popover.popdown()
        self._save_model_now()
        self._toast(f"Model set to {model_id}")

    def _model_entries(self, vendor: str) -> list[dict]:
        entries: list[dict] = []
        seen: set[str] = set()
        for model_id in desktop.model_choices(vendor):
            entries.append({"id": model_id, "name": "", "tested": False})
            seen.add(model_id)
        for item in self.model_catalog.get(vendor, []):
            model_id = str(item.get("id") or "").strip()
            if not model_id or model_id in seen:
                continue
            seen.add(model_id)
            entries.append(
                {
                    "id": model_id,
                    "name": str(item.get("name") or ""),
                    "tested": bool(item.get("tested")),
                }
            )
        return entries

    def _refresh_model_list(self) -> None:
        if self.model_list is None or self.model_search is None:
            return
        vendor = self._current_provider()["vendor"]
        query = self.model_search.get_text().strip()
        needle = query.lower()
        entries = self._model_entries(vendor)
        matches = [
            item for item in entries if not needle or needle in item["id"].lower() or needle in item["name"].lower()
        ]
        custom = bool(needle) and not any(item["id"].lower() == needle for item in entries)
        self.model_list.remove_all()
        self.model_rows = []
        self.model_matches = []

        def add_row(model_id: str, title: str, subtitle: str = "") -> None:
            row = Gtk.ListBoxRow()
            row.add_css_class("ff-model-row")
            row.model_id = model_id
            content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            content.set_margin_top(7)
            content.set_margin_bottom(7)
            content.set_margin_start(10)
            content.set_margin_end(10)
            main = Gtk.Label(label=title, xalign=0)
            main.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
            main.add_css_class("ff-row-title")
            content.append(main)
            if subtitle:
                sub = Gtk.Label(label=subtitle, xalign=0)
                sub.set_ellipsize(Pango.EllipsizeMode.END)
                sub.add_css_class("ff-hint")
                content.append(sub)
            row.set_child(content)
            row.update_property([Gtk.AccessibleProperty.LABEL], [f"Model {title}"])
            self.model_list.append(row)
            self.model_rows.append(row)
            self.model_matches.append(model_id)

        for item in matches:
            subtitle = item["name"]
            if item["tested"]:
                subtitle = (subtitle + " · " if subtitle else "") + "tested with Freefall"
            if item["name"] or item["tested"]:
                add_row(item["id"], item["id"], subtitle)
            else:
                add_row(item["id"], item["id"])
        if custom:
            add_row(query, f'Use "{query}"', "Custom model ID")
        if not self.model_rows:
            empty = Gtk.ListBoxRow()
            empty.set_activatable(False)
            label = Gtk.Label(label="No models match that search.", xalign=0)
            label.add_css_class("ff-hint")
            label.set_margin_top(12)
            label.set_margin_bottom(12)
            label.set_margin_start(10)
            label.set_margin_end(10)
            empty.set_child(label)
            self.model_list.append(empty)
        if vendor in self.model_catalog_busy:
            hint = "Loading models from OpenRouter..."
        elif vendor in self.model_catalog_error and vendor not in self.model_catalog:
            hint = f"Showing built-in models. Live list unavailable: {self.model_catalog_error[vendor]}"
        elif vendor == "openrouter" and vendor in self.model_catalog:
            hint = f"{len(matches)} matching of {len(entries)} OpenRouter models. Type a name or press Enter for a custom ID."
        else:
            hint = "Type to filter. Press Enter to use the first match or a custom model ID."
        self.model_hint.set_text(hint)

    def _maybe_fetch_catalog(self, vendor: str) -> None:
        if vendor != "openrouter":
            return
        if vendor in self.model_catalog or vendor in self.model_catalog_busy:
            return
        self.model_catalog_busy.add(vendor)
        self._refresh_model_list()

        def worker():
            data = None
            error = ""
            try:
                proc = subprocess.run(
                    [
                        str(VENV_PY),
                        "-m",
                        "freefall.cli",
                        "models",
                        "--provider",
                        vendor,
                        "--vision",
                        "--tools",
                        "--json",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=25,
                    cwd=str(ROOT),
                    env=child_env(),
                )
                if proc.returncode == 0:
                    data = json.loads(proc.stdout or "{}").get("models")
                else:
                    detail = (proc.stderr or proc.stdout or "").strip().splitlines()
                    error = detail[-1] if detail else f"exit {proc.returncode}"
            except (OSError, subprocess.SubprocessError, ValueError) as exc:
                error = str(exc)
            GLib.idle_add(self._on_catalog_loaded, vendor, data, error)

        threading.Thread(target=worker, daemon=True).start()

    def _on_catalog_loaded(self, vendor: str, data, error: str):
        self.model_catalog_busy.discard(vendor)
        if isinstance(data, list):
            self.model_catalog[vendor] = [m for m in data if isinstance(m, dict)]
            self.model_catalog_error.pop(vendor, None)
        else:
            self.model_catalog_error[vendor] = redact_ui(error or "no answer")
        if self.model_popover is not None and self.model_popover.get_visible():
            self._refresh_model_list()
        return False

    def _refresh_key_ui(self) -> None:
        if self.config_error:
            self.key_group.set_visible(True)
            self.key_status_row.set_visible(True)
            self.no_key_row.set_visible(False)
            self.key_row.set_visible(False)
            self.key_status_row.set_title("Config file needs a fix")
            self.key_status_row.set_subtitle(self.config_error)
            self.key_icon.set_from_icon_name("dialog-warning-symbolic")
            self.remove_key_button.set_visible(False)
            return
        provider = self._current_provider()
        try:
            info = desktop.key_info(provider["vendor"])
        except desktop.DesktopError as exc:
            self.current_key_info = {
                "needed": True,
                "ready": False,
                "state": "error",
                "env": provider["env"],
                "source": None,
            }
            self.key_group.set_visible(True)
            self.key_status_row.set_visible(True)
            self.no_key_row.set_visible(False)
            self.key_row.set_visible(False)
            self.key_status_row.set_title("Saved keys file needs a fix")
            self.key_status_row.set_subtitle(str(exc))
            self.key_icon.set_from_icon_name("dialog-warning-symbolic")
            self.remove_key_button.set_visible(False)
            return
        self.current_key_info = info
        self.key_group.set_visible(True)
        if not info["needed"]:
            self.key_status_row.set_visible(False)
            self.key_row.set_visible(False)
            self.no_key_row.set_visible(True)
            self.no_key_row.set_title("No API key needed")
            self.no_key_row.set_subtitle(provider["key_hint"])
            return
        self.no_key_row.set_visible(False)
        self.key_status_row.set_visible(True)
        self.key_row.set_visible(True)
        self.key_status_row.set_title(f"{provider['name']} key")
        if info["state"] == "saved":
            self.key_icon.set_from_icon_name("object-select-symbolic")
            self.key_icon.remove_css_class("ff-dot-warn")
            subtitle = f"Saved for Freefall as {info['env']}. It is used on your next run."
            self.key_entry.set_property("placeholder-text", "Paste a new key to replace it")
            self.remove_key_button.set_visible(True)
        elif info["state"] == "env":
            self.key_icon.set_from_icon_name("object-select-symbolic")
            subtitle = f"Using ${info['env']} from your environment. Save a key here to override it in Freefall."
            self.key_entry.set_property("placeholder-text", "Paste a key to save it for Freefall")
            self.remove_key_button.set_visible(False)
        elif info["state"] == "opencode":
            self.key_icon.set_from_icon_name("object-select-symbolic")
            subtitle = "Using your OpenRouter key from opencode. Save a key here to use a different one in Freefall."
            self.key_entry.set_property("placeholder-text", "Paste a key to save it for Freefall")
            self.remove_key_button.set_visible(False)
        else:
            self.key_icon.set_from_icon_name("dialog-warning-symbolic")
            subtitle = f"No key yet. {provider['key_hint']}."
            self.key_entry.set_property("placeholder-text", "Paste your key")
            self.remove_key_button.set_visible(False)
        self.key_status_row.set_subtitle(subtitle)
        self.key_title.set_text(f"API key for {provider['name']}")
        self.key_hint.set_text(
            f"{provider['key_hint']}. Saved keys live in ~/.config/freefall/keys.toml with owner-only permissions."
        )
        self.save_key_button.set_sensitive(bool(self.key_entry.get_text().strip()))

    def _on_key_entry_changed(self, _entry, _pspec) -> None:
        self.save_key_button.set_sensitive(bool(self.key_entry.get_text().strip()))

    def _on_save_key(self) -> None:
        provider = self._current_provider()
        env = provider["env"]
        if not env:
            return
        value = self.key_entry.get_text()
        try:
            desktop.save_key(env, value)
        except desktop.DesktopError as exc:
            self._toast(str(exc))
            return
        self.key_entry.set_text("")
        self._toast(f"{provider['name']} key saved")
        self._refresh_key_ui()
        if self.on_config_changed:
            self.on_config_changed()

    def _on_remove_key(self) -> None:
        provider = self._current_provider()
        env = provider["env"]
        if not env:
            return
        try:
            desktop.remove_key(env)
        except desktop.DesktopError as exc:
            self._toast(str(exc))
            return
        self._toast(f"Saved {provider['name']} key removed")
        self._refresh_key_ui()
        if self.on_config_changed:
            self.on_config_changed()

    def _on_test_model(self) -> None:
        if self.test_busy:
            return
        self._save_model_now()
        spec = self._current_spec()
        self.test_busy = True
        self.test_button.set_sensitive(False)
        self.test_spinner.set_visible(True)
        self.test_spinner.start()
        self.test_row.set_subtitle("Sending a small request...")
        self.test_row.set_tooltip_text("")

        def worker():
            try:
                proc = subprocess.run(
                    [str(LAUNCHER), "doctor", "--ping", "--ping-spec", spec],
                    capture_output=True,
                    text=True,
                    timeout=90,
                    cwd=str(ROOT),
                    env=child_env(),
                )
                output = (proc.stdout or "") + (proc.stderr or "")
                code = proc.returncode
            except (OSError, subprocess.SubprocessError) as exc:
                output = str(exc)
                code = 1
            GLib.idle_add(self._on_test_done, spec, output, code)

        threading.Thread(target=worker, daemon=True).start()

    def _on_test_done(self, spec: str, output: str, code: int):
        self.test_busy = False
        self.test_spinner.stop()
        self.test_spinner.set_visible(False)
        self.test_button.set_sensitive(True)
        message = ""
        for line in output.splitlines():
            stripped = line.strip()
            if stripped.startswith(spec + " "):
                message = stripped[len(spec) :].strip()
                break
        if not message:
            lines = [line.strip() for line in output.splitlines() if line.strip()]
            message = lines[-1] if lines else f"Check exited with code {code}."
        message = redact_ui(message)
        if message.startswith("ok"):
            self.test_row.set_subtitle(f"Connected. {message}")
            self._toast("Model replied")
        else:
            self.test_row.set_subtitle(f"Could not connect. {message}")
            self._toast("Model check failed")
        self.test_row.set_tooltip_text(message)
        return False

    def _build_voice_page(self) -> None:
        page = Adw.PreferencesPage(title="Voice", icon_name="audio-input-microphone-symbolic")
        self.pages["voice"] = page
        group = Adw.PreferencesGroup(
            title="Speech to text",
            description="Talk records from your default microphone and stops when you pause. On-device models keep audio on this computer.",
        )
        specs = [spec for spec, _label in desktop.STT_OPTIONS]
        labels = [label for _spec, label in desktop.STT_OPTIONS]
        configured = str(self.cfg.get("stt", "whisper:small"))
        if configured not in specs:
            specs.append(configured)
            labels.append(f"Custom: {configured}")
        self.stt_specs = specs
        self.stt_row = Adw.ComboRow(title="Engine")
        self.stt_row.set_model(Gtk.StringList.new(labels))
        self.loading = True
        self.stt_row.set_selected(specs.index(configured))
        self.loading = False
        self.stt_row.connect("notify::selected", self._on_stt_selected)
        group.add(self.stt_row)
        self.voice_status_row = Adw.ActionRow(title="Model status")
        self.voice_spinner = Gtk.Spinner()
        self.voice_spinner.set_valign(Gtk.Align.CENTER)
        self.voice_spinner.set_visible(False)
        self.voice_status_row.add_prefix(self.voice_spinner)
        self.voice_action_button = Gtk.Button.new_with_label("Download")
        self.voice_action_button.set_valign(Gtk.Align.CENTER)
        self.voice_action_button.connect("clicked", lambda *_: self._on_voice_action())
        self.voice_status_row.add_suffix(self.voice_action_button)
        group.add(self.voice_status_row)
        page.add(group)

        lang_group = Adw.PreferencesGroup(
            title="Spoken language",
            description="Leave empty to detect the language. Or enter a code like en, es, or fr.",
        )
        self.lang_row = Adw.EntryRow(title="Language")
        self.loading = True
        self.lang_row.set_text(str(self.cfg.get("stt_language", "") or ""))
        self.loading = False
        self.lang_row.connect("notify::text", self._on_language_text)
        lang_group.add(self.lang_row)
        page.add(lang_group)

        tips_group = Adw.PreferencesGroup(title="Microphone")
        tips = Adw.ActionRow(
            title="Speak normally, then pause",
            subtitle="A short pause ends the recording. If nothing is heard, check your default PipeWire input device.",
        )
        tips_group.add(tips)
        page.add(tips_group)
        self.add(page)

    def _on_stt_selected(self, row, _pspec) -> None:
        if self.loading:
            return
        idx = row.get_selected()
        if idx == Gtk.INVALID_LIST_POSITION or idx >= len(self.stt_specs):
            return
        spec = self.stt_specs[idx]
        if self.cfg.get("stt") != spec:
            self._save_config({"stt": spec})
        self._refresh_voice_ui()

    def _on_language_text(self, _row, _pspec) -> None:
        if self.loading:
            return
        if self.language_timer:
            GLib.source_remove(self.language_timer)
        self.language_timer = GLib.timeout_add(350, self._save_language_timer)

    def _save_language_timer(self):
        self.language_timer = 0
        self._save_language_now()
        return False

    def _save_language_now(self) -> None:
        if self.language_timer:
            GLib.source_remove(self.language_timer)
            self.language_timer = 0
        value = self.lang_row.get_text().strip().lower()
        if (self.cfg.get("stt_language") or "") != value:
            self._save_config({"stt_language": value})

    def _refresh_voice_ui(self) -> None:
        idx = self.stt_row.get_selected()
        if idx == Gtk.INVALID_LIST_POSITION or idx >= len(self.stt_specs):
            idx = 0
        spec = self.stt_specs[idx]
        self.voice_current_spec = spec
        vendor = spec.partition(":")[0].lower()
        self.voice_local = vendor in ("whisper", "parakeet", "canary")
        self.voice_action_button.set_visible(False)
        self.voice_download_error = ""
        if self.voice_local:
            ready = self.voice_check_cache.get(spec)
            if ready is None:
                ready = speech_ready(spec)
                self.voice_check_cache[spec] = ready
            self.voice_status_row.set_title(f"On-device model ({spec})")
            if ready:
                self.voice_status_row.set_subtitle("Downloaded and ready. Audio stays on this computer.")
            else:
                self.voice_status_row.set_subtitle("Not downloaded yet. Download it once to use this engine.")
                self.voice_action_button.set_label("Download")
                self.voice_action_button.set_visible(True)
                self.voice_action_button.set_sensitive(not self.voice_busy)
        elif spec == "whisper-local":
            self.voice_status_row.set_title("Local Whisper server")
            self.voice_status_row.set_subtitle("Sends audio only to http://127.0.0.1:8178 on this computer.")
        else:
            key = desktop.key_info("openai")
            self.voice_status_row.set_title("Cloud transcription")
            if key["ready"]:
                self.voice_status_row.set_subtitle(f"Uses OPENAI_API_KEY ({key['source']}). Audio goes to OpenAI.")
            else:
                self.voice_status_row.set_subtitle("Needs OPENAI_API_KEY. Add an OpenAI key under Models first.")
        self.voice_action_button.set_sensitive(not self.voice_busy)

    def _on_voice_action(self) -> None:
        if self.voice_busy or not self.voice_local:
            return
        spec = self.voice_current_spec
        self.voice_busy = True
        self.voice_download_error = ""
        self.voice_action_button.set_sensitive(False)
        self.voice_spinner.set_visible(True)
        self.voice_spinner.start()
        self.voice_status_row.set_subtitle("Starting download...")
        try:
            proc = subprocess.Popen(
                [str(VENV_PY), "-m", "freefall.cli", "speech-model", "install", spec],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                start_new_session=True,
                cwd=str(ROOT),
                env=child_env(),
            )
        except OSError as exc:
            self.voice_busy = False
            self.voice_spinner.stop()
            self.voice_spinner.set_visible(False)
            self.voice_status_row.set_subtitle(f"Could not start the download: {exc}")
            self._refresh_voice_ui()
            return
        self.voice_proc = proc

        def worker():
            try:
                for line in proc.stdout:
                    GLib.idle_add(self._on_voice_download_line, line, spec)
                code = proc.wait()
            except Exception as exc:
                self.voice_download_error = str(exc)
                code = 1
            GLib.idle_add(self._on_voice_download_done, code, spec)

        threading.Thread(target=worker, daemon=True).start()

    def _on_voice_download_line(self, line: str, spec: str):
        clean = (line or "").strip()
        if not clean or spec != self.voice_current_spec:
            return False
        if clean.startswith("progress "):
            try:
                value = int(float(clean.split()[1]) * 100)
            except (ValueError, IndexError):
                value = 0
            self.voice_status_row.set_subtitle(f"Downloading... {value}%")
        elif clean.startswith("error "):
            self.voice_download_error = clean[6:].strip()
        elif clean == "ready":
            self.voice_status_row.set_subtitle("Finishing...")
        return False

    def _on_voice_download_done(self, code: int, spec: str):
        self.voice_busy = False
        self.voice_proc = None
        self.voice_spinner.stop()
        self.voice_spinner.set_visible(False)
        self.voice_check_cache.pop(spec, None)
        if code == 0:
            self.voice_check_cache[spec] = True
            self._toast(f"{spec} downloaded")
            self._refresh_voice_ui()
        else:
            self._refresh_voice_ui()
            detail = redact_ui(self.voice_download_error or "check your connection and try again")
            self.voice_status_row.set_subtitle(f"Download failed: {detail}")
            self._toast("Download failed")
        return False

    def _build_general_page(self) -> None:
        page = Adw.PreferencesPage(title="General", icon_name="preferences-other-symbolic")
        self.pages["general"] = page

        run_group = Adw.PreferencesGroup(title="Runs")
        self.time_row = Adw.SpinRow()
        adjustment = Gtk.Adjustment(
            value=float(self.prefs.get("seconds", 60)),
            lower=5,
            upper=600,
            step_increment=5,
            page_increment=30,
            page_size=0,
        )
        self.time_row.set_adjustment(adjustment)
        self.time_row.set_climb_rate(1)
        self.time_row.set_digits(0)
        self.time_row.set_numeric(True)
        self.time_row.set_title("Time limit")
        self.time_row.set_subtitle("Seconds before a run stops on its own.")
        self.time_row.set_value(float(self.prefs.get("seconds", 60)))
        self.time_row.connect("notify::value", self._on_time_changed)
        run_group.add(self.time_row)
        page.add(run_group)

        setup_group = Adw.PreferencesGroup(title="Setup")
        self.doctor_row = Adw.ActionRow(
            title="Check Freefall setup",
            subtitle="Keys, model, speech model, screen capture, and stop shortcut.",
        )
        self.doctor_spinner = Gtk.Spinner()
        self.doctor_spinner.set_valign(Gtk.Align.CENTER)
        self.doctor_spinner.set_visible(False)
        self.doctor_row.add_prefix(self.doctor_spinner)
        self.doctor_button = Gtk.Button.new_with_label("Run doctor")
        self.doctor_button.set_valign(Gtk.Align.CENTER)
        self.doctor_button.connect("clicked", lambda *_: self._on_doctor())
        self.doctor_row.add_suffix(self.doctor_button)
        setup_group.add(self.doctor_row)
        stop_row = Adw.ActionRow(
            title="Stop a run from anywhere",
            subtitle="SUPER + SHIFT + Escape in Hyprland. The bind lives in ~/.config/hypr/freefall-binds.lua.",
        )
        setup_group.add(stop_row)
        talk_row = Adw.ActionRow(
            title="Talk from anywhere",
            subtitle="SUPER + SHIFT + Space starts or stops continuous voice in Hyprland.",
        )
        setup_group.add(talk_row)
        page.add(setup_group)

        about_group = Adw.PreferencesGroup(title="About")
        about_row = Adw.ActionRow(
            title="Freefall 0.2",
            subtitle="Linux preview. Screen capture through the ScreenCast portal, accessibility through AT-SPI, and a local brain on 127.0.0.1:8765.",
        )
        about_row.set_subtitle_selectable(False)
        about_group.add(about_row)
        page.add(about_group)
        self.add(page)

    def _on_time_changed(self, row, _pspec) -> None:
        if self.loading:
            return
        seconds = max(5, min(600, int(round(row.get_value()))))
        if self.prefs.get("seconds") != seconds:
            self.prefs["seconds"] = seconds
            try:
                desktop.save_gui_prefs(self.prefs)
            except OSError:
                pass

    def _on_doctor(self) -> None:
        if hasattr(self, "doctor_busy") and self.doctor_busy:
            return
        self.doctor_busy = True
        self.doctor_button.set_sensitive(False)
        self.doctor_spinner.set_visible(True)
        self.doctor_spinner.start()
        self.doctor_row.set_subtitle("Running checks...")

        def worker():
            try:
                proc = subprocess.run(
                    [str(LAUNCHER), "doctor"],
                    capture_output=True,
                    text=True,
                    timeout=90,
                    cwd=str(ROOT),
                    env=child_env(),
                )
                output = (proc.stdout or "") + (proc.stderr or "")
                code = proc.returncode
            except (OSError, subprocess.SubprocessError) as exc:
                output = str(exc)
                code = 1
            GLib.idle_add(self._on_doctor_done, output, code)

        threading.Thread(target=worker, daemon=True).start()

    def _on_doctor_done(self, output: str, code: int):
        self.doctor_busy = False
        self.doctor_spinner.stop()
        self.doctor_spinner.set_visible(False)
        self.doctor_button.set_sensitive(True)
        self.doctor_row.set_subtitle("Keys, model, speech model, screen capture, and stop shortcut.")
        text = redact_ui(output) or f"Doctor exited with code {code}."
        OutputDialog(self.parent_window, "Freefall doctor", text)
        return False

    def _on_close(self, _window):
        if self.model_timer:
            GLib.source_remove(self.model_timer)
            self.model_timer = 0
            self._save_model_now()
        if self.language_timer:
            GLib.source_remove(self.language_timer)
            self.language_timer = 0
        self._save_language_now()
        proc = self.voice_proc
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                pass
        if self.on_closed:
            self.on_closed()
        return False


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Freefall")
        self.set_default_size(900, 760)
        self.set_size_request(680, 560)
        self.add_css_class("ff-window")
        self.app = app
        self.prefs = desktop.load_gui_prefs()
        self.drive_consent = bool(self.prefs.get("drive_consent", False))
        self.mode = self.prefs.get("mode", "dry-run")
        if self.mode not in MODE_ORDER or (self.mode == "drive" and not self.drive_consent):
            self.mode = "dry-run"
        self.phase = "idle"
        self.current_proc = None
        self.cancel_requested = False
        self.active_mode = None
        self.tmp_wav = None
        self.continuous = False
        self.continuous_timer = 0
        self.session_stopped = False
        self.syncing_continuous = False
        self.settings_window = None
        self.model_ready = False
        self.is_demo = False
        self.provider_display = "OpenRouter"
        self.config_error = None
        self.status_action = "models"
        self.prefs_timer = 0
        self.mode_buttons = {}
        self._build_ui()
        self._set_mode(self.mode, save=False)
        self.refresh_state()
        self.connect("close-request", self._on_close)

    def _build_ui(self) -> None:
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        title_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=9)
        title_box.set_halign(Gtk.Align.CENTER)
        title_box.set_valign(Gtk.Align.CENTER)
        icon = Gtk.Image.new_from_file(str(ROOT / "clients" / "linux" / "packaging" / "freefall.svg"))
        icon.set_pixel_size(22)
        self.window_title = Adw.WindowTitle(title="Freefall", subtitle="Linux preview")
        title_box.append(icon)
        title_box.append(self.window_title)
        header.set_title_widget(title_box)
        settings_button = Gtk.Button()
        settings_button.set_child(icon_label("emblem-system-symbolic", "Settings"))
        settings_button.set_tooltip_text("Model, API keys, voice, and setup")
        settings_button.connect("clicked", lambda *_: self.open_settings("models"))
        header.pack_end(settings_button)
        toolbar.add_top_bar(header)

        scroll = Gtk.ScrolledWindow()
        self.scroll = scroll
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_hexpand(True)
        scroll.set_vexpand(True)
        scroll.add_css_class("ff-log-scroll")
        clamp = Adw.Clamp()
        clamp.set_maximum_size(780)
        clamp.set_tightening_threshold(560)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        content.set_margin_top(20)
        content.set_margin_bottom(24)
        content.set_margin_start(24)
        content.set_margin_end(24)
        clamp.set_child(content)
        scroll.set_child(clamp)
        toolbar.set_content(scroll)
        self.set_content(toolbar)

        self.status_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.status_card.add_css_class("ff-status-card")
        self.status_card.set_margin_top(2)
        self.status_card.set_margin_bottom(2)
        inner_status = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        inner_status.set_margin_top(12)
        inner_status.set_margin_bottom(12)
        inner_status.set_margin_start(16)
        inner_status.set_margin_end(16)
        self.status_card.append(inner_status)
        self.status_dot = Gtk.Box()
        self.status_dot.set_size_request(9, 9)
        self.status_dot.set_valign(Gtk.Align.CENTER)
        self.status_dot.add_css_class("ff-dot")
        status_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        status_text.set_hexpand(True)
        self.status_title = Gtk.Label(xalign=0)
        self.status_title.add_css_class("ff-status-title")
        self.status_title.set_ellipsize(3)
        self.status_sub = Gtk.Label(xalign=0)
        self.status_sub.set_wrap(True)
        self.status_sub.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.status_sub.add_css_class("ff-hint")
        status_text.append(self.status_title)
        status_text.append(self.status_sub)
        inner_status.append(self.status_dot)
        inner_status.append(status_text)
        self.status_button = Gtk.Button.new_with_label("Models")
        self.status_button.add_css_class("ff-chip")
        self.status_button.set_valign(Gtk.Align.CENTER)
        self.status_button.connect("clicked", lambda *_: self._on_status_action())
        inner_status.append(self.status_button)
        content.append(self.status_card)

        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        hero.set_margin_top(2)
        hero_title = Gtk.Label(label="Ask Freefall to do something on your screen.", xalign=0)
        hero_title.add_css_class("ff-hero-title")
        hero_title.set_wrap(True)
        hero_title.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        hero_sub = Gtk.Label(
            label="It looks at your screen, plans the steps, and shows what it would do before touching anything.",
            xalign=0,
        )
        hero_sub.add_css_class("ff-hero-sub")
        hero_sub.set_wrap(True)
        hero_sub.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        hero.append(hero_title)
        hero.append(hero_sub)
        content.append(hero)

        composer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=11)
        composer.add_css_class("ff-composer")
        composer.set_margin_top(0)
        composer.set_margin_bottom(0)
        composer.set_margin_start(0)
        composer.set_margin_end(0)
        inner_composer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=11)
        inner_composer.set_margin_top(16)
        inner_composer.set_margin_bottom(16)
        inner_composer.set_margin_start(16)
        inner_composer.set_margin_end(16)
        composer.append(inner_composer)

        request_label = Gtk.Label(label="Request", xalign=0)
        request_label.add_css_class("ff-eyebrow")
        inner_composer.append(request_label)
        self.request_entry = Gtk.Entry()
        self.request_entry.set_placeholder_text("Open my downloads folder and find the newest PDF")
        self.request_entry.add_css_class("ff-request-entry")
        self.request_entry.set_hexpand(True)
        self.request_entry.update_property([Gtk.AccessibleProperty.LABEL], ["Request"])
        self.request_entry.connect("activate", lambda *_: self.run_from_entry())
        inner_composer.append(self.request_entry)
        self.composer_error = Gtk.Label(xalign=0)
        self.composer_error.add_css_class("ff-error")
        self.composer_error.set_wrap(True)
        self.composer_error.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.composer_error.set_visible(False)
        inner_composer.append(self.composer_error)

        mode_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        mode_label = Gtk.Label(label="Mode", xalign=0)
        mode_label.add_css_class("ff-eyebrow")
        mode_label.set_valign(Gtk.Align.CENTER)
        mode_row.append(mode_label)
        mode_buttons_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        mode_buttons_box.set_hexpand(True)
        for mode in MODE_ORDER:
            button = Gtk.ToggleButton.new_with_label(MODE_LABELS[mode])
            button.add_css_class("ff-mode")
            button.connect("clicked", self._on_mode_button, mode)
            self.mode_buttons[mode] = button
            mode_buttons_box.append(button)
        mode_row.append(mode_buttons_box)
        inner_composer.append(mode_row)
        self.mode_desc = Gtk.Label(xalign=0)
        self.mode_desc.add_css_class("ff-hint")
        self.mode_desc.set_wrap(True)
        self.mode_desc.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        inner_composer.append(self.mode_desc)

        self.private_revealer = Gtk.Revealer()
        self.private_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        private_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        private_label = Gtk.Label(label="Target app", xalign=0)
        private_label.add_css_class("ff-eyebrow")
        private_box.append(private_label)
        self.private_entry = Gtk.Entry()
        self.private_entry.set_placeholder_text("App name or pid:N (for example firefox or pid:1234)")
        self.private_entry.add_css_class("ff-small-entry")
        self.private_entry.update_property([Gtk.AccessibleProperty.LABEL], ["Target app"])
        self.private_entry.set_text(self.prefs.get("private", ""))
        self.private_entry.connect("changed", self._on_private_changed)
        private_box.append(self.private_entry)
        self.private_revealer.set_child(private_box)
        inner_composer.append(self.private_revealer)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.run_button = Gtk.Button()
        self.run_button.set_child(icon_label("media-playback-start-symbolic", "Run"))
        self.run_button.add_css_class("ff-primary")
        self.run_button.set_tooltip_text("Run this request")
        self.run_button.connect("clicked", lambda *_: self.run_from_entry())
        self.talk_button = Gtk.Button()
        self.talk_button.set_child(icon_label("audio-input-microphone-symbolic", "Talk"))
        self.talk_button.add_css_class("ff-secondary")
        self.talk_button.set_tooltip_text("Speak a request with your microphone")
        self.talk_button.connect("clicked", lambda *_: self.start_voice())
        self.continuous_button = Gtk.ToggleButton()
        self.continuous_button.set_child(icon_label("media-record-symbolic", "Continuous"))
        self.continuous_button.add_css_class("ff-secondary")
        self.continuous_button.set_tooltip_text("Keep listening after each request (SUPER + SHIFT + Space)")
        self.continuous_button.connect("toggled", self._on_continuous_toggled)
        actions.append(self.run_button)
        actions.append(self.talk_button)
        actions.append(self.continuous_button)
        inner_composer.append(actions)
        content.append(composer)

        examples = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.examples_box = examples
        examples_label = Gtk.Label(label="Try one", xalign=0)
        examples_label.add_css_class("ff-eyebrow")
        examples.append(examples_label)
        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_max_children_per_line(4)
        flow.set_column_spacing(8)
        flow.set_row_spacing(8)
        flow.set_homogeneous(False)
        for example in (
            "Summarize what is on my screen",
            "Open my downloads folder",
            "Find the newest PDF in Documents",
        ):
            chip = Gtk.Button.new_with_label(example)
            chip.add_css_class("ff-chip")
            chip.connect("clicked", self._on_example_clicked, example)
            flow.append(chip)
        examples.append(flow)
        content.append(examples)

        self.activity_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.activity_card.add_css_class("ff-card")
        self.activity_card.set_visible(False)
        activity_inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        activity_inner.set_margin_top(16)
        activity_inner.set_margin_bottom(16)
        activity_inner.set_margin_start(16)
        activity_inner.set_margin_end(16)
        self.activity_card.append(activity_inner)
        activity_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.activity_spinner = Gtk.Spinner()
        self.activity_spinner.set_visible(False)
        self.activity_spinner.set_valign(Gtk.Align.CENTER)
        self.activity_dot = Gtk.Box()
        self.activity_dot.set_size_request(9, 9)
        self.activity_dot.set_valign(Gtk.Align.CENTER)
        self.activity_dot.add_css_class("ff-dot")
        self.activity_title = Gtk.Label(xalign=0)
        self.activity_title.add_css_class("ff-activity-title")
        self.activity_title.set_hexpand(True)
        self.activity_mode = Gtk.Label()
        self.activity_mode.add_css_class("ff-mode-chip")
        self.activity_mode.set_valign(Gtk.Align.CENTER)
        self.stop_button = Gtk.Button()
        self.stop_button.set_child(icon_label("process-stop-symbolic", "Stop"))
        self.stop_button.add_css_class("ff-stop")
        self.stop_button.set_valign(Gtk.Align.CENTER)
        self.stop_button.set_visible(False)
        self.stop_button.connect("clicked", lambda *_: self.stop_activity())
        activity_header.append(self.activity_spinner)
        activity_header.append(self.activity_dot)
        activity_header.append(self.activity_title)
        activity_header.append(self.activity_mode)
        activity_header.append(self.stop_button)
        activity_inner.append(activity_header)

        self.answer_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.answer_box.add_css_class("ff-answer")
        self.answer_box.set_visible(False)
        answer_inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        answer_inner.set_margin_top(12)
        answer_inner.set_margin_bottom(12)
        answer_inner.set_margin_start(14)
        answer_inner.set_margin_end(14)
        self.answer_box.append(answer_inner)
        answer_label = Gtk.Label(label="Answer", xalign=0)
        answer_label.add_css_class("ff-eyebrow")
        self.answer_text = Gtk.Label(xalign=0)
        self.answer_text.add_css_class("ff-answer-text")
        self.answer_text.set_wrap(True)
        self.answer_text.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.answer_text.set_selectable(True)
        answer_inner.append(answer_label)
        answer_inner.append(self.answer_text)
        activity_inner.append(self.answer_box)

        log_frame = Gtk.Box()
        log_frame.set_hexpand(True)
        log_frame.add_css_class("ff-log-frame")
        log_scroll = Gtk.ScrolledWindow()
        log_scroll.set_hexpand(True)
        log_scroll.set_vexpand(True)
        log_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        log_scroll.set_min_content_height(96)
        log_scroll.set_max_content_height(230)
        log_scroll.set_propagate_natural_height(False)
        log_scroll.add_css_class("ff-log-scroll")
        self.log_view = Gtk.TextView()
        self.log_view.set_hexpand(True)
        self.log_view.set_editable(False)
        self.log_view.set_cursor_visible(False)
        self.log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.log_view.set_monospace(True)
        self.log_view.set_left_margin(12)
        self.log_view.set_right_margin(12)
        self.log_view.set_top_margin(10)
        self.log_view.set_bottom_margin(10)
        self.log_view.add_css_class("ff-log")
        log_scroll.set_child(self.log_view)
        log_frame.append(log_scroll)
        activity_inner.append(log_frame)
        content.append(self.activity_card)

        self.footer_hint = Gtk.Label(xalign=0)
        self.footer_hint.add_css_class("ff-hint")
        self.footer_hint.set_wrap(True)
        self.footer_hint.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        content.append(self.footer_hint)

    def _on_status_action(self) -> None:
        if self.config_error:
            self.refresh_state()
        else:
            self.open_settings("models")

    def refresh_state(self) -> None:
        self.config_error = None
        try:
            data = desktop.load_raw_config()
        except desktop.DesktopError as exc:
            self.config_error = str(exc)
            self.model_ready = False
            self.provider_display = "Config"
            self.status_card.add_css_class("ff-status-warn")
            self._set_dot(self.status_dot, "warn")
            self.status_title.set_text("Config file needs a fix")
            self.status_sub.set_text(str(exc))
            self.status_button.set_label("Retry")
            self.window_title.set_subtitle("Config needs attention")
            self.footer_hint.set_text("Fix ~/.config/freefall/config.toml, then press Retry.")
            self._update_busy_ui()
            return
        spec = str(data.get("provider", "openrouter:google/gemini-3.1-flash-lite"))
        vendor, model = desktop.split_spec(spec)
        provider = desktop.provider_for(vendor)
        self.provider_display = provider["name"] if provider else (vendor or "Model")
        if not model and provider:
            model = provider["default_model"]
        info = desktop.key_info(vendor)
        self.model_ready = bool(info["ready"])
        self.is_demo = vendor in ("fake", "demo")
        self.status_card.remove_css_class("ff-status-warn")
        if self.is_demo:
            self.provider_display = "Demo"
            self.window_title.set_subtitle("Demo model")
            if self.mode != "dry-run":
                self._set_mode("dry-run", save=False)
        if not self.model_ready:
            self.status_card.add_css_class("ff-status-warn")
            self._set_dot(self.status_dot, "warn")
            self.status_title.set_text(f"{self.provider_display} · {model or 'model'}")
            env = info.get("env") or "an API key"
            self.status_sub.set_text(f"No API key yet. Add {env} for {self.provider_display} to start running.")
            self.status_button.set_label("Add key")
            self.footer_hint.set_text(
                f"Screens go only to {self.provider_display} during a run. Add a key to turn on Run and Talk. "
                "Continuous talk: SUPER + SHIFT + Space."
            )
            self.window_title.set_subtitle("Needs an API key")
        else:
            self._set_dot(self.status_dot, "ok")
            self.status_title.set_text(f"{self.provider_display} · {model or 'default'}")
            if not info["needed"]:
                if self.is_demo:
                    sub = "No API key needed. Scripted replies, dry run only."
                elif vendor in ("chatgpt", "codex"):
                    sub = "No API key needed. Uses your codex login."
                elif vendor in ("ollama", "lmstudio", "vllm", "openai-compatible"):
                    sub = "No API key needed. Runs against your local server."
                else:
                    sub = "No API key needed."
            else:
                sub = f"Key ready, from {info['source']}."
            self.status_sub.set_text(sub)
            self.status_button.set_label("Models")
            if self.is_demo:
                self.window_title.set_subtitle("Demo model")
                self.footer_hint.set_text(
                    "Demo replies are scripted. Nothing leaves this computer. Continuous talk: SUPER + SHIFT + Space."
                )
            elif vendor in ("ollama", "lmstudio", "vllm", "openai-compatible"):
                self.window_title.set_subtitle(f"{self.provider_display} · {model or 'default'}")
                self.footer_hint.set_text(
                    f"Screens go only to your local {self.provider_display} server during a run. "
                    "Stop: SUPER + SHIFT + Esc. Continuous talk: SUPER + SHIFT + Space."
                )
            else:
                self.window_title.set_subtitle(f"{self.provider_display} · {model or 'default'}")
                self.footer_hint.set_text(
                    f"Screens go only to {self.provider_display} during a run. "
                    "Stop: SUPER + SHIFT + Esc. Continuous talk: SUPER + SHIFT + Space."
                )
        self._update_busy_ui()

    def _set_dot(self, dot: Gtk.Box, state: str) -> None:
        for name in ("ff-dot-ok", "ff-dot-warn", "ff-dot-err", "ff-dot-muted"):
            dot.remove_css_class(name)
        dot.add_css_class(f"ff-dot-{state}")

    def _set_mode(self, mode: str, *, save: bool = True) -> None:
        if mode not in MODE_ORDER:
            mode = "dry-run"
        self.mode = mode
        for name, button in self.mode_buttons.items():
            button.set_active(name == mode)
        self.mode_desc.set_text(MODE_DESCRIPTIONS[mode])
        self.private_revealer.set_reveal_child(mode == "background")
        if save:
            self.prefs["mode"] = mode
            self.prefs["drive_consent"] = self.drive_consent
            self._save_prefs()

    def _ask_drive_consent(self, on_allow) -> None:
        dialog = Adw.AlertDialog(
            heading="Allow drive mode?",
            body=(
                "Drive mode moves your pointer, clicks and types in the focused app while a task is running. "
                "Nothing happens while Freefall is idle. Stop from anywhere with SUPER + SHIFT + Esc."
            ),
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("allow", "Allow drive mode")
        dialog.set_response_appearance("allow", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def on_response(_dialog, response):
            if response == "allow":
                self.drive_consent = True
                self.prefs["drive_consent"] = True
                self._save_prefs()
                on_allow()

        dialog.connect("response", on_response)
        dialog.present(self)

    def _on_mode_button(self, _button, mode: str) -> None:
        if self.phase != "idle":
            return
        if mode == "drive" and not self.drive_consent:
            self.mode_buttons["drive"].set_active(False)
            self._ask_drive_consent(lambda: self._set_mode("drive"))
            return
        self._set_mode(mode)
        self._clear_composer_error()

    def _on_private_changed(self, _entry) -> None:
        if self.prefs_timer:
            GLib.source_remove(self.prefs_timer)
        self.prefs_timer = GLib.timeout_add(300, self._save_prefs_timer)

    def _save_prefs_timer(self):
        self.prefs_timer = 0
        self._save_prefs()
        return False

    def _save_prefs(self) -> None:
        self.prefs["private"] = self.private_entry.get_text().strip()
        try:
            desktop.save_gui_prefs(self.prefs)
        except OSError:
            pass

    def _flush_prefs(self) -> None:
        if self.prefs_timer:
            GLib.source_remove(self.prefs_timer)
            self.prefs_timer = 0
        self._save_prefs()

    def _on_example_clicked(self, _button, text: str) -> None:
        if self.phase != "idle":
            return
        self.request_entry.set_text(text)
        self.request_entry.grab_focus()
        self._clear_composer_error()

    def _show_composer_error(self, message: str) -> None:
        self.composer_error.set_text(message)
        self.composer_error.set_visible(True)

    def _clear_composer_error(self) -> None:
        self.composer_error.set_text("")
        self.composer_error.set_visible(False)

    def _validate_ready(self) -> str | None:
        if self.config_error:
            return "Fix the config file before running."
        if not self.model_ready:
            return f"Add a {self.provider_display} API key in Settings first."
        if self.mode == "background" and not self.private_entry.get_text().strip():
            return "Background mode needs an app name or pid:N under Target app."
        if self.mode == "drive" and not self.drive_consent:
            return "Allow drive mode before running."
        return None

    def _sync_continuous_ui(self) -> None:
        if not hasattr(self, "continuous_button"):
            return
        self.syncing_continuous = True
        self.continuous_button.set_active(self.continuous)
        self.syncing_continuous = False
        label = "Continuous on" if self.continuous else "Continuous"
        self.continuous_button.set_child(icon_label("media-record-symbolic", label))

    def _on_continuous_toggled(self, button) -> None:
        if self.syncing_continuous:
            return
        if button.get_active():
            self.start_continuous()
        else:
            self.stop_continuous()

    def _cancel_continuous_timer(self) -> None:
        if self.continuous_timer:
            GLib.source_remove(self.continuous_timer)
            self.continuous_timer = 0

    def _disable_continuous(self) -> None:
        self._cancel_continuous_timer()
        if self.continuous:
            self.continuous = False
        self._sync_continuous_ui()

    def _schedule_continuous_listen(self, delay_ms: int = 500) -> None:
        self._cancel_continuous_timer()
        if not self.continuous:
            return
        self.continuous_timer = GLib.timeout_add(delay_ms, self._continuous_listen)

    def _continuous_listen(self):
        self.continuous_timer = 0
        if self.continuous and self.phase == "idle":
            self.start_voice()
        return False

    def start_continuous(self) -> None:
        if self.phase != "idle":
            self._disable_continuous()
            return
        self._clear_composer_error()
        self._flush_prefs()
        problem = self._validate_ready()
        if problem:
            self.continuous = False
            self._sync_continuous_ui()
            self._show_composer_error(problem)
            self._update_busy_ui()
            return
        self.continuous = True
        self._sync_continuous_ui()
        self.start_voice()

    def stop_continuous(self) -> None:
        was_active = self.continuous
        self._cancel_continuous_timer()
        self.continuous = False
        self._sync_continuous_ui()
        if was_active and self.phase != "idle":
            self.stop_activity()

    def toggle_continuous(self) -> None:
        if self.continuous:
            self.stop_continuous()
        elif self.phase == "idle":
            self.start_continuous()
        else:
            self._show_composer_error("Wait for the current run to finish, or press Stop.")

    def _update_busy_ui(self) -> None:
        busy = self.phase != "idle"
        self.request_entry.set_sensitive(not busy)
        self.private_entry.set_sensitive(not busy)
        for mode, button in self.mode_buttons.items():
            button.set_sensitive(not busy and not (self.is_demo and mode != "dry-run"))
        if busy:
            self.run_button.set_sensitive(False)
            self.talk_button.set_sensitive(False)
            self.run_button.set_tooltip_text("A run is already active")
            self.talk_button.set_tooltip_text("A run is already active")
            self.continuous_button.set_sensitive(self.continuous)
            self.continuous_button.set_tooltip_text(
                "Stop continuous voice" if self.continuous else "A run is already active"
            )
        else:
            can_run = self.model_ready and not self.config_error
            self.run_button.set_sensitive(can_run)
            self.talk_button.set_sensitive(can_run)
            self.continuous_button.set_sensitive(can_run)
            if can_run:
                self.run_button.set_tooltip_text("Run this request")
                self.talk_button.set_tooltip_text("Speak a request with your microphone")
                self.continuous_button.set_tooltip_text(
                    "Stop continuous voice"
                    if self.continuous
                    else "Keep listening after each request (SUPER + SHIFT + Space)"
                )
            else:
                reason = "Add an API key in Settings first"
                self.run_button.set_tooltip_text(reason)
                self.talk_button.set_tooltip_text(reason)
                self.continuous_button.set_tooltip_text(reason)

    def _redact(self, text: str) -> str:
        return redact_ui(text)

    def _set_log(self, lines: list[str] | tuple[str, ...] = ()) -> None:
        buffer = self.log_view.get_buffer()
        buffer.set_text("")
        for line in lines:
            buffer.insert(buffer.get_end_iter(), line + "\n")
        self._scroll_log_to_end()

    def _append_log(self, text: str) -> None:
        buffer = self.log_view.get_buffer()
        if buffer.get_char_count():
            buffer.insert(buffer.get_end_iter(), "\n")
        buffer.insert(buffer.get_end_iter(), text)
        self._scroll_log_to_end()

    def _scroll_log_to_end(self) -> None:
        buffer = self.log_view.get_buffer()
        mark = buffer.create_mark(None, buffer.get_end_iter(), False)
        self.log_view.scroll_mark_onscreen(mark)
        buffer.delete_mark(mark)

    def _show_activity(self, title: str, mode: str, prefix_lines: list[str] | tuple[str, ...] = ()) -> None:
        self.activity_card.set_visible(True)
        self.examples_box.set_visible(False)
        GLib.timeout_add(80, self._scroll_to_bottom)
        self.activity_title.set_text(title)
        mode_label = MODE_LABELS.get(mode, mode)
        if self.continuous:
            mode_label = f"{mode_label} · Continuous"
        self.activity_mode.set_text(mode_label)
        self.activity_mode.set_visible(True)
        self.activity_dot.set_visible(False)
        self.activity_spinner.set_visible(True)
        self.activity_spinner.start()
        self.stop_button.set_visible(True)
        self.stop_button.set_sensitive(True)
        self.answer_box.set_visible(False)
        self.answer_text.set_text("")
        self._set_log(prefix_lines)

    def _scroll_to_bottom(self):
        adjustment = self.scroll.get_vadjustment()
        adjustment.set_value(max(0.0, adjustment.get_upper() - adjustment.get_page_size()))
        return False

    def _finish_activity(self, title: str, state: str, final_line: str | None = None) -> None:
        self.activity_spinner.stop()
        self.activity_spinner.set_visible(False)
        self.activity_dot.set_visible(True)
        self._set_dot(self.activity_dot, state)
        self.activity_title.set_text(title)
        self.stop_button.set_visible(False)
        if final_line:
            self._append_log(final_line)

    def _fail_activity(self, title: str, message: str) -> None:
        self._finish_activity(title, "err", message)

    def run_from_entry(self) -> None:
        if self.phase != "idle":
            return
        self._clear_composer_error()
        self._flush_prefs()
        text = self.request_entry.get_text().strip()
        if not text:
            self._show_composer_error("Type a request or use Talk.")
            self.request_entry.grab_focus()
            return
        problem = self._validate_ready()
        if problem:
            self._show_composer_error(problem)
            return
        self._start_session(text)

    def _start_session(
        self,
        text: str,
        *,
        mode: str | None = None,
        private: str | None = None,
        prefix_lines: list[str] | tuple[str, ...] = (),
    ) -> None:
        mode = mode or self.mode
        private_value = private if private is not None else self.private_entry.get_text().strip()
        if mode == "background" and not private_value:
            self._disable_continuous()
            self._show_composer_error("Background mode needs an app name or pid:N under Target app.")
            self._update_busy_ui()
            return
        args = [
            str(LAUNCHER),
            "--mode",
            mode,
            "--text",
            text,
            "--seconds",
            str(self.prefs.get("seconds", 60)),
            "--yes",
        ]
        if mode == "background":
            args.extend(["--private", private_value])
        if mode == "drive":
            if not self.drive_consent:
                self._disable_continuous()
                self._show_composer_error("Allow drive mode first.")
                self._update_busy_ui()
                return
            args.append("--drive-consent")
        self.phase = "running"
        self.active_mode = mode
        self.cancel_requested = False
        self.session_stopped = False
        self._show_activity("Running", mode, prefix_lines)
        self._update_busy_ui()
        try:
            proc = subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                start_new_session=True,
                cwd=str(ROOT),
                env=child_env(),
            )
        except OSError as exc:
            self.phase = "idle"
            self.current_proc = None
            self._disable_continuous()
            self._fail_activity("Could not start", f"Could not start the client: {self._redact(str(exc))}")
            self._update_busy_ui()
            return
        self.current_proc = proc

        def worker():
            try:
                for line in proc.stdout:
                    GLib.idle_add(self._on_session_line, line)
            finally:
                code = proc.wait()
                GLib.idle_add(self._on_session_done, code)

        threading.Thread(target=worker, daemon=True).start()

    def _on_session_line(self, line: str):
        if self.phase != "running":
            return False
        clean = (line or "").replace("\r", "").rstrip("\n")
        if not clean.strip():
            return False
        self._append_log(self._redact(clean))
        if clean.startswith("stopped:"):
            self.session_stopped = True
        if clean.startswith("say:"):
            said = clean[5:].strip()
            if said:
                self.answer_text.set_text(said)
                self.answer_box.set_visible(True)
        return False

    def _on_session_done(self, code: int):
        if self.phase != "running":
            return False
        self.current_proc = None
        stopped = self.cancel_requested
        self.cancel_requested = False
        session_stopped = self.session_stopped
        self.session_stopped = False
        self.phase = "idle"
        mode = self.active_mode
        self.active_mode = None
        if stopped or session_stopped:
            self._disable_continuous()
            self._finish_activity("Stopped", "warn", "Run stopped.")
        elif code == 0 and mode == "dry-run":
            self._finish_activity(
                "Dry run finished", "warn", "Dry run only: nothing was clicked, typed or opened. Choose Drive to act."
            )
        elif code == 0:
            self._finish_activity("Finished", "ok", "Done.")
        else:
            self._finish_activity(
                "Could not finish", "err", f"Freefall exited with code {code}. Read the log above for the reason."
            )
        self._update_busy_ui()
        if self.continuous and not stopped and not session_stopped:
            self._schedule_continuous_listen()
        return False

    def start_voice(self) -> None:
        if self.phase != "idle":
            return
        self._clear_composer_error()
        self._flush_prefs()
        problem = self._validate_ready()
        if problem:
            self._disable_continuous()
            self._show_composer_error(problem)
            self._update_busy_ui()
            return
        mode = self.mode
        private = self.private_entry.get_text().strip()
        try:
            fd, path = tempfile.mkstemp(prefix="freefall-gui-", suffix=".wav")
            os.close(fd)
        except OSError as exc:
            self._disable_continuous()
            self._show_composer_error(f"Could not prepare a temporary recording file: {exc}")
            self._update_busy_ui()
            return
        self.tmp_wav = Path(path)
        self.record_note = ""
        self.phase = "recording"
        self.cancel_requested = False
        prompt = (
            "Continuous voice is on. Speak your request, then pause. Press SUPER + SHIFT + Space or Stop to end."
            if self.continuous
            else "Microphone is open. Speak your request, then pause to finish."
        )
        self._show_activity("Listening", mode, [prompt])
        self._update_busy_ui()
        env = child_env()
        if self.continuous:
            env["FREEFALL_RECORD_MAX_WAIT_S"] = "300"
        try:
            proc = subprocess.Popen(
                [str(VENV_PY), str(VOICE), "record", str(self.tmp_wav)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                start_new_session=True,
                cwd=str(ROOT),
                env=env,
            )
        except OSError as exc:
            self._cleanup_wav()
            self.phase = "idle"
            self._disable_continuous()
            self._fail_activity("Could not record", f"Could not start the microphone helper: {self._redact(str(exc))}")
            self._update_busy_ui()
            return
        self.current_proc = proc

        def worker():
            try:
                for line in proc.stdout:
                    GLib.idle_add(self._on_record_line, line, mode, private)
            finally:
                code = proc.wait()
                GLib.idle_add(self._on_record_done, code, mode, private)

        threading.Thread(target=worker, daemon=True).start()

    def _cleanup_wav(self) -> None:
        path = self.tmp_wav
        self.tmp_wav = None
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

    def _on_record_line(self, line: str, _mode: str, _private: str):
        if self.phase != "recording":
            return False
        clean = (line or "").replace("\r", "").strip()
        if not clean or clean.startswith("Listening..."):
            return False
        if clean.startswith("Speaking..."):
            if self.activity_title.get_text() != "Hearing you":
                self.activity_title.set_text("Hearing you")
            return False
        if "No speech heard" in clean:
            self.record_note = "No speech heard"
        self._append_log(self._redact(clean))
        return False

    def _on_record_done(self, code: int, mode: str, private: str):
        if self.phase != "recording":
            return False
        self.current_proc = None
        stopped = self.cancel_requested
        self.cancel_requested = False
        if stopped or code in (130, -2, -15):
            self._cleanup_wav()
            self.phase = "idle"
            self._disable_continuous()
            self._finish_activity("Stopped", "warn", "Recording stopped.")
            self._update_busy_ui()
            return False
        if code != 0:
            self._cleanup_wav()
            self.phase = "idle"
            if getattr(self, "record_note", "") == "No speech heard":
                self._finish_activity(
                    "No speech heard", "warn", "Nothing was heard. Try again and speak a little louder."
                )
                self._update_busy_ui()
                if self.continuous:
                    self._schedule_continuous_listen(300)
                return False
            self._disable_continuous()
            self._finish_activity(
                "Could not record",
                "err",
                "The microphone helper stopped before a recording was saved. Read the log above for the reason.",
            )
            self._update_busy_ui()
            return False
        stt_spec = current_stt()
        self.phase = "transcribing"
        self.activity_title.set_text("Transcribing")
        self._append_log(f"Transcribing with {stt_spec}...")
        self._update_busy_ui()
        try:
            proc = subprocess.Popen(
                [str(VENV_PY), str(VOICE), "transcribe", str(self.tmp_wav)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                start_new_session=True,
                cwd=str(ROOT),
                env=child_env(),
            )
        except OSError as exc:
            self._cleanup_wav()
            self.phase = "idle"
            self._disable_continuous()
            self._fail_activity("Could not transcribe", f"Could not start transcription: {self._redact(str(exc))}")
            self._update_busy_ui()
            return False
        self.current_proc = proc

        def worker():
            output, error = proc.communicate()
            GLib.idle_add(self._on_transcribe_done, proc.returncode, output, error, mode, private)

        threading.Thread(target=worker, daemon=True).start()
        return False

    def _on_transcribe_done(self, code: int, output: str, error: str, mode: str, private: str):
        if self.phase != "transcribing":
            return False
        self.current_proc = None
        stopped = self.cancel_requested
        self.cancel_requested = False
        self._cleanup_wav()
        if stopped or code in (130, -2, -15):
            self.phase = "idle"
            self._disable_continuous()
            self._finish_activity("Stopped", "warn", "Transcription stopped.")
            self._update_busy_ui()
            return False
        if code != 0:
            detail = (error or output or "").strip().splitlines()
            reason = self._redact(detail[-1]) if detail else "No speech was transcribed."
            self.phase = "idle"
            self._disable_continuous()
            self._fail_activity("Could not transcribe", reason)
            self._update_busy_ui()
            return False
        text = (output or "").strip()
        if not text:
            self.phase = "idle"
            self._finish_activity("No speech heard", "warn", "Nothing was heard. Try again and speak a little louder.")
            self._update_busy_ui()
            if self.continuous:
                self._schedule_continuous_listen(300)
            return False
        self.request_entry.set_text(text)
        self.phase = "idle"
        self._start_session(text, mode=mode, private=private, prefix_lines=[f"Heard: {text}"])

    def stop_activity(self) -> None:
        self._cancel_continuous_timer()
        self.continuous = False
        self._sync_continuous_ui()
        if self.phase == "idle":
            self._update_busy_ui()
            return
        self.cancel_requested = True
        proc = self.current_proc
        self.stop_button.set_sensitive(False)
        self.activity_title.set_text("Stopping...")
        self._signal_proc(proc, signal.SIGINT)
        GLib.timeout_add(1500, self._force_stop, proc)

    def _signal_proc(self, proc, sig) -> None:
        if proc is None or proc.poll() is not None:
            return
        try:
            os.killpg(proc.pid, sig)
        except OSError:
            try:
                proc.send_signal(sig)
            except OSError:
                pass

    def _force_stop(self, proc):
        if proc is not None and proc.poll() is None and self.current_proc is proc:
            self._signal_proc(proc, signal.SIGTERM)
            GLib.timeout_add(1500, self._hard_kill, proc)
        return False

    def _hard_kill(self, proc):
        if proc is not None and proc.poll() is None and self.current_proc is proc:
            self._signal_proc(proc, signal.SIGKILL)
        return False

    def open_settings(self, page_name: str = "models") -> None:
        if self.settings_window is None:
            self.settings_window = SettingsWindow(
                self,
                self.prefs,
                self.refresh_state,
                self._settings_closed,
            )
        self.settings_window.present()
        page = self.settings_window.pages.get(page_name)
        if page is not None:
            self.settings_window.set_visible_page(page)

    def _settings_closed(self) -> None:
        self.settings_window = None
        self.refresh_state()

    def _on_close(self, _window):
        self._flush_prefs()
        self._cancel_continuous_timer()
        self.continuous = False
        proc = self.current_proc
        if proc is not None and proc.poll() is None:
            self._signal_proc(proc, signal.SIGTERM)
        self._cleanup_wav()
        return False


class FreefallApplication(Adw.Application):
    def __init__(self):
        super().__init__(
            application_id=desktop.APP_ID,
            flags=Gio.ApplicationFlags.DEFAULT_FLAGS | Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
        )
        self.window = None
        self.css_provider = Gtk.CssProvider()

    def do_startup(self):
        Adw.Application.do_startup(self)
        Gtk.Window.set_default_icon_name("freefall")
        style_manager = Adw.StyleManager.get_default()
        display = Gdk.Display.get_default()
        self._apply_css(style_manager.get_dark())
        Gtk.StyleContext.add_provider_for_display(
            display,
            self.css_provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )
        style_manager.connect("notify::dark", lambda *_: self._apply_css(style_manager.get_dark()))

    def _apply_css(self, dark: bool) -> None:
        self.css_provider.load_from_string(build_css(dark))

    def do_activate(self):
        if self.window is None:
            self.window = MainWindow(self)
        self.window.present()

    def do_command_line(self, command_line):
        args = list(command_line.get_arguments())[1:]
        talk = "--talk" in args
        if self.window is None:
            self.window = MainWindow(self)
        if talk:
            visible = self.window.get_visible()
            self.window.toggle_continuous()
            if not visible:
                self.window.present()
        else:
            self.window.present()
        return 0


def main(argv: list[str] | None = None) -> int:
    GLib.set_prgname(desktop.APP_ID)
    GLib.set_application_name("Freefall")
    app = FreefallApplication()
    args = list(sys.argv) if argv is None else [sys.argv[0], *argv]
    return app.run(args)


if __name__ == "__main__":
    raise SystemExit(main())
