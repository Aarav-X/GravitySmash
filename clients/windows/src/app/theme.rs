//! Design tokens for the Windows app: the macOS app's palette
//! (`app/Sources/FreefallClient/UI/Theme.swift`) with Windows 11 type sizes.
//! Every colour, size and radius the app draws comes from here.

/// Straight (not premultiplied) sRGB colour.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Color {
    pub r: f32,
    pub g: f32,
    pub b: f32,
    pub a: f32,
}

impl Color {
    pub const fn hex(rgb: u32) -> Color {
        Color::hexa(rgb, 1.0)
    }
    pub const fn hexa(rgb: u32, a: f32) -> Color {
        Color {
            r: ((rgb >> 16) & 0xFF) as f32 / 255.0,
            g: ((rgb >> 8) & 0xFF) as f32 / 255.0,
            b: (rgb & 0xFF) as f32 / 255.0,
            a,
        }
    }
    pub fn alpha(self, a: f32) -> Color {
        Color { a: self.a * a, ..self }
    }
    /// Straight mix of two colours, `t` from 0 (self) to 1 (other).
    pub fn mix(self, other: Color, t: f32) -> Color {
        let t = t.clamp(0.0, 1.0);
        let l = |a: f32, b: f32| a + (b - a) * t;
        Color {
            r: l(self.r, other.r),
            g: l(self.g, other.g),
            b: l(self.b, other.b),
            a: l(self.a, other.a),
        }
    }
}

/// One palette, light or dark, from the system's app theme.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Palette {
    pub dark: bool,
    /// Freefall orange: the accent, Live on, the user's bubbles.
    pub canopy: Color,
    pub canopy_hi: Color,
    pub canopy_deep: Color,
    pub canopy_soft: Color,
    pub sky: Color,
    /// Waiting for the user: confirmations, pauses.
    pub hold: Color,
    /// Errors and Stop.
    pub cutaway: Color,
    /// Done, Ready.
    pub landed: Color,
    pub ink: Color,
    pub ink2: Color,
    pub ink3: Color,
    pub hairline: Color,
    pub hairline_strong: Color,
    /// Behind everything when the system draws no Mica (and in screenshots).
    pub window: Color,
    /// Cards on top of Mica: translucent so the backdrop shows a little.
    pub card: Color,
    pub surface: Color,
    pub sunken: Color,
    pub on_accent: Color,
}

impl Palette {
    pub fn new(dark: bool) -> Palette {
        let pick = |light: u32, dark_hex: u32| Color::hex(if dark { dark_hex } else { light });
        let pick_a = |light: u32, la: f32, dark_hex: u32, da: f32| {
            if dark {
                Color::hexa(dark_hex, da)
            } else {
                Color::hexa(light, la)
            }
        };
        Palette {
            dark,
            canopy: pick(0xFF6233, 0xFF7246),
            canopy_hi: pick(0xFF8F61, 0xFF9C73),
            canopy_deep: pick(0xE34A1C, 0xF0582B),
            canopy_soft: pick_a(0xFF6233, 0.12, 0xFF7246, 0.18),
            sky: pick(0x5E9BFF, 0x7EAFFF),
            hold: pick(0xF2A600, 0xFFBB2E),
            cutaway: pick(0xE3365A, 0xFF5577),
            landed: pick(0x1FA971, 0x38C98B),
            ink: pick(0x15171C, 0xF3F4F7),
            ink2: pick(0x5A606C, 0xA4A9B5),
            ink3: pick(0x8C919C, 0x6D7380),
            hairline: pick_a(0x15171C, 0.08, 0xFFFFFF, 0.08),
            hairline_strong: pick_a(0x15171C, 0.14, 0xFFFFFF, 0.14),
            window: pick(0xF3F3F5, 0x16171C),
            card: pick_a(0xFFFFFF, 0.78, 0x23252D, 0.72),
            surface: pick(0xFFFFFF, 0x262830),
            sunken: pick_a(0x15171C, 0.05, 0x000000, 0.28),
            on_accent: Color::hex(0xFFFFFF),
        }
    }
}

