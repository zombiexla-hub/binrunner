"""Bins that a write job touches while Avid is open.

Avid keeps the bin an editor is working in in memory and writes it to disk when the bin is closed. A plan is worked
out from the FILE, so a job that starts from the file while the bin has unsaved work would back up and compare the
wrong thing. Every live job therefore runs inside a Session, which

  1. checks the project (open, allowed, Avid idle) before anything and again before every change,
  2. closes the bins it needs, which makes Avid save them; if that changed a file, the plan was out of date: the bins
     are opened again and the job is refused, so the editor can look at a fresh plan,
  3. copies the saved files to a folder of its own (same sub-folders as in the project, a new folder every time),
  4. writes job.json beside the copies after every step, so an interrupted job can be traced and undone,
  5. at the end closes what it opened and opens again what the editor had open.
"""
import contextlib, contextvars, datetime as dt, json, os, shutil, tempfile, time

from . import avb_container, guard, project as proj

SETTLE = 2.0            # Avid needs a moment after each open/close; fast calls have crashed it
BACKUPS = "~/.binrunner/backups"


class LiveBinError(RuntimeError):
    """Avid did not do what was asked, or the bins are not as planned. The message is meant for the editor."""


def settle(s=None):
    time.sleep(SETTLE if s is None else s * SETTLE / 2.0)


def same_file(a, b):
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.normpath(a) == os.path.normpath(b)


def open_bins(c):
    """Paths of the bins open in Avid."""
    got = c.stream("GetBins", {"project_path": "", "request_flag": ["BinType", "OnlyOpen"]})
    return [b["absolute_path"] for b in got if b.get("absolute_path")]


def is_open(c, path):
    return any(same_file(path, p) for p in open_bins(c))


def checked(method, reply):
    """The reply, or LiveBinError when Avid answered with a failure instead of raising."""
    h = (reply or {}).get("header") or {}
    if h.get("status") == "Failed" or (h.get("error") and not h["error"].get("is_warning")):
        why = (h.get("error") or {}).get("command_error_message") or h.get("status")
        raise LiveBinError(f"Avid refused {method}: {why}")
    return reply


def find_bin(root, name):
    """Path of the bin called exactly `name` (Trash excluded), or None. Two of them is an error, never a guess."""
    hits = [b["path"] for b in proj.list_bins(root) if os.path.basename(b["bin"]) == name]
    if len(hits) > 1:
        raise LiveBinError(f"two bins are called {name!r}: {[os.path.relpath(h, root) for h in hits]}; rename one first")
    return hits[0] if hits else None


def create_bin(c, root, rel):
    """Make a bin (project-relative name, no extension) in Avid and wait for its file. Returns the path."""
    path = os.path.join(root, rel + ".avb")
    if os.path.exists(path):
        raise LiveBinError(f"{rel} already exists")
    checked("CreateBin", c.call("CreateBin", {"folder_path": os.path.dirname(rel), "bin_name": os.path.basename(rel),
                                              "option": "FloatBin"}))
    for _ in range(12):
        settle(1.0)
        if os.path.exists(path):
            if is_open(c, path):                 # a new bin opens by itself; every job starts from closed, saved bins
                checked("CloseBin", c.call("CloseBin", {"bin_path": path}))
                settle()
            return path
    raise LiveBinError(f"Avid did not create the bin {rel}")


def own_bin(c, root, name):
    """Binrunner's own bin `name`: the existing one, or a new one at the top of the project. (path, created)"""
    p = find_bin(root, name)
    return (p, False) if p else (create_bin(c, root, name), True)


def backup_dir(tool):
    base = os.path.join(os.path.expanduser(BACKUPS), tool)
    os.makedirs(base, exist_ok=True)
    return tempfile.mkdtemp(prefix=f"{dt.datetime.now():%y%m%d-%H%M%S}-", dir=base)


def back_up(folder, root, paths):
    """Copy bins into `folder`, keeping their place in the project (two bins may share a name) and Avid's view state."""
    for p in paths:
        dst = os.path.join(folder, os.path.relpath(p, root))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(p, dst)
        avb_container.copy_sidecar(p, dst)
        if os.path.getsize(dst) != os.path.getsize(p):
            raise LiveBinError(f"the backup of {os.path.basename(p)} is not complete; nothing was changed")


def _stamp(p):
    st = os.stat(p)
    return st.st_mtime_ns, st.st_size


_replan = contextvars.ContextVar("replan", default=None)


@contextlib.contextmanager
def planned(p, again):
    """Run a job for plan `p`. Closing a bin that was open often makes Avid save it, even when nobody edited it. `again()`
    works the plan out once more from the saved bins: the job goes on only when the plan is still the same one."""
    from .confirm import plan_id
    token = _replan.set(lambda: plan_id(again()) == plan_id(p))
    try:
        yield
    finally:
        _replan.reset(token)


