#!/usr/bin/env python3
"""
describe_folders.py – drafts the folder list `ordnig sort` needs: a local language model
(Ollama, by default the same model sort uses) writes one line per archive folder into
<inbox>/.ordnig/folders.draft.toml. You read and correct the draft and save it as folders.toml;
this tool never writes folders.toml.

A one-off helper, not part of ordnig: it runs in its own image on top of the ordnig image and
uses ordnig's reading code (text.best) and its HTTP call to Ollama (llm.Model._call).

The work is cut into small steps, so that a small model (qwen3:4b) can do it:
  1. Folders (no model): every folder with documents is a candidate; year folders (2019, 2020 …)
     are merged into <parent>/{year}, as in folders.toml. Folders holding only subfolders are
     structure, not targets. Inbox and hidden folders are left out.
  2. Facts per document (one short call each): for a few documents per folder, spread over the
     years, the model reads the file name and the start of the text and answers only
     kind · issuer · subject. Cached, so an interrupted run goes on where it stopped.
  3. One line per folder (one short call): the model gets the folder path, its neighbours and
     the collected facts, not the documents, and writes the description.
Nothing else is left to the model: no copy_when (your decision).

Entries already in folders.toml are taken over unchanged and not described again, so the draft
is always a complete folder list. State between runs: <inbox>/.ordnig/describe-folders.json.
Document texts go only to the Ollama URL you give.

Exit codes: 0 done · 1 some folders failed · 2 setup (archive, inbox, Ollama, model, broken folders.toml) ·
3 another ordnig run holds the lock.
"""
import argparse, fnmatch, importlib.util, json, os, random, re, sys, time, tomllib, types
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

LIB = Path(os.environ.get("ORDNIG_LIB") or Path(__file__).resolve().parent)

