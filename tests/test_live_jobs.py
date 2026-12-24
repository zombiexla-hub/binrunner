"""Jobs that change bins while Avid is open, against a fake Avid (fake_avid.py): unsaved work, half-done moves, a project
switched under the job, what the receipt offers to undo. No Avid, no real bins."""
import json, os, types

import pytest

from avidmcp import (aafexports, avb_container, bible, confirm, guard, livebins, multigroup, notesin, projtidy, pull,
                     versioncut, writer)
from fake_avid import avid, item, items, names, write  # noqa: F401  (avid is a fixture)

D1, D2, D3 = "2026-01-01T10:00:00", "2026-01-02T10:00:00", "2026-01-03T10:00:00"


@pytest.fixture
def cuts(avid, monkeypatch):
    monkeypatch.setattr(bible, "load", lambda n: {"bins": {"current_cut_bin": "CURRENT CUT", "old_cuts_bin": "OLD CUTS"}})
    write(avid.cur, [item("v1", modified=D1), item("v2", modified=D2), item("v3", modified=D3)])
    write(avid.old, [item("v0", modified=D1)])
    return avid


def ids(path, *want):
    return [i["mob_id"] for i in items(path) if i["name"] in want]


# ---- the session --------------------------------------------------------------------------------------------------
def test_unsaved_work_is_saved_and_the_old_plan_is_refused(cuts):
    cuts.do_OpenBin({"bin_path": cuts.cur})
    cuts.edit(cuts.cur, lambda its: its.append(item("v4 just now", modified="2026-01-04T10:00:00")))
    out = versioncut.version_cut("Show_BR", apply_=True)
    assert not out["ok"] and "unsaved work" in out["refused"]
    assert names(cuts.cur) == ["v1", "v2", "v3", "v4 just now"] and names(cuts.old) == ["v0"]
    assert list(cuts.mem) == [cuts.cur] and "MoveBinItems" not in cuts.calls          # still open for the editor
    out = versioncut.version_cut("Show_BR", apply_=True)
    assert out["ok"] and names(cuts.cur) == ["v4 just now"]


def test_a_save_that_does_not_change_the_plan_does_not_stop_the_job(cuts):
    cuts.do_OpenBin({"bin_path": cuts.cur})
    cuts.edit(cuts.cur, lambda its: its[0].update(color="blue"))
    out = versioncut.version_cut("Show_BR", apply_=True)
    assert out["ok"] and any("saved it first" in n for n in out["notes"]) and names(cuts.cur) == ["v3"]
    assert next(i for i in items(cuts.old) if i["name"] == "v1")["color"] == "blue"


@pytest.mark.parametrize("stderr", [None, "76:91: execution error: System Events got an error: osascript is not allowed "
                                    "assistive access. (-1728)"])
def test_no_permission_to_press_return_is_said_before_anything_is_made(avid, monkeypatch, stderr):
    import subprocess
    from avidmcp import groups

    def waits(*a, **k):
        if stderr:
            return types.SimpleNamespace(returncode=1, stdout="", stderr=stderr)
        raise subprocess.TimeoutExpired("osascript", 15)          # the pop-up is up and nobody answered it
    monkeypatch.setattr(groups.subprocess, "run", waits)
    monkeypatch.setattr(groups, "MCAPI", lambda *a, **k: avid)
    with pytest.raises(groups.GroupRefused, match="Privacy & Security"):
        groups.apply({"project": "Show_BR", "project_path": avid.root, "source_bin": avid.cur, "dest_bin": "BR GROUPS",
                      "jobs": [{}], "skipped": []})
    assert not os.path.exists(avid.root + "/BR GROUPS.avb")


def test_what_was_open_stays_open_and_the_backup_is_the_saved_bin(cuts):
    cuts.do_OpenBin({"bin_path": cuts.old})
    out = versioncut.version_cut("Show_BR", apply_=True)
    assert out["ok"] and list(cuts.mem) == [cuts.old]
    assert names(os.path.join(out["backup"], "CUTS", "CURRENT CUT.avb")) == ["v1", "v2", "v3"]
    job = json.load(open(os.path.join(out["backup"], "job.json")))
    assert [s["step"] for s in job["steps"]] == ["MoveBinItems", "verified", "end"]


