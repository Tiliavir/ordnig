"""
report.py – how ordnig shows results: one summary table per step on the console; in the report
files the archive as a tree with a note per file and totals per folder, summary at the end.
"""
import os, sys, time
from pathlib import Path


# ----------------------------------------------------------------- Numbers
def size(n):
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} PB"


def num(n):
    return f"{n:,}"


def duration(sec):
    sec = int(round(sec))
    return f"{sec // 3600}:{sec // 60 % 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60}:{sec % 60:02d} min"


def files_word(n):
    return f"{num(n)} {'file' if n == 1 else 'files'}"


# ----------------------------------------------------------------- Console
def progress(msg):
    """Progress only in a terminal, one line, overwritten."""
    if sys.stderr.isatty():
        sys.stderr.write("\r\033[K" + msg[:100]); sys.stderr.flush()


def progress_done():
    if sys.stderr.isatty():
        sys.stderr.write("\r\033[K"); sys.stderr.flush()


def table_lines(title, rows):
    """rows: tuples (label, value …), all of the same length; None = separator. First column left,
    the others right-aligned."""
    data = [r for r in rows if r is not None]
    n = max((len(r) for r in data), default=2)
    w = [max([len(str(r[i])) for r in data] + [0]) for i in range(n)]
    w[0] = max(w[0], len(title))
    line = lambda l, m, r: l + m.join("─" * (x + 2) for x in w) + r
    cells = lambda r: "│ " + " │ ".join([f"{str(r[0]):<{w[0]}}"] + [f"{str(v):>{w[i]}}" for i, v in enumerate(r[1:], 1)]) + " │"
    out = [line("┌", "┬", "┐"), cells((title,) + ("",) * (n - 1)), line("├", "┼", "┤")]
    out += [line("├", "┼", "┤") if r is None else cells(r) for r in rows]
    return out + [line("└", "┴", "┘")]


def console_table(title, rows, footer=()):
    print("\n".join(table_lines(title, rows) + [f for f in footer if f]))


# ----------------------------------------------------------------- Tree
def tree(root_name, notes, folder_note=None, folders=()):
    """notes: {path relative to the archive: note}; folders: further (empty) folders.
    folder_note(rel, [paths of all files below]) -> note of a folder line; rel of the root is '.'.
    Default: the number of files. Folders first, then files, each case-insensitively sorted."""
    folder_note = folder_note or (lambda rel, below: files_word(len(below)))
    top = {}
    for d in folders:
        if d != ".":
            _node(top, Path(d).parts)
    for rel in notes:
        parts = Path(rel).parts
        _node(top, parts[:-1])[parts[-1]] = rel
    out = [f"{root_name}/  —  {folder_note('.', _below(top))}"]
    _walk(top, "", ".", notes, folder_note, out)
    return out

def _node(top, parts):
    """The nested dict for a folder path (folders end with /), created on the way."""
    n = top
    for part in parts:
        n = n.setdefault(part + "/", {})
    return n

def _below(n):
    """All file paths below a node."""
    return [x for v in n.values() for x in (_below(v) if isinstance(v, dict) else [v])]

def _walk(n, prefix, rel, notes, folder_note, out):
    keys = sorted(n, key=lambda k: (not isinstance(n[k], dict), k.lower()))
    for i, k in enumerate(keys):
        branch, cont = ("└── ", "    ") if i == len(keys) - 1 else ("├── ", "│   ")
        v = n[k]
        if not isinstance(v, dict):
            out.append(f"{prefix}{branch}{k}  {notes[v]}")
            continue
        sub = os.path.join(rel, k[:-1]) if rel != "." else k[:-1]
        out.append(f"{prefix}{branch}{k}  —  {folder_note(sub, _below(v))}")
        _walk(v, prefix + cont, sub, notes, folder_note, out)


# ----------------------------------------------------------------- Markdown file
def write_markdown(path, title, root, tree_lines, table, notes, sections=(),
                   legend="Legend: → will be/was created · ✓ done · ✗ error · ⊘ skipped."):
    """Tree first, then the summary table, the notes and further sections."""
    if not path:
        return
    L = [f"# {title}: `{root}`", "", f"As of {time.strftime('%Y-%m-%d %H:%M')}", "",
         legend + " Summary at the end.", "",
         "## Tree", "", "```text"] + list(tree_lines) + ["```", "", "## Summary", "", "| | Count |", "|---|---:|"]
    L += [f"| {r[0].strip()} | {r[1]} |" for r in table if r is not None]
    L += [""] + [f"- {n}" for n in notes if n] + list(sections)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(L) + "\n", encoding="utf-8", errors="replace")
