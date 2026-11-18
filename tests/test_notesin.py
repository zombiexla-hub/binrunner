"""notes_in parsing + follow-up logic (no Avid, no bins).

Run: .venv/bin/python tests/test_notesin.py
"""
import os, sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from avidmcp import notesin as N

EMAIL = """Hi Sam,

My three global notes are:

1. More Comedy: a bit more humor throughout please.
2. Pacing: tighten the gaps between beats.

Specific Notes:

1:05 Let's lose SOT of Vera from the TV show.
1:57 Please add bite about her fiance and the pilot show.
After the punch line, let's add Priya from her interview @ 53:33 "funny woman"
01:00:06:22:10 not a timecode we use
6:22 We need a different cue here.

Thanks again!

Best,

Dana
"""


def test_parse():
    n = N.parse(EMAIL)
    scopes = [x["scope"] for x in n]
    assert scopes[:2] == ["global", "global"]
    timed = [x for x in n if x["scope"] == "timed"]
    assert [x["tc"] for x in timed][:2] == ["1:05", "1:57"] and timed[0]["frame"] == 1625 and timed[0]["kind"] == "cut"
    un = [x for x in n if x["scope"] == "untimed"]
    assert un and un[0]["frame"] == 2925 + 25 and "1:57" in un[0]["anchor"]
    assert not any(x["text"] == "Dana" for x in n)          # sign-off is not a note
    assert any(x["tc"] == "6:22" and x["kind"] == "music" for x in n)


def test_tc():
    assert N.tc_to_frames("00:01:05:12") == 1637 and N.tc_to_frames("1:05") == 1625
    assert N.frames_to_tc(1637) == "00:01:05:12"


def _seq(v1):
    return {"tracks": {"V1": v1, "A1": [(0, 9000, "dia", 0)]}}


def test_followup():
    notes = [{"id": "N1", "scope": "timed", "tc": "0:10", "frame": 250, "kind": "cut", "text": "lose x"},
             {"id": "N2", "scope": "timed", "tc": "0:30", "frame": 750, "kind": "swap", "text": "switch b-roll"},
             {"id": "N3", "scope": "timed", "tc": "0:50", "frame": 1250, "kind": "note", "text": "hm"}]
    old = _seq([(200, 100, "X", 0), (700, 50, "P", 0), (750, 50, "Q", 0), (1200, 100, "K", 0)])
    assert all(r["status"] == "OPEN" for r in N.followup(notes, old, old))          # control: same cut
    new = _seq([(700, 50, "Q", 0), (750, 50, "P", 0), (1200, 100, "K", 0)])        # X lost, P/Q swapped
    st = {r["id"]: r["status"] for r in N.followup(notes, old, new)}
    assert st == {"N1": "ADDRESSED?", "N2": "ADDRESSED?", "N3": "OPEN"}, st
    relinked = _seq([(200, 100, "X2", 0), (700, 50, "P2", 0), (750, 50, "Q2", 0), (1200, 100, "K2", 0)])
    relinked["tracks"]["A1"] = [(0, 9000, "dia2", 0)]
    assert all(r["status"] == "CHECK BY HAND" for r in N.followup(notes, old, relinked))   # consolidate guard


if __name__ == "__main__":
    for k, v in list(globals().items()):
        if k.startswith("test_"):
            v(); print("ok", k)
