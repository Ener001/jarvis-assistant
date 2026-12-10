"""Bluetooth on this PC: radio on/off (Windows.Devices.Radios via PowerShell), paired devices with their
connection state (Win32 Bluetooth API), and connecting / disconnecting audio devices (headphones, speakers,
car kits) by turning their audio services on or off, the way Windows' own "Connect" does."""
from __future__ import annotations

import ctypes
import difflib
import json
import logging
import subprocess
from ctypes import wintypes

log = logging.getLogger(__name__)

# ---------------------------------------------------------------- Win32 (bthprops.cpl)
class SYSTEMTIME(ctypes.Structure):
    _fields_ = [(n, wintypes.WORD) for n in ("wYear", "wMonth", "wDayOfWeek", "wDay", "wHour", "wMinute",
                                             "wSecond", "wMilliseconds")]


class BLUETOOTH_DEVICE_INFO(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("Address", ctypes.c_ulonglong), ("ulClassofDevice", wintypes.ULONG),
                ("fConnected", wintypes.BOOL), ("fRemembered", wintypes.BOOL), ("fAuthenticated", wintypes.BOOL),
                ("stLastSeen", SYSTEMTIME), ("stLastUsed", SYSTEMTIME), ("szName", wintypes.WCHAR * 248)]


class BLUETOOTH_DEVICE_SEARCH_PARAMS(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("fReturnAuthenticated", wintypes.BOOL),
                ("fReturnRemembered", wintypes.BOOL), ("fReturnUnknown", wintypes.BOOL),
                ("fReturnConnected", wintypes.BOOL), ("fIssueInquiry", wintypes.BOOL),
                ("cTimeoutMultiplier", ctypes.c_ubyte), ("hRadio", wintypes.HANDLE)]


class BLUETOOTH_FIND_RADIO_PARAMS(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD)]


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def short(cls, uuid16: int) -> "GUID":           # 0000xxxx-0000-1000-8000-00805F9B34FB
        return cls(uuid16, 0x0000, 0x1000, (ctypes.c_ubyte * 8)(0x80, 0x00, 0x00, 0x80, 0x5F, 0x9B, 0x34, 0xFB))


AUDIO_SERVICES = {"A2DP sink (music)": 0x110B, "Hands-free": 0x111E, "Headset": 0x1108, "AVRCP (controls)": 0x110E}
ENABLE, DISABLE = 1, 0
_MAJOR = {1: "computer", 2: "phone", 3: "network", 4: "audio", 5: "input", 6: "imaging", 7: "wearable", 8: "toy",
          9: "health"}


def _api():
    bt = ctypes.WinDLL("bthprops.cpl")
    bt.BluetoothFindFirstRadio.restype = wintypes.HANDLE
    bt.BluetoothFindFirstDevice.restype = wintypes.HANDLE
    return bt


def _radio(bt):
    p = BLUETOOTH_FIND_RADIO_PARAMS(ctypes.sizeof(BLUETOOTH_FIND_RADIO_PARAMS))
    h = wintypes.HANDLE()
    f = bt.BluetoothFindFirstRadio(ctypes.byref(p), ctypes.byref(h))
    if not f:
        return None
    bt.BluetoothFindRadioClose(wintypes.HANDLE(f))
    return h


def devices() -> list[dict]:
    """Paired (remembered) devices: name, address, kind, connected."""
    bt = _api()
    radio = _radio(bt)
    if radio is None:
        return []
    sp = BLUETOOTH_DEVICE_SEARCH_PARAMS(ctypes.sizeof(BLUETOOTH_DEVICE_SEARCH_PARAMS), 1, 1, 0, 1, 0, 0, radio)
    info = BLUETOOTH_DEVICE_INFO()
    info.dwSize = ctypes.sizeof(BLUETOOTH_DEVICE_INFO)
    out = []
    try:
        f = bt.BluetoothFindFirstDevice(ctypes.byref(sp), ctypes.byref(info))
        if not f:
            return []
        while True:
            if info.fRemembered or info.fAuthenticated:
                major = (info.ulClassofDevice >> 8) & 0x1F
                out.append({"name": info.szName, "address": info.Address, "connected": bool(info.fConnected),
                            "kind": _MAJOR.get(major, "other")})
            if not bt.BluetoothFindNextDevice(wintypes.HANDLE(f), ctypes.byref(info)):
                break
        bt.BluetoothFindDeviceClose(wintypes.HANDLE(f))
    finally:
        ctypes.windll.kernel32.CloseHandle(radio)
    return out


