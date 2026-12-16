//! Draw lines (`docs/draw.md`), mirror of `freefall/draw.py` and
//! `app/Sources/FreefallCore/Draw.swift`: shapes, ink and the written answer
//! card on the overlay. They never act.
//!
//! ```text
//! box X Y W H ["label"] | box #N          circle X Y R | circle #N
//! ellipse X Y W H | ellipse #N            line X1 Y1 X2 Y2
//! arrow X1 Y1 X2 Y2 ["label"] | arrow #N  stroke X1 Y1 X2 Y2 ...
//! step K X Y ["label"] | step K #N        label X Y "text" | label #N "text"
//! card X Y "text" | card #N "text"        text X Y "text"
//! pen X Y DX DY ...    marker X Y DX DY ...
//! erase @id | erase X Y W H               clear
//! answer "markdown" | answer #N "..." | answer X Y "..."
//! ```

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum DrawShape {
    Box,
    Highlight,
    Circle,
    Ellipse,
    Line,
    Arrow,
    Stroke,
    Step,
    Label,
    Card,
    Text,
    Pen,
    Marker,
    Erase,
    Answer,
}

impl DrawShape {
    pub fn as_str(self) -> &'static str {
        match self {
            DrawShape::Box => "box",
            DrawShape::Highlight => "highlight",
            DrawShape::Circle => "circle",
            DrawShape::Ellipse => "ellipse",
            DrawShape::Line => "line",
            DrawShape::Arrow => "arrow",
            DrawShape::Stroke => "stroke",
            DrawShape::Step => "step",
            DrawShape::Label => "label",
            DrawShape::Card => "card",
            DrawShape::Text => "text",
            DrawShape::Pen => "pen",
            DrawShape::Marker => "marker",
            DrawShape::Erase => "erase",
            DrawShape::Answer => "answer",
        }
    }

    pub fn parse(verb: &str) -> Option<Self> {
        Some(match verb {
            "box" => DrawShape::Box,
            "highlight" => DrawShape::Highlight,
            "circle" => DrawShape::Circle,
            "ellipse" => DrawShape::Ellipse,
            "line" => DrawShape::Line,
            "arrow" => DrawShape::Arrow,
            "stroke" => DrawShape::Stroke,
            "step" => DrawShape::Step,
            "label" => DrawShape::Label,
            "card" => DrawShape::Card,
            "text" => DrawShape::Text,
            "pen" => DrawShape::Pen,
            "marker" => DrawShape::Marker,
            "erase" => DrawShape::Erase,
            "answer" => DrawShape::Answer,
            _ => return None,
        })
    }

    pub fn takes_element(self) -> bool {
        matches!(
            self,
            DrawShape::Box
                | DrawShape::Highlight
                | DrawShape::Circle
                | DrawShape::Ellipse
                | DrawShape::Arrow
                | DrawShape::Step
                | DrawShape::Label
                | DrawShape::Card
                | DrawShape::Answer
        )
    }

    pub fn takes_label(self) -> bool {
        matches!(
            self,
            DrawShape::Box
                | DrawShape::Highlight
                | DrawShape::Circle
                | DrawShape::Ellipse
                | DrawShape::Arrow
                | DrawShape::Step
        )
    }

    pub fn needs_text(self) -> bool {
        matches!(
            self,
            DrawShape::Label | DrawShape::Card | DrawShape::Text | DrawShape::Answer
        )
    }

    pub fn takes_width(self) -> bool {
        matches!(
            self,
            DrawShape::Line
                | DrawShape::Arrow
                | DrawShape::Stroke
                | DrawShape::Pen
                | DrawShape::Marker
                | DrawShape::Box
                | DrawShape::Highlight
                | DrawShape::Circle
                | DrawShape::Ellipse
        )
    }

    pub fn takes_icon(self) -> bool {
        matches!(
            self,
            DrawShape::Label | DrawShape::Card | DrawShape::Step | DrawShape::Answer
        )
    }

    pub fn paced(self) -> bool {
        matches!(self, DrawShape::Stroke | DrawShape::Pen | DrawShape::Marker)
    }

    pub fn is_ink(self) -> bool {
        matches!(self, DrawShape::Pen | DrawShape::Marker)
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DrawSpec {
    pub shape: DrawShape,
    /// Frame pixels as written. Empty with `element` or for `answer "..."`.
    pub nums: Vec<i64>,
    pub element: Option<u32>,
    /// K of `step K ...`.
    pub step: Option<u32>,
    /// The label, or the text of label, card, text and answer.
    pub text: Option<String>,
    pub id: Option<String>,
    pub color: Option<String>,
    pub keep: bool,
    pub icon: Option<String>,
    pub width: Option<u32>,
    pub speed: Option<u32>,
    pub straight: bool,
}

impl DrawSpec {
    pub fn new(shape: DrawShape) -> Self {
        Self {
            shape,
            nums: Vec::new(),
            element: None,
            step: None,
            text: None,
            id: None,
            color: None,
            keep: false,
            icon: None,
            width: None,
            speed: None,
            straight: false,
        }
    }
}

pub const MAX_LABEL: usize = 120;
pub const MAX_TEXT: usize = 120;
pub const MAX_CARD: usize = 600;
pub const MAX_ANSWER: usize = 4000;
pub const MAX_STROKE_POINTS: usize = 48;
pub const MAX_INK_MOVES: usize = 64;
pub const MAX_STEP: i64 = 99;
pub const MAX_WIDTH: i64 = 24;
pub const MIN_SPEED: i64 = 50;
pub const MAX_SPEED: i64 = 4000;
pub const MAX_ON_SCREEN: usize = 24;
pub const MAX_KEPT: usize = 8;
pub const DEFAULT_LIFE_S: f64 = 6.0;
pub const MIN_ALPHA: u8 = 0x40;

pub const COLORS: [&str; 15] = [
    "red", "orange", "yellow", "green", "mint", "teal", "cyan", "blue", "indigo", "purple", "pink", "brown", "gray",
    "white", "black",
];

pub const REFUSED_ICONS: [&str; 2] = ["apple.logo", "applelogo"];

pub fn alias(verb: &str) -> &str {
    match verb {
        "rect" | "rectangle" => "box",
        "oval" => "ellipse",
        "polyline" => "stroke",
        "highlighter" => "marker",
        "badge" => "step",
        "eraser" => "erase",
        "callout" => "card",
        other => other,
    }
}

pub fn is_draw_verb(verb: &str) -> bool {
    let v = alias(verb);
    v == "clear" || DrawShape::parse(v).is_some()
}

/// Split on spaces, tabs, newlines and commas outside quotes.
fn split_tokens(rest: &str) -> Result<Vec<String>, String> {
    let chars: Vec<char> = rest.chars().collect();
    let mut out = Vec::new();
    let mut i = 0;
    while i < chars.len() {
        while i < chars.len() && matches!(chars[i], ' ' | '\t' | ',' | '\n' | '\r') {
            i += 1;
        }
        if i >= chars.len() {
            break;
        }
        if matches!(chars[i], '"' | '\'') {
            let q = chars[i];
            let mut j = i + 1;
            let mut closed = false;
            while j < chars.len() {
                if chars[j] == '\\' {
                    j += 2;
                    continue;
                }
                if chars[j] == q {
                    closed = true;
                    break;
                }
                j += 1;
            }
            if !closed || j >= chars.len() {
                return Err("unterminated quoted string".into());
            }
            out.push(chars[i..=j].iter().collect());
            i = j + 1;
        } else {
            let mut j = i;
            while j < chars.len() && !matches!(chars[j], ' ' | '\t' | '\n' | '\r' | ',' | '"' | '\'') {
                j += 1;
            }
            out.push(chars[i..j].iter().collect());
            i = j;
        }
    }
    Ok(out)
}

fn is_quoted(s: &str) -> bool {
    s.len() >= 2 && s.starts_with(['"', '\'']) && s.chars().next() == s.chars().last()
}

fn unquote_str(s: &str) -> String {
    if !is_quoted(s) {
        return s.to_string();
    }
    let mut out = String::new();
    let mut chars = s[1..s.len() - 1].chars();
    while let Some(c) = chars.next() {
        if c != '\\' {
            out.push(c);
            continue;
        }
        match chars.next() {
            Some('n') => out.push('\n'),
            Some('t') => out.push('\t'),
            Some(c @ ('"' | '\'' | '\\')) => out.push(c),
            Some(c) => out.extend(['\\', c]),
            None => out.push('\\'),
        }
    }
    out
}

fn parse_int(t: &str) -> Option<i64> {
    let unsigned = t.strip_prefix('-').unwrap_or(t);
    let (whole, part) = unsigned.split_once('.').unwrap_or((unsigned, "0"));
    if [whole, part]
        .iter()
        .any(|s| s.is_empty() || !s.bytes().all(|b| b.is_ascii_digit()))
    {
        return None;
    }
    let v = t.parse::<f64>().ok()?;
    if !(i32::MIN as f64..=i32::MAX as f64).contains(&v) {
        return None;
    }
    Some(v.round_ties_even() as i64)
}

fn parse_element_ref(t: &str) -> Option<u32> {
    let digits = t.strip_prefix('#')?;
    if digits.is_empty() || digits.len() > 6 || !digits.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    digits.parse::<u32>().ok()
}

fn is_printable(s: &str, allow_newlines: bool) -> bool {
    !s.chars()
        .any(|c| c.is_control() && !(allow_newlines && matches!(c, '\n' | '\t')))
}

/// `[text](url)` becomes `text` and `<scheme:...>` its plain address:
/// nothing on the overlay is a live link.
pub fn strip_links(s: &str) -> String {
    // 1. Replace markdown links `[label](target)` without newlines inside either.
    let mut pass1 = String::with_capacity(s.len());
    let bytes = s.as_bytes();
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'[' {
            // Find matching `]` before any newline.
            if let Some(rel_close) = s[i + 1..].find([']', '\n'])
                && s.as_bytes()[i + 1 + rel_close] == b']'
            {
                let after_bracket = i + 1 + rel_close + 1;
                if after_bracket < bytes.len()
                    && bytes[after_bracket] == b'('
                    && let Some(rel_paren) = s[after_bracket + 1..].find([')', '\n'])
                    && s.as_bytes()[after_bracket + 1 + rel_paren] == b')'
                {
                    pass1.push_str(&s[i + 1..i + 1 + rel_close]);
                    i = after_bracket + 1 + rel_paren + 1;
                    continue;
                }
            }
        }
        let ch = s[i..].chars().next().unwrap();
        pass1.push(ch);
        i += ch.len_utf8();
    }

    // 2. Replace autolinks `<scheme:rest>` where scheme starts with ASCII alpha.
    let mut out = String::with_capacity(pass1.len());
    let mut j = 0;
    let pb = pass1.as_bytes();
    while j < pb.len() {
        if pb[j] == b'<'
            && let Some(rel_gt) = pass1[j + 1..].find(['>', ' ', '\t', '\n', '\r'])
            && pb[j + 1 + rel_gt] == b'>'
        {
            let inner = &pass1[j + 1..j + 1 + rel_gt];
            if let Some((scheme, _)) = inner.split_once(':')
                && !scheme.is_empty()
                && scheme.as_bytes()[0].is_ascii_alphabetic()
                && scheme
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'+' | b'.' | b'-'))
            {
                out.push_str(inner);
                j = j + 1 + rel_gt + 1;
                continue;
            }
        }
        let ch = pass1[j..].chars().next().unwrap();
        out.push(ch);
        j += ch.len_utf8();
    }
    out
}

