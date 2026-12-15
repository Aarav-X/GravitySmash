"""Targets by the text on the frame (ocr.py): the matcher, the Live resolver
tier and instant "click <name>"."""

import asyncio
import io
import sys

import pytest
from PIL import Image

from freefall import ocr
from freefall.live.resolve import Resolver, match_ax_unique
from freefall.ocr import FakeReader, Line, TextFinder, Word, find_text, target_tokens
from freefall.types import Frame
from test_instant import NoNetwork
from test_server import ack, client, send, until


def line(text, x, y, conf=1.0, word_w=10, h=8):
    words, cx = [], x
    for w in text.split():
        words.append(Word(w, cx, y, word_w * len(w) // 2, h, conf))
        cx += word_w * len(w) // 2 + 4
    return Line(text, tuple(words), conf)


SCREEN = [
    line("Search", 70, 10),
    line("Cancel", 100, 10),
    line("Search results for Jev", 5, 30),
    line("Reply", 5, 60),
    line("Reply", 60, 60),
    line("Export as PDF…", 5, 80),
    line("Blurry", 90, 80, conf=0.3),
]


def test_target_words_drop_articles_and_a_trailing_role_word():
    assert target_tokens("the Search button") == ["search"]
    assert target_tokens("Export as PDF…") == ["export", "as", "pdf"]
    assert target_tokens("button") == ["button"]  # a control may be called that
    assert target_tokens("the") == []


def test_only_a_whole_label_counts_never_a_word_inside_a_longer_line():
    hit = find_text("search", SCREEN)
    assert hit is not None and hit.exact and hit.text == "Search" and hit.y == 14
    assert find_text("Jev", SCREEN) is None  # in a sentence: the model decides


def test_a_misread_label_never_sends_the_click_to_a_line_containing_the_word():
    # Apple Vision really read a lone "Search" as "Searchl"; the heading
    # below also says Search. One wrong letter in a long word is the label.
    screen = [line("Searchl", 70, 10), line("Search results for Jev", 5, 30)]
    hit = find_text("Search", screen)
    assert hit is not None and not hit.exact and hit.y == 14
    # Short words must read exactly: "Sand" is not "Send".
    assert find_text("Send", [line("Sand", 5, 5)]) is None


def test_an_icon_read_as_a_letter_does_not_hide_the_label():
    hit = find_text("Search", [line("Q Search", 5, 5)])
    assert hit is not None and hit.text == "Search"


def test_punctuation_and_case_do_not_matter():
    assert find_text("export as pdf", SCREEN) is not None
    assert find_text("CANCEL", SCREEN) is not None


@pytest.mark.parametrize(
    "target",
    [
        "Reply",  # twice on screen: never guess
        "Delete",  # not there
        "Blurry",  # recognised with low confidence
        "results Jev",  # not adjacent
        "results",  # part of a line
        "the",
        "one two three four five six seven",
    ],
)
def test_missing_ambiguous_or_unsure_targets_are_refused(target):
    assert find_text(target, SCREEN) is None


def jpeg_frame(seq=1, size=(128, 96)):
    buf = io.BytesIO()
    Image.new("RGB", size, "white").save(buf, "JPEG")
    return Frame(buf.getvalue(), size[0], size[1], t=float(seq), seq=seq)


def test_each_frame_is_read_once():
    async def run():
        reader = FakeReader(SCREEN)
        finder = TextFinder(reader)
        f = jpeg_frame()
        assert (await finder.find("Cancel", f)) is not None
        assert (await finder.find("Search", f)) is not None
        assert reader.calls == 1
        await finder.find("Cancel", jpeg_frame(seq=2))
        assert reader.calls == 2

    asyncio.run(run())


def test_a_failing_reader_is_a_miss_not_an_error():
    class Broken:
        name = "broken"

        def read(self, jpeg, width, height):
            raise RuntimeError("Vision failed")

    async def run():
        return await TextFinder(Broken()).find("Search", jpeg_frame())

    assert asyncio.run(run()) is None


def test_resolver_reads_the_frame_before_any_model():
    class Grounder:
        name = "grounder"
        calls = 0

        async def locate(self, target, frame):
            Grounder.calls += 1
            return (1, 1)

    f = jpeg_frame()

    async def run():
        r = Resolver(None, Grounder(), lambda: f, text=TextFinder(FakeReader(SCREEN)))
        found = await r.find("the Cancel button", wait_s=0)
        missing = await r.find("Delete", wait_s=0)
        return r, found, missing

    r, found, missing = asyncio.run(run())
    assert found is not None and found.via == "ocr" and (found.x, found.y) == (115, 14)
    assert missing is not None and missing.via.startswith("grounder")  # not on screen: the model looks
    assert r.stats["ocr"] == 1 and Grounder.calls == 1


def test_accessibility_matches_must_be_unique_for_instant_clicks():
    cands = [
        dict(role="AXButton", title="Reply", x=0, y=0, w=10, h=10),
        dict(role="AXButton", title="Reply", x=20, y=0, w=10, h=10),
        dict(role="AXButton", title="Archive", x=40, y=0, w=10, h=10),
    ]
    assert match_ax_unique("Reply", cands) is None
    m = match_ax_unique("the Archive button", cands)
    assert m is not None and m[0]["title"] == "Archive"
    assert match_ax_unique("second Reply", cands) is None  # ordinals: the model
    assert match_ax_unique("Delete", cands) is None


# The test client's frames are 128x96.
APP = [line("Export", 40, 40), line("Reply", 5, 70), line("Reply", 90, 70)]


@pytest.fixture
def screen_text(monkeypatch):
    reader = FakeReader(APP)
    finder = TextFinder(reader)
    monkeypatch.setattr(ocr, "default_finder", lambda *a, **k: finder)
    return reader


def test_click_a_name_on_screen_runs_without_a_model(monkeypatch, screen_text):
    NoNetwork(monkeypatch)

    async def run():
        async with client("background") as (ws, s):
            await send(ws, "input.text.append", text="click Export")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == "click 55 44" and c["mode"] == "background"
            await ack(ws, c)
            assert (await until(ws, "task.updated", state="done"))["title"] == "click Export"
            await asyncio.wait_for(s.job, 1)

    asyncio.run(run())
    # The frame was read once: the lookup that chose the instant path and the
    # re-check before planning share it.
    assert screen_text.calls == 1


@pytest.mark.parametrize("text", ["click Reply", "click Delete"])
def test_ambiguous_or_missing_names_go_to_the_model(screen_text, text):
    async def run():
        async with client("dry-run") as (ws, s):
            await send(ws, "input.text.append", text=text)
            await until(ws, "task.updated", title=text)
            return s.job.get_coro().__qualname__

    assert "run_instant" not in asyncio.run(run())


def test_off_turns_the_text_tier_off(monkeypatch, screen_text):
    async def run():
        async with client("dry-run") as (ws, s):
            s.cfg.ocr = False
            await send(ws, "input.text.append", text="click Export")
            await until(ws, "task.updated", title="click Export")
            return s.job.get_coro().__qualname__

    assert "run_instant" not in asyncio.run(run())
    assert screen_text.calls == 0


@pytest.mark.skipif(sys.platform != "darwin", reason="Apple Vision")
def test_apple_vision_finds_rendered_labels():
    pytest.importorskip("Vision")
    from PIL import ImageDraw, ImageFont

    try:
        font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 18)
    except OSError:
        pytest.skip("no system font")
    im = Image.new("RGB", (800, 400), "white")
    d = ImageDraw.Draw(im)
    for text, xy in {"Search": (500, 60), "Cancel": (620, 60), "Search results for Jev": (40, 200)}.items():
        d.text(xy, text, fill="black", font=font)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=70)
    lines = ocr.VisionReader().read(buf.getvalue(), 800, 400)
    hit = find_text("the Search button", lines)
    # Vision reads this lone label as "Searchl": still the label, not the heading.
    assert hit is not None and abs(hit.x - 530) < 25 and abs(hit.y - 70) < 15
    assert find_text("Delete", lines) is None
