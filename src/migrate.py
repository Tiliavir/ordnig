#!/usr/bin/env python3
"""
migrate.py – puts archival versions next to every file:

  Office file (doc, docx, xls, ppt, rtf, wpd, wps, sxw, …)
      -> ODF counterpart next to it (.odt / .ods / .odp)
      -> PDF/A-2u with OCR text layer next to it
  ODF file (odt, ods, odp)   -> PDF/A-2u next to it
  PDF                        -> <name>_pdfa.pdf (OCR for pages without text, PDF/A-2u)
  Images (only with --images) -> PDF/A-2u with OCR (for scans as TIFF/JPG/PNG)

Originals are NEVER changed or deleted. Existing targets are not overwritten.
Without --apply nothing happens except a preview.

PDF/A-2u is only declared when veraPDF confirms the file as 2u. If the check fails
(e.g. symbol fonts without Unicode mapping), the file stays 2b and the log says so.
Without veraPDF installed: 2b, status "unchecked".

Requirements (Debian/Ubuntu):
  sudo apt install libreoffice ocrmypdf tesseract-ocr-deu ghostscript img2pdf
  veraPDF: https://verapdf.org/software/ (installer, Java) – command `verapdf` on the PATH
  Optional for Fraktur: tesseract-ocr-script-latn or tessdata "deu_latf"

Usage:
  python3 migrate.py /archive                    # preview
  python3 migrate.py /archive --apply            # run
  python3 migrate.py /archive --apply --images tif,tiff --lang deu+eng -j 4
The log is <inbox>/.ordnig/run-log.csv (inbox: <archive>/Inbox or --inbox); repeated runs
skip what is done and continue after errors. Its paths are relative to the archive, so
they survive any mount layout. The inbox is not converted: sort files the mail, the next
run converts it where it landed.
"""
import argparse, os, re, shutil, subprocess, sys, tempfile, time
from concurrent.futures import ProcessPoolExecutor, as_completed
from collections import Counter, defaultdict
from pathlib import Path
import importlib.util

def _load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parent / f"{name}.py")
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    return mod
state, archive, versions, report = _load("state"), _load("archive"), _load("versions"), _load("report")
progress, progress_done = report.progress, report.progress_done

ODF, ODF_FOR = versions.ODF, versions.ODF_FOR
PDF_FILTER = {"odt": "writer_pdf_Export", "ods": "calc_pdf_Export", "odp": "impress_pdf_Export"}
VERA_BATCH = 50


# ----------------------------------------------------------------- Helpers
def run(cmd, timeout=900, tail=1500, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout, **kw)
    out = r.stdout + r.stderr
    return r.returncode, out[-tail:] if tail else out

RESERVED = set()

def free_target(candidates):
    """First of the names (versions.copy_names) that is free, else None.
    Targets are reserved while planning so parallel jobs do not collide."""
    for cand in candidates:
        key = str(cand).lower()
        if not cand.exists() and key not in RESERVED:
            RESERVED.add(key)
            return cand
    return None

def soffice(src: Path, fmt: str, workdir: Path, profile: Path):
    """Converts with LibreOffice into a temporary folder, returns the result file."""
    out = workdir / "lo"; out.mkdir(exist_ok=True)
    for f in out.iterdir(): f.unlink()
    code, log = run(["soffice", f"-env:UserInstallation=file://{profile}", "--headless", "--norestore",
                     "--convert-to", fmt, "--outdir", str(out), str(src)])
    res = list(out.iterdir())
    if code != 0 or not res:
        raise RuntimeError(f"LibreOffice: {log.strip()[-300:] or 'no output'}")
    return res[0]

def lo_pdfa_filter(kind):
    # PDF/A-2, tagged, fonts embedded
    opts = '{"SelectPdfVersion":{"type":"long","value":"2"},"UseTaggedPDF":{"type":"boolean","value":"true"}}'
    return f"pdf:{PDF_FILTER[kind]}:{opts}"