class Session:
    """steady: the job looks at every item again itself, so a bin that Avid saved just now does not make its plan old."""
    def __init__(self, c, root, tool, paths, export=False, steady=False):
        self.steady = steady
        self.c, self.root, self.tool, self.export = c, root, tool, export
        self.paths = list(dict.fromkeys(paths))
        self.was_open, self.stamps, self.notes, self.steps = [], {}, [], []
        self.backup = None

    # -- checks -------------------------------------------------------------------------------------------------
    def check(self):
        """The right project is still open, still allowed, and Avid is idle."""
        return guard.check_export(self.c, self.root) if self.export else guard.check_write(self.c, self.root)

    # -- open / close ------------------------------------------------------------------------------------------
    def _close(self, p):
        checked("CloseBin", self.c.call("CloseBin", {"bin_path": p}))
        settle()
        if is_open(self.c, p):
            raise LiveBinError(f"Avid did not close {os.path.basename(p)}")
        for _ in range(20):                                  # <bin>.wrt is a save that has not finished
            if os.path.exists(p) and not os.path.exists(p[:-4] + ".wrt"):
                return
            settle(1.0)
        raise LiveBinError(f"Avid is still saving {os.path.basename(p)}")

    def open(self, p, read_only=False):
        if is_open(self.c, p):
            self._close(p)
        r = checked("OpenBin", self.c.call("OpenBin", {"bin_path": p, "read_only": read_only}))
        body = r.get("body") or {}
        if body.get("is_locked_by_other") and not read_only:
            raise LiveBinError(f"{os.path.basename(p)} is locked by {body.get('lock_owner') or 'someone else'}")
        settle()
        self.stamps[p] = _stamp(p)

    def save(self, p, wait=True):
        """Close the bin so Avid writes it. True when the file changed."""
        before = self.stamps.get(p)
        if is_open(self.c, p):
            self._close(p)
        for _ in range(8 if wait else 1):
            if _stamp(p) != before:
                return True
            settle(1.0)
        return False

    def show(self, p):
        """Leave this bin open for the editor when the job ends."""
        if p not in self.was_open:
            self.was_open.append(p)

    # -- the job -----------------------------------------------------------------------------------------------
    def change(self, method, body, note=None):
        """One change in Avid: check again, ask, and refuse an answer that says it failed."""
        self.check()
        self.record(method, note or {k: v for k, v in body.items() if k != "mob_id"}, "asked")
        r = checked(method, self.c.call(method, body))
        self.steps[-1]["state"] = "answered"
        self._write()
        settle(1.0)
        return r

    def record(self, step, detail=None, state="done"):
        self.steps.append({"at": dt.datetime.now().isoformat(timespec="seconds"), "step": step, "detail": detail, "state": state})
        self._write()

    def _write(self):
        if self.backup:
            f = os.path.join(self.backup, "job.json")
            with open(f + ".tmp", "w") as h:
                json.dump({"tool": self.tool, "project": self.root, "bins": [os.path.relpath(p, self.root) for p in self.paths],
                           "restore": "with Avid closed, copy a bin from this folder back over the one in the project",
                           "steps": self.steps}, h, indent=1, default=str)
            os.replace(f + ".tmp", f)

    def __enter__(self):
        self.check()
        try:
            now = open_bins(self.c)
            stale = []
            for p in self.paths:
                self.stamps[p] = _stamp(p)
                if any(same_file(p, q) for q in now):
                    self.was_open.append(p)
                    self._close(p)
                    if _stamp(p) != self.stamps[p]:
                        stale.append(os.path.basename(p)[:-4])
                    self.stamps[p] = _stamp(p)
            same = _replan.get()
            if stale and (self.steady or (same and same())):
                self.notes.append(f"{', '.join(stale)} was open with changes Avid had not saved; Avid saved it first")
            elif stale:
                raise LiveBinError(f"{', '.join(stale)} had unsaved work in Avid, so this plan was out of date. Avid has "
                                   "saved it now and nothing else was changed: run it again")
            self.backup = backup_dir(self.tool)
            back_up(self.backup, self.root, self.paths)
            self._write()
        except BaseException:
            self._restore_windows()
            raise
        return self

    def _restore_windows(self):
        for p in self.paths:
            try:
                if p in self.was_open:
                    if is_open(self.c, p):               # perhaps read-only, by this job
                        self._close(p)
                    checked("OpenBin", self.c.call("OpenBin", {"bin_path": p, "read_only": False}))
                    settle()
                elif is_open(self.c, p):
                    self._close(p)
            except Exception as e:
                self.notes.append(f"{os.path.basename(p)} could not be put back the way it was "
                                  f"({'open' if p in self.was_open else 'closed'}): {type(e).__name__}: {str(e)[:120]}")

    def __exit__(self, et, ev, tb):
        self.record("end", f"{et.__name__}: {ev}" if et else None, "failed" if et else "done")
        self._restore_windows()
        return False
