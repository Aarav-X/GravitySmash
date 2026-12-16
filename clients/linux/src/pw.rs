//! Frames of a portal ScreenCast stream from PipeWire (Linux, `pipewire`
//! feature). The PipeWire loop runs on its own thread and keeps the newest
//! frame; capture takes a copy when it needs one.
//!
//! Only shared-memory buffers in 32-bit RGB layouts are asked for (no DMA-BUF
//! modifiers), so the compositor falls back to buffers the CPU can read.
//! PipeWire does not map them for us (no `MAP_BUFFERS`): it would map a
//! memfd with the protection the producer's flags give, and
//! xdg-desktop-portal-wlr leaves out READABLE, so the first read faults.
//! [`copy_from_fd`] maps each memfd read-only itself.
//!
//! Never run on real Linux by its author; it needs libpipewire-0.3 and clang
//! to build, so it is compiled only where those exist (the Linux CI job).

use std::ffi::c_void;
use std::os::fd::RawFd;
use std::os::raw::{c_int, c_long};
use std::sync::{Arc, Mutex};

use pipewire as pw;
use pw::properties::properties;
use pw::spa;
use pw::spa::param::video::VideoFormat;
use pw::spa::pod::Pod;

use crate::pixels::{self, PixelFormat};
use crate::portal_dbus::{FrameSource, RawFrame};

type Latest = Arc<Mutex<Option<RawFrame>>>;

pub struct PipeWireFrames {
    latest: Latest,
    stop: pw::channel::Sender<()>,
}

impl FrameSource for PipeWireFrames {
    fn latest(&self) -> Option<RawFrame> {
        self.latest.lock().ok()?.clone()
    }
}

impl Drop for PipeWireFrames {
    fn drop(&mut self) {
        let _ = self.stop.send(());
    }
}

fn layout(f: VideoFormat) -> Option<PixelFormat> {
    // Little-endian 32-bit words: BGRx bytes are B, G, R, x.
    match f {
        VideoFormat::BGRx | VideoFormat::BGRA => Some(PixelFormat::BGRX),
        VideoFormat::RGBx | VideoFormat::RGBA => Some(PixelFormat::RGBX),
        _ => None,
    }
}

const PROT_READ: c_int = 1;
const MAP_SHARED: c_int = 1;

unsafe extern "C" {
    fn mmap(addr: *mut c_void, len: usize, prot: c_int, flags: c_int, fd: c_int, offset: c_long) -> *mut c_void;
    fn munmap(addr: *mut c_void, len: usize) -> c_int;
}

/// Copies `len` bytes at `start` out of a memfd, mapped read-only just for
/// the copy. A range past the end of the file is refused, so a short buffer
/// is skipped instead of faulting.
pub fn copy_from_fd(fd: RawFd, start: usize, len: usize) -> Option<Vec<u8>> {
    if fd < 0 {
        return None;
    }
    let file_len = std::fs::metadata(format!("/proc/self/fd/{fd}")).ok()?.len();
    let end = pixels::span_in(start, len, file_len)?;
    // SAFETY: a new read-only shared mapping of the file's first `end`
    // bytes, which the file holds; unmapped before returning.
    unsafe {
        let ptr = mmap(std::ptr::null_mut(), end, PROT_READ, MAP_SHARED, fd, 0);
        if ptr as isize == -1 || ptr.is_null() {
            return None;
        }
        let out = std::slice::from_raw_parts((ptr as *const u8).add(start), len).to_vec();
        munmap(ptr, end);
        Some(out)
    }
}

/// The `len` bytes at `offset` of a buffer's data: memory PipeWire gave us
/// a pointer to, or a memfd.
fn read(d: &mut spa::buffer::Data, offset: usize, len: usize) -> Option<Vec<u8>> {
    match d.type_() {
        spa::buffer::DataType::MemPtr => d.data()?.get(offset..offset.checked_add(len)?).map(<[u8]>::to_vec),
        spa::buffer::DataType::MemFd => {
            let raw = d.as_raw();
            let start = pixels::buffer_start(raw.mapoffset, raw.maxsize, offset, len)?;
            copy_from_fd(raw.fd as RawFd, start, len)
        }
        _ => None,
    }
}

struct Negotiated {
    format: Option<PixelFormat>,
    size: [u32; 2],
}

