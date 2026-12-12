"""Webcam + face recognition: lets Jarvis see you during a video conversation and tell you apart
from other people.

Faces are found with OpenCV's YuNet detector and compared with SFace embeddings (both small ONNX
models from the OpenCV model zoo, downloaded on first use). Your face profile is made with
`python -m jarvis.face_enroll` and stays on this PC (data/face_profile.npz). It isn't uploaded.
Only the camera frame of a conversation turn is sent to Claude, the same way screenshots are.
"""
from __future__ import annotations

import base64
import logging
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .config import ROOT_DIR

log = logging.getLogger(__name__)

MODELS_DIR = ROOT_DIR / "models"
DATA_DIR = ROOT_DIR / "data"
FACE_PROFILE = DATA_DIR / "face_profile.npz"
_ZOO = "https://github.com/opencv/opencv_zoo/raw/main/models/"
DETECTOR = ("face_detection_yunet_2023mar.onnx", _ZOO + "face_detection_yunet/face_detection_yunet_2023mar.onnx")
RECOGNIZER = ("face_recognition_sface_2021dec.onnx",
              _ZOO + "face_recognition_sface/face_recognition_sface_2021dec.onnx")
DEFAULT_THRESHOLD = 0.40          # SFace cosine similarity; OpenCV suggests 0.363 for "same person"


def _ensure(model: tuple[str, str]) -> Path:
    name, url = model
    path = MODELS_DIR / name
    if not path.exists():
        MODELS_DIR.mkdir(exist_ok=True)
        log.info("Downloading face model %s", name)
        tmp = path.with_suffix(".part")
        urllib.request.urlretrieve(url, tmp)
        tmp.replace(path)
    return path


@dataclass
class Face:
    box: tuple[int, int, int, int]       # x, y, w, h in frame pixels
    score: float                          # similarity to the owner (-1 if there's no profile)
    is_owner: bool


class FaceID:
    def __init__(self, threshold: float | None = None):
        import cv2
        self.cv2 = cv2
        self.detector = cv2.FaceDetectorYN.create(str(_ensure(DETECTOR)), "", (320, 320), 0.8, 0.3, 50)
        self.recognizer = cv2.FaceRecognizerSF.create(str(_ensure(RECOGNIZER)), "")
        self.owner: np.ndarray | None = None
        self.threshold = float(threshold or DEFAULT_THRESHOLD)
        if FACE_PROFILE.exists():
            d = np.load(FACE_PROFILE)
            self.owner = d["embeddings"].astype(np.float32)
            if threshold is None and "threshold" in d:
                self.threshold = float(d["threshold"])

    @property
    def has_profile(self) -> bool:
        return self.owner is not None and len(self.owner) > 0

    def detect(self, frame: np.ndarray) -> np.ndarray:
        h, w = frame.shape[:2]
        self.detector.setInputSize((w, h))
        _, faces = self.detector.detect(frame)
        return faces if faces is not None else np.zeros((0, 15), np.float32)

    def embed(self, frame: np.ndarray, face_row: np.ndarray) -> np.ndarray:
        crop = self.recognizer.alignCrop(frame, face_row)
        e = self.recognizer.feature(crop).flatten().astype(np.float32)
        return e / (np.linalg.norm(e) + 1e-9)

    def identify(self, frame: np.ndarray) -> list[Face]:
        out = []
        for row in self.detect(frame):
            x, y, w, h = (int(v) for v in row[:4])
            score = -1.0
            if self.has_profile:
                e = self.embed(frame, row)
                sims = self.owner @ e
                score = float(np.sort(sims)[-3:].mean())     # best few enrolled views
            out.append(Face((x, y, w, h), score, score >= self.threshold))
        out.sort(key=lambda f: -f.box[2] * f.box[3])          # biggest (closest) first
        return out

    @staticmethod
    def save_profile(embeddings: list[np.ndarray], threshold: float = DEFAULT_THRESHOLD):
        DATA_DIR.mkdir(exist_ok=True)
        np.savez(FACE_PROFILE, embeddings=np.stack(embeddings), threshold=np.float32(threshold))


def describe(faces: list[Face], owner_name: str) -> str:
    """One line for the model: who face recognition sees."""
    owner = owner_name or "the owner"
    if not faces:
        return "[camera: nobody is in view]"
    known = sum(f.is_owner for f in faces)
    strangers = len(faces) - known
    parts = []
    if known:
        parts.append(f"{owner} (recognized owner)")
    if strangers:
        parts.append("1 person" if strangers == 1 else f"{strangers} people")
        parts[-1] += " that face recognition does NOT recognize"
    if faces and faces[0].score < 0:
        return f"[camera: {len(faces)} face(s) in view; no face profile is set up, so identity is unknown]"
    return "[camera: " + " and ".join(parts) + " in view]"


