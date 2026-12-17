//! Direct2D and DirectWrite: paints a [`Scene`]'s operations into a 32-bit
//! premultiplied DIB. The same DIB goes to the window (on Mica), to the
//! layered Live pill, to the tray icon and to `--shot` PNGs.

use std::cell::RefCell;
use std::collections::HashMap;
use std::sync::atomic::{AtomicU64, Ordering};

use windows::Win32::Foundation::{GENERIC_WRITE, RECT};
use windows::Win32::Graphics::Direct2D::Common::{
    D2D_RECT_F, D2D_SIZE_F, D2D1_ALPHA_MODE_PREMULTIPLIED, D2D1_COLOR_F, D2D1_FIGURE_BEGIN_FILLED,
    D2D1_FIGURE_BEGIN_HOLLOW, D2D1_FIGURE_END_CLOSED, D2D1_FIGURE_END_OPEN, D2D1_GRADIENT_STOP, D2D1_PIXEL_FORMAT,
};
use windows::Win32::Graphics::Direct2D::{
    D2D1_ANTIALIAS_MODE_ALIASED, D2D1_ANTIALIAS_MODE_PER_PRIMITIVE, D2D1_ARC_SEGMENT, D2D1_ARC_SIZE_LARGE,
    D2D1_ARC_SIZE_SMALL, D2D1_CAP_STYLE_ROUND, D2D1_DRAW_TEXT_OPTIONS, D2D1_DRAW_TEXT_OPTIONS_CLIP,
    D2D1_DRAW_TEXT_OPTIONS_ENABLE_COLOR_FONT, D2D1_ELLIPSE, D2D1_EXTEND_MODE_CLAMP, D2D1_FACTORY_TYPE_SINGLE_THREADED,
    D2D1_FEATURE_LEVEL_DEFAULT, D2D1_GAMMA_2_2, D2D1_LINE_JOIN_ROUND, D2D1_LINEAR_GRADIENT_BRUSH_PROPERTIES,
    D2D1_RADIAL_GRADIENT_BRUSH_PROPERTIES, D2D1_RENDER_TARGET_PROPERTIES, D2D1_RENDER_TARGET_TYPE_SOFTWARE,
    D2D1_RENDER_TARGET_USAGE_NONE, D2D1_ROUNDED_RECT, D2D1_STROKE_STYLE_PROPERTIES, D2D1_SWEEP_DIRECTION_CLOCKWISE,
    D2D1CreateFactory, ID2D1Brush, ID2D1DCRenderTarget, ID2D1Factory, ID2D1Geometry, ID2D1StrokeStyle,
};
use windows::Win32::Graphics::DirectWrite::{
    DWRITE_FACTORY_TYPE_SHARED, DWRITE_FONT_STRETCH_NORMAL, DWRITE_FONT_STYLE_NORMAL, DWRITE_FONT_WEIGHT,
    DWRITE_HIT_TEST_METRICS, DWRITE_PARAGRAPH_ALIGNMENT_CENTER, DWRITE_PARAGRAPH_ALIGNMENT_NEAR,
    DWRITE_TEXT_ALIGNMENT_CENTER, DWRITE_TEXT_ALIGNMENT_LEADING, DWRITE_TEXT_ALIGNMENT_TRAILING, DWRITE_TEXT_METRICS,
    DWRITE_TRIMMING, DWRITE_TRIMMING_GRANULARITY_CHARACTER, DWRITE_WORD_WRAPPING_NO_WRAP, DWRITE_WORD_WRAPPING_WRAP,
    DWriteCreateFactory, IDWriteFactory, IDWriteFontCollection, IDWriteTextFormat, IDWriteTextLayout,
};
use windows::Win32::Graphics::Dxgi::Common::DXGI_FORMAT_B8G8R8A8_UNORM;
use windows::Win32::Graphics::Gdi::{
    BI_RGB, BITMAPINFO, BITMAPINFOHEADER, CreateCompatibleDC, CreateDIBSection, DIB_RGB_COLORS, DeleteDC, DeleteObject,
    HBITMAP, HDC, HGDIOBJ, SelectObject,
};
use windows::Win32::Graphics::Imaging::{
    CLSID_WICImagingFactory, GUID_ContainerFormatPng, GUID_WICPixelFormat32bppPBGRA, IWICBitmapFrameEncode,
    IWICImagingFactory, WICBitmapEncoderNoCache,
};
use windows::Win32::System::Com::StructuredStorage::IPropertyBag2;
use windows::Win32::System::Com::{CLSCTX_INPROC_SERVER, CoCreateInstance};
use windows::core::{BOOL, HSTRING, w};
use windows_numerics::Vector2;

