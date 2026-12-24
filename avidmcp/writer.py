"""Single-writer lock: at most ONE Binrunner write job drives Avid at a time, across every process.

Why: Claude Code and the Claude desktop app each spawn their own Binrunner MCP server. Two G1 jobs at
once fight over Avid's focus (G1 rule, 2026-11-03: anything that takes focus between activate and
DoCommand silently kills the command). An OS-level flock on ~/.binrunner/writer.lock is held for the
whole job; a second writer is refused at once with who holds it and since when. The kernel releases the
lock if the holder dies, so a crash can never leave Avid "locked" by a ghost.

Usage:
    with writer.job("group_pair", project) as j:
        j.step("subclips")   # optional progress, readable by `writer.status()`
        ...
"""
import contextlib, fcntl, json, os, time

LOCK = os.path.expanduser(os.environ.get("BINRUNNER_WRITER_LOCK", "~/.binrunner/writer.lock"))


class WriterBusy(RuntimeError):
    pass


class _Job:
    def __init__(self, fh, info):
        self._fh, self.info = fh, info

    def step(self, what):
        self.info["step"], self.info["step_at"] = what, time.time()
        self._fh.seek(0); self._fh.truncate()
        self._fh.write(json.dumps(self.info)); self._fh.flush()


def status():
    """Who holds the writer, if anyone (never blocks)."""
    if not os.path.exists(LOCK):
        return {"busy": False}
    with open(LOCK, "r") as fh:         # shared: looking must never make a job that starts now think it is busy
        try:
            fcntl.flock(fh, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            fh.seek(0)
            try:
                return {"busy": True, **json.loads(fh.read() or "{}")}
            except ValueError:
                return {"busy": True}
        fcntl.flock(fh, fcntl.LOCK_UN)
    return {"busy": False}


@contextlib.contextmanager
def job(tool, project):
    os.makedirs(os.path.dirname(LOCK), exist_ok=True)
    fh = open(LOCK, "a+")
    for left in (3, 2, 1, 0):               # a status() call holds a shared lock for an instant
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            if left:
                time.sleep(0.1)
    else:
        fh.seek(0)
        try:
            held = json.loads(fh.read() or "{}")
        except ValueError:
            held = {}
        fh.close()
        since = time.strftime("%H:%M:%S", time.localtime(held.get("started", 0))) if held.get("started") else "?"
        raise WriterBusy(f"another Binrunner write is running: {held.get('tool', '?')} on {held.get('project', '?')} "
                         f"(pid {held.get('pid', '?')}, since {since}, step {held.get('step', '-')}); try again when it ends")
    j = _Job(fh, {"tool": tool, "project": project, "pid": os.getpid(), "started": time.time()})
    j.step("start")
    try:
        yield j
    finally:
        fh.seek(0); fh.truncate(); fh.flush()
        fcntl.flock(fh, fcntl.LOCK_UN)
        fh.close()
