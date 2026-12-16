//! Spoken replies for Windows: on-device Windows SAPI5 (`ISpVoice`, default)
//! and optional OpenAI streaming TTS (`gpt-4o-mini-tts` PCM16 24 kHz over
//! WinHTTP -> `VoicePlayer`, falling back to SAPI5 when unavailable).

use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::mpsc::{self, Sender};
use std::thread;

use windows::Win32::Media::Speech::{
    ISpObjectToken, ISpObjectTokenCategory, ISpVoice, SPF_ASYNC, SPF_PURGEBEFORESPEAK, SpObjectTokenCategory, SpVoice,
};
use windows::Win32::Networking::WinHttp::{
    WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY, WINHTTP_ADDREQ_FLAG_ADD, WINHTTP_DISABLE_COOKIES, WINHTTP_FLAG_REFRESH,
    WINHTTP_FLAG_SECURE, WINHTTP_OPEN_REQUEST_FLAGS, WINHTTP_OPTION_DISABLE_FEATURE, WINHTTP_QUERY_FLAG_NUMBER,
    WINHTTP_QUERY_STATUS_CODE, WinHttpAddRequestHeaders, WinHttpCloseHandle, WinHttpConnect, WinHttpOpen,
    WinHttpOpenRequest, WinHttpQueryDataAvailable, WinHttpQueryHeaders, WinHttpReadData, WinHttpReceiveResponse,
    WinHttpSendRequest, WinHttpSetOption, WinHttpSetTimeouts,
};
use windows::Win32::System::Com::{
    CLSCTX_ALL, COINIT_APARTMENTTHREADED, CoCreateInstance, CoInitializeEx, CoTaskMemFree, CoUninitialize,
};
use windows::core::{PCWSTR, w};

use super::audio::VoicePlayer;
use super::render::wide;
use crate::ui::speech_models::{CLOUD_VOICES, openai_speed, sapi_rate};
use crate::ui::store::VoiceEngine;

const SPCAT_VOICES: PCWSTR = w!(r"HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Speech\Voices");
const STREAM_CHUNK_BYTES: usize = 4_800; // 100 ms at 24 kHz mono PCM16

#[derive(Clone, Debug)]
pub struct SpeakConfig {
    pub engine: VoiceEngine,
    pub voice: String,
    pub rate: f32,
    pub openai_key: Option<String>,
}

enum SapiCmd {
    Speak { text: String, voice: String, rate: i32 },
    Stop,
    Shutdown,
}

/// Manages both SAPI5 and OpenAI TTS with immediate barge-in cancellation.
pub struct Speaker {
    sapi_tx: Sender<SapiCmd>,
    player: VoicePlayer,
    epoch: Arc<AtomicU64>,
}

impl Speaker {
    pub fn new(player: VoicePlayer) -> Self {
        let (sapi_tx, rx) = mpsc::channel::<SapiCmd>();
        thread::spawn(move || {
            // SAFETY: dedicated STA thread for SAPI5 COM objects.
            unsafe {
                let _ = CoInitializeEx(None, COINIT_APARTMENTTHREADED);
                let voice_obj: Option<ISpVoice> = CoCreateInstance(&SpVoice, None, CLSCTX_ALL).ok();
                while let Ok(cmd) = rx.recv() {
                    match cmd {
                        SapiCmd::Speak { text, voice, rate } => {
                            if let Some(ref sp) = voice_obj {
                                let _ = sp.SetRate(rate);
                                if voice.trim().is_empty() {
                                    let _ = sp.SetVoice(None);
                                } else if let Some(tok) = find_sapi_token(&voice) {
                                    let _ = sp.SetVoice(&tok);
                                }
                                let w = wide(&text);
                                let _ =
                                    sp.Speak(PCWSTR(w.as_ptr()), (SPF_ASYNC.0 | SPF_PURGEBEFORESPEAK.0) as u32, None);
                            }
                        }
                        SapiCmd::Stop => {
                            if let Some(ref sp) = voice_obj {
                                let _ = sp.Speak(PCWSTR::null(), (SPF_ASYNC.0 | SPF_PURGEBEFORESPEAK.0) as u32, None);
                            }
                        }
                        SapiCmd::Shutdown => {
                            if let Some(ref sp) = voice_obj {
                                let _ = sp.Speak(PCWSTR::null(), (SPF_ASYNC.0 | SPF_PURGEBEFORESPEAK.0) as u32, None);
                            }
                            break;
                        }
                    }
                }
                drop(voice_obj);
                CoUninitialize();
            }
        });
        Self {
            sapi_tx,
            player,
            epoch: Arc::new(AtomicU64::new(0)),
        }
    }