def page_has_text(page, depth=0):
    """Text = fonts in the resources of the page or its form XObjects."""
    res = page.get("/Resources") if hasattr(page, "get") else None
    if res is None:
        return False
    if res.get("/Font"):
        return True
    if depth < 3:
        for xo in (res.get("/XObject") or {}).values():
            if xo.get("/Subtype") == "/Form" and page_has_text(xo, depth + 1):
                return True
    return False

def inspect_pdf(pdf: Path):
    """(pages, pages without text, PDF/A id such as '2u' or ''). Raises for encrypted/broken files."""
    import pikepdf
    with pikepdf.open(pdf) as p:
        pages = len(p.pages)
        no_text = sum(1 for pg in p.pages if not page_has_text(pg.obj))
        part = conf = ""
        try:
            m = p.open_metadata()
            part, conf = str(m.get("pdfaid:part", "")), str(m.get("pdfaid:conformance", ""))
        except Exception:
            pass
    return pages, no_text, (part + conf.lower()) if part else ""

def ocr_pdfa(src_pdf: Path, dst_pdf: Path, lang: str, image_input=False, fix_scans=False, ocr_jobs=1):
    cmd = ["ocrmypdf", "--output-type", "pdfa-2", "-l", lang, "--jobs", str(ocr_jobs), "--optimize", "1", "-q"]
    if fix_scans:
        cmd += ["--rotate-pages", "--deskew"]   # rotation/skew: ~40 % more time
    cmd += ["--image-dpi", "300"] if image_input else ["--skip-text"]
    code, log = run(cmd + [str(src_pdf), str(dst_pdf)], timeout=3600)
    # 6 = text already there (only without --skip-text), 10 = PDF/A conversion incomplete
    if code not in (0, 10) or not dst_pdf.exists():
        raise RuntimeError(f"ocrmypdf ({code}): {log.strip()[-300:]}")
    return "ocrmypdf: PDF/A only partly reached" if code == 10 else ""

def set_conformance(pdf: Path, level: str):
    import pikepdf
    with pikepdf.open(pdf, allow_overwriting_input=True) as p:
        with p.open_metadata(set_pikepdf_as_editor=False) as m:
            m["pdfaid:part"] = "2"
            m["pdfaid:conformance"] = level
        p.save(pdf)

def verapdf(pdf: Path, flavour: str):
    if not shutil.which("verapdf"):
        return None
    _, out = run(["verapdf", "--flavour", flavour, str(pdf)], timeout=1800, tail=None)
    if 'isCompliant="true"' in out or re.search(r"\bPASS\b", out):
        return True
    return False

def parse_verapdf(xml_text: str):
    """veraPDF XML (several jobs) -> {file name: compliant?}."""
    import xml.etree.ElementTree as ET
    out = {}
    root = ET.fromstring(xml_text[xml_text.index("<"):])
    for job in root.iter():
        if not job.tag.endswith("job"):
            continue
        name = next((e.text for e in job.iter() if e.tag.endswith("name") and e.text), None)
        rep = next((e for e in job.iter() if e.tag.endswith("validationReport")), None)
        if name:
            out[Path(name).name] = rep is not None and rep.get("isCompliant") == "true"
    return out

def verapdf_batch(pdfs, flavour):
    """One JVM start for many files. Falls back to single calls if the output cannot be read."""
    if not pdfs:
        return {}, True
    _, out = run(["verapdf", "--flavour", flavour, *map(str, pdfs)], timeout=3600, tail=None)
    try:
        res = parse_verapdf(out)
        if all(p.name in res for p in pdfs):
            return {p: res[p.name] for p in pdfs}, True
    except Exception:
        pass
    # output not readable: check one by one and say so in the log (no silent fallback)
    return {p: bool(verapdf(p, flavour)) for p in pdfs}, False

