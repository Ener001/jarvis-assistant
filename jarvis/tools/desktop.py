"""Windows desktop tools: apps, windows, files, keyboard/mouse, media, system info."""
from __future__ import annotations

import difflib
import fnmatch
import json
import os
import subprocess
import time
import webbrowser
from datetime import datetime
from pathlib import Path

import psutil
import win32clipboard
import win32con
import win32gui
import win32process

from . import ToolError, registry

# ---------------------------------------------------------------- applications
ALIASES = {
    "notepad": "notepad.exe", "calculator": "calc.exe", "calc": "calc.exe", "paint": "mspaint.exe",
    "explorer": "explorer.exe", "file explorer": "explorer.exe", "files": "explorer.exe",
    "task manager": "taskmgr.exe", "settings": "ms-settings:", "control panel": "control.exe",
    "terminal": "wt.exe", "windows terminal": "wt.exe", "powershell": "powershell.exe", "cmd": "cmd.exe",
    "command prompt": "cmd.exe", "snipping tool": "ms-screenclip:", "vs code": "code", "vscode": "code",
}
_start_apps: list[dict] | None = None


def _get_start_apps() -> list[dict]:
    global _start_apps
    if _start_apps is None:
        out = subprocess.run(["powershell.exe", "-NoProfile", "-Command",
                              "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace",
                             creationflags=subprocess.CREATE_NO_WINDOW, timeout=20).stdout
        try:
            data = json.loads(out or "[]")
            _start_apps = data if isinstance(data, list) else [data]
        except json.JSONDecodeError:
            _start_apps = []
    return _start_apps


def _launch(target: str):
    if target.startswith("shell:") or target.endswith(":") or "://" in target:
        os.startfile(target)
    else:
        # `start` resolves App Paths (chrome, code, winword ...) like the Run dialog does
        subprocess.Popen(["cmd", "/c", "start", "", target], creationflags=subprocess.CREATE_NO_WINDOW)


@registry.tool(
    "open_application",
    "Open an installed application by its name (e.g. 'Spotify', 'Visual Studio Code', 'notepad', 'settings'). "
    "Searches the Start menu, including Store apps.",
    {"name": {"type": "string"}}, ["name"])
def open_application(ctx, name: str) -> str:
    key = name.strip().lower()
    if key in ALIASES:
        _launch(ALIASES[key])
        return f"Launched {name}."
    apps = _get_start_apps()
    names = {a["Name"].lower(): a for a in apps if a.get("Name")}
    match = names.get(key)
    if not match:
        contains = [n for n in names if key in n]
        close = contains or difflib.get_close_matches(key, list(names), n=1, cutoff=0.6)
        match = names[sorted(close, key=len)[0]] if close else None
    if match:
        _launch(f"shell:AppsFolder\\{match['AppID']}")
        return f"Launched {match['Name']}."
    try:
        _launch(name)
        return f"Asked Windows to start '{name}' (not found in Start menu; it may fail silently)."
    except OSError as e:
        raise ToolError(f"Couldn't find an app called {name!r}: {e}")


@registry.tool("open_url", "Open a web page in the default browser. Use for web searches too "
               "(e.g. https://www.google.com/search?q=...).", {"url": {"type": "string"}}, ["url"])
def open_url(ctx, url: str) -> str:
    if not url.startswith(("http://", "https://")):
        raise ToolError("Only http(s) URLs are allowed.")
    webbrowser.open(url)
    return f"Opened {url}"


_EXEC_EXT = {".exe", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".msi", ".scr", ".com", ".lnk", ".reg", ".hta"}


@registry.tool("open_path", "Open a file or folder with its default program (folders open in Explorer). "
               "Executables and scripts require the user's approval.",
               {"path": {"type": "string"}}, ["path"],
               risk=lambda a, c: "confirm" if Path(a.get("path", "")).suffix.lower() in _EXEC_EXT else "allow",
               describe=lambda a: f"Open/run: {a['path']}")
def open_path(ctx, path: str) -> str:
    p = Path(os.path.expandvars(os.path.expanduser(path)))
    if not p.exists():
        raise ToolError(f"{p} does not exist")
    os.startfile(str(p))
    return f"Opened {p}"


# ---------------------------------------------------------------- files
_SKIP_DIRS = {"appdata", "node_modules", ".git", "$recycle.bin", "__pycache__", ".venv", "venv", ".cache",
              "windows", "program files", "program files (x86)", "programdata"}


@registry.tool(
    "search_files",
    "Find files/folders by name under the user's folders (Desktop, Documents, Downloads, Pictures, Videos, "
    "Music, OneDrive) or a given root. `pattern` is a glob ('*.pdf', 'report*') or plain words matched "
    "against the name. Returns newest first.",
    {"pattern": {"type": "string"},
     "root": {"type": "string", "description": "Optional folder to search instead of the defaults."},
     "max_results": {"type": "integer"}},
    ["pattern"])
def search_files(ctx, pattern: str, root: str = "", max_results: int = 20) -> str:
    home = Path.home()
    roots = [Path(os.path.expandvars(root))] if root else [
        home / d for d in ("Desktop", "Documents", "Downloads", "Pictures", "Videos", "Music", "OneDrive")]
    glob = pattern if any(c in pattern for c in "*?[") else None
    words = pattern.lower().split()
    hits, deadline = [], time.monotonic() + 8
    for r in roots:
        if not r.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(r):
            dirnames[:] = [d for d in dirnames if d.lower() not in _SKIP_DIRS and not d.startswith(".")]
            for n in filenames + dirnames:
                ok = fnmatch.fnmatch(n.lower(), glob.lower()) if glob else all(w in n.lower() for w in words)
                if ok:
                    hits.append(Path(dirpath) / n)
            if time.monotonic() > deadline:
                break
    if not hits:
        return "No matches."
    def info(p: Path):
        try:
            st = p.stat()
            return st.st_mtime, f"{p}  ({st.st_size:,} bytes, modified {datetime.fromtimestamp(st.st_mtime):%Y-%m-%d %H:%M})"
        except OSError:
            return 0, str(p)
    rows = sorted((info(p) for p in hits), reverse=True)[:max(1, min(max_results, 50))]
    more = f"\n…and {len(hits) - len(rows)} more" if len(hits) > len(rows) else ""
    return "\n".join(r[1] for r in rows) + more


# ---------------------------------------------------------------- windows
def _windows() -> list[tuple[int, str, str]]:
    out = []
    def cb(hwnd, _):
        if win32gui.IsWindowVisible(hwnd) and win32gui.GetWindowText(hwnd) and not win32gui.GetWindow(hwnd, win32con.GW_OWNER):
            try:
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                proc = psutil.Process(pid).name()
            except Exception:
                proc = "?"
            out.append((hwnd, win32gui.GetWindowText(hwnd), proc))
    win32gui.EnumWindows(cb, None)
    return [w for w in out if w[1] not in ("Program Manager",)]


@registry.tool("list_windows", "List open top-level windows (title and process name).", {})
def list_windows(ctx) -> str:
    return "\n".join(f"- {t}  [{p}]" for _, t, p in _windows()) or "No windows."


def _find_window(title: str) -> tuple[int, str]:
    q = title.lower()
    wins = _windows()
    for hwnd, t, p in wins:
        if q in t.lower() or q == p.lower().removesuffix(".exe"):
            return hwnd, t
    close = difflib.get_close_matches(q, [t.lower() for _, t, _ in wins], n=1, cutoff=0.5)
    if close:
        for hwnd, t, _ in wins:
            if t.lower() == close[0]:
                return hwnd, t
    raise ToolError(f"No open window matches {title!r}. Use list_windows to see what's open.")


def _focus(hwnd: int):
    import win32api
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    # Windows only lets the foreground process change focus; a synthetic Alt press unlocks it.
    win32api.keybd_event(win32con.VK_MENU, 0, 0, 0)
    try:
        win32gui.SetForegroundWindow(hwnd)
    finally:
        win32api.keybd_event(win32con.VK_MENU, 0, win32con.KEYEVENTF_KEYUP, 0)


@registry.tool(
    "manage_window",
    "Focus, minimize, maximize, restore or close an open window, found by (part of) its title or process name.",
    {"title": {"type": "string"},
     "action": {"type": "string", "enum": ["focus", "minimize", "maximize", "restore", "close"]}},
    ["title", "action"],
    risk=lambda a, c: "confirm" if a.get("action") == "close" else "allow",
    describe=lambda a: f"Close window: {a['title']}")
def manage_window(ctx, title: str, action: str) -> str:
    hwnd, t = _find_window(title)
    if action == "focus":
        _focus(hwnd)
    elif action == "close":
        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
    else:
        win32gui.ShowWindow(hwnd, {"minimize": win32con.SW_MINIMIZE, "maximize": win32con.SW_MAXIMIZE,
                                   "restore": win32con.SW_RESTORE}[action])
    return f"{action}: {t}"


# ---------------------------------------------------------------- keyboard / mouse
def _input_risk(args, ctx):
    return "confirm" if ctx.cfg.safety.confirm_input_automation else "allow"


@registry.tool("type_text", "Type text into the currently focused window, as if from the keyboard.",
               {"text": {"type": "string"}}, ["text"], risk=_input_risk,
               describe=lambda a: f"Type into the active window:\n{a['text'][:400]}")
def type_text(ctx, text: str) -> str:
    import pyautogui
    if ctx.fg_hwnd:
        _focus(ctx.fg_hwnd)
        time.sleep(0.15)
    pyautogui.write(text, interval=0.005) if text.isascii() else _paste(text)
    return "Typed."


def _paste(text: str):
    import pyautogui
    win32clipboard.OpenClipboard()
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardText(text, win32con.CF_UNICODETEXT)
    finally:
        win32clipboard.CloseClipboard()
    pyautogui.hotkey("ctrl", "v")


@registry.tool("press_keys", "Press a key or key combination in the active window, e.g. ['ctrl','s'], ['alt','tab'], "
               "['enter']. Uses pyautogui key names.",
               {"keys": {"type": "array", "items": {"type": "string"}}}, ["keys"], risk=_input_risk,
               describe=lambda a: f"Press keys: {' + '.join(a['keys'])}")
def press_keys(ctx, keys: list[str]) -> str:
    import pyautogui
    if ctx.fg_hwnd:
        _focus(ctx.fg_hwnd)
        time.sleep(0.15)
    pyautogui.hotkey(*[k.lower() for k in keys])
    return "Pressed " + "+".join(keys)


@registry.tool("click", "Click at a point given in pixel coordinates of the most recent screenshot.",
               {"x": {"type": "number"}, "y": {"type": "number"},
                "button": {"type": "string", "enum": ["left", "right", "double"]}},
               ["x", "y"], risk=_input_risk,
               describe=lambda a: f"Click ({a.get('button', 'left')}) at screenshot point {a['x']:.0f},{a['y']:.0f}")
def click(ctx, x: float, y: float, button: str = "left") -> str:
    import pyautogui
    if ctx.last_capture is None:
        raise ToolError("No screenshot yet; call capture_screen first.")
    px, py = ctx.last_capture.to_physical(x, y)
    if button == "double":
        pyautogui.doubleClick(px, py)
    else:
        pyautogui.click(px, py, button=button)
    return f"Clicked at screen {px},{py}."


@registry.tool("media_control", "Control media playback and volume.",
               {"action": {"type": "string", "enum": ["playpause", "nexttrack", "prevtrack", "volumeup",
                                                      "volumedown", "volumemute"]},
                "times": {"type": "integer", "description": "Repeat count, e.g. for volume steps (each ~2%)."}},
               ["action"])
def media_control(ctx, action: str, times: int = 1) -> str:
    import pyautogui
    pyautogui.press(action, presses=max(1, min(times, 50)))
    return f"{action} x{times}"


# ---------------------------------------------------------------- info
@registry.tool("get_system_info", "Current date/time, CPU, memory, disk, battery and top processes.", {})
def get_system_info(ctx) -> str:
    vm, du = psutil.virtual_memory(), psutil.disk_usage(Path.home().anchor)
    bat = psutil.sensors_battery()
    procs = sorted(psutil.process_iter(["name", "memory_info"]), key=lambda p: p.info["memory_info"].rss
                   if p.info["memory_info"] else 0, reverse=True)[:5]
    return "\n".join([
        f"Time: {datetime.now():%A %Y-%m-%d %H:%M}",
        f"CPU: {psutil.cpu_percent(interval=0.3)}% of {psutil.cpu_count()} threads",
        f"Memory: {vm.used / 2**30:.1f}/{vm.total / 2**30:.1f} GB ({vm.percent}%)",
        f"Disk {du.total and Path.home().anchor}: {du.free / 2**30:.0f} GB free of {du.total / 2**30:.0f} GB",
        f"Battery: {bat.percent:.0f}% {'charging' if bat.power_plugged else 'on battery'}" if bat else "Battery: n/a",
        "Top memory: " + ", ".join(f"{p.info['name']} ({p.info['memory_info'].rss / 2**20:.0f} MB)"
                                   for p in procs if p.info["memory_info"]),
    ])


@registry.tool("get_clipboard", "Read the text currently on the clipboard.", {})
def get_clipboard(ctx) -> str:
    win32clipboard.OpenClipboard()
    try:
        if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
            text = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
            return text[:10000] or "(empty)"
        return "(clipboard has no text)"
    finally:
        win32clipboard.CloseClipboard()


@registry.tool("get_location",
               "Where the user is right now: place name (street, district, city, country), coordinates, accuracy "
               "and a map link. Uses the phone's GPS while the user talks through the phone app, otherwise this "
               "PC's Windows location. Use it for 'where am I', nearby places, weather, directions or travel time "
               "(then search the web with the place name).",
               {"source": {"type": "string", "enum": ["auto", "phone", "pc"],
                           "description": "auto (default): phone if it's connected, else the PC."}})
def get_location(ctx, source: str = "auto") -> str:
    from .. import location
    lang = "tr" if str(ctx.cfg.get("language_mode", "tr")) == "tr" else "en"
    return location.where(ctx.cfg, lang, source or "auto")


def _bluetooth_risk(args, ctx):
    # turning the radio off can cut the user's own Bluetooth keyboard / mouse / headphones
    return "confirm" if args.get("action") == "off" else "allow"


@registry.tool("bluetooth",
               "This PC's Bluetooth: status (on/off, paired devices, which are connected, battery %), turn it "
               "on/off, connect or disconnect a paired audio device (headphones, earbuds, speaker, car). "
               "`device` is the name as the user says it; it's matched to the paired list.",
               {"action": {"type": "string", "enum": ["status", "on", "off", "connect", "disconnect"]},
                "device": {"type": "string", "description": "For connect / disconnect: the device name"}},
               ["action"], risk=_bluetooth_risk,
               describe=lambda a: "Turn Bluetooth off (Bluetooth keyboards, mice and headphones disconnect)")
def bluetooth(ctx, action: str, device: str = "") -> str:
    from .. import bluetooth as bt
    if action == "status":
        return bt.status_text()
    if action in ("on", "off"):
        r = bt.radio("On" if action == "on" else "Off")
        if "error" in r:
            raise ToolError(f"Couldn't switch Bluetooth: {r['error']}")
        return f"Bluetooth is now {r.get('state', '?').lower()}" + (
            "" if r.get("result") in (None, "Allowed") else f" (Windows said: {r['result']})")
    if bt.radio().get("state") != "On":
        return "Bluetooth is off; turn it on first (action 'on')."
    devs = bt.devices()
    if not device.strip():
        raise ToolError("Which device? Paired: " + ", ".join(d["name"] for d in devs))
    d = bt.find(device, devs)
    if d is None:
        raise ToolError(f"No paired device like {device!r}. Paired: " + ", ".join(x["name"] for x in devs) +
                        ". A new device has to be paired once in Windows Settings > Bluetooth.")
    if d["kind"] not in ("audio", "other", "wearable"):
        return (f"{d['name']} is a {d['kind']}; I can connect and disconnect audio devices (headphones, speakers). "
                "Other devices connect by themselves when they're on and near.")
    try:
        changed = bt.connect(d) if action == "connect" else bt.disconnect(d)
    except RuntimeError as e:
        raise ToolError(f"{d['name']}: {e}")
    import time
    time.sleep(4 if action == "connect" else 1.5)
    now = next((x for x in bt.devices() if x["address"] == d["address"]), d)
    if action == "connect":
        return (f"{d['name']} connected." if now["connected"] else
                f"Asked {d['name']} to connect ({', '.join(changed) or 'audio'}); it isn't connected yet - "
                "it must be switched on, nearby and not connected to another device (e.g. the phone).")
    return f"{d['name']} disconnected." if not now["connected"] else f"Asked {d['name']} to disconnect; it may take a moment."
