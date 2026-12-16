"""Tamil and Tanglish instant commands: each exact phrase gives the same intent
as the English phrase it means, under the same browser-only, repeat and
safety-gate rules. Anything else still goes to the model. No TCP, model or
real input."""

import asyncio
import unicodedata

import pytest

from brain_host import as_brain_host

from freefall import instant, instant_ta
from freefall.commands import parse_line
from freefall.safety.gate import SafetyGate

CHROME = "Google Chrome"

# (Tamil or Tanglish request, English phrase it means)
PHRASES = [
    # scroll
    ("கீழே ஸ்க்ரோல் பண்ணு", "scroll down"),
    ("கீழே ஸ்க்ரோல் செய்", "scroll down"),
    ("keela scroll pannu", "scroll down"),
    ("Kizhe scroll pannunga", "scroll down"),
    ("scroll down pannu", "scroll down"),
    ("மேலே ஸ்க்ரோல் பண்ணு", "scroll up"),
    ("mela scroll pannu", "scroll up"),
    ("mele scroll", "scroll up"),
    ("konjam keela scroll pannu", "scroll down a little"),
    ("கொஞ்சம் மேலே ஸ்க்ரோல் பண்ணு", "scroll up a little"),
    # pages
    ("adutha page", "next page"),
    ("அடுத்த பக்கம்", "next page"),
    ("munthaya page", "page up"),
    # browser shortcuts
    ("pinnadi po", "go back"),
    ("பின்னாடி போ", "go back"),
    ("back po", "go back"),
    ("munnadi po", "go forward"),
    ("முன்னாடி போ", "go forward"),
    ("reload pannu", "reload"),
    ("refresh pannunga", "reload"),
    ("ரீலோட் பண்ணு", "reload"),
    ("pudhu tab", "new tab"),
    ("puthu tab open pannu", "new tab"),
    ("புது டேப் திற", "new tab"),
    ("indha page la thedu", "find on this page"),
    ("இந்த பக்கத்தில் தேடு", "find on this page"),
    # global
    ("undo pannu", "undo"),
    ("அன்டூ பண்ணு", "undo"),
    ("செயல்தவிர்", "undo"),
    ("adutha tab", "next tab"),
    ("அடுத்த டேப்க்கு போ", "next tab"),
    ("munthaya tab", "previous tab"),
    ("zoom in pannu", "zoom in"),
    ("பெரிதாக்கு", "zoom in"),
    ("zoom out pannu", "zoom out"),
    ("சிறிதாக்கு", "zoom out"),
    # click
    ("click pannu", "click"),
    ("inga click pannu", "click"),
    ("இங்கே கிளிக் பண்ணு", "click"),
    ("double click pannu", "double click"),
    ("டபுள் கிளிக் பண்ணு", "double click"),
    ("rendu thadava click pannu", "double click"),
    ("right click pannu", "right click"),
    ("ரைட் கிளிக் பண்ணு", "right click"),
]


@pytest.mark.parametrize("platform", ["macos", "windows", "linux"])
@pytest.mark.parametrize("tamil,english", PHRASES)
def test_a_tamil_phrase_gives_the_intent_its_english_phrase_gives(tamil, english, platform):
    want = instant.match(english, platform=platform, app=CHROME)
    assert want is not None, english
    assert instant.match(tamil, platform=platform, app=CHROME) == want


@pytest.mark.parametrize("tamil", ["pinnadi po", "munnadi po", "reload pannu", "pudhu tab", "indha page la thedu"])
@pytest.mark.parametrize("app", ["Xcode", "Mail", None])
def test_browser_only_shortcuts_stay_browser_only(tamil, app):
    """cmd+r is Run in Xcode and Reply in Mail: off a browser the phrase goes to the model."""
    assert instant.match(tamil, platform="macos", app=app) is None
    assert instant.match(tamil, platform="macos", app=CHROME) is not None


def test_undo_and_zoom_are_global_as_in_english():
    assert instant.match("undo pannu", platform="macos", app="Xcode") == instant.Intent("press", keys=("cmd", "z"))
    assert instant.match("zoom in pannu", platform="linux", app=None) == instant.Intent("press", keys=("control", "="))


def test_repeat_phrases_need_a_scroll_in_the_last_15_seconds():
    last = (100.0, 0, 360)
    assert instant.match("marupadiyum", last_scroll=last, now=105.0) == instant.Intent("repeat", dx=0, dy=360)
    assert instant.match("innum konjam", last_scroll=last, now=105.0) == instant.Intent(
        "repeat", dx=0, dy=360, scale=0.5
    )
    assert instant.match("மறுபடியும்", last_scroll=last, now=130.0) is None  # too late
    assert instant.match("marupadiyum") is None  # no scroll before it


@pytest.mark.parametrize(
    "text",
    [
        "keela scroll panni mail open pannu",  # two steps: a task for the model
        "pinnadi po and reload pannu",
        "Anna ku reply pannu",
        "click pannu send button",
        "pudhu tab la gmail open pannu",
        "keela",
        "pannu",
        "tab",
        "இந்த பக்கம்",
        "",
    ],
)
def test_anything_longer_or_different_goes_to_the_model(text):
    assert instant.match(text, platform="macos", app=CHROME) is None


@pytest.mark.parametrize(
    "text",
    ["scroll down", "go back", "undo", "click", "double click", "next page", "zoom in", "new tab", "again"],
)
def test_english_is_unchanged(text):
    """English matches first; the Tamil table is only a fallback."""
    assert instant_ta.to_english(text) in (None, text)
    last = (0.0, 0, 120)
    assert instant.match(text, platform="macos", app=CHROME, last_scroll=last, now=1.0) is not None


def test_normalization_spacing_case_punctuation_and_nfc():
    assert instant_ta.to_english("  KEELA \t scroll  PANNU! ") == "scroll down"
    assert instant_ta.to_english("pinnadi po.") == "go back"
    decomposed = unicodedata.normalize("NFD", "கீழே ஸ்க்ரோல் பண்ணு")
    assert instant_ta.to_english(decomposed) == "scroll down"
    assert instant.match("please keela scroll pannu", platform="macos") == instant.match("scroll down")


def test_quoted_text_is_never_a_shortcut():
    assert instant.match('type "undo pannu"', platform="macos") == instant.Intent("type", text="undo pannu")


@pytest.mark.parametrize("platform", ["macos", "windows", "linux"])
def test_every_tamil_line_gets_the_gate_verdict_a_model_line_gets(monkeypatch, platform):
    as_brain_host(monkeypatch, platform)
    gate = SafetyGate(platform=platform)
    for tamil, english in PHRASES:
        if english in ("click", "double click", "right click"):
            pointer = (320, 200)
        else:
            pointer = None
        mine = instant.plan(instant.match(tamil, platform=platform, app=CHROME), 640, 400, pointer)
        theirs = instant.plan(instant.match(english, platform=platform, app=CHROME), 640, 400, pointer)
        assert mine == theirs, tamil
        for line in mine:
            cmd = parse_line(line, width=640, height=400)
            want = asyncio.run(gate.check(cmd)).action
            assert want != "deny", line
