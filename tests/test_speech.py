"""speech index + search logic (no Avid, no engine; synthetic bins and transcripts in temp folders).

Run: .venv/bin/python -m pytest tests/test_speech.py
"""
import json, os, sys, tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TR = tempfile.mkdtemp()
os.environ["BINRUNNER_TRANSCRIPTS"] = TR

from avidmcp import speech as S


def clip(name, audio=2, length=250, media=(), rate="25.0"):
    return {"name": name, "kind": "clip", "audio_tracks": audio, "length": length, "edit_rate": rate,
            "media": [{"kind": k, "path": p, "media_mob_id": m} for k, p, m in media]}


def test_group_sources_counts_one_source_once():
    src = "/Volumes/M/show/party.mov"
    bins = [("02_VIDEO/B-ROLL", [clip("party", media=[("linked", src, "u1"), ("source_file", src, "u2")]),
                                 clip("still.jpg", audio=0, media=[("source_file", "/Volumes/M/show/still.jpg", "u3")])]),
            ("07_ARCHIVAL/CONSOLIDATED CLIPS", [clip("party.new.01", length=100, media=[("managed", "", "urn:smpte:umid:" + "ab" * 32), ("source_file", src, "u4")])]),
            ("04_AUDIO/05_MUSIC", [clip("song.wav", media=[("linked", "/Volumes/M/show/song.wav", "u5")])]),
            ("_BINRUNNER/BR PULLS 261107", [clip("x", media=[("linked", "/Volumes/M/show/x.mov", "u6")])]),
            ("02_VIDEO/SOCIAL", [clip("managed only", media=[("managed", "", "urn:smpte:umid:" + "cd" * 32)])])]
    g, left = S.group_sources(bins, exclude=S.EXCLUDE_DEFAULT)
    assert set(g) == {src, "mob:" + "cd" * 16}                       # master + consolidated piece = one source
    assert g[src]["names"] == ["party", "party.new.01"] and len(g[src]["bins"]) == 2 and g[src]["seconds"] == 10.0
    assert left == {"own_bins": 1, "excluded_bins": 1, "no_audio": 1, "no_media_ref": 0}
    assert S.stem_for(g[src]).startswith("party-") and len(S.stem_for(g[src])) == len("party-") + 8


def test_pick_media_prefers_a_file_and_the_longest(tmp_path):
    a, b = tmp_path / "short.mov", tmp_path / "long.mov"
    a.write_bytes(b"x"); b.write_bytes(b"x")
    dur = {str(a): 5.0, str(b): 60.0}
    gens = [clip("c", media=[("linked", str(a), "u"), ("source_file", str(b), "u"), ("linked", str(tmp_path / "gone.mov"), "u"),
                             ("source_file", str(tmp_path / "pic.jpg"), "u")])]
    assert S.pick_media(gens, {}, dur) == (str(b), 60.0)
    assert S.pick_media([clip("c", media=[("linked", str(tmp_path / "gone.mov"), "u")])], {}, dur) == (None, 0.0)


def _write(path, segs):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        for s in segs:
            f.write(json.dumps(s) + "\n")


def _fixture(monkeypatch, tmp_path):
    root = str(tmp_path / "speech")
    monkeypatch.setattr(S, "ROOT", root)
    monkeypatch.setattr(S, "_show", lambda p: "SHOW")
    monkeypatch.setattr(S.pullmod, "OUT_ROOT", TR)
    monkeypatch.setattr(S.biblemod, "load", lambda n: {"cast": [{"name": "Ann Lee", "code": "ANN", "aliases": ["Ann_Interview"]}]})
    for f in os.listdir(os.path.join(TR, "SHOW")) if os.path.isdir(os.path.join(TR, "SHOW")) else []:
        os.remove(os.path.join(TR, "SHOW", f))
    line = {"t_start": 100.0, "t_end": 104.0, "text": "I moved to the lake house in March."}
    _write(os.path.join(TR, "SHOW", "Ann_Interview-transcript.timing.jsonl"),
           [{"t_start": 90.0, "t_end": 95.0, "text": "Tell me about the lake house."}, line,
            {"t_start": 300.0, "t_end": 303.0, "text": "Nothing else."}])
    _write(os.path.join(root, "SHOW", "raw-call-11111111-transcript.timing.jsonl"), [dict(line, t_start=101.0, t_end=105.0)])   # same call, raw file
    _write(os.path.join(root, "SHOW", "party-22222222-transcript.timing.jsonl"),
           [{"t_start": 3.0, "t_end": 6.0, "text": "Welcome to the lake"}, {"t_start": 6.5, "t_end": 9.0, "text": "house everybody!"},
            {"t_start": 50.0, "t_end": 52.0, "text": "Cheers."}])
    idx = {"show": "SHOW", "sources": {
        "Ann_Interview": {"kind": "interview", "key": "k0", "names": ["Ann_Interview"], "bins": ["VIDEO/INTERVIEWS"], "seconds": 600},
        "raw-call-11111111": {"kind": "footage", "key": "/m/zoom/raw call.mp4", "names": ["raw call.mp4"], "bins": ["VIDEO/B-ROLL"], "seconds": 600},
        "party-22222222": {"kind": "footage", "key": "/m/Bea Stone/party.mov", "names": ["party", "party.new.01"], "bins": ["VIDEO/SOCIAL"], "seconds": 60},
        "never-33333333": {"kind": "footage", "key": "/m/never.mov", "names": ["never"], "bins": ["VIDEO/B-ROLL"], "seconds": 30},
        "gone-44444444": {"kind": "footage", "key": "/m/gone.mov", "names": ["gone"], "bins": ["VIDEO/B-ROLL"], "seconds": 30,
                          "unplayable": "no playable copy on local disk"}}}
    json.dump(idx, open(os.path.join(root, "SHOW", "index.json"), "w"))