use crate::app::scene::{Align, Measure, Op, Paint, Rect};
use crate::app::theme::{Color, Text};
use crate::app::ui::Cache;

/// A text layout: the text, its style, its box and its alignment.
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
struct LayoutKey {
    text: String,
    style: Text,
    wrap: bool,
    w: u32,
    h: u32,
    align: u8,
}

/// A measurement: the text, its style, the width it wraps at, whether it wraps.
type SizeKey = (String, Text, u32, bool);

/// Room for what a frame lays out (60 turns and the controls), twice.
const KEEP_LAYOUTS: usize = 256;
const KEEP_SIZES: usize = 512;
/// Render targets kept: the window's and the pill's.
const KEEP_TARGETS: usize = 2;

fn err(what: &'static str) -> impl Fn(windows::core::Error) -> String {
    move |e| format!("graphics: {what}: {e}")
}

/// A top-down 32-bit DIB selected into its own memory DC.
pub struct Surface {
    /// Unique for the life of the process (a DC's handle can come back).
    id: u64,
    pub dc: HDC,
    bmp: HBITMAP,
    old: HGDIOBJ,
    bits: *mut u8,
    pub w: i32,
    pub h: i32,
}

impl Surface {
    pub fn new(w: i32, h: i32) -> Result<Surface, String> {
        let (w, h) = (w.max(1), h.max(1));
        // SAFETY: plain GDI object creation; every handle is released in Drop.
        unsafe {
            let dc = CreateCompatibleDC(None);
            if dc.is_invalid() {
                return Err("graphics: no memory DC".into());
            }
            let info = BITMAPINFO {
                bmiHeader: BITMAPINFOHEADER {
                    biSize: size_of::<BITMAPINFOHEADER>() as u32,
                    biWidth: w,
                    biHeight: -h,
                    biPlanes: 1,
                    biBitCount: 32,
                    biCompression: BI_RGB.0,
                    ..Default::default()
                },
                ..Default::default()
            };
            let mut bits = std::ptr::null_mut();
            let bmp = match CreateDIBSection(Some(dc), &info, DIB_RGB_COLORS, &mut bits, None, 0) {
                Ok(b) => b,
                Err(e) => {
                    let _ = DeleteDC(dc);
                    return Err(format!("graphics: DIB: {e}"));
                }
            };
            let old = SelectObject(dc, bmp.into());
            static NEXT: AtomicU64 = AtomicU64::new(1);
            Ok(Surface {
                id: NEXT.fetch_add(1, Ordering::Relaxed),
                dc,
                bmp,
                old,
                bits: bits as *mut u8,
                w,
                h,
            })
        }
    }

    /// The pixels, premultiplied BGRA, top row first.
    pub fn pixels(&self) -> &[u8] {
        // SAFETY: the DIB holds w*h*4 bytes for as long as self lives.
        unsafe { std::slice::from_raw_parts(self.bits, (self.w * self.h * 4) as usize) }
    }

    pub fn bitmap(&self) -> HBITMAP {
        self.bmp
    }
}

impl Drop for Surface {
    fn drop(&mut self) {
        // SAFETY: the objects this surface created, released once.
        unsafe {
            SelectObject(self.dc, self.old);
            let _ = DeleteObject(self.bmp.into());
            let _ = DeleteDC(self.dc);
        }
    }
}

