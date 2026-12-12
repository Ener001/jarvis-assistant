"""Finding files: by name, type, date and the words inside them, and the files opened lately.

Uses the Windows Search index (fast, also searches inside documents). When the index isn't available it walks
the user's folders by name instead (slower, names only).
"""
from __future__ import annotations

import fnmatch
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import ToolError, registry

log = logging.getLogger(__name__)

KINDS = {   # what the user says -> extensions
    "pdf": [".pdf"],
    "document": [".pdf", ".doc", ".docx", ".odt", ".rtf", ".txt", ".md", ".pages"],
    "spreadsheet": [".xls", ".xlsx", ".xlsm", ".csv", ".ods"],
    "presentation": [".ppt", ".pptx", ".odp", ".key"],
    "image": [".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".bmp", ".tif", ".tiff", ".svg"],
    "video": [".mp4", ".mov", ".mkv", ".avi", ".webm", ".wmv", ".m4v"],
    "audio": [".mp3", ".wav", ".m4a", ".flac", ".ogg", ".aac", ".opus"],
    "archive": [".zip", ".rar", ".7z", ".tar", ".gz"],
    "code": [".py", ".js", ".ts", ".html", ".css", ".json", ".java", ".cs", ".cpp", ".c", ".go", ".rs"],
    "installer": [".exe", ".msi"],
}
_SKIP_DIRS = {"appdata", "node_modules", ".git", "$recycle.bin", "__pycache__", ".venv", "venv", ".cache",
              "windows", "program files", "program files (x86)", "programdata"}
_NOISE = ("\\appdata\\", "\\anaconda3\\", "\\miniconda3\\", "\\site-packages\\", "\\node_modules\\",
          "\\.git\\", "\\venvs\\", "\\.venv\\", "\\__pycache__\\", "\\$recycle.bin\\")
_EXEC_EXT = {".exe", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".msi", ".scr", ".com", ".lnk", ".reg", ".hta"}


def _q(s: str) -> str:
    return s.replace("'", "''")


def _useful(path: str) -> bool:
    low = path.lower()
    return not any(n in low for n in _NOISE) and not os.path.basename(low).startswith("~$")


def _when(days: float | None, after: str, before: str) -> tuple[datetime | None, datetime | None]:
    lo = datetime.now() - timedelta(days=float(days)) if days else None
    hi = None
    try:
        if after:
            lo = datetime.fromisoformat(after.strip())
        if before:
            hi = datetime.fromisoformat(before.strip())
    except ValueError as e:
        raise ToolError(f"Dates look like 2026-12-01: {e}")
    return lo, hi


def _index_search(roots: list[Path], name: str, exts: list[str], content: str, lo, hi, limit: int) -> list[dict]:
    import pythoncom
    import win32com.client
    pythoncom.CoInitialize()
    try:
        conn = win32com.client.Dispatch("ADODB.Connection")
        conn.Open("Provider=Search.CollatorDSO;Extended Properties='Application=Windows';")
        where = ["(" + " OR ".join(f"SCOPE='file:{_q(str(r).replace(chr(92), '/'))}'" for r in roots) + ")"]
        for w in name.split():
            if any(c in w for c in "*?"):
                where.append(f"System.FileName LIKE '{_q(w.replace('*', '%').replace('?', '_'))}'")
            else:
                where.append(f"System.FileName LIKE '%{_q(w)}%'")
        if exts:
            where.append("(" + " OR ".join(f"System.FileExtension='{_q(e)}'" for e in exts) + ")")
        words = [w.replace('"', "") for w in content.split() if w.replace('"', "")]
        if words:
            where.append("CONTAINS(*, '" + _q(" AND ".join(f'"{w}"' for w in words)) + "')")
        stamp = lambda d: d.astimezone().astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")   # noqa: E731 (index is UTC)
        if lo:
            where.append(f"(System.DateModified >= '{stamp(lo)}' OR System.DateCreated >= '{stamp(lo)}')")
        if hi:
            where.append(f"System.DateModified <= '{stamp(hi)}'")
        where.append("System.FileAttributes <> 2")           # not hidden
        sql = (f"SELECT TOP {int(limit) * 4} System.ItemPathDisplay, System.DateModified, System.Size, "
               f"System.ItemType FROM SYSTEMINDEX WHERE {' AND '.join(where)} ORDER BY System.DateModified DESC")
        rs = win32com.client.Dispatch("ADODB.Recordset")
        rs.Open(sql, conn)
        out = []
        while not rs.EOF:
            path, mod, size = rs.Fields.Item(0).Value, rs.Fields.Item(1).Value, rs.Fields.Item(2).Value
            if path and _useful(path) and len(out) < limit:
                out.append({"path": path, "size": int(size or 0),
                            "mtime": datetime.fromtimestamp(mod.timestamp()) if mod else None})
            rs.MoveNext()
        rs.Close()
        conn.Close()
        return out
    finally:
        pythoncom.CoUninitialize()


def _walk_search(roots: list[Path], name: str, exts: list[str], lo, hi, limit: int) -> list[dict]:
    glob = name if any(c in name for c in "*?[") else None
    words = name.lower().split()
    hits, deadline = [], time.monotonic() + 8
    for r in roots:
        if not r.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(r):
            dirnames[:] = [d for d in dirnames if d.lower() not in _SKIP_DIRS and not d.startswith(".")]
            for n in filenames:
                low = n.lower()
                if glob and not fnmatch.fnmatch(low, glob.lower()):
                    continue
                if not glob and not all(w in low for w in words):
                    continue
                if (exts and Path(low).suffix not in exts) or low.startswith("~$"):
                    continue
                p = Path(dirpath) / n
                try:
                    st = p.stat()
                except OSError:
                    continue
                m = datetime.fromtimestamp(max(st.st_mtime, st.st_ctime))
                if (lo and m < lo) or (hi and m > hi):
                    continue
                hits.append({"path": str(p), "size": st.st_size, "mtime": m})
            if time.monotonic() > deadline:
                break
    hits.sort(key=lambda h: h["mtime"], reverse=True)
    return hits[:limit]


def _fmt(h: dict) -> str:
    size = h["size"]
    s = f"{size / 2**20:.1f} MB" if size >= 2**20 else f"{max(1, size // 1024)} KB"
    m = f", {h['mtime']:%Y-%m-%d %H:%M}" if h.get("mtime") else ""
    return f"{h['path']}  ({s}{m})"


@registry.tool(
    "search_files",
    "Find the user's files: by name, by type, by when they were made or changed, and by words INSIDE documents "
    "('geçen hafta indirdiğim PDF', 'the Excel about the budget', 'photos from yesterday', 'the contract that "
    "mentions Rotterdam'). Searches the user's folders (Desktop, Documents, Downloads, Pictures, OneDrive…) with "
    "the Windows Search index; newest first. open=true opens the best match right away (when the user said "
    "'open/aç'); otherwise list the matches and ask which. For 'the file I just had open' use recent_files.",
    {"name": {"type": "string", "description": "Words in the file name, or a glob like 'fatura*'. Optional."},
     "kind": {"type": "string", "enum": ["any"] + list(KINDS)},
     "extension": {"type": "string", "description": "Optional exact extension, e.g. '.docx'"},
     "content": {"type": "string", "description": "Optional words that appear inside the file"},
     "days": {"type": "number", "description": "Only files changed/created in the last N days (yesterday = 2, "
                                               "last week = 7)"},
     "after": {"type": "string", "description": "Optional ISO date: changed on/after"},
     "before": {"type": "string", "description": "Optional ISO date: changed before"},
     "folder": {"type": "string", "description": "Optional: only this folder ('Downloads', or a full path)"},
     "open": {"type": "boolean", "description": "Open the newest match with its default program"},
     "max_results": {"type": "integer"}},
    [])
def search_files(ctx, name: str = "", kind: str = "any", extension: str = "", content: str = "",
                 days: float = 0, after: str = "", before: str = "", folder: str = "", open: bool = False,
                 max_results: int = 15) -> str:
    home = Path.home()
    if folder:
        f = Path(os.path.expandvars(os.path.expanduser(folder)))
        if not f.is_absolute():
            cands = [home / folder, home / "OneDrive" / folder, home / folder.capitalize()]
            f = next((c for c in cands if c.exists()), cands[0])
        roots = [f]
    else:
        roots = [home]
    exts = list(KINDS.get(kind, []))
    if extension:
        exts = ["." + extension.strip().lstrip(".").lower()]
    if not (name.strip() or exts or content.strip() or days or after or before):
        raise ToolError("Say something to look for: a name, a type, words inside or a date.")
    lo, hi = _when(days, after, before)
    limit = max(1, min(int(max_results or 15), 50))
    try:
        hits, how = _index_search(roots, name.strip(), exts, content.strip(), lo, hi, limit), "index"
    except Exception as e:
        log.info("Windows Search index unavailable (%s); walking folders", e)
        if content.strip():
            raise ToolError("Searching inside files needs the Windows Search index, which isn't available.")
        hits, how = _walk_search(roots, name.strip(), exts, lo, hi, limit), "walk"
    if not hits and how == "index" and not content.strip() and name.strip():   # not indexed (yet): look by name
        hits, how = _walk_search(roots if folder else [home / d for d in ("Desktop", "Documents", "Downloads",
                                 "Pictures", "Videos", "Music", "OneDrive")], name.strip(), exts, lo, hi, limit), "walk"
    if not hits:
        return "No matching files."
    if open:
        p = hits[0]["path"]
        if Path(p).suffix.lower() in _EXEC_EXT:
            return "Newest match is a program, not opening it without asking:\n" + _fmt(hits[0])
        os.startfile(p)
        rest = "\n".join(_fmt(h) for h in hits[1:5])
        return f"Opened {p}" + (f"\nOther matches:\n{rest}" if rest else "")
    log.debug("search_files via %s: %d hits", how, len(hits))
    return "\n".join(_fmt(h) for h in hits)


@registry.tool(
    "recent_files",
    "The files the user opened most recently on this PC (Windows' Recent list), newest first. For 'the document "
    "I was working on', 'son açtığım dosya', 'reopen the Excel from this morning'. open=true opens the newest one "
    "that matches.",
    {"name": {"type": "string", "description": "Optional words in the name"},
     "kind": {"type": "string", "enum": ["any"] + list(KINDS)},
     "open": {"type": "boolean"},
     "max_results": {"type": "integer"}},
    [])
def recent_files(ctx, name: str = "", kind: str = "any", open: bool = False, max_results: int = 15) -> str:
    import pythoncom
    import win32com.client
    rec = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Recent"
    links = sorted(rec.glob("*.lnk"), key=lambda p: p.stat().st_mtime, reverse=True)[:300]
    exts, words = KINDS.get(kind, []), name.lower().split()
    out = []
    pythoncom.CoInitialize()
    try:
        shell = win32com.client.Dispatch("WScript.Shell")
        for ln in links:
            try:
                target = shell.CreateShortcut(str(ln)).TargetPath
            except Exception:
                continue
            if not target or not os.path.isfile(target):
                continue
            low = os.path.basename(target).lower()
            if words and not all(w in low for w in words):
                continue
            if exts and Path(low).suffix not in exts:
                continue
            st = os.stat(target)
            out.append({"path": target, "size": st.st_size, "mtime": datetime.fromtimestamp(ln.stat().st_mtime)})
            if len(out) >= max(1, min(int(max_results or 15), 50)):
                break
    finally:
        pythoncom.CoUninitialize()
    if not out:
        return "No recent files match."
    if open:
        if Path(out[0]["path"]).suffix.lower() in _EXEC_EXT:
            return "That's a program; not opening it without asking:\n" + _fmt(out[0])
        os.startfile(out[0]["path"])
        return f"Opened {out[0]['path']}"
    return "Opened most recently (time = when it was opened):\n" + "\n".join(_fmt(h) for h in out)