def test_two_jobs_in_one_second_and_two_bins_with_one_name_keep_their_own_backups(avid):
    a, b = write(avid.root + "/A/MUSIC.avb", [item("a")]), write(avid.root + "/B/MUSIC.avb", [item("b")])
    d1, d2 = livebins.backup_dir("t"), livebins.backup_dir("t")
    assert d1 != d2
    livebins.back_up(d1, avid.root, [a, b])
    assert names(d1 + "/A/MUSIC.avb") == ["a"] and names(d1 + "/B/MUSIC.avb") == ["b"]


def test_project_switched_under_the_job_stops_it(cuts):
    def switch(av, body):
        if av.calls.count("OpenBin") == 2:
            av.project = av.root[:-3]                       # the real project
    cuts.fail["OpenBin"] = switch
    out = versioncut.version_cut("Show_BR", apply_=True)
    assert not out["ok"] and "MoveBinItems" not in cuts.calls and out["moved"] == [] and "undo" not in out


def test_find_bin_ignores_the_trash_and_refuses_twins(avid):
    write(avid.root + "/Trash/BR X.avb", [])
    assert livebins.find_bin(avid.root, "BR X") is None
    p = write(avid.root + "/CUTS/BR X.avb", [])
    assert livebins.find_bin(avid.root, "BR X") == p
    write(avid.root + "/BR X.avb", [])
    with pytest.raises(livebins.LiveBinError, match="two bins"):
        livebins.find_bin(avid.root, "BR X")


def test_untested_media_composer_gets_no_writes_unless_allowed(cuts, monkeypatch):
    monkeypatch.setattr("avidmcp.compat.app_version", lambda app=None: "27.3.0.1")
    out = versioncut.version_cut("Show_BR", apply_=True)
    assert not out["ok"] and "not been tested" in out["refused"]
    monkeypatch.setenv("BINRUNNER_ALLOW_UNTESTED_VERSION", "true")
    assert versioncut.version_cut("Show_BR", apply_=True)["ok"]


# ---- version_cut --------------------------------------------------------------------------------------------------
def test_dates_from_one_save_do_not_name_the_live_cut(cuts):
    write(cuts.cur, [item("final", modified="2026-01-03T10:00:00"), item("old", modified="2026-01-03T10:00:01")])
    out = versioncut.version_cut("Show_BR", apply_=True)
    assert not out["ok"] and "live one" in out["refused"] and names(cuts.cur) == ["final", "old"]
    assert versioncut.version_cut("Show_BR", keep="final", apply_=True)["ok"] and names(cuts.cur) == ["final"]
    write(cuts.cur, [item("x", modified=D1), item("x", modified=D2)])
    assert "mob id" in versioncut.version_cut("Show_BR", keep="x", apply_=True)["refused"]


def test_an_old_cut_dragged_back_in_is_not_taken_for_the_live_one(cuts):
    """Seen in Avid 2026-12-24: moving a sequence re-dates it."""
    write(cuts.cur, [item("live", modified=D1, created=D2), item("old, dragged in", modified=D3, created=D1)])
    out = versioncut.version_cut("Show_BR", apply_=True)
    assert not out["ok"] and "made later" in out["refused"] and "MoveBinItems" not in cuts.calls
    assert versioncut.version_cut("Show_BR", keep="live", apply_=True)["ok"] and names(cuts.cur) == ["live"]


def test_a_cut_already_in_old_cuts_is_not_moved_again(cuts):
    v1 = items(cuts.cur)[0]
    write(cuts.old, [v1])
    out = versioncut.version_cut("Show_BR", apply_=True)
    assert not out["ok"] and "already in OLD CUTS" in out["refused"] and "MoveBinItems" not in cuts.calls


def test_undo_lists_only_what_moved(cuts):
    def half(av, body):
        body["mob_id"] = body["mob_id"][:1]
    cuts.fail["MoveBinItems"] = half
    out = versioncut.version_cut("Show_BR", apply_=True)
    assert not out["ok"] and len(out["moved"]) == 1 and len(out["undo"]["mob_id"]) == 1