def validate_all(targets, progress_cb=lambda i, n: None):
    """targets: finished PDFs (declared 2b). Checks copies for 2u, then 2b if needed, and replaces
    the target only with exactly the checked copy. -> {target: (pdfa, note)}"""
    results = {}
    for i in range(0, len(targets), VERA_BATCH):
        chunk = targets[i:i + VERA_BATCH]
        progress_cb(i, len(targets))
        with tempfile.TemporaryDirectory(prefix="vera_") as td:
            copies = {}
            for k, t in enumerate(chunk):
                c = Path(td) / f"{k:04d}.pdf"
                shutil.copy2(t, c); set_conformance(c, "U"); copies[c] = t
            ok_u, batch_u = verapdf_batch(list(copies), "2u")
            failed = [c for c, ok in ok_u.items() if not ok]
            for c in failed:
                set_conformance(c, "B")
            ok_b, batch_b = verapdf_batch(failed, "2b") if failed else ({}, True)
            note = "" if batch_u and batch_b else " (single checks: veraPDF batch output not readable)"
            for c, t in copies.items():
                results[t] = _verdict(c, t, ok_u[c], ok_b.get(c), note)
    return results

def _verdict(checked: Path, target: Path, ok_u, ok_b, note):
    """2u: the checked copy replaces the target (keeping its dates); 2b: the target stays."""
    if ok_u:
        st = target.stat(); shutil.copyfile(checked, target); os.utime(target, (st.st_atime, st.st_mtime))
        return "2u", PASSED + note
    if ok_b:
        return "2b", "2u not met, 2b passed" + note
    return "invalid", "veraPDF: neither 2u nor 2b" + note

def finalize_pdfa(pdf: Path):
    """Declares 2u if veraPDF agrees, else 2b. Returns (pdfa, note)."""
    set_conformance(pdf, "U")
    ok = verapdf(pdf, "2u")
    if ok:
        return "2u", PASSED
    set_conformance(pdf, "B")
    if ok is None:
        return "2b", "unchecked (veraPDF missing) – 2u not declared"
    ok_b = verapdf(pdf, "2b")
    return ("2b", "2u not met, 2b passed") if ok_b else ("invalid", "veraPDF: neither 2u nor 2b")


# ----------------------------------------------------------------- Planning
def plan(root: Path, images: set, done: set, generated: set, info=None, inbox=None):
    """info (dict, optional) collects: already_pdfa (list), scan_pdfs (count).
    The inbox is not converted: sort files the mail first."""
    info = info if info is not None else {}
    info.setdefault("already_pdfa", []); info.setdefault("scan_pdfs", 0)
    jobs = []
    for d, _, filenames in archive.walk(root, inbox):
        for n in filenames:
            p = d / n
            if str(p) in generated or archive.is_temp(n) or p.is_symlink():
                continue
            ext = archive.ext_of(n)
            kind = _kind(p, n, ext, images, done, info)
            if kind:
                jobs.append((kind, p, ext))
    out = []
    for kind, p, ext in jobs:
        if str(p) in done:
            continue
        odf_t = free_target(versions.copy_names(p, ODF_FOR[ext])) if kind == "office" else None
        pdf_t = free_target(versions.pdf_copy_names(p))
        out.append((kind, p, ext, odf_t, pdf_t))
    return out

def _kind(p: Path, n, ext, images, done, info):
    """Job kind for one file, or None. A PDF that already is PDF/A with text is noted, not planned."""
    if ext in ODF_FOR:
        return "office"
    if ext in ODF:
        return "odf"
    if ext == "pdf" and not versions.is_pdfa_copy(n):
        if str(p) not in done:
            try:
                pages, no_text, pdfa = inspect_pdf(p)
            except Exception:
                pages, no_text, pdfa = 0, 0, ""      # encrypted/broken: the job reports the error
            if pdfa and pages and not no_text:
                info["already_pdfa"].append(p)
                return None
            info["scan_pdfs"] += bool(no_text)
        return "pdf"
    return "image" if ext in images else None


# ----------------------------------------------------------------- Running (worker)
TARGET_TAKEN = "target taken"
OUT_PDF = "out.pdf"

def _odf_copy(src: Path, ext, odf_t, work: Path, profile: Path, place, log):
    if not odf_t:
        log("odf", None, "skipped", hint=TARGET_TAKEN)
        return
    try:
        res = soffice(src, ODF_FOR[ext], work, profile)
        place(res, odf_t); log("odf", odf_t, "ok")
    except Exception as e:
        log("odf", odf_t, "error", hint=str(e))

