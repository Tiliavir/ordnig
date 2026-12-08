#!/usr/bin/env python3
"""
describe_folders.py – asks a local LLM (Ollama) for a short description of every folder of the
archive and writes them to <inbox>/.ordnig/folders.toml, for people to read and correct.

A one-off helper, not part of ordnig: it runs in its own image built on top of the ordnig
image and uses sort's reading code, so the folders are exactly sort's classes (year folders
merged into {year}, `ignore` from rules.toml, inbox and hidden folders left out) and the texts
come from sort's cache (.ordnig/texts.json.gz) where sort already read them.

Per folder it picks a few documents spread over the years, takes the beginning of each text
and sends folder path, neighbour folders, file names and text excerpts to Ollama with a JSON
schema. Document texts go to the Ollama URL and nowhere else.

folders.toml, per folder:
  status       described · too_few (fewer documents with text than --min-docs) · empty · error
  reviewed     false; set it to true after correcting an entry by hand – such entries are
               kept as they are on every later run, even if the folder is gone
  description, typical_documents, not_here   the model's answer (only with status described)
  documents, with_text, examples, note, model, generated

Exit codes: 0 done · 1 some folders failed (status error) · 2 setup (archive, inbox, Ollama,
model, broken folders.toml) · 3 another ordnig run holds the lock.
"""
import argparse, fnmatch, importlib.util, json, os, random, re, sys, time, tomllib, urllib.error, urllib.request
from collections import defaultdict
from datetime import date
from pathlib import Path

LIB = Path(os.environ.get("ORDNIG_LIB") or Path(__file__).resolve().parent)

def _load(name):
    spec = importlib.util.spec_from_file_location(name, LIB / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod          # sort's parallel readers pickle functions by module name
    spec.loader.exec_module(mod)
    return mod
sort = _load("sort")
state, archive, versions, report = sort.state, sort.archive, sort.versions, sort.report

FOLDERS = "folders.toml"
STATUSES = ("described", "too_few", "empty", "error")
GENERATED_KEYS = ("status", "reviewed", "description", "typical_documents", "not_here",
                  "documents", "with_text", "examples", "note", "model", "generated")
SCHEMA = {
    "type": "object",
    "properties": {
        "description": {"type": "string"},
        "typical_documents": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 6},
        "not_here": {"type": "string"},
    },
    "required": ["description", "typical_documents", "not_here"],
}
CHARS_PER_TOKEN = 3          # conservative for German text
RESERVED_TOKENS = 1200       # instructions, folder lists and the answer
SYSTEM = """You describe the folders of a personal document archive. A classifier will later \
read your descriptions to decide into which folder a new document belongs, so describe what \
the folder's documents have in common: issuer or sender, kind of document, subject, person or \
object. Use only what the examples show; do not invent. Do not repeat amounts, dates, \
addresses, account, customer or contract numbers. Write in {language}. Answer with JSON only."""


class Failed(Exception):
    """The model gave no usable answer for one folder."""


# ----------------------------------------------------------------- Folders of the archive
def survey(root: Path, inbox: Path, ignore):
    """{label: {"documents": n, "dirs": set of folders}} for sort's classes; empty leaf folders
    are included with 0 documents (a new folder may still be a target)."""
    out = defaultdict(lambda: {"documents": 0, "dirs": set()})
    for (rel_dir, _), _names in sort.walk_archive(root, inbox, ignore).items():
        e = out[sort.label_of(rel_dir)]
        e["documents"] += 1; e["dirs"].add(rel_dir)
    for d, subdirs, _ in archive.walk(root, inbox, ignore, hidden=False):
        if d != root and not subdirs:
            rel = str(d.relative_to(root))
            out[sort.label_of(rel)]["dirs"].add(rel)
    return dict(out)


def _folder(label: str):
    """The folder a class stands for: 'Bank/{year}' is the folder 'Bank'."""
    return label[:-len("/" + sort.YEAR)] if label.endswith("/" + sort.YEAR) else label


def _parent(path: str):
    return path.rsplit("/", 1)[0] if "/" in path else ""


def neighbours(label: str, labels):
    """(parent, siblings, children) by folder: the model needs them to say what does NOT belong here."""
    me = _folder(label)
    parent = _parent(me)
    siblings = sorted(l for l in labels if _folder(l) != me and _parent(_folder(l)) == parent)
    children = sorted(l for l in labels if l != label and _parent(_folder(l)) == me)
    return parent, siblings, children


def year_of_doc(rel: str, root: Path):
    """Spread key: the year folder in the path, else the year the file was last changed."""
    for part in reversed(Path(rel).parent.parts):
        if sort.YEAR_DIR.fullmatch(part):
            return part
    try:
        return time.strftime("%Y", time.localtime((root / rel).stat().st_mtime))
    except OSError:
        return ""


