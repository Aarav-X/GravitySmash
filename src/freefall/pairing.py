"""Loopback-only phone pairing: pair a phone, read text status, submit a
request and answer confirmations. No screen frame ever leaves this module.

The service binds 127.0.0.1 only; for a phone use an SSH tunnel to the port
(macOS: `ssh -L PORT:127.0.0.1:PORT mac`). Pairing uses a one-time token in
the URL fragment so it never reaches the server's request line; each paired
device gets a random key stored only as a hash, and revoking it refuses the
next request at once. The mobile page is self-contained and text-only.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import math
import secrets
import time
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

MAX_BODY = 16 * 1024
MAX_DEVICES = 8
PAIR_TTL_S = 600
MAX_TEXT = 2000
MAX_NAME = 64
_BAD_KEY_PARTS = ("jpeg", "jpg", "png", "image", "frame", "screenshot", "b64", "data_url", "photo")
_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Freefall</title>
<style>
:root{color-scheme:light dark;font-family:-apple-system,BlinkMacSystemFont,sans-serif}
body{margin:0;background:#f4f6f8;color:#16202a}main{max-width:34rem;margin:0 auto;padding:1.25rem}
h1{font-size:1.4rem;margin:.2rem 0 1rem}section{background:#fff;border-radius:14px;padding:1rem;margin:0 0 1rem;box-shadow:0 1px 3px #0002}
input,textarea,button{font:inherit;box-sizing:border-box;width:100%;border-radius:9px;border:1px solid #b9c3cd;padding:.65rem;margin:.25rem 0}
button{background:#0f7b6c;color:#fff;border:0;font-weight:600}button.secondary{background:#68757f}button:disabled{opacity:.5}
.row{display:flex;gap:.5rem}.row>*{flex:1}.muted{color:#5a6874;font-size:.9rem}.item{border-top:1px solid #e1e6eb;padding:.6rem 0}
@media(prefers-color-scheme:dark){body{background:#111820;color:#e8eef4}section{background:#1b2530;box-shadow:none}input,textarea{background:#111820;color:#e8eef4}.muted{color:#9fb0c0}.item{border-color:#2c3946}}
</style></head>
<body><main>
<h1>Freefall</h1>
<p id="status" class="muted">Loading…</p>
<section id="pair" hidden><h2>Pair this phone</h2>
<p class="muted">Enter the pairing code or scan the QR code shown in Freefall on your Mac, then give this phone a name.</p>
<input id="token" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="Pairing code">
<input id="name" maxlength="64" placeholder="Phone name" value="Phone">
<button id="pairBtn">Pair</button></section>
<section id="app" hidden>
<div id="label" class="item"></div>
<div id="tasks"></div>
<div id="confirms"></div>
<textarea id="request" maxlength="2000" rows="3" placeholder="Ask Freefall…"></textarea>
<button id="send">Send request</button>
</section>
<p class="muted">This page receives text status only, never screen images. Freefall stays in charge on your Mac: modes and confirmations cannot be changed here, and Esc twice on the Mac stops everything.</p>
</main><script>
const KEY='freefall-device-key';
const $=id=>document.getElementById(id);
let timer=null;
function token(){return location.hash.replace(/^#/,'')}
if(token()){$('token').value=token();history.replaceState(null,'',location.pathname)}
function show(pair){$('pair').hidden=!pair;$('app').hidden=pair;$('status').textContent=pair?'Not paired':'Paired'}
async function api(path,opts={}){
  const k=localStorage.getItem(KEY)||'';
  const r=await fetch(path,{...opts,headers:{'content-type':'application/json','authorization':'Bearer '+k,...(opts.headers||{})}});
  if(r.status===401){localStorage.removeItem(KEY);show(true);throw new Error('unauthorized')}
  const d=await r.json().catch(()=>({}));
  if(!r.ok)throw new Error(d.error||('HTTP '+r.status));
  return d;
}
function text(tag,cls,s){const e=document.createElement(tag);if(cls)e.className=cls;e.textContent=s;return e}
async function load(){
  if(!localStorage.getItem(KEY)){show(true);return}
  try{
    const s=await api('/api/state');
    show(false);$('label').textContent=s.label||'';
    const tasks=$('tasks');tasks.replaceChildren();
    for(const t of (s.tasks||[])){const d=text('div','item',(t.title||'Task')+' — '+(t.state||''));tasks.append(d)}
    const cf=$('confirms');cf.replaceChildren();
    for(const c of (s.confirmations||[])){
      const box=text('div','item',c.summary||'Confirm?');const row=document.createElement('div');row.className='row';
      const yes=text('button','', 'Yes');const no=text('button','secondary','No');
      const answer=async v=>{yes.disabled=no.disabled=true;try{await api('/api/confirm',{method:'POST',body:JSON.stringify({confirm_id:c.confirm_id,approved:v})})}catch(e){}load()};
      yes.onclick=()=>answer(true);no.onclick=()=>answer(false);row.append(yes,no);box.append(row);cf.append(box);
    }
    $('status').textContent=s.confirmations&&s.confirmations.length?'Waiting for your answer':'Connected'
  }catch(e){$('status').textContent=e.message}
}
$('pairBtn').onclick=async()=>{
  $('status').textContent='Pairing…';
  try{
    const r=await fetch('/api/pair',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({token:$('token').value.trim(),name:$('name').value.trim()})});
    const d=await r.json();if(!r.ok)throw new Error(d.error||'Pairing failed');
    localStorage.setItem(KEY,d.key);$('token').value='';await load();
  }catch(e){$('status').textContent=e.message==='pairing_failed'?'Pairing code is wrong or expired':e.message}
};
$('send').onclick=async()=>{
  const t=$('request').value.trim();if(!t)return;
  try{await api('/api/request',{method:'POST',body:JSON.stringify({text:t})});$('request').value=''}catch(e){$('status').textContent=e.message}
  load();
};
show(true);load();timer=setInterval(load,2000);
</script></body></html>"""


