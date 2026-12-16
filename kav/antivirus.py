"""Kav as an antivirus helper, on top of Microsoft Defender (which does the actual detecting).

Kav only raises the alarm for REAL threats: something Defender detected (with its name, severity and what that kind
of malware does), or a program whose digital signature has been tampered with. Things that are merely unusual
(unsigned, running from a temp folder) are shown when the user asks, labelled as "worth a look", never as an alarm.

- A watcher checks Defender's detections every minute and scans new programs / archives / scripts in Downloads as
  they arrive, and tells the user (spoken + HUD + phone) only when something is actually found.
- Tools: status, recent threats, scan a file, check a program, audit running programs, start a quick scan.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)
_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MPCMD = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Windows Defender" / "MpCmdRun.exe"
RISKY_EXT = {".exe", ".msi", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".jse", ".wsf", ".scr", ".com", ".hta", ".lnk",
             ".zip", ".rar", ".7z", ".iso", ".img", ".dll", ".jar", ".docm", ".xlsm", ".pptm", ".apk"}

SEVERITY = {0: "unknown", 1: "low", 2: "moderate", 4: "high", 5: "severe"}
CATEGORY = {1: "adware", 2: "spyware", 3: "password stealer", 4: "trojan downloader", 5: "worm", 6: "backdoor",
            7: "remote access trojan", 8: "trojan", 9: "email flooder", 10: "keylogger", 11: "dialer",
            12: "monitoring software", 13: "browser modifier", 19: "joke program", 21: "software bundler",
            23: "settings modifier", 24: "toolbar", 25: "remote control software", 27: "potentially unwanted app",
            30: "exploit", 32: "malware creation tool", 34: "hack tool", 37: "trojan dropper", 40: "trojan proxy",
            42: "virus", 46: "suspicious behaviour", 47: "vulnerability", 50: "ransomware"}
WHAT_IT_DOES = {   # plain words: why it's dangerous
    "password stealer": "steals saved passwords, browser cookies and logins",
    "trojan downloader": "secretly downloads and installs more malware",
    "worm": "spreads itself to other PCs and drives",
    "backdoor": "opens a hidden way in so someone can control the PC remotely",
    "remote access trojan": "lets an attacker see the screen, files and webcam and control the PC",
    "trojan": "hides inside something that looks harmless and does damage in the background",
    "keylogger": "records everything typed, including passwords",
    "spyware": "watches what you do and sends it away",
    "ransomware": "encrypts your files and demands money to unlock them",
    "virus": "infects other files and programs",
    "trojan dropper": "installs other malware hidden inside it",
    "exploit": "attacks a security hole to take over a program or the PC",
    "trojan proxy": "uses your PC to relay someone else's traffic",
    "hack tool": "a tool used for attacking or cracking (sometimes legitimate, often bundled with malware)",
    "adware": "floods you with ads and may track browsing",
    "potentially unwanted app": "unwanted software: bundled installers, fake optimizers, ad injectors",
    "browser modifier": "changes the browser's homepage / search without asking",
    "monitoring software": "records activity on the PC",
    "remote control software": "allows remote control of the PC (dangerous if you didn't install it)",
}


def _ps(script: str, timeout: float = 60) -> str:
    r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
                        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8\n" + script],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                       creationflags=_NOWIN)
    return r.stdout.strip()


def _json(out: str):
    if not out:
        return []
    try:
        d = json.loads(out)
    except ValueError:
        return []
    return d if isinstance(d, list) else [d]


def _ps_date(v) -> datetime | None:
    m = re.search(r"/Date\((\d+)", str(v or ""))
    if m:
        return datetime.fromtimestamp(int(m.group(1)) / 1000)
    try:
        return datetime.fromisoformat(str(v)[:19])
    except ValueError:
        return None


# ---------------------------------------------------------------- Defender status / detections
def status() -> dict:
    s = _json(_ps("Get-MpComputerStatus | Select-Object AMServiceEnabled,AntivirusEnabled,RealTimeProtectionEnabled,"
                  "BehaviorMonitorEnabled,IsTamperProtected,AntivirusSignatureAge,AntivirusSignatureLastUpdated,"
                  "QuickScanEndTime,FullScanEndTime | ConvertTo-Json -Compress"))
    s = s[0] if s else {}
    others = _json(_ps("Get-CimInstance -Namespace root/SecurityCenter2 -ClassName AntiVirusProduct | "
                       "Select-Object displayName,productState | ConvertTo-Json -Compress"))
    s["products"] = [o.get("displayName") for o in others if o.get("displayName")]
    return s


def detections() -> list[dict]:
    """Defender's detections, newest first: name, severity, category, files, what happened."""
    out = _ps(r"""
$t = @{}; Get-MpThreat | % { $t[[string]$_.ThreatID] = $_ }
Get-MpThreatDetection | Sort-Object InitialDetectionTime -Descending | Select-Object -First 30 | % {
  $th = $t[[string]$_.ThreatID]
  [pscustomobject]@{id=[string]$_.DetectionID; threat=$th.ThreatName; severity=[int]$th.SeverityID;
    category=[int]$th.CategoryID; active=[bool]$th.IsActive; files=@($_.Resources); process=$_.ProcessName;
    when=$_.InitialDetectionTime; done=[bool]$_.ActionSuccess; action=[int]$_.CleaningActionID;
    status=[int]$_.ThreatStatusID; user=$_.DomainUser}
} | ConvertTo-Json -Compress -Depth 3
""")
    rows = []
    for d in _json(out):
        cat = CATEGORY.get(d.get("category"), "malware")
        d["category_name"] = cat
        d["severity_name"] = SEVERITY.get(d.get("severity"), "unknown")
        d["what"] = WHAT_IT_DOES.get(cat, "")
        d["when"] = _ps_date(d.get("when"))
        d["files"] = [re.sub(r"^\w+:_", "", f) for f in (d.get("files") or [])]
        rows.append(d)
    return rows


