"""Every tool that changes a project sits behind the write confirm gate (gates.py). No Avid, no project: each
tool's module is faked; the MCP round trip (in-process client, 2026-07-28) is real."""
import asyncio, inspect, json, os, sys
from types import SimpleNamespace
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from mcp import Client
from mcp.types import ElicitResult

from avidmcp import (config, confirm, gates, graphics, groups, guard, mcapi, multigroup, musicbed, musiccut, musicedit, musicselects, notesin, online, output, papercutin,
                     projtidy, pull, roughcut, roughmix, server, versioncut)

REAL_STAMP = gates.bins_stamp                              # the fixture below swaps it for a constant
UNGATED = {"prep_media", "output", "turnover_package", "batch_export"}     # new media files / exports: never a bin write of ours


class Rec:
    def __init__(self):
        self.writes, self.plans = 0, 0

    def plan(self, d):
        self.plans += 1
        return d

    def write(self, d=None):
        self.writes += 1
        return d or {"project": "Show_BR", "ok": True}


class Editor:
    def __init__(self, action="accept"):
        self.action, self.asked = action, []

    async def __call__(self, context, params):
        self.asked.append(params.message)
        return ElicitResult(action=self.action, content={"apply": True} if self.action == "accept" else None)


# ---- one fake per tool: (install, write args, plan-only args, words the editor must see) --------------------------
def f_version_cut(mp, r):
    plan = {"project": "Show_BR", "keep": ["CUT_v2"], "move": [{"name": "CUT_v1", "mob_id": "m", "refs": 3}]}
    mp.setattr(versioncut, "version_cut", lambda p, keep=None, a=False: r.write() if a else r.plan(plan))


def f_group_pair(mp, r):
    plan = {"project": "Show_BR", "dest_bin": "BR GROUPS", "skipped": [],
            "jobs": [{"original": "Song A", "instrumental": "Song A inst"}]}
    mp.setattr(groups, "group_pair", lambda p, b="MUSIC", only=None, dest=None, a=False: r.write() if a else r.plan(dict(plan)))


def f_group_angles(mp, r):
    plan = {"project": "Show_BR", "dest_bin": "BR GROUPS", "skipped": [], "jobs": [{"setup": "SETUP_A", "angles": ["a", "b"]}]}
    mp.setattr(multigroup, "group_angles", lambda p, b, setups=None, dest=None, a=False: r.write() if a else r.plan(dict(plan)))


def f_link_media(mp, r):
    plan = {"project": "Show_BR", "bin": "BR MEDIA 260101", "files": 2, "refused": [], "mode": "plan only"}
    mp.setattr(multigroup, "link_media", lambda p, files, b=None, a=False: r.write() if a else r.plan(plan))


def f_notes_in(mp, r):
    plan = {"project": "Show_BR", "sequence": "CUT_v2", "copy_name": "CUT_v2_NOTES_Notes_260101",
            "dest_bin": "BR NOTES 260101", "markers": [{}, {}, {}], "notes": []}
    mp.setattr(notesin, "plan", lambda p, nf, seq, author="Notes": r.plan(plan))
    mp.setattr(notesin, "notes_in", lambda p, nf, seq, author="Notes", a=False, cmp=None: r.write() if a else {"mode": "plan"})


def f_pull(mp, r):
    plan = {"project": "Show_BR", "query": "test", "jobs": [{}, {}], "dest_bin": "BR PULLS 260101"}
    mp.setattr(pull, "plan", lambda p, q, who=None, c=1.0, m=40: r.plan(plan))
    mp.setattr(pull, "pull", lambda p, q, who=None, c=1.0, m=40, a=False: r.write() if a else {"mode": "plan"})


def f_project_tidy(mp, r):
    plan = {"project": "Show_BR", "live_cut": "CUT_v2", "notes": [],
            "items": [{"from": "CURRENT CUT", "to": "OLD CUTS", "mob_ids": ["a", "b"], "names": []}],
            "files": [{"bin": "LOOSE", "to_folder": "ARCHIVAL"}]}
    mp.setattr(projtidy, "project_tidy", lambda p, a=False, stage="items", **k: r.write() if a else r.plan(plan))


