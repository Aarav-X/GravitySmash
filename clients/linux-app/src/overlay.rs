//! The companion marker: a ring where Freefall is about to act, shown for a
//! moment. Best effort by design.
//!
//! - KDE Plasma, Sway and other wlroots compositors: a layer-shell surface on
//!   the overlay layer, click-through, no keyboard focus.
//! - GNOME (no layer-shell) and X11: a transparent, undecorated window made
//!   full screen on the target monitor, with an empty input region so clicks
//!   pass through. GNOME may briefly hide its top bar while it shows.

use std::cell::{Cell, RefCell};
use std::rc::Rc;
use std::time::Duration;

use gtk4 as gtk;
use gtk::glib;
use gtk::prelude::*;

use crate::overlay_map::{self, Rect};

pub struct Overlay {
    window: gtk::Window,
    area: gtk::DrawingArea,
    point: Rc<Cell<(f64, f64)>>,
    label: Rc<RefCell<String>>,
    layer: bool,
    hide: Rc<RefCell<Option<glib::SourceId>>>,
}

fn monitors() -> Vec<(gtk::gdk::Monitor, Rect)> {
    let Some(display) = gtk::gdk::Display::default() else { return Vec::new() };
    let list = display.monitors();
    (0..list.n_items())
        .filter_map(|i| list.item(i)?.downcast::<gtk::gdk::Monitor>().ok())
        .map(|m| {
            let g = m.geometry();
            let r = [g.x() as f64, g.y() as f64, g.width() as f64, g.height() as f64];
            (m, r)
        })
        .collect()
}

#[cfg(feature = "layer-shell")]
fn layer_supported() -> bool {
    gtk4_layer_shell::is_supported()
}

#[cfg(not(feature = "layer-shell"))]
fn layer_supported() -> bool {
    false
}

impl Overlay {
    pub fn new(app: &gtk::Application) -> Overlay {
        let window = gtk::Window::builder().application(app).decorated(false).resizable(false).title("Freefall companion").build();
        window.add_css_class("ff-overlay");
        window.set_focusable(false);
        window.set_can_focus(false);
        let layer = layer_supported();
        #[cfg(feature = "layer-shell")]
        if layer {
            use gtk4_layer_shell::{Edge, KeyboardMode, Layer, LayerShell};
            window.init_layer_shell();
            window.set_layer(Layer::Overlay);
            window.set_namespace(Some("freefall-companion"));
            window.set_keyboard_mode(KeyboardMode::None);
            window.set_exclusive_zone(-1);
            for e in [Edge::Left, Edge::Right, Edge::Top, Edge::Bottom] {
                window.set_anchor(e, true);
            }
        }
        let area = gtk::DrawingArea::new();
        area.set_can_target(false);
        let point = Rc::new(Cell::new((0.0, 0.0)));
        let label = Rc::new(RefCell::new(String::new()));
        let (p, l) = (point.clone(), label.clone());
        area.set_draw_func(move |_, cr, _w, _h| {
            let (x, y) = p.get();
            // Soft halo, ring, centre dot: Freefall violet.
            cr.set_source_rgba(0.48, 0.30, 0.91, 0.18);
            cr.arc(x, y, 30.0, 0.0, std::f64::consts::TAU);
            let _ = cr.fill();
            cr.set_source_rgba(0.48, 0.30, 0.91, 0.95);
            cr.set_line_width(3.0);
            cr.arc(x, y, 18.0, 0.0, std::f64::consts::TAU);
            let _ = cr.stroke();
            cr.arc(x, y, 4.0, 0.0, std::f64::consts::TAU);
            let _ = cr.fill();
            let text = l.borrow();
            if !text.is_empty() {
                cr.select_font_face("Sans", gtk::cairo::FontSlant::Normal, gtk::cairo::FontWeight::Bold);
                cr.set_font_size(13.0);
                let w = cr.text_extents(&text).map(|e| e.width()).unwrap_or(80.0);
                let (bx, by) = (x + 26.0, y - 30.0);
                cr.set_source_rgba(0.10, 0.08, 0.16, 0.85);
                cr.rectangle(bx - 6.0, by - 15.0, w + 12.0, 22.0);
                let _ = cr.fill();
                cr.set_source_rgba(1.0, 1.0, 1.0, 1.0);
                cr.move_to(bx, by);
                let _ = cr.show_text(&text);
            }
        });
        window.set_child(Some(&area));
        // Clicks go through to the app underneath.
        window.connect_realize(|w| {
            if let Some(s) = w.surface() {
                s.set_input_region(Some(&gtk::cairo::Region::create()));
            }
        });
        window.connect_map(|w| {
            if let Some(s) = w.surface() {
                s.set_input_region(Some(&gtk::cairo::Region::create()));
            }
        });
        Overlay { window, area, point, label, layer, hide: Rc::new(RefCell::new(None)) }
    }

    /// Show the marker at a global point for a couple of seconds.
    pub fn show_at(&self, x: f64, y: f64, text: &str) {
        let mons = monitors();
        let rects: Vec<Rect> = mons.iter().map(|(_, r)| *r).collect();
        let Some((i, lx, ly)) = overlay_map::locate(x, y, &rects) else { return };
        let monitor = &mons[i].0;
        self.point.set((lx, ly));
        *self.label.borrow_mut() = text.chars().take(60).collect();
        #[cfg(feature = "layer-shell")]
        if self.layer {
            use gtk4_layer_shell::LayerShell;
            self.window.set_monitor(Some(monitor));
        }
        if !self.layer {
            self.window.fullscreen_on_monitor(monitor);
        }
        self.window.set_visible(true);
        self.area.queue_draw();
        if let Some(id) = self.hide.borrow_mut().take() {
            id.remove();
        }
        let w = self.window.clone();
        let slot = self.hide.clone();
        let id = glib::timeout_add_local_once(Duration::from_millis(2200), move || {
            w.set_visible(false);
            slot.borrow_mut().take(); // fired: nothing left to cancel
        });
        *self.hide.borrow_mut() = Some(id);
    }

    pub fn hide(&self) {
        if let Some(id) = self.hide.borrow_mut().take() {
            id.remove();
        }
        self.window.set_visible(false);
    }
}