    pub fn speak(&self, text: &str, cfg: &SpeakConfig) {
        let trimmed = text.trim();
        if trimmed.is_empty() {
            return;
        }
        let limited: String = trimmed.chars().take(4_000).collect();
        if cfg.engine == VoiceEngine::OpenAI
            && let Some(key) = cfg
                .openai_key
                .as_deref()
                .map(str::trim)
                .filter(|k| !k.is_empty() && !k.chars().any(char::is_control))
        {
            // Cancel any in-flight stream so two HTTP responses never interleave PCM chunks.
            let epoch = self.epoch.fetch_add(1, Ordering::SeqCst) + 1;
            self.player.flush();
            let _ = self.sapi_tx.send(SapiCmd::Stop);
            let epoch_ref = self.epoch.clone();
            let player = self.player.clone();
            let sapi_tx = self.sapi_tx.clone();
            let key = key.to_string();
            let voice = CLOUD_VOICES
                .iter()
                .copied()
                .find(|&v| v.eq_ignore_ascii_case(cfg.voice.trim()))
                .unwrap_or("alloy")
                .to_string();
            let speed = openai_speed(cfg.rate);
            let fallback_rate = sapi_rate(cfg.rate);
            thread::spawn(move || {
                if !stream_openai_tts(&key, &voice, speed, &limited, &player, &epoch_ref, epoch)
                    && epoch_ref.load(Ordering::SeqCst) == epoch
                {
                    let _ = sapi_tx.send(SapiCmd::Speak {
                        text: limited,
                        voice: String::new(),
                        rate: fallback_rate,
                    });
                }
            });
            return;
        }
        // Cancel any active OpenAI TTS stream so SAPI5 and cloud audio never overlap.
        self.epoch.fetch_add(1, Ordering::SeqCst);
        self.player.flush();
        let _ = self.sapi_tx.send(SapiCmd::Speak {
            text: limited,
            voice: cfg.voice.clone(),
            rate: sapi_rate(cfg.rate),
        });
    }

    pub fn stop(&self) {
        self.epoch.fetch_add(1, Ordering::SeqCst);
        self.player.flush();
        let _ = self.sapi_tx.send(SapiCmd::Stop);
    }

    pub fn shutdown(&self) {
        self.epoch.fetch_add(1, Ordering::SeqCst);
        let _ = self.sapi_tx.send(SapiCmd::Shutdown);
    }
}

/// List installed Windows SAPI5 voice names.
pub fn list_system_voices() -> Vec<String> {
    let mut out = Vec::new();
    // SAFETY: STA/COM query for installed SAPI5 voice tokens.
    unsafe {
        let cat: Result<ISpObjectTokenCategory, _> = CoCreateInstance(&SpObjectTokenCategory, None, CLSCTX_ALL);
        let Ok(cat) = cat else { return out };
        if cat.SetId(SPCAT_VOICES, false).is_err() {
            return out;
        }
        let Ok(enumerator) = cat.EnumTokens(PCWSTR::null(), PCWSTR::null()) else {
            return out;
        };
        let mut count = 0u32;
        if enumerator.GetCount(&mut count).is_err() {
            return out;
        }
        for i in 0..count {
            if let Ok(tok) = enumerator.Item(i)
                && let Ok(name) = tok.GetStringValue(PCWSTR::null())
            {
                let parsed = name.to_string();
                CoTaskMemFree(Some(name.0 as *const core::ffi::c_void));
                if let Ok(s) = parsed {
                    let trimmed = s.trim().to_string();
                    if !trimmed.is_empty() {
                        out.push(trimmed);
                    }
                }
            }
        }
    }
    out
}

unsafe fn find_sapi_token(want: &str) -> Option<ISpObjectToken> {
    unsafe {
        let cat: ISpObjectTokenCategory = CoCreateInstance(&SpObjectTokenCategory, None, CLSCTX_ALL).ok()?;
        cat.SetId(SPCAT_VOICES, false).ok()?;
        let enumerator = cat.EnumTokens(PCWSTR::null(), PCWSTR::null()).ok()?;
        let mut count = 0u32;
        enumerator.GetCount(&mut count).ok()?;
        for i in 0..count {
            if let Ok(tok) = enumerator.Item(i)
                && let Ok(name) = tok.GetStringValue(PCWSTR::null())
            {
                let parsed = name.to_string();
                CoTaskMemFree(Some(name.0 as *const core::ffi::c_void));
                if let Ok(s) = parsed
                    && s.trim().eq_ignore_ascii_case(want.trim())
                {
                    return Some(tok);
                }
            }
        }
    }
    None
}

struct WinHttpHandle(*mut core::ffi::c_void);
impl Drop for WinHttpHandle {
    fn drop(&mut self) {
        if !self.0.is_null() {
            unsafe {
                let _ = WinHttpCloseHandle(self.0);
            }
        }
    }
}

