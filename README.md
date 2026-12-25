# jarvis-core

Lightweight, portable, local-first Windows assistant designed to move cleanly between Windows laptops (ASUS TUF FX503VD and ASUS Vivobook S14) with minimal RAM footprint.

## Setup (Windows)

Run the one-step setup helper (creates `.venv`, installs `requirements.txt`, copies `.env.example` → `.env`, and creates `outputs\voice\`):
```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
```
Add your API keys (`GEMINI_API_KEY` and/or `GROQ_API_KEY`) to `.env`.

## Launching

- **Silent one-click startup (no console window):** double-click `start_jarvis.bat` (or run `scripts\start_jarvis.ps1`). Stop cleanly with `scripts\stop_jarvis.ps1`.
- **Dev mode (visible backend & overlay consoles):** run `restart_jarvis.bat`.
- **Run automatically at Windows login (optional):**
  - Enable: `powershell -ExecutionPolicy Bypass -File scripts\install_startup.ps1`
  - Disable: `powershell -ExecutionPolicy Bypass -File scripts\remove_startup.ps1`

## Moving Between Laptops

1. Clone this repository on the target laptop and run `scripts\setup.ps1`.
2. Copy your `.env` file and `data\jarvis.db` (if present) from the previous laptop into the project root.
3. Update any machine-specific `FOLDER_*` overrides in `.env` if paths differ between laptops.

## Version History

- **v1 (Verified):** Core FastAPI backend (`127.0.0.1:8010`), SQLite WAL memory/session/tool-run storage, Gemini primary + Groq fallback LLM adapter with tool calling, and 5 allowlisted Windows tools (`get_system_stats`, `save_memory`, `search_memory`, `open_app`, `open_folder`).
- **v2 (Verified):** Zero-RAM cloud voice endpoints (`POST /voice/speak` via `edge-tts` with Markdown stripping, `POST /voice/transcribe` with `STT_PROVIDER=auto` Groq primary + Gemini fallback) and floating PyQt6 edge-of-screen overlay with sentence-streaming TTS and `Ctrl+Space` hotkey.
- **v3 (Verified):** Unified single-window translucent pill + dialogue morph (iOS-style `OutBack`/`InOutCubic` animation), muted pitch-black/burgundy theme, subtle ambient RMS/playback halos, thinking levitation sheen, coordinated inner-content glide, vector `MicButton`, and randomized greetings.
- **v4 (Verified):** Auto-boot & portability suite (`restart_jarvis.bat`, `start_jarvis.bat`, `scripts/start_jarvis.ps1`, `scripts/stop_jarvis.ps1`, `scripts/install_startup.ps1`, `scripts/remove_startup.ps1`, and `scripts/setup.ps1`).
