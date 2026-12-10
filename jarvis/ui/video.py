"""Video conversation window: shows what Jarvis's webcam sees, with recognized faces labelled."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from .. import vision


class VideoWindow(QWidget):
    def __init__(self, orch, owner_name: str, stranger: str = "Unknown"):
        super().__init__(None, Qt.WindowType.Window | Qt.WindowType.WindowStaysOnTopHint)
        self.orch = orch
        self.owner_name = owner_name
        self.stranger = stranger
        self.setWindowTitle("Camera")
        self.resize(480, 300)
        self.view = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        self.view.setMinimumSize(240, 135)
        self.view.setStyleSheet("background:#0b0f14; color:#9fb3c8;")
        self.view.setText("Starting camera…")
        self.info = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        self.info.setStyleSheet("color:#9fb3c8; padding:2px;")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.view, 1)
        lay.addWidget(self.info)
        self.timer = QTimer(self, interval=66, timeout=self._tick)
        self._closing_from_engine = False

    def set_on(self, on: bool):
        if on:
            self.show()
            self.raise_()
            self.timer.start()
        else:
            self.timer.stop()
            self._closing_from_engine = True
            self.hide()
            self._closing_from_engine = False

    def _tick(self):
        cam = self.orch.camera
        if cam is None:
            return
        frame, faces = cam.latest()
        if frame is None:
            return
        mirror = bool((self.orch.cfg.get("camera") or {}).get("mirror", True))
        img = vision.annotate(frame, faces, self.owner_name, self.stranger, mirror)
        h, w = img.shape[:2]
        rgb = img[:, :, ::-1].copy()
        q = QImage(rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888)
        self.view.setPixmap(QPixmap.fromImage(q).scaled(
            self.view.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        known = sum(f.is_owner for f in faces)
        if not faces:
            self.info.setText("Nobody in view")
        elif faces[0].score < 0:
            self.info.setText(f"{len(faces)} face(s) · no face profile yet (tray → Train my face…)")
        else:
            parts = ([self.owner_name or "Owner"] if known else []) + \
                ([f"{len(faces) - known} unknown"] if len(faces) > known else [])
            self.info.setText(" · ".join(parts))

    def closeEvent(self, e):
        # closing the window ends the video conversation
        self.timer.stop()
        if not self._closing_from_engine:
            self.orch.set_video(False)
        super().closeEvent(e)
