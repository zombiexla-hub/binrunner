"""speaker labels: the voice split and how pull / speech_search use it (no audio, no model).

Run: .venv/bin/python -m pytest tests/test_speakers.py
"""
import json, os, sys, tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TR = tempfile.mkdtemp()
os.environ["BINRUNNER_TRANSCRIPTS"] = TR

import numpy as np
from avidmcp import pull as P, speakers as K

SEGS = [{"t_start": 0.0, "t_end": 4.0, "text": "What brought you to the lake?"},          # interviewer, no telltale wording
        {"t_start": 4.2, "t_end": 9.0, "text": "I came to the lake for work."},
        {"t_start": 9.1, "t_end": 9.4, "text": "Okay."},                                    # too short to tell
        {"t_start": 9.5, "t_end": 14.0, "text": "You mentioned the lake was cold and I said no."}]   # cast, interviewer-like wording


def test_windows_cover_segments_and_skip_slivers():
    w = K.windows(SEGS)
    assert [x[0] for x in w].count(2) == 0 and {x[0] for x in w} == {0, 1, 3}
    assert all(K.MIN_WIN <= b - a <= K.WIN + 1e-9 for _i, a, b in w) and w[0][1] == 0.0 and max(b for i, a, b in w if i == 0) == 4.0


def test_two_voices_split_and_majority_is_cast():
    rng = np.random.default_rng(1)
    a, b = np.zeros(16), np.zeros(16)
    a[0], b[1] = 1.0, 1.0
    wins = K.windows(SEGS)
    E = np.stack([(a if i == 0 else b) + 0.05 * rng.standard_normal(16) for i, _s, _e in wins])   # segment 0 = the other voice
    lab, cos = K.two_voices(E)
    assert cos < 0.3 and len(set(lab[[k for k, w in enumerate(wins) if w[0] == 0]])) == 1
    assert K.label_segments(SEGS, wins, lab) == ["iv", "cast", None, "cast"]
    same, cos1 = K.two_voices(np.stack([a + 0.01 * rng.standard_normal(16) for _ in range(12)]))
    assert cos1 > 0.9                                              # one voice only: the split is not real


def test_pull_drops_the_interviewer_by_voice(monkeypatch):
    monkeypatch.setattr(P, "OUT_ROOT", TR)
    d = os.path.join(TR, "SHOWK")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "Ann_Interview-transcript.timing.jsonl"), "w") as f:
        for s in SEGS:
            f.write(json.dumps(s) + "\n")
    monkeypatch.setattr(P.proj, "find_project", lambda p: "/x/SHOWK")
    monkeypatch.setattr(P.biblemod, "load", lambda n: {})
    monkeypatch.setattr(P, "speaker_labels", lambda name, iv, n: None)
    r = P.search("SHOWK", "lake")                                   # wording test only: wrong on both ends
    assert [round(b["t_start"], 1) for b in r["bites"]] == [0.0]
    assert "What brought you" in r["bites"][0]["text"] and "You mentioned" not in r["bites"][0]["text"]
    monkeypatch.setattr(P, "speaker_labels", lambda name, iv, n: ["iv", "cast", None, "cast"])
    r = P.search("SHOWK", "lake")
    text = " ".join(b["text"] for b in r["bites"])
    assert "What brought you" not in text and "I came to the lake" in text and "You mentioned the lake was cold" in text
    assert P.is_iv(SEGS, ["iv", "cast", None, "mixed"], 0) and not P.is_iv(SEGS, ["iv", "cast", None, "cast"], 3)
    assert P.is_iv(SEGS, ["iv", "cast", None, "mixed"], 3)          # mixed -> the wording test decides


