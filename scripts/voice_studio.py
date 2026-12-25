import asyncio
import json
import sys
import threading
import time
from pathlib import Path

import edge_tts
from PyQt6 import QtCore, QtGui, QtMultimedia, QtWidgets

BASE_DIR = Path(__file__).resolve().parent.parent
SETTINGS_PATH = BASE_DIR / "config" / "voice_settings.json"

DEFAULT_SETTINGS = {
    "voice": "en-US-AndrewNeural",
    "rate": "+0%",
    "pitch": "+0Hz",
    "volume": "+0%",
}

VOICES = [
    ("Andrew (US)", "en-US-AndrewNeural"),
    ("Andrew Multilingual (US)", "en-US-AndrewMultilingualNeural"),
    ("Brian (US)", "en-US-BrianNeural"),
    ("Christopher (US)", "en-US-ChristopherNeural"),
    ("Eric (US)", "en-US-EricNeural"),
    ("Ava Multilingual (US)", "en-US-AvaMultilingualNeural"),
    ("Prabhat (IN)", "en-IN-PrabhatNeural"),
    ("Neerja (IN)", "en-IN-NeerjaNeural"),
    ("Thomas (UK)", "en-GB-ThomasNeural"),
]

DEFAULT_SAMPLE = "Hey Aashish, Nox here. What do we need to get done?"


def _fmt_signed(value: int, suffix: str) -> str:
    return f"+{value}{suffix}" if value >= 0 else f"{value}{suffix}"


def _parse_signed(text: str, suffix: str, fallback: int = 0) -> int:
    try:
        return int(text.strip().replace(suffix, ""))
    except Exception:
        return fallback