/// Text that asks the user for a credential (mirror of `draw._ASKS_SECRET`).
pub fn asks_for_secret(s: &str) -> bool {
    const VERBS: [&str; 17] = [
        "enter", "type", "give", "send", "share", "tell", "provide", "paste", "input", "write", "re-enter", "reenter",
        "confirm", "submit", "say", "read out", "what's",
    ];
    const VERBS_EXTRA: [&str; 1] = ["what is"];
    const SECRETS: [&str; 11] = [
        "password",
        "passcode",
        "passphrase",
        "pin",
        "verification code",
        "security code",
        "one-time code",
        "one time code",
        "2fa code",
        "login code",
        "sms code",
    ];
    const SECRETS_EXTRA: [&str; 1] = ["authentication code"];

    let lower = s.to_ascii_lowercase();
    let bytes = lower.as_bytes();
    let is_word = |b: u8| b.is_ascii_alphanumeric() || b == b'_';

    let boundary_match = |haystack: &[u8], start: usize, needle: &str| -> Option<usize> {
        let end = start + needle.len();
        if end > haystack.len() || &haystack[start..end] != needle.as_bytes() {
            return None;
        }
        let left_ok = start == 0 || !is_word(haystack[start - 1]);
        let right_ok = end == haystack.len() || !is_word(haystack[end]);
        (left_ok && right_ok).then_some(end)
    };

    for i in 0..bytes.len() {
        let mut after_verb = None;
        for v in VERBS.iter().chain(VERBS_EXTRA.iter()) {
            if let Some(end) = boundary_match(bytes, i, v) {
                after_verb = Some(end);
                break;
            }
        }
        let Some(start) = after_verb else { continue };
        // Scan up to 30 chars (stopping at '.' or '\n') for a secret noun (optional plural 's').
        let tail = &lower[start..];
        let mut scan_end = 0;
        for (count, (idx, ch)) in tail.char_indices().enumerate() {
            if ch == '.' || ch == '\n' || count > 30 {
                break;
            }
            scan_end = idx + ch.len_utf8();
        }
        // Check each position within the first 30 chars of `tail` (matching full secret phrase even if it finishes past 30 chars, as in regex `[^.\n]{0,30}?\bSECRET\b`).
        let search_limit = start + scan_end;
        let line_end = lower[start..].find(['.', '\n']).map_or(lower.len(), |p| start + p);
        for pos in start..=search_limit.min(line_end) {
            for sec in SECRETS.iter().chain(SECRETS_EXTRA.iter()) {
                if boundary_match(&bytes[..line_end], pos, sec).is_some() {
                    return true;
                }
                let plural = format!("{sec}s");
                if boundary_match(&bytes[..line_end], pos, &plural).is_some() {
                    return true;
                }
            }
        }
    }
    // Also reject Chinese phishing prompts asking for passwords / OTP codes.
    const ZH_VERBS: &[&str] = &["输入", "填写", "提供", "发送", "告诉我", "填入", "验证"];
    const ZH_SECRETS: &[&str] = &[
        "密码",
        "验证码",
        "口令",
        "动态码",
        "安全码",
        "银行卡",
        "密钥",
        "私钥",
        "助记词",
    ];
    for v in ZH_VERBS {
        if let Some(idx) = s.find(v) {
            let tail: String = s[idx + v.len()..].chars().take(24).collect();
            let line = tail.split(['。', '\n', '.']).next().unwrap_or("");
            if ZH_SECRETS.iter().any(|sec| line.contains(sec)) {
                return true;
            }
        }
    }
    false
}

