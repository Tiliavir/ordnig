"""
versions.py – one document, several versions: the names run gives its archival copies, and the
way back from any of those names to the document.

  letter.doc  -> letter.odt (or letter.doc.odt) and letter.pdf (or letter.doc.pdf)
  letter.odt  -> letter.pdf (or letter.odt.pdf)
  scan.pdf    -> scan_pdfa.pdf (or scan.pdf_pdfa.pdf)
  scan.tif    -> scan.pdf (or scan.tif.pdf)

run writes these names and sort reads them back (it learns once per document, from the version
with the best text), so both sides live here and a test pins that they agree.
"""
from pathlib import Path

# Office formats and their OpenDocument counterpart
TEXT = {"doc", "docx", "docm", "dot", "dotx", "rtf", "wpd", "wp", "wps", "wri", "lwp", "sxw", "sdw",
        "pages", "txt"}
CALC = {"xls", "xlsx", "xlsm", "xlt", "xltx", "wks", "wk1", "123", "sxc", "sdc", "numbers", "dbf"}
IMPRESS = {"ppt", "pptx", "pptm", "pps", "ppsx", "pot", "potx", "sxi", "sdd", "key"}
ODF = {"odt": "odt", "ods": "ods", "odp": "odp", "fodt": "odt", "fods": "ods", "fodp": "odp"}
ODF_FOR = {**dict.fromkeys(TEXT - {"txt"}, "odt"), **dict.fromkeys(CALC - {"dbf"}, "ods"),
           **dict.fromkeys(IMPRESS, "odp")}
IMAGES = {"jpg", "jpeg", "png", "tif", "tiff", "bmp", "gif", "webp", "jp2", "pnm"}
PDFA = "_pdfa"                    # suffix of the PDF/A copy of a PDF
# Extensions a version of a document may carry; stripped to find the document.
KNOWN = set(ODF_FOR) | set(ODF) | IMAGES | {"pdf", "txt", "eml", "html", "htm"}
# Versions in order of preference for reading text: ordnig's PDF/A copies have OCR text.
PREFER = [PDFA + ".pdf", ".pdf", ".odt", ".ods", ".odp", ".docx", ".xlsx", ".pptx", ".eml", ".txt"]


def copy_names(src: Path, ext: str, suffix=""):
    """Names for the copy of src with extension ext, in order: letter.odt, then letter.doc.odt."""
    return [src.with_name(src.stem + suffix + "." + ext), src.with_name(src.name + suffix + "." + ext)]


def pdf_copy_names(src: Path):
    """Names for the PDF/A copy of src: a PDF gets the _pdfa suffix, anything else becomes .pdf."""
    return copy_names(src, "pdf", PDFA if src.suffix.lower() == ".pdf" else "")


def is_pdfa_copy(name: str):
    """A PDF/A copy of a PDF (never converted again)."""
    return name.lower().endswith(PDFA + ".pdf")


def document_of(name: str):
    """x.doc, x.odt, x.pdf, x_pdfa.pdf, x.doc.odt, x.pdf_pdfa.pdf -> 'x' (one document)."""
    stem, last = name.lower(), None
    while stem != last:
        last = stem
        if "." in stem and stem.rsplit(".", 1)[1] in KNOWN:
            stem = stem.rsplit(".", 1)[0]
        if stem.endswith(PDFA):
            stem = stem[:-len(PDFA)]
    return stem


def preference(name: str):
    """Rank of a version for reading text (lower is better); len(PREFER) for all others."""
    n = name.lower()
    return next((i for i, suffix in enumerate(PREFER) if n.endswith(suffix)), len(PREFER))
