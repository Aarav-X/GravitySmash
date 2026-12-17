//! Speech through the browser's Web Speech API (Google in Chrome, the
//! OS speech service in Edge).
//!
//! A one-shot local page on `127.0.0.1` (a secure context, so the browser
//! allows the microphone) listens with `webkitSpeechRecognition` and posts
//! every finished utterance back to the app, which submits it as a task.
//! The audio itself goes to the browser's speech service, never to Freefall.
//! The listener binds the loopback only, and the URL carries a random token
//! so no other local program can post transcripts.

use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::sync::mpsc::{Receiver, Sender};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;

/// A running listener and the page URL to open.
pub struct GoogleSpeech {
    pub url: String,
    shutdown: Arc<AtomicBool>,
    thread: Option<std::thread::JoinHandle<()>>,
}

impl Drop for GoogleSpeech {
    fn drop(&mut self) {
        // The listener is non-blocking and checks this flag every ~120 ms,
        // so joining is quick.
        self.shutdown.store(true, Ordering::Relaxed);
        if let Some(t) = self.thread.take() {
            let _ = t.join();
        }
    }
}

impl GoogleSpeech {
    /// Serve the speech page on an ephemeral loopback port. Transcripts
    /// arrive on the returned receiver.
    pub fn start() -> Result<(GoogleSpeech, Receiver<String>), String> {
        let token = freefall_client_core::owner::random_token_hex();
        let listener =
            TcpListener::bind("127.0.0.1:0").map_err(|e| format!("speech page: {e}"))?;
        let port = listener.local_addr().map_err(|e| format!("speech page: {e}"))?.port();
        let url = format!("http://127.0.0.1:{port}/{token}/");
        let (tx, rx) = std::sync::mpsc::channel::<String>();
        let shutdown = Arc::new(AtomicBool::new(false));
        let shutdown_clone = shutdown.clone();
        listener
            .set_nonblocking(true)
            .map_err(|e| format!("speech page: {e}"))?;
        let thread = std::thread::Builder::new()
            .name("freefall-speech".into())
            .spawn(move || {
                let _ = serve(listener, &token, tx, &shutdown_clone);
            })
            .map_err(|e| format!("speech page: {e}"))?;
        Ok((
            GoogleSpeech {
                url,
                shutdown,
                thread: Some(thread),
            },
            rx,
        ))
    }
}

fn serve(
    listener: TcpListener,
    token: &str,
    tx: Sender<String>,
    shutdown: &AtomicBool,
) -> Result<(), String> {
    while !shutdown.load(Ordering::Relaxed) {
        match listener.accept() {
            Ok((stream, _)) => {
                let _ = handle(stream, token, &tx);
            }
            Err(ref e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                std::thread::sleep(Duration::from_millis(120));
            }
            Err(_) => break,
        }
    }
    Ok(())
}

/// One request: the page itself, or a transcript post.
fn handle(mut stream: TcpStream, token: &str, tx: &Sender<String>) -> Result<(), String> {
    // Accepted sockets inherit the listener's non-blocking mode; reads need
    // to block (briefly) for the body to arrive.
    stream.set_nonblocking(false).map_err(|e| e.to_string())?;
    stream
        .set_read_timeout(Some(Duration::from_secs(5)))
        .map_err(|e| e.to_string())?;
    let mut request: Vec<u8> = Vec::new();
    let mut buf = [0u8; 8192];
    // Read until the header block is complete.
    let head_end = loop {
        if let Some(i) = find(&request, b"\r\n\r\n") {
            break i + 4;
        }
        let n = stream.read(&mut buf).map_err(|e| e.to_string())?;
        if n == 0 || request.len() > 1 << 20 {
            return Ok(());
        }
        request.extend_from_slice(&buf[..n]);
    };
    let head = String::from_utf8_lossy(&request[..head_end]).to_string();
    let first = head.lines().next().unwrap_or("");
    let mut parts = first.split_whitespace();
    let method = parts.next().unwrap_or("");
    let path = parts.next().unwrap_or("");
    if !path.starts_with(&format!("/{token}/")) {
        return respond(&mut stream, "404 Not Found", "text/plain", "nope");
    }
    if method == "POST" {
        // The transcript is the Content-Length bytes after the headers.
        let len: usize = head
            .lines()
            .find_map(|l| {
                let (name, value) = l.split_once(':')?;
                if !name.trim().eq_ignore_ascii_case("content-length") {
                    return None;
                }
                value.trim().parse().ok()
            })
            .unwrap_or(0);
        let want = head_end + len.min(1 << 20);
        while request.len() < want {
            let n = stream.read(&mut buf).map_err(|e| e.to_string())?;
            if n == 0 {
                break;
            }
            request.extend_from_slice(&buf[..n]);
        }
        let body = String::from_utf8_lossy(&request[head_end..]).trim().to_string();
        if !body.is_empty() {
            let _ = tx.send(body);
        }
        return respond(&mut stream, "204 No Content", "text/plain", "");
    }
    respond(&mut stream, "200 OK", "text/html; charset=utf-8", &page(token))
}

fn find(hay: &[u8], needle: &[u8]) -> Option<usize> {
    if needle.len() > hay.len() {
        return None;
    }
    (0..=hay.len() - needle.len()).find(|&i| &hay[i..i + needle.len()] == needle)
}

fn respond(stream: &mut TcpStream, status: &str, content_type: &str, body: &str) -> Result<(), String> {
    let response = format!(
        "HTTP/1.1 {status}\r\nContent-Type: {content_type}\r\nContent-Length: {}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n{body}",
        body.len()
    );
    stream
        .write_all(response.as_bytes())
        .and_then(|_| stream.flush())
        .map_err(|e| e.to_string())
}

