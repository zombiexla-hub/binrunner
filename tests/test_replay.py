"""Promotion-harness logic that needs no Avid, no Attic and no project.

Run: .venv/bin/python tests/test_replay.py
"""
import json, os, sys, tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from avidmcp import paths, replay

H = 3600


def test_sessions_split_on_gap():
    inv = {"A": [(1, 0, "a1"), (2, 10 * 60, "a2")], "B": [(1, 5 * H, "b1")]}
    s = replay.sessions(inv, gap_min=90)
    assert [x["end"] for x in s] == [600, 5 * H]
    assert s[0]["checkpoint"] == 660


def test_state_unknown_and_renamed():
    # C: final bin whose early history was pruned (v40 first) -> UNKNOWN before its first surviving save
    # OLD: not in the final project, last saved in session 1 -> gone by session 2
    inv = {"C": [(40, 2 * H, "c40")], "OLD": [(1, 0, "o1")], "NEW": [(1, 2 * H, "n1")]}
    tree = {"C": "CUTS/C", "NEW": "NEW"}
    s = replay.sessions(inv, 90)
    take1, unk1 = replay.state_at(inv, tree, s[0])
    assert set(take1) == {"OLD"} and unk1 == ["C"]
    take2, unk2 = replay.state_at(inv, tree, s[1])
    assert set(take2) == {"C", "NEW"} and unk2 == []


def test_absent_override():
    d = tempfile.mkdtemp()
    new_dir, old_dir = os.path.join(d, "new"), os.path.join(d, "old")
    os.makedirs(new_dir); os.makedirs(old_dir)
    for p in (os.path.join(new_dir, "x.mov"), os.path.join(old_dir, "x.mov"), os.path.join(old_dir, "y.mov")):
        open(p, "w").close()
    f = os.path.join(d, "absent.json")
    json.dump([{"prefix": old_dir + "/", "if_basename_in": new_dir}], open(f, "w"))
    os.environ["BINRUNNER_ABSENT"] = f
    try:
        assert paths.exists(os.path.join(old_dir, "x.mov")) is False      # moved -> missing that day
        assert paths.exists(os.path.join(old_dir, "y.mov")) is True       # never moved
        assert paths.exists(os.path.join(new_dir, "x.mov")) is True
    finally:
        del os.environ["BINRUNNER_ABSENT"]
    assert paths.exists(os.path.join(old_dir, "x.mov")) is True


def test_now_override():
    os.environ["BINRUNNER_NOW"] = "1000"
    try:
        assert paths.now() == 1000.0
    finally:
        del os.environ["BINRUNNER_NOW"]


def test_matches_rule_and_section():
    rep = {"problems": ["missing_source_mob · CUT: source mob ...", "offline clips went UP by 1"],
           "watch": ["ghost_clip · B-ROLL: AAF ghost"], "fyi": []}
    assert replay.matches(rep, {"section": "problems", "rule": "missing_source_mob"})
    assert not replay.matches(rep, {"section": "watch", "rule": "missing_source_mob"})
    assert replay.matches(rep, {"section": ["watch", "problems"], "contains": "went up"})


def test_volume_of_and_assume_present():
    assert paths.volume_of("/Volumes/MEDIA_1/MEDIA/x.mov") == "MEDIA_1"
    assert paths.volume_of("/Users/me/x.mov") is None
    os.environ["BINRUNNER_ASSUME_PRESENT"] = "/Volumes/NOPE_DRIVE/"
    try:
        assert paths.exists("/Volumes/NOPE_DRIVE/a.mov") is True
        assert paths.exists("/Volumes/OTHER/a.mov") is False
    finally:
        del os.environ["BINRUNNER_ASSUME_PRESENT"]
    assert paths.exists("/Volumes/NOPE_DRIVE/a.mov") is False


def test_network_prefix():
    assert paths.on_network("/Volumes/NAS/x/y.mov")
    assert not paths.on_network("/Volumes/NASX/y.mov")


if __name__ == "__main__":
    for k, v in list(globals().items()):
        if k.startswith("test_"):
            v()
            print("ok", k)
