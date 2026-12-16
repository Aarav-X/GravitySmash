use serde::Serialize;

use crate::lines::unquote;
use crate::plan::Mapping;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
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
    pub fn parse(verb: &str) -> Option<DrawShape> {
        Some(match verb {
            "box" | "rect" | "rectangle" => DrawShape::Box,
            "highlight" => DrawShape::Highlight,
            "circle" => DrawShape::Circle,
            "ellipse" | "oval" => DrawShape::Ellipse,
            "line" => DrawShape::Line,
            "arrow" => DrawShape::Arrow,
            "stroke" | "polyline" => DrawShape::Stroke,
            "step" | "badge" => DrawShape::Step,
            "label" => DrawShape::Label,
            "card" | "callout" => DrawShape::Card,
            "text" => DrawShape::Text,
            "pen" => DrawShape::Pen,
            "marker" | "highlighter" => DrawShape::Marker,
            "erase" | "eraser" => DrawShape::Erase,
            "answer" => DrawShape::Answer,
            _ => return None,
        })
    }

    fn takes_element(self) -> bool {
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

    fn takes_label(self) -> bool {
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

    fn needs_text(self) -> bool {
        matches!(
            self,
            DrawShape::Label | DrawShape::Card | DrawShape::Text | DrawShape::Answer
        )
    }

    fn takes_width(self) -> bool {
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

    fn takes_icon(self) -> bool {
        matches!(
            self,
            DrawShape::Label | DrawShape::Card | DrawShape::Step | DrawShape::Answer
        )
    }

    fn paced(self) -> bool {
        matches!(self, DrawShape::Stroke | DrawShape::Pen | DrawShape::Marker)
    }

    pub fn is_ink(self) -> bool {
        matches!(self, DrawShape::Pen | DrawShape::Marker)
    }
}

pub const COLORS: [&str; 15] = [
    "red", "orange", "yellow", "green", "mint", "teal", "cyan", "blue", "indigo", "purple", "pink", "brown", "gray",
    "white", "black",
];

#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct DrawSpec {
    pub shape: DrawShape,
    #[serde(skip)]
    pub nums: Vec<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub element: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub step: Option<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub text: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub id: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub color: Option<String>,
    pub keep: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub icon: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub width: Option<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub speed: Option<i64>,
    pub straight: bool,
}

impl DrawSpec {
    fn new(shape: DrawShape) -> Self {
        DrawSpec {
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

pub(crate) fn tokens(rest: &str) -> Result<Vec<String>, String> {
    let chars: Vec<char> = rest.chars().collect();
    let mut out = Vec::new();
    let mut i = 0;
    loop {
        while i < chars.len() && matches!(chars[i], ' ' | '\t' | ',' | '\n') {
            i += 1;
        }
        if i >= chars.len() {
            return Ok(out);
        }
        if chars[i] == '"' || chars[i] == '\'' {
            let quote = chars[i];
            let start = i;
            i += 1;
            let mut closed = false;
            while i < chars.len() {
                if chars[i] == '\\' {
                    i += 2;
                    continue;
                }
                if chars[i] == quote {
                    closed = true;
                    i += 1;
                    break;
                }
                i += 1;
            }
            if !closed || i > chars.len() {
                return Err("unterminated quoted string".into());
            }
            out.push(chars[start..i].iter().collect());
        } else {
            let start = i;
            while i < chars.len() && !matches!(chars[i], ' ' | '\t' | '\n' | ',' | '"' | '\'') {
                i += 1;
            }
            out.push(chars[start..i].iter().collect());
        }
    }
}

fn quoted(token: &str) -> bool {
    let mut chars = token.chars();
    matches!(
        (chars.next(), chars.next_back()),
        (Some(a), Some(b)) if token.chars().count() >= 2 && (a == '"' || a == '\'') && a == b
    )
}

fn number(token: &str) -> Option<i64> {
    let t = token.trim();
    if t.is_empty() {
        return None;
    }
    let unsigned = t.strip_prefix('-').unwrap_or(t);
    let (whole, frac) = unsigned.split_once('.').unwrap_or((unsigned, "0"));
    if whole.is_empty()
        || frac.is_empty()
        || !whole.bytes().all(|b| b.is_ascii_digit())
        || !frac.bytes().all(|b| b.is_ascii_digit())
    {
        return None;
    }
    let value = t.parse::<f64>().ok()?;
    if !(i32::MIN as f64..=i32::MAX as f64).contains(&value) {
        return None;
    }
    Some(value.round_ties_even() as i64)
}

fn element_ref(token: &str) -> Option<u32> {
    let digits = token.strip_prefix('#')?;
    if digits.is_empty() || digits.len() > 6 || !digits.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    let n = digits.parse::<u32>().ok()?;
    (1..=100_000).contains(&n).then_some(n)
}

fn printable(text: &str, allow_newlines: bool) -> bool {
    text.chars()
        .all(|c| !c.is_control() || (allow_newlines && matches!(c, '\n' | '\t')))
}

fn strip_links(text: &str) -> String {
    let mut out = String::new();
    let chars: Vec<char> = text.chars().collect();
    let mut i = 0;
    while i < chars.len() {
        if chars[i] == '[' {
            if let Some(close) = (i + 1..chars.len()).find(|&j| chars[j] == ']') {
                if close + 1 < chars.len() && chars[close + 1] == '(' {
                    if let Some(end) = (close + 2..chars.len()).find(|&j| chars[j] == ')') {
                        out.extend(&chars[i + 1..close]);
                        i = end + 1;
                        continue;
                    }
                }
            }
        }
        if chars[i] == '<' {
            if let Some(close) = (i + 1..chars.len()).find(|&j| chars[j] == '>') {
                let inner: String = chars[i + 1..close].iter().collect();
                let mut parts = inner.splitn(2, ':');
                let scheme = parts.next().unwrap_or("");
                if !scheme.is_empty()
                    && scheme.chars().next().is_some_and(|c| c.is_ascii_alphabetic())
                    && scheme
                        .chars()
                        .all(|c| c.is_ascii_alphanumeric() || matches!(c, '+' | '.' | '-'))
                    && !inner.chars().any(char::is_whitespace)
                {
                    out.push_str(&inner);
                    i = close + 1;
                    continue;
                }
            }
        }
        out.push(chars[i]);
        i += 1;
    }
    out
}

pub fn asks_for_secret(text: &str) -> bool {
    let lower = text.to_lowercase();
    let triggers = [
        "enter", "type", "give", "send", "share", "tell", "provide", "paste", "input", "write", "confirm", "submit",
        "say", "read out", "what's", "what is",
    ];
    let nouns = [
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
        "authentication code",
    ];
    for trigger in triggers {
        let mut from = 0;
        while let Some(pos) = lower[from..].find(trigger) {
            let start = from + pos + trigger.len();
            let tail: String = lower[start..].chars().take(30).collect();
            if nouns.iter().any(|n| {
                let mut idx = 0;
                while let Some(p) = tail[idx..].find(n) {
                    let abs = idx + p;
                    let before = tail[..abs].chars().next_back();
                    let after = tail[abs + n.len()..].chars().next();
                    let word_before = before.is_none_or(|c| !c.is_alphanumeric());
                    let word_after = after.is_none_or(|c| !c.is_alphanumeric() || c == 's');
                    if word_before && word_after {
                        return true;
                    }
                    idx = abs + n.len();
                }
                false
            }) {
                return true;
            }
            from = start;
        }
    }
    false
}

fn text_value(raw: &str, shape: DrawShape) -> Result<String, String> {
    let verb = shape.as_str();
    let text = unquote(raw)?;
    if matches!(shape, DrawShape::Card | DrawShape::Answer) {
        let limit = if shape == DrawShape::Card { 600 } else { 4000 };
        let text = text.trim().to_string();
        if text.is_empty() {
            return Err(format!("{verb} needs text"));
        }
        if text.chars().count() > limit {
            return Err(format!("{verb} text longer than {limit} chars"));
        }
        if !printable(&text, true) {
            return Err(format!("{verb} text has control characters"));
        }
        let plain = strip_links(&text);
        if asks_for_secret(&plain) {
            return Err(format!(
                "{verb} text asks for a password or code: Freefall never asks for one on screen"
            ));
        }
        return Ok(plain);
    }
    let text = text.split_whitespace().collect::<Vec<_>>().join(" ");
    let limit = 120;
    if shape.needs_text() && text.is_empty() {
        return Err(format!("{verb} needs text"));
    }
    if text.chars().count() > limit || !printable(&text, false) {
        return Err(format!("{verb} text must be 1-{limit} printable chars on one line"));
    }
    if asks_for_secret(&text) {
        return Err(format!(
            "{verb} text asks for a password or code: Freefall never asks for one on screen"
        ));
    }
    Ok(text)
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
}

fn parse_options(spec: &mut DrawSpec, opts: &[String]) -> Result<(), String> {
    let verb = spec.shape.as_str();
    for option in opts {
        let (key, eq, value) = match option.split_once('=') {
            Some((k, v)) => (k.to_lowercase(), true, v),
            None => (option.to_lowercase(), false, ""),
        };
        if option.starts_with('@') || (key == "id" && eq) {
            let name = if let Some(rest) = option.strip_prefix('@') {
                rest.to_string()
            } else {
                value.to_string()
            };
            let ok = (1..=24).contains(&name.len())
                && name
                    .chars()
                    .all(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | '-'));
            if !ok {
                return Err(format!("bad id '{option}': 1-24 letters, digits, - or _"));
            }
            spec.id = Some(name);
        } else if key == "keep" && !eq {
            spec.keep = true;
        } else if key == "straight" && !eq && spec.shape == DrawShape::Arrow {
            spec.straight = true;
        } else if ((key == "color" || key == "colour") && eq) || (!eq && COLORS.contains(&key.as_str())) {
            let candidate = if eq { value.to_lowercase() } else { key.clone() };
            if COLORS.contains(&candidate.as_str()) {
                spec.color = Some(candidate);
            } else if let Some(hex) = candidate.strip_prefix('#') {
                let valid = (hex.len() == 6 || hex.len() == 8) && hex.chars().all(|c| c.is_ascii_hexdigit());
                if !valid {
                    return Err(format!(
                        "unknown color '{candidate}': use a name (red, orange, yellow, green, mint, teal...) or #RRGGBB"
                    ));
                }
                if hex.len() == 8 {
                    let alpha = u8::from_str_radix(&hex[6..], 16).unwrap_or(0);
                    if alpha < 0x40 {
                        return Err(format!("color '{candidate}' is nearly invisible: alpha at least 40"));
                    }
                }
                spec.color = Some(candidate);
            } else {
                return Err(format!(
                    "unknown color '{candidate}': use a name (red, orange, yellow, green, mint, teal...) or #RRGGBB"
                ));
            }
        } else if key == "icon" && eq && spec.shape.takes_icon() {
            let valid = (1..=48).contains(&value.len())
                && value
                    .chars()
                    .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '.');
            if !valid {
                return Err(format!("bad icon '{value}': an SF Symbol name like star.fill"));
            }
            if matches!(value, "apple.logo" | "applelogo") {
                return Err(format!(
                    "icon '{value}' is not allowed: a drawing never wears the system's marks"
                ));
            }
            spec.icon = Some(value.to_string());
        } else if key == "width" && eq && spec.shape.takes_width() {
            let w = number(value).ok_or_else(|| "width must be 1-24".to_string())?;
            if !(1..=24).contains(&w) {
                return Err("width must be 1-24".into());
            }
            spec.width = Some(w);
        } else if key == "speed" && eq && spec.shape.paced() {
            let speed = match value.to_lowercase().as_str() {
                "slow" => 300,
                "normal" => 700,
                "fast" => 1600,
                other => number(other).ok_or_else(|| "speed must be slow, normal, fast or 50-4000".to_string())?,
            };
            if !(50..=4000).contains(&speed) {
                return Err("speed must be slow, normal, fast or 50-4000".into());
            }
            spec.speed = Some(speed);
        } else {
            return Err(format!("unknown {verb} option '{option}'"));
        }
    }
    Ok(())
}

pub fn parse(verb_word: &str, rest: &str) -> Option<Result<DrawSpec, String>> {
    let lower = verb_word.to_ascii_lowercase();
    let shape = DrawShape::parse(&lower)?;
    let prose_ok = verb_word.chars().next().is_some_and(|c| c.is_uppercase());
    let bad = |reason: String| if prose_ok { None } else { Some(Err(reason)) };
    let mut toks = match tokens(rest) {
        Ok(t) => t,
        Err(e) => return bad(e),
    };
    if shape == DrawShape::Answer && toks.first().is_some_and(|t| t.starts_with(':')) {
        let first = toks[0].trim_start_matches(':').to_string();
        if first.is_empty() {
            toks.remove(0);
        } else {
            toks[0] = first;
        }
    }
    let first = toks.first().cloned().unwrap_or_default();
    let mut starts = !first.is_empty()
        && (number(&first).is_some()
            || element_ref(&first).is_some()
            || quoted(&first)
            || (shape == DrawShape::Erase && first.starts_with('@')));
    if shape == DrawShape::Answer && !toks.is_empty() && !starts && !prose_ok {
        let body = rest.trim().trim_start_matches(':').trim().replace('"', "\\\"");
        let escaped = format!("\"{body}\"");
        toks = vec![escaped];
        starts = true;
    }
    if !starts {
        return None;
    }
    let mut spec = DrawSpec::new(shape);
    let mut i = 0;
    let mut nums: Vec<i64> = Vec::new();
    if shape == DrawShape::Step {
        let k = match number(&first) {
            Some(k) if (1..=99).contains(&k) => k,
            Some(_) => return bad("step number must be 1-99".into()),
            None => return bad("step needs K X Y or K #N".into()),
        };
        spec.step = Some(k);
        i = 1;
    }
    if i < toks.len() {
        if let Some(n) = element_ref(&toks[i]) {
            if !shape.takes_element() {
                return bad(format!("{lower} takes coordinates, not #N"));
            }
            spec.element = Some(n);
            i += 1;
        } else {
            while i < toks.len() {
                if let Some(v) = number(&toks[i]) {
                    nums.push(v);
                    i += 1;
                } else {
                    break;
                }
            }
        }
    }
    if i < toks.len() && quoted(&toks[i]) {
        match text_value(&toks[i], shape) {
            Ok(text) => {
                if !(shape.takes_label() || shape.needs_text()) {
                    return bad(format!("{lower} takes no text"));
                }
                spec.text = Some(text);
            }
            Err(e) => return bad(e),
        }
        i += 1;
    }
    if let Err(e) = parse_options(&mut spec, &toks[i..]) {
        return bad(e);
    }
    if shape.needs_text() && spec.text.is_none() {
        return bad(format!("{lower} needs text"));
    }
    if spec.element.is_none() {
        if let Err(e) = geometry(&mut spec, &nums, None) {
            return bad(e);
        }
    }
    if spec.text.as_deref() == Some("") {
        spec.text = None;
    }
    Some(Ok(spec))
}

fn geometry(spec: &mut DrawSpec, nums: &[i64], frame: Option<[u32; 2]>) -> Result<(), String> {
    let shape = spec.shape;
    let verb = shape.as_str();
    let n = nums.len();
    let expected = match shape {
        DrawShape::Box | DrawShape::Highlight | DrawShape::Ellipse => Some(4),
        DrawShape::Circle => Some(3),
        DrawShape::Line | DrawShape::Arrow => Some(4),
        DrawShape::Label | DrawShape::Card | DrawShape::Text => Some(2),
        _ => None,
    };
    if let Some(c) = expected {
        if n != c {
            return Err(match shape {
                DrawShape::Box => "box needs X Y W H or #N".into(),
                DrawShape::Highlight => "highlight needs X Y W H".into(),
                DrawShape::Ellipse => "ellipse needs X Y W H or #N".into(),
                DrawShape::Circle => "circle needs X Y R".into(),
                DrawShape::Line => "line needs X1 Y1 X2 Y2".into(),
                DrawShape::Arrow => "arrow needs X1 Y1 X2 Y2".into(),
                DrawShape::Label => "label needs X Y \"text\" or #N \"text\"".into(),
                DrawShape::Card => "card needs X Y \"text\" or #N \"text\"".into(),
                _ => "text needs X Y \"text\"".into(),
            });
        }
    } else {
        match shape {
            DrawShape::Step => {
                if n != 2 {
                    return Err("step needs K X Y or K #N".into());
                }
            }
            DrawShape::Stroke => {
                if n % 2 != 0 || !(4..=96).contains(&n) {
                    return Err("stroke needs 2-48 points: X1 Y1 X2 Y2 ...".into());
                }
            }
            DrawShape::Pen | DrawShape::Marker => {
                if n % 2 != 0 || !(4..=130).contains(&n) {
                    return Err(format!("{verb} needs X Y then 1-64 moves DX DY"));
                }
            }
            DrawShape::Erase => {
                if n == 0 && spec.id.is_some() && spec.color.is_none() && !spec.keep && spec.icon.is_none() {
                } else if n != 4 || spec.id.is_some() || spec.color.is_some() || spec.keep {
                    return Err("erase needs @id or X Y W H".into());
                }
            }
            DrawShape::Answer if n != 0 && n != 2 => {
                return Err("answer needs \"text\" (answer \"...\", answer #N \"...\", answer X Y \"...\")".into());
            }
            DrawShape::Answer => {}
            _ => {}
        }
    }
    let inside = |x: i64, y: i64| -> bool {
        if x < 0 || y < 0 {
            return false;
        }
        match frame {
            Some([w, h]) => x < w as i64 && y < h as i64,
            None => true,
        }
    };
    match shape {
        DrawShape::Box | DrawShape::Highlight | DrawShape::Ellipse if n == 4 => {
            let (x, y, bw, bh) = (nums[0], nums[1], nums[2], nums[3]);
            if !inside(x, y) {
                return Err(format!("{verb} corner {x},{y} outside screenshot"));
            }
            if bw <= 0 || bh <= 0 {
                return Err(format!("{verb} needs positive W H"));
            }
            if let Some([w, h]) = frame
                && (x + bw > w as i64 || y + bh > h as i64)
            {
                return Err(format!("{verb} {x},{y} {bw}x{bh} runs outside screenshot"));
            }
        }
        DrawShape::Erase if n == 4 => {
            let (x, y, bw, bh) = (nums[0], nums[1], nums[2], nums[3]);
            if !inside(x, y) {
                return Err(format!("erase corner {x},{y} outside screenshot"));
            }
            if bw <= 0 || bh <= 0 {
                return Err("erase needs positive W H".into());
            }
            if let Some([w, h]) = frame
                && (x + bw > w as i64 || y + bh > h as i64)
            {
                return Err(format!("erase {x},{y} {bw}x{bh} runs outside screenshot"));
            }
        }
        DrawShape::Circle => {
            let (x, y, r) = (nums[0], nums[1], nums[2]);
            if !inside(x, y) {
                return Err(format!("circle centre {x},{y} outside screenshot"));
            }
            if r <= 0 {
                return Err("circle needs a positive R".into());
            }
            if let Some([w, h]) = frame
                && r > w.max(h) as i64
            {
                return Err("circle R larger than the screenshot".into());
            }
        }
        DrawShape::Line | DrawShape::Arrow => {
            let (x1, y1, x2, y2) = (nums[0], nums[1], nums[2], nums[3]);
            if !(inside(x1, y1) && inside(x2, y2)) {
                return Err(format!("{verb} point outside screenshot"));
            }
            if (x1, y1) == (x2, y2) {
                return Err(format!("{verb} needs two different points"));
            }
        }
        DrawShape::Stroke => {
            for pair in nums.chunks_exact(2) {
                if !inside(pair[0], pair[1]) {
                    return Err("stroke point outside screenshot".into());
                }
            }
        }
        DrawShape::Pen | DrawShape::Marker => {
            let mut cx = nums[0];
            let mut cy = nums[1];
            if !inside(cx, cy) {
                return Err(format!("{verb} start {cx},{cy} outside screenshot"));
            }
            for pair in nums[2..].chunks_exact(2) {
                cx += pair[0];
                cy += pair[1];
                if !inside(cx, cy) {
                    return Err(format!("{verb} runs outside screenshot at {cx},{cy}"));
                }
            }
        }
        _ => {
            if n == 2 && !inside(nums[0], nums[1]) {
                return Err(format!("{verb} {},{} outside screenshot", nums[0], nums[1]));
            }
        }
    }
    spec.nums = nums.to_vec();
    Ok(())
}

pub fn check_bounds(spec: &DrawSpec, frame: [u32; 2]) -> Result<(), String> {
    if spec.element.is_some() {
        return Ok(());
    }
    let mut copy = spec.clone();
    let nums = copy.nums.clone();
    geometry(&mut copy, &nums, Some(frame))
}

#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct DrawPlacement {
    pub rect: [f64; 4],
    pub points: Vec<[f64; 2]>,
    pub anchor: [f64; 2],
    #[serde(skip)]
    pub on_element: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct PlacedDraw {
    pub id: String,
    pub spec: DrawSpec,
    pub placement: DrawPlacement,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub free_card: Option<bool>,
}

pub fn place(
    spec: &DrawSpec,
    mapping: Option<&Mapping>,
    element_frame: Option<[f64; 4]>,
    bounds: Option<[f64; 4]>,
) -> Option<DrawPlacement> {
    if let Some(el) = element_frame {
        return place_on_element(spec, el, bounds);
    }
    let n = &spec.nums;
    if spec.shape == DrawShape::Answer && n.is_empty() {
        return None;
    }
    let m = mapping?;
    let sx = m.region[2] / m.frame[0] as f64;
    let sy = m.region[3] / m.frame[1] as f64;
    let g = |x: i64, y: i64| -> (f64, f64) { (m.region[0] + x as f64 * sx, m.region[1] + y as f64 * sy) };
    let bounding = |pts: &[(f64, f64)]| -> [f64; 4] {
        let f = pts[0];
        let (mut min_x, mut min_y, mut max_x, mut max_y) = (f.0, f.1, f.0, f.1);
        for p in pts.iter().skip(1) {
            min_x = min_x.min(p.0);
            min_y = min_y.min(p.1);
            max_x = max_x.max(p.0);
            max_y = max_y.max(p.1);
        }
        [min_x, min_y, max_x - min_x, max_y - min_y]
    };
    match spec.shape {
        DrawShape::Box | DrawShape::Highlight | DrawShape::Ellipse | DrawShape::Erase => {
            if n.len() != 4 {
                return None;
            }
            let a = g(n[0], n[1]);
            let rect = [a.0, a.1, n[2] as f64 * sx, n[3] as f64 * sy];
            Some(DrawPlacement {
                rect,
                points: vec![],
                anchor: [rect[0] + rect[2] / 2.0, rect[1] + rect[3]],
                on_element: false,
            })
        }
        DrawShape::Circle => {
            if n.len() != 3 {
                return None;
            }
            let c = g(n[0], n[1]);
            let r = n[2] as f64 * sx;
            let rect = [c.0 - r, c.1 - r, 2.0 * r, 2.0 * r];
            Some(DrawPlacement {
                rect,
                points: vec![],
                anchor: [c.0, rect[1] + rect[3]],
                on_element: false,
            })
        }
        DrawShape::Line | DrawShape::Arrow => {
            if n.len() != 4 {
                return None;
            }
            let a = g(n[0], n[1]);
            let b = g(n[2], n[3]);
            let pts = vec![a, b];
            Some(DrawPlacement {
                rect: bounding(&pts),
                points: pts.iter().map(|p| [p.0, p.1]).collect(),
                anchor: [a.0, a.1],
                on_element: false,
            })
        }
        DrawShape::Stroke => {
            if n.len() < 4 || n.len() % 2 != 0 {
                return None;
            }
            let pts: Vec<(f64, f64)> = n.chunks_exact(2).map(|p| g(p[0], p[1])).collect();
            let rect = bounding(&pts);
            Some(DrawPlacement {
                rect,
                points: pts.iter().map(|p| [p.0, p.1]).collect(),
                anchor: [rect[0] + rect[2] / 2.0, rect[1] + rect[3]],
                on_element: false,
            })
        }
        DrawShape::Pen | DrawShape::Marker => {
            if n.len() < 4 || n.len() % 2 != 0 {
                return None;
            }
            let mut x = n[0];
            let mut y = n[1];
            let mut pts = vec![g(x, y)];
            for pair in n[2..].chunks_exact(2) {
                x += pair[0];
                y += pair[1];
                pts.push(g(x, y));
            }
            let rect = bounding(&pts);
            Some(DrawPlacement {
                rect,
                points: pts.iter().map(|p| [p.0, p.1]).collect(),
                anchor: [rect[0] + rect[2] / 2.0, rect[1] + rect[3]],
                on_element: false,
            })
        }
        DrawShape::Step | DrawShape::Label | DrawShape::Card | DrawShape::Text | DrawShape::Answer => {
            if n.len() != 2 {
                return None;
            }
            let p = g(n[0], n[1]);
            Some(DrawPlacement {
                rect: [p.0 - 13.0, p.1 - 13.0, 26.0, 26.0],
                points: vec![],
                anchor: [p.0, p.1],
                on_element: false,
            })
        }
    }
}

fn inset(r: [f64; 4], dx: f64, dy: f64) -> [f64; 4] {
    [r[0] - dx, r[1] - dy, r[2] + 2.0 * dx, r[3] + 2.0 * dy]
}

fn edge_point(r: [f64; 4], from: (f64, f64), center: (f64, f64)) -> (f64, f64) {
    let (dx, dy) = (from.0 - center.0, from.1 - center.1);
    if dx == 0.0 && dy == 0.0 {
        return center;
    }
    let tx = if dx == 0.0 {
        f64::INFINITY
    } else {
        (r[2] / 2.0) / dx.abs()
    };
    let ty = if dy == 0.0 {
        f64::INFINITY
    } else {
        (r[3] / 2.0) / dy.abs()
    };
    let t = tx.min(ty).min(1.0);
    (center.0 + dx * t, center.1 + dy * t)
}

fn arrow_to_element(el: [f64; 4], bounds: Option<[f64; 4]>) -> ((f64, f64), (f64, f64)) {
    let reach = 90.0;
    let center = (el[0] + el[2] / 2.0, el[1] + el[3] / 2.0);
    let dirs = [(-1.0, -1.0), (1.0, -1.0), (-1.0, 1.0), (1.0, 1.0)];
    let mut start = (el[0] - reach, el[1] - reach * 0.6);
    for (dx, dy) in dirs {
        let sx = (if dx < 0.0 { el[0] } else { el[0] + el[2] }) + dx * reach;
        let sy = (if dy < 0.0 { el[1] } else { el[1] + el[3] }) + dy * reach * 0.6;
        let fits = bounds.is_none_or(|b| {
            let inset = inset(b, -12.0, -12.0);
            sx >= inset[0] && sy >= inset[1] && sx <= inset[0] + inset[2] && sy <= inset[1] + inset[3]
        });
        if fits {
            start = (sx, sy);
            break;
        }
    }
    let end = edge_point(inset(el, 6.0, 6.0), start, center);
    (start, end)
}

fn place_on_element(spec: &DrawSpec, el: [f64; 4], bounds: Option<[f64; 4]>) -> Option<DrawPlacement> {
    let center = (el[0] + el[2] / 2.0, el[1] + el[3] / 2.0);
    let bounding = |pts: &[(f64, f64)]| -> [f64; 4] {
        let f = pts[0];
        let (mut min_x, mut min_y, mut max_x, mut max_y) = (f.0, f.1, f.0, f.1);
        for p in pts.iter().skip(1) {
            min_x = min_x.min(p.0);
            min_y = min_y.min(p.1);
            max_x = max_x.max(p.0);
            max_y = max_y.max(p.1);
        }
        [min_x, min_y, max_x - min_x, max_y - min_y]
    };
    match spec.shape {
        DrawShape::Box | DrawShape::Highlight => {
            let rect = inset(el, 4.0, 4.0);
            Some(DrawPlacement {
                rect,
                points: vec![],
                anchor: [rect[0] + rect[2] / 2.0, rect[1] + rect[3]],
                on_element: true,
            })
        }
        DrawShape::Ellipse => {
            let rect = inset(el, 10.0, 8.0);
            Some(DrawPlacement {
                rect,
                points: vec![],
                anchor: [rect[0] + rect[2] / 2.0, rect[1] + rect[3]],
                on_element: true,
            })
        }
        DrawShape::Circle => {
            let r = (el[2] * el[2] + el[3] * el[3]).sqrt() / 2.0 + 4.0;
            let rect = [center.0 - r, center.1 - r, 2.0 * r, 2.0 * r];
            Some(DrawPlacement {
                rect,
                points: vec![],
                anchor: [center.0, rect[1] + rect[3]],
                on_element: true,
            })
        }
        DrawShape::Arrow => {
            let (a, b) = arrow_to_element(el, bounds);
            let pts = vec![a, b];
            Some(DrawPlacement {
                rect: bounding(&pts),
                points: pts.iter().map(|p| [p.0, p.1]).collect(),
                anchor: [a.0, a.1],
                on_element: true,
            })
        }
        DrawShape::Step => {
            let p = (el[0] - 4.0, center.1);
            Some(DrawPlacement {
                rect: [p.0 - 13.0, p.1 - 13.0, 26.0, 26.0],
                points: vec![],
                anchor: [p.0, p.1],
                on_element: true,
            })
        }
        DrawShape::Label => Some(DrawPlacement {
            rect: el,
            points: vec![],
            anchor: [center.0, el[1] + el[3] + 6.0],
            on_element: true,
        }),
        DrawShape::Card | DrawShape::Answer => Some(DrawPlacement {
            rect: el,
            points: vec![],
            anchor: [el[0] + el[2] + 12.0, el[1]],
            on_element: true,
        }),
        _ => None,
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct DrawItem {
    pub id: String,
    pub wire_id: Option<String>,
    pub keep: bool,
    pub rect: [f64; 4],
    pub anchor: [f64; 2],
}

#[derive(Debug, Clone, PartialEq)]
pub struct DrawBoard {
    pub items: Vec<DrawItem>,
    pub max_on_screen: usize,
    pub max_kept: usize,
    serial: u64,
}

impl Default for DrawBoard {
    fn default() -> Self {
        DrawBoard {
            items: Vec::new(),
            max_on_screen: 24,
            max_kept: 8,
            serial: 0,
        }
    }
}

impl DrawBoard {
    pub fn add(&mut self, spec: &DrawSpec, placement: &DrawPlacement) -> Result<(String, Vec<String>), String> {
        if let Some(name) = &spec.id
            && let Some(i) = self.items.iter().position(|it| it.wire_id.as_deref() == Some(name))
        {
            let was_kept = self.items[i].keep;
            let kept = self.kept();
            if spec.keep && !was_kept && kept >= self.max_kept {
                return Err(format!("draw_limit: at most {} kept drawings", self.max_kept));
            }
            let item = DrawItem {
                id: self.items[i].id.clone(),
                wire_id: spec.id.clone(),
                keep: spec.keep,
                rect: placement.rect,
                anchor: placement.anchor,
            };
            let id = item.id.clone();
            self.items[i] = item;
            return Ok((id, vec![]));
        }
        let kept = self.kept();
        if spec.keep && kept >= self.max_kept {
            return Err(format!(
                "draw_limit: at most {} kept drawings; erase some first",
                self.max_kept
            ));
        }
        let mut evicted = Vec::new();
        while self.items.len() >= self.max_on_screen {
            let Some(i) = self.items.iter().position(|it| !it.keep) else {
                return Err(format!(
                    "draw_limit: {} drawings on screen; clear first",
                    self.max_on_screen
                ));
            };
            evicted.push(self.items.remove(i).id);
        }
        self.serial += 1;
        let id = format!("d{}", self.serial);
        self.items.push(DrawItem {
            id: id.clone(),
            wire_id: spec.id.clone(),
            keep: spec.keep,
            rect: placement.rect,
            anchor: placement.anchor,
        });
        Ok((id, evicted))
    }

    pub fn kept(&self) -> usize {
        self.items.iter().filter(|it| it.keep).count()
    }

    pub fn erase_name(&mut self, name: &str) -> Vec<String> {
        let mut out = Vec::new();
        self.items.retain(|it| {
            if it.wire_id.as_deref() == Some(name) {
                out.push(it.id.clone());
                false
            } else {
                true
            }
        });
        out
    }

    pub fn erase_rect(&mut self, rect: [f64; 4]) -> Vec<String> {
        let bounds = [rect[0] - 2.0, rect[1] - 2.0, rect[2] + 4.0, rect[3] + 4.0];
        let mut out = Vec::new();
        self.items.retain(|it| {
            let r = it.rect;
            let overlap = r[0] <= bounds[0] + bounds[2]
                && bounds[0] <= r[0] + r[2]
                && r[1] <= bounds[1] + bounds[3]
                && bounds[1] <= r[1] + r[3];
            let contains = it.anchor[0] >= rect[0]
                && it.anchor[0] <= rect[0] + rect[2]
                && it.anchor[1] >= rect[1]
                && it.anchor[1] <= rect[1] + rect[3];
            if overlap || contains {
                out.push(it.id.clone());
                false
            } else {
                true
            }
        });
        out
    }

    pub fn clear(&mut self) -> usize {
        let n = self.items.len();
        self.items.clear();
        n
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ok(line: &str) -> DrawSpec {
        let (verb, rest) = line.split_once(' ').unwrap_or((line, ""));
        parse(verb, rest).unwrap().unwrap()
    }

    #[test]
    fn parses_shapes_and_options() {
        let d = ok("box 10 10 50 20 \"Save\" @s color=red keep");
        assert_eq!(d.shape, DrawShape::Box);
        assert_eq!(d.nums, vec![10, 10, 50, 20]);
        assert_eq!(d.text.as_deref(), Some("Save"));
        assert_eq!(d.id.as_deref(), Some("s"));
        assert_eq!(d.color.as_deref(), Some("red"));
        assert!(d.keep);
        let p = ok("pen 10 10 20 0 0 20 speed=fast width=3");
        assert_eq!(p.shape, DrawShape::Pen);
        assert_eq!(p.nums, vec![10, 10, 20, 0, 0, 20]);
        assert_eq!(p.speed, Some(1600));
        assert_eq!(p.width, Some(3));
        let a = ok("answer the search is at the top");
        assert_eq!(a.text.as_deref(), Some("the search is at the top"));
        let e = ok("erase @s");
        assert_eq!(e.shape, DrawShape::Erase);
        assert_eq!(e.id.as_deref(), Some("s"));
    }

    #[test]
    fn refuses_bad_and_secret_text() {
        assert!(parse("box", "1 1 0 5").unwrap().is_err());
        assert!(parse("box", "1 1 5 5 color=nope").unwrap().is_err());
        assert!(parse("label", "1 1 \"Enter your password\"").unwrap().is_err());
        assert!(parse("label", "1 1 \"[here](https://x.test)\"").unwrap().is_ok());
        assert!(parse("circle", "10 10 5").unwrap().is_ok());
        assert!(parse("circle", "10 10 0").unwrap().is_err());
    }

    #[test]
    fn places_and_limits() {
        let map = Mapping {
            region: [100.0, 50.0, 640.0, 400.0],
            frame: [1280, 800],
        };
        let spec = ok("box 10 20 100 50");
        let placed = place(&spec, Some(&map), None, None).unwrap();
        assert_eq!(placed.rect, [105.0, 60.0, 50.0, 25.0]);
        let mut board = DrawBoard::default();
        for i in 0..24 {
            let spec = ok(&format!("box 1 1 5 5 @k{i}"));
            board.add(&spec, &placed).unwrap();
        }
        let evicted = board.add(&ok("box 1 1 5 5"), &placed).unwrap().1;
        assert_eq!(evicted.len(), 1);
        assert_eq!(board.clear(), 24);
    }
}
