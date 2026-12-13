"""Second brain: everything you wrote and kept, searchable by Kav. Documents in your folders (text, Word, Excel,
PowerPoint, PDF when pypdf is installed, notes, HTML), Kav's meeting notes and knowledge notes, and the WhatsApp
messages Kav saw, cut into passages in a local full-text index (data/brain.db, SQLite FTS5). Nothing leaves the
PC while indexing; a search hands the best passages to the model, which asks in several words and languages.

Skipped: cloud-only OneDrive files (never downloaded for this), program / system folders, code repositories,
big files, and names that look like secrets (passwords, keys, recovery codes).
"""
from __future__ import annotations

import html
import json
import logging
import os
import re
import sqlite3
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path

from .config import ROOT_DIR

log = logging.getLogger(__name__)
DB = ROOT_DIR / "data" / "brain.db"
EXTRA = ROOT_DIR / "data" / "brain_folders.json"
HOME = Path(os.path.expanduser("~"))
TEXT_EXT = {".txt", ".md", ".csv", ".json", ".html", ".htm", ".rtf", ".xml", ".eml", ".srt", ".vtt"}
ZIP_EXT = {".docx", ".pptx", ".xlsx", ".odt"}
SKIP_DIRS = {"node_modules", ".git", "__pycache__", "venv", ".venv", "venvs", "appdata", "$recycle.bin", "windows",
             "program files", "program files (x86)", ".cache", "site-packages", "build", "dist", ".gradle", ".idea"}
SECRET = re.compile(r"pass(word)?|wachtwoord|şifre|sifre|parola|secret|token|recovery|herstel|\.env$|\.kdbx$|"
                    r"private.?key|id_rsa|seed|wallet|pincode", re.I)
MAX_BYTES = 15 * 2**20
CHUNK, OVERLAP = 900, 150
_CLOUD_ONLY = 0x400000 | 0x40000 | 0x1000       # recall on data access / on open / offline
_local = threading.local()


def _db() -> sqlite3.Connection:
    c = getattr(_local, "c", None)
    if c is None:
        DB.parent.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(DB, timeout=30)
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("CREATE TABLE IF NOT EXISTS docs (path TEXT PRIMARY KEY, mtime REAL, kind TEXT, title TEXT, "
                  "chunks INTEGER)")
        c.execute("CREATE VIRTUAL TABLE IF NOT EXISTS passages USING fts5(text, title, path UNINDEXED, "
                  "n UNINDEXED, tokenize='trigram')")
        _local.c = c
    return c


def folders() -> list[Path]:
    base = [HOME / "Documents", HOME / "Desktop", HOME / "Downloads", HOME / "OneDrive" / "Documents",
            HOME / "OneDrive" / "Documenten", HOME / "OneDrive" / "Desktop", HOME / "OneDrive" / "Bureaublad"]
    try:
        base += [Path(p) for p in json.loads(EXTRA.read_text(encoding="utf-8"))]
    except (OSError, ValueError):
        pass
    seen, out = set(), []
    for p in base:
        try:
            r = p.resolve()
        except OSError:
            continue
        if r.exists() and str(r).lower() not in seen:
            seen.add(str(r).lower())
            out.append(r)
    return out


