#!/usr/bin/env python3
"""
check.py – checks an (old) file archive for longevity and consistency.

Python standard library only. Optionally used if installed:
  - `file`  (libmagic)  -> detects the real file type, finds wrong extensions
  - `sf`    (siegfried) -> PRONOM IDs, only reported, not needed

Usage:
  python3 check.py /path/to/archive            # report + manifest
  python3 check.py /path --out report_2026     # own output folder
  python3 check.py /path --verify              # bit rot check against <inbox>/.ordnig/manifest.sha256
  python3 check.py /path --no-hash             # fast, without checksums

Output (in the --out folder, default ./archive_report):
  report.md          summary with findings
  files.csv          one row per file (path, size, date, type, risk, findings)
  manifest.sha256    checksums (sha256sum compatible) for later fixity checks
  duplicates.csv     groups of identical files (intended = copies sort made)
"""
import argparse, csv, re, hashlib, os, shutil, subprocess, sys, time, unicodedata, zipfile
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
import importlib.util

def _load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parent / f"{name}.py")
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    return mod
state, archive, report = _load("state"), _load("archive"), _load("report")
hs, num, progress, progress_done = report.size, report.num, report.progress, report.progress_done

# ---------------------------------------------------------------- Format rating
# ok      = open/widespread, fit for archiving
# watch   = widespread, but proprietary/complex – watch, maybe a second format
# risk    = outdated/proprietary – migration recommended
FORMATS = {
    # Text & documents
    "txt": ("ok", "Text"), "md": ("ok", "Text"), "csv": ("ok", "Text"), "tsv": ("ok", "Text"),
    "xml": ("ok", "Text"), "json": ("ok", "Text"), "html": ("ok", "Text"), "htm": ("ok", "Text"),
    "rtf": ("watch", "Document"), "pdf": ("watch", "Document (check PDF/A)"),
    "odt": ("ok", "Document"), "ods": ("ok", "Spreadsheet"), "odp": ("ok", "Presentation"),
    "docx": ("watch", "Document"), "xlsx": ("watch", "Spreadsheet"), "pptx": ("watch", "Presentation"),
    "doc": ("risk", "Word 97-2003"), "xls": ("risk", "Excel 97-2003"), "ppt": ("risk", "PowerPoint 97-2003"),
    "dot": ("risk", "old Word template"), "pps": ("risk", "old PowerPoint show"),
    "docm": ("risk", "Word with macros"), "xlsm": ("risk", "Excel with macros"),
    "wps": ("risk", "MS Works"), "wks": ("risk", "MS Works spreadsheet"), "wdb": ("risk", "MS Works DB"),
    "wri": ("risk", "Windows Write"), "wpd": ("risk", "WordPerfect"), "wp": ("risk", "WordPerfect"),
    "lwp": ("risk", "Lotus WordPro"), "123": ("risk", "Lotus 1-2-3"), "wk1": ("risk", "Lotus 1-2-3"),
    "sdw": ("risk", "StarOffice"), "sdc": ("risk", "StarOffice"), "sxw": ("risk", "OpenOffice 1.x"),
    "sxc": ("risk", "OpenOffice 1.x"), "pages": ("risk", "Apple Pages"), "numbers": ("risk", "Apple Numbers"),
    "key": ("risk", "Apple Keynote"), "pub": ("risk", "MS Publisher"), "one": ("risk", "OneNote"),
    "xps": ("risk", "XPS"), "oxps": ("risk", "XPS"), "djvu": ("watch", "DjVu"),
    "mdb": ("risk", "Access DB"), "accdb": ("risk", "Access DB"), "dbf": ("watch", "dBase"),
    "msg": ("risk", "Outlook mail"), "pst": ("risk", "Outlook archive"), "ost": ("risk", "Outlook cache"),
    "eml": ("ok", "Mail"), "mbox": ("ok", "Mail"), "vcf": ("ok", "Contact"), "ics": ("ok", "Calendar"),
    "lnk": ("risk", "Windows shortcut"), "url": ("watch", "Web shortcut"),
    # Images
    "tif": ("ok", "Image"), "tiff": ("ok", "Image"), "png": ("ok", "Image"), "jpg": ("ok", "Image"),
    "jpeg": ("ok", "Image"), "gif": ("ok", "Image"), "svg": ("ok", "Vector"), "jp2": ("ok", "Image"),
    "webp": ("watch", "Image"), "heic": ("watch", "Image (HEIF)"), "heif": ("watch", "Image (HEIF)"),
    "bmp": ("watch", "Image uncompressed"), "dng": ("ok", "RAW open"),
    "cr2": ("watch", "RAW Canon"), "cr3": ("watch", "RAW Canon"), "nef": ("watch", "RAW Nikon"),
    "arw": ("watch", "RAW Sony"), "orf": ("watch", "RAW Olympus"), "raf": ("watch", "RAW Fuji"),
    "rw2": ("watch", "RAW Panasonic"), "psd": ("watch", "Photoshop"), "xcf": ("watch", "GIMP"),
    "pcx": ("risk", "PCX"), "pct": ("risk", "Mac PICT"), "pict": ("risk", "Mac PICT"),
    "tga": ("watch", "Targa"), "wmf": ("risk", "Windows Metafile"), "emf": ("risk", "Windows Metafile"),
    "cdr": ("risk", "CorelDRAW"), "ai": ("watch", "Illustrator"), "eps": ("watch", "EPS"),
    "ico": ("watch", "Icon"), "thm": ("watch", "Camera thumbnail"),
    # Audio/Video
    "wav": ("ok", "Audio"), "flac": ("ok", "Audio"), "mp3": ("ok", "Audio"), "ogg": ("ok", "Audio"),
    "opus": ("ok", "Audio"), "m4a": ("watch", "Audio"), "aac": ("watch", "Audio"), "aiff": ("ok", "Audio"),
    "wma": ("risk", "Windows Media Audio"), "ra": ("risk", "RealAudio"), "rm": ("risk", "RealMedia"),
    "mid": ("ok", "MIDI"), "midi": ("ok", "MIDI"),
    "mp4": ("watch", "Video"), "mkv": ("ok", "Video"), "mov": ("watch", "Video"), "webm": ("ok", "Video"),
    "avi": ("watch", "Video (check codec)"), "wmv": ("risk", "Windows Media Video"),
    "mpg": ("watch", "Video"), "mpeg": ("watch", "Video"), "3gp": ("risk", "old phone video"),
    "flv": ("risk", "Flash video"), "swf": ("risk", "Flash"), "vob": ("watch", "DVD video"),
    "mts": ("watch", "AVCHD"), "m2ts": ("watch", "AVCHD"),
    # Archives / containers
    "zip": ("ok", "Archive"), "tar": ("ok", "Archive"), "gz": ("ok", "Archive"), "7z": ("watch", "Archive"),
    "bz2": ("ok", "Archive"), "xz": ("ok", "Archive"), "rar": ("risk", "RAR proprietary"),
    "ace": ("risk", "ACE"), "arj": ("risk", "ARJ"), "lzh": ("risk", "LHA"), "lha": ("risk", "LHA"),
    "cab": ("risk", "CAB"), "sit": ("risk", "StuffIt"), "sitx": ("risk", "StuffIt"),
    "iso": ("watch", "Image"), "img": ("watch", "Image"), "dmg": ("risk", "Mac image"),
    "nrg": ("risk", "Nero image"), "bin": ("watch", "Binary/image"), "cue": ("ok", "Cue sheet"),
    # Other
    "ged": ("ok", "GEDCOM"), "kml": ("ok", "Geo"), "gpx": ("ok", "Geo"), "kmz": ("ok", "Geo"),
    "fit": ("watch", "Garmin FIT"), "epub": ("ok", "E-book"), "mobi": ("risk", "old Kindle"),
    "azw": ("risk", "Kindle DRM"), "chm": ("risk", "Windows help"), "hlp": ("risk", "old Windows help"),
}
JUNK = {"thumbs.db", "desktop.ini", ".ds_store", "ehthumbs.db", "~$", ".~lock", "._"}
WIN_BAD = set('<>:"|?*')
WIN_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
MOJIBAKE = ("Ã¤", "Ã¶", "Ã¼", "Ã„", "Ã–", "Ãœ", "ÃŸ", "Ã©", "â€", "Â ")

