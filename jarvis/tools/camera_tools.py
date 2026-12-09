"""Webcam tool: look at the user (and recognise who's there)."""
from __future__ import annotations

from .. import vision
from . import ToolError, registry


@registry.tool(
    "look_through_camera",
    "Look through the PC's webcam: returns a photo and who face recognition sees (the owner or unknown "
    "people). Use it when the user asks you to look at them or at something they hold up, or asks who is there.",
    {})
def look_through_camera(ctx):
    ccfg = ctx.cfg.get("camera") or {}
    cam = ctx.extra.get("camera")
    temporary = cam is None or not cam.running
    if temporary:
        cam = vision.Camera(int(ccfg.get("index", 0)), ccfg.get("owner_threshold"))
        cam.faceid = ctx.extra.get("faceid")
        cam.start()
    try:
        frame, faces = cam.wait_frame(8)
        if frame is not None and temporary:      # give face recognition a moment on a fresh camera
            import time
            time.sleep(0.8)
            frame, faces = cam.latest()
        if frame is None:
            raise ToolError(cam.error or "The camera didn't deliver a picture.")
        if cam.faceid is not None:
            ctx.extra["faceid"] = cam.faceid          # keep the loaded models for next time
        owner = (ctx.cfg.get("persona") or {}).get("owner_name", "")
        return [vision.jpeg_block(frame, int(ccfg.get("max_long_edge", 768))),
                {"type": "text", "text": vision.describe(faces, owner)}]
    finally:
        if temporary:
            cam.stop()
