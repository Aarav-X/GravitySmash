//! Windows.Graphics.Capture. Full screen (the default): one capture item for
//! the chosen monitor. Private mode (opt-in): one item per top-level window of
//! the bound app instance, composited on black; no window means no frame,
//! and a failed window capture means no frame (never a fallback to the
//! monitor). D3D11 staging readback, then JPEG through WIC.
//!
//! Capture sessions stay open between frames, so Windows keeps its yellow
//! capture border around what is being shared for the whole run: the
//! system's own live indicator, next to the client's disclosure line.

use std::cell::RefCell;
use std::collections::HashMap;
use std::collections::hash_map::Entry;
use std::time::{Duration, Instant};

use freefall_client_core::backend::{Capture, Frame};
use freefall_client_core::privacy::{CapturePlan, TargetBinding, WindowInfo};
use freefall_client_core::protocol::DisplayInfo;
use windows::Graphics::Capture::{Direct3D11CaptureFramePool, GraphicsCaptureItem, GraphicsCaptureSession};
use windows::Graphics::DirectX::Direct3D11::IDirect3DDevice;
use windows::Graphics::DirectX::DirectXPixelFormat;
use windows::Graphics::SizeInt32;
use windows::Win32::Foundation::{HMODULE, LPARAM, RECT};
use windows::Win32::Graphics::Direct3D::D3D_DRIVER_TYPE_HARDWARE;
use windows::Win32::Graphics::Direct3D11::{
    D3D11_CPU_ACCESS_READ, D3D11_CREATE_DEVICE_BGRA_SUPPORT, D3D11_MAP_READ, D3D11_MAPPED_SUBRESOURCE,
    D3D11_SDK_VERSION, D3D11_TEXTURE2D_DESC, D3D11_USAGE_STAGING, D3D11CreateDevice, ID3D11Device, ID3D11DeviceContext,
    ID3D11Multithread, ID3D11Texture2D,
};
use windows::Win32::Graphics::Dxgi::IDXGIDevice;
use windows::Win32::Graphics::Gdi::{EnumDisplayMonitors, GetMonitorInfoW, HDC, HMONITOR, MONITORINFO};
use windows::Win32::System::WinRT::Direct3D11::{CreateDirect3D11DeviceFromDXGIDevice, IDirect3DDxgiInterfaceAccess};
use windows::Win32::System::WinRT::Graphics::Capture::IGraphicsCaptureItemInterop;
use windows::Win32::UI::WindowsAndMessaging::MONITORINFOF_PRIMARY;
use windows::core::{BOOL, Interface};

use super::jpeg::Jpeg;
use super::probe;
use crate::frame::{self, Bgra, Layer};
use crate::reuse::FrameCache;
use crate::staging::StagingKey;
use crate::winlist;

const FORMAT: DirectXPixelFormat = DirectXPixelFormat::B8G8R8A8UIntNormalized;
const FIRST_FRAME_WAIT: Duration = Duration::from_secs(2);

fn err(what: &'static str) -> impl Fn(windows::core::Error) -> String {
    move |e| format!("capture: {what}: {e}")
}

struct D3d {
    device: ID3D11Device,
    context: ID3D11DeviceContext,
    winrt: IDirect3DDevice,
}

/// A stream's staging texture and the layout it was created for, reused
/// while the captured texture keeps that layout (`StagingKey::matches`).
struct StagingTexture {
    key: StagingKey,
    texture: ID3D11Texture2D,
}