# Expected MIME prefixes per extension (for the extension-vs-content check)
ZIP, OOXML, ODF_MIME = "application/zip", "application/vnd.openxmlformats", "application/vnd.oasis"
MIME_EXPECT = {
    "pdf": "application/pdf", "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
    "gif": "image/gif", "tif": "image/tiff", "tiff": "image/tiff", "zip": ZIP,
    "docx": (OOXML, ZIP), "xlsx": (OOXML, ZIP), "pptx": (OOXML, ZIP),
    "odt": (ODF_MIME, ZIP), "ods": (ODF_MIME, ZIP),
    "doc": ("application/msword", "application/x-ole", "application/CDFV2", "application/vnd.ms"),
    "xls": ("application/vnd.ms-excel", "application/x-ole", "application/CDFV2", "application/vnd.ms"),
    "mp3": ("audio/mpeg", "audio/x-mp3"), "flac": "audio/flac", "wav": ("audio/x-wav", "audio/wav"),
    "mp4": "video/mp4", "html": "text/html", "txt": "text/", "csv": ("text/", "application/csv"),
    "rar": "application/x-rar", "7z": "application/x-7z",
}

# ---------------------------------------------------------------- Integrity checks
def tail(fp, n=1024):
    fp.seek(0, 2); size = fp.tell(); fp.seek(max(0, size - n)); return fp.read()

