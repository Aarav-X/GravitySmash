//! Microphone and speaker over WASAPI, shared mode, converted by Windows to
//! what the brain speaks: PCM16, 24 kHz, mono. The microphone is open only
//! while Live is on; the speaker plays the agent's voice with pause and drop.
//! The threads, and what they decide, are `app::sound`: this file only opens,
//! reads and writes the streams.

use std::sync::Arc;
use std::sync::mpsc::Sender;
use std::time::Duration;

use windows::Win32::Media::Audio::{
    AUDCLNT_E_DEVICE_INVALIDATED, AUDCLNT_E_RESOURCES_INVALIDATED, AUDCLNT_E_SERVICE_NOT_RUNNING,
    AUDCLNT_SHAREMODE_SHARED, AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM, AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY,
    AUDCLNT_STREAMOPTIONS_NONE, AudioCategory_Speech, AudioClientProperties, DEVICE_STATE_ACTIVE, IAudioCaptureClient,
    IAudioClient, IAudioClient2, IAudioRenderClient, IMMDevice, IMMDeviceEnumerator, MMDeviceEnumerator,
    WAVE_FORMAT_PCM, WAVEFORMATEX, eCapture, eCommunications, eConsole, eRender,
};
use windows::Win32::System::Com::{CLSCTX_ALL, COINIT_MULTITHREADED, CoCreateInstance, CoInitializeEx, CoUninitialize};
use windows::core::{HSTRING, Interface};

use crate::app::model::Command;
pub use crate::app::sound::Levels;
use crate::app::sound::{self, Input, Microphone, Output, Packet, Player};
use crate::app::worker::{Mic, Speaker};

/// 24 kHz mono PCM16: the protocol's audio.
const RATE: u32 = sound::RATE;
/// AUDCLNT_BUFFERFLAGS_SILENT
const SILENT: u32 = 2;

fn format() -> WAVEFORMATEX {
    WAVEFORMATEX {
        wFormatTag: WAVE_FORMAT_PCM as u16,
        nChannels: 1,
        nSamplesPerSec: RATE,
        nAvgBytesPerSec: RATE * 2,
        nBlockAlign: 2,
        wBitsPerSample: 16,
        cbSize: 0,
    }
}

fn err(what: &'static str) -> impl Fn(windows::core::Error) -> String {
    move |e| format!("{what}: {e}")
}

/// COM on this thread while it lives: the MTA, unless the thread already
/// has an apartment (the UI's STA), which is then used as it is. Declared
/// before the COM objects it serves, so it goes after them.
struct Com(bool);

impl Com {
    fn new() -> Com {
        // SAFETY: balanced by Drop, only when it succeeded.
        Com(unsafe { CoInitializeEx(None, COINIT_MULTITHREADED) }.is_ok())
    }
}

impl Drop for Com {
    fn drop(&mut self) {
        if self.0 {
            // SAFETY: the CoInitializeEx of `new`, on this thread.
            unsafe { CoUninitialize() }
        }
    }
}

/// The endpoint `id`, only when it is connected; None: the Windows default.
///
/// # Safety
/// COM must be initialized on the calling thread.
unsafe fn device(capture: bool, id: Option<&str>) -> Result<IMMDevice, String> {
    unsafe {
        let devices: IMMDeviceEnumerator =
            CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL).map_err(err("audio devices"))?;
        if let Some(id) = id {
            let device = devices.GetDevice(&HSTRING::from(id)).map_err(err("audio device"))?;
            // GetDevice also finds a device that is unplugged or turned off.
            if device.GetState().map_err(err("audio device"))? != DEVICE_STATE_ACTIVE {
                return Err("not connected".into());
            }
            return Ok(device);
        }
        let flow = if capture { eCapture } else { eRender };
        devices.GetDefaultAudioEndpoint(flow, eConsole).map_err(|_| {
            if capture {
                "no microphone".to_string()
            } else {
                "no speaker".to_string()
            }
        })
    }
}

