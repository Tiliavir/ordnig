#!/usr/bin/env python3
"""
sort.py – files incoming mail from the inbox into the archive.

For every file in the inbox (<archive>/Inbox or --inbox) and its subfolders, one after the other
(left out: the review folder and folders starting with . _ # @):
  1. Read the text (text.py): PDF (no text: OCR), image (OCR), Office/ODF, e-mail (.eml), text.
  2. A local language model (Ollama, see llm.py) gets the file name, the start of the text and
     the folders described in <inbox>/.ordnig/folders.toml; it picks one folder and the copy
     folders whose copy_when condition the document matches (e.g. the tax year).
  3. {year} in a folder (and in copies): the model also gives the year the document is about
     (an annual statement for 2025 sent in 2026 is 2025); it is used only if it is in the document.
  4. Unreadable, no text, no answer, an answer outside folders.toml, confidence below
     --confidence, no year for {year} or already filed: <inbox>/_Review/ (configurable).

Without --apply only a preview (the suggestions are in the report). --eval asks the model about
documents already in the archive and shows how often it would have been right.
Everything that stays between runs lives in <inbox>/.ordnig/ (the container may run on any
machine): folders.toml, sort-log.csv (every filing with --apply), version.json (format version)
and lock (one run at a time).
Exit codes: see state.py (0 ok, 1 file errors, 2 call/setup, 3 locked, 4 review folder not empty).
Files are moved, never overwritten or deleted; across drives they are first copied and
compared by SHA-256, then the original is removed.

Usage:
  python3 sort.py /archive                      # preview
  python3 sort.py /archive --apply              # file
  python3 sort.py /archive --eval               # measure accuracy on the archive
"""
import argparse, csv, hashlib, importlib.util, os, random, re, shutil, sys, time
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

def _load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parent / f"{name}.py")
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    return mod
state, archive, versions, report = _load("state"), _load("archive"), _load("versions"), _load("report")
folders, llm, text = _load("folders"), _load("llm"), _load("text")
migrate = _load("migrate")             # only for the default OCR languages
progress, progress_done = report.progress, report.progress_done

YEAR_DIR = re.compile(r"(19|20)\d\d")
YEAR = folders.YEAR


# ----------------------------------------------------------------- Deciding
def describe(ans):
    """The model's answer for reports: folder, year (confidence: reason) + copies."""
    year = f", year {ans.year}" if ans.year is not None else ""
    return f"{ans.folder}{year} ({ans.confidence:.2f}: {ans.reason})" + \
        (f" + copies {', '.join(ans.copies)}" if ans.copies else "")

def decide(path: Path, cfg, model, lang, today, confidence):
    """-> dict(target=folder relative to the archive or None, copies=[folders], source, reason, suggestion)."""
    res = {"target": None, "copies": [], "source": "", "reason": "", "suggestion": ""}
    try:
        content = text.read(path, lang)
    except text.NoText as e:
        res["reason"] = str(e); return res
    except text.Unreadable as e:
        res["reason"] = f"not readable: {e}"; return res
    try:
        ans = model.ask(path.name, content)
    except llm.LLMError as e:
        res["reason"] = f"model: {e}"; return res
    res["suggestion"] = describe(ans)
    if ans.confidence < confidence:
        res["reason"] = f"unsure (confidence {ans.confidence:.2f} < {confidence:.2f})"; return res
    res["source"] = f"model {ans.confidence:.2f}: {ans.reason}"
    try:                                     # a date in the file name counts too
        res["target"], res["copies"] = cfg.place(ans.folder, ans.copies, ans.year, path.name + " " + content, today)
    except folders.NoYear as e:
        res["reason"] = str(e)
    return res


# ----------------------------------------------------------------- Evaluating on the archive
def examples(root: Path, cfg):
    """[(folder path as in folders.toml, [versions of one document, best text first])] for the
    documents already filed in the described folders ({year}: every year folder below)."""
    return [(p, doc) for p in cfg.paths for d in _folders_of(root, p) for doc in _documents(d)]

def _folders_of(root: Path, p):
    """The archive folders of one entry: every year folder below a {year} entry."""
    if YEAR not in p:
        return [root / p]
    base = root / p.split("/" + YEAR)[0]
    return sorted(d for d in base.iterdir() if d.is_dir() and YEAR_DIR.fullmatch(d.name))

def _documents(d: Path):
    """[versions of one document, best text first] for the files in d."""
    groups = defaultdict(list)
    for n in sorted(os.listdir(d)):
        f = d / n
        if not (n.startswith(".") or archive.is_temp(n) or not f.is_file() or f.is_symlink()):
            groups[versions.document_of(n)].append(n)
    return [[d / n for n in sorted(names, key=lambda x: (versions.preference(x), x))] for names in groups.values()]