def describe(d: dict) -> str:
    when = d["when"].strftime("%Y-%m-%d %H:%M") if d.get("when") else "?"
    state = ("removed / quarantined" if d.get("done") else "NOT removed - still there") if not d.get("active") \
        else "ACTIVE (still on the PC)"
    files = ", ".join(d["files"][:3]) if d.get("files") else "?"
    return (f"{d.get('threat') or 'unknown threat'} – {d['severity_name']} {d['category_name']}"
            + (f" ({d['what']})" if d.get("what") else "") + f". Found {when} in {files}"
            + (f", started by {d['process']}" if d.get("process") and d["process"] != "Unknown" else "")
            + f". Status: {state}.")


# ---------------------------------------------------------------- scanning / checking
def scan_file(path: str, timeout: float = 180) -> tuple[bool | None, str]:
    """(found, threat name or message). found None = couldn't scan."""
    if not MPCMD.exists():
        return None, "Microsoft Defender's scanner isn't available."
    try:
        r = subprocess.run([str(MPCMD), "-Scan", "-ScanType", "3", "-File", path, "-DisableRemediation"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                           creationflags=_NOWIN)
    except subprocess.TimeoutExpired:
        return None, "The scan took too long."
    out = r.stdout or ""
    names = re.findall(r"Threat\s*:\s*(.+)", out)
    if names or r.returncode == 2:
        return True, ", ".join(dict.fromkeys(n.strip() for n in names)) or "a threat"
    if "found no threats" in out.lower() or r.returncode == 0:
        return False, "no threats"
    return None, (out.strip().splitlines() or ["scan failed"])[-1][:200]


def signature(path: str) -> dict:
    p = path.replace("'", "''")
    d = _json(_ps(f"$s = Get-AuthenticodeSignature -LiteralPath '{p}'; [pscustomobject]@{{status=[string]$s.Status;"
                  f"signer=$s.SignerCertificate.Subject; issuer=$s.SignerCertificate.Issuer}} | ConvertTo-Json -Compress",
                  timeout=30))
    return d[0] if d else {"status": "Unknown"}


def downloaded_from(path: str) -> str:
    try:
        with open(path + ":Zone.Identifier", encoding="utf-8", errors="replace") as f:
            z = f.read()
    except OSError:
        return ""
    m = re.search(r"HostUrl=(\S+)", z) or re.search(r"ReferrerUrl=(\S+)", z)
    return m.group(1) if m else "the internet"


def _signer_name(subject: str | None) -> str:
    m = re.search(r"CN=\"?([^,\"]+)", subject or "")
    return m.group(1) if m else (subject or "")


def check_program(path: str) -> dict:
    """Everything worth knowing about one file, with a verdict: dangerous / suspicious / ok."""
    p = Path(path)
    st = p.stat()
    found, threat = scan_file(str(p))
    sig = signature(str(p)) if p.suffix.lower() in {".exe", ".dll", ".msi", ".ps1", ".sys", ".scr", ".cab"} else {}
    src = downloaded_from(str(p))
    low = str(p).lower()
    reasons, notes = [], []
    if found:
        reasons.append(f"Microsoft Defender detects it as {threat}")
    if sig.get("status") == "HashMismatch":
        reasons.append("its digital signature is broken: the file was changed after it was signed (tampered)")
    if sig.get("status") == "NotTrusted":
        notes.append("signed with a certificate Windows doesn't trust")
    if sig and sig.get("status") == "NotSigned":
        notes.append("not digitally signed (common for small tools, but malware usually is too)")
    if any(x in low for x in ("\\appdata\\local\\temp\\", "\\windows\\temp\\", "\\$recycle.bin\\")):
        notes.append("it lives in a temporary folder")
    elif "\\appdata\\" in low and p.suffix.lower() == ".exe":
        notes.append("it runs from AppData (normal for some apps like Discord, also a favourite malware spot)")
    if re.search(r"\.(pdf|docx?|xlsx?|jpg|png|mp4|txt)\.(exe|scr|com|bat|js|vbs)$", low):
        reasons.append("it pretends to be a document or picture (double extension) but is a program")
    if src:
        notes.append(f"downloaded from {src}")
    verdict = "dangerous" if reasons else ("suspicious" if len(notes) >= 2 and sig.get("status") != "Valid" else "ok")
    return {"path": str(p), "size": st.st_size, "modified": datetime.fromtimestamp(st.st_mtime),
            "defender": threat if found else ("no threats" if found is False else threat), "detected": bool(found),
            "signature": sig.get("status", "n/a"), "signer": _signer_name(sig.get("signer")), "source": src,
            "verdict": verdict, "reasons": reasons, "notes": notes}


def running_programs() -> list[dict]:
    """Running programs outside Windows / Program Files that aren't validly signed, with network use."""
    out = _ps(r"""
$conns = @{}; Get-NetTCPConnection -State Established -ErrorAction SilentlyContinue | % { $conns[[int]$_.OwningProcess] = 1 + [int]$conns[[int]$_.OwningProcess] }
$seen = @{}
Get-Process | ? { $_.Path } | % {
  $p = $_.Path
  if ($seen.ContainsKey($p)) { return }; $seen[$p] = 1
  if ($p -like "$env:windir\*" -or $p -like "$env:ProgramFiles\*" -or $p -like "${env:ProgramFiles(x86)}\*") { return }
  $s = Get-AuthenticodeSignature -LiteralPath $p
  if ($s.Status -eq 'Valid') { return }
  [pscustomobject]@{name=$_.ProcessName; pid=$_.Id; path=$p; sig=[string]$s.Status; net=[int]$conns[$_.Id]}
} | ConvertTo-Json -Compress
""", timeout=120)
    return _json(out)


# ---------------------------------------------------------------- the watcher
class Watcher:
    """Tells the user about real threats only: new Defender detections, and new downloads Defender flags."""

    def __init__(self, alert, watch_downloads: bool = True, interval: float = 60):
        self.alert, self.watch_downloads, self.interval = alert, watch_downloads, interval
        self.seen: set[str] = set()
        self.started = datetime.now()
        self.downloads = Path.home() / "Downloads"
        self._files: dict[str, tuple[float, int]] = {}
        self._stop = threading.Event()

    def start(self):
        threading.Thread(target=self._run, name="antivirus", daemon=True).start()

    def stop(self):
        self._stop.set()

    def _run(self):
        try:
            for d in detections():                 # what was already known before Kav started isn't news
                self.seen.add(d.get("id", ""))
        except Exception:
            log.debug("defender history unavailable", exc_info=True)
        if self.watch_downloads and self.downloads.exists():
            self._files = {str(p): (p.stat().st_mtime, p.stat().st_size) for p in self.downloads.iterdir()
                           if p.is_file()}
        last_det = time.monotonic()
        log.info("antivirus watcher on (downloads: %s)", self.watch_downloads)
        while not self._stop.wait(10):
            try:
                if self.watch_downloads:
                    self._check_downloads()
                if time.monotonic() - last_det >= self.interval:
                    last_det = time.monotonic()
                    self._check_detections()
            except Exception:
                log.exception("antivirus check failed")

    def _check_detections(self):
        for d in detections():
            if d.get("id") in self.seen:
                continue
            self.seen.add(d.get("id"))
            log.warning("defender detection: %s", d.get("threat"))
            self.alert(d.get("threat") or "threat", describe(d), d)

    def _check_downloads(self):
        now = {}
        for p in self.downloads.iterdir():
            try:
                if p.is_file():
                    st = p.stat()
                    now[str(p)] = (st.st_mtime, st.st_size)
            except OSError:
                continue
        for path, (mt, size) in now.items():
            old = self._files.get(path)
            if old == (mt, size) or Path(path).suffix.lower() not in RISKY_EXT:
                continue
            if path.endswith((".crdownload", ".part", ".tmp")) or time.time() - mt < 4:
                now[path] = old or (0, 0)                 # still downloading: look again next round
                continue
            found, threat = scan_file(path)
            log.info("antivirus: scanned new download %s: %s", Path(path).name, threat)
            if found:
                info = check_program(path)
                self.alert(threat, f"The file you just downloaded, {Path(path).name}, is {threat} according to "
                                   f"Microsoft Defender. Don't open it; delete it."
                           + (f" It came from {info['source']}." if info.get("source") else ""), {"files": [path]})
        self._files = now