def _pdf_via_office(src: Path, odf_kind, work: Path, profile: Path, lang, opts):
    pdf_source = soffice(src, lo_pdfa_filter(odf_kind), work, profile)
    tmp_out = work / OUT_PDF
    _, no_text, _ = inspect_pdf(pdf_source)
    if no_text:          # e.g. an embedded scan: OCR needed (tagging gets lost)
        hint = ocr_pdfa(pdf_source, tmp_out, lang, **opts)
        return tmp_out, "; ".join(filter(None, [hint, f"OCR for {no_text} page(s) without text"]))
    shutil.move(str(pdf_source), tmp_out)      # LibreOffice PDF/A directly: faster, keeps tagging
    return tmp_out, ""

def _pdf_via_image(src: Path, work: Path, lang, opts):
    tmp_in = work / "in.pdf"
    code, out = run(["img2pdf", "-o", str(tmp_in), str(src)])   # also multi-page TIFFs
    if code != 0:
        raise RuntimeError(f"img2pdf: {out[-300:]}")
    tmp_out = work / OUT_PDF
    return tmp_out, ocr_pdfa(tmp_in, tmp_out, lang, image_input=True, **opts)

def _pdfa(kind, src: Path, ext, work: Path, profile: Path, lang, opts):
    """-> (PDF/A file in work, hint), not yet declared 2u."""
    if kind == "office":
        return _pdf_via_office(src, ODF_FOR[ext], work, profile, lang, opts)
    if kind == "odf":
        return _pdf_via_office(src, ODF[ext], work, profile, lang, opts)
    if kind == "pdf":
        tmp_out = work / OUT_PDF
        return tmp_out, ocr_pdfa(src, tmp_out, lang, **opts)
    return _pdf_via_image(src, work, lang, opts)

def _declare(pdf: Path, defer_validation):
    if defer_validation:     # veraPDF later in a batch; until then honestly 2b
        set_conformance(pdf, "B")
        return "2b", PENDING
    return finalize_pdfa(pdf)

