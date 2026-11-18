"""group_angles pure cores. Run: .venv/bin/python tests/test_multigroup.py"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from avidmcp import multigroup as M


def test_setups_by_prefix():
    s = M.setups_by_prefix(["MC_01_A", "MC_01_B", "MC_01_C", "MC_02_A", "MC_02_B", "LONE_A", "Interview"])
    assert s == {"MC_01": ["MC_01_A", "MC_01_B", "MC_01_C"], "MC_02": ["MC_02_A", "MC_02_B"]}
    assert M.setups_by_prefix(["Cam_A.mov", "Cam_B.mov"]) == {"Cam": ["Cam_A.mov", "Cam_B.mov"]}


def test_heads():
    # B starts 23 frames after A, C 141 before: the latest starter (B) keeps its head
    assert M.heads_for([0, 23, -141]) == [23, 0, 164]
    assert M.heads_for([0, 0]) == [0, 0]
    assert M.heads_for([0, -40]) == [0, 40]


def test_verify_group():
    g = {"alternates": [{"master": "m1", "frame_at_t0": 23}, {"master": "m2", "frame_at_t0": 0}, {"master": "m3", "frame_at_t0": 164}]}
    assert M.verify_group(g, ["m1", "m2", "m3"], [23, 0, 164]) == (True, [23, 0, 164])
    assert M.verify_group(g, ["m1", "m2", "m3"], [23, 0, 163])[0] is False
    assert M.verify_group(g, ["m1", "m2", "mX"], [23, 0, 164]) == (False, None)


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