def load_settings() -> dict[str, str]:
    settings = dict(DEFAULT_SETTINGS)
    if SETTINGS_PATH.is_file():
        try:
            raw = json.loads(SETTINGS_PATH.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                for key in DEFAULT_SETTINGS:
                    val = str(raw.get(key, "")).strip()
                    if val:
                        settings[key] = val
        except Exception:
            pass
    return settings


def save_settings(settings: dict[str, str]) -> None:
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_PATH.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")


class VoiceSignals(QtCore.QObject):
    preview_ready = QtCore.pyqtSignal(bytes, float, float, str)  # audio, first_ms, total_ms, error


class VoiceStudioWindow(QtWidgets.QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Nox — Voice Studio")
        self.setFixedSize(460, 420)
        self._active_buffer: QtCore.QBuffer | None = None
        self._signals = VoiceSignals()
        self._signals.preview_ready.connect(self._on_preview_ready)

        self.player = QtMultimedia.QMediaPlayer(self)
        self.audio_output = QtMultimedia.QAudioOutput(QtMultimedia.QMediaDevices.defaultAudioOutput(), self)
        self.audio_output.setVolume(1.0)
        self._audio_device_id = bytes(self.audio_output.device().id())
        self.player.setAudioOutput(self.audio_output)

        self._build_ui()
        self._apply_style()
        self._load_into_ui(load_settings())

    def _build_ui(self) -> None:
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        header = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel("NOX — VOICE STUDIO")
        title.setObjectName("titleLabel")
        self.status_label = QtWidgets.QLabel("Ready")
        self.status_label.setObjectName("statusLabel")
        self.status_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(title)
        header.addWidget(self.status_label)
        root.addLayout(header)

        # Voice selector
        voice_label = QtWidgets.QLabel("Voice")
        voice_label.setObjectName("fieldLabel")
        root.addWidget(voice_label)

        self.voice_combo = QtWidgets.QComboBox()
        for label, voice_id in VOICES:
            self.voice_combo.addItem(f"{label} — {voice_id}", voice_id)
        root.addWidget(self.voice_combo)

        # Sliders card
        sliders_card = QtWidgets.QFrame()
        sliders_card.setObjectName("card")
        s_layout = QtWidgets.QVBoxLayout(sliders_card)
        s_layout.setContentsMargins(14, 12, 14, 12)
        s_layout.setSpacing(10)

        self.rate_slider, self.rate_val = self._make_slider_row(s_layout, "Speed", -30, 40, "%")
        self.pitch_slider, self.pitch_val = self._make_slider_row(s_layout, "Pitch", -20, 20, "Hz")
        self.vol_slider, self.vol_val = self._make_slider_row(s_layout, "Volume", -20, 20, "%")
        root.addWidget(sliders_card)

        # Sample text
        sample_label = QtWidgets.QLabel("Sample Line")
        sample_label.setObjectName("fieldLabel")
        root.addWidget(sample_label)

        self.sample_box = QtWidgets.QTextEdit()
        self.sample_box.setPlainText(DEFAULT_SAMPLE)
        self.sample_box.setFixedHeight(68)
        root.addWidget(self.sample_box)

        # Buttons
        btn_row = QtWidgets.QHBoxLayout()
        btn_row.setSpacing(8)

        self.test_btn = QtWidgets.QPushButton("Test Voice")
        self.test_btn.setObjectName("accentBtn")
        self.test_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.test_btn.clicked.connect(self._on_test_voice)

        self.save_btn = QtWidgets.QPushButton("Save & Apply")
        self.save_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.save_btn.clicked.connect(self._on_save)

        self.reset_btn = QtWidgets.QPushButton("Reset")
        self.reset_btn.setFixedWidth(74)
        self.reset_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.reset_btn.clicked.connect(self._on_reset)

        btn_row.addWidget(self.test_btn)
        btn_row.addWidget(self.save_btn)
        btn_row.addWidget(self.reset_btn)
        root.addLayout(btn_row)

    def _make_slider_row(
        self,
        parent_layout: QtWidgets.QVBoxLayout,
        label_text: str,
        min_v: int,
        max_v: int,
        suffix: str,
    ) -> tuple[QtWidgets.QSlider, QtWidgets.QLabel]:
        row = QtWidgets.QHBoxLayout()
        lbl = QtWidgets.QLabel(label_text)
        lbl.setFixedWidth(56)
        lbl.setObjectName("fieldLabel")

        slider = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal)
        slider.setRange(min_v, max_v)
        slider.setValue(0)

        val_lbl = QtWidgets.QLabel(_fmt_signed(0, suffix))
        val_lbl.setFixedWidth(48)
        val_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
        val_lbl.setObjectName("valLabel")

        slider.valueChanged.connect(lambda v, s=suffix, target=val_lbl: target.setText(_fmt_signed(v, s)))
        row.addWidget(lbl)
        row.addWidget(slider)
        row.addWidget(val_lbl)
        parent_layout.addLayout(row)
        return slider, val_lbl

    def _apply_style(self) -> None:
        self.setStyleSheet(
            """
            QWidget {
                background-color: #000000;
                color: #D6D6D6;
                font-family: "Segoe UI", sans-serif;
                font-size: 12px;
            }
            QLabel#titleLabel {
                color: #B82538;
                font-weight: 600;
                font-size: 12px;
                letter-spacing: 1.5px;
            }
            QLabel#statusLabel {
                color: #8A8A8A;
                font-size: 11px;
            }
            QLabel#fieldLabel {
                color: #8A8A8A;
                font-size: 11px;
            }
            QLabel#valLabel {
                color: #D6D6D6;
                font-size: 11px;
            }
            QFrame#card {
                background-color: #080808;
                border: 1px solid #3D0C12;
                border-radius: 10px;
            }
            QComboBox, QTextEdit {
                background-color: #080808;
                border: 1px solid #7A1422;
                border-radius: 8px;
                padding: 7px 10px;
                color: #D6D6D6;
            }
            QComboBox:hover, QTextEdit:focus {
                border: 1px solid #B82538;
            }
            QComboBox QAbstractItemView {
                background-color: #080808;
                border: 1px solid #7A1422;
                color: #D6D6D6;
                selection-background-color: #160508;
                selection-color: #B82538;
            }
            QSlider::groove:horizontal {
                background: #1E070B;
                height: 4px;
                border-radius: 2px;
            }
            QSlider::sub-page:horizontal {
                background: #7A1422;
                border-radius: 2px;
            }
            QSlider::handle:horizontal {
                background: #B82538;
                border: 1px solid #D6D6D6;
                width: 12px;
                height: 12px;
                margin: -4px 0;
                border-radius: 6px;
            }
            QPushButton {
                background-color: #080808;
                border: 1px solid #7A1422;
                border-radius: 8px;
                padding: 8px 12px;
                color: #D6D6D6;
            }
            QPushButton:hover {
                border: 1px solid #B82538;
                color: #B82538;
            }
            QPushButton#accentBtn {
                background-color: #160508;
                border: 1px solid #B82538;
                color: #E5E5E5;
                font-weight: 600;
            }
            QPushButton#accentBtn:hover {
                background-color: #1E070B;
            }
            """
        )

    def _load_into_ui(self, settings: dict[str, str]) -> None:
        idx = self.voice_combo.findData(settings["voice"])
        if idx >= 0:
            self.voice_combo.setCurrentIndex(idx)
        self.rate_slider.setValue(_parse_signed(settings["rate"], "%"))
        self.pitch_slider.setValue(_parse_signed(settings["pitch"], "Hz"))
        self.vol_slider.setValue(_parse_signed(settings["volume"], "%"))

    def _current_settings(self) -> dict[str, str]:
        return {
            "voice": str(self.voice_combo.currentData()),
            "rate": _fmt_signed(self.rate_slider.value(), "%"),
            "pitch": _fmt_signed(self.pitch_slider.value(), "Hz"),
            "volume": _fmt_signed(self.vol_slider.value(), "%"),
        }

    def _refresh_audio_device(self) -> None:
        default_dev = QtMultimedia.QMediaDevices.defaultAudioOutput()
        new_id = bytes(default_dev.id())
        if new_id and new_id != self._audio_device_id:
            old = self.audio_output
            self.audio_output = QtMultimedia.QAudioOutput(default_dev, self)
            self.audio_output.setVolume(1.0)
            self._audio_device_id = new_id
            self.player.setAudioOutput(self.audio_output)
            old.deleteLater()

    def _on_test_voice(self) -> None:
        text = self.sample_box.toPlainText().strip()
        if not text:
            self.status_label.setText("Enter sample text")
            return
        cfg = self._current_settings()
        self.status_label.setText("Synthesizing...")
        self.test_btn.setEnabled(False)

        def worker() -> None:
            async def run() -> tuple[bytes, float, float]:
                t0 = time.perf_counter()
                first_ms = 0.0
                chunks: list[bytes] = []
                comm = edge_tts.Communicate(
                    text,
                    cfg["voice"],
                    rate=cfg["rate"],
                    pitch=cfg["pitch"],
                    volume=cfg["volume"],
                )
                async for msg in comm.stream():
                    if msg.get("type") == "audio":
                        data = msg.get("data") or b""
                        if data:
                            if not chunks:
                                first_ms = (time.perf_counter() - t0) * 1000.0
                            chunks.append(data)
                total_ms = (time.perf_counter() - t0) * 1000.0
                return b"".join(chunks), first_ms, total_ms

            try:
                audio_bytes, first_ms, total_ms = asyncio.run(run())
                self._signals.preview_ready.emit(audio_bytes, first_ms, total_ms, "")
            except Exception as exc:
                self._signals.preview_ready.emit(b"", 0.0, 0.0, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_preview_ready(self, audio_bytes: bytes, first_ms: float, total_ms: float, error: str) -> None:
        self.test_btn.setEnabled(True)
        if error or not audio_bytes:
            self.status_label.setText(f"Error: {error[:40]}" if error else "No audio returned")
            return

        self.status_label.setText(f"1st: {first_ms:.0f} ms | total: {total_ms:.0f} ms")
        self._refresh_audio_device()
        if self._active_buffer is not None:
            try:
                self._active_buffer.close()
            except Exception:
                pass
        buf = QtCore.QBuffer(self)
        buf.setData(QtCore.QByteArray(audio_bytes))
        buf.open(QtCore.QIODevice.OpenModeFlag.ReadOnly)
        self._active_buffer = buf
        self.player.setSourceDevice(buf, QtCore.QUrl("preview.mp3"))
        self.player.play()

    def _on_save(self) -> None:
        cfg = self._current_settings()
        save_settings(cfg)
        self.status_label.setText("Saved & applied live")

    def _on_reset(self) -> None:
        self.rate_slider.setValue(0)
        self.pitch_slider.setValue(0)
        self.vol_slider.setValue(0)
        self.status_label.setText("Sliders reset (+0% / +0Hz / +0%)")


def main() -> None:
    app = QtWidgets.QApplication(sys.argv)
    win = VoiceStudioWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