/// Stream PCM16 24 kHz mono from OpenAI `/v1/audio/speech`. Returns `true` if
/// at least one audio chunk was played (or cancelled mid-stream).
fn stream_openai_tts(
    key: &str,
    voice: &str,
    speed: f64,
    text: &str,
    player: &VoicePlayer,
    epoch_ref: &AtomicU64,
    epoch: u64,
) -> bool {
    let body = serde_json::json!({
        "model": "gpt-4o-mini-tts",
        "input": text,
        "voice": voice,
        "response_format": "pcm",
        "speed": speed,
    })
    .to_string();
    let body_bytes = body.as_bytes();

    // SAFETY: WinHTTP handles are scoped in RAII wrappers.
    unsafe {
        let session = WinHttpHandle(WinHttpOpen(
            w!("Freefall"),
            WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY,
            PCWSTR::null(),
            PCWSTR::null(),
            0,
        ));
        if session.0.is_null() {
            return false;
        }
        let _ = WinHttpSetTimeouts(session.0, 15_000, 15_000, 15_000, 20_000);
        let connect = WinHttpHandle(WinHttpConnect(session.0, w!("api.openai.com"), 443, 0));
        if connect.0.is_null() {
            return false;
        }
        let flags = WINHTTP_FLAG_REFRESH.0 | WINHTTP_FLAG_SECURE.0;
        let request = WinHttpHandle(WinHttpOpenRequest(
            connect.0,
            w!("POST"),
            w!("/v1/audio/speech"),
            PCWSTR::null(),
            PCWSTR::null(),
            std::ptr::null(),
            WINHTTP_OPEN_REQUEST_FLAGS(flags),
        ));
        if request.0.is_null() {
            return false;
        }
        let no_cookies = WINHTTP_DISABLE_COOKIES;
        let _ = WinHttpSetOption(
            Some(request.0),
            WINHTTP_OPTION_DISABLE_FEATURE,
            Some(std::slice::from_raw_parts(
                &no_cookies as *const u32 as *const u8,
                size_of::<u32>(),
            )),
        );
        // Never follow redirects that could forward the Authorization header elsewhere.
        let never: u32 = windows::Win32::Networking::WinHttp::WINHTTP_OPTION_REDIRECT_POLICY_NEVER;
        if WinHttpSetOption(
            Some(request.0),
            windows::Win32::Networking::WinHttp::WINHTTP_OPTION_REDIRECT_POLICY,
            Some(std::slice::from_raw_parts(
                &never as *const u32 as *const u8,
                size_of::<u32>(),
            )),
        )
        .is_err()
        {
            return false;
        }
        let headers: Vec<u16> = format!("Authorization: Bearer {key}\r\nContent-Type: application/json\r\n")
            .encode_utf16()
            .collect();
        if WinHttpAddRequestHeaders(request.0, &headers, WINHTTP_ADDREQ_FLAG_ADD).is_err() {
            return false;
        }
        if WinHttpSendRequest(
            request.0,
            None,
            Some(body_bytes.as_ptr() as *const core::ffi::c_void),
            body_bytes.len() as u32,
            body_bytes.len() as u32,
            0,
        )
        .is_err()
        {
            return false;
        }
        if WinHttpReceiveResponse(request.0, std::ptr::null_mut()).is_err() {
            return false;
        }
        let mut status: u32 = 0;
        let mut sz = size_of::<u32>() as u32;
        if WinHttpQueryHeaders(
            request.0,
            WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER,
            PCWSTR::null(),
            Some(&mut status as *mut u32 as *mut core::ffi::c_void),
            &mut sz,
            std::ptr::null_mut(),
        )
        .is_err()
            || !(200..300).contains(&status)
        {
            return false;
        }

        let mut pending = Vec::<u8>::with_capacity(STREAM_CHUNK_BYTES * 2);
        let mut played = false;
        loop {
            if epoch_ref.load(Ordering::SeqCst) != epoch {
                return true;
            }
            let mut avail = 0u32;
            if WinHttpQueryDataAvailable(request.0, &mut avail).is_err() || avail == 0 {
                break;
            }
            let to_read = (avail as usize).min(16_384);
            let mut buf = vec![0u8; to_read];
            let mut read = 0u32;
            if WinHttpReadData(
                request.0,
                buf.as_mut_ptr() as *mut core::ffi::c_void,
                to_read as u32,
                &mut read,
            )
            .is_err()
                || read == 0
            {
                break;
            }
            pending.extend_from_slice(&buf[..read as usize]);
            while pending.len() >= STREAM_CHUNK_BYTES {
                if epoch_ref.load(Ordering::SeqCst) != epoch {
                    return true;
                }
                let chunk: Vec<u8> = pending.drain(..STREAM_CHUNK_BYTES).collect();
                player.play(chunk);
                played = true;
            }
        }
        if epoch_ref.load(Ordering::SeqCst) == epoch && pending.len() >= 2 {
            let even = pending.len() - (pending.len() % 2);
            player.play(pending[..even].to_vec());
            played = true;
        }
        played
    }
}
