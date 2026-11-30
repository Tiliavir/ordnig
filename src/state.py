"""
state.py – shared rules for the .ordnig folders and the exit codes.

Exit codes (for cron, systemd and scripts):
  0  all done
  1  errors in single files (read the report) or crash
  2  wrong call or setup: archive/inbox missing or not mounted, read-only, tools missing,
     bad rules.toml, data from a newer or older version
  3  another run is using the same .ordnig folder right now
  4  sort: done, but files wait in the review folder
  (bit rot check: 1 if files changed or are missing)

There is one .ordnig folder for everything that stays between runs: in the inbox
(<archive>/Inbox or --inbox), because the container runs on different machines and in
different versions. It holds a lock and its format version (version.json).

This module is the only one that knows the files in it: callers use a State and ask it for
facts (converted originals, rule copies, the checksum baseline …), never for file names or
log columns. Writers call State.open() first: inbox present and writable, lock, format.
"""
import contextlib, csv, fcntl, json, os, re, shutil, socket, sys, time
from pathlib import Path

OK, ERROR, SETUP, LOCKED, REVIEW = 0, 1, 2, 3, 4

INBOX, STATE = "Inbox", ".ordnig"
FORMAT = 2               # layout of the .ordnig folders; +1 on every incompatible change
MIGRATIONS = {}          # {old version: function(folder, archive)} lifts a folder by one version
# The files of the state folder (see docs/arc42/08-concepts.md)
RULES, TEXTS, BASELINE = "rules.toml", "texts.json.gz", "manifest.sha256"
RUN_LOG, SORT_LOG = "run-log.csv", "sort-log.csv"
RUN_FIELDS = ["source", "action", "target", "status", "pdfa", "note", "time", "seconds"]
RUN_PATHS = ("source", "target")          # stored relative to the archive
SORT_FIELDS = ["time", "file", "status", "to", "copies", "source", "reason", "sha256"]
COPY_SEP = " | "                          # between the copies of one filed document
# Files of the German versions (up to 0.9): not migrated before production, so refused.
OLD_NAMES = ("regeln.toml", "protokoll.csv", "texte.json.gz", "migration_log.csv")

_held = []               # open locks until the process ends (the lock belongs to the file descriptor)