@pytest.mark.parametrize("how", ["raise", "Failed"])
def test_a_refused_move_is_reported_and_nothing_is_offered_to_undo(cuts, how):
    cuts.fail["MoveBinItems"] = how
    out = versioncut.version_cut("Show_BR", apply_=True)
    assert not out["ok"] and out["moved"] == [] and "undo" not in out and out["backup"]
    assert names(cuts.cur) == ["v1", "v2", "v3"]


def test_an_item_avid_adds_is_noticed(cuts):
    cuts.fail["MoveBinItems"] = lambda av, b: av.mem[cuts.old].append(item("v1.AutoCopy.01"))
    out = versioncut.version_cut("Show_BR", apply_=True)
    assert not out["ok"] and any("unexpected" in p for p in out["problems"])


# ---- project_tidy / labels ----------------------------------------------------------------------------------------
@pytest.fixture
def walked(monkeypatch):
    seen = []
    monkeypatch.setattr("avidmcp.cutwalk.walk", lambda p, m: seen.append(m) or {"sources": {}})
    return seen


def test_tidy_moves_old_cuts_and_support_clips_and_checks_the_live_cut(cuts, walked):
    write(cuts.cur, items(cuts.cur) + [item("clip", "clip")])
    live = ids(cuts.cur, "v3")[0]
    out = projtidy.project_tidy("Show_BR", True)
    assert out["ok"], out
    assert names(cuts.cur) == ["v3"] and names(cuts.old) == ["v0", "v1", "v2"]
    assert names(cuts.root + "/CUTS/CURRENT CUT - SOURCES.avb") == ["clip"] and set(walked) == {live}


def test_tidy_does_not_guess_and_says_what_it_did_not_start(cuts, walked):
    write(cuts.cur, [item("a", modified=D1), item("b", modified=D1), item("c", "clip")])
    out = projtidy.project_tidy("Show_BR", True)
    assert not out["ok"] and "live_cut" in out["error"]
    cuts.fail["MoveBinItems"] = "Failed"
    out = projtidy.project_tidy("Show_BR", True, live_cut="a")
    assert not out["ok"] and out["not_started"] == 1 and "undo" not in out["steps"][0]
    assert names(cuts.cur) == ["a", "b", "c"]


def test_labels_are_checked_and_can_be_undone(cuts):
    versioncut.version_cut("Show_BR", apply_=True)
    out = projtidy.label_sequences("Show_BR", "Show", "260103", initials="AB", apply_=True)
    assert out["ok"] and names(cuts.cur) == ["Show_260103_AB"]
    assert {i["color"] for i in items(cuts.old)} == {projtidy.COLORS["other"]}
    assert out["results"][0]["undo"] == {"name": "v3", "color": ""}


def test_a_label_that_fails_stops_before_the_next_bin(cuts):
    versioncut.version_cut("Show_BR", apply_=True)
    cuts.fail["SetMobInfo"] = "Failed"
    out = projtidy.label_sequences("Show_BR", "Show", "260103", apply_=True)
    assert not out["ok"] and out["changed"] == 0 and len({r["bin"] for r in out["results"]}) == 1


# ---- export copies ------------------------------------------------------------------------------------------------
def test_export_copies_move_and_get_their_label(cuts):
    write(cuts.cur, [item("v3", color="green"), item("v3.Exported.01", color="green"), item("v3.Exported.02", "clip")])
    out = aafexports.tidy_exports("Show_BR", True)
    assert out["ok"], out
    assert names(cuts.cur) == ["v3", "v3.Exported.02"]                            # a clip is not an export copy
    assert names(cuts.root + "/AAF EXPORTS.avb") == ["v3.Exported.01_EXPORT"]
    assert out["receipts"][0]["label_undo"] == [{"name": "v3.Exported.01_EXPORT", "to_name": "v3.Exported.01", "to_color": "green"}]


def test_a_label_that_does_not_stick_is_not_ok(cuts):
    write(cuts.cur, [item("v3.Exported.01")])
    cuts.fail["SetMobInfo"] = "raise"
    out = aafexports.tidy_exports("Show_BR", True)["receipts"][0]
    assert not out["ok"] and out["moved"] == ["v3.Exported.01"] and "label" in out["summary"]