impl PipeWireFrames {
    pub fn start(fd: zbus::zvariant::OwnedFd, node: u32) -> Result<PipeWireFrames, String> {
        let fd: std::os::fd::OwnedFd = fd.into();
        let latest: Latest = Arc::new(Mutex::new(None));
        let (stop, stop_rx) = pw::channel::channel::<()>();
        let (ready_tx, ready_rx) = std::sync::mpsc::channel::<Result<(), String>>();
        let shared = latest.clone();
        std::thread::Builder::new()
            .name("freefall-pipewire".into())
            .spawn(move || {
                let fail = |tx: &std::sync::mpsc::Sender<Result<(), String>>, e: pw::Error| {
                    let _ = tx.send(Err(format!("pipewire: {e}")));
                };
                pw::init();
                let mainloop = match pw::main_loop::MainLoopRc::new(None) {
                    Ok(m) => m,
                    Err(e) => return fail(&ready_tx, e),
                };
                let context = match pw::context::ContextRc::new(&mainloop, None) {
                    Ok(c) => c,
                    Err(e) => return fail(&ready_tx, e),
                };
                let core = match context.connect_fd_rc(fd, None) {
                    Ok(c) => c,
                    Err(e) => return fail(&ready_tx, e),
                };
                let stream = match pw::stream::StreamBox::new(
                    &core,
                    "freefall-capture",
                    properties! {
                        *pw::keys::MEDIA_TYPE => "Video",
                        *pw::keys::MEDIA_CATEGORY => "Capture",
                        *pw::keys::MEDIA_ROLE => "Screen",
                    },
                ) {
                    Ok(s) => s,
                    Err(e) => return fail(&ready_tx, e),
                };
                let listener = stream
                    .add_local_listener_with_user_data(Negotiated {
                        format: None,
                        size: [0, 0],
                    })
                    .param_changed(|_, n, id, param| {
                        let Some(param) = param else { return };
                        if id != spa::param::ParamType::Format.as_raw() {
                            return;
                        }
                        let mut info = spa::param::video::VideoInfoRaw::default();
                        if info.parse(param).is_ok() {
                            n.format = layout(info.format());
                            n.size = [info.size().width, info.size().height];
                        }
                    })
                    .process(move |stream, n| {
                        let Some(format) = n.format else { return };
                        let Some(mut buffer) = stream.dequeue_buffer() else {
                            return;
                        };
                        let datas = buffer.datas_mut();
                        let Some(d) = datas.first_mut() else { return };
                        let (offset, size, stride) = {
                            let c = d.chunk();
                            (c.offset() as usize, c.size() as usize, c.stride())
                        };
                        let [w, h] = n.size;
                        let stride = if stride > 0 { stride as usize } else { w as usize * 4 };
                        let Some(need) = pixels::frame_bytes(w as usize, h as usize, stride) else {
                            return;
                        };
                        if size < need {
                            return;
                        }
                        let Some(data) = read(d, offset, need) else { return };
                        let frame = RawFrame {
                            width: w,
                            height: h,
                            stride,
                            format,
                            data,
                        };
                        if let Ok(mut l) = shared.lock() {
                            *l = Some(frame);
                        }
                    })
                    .register();
                let _listener = match listener {
                    Ok(l) => l,
                    Err(e) => return fail(&ready_tx, e),
                };
                let obj = spa::pod::object!(
                    spa::utils::SpaTypes::ObjectParamFormat,
                    spa::param::ParamType::EnumFormat,
                    spa::pod::property!(
                        spa::param::format::FormatProperties::MediaType,
                        Id,
                        spa::param::format::MediaType::Video
                    ),
                    spa::pod::property!(
                        spa::param::format::FormatProperties::MediaSubtype,
                        Id,
                        spa::param::format::MediaSubtype::Raw
                    ),
                    spa::pod::property!(
                        spa::param::format::FormatProperties::VideoFormat,
                        Choice,
                        Enum,
                        Id,
                        VideoFormat::BGRx,
                        VideoFormat::BGRx,
                        VideoFormat::BGRA,
                        VideoFormat::RGBx,
                        VideoFormat::RGBA
                    ),
                    spa::pod::property!(
                        spa::param::format::FormatProperties::VideoSize,
                        Choice,
                        Range,
                        Rectangle,
                        spa::utils::Rectangle {
                            width: 1920,
                            height: 1080
                        },
                        spa::utils::Rectangle { width: 1, height: 1 },
                        spa::utils::Rectangle {
                            width: 8192,
                            height: 8192
                        }
                    ),
                    spa::pod::property!(
                        spa::param::format::FormatProperties::VideoFramerate,
                        Choice,
                        Range,
                        Fraction,
                        spa::utils::Fraction { num: 5, denom: 1 },
                        spa::utils::Fraction { num: 0, denom: 1 },
                        spa::utils::Fraction { num: 30, denom: 1 }
                    ),
                );
                let values: Vec<u8> = match spa::pod::serialize::PodSerializer::serialize(
                    std::io::Cursor::new(Vec::new()),
                    &spa::pod::Value::Object(obj),
                ) {
                    Ok(v) => v.0.into_inner(),
                    Err(_) => {
                        let _ = ready_tx.send(Err("pipewire: format pod".into()));
                        return;
                    }
                };
                let Some(pod) = Pod::from_bytes(&values) else {
                    let _ = ready_tx.send(Err("pipewire: format pod".into()));
                    return;
                };
                let mut params = [pod];
                if let Err(e) = stream.connect(
                    spa::utils::Direction::Input,
                    Some(node),
                    pw::stream::StreamFlags::AUTOCONNECT,
                    &mut params,
                ) {
                    return fail(&ready_tx, e);
                }
                let quit = mainloop.clone();
                let _stop = stop_rx.attach(mainloop.loop_(), move |_| quit.quit());
                let _ = ready_tx.send(Ok(()));
                mainloop.run();
            })
            .map_err(|e| format!("pipewire thread: {e}"))?;
        ready_rx.recv().map_err(|_| "pipewire thread ended".to_string())??;
        Ok(PipeWireFrames { latest, stop })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn copies_memfd_ranges_without_faulting() {
        use std::io::Write;
        use std::os::fd::AsRawFd;
        let path = std::env::temp_dir().join(format!("freefall-pw-test-{}", std::process::id()));
        std::fs::File::create(&path)
            .unwrap()
            .write_all(&(0u8..100).collect::<Vec<_>>())
            .unwrap();
        let f = std::fs::File::open(&path).unwrap();
        assert_eq!(copy_from_fd(f.as_raw_fd(), 10, 5), Some(vec![10, 11, 12, 13, 14]));
        // Past the end of the file: skipped, not a SIGBUS.
        assert_eq!(copy_from_fd(f.as_raw_fd(), 98, 5), None);
        assert_eq!(copy_from_fd(-1, 0, 5), None);
        std::fs::remove_file(&path).unwrap();
    }
}
