"""PC health: notice problems before they bite (a disk filling up, a program eating the CPU or the memory for
minutes, a restart Windows is waiting for, a drive reporting trouble) and say so once, at a good moment; and
the checks and clean-up behind the pc_health tool.
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import shutil
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

import psutil

log = logging.getLogger(__name__)

IGNORE = {"system idle process", "system", "registry", "memory compression", "secure system", "idle"}
NEVER_END = {"csrss.exe", "wininit.exe", "winlogon.exe", "lsass.exe", "services.exe", "smss.exe", "svchost.exe",
             "system", "registry", "dwm.exe", "fontdrvhost.exe", "explorer.exe", "msmpeng.exe", "avgsvc.exe",
             "ntoskrnl.exe", "memory compression", "secure system"}
HOME = Path(os.path.expanduser("~"))


# ---------------------------------------------------------------- facts
def disks() -> list[dict]:
    out = []
    for p in psutil.disk_partitions(all=False):
        if "cdrom" in p.opts or not p.fstype:
            continue
        try:
            u = psutil.disk_usage(p.mountpoint)
        except OSError:
            continue
        out.append({"drive": p.mountpoint.rstrip("\\"), "free_gb": u.free / 2**30, "total_gb": u.total / 2**30,
                    "free_pct": 100 - u.percent})
    return out


def top_cpu(sample_s: float = 1.0, n: int = 5) -> list[tuple[str, float, int]]:
    """(name, % of the whole CPU, pid), busiest first."""
    procs = list(psutil.process_iter(["name"]))
    for p in procs:
        try:
            p.cpu_percent(None)
        except psutil.Error:
            pass
    time.sleep(sample_s)
    cores = psutil.cpu_count() or 1
    rows = []
    for p in procs:
        try:
            name = p.info["name"] or "?"
            if name.lower() in IGNORE:
                continue
            rows.append((name, p.cpu_percent(None) / cores, p.pid))
        except psutil.Error:
            pass
    return sorted(rows, key=lambda r: -r[1])[:n]


def top_memory(n: int = 5) -> list[tuple[str, float]]:
    """(name, MB) summed over all processes of the same program, biggest first."""
    by: dict[str, float] = {}
    for p in psutil.process_iter(["name", "memory_info"]):
        try:
            if p.info["memory_info"] and (p.info["name"] or "").lower() not in IGNORE:
                by[p.info["name"]] = by.get(p.info["name"], 0) + p.info["memory_info"].rss / 2**20
        except psutil.Error:
            pass
    return sorted(by.items(), key=lambda r: -r[1])[:n]


def reboot_pending() -> bool:
    import winreg
    for key in (r"SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired",
                r"SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending"):
        try:
            winreg.CloseKey(winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key))
            return True
        except OSError:
            pass
    return False


def uptime_days() -> float:
    return (time.time() - psutil.boot_time()) / 86400


def disk_health() -> list[dict]:
    """[{name, health, media}] from Windows' storage stack (SMART summary), or [] if it can't tell."""
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "Get-PhysicalDisk | Select-Object FriendlyName,HealthStatus,MediaType | ConvertTo-Json"],
                           capture_output=True, text=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
        data = json.loads(r.stdout or "[]")
    except Exception:
        return []
    data = data if isinstance(data, list) else [data]
    return [{"name": d.get("FriendlyName", "?"), "health": str(d.get("HealthStatus", "?")),
             "media": str(d.get("MediaType", ""))} for d in data]


def _size(path: Path, older_than_s: float = 0) -> tuple[int, int]:
    """(bytes, files) under path, only files older than older_than_s. scandir: on Windows the sizes and times come
    with the listing, no extra call per file."""
    total = count = 0
    cut = time.time() - older_than_s
    stack = [str(path)]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            st = e.stat(follow_symlinks=False)
                            if st.st_mtime <= cut:
                                total += st.st_size
                                count += 1
                    except OSError:
                        pass
        except OSError:
            pass
    return total, count


class _RBInfo(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint32), ("i64Size", ctypes.c_int64), ("i64NumItems", ctypes.c_int64)]


def recycle_bin() -> tuple[int, int]:
    info = _RBInfo()
    info.cbSize = ctypes.sizeof(_RBInfo)
    if ctypes.windll.shell32.SHQueryRecycleBinW(None, ctypes.byref(info)) != 0:
        return 0, 0
    return int(info.i64Size), int(info.i64NumItems)


def old_downloads(days: int = 90, min_mb: float = 20) -> list[Path]:
    d = HOME / "Downloads"
    if not d.exists():
        return []
    cut = time.time() - days * 86400
    out = []
    for f in d.iterdir():
        try:
            st = f.stat()
        except OSError:
            continue
        if f.is_file() and st.st_mtime < cut and max(st.st_atime, st.st_mtime) < cut and st.st_size >= min_mb * 2**20:
            out.append(f)
    return sorted(out, key=lambda f: -f.stat().st_size)


def gb(n: float) -> str:
    return f"{n / 2**30:.1f} GB" if n >= 2**30 else f"{n / 2**20:.0f} MB"


# ---------------------------------------------------------------- clean-up
def cleanup_plan(items: list[str], days: int = 90) -> dict:
    plan: dict = {}
    if "temp" in items:
        b, n = _size(Path(os.environ.get("TEMP", HOME / "AppData/Local/Temp")), 86400)
        plan["temp"] = {"bytes": b, "files": n}
    if "recycle_bin" in items:
        b, n = recycle_bin()
        plan["recycle_bin"] = {"bytes": b, "files": n}
    if "old_downloads" in items:
        fs = old_downloads(days)
        plan["old_downloads"] = {"bytes": sum(f.stat().st_size for f in fs), "files": len(fs),
                                 "list": [f.name for f in fs[:15]], "paths": [str(f) for f in fs]}
    return plan


def clean(plan: dict) -> dict:
    freed: dict = {}
    if "temp" in plan:
        tmp, cut, b = Path(os.environ.get("TEMP", HOME / "AppData/Local/Temp")), time.time() - 86400, 0
        for root, dirs, files in os.walk(tmp, topdown=False, onerror=lambda e: None):
            for f in files:
                p = os.path.join(root, f)
                try:
                    st = os.stat(p)
                    if st.st_mtime <= cut:
                        os.remove(p)
                        b += st.st_size
                except OSError:
                    pass                               # in use: skipped
            for d in dirs:
                try:
                    os.rmdir(os.path.join(root, d))     # only if empty now
                except OSError:
                    pass
        freed["temp"] = b
    if "recycle_bin" in plan:
        before = recycle_bin()[0]
        ctypes.windll.shell32.SHEmptyRecycleBinW(None, None, 0x1 | 0x2 | 0x4)  # no confirm / progress / sound
        freed["recycle_bin"] = before - recycle_bin()[0]
    if "old_downloads" in plan and plan["old_downloads"].get("paths"):
        from win32com.shell import shell, shellcon
        paths = [p for p in plan["old_downloads"]["paths"] if os.path.exists(p)]
        b = sum(os.path.getsize(p) for p in paths)
        if paths:
            shell.SHFileOperation((0, shellcon.FO_DELETE, "\0".join(paths) + "\0", None,
                                   shellcon.FOF_ALLOWUNDO | shellcon.FOF_NOCONFIRMATION | shellcon.FOF_SILENT, None, None))
        freed["old_downloads"] = b - sum(os.path.getsize(p) for p in paths if os.path.exists(p))
    return freed


# ---------------------------------------------------------------- the watcher
class Watcher:
    """Checks every minute (light) and now and then (heavier). say(text) is called once per problem, held while
    a game / full-screen video is in front or focus mode is in a work block."""

    def __init__(self, say, cfg: dict, tr: bool = True):
        self.say, self.tr = say, tr
        c = cfg or {}
        self.hog_pct = float(c.get("cpu_hog_percent", 50))
        self.hog_min = int(c.get("cpu_hog_minutes", 5))
        self.ram_pct = float(c.get("memory_percent", 92))
        self.disk_gb = float(c.get("disk_free_gb", 10))
        self.disk_pct = float(c.get("disk_free_percent", 8))
        self.uptime = float(c.get("uptime_days", 14))
        self._stop = threading.Event()
        self._said: dict[str, float] = {}             # problem key -> when it was told
        self._held: list[str] = []
        self._hog: dict[str, int] = {}                 # program -> minutes in a row above the line
        self._ram = 0
        self._own = os.getpid()

    def start(self):
        threading.Thread(target=self._run, name="pc-health", daemon=True).start()
        return self

    def stop(self):
        self._stop.set()

    def _tell(self, key: str, every_h: float, text: str):
        if time.time() - self._said.get(key, 0) < every_h * 3600:
            return
        self._said[key] = time.time()
        log.info("pc health: %s", key)
        self._held.append(text)

    def _quiet_now(self) -> bool:
        try:
            from . import focus
            s = focus.active()
            if s is not None and s.phase == "work":
                return True
            import win32gui
            from .screen_help import ScreenHelper
            return ScreenHelper._fullscreen(win32gui.GetForegroundWindow())
        except Exception:
            return False

    def _fg_pid(self) -> int:
        try:
            import win32gui
            import win32process
            return win32process.GetWindowThreadProcessId(win32gui.GetForegroundWindow())[1]
        except Exception:
            return 0

    def _run(self):
        tick = 0
        self._stop.wait(90)                            # let start-up settle
        while not self._stop.is_set():
            try:
                self._light()
                if tick % 15 == 0:
                    self._disks()
                if tick % 360 == 0:
                    self._heavy()
            except Exception:
                log.debug("pc health check failed", exc_info=True)
            if self._held and not self._quiet_now():
                text, self._held = " ".join(self._held[:2]), self._held[2:]
                try:
                    self.say(text)
                except Exception:
                    log.debug("pc health: couldn't tell", exc_info=True)
            tick += 1
            self._stop.wait(60)

    def _light(self):
        fg = self._fg_pid()
        busy = {n: (pct, pid) for n, pct, pid in top_cpu(2.0, 4) if pct >= self.hog_pct and pid != self._own}
        for n in list(self._hog):
            if n not in busy:
                del self._hog[n]
        for n, (pct, pid) in busy.items():
            if pid == fg and self._quiet_now():         # the game you're playing: that's its job
                continue
            self._hog[n] = self._hog.get(n, 0) + 1
            if self._hog[n] >= self.hog_min:
                name = n.removesuffix(".exe")
                self._tell(f"cpu:{n}", 3, f"{name} {self.hog_min} dakikadır işlemcinin %{pct:.0f}'ini kullanıyor; "
                           f"bilgisayar yavaşlarsa sebebi bu. Kapatayım mı?" if self.tr else
                           f"{name} has used {pct:.0f}% of the CPU for {self.hog_min} minutes; if the PC feels slow, "
                           f"that's why. Shall I close it?")
        vm = psutil.virtual_memory()
        self._ram = self._ram + 1 if vm.percent >= self.ram_pct else 0
        if self._ram >= 3:
            top = top_memory(2)
            names = " ve ".join(f"{n.removesuffix('.exe')} ({mb / 1024:.1f} GB)" for n, mb in top) if self.tr else \
                " and ".join(f"{n.removesuffix('.exe')} ({mb / 1024:.1f} GB)" for n, mb in top)
            self._tell("ram", 2, f"Bellek %{vm.percent:.0f} dolu, en çok {names} kullanıyor. Birini kapatırsan "
                       f"bilgisayar rahatlar." if self.tr else
                       f"Memory is {vm.percent:.0f}% full; {names} use the most. Closing one would help.")

    def _disks(self):
        for d in disks():
            if d["free_gb"] < self.disk_gb or d["free_pct"] < self.disk_pct:
                self._tell(f"disk:{d['drive']}", 24, f"{d['drive']} diskinde sadece {d['free_gb']:.0f} GB yer kaldı. "
                           f"Temizlik yapayım mı? Geçici dosyalar ve çöp kutusuna bakarım." if self.tr else
                           f"Only {d['free_gb']:.0f} GB left on {d['drive']}. Shall I clean up? I'd look at temporary "
                           f"files and the recycle bin.")

    def _heavy(self):
        for d in disk_health():
            if d["health"].lower() not in ("healthy", "0", "?"):
                self._tell(f"smart:{d['name']}", 24, f"Dikkat: {d['name']} diski sorun bildiriyor ({d['health']}). "
                           f"Önemli dosyalarını yedekle." if self.tr else
                           f"Heads-up: the drive {d['name']} reports trouble ({d['health']}). Back up what matters.")
        if reboot_pending():
            self._tell("reboot", 24, "Windows bir güncellemeyi bitirmek için yeniden başlatma bekliyor; uygun bir "
                       "zamanda yeniden başlat." if self.tr else
                       "Windows is waiting for a restart to finish an update; restart when it suits you.")
        elif uptime_days() >= self.uptime:
            self._tell("uptime", 72, f"Bilgisayar {uptime_days():.0f} gündür hiç yeniden başlamadı; bir yeniden "
                       f"başlatma iyi gelir." if self.tr else
                       f"The PC hasn't restarted in {uptime_days():.0f} days; a restart would do it good.")


def report() -> str:
    """Everything at once, for the model to sum up."""
    from concurrent.futures import ThreadPoolExecutor
    pool = ThreadPoolExecutor(6)
    f_health = pool.submit(disk_health)
    f_temp = pool.submit(_size, Path(os.environ.get("TEMP", HOME / "AppData/Local/Temp")), 86400)
    f_rb, f_od = pool.submit(recycle_bin), pool.submit(old_downloads)
    f_mem, f_cpu = pool.submit(top_memory, 5), pool.submit(top_cpu, 1.0, 5)
    lines = [f"Checked {datetime.now():%H:%M}."]
    for d in disks():
        lines.append(f"Disk {d['drive']}: {d['free_gb']:.0f} GB free of {d['total_gb']:.0f} GB ({d['free_pct']:.0f}% free)")
    for d in f_health.result():
        lines.append(f"Drive health {d['name']} ({d['media']}): {d['health']}")
    vm = psutil.virtual_memory()
    lines.append(f"Memory: {vm.percent:.0f}% used ({vm.used / 2**30:.1f}/{vm.total / 2**30:.1f} GB). Biggest: " +
                 ", ".join(f"{n} {mb / 1024:.1f} GB" for n, mb in f_mem.result()))
    lines.append(f"CPU now: {psutil.cpu_percent(0.5):.0f}%. Busiest: " +
                 ", ".join(f"{n} {pct:.0f}%" for n, pct, _ in f_cpu.result()))
    lines.append(f"Up for {uptime_days():.1f} days; restart pending for updates: {'yes' if reboot_pending() else 'no'}")
    bat = psutil.sensors_battery()
    if bat:
        lines.append(f"Battery {bat.percent:.0f}% ({'charging' if bat.power_plugged else 'on battery'})")
    (rb, rn), (tb, tn), od = f_rb.result(), f_temp.result(), f_od.result()
    pool.shutdown(wait=False)
    lines.append(f"Could be cleaned: temporary files {gb(tb)} ({tn}), recycle bin {gb(rb)} ({rn} items), "
                 f"Downloads untouched for 90+ days {gb(sum(f.stat().st_size for f in od))} ({len(od)} big files)")
    return "\n".join(lines)