/// The speech page: one button, live transcript, every final utterance is
/// posted back. Recognition restarts itself until the page is closed.
fn page(token: &str) -> String {
    format!(
        r#"<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Freefall speech</title>
<style>
  body {{ font-family: Segoe UI, sans-serif; background: #1d1f26; color: #f3f4f7;
         display: flex; flex-direction: column; align-items: center; justify-content: center;
         height: 100vh; margin: 0; gap: 18px; }}
  button {{ font-size: 20px; padding: 14px 34px; border-radius: 12px; border: 0;
            background: #ff6233; color: white; cursor: pointer; }}
  button.off {{ background: #3a3d47; }}
  #status {{ color: #a4a9b5; font-size: 15px; }}
  #text {{ max-width: 46ch; text-align: center; font-size: 17px; line-height: 1.5; min-height: 3em; }}
  .dot {{ display: inline-block; width: 10px; height: 10px; border-radius: 50%;
          background: #555; margin-right: 8px; }}
  .on .dot {{ background: #38c98b; }}
</style>
</head>
<body>
  <div id="wrap">
    <button id="go">🎙 Start listening</button>
    <div id="status"><span class="dot"></span>Not listening</div>
    <div id="text">Speak your task; every sentence is sent to Freefall.</div>
  </div>
<script>
const TOKEN = "{token}";
const go = document.getElementById("go");
const statusEl = document.getElementById("status");
const textEl = document.getElementById("text");
const wrap = document.getElementById("wrap");
const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
let rec = null, want = false, buffer = "";

function setStatus(on, what) {{
  wrap.classList.toggle("on", on);
  statusEl.innerHTML = '<span class="dot"></span>' + what;
}}

function start() {{
  if (!SR) {{
    setStatus(false, "This browser has no Web Speech API. Use Chrome or Edge.");
    return;
  }}
  rec = new SR();
  rec.continuous = true;
  rec.interimResults = true;
  rec.onresult = (e) => {{
    let interim = "";
    for (let i = e.resultIndex; i < e.results.length; i++) {{
      const t = e.results[i][0].transcript;
      if (e.results[i].isFinal) buffer += t + " ";
      else interim += t;
    }}
    textEl.textContent = (buffer + interim).trim() || "…";
    if buffer.trim() {{
      const say = buffer.trim();
      buffer = "";
      textEl.textContent = say;
      fetch("/" + TOKEN + "/say", {{ method: "POST", body: say }});
    }}
  }};
  rec.onerror = (e) => {{
    if (e.error === "not-allowed")
      setStatus(want, "Microphone blocked. Allow it in the address bar, then press Start again.");
  }};
  rec.onend = () => {{
    if (want) {{ try {{ rec.start(); }} catch (_) {{}} }}
    else setStatus(false, "Not listening");
  }};
  want = true;
  try {{ rec.start(); }} catch (_) {{}}
  setStatus(true, "Listening — speak your task");
}}

go.onclick = () => {{
  if (want) {{
    want = false;
    if (rec) rec.stop();
    go.textContent = "🎙 Start listening";
    go.classList.remove("off");
    setStatus(false, "Not listening");
  }} else {{
    go.textContent = "⏹ Stop";
    go.classList.add("off");
    start();
  }}
}};
</script>
</body>
</html>
"#,
        token = token,
    )
}

/// Open the speech page in an app window: Edge first (always on Windows
/// 10/11 and Chromium, so the API is there), then Chrome, then the default
/// browser. `start` treats a first quoted argument as the window title, so
/// an empty title goes first.
pub fn open_in_browser(url: &str) -> Result<(), String> {
    use std::os::windows::process::CommandExt;
    // CREATE_NO_WINDOW: no console flash from cmd.
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    let attempts: [Vec<String>; 3] = [
        vec![String::new(), "msedge".into(), "--app".into(), url.into()],
        vec![String::new(), "chrome".into(), "--app".into(), url.into()],
        vec![String::new(), url.into()],
    ];
    for args in attempts {
        let mut cmd = std::process::Command::new("cmd");
        cmd.arg("/c").arg("start");
        for a in &args {
            cmd.arg(a);
        }
        cmd.creation_flags(CREATE_NO_WINDOW);
        if matches!(cmd.status(), Ok(s) if s.success()) {
            return Ok(());
        }
    }
    Err("could not open a browser (Edge or Chrome not found)".into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn page_posts_final_transcripts_to_the_token_path() {
        let html = page("abc123");
        assert!(html.contains("\"/\" + TOKEN + \"/say\""), "posts to /token/say");
        assert!(html.contains("window.SpeechRecognition || window.webkitSpeechRecognition"));
    }

    #[test]
    fn listener_serves_page_and_relays_posts() {
        let (speech, rx) = GoogleSpeech::start().expect("listener starts");
        let body = format!("POST /{}/say HTTP/1.1\r\nHost: x\r\nContent-Length: 2\r\n\r\nhi", {
            let url = &speech.url;
            let t = url.trim_start_matches("http://127.0.0.1:");
            let t = &t[t.find('/').unwrap() + 1..];
            t.trim_end_matches('/')
        });
        let hostport = speech
            .url
            .trim_start_matches("http://")
            .split('/')
            .next()
            .unwrap()
            .to_string();
        let mut s = TcpStream::connect(&hostport).expect("connect");
        s.write_all(body.as_bytes()).unwrap();
        let mut out = String::new();
        s.read_to_string(&mut out).unwrap();
        assert!(out.contains("204"), "post answered: {out}");
        assert_eq!(rx.recv_timeout(Duration::from_secs(2)).unwrap(), "hi");
        drop(speech);
    }
}
