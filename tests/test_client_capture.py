"""The client's capture rule and frame building. Pure: synthetic windows and
images, no OS calls, so these run on every platform."""
from io import BytesIO

from PIL import Image

from freefall.capture.gate import encode_jpeg
from freefall.client import plan
from freefall.client.frames import ChangeGrid, FrameHistory, compose
from freefall.client.plan import ProcessIdentity, Rect, Window
from freefall.privacy import FrameGuard, lit_outside_rects

DISPLAY = Rect(0, 0, 1920, 1080)


def win(handle, pid, x, y, w, h, title=""):
    return Window(handle, pid, Rect(x, y, w, h), title)


def test_target_resolves_to_one_process():
    windows = [win(1, 10, 0, 0, 300, 200, "Notes - Draft"), win(2, 20, 0, 0, 300, 200, "Mail"), win(3, 30, 0, 0, 300, 200, "Notes - Old")]
    exe = {10: "Notepad.exe", 20: "mail.exe", 30: "notepad.exe"}.get
    # Two instances of one app: the one in front, and then only that process.
    assert plan.resolve("notepad", windows, exe) == 10
    assert plan.resolve("NOTEPAD.EXE", windows, exe) == 10
    assert plan.resolve("mail", windows, exe) == 20
    assert plan.resolve(" notes - old ", windows, exe) == 30  # exact window title
    assert plan.resolve("30", windows, exe) == 30  # a pid
    assert plan.resolve("notes", windows, exe) is None  # no partial matches
    assert plan.resolve("", windows, exe) is None


def test_only_the_exact_process_is_capturable_and_without_it_capture_is_refused():
    windows = [win(1, 10, 0, 0, 300, 200), win(2, 11, 0, 0, 300, 200), win(3, 10, 50, 50, 4, 4)]
    mine = plan.capturable(10, windows)
    assert [w.handle for w in mine] == [1]  # not the second instance (pid 11), not the 4 px helper
    assert plan.choose("notepad", bool(mine)) == plan.TARGET
    assert plan.choose("notepad", False) == plan.REFUSE  # no window: nothing, never the display
    assert plan.choose(None, True) == plan.REFUSE  # no target app: this client has no whole-display capture
    assert plan.choose("  ", True) == plan.REFUSE


def test_a_reused_pid_is_not_the_bound_process():
    bound = ProcessIdentity(4242, 1000)
    assert plan.still_bound(bound, ProcessIdentity(4242, 1000))
    assert not plan.still_bound(bound, ProcessIdentity(4242, 2000))  # another process under the same pid
    assert not plan.still_bound(bound, None)  # exited


def test_crop_region_is_the_windows_padded_and_clipped_to_their_display():
    assert plan.crop_region([Rect(100, 100, 400, 300), Rect(450, 350, 200, 100)], DISPLAY) == Rect(92, 92, 566, 366)
    assert plan.crop_region([Rect(0, 0, 1920, 1080)], DISPLAY) == DISPLAY  # padding never leaves the display
    assert plan.crop_region([Rect(1800, 1000, 400, 300)], DISPLAY) == Rect(1792, 992, 128, 88)
    assert plan.crop_region([Rect(2000, 100, 400, 300)], DISPLAY) is None  # on another display
    assert plan.crop_region([], DISPLAY) is None
    # A secondary display left of the primary one has negative coordinates.
    assert plan.crop_region([Rect(-1500, 50, 300, 200)], Rect(-1920, 0, 1920, 1080)) == Rect(-1508, 42, 316, 216)


def test_mask_rects_are_the_windows_in_frame_pixels():
    region = Rect(100, 100, 800, 400)
    assert plan.mask_rects([Rect(100, 100, 800, 400)], region, 800, 400) == [[0, 0, 800, 400]]
    assert plan.mask_rects([Rect(300, 200, 200, 100)], region, 400, 200) == [[100, 50, 100, 50]]  # frame at half size
    assert plan.mask_rects([Rect(50, 50, 100, 100)], region, 800, 400) == [[0, 0, 50, 50]]  # clipped to the frame
    assert plan.mask_rects([Rect(2000, 2000, 10, 10)], region, 800, 400) == []


def solid(w, h, color):
    return Image.new("RGB", (w, h), color)


