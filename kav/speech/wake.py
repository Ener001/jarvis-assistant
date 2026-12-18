"""Optional openWakeWord detector, for a wake phrase you trained yourself (openWakeWord's training notebook):
put the .onnx path in wake_word.models. Without one, the name is recognised by voice_wake.py."""
from __future__ import annotations

import logging
import time
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)


class OpenWakeWordDetector:
    def __init__(self, models: list[str], threshold: float = 0.5):
        import sys
        import types
        # openwakeword's package loads its verifier-training code (scikit-learn) at import, which wake-word detection
        # never uses; Windows' Smart App Control can block scikit-learn's files and then the detector fails to load.
        if "openwakeword.custom_verifier_model" not in sys.modules:
            stub = types.ModuleType("openwakeword.custom_verifier_model")
            stub.train_custom_verifier = None
            sys.modules["openwakeword.custom_verifier_model"] = stub
        import openwakeword
        from openwakeword.model import Model

        builtin = [m for m in models if not Path(m).suffix]
        if builtin:
            try:
                openwakeword.utils.download_models(model_names=builtin)
            except TypeError:  # older signature
                openwakeword.utils.download_models()
        self.model = Model(wakeword_models=models, inference_framework="onnx")
        self.threshold = threshold
        self._cooldown_until = 0.0
        self.last_score = 0.0
        log.info("Wake word models loaded: %s", list(self.model.models.keys()))

    def process(self, frame: np.ndarray) -> bool:
        scores = self.model.predict(frame)
        self.last_score = max(scores.values(), default=0.0)
        if time.monotonic() < self._cooldown_until:
            return False
        if max(scores.values(), default=0.0) >= self.threshold:
            self._cooldown_until = time.monotonic() + 1.5
            return True
        return False

    def reset(self):
        self.model.reset()