def ordnig_version():
    p = Path(__file__).resolve().parent / "versions.txt"
    try:
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.startswith("ordnig:"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return "dev"


def inbox_dir(root: Path, inbox=None):
    """The inbox: --inbox, else <archive>/Inbox. Never searched for."""
    return Path(inbox).resolve() if inbox else (root / INBOX).resolve()


def state_dir(root: Path, inbox=None):
    return inbox_dir(root, inbox) / STATE


def need_inbox(inbox: Path):
    """Writers keep their state in the inbox; a missing inbox is not created (wrong mount?)."""
    if not inbox.is_dir():
        stop(f"Inbox missing: {inbox} – create it or pass --inbox PATH.")


def open_state(folder: Path, root: Path = None):
    """Creates the folder, locks it for this process and checks or writes the format version.
    Stops with exit code 3 if another run holds it, with 2 for another format version."""
    folder.mkdir(parents=True, exist_ok=True)
    lock(folder / "lock")
    check_old_names(folder)
    check_format(folder, root)


def check_old_names(folder: Path):
    old = [n for n in OLD_NAMES if (folder / n).exists()]
    if old:
        stop(f"{folder} was written by a German ordnig version ({', '.join(old)}).\n"
             f"Its state is not migrated: move {folder} away; rules go to rules.toml with the English keys.")


def lock(path: Path):
    """POSIX lock (lockf), also works across machines over NFS/SMB. The file stays;
    after a crash the system releases the lock, there is nothing to clean up."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        holder = os.pread(fd, 300, 0).decode("utf-8", "replace").strip() or "unknown"
        os.close(fd)
        print(f"{path.parent} is in use by another ordnig run ({holder}).\n"
              f"Wait until it is done.", file=sys.stderr)
        raise SystemExit(LOCKED)
    warn_local_lock(path)
    os.ftruncate(fd, 0)
    os.pwrite(fd, f"host {socket.gethostname()}, PID {os.getpid()}, "
                  f"since {time.strftime('%Y-%m-%d %H:%M:%S')}\n".encode(), 0)
    _held.append(fd)


def mount_of(path: Path, mounts="/proc/self/mounts"):
    """(file system, options) of the mount that path is on; None if unknown."""
    try:
        lines = Path(mounts).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    path, best = str(Path(path).resolve()), None
    for line in lines:
        f = line.split()
        if len(f) < 4:
            continue
        point = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), f[1])   # \040 = space
        inside = path == point or path.startswith(point.rstrip("/") + "/")
        if inside and (best is None or len(point) >= len(best[0])):
            best = (point, f[2], set(f[3].split(",")))
    return best[1:] if best else None


def warn_local_lock(path: Path, mounts="/proc/self/mounts"):
    """SMB/cifs with nobrl does not pass locks to the server: they only hold on this machine."""
    m = mount_of(path, mounts)
    if m and m[0] in ("cifs", "smb3") and "nobrl" in m[1]:
        print(f"Warning: {path.parent} is on an SMB mount with nobrl. The lock only holds on this "
              f"machine; a run on another machine is not prevented.\n"
              f"Mount without nobrl if ordnig runs on several machines.", file=sys.stderr)
        return True
    return False


def check_format(folder: Path, root: Path = None):
    vfile = folder / "version.json"
    if not vfile.exists():
        write_format(vfile, FORMAT)
        return
    try:
        fmt = int(json.loads(vfile.read_text(encoding="utf-8"))["format"])
    except (OSError, ValueError, KeyError, TypeError) as e:
        stop(f"{vfile} unreadable ({e}) – not guessing, please check.")
    if fmt > FORMAT:
        stop(f"{folder} comes from a newer ordnig version (format {fmt}, this one knows {FORMAT}).\n"
             f"Update the image instead of continuing with the old version.")
    while fmt < FORMAT:
        if fmt not in MIGRATIONS:
            stop(f"{folder}: format {fmt} cannot be lifted to {FORMAT}; move the folder away.")
        MIGRATIONS[fmt](folder, root)
        fmt += 1
        write_format(vfile, fmt)


def to_rel(value: str, root: Path):
    """Path for the log: relative to the archive, so it survives any mount layout.
    Absolute paths outside the archive stay as they are (cannot be mapped)."""
    if not value or not os.path.isabs(value):
        return value
    p = Path(value)
    return str(p.relative_to(root)) if p.is_relative_to(root) else value


def to_abs(value: str, root: Path):
    """Path from the log for this run."""
    return value if not value or os.path.isabs(value) else str(root / value)


def write_format(vfile: Path, fmt: int):
    tmp = vfile.with_suffix(".tmp")
    tmp.write_text(json.dumps({"format": fmt, "ordnig": ordnig_version()}) + "\n", encoding="utf-8")
    tmp.replace(vfile)


class State:
    """The .ordnig folder of one archive. Readers may use it without open(); writers open it."""

    def __init__(self, root: Path, inbox=None):
        self.root = Path(root).resolve()
        self.inbox = inbox_dir(self.root, inbox)
        self.dir = self.inbox / STATE
        self.rules, self.texts, self.baseline = self.dir / RULES, self.dir / TEXTS, self.dir / BASELINE
        self.run_log, self.sort_log = self.dir / RUN_LOG, self.dir / SORT_LOG

    def open(self):
        """For writers: the inbox must exist and be writable; then lock and check the format.
        Stops with 2 (setup) or 3 (locked)."""
        need_inbox(self.inbox)
        if not os.access(self.inbox, os.W_OK):
            stop(f"Inbox is read-only: {self.inbox} (it holds {STATE}/; archive mounted :ro?)")
        try:
            open_state(self.dir, self.root)
        except OSError as e:
            stop(f"{self.dir} not writable: {e.strerror or e}")
        return self

    # ------------------------------------------------------------ conversion log (run)
    def run_rows(self):
        """Rows of the conversion log, oldest first, paths absolute for this run."""
        rows = _read_csv(self.run_log, RUN_FIELDS)
        for r in rows:
            for k in RUN_PATHS:
                r[k] = to_abs(r[k], self.root)
        return rows

    def converted(self):
        """{original relative to the archive: [names of its copies that exist]} for check."""
        out = {}
        for r in self.run_rows():
            if r["status"] == "ok" and r["target"] and Path(r["target"]).exists():
                names = out.setdefault(os.path.relpath(r["source"], self.root), [])
                if Path(r["target"]).name not in names:
                    names.append(Path(r["target"]).name)
        return out

    def done_and_generated(self):
        """(originals whose PDF/A step is finished, files ordnig created) as absolute path texts."""
        done, generated = set(), set()
        for r in self.run_rows():
            if r["target"]:
                generated.add(r["target"])
            if r["action"] == "pdfa" and r["status"] in ("ok", "warning", "skipped"):
                done.add(r["source"])
        return done, generated

    @contextlib.contextmanager
    def run_log_writer(self):
        """put(row) appends one row (absolute paths are stored relative to the archive). Needs open()."""
        _check_header(self.run_log, RUN_FIELDS)
        new = not self.run_log.exists()
        with open(self.run_log, "a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=RUN_FIELDS)
            if new:
                w.writeheader()

            def put(row):
                w.writerow({**row, **{k: to_rel(row[k], self.root) for k in RUN_PATHS}})
                f.flush()
            yield put

    # ------------------------------------------------------------ filing log (sort)
    def check_sort_log(self):
        """Before the first move: a log of another version stops the run."""
        _check_header(self.sort_log, SORT_FIELDS)

    def append_sort(self, rows):
        """rows: dicts with SORT_FIELDS (copies as a list). Needs open()."""
        _check_header(self.sort_log, SORT_FIELDS)
        new = not self.sort_log.exists()
        with open(self.sort_log, "a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=SORT_FIELDS)
            if new:
                w.writeheader()
            for r in rows:
                w.writerow({**r, "copies": COPY_SEP.join(r["copies"])})

    def rule_copies(self):
        """Contents that sort filed several times by a rule: SHA-256 -> number of instances
        {to, copies…}. Recognised by content, so renaming or moving changes nothing."""
        counts = {}
        for r in _read_csv(self.sort_log, SORT_FIELDS):
            if r["status"] != "filed" or not r["copies"] or not r["sha256"]:
                continue
            n = 1 + sum(1 for k in r["copies"].split(COPY_SEP) if k)
            counts[r["sha256"]] = max(counts.get(r["sha256"], 0), n)
        return counts

    # ------------------------------------------------------------ checksum baseline (verify)
    def store_baseline(self, manifest: Path):
        """Replaces the baseline with this manifest, atomically and under the lock."""
        self.open()
        tmp = self.baseline.with_suffix(".tmp")
        try:
            shutil.copyfile(manifest, tmp)
            tmp.replace(self.baseline)
        except OSError as e:
            stop(f"Checksums not stored in {self.dir}: {e.strerror or e}")


def _check_header(path: Path, fields):
    """A log with other columns is neither read nor appended to (no migrations before production)."""
    if not path.is_file():
        return
    with open(path, newline="", encoding="utf-8", errors="surrogateescape") as f:
        head = next(csv.reader(f), [])
    if head != fields:
        stop(f"{path}: columns of another ordnig version ({', '.join(head)}). "
             "Move it away; ordnig starts a new one.")


def _read_csv(path: Path, fields):
    if not path.is_file():
        return []
    _check_header(path, fields)
    with open(path, newline="", encoding="utf-8", errors="surrogateescape") as f:
        return list(csv.DictReader(f))


def main_cli():
    """For the entry script:
      state.py baseline <archive> [--inbox PATH]                   prints the baseline path
      state.py store-baseline <archive> [--inbox PATH] <manifest>  stores it under the lock"""
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["baseline", "store-baseline"])
    ap.add_argument("root", type=Path)
    ap.add_argument("manifest", type=Path, nargs="?")
    ap.add_argument("--inbox", type=Path, default=None)
    a = ap.parse_args()
    st = State(a.root, a.inbox)
    if a.cmd == "baseline":
        print(st.baseline)
    elif a.manifest is None:
        ap.error("store-baseline needs the manifest")
    else:
        st.store_baseline(a.manifest)


def stop(msg, code=SETUP):
    print(msg, file=sys.stderr)
    raise SystemExit(code)


def run(main):
    """Runs main(); sys.exit("text") (missing archive, bad rules …) becomes exit code 2."""
    try:
        code = main()
    except SystemExit as e:
        if isinstance(e.code, str):
            print(e.code, file=sys.stderr)
            code = SETUP
        else:
            code = e.code
    sys.exit(code or OK)


if __name__ == "__main__":
    run(main_cli)