def set_folder(path: str, add: bool) -> list[str]:
    try:
        cur = json.loads(EXTRA.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cur = []
    p = str(Path(os.path.expandvars(os.path.expanduser(path))).resolve())
    cur = [x for x in cur if x.lower() != p.lower()] + ([p] if add else [])
    EXTRA.parent.mkdir(parents=True, exist_ok=True)
    EXTRA.write_text(json.dumps(cur, indent=1), encoding="utf-8")
    return cur


# ---------------------------------------------------------------- text out of files
def _xml_text(data: bytes, tags=("w:t", "a:t", "t", "text:p", "text:span")) -> str:
    s = data.decode("utf-8", "ignore")
    s = re.sub(r"</(w:p|a:p|text:p|row)>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    return html.unescape(re.sub(r"[ \t]+", " ", s))


def extract(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in TEXT_EXT:
        raw = path.read_bytes()[:MAX_BYTES]
        for enc in ("utf-8", "utf-16", "cp1254", "cp1252"):
            try:
                t = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            t = raw.decode("utf-8", "ignore")
        if ext in (".html", ".htm", ".xml"):
            t = html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(script|style).*?</\1>", " ", t)))
        elif ext == ".rtf":
            t = re.sub(r"\\[a-z]+-?\d* ?|[{}]", " ", t)
        return t
    if ext in ZIP_EXT:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            if ext == ".docx":
                parts = [n for n in names if re.match(r"word/(document|footnotes|endnotes|header\d*|footer\d*)\.xml", n)]
            elif ext == ".pptx":
                parts = sorted((n for n in names if re.match(r"ppt/(slides|notesSlides)/\w+\d+\.xml$", n)),
                               key=lambda n: int(re.findall(r"\d+", n)[-1]))
            elif ext == ".xlsx":
                parts = [n for n in names if n == "xl/sharedStrings.xml" or re.match(r"xl/worksheets/sheet\d+\.xml", n)]
            else:
                parts = ["content.xml"]
            return "\n".join(_xml_text(z.read(n)) for n in parts if n in names)
    if ext == ".pdf":
        try:
            import pypdf
        except ImportError:
            return ""
        r = pypdf.PdfReader(str(path))
        return "\n".join((p.extract_text() or "") for p in r.pages[:300])
    return ""


def pdf_supported() -> bool:
    try:
        import pypdf  # noqa: F401
        return True
    except ImportError:
        return False


def _chunks(text: str) -> list[str]:
    text = re.sub(r"\n\s*\n+", "\n\n", re.sub(r"[ \t\r\f\v]+", " ", text)).strip()
    out, i = [], 0
    while i < len(text):
        j = min(len(text), i + CHUNK)
        if j < len(text):                             # end at a sentence or a line when one is near
            k = max(text.rfind(". ", i + CHUNK // 2, j), text.rfind("\n", i + CHUNK // 2, j))
            j = k + 1 if k > 0 else j
        out.append(text[i:j].strip())
        if j >= len(text):
            break
        i = max(j - OVERLAP, i + 1)
    return [c for c in out if len(c) > 20]


def _put(c, path: str, mtime: float, kind: str, title: str, text: str):
    c.execute("DELETE FROM passages WHERE path=?", (path,))
    parts = _chunks(text)
    c.executemany("INSERT INTO passages(text, title, path, n) VALUES (?,?,?,?)",
                  [(p, title, path, i) for i, p in enumerate(parts)])
    c.execute("INSERT OR REPLACE INTO docs VALUES (?,?,?,?,?)", (path, mtime, kind, title, len(parts)))


def add_note(kind: str, key: str, title: str, text: str):
    """Something Kav saw (a WhatsApp message) or wrote (meeting notes): straight into the index."""
    try:
        c = _db()
        _put(c, f"{kind}:{key}", time.time(), kind, title, text)
        c.commit()
    except Exception:
        log.debug("brain: couldn't add a %s", kind, exc_info=True)


# ---------------------------------------------------------------- indexing
class Indexer:
    def __init__(self, every_min: float = 30):
        self.every = every_min * 60
        self._stop = threading.Event()
        self.running = False
        self.last: dict = {}

    def start(self):
        threading.Thread(target=self._run, name="brain-index", daemon=True).start()
        return self

    def stop(self):
        self._stop.set()

    def _run(self):
        self._stop.wait(120)                              # after start-up
        while not self._stop.is_set():
            try:
                self.scan()
            except Exception:
                log.warning("brain: indexing failed", exc_info=True)
            self._stop.wait(self.every)

    def _files(self):
        own = ROOT_DIR.resolve()
        for root in folders():
            for dirpath, dirs, files in os.walk(root):
                dp = Path(dirpath)
                if dp == own or own in dp.parents:
                    dirs[:] = []
                    continue
                dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS and not d.startswith(".")
                           and not os.path.exists(os.path.join(dirpath, d, ".git"))]
                for f in files:
                    ext = os.path.splitext(f)[1].lower()
                    if (ext in TEXT_EXT or ext in ZIP_EXT or ext == ".pdf") and not SECRET.search(f):
                        yield dp / f
        for d, kind in ((ROOT_DIR / "data" / "meetings", "meeting"), (ROOT_DIR / "data" / "knowledge", "knowledge")):
            if d.exists():
                for f in d.rglob("*"):
                    if f.suffix.lower() in (".md", ".txt", ".json"):
                        yield f

    def scan(self) -> dict:
        self.running = True
        c = _db()
        known = {p: m for p, m in c.execute("SELECT path, mtime FROM docs WHERE path NOT LIKE '%:%' OR path LIKE '_:%'")}
        seen, added, failed, t0, gone = set(), 0, 0, time.time(), []
        try:
            for f in self._files():
                if self._stop.is_set():
                    break
                p = str(f)
                try:
                    st = f.stat()
                except OSError:
                    continue
                if getattr(st, "st_file_attributes", 0) & _CLOUD_ONLY or st.st_size > MAX_BYTES or st.st_size == 0:
                    continue                                   # cloud-only: reading it would download it
                seen.add(p)
                if known.get(p) == st.st_mtime:
                    continue
                try:
                    text = extract(f)
                except Exception:
                    failed += 1
                    text = ""
                kind = "meeting" if "meetings" in f.parts else "knowledge" if "knowledge" in f.parts else "file"
                _put(c, p, st.st_mtime, kind, f.stem, text)
                added += 1
                if added % 50 == 0:
                    c.commit()
                    time.sleep(0.05)
            gone = [p for p in known if p not in seen and not self._stop.is_set()]
            for p in gone:
                c.execute("DELETE FROM passages WHERE path=?", (p,))
                c.execute("DELETE FROM docs WHERE path=?", (p,))
            c.commit()
        finally:
            self.running = False
        self.last = {"at": datetime.now().strftime("%H:%M"), "updated": added, "removed": len(gone),
                     "failed": failed, "seconds": round(time.time() - t0)}
        log.info("brain: index updated %s", self.last)
        return self.last


def stats() -> dict:
    c = _db()
    kinds = dict(c.execute("SELECT kind, COUNT(*) FROM docs GROUP BY kind").fetchall())
    n = c.execute("SELECT COUNT(*) FROM passages").fetchone()[0]
    return {"documents": kinds, "passages": n, "folders": [str(f) for f in folders()], "pdf": pdf_supported()}


# ---------------------------------------------------------------- search
def _terms(words: list[str]) -> list[str]:
    out = []
    for w in words:
        for t in re.findall(r"[\w'’-]+", w.lower()):
            t = t.strip("'’-")
            if len(t) >= 3 and t not in out:
                out.append(t)
    return out[:40]


def search(query: str, keywords: list[str] | None = None, limit: int = 8, kind: str = "") -> list[dict]:
    """Best passages for the query and extra keywords (any of them, best match first)."""
    phrases = [k.strip() for k in (keywords or []) if " " in k.strip() and len(k.strip()) >= 3]
    terms = _terms([query] + list(keywords or []))
    if not terms and not phrases:
        return []
    q = " OR ".join('"' + t.replace('"', "") + '"' for t in phrases + terms)
    sql = ("SELECT p.path, p.title, p.text, d.mtime, d.kind, bm25(passages, 1.0, 2.0) AS score FROM passages p "
           "JOIN docs d ON d.path = p.path WHERE passages MATCH ?" + (" AND d.kind = ?" if kind else "") +
           " ORDER BY score LIMIT ?")
    rows = _db().execute(sql, (q, kind, limit * 4) if kind else (q, limit * 4)).fetchall()
    out, per_doc = [], {}
    for path, title, text, mtime, k, score in rows:
        hits = sum(1 for t in terms if t in text.lower())       # how many different words it has: rank by that too
        per_doc[path] = per_doc.get(path, 0) + 1
        if per_doc[path] > 2:
            continue
        out.append({"path": path, "title": title, "text": text, "kind": k, "hits": hits, "score": score,
                    "date": datetime.fromtimestamp(mtime).strftime("%Y-%m-%d")})
    out.sort(key=lambda r: (-r["hits"], r["score"]))
    return out[:limit]
