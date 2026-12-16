"""Windows default audio devices: read them and switch them for a while (Kav answering a phone call through
Phone Link needs its voice to be the call's microphone). What was there before is written down first, so a
crash in the middle still gets put back at the next start.
"""
from __future__ import annotations

import ctypes
import json
import logging
import sys
from ctypes import HRESULT, POINTER, c_int, c_uint, c_void_p
from ctypes.wintypes import LPCWSTR, LPWSTR

from ..config import ROOT_DIR

log = logging.getLogger(__name__)
SAVED = ROOT_DIR / "data" / "audio_defaults.json"
RENDER, CAPTURE = 0, 1                       # EDataFlow
CONSOLE, MULTIMEDIA, COMMUNICATIONS = 0, 1, 2  # ERole


def _com():
    import comtypes
    from comtypes import COMMETHOD, GUID, IUnknown

    class IMMDevice(IUnknown):
        _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
        _methods_ = [
            COMMETHOD([], HRESULT, "Activate", (["in"], POINTER(GUID)), (["in"], c_uint), (["in"], c_void_p),
                      (["out"], POINTER(c_void_p))),
            COMMETHOD([], HRESULT, "OpenPropertyStore", (["in"], c_uint), (["out"], POINTER(c_void_p))),
            COMMETHOD([], HRESULT, "GetId", (["out"], POINTER(LPWSTR))),
            COMMETHOD([], HRESULT, "GetState", (["out"], POINTER(c_uint))),
        ]

    class IMMDeviceEnumerator(IUnknown):
        _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        _methods_ = [
            COMMETHOD([], HRESULT, "EnumAudioEndpoints", (["in"], c_int), (["in"], c_uint), (["out"], POINTER(c_void_p))),
            COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint", (["in"], c_int), (["in"], c_int),
                      (["out"], POINTER(POINTER(IMMDevice)))),
        ]

    class IPolicyConfig(IUnknown):            # undocumented but stable since Windows 7 (what the Sound panel uses)
        _iid_ = GUID("{F8679F50-850A-41CF-9C72-430F290290C8}")
        _methods_ = [COMMETHOD([], HRESULT, f"_unused{i}") for i in range(10)] + [
            COMMETHOD([], HRESULT, "SetDefaultEndpoint", (["in"], LPCWSTR), (["in"], c_int)),
        ]

    return comtypes, GUID, IMMDeviceEnumerator, IPolicyConfig


def _own_thread(fn):
    """COM in a thread of its own: the caller's thread may already be set up for COM in another mode
    (sounddevice / soundcard / pywinauto), which comtypes can't change."""
    import threading
    out: dict = {}

    def run():
        try:
            if "comtypes" not in sys.modules:
                sys.coinit_flags = 0                 # the import initializes this thread: multithreaded
            import comtypes
            comtypes.CoInitializeEx(0)
            try:
                out["v"] = fn()
            finally:
                comtypes.CoUninitialize()
        except BaseException as e:               # noqa: BLE001 - re-raised in the caller
            out["e"] = e
    t = threading.Thread(target=run, name="audio-defaults", daemon=True)
    t.start()
    t.join(15)
    if "e" in out:
        raise out["e"]
    return out.get("v")


def get_default(flow: int, role: int) -> str:
    def go():
        comtypes, GUID, Enum, _ = _com()
        e = comtypes.CoCreateInstance(GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}"), interface=Enum)
        return e.GetDefaultAudioEndpoint(flow, role).GetId()
    return _own_thread(go)


def set_default(device_id: str, roles=(CONSOLE, MULTIMEDIA, COMMUNICATIONS)):
    def go():
        comtypes, GUID, _, Policy = _com()
        p = comtypes.CoCreateInstance(GUID("{870AF99C-171D-4F9E-AF0D-E63DF40C2BC9}"), interface=Policy)
        for r in roles:
            p.SetDefaultEndpoint(device_id, r)
    _own_thread(go)


def find(name: str, capture: bool) -> tuple[str, str] | None:
    """(endpoint id, full name) of the first device whose name contains `name`."""
    import soundcard as sc
    devs = sc.all_microphones() if capture else sc.all_speakers()
    d = next((d for d in devs if name.lower() in d.name.lower()), None)
    return (d.id, d.name) if d is not None else None


class Swap:
    """with Swap(...): defaults changed inside, the old ones back afterwards (and after a crash, at the next start).
    mic: the device that becomes the default microphone (all roles). call_speaker_like_main: make the
    communications speaker the same as the main one, so Kav (listening to the main speaker) hears the call."""

    def __init__(self, mic_name: str, call_speaker_like_main: bool = True):
        self.mic_name, self.like_main = mic_name, call_speaker_like_main
        self.saved: dict = {}

    def __enter__(self):
        found = find(self.mic_name, capture=True)
        if found is None:
            raise RuntimeError(f"No microphone called '{self.mic_name}' (is VB-CABLE installed?)")
        self.saved = {"capture": {str(r): get_default(CAPTURE, r) for r in (CONSOLE, MULTIMEDIA, COMMUNICATIONS)},
                      "render": {str(COMMUNICATIONS): get_default(RENDER, COMMUNICATIONS)}}
        SAVED.parent.mkdir(parents=True, exist_ok=True)
        SAVED.write_text(json.dumps(self.saved), encoding="utf-8")
        set_default(found[0])
        if self.like_main:
            main = get_default(RENDER, CONSOLE)
            if main != self.saved["render"][str(COMMUNICATIONS)]:
                set_default(main, (COMMUNICATIONS,))
        log.info("audio: default microphone -> %s for the call", found[1])
        return self

    def __exit__(self, *exc):
        restore(self.saved)


def restore(saved: dict | None = None):
    if saved is None:
        try:
            saved = json.loads(SAVED.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        log.info("audio: putting the default devices back after an unfinished call")
    for flow, key in ((CAPTURE, "capture"), (RENDER, "render")):
        for role, dev in (saved.get(key) or {}).items():
            try:
                set_default(dev, (int(role),))
            except Exception:
                log.warning("couldn't put back the default %s device", key, exc_info=True)
    try:
        SAVED.unlink()
    except OSError:
        pass