def _clean(value: Any, limit: int, *, multiline: bool = False) -> str:
    if not isinstance(value, str):
        return ""
    bad = {"\x00"}
    if not multiline:
        bad.update("\r\n\t")
    kept = "".join(ch for ch in value if ch not in bad and (ch.isprintable() or (multiline and ch in "\n\t")))
    return " ".join(kept.split()) if not multiline else kept.strip()[:limit]


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _safe_key(key: Any) -> bool:
    k = str(key).lower()
    return len(k) <= 40 and not any(part in k for part in _BAD_KEY_PARTS)


def _safe(value: Any, depth: int = 0) -> Any:
    if depth > 5:
        return None
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return value[:500]
    if isinstance(value, list):
        return [v for item in value[:50] if (v := _safe(item, depth + 1)) is not None]
    if isinstance(value, dict):
        return {str(k): v for k, item in value.items() if _safe_key(k) and (v := _safe(item, depth + 1)) is not None}
    return None


def safe_snapshot(raw: Any) -> dict[str, Any]:
    """Only text/JSON state: any image/frame-like key is dropped at every depth."""
    clean = _safe(raw)
    return clean if isinstance(clean, dict) else {}


@runtime_checkable
class PairingLink(Protocol):
    """What a paired phone can reach. Implementations must not return frames."""

    def snapshot(self) -> dict[str, Any]: ...

    async def submit(self, text: str) -> None: ...

    async def answer(self, confirm_id: str, approved: bool) -> bool: ...


@dataclass
class Device:
    id: str
    name: str
    key_hash: str
    created_at: float