def process(job, lang, fix_scans=False, ocr_jobs=1, defer_validation=False):
    kind, src, ext, odf_t, pdf_t = job
    rows = []
    t0 = time.monotonic()
    opts = {"fix_scans": fix_scans, "ocr_jobs": ocr_jobs}
    def log(action, target, status, pdfa="", hint=""):
        rows.append({"source": str(src), "action": action, "target": str(target or ""), "status": status,
                     "pdfa": pdfa, "note": hint, "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                     "seconds": f"{time.monotonic() - t0:.1f}"})
    with tempfile.TemporaryDirectory(prefix="mig_") as td:
        work = Path(td); profile = work / "profile"
        mtime = src.stat().st_mtime
        def place(tmp: Path, target: Path):
            shutil.move(str(tmp), target)
            os.utime(target, (mtime, mtime))          # keep the date of the original
        try:
            if kind == "office":
                _odf_copy(src, ext, odf_t, work, profile, place, log)
            if pdf_t:
                tmp_out, hint = _pdfa(kind, src, ext, work, profile, lang, opts)
                pdfa, vhint = _declare(tmp_out, defer_validation)
                place(tmp_out, pdf_t)
                log("pdfa", pdf_t, "ok" if pdfa != "invalid" else "warning", pdfa, "; ".join(filter(None, [hint, vhint])))
            else:
                log("pdfa", None, "skipped", hint=TARGET_TAKEN)
        except Exception as e:
            msg = str(e)
            if "encrypt" in msg.lower(): msg = "PDF encrypted – please unlock it by hand"
            log("pdfa", None, "error", hint=msg)
    return rows


# ----------------------------------------------------------------- Output
# Image formats: TIFF is almost always a scan -> suggested; the rest are mostly photos -> only a hint.
IMAGE_SCAN = ("tif", "tiff")
IMAGE_MAYBE = ("jpg", "jpeg", "png", "bmp", "gif", "jp2", "webp")
DEFAULT_LANG = "deu+eng"

def count_images(root: Path, images: set, done: set, generated: set, inbox=None):
    """Images that are not planned yet (not in --images, not done)."""
    c = Counter()
    for d, _, filenames in archive.walk(root, inbox):
        for n in filenames:
            ext = archive.ext_of(n)
            p = str(d / n)
            if ext in IMAGE_SCAN + IMAGE_MAYBE and ext not in images and p not in done and p not in generated:
                c[ext] += 1
    return c

def suggest(images: set, lang: str, jobs, found: Counter, planned: int, scan_pdfs=0, fix_scans=False):
    """Suggested run call + hints. jobs=None: default."""
    want = set(images) | {e for e in IMAGE_SCAN if found[e]}
    if not planned and not want - set(images):
        return None, ["Nothing to do – all done."]
    cmd = ["ordnig run"]
    if want: cmd.append("--images " + ",".join(sorted(want)))
    if lang != DEFAULT_LANG: cmd.append(f"--lang {lang}")
    if jobs: cmd.append(f"-j {jobs}")
    if fix_scans: cmd.append("--fix-scans")
    hints = []
    scans = sum(found[e] for e in IMAGE_SCAN)
    if scans: hints.append(f"{scans} TIFF files found → planned as scans (OCR → PDF/A).")
    maybe = [(e, found[e]) for e in IMAGE_MAYBE if found[e]]
    if maybe:
        lst = ", ".join(f"{n} .{e}" for e, n in maybe)
        hints.append(f"Not planned: {lst} – mostly photos. If they are scans: --images "
                     + ",".join(sorted(want | {e for e, _ in maybe})))
    if (scans or scan_pdfs) and not fix_scans:
        what = " and ".join(filter(None, [f"{scans} TIFF" if scans else "", f"{scan_pdfs} PDF with scanned pages" if scan_pdfs else ""]))
        hints.append(f"Scans ({what}): rotated or skewed? Then also --fix-scans (≈ 40 % more time).")
    return " ".join(cmd), hints

KIND_LABEL = {"office": "Office → ODF + PDF/A", "odf": "ODF → PDF/A", "pdf": "PDF → PDF/A + OCR", "image": "Image → PDF/A + OCR"}
PASSED = "veraPDF passed"
PENDING = "veraPDF check pending"


def parse_args():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("root", type=Path)
    ap.add_argument("--apply", action="store_true", help="really run (otherwise preview)")
    ap.add_argument("--images", default="", help="image extensions for OCR PDF, e.g. tif,tiff,png")
    ap.add_argument("--lang", default=DEFAULT_LANG, help="Tesseract languages (default deu+eng)")
    ap.add_argument("--fix-scans", action="store_true",
                    help="rotate and deskew scans automatically (≈ 40 %% more OCR time)")
    ap.add_argument("-j", "--jobs", type=int, default=None, help="files in parallel (default: number of CPUs)")
    ap.add_argument("--inbox", type=Path, default=None,
                    help="inbox folder; it holds .ordnig/ with the log (default <root>/Inbox)")
    ap.add_argument("--report", type=Path, default=None, help="write a Markdown tree report")
    return ap.parse_args()


def _planned_targets(job):
    """(preview note, number of targets taken) for one job."""
    kind, _, _, odf_t, pdf_t = job
    targets = [pdf_t.name if pdf_t else "⊘ PDF (target taken)"]
    if kind == "office":
        targets.insert(0, odf_t.name if odf_t else "⊘ ODF (target taken)")
    return "→ " + " · ".join(targets), (kind == "office" and odf_t is None) + (pdf_t is None)

def preview(args, ctx):
    """The plan as report and table; nothing is written to the archive."""
    root, jobs, info, inbox = ctx["root"], ctx["jobs"], ctx["info"], ctx["inbox"]
    notes, kinds, blocked = {}, Counter(), 0
    for j in jobs:
        kinds[j[0]] += 1
        notes[ctx["rel"](j[1])], taken = _planned_targets(j)
        blocked += taken
    for p in info["already_pdfa"]:
        notes[ctx["rel"](p)] = "⊘ already PDF/A with text"
    table = [("Planned", len(jobs))] + [(f"  {KIND_LABEL[k]}", kinds[k]) for k in KIND_LABEL if kinds[k]]
    table += [None, ("Target taken (skipped)", blocked)] + ctx["already"] + [("Already done", len(ctx["done"]))]
    found = count_images(root, ctx["images"], ctx["done"], ctx["generated"], inbox)
    if found:
        table.append(("Images not planned", sum(found.values())))
    cmd, hints = suggest(ctx["images"], args.lang, ctx["jobs_given"], found, len(jobs), info["scan_pdfs"], args.fix_scans)
    inbox_note = (f"Inbox left out: {inbox} (converted after filing)" if inbox.is_dir() else
                  f"No inbox at {inbox}: run --apply needs it for its state (create it or --inbox)")
    foot = [ctx["vera_note"], f"Missing tools: {', '.join(ctx['missing'])}" if ctx["missing"] else "", inbox_note]
    advice = ([f"Suggestion: {cmd}", "            (same docker call, archive without :ro – take a snapshot first)"]
              if cmd else []) + hints
    report.write_markdown(args.report, "Conversion plan", root, report.tree(root.name, notes), table,
                          foot + [f"Suggestion: `{cmd}`" if cmd else ""] + hints)
    report.console_table("Conversion (preview)", table,
                         foot + [f"Details: {args.report}" if args.report else ""] + [""] + advice)


def convert(args, jobs, ocr_jobs, has_vera, put):
    """Runs the jobs in parallel; -> {source: [log rows]}."""
    results = defaultdict(list)
    with ProcessPoolExecutor(max_workers=args.jobs) as ex:
        futs = {ex.submit(process, j, args.lang, args.fix_scans, ocr_jobs, has_vera): j for j in jobs}
        for i, f in enumerate(as_completed(futs), 1):
            j = futs[f]
            try:
                rows = f.result()
            except Exception as e:
                rows = [{"source": str(j[1]), "action": "pdfa", "target": "", "status": "error", "pdfa": "",
                         "note": str(e), "time": time.strftime("%Y-%m-%d %H:%M:%S"), "seconds": ""}]
            for r in rows:
                put(r); results[r["source"]].append(r)
            progress(f"Converting {i}/{len(jobs)}: {j[1].name}")
    return results

def validate_pending(results, put):
    """veraPDF in batches: one JVM start per 50 files instead of one or two per file."""
    pending = [r for rows in results.values() for r in rows
               if r["action"] == "pdfa" and r["note"].endswith(PENDING)]
    if not pending:
        return
    t_v = time.monotonic()
    verdict = validate_all([Path(r["target"]) for r in pending], lambda i, n: progress(f"veraPDF {i}/{n}"))
    per_file = (time.monotonic() - t_v) / len(pending)
    for r in pending:
        pdfa, vhint = verdict[Path(r["target"])]
        r["pdfa"] = pdfa
        r["status"] = "ok" if pdfa != "invalid" else "warning"
        r["note"] = "; ".join(filter(None, [r["note"].replace(PENDING, "").strip("; "), vhint]))
        r["seconds"] = f"{float(r['seconds'] or 0) + per_file:.1f}"
        r["time"] = time.strftime("%Y-%m-%d %H:%M:%S")
        put(r)      # the newer row wins


def _result_bit(r, c: Counter):
    """One target of one source for the report tree; counts into c."""
    name = Path(r["target"]).name if r["target"] else r["action"].upper()
    level = f" ({r['pdfa']})" if r["pdfa"] else ""
    if r["status"] == "skipped":
        c["skip"] += 1
        return f"⊘ {name}: {r['note']}"
    if r["status"] != "ok":
        c["fail"] += 1
        return f"✗ {name}: {r['note'] or r['status']}{level}"
    c["odf_ok" if r["action"] == "odf" else f"pdf_{r['pdfa']}"] += 1
    note = f" – {r['note']}" if r["pdfa"] and r["note"] and "passed" not in r["note"] else ""
    return f"✓ {name}{level}{note}"

def summary(args, ctx, results, wall, ostate, ocr_jobs):
    """Report and table of a run; -> exit code."""
    c = Counter()
    notes, durations = {}, []
    for src, rows in results.items():
        secs = max((float(r["seconds"]) for r in rows if r.get("seconds")), default=0)
        durations.append((secs, ctx["rel"](src)))
        notes[ctx["rel"](src)] = " · ".join(_result_bit(r, c) for r in rows) + f" · {secs:.1f} s"
    for p in ctx["info"]["already_pdfa"]:
        notes[ctx["rel"](p)] = "⊘ already PDF/A with text"
    durations.sort(reverse=True)
    table = [("Files processed", len(results)), ("  ODF created", c["odf_ok"]), ("  PDF/A-2u", c["pdf_2u"]),
             ("  PDF/A-2b", c["pdf_2b"]), None, ("Errors / invalid", c["fail"]), ("Skipped", c["skip"])] + \
            ctx["already"] + [("Already done (earlier)", len(ctx["done"])), None, ("Run time", report.duration(wall))]
    if results:
        table.append(("  Ø per file (compute time)", f"{sum(d for d, _ in durations) / len(durations):.1f} s"))
    foot = [ctx["vera_note"], f"Log: {ostate.run_log}",
            f"{args.jobs} files in parallel × {ocr_jobs} OCR thread(s)" + (" · --fix-scans" if args.fix_scans else "")]
    slow = []
    if durations:
        slow = ["", "### Slowest files", "", "| Seconds | File |", "|---:|---|"] + \
               [f"| {d:.1f} | `{p}` |" for d, p in durations[:15]]
    report.write_markdown(args.report, "Conversion", ctx["root"], report.tree(ctx["root"].name, notes), table, foot, slow)
    report.console_table("Conversion", table, [foot[0], f"Details: {args.report}" if args.report else foot[1]])
    if args.report and ostate.run_log.exists():
        shutil.copy2(ostate.run_log, args.report.with_name(args.report.stem + "_log.csv"))
    return state.ERROR if c["fail"] else state.OK


def main():
    args = parse_args()
    jobs_given = args.jobs
    cpus = os.cpu_count() or 1
    args.jobs = args.jobs or cpus
    ocr_jobs = max(1, cpus // args.jobs)          # no oversubscription: files × OCR threads ≈ CPUs
    root = args.root.resolve()
    ostate = state.State(root, args.inbox)
    done, generated = ostate.done_and_generated()
    images = {e.strip().lower().lstrip(".") for e in args.images.split(",") if e.strip()}
    progress("Planning …")
    info = {}
    jobs = plan(root, images, done, generated, info, ostate.inbox)
    progress_done()

    missing = [t for t in ("soffice", "ocrmypdf", "img2pdf") if not shutil.which(t)]
    has_vera = bool(shutil.which("verapdf"))
    ctx = {"root": root, "jobs": jobs, "info": info, "inbox": ostate.inbox, "done": done, "generated": generated,
           "images": images, "jobs_given": jobs_given, "missing": missing,
           "vera_note": "" if has_vera else "veraPDF missing: PDFs are declared 2b, not 2u.",
           "rel": lambda p: str(Path(p).relative_to(root)),
           "already": [("Already PDF/A with text (stays)", len(info["already_pdfa"]))] if info["already_pdfa"] else []}
    if not args.apply:
        preview(args, ctx)
        return None
    if missing:
        sys.exit(f"Missing tools: {', '.join(missing)}")

    t_start = time.monotonic()
    ostate.open()
    with ostate.run_log_writer() as put:
        results = convert(args, jobs, ocr_jobs, has_vera, put)
        validate_pending(results, put)
    progress_done()
    return summary(args, ctx, results, time.monotonic() - t_start, ostate, ocr_jobs)

if __name__ == "__main__":
    state.run(main)