def _set_audio(dev: dict, flag: int) -> list[str]:
    """Turn the device's audio services on (connects it) or off (disconnects it). Returns what changed."""
    bt = _api()
    radio = _radio(bt)
    if radio is None:
        raise RuntimeError("No Bluetooth radio (is Bluetooth on?)")
    info = BLUETOOTH_DEVICE_INFO()
    info.dwSize = ctypes.sizeof(BLUETOOTH_DEVICE_INFO)
    info.Address = dev["address"]
    done, errors = [], []
    try:
        if bt.BluetoothGetDeviceInfo(radio, ctypes.byref(info)) != 0:
            raise RuntimeError("Windows doesn't know this device any more")
        for label, uuid in AUDIO_SERVICES.items():
            g = GUID.short(uuid)
            rc = bt.BluetoothSetServiceState(radio, ctypes.byref(info), ctypes.byref(g), flag)
            if rc == 0:
                done.append(label)
            elif rc not in (1060, 87):                 # the device doesn't offer this service
                errors.append(f"{label}: error {rc}")
    finally:
        ctypes.windll.kernel32.CloseHandle(radio)
    if not done and errors:
        raise RuntimeError("; ".join(errors) + (" (5 = Windows refused: needs admin)" if any(" 5" in e for e in errors) else ""))
    return done


def find(name: str, devs: list[dict]) -> dict | None:
    key = name.casefold().strip()
    for d in devs:
        if d["name"].casefold() == key:
            return d
    contains = [d for d in devs if key in d["name"].casefold() or d["name"].casefold() in key]
    if len(contains) == 1:
        return contains[0]
    m = difflib.get_close_matches(key, [d["name"].casefold() for d in devs], n=1, cutoff=0.6)
    return next((d for d in devs if d["name"].casefold() == m[0]), None) if m else None


def connect(dev: dict) -> list[str]:
    _set_audio(dev, DISABLE)                           # off then on: Windows then dials the device
    return _set_audio(dev, ENABLE)


def disconnect(dev: dict) -> list[str]:
    return _set_audio(dev, DISABLE)


# ---------------------------------------------------------------- radio on / off (WinRT)
_PS_RADIO = r"""
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, $t) { $task = $asTask.MakeGenericMethod($t).Invoke($null, @($op)); $task.Wait(-1) | Out-Null; $task.Result }
[Windows.Devices.Radios.Radio,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
$null = Await ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus])
$radios = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
$bt = $radios | Where-Object { $_.Kind -eq 'Bluetooth' } | Select-Object -First 1
if (-not $bt) { '{"error":"no Bluetooth radio"}'; exit }
$want = '__STATE__'
if ($want -ne '') {
  $r = Await ($bt.SetStateAsync([Windows.Devices.Radios.RadioState]::$want)) ([Windows.Devices.Radios.RadioAccessStatus])
  '{"state":"' + $bt.State + '","result":"' + $r + '"}'
} else { '{"state":"' + $bt.State + '"}' }
"""


def radio(state: str = "") -> dict:
    """Read the Bluetooth radio, or set it: state "On" / "Off"."""
    ps = _PS_RADIO.replace("__STATE__", state)
    try:
        out = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
                             capture_output=True, text=True, timeout=30,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()
        return json.loads(out.splitlines()[-1])
    except Exception as e:
        return {"error": str(e)}


_PS_BATTERY = r"""
$out = @{}
Get-PnpDevice -PresentOnly -EA SilentlyContinue | Where-Object { $_.InstanceId -match '__ADDRS__' } | ForEach-Object {
  $b = (Get-PnpDeviceProperty -InstanceId $_.InstanceId -KeyName '{104EA319-6EE2-4701-BD47-8DDBF425BBE5} 2' -EA SilentlyContinue).Data
  if ($b -ne $null) { $m = [regex]::Match($_.InstanceId, '__ADDRS__'); $out[$m.Value.ToUpper()] = [int]$b }
}
$out | ConvertTo-Json -Compress
"""


def batteries(devs: list[dict]) -> dict[int, int]:
    """Battery % of connected devices that report it (most headphones do while connected)."""
    addrs = {f"{d['address']:012X}": d["address"] for d in devs if d["connected"]}
    if not addrs:
        return {}
    ps = _PS_BATTERY.replace("__ADDRS__", "(" + "|".join(addrs) + ")")
    try:
        out = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
                             capture_output=True, text=True, timeout=30,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()
        found = json.loads(out or "{}") or {}
        return {addrs[k]: v for k, v in found.items() if k in addrs}
    except Exception:
        log.debug("battery lookup failed", exc_info=True)
        return {}


def status_text() -> str:
    r = radio()
    if "error" in r:
        return f"Bluetooth: unavailable ({r['error']})."
    if r.get("state") != "On":
        return f"Bluetooth is {r.get('state', 'off').lower()}."
    devs = devices()
    bats = batteries(devs)
    lines = ["Bluetooth is on."]
    for d in sorted(devs, key=lambda d: not d["connected"]):
        b = f", battery {bats[d['address']]}%" if d["address"] in bats else ""
        lines.append(f"- {d['name']} ({d['kind']}): {'connected' if d['connected'] else 'not connected'}{b}")
    if not devs:
        lines.append("No paired devices.")
    return "\n".join(lines)
