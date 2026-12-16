"""Chinese instant commands: exact phrasing matches locally; multi-step or
ambiguous Chinese requests still fall through to the planner model."""

import pytest

from freefall import instant


@pytest.mark.parametrize(
    ("text", "kind", "extra"),
    [
        ("向下滚动", "scroll", dict(dy=360)),
        ("请向下滚动。", "scroll", dict(dy=360)),
        ("帮我往上滚5格", "scroll", dict(dy=-600)),
        ("往下滑一点", "scroll", dict(dy=120)),
        ("向上滑动很多", "scroll", dict(dy=-960)),
        ("向下翻一页", "scroll", dict(pages=1.0)),
        ("向上翻两页", "scroll", dict(pages=-2.0)),
        ("往下翻半页", "scroll", dict(pages=0.5)),
        ("下一页", "scroll", dict(pages=1.0)),
        ("上一页", "scroll", dict(pages=-1.0)),
        ("再翻一页", "scroll", dict(pages=1.0)),
        ("下一个标签页", "press", dict(keys=("control", "tab"))),
        ("切换到上一个标签页", "press", dict(keys=("control", "shift", "tab"))),
        ("放大", "press", dict(keys=("cmd", "="))),
        ("缩小页面", "press", dict(keys=("cmd", "-"))),
        ("点击", "click", dict(count=1, button="left")),
        ("单击这里", "click", dict(count=1, button="left")),
        ("双击", "click", dict(count=2, button="left")),
        ("右键点击", "click", dict(count=1, button="right")),
        ("撤销", "press", dict(keys=("cmd", "z"))),
        ("请撤回。", "press", dict(keys=("cmd", "z"))),
    ],
)
def test_chinese_instant_commands_match(text, kind, extra):
    m = instant.match(text, platform="macos")
    assert m is not None and m.kind == kind
    for k, v in extra.items():
        assert getattr(m, k) == v


def test_chinese_browser_shortcuts_require_known_browser():
    for text, mac_keys, linux_keys in (
        ("刷新页面", ("cmd", "r"), ("control", "r")),
        ("新建标签页", ("cmd", "t"), ("control", "t")),
        ("后退", ("cmd", "["), ("alt", "left")),
        ("前进", ("cmd", "]"), ("alt", "right")),
        ("页面内查找", ("cmd", "f"), ("control", "f")),
    ):
        assert instant.match(text, platform="macos", app="Mail") is None
        assert instant.match(text, platform="macos", app="Safari") == instant.Intent("press", keys=mac_keys)
        assert instant.match(text, platform="linux", app="Firefox") == instant.Intent("press", keys=linux_keys)


def test_chinese_repeat_only_within_window():
    last = (100.0, 0, 360)
    again = instant.match("再来一次", last_scroll=last, now=110.0)
    assert again == instant.Intent("repeat", dx=0, dy=360, scale=1.0)
    more = instant.match("再多一点", last_scroll=last, now=110.0)
    assert more == instant.Intent("repeat", dx=0, dy=360, scale=0.5)
    assert instant.match("再来一次", last_scroll=last, now=120.0) is None
    assert instant.match("再多一点") is None


@pytest.mark.parametrize(
    "text",
    [
        "向下滚动并点击购买",
        "点击发送按钮",
        "在页面中查找张三",
        "打开设置并开启深色模式",
        "不要撤销",
        "向下滚动500",
        "搜索「撤销」",
    ],
)
def test_chinese_compound_or_quoted_requests_go_to_model(text):
    assert instant.match(text, platform="macos", app="Safari") is None