def evaluate(model, root: Path, cfg, sample, lang, today, rng, confidence):
    """Asks the model about filed documents as if they were new and compares with their folder."""
    docs = examples(root, cfg)
    rng.shuffle(docs)
    asked, errors, no_text, seconds = [], Counter(), 0, 0.0
    years = []                                             # (year folder right?, year found?)
    for label, paths in docs:
        if len(asked) + sum(errors.values()) >= sample:
            break
        path, content = text.best(paths, lang)
        if path is None:
            no_text += 1; continue
        progress(f"Evaluating {len(asked) + sum(errors.values()) + 1}/{min(sample, len(docs))}: {path.name}")
        t0 = time.monotonic()
        try:
            ans = model.ask(path.name, content)
        except llm.LLMError as e:
            errors[str(e)[:80]] += 1; continue
        finally:
            seconds += time.monotonic() - t0
        asked.append((label, ans))
        if YEAR in label:                     # year folder of the filed document vs. the model's year
            try:
                y = folders.checked_year(ans.year, path.name + " " + content, today)
            except folders.NoYear:
                y = None
            years.append((y is not None and str(y) in path.relative_to(root).parts, y is not None))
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
        dst, copies = _destinations(r, root, inbox, review, reserved)
        status = "filed" if r["target"] else "review"
        if apply:
            status = _move(r, status, dst, copies, root, counts)
        r["status"] = status
        counts[status] += 1
        if status == "filed" and copies:
            counts["copied"] += 1
    return counts

def _destinations(r, root: Path, inbox: Path, review: str, reserved):
    """Free target name and copy names for one result; sets to and copied_to."""
    f = r["file"]
    r["copied_to"], copies = [], []
    if not r["target"]:
        dst = free_name(inbox / review, f.name, reserved)
        r["to"] = f"{review}/{dst.name}"
        return dst, copies
    dst = free_name(root / r["target"], f.name, reserved)
    r["to"] = str(dst.relative_to(root))
    for k in r["copies"]:
        there = same_file_in(root / k, f)
        if there:
            r["copied_to"].append(f"{there.relative_to(root)} {ALREADY}")
            continue
        cdst = free_name(root / k, f.name, reserved)
        copies.append(cdst)
        r["copied_to"].append(str(cdst.relative_to(root)))
    return dst, copies

def _move(r, status, dst: Path, copies, root: Path, counts):
    """Moves the file, then makes the copies; -> status (error if the move failed)."""
    f = r["file"]
    try:
        dst.parent.mkdir(parents=r["target"] is None, exist_ok=True)   # only year folders are new
        if status == "filed":
            r["sha256"] = sha256(f)  # check recognises rule copies by content, also after a rename
        move_safely(f, dst)
    except OSError as e:
        r["reason"] = f"{type(e).__name__}: {e}"
        return "error"
    for cdst in copies:          # the original is safe; a missing copy is an error of its own
        try:
            cdst.parent.mkdir(exist_ok=True)
            copy_safely(dst, cdst)
        except OSError as e:
            r["reason"] += f"copy missing ({cdst.relative_to(root)}): {type(e).__name__}: {e}; "
            counts["error"] += 1
    return status


# ----------------------------------------------------------------- Flow
def inbox_files(inbox: Path, review=None):
    """Files of the inbox and its subfolders, sorted. Left out: hidden and temp files, links, the
    review folder, folders starting with . _ # @ (the state in .ordnig, parked files) and system folders."""
    skip = {inbox / review} if review else set()
    out = []
    for d, dirs, names in os.walk(inbox):
        d = Path(d)
        dirs[:] = sorted(n for n in dirs if not n.startswith(("_", *archive.HIDDEN_PREFIXES))
                         and n not in archive.SYSTEM_DIRS and d / n not in skip and not (d / n).is_symlink())
        out += [d / n for n in names if not n.startswith((".", "~$", "_"))
                and not (d / n).is_symlink() and (d / n).is_file()]
    return sorted(out)


def remove_emptied(results, inbox: Path):
    """After --apply: subfolders of the inbox that filing left empty are removed (only empty ones,
    never the inbox itself)."""
    for d in sorted({p for r in results if r["status"] != "error" for p in r["file"].parents
                     if p != inbox and p.is_relative_to(inbox)}, key=lambda p: -len(p.parts)):
        try:
            d.rmdir()
        except OSError:
            pass                     # not empty (or gone): stays


def shown(f: Path, inbox: Path):
    """The file as reports and the log name it: its path inside the inbox."""
    return f.relative_to(inbox).as_posix()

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

def eval_command(args, root: Path, cfg, model, about, notes, today, t0):
    ev = evaluate(model, root, cfg, args.sample, args.lang, today, random.Random(1), args.confidence)
    if not ev["n"]:
        sys.exit("No documents with text in the described folders – `ordnig run` first?")
    n = ev["n"]
    table = about + [None, ("Checked (sample)", n), ("  without answer", sum(ev["errors"].values())),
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
    notes = notes + [f"Documents in the described folders: {ev['documents']} (without text skipped: {ev['no_text']})",
                     "Copies (copy_when) are not measured: the archive does not say which were intended.",
                     f"Run time {report.duration(time.monotonic() - t0)}"]
    write_eval(args.report, root, table, notes, sec)
    report.console_table("Inbox: evaluation", table, notes + [f"Details: {args.report}" if args.report else ""])
    return state.OK

def write_sort_csv(path: Path, results, inbox: Path, stamp):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["file", "status", "to", "copies", "source", "reason", "suggestion", "time"])
        for r in results:
            w.writerow([shown(r["file"], inbox), r["status"], r["to"], state.COPY_SEP.join(r["copied_to"]),
                        r["source"], r["reason"], r["suggestion"], stamp])

