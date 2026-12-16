//! Frames of a portal ScreenCast stream from PipeWire (Linux, `pipewire`
//! feature). The PipeWire loop runs on its own thread and keeps the newest
//! frame; capture takes a copy when it needs one.
//!
//! Only shared-memory buffers in 32-bit RGB layouts are asked for (no DMA-BUF
//! modifiers), so the compositor falls back to buffers the CPU can read.
//!
//! Building this feature requires libpipewire-0.3 and clang.

use std::sync::{Arc, Mutex, mpsc};

use pipewire as pw;
use pw::properties::properties;
use pw::spa;
use pw::spa::param::video::VideoFormat;
use pw::spa::pod::Pod;

use crate::pixels::PixelFormat;
use crate::portal::{FIRST_FRAME_TIMEOUT, publish_frame, wait_for_first_frame};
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

fn read_dmabuf(fd: i32, offset: usize, len: usize) -> Option<Vec<u8>> {
    const PROT_READ: i32 = 1;
    const MAP_SHARED: i32 = 1;
    const MAP_FAILED: *mut std::ffi::c_void = !0usize as *mut std::ffi::c_void;
    const DMA_BUF_IOCTL_SYNC: std::ffi::c_ulong = 0x4008_6200;
    const DMA_BUF_SYNC_READ: u64 = 1 << 0;
    const DMA_BUF_SYNC_END: u64 = 1 << 2;

    #[repr(C)]
    struct DmaBufSync {
        flags: u64,
    }

    unsafe extern "C" {
        fn mmap(
            addr: *mut std::ffi::c_void,
            length: usize,
            prot: i32,
            flags: i32,
            fd: i32,
            offset: i64,
        ) -> *mut std::ffi::c_void;
        fn munmap(addr: *mut std::ffi::c_void, length: usize) -> i32;
        fn ioctl(fd: i32, request: std::ffi::c_ulong, ...) -> i32;
    }

    if fd < 0 || len == 0 {
        return None;
    }
    let map_len = offset.checked_add(len)?;
    // SAFETY: fd is a valid PipeWire DMA-BUF descriptor for the duration of process();
    // we map it read-only, copy out the pixel slice, and unmap before returning.
    unsafe {
        let ptr = mmap(std::ptr::null_mut(), map_len, PROT_READ, MAP_SHARED, fd, 0);
        if ptr == MAP_FAILED {
            return None;
        }
        let mut sync_start = DmaBufSync {
            flags: DMA_BUF_SYNC_READ,
        };
        let _ = ioctl(fd, DMA_BUF_IOCTL_SYNC, &mut sync_start);
        let bytes = std::slice::from_raw_parts((ptr as *const u8).add(offset), len).to_vec();
        let mut sync_end = DmaBufSync {
            flags: DMA_BUF_SYNC_READ | DMA_BUF_SYNC_END,
        };
        let _ = ioctl(fd, DMA_BUF_IOCTL_SYNC, &mut sync_end);
        munmap(ptr, map_len);
        Some(bytes)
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
        let (ready_tx, ready_rx) = mpsc::channel();
        let shared = latest.clone();
        std::thread::Builder::new()
            .name("freefall-pipewire".into())
            .spawn(move || {
                let fail = |tx: &mpsc::Sender<Result<(), String>>, e: pw::Error| {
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
                let first_frame = ready_tx.clone();
                let err_tx = ready_tx.clone();
                let listener = stream
                    .add_local_listener_with_user_data(Negotiated {
                        format: None,
                        size: [0, 0],
                    })
                    .state_changed(move |_, _, _old, new| {
                        if let pw::stream::StreamState::Error(msg) = new {
                            let _ = err_tx.send(Err(format!("pipewire: {msg}")));
                        }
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
                        if w == 0 || h == 0 {
                            return;
                        }
                        let stride = if stride > 0 { stride as usize } else { w as usize * 4 };
                        let needed = stride * (h as usize - 1) + w as usize * 4;
                        let data = if let Some(bytes) = d.data() {
                            let end = offset.saturating_add(size).min(bytes.len());
                            if end <= offset || end - offset < needed {
                                return;
                            }
                            bytes[offset..end].to_vec()
                        } else if d.type_() == spa::buffer::DataType::DmaBuf {
                            let fd = d.as_raw().fd as i32;
                            let Some(bytes) = read_dmabuf(fd, offset, needed) else {
                                return;
                            };
                            bytes
                        } else {
                            return;
                        };
                        let frame = RawFrame {
                            width: w,
                            height: h,
                            stride,
                            format,
                            data,
                        };
                        publish_frame(&shared, frame, &first_frame);
                    })
                    .register();
                let _listener = match listener {
                    Ok(l) => l,
                    Err(e) => return fail(&ready_tx, e),
                };
                let make_format_pod = |with_modifier: bool| -> Result<Vec<u8>, ()> {
                    let mut props = vec![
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
                    ];
                    if with_modifier {
                        // Compositors like niri mark Video:modifier as MANDATORY;
                        // prefer linear (0) so DMA-BUFs are CPU-mappable, with
                        // DRM_FORMAT_MOD_INVALID as fallback for SHM/implicit layout.
                        props.push(spa::pod::Property {
                            key: spa::param::format::FormatProperties::VideoModifier.as_raw(),
                            flags: spa::pod::PropertyFlags::empty(),
                            value: spa::pod::Value::Choice(spa::pod::ChoiceValue::Long(spa::utils::Choice(
                                spa::utils::ChoiceFlags::empty(),
                                spa::utils::ChoiceEnum::Enum {
                                    default: 0_i64,
                                    alternatives: vec![0_i64, 0x00ff_ffff_ffff_ffff_i64],
                                },
                            ))),
                        });
                    }
                    let obj = spa::pod::Object {
                        type_: spa::utils::SpaTypes::ObjectParamFormat.as_raw(),
                        id: spa::param::ParamType::EnumFormat.as_raw(),
                        properties: props,
                    };
                    spa::pod::serialize::PodSerializer::serialize(
                        std::io::Cursor::new(Vec::new()),
                        &spa::pod::Value::Object(obj),
                    )
                    .map(|v| v.0.into_inner())
                    .map_err(|_| ())
                };
                let (Ok(values_mod), Ok(values_plain)) = (make_format_pod(true), make_format_pod(false)) else {
                    let _ = ready_tx.send(Err("pipewire: format pod".into()));
                    return;
                };
                let (Some(pod_mod), Some(pod_plain)) = (Pod::from_bytes(&values_mod), Pod::from_bytes(&values_plain))
                else {
                    let _ = ready_tx.send(Err("pipewire: format pod".into()));
                    return;
                };
                let mut params = [pod_mod, pod_plain];
                if let Err(e) = stream.connect(
                    spa::utils::Direction::Input,
                    Some(node),
                    pw::stream::StreamFlags::AUTOCONNECT | pw::stream::StreamFlags::MAP_BUFFERS,
                    &mut params,
                ) {
                    return fail(&ready_tx, e);
                }
                let quit = mainloop.clone();
                let _stop = stop_rx.attach(mainloop.loop_(), move |_| quit.quit());
                mainloop.run();
            })
            .map_err(|e| format!("pipewire thread: {e}"))?;
        // Construct before waiting so Drop also stops the loop on timeout.
        let frames = PipeWireFrames { latest, stop };
        wait_for_first_frame(&ready_rx, FIRST_FRAME_TIMEOUT)?;
        Ok(frames)
    }
}