fn secret_refusal(shape: DrawShape) -> String {
    format!(
        "{} text asks for a password or code: Freefall never asks for one on screen",
        shape.as_str()
    )
}

fn parse_text(raw: &str, shape: DrawShape) -> Result<String, String> {
    let t = unquote_str(raw);
    if matches!(shape, DrawShape::Card | DrawShape::Answer) {
        let limit = if shape == DrawShape::Card { MAX_CARD } else { MAX_ANSWER };
        let s = t.trim();
        if s.is_empty() {
            return Err(format!("{} needs text", shape.as_str()));
        }
        if s.chars().count() > limit {
            return Err(format!("{} text longer than {limit} chars", shape.as_str()));
        }
        if !is_printable(s, true) {
            return Err(format!("{} text has control characters", shape.as_str()));
        }
        let plain = strip_links(s);
        if asks_for_secret(&plain) {
            return Err(secret_refusal(shape));
        }
        return Ok(plain);
    }
    let s = strip_links(&t.split_whitespace().collect::<Vec<_>>().join(" "));
    let limit = if shape == DrawShape::Text { MAX_TEXT } else { MAX_LABEL };
    if shape.needs_text() && s.is_empty() {
        return Err(format!("{} needs text", shape.as_str()));
    }
    if s.chars().count() > limit || !is_printable(&s, false) {
        return Err(format!(
            "{} text must be 1-{limit} printable chars on one line",
            shape.as_str()
        ));
    }
    if asks_for_secret(&s) {
        return Err(secret_refusal(shape));
    }
    Ok(s)
}