fn color(c: Color) -> D2D1_COLOR_F {
    D2D1_COLOR_F {
        r: c.r,
        g: c.g,
        b: c.b,
        a: c.a,
    }
}

fn rect(r: Rect) -> D2D_RECT_F {
    D2D_RECT_F {
        left: r.x,
        top: r.y,
        right: r.x + r.w,
        bottom: r.y + r.h,
    }
}

fn v(x: f32, y: f32) -> Vector2 {
    Vector2 { X: x, Y: y }
}

fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().collect()
}

pub struct Gfx {
    factory: ID2D1Factory,
    dw: IDWriteFactory,
    /// A target for each surface painted lately, bound to it once: binding
    /// costs more than painting a small part, and the window and the pill
    /// can both show. Newest last.
    targets: RefCell<Vec<(u64, ID2D1DCRenderTarget)>>,
    round: ID2D1StrokeStyle,
    formats: RefCell<HashMap<(Text, bool), IDWriteTextFormat>>,
    /// Layouts kept between frames: most text does not change from one
    /// frame to the next, and laying it out is most of a frame's work.
    layouts: RefCell<Cache<LayoutKey, IDWriteTextLayout>>,
    sizes: RefCell<Cache<SizeKey, (f32, f32)>>,
    text_family: HSTRING,
    display_family: HSTRING,
    icon_family: HSTRING,
    mono_family: HSTRING,
}

impl Gfx {
    pub fn new() -> Result<Gfx, String> {
        // SAFETY: factory creation; COM is initialized on this thread.
        unsafe {
            let factory: ID2D1Factory =
                D2D1CreateFactory(D2D1_FACTORY_TYPE_SINGLE_THREADED, None).map_err(err("Direct2D"))?;
            let dw: IDWriteFactory = DWriteCreateFactory(DWRITE_FACTORY_TYPE_SHARED).map_err(err("DirectWrite"))?;
            let round = factory
                .CreateStrokeStyle(
                    &D2D1_STROKE_STYLE_PROPERTIES {
                        startCap: D2D1_CAP_STYLE_ROUND,
                        endCap: D2D1_CAP_STYLE_ROUND,
                        lineJoin: D2D1_LINE_JOIN_ROUND,
                        ..Default::default()
                    },
                    None,
                )
                .map_err(err("stroke"))?;
            let mut fonts: Option<IDWriteFontCollection> = None;
            dw.GetSystemFontCollection(&mut fonts, false).map_err(err("fonts"))?;
            let has = |name: &str| -> bool {
                let Some(fonts) = &fonts else { return false };
                let (mut i, mut found) = (0u32, BOOL(0));
                let name = HSTRING::from(name);
                fonts.FindFamilyName(&name, &mut i, &mut found).is_ok() && found.as_bool()
            };
            // Windows 11's own type and icons, Windows 10's otherwise.
            let pick = |a: &str, b: &str| HSTRING::from(if has(a) { a } else { b });
            Ok(Gfx {
                text_family: pick("Segoe UI Variable Text", "Segoe UI"),
                display_family: pick("Segoe UI Variable Display", "Segoe UI"),
                icon_family: pick("Segoe Fluent Icons", "Segoe MDL2 Assets"),
                mono_family: pick("Cascadia Mono", "Consolas"),
                factory,
                dw,
                targets: RefCell::new(Vec::new()),
                round,
                formats: RefCell::new(HashMap::new()),
                layouts: RefCell::new(Cache::new(KEEP_LAYOUTS)),
                sizes: RefCell::new(Cache::new(KEEP_SIZES)),
            })
        }
    }