impl D3d {
    fn new() -> Result<D3d, String> {
        let mut device: Option<ID3D11Device> = None;
        let mut context: Option<ID3D11DeviceContext> = None;
        // SAFETY: out pointers are valid for the call.
        unsafe {
            D3D11CreateDevice(
                None,
                D3D_DRIVER_TYPE_HARDWARE,
                HMODULE::default(),
                D3D11_CREATE_DEVICE_BGRA_SUPPORT,
                None,
                D3D11_SDK_VERSION,
                Some(&mut device),
                None,
                Some(&mut context),
            )
        }
        .map_err(err("D3D11 device"))?;
        let device = device.ok_or("capture: no D3D11 device")?;
        let context = context.ok_or("capture: no D3D11 context")?;
        // The frame pools are free-threaded: Windows uses this device from its
        // capture thread while ours copies and maps on the immediate context.
        // The immediate context is not thread-safe on its own.
        let guard: ID3D11Multithread = context.cast().map_err(err("D3D11 multithread"))?;
        // SAFETY: a valid context; the call only sets a flag.
        let _ = unsafe { guard.SetMultithreadProtected(true) };
        let dxgi: IDXGIDevice = device.cast().map_err(err("DXGI device"))?;
        // SAFETY: a valid DXGI device.
        let winrt: IDirect3DDevice = unsafe { CreateDirect3D11DeviceFromDXGIDevice(&dxgi) }
            .and_then(|i| i.cast())
            .map_err(err("WinRT device"))?;
        Ok(D3d { device, context, winrt })
    }

    /// Read `texture` back through the caller's staging texture, created
    /// (or recreated after a layout change) here.
    fn read(
        &self,
        texture: &ID3D11Texture2D,
        size: SizeInt32,
        staging: &mut Option<StagingTexture>,
    ) -> Result<Bgra, String> {
        let mut desc = D3D11_TEXTURE2D_DESC::default();
        // SAFETY: valid out pointer; the staging texture is created, copied,
        // mapped and unmapped on this thread, and read only while mapped.
        unsafe {
            texture.GetDesc(&mut desc);
            let key = StagingKey {
                width: desc.Width,
                height: desc.Height,
                mip_levels: desc.MipLevels,
                array_size: desc.ArraySize,
                format: desc.Format.0,
                sample_count: desc.SampleDesc.Count,
                sample_quality: desc.SampleDesc.Quality,
            };
            if !staging.as_ref().is_some_and(|s| s.key.matches(&key)) {
                desc.Usage = D3D11_USAGE_STAGING;
                desc.BindFlags = 0;
                desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ.0 as u32;
                desc.MiscFlags = 0;
                let mut created: Option<ID3D11Texture2D> = None;
                self.device
                    .CreateTexture2D(&desc, None, Some(&mut created))
                    .map_err(err("staging texture"))?;
                let texture = created.ok_or("capture: no staging texture")?;
                *staging = Some(StagingTexture { key, texture });
            }
            let staging = &staging.as_ref().ok_or("capture: no staging texture")?.texture;
            self.context.CopyResource(staging, texture);
            let mut mapped = D3D11_MAPPED_SUBRESOURCE::default();
            self.context
                .Map(staging, 0, D3D11_MAP_READ, 0, Some(&mut mapped))
                .map_err(err("map"))?;
            let w = (size.Width.max(1) as u32).min(desc.Width);
            let h = (size.Height.max(1) as u32).min(desc.Height);
            let pitch = mapped.RowPitch as usize;
            let row = w as usize * 4;
            // D3D11 guarantees `pitch` bytes per row except the last, which
            // may end right after its pixels: never claim more than that.
            let img = if mapped.pData.is_null() || h == 0 || row == 0 || pitch < row {
                Err("capture: short texture readback".into())
            } else {
                let len = pitch * (h as usize - 1) + row;
                let bytes = std::slice::from_raw_parts(mapped.pData as *const u8, len);
                Bgra::from_rows(w, h, pitch, bytes)
            };
            self.context.Unmap(staging, 0);
            img
        }
    }
}

/// One open capture: an item (monitor or window), its frame pool and session,
/// and the last frame (Windows only sends a frame when something changed).
struct Stream {
    pool: Direct3D11CaptureFramePool,
    session: GraphicsCaptureSession,
    size: SizeInt32,
    last: Option<Bgra>,
    /// Kept per stream: Private mode reads windows of different sizes in
    /// turn, and one shared texture would be recreated on every read.
    staging: Option<StagingTexture>,
}

impl Stream {
    fn open(d3d: &D3d, item: GraphicsCaptureItem) -> Result<Stream, String> {
        let size = item.Size().map_err(err("item size"))?;
        let pool =
            Direct3D11CaptureFramePool::CreateFreeThreaded(&d3d.winrt, FORMAT, 2, size).map_err(err("frame pool"))?;
        let session = pool.CreateCaptureSession(&item).map_err(err("session"))?;
        session.StartCapture().map_err(err("start"))?;
        Ok(Stream {
            pool,
            session,
            size,
            last: None,
            staging: None,
        })
    }