class Camera:
    """Reads the webcam in a background thread; keeps the latest frame and who's in it."""

    def __init__(self, index: int = 0, threshold: float | None = None, analyse_every: float = 0.4):
        self.index = index
        self.threshold = threshold
        self.analyse_every = analyse_every
        self._lock = threading.Lock()
        self._frame: np.ndarray | None = None
        self._faces: list[Face] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.error: str | None = None
        self.faceid: FaceID | None = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self):
        if self.running:
            return
        self._stop.clear()
        self.error = None
        self._thread = threading.Thread(target=self._run, name="camera", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
        self._thread = None
        with self._lock:
            self._frame, self._faces = None, []

    def latest(self) -> tuple[np.ndarray | None, list[Face]]:
        with self._lock:
            return (None if self._frame is None else self._frame.copy()), list(self._faces)

    def wait_frame(self, timeout: float = 6.0) -> tuple[np.ndarray | None, list[Face]]:
        end = time.time() + timeout
        while time.time() < end:
            frame, faces = self.latest()
            if frame is not None:
                return frame, faces
            if not self.running:
                break
            time.sleep(0.1)
        return None, []

    def _run(self):
        import cv2
        cap = cv2.VideoCapture(self.index, cv2.CAP_DSHOW)
        if not cap.isOpened():
            self.error = f"Couldn't open camera {self.index}. Is it connected, and allowed in Windows' privacy settings?"
            log.warning(self.error)
            return
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
        try:
            if self.faceid is None:
                self.faceid = FaceID(self.threshold)
        except Exception as e:
            log.exception("face recognition unavailable")
            self.error = f"Face recognition unavailable: {e}"
        last = 0.0
        try:
            while not self._stop.is_set():
                ok, frame = cap.read()
                if not ok:
                    time.sleep(0.05)
                    continue
                faces = None
                if self.faceid is not None and time.time() - last >= self.analyse_every:
                    last = time.time()
                    try:
                        faces = self.faceid.identify(frame)
                    except Exception:
                        log.exception("face analysis failed")
                with self._lock:
                    self._frame = frame
                    if faces is not None:
                        self._faces = faces
        finally:
            cap.release()


class PhoneCamera(Camera):
    """The phone app's camera instead of the webcam: JPEG frames arrive over the phone connection
    (push_jpeg, from any thread); faces are analysed like the webcam's."""

    def __init__(self, threshold: float | None = None, analyse_every: float = 0.6):
        super().__init__(-1, threshold, analyse_every)
        self._jpeg: bytes | None = None
        self._new = threading.Event()
        self.last_frame_at = 0.0

    def push_jpeg(self, data: bytes):
        self._jpeg = data
        self._new.set()

    def _run(self):
        import cv2
        try:
            if self.faceid is None:
                self.faceid = FaceID(self.threshold)
        except Exception as e:
            log.exception("face recognition unavailable")
            self.error = f"Face recognition unavailable: {e}"
        last = logged = 0.0
        while not self._stop.is_set():
            if not self._new.wait(0.5):
                continue
            self._new.clear()
            data = self._jpeg
            frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR) if data else None
            if frame is None:
                continue
            self.last_frame_at = time.time()
            faces = None
            if self.faceid is not None and time.time() - last >= self.analyse_every:
                last = time.time()
                try:
                    faces = self.faceid.identify(frame)
                except Exception:
                    log.exception("face analysis failed")
                if faces is not None and time.time() - logged >= 10:   # how well the phone's picture matches you
                    logged = time.time()
                    log.info("phone camera %dx%d: %s (owner threshold %.2f)", frame.shape[1], frame.shape[0],
                             ", ".join(f"face {f.box[2]}px match {f.score:.2f}" for f in faces) or "no face",
                             self.faceid.threshold)
            with self._lock:
                self._frame = frame
                if faces is not None:
                    self._faces = faces


def jpeg_block(frame: np.ndarray, max_long_edge: int = 768, quality: int = 80) -> dict:
    import cv2
    h, w = frame.shape[:2]
    s = min(1.0, max_long_edge / max(h, w))
    if s < 1.0:
        frame = cv2.resize(frame, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                        "data": base64.b64encode(buf.tobytes()).decode()}}


def annotate(frame: np.ndarray, faces: list[Face], owner_name: str, stranger: str,
             mirror: bool = False) -> np.ndarray:
    """Boxes and names drawn on a copy of the frame (for the preview window). mirror: shown like a mirror
    (turn right, the picture turns right too); the names stay readable."""
    import cv2
    img = cv2.flip(frame, 1) if mirror else frame.copy()
    width = img.shape[1]
    for f in faces:
        x, y, w, h = f.box
        if mirror:
            x = width - x - w
        color = (80, 200, 80) if f.is_owner else (60, 60, 230) if f.score >= 0 else (200, 200, 200)
        label = (owner_name or "Owner") if f.is_owner else stranger if f.score >= 0 else "?"
        cv2.rectangle(img, (x, y), (x + w, y + h), color, 2)
        cv2.putText(img, label, (x, max(18, y - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.7, color, 2, cv2.LINE_AA)
    return img
