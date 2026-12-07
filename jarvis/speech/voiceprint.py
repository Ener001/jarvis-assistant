"""Speaker verification: recognise the owner's voice and ignore everyone else.

A voice profile (created with `python -m jarvis.enroll`) stores the average speaker
embedding of a few enrollment clips plus a calibrated similarity threshold. At runtime
each chunk of speech is embedded with a small ONNX model (WeSpeaker ResNet34 via
sherpa-onnx, ~40 ms per 1.5 s on CPU) and compared to the profile with cosine similarity.
"""
from __future__ import annotations

import logging
import urllib.request
from pathlib import Path

import numpy as np

from ..config import ROOT_DIR

log = logging.getLogger(__name__)

MODEL_NAME = "wespeaker_en_voxceleb_resnet34.onnx"
MODEL_URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/"
             f"speaker-recongition-models/{MODEL_NAME}")
MODELS_DIR = ROOT_DIR / "models"
DATA_DIR = ROOT_DIR / "data"
PROFILE_PATH = DATA_DIR / "voice_profile.npz"
RATE = 16000


def ensure_model() -> Path:
    path = MODELS_DIR / MODEL_NAME
    if not path.exists():
        MODELS_DIR.mkdir(exist_ok=True)
        log.info("Downloading speaker model %s", MODEL_NAME)
        tmp = path.with_suffix(".part")
        urllib.request.urlretrieve(MODEL_URL, tmp)
        tmp.replace(path)
    return path


class VoicePrint:
    def __init__(self, threads: int = 2):
        import sherpa_onnx

        cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(ensure_model()), num_threads=threads)
        self._extractor = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)
        self.ref: np.ndarray | None = None
        self.threshold = 0.4          # for clips of ~1.5 s or longer
        self.wake_aliases: list[str] = []

    # ---- embeddings
    def embed(self, audio: np.ndarray) -> np.ndarray:
        stream = self._extractor.create_stream()
        stream.accept_waveform(RATE, audio.astype(np.float32) / 32768.0)
        stream.input_finished()
        v = np.asarray(self._extractor.compute(stream), dtype=np.float32)
        return v / (np.linalg.norm(v) + 1e-9)

    def score(self, audio: np.ndarray) -> float:
        if self.ref is None or audio.size < RATE * 0.5:
            return 0.0
        return float(self.embed(audio) @ self.ref)

    def is_user(self, audio: np.ndarray, slack: float = 0.0) -> bool:
        return self.score(audio) >= self.threshold - slack

    # ---- profile
    @staticmethod
    def calibrate(embeddings: list[np.ndarray]) -> tuple[np.ndarray, float, list[float]]:
        """Mean embedding + a threshold from leave-one-out self-similarity."""
        E = np.stack(embeddings)
        ref = E.mean(axis=0)
        ref /= np.linalg.norm(ref)
        loo = []
        for i in range(len(E)):
            others = np.delete(E, i, axis=0).mean(axis=0)
            loo.append(float(E[i] @ (others / np.linalg.norm(others))))
        # Different speakers typically score < 0.3; keep a margin below the owner's own scores.
        threshold = float(np.clip(np.percentile(loo, 20) - 0.2, 0.3, 0.55))
        return ref, threshold, loo

    def save(self, path: Path = PROFILE_PATH):
        path.parent.mkdir(exist_ok=True)
        np.savez(path, ref=self.ref, threshold=np.float32(self.threshold),
                 wake_aliases=np.array(self.wake_aliases, dtype=object))

    @classmethod
    def load(cls, path: Path = PROFILE_PATH, threshold_override=None) -> "VoicePrint":
        vp = cls()
        data = np.load(path, allow_pickle=True)
        vp.ref = data["ref"].astype(np.float32)
        vp.threshold = float(threshold_override) if threshold_override not in (None, "auto") else float(data["threshold"])
        vp.wake_aliases = [str(a) for a in data["wake_aliases"]] if "wake_aliases" in data else []
        log.info("Voice profile loaded (threshold %.2f, wake aliases %s)", vp.threshold, vp.wake_aliases)
        return vp