def sort_command(args, root: Path, ostate, cfg, model, prepare, about, notes, today, t0):
    inbox, review = ostate.inbox, cfg.review
    if args.apply:
        ostate.check_sort_log()                               # before the first move
    files = inbox_files(inbox, review)
    if files:                        # no model load for an empty inbox (timer runs)
        prepare()
    results = []
    for i, f in enumerate(files, 1):
        progress(f"Sorting {i}/{len(files)}: {shown(f, inbox)}")
        results.append({**decide(f, cfg, model, args.lang, today, args.confidence), "file": f})
    progress_done()
    counts = file_all(results, root, inbox, review, args.apply)
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    if args.apply:
        remove_emptied(results, inbox)
        ostate.append_sort([{"time": stamp, "file": shown(r["file"], inbox), "status": r["status"], "to": r["to"],
                             "copies": r["copied_to"], "source": r["source"], "reason": r["reason"],
                             "sha256": r.get("sha256", "")} for r in results])
    if args.report:
        write_sort_csv(args.report, results, inbox, stamp)
    verb = "filed" if args.apply else "would be filed"
    table = [("In the inbox", len(files)), (f"  {verb}", counts["filed"]),
             ("    of these also copied", counts["copied"]), (f"  to {review}", counts["review"])] + \
            ([("  Errors", counts["error"])] if counts["error"] else []) + [None] + about
    notes = notes + ["" if args.apply else "Preview – nothing moved. To file: ordnig sort --apply",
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

def main():
    args = options()
    root = args.root.resolve()
    if not root.is_dir():
        sys.exit(f"Archive missing: {root}")
    check_mounts(root)
    ostate = state.State(root, args.inbox)
    missing = [t for t in ("gs", "tesseract", "soffice") if not shutil.which(t)]
    if missing:
        sys.exit(f"Missing tools: {', '.join(missing)}")
    ostate.open()                    # also in preview: one run at a time, format checked
    cfg = folders.load(ostate.folders, root)
    today, t0 = date.today(), time.monotonic()
    model = llm.Model(args.ollama_url, args.model, cfg, chars=args.chars, timeout=args.timeout,
                      num_ctx=args.num_ctx)
    about = [("Folders (folders.toml)", len(cfg.paths)), ("  with copy_when", len(cfg.copy_paths)),
             ("Model", args.model), ("Confidence from", f"{args.confidence:.2f}")]
    notes = [f"Folders: {ostate.folders}", f"Ollama: {args.ollama_url}"]

    def prepare():
        progress(f"Loading {args.model} …")
        try:
            model.prepare()
        except llm.LLMError as e:
            sys.exit(f"Ollama: {e}")
        progress_done()

    if args.eval:
        prepare()
        return eval_command(args, root, cfg, model, about, notes, today, t0)
    return sort_command(args, root, ostate, cfg, model, prepare, about, notes, today, t0)

ALREADY = "(already there)"

def write_sort_report(path, root, inbox, results, table, notes, applied):
    if not path:
        return
    rel_inbox = str(inbox.relative_to(root)) if inbox.is_relative_to(root) else inbox.name
    tree = {}
    for r in results:
        tree.update(_tree_lines(r, applied, inbox, rel_inbox))
    title = "Inbox sorted" if applied else "Inbox (preview)"
    report.write_markdown(path, title, inbox, report.tree(root.name, tree), table, notes)

def _tree_lines(r, applied, inbox: Path, rel_inbox):
    """{path in the report tree: note} for one result: the filed file and its copies, or the
    file in the review folder (an error: where it still is)."""
    if r["status"] != "filed":
        mark = "✗" if r["status"] == "error" else "⊘"
        key = shown(r["file"], inbox) if r["status"] == "error" else r["to"]
        hint = f"; suggestion: {r['suggestion']}" if r["suggestion"] else ""
        return {f"{rel_inbox}/{key}": f"{mark} {r['reason']}{hint}"}
    done = "✓" if applied else "→"
    error = f" ✗ {r['reason']}" if r["reason"] else ""
    lines = {r["to"]: f"{done} from the inbox ({r['source']}){error}"}
    lines.update({k: f"{done} copy of {r['to']}" for k in r["copied_to"] if not k.endswith(ALREADY)})
    return lines

def write_eval(path, root, table, notes, sections):
    if not path:
        return
    report.write_markdown(path, "Inbox: evaluation", root, [f"{root.name}/  —  see the tables below"], table, notes, sections)

if __name__ == "__main__":
    state.run(main)