def f_label_sequences(mp, r):
    mp.setattr("avidmcp.project.find_project", lambda p: "/x/" + p)
    steps = [{"bin": "CURRENT CUT", "path": "/x", "mob_id": "m", "name": "old cut", "new_name": "Show_260101_LG",
              "color": "green", "role": "current"}]
    mp.setattr(projtidy, "label_plan", lambda *a, **k: r.plan(steps))
    mp.setattr(mcapi, "MCAPI", lambda **k: object())

    def reached(c, project):                # the body got as far as its own write guard: count it, write nothing
        r.write()
        raise guard.WriteRefused("test: no Avid")
    mp.setattr(guard, "check_write", reached)


def f_online(mp, r):
    plan = {"online": "CUT_v2_ONLINE_260101", "bin": "BR ONLINE 260101.avb", "ok": True, "gates": {},
            "lane_moves": {"moved": [{}, {}], "refused": []}, "track_shape": {"added": [], "dropped": []},
            "discards": {"muted_clips": [1], "muted_tracks": [], "hidden_video": [], "locators": 4, "kept_as_is": []}}

    def fake(p, sequence=None, stage="plan", apply=False, day=None, online=None, reference=None):
        if stage == "duplicate" or (stage == "edit" and apply):
            return r.write({"ok": True, "stage": stage})
        if stage in ("edit", "plan"):
            return r.plan({**plan, "stage": stage})
        return {"ok": True, "stage": stage}
    mp.setattr(online, "online_cleanup", fake)
    mp.setattr(output, "find_sequence", lambda p, s=None: ("/x.avb", SimpleNamespace(name="CUT_v2"), 1))


def _cut(r):
    def fake(stage, apply):
        if apply and stage in ("build", "markers"):
            return r.write({"ok": True, "stage": stage, "applied": True})
        if stage == "build":
            return r.plan({"ok": True, "stage": "build", "applied": False, "bin": "_BINRUNNER/BR PAPERCUT 260101.avb",
                           "sequence": "PAPERCUT_260101_BR", "bites": 102, "frames": 72304})
        if stage == "markers":
            return r.plan({"ok": True, "stage": "markers", "applied": False, "bin": "_BINRUNNER/BR PAPERCUT 260101.avb",
                           "sequence": "PAPERCUT_260101_BR", "markers": 120})
        return {"ok": True, "stage": "plan"}
    return fake


def f_paper_cut_in(mp, r):
    fake = _cut(r)
    mp.setattr(papercutin, "paper_cut_in", lambda p, pf=None, stage="plan", apply=False, *a, **k: fake(stage, apply))


def f_stringout(mp, r):
    fake = _cut(r)
    mp.setattr(papercutin, "stringout", lambda p, q, who=None, stage="plan", apply=False, *a, **k: fake(stage, apply))


def f_music_cut(mp, r):
    f_music_edit(mp, r, musiccut, "music_cut", {"song": "Theme.wav", "clip": "SELECTS", "shots": 12, "length": 65.0,
                                                "bin": "_BINRUNNER/BR CUTDOWN 260101.avb", "sequence": "SELECTS_65s_260101_BR"})


def f_music_edit(mp, r, module=musicedit, tool="music_edit", extra=None):
    def fake(p, *a, stage="plan", apply=False, **k):
        stage, apply = (a[3], a[4]) if len(a) > 4 else (stage, apply)
        if stage != "build":
            return {"ok": True, "stage": "plan"}
        return r.write({"ok": True, "stage": stage, "applied": True}) if apply else r.plan(
            {"ok": True, "stage": stage, "applied": False, "bin": "_BINRUNNER/BR MUSIC 260101.avb", "clip": "Theme.wav",
             "sequence": "THEME_30s_260101_BR", "length": 30.2, "edits": 1, "quality": "clean", **(extra or {})})
    mp.setattr(module, tool, fake)


