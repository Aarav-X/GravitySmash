//! Frames of a portal ScreenCast stream from PipeWire (Linux, `pipewire`
//! feature). The PipeWire loop runs on its own thread and keeps the newest
//! frame; capture takes a copy when it needs one.
//!
//! Only shared-memory buffers in 32-bit RGB layouts are asked for (no DMA-BUF
//! modifiers), so the compositor falls back to buffers the CPU can read.
//!
//! Building this feature requires libpipewire-0.3 and clang.

use std::sync::{Arc, Mutex, mpsc};
use std::time::Duration;

use pipewire as pw;
use pw::properties::properties;
use pw::spa;
use pw::spa::param::video::VideoFormat;
use pw::spa::pod::Pod;

use crate::pixels::PixelFormat;
use crate::portal_dbus::{FrameSource, RawFrame};

type Latest = Arc<Mutex<Option<RawFrame>>>;
const FIRST_FRAME_TIMEOUT: Duration = Duration::from_secs(5);

// A window portal may omit its size. Until the first usable buffer arrives,
// the client has neither display bounds nor pixels for its initial capture.
fn publish(latest: &Latest, frame: RawFrame, ready: &mpsc::Sender<Result<(), String>>) {
    let Ok(mut slot) = latest.lock() else { return };
    if slot.replace(frame).is_none() {
        let _ = ready.send(Ok(()));
    }
}

fn wait_for_frame(ready: &mpsc::Receiver<Result<(), String>>, timeout: Duration) -> Result<(), String> {
    match ready.recv_timeout(timeout) {
        Ok(result) => result,
        Err(mpsc::RecvTimeoutError::Timeout) => Err("pipewire: timed out waiting for the first frame".into()),
        Err(mpsc::RecvTimeoutError::Disconnected) => Err("pipewire thread ended".into()),
    }
}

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
                        let Some(bytes) = d.data() else { return };
                        let [w, h] = n.size;
                        let stride = if stride > 0 { stride as usize } else { w as usize * 4 };
                        let end = offset.saturating_add(size).min(bytes.len());
                        if w == 0
                            || h == 0
                            || end <= offset
                            || end - offset < stride * (h as usize - 1) + w as usize * 4
                        {
                            return;
                        }
                        let frame = RawFrame {
                            width: w,
                            height: h,
                            stride,
                            format,
                            data: bytes[offset..end].to_vec(),
                        };
                        publish(&shared, frame, &first_frame);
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
        let frames = PipeWireFrames { latest, stop };
        wait_for_frame(&ready_rx, FIRST_FRAME_TIMEOUT)?;
        Ok(frames)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn first_frame_supplies_missing_portal_bounds_before_ready() {
        let stream = crate::portal::Stream::default();
        let latest = Latest::default();
        let (tx, rx) = mpsc::channel();
        let bounds = || stream.bounds(latest.lock().unwrap().as_ref().map(|f| [f.width, f.height]));
        assert_eq!(bounds(), None);
        assert!(wait_for_frame(&rx, Duration::ZERO).unwrap_err().contains("timed out"));

        let frame = |width| RawFrame {
            width,
            height: 1,
            stride: width as usize * 4,
            format: PixelFormat::BGRX,
            data: vec![0; width as usize * 4],
        };
        publish(&latest, frame(2), &tx);
        wait_for_frame(&rx, Duration::ZERO).unwrap();
        assert_eq!(bounds(), Some([0.0, 0.0, 2.0, 1.0]));

        publish(&latest, frame(3), &tx);
        assert_eq!(bounds(), Some([0.0, 0.0, 3.0, 1.0]));
        assert_eq!(rx.try_recv(), Err(mpsc::TryRecvError::Empty));
    }

    #[test]
    fn startup_preserves_setup_errors_and_detects_worker_exit() {
        let (tx, rx) = mpsc::channel();
        tx.send(Err("pipewire: setup failed".into())).unwrap();
        drop(tx);
        assert_eq!(
            wait_for_frame(&rx, Duration::ZERO).unwrap_err(),
            "pipewire: setup failed"
        );
        assert_eq!(
            wait_for_frame(&rx, Duration::ZERO).unwrap_err(),
            "pipewire thread ended"
        );
    }
}