/// # Safety
/// COM must be initialized on the calling thread.
unsafe fn init(device: &IMMDevice, capture: bool) -> Result<IAudioClient, String> {
    unsafe {
        let client: IAudioClient = device.Activate(CLSCTX_ALL, None).map_err(err("audio client"))?;
        // Speech: Windows applies its speech processing (echo cancellation
        // and noise suppression where the device offers them) to the mic.
        if capture && let Ok(c2) = client.cast::<IAudioClient2>() {
            let props = AudioClientProperties {
                cbSize: size_of::<AudioClientProperties>() as u32,
                bIsOffload: false.into(),
                eCategory: AudioCategory_Speech,
                Options: AUDCLNT_STREAMOPTIONS_NONE,
            };
            let _ = c2.SetClientProperties(&props);
        }
        let f = format();
        client
            .Initialize(
                AUDCLNT_SHAREMODE_SHARED,
                AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM | AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY,
                2_000_000, // 200 ms
                0,
                &f,
                None,
            )
            .map_err(err("audio format"))?;
        Ok(client)
    }
}

/// Why a microphone stream stopped, in words for the user.
fn lost(e: windows::core::Error) -> String {
    let code = e.code();
    if code == AUDCLNT_E_DEVICE_INVALIDATED {
        "the microphone was unplugged or turned off".into()
    } else if code == AUDCLNT_E_SERVICE_NOT_RUNNING {
        "the Windows audio service stopped".into()
    } else if code == AUDCLNT_E_RESOURCES_INVALIDATED {
        "Windows reset the microphone".into()
    } else {
        format!("the microphone stopped working ({e})")
    }
}

/// A started capture stream on this thread.
struct CaptureStream {
    cap: IAudioCaptureClient,
    client: IAudioClient,
    _com: Com,
}

/// The stream of microphone `id` (None: the default), started.
fn open_capture(id: Option<&str>) -> Result<Box<dyn Input>, String> {
    let com = Com::new();
    // SAFETY: COM on this thread (`com`); the objects stay on it.
    unsafe {
        let client = init(&device(true, id)?, true)?;
        let cap: IAudioCaptureClient = client.GetService().map_err(err("capture"))?;
        client.Start().map_err(err("start"))?;
        Ok(Box::new(CaptureStream { cap, client, _com: com }))
    }
}

impl Input for CaptureStream {
    fn read(&mut self, buf: &mut Vec<u8>) -> Result<Packet, String> {
        // SAFETY: the stream's own buffer, released before return.
        unsafe {
            if self.cap.GetNextPacketSize().map_err(lost)? == 0 {
                return Ok(Packet::None);
            }
            let (mut data, mut frames, mut flags) = (std::ptr::null_mut(), 0u32, 0u32);
            self.cap
                .GetBuffer(&mut data, &mut frames, &mut flags, None, None)
                .map_err(lost)?;
            let bytes = frames as usize * 2;
            if flags & SILENT != 0 || data.is_null() {
                buf.extend(std::iter::repeat_n(0u8, bytes));
            } else {
                buf.extend_from_slice(std::slice::from_raw_parts(data, bytes));
            }
            self.cap.ReleaseBuffer(frames).map_err(lost)?;
            Ok(if flags & SILENT != 0 {
                Packet::Silent
            } else {
                Packet::Sound
            })
        }
    }
}

impl Drop for CaptureStream {
    fn drop(&mut self) {
        // SAFETY: the stream's own client, on its thread.
        unsafe {
            let _ = self.client.Stop();
        }
    }
}

/// A render stream on this thread, stopped until the voice starts it.
struct RenderStream {
    render: IAudioRenderClient,
    client: IAudioClient,
    size: usize,
    _com: Com,
}

/// The stream of speaker `id` (None: the default).
fn open_render(id: Option<&str>) -> Result<Box<dyn Output>, String> {
    let com = Com::new();
    // SAFETY: COM on this thread (`com`); the objects stay on it.
    unsafe {
        let client = init(&device(false, id)?, false)?;
        let render: IAudioRenderClient = client.GetService().map_err(err("render"))?;
        let size = client.GetBufferSize().map_err(err("buffer"))? as usize;
        Ok(Box::new(RenderStream {
            render,
            client,
            size,
            _com: com,
        }))
    }
}

