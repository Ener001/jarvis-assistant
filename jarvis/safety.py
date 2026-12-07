"""Shell safety policy and the action audit log.

Every PowerShell command the model asks for is classified:
  block   - never runs (disk wiping, boot config, disabling Defender/firewall, download-and-execute ...)
  allow   - read-only commands that run without asking (in confirm_writes mode)
  confirm - everything else: the user approves by voice or button first

This is a guard-rail against model mistakes and prompt injection (e.g. instructions hidden
in a web page or screenshot), not a sandbox. Keep shell_mode at confirm_writes or stricter.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

BLOCK_PATTERNS = [
    r"\bformat-volume\b", r"\bformat(\.com)?\s+[a-z]:", r"\bdiskpart\b", r"\bclear-disk\b",
    r"\binitialize-disk\b", r"\bremove-partition\b", r"\bbcdedit\b", r"\bbcdboot\b",
    r"\bvssadmin\b.*\bdelete\b", r"\bwbadmin\b.*\bdelete\b", r"\bcipher\b.*\s/w",
    r"\breg(\.exe)?\s+delete\s+hklm", r"remove-item\b.*hklm:",
    r"(remove-item|\brm\b|\bdel\b|\berase\b|\brd\b|\brmdir\b|\bri\b).*\s['\"]?[a-z]:\\?['\"]?(\s|$)",   # drive roots
    r"(remove-item|\brm\b|\bdel\b|\berase\b|\brd\b|\brmdir\b|\bri\b).*\\(windows|system32|program files)",
    r"set-mppreference\b.*-disable", r"add-mppreference\b.*-exclusion",
    r"netsh\b.*firewall\b.*\boff\b", r"set-netfirewallprofile\b.*-enabled\s+(false|0)",
    r"set-executionpolicy\b.*(unrestricted|bypass)",
    r"(iex|invoke-expression)\b.*(iwr|irm|invoke-webrequest|invoke-restmethod|downloadstring|webclient)",
    r"(iwr|irm|invoke-webrequest|invoke-restmethod|downloadstring)\b.*\|\s*(iex|invoke-expression)",
    r"-encodedcommand\b|\s-enc\s", r"\bnet\s+user\b.*\s/add", r"\bnet\s+localgroup\s+administrators\b.*\s/add",
    r"\bschtasks\b.*\s/create", r"\bwevtutil\s+cl\b", r"clear-eventlog",
]

# First word of each pipeline segment; matching segments are considered read-only.
READONLY_VERBS = re.compile(
    r"^(get|test|select|where|sort|measure|format|group|compare|convertto|convertfrom|resolve|"
    r"split|join|find|search|show)-\w+$"
)
READONLY_COMMANDS = {
    "dir", "ls", "gci", "cat", "type", "gc", "pwd", "whoami", "hostname", "ipconfig", "systeminfo", "tasklist",
    "where", "where.exe", "ping", "nslookup", "echo", "write-output", "out-string", "out-host", "ver", "date",
    "gps", "gsv", "sls", "select-string", "measure", "sort", "select", "fl", "ft", "%", "?", "foreach-object",
    "where-object", "driverquery", "getmac", "netstat", "wmic", "winver", "tree",
}
_WRITEY = re.compile(r"(>|>>|\bset-|\bnew-|\bremove-|\bstop-|\bstart-|\brestart-|\binvoke-|\bkill\b|&|\$\(|"
                     r"\bcopy|\bmove|\brename|\bdel\b|\brm\b|/release|/renew|/flushdns|\bcall\b)", re.I)


def classify(command: str, mode: str, extra_blocked: list[str] | None = None) -> str:
    cmd = command.strip()
    low = cmd.lower()
    for pat in BLOCK_PATTERNS + list(extra_blocked or []):
        if re.search(pat, low, re.I):
            return "block"
    if mode == "auto":
        return "allow"
    if mode == "confirm_all":
        return "confirm"
    # confirm_writes: allow only obviously read-only pipelines
    if _WRITEY.search(low.replace("->", "")):
        return "confirm"
    for segment in re.split(r"[|;\n]|&&|\|\|", low):
        words = segment.strip().split()
        if not words:
            continue
        verb = words[0]
        if verb.startswith("$"):        # variable assignment / expression
            return "confirm"
        if not (READONLY_VERBS.match(verb) or verb in READONLY_COMMANDS):
            return "confirm"
    return "allow"


class AuditLog:
    def __init__(self, path: Path, enabled: bool = True):
        self.path, self.enabled = path, enabled

    def write(self, **record):
        if not self.enabled:
            return
        record = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **record}
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
