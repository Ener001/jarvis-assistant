"""Face enrollment: teach Jarvis your face (about 15 seconds).

    python -m jarvis.face_enroll

Look at the camera and slowly turn your head a little left, right, up and down. Only you should be
in view. The profile stays on this PC (data/face_profile.npz).
"""
from __future__ import annotations

import sys
import time

import numpy as np

from .config import load_config
from .vision import DEFAULT_THRESHOLD, FACE_PROFILE, FaceID

SAMPLES = 25


def main() -> int:
    import cv2
    cfg = load_config()
    index = int((cfg.get("camera") or {}).get("index", 0))
    print("Jarvis face enrollment. Loading face models (downloaded the first time)...")
    fid = FaceID()
    cap = cv2.VideoCapture(index, cv2.CAP_DSHOW)
    if not cap.isOpened():
        print(f"Couldn't open camera {index}. Check Windows Settings -> Privacy -> Camera.")
        input("Press Enter to close.")
        return 1
    print("\nLook at the camera. Slowly turn your head a little: left, right, up, down.")
    print("Only you should be in view. Press Q to cancel.\n")
    embeddings: list[np.ndarray] = []
    last = 0.0
    while len(embeddings) < SAMPLES:
        ok, frame = cap.read()
        if not ok:
            continue
        faces = fid.detect(frame)
        mirror = bool((cfg.get("camera") or {}).get("mirror", True))
        view = cv2.flip(frame, 1) if mirror else frame.copy()     # like a mirror: easier to centre your face
        msg = f"{len(embeddings)}/{SAMPLES}"
        if len(faces) == 1:
            x, y, w, h = (int(v) for v in faces[0][:4])
            if mirror:
                x = view.shape[1] - x - w
            cv2.rectangle(view, (x, y), (x + w, y + h), (80, 200, 80), 2)
            if time.time() - last > 0.35:
                embeddings.append(fid.embed(frame, faces[0]))
                last = time.time()
        elif len(faces) > 1:
            msg += "  - only one face please"
        else:
            msg += "  - no face found"
        cv2.putText(view, msg, (16, 34), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2, cv2.LINE_AA)
        cv2.imshow("Jarvis - face enrollment", view)
        if cv2.waitKey(1) & 0xFF in (ord("q"), 27):
            print("Cancelled.")
            cap.release()
            cv2.destroyAllWindows()
            return 1
    cap.release()
    cv2.destroyAllWindows()

    e = np.stack(embeddings)
    sims = e @ e.T
    self_sim = (sims.sum(1) - 1) / (len(e) - 1)
    print(f"Consistency between your samples: {self_sim.mean():.2f} (min {self_sim.min():.2f})")
    keep = [x for x, s in zip(embeddings, self_sim) if s >= self_sim.mean() - 2 * self_sim.std()]
    FaceID.save_profile(keep, DEFAULT_THRESHOLD)
    print(f"Saved {len(keep)} samples to {FACE_PROFILE}. Jarvis will recognize you on camera now.")
    time.sleep(2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