    fn format(&self, style: Text, wrap: bool) -> Result<IDWriteTextFormat, String> {
        if let Some(f) = self.formats.borrow().get(&(style, wrap)) {
            return Ok(f.clone());
        }
        let family = if style.icon() {
            &self.icon_family
        } else if style.mono() {
            &self.mono_family
        } else if style.size() >= 20.0 {
            &self.display_family
        } else {
            &self.text_family
        };
        // SAFETY: DirectWrite calls with valid strings and objects.
        let f = unsafe {
            let f = self
                .dw
                .CreateTextFormat(
                    family,
                    None,
                    DWRITE_FONT_WEIGHT(style.weight() as i32),
                    DWRITE_FONT_STYLE_NORMAL,
                    DWRITE_FONT_STRETCH_NORMAL,
                    style.size(),
                    w!("en-us"),
                )
                .map_err(err("text format"))?;
            if wrap {
                f.SetWordWrapping(DWRITE_WORD_WRAPPING_WRAP).map_err(err("wrap"))?;
                f.SetParagraphAlignment(DWRITE_PARAGRAPH_ALIGNMENT_NEAR)
                    .map_err(err("paragraph"))?;
            } else {
                f.SetWordWrapping(DWRITE_WORD_WRAPPING_NO_WRAP).map_err(err("wrap"))?;
                f.SetParagraphAlignment(DWRITE_PARAGRAPH_ALIGNMENT_CENTER)
                    .map_err(err("paragraph"))?;
                let sign = self.dw.CreateEllipsisTrimmingSign(&f).map_err(err("ellipsis"))?;
                let trim = DWRITE_TRIMMING {
                    granularity: DWRITE_TRIMMING_GRANULARITY_CHARACTER,
                    delimiter: 0,
                    delimiterCount: 0,
                };
                f.SetTrimming(&trim, &sign).map_err(err("trimming"))?;
            }
            f
        };
        self.formats.borrow_mut().insert((style, wrap), f.clone());
        Ok(f)
    }

    /// The layout of `text` in a `w` x `h` box, kept for the next frames.
    fn layout(&self, text: &str, style: Text, wrap: bool, w: f32, h: f32, align: Align) -> Option<IDWriteTextLayout> {
        let key = LayoutKey {
            text: text.to_string(),
            style,
            wrap,
            w: w.to_bits(),
            h: h.to_bits(),
            align: align as u8,
        };
        self.layouts.borrow_mut().get_or(key, || {
            let f = self.format(style, wrap).ok()?;
            let a = match align {
                Align::Leading => DWRITE_TEXT_ALIGNMENT_LEADING,
                Align::Center => DWRITE_TEXT_ALIGNMENT_CENTER,
                Align::Trailing => DWRITE_TEXT_ALIGNMENT_TRAILING,
            };
            // SAFETY: a layout over a string that outlives the call.
            unsafe {
                let l = self.dw.CreateTextLayout(&wide(text), &f, w.max(0.0), h.max(0.0)).ok()?;
                l.SetTextAlignment(a).ok()?;
                Some(l)
            }
        })
    }

    /// A one-line layout for the field's caret and clicks.
    fn line(&self, text: &str, style: Text) -> Option<IDWriteTextLayout> {
        self.layout(text, style, false, 100_000.0, 100_000.0, Align::Leading)
    }

    /// The target bound to `surface`.
    fn target(&self, surface: &Surface) -> Result<ID2D1DCRenderTarget, String> {
        let mut targets = self.targets.borrow_mut();
        if let Some(i) = targets.iter().position(|(id, _)| *id == surface.id) {
            let t = targets.remove(i);
            let rt = t.1.clone();
            targets.push(t);
            return Ok(rt);
        }
        let props = D2D1_RENDER_TARGET_PROPERTIES {
            // Software: the pixels live in a DIB that GDI passes on (BitBlt,
            // UpdateLayeredWindow). A hardware target copies them to the
            // GPU and back for every paint, which costs more than drawing.
            r#type: D2D1_RENDER_TARGET_TYPE_SOFTWARE,
            pixelFormat: D2D1_PIXEL_FORMAT {
                format: DXGI_FORMAT_B8G8R8A8_UNORM,
                alphaMode: D2D1_ALPHA_MODE_PREMULTIPLIED,
            },
            dpiX: 0.0,
            dpiY: 0.0,
            usage: D2D1_RENDER_TARGET_USAGE_NONE,
            minLevel: D2D1_FEATURE_LEVEL_DEFAULT,
        };
        let sub = RECT {
            left: 0,
            top: 0,
            right: surface.w,
            bottom: surface.h,
        };
        // SAFETY: valid properties; the surface's DC and DIB outlive the
        // target's use (it is dropped with the surface's entry, or unused).
        let rt = unsafe {
            let rt = self
                .factory
                .CreateDCRenderTarget(&props)
                .map_err(err("render target"))?;
            rt.BindDC(surface.dc, &sub).map_err(err("bind"))?;
            rt
        };
        targets.push((surface.id, rt.clone()));
        if targets.len() > KEEP_TARGETS {
            targets.remove(0);
        }
        Ok(rt)
    }