def f_rough_cut(mp, r):
    f_music_edit(mp, r, roughcut, "rough_cut", {"clip": "DAY 1", "source_length": 65.9, "length": 61.0, "pieces": 3})


def f_rough_mix(mp, r):
    def fake(p, levels=None, sequence=None, bin=None, stage="plan", apply=False, run=None, label=None):
        if stage != "build":
            return {"ok": True, "stage": "plan"}
        return r.write({"ok": True, "stage": stage, "applied": True}) if apply else r.plan(
            {"ok": True, "stage": stage, "applied": False, "bin": "_BINRUNNER/BR MIX 260101.avb", "sequences": 1, "names": ["CUT"], "clips": 24})
    mp.setattr(roughmix, "rough_mix", fake)


def f_music_bed(mp, r):
    def fake(p, *a, stage="plan", apply=False, **k):
        stage, apply = (a[6], a[7]) if len(a) > 7 else (stage, apply)
        if stage != "build":
            return {"ok": True, "stage": "plan"}
        return r.write({"ok": True, "stage": stage, "applied": True}) if apply else r.plan(
            {"ok": True, "stage": stage, "applied": False, "bin": "_BINRUNNER/BR MUSIC BED 260101.avb", "cuts": 1, "names": ["CUT"], "level_db": -15.0})
    mp.setattr(musicbed, "music_bed", fake)


def f_music_selects(mp, r):
    def fake(p, *a, stage="plan", apply=False, **k):
        stage, apply = (a[11], a[12]) if len(a) > 12 else (stage, apply)
        if stage != "build":
            return {"ok": True, "stage": "plan"}
        return r.write({"ok": True, "stage": stage, "applied": True}) if apply else r.plan(
            {"ok": True, "stage": stage, "applied": False, "bin": "_BINRUNNER/BR MUSIC SELECTS 260101.avb", "sequence": "MUSIC-SELECTS_260101_BR",
             "kind": "selects", "songs": 5, "length": "0:01:44"})
    mp.setattr(musicselects, "music_selects", fake)


def f_graphics(mp, r):
    def fake(p, stage="plan", apply=False, *a, **k):
        if stage != "build":
            return {"ok": True, "stage": "plan"}
        return r.write({"ok": True, "stage": stage, "applied": True}) if apply else r.plan(
            {"ok": True, "stage": stage, "applied": False, "bin": "_BINRUNNER/BR GFX 260101.avb", "cuts": 1, "names": ["CUT"], "graphic": "LOGO"})
    mp.setattr(graphics, "graphics", fake)


def f_project_setup(mp, r):
    from avidmcp import setup_project

    def fake(p, stage="plan", apply=False, *a, **k):
        if stage != "build":
            return {"ok": True, "stage": stage}
        return r.write({"ok": True, "stage": stage, "applied": True}) if apply else r.plan(
            {"ok": True, "stage": stage, "applied": False, "project": "Show_BR", "new_bins": ["A", "B"], "shots": 3, "days": 1, "prefix": "FF"})
    mp.setattr(setup_project, "project_setup", fake)