def _export(avid, monkeypatch, burn):
    from avidmcp import output, prepmedia
    write(avid.cur, [item("v3")])
    out_dir = avid.root + "/../out"

    def export(b):
        f = os.path.join(b["destination_path"], b["file_name"] + ".mov")
        open(f, "wb").write(b"x" * (output.HEADER_ONLY + 1))
        avid.mem[avid.cur].append(item("v3.Exported.01")); avid.dirty.add(avid.cur)
        return {"path": f}
    avid.do_ExportFile = export
    avid.do_GetListOfExportSettings = lambda b: {"setting_names": ["BR Preview"]}
    monkeypatch.setattr(output, "wait_for_export", lambda c, d, n, *a, **k: os.path.join(d, n + ".mov"))
    monkeypatch.setattr(output, "ffprobe", lambda f: {"v": 1})
    monkeypatch.setattr(output, "check_file", lambda *a: (True, []))
    monkeypatch.setattr(output, "embedded_tc", lambda f: None)
    monkeypatch.setattr(output, "log_distribution", lambda p, rc: None)
    monkeypatch.setattr(prepmedia, "burn_tc", lambda *a, **k: burn)
    return output.apply({"project": "Show_BR", "project_path": avid.root, "sequence": "v3", "bin": "CUTS/CURRENT CUT.avb",
                         "mob_id": ids(avid.cur, "v3")[0], "problems": [], "export_setting": "BR Preview", "out_dir": out_dir,
                         "file_name": "v3", "length_frames": 25, "fps": 25, "tc_start": "01:00:00:00", "burn_in": True,
                         "review_copy": out_dir + "/v3_TC.mp4", "duration": "1s", "to": []})


def test_export_puts_avids_copy_away_and_a_failed_burn_is_not_ok(avid, monkeypatch, tmp_path):
    out = _export(avid, monkeypatch, {"ok": False, "error": "no font"})
    assert not out["ok"] and out["tc_burned"] is None and any("burn failed" in p for p in out["problems"])
    assert names(avid.cur) == ["v3"] and names(avid.root + "/AAF EXPORTS.avb") == ["v3.Exported.01_EXPORT"]
    copy = tmp_path / "c.mp4"; copy.write_text("x")
    assert _export(avid, monkeypatch, {"ok": True, "output": str(copy)})["ok"]


def test_export_guard_compares_the_folder_not_the_name(avid, tmp_path):
    other = tmp_path / "elsewhere" / "Show_BR"
    other.mkdir(parents=True)
    avid.project = str(other)
    assert guard.check_export(avid)
    with pytest.raises(guard.WriteRefused):
        guard.check_export(avid, avid.root)


# ---- link_media, pull, notes_in -----------------------------------------------------------------------------------
def test_two_files_with_one_name_are_both_linked(avid, tmp_path):
    files = []
    for d in ("a", "b"):
        (tmp_path / d).mkdir(); f = tmp_path / d / "C0001.MP4"; f.write_text("x"); files.append(str(f))
    assert multigroup.link_media("Show_BR", files[:1], "BR MEDIA", True)["ok"]
    out = multigroup.link_media("Show_BR", files, "BR MEDIA", True)
    assert out["ok"] and out["linked"] == 2 and len(items(avid.root + "/BR MEDIA.avb")) == 2


def test_a_link_that_never_reached_the_bin_is_a_failure(avid, tmp_path):
    f = tmp_path / "x.mov"; f.write_text("x")
    avid.do_LinkFile = lambda b: {"mob_id": "1"}
    out = multigroup.link_media("Show_BR", [str(f)], "BR MEDIA", True)
    assert not out["ok"] and out["linked"] == 0 and out["failed"]


def test_pull_makes_and_verifies_subclips(avid):
    write(avid.root + "/INTERVIEWS.avb", [item("ANNA", "clip")])
    m = ids(avid.root + "/INTERVIEWS.avb", "ANNA")[0]
    p = {"project": "Show_BR", "project_path": avid.root, "dest_bin": "BR PULLS", "interviews_bin": "INTERVIEWS", "query": "q",
         "jobs": [{"name": n, "mob_id": m, "head_frame": 0, "end_frame": 9} for n in ("b1", "b2")]}
    out = pull.apply(p)
    assert out["ok"] and out["verified_in_bin"] == 2 and names(avid.root + "/BR PULLS.avb") == ["b1", "b2"]
    assert pull.apply(p)["ok"] and len(items(avid.root + "/BR PULLS.avb")) == 2


