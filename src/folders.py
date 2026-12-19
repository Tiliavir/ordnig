"""
folders.py – the folders `sort` may file into, as the owner describes them in
<inbox>/.ordnig/folders.yaml (example: docs/folders.example.yaml).

Owns everything about that file: reading it strictly, the folder list for the model, and turning
the folder the model chose into a path in the archive. {year} (only as the last folder) becomes
the year from the folder's `year` pattern or the newest date in the text; copies always take the
newest date (the pattern describes letters filed in that folder, not the copied ones).
"""
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import yaml

REVIEW = "_Review"        # default review folder in the inbox
YEAR = "{year}"
KEYS = {"path", "description", "year", "copy_when"}


class NoYear(Exception):
    """{year} in a folder, but no year in the document; the reason is in the message."""


@dataclass(frozen=True)
class Folder:
    path: str                       # relative to the archive, {year} not filled in
    description: str = ""           # what the model reads about the folder
    year: re.Pattern = None         # group 1 = year, instead of the newest date
    copy_when: str = ""             # documents that get a copy here too


class Folders:
    def __init__(self, folders, review=REVIEW):
        self.all, self.review = list(folders), review
        self.paths = [f.path for f in self.all]
        self.copy_paths = [f.path for f in self.all if f.copy_when]
        self._pattern = {f.path: f.year for f in self.all}

    def listing(self):
        """For the model: (folder lines with description, copy-condition lines)."""
        return ([f"- {f.path}" + (f": {f.description}" if f.description else "") for f in self.all],
                [f"- {f.path}: {f.copy_when}" for f in self.all if f.copy_when])

    def place(self, folder, copies, text, today: date):
        """Chosen folder and copy folders -> (target, [copies]) relative to the archive.
        NoYear when a {year} folder gets no year from the text."""
        target = _fill(folder, lambda: year_of(text, today, self._pattern[folder]), f"for {folder}")
        return target, [_fill(c, lambda: year_of(text, today), f"for the copy to {c}") for c in copies]

    def year(self, folder, text, today: date):
        """The year the folder would get (for --eval)."""
        return year_of(text, today, self._pattern[folder])


def _fill(path, year, what):
    if YEAR not in path:
        return path
    y = year()
    if y is None:
        raise NoYear(f"no year found {what}")
    return path.replace(YEAR, str(y))


# ----------------------------------------------------------------- Reading folders.yaml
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


def load(path: Path, root: Path):
    """Reads folders.yaml strictly: unknown keys, broken patterns, missing folders are errors,
    all listed at once (SystemExit, exit code 2)."""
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
    review, found, errors = REVIEW, [], []
    unknown = set(raw) - {"review", "folders"}
    if unknown:
        errors.append(f"unknown keys: {', '.join(sorted(map(str, unknown)))}")
    if "review" in raw:
        val = raw["review"]
        if not (isinstance(val, str) and val.strip() and "/" not in val and not val.startswith(".")):
            errors.append("review: folder name expected (no / and no leading dot)")
        else:
            review = val.strip()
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
        unknown = set(f) - KEYS
        if unknown:
            errors.append(f"{where}: unknown keys: {', '.join(sorted(map(str, unknown)))}")
        if not (isinstance(p, str) and p.strip("/").strip()):
            errors.append(f"{where}: path missing (a text, quoted if it is a number)"); continue
        p = p.strip("/").strip()
        if p.casefold() in seen:
            errors.append(f"{where}: listed twice")
        seen.add(p.casefold())
        errors += _check_target(root, p, where)
        entry = {"path": p}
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
        found.append(Folder(**entry))
    if errors:
        raise SystemExit(f"{path}:\n  " + "\n  ".join(errors))
    return Folders(found, review)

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
