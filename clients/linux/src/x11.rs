//! Visible X11 clients for Private mode. Window titles are never read.

use crate::proc::ProcProbe;
use freefall_client_core::privacy::{ProcessProbe, TargetBinding, WindowInfo};
use x11rb::connection::Connection;
use x11rb::errors::{ConnectionError, ReplyError};
use x11rb::protocol::ErrorKind;
use x11rb::protocol::res::{ClientIdMask, ClientIdSpec, ConnectionExt as _};
use x11rb::protocol::xproto::{AtomEnum, ConnectionExt as _, GetPropertyReply, MapState, Window, WindowClass};

x11rb::atom_manager! {
    Atoms: AtomsCookie {
        _NET_CLIENT_LIST_STACKING,
        _NET_CLIENT_LIST,
        _NET_WM_PID,
        _NET_WM_STATE,
        _NET_WM_STATE_HIDDEN,
    }
}

fn reported_pid(property: &GetPropertyReply) -> Option<u32> {
    if property.type_ != u32::from(AtomEnum::CARDINAL) || property.value_len != 1 || property.bytes_after != 0 {
        return None;
    }
    property.value32()?.next().filter(|&pid| pid != 0)
}

/// Window discovery for one X11 screen. Requires XRes 1.2 for local process IDs.
pub struct WindowList<C> {
    conn: C,
    root: Window,
    atoms: Atoms,
}

impl<C: Connection> WindowList<C> {
    pub fn new(conn: C, root: Window) -> Result<Self, ReplyError> {
        let version = conn.res_query_version(1, 2)?.reply()?;
        if (version.server_major, version.server_minor) < (1, 2) {
            return Err(ConnectionError::UnsupportedExtension.into());
        }
        let atoms = Atoms::new(&conn)?.reply()?;
        Ok(Self { conn, root, atoms })
    }

    fn clients(&self) -> Result<Vec<Window>, ReplyError> {
        // A window manager may reparent clients inside its own decoration windows.
        for atom in [self.atoms._NET_CLIENT_LIST_STACKING, self.atoms._NET_CLIENT_LIST] {
            let list = self.conn.get_property(false, self.root, atom, AtomEnum::WINDOW, 0, u32::MAX)?.reply()?;
            if list.type_ == u32::from(AtomEnum::WINDOW) {
                if let Some(ids) = list.value32() {
                    return Ok(ids.collect());
                }
            }
        }
        // No window manager (e.g. bare Xvfb): clients are direct children.
        Ok(self.conn.query_tree(self.root)?.reply()?.children)
    }

    /// Keep XIDs alongside the core's metadata for per-window capture.
    /// This is a snapshot. Recheck ownership before using an XID to read pixels.
    pub fn windows(&self) -> Result<Vec<(Window, WindowInfo)>, ReplyError> {
        let mut windows = Vec::new();
        for id in self.clients()? {
            if id == x11rb::NONE || id == self.root {
                continue;
            }
            match self.window(id) {
                Ok(Some(info)) => windows.push((id, info)),
                Ok(None) => {}
                // A window or its client may disappear between requests.
                Err(ReplyError::X11Error(e))
                    if matches!(e.error_kind, ErrorKind::Window | ErrorKind::Drawable | ErrorKind::Value) => {}
                Err(e) => return Err(e),
            }
        }
        Ok(windows)
    }