P = {"project": "Show"}
CASES = {   # id: (tool, fake, write args, plan-only args, words)
    "version_cut": ("version_cut", f_version_cut, {**P, "apply": True}, P, "move 1 superseded sequence"),
    "group_pair": ("group_pair", f_group_pair, {**P, "apply": True}, P, "build 1 music group"),
    "group_angles": ("group_angles", f_group_angles, {**P, "bin": "B-ROLL", "apply": True}, {**P, "bin": "B-ROLL"},
                     "build 1 angle group"),
    "link_media": ("link_media", f_link_media, {**P, "files": ["/tmp/a.mov", "/tmp/b.mov"], "apply": True},
                   {**P, "files": ["/tmp/a.mov", "/tmp/b.mov"]}, "AMA-link 2 files"),
    "notes_in": ("notes_in", f_notes_in, {**P, "notes_file": "/tmp/n.txt", "sequence": "CUT_v2", "apply": True},
                 {**P, "notes_file": "/tmp/n.txt", "sequence": "CUT_v2"}, "add 3 locators"),
    "pull": ("pull", f_pull, {**P, "query": "test", "apply": True}, {**P, "query": "test"},
             "make 2 subclips for 'test'"),
    "project_tidy items": ("project_tidy", f_project_tidy, {**P, "apply": True}, P, "1 move between bins: 2 items from CURRENT CUT to OLD CUTS"),
    "project_tidy files": ("project_tidy", f_project_tidy, {**P, "apply": True, "stage": "files"}, {**P, "stage": "files"},
                           "move 1 bin file into folders"),
    "label_sequences": ("label_sequences", f_label_sequences, {**P, "show": "Show", "last_change": "260101", "apply": True},
                        {**P, "show": "Show", "last_change": "260101"}, "colour 1 sequence in 1 bin, renaming 1 (old cut to Show_260101_LG)"),
    "online edit": ("online_cleanup", f_online, {**P, "stage": "edit", "apply": True}, {**P, "stage": "edit"},
                    "2 lane moves; discard 1 muted clip, 0 muted tracks, 0 hidden video, 4 locators"),
    "online duplicate": ("online_cleanup", f_online, {**P, "stage": "duplicate"}, {**P, "stage": "plan"},
                         "duplicate 'CUT_v2' as 'CUT_v2_ONLINE_"),
    "paper_cut_in build": ("paper_cut_in", f_paper_cut_in, {**P, "stage": "build", "apply": True}, {**P, "stage": "build"},
                           "102 bites, 72304 frames"),
    "paper_cut_in markers": ("paper_cut_in", f_paper_cut_in, {**P, "stage": "markers", "apply": True},
                             {**P, "stage": "markers"}, "add 120 cut-in markers"),
    "stringout build": ("stringout", f_stringout, {**P, "query": "test", "stage": "build", "apply": True},
                        {**P, "query": "test", "stage": "build"}, "102 bites"),
    "stringout markers": ("stringout", f_stringout, {**P, "query": "test", "stage": "markers", "apply": True},
                          {**P, "query": "test", "stage": "markers"}, "add 120 cut-in markers"),
    "music_edit build": ("music_edit", f_music_edit, {**P, "stage": "build", "apply": True}, {**P, "stage": "build"},
                         "Theme.wav cut to 30.2 s, 1 edit (clean)"),
    "project_setup build": ("project_setup", f_project_setup, {**P, "stage": "build", "apply": True}, {**P, "stage": "build"},
                            "link 3 clips and assemble 1 day string-out"),
    "graphics build": ("graphics", f_graphics, {**P, "stage": "build", "apply": True}, {**P, "stage": "build"},
                       "copies of 1 cut (CUT) with LOGO over the picture"),
    "music_bed build": ("music_bed", f_music_bed, {**P, "stage": "build", "apply": True}, {**P, "stage": "build"},
                        "copies of 1 cut (CUT) with music at -15.0 dB"),
    "music_selects build": ("music_selects", f_music_selects, {**P, "stage": "build", "apply": True}, {**P, "stage": "build"},
                            "a selects sequence of 5 songs, 0:01:44"),
    "music_cut build": ("music_cut", f_music_cut, {**P, "stage": "build", "apply": True}, {**P, "stage": "build"},
                        "SELECTS cut to Theme.wav, 12 shots, 65.0 s"),
    "rough_cut build": ("rough_cut", f_rough_cut, {**P, "stage": "build", "apply": True}, {**P, "stage": "build"},
                        "DAY 1 cleaned from 65.9 s to 61.0 s, 3 pieces"),
    "rough_mix build": ("rough_mix", f_rough_mix, {**P, "stage": "build", "apply": True}, {**P, "stage": "build"},
                        "mixed copies of 1 sequence (CUT): clip gain on 24 clips"),
}


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    confirm._seen.clear()
    monkeypatch.setattr(config, "_cache", None)
    monkeypatch.delenv("BINRUNNER_CONFIRM_WRITES", raising=False)
    monkeypatch.setattr(gates, "bins_stamp", lambda project: "stamp-1")