def _load(name):
    spec = importlib.util.spec_from_file_location(name, LIB / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod
sort = _load("sort")
state, archive, versions, report, llm, folders = sort.state, sort.archive, sort.versions, sort.report, \
    sort.llm, sort.folders


def post(url, path, body, timeout, meaning=None):
    """ordnig's HTTP call to Ollama (errors as llm.LLMError), without a folder list."""
    return llm.Model._call(types.SimpleNamespace(url=url), path, body, timeout, meaning)

DRAFT = "folders.draft.toml"
CACHE = "describe-folders.json"
YEAR = folders.YEAR
STATUSES = ("described", "too_few", "empty", "error")
RESULTS = 2                     # format of the folder results in the cache; older ones are redone
MAX_WORDS = 20                  # description longer than this: flagged in the draft
MAX_NEIGHBOURS = 20

FACT_SCHEMA = {"type": "object",
               "properties": {"kind": {"type": "string"}, "issuer": {"type": "string"},
                              "subject": {"type": "string"}},
               "required": ["kind", "issuer", "subject"]}
DESC_SCHEMA = {"type": "object", "properties": {"line": {"type": "string"}}, "required": ["line"]}

FACT_SYSTEM = """You read the start of one document from a personal archive and name three facts, \
each in 1–4 words, in {language}:
- kind: the kind of document (e.g. Kontoauszug, Rechnung, Versicherungsschein, Lohnabrechnung)
- issuer: who wrote it (company or authority), "" if unclear
- subject: what it is about (e.g. Girokonto, Hausrat, Auto, Einkommensteuer)
No amounts, dates, numbers or names of private persons. Answer with JSON only."""

DESC_SYSTEM = """You get facts about the documents in one folder (kind · issuer · subject). \
Answer with the line a filing program will read for this folder: the kinds of documents and the \
issuer or subject they share, at most {words} words, in {language}, no full stop. \
No amounts, dates, numbers or names of private persons. Answer with JSON only: {{"line": "..."}}"""

# A small model answers better after an example than after more rules: without one, qwen3:4b
# repeated the instructions instead of answering.
DESC_EXAMPLES = (
    ("Folder: documents/Bank/Girokonto/{year}\nFacts:\n- Kontoauszug · Beispielbank AG · Girokonto (5×)\n"
     "- Kontoauszug · Beispielbank AG · Kreditkarte\n- Mitteilung · Beispielbank AG · Kontoführung",
     {"line": "Kontoauszüge und Mitteilungen der Beispielbank zum Girokonto"}),
    ("Folder: home/Auto\nFacts:\n- Rechnung · Autohaus Muster · Inspektion (2×)\n"
     "- Versicherungsschein · Beispiel Versicherung AG · Kfz-Versicherung\n- Bescheid · Zulassungsstelle · Kfz-Zulassung",
     {"line": "Rechnungen der Werkstatt, Kfz-Versicherung und Zulassung des Autos"}),
)
# Words that show the model wrote about its task instead of the folder.
META = re.compile(r"\b(task|folder|description|filing|letters?|JSON|words|facts|given|instructions?)\b", re.I)


# ----------------------------------------------------------------- 1. Folders of the archive
def survey(root: Path, inbox):
    """{path as in folders.toml: [documents]}; a document is the list of its versions (x.doc,
    x.odt, x_pdfa.pdf …), best version for reading first. Empty leaf folders count with []."""
    out = {}
    for d, subdirs, names in archive.walk(root, inbox, hidden=False):
        if d == root:
            continue
        parts = d.relative_to(root).parts
        # Everything below a year folder belongs to <parent>/{year}: sort files into the year
        # folder only ({year} is always the last folder), what lies below it is filed by hand.
        at = next((i for i, x in enumerate(parts) if i and sort.YEAR_DIR.fullmatch(x)), None)
        rel = "/".join(parts) if at is None else "/".join(parts[:at]) + "/" + YEAR
        files = [n for n in names if not n.startswith(".") and not archive.is_temp(n)
                 and (d / n).is_file() and not (d / n).is_symlink()]
        if not files and subdirs:
            continue                                   # structure only
        groups = defaultdict(list)
        for n in files:
            groups[versions.document_of(n)].append(n)
        out.setdefault(rel, []).extend([d / n for n in sorted(v, key=lambda x: (versions.preference(x), x))] for v in groups.values())
    return out


def year_of_doc(doc, root: Path):
    """Spread key: the year folder in the path, else the year the file was last changed."""
    for part in reversed(doc[0].relative_to(root).parent.parts):
        if sort.YEAR_DIR.fullmatch(part):
            return part
    try:
        return time.strftime("%Y", time.localtime(doc[0].stat().st_mtime))
    except OSError:
        return ""


def spread(docs, root: Path, seed: str):
    """All documents in reading order: round robin over the years (newest first), random but
    repeatable within a year, so the first n cover as many years as possible."""
    by_year = defaultdict(list)
    for d in sorted(docs, key=lambda d: str(d[0])):
        by_year[year_of_doc(d, root)].append(d)
    rnd = random.Random(seed)
    queues = [rnd.sample(v, len(v)) for _, v in sorted(by_year.items(), reverse=True)]
    out = []
    while any(queues):
        for q in queues:
            if q:
                out.append(q.pop(0))
    return out


def neighbours(path: str, paths):
    """(parent, folders next to this one): context for the model, nothing more. A {year} folder
    counts as the folder above its years."""
    def parent_of(p):
        p = p[:-len("/" + YEAR)] if p.endswith("/" + YEAR) else p
        return p.rsplit("/", 1)[0] if "/" in p else ""
    parent = parent_of(path)
    near = [p for p in paths if p != path and parent_of(p) == parent]
    return parent, near[:MAX_NEIGHBOURS]


# ----------------------------------------------------------------- Ollama
class Ollama:
    """Short JSON questions to one model; every failure is an llm.LLMError."""

    def __init__(self, url, model, timeout, num_ctx):
        self.url, self.model, self.timeout, self.num_ctx = url.rstrip("/"), model, timeout, num_ctx
        self.thinks = False

    def prepare(self):
        info = post(self.url, "/api/show", {"model": self.model}, 30,
                        {404: f"model {self.model} not pulled (podman exec ollama ollama pull {self.model})"})
        self.thinks = "thinking" in (info.get("capabilities") or [])
        post(self.url, "/api/generate", {"model": self.model, "keep_alive": llm.KEEP_ALIVE},
                 max(self.timeout, llm.LOAD_TIMEOUT))

    def ask(self, system, user, schema, examples=()):
        """examples: (question, answer dict) pairs shown to the model before the question."""
        shown = [m for q_, a in examples for m in ({"role": "user", "content": q_},
                                                   {"role": "assistant", "content": json.dumps(a, ensure_ascii=False)})]
        body = {"model": self.model, "stream": False, "keep_alive": llm.KEEP_ALIVE, "format": schema,
                "options": {"temperature": 0, "num_ctx": self.num_ctx},
                "messages": [{"role": "system", "content": system}, *shown, {"role": "user", "content": user}]}
        if self.thinks:
            body["think"] = False
        resp = post(self.url, "/api/chat", body, self.timeout)
        msg = resp.get("message")
        if not isinstance(msg, dict):
            raise llm.LLMError("response without message")
        if resp.get("done_reason") == "length":
            raise llm.LLMError("answer cut off")
        try:
            data = json.loads(msg.get("content"))
        except (TypeError, ValueError):
            raise llm.LLMError(f"answer is not JSON: {str(msg.get('content'))[:80]!r}") from None
        if not isinstance(data, dict) or any(not isinstance(data.get(k), str) for k in schema["required"]):
            raise llm.LLMError(f"answer without {', '.join(schema['required'])}")
        return {k: " ".join(data[k].split()) for k in schema["required"]}

    def gpu_share(self):
        """Share of the loaded model in VRAM (0–1), None if unknown."""
        try:
            for m in post(self.url, "/api/ps", {}, 30).get("models", []):
                if m.get("name") in (self.model, f"{self.model}:latest") and m.get("size"):
                    return m.get("size_vram", 0) / m["size"]
        except llm.LLMError:
            pass
        return None


def ask(client, system, user, schema, tries=2, examples=()):
    last = None
    for _ in range(tries):
        try:
            return client.ask(system, user, schema, examples) if examples else client.ask(system, user, schema)
        except llm.LLMError as e:
            last = e
    raise last


# ----------------------------------------------------------------- 2. Facts per document
def fact_key(path: Path, root: Path, model: str):
    try:
        st = path.stat()
    except OSError:
        return None
    return f"{model}|{path.relative_to(root).as_posix()}|{st.st_size}|{st.st_mtime_ns}"


def facts_for(docs, n, root, client, system, chars, cache, model, lang):
    """Facts of up to n documents with text, in spread order -> ([facts], documents with text found, read).
    Reads at most 3·n documents: scans without text are skipped (ordnig run adds OCR text)."""
    out, read = [], 0
    for doc in docs:
        if len(out) >= n or read >= 3 * n:
            break
        read += 1
        path, text = sort.text.best(doc, lang)
        if path is None:
            continue
        key = fact_key(path, root, model)
        if key not in cache:
            user = f"File name: {path.name}\n\nStart of the document:\n{text[:chars]}"
            cache[key] = ask(client, system, user, FACT_SCHEMA)
        out.append({"file": path.relative_to(root).as_posix(), **cache[key]})
    return out


def fact_line(f):
    return " · ".join(v for v in (f["kind"], f["issuer"], f["subject"]) if v)


# ----------------------------------------------------------------- 3. One line per folder
def desc_prompt(path, near, total, facts, years):
    _, siblings = near
    lines = [f"Folder: {path}"]
    if YEAR in path:
        lines.append(f"({YEAR}: one folder per year, {', '.join(years)})")
    if siblings:
        lines.append(f"Next to it: {', '.join(s.rsplit('/', 1)[-1] for s in siblings)}")
    lines.append(f"Facts ({len(facts)} of {total} documents):")
    for line, count in Counter(fact_line(f) for f in facts).most_common():
        lines.append(f"- {line}" + (f" ({count}×)" if count > 1 else ""))
    return "\n".join(lines)


def usable(line):
    """The model's line, or None when it is empty, too long or about its task."""
    return line if line and len(line.split()) <= MAX_WORDS and not META.search(line) else None


def line_from_facts(facts):
    """Without a usable answer: the most frequent kinds, issuers and subjects."""
    def top(key, k):
        return [v for v, _ in Counter(f[key] for f in facts if f[key]).most_common(k)]
    return " · ".join(", ".join(x) for x in (top("kind", 3), top("issuer", 2), top("subject", 2)) if x)


def clean(description: str):
    d = " ".join(description.split()).strip(' "')
    return d[:-1] if d.endswith(".") else d


# ----------------------------------------------------------------- folders.toml and the draft
def read_existing(path: Path):
    """(review folder or None, {path: entry as written}) of folders.toml; not validated here (sort does)."""
    if not path.exists():
        return None, {}
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        state.stop(f"{path}: {e}\nFix it or move it away, then run again.")
    entries = raw.get("folder", [])
    if not isinstance(entries, list) or not all(isinstance(e, dict) and isinstance(e.get("path"), str)
                                                for e in entries):
        state.stop(f"{path}: [[folder]] tables with path expected. Fix it or move it away.")
    return raw.get("review"), {e["path"].strip("/").strip(): e for e in entries}


def q(v):
    """A TOML value: strings with escapes, or literal if they hold backslashes; numbers and booleans as they are (kept entries)."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    v = str(v)
    if "\\" in v and "'" not in v and all(ord(ch) >= 0x20 and ord(ch) != 0x7F for ch in v):
        return "'" + v + "'"                       # literal string: a year pattern stays readable
    out = []
    for ch in v:
        if ch in '"\\':
            out.append("\\" + ch)
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\u{ord(ch):04X}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def entry_lines(e):
    out = ["[[folder]]", f"path = {q(e['path'])}"]
    for k, v in e.items():
        if k != "path":
            out.append(f"{k} = {q(v)}")
    return out


HEADER = """\
# Draft of folders.toml – written by tools/describe-folders with {model}, {today}.
# Read every line, correct it, add copy_when where needed
# (docs/folders.example.toml), delete folders sort should not file into,
# then save the file as folders.toml next to this one.
# Entries from folders.toml are taken over unchanged.
"""

def write_draft(path: Path, review, kept, results, model, all_paths):
    """The whole draft, atomically, folders in path order."""
    lines = [HEADER.format(model=model, today=date.today().isoformat()).rstrip("\n")]
    if review:
        lines.append(f"review = {q(review)}")
    for p in sorted(set(kept) | set(results), key=str.casefold):
        lines.append("")
        if p in kept:
            if p not in all_paths:
                lines.append("# from folders.toml – folder not found in the archive")
            lines += entry_lines(kept[p])
            continue
        r = results[p]
        st = r["status"]
        seen = Counter(r.get("examples") or []).most_common(3)
        facts = "; ".join(f + (f" ({n}×)" if n > 1 else "") for f, n in seen)
        if st == "described":
            lines.append(f"# {r['documents']} documents" + (f", read: {facts}" if facts else ""))
            if r.get("source") == "facts":
                lines.append("# line put together from the facts (the model's answer was unusable): reword it")
            if len(r["description"].split()) > MAX_WORDS:
                lines.append(f"# longer than {MAX_WORDS} words: shorten (every line goes into each sort prompt)")
            lines += entry_lines({"path": p, "description": r["description"]})
        else:
            lines.append(f"# TODO {st}: {r.get('note', '')} – describe by hand or delete")
            if facts:
                lines.append(f"# read: {facts}")
            lines += entry_lines({"path": p})
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(path)


def budget(path: Path, chars: int):
    """Tokens sort's prompt would need with this draft (as llm.Model.prepare estimates); None if unreadable."""
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
        cfg = folders.Folders([folders.Folder(path=e["path"], description=e.get("description", ""),
                                              copy_when=e.get("copy_when", "")) for e in raw.get("folder", [])])
    except (OSError, tomllib.TOMLDecodeError, KeyError, TypeError, AttributeError):
        return None
    system = llm.system_prompt(*cfg.listing())
    return (len(system) + chars + 200) // llm.CHARS_PER_TOKEN + llm.ANSWER_TOKENS


# ----------------------------------------------------------------- State between runs
def read_cache(path: Path):
    if not path.exists():
        return {"facts": {}, "folders": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not (isinstance(data.get("facts"), dict) and isinstance(data.get("folders"), dict)):
            raise ValueError("facts and folders expected")
        return data
    except (ValueError, AttributeError):          # UnicodeDecodeError and JSON errors are ValueErrors
        print(f"Warning: {path} unreadable, starting from scratch.", file=sys.stderr)
        return {"facts": {}, "folders": {}}


def write_cache(path: Path, data):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


# ----------------------------------------------------------------- Run
def options():
    d = llm.DEFAULTS
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("root", type=Path)
    ap.add_argument("--inbox", type=Path, default=None, help="inbox folder (default <archive>/Inbox)")
    ap.add_argument("--out", type=Path, default=None, help=f"draft (default <inbox>/.ordnig/{DRAFT})")
    ap.add_argument("--ollama-url", default=os.environ.get("ORDNIG_OLLAMA_URL") or "http://localhost:11434",
                    help="Ollama server (env ORDNIG_OLLAMA_URL, default http://localhost:11434)")
    ap.add_argument("--model", default=os.environ.get("ORDNIG_MODEL") or llm.MODEL,
                    help=f"model, best the one sort uses (env ORDNIG_MODEL, default {llm.MODEL})")
    ap.add_argument("--samples", type=int, default=8, help="documents read per folder (default 8)")
    ap.add_argument("--min-docs", type=int, default=3, help="fewer documents with text: too_few (default 3)")
    ap.add_argument("--chars", type=int, default=d["chars"],
                    help=f"characters of a document the model reads (default {d['chars']}, as sort)")
    ap.add_argument("--num-ctx", type=int, default=d["num_ctx"],
                    help=f"context in tokens, also checked for sort's prompt (default {d['num_ctx']})")
    ap.add_argument("--timeout", type=int, default=d["timeout"], help=f"seconds per call (default {d['timeout']})")
    ap.add_argument("--language", default="German", help="language of facts and descriptions (default German)")
    ap.add_argument("--only", action="append", default=[], metavar="PATTERN",
                    help="only folders matching this pattern (fnmatch, e.g. 'documents/20_*'); repeatable")
    ap.add_argument("--again", action="store_true",
                    help="describe the selected folders again (facts already read are reused)")
    args = ap.parse_args()
    for name, low in (("samples", 1), ("min_docs", 1), ("chars", 100), ("num_ctx", 512), ("timeout", 1)):
        if getattr(args, name) < low:
            ap.error(f"--{name.replace('_', '-')}: at least {low}")
    return args


def main():
    args = options()
    root = args.root.resolve()
    if not root.is_dir():
        state.stop(f"Archive missing: {root}")
    sort.check_mounts(root)
    ostate = state.State(root, args.inbox).open()           # lock: no sort at the same time
    out = args.out or ostate.dir / DRAFT
    cache_path = ostate.dir / CACHE
    review, kept = read_existing(ostate.folders)
    client = Ollama(args.ollama_url, args.model, args.timeout, args.num_ctx)
    t0 = time.monotonic()
    report.progress(f"Loading {args.model} …")
    try:
        client.prepare()
    except llm.LLMError as e:
        state.stop(f"Ollama at {args.ollama_url}: {e}\nStart it (tools/describe-folders/README.md) or pass --ollama-url.")

    report.progress("Listing folders …")
    found = survey(root, ostate.inbox)
    paths = sorted(found)
    todo = [p for p in paths if p not in kept and (not args.only or any(fnmatch.fnmatchcase(p, x) for x in args.only))]
    cache = read_cache(cache_path)
    results = {p: r for p, r in cache["folders"].items() if p in found and p not in kept}
    fact_system = FACT_SYSTEM.format(language=args.language)
    desc_system = DESC_SYSTEM.format(language=args.language, words=MAX_WORDS // 2)
    counts, gpu = Counter(), None

    def save():
        cache["folders"] = results
        write_cache(cache_path, cache)
        write_draft(out, review, kept, results, args.model, set(found))

    for i, p in enumerate(todo, 1):
        old = results.get(p)
        if old and not args.again and old.get("model") == args.model and old.get("v") == RESULTS and old["status"] in ("described", "empty"):
            counts["already done (kept)"] += 1
            continue
        docs = found[p]
        r = {"status": "", "v": RESULTS, "documents": len(docs), "model": args.model, "generated": date.today().isoformat()}
        if not docs:
            r.update(status="empty", note="no documents")
        else:
            report.progress(f"Reading {i}/{len(todo)}: {p}")
            try:
                facts = facts_for(spread(docs, root, p), args.samples, root, client, fact_system, args.chars,
                                  cache["facts"], args.model, sort.migrate.DEFAULT_LANG)
                r["examples"] = [fact_line(f) for f in facts]
                if len(facts) < args.min_docs:
                    r.update(status="too_few", note=f"{len(facts)} of {len(docs)} documents with text, {args.min_docs} needed "
                                                    f"(scans: ordnig run adds OCR text)")
                else:
                    report.progress(f"Describing {i}/{len(todo)}: {p}")
                    years = sorted({year_of_doc(d, root) for d in docs} - {""}) if YEAR in p else []
                    user = desc_prompt(p, neighbours(p, paths), len(docs), facts, years)
                    line = usable(clean(ask(client, desc_system, user, DESC_SCHEMA, examples=DESC_EXAMPLES)["line"]))
                    r.update(status="described", description=line or line_from_facts(facts),
                             source="model" if line else "facts")
            except llm.LLMError as e:
                r.update(status="error", note=f"no usable answer: {e}")
            if gpu is None and r["status"] == "described":
                gpu = client.gpu_share()
                if gpu is not None and 0 < gpu < 0.99:      # split between GPU and CPU; 0 = CPU only, fine
                    print(f"\nWarning: only {gpu:.0%} of {args.model} is on the GPU, the rest runs on the CPU "
                          f"(slow). Try --num-ctx 4096.", file=sys.stderr)
        counts[r["status"]] += 1
        results[p] = r
        save()                                             # after every folder: an interruption keeps the rest
    report.progress_done()
    save()

    need = budget(out, args.chars)
    rows = [("Folders in the archive", len(paths)), ("  from folders.toml (kept)", sum(p in kept for p in paths)),
            ("In this run", len(todo))]
    rows += [(f"  {k}", counts[k]) for k in (*STATUSES, "already done (kept)") if counts[k]]
    rows += [None, ("Sort prompt with this draft (tokens)", f"~{need} of {args.num_ctx}" if need else "?")]
    where = ""
    if gpu:
        where = f", {gpu:.0%} on the GPU"
    elif gpu == 0:
        where = ", on the CPU"
    notes = [f"Model {args.model} at {args.ollama_url}" + where,
             f"Draft: {out}", f"Run time {report.duration(time.monotonic() - t0)}"]
    if need and need > args.num_ctx:
        notes.append(f"Too long for sort's --num-ctx {args.num_ctx}: shorten descriptions or raise --num-ctx for sort.")
    notes += [f"In folders.toml, but the folder is gone: {p}" for p in sorted(set(kept) - set(found))]
    report.console_table("Folder descriptions", rows, notes)
    return state.ERROR if counts["error"] else state.OK


if __name__ == "__main__":
    state.run(main)
