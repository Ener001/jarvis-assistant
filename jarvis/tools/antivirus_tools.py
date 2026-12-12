"""Tools: Kav as an antivirus helper (Microsoft Defender does the detecting; see jarvis/antivirus.py)."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import psutil

from .. import antivirus as av
from . import ToolError, registry


def _find(path_or_name: str) -> str:
    p = Path(os.path.expandvars(os.path.expanduser(path_or_name.strip().strip('"'))))
    if p.is_file():
        return str(p)
    key = path_or_name.lower().removesuffix(".exe")
    for proc in psutil.process_iter(["name", "exe"]):
        try:
            if proc.info["exe"] and key in (proc.info["name"] or "").lower():
                return proc.info["exe"]
        except psutil.Error:
            continue
    raise ToolError(f"Couldn't find {path_or_name!r} (give the file's full path, or the name of a running program; "
                    "search_files can find it).")


@registry.tool(
    "antivirus",
    "Kav's antivirus help, on Microsoft Defender. Use it when the user asks 'is this safe / is my PC infected / scan "
    "this'. Actions: 'status' (protection on? up to date? other antivirus installed?), 'threats' (what Defender has "
    "found, with what each threat does), 'scan' (scan one file or folder now: path), 'check' (a program, by path or "
    "the name of a running one: Defender scan + digital signature + where it came from -> verdict), 'running' (audit "
    "running programs that aren't signed and live outside Windows/Program Files), 'quick_scan' (start a full quick "
    "scan in the background). Be accurate: call something DANGEROUS only when the result says so (a Defender "
    "detection or a tampered signature) and explain why in plain words; 'suspicious' notes are just worth a look, "
    "say so calmly; never scare the user about normal programs.",
    {"action": {"type": "string", "enum": ["status", "threats", "scan", "check", "running", "quick_scan"]},
     "path": {"type": "string", "description": "scan / check: a file or folder path, or a running program's name"}},
    ["action"])
def antivirus(ctx, action: str, path: str = "") -> str:
    if action == "status":
        s = av.status()
        lines = [f"Microsoft Defender service: {'on' if s.get('AMServiceEnabled') else 'off'}",
                 f"Defender real-time protection: {'on' if s.get('RealTimeProtectionEnabled') else 'off'}",
                 f"Virus definitions: {s.get('AntivirusSignatureAge', '?')} day(s) old",
                 f"Tamper protection: {'on' if s.get('IsTamperProtected') else 'off'}",
                 "Antivirus products registered: " + (", ".join(s.get("products") or []) or "none")]
        others = [x for x in s.get("products") or [] if "defender" not in x.lower()]
        if not s.get("RealTimeProtectionEnabled"):
            lines.append("Note: " + (f"{', '.join(others)} is the active antivirus, so Defender's real-time protection "
                                     "is off on purpose (normal). Kav's scans still use Defender on demand." if others
                                     else "nothing is protecting the PC in real time! Turn it on in Windows Security."))
        return "\n".join(lines)
    if action == "threats":
        ds = av.detections()
        if not ds:
            return "Microsoft Defender has no threats on record."
        return "\n".join("- " + av.describe(d) for d in ds[:10])
    if action == "scan":
        if not path.strip():
            raise ToolError("Which file or folder?")
        p = os.path.expandvars(os.path.expanduser(path.strip().strip('"')))
        if not os.path.exists(p):
            raise ToolError(f"{p} doesn't exist.")
        found, res = av.scan_file(p, timeout=900)
        if found is None:
            raise ToolError(f"Couldn't scan: {res}")
        return f"DANGEROUS: Defender found {res} in {p}. Don't open it; delete it or let Defender quarantine it." \
            if found else f"Scanned {p}: no threats found."
    if action == "check":
        if not path.strip():
            raise ToolError("Which program?")
        r = av.check_program(_find(path))
        out = [f"{r['path']} ({r['size'] / 2**20:.1f} MB, modified {r['modified']:%Y-%m-%d})",
               f"Verdict: {r['verdict'].upper()}",
               f"Defender scan: {r['defender']}",
               f"Digital signature: {r['signature']}" + (f" (by {r['signer']})" if r['signer'] else "")]
        out += [f"WHY DANGEROUS: {x}" for x in r["reasons"]] + [f"note: {x}" for x in r["notes"]]
        return "\n".join(out)
    if action == "running":
        rows = av.running_programs()
        if not rows:
            return "Every running program outside Windows / Program Files is validly signed. Nothing stands out."
        return ("Running programs that aren't validly signed and live outside the system folders (worth a look, NOT "
                "proof of malware; use action 'check' on one for a verdict):\n" +
                "\n".join(f"- {r['name']} (pid {r['pid']}): {r['path']} [signature {r['sig']}"
                          + (f", {r['net']} network connections" if r.get("net") else "") + "]" for r in rows[:25]))
    if action == "quick_scan":
        if not av.MPCMD.exists():
            raise ToolError("Microsoft Defender's scanner isn't available.")
        subprocess.Popen([str(av.MPCMD), "-Scan", "-ScanType", "1"], creationflags=getattr(subprocess,
                                                                                          "CREATE_NO_WINDOW", 0))
        return ("Quick scan started in the background (a few minutes). If it finds something, I'll warn you right away.")
    raise ToolError(f"Unknown action {action}")
