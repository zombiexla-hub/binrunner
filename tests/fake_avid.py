"""A stand-in for Media Composer: bins are JSON files, an open bin lives in memory and reaches the disk on CloseBin."""
import copy, itertools, json, os, types

import pytest

from avidmcp import binread, compat, guard, livebins, mcapi, multigroup, project

N = itertools.count(1)


def mob():
    return f"{next(N):064x}"


def item(name, kind="sequence", modified="2026-01-01T10:00:00", **k):
    return {"mob_id": mob(), "name": name, "kind": kind, "modified": modified, "color": "", "refs": [], "media": [], **k}


def write(path, items):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump({"items": items}, f)
    return path


def items(path):
    return json.load(open(path))["items"]


def names(path):
    return sorted(i["name"] for i in items(path))


def read_bin(path, with_media=True, with_refs=False, **k):
    return types.SimpleNamespace(path=path, error="", items=[types.SimpleNamespace(**i) for i in items(path)])


class Avid:
    """`fail`: {method: 'raise' | 'Failed' | callable(self, body)}"""
    def __init__(self, root):
        self.project, self.busy, self.mem, self.dirty, self.calls, self.fail = str(root), "Idle", {}, set(), [], {}

    def edit(self, path, fn):
        """The editor changes an open bin; nothing is on disk yet."""
        fn(self.mem[path]); self.dirty.add(path)

    def find(self, mid):
        mid = livebins_norm(mid)
        for p, its in self.mem.items():
            for i in its:
                if livebins_norm(i["mob_id"]) == mid:
                    return p, i
        raise RuntimeError(f"no open bin holds {mid}")

    def stream(self, m, b=None, h=None):
        if m == "GetBins":
            return [{"absolute_path": p} for p in self.mem] or [{}]
        if m == "GetListOfBinItems":
            kinds = {"sequences": "sequence", "subclips": "subclip", "masterClips": "clip", "groups": "group"}
            want = {kinds[f] for f in b["bin_flags"]}
            return [{"mob_name": i["name"], "mob_id": i["mob_id"]} for i in self.mem[b["bin_path"]] if i["kind"] in want]
        if m == "GetMarkers":
            return [{"info": self.find(b["mob_id"])[1].get("markers", [])}]
        raise KeyError(m)

    def call(self, m, b=None, h=None):
        self.calls.append(m)
        how = self.fail.get(m)
        if how == "raise":
            raise RuntimeError(f"{m} timed out")
        if how == "Failed":
            return {"header": {"status": "Failed", "error": {"command_error_message": "no"}}}
        if callable(how):
            how(self, b)
        return {"header": {"status": "Completed"}, "body": getattr(self, "do_" + m)(b or {}) or {}}

    def do_GetAppInfo(self, b): return {"app_busy_status": self.busy}
    def do_GetOpenProjectInfo(self, b): return {"path": self.project + "/"}
    def do_GetListOfWindows(self, b): return {"windows": [{"id": p, "type": "Bins", "name": os.path.basename(p)[:-4]} for p in self.mem]}

    def do_OpenBin(self, b):
        self.mem.setdefault(b["bin_path"], items(b["bin_path"]))

    def do_CloseBin(self, b):
        p = b["bin_path"]
        if p not in self.mem:
            raise RuntimeError("Bin is not opened.")
        its = self.mem.pop(p)
        if p in self.dirty:
            self.dirty.discard(p)
            write(p, its)
            os.utime(p, ns=(next(N) * 10**9,) * 2)

    def do_CreateBin(self, b):
        p = os.path.join(self.project, b["folder_path"], b["bin_name"] + ".avb")
        write(p, []); self.mem[p] = []

    def do_MoveBinItems(self, b):
        src, dst = b["source_bin_path"], b["destination_bin_path"]
        ids = {livebins_norm(m) for m in b["mob_id"]}
        go = [i for i in self.mem[src] if livebins_norm(i["mob_id"]) in ids]
        self.mem[src] = [i for i in self.mem[src] if i not in go]
        self.mem[dst] += go
        self.dirty |= {src, dst}

    def do_DuplicateBinItems(self, b):
        _, i = self.find(b["mob_id"][0])
        new = {**copy.deepcopy(i), "mob_id": mob(), "name": i["name"] + ".Copy.01"}
        self.mem[b["bin_path"]].append(new); self.dirty.add(b["bin_path"])
        return {"mob_id": [new["mob_id"]]}

    def do_SetMobInfo(self, b):
        p, i = self.find(b["mob_id"])
        i[{"Color": "color", "Name": "name"}[b["column"]["column_name"]]] = b["column"]["column_value"]
        self.dirty.add(p)

    def do_AddMarkers(self, b):
        p, i = self.find(b["mob_id"])
        i.setdefault("markers", []).extend(b["info"]); self.dirty.add(p)

    def do_CreateSubClip(self, b):
        p = b["destination_bin_path"]
        self.mem[p].append(item(b["clip_name"], "subclip")); self.dirty.add(p)
        return {"mob_id": self.mem[p][-1]["mob_id"], "clip_name": b["clip_name"]}

    def do_LinkFile(self, b):
        p = b["destination_bin"]
        self.mem[p].append(item(os.path.basename(b["file_path"]), "clip", media=[{"kind": "linked", "path": b["file_path"]}]))
        self.dirty.add(p)
        return {"mob_id": self.mem[p][-1]["mob_id"]}


def livebins_norm(m):
    from avidmcp.mobid import norm_id
    return norm_id(m)


@pytest.fixture
def avid(tmp_path, monkeypatch):
    """A duplicate project 'Show_BR' (writable) open in the fake Avid, and the real one 'Show' beside it."""
    roots = tmp_path / "projects"
    for n in ("Show", "Show_BR"):
        write(str(roots / n / "CUTS" / "CURRENT CUT.avb"), [])
        write(str(roots / n / "CUTS" / "OLD CUTS.avb"), [])
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("BINRUNNER_WRITE_PROJECTS", str(roots / "Show_BR"))
    monkeypatch.setenv("BINRUNNER_PROJECT_ROOTS", str(roots))
    monkeypatch.setattr("avidmcp.writer.LOCK", str(tmp_path / "w.lock"))
    monkeypatch.setattr(project, "find_project", lambda p: p if os.path.isdir(p) else str(roots / p))
    monkeypatch.setattr(binread, "read_bin", read_bin)
    monkeypatch.setattr(livebins, "SETTLE", 0)
    monkeypatch.setattr(compat, "app_version", lambda app=None: "26.8.0.1")
    monkeypatch.setattr("avidmcp.store.connect", lambda *a, **k: None)
    monkeypatch.setattr("avidmcp.store.log_run", lambda *a, **k: None)
    a = Avid(roots / "Show_BR")
    monkeypatch.setattr(mcapi, "MCAPI", lambda *x, **k: a)
    monkeypatch.setattr(multigroup, "MCAPI", lambda *x, **k: a)
    a.root = str(roots / "Show_BR")
    a.cur, a.old = (os.path.join(a.root, "CUTS", n + ".avb") for n in ("CURRENT CUT", "OLD CUTS"))
    return a