def test_search_finds_footage_and_reports_a_twin_once(monkeypatch, tmp_path):
    _fixture(monkeypatch, tmp_path)
    r = S.search("SHOW", '"lake house"')
    assert r["total"] == 2 and r["searched"] == {"interviews": 1, "footage": 2}
    iv = next(h for h in r["hits"] if h["kind"] == "interview")
    assert iv["clip"] == "Ann_Interview" and iv["t_start"] == 100.0 and iv["also_in"] == ["raw call.mp4"]   # the interviewer's question is not a hit
    ft = next(h for h in r["hits"] if h["kind"] == "footage")
    assert ft["clip"] == "party" and (ft["t_start"], ft["t_end"]) == (3.0, 9.0) and ft["after"] == "Cheers."   # phrase split across two segments
    assert r["not_searched"] == "1 footage source(s) not indexed yet (speech_index); 1 with no playable copy on local disk"


def test_search_where_and_who(monkeypatch, tmp_path):
    _fixture(monkeypatch, tmp_path)
    assert [h["kind"] for h in S.search("SHOW", "lake", where="footage")["hits"]] == ["footage", "footage"]
    assert S.search("SHOW", "lake", where="interviews")["total"] == 1
    r = S.search("SHOW", "lake", who="Ann")
    assert r["total"] == 1 and r["hits"][0]["clip"] == "Ann_Interview"       # cast filter: interview by name; footage by clip, bin and folder names
    assert S.search("SHOW", "cheers|march")["total"] == 2
    assert S.search("SHOW", "   ").get("refused")


def test_short_terms_match_whole_words_in_speech_search_only(monkeypatch, tmp_path):
    P = S.pullmod
    mom = P._terms("mom")
    assert P._hit("That was a big moment for us", mom)                              # pull: start of a word, as before
    assert not P._hit("That was a big moment for us", mom, whole_short=True)        # speech_search: "mom" is not "moment"
    for line in ("I called my mom.", "Both moms came", "At my mom's house", "at my mom\u2019s house", "MOM!"):
        assert P._hit(line, mom, whole_short=True), line
    assert P._hit("That was a big moment", P._terms("mom*"), whole_short=True)      # * = start of a word again
    assert P._hit("we got married", P._terms("marr"), whole_short=True)             # longer terms keep word endings
    assert not P._hit("a career in music", P._terms("car"), whole_short=True) and P._hit("two cars", P._terms("car"), whole_short=True)
    assert P._hit("the boxes", P._terms("box"), whole_short=True)
    assert P._score("mom, moment, moms", mom) == (1, 3) and P._score("mom, moment, moms", mom, whole_short=True) == (1, 2)
    assert P._hit("anything", P._terms("*")) is False
    monkeypatch.setenv("BINRUNNER_SPEECH_WHOLE_WORD_MAX", "0")                      # setting: 0 = off
    assert P._hit("That was a big moment", mom, whole_short=True)
    monkeypatch.delenv("BINRUNNER_SPEECH_WHOLE_WORD_MAX")
    _fixture(monkeypatch, tmp_path)
    _write(os.path.join(S.ROOT, "SHOW", "party-22222222-transcript.timing.jsonl"),
           [{"t_start": 3.0, "t_end": 6.0, "text": "This is the moment."}, {"t_start": 20.0, "t_end": 22.0, "text": "Hi mom."}])
    r = S.search("SHOW", "mom")
    assert r["total"] == 1 and r["hits"][0]["text"] == "Hi mom."
    assert S.search("SHOW", "mom*")["total"] == 2