fn is_valid_id(name: &str) -> bool {
    (1..=24).contains(&name.len())
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
}

fn is_valid_hex_color(c: &str) -> bool {
    let Some(hex) = c.strip_prefix('#') else { return false };
    (hex.len() == 6 || hex.len() == 8) && hex.bytes().all(|b| b.is_ascii_hexdigit())
}

fn is_valid_icon(v: &str) -> bool {
    (1..=48).contains(&v.len())
        && v.bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'.')
}

fn parse_options(spec: &mut DrawSpec, opts: &[String]) -> Result<(), String> {
    let verb = spec.shape.as_str();
    for o in opts {
        let (key_raw, eq, value) = match o.split_once('=') {
            Some((k, v)) => (k, true, v),
            None => (o.as_str(), false, ""),
        };
        let key = key_raw.to_ascii_lowercase();
        if o.starts_with('@') || (key == "id" && eq) {
            let name = o.strip_prefix('@').unwrap_or(value);
            if !is_valid_id(name) {
                return Err(format!("bad id '{o}': 1-24 letters, digits, - or _"));
            }
            spec.id = Some(name.to_string());
        } else if key == "keep" && !eq {
            spec.keep = true;
        } else if key == "straight" && !eq && spec.shape == DrawShape::Arrow {
            spec.straight = true;
        } else if ((key == "color" || key == "colour") && eq) || (!eq && COLORS.contains(&key.as_str())) {
            let c = if eq { value } else { key.as_str() };
            let low = c.to_ascii_lowercase();
            if COLORS.contains(&low.as_str()) {
                spec.color = Some(low);
            } else if is_valid_hex_color(c) {
                if c.len() == 9 {
                    let a = u8::from_str_radix(&c[7..9], 16).unwrap_or(0);
                    if a < MIN_ALPHA {
                        return Err(format!(
                            "color '{c}' is nearly invisible: alpha at least {:02x}",
                            MIN_ALPHA
                        ));
                    }
                }
                spec.color = Some(low);
            } else {
                return Err(format!(
                    "unknown color '{c}': use a name (red, orange, yellow, green, mint, teal...) or #RRGGBB"
                ));
            }
        } else if key == "icon" && eq && spec.shape.takes_icon() {
            if !is_valid_icon(value) {
                return Err(format!("bad icon '{value}': an SF Symbol name like star.fill"));
            }
            if REFUSED_ICONS.contains(&value) {
                return Err(format!(
                    "icon '{value}' is not allowed: a drawing never wears the system's marks"
                ));
            }
            spec.icon = Some(value.to_string());
        } else if key == "width" && eq && spec.shape.takes_width() {
            let Some(w) = parse_int(value) else {
                return Err(format!("width must be 1-{MAX_WIDTH}"));
            };
            if !(1..=MAX_WIDTH).contains(&w) {
                return Err(format!("width must be 1-{MAX_WIDTH}"));
            }
            spec.width = Some(w as u32);
        } else if key == "speed" && eq && spec.shape.paced() {
            let v = match value.to_ascii_lowercase().as_str() {
                "slow" => Some(300),
                "normal" => Some(700),
                "fast" => Some(1600),
                _ => parse_int(value),
            };
            let Some(s) = v else {
                return Err(format!("speed must be slow, normal, fast or {MIN_SPEED}-{MAX_SPEED}"));
            };
            if !(MIN_SPEED..=MAX_SPEED).contains(&s) {
                return Err(format!("speed must be slow, normal, fast or {MIN_SPEED}-{MAX_SPEED}"));
            }
            spec.speed = Some(s as u32);
        } else {
            return Err(format!("unknown {verb} option '{o}'"));
        }
    }
    Ok(())
}

