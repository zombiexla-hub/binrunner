"""project_setup: made-up camera files and the fake Avid. No real project."""
import json, os, shutil, subprocess

import pytest

from avidmcp import groups, output, setup_project as S
from fake_avid import avid, item, mob                                              # noqa: F401 (fixture)
from test_musicedit import needs_ffmpeg

F24 = "24000/1001"


def cam(path, when, size="640x360", secs=1, rate="30", sound=True, seed=440):
    a = ["-f", "lavfi", "-i", f"sine={seed}:r=48000:d={secs}"] if sound else []
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s={size}:r={rate}:d={secs}", *a, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    "-metadata", f"creation_time={when}", str(path)], check=True)
    return str(path)


def test_frames_avid_does_not_read_are_fitted():
    assert S.frame(1920, 1080) == (1920, 1080) and S.frame(1440, 1080) == (1920, 1080)
    assert S.frame(1080, 1440) == (1080, 1920) and S.frame(3024, 4032) == (2160, 3840)


def test_shot_time_keeps_the_shoots_own_zone():
    assert S.shot_time("2024-06-27T23:30:00+0900").strftime("%Y-%m-%d %H:%M") == "2024-06-27 23:30"
    assert S.shot_time("nonsense") is None


@needs_ffmpeg
def test_plan_and_prep(tmp_path, monkeypatch, avid):
    src = tmp_path / "card"; src.mkdir()
    a = cam(src / "IMG 1.mov", "2024-06-27T19:00:00Z")
    shutil.copy(a, src / "copy of 1.mov")
    cam(src / "IMG_2.mov", "2024-06-29T19:00:00Z", size="360x480", sound=False)
    (src / "broken.mov").write_bytes(b"no")
    monkeypatch.setattr(S.newbin, "REPORT_DIR", str(tmp_path / "rep"))
    monkeypatch.setattr(output, "OUT_ROOT", str(tmp_path / "out"))
    p = S.project_setup(avid.root, sources=[str(src)], prefix="FF")
    assert p["ok"] and p["shots"] == 2 and p["days"] == 2 and p["left_out_count"] == 2, p
    assert "01 FOOTAGE/FOOTAGE 2024" in p["bins"] and "06 CUTS/CURRENT CUT" in p["bins"]
    assert not S.project_setup(avid.root, "prep")["applied"] and not os.path.exists(p["media_folder"])
    b = S.project_setup(avid.root, "build", True)
    assert not b["ok"] and "no media yet" in b["refused"] and "CreateBin" not in avid.calls
    S.work(p["run"])
    st = S.project_setup(avid.root, "status")
    assert st["ready"] == 2 and not st["failed"], st["failed"]
    r = json.load(open(os.path.join(p["run"], "run.json")))
    for s in r["shots"]:
        assert S.measured(s["out"], s, "23.976")[1] is None
        tc = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream_tags=timecode", "-of", "csv=p=0", s["out"]], capture_output=True, text=True).stdout
        assert s["tc"] in tc
    assert r["shots"][1]["frame"] == [1080, 1920]


class Monitors:
    """The source and record monitors, on top of the fake Avid."""
    def __init__(self, a, monkeypatch):
        self.a, self.src, self.rec, self.pos, self.short = a, None, None, 0, None
        for n in ("CreateSequence", "LoadMobsIntoViewer", "GetViewerMobs", "DoCommand", "SetPosition", "SetMobInfo"):
            setattr(a, "do_" + n, getattr(self, n))
        monkeypatch.setattr(S.mcapi, "MCAPI", lambda *x, **k: a)
        monkeypatch.setattr(groups, "_frontmost", lambda: "AvidMediaComposer")
        monkeypatch.setattr(S.cutwalk, "walk", lambda p, m: {"uses": next(i for i in a_items(p) if i["mob_id"] == m)["uses"]})

    def CreateSequence(self, b):
        i = item(b["name"], uses=[], edit_rate="23.976")
        self.a.mem[b["binPath"]].append(i); self.a.dirty.add(b["binPath"])
        self.rec, self.pos = i["mob_id"], 0
        return {"mobId": i["mob_id"]}

    def LoadMobsIntoViewer(self, b):
        self.a.find(b["mob_ids"][0])
        if b["view_type"] == "Source":
            self.src = b["mob_ids"][0]
        else:
            self.rec = b["mob_ids"][0]

    def GetViewerMobs(self, b):
        s, f = divmod(self.pos, 24)
        return {"mobs": [{"mob_id": self.src, "view_type": "Source"}, {"mob_id": self.rec, "view_type": "Record", "current_timecode": f"01:00:{s:02d}:{f:02d}"}]}

    def SetPosition(self, b): self.pos = b["offset"]

    def SetMobInfo(self, b):
        p, i = self.a.find(b["mob_id"])
        i[b["column"]["column_name"]] = b["column"]["column_value"]; self.a.dirty.add(p)

    def DoCommand(self, b):
        assert b["commandId"] == S.SPLICE
        n = 10 if self.short else 24
        p, i = self.a.find(self.rec)
        i["uses"] += [{"track": t, "rec": self.pos, "len": n, "mob": self.src, "src_in": 0} for t in ("V1", "A1", "A2")]
        self.a.dirty.add(p); self.pos += n


def a_items(p):
    return json.load(open(p))["items"]