    /// Paint `ops` (in DIPs) into `surface` at `scale` pixels per DIP.
    /// `clear` fills first; None leaves it transparent (Mica shows through).
    pub fn draw(&self, surface: &Surface, scale: f32, ops: &[Op], clear: Option<Color>) -> Result<(), String> {
        self.paint(surface, scale, ops, clear, None)
    }

    /// Paint only `rects` (DIPs, from `scene::damage`) again, each with
    /// every op that reaches into it. The rest of the surface keeps its
    /// pixels, which must be the previous frame of the same scene.
    pub fn draw_rects(
        &self,
        surface: &Surface,
        scale: f32,
        ops: &[Op],
        clear: Option<Color>,
        rects: &[Rect],
    ) -> Result<(), String> {
        self.paint(surface, scale, ops, clear, Some(rects))
    }

    fn paint(
        &self,
        surface: &Surface,
        scale: f32,
        ops: &[Op],
        clear: Option<Color>,
        rects: Option<&[Rect]>,
    ) -> Result<(), String> {
        let rt = self.target(surface)?;
        let clear = color(clear.unwrap_or(Color::hexa(0, 0.0)));
        // SAFETY: the DC and the DIB outlive the draw; every brush and
        // geometry is a COM object released when it drops.
        let result = unsafe {
            rt.SetDpi(96.0 * scale, 96.0 * scale);
            rt.BeginDraw();
            match rects {
                None => {
                    rt.Clear(Some(&clear));
                    for op in ops {
                        self.op(&rt, op);
                    }
                }
                Some(rects) => {
                    for r in rects {
                        let [left, top, right, bottom] = r.pixels(scale, surface.w, surface.h);
                        if right <= left || bottom <= top {
                            continue;
                        }
                        // Whole pixels, so the edge is exact: inside, every
                        // pixel comes out as a full paint makes it.
                        let only = Rect::new(
                            left as f32 / scale,
                            top as f32 / scale,
                            (right - left) as f32 / scale,
                            (bottom - top) as f32 / scale,
                        );
                        rt.PushAxisAlignedClip(&rect(only), D2D1_ANTIALIAS_MODE_ALIASED);
                        rt.Clear(Some(&clear));
                        for op in ops {
                            if op.bounds().is_none_or(|b| b.overlaps(&only)) {
                                self.op(&rt, op);
                            }
                        }
                        rt.PopAxisAlignedClip();
                    }
                }
            }
            rt.EndDraw(None, None)
        };
        if result.is_err() {
            // Device lost: a new target next time.
            self.targets.borrow_mut().retain(|(id, _)| *id != surface.id);
        }
        result.map_err(err("draw"))
    }