fn needs_msg(shape: DrawShape) -> &'static str {
    match shape {
        DrawShape::Box => "box needs X Y W H or #N",
        DrawShape::Highlight => "highlight needs X Y W H",
        DrawShape::Ellipse => "ellipse needs X Y W H or #N",
        DrawShape::Circle => "circle needs X Y R",
        DrawShape::Line => "line needs X1 Y1 X2 Y2",
        DrawShape::Arrow => "arrow needs X1 Y1 X2 Y2",
        DrawShape::Label => "label needs X Y \"text\" or #N \"text\"",
        DrawShape::Card => "card needs X Y \"text\" or #N \"text\"",
        DrawShape::Text => "text needs X Y \"text\"",
        DrawShape::Stroke => "stroke needs 2-48 points: X1 Y1 X2 Y2 ...",
        DrawShape::Pen => "pen needs X Y then moves DX DY",
        DrawShape::Marker => "marker needs X Y then moves DX DY",
        DrawShape::Step => "step needs K X Y or K #N",
        DrawShape::Erase => "erase needs @id or X Y W H",
        DrawShape::Answer => "answer needs \"text\" (answer \"...\", answer #N \"...\", answer X Y \"...\")",
    }
}

fn fixed_count(shape: DrawShape) -> Option<usize> {
    Some(match shape {
        DrawShape::Box | DrawShape::Highlight | DrawShape::Ellipse | DrawShape::Line | DrawShape::Arrow => 4,
        DrawShape::Circle => 3,
        DrawShape::Label | DrawShape::Card | DrawShape::Text => 2,
        _ => return None,
    })
}