def _pdf(f, head):
    if not head.startswith(b"%PDF"):
        return ["PDF header missing"]
    if b"%%EOF" not in tail(f, 2048):
        return ["PDF truncated (no %%EOF)"]
    f.seek(0); blob = f.read(200_000)
    issues = ["PDF encrypted"] if b"/Encrypt" in blob else []
    m = re.search(rb'pdfaid:part(?:="|>)(\d)', blob)
    if m:
        c = re.search(rb'pdfaid:conformance(?:="|>)([ABUabu])', blob)
        conformance = c.group(1).decode().lower() if c else ""
        issues.append(f"info:PDF/A-{m.group(1).decode()}{conformance}")
    return issues

def _marked(name, starts, end=None, n=0, end_name=""):
    """Header check: head starts with one of `starts`; the last n bytes contain `end`."""
    def check(f, head):
        if not head.startswith(starts):
            return [f"{name} header missing"]
        if end and end not in tail(f, n):
            return [f"{name} truncated (no {end_name})"]
        return []
    return check

HEADER_CHECKS = {
    "pdf": _pdf,
    "jpg": _marked("JPEG", (b"\xff\xd8",), b"\xff\xd9", 64, "EOI"),
    "jpeg": _marked("JPEG", (b"\xff\xd8",), b"\xff\xd9", 64, "EOI"),
    "png": _marked("PNG", (b"\x89PNG\r\n\x1a\n",), b"IEND", 32, "IEND"),
    "gif": _marked("GIF", (b"GIF",)),
    "tif": _marked("TIFF", (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")),
    "tiff": _marked("TIFF", (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")),
}
ZIP_BASED = {"zip", "docx", "xlsx", "pptx", "odt", "ods", "odp", "epub", "kmz", "jar"}

def _zip(path):
    try:
        with zipfile.ZipFile(path) as z:
            if any(i.flag_bits & 0x1 for i in z.infolist()):
                return ["ZIP encrypted"]
            bad = z.testzip()
            return [f"ZIP broken at {bad}"] if bad else []
    except zipfile.BadZipFile:
        return ["ZIP structure broken"]
    except (OSError, RuntimeError) as e:          # NotImplementedError is a RuntimeError
        return [f"ZIP cannot be checked: {e}"]

def check_integrity(path: Path, ext: str):
    """Light structure check. Returns a list of findings."""
    check = HEADER_CHECKS.get(ext)
    try:
        with open(path, "rb") as f:
            head = f.read(16)
            issues = check(f, head) if check else []
    except OSError as e:
        return [f"read error: {e.strerror}"]
    if ext in ZIP_BASED:
        issues += _zip(path)
    return issues

# ---------------------------------------------------------------- Name checks
def check_name(rel: str, name: str, raw_bytes: bytes):
    issues = []
    try:
        raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        issues.append("File name is not valid UTF-8 (old code page?)")
    if any(m in name for m in MOJIBAKE):
        issues.append("Mojibake in the name (e.g. Ã¤ instead of ä)")
    if unicodedata.normalize("NFC", name) != name:
        issues.append("Unicode NFD (Mac spelling) – risk of duplicates/sync problems")
    if set(name) & WIN_BAD:
        issues.append("Characters invalid on Windows (<>:\"?* or pipe)")
    if name != name.rstrip(" ."):
        issues.append("Ends with a space/dot")
    if name != name.lstrip(" "):
        issues.append("Starts with a space")
    if name.split(".")[0].upper() in WIN_RESERVED:
        issues.append("Reserved Windows name")
    if any(ord(c) < 32 for c in name):
        issues.append("Control characters in the name")
    if len(rel) > 240:
        issues.append(f"Path very long ({len(rel)} characters, Windows limit 260)")
    if len(name.encode("utf-8", "surrogateescape")) > 255:
        issues.append("Name > 255 bytes")
    return issues

# ---------------------------------------------------------------- MIME via libmagic
def detect_mimes(paths):
    if not shutil.which("file") or not paths:
        return {}
    out = {}
    CH = 2000
    for i in range(0, len(paths), CH):
        chunk = paths[i:i + CH]
        try:
            r = subprocess.run(["file", "-b", "--mime-type", "--", *map(str, chunk)],
                               capture_output=True, text=True, errors="replace", timeout=600)
            for p, m in zip(chunk, r.stdout.splitlines()):
                out[p] = m.strip()
        except (subprocess.SubprocessError, OSError):
            pass
    return out

def mime_mismatch(ext, mime):
    exp = MIME_EXPECT.get(ext)
    if not exp or not mime or mime in ("application/octet-stream", "inode/x-empty"):
        return False
    exp = (exp,) if isinstance(exp, str) else exp
    return not any(mime.startswith(e) for e in exp)

def sha256(path, bufsize=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(bufsize):
            h.update(chunk)
    return h.hexdigest()

# ---------------------------------------------------------------- Sort copies
def intended(digest, group, copies):
    """Intended if sort filed this content at least that many times (copies: State.sort_copies);
    one more instance makes the group a finding again."""
    return len(group) <= copies.get(digest, 0)


# ---------------------------------------------------------------- Scan
def scan(root: Path, inbox=None):
    """Files of the archive without the inbox (mail not filed yet), empty and unreadable folders,
    names that differ only in case."""
    files, empty_dirs, dir_errors = [], [], []
    case_map = defaultdict(list)
    for d, dirnames, filenames in archive.walk(root, inbox, errors=dir_errors):
        if not dirnames and not filenames:
            empty_dirs.append(os.path.relpath(d, root))
        lower = Counter(n.lower() for n in filenames + dirnames)
        for n, c in lower.items():
            if c > 1:
                case_map[os.path.relpath(d, root)].append(n)
        files += [d / n for n in filenames]
    return files, empty_dirs, dir_errors, case_map

# ---------------------------------------------------------------- Output
RISK_MARK = {"watch": "🟡", "risk": "🔴", "unknown": "⚪", "?": "❓", "done": "☑"}

def _dir_note(rel, below, by_path, case_map):
    """Folder line: files and size below, counts of formats to convert and of findings."""
    a = Counter(files=len(below))
    for p in below:
        v = by_path[p]
        a["size"] += v["size"]
        a["risk"] += v["risk"] == "risk"
        a["issues"] += bool(v["issues"])
    if a["files"]:
        word = "file" if a["files"] == 1 else "files"
        bits = [f"{num(a['files'])} {word}", hs(a["size"])]
    else:
        bits = ["empty"]
    if a["risk"]: bits.append(f"🔴 {num(a['risk'])}")
    if a["issues"]: bits.append(f"⚠ {num(a['issues'])}")
    if case_map.get(rel): bits.append("⚠ name collision: " + ", ".join(case_map[rel]))
    return " · ".join(bits)

def _file_note(r):
    """File line: size, date, format rating, findings, duplicate, copy and note."""
    bits = [hs(r["size"]), r["mtime"]] if r["mtime"] else [hs(r["size"])]
    if r["risk"] in RISK_MARK:
        what = r["kind"] or "." + r["ext"] or "no extension"
        hint = f" → {SUGGEST[r['ext']]}" if r["ext"] in SUGGEST and r["risk"] != "done" else ""
        bits.append(f"{RISK_MARK[r['risk']]} {what}{hint}")
    elif r["kind"].startswith(PDFA):
        bits.append(f"✅ {r['kind']}")
    bits += [f"⚠ {i.strip()}" for i in r["issues"].split(";") if i.strip()]
    for key, mark in (("dup", "⧉"), ("copy", "⎘"), ("info", "ℹ")):
        if r.get(key): bits.append(f"{mark} {r[key]}")
    return " · ".join(b for b in bits if b)

def render_tree(root_name, rows, empty_dirs, case_map, dir_errors):
    """Tree of all files; folder lines with totals, file lines with all findings."""
    by_path = {r["path"]: r for r in rows}
    out = report.tree(root_name, {r["path"]: _file_note(r) for r in rows},
                      lambda rel, below: _dir_note(rel, below, by_path, case_map), empty_dirs)
    return out + [f"⚠ not readable: {e}" for e in dir_errors]

PDFA, ODT_PDFA, UNPACK = "PDF/A", "ODT + PDF/A", "unpack → ZIP/TAR"
SUGGEST = {"doc": ODT_PDFA, "xls": "ODS", "ppt": "ODP + PDF/A",
           "wps": ODT_PDFA, "wri": "ODT", "wpd": ODT_PDFA, "lwp": ODT_PDFA,
           "sxw": "ODT", "sxc": "ODS", "sdw": "ODT", "sdc": "ODS", "mdb": "SQLite + CSV",
           "accdb": "SQLite + CSV", "wma": "FLAC/Opus", "wmv": "MKV/MP4", "rm": "MKV/MP4",
           "ra": "FLAC/Opus", "flv": "MP4", "3gp": "MP4", "rar": UNPACK,
           "ace": UNPACK, "arj": UNPACK, "lzh": UNPACK,
           "sit": UNPACK, "cab": "unpack", "msg": "EML", "pst": "MBOX/EML",
           "pct": "PNG/TIFF", "pcx": "PNG", "wmf": "SVG/PNG", "emf": "SVG/PNG", "cdr": "SVG + PDF",
           "xps": PDFA, "pages": "ODT/PDF", "numbers": "ODS/CSV", "key": "PDF", "pub": PDFA,
           "mobi": "EPUB", "chm": "HTML/PDF", "hlp": "HTML/PDF", "dmg": "unpack", "nrg": "ISO",
           "docm": "ODT (check macros)", "xlsm": "ODS (check macros)", "lnk": "delete/document"}


def parse_args():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("root", type=Path)
    ap.add_argument("--out", type=Path, default=Path("archive_report"))
    ap.add_argument("--no-hash", action="store_true", help="no checksums/duplicates (faster)")
    ap.add_argument("--no-integrity", action="store_true", help="no structure check")
    ap.add_argument("--verify", action="store_true",
                    help="compare with the checksum baseline in <inbox>/.ordnig/manifest.sha256")
    ap.add_argument("--quiet", action="store_true", help="no table on the console")
    ap.add_argument("--title", default="Check", help="title of the console table")
    ap.add_argument("--inbox", type=Path, default=None, help="inbox folder with .ordnig/ (log of run)")
    return ap.parse_args()


# ---------------------------------------------------------------- One row per file
def file_issues(name, size, mtime, now, ext):
    """Findings from size, date and name that need no reading."""
    issues = []
    if size == 0: issues.append("Empty file (0 bytes)")
    if mtime > now + 86400: issues.append("Modification date in the future")
    if mtime < 315532800: issues.append("Modification date before 1980 (suspicious)")
    low = name.lower()
    if low in JUNK or low.startswith(("~$", ".~lock", "._")):
        issues.append("System junk/temp file")
    if low.endswith((".tmp", ".bak", ".old", "~")):
        issues.append("Temp/backup file")
    if not ext: issues.append("No file extension")
    return issues

def _integrity(p: Path, ext, risk, kind, issues):
    """Structure check: findings go to issues; a PDF/A declaration sets kind (and makes a PDF ok)."""
    for iss in check_integrity(p, ext):
        if iss.startswith("info:PDF/A"):
            kind = iss[5:]
            risk = "ok" if risk == "watch" else risk
        elif iss.startswith("info:"):
            kind += " · " + iss[5:]
        else:
            issues.append(iss)
    return risk, kind

def analyse(p: Path, root: Path, ctx):
    """One row of files.csv for p; ctx: now, mimes, migrated, integrity."""
    rel, name = str(p.relative_to(root)), p.name
    ext = archive.ext_of(name)
    issues = check_name(rel, name, os.fsencode(name))
    row = {"path": rel, "size": 0, "mtime": "", "ext": ext, "mime": "", "risk": "?", "kind": ""}
    try:
        st = p.lstat()
    except OSError as e:
        return {**row, "issues": f"stat: {e}"}
    if p.is_symlink():
        issues.append("Symlink" + (" (broken)" if not p.exists() else ""))
        return {**row, "kind": "Symlink", "issues": "; ".join(issues)}
    size, mt = st.st_size, st.st_mtime
    issues += file_issues(name, size, mt, ctx["now"], ext)
    risk, kind = FORMATS.get(ext, ("unknown", ""))
    if rel in ctx["migrated"] and risk in ("risk", "watch", "unknown"):
        risk, kind = "done", f"{kind or '.' + ext} → {', '.join(ctx['migrated'][rel])}"
    mime = ctx["mimes"].get(p, "")
    if mime_mismatch(ext, mime):
        issues.append(f"Extension does not match the content ({mime})")
    if ctx["integrity"] and size > 0:
        risk, kind = _integrity(p, ext, risk, kind, issues)
    return {**row, "size": size, "mtime": datetime.fromtimestamp(mt).strftime("%Y-%m-%d"), "mime": mime,
            "risk": risk, "kind": kind, "issues": "; ".join(issues), "_p": p}


# ---------------------------------------------------------------- Checksums and duplicates
def hash_rows(rows):
    """{path: sha256} for every readable non-empty file; read errors go into the row."""
    hashes = {}
    todo = [r for r in rows if r.get("_p") is not None and r["size"] > 0]
    for i, r in enumerate(todo, 1):
        if i % 200 == 0: progress(f"Checksums {num(i)}/{num(len(todo))}")
        try:
            hashes[r["_p"]] = sha256(r["_p"])
        except OSError as e:
            r["issues"] += f"; read error while hashing: {e.strerror}"
    return hashes

def duplicates(rows, hashes, root, copies):
    """(duplicate groups, intended copy groups), biggest waste first; marks the rows."""
    groups = defaultdict(list)
    for p, h in hashes.items(): groups[h].append(p)
    dup_groups = sorted((g for g in groups.values() if len(g) > 1),
                        key=lambda g: -g[0].stat().st_size * (len(g) - 1))
    copy_groups = [g for g in dup_groups if intended(hashes[g[0]], g, copies)]
    dup_groups = [g for g in dup_groups if not intended(hashes[g[0]], g, copies)]
    by_path = {r.get("_p"): r for r in rows}
    rel = lambda q: str(q.relative_to(root))
    for g in copy_groups:
        for p in g:
            by_path[p]["copy"] = "sort copy: " + ", ".join(rel(q) for q in g if q != p)
    for gi, g in enumerate(dup_groups, 1):
        for p in g:
            others = [rel(q) for q in g if q != p]
            more = f" +{len(others) - 3}" if len(others) > 3 else ""
            by_path[p]["dup"] = f"duplicate (group {gi}): " + ", ".join(others[:3]) + more
    return dup_groups, copy_groups

def write_hash_files(out: Path, rows, hashes, dup_groups, copy_groups, root):
    with open(out / "manifest.sha256", "w", encoding="utf-8", errors="surrogateescape") as m:
        for r in rows:
            p = r.get("_p")
            if p in hashes: m.write(f"{hashes[p]}  {r['path']}\n")
    with open(out / "duplicates.csv", "w", newline="", encoding="utf-8", errors="surrogateescape") as f:
        w = csv.writer(f); w.writerow(["group", "sha256", "size", "path", "intended"])
        for gi, g in enumerate(dup_groups + copy_groups, 1):
            for p in g:
                w.writerow([gi, hashes[p], p.stat().st_size, str(p.relative_to(root)),
                            "yes" if gi > len(dup_groups) else ""])


# ---------------------------------------------------------------- Fixity: compare with a manifest
def read_manifest(manifest: Path, root: Path, skip):
    """{path: sha256} of an earlier manifest, without what is skipped now (e.g. the inbox)."""
    old = {}
    with open(manifest, encoding="utf-8", errors="surrogateescape") as f:
        for line in f:
            if "  " in line:
                h, pth = line.rstrip("\n").split("  ", 1)
                if not archive.inside(root / pth, skip):
                    old[pth] = h
    return old

def compare(rows, hashes, old):
    """Marks changed and new rows; -> dict(changed, gone, moved, new)."""
    by_rel = {r["path"]: r for r in rows}
    cur = {r["path"]: hashes.get(r.get("_p")) for r in rows}
    changed = [p for p, h in old.items() if p in cur and cur[p] and cur[p] != h]
    missing = [p for p in old if p not in cur]
    new = [p for p in cur if p not in old and cur[p]]
    oldh = defaultdict(list)
    for p, h in old.items(): oldh[h].append(p)
    moved = {p: oldh[cur[p]][0] for p in new if cur[p] in oldh and oldh[cur[p]][0] in missing}
    for p in changed:
        by_rel[p]["issues"] = "; ".join(filter(None, [by_rel[p]["issues"],
                                                      "Content changed since the last check (bit rot or edited?)"]))
    for p in new:
        by_rel[p]["info"] = f"moved from {moved[p]}" if p in moved else "new since the last check"
    moved_from = set(moved.values())
    return {"changed": len(changed), "gone": [p for p in missing if p not in moved_from], "moved": len(moved),
            "new": len(new) - len(moved)}


# ---------------------------------------------------------------- Figures and report
LABELS = {"ok": "✅ fit for archiving", "done": "☑ converted (copy next to it)", "watch": "🟡 watch",
          "risk": "🔴 convert", "unknown": "⚪ unknown", "?": "❓ not readable"}
RISK_ORDER = ("ok", "done", "watch", "risk", "unknown", "?")

def issue_key(iss):
    """Findings with details (sizes, file names) counted together."""
    if "Extension does not match" in iss or "Path very long" in iss:
        iss = iss.split("(")[0].strip()
    return "ZIP broken" if iss.startswith("ZIP broken at") else iss

def figures(rows):
    f = {"total": 0, "risk_cnt": Counter(), "risk_size": Counter(), "ext_cnt": Counter(), "ext_size": Counter(),
         "issue_cnt": Counter(), "years": Counter()}
    for r in rows:
        ext = r["ext"] or "(none)"
        f["total"] += r["size"]
        f["risk_cnt"][r["risk"]] += 1; f["risk_size"][r["risk"]] += r["size"]
        f["ext_cnt"][ext] += 1; f["ext_size"][ext] += r["size"]
        if r["mtime"]: f["years"][r["mtime"][:4]] += 1
        for iss in filter(None, (s.strip() for s in r["issues"].split(";"))):
            f["issue_cnt"][issue_key(iss)] += 1
    f["with_issues"] = sum(1 for r in rows if r["issues"])
    return f

def formats_section(f):
    L = ["### Longevity of the formats", "", "| Rating | Files | Size |", "|---|---:|---:|"]
    L += [f"| {LABELS[k]} | {num(f['risk_cnt'][k])} | {hs(f['risk_size'][k])} |" for k in RISK_ORDER if f["risk_cnt"][k]]
    risky = Counter({e: c for e, c in f["ext_cnt"].items() if FORMATS.get(e, ("",))[0] == "risk"})
    if risky:
        L += ["", "**Candidates for conversion** (format → suggestion):", ""]
        L += [f"- `.{e}` – {FORMATS[e][1]}: {num(c)} files, {hs(f['ext_size'][e])} → {SUGGEST.get(e, 'check')}"
              for e, c in risky.most_common()]
    unk = Counter({e: c for e, c in f["ext_cnt"].items() if e not in FORMATS})
    if unk:
        L += ["", "**Unknown extensions** (top 20, please classify):", "",
              ", ".join(f"`.{e}` ({c})" for e, c in unk.most_common(20))]
    L += ["", "### Top formats", "", "| Extension | Files | Size |", "|---|---:|---:|"]
    L += [f"| {e} | {num(c)} | {hs(f['ext_size'][e])} |" for e, c in f["ext_cnt"].most_common(15)]
    return L

def findings_section(f, extra, dup_groups, copy_groups, waste, root):
    L = ["### Consistency & integrity", ""]
    if f["issue_cnt"]:
        L += ["| Finding | Count |", "|---|---:|"] + [f"| {k} | {num(c)} |" for k, c in f["issue_cnt"].most_common()]
    else:
        L.append("Nothing found.")
    L += [""] + [f"- {k}: {v}" for k, v in extra if v]
    if dup_groups:
        L += ["", "### Duplicates", "", f"{num(len(dup_groups))} groups, {hs(waste)} redundant. "
              "Marked ⧉ in the tree; all groups in `duplicates.csv`."]
    if copy_groups:
        L += ["", "### Intended duplicates", "", f"{num(len(copy_groups))} groups that `sort` filed several times "
              "as copies (`copy_when` in `folders.toml`). Marked ⎘ in the tree, in `duplicates.csv` with `intended = yes`.", ""]
        L += ["- " + " = ".join(f"`{q}`" for q in sorted(str(q.relative_to(root)) for q in g)) for g in copy_groups[:200]]
        if len(copy_groups) > 200: L.append(f"- … {num(len(copy_groups) - 200)} more")
    return L

def history_section(years, vstat, manifest):
    L = []
    if years:
        mx = max(years.values())
        L += ["", "### Files by year of modification", "", "```text"]
        L += [f"{y} {'█' * max(1, round(40 * years[y] / mx))} {years[y]}" for y in sorted(years)] + ["```"]
    if vstat:
        L += ["", f"### Comparison with `{manifest}`", "",
              f"- Content changed: {vstat['changed']} (marked ⚠ in the tree)",
              f"- Moved/renamed: {vstat['moved']} · new: {vstat['new']} (ℹ in the tree)",
              f"- Missing: {len(vstat['gone'])}"] + [f"  - `{p}`" for p in vstat["gone"][:200]]
    return L

def console(args, rows, f, dup_groups, copy_groups, waste, extra, vstat):
    t = [("Files in total", num(len(rows)), hs(f["total"]))]
    t += [(f"  {LABELS[k][2:]}", num(f["risk_cnt"][k]), hs(f["risk_size"][k])) for k in RISK_ORDER if f["risk_cnt"][k]]
    t += [None, ("Files with findings", num(f["with_issues"]), "")]
    t += [(f"  {k[:38]}", num(c), "") for k, c in f["issue_cnt"].most_common(5)]
    if len(f["issue_cnt"]) > 5: t.append((f"  … {len(f['issue_cnt']) - 5} more kinds", "", ""))
    t.append(None)
    if not args.no_hash: t.append(("Duplicate groups", num(len(dup_groups)), hs(waste) + " redundant" if waste else ""))
    if copy_groups: t.append(("  intended (sort copies)", num(len(copy_groups)), ""))
    t += [(k, num(v), "") for k, v in extra if v]
    if vstat:
        t += [None, ("Changed since the last check", num(vstat["changed"]), ""), ("  missing", num(len(vstat["gone"])), ""),
              ("  moved", num(vstat["moved"]), ""), ("  new", num(vstat["new"]), "")]
    report.console_table(args.title, t, [f"Details: {args.out / 'report.md'}"])


def main():
    args = parse_args()
    root = args.root.resolve()
    if not root.is_dir():
        sys.exit(f"Not a folder: {root}")
    args.out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    progress(f"Scanning {root} …")
    ostate = state.State(root, args.inbox)
    paths, empty_dirs, dir_errors, case_map = scan(root, ostate.inbox)
    progress(f"{num(len(paths))} files, detecting types …")
    ctx = {"now": time.time(), "mimes": detect_mimes(paths), "integrity": not args.no_integrity,
           "migrated": ostate.converted()}            # originals with archival copies (from the log of run)
    rows = []
    for i, p in enumerate(paths, 1):
        if i % 500 == 0:
            progress(f"Analysing {num(i)}/{num(len(paths))}")
        rows.append(analyse(p, root, ctx))

    hashes, dup_groups, copy_groups = {}, [], []
    if not args.no_hash:                     # all files, for the manifest; duplicates from them
        hashes = hash_rows(rows)
        dup_groups, copy_groups = duplicates(rows, hashes, root, ostate.sort_copies())
        write_hash_files(args.out, rows, hashes, dup_groups, copy_groups, root)
    vstat = None
    if args.verify:
        if not ostate.baseline.is_file():
            sys.exit(f"No {ostate.baseline} yet – run 'check' or 'run' first")
        progress("Comparing with the old manifest …")
        vstat = compare(rows, hashes, read_manifest(ostate.baseline, root, archive.skipped(root, ostate.inbox)))
    progress_done()

    with open(args.out / "files.csv", "w", newline="", encoding="utf-8", errors="surrogateescape") as fh:
        w = csv.DictWriter(fh, fieldnames=["path", "size", "mtime", "ext", "mime", "risk", "kind", "issues", "dup", "info", "copy"],
                           extrasaction="ignore")
        w.writeheader(); w.writerows(rows)

    f = figures(rows)
    waste = sum(g[0].stat().st_size * (len(g) - 1) for g in dup_groups)
    extra = [("Name collisions (upper/lower case)", sum(map(len, case_map.values()))),
             ("Empty folders", len(empty_dirs)), ("Unreadable folders", len(dir_errors))]
    L = [f"# Archive check: `{root}`", "",
         f"As of {datetime.now():%Y-%m-%d %H:%M} · {num(len(rows))} files · {hs(f['total'])} · run time {time.time()-t0:.0f}s", "",
         "Legend: 🔴 convert · ☑ converted · 🟡 watch · ⚪ unknown format · ⚠ finding · ⧉ duplicate · ⎘ intended sort copy · ℹ note. "
         "Folder lines: totals including subfolders. Summary at the end.", ""]
    if not shutil.which("file"):
        L += ["> Note: `file` not found – extension-vs-content check skipped.", ""]
    L += ["## Tree", "", "```text"] + render_tree(root.name or str(root), rows, empty_dirs, case_map, dir_errors) + ["```", ""]
    L += ["## Summary", ""] + formats_section(f) + [""] + findings_section(f, extra, dup_groups, copy_groups, waste, root)
    L += history_section(f["years"], vstat, ostate.baseline)
    (args.out / "report.md").write_text("\n".join(L) + "\n", encoding="utf-8", errors="replace")

    if not args.quiet:
        console(args, rows, f, dup_groups, copy_groups, waste, extra, vstat)
    return state.ERROR if vstat and (vstat["changed"] or vstat["gone"]) else state.OK

if __name__ == "__main__":
    state.run(main)