def test_labels_are_tied_to_the_transcript(monkeypatch, tmp_path):
    from avidmcp import speech as S
    monkeypatch.setattr(S, "ROOT", str(tmp_path / "speech"))
    monkeypatch.setattr(P, "OUT_ROOT", TR)
    tp = K._transcript_path("SHOWK", "Ann_Interview")
    os.makedirs(os.path.dirname(tp), exist_ok=True)
    open(tp, "w").write("\n".join(json.dumps(s) for s in SEGS) + "\n")
    os.makedirs(K._root("SHOWK"), exist_ok=True)
    assert K.to_labels([0.0, 0.15, 0.2, 0.69, 0.7, 1.0, None]) == ["iv", "iv", "mixed", "mixed", "cast", "cast", None]
    rec = {"transcript": K._sig(tp), "shares": [0.0, 1.0, None, 0.9], "stats": {"flags": []}}
    json.dump(rec, open(os.path.join(K._root("SHOWK"), "Ann_Interview.json"), "w"))
    K._cache.clear()
    assert K.labels_for("SHOWK", "Ann_Interview") == ["iv", "cast", None, "cast"]
    open(tp, "a").write(json.dumps({"t_start": 20, "t_end": 22, "text": "new line"}) + "\n")       # transcript redone
    K._cache.clear()
    assert K.labels_for("SHOWK", "Ann_Interview") is None


def test_audio_twin_needs_the_same_length(tmp_path):
    a1, a2 = tmp_path / "A01.AAA.mxf", tmp_path / "A01.BBB.mxf"
    a1.write_bytes(b"x"); a2.write_bytes(b"x")
    u1, u2 = "urn:smpte:umid:" + "1a" * 32, "urn:smpte:umid:" + "2b" * 32
    lk = {K.mediaindex.umid_key(u1): str(a1), K.mediaindex.umid_key(u2): str(a2)}
    gens = [{"media": [{"kind": "managed", "media_mob_id": u1}, {"kind": "managed", "media_mob_id": u2}]}]
    dur = {"/m/full.mov": 600.0, str(a1): 42.0, str(a2): 600.1}
    assert K.audio_twin(gens, lk, "/m/full.mov", dur=lambda p: dur.get(p, 0.0)) == str(a2)     # a consolidated piece (42 s) is not a twin
    assert K.audio_twin(gens[:0], lk, "/m/full.mov", dur=lambda p: dur.get(p, 0.0)) is None


def test_resolve_swaps_a_set_up_call_where_the_interviewer_talks_more(monkeypatch, tmp_path):
    from avidmcp import speech as S
    monkeypatch.setattr(S, "ROOT", str(tmp_path / "speech"))
    root = K._root("SHOWR")
    os.makedirs(root)
    cast, iv, other = [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]
    def rec(c, o, flags, shares=(1.0, 0.0, None, 0.2)):
        return {"shares": list(shares), "stats": {"flags": list(flags), "centroids": {"cast": c, "other": o}}}
    json.dump(rec(cast, iv, []), open(os.path.join(root, "Ann_Interview_2.json"), "w"))
    json.dump(rec(iv, cast, ["the second voice talks 46% of the time: check who is the cast member"]), open(os.path.join(root, "Ann_Interview.json"), "w"))
    json.dump(rec(other, iv, ["the second voice talks 45% of the time: check who is the cast member"]), open(os.path.join(root, "BeaInterview.json"), "w"))
    assert K.cast_key("Ann_Interview_2") == "ann" and K.cast_key("BeaInterview") == "bea"
    got = {r["interview"]: r["decided"] for r in K.resolve("SHOWR")}
    assert got == {"Ann_Interview": "swapped", "BeaInterview": None}            # no other Bea interview: left flagged
    d = json.load(open(os.path.join(root, "Ann_Interview.json")))
    assert d["shares"] == [0.0, 1.0, None, 0.8] and d["stats"]["swapped"] and not any("check who" in f for f in d["stats"]["flags"])
    assert any("check who" in f for f in json.load(open(os.path.join(root, "BeaInterview.json")))["stats"]["flags"])
    assert K.resolve("SHOWR") == [{"interview": "BeaInterview", "decided": None, "why": "no other interview of this cast member to compare with"}]   # a second pass changes nothing
