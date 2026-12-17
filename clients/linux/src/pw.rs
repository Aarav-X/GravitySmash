//! Frames of a portal ScreenCast stream from PipeWire (Linux, `pipewire`
//! feature). The PipeWire loop runs on its own thread and keeps the newest
//! frame. Each capture shares one immutable frame from planning through grab.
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

type Latest = Arc<Mutex<Option<Arc<RawFrame>>>>;

pub struct PipeWireFrames {
    latest: Latest,
    current: Option<Arc<RawFrame>>,
    stop: pw::channel::Sender<()>,
}

impl FrameSource for PipeWireFrames {
    fn refresh(&mut self) {
        self.current = self.latest.lock().ok().and_then(|slot| slot.clone());
    }

    fn current(&self) -> Option<&RawFrame> {
        self.current.as_deref()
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

struct Negotiated {
    format: Option<PixelFormat>,
    size: [u32; 2],
}

impl Negotiated {
    /// Validate a packed 32-bit chunk before it can signal readiness. The
    /// last row needs its pixels, but no trailing stride padding.
    fn frame(&self, bytes: &[u8], offset: usize, size: usize, stride: i32, flags: i32) -> Option<RawFrame> {
        let format = self.format?;
        let [w, h] = self.size;
        // SPA_CHUNK_FLAG_CORRUPTED or SPA_CHUNK_FLAG_EMPTY: the bytes do
        // not represent a usable image. Never treat a negative stride as packed.
        if flags != 0 || w == 0 || h == 0 {
            return None;
        }
        let row = (w as usize).checked_mul(4)?;
        let stride = if stride == 0 {
            row
        } else {
            usize::try_from(stride).ok()?
        };
        let needed = stride.checked_mul(h as usize - 1)?.checked_add(row)?;
        if stride < row || needed > size {
            return None;
        }
        // SPA chunk offsets are relative to the mapped buffer modulo maxsize.
        let start = offset.checked_rem(bytes.len())?;
        let data = bytes.get(start..)?.get(..needed)?;
        Some(RawFrame {
            width: w,
            height: h,
            stride,
            format,
            data: data.to_vec(),
        })
    }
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
                let state_slot = shared.clone();
                let startup = ready_tx.clone();
                let first_frame = ready_tx.clone();
                let listener = stream
                    .add_local_listener_with_user_data(Negotiated {
                        format: None,
                        size: [0, 0],
                    })
                    .state_changed(move |_, _, _, state| {
                        use pw::stream::StreamState;
                        // Closing a source pauses its stream, while losing the
                        // server disconnects it. Neither leaves usable pixels.
                        let error = match state {
                            StreamState::Paused => None,
                            StreamState::Unconnected => Some("pipewire: stream disconnected"),
                            StreamState::Error(_) => Some("pipewire: stream failed"),
                            _ => return,
                        };
                        if let Ok(mut slot) = state_slot.lock() {
                            *slot = None;
                        }
                        if let Some(reason) = error {
                            let _ = startup.send(Err(reason.into()));
                        }
                    })
                    .param_changed(|_, n, id, param| {
                        if id != spa::param::ParamType::Format.as_raw() {
                            return;
                        }
                        // A removed or unparseable format invalidates the old layout.
                        n.format = None;
                        let Some(param) = param else { return };
                        let mut info = spa::param::video::VideoInfoRaw::default();
                        if info.parse(param).is_ok() {
                            n.format = layout(info.format());
                            n.size = [info.size().width, info.size().height];
                        }
                    })
                    .process(move |stream, n| {
                        let Some(mut buffer) = stream.dequeue_buffer() else {
                            return;
                        };
                        if n.format.is_none() {
                            return;
                        }
                        let datas = buffer.datas_mut();
                        let Some(d) = datas.first_mut() else { return };
                        let (offset, size, stride, flags) = {
                            let c = d.chunk();
                            (c.offset() as usize, c.size() as usize, c.stride(), c.flags().bits())
                        };
                        let Some(bytes) = d.data() else { return };
                        let Some(frame) = n.frame(bytes, offset, size, stride, flags) else {
                            return;
                        };
                        publish_frame(&shared, Arc::new(frame), &first_frame);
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
        let mut frames = PipeWireFrames {
            latest,
            current: None,
            stop,
        };
        wait_for_first_frame(&ready_rx, FIRST_FRAME_TIMEOUT)?;
        // The client asks for displays before the first capture cycle.
        frames.refresh();
        Ok(frames)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn frame(width: u32) -> RawFrame {
        RawFrame {
            width,
            height: 1,
            stride: width as usize * 4,
            format: PixelFormat::BGRX,
            data: vec![0; width as usize * 4],
        }
    }

    #[test]
    fn resize_does_not_mix_two_frames_in_one_capture() {
        let initial = Arc::new(frame(4));
        let latest: Latest = Arc::new(Mutex::new(Some(initial.clone())));
        let (stop, _rx) = pw::channel::channel();
        let mut frames = PipeWireFrames {
            latest: latest.clone(),
            current: None,
            stop,
        };
        frames.refresh();
        // KDE may omit the window size. Bounds and grab must use the
        // same frame even when the compositor resizes between the two.
        let bounds = frames.current().unwrap().width;
        *latest.lock().unwrap() = Some(Arc::new(frame(2)));
        let grab = frames.current().unwrap();
        assert_eq!(grab.width, bounds);
        assert!(std::ptr::eq(grab, initial.as_ref()));

        frames.refresh();
        assert_eq!(frames.current().unwrap().width, 2);
        *latest.lock().unwrap() = None;
        frames.refresh();
        assert!(frames.current().is_none());
    }

    #[test]
    fn overlapping_rows_cannot_signal_first_frame_readiness() {
        let n = Negotiated {
            format: Some(PixelFormat::BGRX),
            size: [2, 2],
        };
        let bytes = [0u8; 16];
        // Two 8-byte rows. A 4-byte stride overlaps them and would fail
        // pixels::to_rgb after first-frame readiness had already fired.
        assert!(n.frame(&bytes, 0, 16, 4, 0).is_none());
        assert!(n.frame(&bytes, 0, 16, -8, 0).is_none());
        assert!(n.frame(&bytes, 0, 16, 8, 1).is_none());
        assert!(n.frame(&bytes, 0, 16, 8, 2).is_none());
    }

    #[test]
    fn mapped_rows_allow_offset_and_padding_without_trailing_bytes() {
        let n = Negotiated {
            format: Some(PixelFormat::RGBX),
            size: [1, 2],
        };
        let bytes = [99, 1, 2, 3, 0, 55, 56, 57, 58, 4, 5, 6, 0, 63];
        let f = n.frame(&bytes, 1, 13, 8, 0).unwrap();
        assert_eq!(f.data.len(), 12);
        assert_eq!(n.frame(&bytes, bytes.len() + 1, 12, 8, 0).unwrap().data, f.data);
        assert_eq!(
            crate::pixels::to_rgb(&f.data, f.width, f.height, f.stride, f.format).unwrap(),
            [1, 2, 3, 4, 5, 6]
        );
        assert!(n.frame(&bytes, 1, 11, 8, 0).is_none());
        assert!(n.frame(&bytes[..12], 1, 12, 8, 0).is_none());
        assert!(n.frame(&[], 0, 12, 8, 0).is_none());
        assert_eq!(n.frame(&bytes, 1, 8, 0, 0).unwrap().stride, 4);
    }
}