    /// The newest frame: drain what Windows queued, keep the last, read it
    /// back. Waits for the first frame; later, an unchanged screen reuses the
    /// previous one. The bool is true when a new frame arrived from Windows
    /// this call (new pixels that must be encoded again).
    fn latest(&mut self, d3d: &D3d) -> Result<(&Bgra, bool), String> {
        let deadline = Instant::now()
            + if self.last.is_none() {
                FIRST_FRAME_WAIT
            } else {
                Duration::ZERO
            };
        let mut changed = false;
        loop {
            let mut newest = None;
            while let Ok(f) = self.pool.TryGetNextFrame() {
                if let Some(old) = newest.replace(f) {
                    let _ = old.Close();
                }
            }
            if let Some(f) = newest {
                let content = f.ContentSize().map_err(err("content size"))?;
                if !frame::has_pixels(content.Width, content.Height) {
                    // A minimized or mid-resize window sends an empty frame:
                    // skip it (Recreate would fail with E_INVALIDARG) and keep
                    // the last frame, as for an unchanged screen.
                    let _ = f.Close();
                } else {
                    let surface = f.Surface().map_err(err("surface"))?;
                    let access: IDirect3DDxgiInterfaceAccess = surface.cast().map_err(err("surface access"))?;
                    // SAFETY: the surface wraps a D3D11 texture on our device.
                    let texture: ID3D11Texture2D = unsafe { access.GetInterface() }.map_err(err("texture"))?;
                    let img = d3d.read(&texture, content, &mut self.staging);
                    let _ = f.Close();
                    if content.Width != self.size.Width || content.Height != self.size.Height {
                        // The window or monitor changed size: new buffers for the next frames.
                        self.pool
                            .Recreate(&d3d.winrt, FORMAT, 2, content)
                            .map_err(err("recreate"))?;
                        self.size = content;
                    }
                    self.last = Some(img?);
                    changed = true;
                }
            }
            if self.last.is_some() || Instant::now() >= deadline {
                break;
            }
            std::thread::sleep(Duration::from_millis(10));
        }
        let last = self
            .last
            .as_ref()
            .ok_or_else(|| "capture: Windows.Graphics.Capture sent no frame".to_string())?;
        Ok((last, changed))
    }
}