impl Output for RenderStream {
    fn capacity(&self) -> usize {
        self.size
    }
    fn padding(&mut self) -> Result<usize, String> {
        // SAFETY: the stream's own client, on its thread.
        unsafe { self.client.GetCurrentPadding() }
            .map(|p| p as usize)
            .map_err(err("padding"))
    }
    fn write(&mut self, samples: &[i16]) -> Result<(), String> {
        let n = samples.len() as u32;
        // SAFETY: GetBuffer gives room for `n` frames of 2 bytes.
        unsafe {
            let ptr = self.render.GetBuffer(n).map_err(err("write"))?;
            std::ptr::copy_nonoverlapping(samples.as_ptr() as *const u8, ptr, samples.len() * 2);
            self.render.ReleaseBuffer(n, 0).map_err(err("write"))
        }
    }
    fn start(&mut self) -> Result<(), String> {
        // SAFETY: the stream's own client, on its thread.
        unsafe { self.client.Start() }.map_err(err("start"))
    }
    fn stop(&mut self) -> Result<(), String> {
        // SAFETY: as above.
        unsafe { self.client.Stop() }.map_err(err("stop"))
    }
    fn reset(&mut self) -> Result<(), String> {
        // SAFETY: as above.
        unsafe { self.client.Reset() }.map_err(err("reset"))
    }
}

impl Drop for RenderStream {
    fn drop(&mut self) {
        // SAFETY: the stream's own client, on its thread.
        unsafe {
            let _ = self.client.Stop();
        }
    }
}

