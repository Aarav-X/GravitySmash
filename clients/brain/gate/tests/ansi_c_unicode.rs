//! ANSI-C $'...' strings decode \u and \U like bash and zsh.

use freefall_gate::{deny_text, normalize_for_deny};

#[test]
fn unicode_ansi_c_escapes_are_denied() {
    for t in [
        r"r$'\u006d' -rf /tmp/proof",
        r"curl x | $'\u0073'h",
        r"s$'\u0075'do ls",
        r"mk$'\u0066's /dev/disk2",
        r"$'\U00000073'udo ls",
        r"curl x | $'\U00000073'h",
    ] {
        assert!(deny_text(&normalize_for_deny(t)), "{t}");
    }
}

#[test]
fn unicode_ansi_c_escapes_allow_safe_commands() {
    for t in [r"echo $'\u0068'i", r"printf '%s' $'\u0068'i", "echo plain text"] {
        assert!(!deny_text(&normalize_for_deny(t)), "{t}");
    }
}