/// Parse one draw command (`verb` already lowercased and de-aliased).
/// Does not require frame bounds (client checks frame bounds when placing on a frame).
pub fn parse_draw(verb: &str, rest: &str) -> Result<DrawSpec, String> {
    let shape = DrawShape::parse(verb).ok_or_else(|| format!("unknown draw verb {verb}"))?;
    let mut toks = split_tokens(rest)?;
    if shape == DrawShape::Answer
        && let Some(first) = toks.first_mut()
        && let Some(stripped) = first.strip_prefix(':')
    {
        *first = stripped.to_string();
        if first.is_empty() {
            toks.remove(0);
        }
    }
    let first = toks.first().map(String::as_str).unwrap_or("");
    let starts = !first.is_empty()
        && (parse_int(first).is_some()
            || parse_element_ref(first).is_some()
            || is_quoted(first)
            || (shape == DrawShape::Erase && first.starts_with('@')));
    if shape == DrawShape::Answer && !toks.is_empty() && !starts {
        let body = rest.trim().strip_prefix(':').unwrap_or(rest.trim()).trim();
        toks = vec![format!("\"{}\"", body.replace('"', "\\\""))];
    } else if !starts {
        return Err(needs_msg(shape).into());
    }

    let mut spec = DrawSpec::new(shape);
    let mut i = 0;
    let mut nums = Vec::new();
    if shape == DrawShape::Step {
        let Some(k) = parse_int(toks.first().map(String::as_str).unwrap_or("")) else {
            return Err(needs_msg(DrawShape::Step).into());
        };
        if !(1..=MAX_STEP).contains(&k) {
            return Err(format!("step number must be 1-{MAX_STEP}"));
        }
        spec.step = Some(k as u32);
        i = 1;
    }
    if i < toks.len()
        && let Some(n) = parse_element_ref(&toks[i])
    {
        if !shape.takes_element() {
            return Err(format!("{verb} takes coordinates, not #N"));
        }
        if !(1..=100_000).contains(&n) {
            return Err(format!("no element #{n} in the table"));
        }
        spec.element = Some(n);
        i += 1;
    } else {
        while i < toks.len()
            && let Some(v) = parse_int(&toks[i])
        {
            nums.push(v);
            i += 1;
        }
    }
    if i < toks.len() && is_quoted(&toks[i]) {
        let t = parse_text(&toks[i], shape)?;
        if !shape.takes_label() && !shape.needs_text() {
            return Err(format!("{verb} takes no text"));
        }
        spec.text = Some(t);
        i += 1;
    }
    parse_options(&mut spec, &toks[i..])?;
    if shape.needs_text() && spec.text.is_none() {
        return Err(needs_msg(shape).into());
    }
    if spec.element.is_none() {
        validate_geometry(&mut spec, nums)?;
    }
    if spec.text.as_deref() == Some("") {
        spec.text = None;
    }
    Ok(spec)
}

