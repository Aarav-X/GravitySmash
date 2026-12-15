//! What the tray icon and the popover header show, from the brain's events,
//! push to talk and the connection. Pure, so it is tested anywhere.

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum IconState {
    /// Not connected to a brain.
    Offline,
    Idle,
    Listening,
    /// Thinking or acting on a task.
    Acting,
    /// Waiting for the user: a confirmation, or paused.
    Attention,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Conn {
    Off,
    Connecting,
    Connected,
    Failed(String),
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Event {
    Conn(Conn),
    PttDown,
    PttUp,
    /// `computer.label.updated` (Listening, Thinking, Working, Paused, Waiting for you, Idle).
    Label(String),
    /// `task.updated` state of the task on screen: active, queued, done, stopped.
    Task(String),
    ConfirmShown,
    ConfirmClosed,
    /// Esc twice or the Stop button.
    Stopped,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Model {
    pub conn: Conn,
    pub listening: bool,
    pub task_active: bool,
    pub label: Option<String>,
    pub confirming: bool,
}

impl Default for Model {
    fn default() -> Self {
        Model { conn: Conn::Off, listening: false, task_active: false, label: None, confirming: false }
    }
}

impl Model {
    pub fn apply(&mut self, e: Event) {
        match e {
            Event::Conn(c) => {
                if c != Conn::Connected {
                    self.task_active = false;
                    self.label = None;
                    self.confirming = false;
                }
                self.conn = c;
            }
            Event::PttDown => self.listening = true,
            Event::PttUp => self.listening = false,
            Event::Label(l) => {
                let idle = l.eq_ignore_ascii_case("idle");
                self.label = (!idle).then_some(l);
            }
            Event::Task(state) => {
                self.task_active = matches!(state.as_str(), "active" | "queued");
                if !self.task_active {
                    self.label = None;
                    self.confirming = false;
                }
            }
            Event::ConfirmShown => self.confirming = true,
            Event::ConfirmClosed => self.confirming = false,
            Event::Stopped => {
                self.task_active = false;
                self.label = None;
                self.confirming = false;
            }
        }
    }

    pub fn icon(&self) -> IconState {
        if self.listening {
            return IconState::Listening; // the mic is open: always say so
        }
        if self.conn != Conn::Connected {
            return IconState::Offline;
        }
        if self.confirming {
            return IconState::Attention;
        }
        match self.label.as_deref().map(str::to_ascii_lowercase).as_deref() {
            Some("paused" | "waiting for you") => IconState::Attention,
            // The brain says "Listening" when it waits for a request.
            Some("listening" | "idle") if !self.task_active => IconState::Idle,
            Some(_) => IconState::Acting,
            None if self.task_active => IconState::Acting,
            None => IconState::Idle,
        }
    }

    /// The status word next to the dot in the popover header, and the tooltip.
    pub fn status_text(&self) -> String {
        match &self.conn {
            Conn::Off => "Not connected".into(),
            Conn::Connecting => "Connecting".into(),
            Conn::Failed(_) => "Not reachable".into(),
            Conn::Connected => match self.icon() {
                IconState::Listening => "Listening".into(),
                IconState::Attention if self.confirming => "Waiting for you".into(),
                IconState::Idle => "Ready".into(),
                _ => self.label.clone().unwrap_or_else(|| if self.task_active { "Working".into() } else { "Ready".into() }),
            },
        }
    }
}

/// RGBA of each icon state (Freefall palette: canopy green, hold amber).
pub fn color(s: IconState) -> [u8; 4] {
    match s {
        IconState::Offline => [0x8a, 0x8f, 0x98, 0xff],
        IconState::Idle => [0x2f, 0x9e, 0x6e, 0xff],
        IconState::Listening => [0x2b, 0x7c, 0xe9, 0xff],
        IconState::Acting => [0x7a, 0x4d, 0xe8, 0xff],
        IconState::Attention => [0xe8, 0xa3, 0x17, 0xff],
    }
}

/// A square tray pixmap in the StatusNotifierItem format (ARGB32, network
/// byte order): a ring for idle and offline, a filled drop with a ring for
/// the busy states.
pub fn pixmap(s: IconState, size: i32) -> Vec<u8> {
    let n = size.max(1) as usize;
    let [r, g, b, _] = color(s);
    let c = (n as f32 - 1.0) / 2.0;
    let outer = n as f32 * 0.46;
    let ring = (n as f32 * 0.12).max(1.5);
    let filled = !matches!(s, IconState::Idle | IconState::Offline);
    let mut out = Vec::with_capacity(n * n * 4);
    for y in 0..n {
        for x in 0..n {
            let d = ((x as f32 - c).powi(2) + (y as f32 - c).powi(2)).sqrt();
            // Anti-aliased coverage of the ring, and of the inner dot.
            let ring_cov = (outer - d + 0.5).clamp(0.0, 1.0) * (d - (outer - ring) + 0.5).clamp(0.0, 1.0);
            let dot_r = if filled { outer * 0.55 } else { outer * 0.22 };
            let dot_cov = (dot_r - d + 0.5).clamp(0.0, 1.0);
            let a = (ring_cov.max(dot_cov) * 255.0).round() as u8;
            out.extend_from_slice(&[a, r, g, b]);
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn icon_follows_connection_ptt_and_tasks() {
        let mut m = Model::default();
        assert_eq!((m.icon(), m.status_text().as_str()), (IconState::Offline, "Not connected"));
        m.apply(Event::PttDown);
        assert_eq!(m.icon(), IconState::Listening, "an open mic shows even offline");
        m.apply(Event::PttUp);
        m.apply(Event::Conn(Conn::Connected));
        assert_eq!((m.icon(), m.status_text().as_str()), (IconState::Idle, "Ready"));
        m.apply(Event::Task("active".into()));
        assert_eq!((m.icon(), m.status_text().as_str()), (IconState::Acting, "Working"));
        m.apply(Event::Label("Thinking".into()));
        assert_eq!((m.icon(), m.status_text().as_str()), (IconState::Acting, "Thinking"));
        m.apply(Event::ConfirmShown);
        assert_eq!((m.icon(), m.status_text().as_str()), (IconState::Attention, "Waiting for you"));
        m.apply(Event::ConfirmClosed);
        m.apply(Event::Label("Paused".into()));
        assert_eq!(m.icon(), IconState::Attention);
        m.apply(Event::Task("done".into()));
        assert_eq!((m.icon(), m.status_text().as_str()), (IconState::Idle, "Ready"));
        m.apply(Event::Label("Listening".into()));
        assert_eq!((m.icon(), m.status_text().as_str()), (IconState::Idle, "Ready"), "the brain waiting is not the mic");
        m.apply(Event::Label("Idle".into()));
        assert_eq!(m.label, None);
        m.apply(Event::Task("active".into()));
        m.apply(Event::Stopped);
        assert_eq!(m.icon(), IconState::Idle);
        m.apply(Event::Task("active".into()));
        m.apply(Event::Conn(Conn::Failed("gone".into())));
        assert_eq!((m.icon(), m.task_active, m.status_text().as_str()), (IconState::Offline, false, "Not reachable"));
    }

    #[test]
    fn pixmaps_are_argb_squares_with_a_clear_edge() {
        for s in [IconState::Offline, IconState::Idle, IconState::Listening, IconState::Acting, IconState::Attention] {
            let p = pixmap(s, 22);
            assert_eq!(p.len(), 22 * 22 * 4);
            assert_eq!(p[0], 0, "corner is transparent");
            let centre = (11 * 22 + 11) * 4;
            assert_eq!(p[centre], 255, "{s:?} has a dot in the middle");
            assert_eq!(&p[centre + 1..centre + 4], &color(s)[..3]);
        }
        assert_ne!(pixmap(IconState::Idle, 32), pixmap(IconState::Acting, 32));
    }
}