impl Drop for Stream {
    fn drop(&mut self) {
        let _ = self.session.Close();
        let _ = self.pool.Close();
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
struct Monitor {
    handle: HMONITOR,
    /// `[left, top, right, bottom]`, physical pixels.
    rect: [i32; 4],
}

unsafe extern "system" fn collect_monitor(m: HMONITOR, _: HDC, _: *mut RECT, lparam: LPARAM) -> BOOL {
    // SAFETY: lparam is the &mut Vec<(HMONITOR, bool, RECT)> passed below.
    let out = unsafe { &mut *(lparam.0 as *mut Vec<(HMONITOR, bool, RECT)>) };
    let mut info = MONITORINFO {
        cbSize: size_of::<MONITORINFO>() as u32,
        ..Default::default()
    };
    // SAFETY: valid monitor handle from the enumeration and a sized struct.
    if unsafe { GetMonitorInfoW(m, &mut info) }.as_bool() {
        out.push((m, info.dwFlags & MONITORINFOF_PRIMARY != 0, info.rcMonitor));
    }
    BOOL(1)
}

/// Monitors, the primary first: display 1 is the primary monitor.
fn monitors() -> Vec<Monitor> {
    let mut found: Vec<(HMONITOR, bool, RECT)> = Vec::new();
    // SAFETY: the callback only pushes into `found`, which outlives the call.
    let _ = unsafe { EnumDisplayMonitors(None, None, Some(collect_monitor), LPARAM(&mut found as *mut _ as isize)) };
    found.sort_by_key(|(_, primary, r)| (!primary, r.left, r.top));
    found
        .into_iter()
        .map(|(handle, _, r)| Monitor {
            handle,
            rect: [r.left, r.top, r.right, r.bottom],
        })
        .collect()
}

pub struct WinCapture {
    d3d: D3d,
    jpeg: Jpeg,
    monitors: Vec<Monitor>,
    /// Open streams: monitors keyed by -(display id), windows by HWND.
    streams: HashMap<isize, Stream>,
    /// Private mode: the bound app instance. None: full screen only.
    target: Option<TargetBinding>,
    /// The last encoded frame and what it was encoded for.
    last: FrameCache<GrabKey>,
    /// The window list probed once per capture cycle and reused by the
    /// Private-mode grab of the same cycle; cleared at refresh and after use.
    windows_cache: RefCell<Option<Vec<(isize, WindowInfo)>>>,
}

/// Everything a frame's pixels depend on besides whether a source stream
/// produced a new frame. Equal keys with an unchanged source can reuse the
/// last encoded frame.
#[derive(PartialEq)]
enum GrabKey {
    Full {
        display: u32,
        region: [f64; 4],
    },
    Private {
        target: TargetBinding,
        region: [f64; 4],
        /// One entry per composited layer: window, its rect and the kept
        /// part, bottom first.
        layers: Vec<(isize, [f64; 4], [f64; 4])>,
    },
}

impl WinCapture {
    pub fn new(target: Option<TargetBinding>) -> Result<WinCapture, String> {
        if !GraphicsCaptureSession::IsSupported().unwrap_or(false) {
            return Err("capture: Windows.Graphics.Capture is not supported here (Windows 10 1903 or later)".into());
        }
        let monitors = monitors();
        if monitors.is_empty() {
            return Err("capture: no monitor".into());
        }
        Ok(WinCapture {
            d3d: D3d::new()?,
            jpeg: Jpeg::new()?,
            monitors,
            streams: HashMap::new(),
            target,
            last: FrameCache::new(),
            windows_cache: RefCell::new(None),
        })
    }

    fn interop() -> Result<IGraphicsCaptureItemInterop, String> {
        windows::core::factory::<GraphicsCaptureItem, IGraphicsCaptureItemInterop>().map_err(err("interop"))
    }

    /// Re-enumerate monitors and drop streams whose layout moved (#748).
    /// The session calls this at the top of every capture cycle, so
    /// bounds, the display list and the frame crop can never disagree
    /// with live window/input coordinates. Cheap (EnumDisplayMonitors
    /// only); a failed enumeration keeps the last known layout.
    fn refresh_layout(&mut self) {
        // The cycle starts here: the next window read must be fresh.
        self.windows_cache.borrow_mut().take();
        let fresh = monitors();
        if fresh.is_empty() {
            return;
        }
        let old_pairs: Vec<(isize, [i32; 4])> = self.monitors.iter().map(|m| (m.handle.0 as isize, m.rect)).collect();
        let new_pairs: Vec<(isize, [i32; 4])> = fresh.iter().map(|m| (m.handle.0 as isize, m.rect)).collect();
        for key in winlist::stale_monitor_keys(&old_pairs, &new_pairs) {
            self.streams.remove(&key);
        }
        if old_pairs != new_pairs {
            self.last.clear();
        }
        self.monitors = fresh;
    }

    /// The window list for this capture cycle: `windows()` fills the cache
    /// and `grab` takes it, so plan_capture and the Private capture share one
    /// EnumWindows/probe pass. Without a cached read it probes fresh.
    fn cycle_windows(&self) -> Vec<(isize, WindowInfo)> {
        if let Some(cached) = self.windows_cache.borrow().as_ref() {
            return cached.clone();
        }
        let fresh = probe::windows();
        *self.windows_cache.borrow_mut() = Some(fresh.clone());
        fresh
    }

    fn take_windows(&self) -> Vec<(isize, WindowInfo)> {
        self.windows_cache.borrow_mut().take().unwrap_or_else(probe::windows)
    }

    fn monitor_stream<'a>(
        d3d: &D3d,
        streams: &'a mut HashMap<isize, Stream>,
        monitors: &[Monitor],
        display: u32,
    ) -> Result<(&'a Bgra, [i32; 4], bool), String> {
        let m = *monitors
            .get(display.wrapping_sub(1) as usize)
            .ok_or("capture: unknown display")?;
        let key = -(display as isize);
        let stream = match streams.entry(key) {
            Entry::Occupied(entry) => entry.into_mut(),
            Entry::Vacant(entry) => {
                // SAFETY: a monitor handle from EnumDisplayMonitors.
                let item: GraphicsCaptureItem =
                    unsafe { Self::interop()?.CreateForMonitor(m.handle) }.map_err(err("monitor item"))?;
                entry.insert(Stream::open(d3d, item)?)
            }
        };
        let (img, changed) = stream.latest(d3d)?;
        Ok((img, m.rect, changed))
    }

    fn window_stream<'a>(
        d3d: &D3d,
        streams: &'a mut HashMap<isize, Stream>,
        hwnd: isize,
    ) -> Result<(&'a Bgra, bool), String> {
        let stream = match streams.entry(hwnd) {
            Entry::Occupied(entry) => entry.into_mut(),
            Entry::Vacant(entry) => {
                // SAFETY: a top-level window handle of the bound target, checked by the caller.
                let item: GraphicsCaptureItem =
                    unsafe { Self::interop()?.CreateForWindow(probe::hwnd(hwnd)) }.map_err(err("window item"))?;
                entry.insert(Stream::open(d3d, item)?)
            }
        };
        stream.latest(d3d)
    }
}

