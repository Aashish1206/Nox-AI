# Changelog

Development progression of **Nox** (formerly Jarvis), from initial prototype to low-latency desktop release.

---

## `v1` — Initial Prototype

### What Changed
- Built the initial local Python voice loop: microphone input → speech-to-text → LLM → text-to-speech playback.
- Added minimal local state storage (`backend/db.py`) and tool hooks (`backend/tools.py`).

### Why
- Proved the end-to-end voice pipeline worked locally, but lacked streaming, low latency, and a real desktop UI.

---

## `v2` — Streaming Backend & Floating UI

### What Changed
- Split the project into a FastAPI backend (`backend/`) and a frameless PyQt6 overlay (`overlay/edge_jarvis.py`).
- Added `POST /chat/stream` (NDJSON streaming) and `POST /voice/speak` (`edge-tts`).
- Added per-stage `[timing]` logs (`stt_done`, `llm_first_token`, `llm_done`, `tts_first_chunk`, `tts_done`).
- Designed the pitch-black and crimson floating pill UI with smooth open/close morph transitions.

### Why
- Decoupled voice and LLM work from the UI thread so the window never froze, and added real millisecond timing logs to pinpoint bottlenecks instead of guessing.

### Issues & Fixes
- **UI responsiveness:** Running network and audio calls on the UI thread caused stalls → moved synthesis and streaming to background threads communicating via Qt signals.

---

## `v3` — Silent Launchers & Audio Polish

### What Changed
- Added silent `pythonw.exe` launchers (`start_jarvis.bat`, `restart_jarvis.bat`, `scripts/*.ps1`) with zero persistent console windows.
- Added a right-click `Voice` submenu on the floating pill (voice switcher, mute TTS, auto-listen toggle).
- Added dynamic RMS silence detection (`1.0 s` pause stop, `7.0 s` no-speech failsafe).

### Why
- Removed popup console windows that broke the desktop assistant feel and enabled fast one-click restarts while iterating.

### Issues & Fixes
- **Bluetooth earbuds static/routing glitches:** PortAudio dropped or garbled audio when switching output devices → moved playback to PyQt6's `QBuffer` / `QMediaPlayer` pipeline with live default-device checks.
- **Abrupt fixed-timer recording cutoffs:** Fixed timers cut off longer sentences or waited too long → replaced with dynamic RMS silence detection.

---

## `v4` (Current · Tagged `v1.0`) — Nox Rebrand, Voice Studio & Latency Cut

### What Changed
- Rebranded visible identity from **Jarvis** → **Nox** (`N` pill, `NOX` header, `"Ask Nox..."` placeholder, updated persona prompt).
- Replaced the fixed popup with content-aware dynamic height expansion (`136 px` compact → `428 px` / ~20 lines max), smooth `OutCubic` (`260 ms`) animation, and a `4 px` crimson scrollbar.
- Added **voice-synced text reveal**: streamed text waits behind `"Thinking..."` until the first audio chunk begins playing (immediate reveal when muted).
- Built standalone **Voice Studio** (`scripts/voice_studio.py` + `voice_studio.bat`) to audition and live-tune voice, speed, pitch, and volume, saved directly to `config/voice_settings.json` with zero restarts.
- Removed the `"Idle"` header label for a cleaner resting state.
- Locked the pill anchor center across dragging and resizing (`(0, 0) px` drift).

### Why
- Fixed-size boxes felt cramped on multi-line answers, instant text reveal broke pacing with voice playback, and voice tuning needed a visual control panel rather than code or config edits.

### Issues & Fixes
- **`incomplete chunked read` TTS drops:** `edge-tts` occasionally closed the stream early → added a 1-time silent retry, buffered responses with an exact `Content-Length` header in `backend/voice.py`, and logged full tracebacks quietly to `outputs/backend.err.log`.
- **Pill drift when dragged near the right edge:** Geometry recalculation did not preserve the pill's global screen center → anchored `pill_rect()` center across drag and resize frames (`(0, 0) px` drift verified headlessly).
- **Slow LLM replies (~3.17 s):** A hidden UTF-8 BOM in `.env` caused `LLM_PROVIDER` to miss and silently fall back to Gemini → switched `.env` reads to `utf-8-sig` and routed Groq-first (`openai/gpt-oss-20b`), cutting LLM time to **~679 ms**.
- **High cold latency (~4.9 s):** Sequential full-reply waits and disk I/O slowed first sound → added persistent `httpx` connection pooling, first-sentence NDJSON streaming, and in-memory `QBuffer` playback with a 64-entry RAM cache, bringing cold voice-to-first-sound down to **~2.5 s**.
