# Freefall Windows & Core Roadmap Handoff (2026-12-16)

Saved checkpoint capturing work completed so far, community PR boundaries on `walidboulanouar/freefall`, and the prioritized plan for Multi-Provider Voice/Models, MCP Fixes, Persistent Memory, Notetaking, and UI/UX improvements.

---

## 1. Completed & Verified in Current Checkpoint
- **Full Codebase Audit:** [docs/audits/2026-12-15-codebase-audit.md](../audits/2026-12-15-codebase-audit.md)
- **Windows Test & CI Health:** Fixed path/encoding/newline/mock issues across `clients/windows/src/winlist.rs` and 9 test files so Windows `pytest` runs cleanly; `scripts/ci/gate.py` (`pins`, `leaks`, `workflows`) passes.
- **High-Priority Safety & Server Fixes (`tests/test_audit_fixes.py`):** Fixed command batch/safety gate/loop/server dispatch & session issues (`config.py`, `safety/gate.py`, `brain/loop.py`, `live/agent.py`, `server/__init__.py`, `server/dispatch.py`, `server/session.py`).
- **Windows Desktop App (`freefall app`, `src/freefall/winapp/`):**
  - Tray icon (`tray.py`), DPAPI-encrypted key store (`secrets.py`), click-through draw overlay & Answer Card (`overlay.py`), async WS session client + `freefall serve` manager (`session_client.py`), WinMM 64-bit-safe mic capture & TTS (`audio_win.py`), modern dark Win11 DPI-aware desktop UI + Settings + Confirmations (`ui.py`), and tests (`tests/test_winapp.py`).

---

## 2. Upstream Status & Community PRs (Do Not Duplicate)
- Upstream `main` on `github.com/walidboulanouar/freefall` is at `98e1c32` (ancestor of local `2f7aa07`; no newer commits to merge).
- Active community PRs already in flight (skip duplicating these):
  - `#354` (Gemini STT fallback), `#254` & `#301` (Groq STT fallback & Orpheus TTS), `#186` (Ollama / `whisper.cpp` support), `#365` (report provider errors without dropping WS), `#182` (long-task turn compaction), `#247` (per-app notes), `#259` (Set-of-Mark frame tagging), `#270` (`"undo that"` instant command), `#265` (macOS wake word), `#427`/`#413`/`#381`/`#409`/`#410` (Windows Rust capture/UIA fixes).
- Untouched / Open Areas We Are Building Next:
  - **Custom & Multi-Vendor Voice STT (`Gnani`, `Groq`, `Gemini`, custom endpoints) + Setup UX**
  - **Windows GUI (`winapp`), First-Run Onboarding (`#423`), Plain-English Modes & Settings Persistence**
  - **MCP Server Hardening & MCP Client Tools via `SafetyGate` (`#158`)**
  - **Cross-Platform Persistent User Memory, Context Management & Notetaking Assistant / Personal AI Agent**

---

## 3. Next Build Plan (Ordered Phases)

### Phase 1 — Multi-Provider AI & Voice STT (`Groq`, `Gnani`, `Gemini`, `Ollama`, Custom APIs)
1. **First-class Groq (`src/freefall/config.py`, `providers/__init__.py`, `providers/openai_compatible.py`, `cli.py`):**
   - Add `"groq": ["GROQ_API_KEY"]` to `DEFAULT_KEY_ENVS` and `"groq": "https://api.groq.com/openai/v1"` to `DEFAULT_BASE_URLS`.
   - Register `"groq": "openai_compatible"` in `providers/__init__.py:VENDORS` and add missing-key guard (`ProviderError` if key missing) + `cli.py` (`KEY_ENV_FOR`, `DEFAULT_PING_MODELS`, `doctor`).
2. **Gnani Speech-to-Text (`src/freefall/audio/stt.py`, `config.py`):**
   - Add `"gnani": ["GNANI_API_KEY"]` (`DEFAULT_KEY_ENVS`) and `"gnani": "https://api.vachana.ai/stt/v3"` (`DEFAULT_BASE_URLS`).
   - Implement `GnaniTranscription` in `audio/stt.py` (`gnani:<model>`, default `prisma-v3.0`, header `X-API-Key-ID`, form `model` + `language_code` defaulting to `indic-auto` or configured `stt_language`, multipart WAV `audio_file`) via existing `httpx` (no extra dependencies).
3. **Custom / Flexible STT & Bare-Spec Fixes (`src/freefall/audio/stt.py`, `cli.py`):**
   - Default empty model specs cleanly (`openai` -> `gpt-4o-mini-transcribe`, `groq` -> `whisper-large-v3-turbo`, `gnani` -> `prisma-v3.0`).
   - Support custom OpenAI-compatible STT / custom endpoint URLs (`openai-compatible:<model>` with configurable base URL & key in UI/TOML) + auto-pick a working STT & planner when the user supplies a single non-OpenAI key (e.g., `GEMINI_API_KEY` or `GROQ_API_KEY` or `GNANI_API_KEY` + Ollama).