@pytest.fixture
def ready(tmp_path, monkeypatch, avid):
    """A plan whose media is made: two days, three shots."""
    monkeypatch.setattr(S.newbin, "REPORT_DIR", str(tmp_path / "rep"))
    run = tmp_path / "rep" / "Show_BR" / "setup_1"; run.mkdir(parents=True)
    shots = []
    for n, day in (("A", "2023-01-02"), ("B", "2023-01-02"), ("C", "2024-01-02")):
        f = tmp_path / f"{n}.mov"; f.write_bytes(b"x")
        shots.append({"name": n, "day": day, "out": str(f), "w": 1920, "h": 1080, "camera": "", "path": str(f)})
    json.dump({"project": "Show_BR", "prefix": "FF", "rate": "23.976", "folder": str(tmp_path), "bins": ["03 MUSIC"], "shots": shots, "gb": 1}, open(run / "run.json", "w"))
    (run / "prep.jsonl").write_text("".join(json.dumps({"name": s["name"], "ok": True, "frames": 24, "why": None}) + "\n" for s in shots))
    return avid, Monitors(avid, monkeypatch)


def test_build_makes_bins_links_and_days_once(ready):
    a, _ = ready
    p = S.project_setup(a.root, "build")
    assert p["ok"] and not p["applied"] and len(p["new_bins"]) == 5 and "CreateBin" not in a.calls
    r = S.project_setup(a.root, "build", True)
    assert r["ok"] and r["linked"] == 3 and r["days_done"] == 2, r
    d = a_items(os.path.join(a.root, "02 DAY STRINGOUTS", "DAYS 2023.avb"))
    assert [i["name"] for i in d] == ["FF_DAY_230102"] and len(d[0]["uses"]) == 6
    c = a_items(os.path.join(a.root, "01 FOOTAGE", "FOOTAGE 2023.avb"))
    assert c[0]["Shoot Date"] == "2023-01-02" and c[0]["Comments"].startswith("HORIZONTAL 1920x1080")
    a.calls.clear()
    again = S.project_setup(a.root, "build", True)
    assert again["ok"] and again["days_done"] == 2 and not {"LinkFile", "CreateSequence", "DoCommand", "CreateBin"} & set(a.calls)


def test_a_wrong_splice_stops_and_the_next_run_starts_that_day_again(ready):
    a, m = ready
    m.short = True
    r = S.project_setup(a.root, "build", True)
    assert not r["ok"] and "24 expected" in r["refused"] and a.calls.count("DoCommand") == 1 and r["linked"] == 3
    m.short = None
    r = S.project_setup(a.root, "build", True)
    assert r["ok"] and r["day_sequences"] == ["FF_DAY_230102_r2", "FF_DAY_240102"], r


def test_avid_going_quiet_is_reported(ready):
    a, _ = ready
    a.fail["LinkFile"] = "raise"
    r = S.project_setup(a.root, "build", True)
    assert not r["ok"] and "timed out" in r["refused"]


def test_the_real_project_is_refused(ready, monkeypatch):
    a, _ = ready
    monkeypatch.setenv("BINRUNNER_WRITE_PROJECTS", "/nowhere")
    r = S.project_setup(a.root, "build", True)
    assert not r["ok"] and "CreateBin" not in a.calls and "LinkFile" not in a.calls


def test_avid_is_given_its_own_spelling_of_the_ids(monkeypatch):
    """A bin file spells a mob id urn:smpte:umid:...; Avid answers "Some mobs was skipped" to that (live, 2026-12-24)."""
    urn = lambda x: "urn:smpte:umid:060a2b34.01010100.01010f00.13000000." + ".".join([x * 8] * 4)
    asked, state = [], {"Record": S.api_id(urn("a")), "pos": 0}

    class Job:
        c = None

        def change(self, method, body, note=None):
            asked.append((method, json.dumps(body)))
            if method == "CreateSequence":
                return {"body": {"mobId": state["Record"]}}
            if method == "LoadMobsIntoViewer":
                state[body["view_type"]] = body["mob_ids"][0]
            if method == "DoCommand":
                state["pos"] += 24
            return {"body": {}}
    monkeypatch.setattr(S, "_viewers", lambda c: {"Record": {"mob_id": state["Record"], "current_timecode": f"01:00:{state['pos'] // 24:02d}:00"}, "Source": {"mob_id": state.get("Source")}})
    monkeypatch.setattr(S, "_calm", lambda c: None)
    monkeypatch.setattr(S, "_front", lambda: None)
    S.assemble(Job(), "/b.avb", "DAY", [(urn("b"), 24), (urn("c"), 24)], 24)
    assert state["pos"] == 48 and not [b for _, b in asked if "urn:" in b]


@needs_ffmpeg
@pytest.mark.parametrize("size", ["1920x1080", "360x480"])
def test_a_mac_without_apples_encoder_still_makes_the_media(tmp_path, monkeypatch, size):
    w, h = map(int, size.split("x"))
    r = {"name": "A", "path": cam(tmp_path / "a.mov", "2024-06-27T19:00:00Z", size=size), "out": str(tmp_path / "o" / "A.mov"), "w": w, "h": h, "frame": list(S.frame(w, h)),
         "channels": 1, "slow": False, "hdr": False, "rot": 0, "fps": 30, "when": "2024-06-27T19:00:00+00:00", "tc": "12:00:00:00", "out_secs": 1.0}
    real, tried = S.command, []

    def command(*a, apple=True):
        tried.append(apple)
        c = real(*a, apple=apple)
        return [x.replace("prores_videotoolbox", "no_such_encoder") for x in c]
    monkeypatch.setattr(S, "command", command)
    n, why = S.convert(r, "23.976")
    assert not why and 24 <= n <= 26 and os.path.exists(r["out"]), (n, why)            # the made-up sound runs a little long
    assert tried == ([True, False] if S.sys.platform == "darwin" else [True])