fn encode(jpeg: &Jpeg, img: Bgra, owner: Option<TargetBinding>) -> Result<Frame, String> {
    let img = frame::downscale(img, frame::MAX_WIDTH);
    Ok(Frame {
        jpeg: jpeg.encode(&img)?,
        width: img.width,
        height: img.height,
        owner,
    })
}

fn intersect(a: [f64; 4], b: [f64; 4]) -> Option<[f64; 4]> {
    let x1 = a[0].max(b[0]);
    let y1 = a[1].max(b[1]);
    let x2 = (a[0] + a[2]).min(b[0] + b[2]);
    let y2 = (a[1] + a[3]).min(b[1] + b[3]);
    (x2 > x1 && y2 > y1).then_some([x1, y1, x2 - x1, y2 - y1])
}

impl Capture for WinCapture {
    fn refresh(&mut self) {
        self.refresh_layout();
    }

    fn displays(&self) -> Vec<DisplayInfo> {
        // Per-monitor DPI aware: points are physical pixels on Windows.
        self.monitors
            .iter()
            .enumerate()
            .map(|(i, m)| DisplayInfo {
                id: i as u32 + 1,
                width_pt: (m.rect[2] - m.rect[0]) as f64,
                height_pt: (m.rect[3] - m.rect[1]) as f64,
                scale: 1.0,
                origin: [m.rect[0] as f64, m.rect[1] as f64],
            })
            .collect()
    }

    fn display_bounds(&self, display: u32) -> Option<[f64; 4]> {
        // Layout is refreshed by the session (refresh()) before this read
        // each capture cycle; never the startup layout (#748).
        let m = self.monitors.get(display.checked_sub(1)? as usize)?;
        Some([
            m.rect[0] as f64,
            m.rect[1] as f64,
            (m.rect[2] - m.rect[0]) as f64,
            (m.rect[3] - m.rect[1]) as f64,
        ])
    }

    fn windows(&self) -> Vec<WindowInfo> {
        self.cycle_windows().into_iter().map(|(_, w)| w).collect()
    }

    fn grab(&mut self, display: u32, plan: &CapturePlan) -> Result<Frame, String> {
        // After a display driver reset the streams only hold pictures from
        // before it: no grab is good until the backends are rebuilt.
        // SAFETY: a plain query on our device.
        unsafe { self.d3d.device.GetDeviceRemovedReason() }.map_err(err("display device lost"))?;
        let grabbed = self.grab_frame(display, plan);
        if grabbed.is_err() {
            // A failed grab can have used up a stream's new frame without
            // encoding it, so the cached frame may be older than the streams:
            // the next grab builds a fresh one.
            self.last.clear();
        }
        grabbed
    }
}

