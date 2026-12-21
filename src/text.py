"""
text.py – the text of a document, for the language model of `sort`.

Interface:
  read(path, lang)     -> text of one inbox file (OCR for scans); Unreadable, or NoText if it
                          reads but has no usable text
  best(versions, lang) -> (path, text) of the first version with text, else (None, "");
                          without OCR (for --eval: ordnig's PDF/A copies carry the OCR text)
Every failure of a reader (broken file, missing tool, timeout) is an Unreadable with the reason.
Text is whitespace-normalised and cut to MAX_CHARS; "no text" means fewer than MIN_WORDS words.

Readers: PDF (Ghostscript, first PAGES pages; too little text: OCR via Tesseract), images (OCR),
ODF and flat ODF, OOXML (docx, xlsx, pptx), e-mail (.eml), HTML, plain text, legacy office files
(LibreOffice -> PDF).
"""
import email, html, importlib.util, re, subprocess, tempfile, zipfile
from email import policy
from pathlib import Path

def _load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parent / f"{name}.py")
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    return mod
archive, versions = _load("archive"), _load("versions")
migrate = _load("migrate")             # LibreOffice for legacy office files

MIN_WORDS = 8            # fewer words: no usable text
MAX_CHARS = 8000         # read per document (letterhead, subject, first pages); the model gets --chars
PAGES = 3                # pages read from PDFs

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


class NoText(Unreadable):
    """File reads, but has fewer than MIN_WORDS words (an empty scan, a short note)."""


def read(path: Path, lang: str):
    """Text of an inbox file, with OCR. Unreadable if it cannot be read, NoText if it has no text."""
    text = _extract(path, lang, ocr=True)
    if _words(text) < MIN_WORDS:
        raise NoText("no text found")
    return text


def best(paths, lang: str):
    """(path, text) of the first version with text, in the order given; (None, "") if none.
    No OCR: too slow for many archived documents."""
    for path in paths:
        try:
            text = _extract(path, lang, ocr=False)
        except Unreadable:
            continue
        if _words(text) >= MIN_WORDS:
            return path, text
    return None, ""


# ----------------------------------------------------------------- Readers
def _extract(p: Path, lang: str, ocr: bool):
    try:
        text = _raw(p, archive.ext_of(p.name), lang, ocr)
    except (OSError, subprocess.TimeoutExpired, ValueError, LookupError) as e:
        raise Unreadable(f"{type(e).__name__}: {e}") from None
    return re.sub(r"\s+", " ", text).strip()[:MAX_CHARS]

def _read_pdf(p: Path, ext, lang, ocr):
    text = _pdf(p)
    return _ocr_pdf(p, lang) if ocr and _words(text) < MIN_WORDS else text

def _read_odf(p: Path, ext, lang, ocr):
    return _xml(p.read_bytes()) if ext.startswith("f") else _zip(p, ext)     # flat ODF is plain XML

# (extensions, reader(path, ext, lang, ocr)); without OCR (--eval) images and legacy office give no
# text: ordnig's ODF/PDF copy provides it.
READERS = (
    ({"pdf"}, _read_pdf),
    (IMAGES, lambda p, ext, lang, ocr: _ocr_image(p, lang) if ocr else ""),
    (ODF_EXT, _read_odf),
    (OOXML, lambda p, ext, lang, ocr: _zip(p, ext)),
    ({"eml"}, lambda p, ext, lang, ocr: _eml(p)),
    (PLAIN, lambda p, ext, lang, ocr: _decode(p.read_bytes()[:200_000])),
    (HTML_EXT, lambda p, ext, lang, ocr: _strip_tags(_decode(p.read_bytes()[:500_000]))),
    (LEGACY, lambda p, ext, lang, ocr: _legacy(p) if ocr else ""),
)

def _raw(p: Path, ext: str, lang: str, ocr: bool):
    for exts, read in READERS:
        if ext in exts:
            return read(p, ext, lang, ocr)
    raise Unreadable(f"format .{ext or '(no extension)'} is not read")

def _words(text):
    return len(re.findall(r"[^\W\d_]{2,}", text))

def _run(cmd, timeout=600):
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout)
    if r.returncode != 0:
        raise Unreadable(f"{cmd[0]}: {(r.stderr or r.stdout).strip()[-200:] or f'code {r.returncode}'}")
    return r.stdout

def _pdf(p: Path):
    return _run(["gs", "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER", "-sDEVICE=txtwrite",
                 "-dFirstPage=1", f"-dLastPage={PAGES}", "-o", "-", str(p)])

def _ocr_pdf(p: Path, lang: str):
    with tempfile.TemporaryDirectory(prefix="sort_") as td:
        _run(["gs", "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER", "-sDEVICE=pnggray", "-r300",
              "-dFirstPage=1", f"-dLastPage={PAGES}", "-o", f"{td}/s%03d.png", str(p)])
        return "\n".join(_ocr_image(f, lang) for f in sorted(Path(td).glob("s*.png")))

def _ocr_image(p: Path, lang: str):
    return _run(["tesseract", str(p), "stdout", "-l", lang, "--psm", "3"], timeout=900)

def _xml(data: bytes):
    t = re.sub(rb"<(text:p|text:h|w:p|a:p|table:table-row)\b", rb"\n<\1", data)
    t = re.sub(rb"<[^>]+>", b" ", t)
    return html.unescape(t.decode("utf-8", "replace"))

def _zip(p: Path, ext: str):
    try:
        with zipfile.ZipFile(p) as z:
            if ext in ODF_EXT:
                names = ["content.xml"]
            else:
                pre = OOXML[ext][0]
                names = sorted(n for n in z.namelist() if n.startswith(pre) and n.endswith(".xml")) \
                    if pre.endswith("/") else [pre]
            return "\n".join(_xml(z.read(n)) for n in names)
    except (zipfile.BadZipFile, KeyError) as e:
        raise Unreadable(f"broken .{ext} file: {e}") from None

def _decode(data: bytes):
    for enc in ("utf-8", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    return data.decode("latin-1")

def _strip_tags(text: str):
    return html.unescape(re.sub(r"<[^>]+>", " ", text))

def _eml(p: Path):
    msg = email.message_from_bytes(p.read_bytes(), policy=policy.default)
    head = f"{msg.get('subject', '')}\n{msg.get('from', '')}\n{msg.get('date', '')}"
    body = msg.get_body(preferencelist=("plain", "html"))
    text = body.get_content() if body else ""
    if body and body.get_content_type() == "text/html":
        text = _strip_tags(text)
    return head + "\n" + text

def _legacy(p: Path):
    with tempfile.TemporaryDirectory(prefix="sort_") as td:
        try:
            pdf = migrate.soffice(p, "pdf", Path(td), Path(td) / "profile")
        except RuntimeError as e:
            raise Unreadable(str(e)) from None
        return _pdf(pdf)
