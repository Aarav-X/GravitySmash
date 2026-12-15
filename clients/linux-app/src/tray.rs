//! The tray icon: a StatusNotifierItem (KDE Plasma, Sway with waybar, GNOME
//! with the AppIndicator extension). Click opens the popover; the menu has
//! Ask, the mode, Stop, Settings and Quit.

use std::sync::mpsc::Sender;

use freefall_client_core::protocol::Mode;
use ksni::blocking::{Handle, TrayMethods};
use ksni::menu::{MenuItem, RadioGroup, RadioItem, StandardItem};

use crate::msg::AppMsg;
use crate::state::{self, IconState};

const MODES: [Mode; 3] = [Mode::DryRun, Mode::Background, Mode::Drive];

pub struct FreefallTray {
    tx: Sender<AppMsg>,
    pub icon: IconState,
    pub mode: Mode,
    pub status: String,
    pub task_active: bool,
}

impl FreefallTray {
    fn send(&self, m: AppMsg) {
        let _ = self.tx.send(m);
    }
}

impl ksni::Tray for FreefallTray {
    fn id(&self) -> String {
        "freefall".into()
    }
    fn title(&self) -> String {
        "Freefall".into()
    }
    fn icon_name(&self) -> String {
        String::new() // the pixmap below, so no icon theme is needed
    }
    fn icon_pixmap(&self) -> Vec<ksni::Icon> {
        [22, 32, 48].into_iter().map(|s| ksni::Icon { width: s, height: s, data: state::pixmap(self.icon, s) }).collect()
    }
    fn tool_tip(&self) -> ksni::ToolTip {
        ksni::ToolTip { title: "Freefall".into(), description: self.status.clone(), ..Default::default() }
    }
    fn status(&self) -> ksni::Status {
        match self.icon {
            IconState::Attention => ksni::Status::NeedsAttention,
            _ => ksni::Status::Active,
        }
    }
    fn activate(&mut self, _x: i32, _y: i32) {
        self.send(AppMsg::TogglePopover);
    }
    fn menu(&self) -> Vec<MenuItem<Self>> {
        vec![
            StandardItem { label: "Ask Freefall…".into(), activate: Box::new(|t: &mut Self| t.send(AppMsg::ShowPopover)), ..Default::default() }.into(),
            MenuItem::Separator,
            RadioGroup {
                selected: MODES.iter().position(|m| *m == self.mode).unwrap_or(0),
                select: Box::new(|t: &mut Self, i| {
                    t.mode = MODES[i.min(2)];
                    t.send(AppMsg::SetMode(t.mode));
                }),
                options: ["Dry-run", "Background", "Drive"].iter().map(|l| RadioItem { label: (*l).into(), ..Default::default() }).collect(),
            }
            .into(),
            MenuItem::Separator,
            StandardItem {
                label: "Stop".into(),
                enabled: self.task_active,
                icon_name: "process-stop".into(),
                activate: Box::new(|t: &mut Self| t.send(AppMsg::Stop)),
                ..Default::default()
            }
            .into(),
            StandardItem { label: "Settings…".into(), activate: Box::new(|t: &mut Self| t.send(AppMsg::ShowSettings)), ..Default::default() }.into(),
            StandardItem {
                label: "Quit Freefall".into(),
                icon_name: "application-exit".into(),
                activate: Box::new(|t: &mut Self| t.send(AppMsg::Quit)),
                ..Default::default()
            }
            .into(),
        ]
    }
}

/// Register the tray item. It stays registered and shows up whenever a tray
/// host appears (a GNOME extension enabled later, waybar restarted).
pub fn spawn(tx: Sender<AppMsg>, mode: Mode) -> Result<Handle<FreefallTray>, String> {
    let tray = FreefallTray { tx, icon: IconState::Offline, mode, status: "Not connected".into(), task_active: false };
    tray.assume_sni_available(true).spawn().map_err(|e| format!("tray icon: {e}"))
}