impl WinCapture {
    fn grab_frame(&mut self, display: u32, plan: &CapturePlan) -> Result<Frame, String> {
        let Some(keep) = &plan.keep else {
            // Full screen: the monitor, cropped to the plan's region. The
            // layout is fresh before the crop (Private mode crops nothing to
            // a monitor, so it relies on the session's refresh()).
            self.refresh_layout();
            let key = GrabKey::Full {
                display,
                region: plan.region,
            };
            let Self {
                d3d,
                jpeg,
                monitors,
                streams,
                last,
                ..
            } = self;
            let (img, rect, changed) = Self::monitor_stream(d3d, streams, monitors, display)?;
            if let Some(frame) = last.reuse(&key, changed) {
                return Ok(frame);
            }
            let img = frame::crop(img, [rect[0] as f64, rect[1] as f64], plan.region)?;
            let frame = encode(jpeg, img, None)?;
            last.remember(key, &frame);
            return Ok(frame);
        };
        // Private mode: only the bound instance's own windows, each from its
        // own capture item. Anything missing fails closed.
        let target = self.target.ok_or("capture: Private mode without a bound target")?;
        let windows = self.take_windows();
        let order = winlist::paint_order(&windows, target);
        let start_times = probe::memo_start_time();
        let mut wanted: Vec<(isize, [f64; 4], [f64; 4])> = Vec::new();
        for (hwnd, rect) in order {
            // The app the window belongs to (a Store app frame: the app, not the frame host).
            let (pid, _) = probe::owner_of(probe::hwnd(hwnd));
            if pid != target.pid || start_times(pid) != Some(target.start_time) {
                return Err("capture: a window changed owner".into());
            }
            for k in keep {
                if let Some(part) = intersect(rect, *k) {
                    wanted.push((hwnd, rect, part));
                }
            }
        }
        if wanted.is_empty() {
            return Err("capture: no window of the target app on screen".into());
        }
        // Close streams of windows that are gone; the monitor streams stay.
        let live: Vec<isize> = wanted.iter().map(|(h, _, _)| *h).collect();
        self.streams.retain(|k, _| *k < 0 || live.contains(k));
        let Self {
            d3d,
            jpeg,
            streams,
            last,
            ..
        } = self;
        // Each window is read once, then its owner is checked again: a Store
        // frame can be handed to another app between the check above and the
        // capture. A window that fails is dropped with every layer it has, and
        // its pixels are never composited. A window that passes keeps its
        // stream's image, which compositing borrows below.
        let mut checked: HashMap<isize, bool> = HashMap::new();
        let mut layers_meta: Vec<(isize, [f64; 4], [f64; 4])> = Vec::with_capacity(wanted.len());
        let mut changed = false;
        for (hwnd, rect, part) in wanted {
            let owned = match checked.get(&hwnd) {
                Some(&owned) => owned,
                None => {
                    changed |= Self::window_stream(d3d, streams, hwnd)?.1;
                    let (pid, _) = probe::owner_of(probe::hwnd(hwnd));
                    let owned = pid == target.pid && probe::start_time(pid) == Some(target.start_time);
                    if !owned {
                        streams.remove(&hwnd);
                    }
                    checked.insert(hwnd, owned);
                    owned
                }
            };
            if owned {
                layers_meta.push((hwnd, rect, part));
            }
        }
        if layers_meta.is_empty() {
            return Err("capture: no window of the target app on screen".into());
        }
        let key = GrabKey::Private {
            target,
            region: plan.region,
            layers: layers_meta.clone(),
        };
        if let Some(frame) = last.reuse(&key, changed) {
            return Ok(frame);
        }
        let layers = layers_meta
            .iter()
            .map(|(hwnd, rect, part)| {
                let image = streams
                    .get(hwnd)
                    .and_then(|s| s.last.as_ref())
                    .ok_or("capture: missing window frame")?;
                Ok(Layer {
                    image,
                    origin: [rect[0], rect[1]],
                    keep: *part,
                })
            })
            .collect::<Result<Vec<Layer>, String>>()?;
        let img = frame::composite(plan.region, &layers);
        let frame = encode(jpeg, img, Some(target))?;
        last.remember(key, &frame);
        Ok(frame)
    }
}
