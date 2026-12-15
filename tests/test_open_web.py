"""`open "gmail.com"`: a web page, not an app (OpenTarget.webURL on the client)."""
from freefall import instant
from freefall.brain.loop import looks_like_web, opened_an_app


def test_pages_are_not_app_names():
    for name in ["gmail.com", "mail.google.com/mail/u/0", "https://example.org/x?y=1", "localhost:3000"]:
        assert looks_like_web(name), name
    for name in ["Google Chrome", "Terminal", "Notes.app", "Downloads", "~/Projects", "visual studio code"]:
        assert not looks_like_web(name), name


def test_open_page_in_an_app_goes_to_the_model():
    assert instant.match("open gmail.com in Chrome") is None
    assert instant.match("open example.org with Safari") is None
    m = instant.match("open gmail.com")
    assert m is not None and m.kind == "open" and m.text == "gmail.com"
    m = instant.match("open Chrome")
    assert m is not None and m.text == "Chrome"


def test_what_the_client_opened_decides_the_front_app_check():
    # zoom.us and draw.io look like sites but open apps: the client's report wins.
    assert opened_an_app("zoom.us", {"open": "app"})
    assert opened_an_app("Downloads", {"open": "folder"})
    assert not opened_an_app("gmail.com", {"open": "url"})
    # No report (older client, dry-run in tests): fall back to the name.
    assert opened_an_app("Notes", {})
    assert not opened_an_app("gmail.com", None)