def pick(docs, n: int, root: Path, seed: str):
    """n documents spread over the years: round robin over the years (newest first), random but
    repeatable within a year."""
    by_year = defaultdict(list)
    for d in sorted(docs, key=lambda d: d["rel"]):
        by_year[year_of_doc(d["rel"], root)].append(d)
    rnd = random.Random(seed)
    queues = [rnd.sample(v, len(v)) for _, v in sorted(by_year.items(), reverse=True)]
    out = []
    while len(out) < n and any(queues):
        for q in queues:
            if q and len(out) < n:
                out.append(q.pop(0))
    return out


def shown_name(doc, label):
    """File name as shown in the prompt and in examples: with the year folder for {year} classes."""
    rel, base = doc["rel"], _folder(label) + "/"
    return rel[len(base):] if rel.startswith(base) else Path(rel).name


def body(doc):
    """Text of a learned document without the file name sort puts in front."""
    stem = Path(doc["rel"]).stem
    text = doc["text"]
    return text[len(stem) + 1:] if text.startswith(stem + " ") else text


# ----------------------------------------------------------------- Prompt and Ollama
def excerpt_chars(n_docs: int, chars: int, num_ctx: int):
    """Characters per excerpt: --chars, shortened so that all excerpts fit the context."""
    budget = max(0, num_ctx - RESERVED_TOKENS) * CHARS_PER_TOKEN
    return max(200, min(chars, budget // max(1, n_docs)))


def prompt(label, sample, total, with_text, years, near, per_doc):
    parent, siblings, children = near
    lines = [f"Folder: {label}"]
    if "{year}" in label:
        lines.append(f"({{year}} stands for year folders; documents from {', '.join(years)})")
    lines += [f"Parent folder: {parent or '(top level)'}",
              f"Neighbour folders: {', '.join(siblings) or '(none)'}"]
    if children:
        lines.append(f"Subfolders: {', '.join(children)}")
    lines += [f"Documents in this folder: {total} ({with_text} with text); {len(sample)} examples follow.", ""]
    for i, d in enumerate(sample, 1):
        lines += [f"--- Example {i}: {shown_name(d, label)}", body(d)[:per_doc], ""]
    lines += ["Describe this folder as JSON:",
              "- description: 1–3 sentences, what is filed here",
              "- typical_documents: 2–6 short names of typical documents",
              "- not_here: 1 sentence, what does NOT belong here, especially compared with the neighbour folders"]
    return "\n".join(lines)


class Ollama:
    def __init__(self, url: str, model: str, timeout: int):
        self.url, self.model, self.timeout = url.rstrip("/"), model, timeout

    def _call(self, path, payload=None):
        data = None if payload is None else json.dumps(payload).encode()
        req = urllib.request.Request(self.url + path, data=data, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return json.load(r)

    def check(self):
        """Stops (exit 2) if Ollama is unreachable or the model is not pulled."""
        try:
            tags = self._call("/api/tags")
        except (urllib.error.URLError, OSError, ValueError) as e:
            state.stop(f"Ollama not reachable at {self.url}: {getattr(e, 'reason', e)}\n"
                       f"Start it (see tools/describe-folders/README.md) or pass --ollama URL.")
        names = {m.get("name") for m in tags.get("models", [])} | {m.get("model") for m in tags.get("models", [])}
        if self.model not in names and f"{self.model}:latest" not in names:
            state.stop(f"Model {self.model} not found in Ollama. Pull it: podman exec ollama ollama pull {self.model}")

    def chat(self, system, user, temperature, num_ctx):
        return self._call("/api/chat", {
            "model": self.model, "stream": False, "think": False, "format": SCHEMA,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "options": {"temperature": temperature, "num_ctx": num_ctx},
        })["message"]["content"]

    def gpu_share(self):
        """Share of the loaded model in VRAM (0–1), None if unknown."""
        try:
            for m in self._call("/api/ps").get("models", []):
                if m.get("name") in (self.model, f"{self.model}:latest") and m.get("size"):
                    return m.get("size_vram", 0) / m["size"]
        except (urllib.error.URLError, OSError, ValueError):
            pass
        return None


def parse_answer(text: str):
    """The model's JSON -> (description, typical_documents, not_here); Failed if unusable."""
    try:
        a = json.loads(text)
    except ValueError as e:
        raise Failed(f"no JSON: {e}")
    if not isinstance(a, dict):
        raise Failed("no JSON object")
    desc, typ, nh = a.get("description"), a.get("typical_documents"), a.get("not_here")
    if not (isinstance(desc, str) and desc.strip()):
        raise Failed("description missing")
    if not (isinstance(typ, list) and typ and all(isinstance(t, str) and t.strip() for t in typ)):
        raise Failed("typical_documents missing")
    if not isinstance(nh, str):
        raise Failed("not_here missing")
    return desc.strip(), [t.strip() for t in typ], nh.strip()


def describe(client, system, user, temperature, num_ctx, tries=2):
    last = None
    for _ in range(tries):
        try:
            return parse_answer(client.chat(system, user, temperature, num_ctx))
        except (Failed, urllib.error.URLError, OSError, KeyError, TypeError, ValueError) as e:
            last = e
    raise Failed(str(getattr(last, "reason", last)))


# ----------------------------------------------------------------- folders.toml
def read_folders(path: Path):
    """{label: entry} of an existing file; stops on anything it cannot read safely."""
    if not path.exists():
        return {}
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        state.stop(f"{path}: {e}\nFix it by hand or move it away – not overwriting it.")
    errors = []
    unknown = set(raw) - {"folder"}
    if unknown:
        errors.append(f"unknown keys: {', '.join(sorted(unknown))}")
    folders = raw.get("folder", {})
    if not isinstance(folders, dict):
        errors.append("[folder.\"…\"] tables expected")
        folders = {}
    for label, e in folders.items():
        if not isinstance(e, dict):
            errors.append(f"{label}: table expected")
        elif not isinstance(e.get("reviewed", False), bool):
            errors.append(f"{label}: reviewed must be true or false")
    if errors:
        state.stop(f"{path}:\n  " + "\n  ".join(errors) + "\nFix it by hand – not overwriting it.")
    return folders


def toml_str(s: str):
    out = []
    for ch in s:
        if ch in '"\\':
            out.append("\\" + ch)
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\u{ord(ch):04X}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def toml_value(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return repr(v)
    if isinstance(v, str):
        return toml_str(v)
    if isinstance(v, (date,)):
        return v.isoformat()
    if isinstance(v, list):
        return "[" + ", ".join(toml_value(x) for x in v) + "]"
    raise TypeError(f"cannot write {type(v).__name__} to TOML")


HEADER = """\
# Folder descriptions for ordnig – written by tools/describe-folders, for people to read.
# Correct an entry by hand and set reviewed = true: later runs keep it as it is.
# status: described · too_few (too few documents with text) · empty · error
"""

def write_folders(path: Path, folders):
    """Whole file, atomically; generated keys in a fixed order, unknown (hand-added) keys after them."""
    lines = [HEADER]
    for label in sorted(folders):
        e = folders[label]
        lines.append(f"[folder.{toml_str(label)}]")
        keys = [k for k in GENERATED_KEYS if k in e] + sorted(k for k in e if k not in GENERATED_KEYS)
        for k in keys:
            if isinstance(e[k], dict):
                raise TypeError(f"{label}.{k}: nested tables are not written")
            key = k if re.fullmatch(r"[A-Za-z0-9_-]+", k) else toml_str(k)
            lines.append(f"{key} = {toml_value(e[k])}")
        lines.append("")
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    tmp.replace(path)


# ----------------------------------------------------------------- Run
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("root", type=Path)
    ap.add_argument("--inbox", type=Path, default=None, help="inbox folder (default <archive>/Inbox)")
    ap.add_argument("--out", type=Path, default=None, help=f"result file (default <inbox>/.ordnig/{FOLDERS})")
    ap.add_argument("--ollama", default="http://localhost:11434", help="Ollama URL (default http://localhost:11434)")
    ap.add_argument("--model", default="qwen3:14b", help="model (default qwen3:14b)")
    ap.add_argument("--samples", type=int, default=8, help="example documents per folder (default 8)")
    ap.add_argument("--min-docs", type=int, default=3, help="fewer documents with text: too_few (default 3)")
    ap.add_argument("--chars", type=int, default=1500, help="characters per text excerpt (default 1500)")
    ap.add_argument("--num-ctx", type=int, default=8192, help="model context in tokens (default 8192)")
    ap.add_argument("--temperature", type=float, default=0.1, help="default 0.1")
    ap.add_argument("--language", default="German", help="language of the descriptions (default German)")
    ap.add_argument("--only", action="append", default=[], metavar="PATTERN",
                    help="only folders matching this pattern (fnmatch, e.g. 'documents/20_*'); repeatable")
    ap.add_argument("--missing-only", action="store_true",
                    help="keep entries that are already described (continue an interrupted run)")
    ap.add_argument("--timeout", type=int, default=900, help="seconds per Ollama call (default 900)")
    ap.add_argument("--lang", default="deu+eng", help="Tesseract languages for reading (default deu+eng)")
    ap.add_argument("-j", "--jobs", type=int, default=os.cpu_count() or 1, help="parallel readers")
    ap.add_argument("--archive-changed", action="store_true",
                    help="many documents are gone on purpose (archive reorganised): read anyway")
    args = ap.parse_args()
    for name in ("samples", "min_docs", "chars", "num_ctx", "timeout", "jobs"):
        if getattr(args, name) < 1:
            state.stop(f"--{name.replace('_', '-')} must be at least 1")

    root = args.root.resolve()
    if not root.is_dir():
        state.stop(f"Archive missing: {root}")
    sort.check_mounts(root)
    ostate = state.State(root, args.inbox).open()           # lock: no sort at the same time
    out = args.out or ostate.dir / FOLDERS
    existing = read_folders(out)
    client = Ollama(args.ollama, args.model, args.timeout)
    client.check()
    cfg = sort.load_config(ostate.rules, root)
    t0 = time.monotonic()

    report.progress("Reading archive …")
    docs, _ = sort.learn(root, ostate.inbox, cfg, ostate.texts, args.lang, args.jobs, args.archive_changed)
    by_label = defaultdict(list)
    for d in docs:
        by_label[d["label"]].append(d)
    folders = survey(root, ostate.inbox, cfg["ignore"])
    labels = sorted(folders)
    todo = [l for l in labels if not args.only or any(fnmatch.fnmatchcase(l, p) for p in args.only)]

    result = {}
    for label, e in existing.items():          # reviewed always stays; others outside this run too
        if e.get("reviewed") is True or (label in folders and label not in todo):
            result[label] = e
    gone = sorted(l for l, e in existing.items() if l not in folders and e.get("reviewed") is True)

    system = SYSTEM.format(language=args.language)
    today = date.today().isoformat()
    counts = defaultdict(int)
    gpu = None
    for i, label in enumerate(todo, 1):
        old = existing.get(label, {})
        if old.get("reviewed") is True:
            counts["reviewed (kept)"] += 1
            continue
        if args.missing_only and old.get("status") == "described":
            result[label] = old; counts["already described (kept)"] += 1
            continue
        mine = by_label.get(label, [])
        entry = {"status": "", "reviewed": False, "documents": folders[label]["documents"], "with_text": len(mine)}
        if not entry["documents"]:
            entry.update(status="empty", note="no documents")
        elif len(mine) < args.min_docs:
            entry.update(status="too_few", note=f"{len(mine)} of {entry['documents']} documents with text, "
                                                f"{args.min_docs} needed (scans: ordnig run adds OCR text)")
        else:
            report.progress(f"Describing {i}/{len(todo)}: {label}")
            sample = pick(mine, args.samples, root, label)
            years = sorted({year_of_doc(d["rel"], root) for d in mine} - {""})
            per_doc = excerpt_chars(len(sample), args.chars, args.num_ctx)
            user = prompt(label, sample, entry["documents"], len(mine), years, neighbours(label, labels), per_doc)
            entry["examples"] = [shown_name(d, label) for d in sample]
            try:
                desc, typ, nh = describe(client, system, user, args.temperature, args.num_ctx)
                entry.update(status="described", description=desc, typical_documents=typ, not_here=nh)
            except Failed as err:
                entry.update(status="error", note=f"no usable answer: {err}")
            entry.update(model=args.model, generated=today)
            if gpu is None and entry["status"] == "described":
                gpu = client.gpu_share()
                if gpu is not None and gpu < 0.99:
                    print(f"\nWarning: only {gpu:.0%} of {args.model} is on the GPU, the rest runs on the CPU "
                          f"(slow). Try --num-ctx 4096 or a smaller model (qwen3:8b).", file=sys.stderr)
        counts[entry["status"]] += 1
        result[label] = entry
        write_folders(out, result)                     # after every folder: an interruption keeps the rest
    report.progress_done()
    write_folders(out, result)

    rows = [("Folders (classes)", len(labels)), ("In this run", len(todo))]
    rows += [(f"  {k}", counts[k]) for k in (*STATUSES, "reviewed (kept)", "already described (kept)") if counts[k]]
    if gone:
        rows.append(("Reviewed, folder gone (kept)", len(gone)))
    notes = [f"Model {args.model} at {args.ollama}" + (f", {gpu:.0%} on the GPU" if gpu is not None else ""),
             f"Written: {out}", f"Run time {report.duration(time.monotonic() - t0)}"]
    notes += [f"Reviewed, but the folder is gone: {l}" for l in gone]
    report.console_table("Folder descriptions", rows, notes)
    return state.ERROR if counts["error"] else state.OK


if __name__ == "__main__":
    state.run(main)
