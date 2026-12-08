#!/usr/bin/env python3
"""
sort.py – files incoming mail from the inbox into the archive.

For every file in the inbox (<archive>/Inbox or --inbox), one after the other:
  1. Read the text: PDF (no text: OCR), image (OCR), Office/ODF, e-mail (.eml), text.
  2. A local language model (Ollama, see llm.py) gets the file name, the start of the text and
     the folders described in <inbox>/.ordnig/folders.yaml; it picks one folder and the copy
     folders whose copy_when condition the document matches (e.g. the tax year).
  3. {year} in a folder: the year comes from the newest date in the document or the folder's
     year pattern.
  4. Unreadable, no text, no answer, an answer outside folders.yaml, confidence below
     --confidence, no year for {year} or already filed: <inbox>/_Review/ (configurable).

Without --apply only a preview (the suggestions are in the report). --eval asks the model about
documents already in the archive and shows how often it would have been right.
Everything that stays between runs lives in <inbox>/.ordnig/ (the container may run on any
machine): folders.yaml, sort-log.csv (every filing with --apply), version.json (format version)
and lock (one run at a time).
Exit codes: see state.py (0 ok, 1 file errors, 2 call/setup, 3 locked, 4 review folder not empty).
Files are moved, never overwritten or deleted; across drives they are first copied and
compared by SHA-256, then the original is removed.

Usage:
  python3 sort.py /archive                      # preview
  python3 sort.py /archive --apply              # file
  python3 sort.py /archive --eval               # measure accuracy on the archive
"""
import argparse, csv, email, hashlib, html, importlib.util, os, random, re, shutil, subprocess, sys, \
    tempfile, time, zipfile
from collections import Counter, defaultdict
from datetime import date
from email import policy
from pathlib import Path

import yaml

def _load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parent / f"{name}.py")
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    return mod
state, archive, versions, report, llm = _load("state"), _load("archive"), _load("versions"), _load("report"), _load("llm")
migrate = _load("migrate")             # LibreOffice for legacy office files
progress, progress_done = report.progress, report.progress_done

REVIEW = "_Review"        # default; review in folders.yaml
YEAR_DIR = re.compile(r"(19|20)\d\d")
YEAR = "{year}"
MIN_WORDS = 8            # fewer words: no usable text
MAX_CHARS = 8000         # read per document (letterhead, subject, first pages); the model gets --chars
PAGES = 3                # pages read from PDFs
FOLDER_KEYS = {"path", "description", "year", "copy_when"}

IMAGES = versions.IMAGES
PLAIN = {"txt", "md", "csv", "tsv", "xml", "json"}
HTML_EXT = {"html", "htm"}
ODF_EXT = set(versions.ODF)
OOXML = {"docx": ("word/document.xml",), "docm": ("word/document.xml",),
         "xlsx": ("xl/sharedStrings.xml",), "xlsm": ("xl/sharedStrings.xml",),
         "pptx": ("ppt/slides/",)}
LEGACY = set(versions.ODF_FOR) - set(OOXML)         # doc, xls, rtf, wpd … -> LibreOffice


class Unreadable(Exception):
    """File cannot be read; the reason is in the message."""


# ----------------------------------------------------------------- Configuration
class _StrictLoader(yaml.SafeLoader):
    """YAML without silently overwritten keys."""

def _mapping(loader, node, deep=False):
    seen = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in seen:
            raise yaml.constructor.ConstructorError(None, None, f"duplicate key {key!r}", key_node.start_mark)
        seen.add(key)
    return loader.construct_mapping(node, deep)

_StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def load_config(path: Path, root: Path):
    """Reads folders.yaml strictly: unknown keys, broken patterns, missing folders are errors.
    -> {"review": folder name, "folders": [{"path", "description", "year", "copy_when"}]}"""
    old = path.with_name("rules.toml")
    if old.exists():
        raise SystemExit(f"{old} is no longer read (since 0.10): describe the folders in {path.name} "
                         f"(example: docs/folders.example.yaml) and move rules.toml away.")
    if not path.exists():
        raise SystemExit(f"{path} missing: describe the archive's folders there "
                         f"(example: docs/folders.example.yaml).")
    try:
        raw = yaml.load(path.read_text(encoding="utf-8"), Loader=_StrictLoader)
    except (yaml.YAMLError, UnicodeDecodeError) as e:
        raise SystemExit(f"{path}: {e}")
    if not isinstance(raw, dict):
        raise SystemExit(f"{path}: keys review and folders expected")
    cfg, errors = {"review": REVIEW, "folders": []}, []
    unknown = set(raw) - {"review", "folders"}
    if unknown:
        errors.append(f"unknown keys: {', '.join(sorted(map(str, unknown)))}")
    if "review" in raw:
        val = raw["review"]
        if not (isinstance(val, str) and val.strip() and "/" not in val and not val.startswith(".")):
            errors.append("review: folder name expected (no / and no leading dot)")
        else:
            cfg["review"] = val.strip()
    folders = raw.get("folders")
    if not (isinstance(folders, list) and folders):
        errors.append("folders: list of folders expected (- path: …)")
        folders = []
    seen = set()
    for i, f in enumerate(folders, 1):
        if not isinstance(f, dict):
            errors.append(f"folder {i}: path, description … expected"); continue
        p = f.get("path")
        where = f"folder {i}" + (f" ({p})" if isinstance(p, str) else "")
        unknown = set(f) - FOLDER_KEYS
        if unknown:
            errors.append(f"{where}: unknown keys: {', '.join(sorted(map(str, unknown)))}")
        if not (isinstance(p, str) and p.strip("/").strip()):
            errors.append(f"{where}: path missing (a text, quoted if it is a number)"); continue
        p = p.strip("/").strip()
        if p.casefold() in seen:
            errors.append(f"{where}: listed twice")
        seen.add(p.casefold())
        errors += _check_target(root, p, where)
        entry = {"path": p, "description": "", "year": None, "copy_when": ""}
        for key in ("description", "copy_when"):
            val = f.get(key, "")
            if not isinstance(val, str) or (key in f and not val.strip()):
                errors.append(f"{where}: {key} must be a text")
            else:
                entry[key] = " ".join(val.split())
        if "year" in f:
            if YEAR not in p:
                errors.append(f"{where}: year set, but path contains no {YEAR}")
            entry["year"] = _compile(f["year"], f"{where}.year", errors, need_group=True)
        cfg["folders"].append(entry)
    if errors:
        raise SystemExit(f"{path}:\n  " + "\n  ".join(errors))
    return cfg

def _compile(pattern, where, errors, need_group=False):
    if not isinstance(pattern, str):
        errors.append(f"{where}: pattern must be a text"); return None
    try:
        rx = re.compile(pattern, re.I | re.M)
    except re.error as e:
        errors.append(f"{where}: invalid pattern {pattern!r}: {e}"); return None
    if need_group and rx.groups < 1:
        errors.append(f"{where}: pattern needs a group for the year, e.g. (\\d{{4}})"); return None
    return rx

def _check_target(root: Path, target: str, where: str):
    """The folder must exist; with {year} the folder above it (the year is created)."""
    base = target.split("/" + YEAR)[0] if YEAR in target else target
    if YEAR in target and target != YEAR and not target.endswith("/" + YEAR):
        return [f"{where}: {YEAR} only possible as the last folder: {target}"]
    if target == YEAR:
        return [f"{where}: {YEAR} needs a folder above it"]
    return [] if (root / base).is_dir() else [f"{where}: folder missing: {base}"]


# ----------------------------------------------------------------- Reading text
def _run(cmd, timeout=600):
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout)
    if r.returncode != 0:
        raise Unreadable(f"{cmd[0]}: {(r.stderr or r.stdout).strip()[-200:] or f'code {r.returncode}'}")
    return r.stdout

def words(text):
    return len(re.findall(r"[^\W\d_]{2,}", text))

def pdf_text(p: Path):
    return _run(["gs", "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER", "-sDEVICE=txtwrite",
                 "-dFirstPage=1", f"-dLastPage={PAGES}", "-o", "-", str(p)])