    fn window(&self, id: Window) -> Result<Option<WindowInfo>, ReplyError> {
        let mask = ClientIdMask::LOCAL_CLIENT_PID;
        let reported = self.conn.get_property(false, id, self.atoms._NET_WM_PID, AtomEnum::CARDINAL, 0, 1)?;
        let client = self.conn.res_query_client_ids(&[ClientIdSpec { client: id, mask }])?;
        let attrs = self.conn.get_window_attributes(id)?;
        let state = self.conn.get_property(false, id, self.atoms._NET_WM_STATE, AtomEnum::ATOM, 0, u32::MAX)?;
        let geometry = self.conn.get_geometry(id)?;
        let origin = self.conn.translate_coordinates(id, self.root, 0, 0)?;

        // _NET_WM_PID is set by the application. Require a single CARDINAL
        // matching the server's local pid before looking it up in /proc.
        let Some(pid) = reported_pid(&reported.reply()?) else { return Ok(None) };
        if !client.reply()?.ids.iter().any(|v| v.spec.mask == mask && v.value == [pid]) {
            return Ok(None);
        }
        let attrs = attrs.reply()?;
        if attrs.class != WindowClass::INPUT_OUTPUT || attrs.map_state != MapState::VIEWABLE {
            return Ok(None);
        }
        // A compositor can leave a minimized window mapped.
        let state = state.reply()?;
        if state.value32().is_some_and(|mut states| states.any(|s| s == self.atoms._NET_WM_STATE_HIDDEN)) {
            return Ok(None);
        }
        let geometry = geometry.reply()?;
        let origin = origin.reply()?;
        if !origin.same_screen {
            return Ok(None);
        }
        let Some(start_time) = ProcProbe.start_time(pid) else { return Ok(None) };
        Ok(Some(WindowInfo {
            owner: TargetBinding { pid, start_time },
            rect: [origin.dst_x.into(), origin.dst_y.into(), geometry.width.into(), geometry.height.into()],
            on_screen: true,
        }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use freefall_client_core::privacy::{CaptureScope, Refusal, plan_capture};
    use std::io::{BufRead, BufReader};
    use std::process::{Command, Stdio};
    use x11rb::protocol::xproto::PropMode;
    use x11rb::wrapper::ConnectionExt as _;

    #[test]
    fn pid_requires_one_complete_cardinal() {
        let mut p = GetPropertyReply {
            type_: AtomEnum::CARDINAL.into(),
            format: 32,
            value_len: 1,
            value: 42u32.to_ne_bytes().to_vec(),
            ..Default::default()
        };
        assert_eq!(reported_pid(&p), Some(42));
        p.bytes_after = 4;
        assert_eq!(reported_pid(&p), None);
        p.bytes_after = 0;
        p.format = 8;
        assert_eq!(reported_pid(&p), None);
        p.format = 32;
        p.type_ = AtomEnum::WINDOW.into();
        assert_eq!(reported_pid(&p), None);
    }

    #[test]
    #[ignore = "requires Xvfb"]
    fn private_windows_on_xvfb() -> Result<(), Box<dyn std::error::Error>> {
        // Never connect to the user's DISPLAY, even when running all ignored tests.
        let mut server = Command::new("Xvfb")
            .args(["-displayfd", "1", "-nolisten", "tcp", "-terminate"])
            .stdout(Stdio::piped())
            .spawn()?;
        let mut display = String::new();
        BufReader::new(server.stdout.take().unwrap()).read_line(&mut display)?;
        let (conn, screen) = x11rb::connect(Some(&format!(":{}", display.trim().parse::<u16>()?)))?;
        let root = conn.setup().roots[screen].root;
        let list = WindowList::new(&conn, root)?;
        let pid = std::process::id();
        let owner = TargetBinding { pid, start_time: ProcProbe.start_time(pid).unwrap() };
        let create = |parent, x, y| -> Result<Window, Box<dyn std::error::Error>> {
            let id = conn.generate_id()?;
            conn.create_window(0, id, parent, x, y, 100, 80, 0, WindowClass::INPUT_OUTPUT, 0, &Default::default())?
                .check()?;
            conn.map_window(id)?.check()?;
            Ok(id)
        };
        let set_pid =
            |id, pid| conn.change_property32(PropMode::REPLACE, id, list.atoms._NET_WM_PID, AtomEnum::CARDINAL, &[pid]);
        let frame = create(root, -20, 40)?;
        let client = create(frame, 5, 6)?;
        set_pid(client, pid)?.check()?;
        let other = create(root, 0, 0)?;
        set_pid(other, pid)?.check()?;
        // No window manager: only the direct child with a pid qualifies.
        assert_eq!(list.windows()?, vec![(other, WindowInfo { owner, rect: [0., 0., 100., 80.], on_screen: true })]);

        let set_list =
            |atom, ids: &[Window]| conn.change_property32(PropMode::REPLACE, root, atom, AtomEnum::WINDOW, ids);
        set_list(list.atoms._NET_CLIENT_LIST, &[client, other])?.check()?;
        assert_eq!(list.clients()?, [client, other]);
        set_list(list.atoms._NET_CLIENT_LIST_STACKING, &[])?.check()?;
        assert!(list.windows()?.is_empty());

        // Claim the server's own pid. /proc knows it, but XRes must reject it.
        set_pid(other, server.id())?.check()?;
        let gone = create(root, 0, 0)?;
        conn.destroy_window(gone)?.check()?;
        set_list(list.atoms._NET_CLIENT_LIST_STACKING, &[gone, other, client])?.check()?;
        let windows = list.windows()?;
        assert_eq!(windows, vec![(client, WindowInfo { owner, rect: [-15., 46., 100., 80.], on_screen: true })]);
        let plan = |binding| {
            let scope = CaptureScope::Private { display: 1, binding, name: String::new() };
            plan_capture(&scope, [0., 0., 800., 600.], std::slice::from_ref(&windows[0].1))
        };
        assert_eq!(plan(owner).unwrap().keep, Some(vec![[0., 46., 85., 80.]]));
        let stale = TargetBinding { start_time: owner.start_time - 1, ..owner };
        assert_eq!(plan(stale), Err(Refusal::NoTargetWindow));

        conn.change_property32(
            PropMode::REPLACE,
            client,
            list.atoms._NET_WM_STATE,
            AtomEnum::ATOM,
            &[list.atoms._NET_WM_STATE_HIDDEN],
        )?
        .check()?;
        assert!(list.windows()?.is_empty());
        conn.delete_property(client, list.atoms._NET_WM_STATE)?.check()?;
        conn.unmap_window(frame)?.check()?;
        assert!(list.windows()?.is_empty());
        drop(conn);
        assert!(server.wait()?.success());
        Ok(())
    }
}