def test_notes_go_on_a_copy_and_the_source_bin_is_as_it_was(cuts):
    p = {"project": "Show_BR", "project_path": cuts.root, "source_bin": cuts.cur, "sequence_mob": ids(cuts.cur, "v3")[0],
         "dest_bin": "BR NOTES", "copy_name": "v3_NOTES", "author": "Net", "notes": [1],
         "markers": [{"frame": 5, "comment": "[Net 1] trim", "color": "Red"}]}
    out = notesin.apply(p)
    assert out["ok"], out
    assert names(cuts.cur) == ["v1", "v2", "v3"] and names(cuts.root + "/BR NOTES.avb") == ["v3_NOTES"]
    cuts.fail["SetMobInfo"] = "raise"
    out = notesin.apply({**p, "copy_name": "again"})
    assert not out["ok"] and out["copy_mob"]                     # a copy exists: the receipt says which


# ---- group check, approval, lock, file placing --------------------------------------------------------------------
def test_a_group_with_an_extra_angle_is_not_verified():
    g = {"alternates": [{"master": "a" * 64, "frame_at_t0": 0}, {"master": "b" * 64, "frame_at_t0": 5}, {"master": "c" * 64, "frame_at_t0": 0}]}
    assert multigroup.verify_group(g, ["a" * 64, "b" * 64], [0, 5]) == (False, None)
    g["alternates"][2] = {"master": "b" * 64, "frame_at_t0": 6}                      # one track of b is off
    assert multigroup.verify_group(g, ["a" * 64, "b" * 64], [0, 5]) == (False, [0, 6])


def test_a_yes_covers_only_the_plan_it_was_given_for(cuts, monkeypatch):
    p = versioncut.version_cut("Show_BR")
    monkeypatch.setitem(confirm._yes, ("version_cut", "Show_BR"), confirm.plan_id(p))
    write(cuts.cur, items(cuts.cur) + [item("v9", modified="2026-01-09T10:00:00")])
    out = versioncut.version_cut("Show_BR", apply_=True)
    assert not out["ok"] and "said yes" in out["refused"] and "MoveBinItems" not in cuts.calls
    monkeypatch.setitem(confirm._yes, ("version_cut", "Show_BR"), confirm.plan_id(versioncut.version_cut("Show_BR")))
    assert versioncut.version_cut("Show_BR", apply_=True)["ok"]


def test_plan_id_sees_every_item_and_ignores_timing():
    a = {"move": [{"mob_ids": list("abcdefgh")}], "seconds": 1.0, "mode": "plan only"}
    assert confirm.plan_id(a) == confirm.plan_id({**a, "seconds": 2.0, "mode": "x"})
    assert confirm.plan_id(a) != confirm.plan_id({"move": [{"mob_ids": list("abcdefgX")}]})


def test_looking_at_the_lock_does_not_take_it(tmp_path, monkeypatch):
    import fcntl
    monkeypatch.setattr(writer, "LOCK", str(tmp_path / "l"))
    open(writer.LOCK, "w").close()
    with open(writer.LOCK) as other:
        fcntl.flock(other, fcntl.LOCK_SH)
        assert writer.status() == {"busy": False}
    with writer.job("t", "p"):
        assert writer.status()["busy"]


def test_put_file_never_replaces_unless_told_and_leaves_nothing_behind(tmp_path):
    new, dst = tmp_path / "new", tmp_path / "bins" / "X.avb"
    dst.parent.mkdir(); new.write_text("new"); dst.write_text("old")
    with pytest.raises(FileExistsError):
        avb_container.put_file(str(new), str(dst))
    assert dst.read_text() == "old"
    avb_container.put_file(str(new), str(dst), sidecar_from=str(dst), overwrite=True)
    assert dst.read_text() == "new" and os.listdir(dst.parent) == ["X.avb"]


def test_refuse_target_follows_links_and_locks(tmp_path):
    root, out = tmp_path / "P", tmp_path / "out"
    root.mkdir(); out.mkdir(); (root / "in").symlink_to(out)
    assert "outside" in avb_container.refuse_target(str(root), str(root / "in" / "X.avb"))
    (root / "Y.lck").write_text("")
    assert "locked" in avb_container.refuse_target(str(root), str(root / "Y.avb"))