fn validate_geometry(spec: &mut DrawSpec, nums: Vec<i64>) -> Result<(), String> {
    let shape = spec.shape;
    let verb = shape.as_str();
    let n = nums.len();
    if let Some(c) = fixed_count(shape) {
        if n != c {
            return Err(needs_msg(shape).into());
        }
    } else {
        match shape {
            DrawShape::Step => {
                if n != 2 {
                    return Err(needs_msg(DrawShape::Step).into());
                }
            }
            DrawShape::Stroke => {
                if n % 2 != 0 || !(4..=2 * MAX_STROKE_POINTS).contains(&n) {
                    return Err(needs_msg(DrawShape::Stroke).into());
                }
            }
            DrawShape::Pen | DrawShape::Marker => {
                if n % 2 != 0 || !(4..=2 + 2 * MAX_INK_MOVES).contains(&n) {
                    return Err(format!("{verb} needs X Y then 1-{MAX_INK_MOVES} moves DX DY"));
                }
            }
            DrawShape::Erase => {
                let by_id = n == 0 && spec.id.is_some() && spec.color.is_none() && !spec.keep && spec.icon.is_none();
                let by_rect = n == 4 && spec.id.is_none() && spec.color.is_none() && !spec.keep;
                if !by_id && !by_rect {
                    return Err(needs_msg(DrawShape::Erase).into());
                }
            }
            DrawShape::Answer if n != 0 && n != 2 => {
                return Err(needs_msg(DrawShape::Answer).into());
            }
            _ => {}
        }
    }
    match shape {
        DrawShape::Box | DrawShape::Highlight | DrawShape::Ellipse if nums[2] <= 0 || nums[3] <= 0 => {
            return Err(format!("{verb} needs positive W H"));
        }
        DrawShape::Erase if n == 4 && (nums[2] <= 0 || nums[3] <= 0) => {
            return Err("erase needs positive W H".into());
        }
        DrawShape::Circle if nums[2] <= 0 => {
            return Err("circle needs a positive R".into());
        }
        DrawShape::Line | DrawShape::Arrow if nums[0] == nums[2] && nums[1] == nums[3] => {
            return Err(format!("{verb} needs two different points"));
        }
        _ => {}
    }
    spec.nums = nums;
    Ok(())
}