    fn brush(&self, rt: &ID2D1DCRenderTarget, paint: Paint, area: Rect) -> Option<ID2D1Brush> {
        // SAFETY: brush creation on a target in BeginDraw.
        unsafe {
            match paint {
                Paint::Solid(c) => rt.CreateSolidColorBrush(&color(c), None).ok().map(Into::into),
                Paint::Vertical(a, b) | Paint::Radial(a, b) => {
                    let stops = [
                        D2D1_GRADIENT_STOP {
                            position: 0.0,
                            color: color(a),
                        },
                        D2D1_GRADIENT_STOP {
                            position: 1.0,
                            color: color(b),
                        },
                    ];
                    let coll = rt
                        .CreateGradientStopCollection(&stops, D2D1_GAMMA_2_2, D2D1_EXTEND_MODE_CLAMP)
                        .ok()?;
                    if let Paint::Vertical(..) = paint {
                        let props = D2D1_LINEAR_GRADIENT_BRUSH_PROPERTIES {
                            startPoint: v(area.x, area.y),
                            endPoint: v(area.x, area.bottom()),
                        };
                        rt.CreateLinearGradientBrush(&props, None, &coll).ok().map(Into::into)
                    } else {
                        let props = D2D1_RADIAL_GRADIENT_BRUSH_PROPERTIES {
                            center: v(area.cx(), area.cy()),
                            gradientOriginOffset: v(0.0, 0.0),
                            radiusX: area.w / 2.0,
                            radiusY: area.h / 2.0,
                        };
                        rt.CreateRadialGradientBrush(&props, None, &coll).ok().map(Into::into)
                    }
                }
            }
        }
    }

    fn diagonal(&self, rt: &ID2D1DCRenderTarget, a: Color, b: Color, r: Rect) -> Option<ID2D1Brush> {
        let stops = [
            D2D1_GRADIENT_STOP {
                position: 0.0,
                color: color(a),
            },
            D2D1_GRADIENT_STOP {
                position: 1.0,
                color: color(b),
            },
        ];
        // SAFETY: brush creation on a target in BeginDraw.
        unsafe {
            let coll = rt
                .CreateGradientStopCollection(&stops, D2D1_GAMMA_2_2, D2D1_EXTEND_MODE_CLAMP)
                .ok()?;
            let props = D2D1_LINEAR_GRADIENT_BRUSH_PROPERTIES {
                startPoint: v(r.x, r.y),
                endPoint: v(r.right(), r.bottom()),
            };
            rt.CreateLinearGradientBrush(&props, None, &coll).ok().map(Into::into)
        }
    }

    /// The drop: a point at the top left, round below (Freefall's mark).
    fn drop_geometry(&self, r: Rect) -> Option<ID2D1Geometry> {
        let k = r.w / 28.0;
        let p = |x: f32, y: f32| v(r.x + x * k, r.y + y * k);
        // SAFETY: a path geometry built and closed here.
        unsafe {
            let path = self.factory.CreatePathGeometry().ok()?;
            let sink = path.Open().ok()?;
            sink.BeginFigure(p(3.0, 3.0), D2D1_FIGURE_BEGIN_FILLED);
            sink.AddLine(p(18.43, 7.34));
            sink.AddArc(&D2D1_ARC_SEGMENT {
                point: p(7.34, 18.43),
                size: D2D_SIZE_F {
                    width: 9.0 * k,
                    height: 9.0 * k,
                },
                rotationAngle: 0.0,
                sweepDirection: D2D1_SWEEP_DIRECTION_CLOCKWISE,
                arcSize: D2D1_ARC_SIZE_LARGE,
            });
            sink.EndFigure(D2D1_FIGURE_END_CLOSED);
            sink.Close().ok()?;
            Some(path.into())
        }
    }

    fn arc_geometry(&self, cx: f32, cy: f32, r: f32, start: f32, sweep: f32) -> Option<ID2D1Geometry> {
        let at = |deg: f32| {
            let a = deg.to_radians();
            v(cx + r * a.cos(), cy + r * a.sin())
        };
        let sweep = sweep.clamp(1.0, 359.0);
        // SAFETY: a path geometry built and closed here.
        unsafe {
            let path = self.factory.CreatePathGeometry().ok()?;
            let sink = path.Open().ok()?;
            sink.BeginFigure(at(start), D2D1_FIGURE_BEGIN_HOLLOW);
            sink.AddArc(&D2D1_ARC_SEGMENT {
                point: at(start + sweep),
                size: D2D_SIZE_F { width: r, height: r },
                rotationAngle: 0.0,
                sweepDirection: D2D1_SWEEP_DIRECTION_CLOCKWISE,
                arcSize: if sweep > 180.0 {
                    D2D1_ARC_SIZE_LARGE
                } else {
                    D2D1_ARC_SIZE_SMALL
                },
            });
            sink.EndFigure(D2D1_FIGURE_END_OPEN);
            sink.Close().ok()?;
            Some(path.into())
        }
    }