def ocr_pdf(p: Path, lang: str):
    with tempfile.TemporaryDirectory(prefix="sort_") as td:
        _run(["gs", "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER", "-sDEVICE=pnggray", "-r300",
              "-dFirstPage=1", f"-dLastPage={PAGES}", "-o", f"{td}/s%03d.png", str(p)])
        return "\n".join(ocr_image(f, lang) for f in sorted(Path(td).glob("s*.png")))

def ocr_image(p: Path, lang: str):
    return _run(["tesseract", str(p), "stdout", "-l", lang, "--psm", "3"], timeout=900)

def xml_text(data: bytes):
    t = re.sub(rb"<(text:p|text:h|w:p|a:p|table:table-row)\b", rb"\n<\1", data)
    t = re.sub(rb"<[^>]+>", b" ", t)
    return html.unescape(t.decode("utf-8", "replace"))

def zip_text(p: Path, ext: str):
    try:
        with zipfile.ZipFile(p) as z:
            if ext in ODF_EXT:
                names = ["content.xml"]
            else:
                pre = OOXML[ext]
                names = sorted(n for n in z.namelist() if n.startswith(pre[0]) and n.endswith(".xml")) \
                    if pre[0].endswith("/") else list(pre)
            return "\n".join(xml_text(z.read(n)) for n in names)
    except (zipfile.BadZipFile, KeyError) as e:
        raise Unreadable(f"broken .{ext} file: {e}")

def flat_odf_text(p: Path):
    return xml_text(p.read_bytes())

