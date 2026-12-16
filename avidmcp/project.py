"""Find Avid projects and their bins on disk (no Avid needed)."""
import os, time

from . import bible
from .paths import project_roots, check_read

SKIP_DIRS = {"SearchData", "Statistics", "WaveformCache"}
WRT_GRACE_S = 300   # how long a fresh <bin>.wrt counts as "Avid is saving this bin right now"


def list_projects():
    out = []
    for root in project_roots():
        if not os.path.isdir(root):
            continue
        for name in sorted(os.listdir(root)):
            p = os.path.join(root, name)
            if not os.path.isdir(p):
                continue
            avp = [f for f in os.listdir(p) if f.endswith(".avp")]
            if avp:
                out.append({"name": name, "path": p, "avp": avp[0]})
    return out


def find_project(name_or_path):
    if os.path.isdir(name_or_path):
        return check_read(name_or_path)
    want = name_or_path.lower()
    hits = [p for p in list_projects() if p["name"].lower() == want] or \
           [p for p in list_projects() if want in p["name"].lower()]
    if not hits:
        raise FileNotFoundError(f"no Avid project matching {name_or_path!r}")
    if len(hits) > 1:
        raise LookupError(f"{name_or_path!r} matches several projects: {[h['name'] for h in hits]}")
    return hits[0]["path"]


def list_bins(project, include_trash=False):
    root = find_project(project)
    out = []
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and (include_trash or d != "Trash"))
        for fn in sorted(files):
            if fn.endswith(".avb") and not fn.startswith("._"):
                p = os.path.join(dirpath, fn)
                st = os.stat(p)
                rel = os.path.relpath(p, root)
                out.append({"bin": rel[:-4], "path": p, "folder": os.path.dirname(rel),
                            "size": st.st_size, "mtime": st.st_mtime,
                            "trash": rel.startswith("Trash" + os.sep)})
    return out


def _stem(path):
    return path[:-4] if path.endswith((".avb", ".wrt")) else path


def list_stray_wrt(project, include_trash=False):
    """Avid saves a bin by writing <bin>.wrt, deleting the .avb, then renaming the .wrt (decompiled 2026-11-17).
    A .wrt that is still there is a save that never finished: a crash, a full disk, a dropped share. When the
    .avb is missing too, the .wrt may be the newest copy of the bin. Reports every one; never deletes."""
    root = find_project(project)
    out = []
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and (include_trash or d != "Trash"))
        for fn in sorted(files):
            if fn.endswith(".wrt") and not fn.startswith("._"):
                p = os.path.join(dirpath, fn)
                st = os.stat(p)
                rel = os.path.relpath(p, root)
                out.append({"wrt": rel, "bin": rel[:-4], "path": p, "size": st.st_size, "mtime": st.st_mtime,
                            "age_h": round((time.time() - st.st_mtime) / 3600, 1),
                            "bin_exists": os.path.exists(_stem(p) + ".avb"),
                            "trash": rel.startswith("Trash" + os.sep)})
    return out


def saving_now(path, grace_s=WRT_GRACE_S):
    """True while Avid is mid-save on this bin: its .wrt sibling exists and is fresh. In that window the
    .avb is deleted before the .wrt is renamed, so a missing .avb is not a lost bin."""
    try:
        return time.time() - os.stat(_stem(path) + ".wrt").st_mtime < grace_s
    except OSError:
        return False


def _bible_bins(project):
    """The show's own bins: the bible's `bins.required`, as lower-case names relative to the project folder.
    Empty when the project has no bible or the bible cannot be read (the caller then stays ambiguous)."""
    try:
        b = bible.load(os.path.basename(os.path.normpath(find_project(project)))) or {}
    except bible.BibleError:
        return set()
    return {str(r).lower().removesuffix(".avb") for r in (b.get("bins") or {}).get("required") or []}


def resolve_bin(project, bin_name):
    """Accept 'CURRENT CUT', a full relative name, or a path."""
    if bin_name.endswith(".avb") and os.path.isfile(bin_name):
        return check_read(bin_name)
    bins = list_bins(project, include_trash=True)
    want = bin_name.lower().removesuffix(".avb")
    exact = ([b for b in bins if b["bin"].lower() == want]          # full relative name wins (Trash/X vs X)
             or [b for b in bins if os.path.basename(b["bin"]).lower() == want and not b["trash"]]
             or [b for b in bins if os.path.basename(b["bin"]).lower() == want])
    hits = exact or [b for b in bins if want in b["bin"].lower() and not b["trash"]]
    if not hits:
        raise FileNotFoundError(f"no bin matching {bin_name!r}")
    if len(hits) > 1:
        # A short name ('INTERVIEWS') can also sit inside a support bin's name ('CUT SOURCES - INTERVIEWS').
        # The show's own tree (bible `bins.required`) settles it, and only when it names exactly one of them.
        own = _bible_bins(project)
        named = [h for h in hits if h["bin"].lower() in own]
        if len(named) == 1:
            hits = named
    if len(hits) > 1:
        raise LookupError(f"{bin_name!r} matches several bins: {[h['bin'] for h in hits]}")
    return hits[0]["path"]
