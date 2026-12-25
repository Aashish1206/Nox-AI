# Nox

A low-latency desktop AI voice assistant for Windows featuring a frameless PyQt6 overlay, streaming LLM routing, in-memory Edge-TTS playback, and a standalone **Voice Studio** for real-time voice tuning. Built for speed, clean interaction design, and zero visual clutter—no persistent console windows, no temp audio files on disk, and `~2.5 s` cold voice-to-first-sound latency.

---

## Highlights

- **Unified Morphing Overlay (`overlay/edge_jarvis.py`)**
  - Frameless pitch-black & crimson floating pill (`N`) that expands smoothly into a dynamic dialogue box (`OutCubic`, `260 ms`).
  - Content-aware height scaling from compact (`136 px`) up to **~20 lines (`428 px`)** with a thin `4 px` custom scrollbar for longer replies.
  - Anchor-locked dragging and resizing with **`(0, 0) px` drift** across collapsed and expanded states.
  - **Voice-synced text reveal:** streamed tokens stay buffered behind `"Thinking..."` until the first audio chunk actually begins playing (or reveal immediately when muted).
- **Low-Latency Voice Pipeline**
  - **Groq-first LLM routing** (`openai/gpt-oss-20b`) with persistent `httpx.Client` connection pooling and automatic **Gemini fallback**.
  - **First-sentence NDJSON streaming** (`POST /chat/stream`) dispatches the opening sentence/clause to TTS while the rest of the response is still generating.
  - **In-memory TTS streaming** (`POST /voice/speak`) using `QBuffer` + a 64-entry RAM cache (`_MEMORY_TTS_CACHE`)—zero disk writes.
  - **Dynamic RMS silence detection** automatically stops listening after a brief pause in speech (`1.0 s`) with a no-speech failsafe (`7.0 s`).
- **Standalone Voice Studio (`voice_studio.bat`)**
  - Standalone PyQt6 control panel to audition and live-tune **voice model, speed (`rate`), pitch, and volume**.
  - Writes directly to `config/voice_settings.json`, applying changes to the next reply with zero restarts.
  - Quick-switch **Voice** submenu right on the `N` pill's right-click menu.
- **Silent Desktop Experience**
  - Launchers (`start_jarvis.bat`, `restart_jarvis.bat`, `voice_studio.bat`) run via `pythonw.exe` with zero persistent CMD windows.

---

## Latency Breakdown

Measured end-to-end across a cold TTS cache miss with unified per-stage logging (`[timing] stage=<name> ms=<elapsed>`):

| Pipeline Stage | Before (Gemini fallback) | After (Groq-first + streaming) |
| :--- | :---: | :---: |
| Speech-to-Text (`stt_done`) | ~930 ms | **930.4 ms** |
| LLM (`llm_first_token` / `llm_done`) | 3170.9 ms | **604.2 ms** / **678.7 ms** |
| TTS (`tts_first_chunk` / `tts_done`) | ~1153 ms | **944.9 ms** / **1153.1 ms** |
| **Projected Voice-to-First-Sound** | **4943.7 ms** | **2481.8 ms** (~2× faster cold) |

*Warm connection pool and RAM-cached phrases respond faster.*

---

## Architecture

```text
[ Mic / RMS Silence Detector ]
              │
              ▼
    POST /voice/transcribe (Groq STT)
              │
              ▼
    POST /chat/stream (NDJSON · Groq-first + Gemini fallback)
              │
              ▼  (first completed sentence / clause)
    POST /voice/speak (edge-tts · in-memory stream + RAM cache)
              │
              ▼
    [ PyQt6 Overlay · QBuffer ] ──► Voice-synced text reveal & smooth expand
```

---

## Project Structure

```text
Nox-AI/
├── backend/
│   ├── main.py              # FastAPI server, /chat/stream, /voice/*
│   ├── llm.py               # Groq-first streaming client + Gemini fallback
│   ├── voice.py             # Edge-TTS in-memory streaming & RAM cache
│   ├── db.py                # Local state management
│   └── tools.py             # Assistant tools
├── overlay/
│   └── edge_jarvis.py       # Frameless PyQt6 pill, morph animations, QBuffer audio
├── scripts/
│   ├── voice_studio.py      # Standalone live voice tuning UI
│   ├── start_jarvis.ps1     # Background launcher
│   ├── stop_jarvis.ps1      # Clean shutdown
│   ├── setup.ps1            # Environment setup
│   └── install_startup.ps1  # Optional Windows startup registration
├── start_jarvis.bat         # Silent start
├── restart_jarvis.bat       # Silent restart
├── voice_studio.bat         # Launch Voice Studio
├── .env.example             # Environment template
├── CHANGELOG.md             # Version history & debugging milestones
└── requirements.txt
```

---

## Quick Start

1. **Clone & install dependencies**
   ```powershell
   git clone https://github.com/Aashish1206/Nox-AI.git
   cd Nox-AI
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   ```

2. **Configure environment**
   Copy `.env.example` to `.env` and add your API keys:
   ```env
   LLM_PROVIDER=groq
   GROQ_API_KEY=your_groq_key
   GROQ_MODEL=openai/gpt-oss-20b
   GEMINI_API_KEY=your_gemini_key
   TTS_VOICE=en-US-AndrewMultilingualNeural
   ```

3. **Run silently**
   - Double-click `start_jarvis.bat` to launch Nox in the background.
   - Double-click `restart_jarvis.bat` to reload after config or code changes.
   - Double-click `voice_studio.bat` to audition and save voice, speed, pitch, and volume settings.

---

## Controls

| Action | Trigger |
| :--- | :--- |
| Open / collapse Nox | Click the `N` pill |
| Drag pill | Click & drag the `N` pill |
| Speak / stop listening | Click mic button (or auto-stop on `1.0 s` silence) |
| Switch voice / mute / auto-listen | Right-click the `N` pill |
| Scroll long replies | Mouse wheel inside dialogue box |

---

## Tech Stack

- **Backend:** Python, FastAPI, `httpx` (persistent connection pooling)
- **LLM & STT:** Groq (`openai/gpt-oss-20b`), Google Gemini (automatic fallback)
- **TTS:** `edge-tts` with in-memory streaming and RAM caching
- **Desktop UI:** PyQt6 (`QPropertyAnimation`, `QBuffer`, `QTextEdit`)

---

## Version History

See [CHANGELOG.md](CHANGELOG.md) for the full breakdown of versions, latency milestones, bugs hit, and fixes.

---

## Author

Built by **Aashish Adhitya** — [GitHub](https://github.com/Aashish1206)