    fn op(&self, rt: &ID2D1DCRenderTarget, op: &Op) {
        // SAFETY: drawing calls between BeginDraw and EndDraw.
        unsafe {
            match op {
                Op::Fill { r, radius, paint } => {
                    let Some(b) = self.brush(rt, *paint, *r) else { return };
                    if *radius <= 0.0 {
                        rt.FillRectangle(&rect(*r), &b);
                    } else {
                        let rr = D2D1_ROUNDED_RECT {
                            rect: rect(*r),
                            radiusX: *radius,
                            radiusY: *radius,
                        };
                        rt.FillRoundedRectangle(&rr, &b);
                    }
                }
                Op::Stroke {
                    r,
                    radius,
                    color: c,
                    width,
                } => {
                    let Some(b) = self.brush(rt, Paint::Solid(*c), *r) else {
                        return;
                    };
                    let half = width / 2.0;
                    let rr = D2D1_ROUNDED_RECT {
                        rect: rect(r.inset(half, half)),
                        radiusX: (radius - half).max(0.0),
                        radiusY: (radius - half).max(0.0),
                    };
                    rt.DrawRoundedRectangle(&rr, &b, *width, None);
                }
                Op::Circle { cx, cy, r, paint } => {
                    let area = Rect::new(cx - r, cy - r, 2.0 * r, 2.0 * r);
                    let Some(b) = self.brush(rt, *paint, area) else { return };
                    let e = D2D1_ELLIPSE {
                        point: v(*cx, *cy),
                        radiusX: *r,
                        radiusY: *r,
                    };
                    rt.FillEllipse(&e, &b);
                }
                Op::Arc {
                    cx,
                    cy,
                    r,
                    start,
                    sweep,
                    color: c,
                    width,
                } => {
                    let (Some(g), Some(b)) = (
                        self.arc_geometry(*cx, *cy, *r, *start, *sweep),
                        self.brush(rt, Paint::Solid(*c), Rect::default()),
                    ) else {
                        return;
                    };
                    rt.DrawGeometry(&g, &b, *width, &self.round);
                }
                Op::Text {
                    r,
                    text,
                    style,
                    color: c,
                    align,
                    wrap,
                } => {
                    let (Some(l), Some(b)) = (
                        self.layout(text, *style, *wrap, r.w, r.h, *align),
                        self.brush(rt, Paint::Solid(*c), *r),
                    ) else {
                        return;
                    };
                    let mut opts: D2D1_DRAW_TEXT_OPTIONS = D2D1_DRAW_TEXT_OPTIONS_ENABLE_COLOR_FONT;
                    if !*wrap {
                        opts |= D2D1_DRAW_TEXT_OPTIONS_CLIP;
                    }
                    rt.DrawTextLayout(v(r.x, r.y), &l, &b, opts);
                }
                Op::Drop { r, from, to } => {
                    let (Some(g), Some(b)) = (self.drop_geometry(*r), self.diagonal(rt, *from, *to, *r)) else {
                        return;
                    };
                    rt.FillGeometry(&g, &b, None);
                    if let Some(edge) = self.brush(rt, Paint::Solid(Color::hexa(0xFFFFFF, 0.85)), *r) {
                        rt.DrawGeometry(&g, &edge, (r.w / 28.0).max(0.75), &self.round);
                    }
                }
                Op::Clip(r) => rt.PushAxisAlignedClip(&rect(*r), D2D1_ANTIALIAS_MODE_PER_PRIMITIVE),
                Op::Unclip => rt.PopAxisAlignedClip(),
            }
        }
    }

