import io
import json
import math
import os
import queue
import random
import re
import sys
import tempfile
import threading
import time
import traceback
import uuid
import wave
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

API_BASE_URL = os.getenv("JARVIS_API_URL", f"http://127.0.0.1:{os.getenv('PORT', '8010')}").rstrip("/")
_TIMING_LOG_PATH = Path(__file__).resolve().parent.parent / "outputs" / "backend.out.log"
_ERR_LOG_PATH = Path(__file__).resolve().parent.parent / "outputs" / "backend.err.log"
_VOICE_SETTINGS_PATH = Path(__file__).resolve().parent.parent / "config" / "voice_settings.json"


def _log_error(context: str, detail: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    try:
        _ERR_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with _ERR_LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(f"[{ts}] [overlay:{context}] {detail}\n")
    except Exception:
        pass


def _log_timing(stage: str, ms: float, extra: str = "") -> None:
    ts = datetime.now(timezone.utc).strftime("%H:%M:%S.%f")[:-3]
    suffix = f" {extra}" if extra else ""
    line = f"[timing] {ts} stage={stage} ms={ms:.1f}{suffix}\n"
    try:
        _TIMING_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with _TIMING_LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(line)
    except Exception:
        pass

try:
    import numpy as np
except Exception:
    np = None

try:
    import sounddevice as sd
except Exception:
    sd = None

try:
    from pynput import keyboard as pynput_keyboard
except Exception:
    pynput_keyboard = None

try:
    from PyQt6 import QtCore, QtGui, QtMultimedia, QtWidgets

    HAS_PYQT6 = True
except Exception:
    HAS_PYQT6 = False


if HAS_PYQT6:

    IDLE_GREETINGS = [
        "Yea?",
        "Wassup?",
        "Hello!",
        "Right here!",
        "What's up?",
        "Listening whenever.",
        "Hey — what do you need?",
    ]

    VOICE_OPTIONS: list[tuple[str, str]] = [
        ("Andrew (Default)", "en-US-AndrewNeural"),
        ("Christopher (Fast)", "en-US-ChristopherNeural"),
        ("Brian", "en-US-BrianNeural"),
        ("Ava", "en-US-AvaMultilingualNeural"),
        ("Prabhat (IN)", "en-IN-PrabhatNeural"),
        ("Neerja (IN)", "en-IN-NeerjaNeural"),
    ]
    DEFAULT_TTS_VOICE = "en-US-AndrewNeural"

    # Dynamic silence-based auto-stop settings (easily tweakable)
    SILENCE_RMS_THRESHOLD = 0.018
    SILENCE_TIMEOUT_SEC = 1.5
    NO_SPEECH_TIMEOUT_SEC = 7.0
    NOISE_CALIBRATION_SEC = 0.2


    def _split_sentences(text: str) -> list[str]:
        parts = re.split(r"(?<=[.!?])\s+", text.strip())
        return [p.strip() for p in parts if p.strip()]


    def _clamp(value: float, lo: float = 0.0, hi: float = 1.0) -> float:
        return max(lo, min(hi, value))


    def _lerp(a: float, b: float, t: float) -> float:
        return a + (b - a) * t


    def _blend_color(c1: QtGui.QColor, c2: QtGui.QColor, t: float) -> QtGui.QColor:
        t = _clamp(t)
        return QtGui.QColor(
            int(_lerp(c1.red(), c2.red(), t)),
            int(_lerp(c1.green(), c2.green(), t)),
            int(_lerp(c1.blue(), c2.blue(), t)),
            int(_lerp(c1.alpha(), c2.alpha(), t)),
        )


    class WorkerSignals(QtCore.QObject):
        hotkey_triggered = QtCore.pyqtSignal()
        transcribe_done = QtCore.pyqtSignal(str, str)  # text, error
        chat_partial = QtCore.pyqtSignal(int, str)  # gen, text
        chat_done = QtCore.pyqtSignal(str, str)  # reply, error
        tts_ready = QtCore.pyqtSignal(int, int, bytes, str)  # gen, idx, mp3_bytes, error


    class MicButton(QtWidgets.QPushButton):
        def __init__(self) -> None:
            super().__init__()
            self.setFixedSize(34, 34)
            self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            self._recording = False
            self._hovered = False
            self._pulse_phase = 0.0
            self._pulse_timer = QtCore.QTimer(self)
            self._pulse_timer.setInterval(50)
            self._pulse_timer.timeout.connect(self._on_pulse)

        def set_recording(self, recording: bool) -> None:
            self._recording = recording
            if recording:
                if not self._pulse_timer.isActive():
                    self._pulse_timer.start()
            else:
                self._pulse_timer.stop()
                self._pulse_phase = 0.0
            self.update()

        def _on_pulse(self) -> None:
            self._pulse_phase = (self._pulse_phase + 0.18) % 6.283185
            self.update()

        def enterEvent(self, event: QtGui.QEnterEvent) -> None:
            self._hovered = True
            self.update()
            super().enterEvent(event)

        def leaveEvent(self, event: QtCore.QEvent) -> None:
            self._hovered = False
            self.update()
            super().leaveEvent(event)

        def paintEvent(self, _: QtGui.QPaintEvent) -> None:
            painter = QtGui.QPainter(self)
            painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)

            rect = QtCore.QRectF(1.5, 1.5, self.width() - 3.0, self.height() - 3.0)
            if self._recording:
                bg = QtGui.QColor("#1E070B")
                border = QtGui.QColor("#B82538")
                glyph = QtGui.QColor("#D6D6D6")
            elif self._hovered:
                bg = QtGui.QColor("#080808")
                border = QtGui.QColor("#B82538")
                glyph = QtGui.QColor("#B82538")
            else:
                bg = QtGui.QColor("#000000")
                border = QtGui.QColor("#7A1422")
                glyph = QtGui.QColor("#B82538")

            painter.setBrush(bg)
            painter.setPen(QtGui.QPen(border, 1.25))
            painter.drawRoundedRect(rect, 8.0, 8.0)

            cx = self.width() / 2.0
            painter.setPen(QtGui.QPen(glyph, 1.6, QtCore.Qt.PenStyle.SolidLine, QtCore.Qt.PenCapStyle.RoundCap))
            painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)

            # Mic capsule, cradle arc, stem & base
            painter.drawRoundedRect(QtCore.QRectF(cx - 3.0, 8.0, 6.0, 10.0), 3.0, 3.0)
            painter.drawArc(QtCore.QRectF(cx - 6.0, 11.0, 12.0, 10.0), 180 * 16, 180 * 16)
            painter.drawLine(QtCore.QPointF(cx, 21.0), QtCore.QPointF(cx, 25.0))
            painter.drawLine(QtCore.QPointF(cx - 3.5, 25.0), QtCore.QPointF(cx + 3.5, 25.0))

            if self._recording:
                alpha = int(100 + 115 * abs(math.sin(self._pulse_phase)))
                dot_color = QtGui.QColor("#B82538")
                dot_color.setAlpha(alpha)
                painter.setPen(QtCore.Qt.PenStyle.NoPen)
                painter.setBrush(dot_color)
                painter.drawEllipse(QtCore.QPointF(self.width() - 6.5, 6.5), 2.3, 2.3)


    class EdgeJarvisOverlay(QtWidgets.QWidget):
        """Single unified translucent window holding both the floating J pill and the
        integrated dialogue box that morphs fluidly out of the pill (iOS style)."""

        _PILL_DIAM = 48.0
        _HALO_PAD = 20.0
        _PILL_BOX = int(_PILL_DIAM + _HALO_PAD * 2.0)  # 88 px
        _GAP = 8
        _PANEL_W = 344
        _PANEL_MIN_H = 136
        _PANEL_MAX_LINES = 20
        _CARD_RADIUS = 18.0

        def __init__(self) -> None:
            super().__init__(
                None,
                QtCore.Qt.WindowType.FramelessWindowHint
                | QtCore.Qt.WindowType.WindowStaysOnTopHint
                | QtCore.Qt.WindowType.Tool,
            )
            self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setAutoFillBackground(False)
            self.setMouseTracking(True)

            # State & preferences
            self.state = "idle"
            self.muted = False
            self.auto_listen_on_open = False
            self.current_voice = os.getenv("TTS_VOICE", DEFAULT_TTS_VOICE).strip() or DEFAULT_TTS_VOICE
            self.session_id = f"overlay-{uuid.uuid4().hex[:8]}"
            self._last_greeting = ""

            # Unified geometry & animation state
            self._expand_progress = 0.0
            self._hover_progress = 0.0
            self._is_open = False
            self._expand_side = "left"  # "left" or "right" relative to pill
            self._panel_h = self._PANEL_MIN_H
            self._phase = 0.0
            self._pill_hovering = False

            # Live ambient halo level (0.0 .. 1.0)
            self._raw_audio_level = 0.0
            self._display_audio_level = 0.0
            self._level_lock = threading.Lock()
            self._morph_pixmap: QtGui.QPixmap | None = None

            # Drag tracking (unified for pill + panel; absolute global delta)
            self._drag_mode: str | None = None  # "pill" | "panel" | None
            self._drag_start_global: QtCore.QPoint | None = None
            self._drag_start_pos: QtCore.QPoint = QtCore.QPoint()
            self._drag_pill_center_global: QtCore.QPoint | None = None
            self._dragging = False

            # Audio / backend state
            self._http_client = httpx.Client(timeout=60.0)
            self._tts_gen = 0
            self._tts_total = 0
            self._tts_stream_done = True
            self._tts_next_play_idx = 0
            self._tts_playing = False
            self._tts_prefetched: dict[int, bytes] = {}
            self._tts_queue: "queue.Queue[tuple[int, int, str]]" = queue.Queue()
            self._turn_t0 = 0.0
            self._play_start_logged = False
            self._pending_reply_text = ""
            self._reply_revealed = True
            self._active_media_buffer: QtCore.QBuffer | None = None
            self._audio_lock = threading.Lock()
            self._audio_frames: list[bytes] = []
            self._audio_stream: Any = None
            self._vad_lock = threading.Lock()
            self._listen_started_at = 0.0
            self._speech_detected = False
            self._last_speech_at: float | None = None
            self._noise_samples: list[float] = []
            self._effective_threshold = SILENCE_RMS_THRESHOLD
            self._auto_stop_triggered = False

            # Signals
            self.signals = WorkerSignals()
            self.signals.hotkey_triggered.connect(self.toggle_listening)
            self.signals.transcribe_done.connect(self._on_transcribe_done)
            self.signals.chat_partial.connect(self._on_chat_partial)
            self.signals.chat_done.connect(self._on_chat_done)
            self.signals.tts_ready.connect(self._on_tts_ready)

            # Persistent background TTS consumer for low-latency first-sentence synthesis
            threading.Thread(target=self._tts_queue_worker, daemon=True).start()

            # Build integrated panel content widget (child of this single window)
            self._build_panel_content()

            # Animations
            self._expand_anim = QtCore.QPropertyAnimation(self, b"expandProgress", self)
            self._expand_anim.finished.connect(self._on_expand_finished)

            self._height_anim = QtCore.QPropertyAnimation(self, b"panelHeight", self)
            self._height_anim.setDuration(260)
            self._height_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

            self._hover_anim = QtCore.QPropertyAnimation(self, b"hoverProgress", self)
            self._hover_anim.setDuration(200)
            self._hover_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

            self._anim_timer = QtCore.QTimer(self)
            self._anim_timer.setInterval(16)  # ~60 fps while active only; stopped when idle
            self._anim_timer.timeout.connect(self._tick_animation)

            # Audio player (tracks active Windows default output device for hot-swap)
            self.player = QtMultimedia.QMediaPlayer(self)
            self.audio_output: QtMultimedia.QAudioOutput = QtMultimedia.QAudioOutput(
                QtMultimedia.QMediaDevices.defaultAudioOutput(), self
            )
            self.audio_output.setVolume(1.0)
            self._current_audio_device_id = bytes(self.audio_output.device().id())
            self.player.setAudioOutput(self.audio_output)
            self.player.mediaStatusChanged.connect(self._on_media_status)
            self.player.playbackStateChanged.connect(self._on_playback_state_changed)

            # Global hotkey
            self._hotkey_listener: Any = None
            self._start_hotkey_listener()

            # Start collapsed at bottom-right edge
            self.resize(self._PILL_BOX, self._PILL_BOX)
            self._dock_to_edge()
            self._apply_panel_theme(active=False)

        # ---- Panel Content ----

        def _build_panel_content(self) -> None:
            self.panel_content = QtWidgets.QWidget(self)
            self.panel_content.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.panel_content.setAutoFillBackground(False)
            self.panel_content.hide()

            layout = QtWidgets.QVBoxLayout(self.panel_content)
            layout.setContentsMargins(14, 12, 14, 14)
            layout.setSpacing(8)

            header = QtWidgets.QHBoxLayout()
            self.title_label = QtWidgets.QLabel("NOX")
            self.title_label.setStyleSheet(
                "font-weight: 600; font-size: 11px; letter-spacing: 1.5px; "
                "color: #B82538; background: transparent; border: none;"
            )
            self.status_label = QtWidgets.QLabel("Idle")
            self.status_label.setObjectName("statusLabel")
            self.status_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
            header.addWidget(self.title_label)
            header.addWidget(self.status_label)
            layout.addLayout(header)

            self.reply_label = QtWidgets.QTextEdit()
            self.reply_label.setObjectName("replyLabel")
            self.reply_label.setReadOnly(True)
            self.reply_label.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
            self.reply_label.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            self.reply_label.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.reply_label.setPlainText(self._pick_greeting())
            self.reply_label.setMinimumHeight(46)
            self.reply_label.setSizePolicy(
                QtWidgets.QSizePolicy.Policy.Expanding,
                QtWidgets.QSizePolicy.Policy.Expanding,
            )
            self.reply_label.viewport().setAutoFillBackground(False)
            self.reply_label.setStyleSheet("QTextEdit { background: transparent; }")
            layout.addWidget(self.reply_label, 1)

            input_row = QtWidgets.QHBoxLayout()
            input_row.setSpacing(6)

            self.input_box = QtWidgets.QLineEdit()
            self.input_box.setPlaceholderText("Ask Nox...")
            self.input_box.returnPressed.connect(self._on_submit)

            self.mic_btn = MicButton()
            self.mic_btn.clicked.connect(self.toggle_listening)

            self.send_btn = QtWidgets.QPushButton("Send")
            self.send_btn.setFixedWidth(56)
            self.send_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            self.send_btn.clicked.connect(self._on_submit)

            input_row.addWidget(self.input_box)
            input_row.addWidget(self.mic_btn)
            input_row.addWidget(self.send_btn)
            layout.addLayout(input_row)

        def _pick_greeting(self) -> str:
            choices = [g for g in IDLE_GREETINGS if g != self._last_greeting] or IDLE_GREETINGS
            chosen = random.choice(choices)
            self._last_greeting = chosen
            return chosen

        def _apply_panel_theme(self, active: bool) -> None:
            status_color = "#B82538" if active else "#8A8A8A"
            self.panel_content.setStyleSheet(
                f"""
                QWidget {{
                    background: transparent;
                    color: #D6D6D6;
                    font-family: "Segoe UI", sans-serif;
                }}
                QLabel#statusLabel {{
                    color: {status_color};
                    font-size: 11px;
                    background: transparent;
                    border: none;
                }}
                QTextEdit#replyLabel {{
                    color: #D6D6D6;
                    font-size: 12px;
                    background-color: #080808;
                    border: 1px solid #3D0C12;
                    border-radius: 10px;
                    padding: 6px 8px;
                    selection-background-color: #7A1422;
                    selection-color: #E5E5E5;
                }}
                QTextEdit#replyLabel QScrollBar:vertical {{
                    background: transparent;
                    width: 4px;
                    margin: 4px 1px 4px 0px;
                }}
                QTextEdit#replyLabel QScrollBar::handle:vertical {{
                    background: #7A1422;
                    border-radius: 2px;
                    min-height: 18px;
                }}
                QTextEdit#replyLabel QScrollBar::handle:vertical:hover {{
                    background: #B82538;
                }}
                QTextEdit#replyLabel QScrollBar::add-line:vertical,
                QTextEdit#replyLabel QScrollBar::sub-line:vertical,
                QTextEdit#replyLabel QScrollBar::add-page:vertical,
                QTextEdit#replyLabel QScrollBar::sub-page:vertical {{
                    background: transparent;
                    height: 0px;
                }}
                QLineEdit {{
                    background-color: #080808;
                    border: 1px solid #7A1422;
                    border-radius: 8px;
                    padding: 7px 10px;
                    color: #D6D6D6;
                    font-size: 12px;
                }}
                QLineEdit:focus {{
                    border: 1px solid #B82538;
                }}
                QPushButton {{
                    background-color: #080808;
                    border: 1px solid #7A1422;
                    border-radius: 8px;
                    padding: 7px 11px;
                    color: #D6D6D6;
                    font-size: 12px;
                }}
                QPushButton:hover {{
                    border: 1px solid #B82538;
                    color: #B82538;
                }}
                """
            )
            self.update()

        def _on_submit(self) -> None:
            text = self.input_box.text().strip()
            if text:
                self.input_box.clear()
                self._send_chat(text)

        def _get_panel_height(self) -> float:
            return float(self._panel_h)

        def _set_panel_height(self, value: float) -> None:
            new_h = int(round(value))
            if new_h == self._panel_h:
                return
            self._panel_h = new_h
            if self._is_expanded_window():
                pill_center_global = self._pill_center_global()
                new_win_h = max(self._PILL_BOX, self._panel_h + 24)
                new_win_w = self._PANEL_W + self._GAP + self._PILL_BOX
                self.resize(new_win_w, new_win_h)
                self._move_to_keep_pill_at(pill_center_global)
                self._layout_panel_content()
            self.update()

        panelHeight = QtCore.pyqtProperty(float, fget=_get_panel_height, fset=_set_panel_height)

        def _calculate_panel_height(self, text: str) -> int:
            """Compute target card height based on wrapped line count (up to ~20 lines)."""
            doc = self.reply_label.document().clone()
            # Inner text width = panel width - layout margins (28) - textedit padding/border (22)
            doc.setTextWidth(max(120, self._PANEL_W - 50))
            doc.setPlainText(text)
            doc_h = doc.size().height()

            line_h = max(16, self.reply_label.fontMetrics().lineSpacing())
            max_reply_h = line_h * self._PANEL_MAX_LINES + 18
            desired_reply_h = max(46.0, min(doc_h + 14.0, float(max_reply_h)))
            # Chrome overhead: top/bottom margins + header + spacing + input row (~90 px)
            target_h = int(math.ceil(desired_reply_h + 90.0))

            screen = QtWidgets.QApplication.screenAt(self._pill_center_global()) or QtWidgets.QApplication.primaryScreen()
            if screen:
                max_screen_h = max(self._PANEL_MIN_H, screen.availableGeometry().height() - 60)
                target_h = min(target_h, max_screen_h)
            return max(self._PANEL_MIN_H, target_h)

        def _animate_to_height(self, target_h: int) -> None:
            if not self._is_expanded_window() or not self._is_open or self._morph_pixmap is not None:
                self._panel_h = target_h
                return
            if target_h == self._panel_h and self._height_anim.state() != QtCore.QAbstractAnimation.State.Running:
                self._layout_panel_content()
                return
            self._height_anim.stop()
            self._height_anim.setStartValue(float(self._panel_h))
            self._height_anim.setEndValue(float(target_h))
            self._height_anim.start()

        def _set_reply(self, text: str, reset_scroll: bool = True, animate_height: bool = True) -> None:
            sb = self.reply_label.verticalScrollBar()
            prev_scroll = sb.value()
            self.reply_label.setPlainText(text)
            if reset_scroll:
                sb.setValue(0)
            else:
                sb.setValue(min(prev_scroll, sb.maximum()))

            target_h = self._calculate_panel_height(text)
            if animate_height:
                self._animate_to_height(target_h)
            else:
                self._set_panel_height(float(target_h))

        def _reveal_pending_reply(self) -> None:
            if not self._pending_reply_text:
                return
            reset = not self._reply_revealed
            self._reply_revealed = True
            self._set_reply(self._pending_reply_text, reset_scroll=reset, animate_height=True)

        def _desired_panel_height(self) -> int:
            self.panel_content.setFixedWidth(self._PANEL_W)
            return self._calculate_panel_height(self.reply_label.toPlainText())

        def _sync_panel_height(self) -> None:
            target_h = self._desired_panel_height()
            self._animate_to_height(target_h)

        # ---- Geometry Helpers (Pill Anchor & Unified Window) ----

        def _is_expanded_window(self) -> bool:
            return self.width() > self._PILL_BOX

        def _pill_center_local(self) -> QtCore.QPointF:
            if not self._is_expanded_window():
                cx = self.width() / 2.0
            elif self._expand_side == "left":
                cx = self.width() - self._PILL_BOX / 2.0
            else:
                cx = self._PILL_BOX / 2.0
            cy = self.height() - self._PILL_BOX / 2.0
            return QtCore.QPointF(cx, cy)

        def _pill_center_global(self) -> QtCore.QPoint:
            c = self._pill_center_local()
            return QtCore.QPoint(int(round(self.x() + c.x())), int(round(self.y() + c.y())))

        def _move_to_keep_pill_at(self, global_center: QtCore.QPoint) -> None:
            local = self._pill_center_local()
            target_x = int(round(global_center.x() - local.x()))
            target_y = int(round(global_center.y() - local.y()))
            screen = QtWidgets.QApplication.screenAt(global_center) or QtWidgets.QApplication.primaryScreen()
            if screen:
                geo = screen.availableGeometry()
                target_x = max(geo.left(), min(target_x, geo.right() - self.width() + 1))
                target_y = max(geo.top(), min(target_y, geo.bottom() - self.height() + 1))
            self.move(target_x, target_y)

        def _dock_to_edge(self) -> None:
            screen = QtWidgets.QApplication.primaryScreen()
            if not screen:
                return
            geo = screen.availableGeometry()
            x = geo.right() - self.width() - 4
            y = geo.bottom() - self.height() - 36
            self.move(x, y)

        def _target_card_rect(self) -> QtCore.QRectF:
            pill_c = self._pill_center_local()
            bottom = pill_c.y() + self._PILL_DIAM / 2.0
            top = bottom - self._panel_h
            if self._expand_side == "left":
                right = pill_c.x() - self._PILL_DIAM / 2.0 - self._GAP
                left = right - self._PANEL_W
            else:
                left = pill_c.x() + self._PILL_DIAM / 2.0 + self._GAP
                right = left + self._PANEL_W
            return QtCore.QRectF(left, top, right - left, bottom - top)

        def _current_card_rect(self, t: float) -> QtCore.QRectF:
            """Interpolate card geometry straight out of the pill center (iOS morph)."""
            pill_c = self._pill_center_local()
            start = QtCore.QRectF(
                pill_c.x() - self._PILL_DIAM * 0.42,
                pill_c.y() - self._PILL_DIAM * 0.42,
                self._PILL_DIAM * 0.84,
                self._PILL_DIAM * 0.84,
            )
            end = self._target_card_rect()
            # Allow tiny OutBack overshoot while guarding non-negative size
            w = max(8.0, _lerp(start.width(), end.width(), t))
            h = max(8.0, _lerp(start.height(), end.height(), t))
            x = _lerp(start.left(), end.left(), t)
            y = _lerp(start.top(), end.top(), t)
            # Keep anchored smoothly toward the pill side during overshoot
            if self._expand_side == "left":
                right = _lerp(start.right(), end.right(), t)
                x = right - w
            bottom = _lerp(start.bottom(), end.bottom(), t)
            y = bottom - h
            return QtCore.QRectF(x, y, w, h)

        def _layout_panel_content(self) -> None:
            if not self._is_expanded_window():
                self.panel_content.hide()
                return
            rect = self._target_card_rect()
            self.panel_content.setGeometry(
                int(round(rect.x())),
                int(round(rect.y())),
                int(round(rect.width())),
                int(round(rect.height())),
            )

        def _capture_panel_pixmap(self) -> QtGui.QPixmap:
            rect = self._target_card_rect()
            w = max(1, int(round(rect.width())))
            h = max(1, int(round(rect.height())))
            self.panel_content.setGeometry(
                int(round(rect.x())),
                int(round(rect.y())),
                w,
                h,
            )
            self.panel_content.ensurePolished()
            self.panel_content.layout().activate()

            dpr = self.devicePixelRatioF() or 1.0
            pix = QtGui.QPixmap(int(round(w * dpr)), int(round(h * dpr)))
            pix.setDevicePixelRatio(dpr)
            pix.fill(QtCore.Qt.GlobalColor.transparent)
            self.panel_content.render(
                pix,
                QtCore.QPoint(0, 0),
                QtGui.QRegion(0, 0, w, h),
                QtWidgets.QWidget.RenderFlag.DrawChildren,
            )
            return pix

        def pill_rect(self) -> QtCore.QRectF:
            c = self._pill_center_local()
            r = self._PILL_DIAM / 2.0
            return QtCore.QRectF(c.x() - r, c.y() - r, self._PILL_DIAM, self._PILL_DIAM)

        def _hit_test_pill(self, pos: QtCore.QPointF) -> bool:
            c = self.pill_rect().center()
            dx = pos.x() - c.x()
            dy = pos.y() - c.y()
            hit_r = self._PILL_DIAM * 0.5 + 8.0
            return (dx * dx + dy * dy) <= (hit_r * hit_r)

        def _hit_test_card(self, pos: QtCore.QPointF) -> bool:
            if not self._is_expanded_window() or self._expand_progress < 0.2:
                return False
            return self._target_card_rect().contains(pos)

        # ---- Properties & Fluid iOS Animations ----

        def _get_expand_progress(self) -> float:
            return self._expand_progress

        def _set_expand_progress(self, value: float) -> None:
            self._expand_progress = _clamp(float(value))
            if self._expand_progress >= 0.999 and self._is_open and self._is_expanded_window():
                self._layout_panel_content()
                if not self.panel_content.isVisible():
                    self.panel_content.show()
            else:
                if self.panel_content.isVisible():
                    self.panel_content.hide()
            self.update()

        expandProgress = QtCore.pyqtProperty(float, fget=_get_expand_progress, fset=_set_expand_progress)

        def _get_hover_progress(self) -> float:
            return self._hover_progress

        def _set_hover_progress(self, value: float) -> None:
            self._hover_progress = _clamp(float(value))
            self.update()

        hoverProgress = QtCore.pyqtProperty(float, fget=_get_hover_progress, fset=_set_hover_progress)

        def _open_panel(self) -> None:
            if self._is_open:
                return
            self._is_open = True

            if self.state == "idle":
                self._pending_reply_text = ""
                self._reply_revealed = True
                self._set_reply(self._pick_greeting(), reset_scroll=True, animate_height=False)

            pill_center_global = self._pill_center_global()
            if not self._is_expanded_window():
                screen = QtWidgets.QApplication.screenAt(pill_center_global) or QtWidgets.QApplication.primaryScreen()
                if screen:
                    geo = screen.availableGeometry()
                    space_left = pill_center_global.x() - geo.left()
                    needed = self._PANEL_W + self._GAP + self._PILL_BOX // 2 + 12
                    self._expand_side = "left" if space_left >= needed else "right"
                else:
                    self._expand_side = "left"

                self._panel_h = self._desired_panel_height()
                exp_w = self._PANEL_W + self._GAP + self._PILL_BOX
                exp_h = max(self._PILL_BOX, self._panel_h + 24)
                self.resize(exp_w, exp_h)
                self._move_to_keep_pill_at(pill_center_global)

            self.panel_content.hide()
            self._morph_pixmap = self._capture_panel_pixmap()

            self._expand_anim.stop()
            self._expand_anim.setDuration(300)
            self._expand_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
            self._expand_anim.setStartValue(self._expand_progress)
            self._expand_anim.setEndValue(1.0)
            self._expand_anim.start()

            self.raise_()
            self.activateWindow()

        def _close_panel(self) -> None:
            if not self._is_open:
                return
            self._is_open = False
            self.input_box.clearFocus()

            self._morph_pixmap = self._capture_panel_pixmap()
            self.panel_content.hide()

            self._expand_anim.stop()
            self._expand_anim.setDuration(240)
            self._expand_anim.setEasingCurve(QtCore.QEasingCurve.Type.InOutCubic)
            self._expand_anim.setStartValue(self._expand_progress)
            self._expand_anim.setEndValue(0.0)
            self._expand_anim.start()

        def _on_expand_finished(self) -> None:
            self._morph_pixmap = None
            if not self._is_open and self._expand_progress <= 0.01:
                self._expand_progress = 0.0
                self.panel_content.hide()
                if self._is_expanded_window():
                    pill_center_global = self._pill_center_global()
                    self.resize(self._PILL_BOX, self._PILL_BOX)
                    self._move_to_keep_pill_at(pill_center_global)
                self.update()
            elif self._is_open:
                self._expand_progress = 1.0
                self._layout_panel_content()
                self.panel_content.show()
                self.input_box.setFocus()
                self.update()

        def _toggle_panel(self) -> None:
            if self._is_open:
                self._close_panel()
            else:
                self._open_panel()
                if self.auto_listen_on_open and self.state in ("idle", "speaking"):
                    self.toggle_listening()

        # ---- State & Audio-Reactive Tick ----

        def _set_state(self, new_state: str) -> None:
            self.state = new_state
            self.status_label.setText(new_state.capitalize())
            self.mic_btn.set_recording(new_state == "listening")
            self._apply_panel_theme(active=(new_state != "idle"))
            if new_state == "idle":
                self._anim_timer.stop()
                with self._level_lock:
                    self._raw_audio_level = 0.0
                self._display_audio_level = 0.0
            else:
                if not self._anim_timer.isActive():
                    self._anim_timer.start()
            self.update()

        def _tick_animation(self) -> None:
            self._phase = (self._phase + 0.065) % 6.283185
            if self.state == "listening":
                with self._level_lock:
                    target = self._raw_audio_level
                # Smooth breathing envelope driven by microphone RMS
                rate = 0.28 if target > self._display_audio_level else 0.10
                self._display_audio_level += (target - self._display_audio_level) * rate

                if not self._auto_stop_triggered:
                    now = time.monotonic()
                    with self._vad_lock:
                        elapsed = now - self._listen_started_at
                        speech_started = self._speech_detected
                        last_speech = self._last_speech_at
                    if speech_started and last_speech is not None and (now - last_speech) >= SILENCE_TIMEOUT_SEC:
                        self._auto_stop_triggered = True
                        self._turn_t0 = now
                        _log_timing("silence_detected", 0.0, "trigger=auto")
                        self._stop_listening_and_transcribe()
                        return
                    if not speech_started and elapsed >= NO_SPEECH_TIMEOUT_SEC:
                        self._auto_stop_triggered = True
                        self._cancel_listening_idle("No speech detected.")
                        return
            elif self.state == "speaking":
                # Calm, natural speech cadence synced to active TTS playback
                env = (
                    0.30
                    + 0.28 * abs(math.sin(self._phase * 1.8))
                    + 0.18 * abs(math.sin(self._phase * 3.1 + 0.8))
                )
                self._display_audio_level += (env - self._display_audio_level) * 0.16
            else:
                self._display_audio_level *= 0.88
            self.update()

        # ---- Painting (Unified Card + Pill + Subtle Ambient Halos) ----

        def _paint_radial_halo(
            self,
            painter: QtGui.QPainter,
            center: QtCore.QPointF,
            base_r: float,
            color_hex: str,
            radius_extra: float,
            inner_alpha: int,
            mid_alpha: int,
        ) -> None:
            halo_r = base_r + radius_extra
            halo_grad = QtGui.QRadialGradient(center, halo_r)
            c_inner = QtGui.QColor(color_hex)
            c_inner.setAlpha(max(0, min(255, inner_alpha)))
            c_mid = QtGui.QColor(color_hex)
            c_mid.setAlpha(max(0, min(255, mid_alpha)))
            c_outer = QtGui.QColor(color_hex)
            c_outer.setAlpha(0)
            halo_grad.setColorAt(0.54, c_inner)
            halo_grad.setColorAt(0.76, c_mid)
            halo_grad.setColorAt(1.0, c_outer)

            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QBrush(halo_grad))
            painter.drawEllipse(center, halo_r, halo_r)

        def paintEvent(self, _: QtGui.QPaintEvent) -> None:
            painter = QtGui.QPainter(self)
            painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)

            # 1) Single-unit morphing dialogue box card (frame + snapshot clipped together)
            if self._is_expanded_window() and self._expand_progress > 0.01:
                t = self._expand_progress
                card_rect = self._current_card_rect(t)
                radius = max(8.0, _lerp(self._PILL_DIAM * 0.42, self._CARD_RADIUS, _clamp(t)))
                alpha = int(255 * _clamp(t * 1.45))

                clip_path = QtGui.QPainterPath()
                clip_path.addRoundedRect(card_rect, radius, radius)

                # Very subtle ambient halo behind the card while active
                if self.state != "idle":
                    glow_pen = QtGui.QColor("#7A1422")
                    glow_pen.setAlpha(int(36 * _clamp(t)))
                    painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
                    painter.setPen(QtGui.QPen(glow_pen, 3.5))
                    painter.drawRoundedRect(card_rect.adjusted(-1.0, -1.0, 1.0, 1.0), radius + 1.0, radius + 1.0)

                bg = QtGui.QColor("#000000")
                bg.setAlpha(alpha)
                painter.fillPath(clip_path, bg)

                # Draw snapshot of child boxes & text sliding cleanly inside the curved clip
                if self._morph_pixmap is not None and not self.panel_content.isVisible():
                    end_rect = self._target_card_rect()
                    painter.save()
                    painter.setClipPath(clip_path)
                    painter.setOpacity(_clamp(t * 1.25))
                    if self._expand_side == "left":
                        px = card_rect.x()
                    else:
                        px = card_rect.right() - end_rect.width()
                    py = card_rect.bottom() - end_rect.height()
                    painter.drawPixmap(QtCore.QPointF(px, py), self._morph_pixmap)
                    painter.restore()

                border = QtGui.QColor("#B82538" if self.state != "idle" else "#7A1422")
                border.setAlpha(alpha)
                painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
                painter.setPen(QtGui.QPen(border, 1.25))
                painter.drawPath(clip_path)

            # 2) Pill center (calm, slow ~1.5 px levitation while thinking)
            base_pill = self.pill_rect()
            pill_c = base_pill.center()
            float_dy = -1.5 * math.sin(self._phase * 0.9) if self.state == "thinking" else 0.0
            center = QtCore.QPointF(pill_c.x(), pill_c.y() + float_dy)

            hover_scale = 1.6 * self._hover_progress
            r = self._PILL_DIAM / 2.0 + hover_scale
            pill_rect = QtCore.QRectF(center.x() - r, center.y() - r, r * 2.0, r * 2.0)

            # 3) Subtle ambient pill halos per state (no spikes, no harsh segments)
            if self.state == "idle" and self._hover_progress > 0.01:
                self._paint_radial_halo(
                    painter,
                    center,
                    r,
                    "#9E1B2B",
                    radius_extra=10.0 * self._hover_progress,
                    inner_alpha=int(55 * self._hover_progress),
                    mid_alpha=int(20 * self._hover_progress),
                )
            elif self.state == "listening":
                breath = 0.5 + 0.5 * math.sin(self._phase * 1.1)
                level = _clamp(0.18 * breath + 0.82 * self._display_audio_level)
                self._paint_radial_halo(
                    painter,
                    center,
                    r,
                    "#9E1B2B",
                    radius_extra=9.0 + 9.0 * level,
                    inner_alpha=int(48 + 75 * level),
                    mid_alpha=int(18 + 38 * level),
                )
            elif self.state == "thinking":
                breath = 0.5 + 0.5 * math.sin(self._phase * 0.9)
                self._paint_radial_halo(
                    painter,
                    center,
                    r,
                    "#8F1D2C",
                    radius_extra=10.0 + 3.5 * breath,
                    inner_alpha=int(36 + 34 * breath),
                    mid_alpha=int(14 + 18 * breath),
                )
            elif self.state == "speaking":
                # Smooth dual-layer ambient aura (soft crimson wash + gentle inner pulse)
                outer_pulse = 0.5 + 0.5 * math.sin(self._phase * 1.25)
                level = self._display_audio_level
                self._paint_radial_halo(
                    painter,
                    center,
                    r,
                    "#9E1B2B",
                    radius_extra=12.0 + 7.5 * level,
                    inner_alpha=int(42 + 48 * outer_pulse),
                    mid_alpha=int(16 + 26 * level),
                )
                self._paint_radial_halo(
                    painter,
                    center,
                    r,
                    "#B82538",
                    radius_extra=6.0 + 4.0 * level,
                    inner_alpha=int(35 + 65 * level),
                    mid_alpha=int(12 + 24 * level),
                )

            # 4) Pitch-black pill core
            core_border = _blend_color(
                QtGui.QColor("#3D0C12"),
                QtGui.QColor("#7A1422"),
                self._hover_progress,
            )
            painter.setBrush(QtGui.QColor("#000000"))
            painter.setPen(QtGui.QPen(core_border, 1.2))
            painter.drawEllipse(pill_rect)

            # 5) Subtle refined edge ring per state
            ring_rect = pill_rect.adjusted(2.0, 2.0, -2.0, -2.0)
            if self.state == "idle":
                ring_color = _blend_color(
                    QtGui.QColor("#3D0C12"),
                    QtGui.QColor("#B82538"),
                    self._hover_progress,
                )
                painter.setPen(QtGui.QPen(ring_color, 1.5 + 0.3 * self._hover_progress))
                painter.drawEllipse(ring_rect)
            elif self.state == "listening":
                c = QtGui.QColor("#B82538")
                c.setAlpha(int(125 + 95 * self._display_audio_level))
                painter.setPen(QtGui.QPen(c, 1.9 + 0.6 * self._display_audio_level))
                painter.drawEllipse(ring_rect)
            elif self.state == "thinking":
                # Soft feathered crimson-to-burnt-orange full-circle sheen (no harsh arc cutoff)
                angle_deg = (self._phase / 6.283185) * 360.0
                grad = QtGui.QConicalGradient(center, angle_deg)
                grad.setColorAt(0.0, QtGui.QColor(143, 29, 44, 185))   # #8F1D2C
                grad.setColorAt(0.30, QtGui.QColor(184, 74, 30, 170))  # #B84A1E
                grad.setColorAt(0.55, QtGui.QColor(143, 29, 44, 65))   # soft feathered fade
                grad.setColorAt(0.80, QtGui.QColor(143, 29, 44, 95))
                grad.setColorAt(1.0, QtGui.QColor(143, 29, 44, 185))
                painter.setPen(QtGui.QPen(QtGui.QBrush(grad), 2.1))
                painter.drawEllipse(ring_rect)
            elif self.state == "speaking":
                level = self._display_audio_level
                outer_c = QtGui.QColor("#B82538")
                outer_c.setAlpha(int(115 + 95 * level))
                painter.setPen(QtGui.QPen(outer_c, 1.9 + 0.4 * level))
                painter.drawEllipse(ring_rect)

                inner_c = QtGui.QColor("#9E1B2B")
                inner_c.setAlpha(int(65 + 75 * level))
                painter.setPen(QtGui.QPen(inner_c, 1.2))
                painter.drawEllipse(ring_rect.adjusted(2.8, 2.8, -2.8, -2.8))

            # 6) Center "N" glyph
            painter.setPen(_blend_color(QtGui.QColor("#D6D6D6"), QtGui.QColor("#E5E5E5"), 0.5 * self._hover_progress))
            font = QtGui.QFont("Segoe UI", 14, QtGui.QFont.Weight.DemiBold)
            painter.setFont(font)
            painter.drawText(pill_rect, QtCore.Qt.AlignmentFlag.AlignCenter, "N")

        # ---- Unified Mouse Dragging & Hover ----

        def _set_pill_hover(self, hovering: bool) -> None:
            if hovering == self._pill_hovering:
                return
            self._pill_hovering = hovering
            self._hover_anim.stop()
            self._hover_anim.setStartValue(self._hover_progress)
            self._hover_anim.setEndValue(1.0 if hovering else 0.0)
            self._hover_anim.start()

        def leaveEvent(self, event: QtCore.QEvent) -> None:
            self._set_pill_hover(False)
            super().leaveEvent(event)

        def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
            pos = event.position()
            if event.button() == QtCore.Qt.MouseButton.RightButton:
                if self._hit_test_pill(pos) or self._hit_test_card(pos):
                    self._show_context_menu(event.globalPosition().toPoint())
                    event.accept()
                return

            if event.button() == QtCore.Qt.MouseButton.LeftButton:
                global_pos = event.globalPosition().toPoint()
                if self._hit_test_pill(pos):
                    self._drag_mode = "pill"
                elif self._hit_test_card(pos):
                    self._drag_mode = "panel"
                else:
                    self._drag_mode = None
                    return
                self._drag_start_global = global_pos
                self._drag_start_pos = self.pos()
                self._drag_pill_center_global = self._pill_center_global()
                self._dragging = False
                event.accept()

        def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
            self._set_pill_hover(self._hit_test_pill(event.position()))

            if (
                (event.buttons() & QtCore.Qt.MouseButton.LeftButton)
                and self._drag_mode is not None
                and self._drag_start_global is not None
            ):
                global_pos = event.globalPosition().toPoint()
                delta = global_pos - self._drag_start_global
                if not self._dragging and delta.manhattanLength() >= 5:
                    self._dragging = True
                if self._dragging:
                    new_pos = self._drag_start_pos + delta
                    win_w = self.width()
                    win_h = self.height()
                    screen = QtWidgets.QApplication.screenAt(global_pos) or QtWidgets.QApplication.primaryScreen()
                    if screen:
                        geo = screen.availableGeometry()
                        tx = max(geo.left(), min(new_pos.x(), geo.right() - win_w + 1))
                        ty = max(geo.top(), min(new_pos.y(), geo.bottom() - win_h + 1))
                        self.move(tx, ty)
                    else:
                        self.move(new_pos)
                event.accept()

        def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
            if event.button() == QtCore.Qt.MouseButton.LeftButton and self._drag_mode is not None:
                mode = self._drag_mode
                was_dragging = self._dragging
                self._drag_mode = None
                self._drag_start_global = None
                self._drag_pill_center_global = None
                self._dragging = False
                if mode == "pill" and not was_dragging:
                    self._toggle_panel()
                event.accept()

        # ---- Context Menu ----

        def _show_context_menu(self, pos: QtCore.QPoint) -> None:
            menu = QtWidgets.QMenu(self)
            menu.setStyleSheet(
                """
                QMenu {
                    background-color: #000000;
                    border: 1px solid #7A1422;
                    color: #D6D6D6;
                    padding: 4px;
                }
                QMenu::item:selected {
                    background-color: #160508;
                    color: #B82538;
                }
                """
            )
            mute_action = menu.addAction("Mute TTS")
            mute_action.setCheckable(True)
            mute_action.setChecked(self.muted)
            mute_action.triggered.connect(self._toggle_mute)

            auto_listen_action = menu.addAction("Auto-listen on open")
            auto_listen_action.setCheckable(True)
            auto_listen_action.setChecked(self.auto_listen_on_open)
            auto_listen_action.triggered.connect(self._toggle_auto_listen)

            voice_menu = menu.addMenu("Voice")
            voice_menu.setStyleSheet(menu.styleSheet())
            active_voice = self._read_saved_voice()
            voice_group = QtGui.QActionGroup(voice_menu)
            voice_group.setExclusive(True)
            for label, voice_id in VOICE_OPTIONS:
                action = voice_menu.addAction(label)
                action.setCheckable(True)
                action.setChecked(active_voice == voice_id)
                action.triggered.connect(lambda _checked, vid=voice_id: self._set_voice(vid))
                voice_group.addAction(action)

            docs_action = menu.addAction("Open Swagger/UI")
            docs_action.triggered.connect(lambda: webbrowser.open(f"{API_BASE_URL}/docs"))

            clear_action = menu.addAction("Clear Session")
            clear_action.triggered.connect(self._clear_session)

            menu.addSeparator()
            quit_action = menu.addAction("Quit")
            quit_action.triggered.connect(self._quit_app)

            menu.exec(pos)

        def _toggle_mute(self, checked: bool) -> None:
            self.muted = checked
            if self.muted and self.state == "speaking":
                self._tts_gen += 1
                self._tts_playing = False
                self._tts_prefetched.clear()
                self.player.stop()
                self._set_state("idle")

        def _toggle_auto_listen(self, checked: bool) -> None:
            self.auto_listen_on_open = checked

        def _read_saved_voice(self) -> str:
            if _VOICE_SETTINGS_PATH.is_file():
                try:
                    data = json.loads(_VOICE_SETTINGS_PATH.read_text(encoding="utf-8-sig"))
                    val = str(data.get("voice", "")).strip()
                    if val:
                        self.current_voice = val
                        return val
                except Exception:
                    pass
            return self.current_voice

        def _set_voice(self, voice_id: str) -> None:
            self.current_voice = voice_id
            data = {"voice": voice_id, "rate": "+0%", "pitch": "+0Hz", "volume": "+0%"}
            if _VOICE_SETTINGS_PATH.is_file():
                try:
                    existing = json.loads(_VOICE_SETTINGS_PATH.read_text(encoding="utf-8-sig"))
                    if isinstance(existing, dict):
                        data.update(existing)
                except Exception:
                    pass
            data["voice"] = voice_id
            try:
                _VOICE_SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
                _VOICE_SETTINGS_PATH.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            except Exception:
                pass

        def _clear_session(self) -> None:
            self.session_id = f"overlay-{uuid.uuid4().hex[:8]}"
            self._set_reply("Session cleared.")

        # ---- Global Hotkey ----

        def _start_hotkey_listener(self) -> None:
            if pynput_keyboard is None:
                return
            try:
                self._hotkey_listener = pynput_keyboard.GlobalHotKeys(
                    {"<ctrl>+<space>": self.signals.hotkey_triggered.emit}
                )
                self._hotkey_listener.daemon = True
                self._hotkey_listener.start()
            except Exception:
                self._hotkey_listener = None

        # ---- Voice Capture (STT) ----

        def toggle_listening(self) -> None:
            if not self._is_open:
                self._open_panel()

            if self.state == "listening":
                self._stop_listening_and_transcribe()
            elif self.state in ("idle", "speaking"):
                if self.state == "speaking":
                    self._tts_gen += 1
                    self._tts_playing = False
                    self._tts_prefetched.clear()
                    self.player.stop()
                self._start_listening()

        def _start_listening(self) -> None:
            if sd is None:
                self._set_reply("Mic capture unavailable (sounddevice missing). Type your prompt below.")
                self.input_box.setFocus()
                return

            with self._audio_lock:
                self._audio_frames = []

            start_ts = time.monotonic()
            with self._vad_lock:
                self._listen_started_at = start_ts
                self._speech_detected = False
                self._last_speech_at = None
                self._noise_samples = []
                self._effective_threshold = SILENCE_RMS_THRESHOLD
                self._auto_stop_triggered = False

            def audio_callback(indata: Any, _frames: int, _time: Any, _status: Any) -> None:
                with self._audio_lock:
                    self._audio_frames.append(indata.tobytes())
                if np is not None:
                    samples = indata.astype(np.float32)
                    rms = float(np.sqrt(np.mean(samples * samples))) / 32768.0
                    level = _clamp(rms * 8.5)
                    with self._level_lock:
                        self._raw_audio_level = level

                    now = time.monotonic()
                    with self._vad_lock:
                        elapsed = now - self._listen_started_at
                        if elapsed < NOISE_CALIBRATION_SEC:
                            self._noise_samples.append(rms)
                            ambient = sum(self._noise_samples) / len(self._noise_samples)
                            self._effective_threshold = min(0.08, max(SILENCE_RMS_THRESHOLD, ambient * 2.5))
                        elif rms >= self._effective_threshold:
                            self._speech_detected = True
                            self._last_speech_at = now

            try:
                self._audio_stream = sd.InputStream(
                    samplerate=16000,
                    channels=1,
                    dtype="int16",
                    callback=audio_callback,
                )
                self._audio_stream.start()
                self._set_state("listening")
                self._set_reply("Listening...")
            except Exception as exc:
                self._audio_stream = None
                self._set_state("idle")
                self._set_reply(f"Mic unavailable ({exc}). Type your prompt below.")
                self.input_box.setFocus()

        def _cancel_listening_idle(self, message: str) -> None:
            stream = self._audio_stream
            self._audio_stream = None
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass
            with self._level_lock:
                self._raw_audio_level = 0.0
            with self._audio_lock:
                self._audio_frames = []
            self._set_state("idle")
            self._set_reply(message)

        def _stop_listening_and_transcribe(self) -> None:
            stream = self._audio_stream
            self._audio_stream = None
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass

            with self._level_lock:
                self._raw_audio_level = 0.0

            with self._audio_lock:
                raw_pcm = b"".join(self._audio_frames)
                self._audio_frames = []

            if not raw_pcm:
                self._set_state("idle")
                self._set_reply("No audio captured.")
                return

            self._set_state("thinking")
            self._set_reply("Transcribing...")

            buf = io.BytesIO()
            with wave.open(buf, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(raw_pcm)
            wav_bytes = buf.getvalue()

            threading.Thread(
                target=self._transcribe_worker,
                args=(wav_bytes,),
                daemon=True,
            ).start()

        def _transcribe_worker(self, wav_bytes: bytes) -> None:
            try:
                resp = self._http_client.post(
                    f"{API_BASE_URL}/voice/transcribe",
                    files={"file": ("mic.wav", wav_bytes, "audio/wav")},
                    timeout=30.0,
                )
                if resp.status_code == 200:
                    text = (resp.json().get("text") or "").strip()
                    self.signals.transcribe_done.emit(text, "")
                else:
                    detail = resp.json().get("detail", resp.text)
                    self.signals.transcribe_done.emit("", str(detail))
            except Exception as exc:
                self.signals.transcribe_done.emit("", f"Backend unreachable: {exc}")

        def _on_transcribe_done(self, text: str, error: str) -> None:
            if error:
                self._set_state("idle")
                self._set_reply(error)
                self.input_box.setFocus()
                return
            if not text:
                self._set_state("idle")
                self._set_reply("Did not catch any speech.")
                return
            self._send_chat(text)

        # ---- Chat & Sentence-Streaming TTS ----

        def _send_chat(self, message: str) -> None:
            if not self._is_open:
                self._open_panel()
            if not self._turn_t0:
                self._turn_t0 = time.monotonic()
            self._play_start_logged = False
            self._pending_reply_text = ""
            self._reply_revealed = False
            self._set_state("thinking")
            self._set_reply("Thinking...", reset_scroll=True, animate_height=True)

            self._tts_gen += 1
            gen = self._tts_gen
            self._tts_total = 0
            self._tts_stream_done = False
            self._tts_next_play_idx = 0
            self._tts_playing = False
            self._tts_prefetched.clear()

            if not self.muted:
                threading.Thread(target=self._wake_audio_device, daemon=True).start()

            threading.Thread(
                target=self._chat_stream_worker,
                args=(gen, message),
                daemon=True,
            ).start()

        def _on_chat_partial(self, gen: int, text: str) -> None:
            if gen != self._tts_gen:
                return
            self._pending_reply_text = text
            # Hold text until voice is ready to start (when unmuted)
            if self.muted or self._reply_revealed:
                self._set_reply(text, reset_scroll=False, animate_height=True)

        def _chat_stream_worker(self, gen: int, message: str) -> None:
            """Stream tokens from POST /chat/stream and dispatch sentence 0 to TTS
            the moment its punctuation completes (no waiting for full reply)."""
            full_text = ""
            pending_buf = ""
            sent_idx = 0
            sent_end_re = re.compile(r"[.!?](?:\s|$)")
            clause_re = re.compile(r"[,;:]\s")

            def enqueue_chunk(chunk_text: str) -> None:
                nonlocal sent_idx
                clean = chunk_text.strip()
                if not clean or self.muted or gen != self._tts_gen:
                    return
                idx = sent_idx
                sent_idx += 1
                self._tts_total = sent_idx
                self._tts_queue.put((gen, idx, clean))

            try:
                with self._http_client.stream(
                    "POST",
                    f"{API_BASE_URL}/chat/stream",
                    json={"session_id": self.session_id, "message": message},
                    timeout=60.0,
                ) as resp:
                    if resp.status_code == 404:
                        raise FileNotFoundError("/chat/stream not available")
                    if resp.status_code >= 400:
                        detail = resp.read().decode("utf-8", errors="replace")
                        self.signals.chat_done.emit("", detail)
                        return

                    for line in resp.iter_lines():
                        if gen != self._tts_gen:
                            return
                        if not line:
                            continue
                        event = json.loads(line)
                        etype = event.get("type")
                        if etype == "token":
                            tok = event.get("text") or ""
                            full_text += tok
                            pending_buf += tok
                            self.signals.chat_partial.emit(gen, full_text)

                            # Flush completed sentences immediately to TTS
                            while True:
                                m = sent_end_re.search(pending_buf)
                                if m:
                                    cut = m.end()
                                    enqueue_chunk(pending_buf[:cut])
                                    pending_buf = pending_buf[cut:]
                                    continue
                                # Also flush first clause early if >= 42 chars for instant speech start
                                if sent_idx == 0 and len(pending_buf) >= 42:
                                    mc = clause_re.search(pending_buf)
                                    if mc and mc.end() >= 24:
                                        cut = mc.end()
                                        enqueue_chunk(pending_buf[:cut])
                                        pending_buf = pending_buf[cut:]
                                        continue
                                break
                        elif etype == "done":
                            final_reply = (event.get("reply") or full_text).strip() or "Done."
                            if not full_text:
                                pending_buf = final_reply
                            if pending_buf.strip():
                                enqueue_chunk(pending_buf)
                                pending_buf = ""
                            self._tts_total = sent_idx
                            self._tts_stream_done = True
                            self.signals.chat_done.emit(final_reply, "")
                            return
                        elif etype == "error":
                            self.signals.chat_done.emit("", str(event.get("detail", "LLM error")))
                            return
            except FileNotFoundError:
                pass
            except Exception as exc:
                self.signals.chat_done.emit("", f"Chat request failed: {exc}")
                return

            # Fallback to non-streaming /chat if /chat/stream isn't present
            try:
                resp = self._http_client.post(
                    f"{API_BASE_URL}/chat",
                    json={"session_id": self.session_id, "message": message},
                    timeout=60.0,
                )
                if resp.status_code == 200:
                    reply = (resp.json().get("reply") or "").strip()
                    for part in (_split_sentences(reply) or [reply]):
                        enqueue_chunk(part)
                    self._tts_total = sent_idx
                    self._tts_stream_done = True
                    self.signals.chat_done.emit(reply, "")
                else:
                    detail = resp.json().get("detail", resp.text)
                    self.signals.chat_done.emit("", str(detail))
            except Exception as exc:
                self.signals.chat_done.emit("", f"Chat request failed: {exc}")

        def _on_chat_done(self, reply: str, error: str) -> None:
            if error:
                self._tts_stream_done = True
                self._pending_reply_text = error
                self._reply_revealed = True
                self._set_state("idle")
                self._set_reply(error, reset_scroll=True, animate_height=True)
                self._turn_t0 = 0.0
                return

            self._pending_reply_text = reply or "Done."

            if self.muted or not reply:
                self._tts_stream_done = True
                self._reveal_pending_reply()
                self._set_state("idle")
                self._turn_t0 = 0.0
                return

            # If already revealed (voice already started), sync final complete text & height
            if self._reply_revealed:
                self._set_reply(self._pending_reply_text, reset_scroll=False, animate_height=True)

            # If streaming finished with 0 chunks enqueued (rare edge case), reveal & return to idle.
            if self._tts_stream_done and self._tts_total == 0:
                self._reveal_pending_reply()
                self._set_state("idle")
                self._turn_t0 = 0.0

        def _refresh_audio_output_device(self) -> None:
            """Rebind QAudioOutput if the Windows default output device changed
            (e.g., Bluetooth earbuds connected or disconnected mid-session)."""
            try:
                default_dev = QtMultimedia.QMediaDevices.defaultAudioOutput()
                new_id = bytes(default_dev.id())
                if new_id and new_id != self._current_audio_device_id:
                    old_output = self.audio_output
                    self.audio_output = QtMultimedia.QAudioOutput(default_dev, self)
                    self.audio_output.setVolume(1.0)
                    self._current_audio_device_id = new_id
                    self.player.setAudioOutput(self.audio_output)
                    old_output.deleteLater()
            except Exception:
                pass

        def _wake_audio_device(self) -> None:
            """Refresh PortAudio default output device (when not recording) and write
            a short 110 ms silent pad so Bluetooth earbuds/speakers wake cleanly."""
            if sd is None or np is None:
                return
            try:
                if self._audio_stream is None:
                    sd._terminate()
                    sd._initialize()
                pad = np.zeros(int(16000 * 0.11), dtype=np.int16)
                sd.play(pad, samplerate=16000, blocking=True)
            except Exception:
                pass

        def _tts_queue_worker(self) -> None:
            while True:
                gen, idx, sentence = self._tts_queue.get()
                if gen != self._tts_gen:
                    continue
                last_err = ""
                for attempt in range(2):
                    if gen != self._tts_gen:
                        break
                    try:
                        resp = self._http_client.post(
                            f"{API_BASE_URL}/voice/speak",
                            json={"text": sentence},
                            timeout=30.0,
                        )
                        if gen != self._tts_gen:
                            break
                        if resp.status_code == 200 and resp.content:
                            self.signals.tts_ready.emit(gen, idx, bytes(resp.content), "")
                            last_err = ""
                            break
                        last_err = f"HTTP {resp.status_code}: {resp.text}"
                        if resp.status_code >= 500 and attempt == 0:
                            time.sleep(0.15)
                            continue
                        break
                    except (httpx.RemoteProtocolError, httpx.ReadError, httpx.TimeoutException, httpx.ConnectError) as exc:
                        last_err = traceback.format_exc()
                        if attempt == 0:
                            time.sleep(0.15)
                            continue
                        break
                    except Exception:
                        last_err = traceback.format_exc()
                        break

                if last_err and gen == self._tts_gen:
                    _log_error("tts", last_err)
                    self.signals.tts_ready.emit(gen, idx, b"", "Voice temporarily unavailable.")

        def _on_tts_ready(self, gen: int, idx: int, mp3_bytes: bytes, error: str) -> None:
            if gen != self._tts_gen:
                return

            if error or not mp3_bytes:
                self._tts_playing = False
                self._release_media_buffer()
                self._set_state("idle")
                if error:
                    self._reveal_pending_reply()
                    self._set_reply(f"{self.reply_label.toPlainText()}\n[TTS: {error}]", reset_scroll=False, animate_height=True)
                return

            self._tts_prefetched[idx] = mp3_bytes
            if not self._tts_playing:
                self._play_next_sentence()

        def _release_media_buffer(self) -> None:
            buf = self._active_media_buffer
            self._active_media_buffer = None
            if buf is not None:
                try:
                    buf.close()
                except Exception:
                    pass

        def _play_next_sentence(self) -> None:
            if self._tts_stream_done and self._tts_next_play_idx >= self._tts_total:
                self._tts_playing = False
                self._release_media_buffer()
                self._set_state("idle")
                self._turn_t0 = 0.0
                return

            mp3_bytes = self._tts_prefetched.pop(self._tts_next_play_idx, None)
            if not mp3_bytes:
                # Still prefetching the next sentence; stay active until it arrives.
                self._tts_playing = False
                return

            self._tts_next_play_idx += 1
            self._tts_playing = True
            self._release_media_buffer()
            self._refresh_audio_output_device()

            # Reveal context & smoothly expand card right as voice playback starts
            if not self._reply_revealed and self._pending_reply_text:
                self._reveal_pending_reply()

            qbuf = QtCore.QBuffer(self)
            qbuf.setData(QtCore.QByteArray(mp3_bytes))
            qbuf.open(QtCore.QIODevice.OpenModeFlag.ReadOnly)
            self._active_media_buffer = qbuf
            self.player.setSourceDevice(qbuf, QtCore.QUrl("speech.mp3"))
            self.player.play()

        def _on_playback_state_changed(self, state: QtMultimedia.QMediaPlayer.PlaybackState) -> None:
            if state == QtMultimedia.QMediaPlayer.PlaybackState.PlayingState and self._tts_playing:
                if not self._play_start_logged and self._turn_t0:
                    self._play_start_logged = True
                    _log_timing("audio_play_start", (time.monotonic() - self._turn_t0) * 1000.0)
                if self.state != "speaking":
                    self._set_state("speaking")

        def _on_media_status(self, status: QtMultimedia.QMediaPlayer.MediaStatus) -> None:
            if status in (
                QtMultimedia.QMediaPlayer.MediaStatus.EndOfMedia,
                QtMultimedia.QMediaPlayer.MediaStatus.InvalidMedia,
            ):
                if self._tts_playing:
                    self._play_next_sentence()

        def _cleanup_temp_audio(self) -> None:
            self._release_media_buffer()

        def _quit_app(self) -> None:
            self._tts_gen += 1
            if self._hotkey_listener is not None:
                try:
                    self._hotkey_listener.stop()
                except Exception:
                    pass
            try:
                self._http_client.close()
            except Exception:
                pass
            self.player.stop()
            self._cleanup_temp_audio()
            QtWidgets.QApplication.quit()


def _run_tkinter_fallback() -> None:
    import tkinter as tk

    root = tk.Tk()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    root.configure(bg="#000000")

    sw = root.winfo_screenwidth()
    sh = root.winfo_screenheight()
    root.geometry(f"56x56+{sw - 72}+{sh - 108}")

    btn = tk.Button(
        root,
        text="N",
        bg="#000000",
        fg="#B82538",
        activebackground="#080808",
        activeforeground="#D6D6D6",
        font=("Segoe UI", 14, "bold"),
        bd=1,
        relief="solid",
        command=lambda: webbrowser.open(f"{API_BASE_URL}/docs"),
    )
    btn.pack(fill="both", expand=True)
    root.mainloop()


def main() -> None:
    if HAS_PYQT6:
        app = QtWidgets.QApplication(sys.argv)
        app.setQuitOnLastWindowClosed(False)
        overlay = EdgeJarvisOverlay()
        overlay.show()
        sys.exit(app.exec())
    else:
        _run_tkinter_fallback()


if __name__ == "__main__":
    main()
