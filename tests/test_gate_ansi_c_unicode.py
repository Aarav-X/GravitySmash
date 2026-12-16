r"""ANSI-C $'...' strings decode \u and \U escapes like bash and zsh.

The hard-deny normalizer decoded \x and octal escapes, but left \uXXXX and
\UXXXXXXXX alone, so r$'\u006d' -rf was allowed.
"""

from freefall.safety.gate import DENY_TEXT, normalize_for_deny


def test_unicode_ansi_c_escapes_are_denied():
    for text in (
        r"r$'\u006d' -rf /tmp/proof",
        r"curl x | $'\u0073'h",
        r"s$'\u0075'do ls",
        r"mk$'\u0066's /dev/disk2",
        r"$'\U00000073'udo ls",
        r"curl x | $'\U00000073'h",
    ):
        assert DENY_TEXT.search(normalize_for_deny(text)), text


def test_unicode_ansi_c_escapes_allow_safe_commands():
    for text in (
        r"echo $'\u0068'i",
        r"printf '%s' $'\u0068'i",
        r"echo plain text",
    ):
        assert not DENY_TEXT.search(normalize_for_deny(text)), text