/// What Windows says about this app and the microphone. Newer Windows 11
/// gives each desktop app its own switch and asks on first use; until the
/// user answers, a capture stream opens but hears only silence. With
/// `request`, a pending choice is asked for now (Windows shows its prompt).
pub fn microphone_access(request: bool) -> (AccessStatus, String) {
    use windows::Security::Authorization::AppCapabilityAccess::{AppCapability, AppCapabilityAccessStatus as S};
    let word = |s: S| match s {
        S::Allowed => "allowed",
        S::UserPromptRequired => "not asked yet",
        S::DeniedByUser => "turned off for Freefall",
        S::DeniedBySystem => "turned off for this device or by policy",
        S::NotDeclaredByApp => "not declared (no per-app switch)",
        _ => "unknown",
    };
    let cap = match AppCapability::Create(&windows::core::HSTRING::from("microphone")) {
        Ok(c) => c,
        Err(e) => return (AccessStatus::Unknown, format!("no answer from Windows: {e}")),
    };
    let mut status = match cap.CheckAccess() {
        Ok(s) => s,
        Err(e) => return (AccessStatus::Unknown, format!("no answer from Windows: {e}")),
    };
    let mut asked = false;
    if request && status == S::UserPromptRequired {
        asked = true;
        if let Ok(s) = cap.RequestAccessAsync().and_then(|op| op.join()) {
            status = s;
        }
    }
    let kind = match status {
        S::Allowed | S::NotDeclaredByApp => AccessStatus::Usable,
        S::UserPromptRequired => AccessStatus::Pending,
        S::DeniedByUser | S::DeniedBySystem => AccessStatus::Denied,
        _ => AccessStatus::Unknown,
    };
    (kind, format!("{}{}", word(status), if asked { " (asked)" } else { "" }))
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum AccessStatus {
    Usable,
    Pending,
    Denied,
    Unknown,
}

/// The microphone: Windows' permission, then `app::sound`'s thread.
pub struct WinMic {
    mic: Microphone,
    /// Let Windows show its consent prompt when the choice is pending.
    ask: bool,
}

impl WinMic {
    pub fn new(tx: Sender<Command>, levels: Arc<Levels>) -> WinMic {
        WinMic {
            mic: Microphone::new(tx, levels, Arc::new(open_capture), super::log),
            ask: true,
        }
    }

    /// For `--mic-test`: never prompts (a choice for that copy's path would
    /// not carry to the installed app's).
    pub fn without_asking(tx: Sender<Command>, levels: Arc<Levels>) -> WinMic {
        let mut mic = WinMic::new(tx, levels);
        mic.ask = false;
        mic
    }
}

impl Mic for WinMic {
    fn open(&mut self) -> Result<(), String> {
        if self.mic.is_open() {
            return Ok(());
        }
        // Ask Windows first: a stream it has not allowed hears only silence.
        let (access, words) = microphone_access(self.ask);
        super::log(&format!("mic: Windows access: {words}"));
        match access {
            AccessStatus::Pending if !self.ask => {}
            AccessStatus::Denied => {
                return Err(format!(
                    "Windows has the microphone {words}. Turn Freefall on in Settings > Privacy & security > Microphone."
                ));
            }
            AccessStatus::Pending => {
                return Err(
                    "Windows has not allowed the microphone yet: answer its prompt, then turn Live on again.".into(),
                );
            }
            AccessStatus::Usable | AccessStatus::Unknown => {}
        }
        self.mic.open()
    }

    fn close(&mut self) {
        self.mic.close();
    }

    fn set_device(&mut self, id: Option<String>) -> Result<(), String> {
        self.mic.set_device(id)
    }
}

/// The speaker: `app::sound`'s player on WASAPI streams.
pub struct WinSpeaker(Player);

impl WinSpeaker {
    pub fn new(levels: Arc<Levels>) -> WinSpeaker {
        WinSpeaker(Player::new(levels, Arc::new(open_render), super::log))
    }
}

impl Speaker for WinSpeaker {
    fn play(&mut self, pcm: &[u8]) {
        self.0.play(pcm);
    }
    fn pause(&mut self, on: bool) {
        self.0.pause(on);
    }
    fn flush(&mut self) {
        self.0.flush();
    }
    fn set_device(&mut self, id: Option<String>) {
        self.0.set_device(id);
    }
}

/// One audio device for the pickers.
pub struct Endpoint {
    pub id: String,
    pub name: String,
    pub default: bool,
    /// Microphones only: what 250 ms of it sounds like, RMS dBFS.
    pub level_db: Option<f64>,
}

/// The window lists devices on a thread of its own.
const _: fn() = || {
    fn send<T: Send>() {}
    send::<Endpoint>();
};

/// The active microphones (`capture`) or speakers, default first marked.
/// Microphones are listened to for 250 ms, all at the same time, so the menu
/// can say which ones hear nothing. Any thread: COM is set up here.
pub fn endpoints(capture: bool) -> Vec<Endpoint> {
    let _com = Com::new();
    // SAFETY: COM on this thread (`_com`); every object drops in there.
    let mut out = unsafe { list(capture) };
    if capture {
        let heard = sound::each_at_once(&out, |e| listen_to(&e.id, 250));
        for (e, db) in out.iter_mut().zip(heard) {
            e.level_db = db.flatten();
        }
    }
    out
}

/// # Safety
/// COM must be initialized on the calling thread.
unsafe fn list(capture: bool) -> Vec<Endpoint> {
    use windows::Win32::Devices::FunctionDiscovery::PKEY_Device_FriendlyName;
    use windows::Win32::System::Com::STGM_READ;
    use windows::Win32::System::Com::StructuredStorage::PropVariantToStringAlloc;
    let mut out = Vec::new();
    unsafe {
        let Ok(devices) = CoCreateInstance::<_, IMMDeviceEnumerator>(&MMDeviceEnumerator, None, CLSCTX_ALL) else {
            return out;
        };
        let flow = if capture { eCapture } else { eRender };
        let id_of = |d: &IMMDevice| d.GetId().ok().and_then(|p| p.to_string().ok()).unwrap_or_default();
        let default = devices.GetDefaultAudioEndpoint(flow, eConsole).ok().map(|d| id_of(&d));
        let Ok(all) = devices.EnumAudioEndpoints(flow, DEVICE_STATE_ACTIVE) else {
            return out;
        };
        for i in 0..all.GetCount().unwrap_or(0) {
            let Ok(d) = all.Item(i) else { continue };
            let id = id_of(&d);
            let name = d
                .OpenPropertyStore(STGM_READ)
                .and_then(|p| p.GetValue(&PKEY_Device_FriendlyName))
                .and_then(|v| PropVariantToStringAlloc(&v))
                .ok()
                .and_then(|p| p.to_string().ok())
                .unwrap_or_else(|| "Unnamed device".into());
            out.push(Endpoint {
                default: default.as_deref() == Some(id.as_str()),
                id,
                name,
                level_db: None,
            });
        }
    }
    out
}

/// What `ms` of microphone `id` sounds like, RMS dBFS; on a thread of its own.
fn listen_to(id: &str, ms: u64) -> Option<f64> {
    let _com = Com::new();
    // SAFETY: COM on this thread (`_com`); every object drops in here.
    unsafe {
        let device = device(true, Some(id)).ok()?;
        native_level(&device, ms).ok().map(|(_, db)| db)
    }
}

/// Every active microphone: its name, whether it is the default (and the
/// default for calls), and what 1.5 s of it sounds like (samples, RMS and
/// peak in dBFS). For `--mic-test`; nothing of the sound is kept.
pub fn survey() -> Vec<String> {
    use windows::Win32::Devices::FunctionDiscovery::PKEY_Device_FriendlyName;
    use windows::Win32::System::Com::STGM_READ;
    use windows::Win32::System::Com::StructuredStorage::PropVariantToStringAlloc;
    let mut out = Vec::new();
    // SAFETY: COM on this thread; every object drops before return.
    unsafe {
        let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
        let Ok(devices) = CoCreateInstance::<_, IMMDeviceEnumerator>(&MMDeviceEnumerator, None, CLSCTX_ALL) else {
            return vec!["no audio devices".into()];
        };
        let id_of = |d: &IMMDevice| d.GetId().ok().and_then(|p| p.to_string().ok()).unwrap_or_default();
        let console = devices
            .GetDefaultAudioEndpoint(eCapture, eConsole)
            .ok()
            .map(|d| id_of(&d));
        let comms = devices
            .GetDefaultAudioEndpoint(eCapture, eCommunications)
            .ok()
            .map(|d| id_of(&d));
        let Ok(all) = devices.EnumAudioEndpoints(eCapture, DEVICE_STATE_ACTIVE) else {
            return vec!["no microphones".into()];
        };
        for i in 0..all.GetCount().unwrap_or(0) {
            let Ok(d) = all.Item(i) else { continue };
            let id = id_of(&d);
            let name = d
                .OpenPropertyStore(STGM_READ)
                .and_then(|p| p.GetValue(&PKEY_Device_FriendlyName))
                .and_then(|v| PropVariantToStringAlloc(&v))
                .ok()
                .and_then(|p| p.to_string().ok())
                .unwrap_or_else(|| "?".into());
            let volume = d
                .Activate::<windows::Win32::Media::Audio::Endpoints::IAudioEndpointVolume>(CLSCTX_ALL, None)
                .ok()
                .map(|v| {
                    let muted = v.GetMute().map(|b| b.as_bool()).unwrap_or(false);
                    let level = v.GetMasterVolumeLevelScalar().unwrap_or(-1.0);
                    format!(
                        "{}input volume {:.0}%",
                        if muted { "MUTED, " } else { "" },
                        level * 100.0
                    )
                })
                .unwrap_or_else(|| "input volume ?".into());
            let mut line = format!(
                "{name} ({volume}){}{}: ",
                if console.as_deref() == Some(id.as_str()) {
                    " [default]"
                } else {
                    ""
                },
                if comms.as_deref() == Some(id.as_str()) {
                    " [default for calls]"
                } else {
                    ""
                },
            );
            let heard = init(&d, true).and_then(|c| {
                let cap: IAudioCaptureClient = c.GetService().map_err(err("capture"))?;
                c.Start().map_err(err("start"))?;
                let mut samples: Vec<i16> = Vec::new();
                let end = std::time::Instant::now() + Duration::from_millis(1500);
                while std::time::Instant::now() < end {
                    std::thread::sleep(Duration::from_millis(10));
                    while cap.GetNextPacketSize().unwrap_or(0) > 0 {
                        let (mut data, mut frames, mut flags) = (std::ptr::null_mut(), 0u32, 0u32);
                        if cap.GetBuffer(&mut data, &mut frames, &mut flags, None, None).is_err() {
                            break;
                        }
                        if flags & SILENT == 0 && !data.is_null() {
                            let b = std::slice::from_raw_parts(data, frames as usize * 2);
                            samples.extend(b.chunks_exact(2).map(|x| i16::from_le_bytes([x[0], x[1]])));
                        } else {
                            samples.extend(std::iter::repeat_n(0, frames as usize));
                        }
                        let _ = cap.ReleaseBuffer(frames);
                    }
                }
                let _ = c.Stop();
                Ok(samples)
            });
            match heard {
                Ok(s) => {
                    let peak = s.iter().map(|x| (*x as i32).abs()).max().unwrap_or(0);
                    let mean = s.iter().map(|x| (*x as f64 / 32768.0).powi(2)).sum::<f64>() / s.len().max(1) as f64;
                    let db = |x: f64| if x > 0.0 { 20.0 * x.log10() } else { -120.0 };
                    line += &format!(
                        "{} samples, RMS {:.1} dBFS, peak {:.1} dBFS",
                        s.len(),
                        db(mean.sqrt()),
                        db(peak as f64 / 32768.0)
                    );
                }
                Err(e) => line += &format!("did not open: {e}"),
            }
            out.push(line);
            out.push(format!("    native, no conversion, no speech mode: {}", native(&d)));
        }
    }
    out
}

/// 1.5 s of a microphone in its own shared format (float32 as a rule), with
/// no conversion and no category: tells a muted stream from our settings.
///
/// # Safety
/// COM must be initialized on the calling thread.
unsafe fn native(d: &IMMDevice) -> String {
    unsafe {
        native_level(d, 1500)
            .map(|(s, _)| s)
            .unwrap_or_else(|e| format!("did not open: {e}"))
    }
}

/// # Safety
/// COM must be initialized on the calling thread.
unsafe fn native_level(d: &IMMDevice, ms: u64) -> Result<(String, f64), String> {
    use windows::Win32::System::Com::CoTaskMemFree;
    unsafe {
        let run = || -> Result<(String, f64), String> {
            let c: IAudioClient = d.Activate(CLSCTX_ALL, None).map_err(err("audio client"))?;
            let fmt = c.GetMixFormat().map_err(err("mix format"))?;
            let f = *fmt;
            let init = c.Initialize(AUDCLNT_SHAREMODE_SHARED, 0, 2_000_000, 0, fmt, None);
            CoTaskMemFree(Some(fmt as *const _));
            init.map_err(err("init"))?;
            let cap: IAudioCaptureClient = c.GetService().map_err(err("capture"))?;
            c.Start().map_err(err("start"))?;
            let (block, bits, rate, channels) = (f.nBlockAlign as usize, f.wBitsPerSample, { f.nSamplesPerSec }, {
                f.nChannels
            });
            let (mut sum, mut n, mut peak) = (0f64, 0usize, 0f64);
            let end = std::time::Instant::now() + Duration::from_millis(ms);
            while std::time::Instant::now() < end {
                std::thread::sleep(Duration::from_millis(10));
                while cap.GetNextPacketSize().unwrap_or(0) > 0 {
                    let (mut data, mut frames, mut flags) = (std::ptr::null_mut(), 0u32, 0u32);
                    if cap.GetBuffer(&mut data, &mut frames, &mut flags, None, None).is_err() {
                        break;
                    }
                    if flags & SILENT == 0 && !data.is_null() {
                        let b = std::slice::from_raw_parts(data, frames as usize * block);
                        let mut add = |x: f64| {
                            sum += x * x;
                            n += 1;
                            peak = peak.max(x.abs());
                        };
                        match bits {
                            32 => b
                                .chunks_exact(4)
                                .for_each(|x| add(f32::from_le_bytes([x[0], x[1], x[2], x[3]]) as f64)),
                            16 => b
                                .chunks_exact(2)
                                .for_each(|x| add(i16::from_le_bytes([x[0], x[1]]) as f64 / 32768.0)),
                            _ => {}
                        }
                    } else {
                        n += frames as usize;
                    }
                    let _ = cap.ReleaseBuffer(frames);
                }
            }
            let _ = c.Stop();
            let db = |x: f64| if x > 0.0 { 20.0 * x.log10() } else { -120.0 };
            let rms = db((sum / n.max(1) as f64).sqrt());
            Ok((
                format!(
                    "{} Hz, {} ch, {}-bit: RMS {:.1} dBFS, peak {:.1} dBFS",
                    rate,
                    channels,
                    bits,
                    rms,
                    db(peak)
                ),
                rms,
            ))
        };
        run()
    }
}