class PairingService:
    """Off-by-default loopback HTTP server for paired phones."""

    def __init__(self, link: PairingLink, *, now=time.monotonic, pair_ttl_s: float = PAIR_TTL_S):
        self.link = link
        self.now = now
        self.pair_ttl_s = pair_ttl_s
        self._server: asyncio.AbstractServer | None = None
        self._port = 0
        self._devices: dict[str, Device] = {}
        self._by_hash: dict[str, Device] = {}
        self._token_hash: str | None = None
        self._token_exp = 0.0

    @property
    def running(self) -> bool:
        return self._server is not None

    @property
    def port(self) -> int:
        return self._port

    async def start(self) -> dict[str, Any]:
        """Listen on 127.0.0.1 with a fresh port and return a fresh pairing URL."""
        if self._server is None:
            self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0, limit=MAX_BODY + 8192)
            self._port = self._server.sockets[0].getsockname()[1]
        return self.new_pairing()

    def new_pairing(self) -> dict[str, Any]:
        """Rotate the one-time pairing token (the token travels in the URL fragment)."""
        if self._server is None:
            raise RuntimeError("pairing is not running")
        token = secrets.token_urlsafe(24)
        self._token_hash = _hash(token)
        self._token_exp = self.now() + self.pair_ttl_s
        base = f"http://127.0.0.1:{self._port}"
        return {"address": base, "pair_url": f"{base}/pair#{token}", "expires_in": self.pair_ttl_s}

    async def stop(self) -> None:
        server, self._server = self._server, None
        self._port = 0
        self._devices.clear()
        self._by_hash.clear()
        self._token_hash = None
        if server is not None:
            server.close()
            await server.wait_closed()

    def devices(self) -> list[dict[str, str]]:
        return [{"id": d.id, "name": d.name} for d in self._devices.values()]

    def revoke(self, device_id: str) -> bool:
        d = self._devices.pop(device_id, None)
        if d is None:
            return False
        self._by_hash.pop(d.key_hash, None)
        return True

    def _token_ok(self, token: Any) -> bool:
        if not isinstance(token, str) or not self._token_hash or self.now() > self._token_exp:
            return False
        return hmac.compare_digest(_hash(token), self._token_hash)

    def _auth(self, headers: dict[str, str]) -> Device | None:
        value = headers.get("authorization", "")
        if not value.startswith("Bearer "):
            return None
        key = value[7:].strip()
        return self._by_hash.get(_hash(key)) if key else None

    async def _respond(self, writer: asyncio.StreamWriter, status: int, body: bytes, ctype: str) -> None:
        reason = {
            200: "OK",
            400: "Bad Request",
            401: "Unauthorized",
            403: "Forbidden",
            404: "Not Found",
            413: "Payload Too Large",
            429: "Too Many Requests",
            503: "Service Unavailable",
        }.get(status, "Error")
        head = (
            f"HTTP/1.1 {status} {reason}\r\nContent-Type: {ctype}\r\nContent-Length: {len(body)}\r\n"
            f"Cache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nReferrer-Policy: no-referrer\r\n"
            f"Content-Security-Policy: {_CSP}\r\nConnection: close\r\n\r\n"
        ).encode("latin-1")
        try:
            writer.write(head + body)
            await writer.drain()
        except ConnectionError:
            pass
        finally:
            writer.close()

    @staticmethod
    def _json(body: bytes) -> dict[str, Any] | None:
        try:
            data = json.loads(body.decode("utf-8")) if body else None
        except (UnicodeDecodeError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    async def _route(self, method: str, path: str, headers: dict[str, str], body: bytes) -> tuple[int, bytes, str]:
        js = "application/json"
        if method == "GET" and path in ("/", "/pair"):
            return 200, PAGE.encode("utf-8"), "text/html; charset=utf-8"
        if method == "POST" and path == "/api/pair":
            data = self._json(body)
            if data is None:
                return 400, b'{"error":"bad_request"}', js
            name = _clean(data.get("name"), MAX_NAME)
            if not self._token_ok(data.get("token")) or not name:
                return 403, b'{"error":"pairing_failed"}', js
            if len(self._devices) >= MAX_DEVICES:
                return 429, b'{"error":"too_many_devices"}', js
            self._token_hash = None  # one-time
            key = secrets.token_urlsafe(32)
            device = Device(id=secrets.token_hex(4), name=name, key_hash=_hash(key), created_at=self.now())
            self._devices[device.id] = device
            self._by_hash[device.key_hash] = device
            return 200, json.dumps({"id": device.id, "name": device.name, "key": key}).encode(), js
        device = self._auth(headers)
        if device is None:
            return 401, b'{"error":"unauthorized"}', js
        if method == "GET" and path == "/api/state":
            try:
                snap = safe_snapshot(self.link.snapshot())
            except Exception:
                return 503, b'{"error":"unavailable"}', js
            return 200, json.dumps(snap, allow_nan=False).encode(), js
        if method == "POST" and path == "/api/request":
            data = self._json(body)
            raw = data.get("text") if data else None
            if not isinstance(raw, str) or len(raw) > MAX_TEXT:
                return 400, b'{"error":"bad_request"}', js
            text = _clean(raw, MAX_TEXT, multiline=True)
            if not text:
                return 400, b'{"error":"bad_request"}', js
            try:
                await self.link.submit(text)
            except ValueError:
                return 400, b'{"error":"refused"}', js
            return 200, b'{"ok":true}', js
        if method == "POST" and path == "/api/confirm":
            data = self._json(body)
            cid, approved = (data.get("confirm_id"), data.get("approved")) if data else (None, None)
            if not isinstance(cid, str) or not 1 <= len(cid) <= 128 or not isinstance(approved, bool):
                return 400, b'{"error":"bad_request"}', js
            try:
                ok = bool(await self.link.answer(cid, approved))
            except Exception:
                ok = False
            return 200, json.dumps({"ok": ok}).encode(), js
        return 404, b'{"error":"not_found"}', js

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            lines = raw.decode("latin-1").split("\r\n")
            method, path, _ = lines[0].split(" ", 2)
            headers: dict[str, str] = {}
            for line in lines[1:]:
                key, sep, value = line.partition(":")
                if sep:
                    headers[key.strip().lower()] = value.strip()
            if len(headers) > 64 or any(len(k) > 64 or len(v) > 2048 for k, v in headers.items()):
                await self._respond(writer, 400, b'{"error":"bad_request"}', "application/json")
                return
            try:
                length = int(headers.get("content-length") or 0)
            except ValueError:
                length = -1
            if length < 0 or length > MAX_BODY:
                await self._respond(writer, 413, b'{"error":"too_large"}', "application/json")
                return
            body = await asyncio.wait_for(reader.readexactly(length), 5) if length else b""
            status, payload, ctype = await self._route(method, path.split("?", 1)[0], headers, body)
        except Exception:
            status, payload, ctype = 400, b'{"error":"bad_request"}', "application/json"
        await self._respond(writer, status, payload, ctype)
