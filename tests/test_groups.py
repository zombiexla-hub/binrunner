"""groups.py + mobid.py tests (no Avid). Run: .venv/bin/python tests/test_groups.py"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from avidmcp import groups as G
from avidmcp.mobid import norm_id, api_id, same

API = "060a2b340101010001010f0013-000000-d833f7c9ce5fd3f9-60a3229fa673-f3c9"
AVB = "urn:smpte:umid:060a2b34.01010100.01010f00.13000000.d833f7c9.ce5fd3f9.60a3229f.a673f3c9"


def test_mobid():
    assert norm_id(API) == norm_id(AVB) and len(norm_id(API)) == 64
    assert api_id(AVB) == API and api_id(API) == API
    assert same(API, AVB) and not same(API, API[:-1] + "0") and not same("", "")


def test_trims():
    # pair_check sign: offset_s > 0 -> the original has the extra lead-in -> trim the original's head
    t = G.trims_for(3.4003, 25)
    assert (t["offset_frames"], t["orig"], t["inst"]) == (85, 85, 0) and abs(t["residual_ms"]) < 1
    t = G.trims_for(-2.908, 25)
    assert (t["offset_frames"], t["orig"], t["inst"]) == (-73, 0, 73) and abs(t["residual_ms"] - 12.0) < 0.1
    t = G.trims_for(0.0, 25)
    assert (t["orig"], t["inst"]) == (0, 0)
    t = G.trims_for(0.052, 29.97)   # 1.56 fr -> 2 fr, remainder -14.7 ms
    assert t["offset_frames"] == 2 and t["residual_ms"] < 0


def test_group_offset_from_structure():
    g = {"alternates": [{"master": AVB, "frame_at_t0": 85}, {"master": "urn:smpte:umid:" + "ab" * 32, "frame_at_t0": 0}]}
    assert G.group_offset(g, API, "ab" * 32) == 85
    assert G.group_offset(g, API, "cd" * 32) is None   # not this pair


def test_dest_bin_must_be_binrunners():
    """plan() refuses a destination that is not a BR bin before touching anything (stubs stand in for the project)."""
    saved = (G.proj.find_project, G.proj.resolve_bin, G.tools.pair_check, G.tools.read_bin)
    G.proj.find_project = lambda p: "/nonexistent/project"
    G.proj.resolve_bin = lambda *a, **k: "/nonexistent/project/MUSIC.avb"
    G.tools.pair_check = lambda *a, **k: {"results": [], "pairs": 0}
    G.tools.read_bin = lambda *a, **k: {"items": []}
    try:
        try:
            G.plan("x", "MUSIC", dest_bin="MY GROUPS")
            assert False, "should refuse"
        except G.GroupRefused as e:
            assert "BR " in str(e)
        p = G.plan("x", "MUSIC", dest_bin="BR GROUPS TEST")
        assert p["jobs"] == [] and p["dest_bin"] == "BR GROUPS TEST" and not p["dest_exists"]
    finally:
        G.proj.find_project, G.proj.resolve_bin, G.tools.pair_check, G.tools.read_bin = saved


if __name__ == "__main__":
    for k, v in list(globals().items()):
        if k.startswith("test_") and callable(v):
            v(); print("ok", k)
