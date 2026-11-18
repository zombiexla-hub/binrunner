"""version_cut selection + verification logic (no Avid needed).

Run: .venv/bin/python tests/test_versioncut.py
"""
import os, sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from avidmcp.versioncut import choose, verify, CutRefused
from avidmcp.mobid import norm_id

A = {"name": "SHOW_260930", "mob_id": "urn:smpte:umid:aa", "modified": "2026-09-30T10:00:00", "refs": ["m1"], "kind": "sequence"}
B = {"name": "SHOW_261002", "mob_id": "urn:smpte:umid:bb", "modified": "2026-10-02T10:00:00", "refs": ["m2"], "kind": "sequence"}
C = {"name": "SHOW_261001", "mob_id": "urn:smpte:umid:cc", "modified": "2026-10-01T10:00:00", "refs": ["m3"], "kind": "sequence"}


def test_keep_newest_or_named():
    stay, move = choose([A, B, C])
    assert [s["name"] for s in stay] == ["SHOW_261002"] and {s["name"] for s in move} == {"SHOW_260930", "SHOW_261001"}
    stay, move = choose([A, B, C], keep="SHOW_260930")
    assert [s["name"] for s in stay] == ["SHOW_260930"] and len(move) == 2
    try:
        choose([A], keep="nope")
        raise AssertionError("missing keep accepted")
    except CutRefused:
        pass


def _snap(*items):
    return {norm_id(i["mob_id"]): i for i in items}


def test_verify():
    stay, move = choose([A, B])
    plan = {"_move_full": move, "_stay_full": stay}
    assert verify(plan, _snap(B), _snap(A)) == (True, [])
    ok, bad = verify(plan, _snap(B, A), _snap(A))            # still in CURRENT CUT
    assert not ok and "still in CURRENT CUT" in bad[0]
    ok, bad = verify(plan, _snap(B), _snap({**A, "refs": ["x"]}))   # arrived different
    assert not ok and "different media" in bad[0]
    ok, bad = verify(plan, _snap(), _snap(A))                 # live cut vanished
    assert not ok and "live cut" in bad[-1]


if __name__ == "__main__":
    for k, v in list(globals().items()):
        if k.startswith("test_"):
            v(); print("ok", k)