def call(tool, args, editor=None):
    async def go():
        async with Client(server.mcp, elicitation_callback=editor) as c:
            r = await c.call_tool(tool, args)
            if r.is_error:
                return None, r
            return r.structured_content or json.loads(r.content[0].text), r
    return asyncio.run(go())


@pytest.mark.parametrize("case", CASES)
def test_accept_asks_once_then_writes(monkeypatch, case):
    tool, fake, wargs, _, words = CASES[case]
    r, ed = Rec(), Editor("accept")
    fake(monkeypatch, r)
    out, raw = call(tool, wargs, ed)
    assert out is not None, raw.content
    assert len(ed.asked) == 1, ed.asked           # twice = the wording changed between the ask and the retry
    assert words in ed.asked[0] and "Show" in ed.asked[0], ed.asked[0]
    assert r.writes == 1


@pytest.mark.parametrize("case", CASES)
def test_decline_writes_nothing(monkeypatch, case):
    tool, fake, wargs, _, _w = CASES[case]
    r, ed = Rec(), Editor("decline")
    fake(monkeypatch, r)
    out, _raw = call(tool, wargs, ed)
    assert r.writes == 0 and out["declined"] is True and out["ok"] is False


@pytest.mark.parametrize("case", CASES)
def test_plan_only_never_asks(monkeypatch, case):
    tool, fake, _, pargs, _w = CASES[case]
    r, ed = Rec(), Editor("accept")
    fake(monkeypatch, r)
    call(tool, pargs, ed)
    assert ed.asked == [] and r.writes == 0


@pytest.mark.parametrize("case", CASES)
def test_client_that_cannot_ask(monkeypatch, case):
    tool, fake, wargs, _, _w = CASES[case]
    r = Rec()
    fake(monkeypatch, r)
    call(tool, wargs, editor=None)                      # auto: the apply flag decides, as before the gate
    assert r.writes == 1
    monkeypatch.setenv("BINRUNNER_CONFIRM_WRITES", "always")
    confirm._seen.clear()
    out, _raw = call(tool, wargs, editor=None)
    assert r.writes == 1 and out["ok"] is False and "cannot ask" in out["refused"]


@pytest.mark.parametrize("tool,args", [
    ("online_cleanup", {**P, "stage": "verify", "apply": True}),
    ("online_cleanup", {**P, "stage": "plan", "apply": True}),
    ("paper_cut_in", {**P, "stage": "plan", "apply": True, "plan_file": "/tmp/p.json"}),
    ("stringout", {**P, "query": "test", "stage": "plan", "apply": True}),
    ("music_edit", {**P, "clip": "Theme", "length": "0:30", "stage": "plan", "apply": True}),
])
def test_stages_that_do_not_write_never_ask(monkeypatch, tool, args):
    r, ed = Rec(), Editor("accept")
    {"online_cleanup": f_online, "paper_cut_in": f_paper_cut_in, "stringout": f_stringout,
     "music_edit": f_music_edit}[tool](monkeypatch, r)
    call(tool, args, ed)
    assert ed.asked == [] and r.writes == 0


def test_a_failing_plan_fails_the_call_closed(monkeypatch):
    r, ed = Rec(), Editor("accept")

    def boom(p, keep=None, a=False):
        if a:
            return r.write()
        raise RuntimeError("bin unreadable")
    monkeypatch.setattr(versioncut, "version_cut", boom)
    out, raw = call("version_cut", {**P, "apply": True}, ed)
    assert out is None and raw.is_error and r.writes == 0 and ed.asked == []


