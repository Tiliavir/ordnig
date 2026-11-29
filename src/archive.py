"""
archive.py – what belongs to the archive: the one walk that check, run and sort share.

Never part of the archive: system folders (ordnig's state, recycle bins, snapshots and indexes
of NAS and operating systems; snapshots would count everything twice) and the inbox (mail is
checked and converted only after sort filed it). File names and extensions are read the same
way everywhere.
"""
import os
from pathlib import Path
import importlib.util
_spec = importlib.util.spec_from_file_location("state", Path(__file__).resolve().parent / "state.py")
state = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(state)

SYSTEM_DIRS = frozenset({
    state.STATE, ".git",
    "@eaDir", "#recycle", "#snapshot",                      # Synology
    "@Recycle", "@Recently-Snapshot", ".@__thumb",          # QNAP
    ".snapshot", ".snapshots",                              # NetApp, NFS, Btrfs/snapper
    "$RECYCLE.BIN", "System Volume Information",            # Windows
    ".Trashes", ".Spotlight-V100", ".fseventsd", ".TemporaryItems",  # macOS
    "lost+found", "OneNote_RecycleBin",
})
TEMP_PREFIXES = ("~$", ".~lock", "._")      # lock and resource files of Office, LibreOffice, macOS
HIDDEN_PREFIXES = (".", "#", "@")           # folders sort does not learn from (see walk)


def ext_of(name: str):
    """Lower-case extension without the dot; '' for none and for dot files like '.profile'."""
    return name.rsplit(".", 1)[-1].lower() if "." in name.lstrip(".") else ""


def is_temp(name: str):
    return name.startswith(TEMP_PREFIXES)


def skipped(root: Path, inbox):
    """Folders below the archive that do not belong to it: the inbox, if there is one."""
    if inbox is None:
        return set()
    inbox = Path(inbox)
    return {inbox} if inbox.is_dir() and inbox != Path(root) else set()


def inside(path: Path, folders):
    return any(path == f or f in path.parents for f in folders)


def walk(root: Path, inbox=None, ignore=(), hidden=True, errors=None):
    """os.walk over the archive, sorted: yields (folder, subfolders, files) with folder as Path.
    Leaves out system folders and the inbox; ignore: further folders relative to the archive;
    hidden=False also leaves out folders starting with . # @; errors: list for unreadable folders."""
    root = Path(root)
    skip = skipped(root, inbox) | {root / x for x in ignore}
    onerror = (lambda e: errors.append(str(e))) if errors is not None else None
    for dirpath, dirnames, filenames in os.walk(root, onerror=onerror):
        d = Path(dirpath)
        dirnames[:] = sorted(n for n in dirnames if n not in SYSTEM_DIRS and d / n not in skip
                             and (hidden or not n.startswith(HIDDEN_PREFIXES)))
        yield d, dirnames, sorted(filenames)


def files(root: Path, inbox=None):
    """All files of the archive (including temp files and links: callers decide)."""
    for d, _, names in walk(root, inbox):
        for n in names:
            yield d / n