4. **Local Models & Credential Setup UX (`winapp/ui.py`, `winapp/secrets.py`):**
   - Probe running local servers (`Ollama` at `11434/v1` via `/api/tags` / `/v1/models`, `whisper-local` at `8178/v1`) and surface live green/amber status badges + model picker dropdowns in `winapp` Settings & Onboarding.
   - Add `GROQ_API_KEY` and `GNANI_API_KEY` (and custom endpoint URL/key) to `winapp` Settings; remove broken hints (`deepgram`, bare `local`, decider `off`); persist non-secret app config (`provider`, `stt`, `stt_language`, `decider`, `live_provider`, `speak_replies`, `confirmations`, `mode`, `hotkey`) to `~/.freefall/winapp.json`.

### Phase 2 — Plain-English Modes, Windows Safety Fix & UI/UX Polish
1. **Fix critical Windows `Background` safety mismatch (`winapp/session_client.py`, `winapp/ui.py`):**
   - Stop routing `background` to global `SendInput` (`WindowsBackend`) while claiming *"cursor stays put"*; either disable `Background` on Windows until UIA background input is wired or treat `Preview` (`dry-run`) and `Show Me` (`guide`) as the safe defaults.
2. **Clear Plain-English Mode Labels (wire names preserved for protocol compatibility):**
   - `dry-run` -> **Preview** (*"Plans steps safely without touching mouse or keyboard"*)
   - `guide` -> **Show Me** (*"Draws highlights, arrows, and Answer Cards on screen"*)
   - `background` -> **Hands-Free** (*"Acts inside apps without stealing your mouse — macOS / UIA only"*)
   - `drive` -> **Take Control** (*"Moves mouse and types with safety confirmations; Esc×2 stops"*)
   - Clarify **Live** as continuous Voice + Screen mode with clear key requirements.
3. **Error Visibility & Parity (`server/__init__.py`, `server/session.py`, `winapp/ui.py`, `winapp/overlay.py`):**
   - Emit structured `missing_key` / `auth` errors instead of swallowing `ProviderError` as `bad_event: Invalid event or busy session`, so **Fix in Settings** always opens cleanly.
   - Add first-run guided setup + privacy disclosure pill, single-Esc drawing clear, multi-monitor overlay bounds, focus + progress bar on `ConfirmationPill`, rendered Markdown + **Insert** + **Save as Note** on `AnswerCardWindow`, and configurable Open-Box / PTT hotkeys.

### Phase 3 — MCP Server Hardening & MCP Client (`#158`)
1. **Fix Freefall MCP Server & Control Channel bugs (`mcp/__init__.py`, `server/__init__.py`, `server/session.py`, `decide/openai_decisions.py`, `app/scripts/brain_ctl.py`):**
   - Close `structured:fake` decider bypass and restrict arbitrary `provider` switching in `freefall_run_task`.
   - Fix `freefall_act` needlessly instantiating the planner `Provider` (`NoModel()` instead); restore `Session.mode` after `freefall_run_task`; add `\n`/`\r`/`\t` escaping in `freefall_point`; fix `task_id` vs `id` doc mismatch.
   - Add `asyncio.wait_for` timeouts, EOF/`JSONDecodeError` guards, `await writer.wait_closed()`, `asyncio.Lock` in `Bridge.call()`, 256 KiB POSIX stream limit, `ProviderError` instead of `KeyError` in `OpenAIDecisions`, and Windows loopback TCP support in `brain_ctl.py`.
2. **Implement MCP Client Bridge (`#158`):**
   - Load configured external MCP servers (`stdio` / `streamable-http`), expose their tools to the planner/Live session, and route external tool invocations through `SafetyGate` confirmations (`send`/`delete`/`pay`/write actions).

### Phase 4 — Cross-Platform Persistent User Memory, Context & Notetaking Assistant
1. **Cross-Platform `MemoryStore` (`src/freefall/memory.py` + `winapp` + CLI + `LiveAgent`):**
   - Store structured user profile, app preferences/aliases, custom rules, and compact rolling summaries in `~/.freefall/memory.json` with secret/PII redaction (`redact.py`).
   - Wire `memory.set` from Windows `winapp` and inject bounded relevant memory + rolling multi-turn summary into Planner (`brain/loop.py`), `Guide`, and `LiveAgent` (`live/agent.py`), while bounding `tasks_summary`, `LiveAgent.trace`, and realtime conversation items.
2. **Notetaking Assistant & Personal AI Agent:**
   - Dedicated **Note / Record** session flow (removes 120s push-to-talk cap for notetaking), combines voice/Live transcripts with active window/screen context, writes structured Markdown notes (summary, timestamps, action items) to `~/.freefall/notes/`, adds quick-action chips (*Summarize screen*, *Capture note*, *Draft reply*), and surfaces inspectable/editable Memory & Notes panes in `winapp`.