/// Text styles. Sizes in DIPs (1/96 inch), Segoe UI Variable.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Text {
    /// 22 semibold: the Live card title.
    Display,
    /// 15 semibold: the window title.
    Title,
    /// 14 semibold.
    Headline,
    /// 14 regular: bubbles and the field.
    Body,
    /// 13 regular.
    Callout,
    /// 12 medium: section headers, hints, status.
    Caption,
    /// 12 monospace: elapsed time, keycaps.
    Mono,
    /// Segoe Fluent Icons at 16.
    Icon,
    /// Segoe Fluent Icons at 12.
    IconSmall,
}

impl Text {
    pub fn size(self) -> f32 {
        match self {
            Text::Display => 22.0,
            Text::Title => 15.0,
            Text::Headline | Text::Body => 14.0,
            Text::Callout => 13.0,
            Text::Caption | Text::Mono | Text::IconSmall => 12.0,
            Text::Icon => 16.0,
        }
    }
    pub fn weight(self) -> u32 {
        match self {
            Text::Display | Text::Title | Text::Headline => 600,
            Text::Caption => 500,
            _ => 400,
        }
    }
    pub fn icon(self) -> bool {
        matches!(self, Text::Icon | Text::IconSmall)
    }
    pub fn mono(self) -> bool {
        self == Text::Mono
    }
}

/// Segoe Fluent Icons code points (the same in Segoe MDL2 Assets).
pub mod glyph {
    pub const MIC: char = '\u{E720}';
    pub const MIC_OFF: char = '\u{EC54}';
    pub const SEND: char = '\u{E724}';
    pub const CLOSE: char = '\u{E8BB}';
    pub const MINIMIZE: char = '\u{E921}';
    pub const STOP: char = '\u{E71A}';
    pub const CHECK: char = '\u{E73E}';
    pub const CANCEL: char = '\u{E711}';
    pub const VOLUME: char = '\u{E767}';
    pub const MUTE: char = '\u{E74F}';
    pub const WARNING: char = '\u{E7BA}';
    pub const SCREEN: char = '\u{E7F4}';
    pub const APP: char = '\u{E737}';
    pub const CHEVRON_DOWN: char = '\u{E70D}';
    pub const SHIELD: char = '\u{EA18}';
    pub const REFRESH: char = '\u{E72C}';
    pub const COPY: char = '\u{E8C8}';
}

/// Sizes in DIPs.
pub mod size {
    /// The window's client area.
    pub const WIDTH: f32 = 420.0;
    pub const HEIGHT: f32 = 720.0;
    pub const PAD: f32 = 18.0;
    pub const TITLE_BAR: f32 = 52.0;
    pub const CARD_RADIUS: f32 = 14.0;
    pub const FIELD_RADIUS: f32 = 12.0;
    pub const BUTTON_RADIUS: f32 = 8.0;
    pub const BUBBLE_RADIUS: f32 = 14.0;
    pub const ORB: f32 = 76.0;
    /// The floating Live pill shown while the window is hidden.
    pub const PILL_WIDTH: f32 = 360.0;
    pub const PILL_HEIGHT: f32 = 60.0;
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_palette_is_the_mac_palette() {
        let light = Palette::new(false);
        assert_eq!(light.canopy, Color::hex(0xFF6233));
        assert_eq!(Palette::new(true).canopy, Color::hex(0xFF7246));
        assert!(!light.dark && Palette::new(true).dark);
        let c = Color::hex(0x000000).mix(Color::hex(0xFFFFFF), 0.5);
        assert!((c.r - 0.5).abs() < 1e-6 && c.a == 1.0);
        assert_eq!(Color::hex(0x102030).alpha(0.5).a, 0.5);
    }
}
