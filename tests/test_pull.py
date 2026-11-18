"""pull search logic (no Avid; synthetic transcripts in a temp folder).

Run: .venv/bin/python tests/test_pull.py
"""
import json, os, sys, tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ROOT = tempfile.mkdtemp()
os.environ["BINRUNNER_TRANSCRIPTS"] = ROOT

from avidmcp import pull as P


def test_terms_and_cast():
    assert P._terms('bend "you\'re mine"|portland') == [["bend", "you're mine"], ["portland"]]
    assert P._hit("He said do you know where Bend is", P._terms("bend"))
    assert not P._hit("Sunbend", P._terms("bend"))
    bible = {"cast": [{"name": "Marisol Stone", "code": "MARISOL", "aliases": ["Mari_Interview", "Marisol_Stone"]}]}
    assert P._cast_match("Marisol", "Mari_Interview_2", bible)
    assert not P._cast_match("Marisol", "Lena_Interview", bible)


def test_search_merge(monkeypatch):
    monkeypatch.setattr(P, "OUT_ROOT", ROOT)            # pull may already be imported with another root
    d = os.path.join(ROOT, "SHOW")
    os.makedirs(d, exist_ok=True)
    segs = [{"t_start": 10, "t_end": 14, "text": "I live in Oregon now"},
            {"t_start": 14.5, "t_end": 18, "text": "do you know where Bend is?"},
            {"t_start": 40, "t_end": 44, "text": "unrelated"}]
    with open(os.path.join(d, "Greta_Interview-transcript.timing.jsonl"), "w") as f:
        for s in segs:
            f.write(json.dumps(s) + "\n")
    monkeypatch.setattr(P.proj, "find_project", lambda p: "/x/SHOW")   # no Avid project needed; restored after
    monkeypatch.setattr(P.biblemod, "load", lambda n: {})
    r = P.search("SHOW", "bend")
    assert r["total"] == 1 and r["bites"][0]["t_start"] == 10 and r["bites"][0]["t_end"] == 18   # setup line joins (no full stop)
    r = P.search("SHOW", "oregon|bend")                 # adjacent hits merge into one bite
    assert r["total"] == 1 and r["bites"][0]["t_start"] == 10 and r["bites"][0]["t_end"] == 18
    r = P.search("SHOW", "oregon bend", window=1)       # words split across two segments still match
    assert r["total"] == 1



def test_close_names():
    assert P._close("mari", "marisol") and P._close("delia", "della")
    assert not P._close("lena", "lorna") and not P._close("lor", "lorna")


def test_rank_keeps_best_then_spreads_cast():
    alts = P._terms("money")
    bs = [{"interview": f"I{i % 3}", "t_start": i, "t_end": i + 1, "text": "money money" if i == 7 else "money"}
          for i in range(10)]
    k = P.rank(bs, alts, 4)
    assert (k[0]["interview"], k[0]["t_start"]) == ("I1", 7)          # most hits first
    assert {b["interview"] for b in k[1:]} == {"I0", "I1", "I2"}       # then round-robin, not alphabetical cut
    assert P.rank(bs[:3], alts, 4) == bs[:3]                          # under the cap: untouched



def test_interviewer_lines():
    from avidmcp.pull import is_interviewer, _ACK
    assert is_interviewer("You mentioned you leaned on your pastor.")
    assert is_interviewer("So can you tell me about that?")
    assert is_interviewer("Tell me about your family.")
    assert not is_interviewer("Why do you care what I have on?")          # cast line
    assert not is_interviewer("when you meet her, you initially will think she's quiet")
    assert not is_interviewer("my husband is from Ohio um I'm from Maine")
    assert _ACK.search("are though no that's a good point that's the irony of it")


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))