def test_a_frame_holds_the_target_windows_and_black_everywhere_else():
    main, dialog = Rect(100, 100, 400, 300), Rect(450, 350, 200, 100)
    region = plan.crop_region([main, dialog], DISPLAY)
    frame, rects = compose([(dialog, solid(200, 100, "yellow")), (main, solid(400, 300, "white"))], region)
    assert frame.size == (region.w, region.h) and rects == [[358, 258, 200, 100], [8, 8, 400, 300]]
    assert frame.getpixel((0, 0)) == (0, 0, 0) and frame.getpixel((region.w - 1, 20)) == (0, 0, 0)  # padding and gaps
    assert frame.getpixel((10, 10)) == (255, 255, 255)
    assert frame.getpixel((400, 300)) == (255, 255, 0)  # the window in front covers the one behind
    assert frame.getpixel((560, 300)) == (0, 0, 0)  # right of the main window, above the dialog
    # The brain's own check agrees: nothing lit outside the rects the client reports.
    jpeg = encode_jpeg(frame)
    assert FrameGuard(rects, size=frame.size)(jpeg) and lit_outside_rects(jpeg, rects) == 0


def test_a_window_image_never_paints_outside_its_own_rectangle():
    target = Rect(100, 100, 200, 100)
    region = Rect(50, 50, 400, 300)
    # A capture larger than the window (a resize in flight): only the window's rectangle is drawn.
    frame, rects = compose([(target, solid(900, 900, "white"))], region)
    assert rects == [[50, 50, 200, 100]]
    assert frame.getpixel((49, 49)) == (0, 0, 0) and frame.getpixel((250, 150)) == (0, 0, 0)
    assert frame.getpixel((50, 50)) == (255, 255, 255) and frame.getpixel((249, 149)) == (255, 255, 255)
    # A capture smaller than the window leaves the rest black instead of stretching.
    frame, _ = compose([(target, solid(20, 20, "white"))], region)
    assert frame.getpixel((60, 60)) == (255, 255, 255) and frame.getpixel((80, 80)) == (0, 0, 0)


def test_no_window_in_the_region_means_no_frame():
    assert compose([], Rect(0, 0, 300, 200)) is None
    assert compose([(Rect(900, 900, 100, 100), solid(100, 100, "white"))], Rect(0, 0, 300, 200)) is None


def test_frames_are_downscaled_and_rects_follow():
    region = Rect(0, 0, 2560, 1440)
    frame, rects = compose([(Rect(0, 0, 2560, 1440), solid(2560, 1440, "white"))], region, max_edge=1280)
    assert frame.size == (1280, 720) and rects == [[0, 0, 1280, 720]]
    with Image.open(BytesIO(encode_jpeg(frame))) as im:
        assert im.size == (1280, 720)


def test_change_grid_reports_where_the_frame_changed():
    grid = ChangeGrid()
    base = solid(1280, 800, "white")
    assert grid.feed(base) == [0, 0, 1280, 800]  # first frame: everything
    assert grid.feed(base.copy()) is None
    typed = base.copy()
    typed.paste(solid(30, 12, "black"), (600, 400))  # a few typed characters
    x, y, w, h = grid.feed(typed)
    assert x <= 600 and y <= 400 and x + w >= 630 and y + h >= 412 and w < 80 and h < 60
    assert grid.feed(typed) is None
    assert grid.feed(solid(640, 400, "white")) == [0, 0, 640, 400]  # another size: a new picture


def test_stale_target_needs_an_old_frame_and_a_change_near_the_point():
    h = FrameHistory(stale_ms=1500)
    h.record(1, 0.0, [0, 0, 800, 600])
    assert not h.is_stale(1, 5.0, (100, 100))  # nothing newer
    h.record(2, 1.0, [])  # heartbeat: same picture
    assert not h.is_stale(1, 5.0, (100, 100))
    h.record(3, 2.0, [600, 400, 50, 20])
    assert not h.is_stale(1, 5.0, (100, 100))  # changed, but far from the target
    assert h.is_stale(1, 5.0, (620, 410))
    assert not h.is_stale(1, 1.2, (620, 410))  # the frame is still fresh
    assert not h.is_stale(3, 9.0, (620, 410)) and not h.is_stale(99, 9.0, (1, 1)) and not h.is_stale(None, 9.0, (1, 1))
    h.record(4, 3.0, None)  # unknown region: assume it changed
    assert h.is_stale(1, 5.0, (100, 100))