def decode(data: bytes):
    for enc in ("utf-8", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    return data.decode("latin-1")

def eml_text(p: Path):
    msg = email.message_from_bytes(p.read_bytes(), policy=policy.default)
    head = f"{msg.get('subject', '')}\n{msg.get('from', '')}\n{msg.get('date', '')}"
    body = msg.get_body(preferencelist=("plain", "html"))
    text = body.get_content() if body else ""
    if body and body.get_content_type() == "text/html":
        text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    return head + "\n" + text

def legacy_text(p: Path):
    with tempfile.TemporaryDirectory(prefix="sort_") as td:
        try:
            pdf = migrate.soffice(p, "pdf", Path(td), Path(td) / "profile")
        except RuntimeError as e:
            raise Unreadable(str(e))
        return pdf_text(pdf)

def extract(p: Path, lang: str, ocr=True):
    """Text of a file. ocr=False for --eval (too slow for many archived documents)."""
    ext = archive.ext_of(p.name)
    if ext == "pdf":
        text = pdf_text(p)
        if words(text) < MIN_WORDS and ocr:
            text = ocr_pdf(p, lang)
    elif ext in IMAGES:
        if not ocr:
            return ""
        text = ocr_image(p, lang)
    elif ext in ODF_EXT:
        text = flat_odf_text(p) if ext.startswith("f") else zip_text(p, ext)
    elif ext in OOXML:
        text = zip_text(p, ext)
    elif ext == "eml":
        text = eml_text(p)
    elif ext in PLAIN:
        text = decode(p.read_bytes()[:200_000])
    elif ext in HTML_EXT:
        text = html.unescape(re.sub(r"<[^>]+>", " ", decode(p.read_bytes()[:500_000])))
    elif ext in LEGACY:
        if not ocr:
            return ""        # for --eval, ordnig's ODF/PDF copy provides the text
        text = legacy_text(p)
    else:
        raise Unreadable(f"format .{ext or '(no extension)'} is not read")
    return re.sub(r"\s+", " ", text).strip()[:MAX_CHARS]


# ----------------------------------------------------------------- Dates
# German month names: dates in German letters
MONTHS = {"januar": 1, "jänner": 1, "jan": 1, "februar": 2, "feb": 2, "märz": 3, "maerz": 3, "mär": 3,
          "april": 4, "apr": 4, "mai": 5, "juni": 6, "jun": 6, "juli": 7, "jul": 7, "august": 8, "aug": 8,
          "september": 9, "sep": 9, "sept": 9, "oktober": 10, "okt": 10, "november": 11, "nov": 11,
          "dezember": 12, "dez": 12}
D_DOT = re.compile(r"(?<![\d.])(\d{1,2})\.\s?(\d{1,2})\.\s?(\d{4})(?![\d.])")
D_DOT2 = re.compile(r"(?<![\d.])(\d{2})\.(\d{2})\.(\d{2})(?![\d.])")
D_ISO = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
D_WORD = re.compile(r"(?<!\d)(\d{1,2})\.?\s+(" + "|".join(sorted(MONTHS, key=len, reverse=True)) +
                    r")\.?\s+(\d{4})(?!\d)", re.I)

def dates(text, today: date):
    found = []
    def add(y, m, d):
        try:
            dt = date(y, m, d)
        except ValueError:
            return
        if 1950 <= y and dt <= today:
            found.append(dt)
    for d, m, y in D_DOT.findall(text):
        add(int(y), int(m), int(d))
    for d, m, y in D_DOT2.findall(text):
        yy = int(y); add(2000 + yy if 2000 + yy <= today.year else 1900 + yy, int(m), int(d))
    for y, m, d in D_ISO.findall(text):
        add(int(y), int(m), int(d))
    for d, mon, y in D_WORD.findall(text):
        add(int(y), MONTHS[mon.casefold()], int(d))
    return found

def year_of(text, today: date, pattern=None):
    """Year for filing: group 1 of the pattern, else the newest date up to today."""
    if pattern is not None:
        m = pattern.search(text)
        if not m:
            return None
        g = m.group(1)
        y = int(g) if g and g.isdigit() else None
        return y if y and 1950 <= y <= today.year else None
    ds = dates(text, today)
    return max(ds).year if ds else None


# ----------------------------------------------------------------- Deciding
def describe(ans):
    """The model's answer for reports: folder (confidence: reason) + copies."""
    return f"{ans.folder} ({ans.confidence:.2f}: {ans.reason})" + \
        (f" + copies {', '.join(ans.copies)}" if ans.copies else "")

def decide(path: Path, cfg, classifier, lang, today, confidence):
    """-> dict(target=folder relative to the archive or None, copies=[folders], source, reason, suggestion)."""
    res = {"target": None, "copies": [], "source": "", "reason": "", "suggestion": ""}
    try:
        text = extract(path, lang)
    except (Unreadable, OSError, subprocess.TimeoutExpired, ValueError) as e:
        res["reason"] = f"not readable: {e}"; return res
    if words(text) < MIN_WORDS:
        res["reason"] = "no text found"; return res
    try:
        ans = classifier.ask(path.name, text)
    except llm.LLMError as e:
        res["reason"] = f"model: {e}"; return res
    res["suggestion"] = describe(ans)
    if ans.confidence < confidence:
        res["reason"] = f"unsure (confidence {ans.confidence:.2f} < {confidence:.2f})"; return res
    res["source"] = f"model {ans.confidence:.2f}: {ans.reason}"
    dated = path.name + " " + text          # a date in the file name counts too
    year_rx = {f["path"]: f["year"] for f in cfg["folders"]}
    label = ans.folder
    if YEAR in label:
        y = year_of(dated, today, year_rx[label])
        if y is None:
            res["reason"] = f"no year found for {label}"; return res
        label = label.replace(YEAR, str(y))
    for k in ans.copies:
        # Copies: the newest date, not the year pattern of that folder (it describes the
        # letters filed *in* that folder, e.g. tax assessments, not the copied ones)
        if YEAR in k:
            y = year_of(dated, today)
            if y is None:
                res["reason"] = f"no year found for the copy to {k}"; return res
            k = k.replace(YEAR, str(y))
        res["copies"].append(k)
    res["target"] = label
    return res


# ----------------------------------------------------------------- Evaluating on the archive
def examples(root: Path, cfg):
    """[(folder path as in folders.yaml, [versions of one document, best text first])] for the
    documents already filed in the described folders ({year}: every year folder below)."""
    out = []
    for f in cfg["folders"]:
        p = f["path"]
        if YEAR in p:
            base = root / p.split("/" + YEAR)[0]
            dirs = sorted(d for d in base.iterdir() if d.is_dir() and YEAR_DIR.fullmatch(d.name))
        else:
            dirs = [root / p]
        for d in dirs:
            groups = defaultdict(list)
            for n in sorted(os.listdir(d)):
                if n.startswith(".") or archive.is_temp(n) or not (d / n).is_file() or (d / n).is_symlink():
                    continue
                groups[versions.document_of(n)].append(n)
            for names in groups.values():
                out.append((p, [d / n for n in sorted(names, key=lambda x: (versions.preference(x), x))]))
    return out

def first_text(paths, lang):
    """Text of the first version that has some (no OCR: ordnig's PDF/A copies carry it)."""
    for path in paths:
        try:
            text = extract(path, lang, ocr=False)
        except (Unreadable, OSError, subprocess.TimeoutExpired, ValueError):
            continue
        if words(text) >= MIN_WORDS:
            return path, text
    return None, ""

def evaluate(classifier, root: Path, cfg, sample, lang, today, rng, confidence):
    """Asks the model about filed documents as if they were new and compares with their folder."""
    docs = examples(root, cfg)
    rng.shuffle(docs)
    year_rx = {f["path"]: f["year"] for f in cfg["folders"]}
    asked, errors, no_text, seconds = [], Counter(), 0, 0.0
    years = []                                             # (year folder right?, year found?)
    for label, paths in docs:
        if len(asked) + sum(errors.values()) >= sample:
            break
        path, text = first_text(paths, lang)
        if path is None:
            no_text += 1; continue
        progress(f"Evaluating {len(asked) + sum(errors.values()) + 1}/{min(sample, len(docs))}: {path.name}")
        if YEAR in label:
            y = year_of(path.name + " " + text, today, year_rx[label])
            years.append((y is not None and str(y) in path.relative_to(root).parts, y is not None))
        t0 = time.monotonic()
        try:
            ans = classifier.ask(path.name, text)
        except llm.LLMError as e:
            errors[str(e)[:80]] += 1; continue
        finally:
            seconds += time.monotonic() - t0
        asked.append((label, ans))
    progress_done()
    n = len(asked) + sum(errors.values())
    rows = []
    for t in sorted({0.5, 0.6, 0.7, 0.8, 0.9, confidence}):
        auto = [(label, a) for label, a in asked if a.confidence >= t]
        rows.append((t, len(auto), sum(1 for label, a in auto if a.folder == label)))
    confusions = Counter((label, a.folder) for label, a in asked if a.folder != label)
    return {"n": n, "rows": rows, "confusions": confusions, "errors": errors, "no_text": no_text,
            "seconds": seconds / n if n else 0, "years": years, "documents": len(docs)}


# ----------------------------------------------------------------- Safety checks
def check_mounts(root: Path):
    """An empty mount point is almost always a share that was not mounted on the host
    (docker -v then creates an empty folder)."""
    for d in [root] + sorted(p for p in root.iterdir() if p.is_dir() and not p.is_symlink()):
        if os.path.ismount(d) and not any(d.iterdir()):
            sys.exit(f"{d} is empty – is the share mounted on the host?")


# ----------------------------------------------------------------- Moving safely
def sha256(p: Path):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()

def free_name(folder: Path, name: str, reserved: set):
    """name, else name_2, name_3 … (never overwrite, not even within one run)."""
    cand = folder / name
    stem, suf = Path(name).stem, Path(name).suffix
    i = 2
    while cand.exists() or str(cand).casefold() in reserved:
        cand = folder / f"{stem}_{i}{suf}"; i += 1
    reserved.add(str(cand).casefold())
    return cand

def same_file_in(folder: Path, src: Path):
    """Same content already in the target folder? -> path or None."""
    if not folder.is_dir():
        return None
    size, digest = src.stat().st_size, None
    for f in folder.iterdir():
        if f.is_file() and f.stat().st_size == size:
            digest = digest or sha256(src)
            if sha256(f) == digest:
                return f
    return None

def copy_safely(src: Path, dst: Path):
    """Copies via a temporary file, checks by SHA-256 and never overwrites."""
    if dst.exists():
        raise FileExistsError(dst)
    tmp = dst.with_name(f".{dst.name}.ordnig-tmp")
    shutil.copy2(src, tmp)
    with open(tmp, "rb") as f:
        os.fsync(f.fileno())
    if sha256(tmp) != sha256(src):
        tmp.unlink()
        raise OSError(f"copy differs: {dst}")
    if dst.exists():
        tmp.unlink(); raise FileExistsError(dst)
    os.rename(tmp, dst)

def move_safely(src: Path, dst: Path):
    """Moves without data loss: rename on the same drive, else copy + check + delete."""
    if dst.exists():
        raise FileExistsError(dst)
    if src.stat().st_dev == dst.parent.stat().st_dev:
        os.rename(src, dst); return
    copy_safely(src, dst)
    src.unlink()


# ----------------------------------------------------------------- Filing
def file_all(results, root: Path, inbox: Path, review: str, apply: bool):
    """Files the decided inbox files (results of decide with "file"): into the target and its
    copies, or into the review folder. Content already in the target goes to review. Never
    overwrites; moves only with apply. Sets to, copied_to, status (filed, review, error) and,
    when filed, sha256 in each result; a failed copy is an error of its own, the original stays
    filed. -> Counter(filed, review, error, copied)."""
    for r in results:
        if r["target"]:
            dup = same_file_in(root / r["target"], r["file"])
            if dup:
                r.update(target=None, copies=[], reason=f"already filed: {dup.relative_to(root)}")
    reserved, counts = set(), Counter()
    for r in results:
        f = r["file"]
        r["copied_to"], copies = [], []
        if r["target"]:
            dst = free_name(root / r["target"], f.name, reserved)
            r["to"] = str(dst.relative_to(root))
            status = "filed"
            for k in r["copies"]:
                there = same_file_in(root / k, f)
                if there:
                    r["copied_to"].append(f"{there.relative_to(root)} {ALREADY}")
                    continue
                cdst = free_name(root / k, f.name, reserved)
                copies.append(cdst)
                r["copied_to"].append(str(cdst.relative_to(root)))
        else:
            dst = free_name(inbox / review, f.name, reserved)
            r["to"] = f"{review}/{dst.name}"
            status = "review"
        if apply:
            try:
                dst.parent.mkdir(parents=r["target"] is None, exist_ok=True)   # only year folders are new
                if status == "filed":
                    r["sha256"] = sha256(f)  # check recognises rule copies by content, also after a rename
                move_safely(f, dst)
            except OSError as e:
                status, r["reason"] = "error", f"{type(e).__name__}: {e}"
            else:
                for cdst in copies:          # the original is safe; a missing copy is an error of its own
                    try:
                        cdst.parent.mkdir(exist_ok=True)
                        copy_safely(dst, cdst)
                    except OSError as e:
                        r["reason"] += f"copy missing ({cdst.relative_to(root)}): {type(e).__name__}: {e}; "
                        counts["error"] += 1
        r["status"] = status
        counts[status] += 1
        if status == "filed" and copies:
            counts["copied"] += 1
    return counts


# ----------------------------------------------------------------- Flow
def inbox_files(inbox: Path):
    return sorted(p for p in inbox.iterdir()
                  if p.is_file() and not p.name.startswith((".", "~$", "_")) and not p.is_symlink())

def options():
    d = llm.DEFAULTS
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("root", type=Path)
    ap.add_argument("--inbox", type=Path, default=None,
                    help="inbox folder (default <archive>/Inbox)")
    ap.add_argument("--apply", action="store_true", help="really file (otherwise preview)")
    ap.add_argument("--eval", action="store_true", help="measure accuracy on the archive")
    ap.add_argument("--sample", type=int, default=300, help="documents for --eval (default 300)")
    ap.add_argument("--lang", default=migrate.DEFAULT_LANG, help="Tesseract languages (default deu+eng)")
    ap.add_argument("--report", type=Path, default=None, help="write a Markdown report")
    ap.add_argument("--ollama-url", default=os.environ.get("ORDNIG_OLLAMA_URL") or llm.URL,
                    help=f"Ollama server (env ORDNIG_OLLAMA_URL, default {llm.URL})")
    ap.add_argument("--model", default=os.environ.get("ORDNIG_MODEL") or llm.MODEL,
                    help=f"model (env ORDNIG_MODEL, default {llm.MODEL})")
    ap.add_argument("--confidence", type=float, default=d["confidence"],
                    help=f"file only from this confidence on, else review (default {d['confidence']})")
    ap.add_argument("--chars", type=int, default=d["chars"],
                    help=f"characters of the document the model reads (default {d['chars']})")
    ap.add_argument("--timeout", type=int, default=d["timeout"],
                    help=f"seconds per document (default {d['timeout']})")
    ap.add_argument("--num-ctx", type=int, default=d["num_ctx"],
                    help=f"context of the model in tokens (default {d['num_ctx']})")
    args = ap.parse_args()
    if not 0 <= args.confidence <= 1:
        ap.error("--confidence: number between 0 and 1 expected")
    for name, low in (("chars", 100), ("timeout", 1), ("num_ctx", 512), ("sample", 1)):
        if getattr(args, name) < low:
            ap.error(f"--{name.replace('_', '-')}: at least {low}")
    return args

def main():
    args = options()
    root = args.root.resolve()
    if not root.is_dir():
        sys.exit(f"Archive missing: {root}")
    check_mounts(root)
    ostate = state.State(root, args.inbox)
    inbox = ostate.inbox
    missing = [t for t in ("gs", "tesseract", "soffice") if not shutil.which(t)]
    if missing:
        sys.exit(f"Missing tools: {', '.join(missing)}")
    ostate.open()                    # also in preview: one run at a time, format checked
    cfg = load_config(ostate.folders, root)
    review = cfg["review"]
    today = date.today()
    t0 = time.monotonic()
    classifier = llm.Classifier(llm.Ollama(args.ollama_url), args.model, cfg["folders"],
                                chars=args.chars, timeout=args.timeout, num_ctx=args.num_ctx)
    model = [("Folders (folders.yaml)", len(cfg["folders"])),
             ("  with copy_when", sum(1 for f in cfg["folders"] if f["copy_when"])),
             ("Model", args.model), ("Confidence from", f"{args.confidence:.2f}")]
    notes = [f"Folders: {ostate.folders}", f"Ollama: {args.ollama_url}"]

    def prepare():
        progress(f"Loading {args.model} …")
        try:
            classifier.prepare()
        except llm.LLMError as e:
            sys.exit(f"Ollama: {e}")
        progress_done()

    if args.eval:
        prepare()
        ev = evaluate(classifier, root, cfg, args.sample, args.lang, today, random.Random(1), args.confidence)
        if not ev["n"]:
            sys.exit("No documents with text in the described folders – `ordnig run` first?")
        n = ev["n"]
        table = model + [None, ("Checked (sample)", n), ("  without answer", sum(ev["errors"].values())),
                         ("Seconds per document", f"{ev['seconds']:.1f}")]
        for t, auto, right in ev["rows"]:
            mark = " ←" if t == args.confidence else ""
            table.append((f"Confidence ≥ {t:.2f}: automatic / of these right{mark}",
                          f"{auto / n:.0%} / {right / auto:.1%}" if auto else "0% / –"))
        if ev["years"]:
            ny = len(ev["years"])
            table += [None, (f"Year right ({ny} in year folders)", f"{sum(ok for ok, _ in ev['years']) / ny:.1%}"),
                      ("  no year found", sum(1 for _, found in ev["years"] if not found))]
        sec = ["", "## Most frequent confusions", "", "| right | suggested | count |", "|---|---|---:|"]
        sec += [f"| {a} | {b} | {c} |" for (a, b), c in ev["confusions"].most_common(20)]
        if ev["errors"]:
            sec += ["", "## Without answer", "", "| reason | count |", "|---|---:|"]
            sec += [f"| {r} | {c} |" for r, c in ev["errors"].most_common()]
        notes += [f"Documents in the described folders: {ev['documents']} (without text skipped: {ev['no_text']})",
                  "Copies (copy_when) are not measured: the archive does not say which were intended.",
                  f"Run time {report.duration(time.monotonic() - t0)}"]
        write_eval(args.report, root, table, notes, sec)
        report.console_table("Inbox: evaluation", table, notes + [f"Details: {args.report}" if args.report else ""])
        return state.OK

    if args.apply:
        ostate.check_sort_log()                               # before the first move
    files = inbox_files(inbox)
    if files:                        # no model load for an empty inbox (timer runs)
        prepare()
    results = []
    for i, f in enumerate(files, 1):
        progress(f"Sorting {i}/{len(files)}: {f.name}")
        results.append({**decide(f, cfg, classifier, args.lang, today, args.confidence), "file": f})
    progress_done()
    counts = file_all(results, root, inbox, review, args.apply)

    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    if args.apply:
        ostate.append_sort([dict(time=stamp, file=r["file"].name, status=r["status"], to=r["to"],
                             copies=r["copied_to"], source=r["source"], reason=r["reason"],
                             sha256=r.get("sha256", "")) for r in results])
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        with open(args.report.with_suffix(".csv"), "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["file", "status", "to", "copies", "source", "reason", "suggestion", "time"])
            for r in results:
                w.writerow([r["file"].name, r["status"], r["to"], state.COPY_SEP.join(r["copied_to"]),
                            r["source"], r["reason"], r["suggestion"], stamp])
    verb = "filed" if args.apply else "would be filed"
    table = [("In the inbox", len(files)), (f"  {verb}", counts["filed"]),
             ("    of these also copied", counts["copied"]), (f"  to {review}", counts["review"])] + \
            ([("  Errors", counts["error"])] if counts["error"] else []) + [None] + model
    notes += ["" if args.apply else "Preview – nothing moved. To file: ordnig sort --apply",
              f"Run time {report.duration(time.monotonic() - t0)}"]
    write_sort_report(args.report, root, inbox, results, table, notes, args.apply)
    report.console_table("Inbox" + ("" if args.apply else " (preview)"), table,
                          notes + [f"Details: {args.report}" if args.report else ""])
    if counts["error"]:
        return state.ERROR
    waiting = len(inbox_files(inbox / review)) if (inbox / review).is_dir() else 0
    if not args.apply:
        waiting += counts["review"]
    return state.REVIEW if waiting else state.OK

ALREADY = "(already there)"

def write_sort_report(path, root, inbox, results, table, notes, applied):
    if not path:
        return
    rel_inbox = str(inbox.relative_to(root)) if inbox.is_relative_to(root) else inbox.name
    tree = {}
    for r in results:
        if r["status"] == "filed":
            tree[r["to"]] = f"{'✓' if applied else '→'} from the inbox ({r['source']})" + \
                (f" ✗ {r['reason']}" if r["reason"] else "")
            for k in r["copied_to"]:
                if not k.endswith(ALREADY):
                    tree[k] = f"{'✓' if applied else '→'} copy of {r['to']}"
        else:
            mark = "✗" if r["status"] == "error" else "⊘"
            key = r["file"].name if r["status"] == "error" else r["to"]
            tree[f"{rel_inbox}/{key}"] = f"{mark} {r['reason']}" + \
                (f"; suggestion: {r['suggestion']}" if r["suggestion"] else "")
    title = "Inbox sorted" if applied else "Inbox (preview)"
    report.write_markdown(path, title, inbox, report.tree(root.name, tree), table, notes)

def write_eval(path, root, table, notes, sections):
    if not path:
        return
    report.write_markdown(path, "Inbox: evaluation", root, [f"{root.name}/  —  see the tables below"], table, notes, sections)

if __name__ == "__main__":
    state.run(main)