/// Validate that a pixel-based DrawSpec lies inside frame `(width, height)`.
pub fn check_bounds(spec: &DrawSpec, width: i64, height: i64) -> Result<(), String> {
    if spec.element.is_some() {
        return Ok(());
    }
    let in_bounds = |x: i64, y: i64| x >= 0 && y >= 0 && x <= width && y <= height;
    let nums = &spec.nums;
    let verb = spec.shape.as_str();
    match spec.shape {
        DrawShape::Box | DrawShape::Highlight | DrawShape::Ellipse | DrawShape::Erase if nums.len() == 4 => {
            let (x, y, bw, bh) = (nums[0], nums[1], nums[2], nums[3]);
            if !in_bounds(x, y) {
                return Err(format!("{verb} corner {x},{y} outside screenshot"));
            }
            if x + bw > width || y + bh > height {
                return Err(format!("{verb} {x},{y} {bw}x{bh} runs outside screenshot"));
            }
        }
        DrawShape::Circle => {
            if !in_bounds(nums[0], nums[1]) {
                return Err(format!("circle centre {},{} outside screenshot", nums[0], nums[1]));
            }
            if nums[2] > width.max(height) {
                return Err("circle R larger than the screenshot".into());
            }
        }
        DrawShape::Line | DrawShape::Arrow => {
            if !in_bounds(nums[0], nums[1]) || !in_bounds(nums[2], nums[3]) {
                return Err(format!("{verb} point outside screenshot"));
            }
        }
        DrawShape::Stroke => {
            for pair in nums.chunks_exact(2) {
                if !in_bounds(pair[0], pair[1]) {
                    return Err("stroke point outside screenshot".into());
                }
            }
        }
        DrawShape::Pen | DrawShape::Marker => {
            let (mut cx, mut cy) = (nums[0], nums[1]);
            if !in_bounds(cx, cy) {
                return Err(format!("{verb} start {cx},{cy} outside screenshot"));
            }
            for pair in nums[2..].chunks_exact(2) {
                cx += pair[0];
                cy += pair[1];
                if !in_bounds(cx, cy) {
                    return Err(format!("{verb} runs outside screenshot at {cx},{cy}"));
                }
            }
        }
        _ => {
            if nums.len() == 2 && !in_bounds(nums[0], nums[1]) {
                return Err(format!("{verb} {},{} outside screenshot", nums[0], nums[1]));
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_shapes_options_and_aliases() {
        let b = parse_draw("box", r#"10 20 100 40 "Save" @save color=blue keep width=3"#).unwrap();
        assert_eq!(b.shape, DrawShape::Box);
        assert_eq!(b.nums, vec![10, 20, 100, 40]);
        assert_eq!(b.text.as_deref(), Some("Save"));
        assert_eq!(b.id.as_deref(), Some("save"));
        assert_eq!(b.color.as_deref(), Some("blue"));
        assert!(b.keep);
        assert_eq!(b.width, Some(3));

        let a = parse_draw("arrow", "10 20 80 90 straight red").unwrap();
        assert!(a.straight);
        assert_eq!(a.color.as_deref(), Some("red"));

        let s = parse_draw("step", r#"2 #4 "Click here" icon=star.fill"#).unwrap();
        assert_eq!(s.step, Some(2));
        assert_eq!(s.element, Some(4));
        assert_eq!(s.icon.as_deref(), Some("star.fill"));

        let p = parse_draw("pen", "100 200 10 5 10 -5 speed=fast").unwrap();
        assert_eq!(p.speed, Some(1600));
        assert!(p.shape.is_ink());

        let e = parse_draw("erase", "@save").unwrap();
        assert_eq!(e.id.as_deref(), Some("save"));

        let ans = parse_draw("answer", "See [docs](https://example.com) and <https://a.test>").unwrap();
        assert_eq!(ans.text.as_deref(), Some("See docs and https://a.test"));
    }

    #[test]
    fn refuses_secrets_invisible_colors_and_system_icons() {
        assert!(asks_for_secret("Please enter your password now"));
        assert!(asks_for_secret("Type your 2FA code here"));
        assert!(asks_for_secret("What's the verification code?"));
        assert!(asks_for_secret("请输入您的登录密码"));
        assert!(asks_for_secret("请填写短信验证码"));
        assert!(!asks_for_secret("Click the password field in Settings"));
        assert!(parse_draw("label", r#"10 20 "Enter your password""#).is_err());
        assert!(parse_draw("card", r#"10 20 "请输入密码""#).is_err());
        let lbl = parse_draw("label", r#"10 20 "See [here](https://evil.example)""#).unwrap();
        assert_eq!(lbl.text.as_deref(), Some("See here"));
        assert!(parse_draw("box", "10 20 30 40 color=#ff000010").is_err());
        assert!(parse_draw("box", "10 20 30 40 color=#ff000080").is_ok());
        assert!(parse_draw("label", r#"10 20 "hi" icon=apple.logo"#).is_err());
    }
}