def test_gate_failed_online_edit_is_not_asked(monkeypatch):
    """A scratch edit that fails its own gates is the tool's to report; there is nothing to confirm."""
    r, ed = Rec(), Editor("accept")
    f_online(monkeypatch, r)
    passing = online.online_cleanup

    def failing(p, **k):
        if k.get("apply"):
            return {"applied": False, "ok": False}
        return {**passing(p, **k), "ok": False}
    monkeypatch.setattr(online, "online_cleanup", failing)
    call("online_cleanup", {**P, "stage": "edit", "apply": True}, ed)
    assert ed.asked == [] and r.writes == 0


# ---- slow plans are worked out once, and only while the bins have not changed ------------------------------------
def test_slow_plan_is_not_measured_again_on_the_retry(monkeypatch):
    r, ed = Rec(), Editor("accept")
    f_group_pair(monkeypatch, r)
    call("group_pair", {**P, "apply": True}, ed)
    assert (r.plans, r.writes, len(ed.asked)) == (1, 1, 1)


def test_a_plan_just_shown_is_the_one_confirmed(monkeypatch):
    r, ed = Rec(), Editor("accept")
    f_group_pair(monkeypatch, r)
    call("group_pair", P, ed)                           # plan only: the editor sees it
    call("group_pair", {**P, "apply": True}, ed)        # apply: the same plan is confirmed, not measured again
    assert (r.plans, r.writes, len(ed.asked)) == (1, 1, 1)


def test_a_bin_change_after_the_plan_means_a_fresh_plan(monkeypatch):
    r, ed = Rec(), Editor("accept")
    f_group_pair(monkeypatch, r)
    call("group_pair", P, ed)
    monkeypatch.setattr(gates, "bins_stamp", lambda project: "stamp-2")
    call("group_pair", {**P, "apply": True}, ed)
    assert (r.plans, r.writes) == (2, 1)


def test_a_write_retires_the_kept_plan(monkeypatch):
    r, ed = Rec(), Editor("accept")
    f_group_pair(monkeypatch, r)
    call("group_pair", {**P, "apply": True}, ed)
    call("group_pair", {**P, "apply": True}, ed)
    assert (r.plans, r.writes, len(ed.asked)) == (2, 2, 2)


def test_bins_stamp_follows_the_bin_files(tmp_path, monkeypatch):
    from avidmcp import project as proj
    (tmp_path / "A.avb").write_bytes(b"1")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "B.avb").write_bytes(b"22")
    (tmp_path / "._A.avb").write_bytes(b"x")
    monkeypatch.setattr(proj, "find_project", lambda p: str(tmp_path))
    s1 = REAL_STAMP("Show")
    (tmp_path / "._A.avb").write_bytes(b"xyz")             # AppleDouble noise is ignored
    assert REAL_STAMP("Show") == s1
    (tmp_path / "sub" / "B.avb").write_bytes(b"333")
    assert REAL_STAMP("Show") != s1


# ---- nothing that writes a project is left outside the gate ------------------------------------------------------
def _tools():
    async def go():
        async with Client(server.mcp) as c:
            return (await c.list_tools()).tools
    return asyncio.run(go())


def test_every_apply_tool_is_gated_or_listed():
    for t in _tools():
        props = t.input_schema.get("properties", {})
        assert "confirmed" not in props, f"{t.name}: the confirm must not be a model argument"
        if "apply" in props and t.name not in UNGATED:
            assert "confirmed" in inspect.signature(getattr(server, t.name)).parameters, f"{t.name} has apply but no gate"


def test_gated_tools_are_the_expected_ones():
    gated = sorted(t.name for t in _tools() if "confirmed" in inspect.signature(getattr(server, t.name)).parameters)
    assert gated == sorted(["graphics", "group_angles", "group_pair", "label_sequences", "link_media", "music_bed", "music_cut", "music_edit", "music_selects", "notes_in", "online_cleanup",
                            "paper_cut_in", "project_setup", "project_tidy", "pull", "rough_cut", "rough_mix", "stringout", "tidy_exports", "version_cut"])
