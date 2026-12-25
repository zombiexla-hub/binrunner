"""Put a bin that was built offline into a duplicate project: every tool that writes a NEW bin goes through here.

The bin is built and checked in a private folder first. It is then placed only when the project is one Binrunner may
write in, Avid is closed, no bin in the project has the same bin UID, and nothing is at the target yet. After placing,
the file is read again; if it does not pass there it is taken out.
"""
import glob, hashlib, os, shutil

from . import avb_container as ac, guard, sense, writer

BR_FOLDER = "_BINRUNNER"
REPORT_DIR = os.path.expanduser(os.environ.get("BINRUNNER_REPORTS", "~/.binrunner/reports"))


def run_folder(pname, kind, run=None):
    """The folder of a plan: the one named, else the newest of this kind for the project."""
    if run:
        return os.path.join(REPORT_DIR, pname, os.path.expanduser(run))
    runs = sorted(glob.glob(os.path.join(glob.escape(os.path.join(REPORT_DIR, pname)), f"{kind}_*", "run.json")))
    if not runs:
        raise FileNotFoundError(f"no plan of this kind for this project yet: run stage='plan' first")
    return os.path.dirname(runs[-1])


def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def next_name(root, prefix, day):
    """The first free (`tag`, file name, path) for `_BINRUNNER/<prefix> <day>[.n].avb`."""
    n = 1
    while True:
        tag = day + ("" if n == 1 else f".{n}")
        name = f"{prefix} {tag}.avb"
        dest = os.path.join(root, BR_FOLDER, name)
        if not os.path.exists(dest):
            return tag, name, dest
        n += 1


def check_target(root, dest, what):
    """Raise WriteRefused unless a new bin may be placed at `dest` right now."""
    if not guard.may_write(root):
        raise guard.WriteRefused(guard.why_not(root))
    if sense.avid_running():
        raise guard.WriteRefused(f"Avid is running: quit Avid first ({what} is placed as a new bin file)")
    why = ac.refuse_target(root, dest)
    if why:
        raise guard.WriteRefused(why)


def uid_clash(root, path):
    uid = ac.bin_uid(path)
    return [os.path.relpath(os.path.join(dp, fn), root) for dp, _d, fs in os.walk(root) for fn in fs
            if fn.endswith(".avb") and not fn.startswith("._") and os.path.relpath(dp, root).split(os.sep)[0] != "Trash"
            and ac.bin_uid(os.path.join(dp, fn)) == uid]


def place(root, built, dest, tool, run):
    """Copy the checked bin `built` to `dest`. Returns (sha256, None) or (None, why it was not placed)."""
    clash = uid_clash(root, built)
    if clash:
        return None, f"bin UID clash with {clash}"
    h = sha(built)
    with writer.job(tool, guard.project_name(root)):
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        if sense.avid_running():                                 # the build took a while: look again right before
            raise guard.WriteRefused("Avid was started during the build: quit it and run stage='build' again")
        try:
            ac.put_file(built, dest)
        except FileExistsError:
            raise guard.WriteRefused(f"{os.path.relpath(dest, root)} appeared during the build; nothing was replaced")
        if sha(dest) != h or not ac.check(dest).get("ok") or ac.refuse_target(root, dest):
            bad = os.path.join(run, "failed_" + os.path.basename(dest))      # it is ours and a moment old: take it out again
            shutil.move(dest, bad)
            return None, f"the bin did not pass its checks in place; it was moved to {bad}"
    return h, None
