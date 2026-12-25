# Changelog

All notable iterations, architectural upgrades, and debugging milestones for **Nox** (formerly Jarvis).

---

## `v4` / `v1.0` — Rebrand, Dynamic Overlay, Voice Studio & Latency Cut
**Status:** Current shipped baseline (tagged `v1.0` on `Aashish1206/Nox-AI`)

### What Changed
- Rebranded visible identity from **Jarvis** → **Nox** (`N` pill, `NOX` header, `"Ask Nox..."` placeholder, updated persona prompt).
- Replaced fixed `440×160` popup with **content-aware dynamic height expansion** (`136 px` compact → `428 px` / ~20 lines max) using a smooth `QPropertyAnimation` (`OutCubic`, `260 ms`) and a `4 px` custom crimson scrollbar.
- Added **voice-synced text reveal**: streamed tokens buffer behind `"Thinking..."` until `player.play()` starts outputting the first audio chunk (immediate reveal when muted).
- Built standalone **Voice Studio** (`scripts/voice_studio.py` + `voice_studio.bat`) for live tuning of voice model, speed (`rate`), pitch, and volume saved to `config/voice_settings.json`.
- Removed the `"Idle"` status label from the top-right header for a cleaner resting state.
- Locked pill anchor position during resize and drag (`(0, 0) px` drift).

### Why We Upgraded
- Fixed-size dialogue boxes felt cramped on multi-line responses.
- Instant text reveal broke the conversational feel when voice started ~1–2 seconds later.
- Needed a way to tune Edge-TTS voices without editing code or restarting the app.

### Major Hiccups & How We Solved Them
| Hiccup | Root Cause | Fix |
| :--- | :--- | :--- |
| **`incomplete chunked read` in TTS reply box** | `edge-tts` dropped the connection mid-stream before sending the full audio body | Added a 1-time silent retry + proper `Content-Length` handling in `backend/voice.py` and quiet error logging instead of dumping raw tracebacks into the UI |
| **Pill drifted when dragged to the right edge** | Resize/geometry recalculation didn't anchor the pill's global screen center | Pinned `pill_rect()` center across morph/expand frames (`(0, 0) px` drift verified headlessly) |
| **Slow LLM responses (~3.17 s)** | Hidden UTF-8 BOM in `.env` quietly forced Gemini fallback instead of Groq | Switched `.env` loading to `utf-8-sig` and routed Groq-first (`openai/gpt-oss-20b`), cutting LLM time to **~679 ms** |
| **High cold voice-to-sound latency (~4.9 s)** | Sequential full-response wait + disk I/O for TTS | Added persistent `httpx` connection pooling, NDJSON sentence streaming (`POST /chat/stream`), and in-memory `QBuffer` playback with a 64-entry RAM cache → **~2.5 s cold** |

---

## `v3` — Silent Launchers, Audio Routing & Persona Polish

### What Changed
- Added silent `pythonw.exe` launchers (`start_jarvis.bat`, `restart_jarvis.bat`, `scripts/*.ps1`) with zero persistent CMD windows.
- Added right-click `Voice` submenu on the floating pill (voice switcher, mute TTS, auto-listen toggle).
- Tuned RMS-based dynamic silence detection (`1.0 s` pause stop, `7.0 s` no-speech failsafe).

### Why We Upgraded
- Console windows popping up on launch broke the desktop assistant feel.
- Needed fast one-click restarts while iterating on backend and UI code.

### Major Hiccups & How We Solved Them
- **Bluetooth earbuds static/routing glitch:** PortAudio sink dropped or garbled audio on device switch → shifted playback to PyQt6's `QBuffer` / `QMediaPlayer` pipeline.
- **Abrupt voice cutoff:** Fixed-duration recording cut off longer sentences or waited too long → replaced with dynamic RMS silence detection.

---

## `v2` — Streaming Backend & Frameless Pill UI

### What Changed
- Split architecture into a dedicated FastAPI backend (`backend/`) and a frameless PyQt6 overlay (`overlay/edge_jarvis.py`).
- Implemented `POST /chat/stream` (NDJSON) and `POST /voice/speak` (`edge-tts`) with unified `[timing]` stage logs (`stt_done`, `llm_first_token`, `llm_done`, `tts_first_chunk`, `tts_done`).
- Added pitch-black & crimson minimalist pill UI with smooth morph transitions.

### Why We Upgraded
- Needed decoupled UI/backend processes so voice synthesis and LLM streaming never froze the overlay thread.
- Needed real per-stage millisecond metrics instead of guessing where latency lived.

---

## `v1` — Initial Working Prototype

### What Changed
- Basic local Python voice assistant loop: mic input → STT → LLM → TTS playback.
- Minimal local state (`backend/db.py`) and tool hooks (`backend/tools.py`).

### Why We Upgraded
- Proved the end-to-end voice loop worked, but lacked streaming, low latency, silent execution, and a polished desktop UI.
