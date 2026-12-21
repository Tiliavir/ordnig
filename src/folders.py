"""
folders.py – the folders `sort` may file into, as the owner describes them in
<inbox>/.ordnig/folders.toml (example: docs/folders.example.toml).

Owns everything about that file: reading it strictly, the folder list for the model, and turning
the folder the model chose into a path in the archive. {year} (only as the last folder) becomes
the reference year the model gave (the year the document is about), for the folder and its copies
alike; it is used only if it is plausible and appears in the document.
"""
import re, tomllib
from dataclasses import dataclass
from datetime import date
from pathlib import Path

REVIEW = "_Review"        # default review folder in the inbox
YEAR = "{year}"
KEYS = {"path", "description", "copy_when"}
REMOVED = {"year": "0.13"}   # key -> version since it is no longer read


class NoYear(Exception):
    """{year} in a folder, but no usable year from the model; the reason is in the message."""


@dataclass(frozen=True)
class Folder:
    path: str                       # relative to the archive, {year} not filled in
    description: str = ""           # what the model reads about the folder
    copy_when: str = ""             # documents that get a copy here too


class Folders:
    def __init__(self, folders, review=REVIEW):
        self.all, self.review = list(folders), review
        self.paths = [f.path for f in self.all]
        self.copy_paths = [f.path for f in self.all if f.copy_when]

    def listing(self):
        """For the model: (folder lines with description, copy-condition lines)."""
        return ([f"- {f.path}" + (f": {f.description}" if f.description else "") for f in self.all],
                [f"- {f.path}: {f.copy_when}" for f in self.all if f.copy_when])

    def place(self, folder, copies, year, text, today: date):
        """Chosen folder, copy folders and the model's year -> (target, [copies]) relative to the
        archive. NoYear when a {year} folder is involved and the year is missing or not usable."""
        paths = [folder, *copies]
        if any(YEAR in p for p in paths):
            y = checked_year(year, text, today)
            paths = [p.replace(YEAR, str(y)) for p in paths]
        return paths[0], paths[1:]


def checked_year(year, text, today: date):
    """The model's year, if it is a plausible year that appears in the document (text and file
    name): as four digits or as the year of a date (31.12.25). Else NoYear with the reason."""
    if year is None:
        raise NoYear("no year from the model")
    if not 1950 <= year <= today.year + 1:
        raise NoYear(f"year {year} from the model is implausible")
    if year not in years_in(text, today):
        raise NoYear(f"year {year} from the model is not in the document")
    return year

def years_in(text, today: date):
    """Every year the document mentions: four-digit numbers and the years of dates."""
    return {int(y) for y in YEAR_NUM.findall(text)} | {d.year for d in dates(text, today)}


# ----------------------------------------------------------------- Reading folders.toml
def load(path: Path, root: Path):
    """Reads folders.toml strictly: unknown keys, broken patterns, missing folders are errors,
    all listed at once (SystemExit, exit code 2). TOML itself refuses duplicate keys."""
    raw = _read(path)
    errors = []
    unknown = set(raw) - {"review", "folder"}
    if unknown:
        errors.append(f"unknown keys: {', '.join(sorted(map(str, unknown)))}")
    review = _review(raw, errors)
    folders = raw.get("folder")
    if not (isinstance(folders, list) and folders):
        errors.append("[[folder]] tables expected (path = …)")
        folders = []
    seen, found = set(), []
    for i, f in enumerate(folders, 1):
        entry = _entry(i, f, root, seen, errors)
        if entry:
            found.append(Folder(**entry))
    if errors:
        raise SystemExit(f"{path}:\n  " + "\n  ".join(errors))
    return Folders(found, review)

def _read(path: Path):
    for old, since in (("rules.toml", "0.10"), ("folders.yaml", "0.11")):
        if path.with_name(old).exists():
            raise SystemExit(f"{path.with_name(old)} is no longer read (since {since}): describe the folders "
                             f"in {path.name} (example: docs/folders.example.toml) and move {old} away.")
    if not path.exists():
        raise SystemExit(f"{path} missing: describe the archive's folders there "
                         f"(example: docs/folders.example.toml).")
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise SystemExit(f"{path}: {e}") from None

def _review(raw, errors):
    if "review" not in raw:
        return REVIEW
    val = raw["review"]
    if isinstance(val, str) and val.strip() and "/" not in val and not val.startswith("."):
        return val.strip()
    errors.append("review: folder name expected (no / and no leading dot)")
    return REVIEW

def _entry(i, f, root: Path, seen, errors):
    """One [[folder]] table -> dict for Folder, or None; problems go to errors."""
    if not isinstance(f, dict):
        errors.append(f"folder {i}: [[folder]] table with path, description … expected")
        return None
    p = f.get("path")
    where = f"folder {i}" + (f" ({p})" if isinstance(p, str) else "")
    errors += [f"{where}: {key} is no longer read (since {REMOVED[key]}): the model gives the "
               f"year the document is about – delete the line" for key in sorted(set(f) & set(REMOVED))]
    unknown = set(f) - KEYS - set(REMOVED)
    if unknown:
        errors.append(f"{where}: unknown keys: {', '.join(sorted(map(str, unknown)))}")
    if not (isinstance(p, str) and p.strip("/").strip()):
        errors.append(f"{where}: path missing (a quoted text)")
        return None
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
    return entry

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
YEAR_NUM = re.compile(r"(?<!\d)((?:19|20)\d\d)(?!\d|[.,]\d)")   # also in dates; not in 2019,50 €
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