    /// Save a surface as PNG (for `--shot`).
    pub fn save_png(&self, surface: &Surface, path: &str) -> Result<(), String> {
        // SAFETY: WIC calls with valid buffers; COM objects drop at the end.
        unsafe {
            let wic: IWICImagingFactory =
                CoCreateInstance(&CLSID_WICImagingFactory, None, CLSCTX_INPROC_SERVER).map_err(err("WIC"))?;
            let stride = (surface.w * 4) as u32;
            let bitmap = wic
                .CreateBitmapFromMemory(
                    surface.w as u32,
                    surface.h as u32,
                    &GUID_WICPixelFormat32bppPBGRA,
                    stride,
                    surface.pixels(),
                )
                .map_err(err("bitmap"))?;
            let stream = wic.CreateStream().map_err(err("stream"))?;
            stream
                .InitializeFromFilename(&HSTRING::from(path), GENERIC_WRITE.0)
                .map_err(err("file"))?;
            let encoder = wic
                .CreateEncoder(&GUID_ContainerFormatPng, std::ptr::null())
                .map_err(err("encoder"))?;
            encoder
                .Initialize(&stream, WICBitmapEncoderNoCache)
                .map_err(err("init"))?;
            let mut frame: Option<IWICBitmapFrameEncode> = None;
            let mut props: Option<IPropertyBag2> = None;
            encoder.CreateNewFrame(&mut frame, &mut props).map_err(err("frame"))?;
            let frame = frame.ok_or("graphics: no frame")?;
            frame.Initialize(None).map_err(err("frame init"))?;
            frame.WriteSource(&bitmap, std::ptr::null()).map_err(err("write"))?;
            frame.Commit().map_err(err("commit"))?;
            encoder.Commit().map_err(err("encode"))?;
        }
        Ok(())
    }
}

impl Measure for Gfx {
    fn size(&self, text: &str, style: Text, max_w: f32, wrap: bool) -> (f32, f32) {
        let key = (text.to_string(), style, max_w.to_bits(), wrap);
        let size = self.sizes.borrow_mut().get_or(key, || {
            let f = self.format(style, wrap).ok()?;
            let mut m = DWRITE_TEXT_METRICS::default();
            // SAFETY: a layout over a string that outlives the call, and a
            // valid out pointer.
            unsafe {
                let l = self
                    .dw
                    .CreateTextLayout(&wide(text), &f, max_w.max(1.0), 100_000.0)
                    .ok()?;
                l.GetMetrics(&mut m).ok()?;
            }
            Some((m.widthIncludingTrailingWhitespace.ceil(), m.height.ceil()))
        });
        size.unwrap_or((0.0, style.size() * 1.4))
    }

    fn caret_x(&self, text: &str, style: Text, at: usize) -> f32 {
        if text.is_empty() || at == 0 {
            return 0.0;
        }
        let Some(l) = self.line(text, style) else {
            return 0.0;
        };
        let (mut x, mut y) = (0.0f32, 0.0f32);
        let mut m = DWRITE_HIT_TEST_METRICS::default();
        // SAFETY: a valid layout and out pointers.
        unsafe {
            let _ = l.HitTestTextPosition(at as u32, false, &mut x, &mut y, &mut m);
        }
        x
    }

    fn index_at(&self, text: &str, style: Text, x: f32) -> usize {
        let Some(l) = self.line(text, style) else {
            return 0;
        };
        let (mut trailing, mut inside) = (BOOL(0), BOOL(0));
        let mut m = DWRITE_HIT_TEST_METRICS::default();
        // SAFETY: a valid layout and out pointers.
        unsafe {
            let _ = l.HitTestPoint(x, 1.0, &mut trailing, &mut inside, &mut m);
        }
        (m.textPosition + if trailing.as_bool() { m.length } else { 0 }) as usize
    }
}
