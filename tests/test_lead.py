"""Phase 3 pure cores: legal flag specs + locating lines in a cut; act timing. Run: .venv/bin/python tests/test_lead.py"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from avidmcp import legal as L, acttiming as T, turnover as S, biblekeep as K

CAST = [{"name": "Ana Rio", "code": "ANA"}, {"name": "Bea Lund", "code": "BEA"}]


def test_flag_spec():
    assert L.flag_spec("Brandt allegation", CAST) == ("Brandt allegation", "brandt", None)
    assert L.flag_spec("Ana's ex", CAST) == ("Ana's ex", "", "Ana")             # too vague -> asks for terms
    assert L.flag_spec("Bea threat line", CAST) == ("Bea threat line", "threat", "Bea")
    assert L.flag_spec({"flag": "X", "terms": '"off the record"', "who": "Bea"}, CAST) == ("X", '"off the record"', "Bea")


def test_locate():
    spans = [("Ana_Interview", 100.0, 104.0, 250), ("Ana_Interview", 100.0, 104.0, 900)]   # same bite used twice
    hits = [("Ana_Interview", 102.0, 103.0, "the line"), ("Ana_Interview", 300.0, 301.0, "cut line"),
            ("Bea_Interview", 102.0, 103.0, "other person")]
    inn, out = L.locate(hits, spans, 25.0)
    assert inn == [{"interview": "Ana_Interview", "t": 102.0, "rec": 300, "times_in_cut": 2, "text": "the line"}]
    assert [o["text"] for o in out] == ["cut line", "other person"]


def test_act_timing():
    assert T.to_frames("1:30", 25) == 2250 and T.to_frames("00:00:01:05", 25) == 30 and T.to_frames(2, 25) == 50
    assert T.to_frames("7:24:04", 25) == 11104      # Avid duration M:SS:FF (the the pilot show final cut)
    uses = [{"rec": 0, "len": 100}, {"rec": 90, "len": 60}, {"rec": 200, "len": 100}, {"rec": 310, "len": 10}]
    g = T.breaks(uses, 320, 25)
    assert g == [(150, 200)]                      # 10-frame gap at 300 is too short
    acts = T.split_acts(320, g)
    assert acts == [(0, 150), (200, 320)]
    rows = T.judge([("ACT 1", 150), ("ACT 2", 120)], {"acts": [{"name": "TEASE", "max": "0:05"}, {"name": "ACT 1", "min": "0:06"}]}, 25.0, 25)
    assert rows[0]["act"] == "TEASE" and rows[0]["verdict"] == "LONG by 00:00:01:00"
    assert rows[1]["act"] == "ACT 1" and rows[1]["verdict"] == "SHORT by 00:00:01:05"   # by order: 120 < 150
    named = T.judge([("ACT 1", 150)], {"acts": [{"name": "TEASE", "max": "0:05"}, {"name": "ACT 1", "min": "0:06"}]}, 25.0, 25, by_name=True)
    assert named[0]["act"] == "ACT 1" and named[0]["verdict"] == "ok"


def test_turnover_lanes():
    assert S.lane_of("INTV/BITES 1") == "dialogue" and S.lane_of("SFX 2\n") == "sfx" and S.lane_of("MUSIC 4") == "music"
    assert S.lane_of("REVERB") == "aux" and S.lane_of("MUSIC OPTIONS") == "aux" and S.lane_of("") == ""
    assert S._expand({"A1-A2": {"use": "dialogue"}, "A3": {"use": "music"}}) == {"A1": {"use": "dialogue"}, "A2": {"use": "dialogue"}, "A3": {"use": "music"}}
    assert S._expand({"A1-A18": "prose"}) == {} and S._expand("prose") == {}
    tinfo = {"A1": {"name": "DIALOGUE 1", "format": "stereo", "mute": False, "solo": False},
             "A2": {"name": "MUSIC 1", "format": "stereo", "mute": True, "solo": False},
             "A3": {"name": "", "format": "stereo", "mute": False, "solo": False},
             "A4": {"name": "SFX 1", "format": "stereo", "mute": False, "solo": False}}
    uses = [{"track": "A1", "rec": 50, "len": 10, "mob": "m"}, {"track": "A1", "rec": 5, "len": 5, "mob": "d"},
            {"track": "A2", "rec": 0, "len": 10, "mob": "m"}, {"track": "A3", "rec": 0, "len": 10, "mob": "m"},
            {"track": "A4", "rec": 75, "len": 5, "mob": "t"}]
    rows, fs = S.check_tracks(tinfo, uses, {"m": "music", "d": "dialogue", "t": "tone"}, {"A1": {"format": "mono"}}, 25)
    rules = [(f["rule"], f["track"]) for f in fs]
    assert ("wrong_lane", "A1") in rules and ("track_muted", "A2") in rules and ("track_unnamed", "A3") in rules
    assert ("format", "A1") in rules and ("tone", "A4") in rules and ("wrong_lane", "A4") not in rules
    assert next(f for f in fs if f["rule"] == "wrong_lane")["at"] == "00:00:02:00"


def test_bible_keep_cores():
    t = lambda n: {"name": n, "format": "stereo", "mute": False, "solo": False}
    tinfo = {"A1": t("INTV 1"), "A2": t("DIALOGUE 2"), "A3": t("SFX 1"), "A4": t(""), "A5": t("MUSIC 1"), "A6": t("MUSIC 2")}
    assert K.track_map(tinfo) == {"A1-A2": {"use": "dialogue", "format": "stereo", "names": ["INTV 1", "DIALOGUE 2"]},
                                  "A3": {"use": "sfx", "format": "stereo", "names": ["SFX 1"]},
                                  "A5-A6": {"use": "music", "format": "stereo", "names": ["MUSIC 1", "MUSIC 2"]}}
    cast = [{"name": "Ana Rio", "code": "ANA", "aliases": ["Ana_Rio"]}]
    assert K.unmatched_people(["Ana_Interview", "Anya_Interview", "Bo_Interview"], cast) == ["Anya_Interview", "Bo_Interview"]
    assert K.AVID_SUFFIX.sub("", "SHOW_261002.3_UPREZ.Consolidated.01") == "SHOW_261002.3_UPREZ"
    assert K.MACHINE.match("audio1233383924") and not K.MACHINE.match("Ana_Interview")


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
