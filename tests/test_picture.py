"""picture index + search logic (no Avid, no model, no ffmpeg: synthetic bins and vectors in temp folders).

Run: .venv/bin/python -m pytest tests/test_picture.py
"""
import json, os, sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from avidmcp import picture as P


def clip(name, video=1, audio=2, length=250, media=(), rate="25.0"):
    return {"name": name, "kind": "clip", "video_tracks": video, "audio_tracks": audio, "length": length, "edit_rate": rate,
            "media": [{"kind": k, "path": p, "media_mob_id": m} for k, p, m in media]}


def test_group_sources_takes_silent_picture_and_leaves_audio_out():
    src = "/Volumes/M/show/party.mov"
    bins = [("VIDEO/B-ROLL", [clip("party", media=[("linked", src, "u1")]),
                              clip("silent drone", audio=0, media=[("linked", "/Volumes/M/show/drone.mov", "u2")]),
                              clip("photo.jpg", audio=0, length=150, media=[("source_file", "/Volumes/M/show/photo.jpg", "u3")])]),
            ("ARCHIVAL/CONSOLIDATED", [clip("party.new.01", length=100, media=[("managed", "", "urn:smpte:umid:" + "ab" * 32), ("source_file", src, "u4")])]),
            ("AUDIO/MUSIC", [clip("song.wav", video=0, media=[("linked", "/Volumes/M/show/song.wav", "u5")])]),
            ("_BINRUNNER/BR PULLS 261107", [clip("x", media=[("linked", "/Volumes/M/show/x.mov", "u6")])])]
    g, left = P.group_sources(bins, exclude="")
    assert set(g) == {src, "/Volumes/M/show/drone.mov", "/Volumes/M/show/photo.jpg"}      # the speech index would skip two of these
    assert g[src]["names"] == ["party", "party.new.01"] and len(g[src]["bins"]) == 2      # master + consolidated piece = one source
    assert left == {"own_bins": 1, "excluded_bins": 0, "no_picture": 1, "no_media_ref": 0}
    g2, left2 = P.group_sources(bins, exclude="ARCHIVAL")
    assert left2["excluded_bins"] == 1 and g2[src]["names"] == ["party"]


def test_sample_times_middle_of_each_step_capped_and_short():
    assert P.sample_times(10, 4, 150) == ([2.0, 6.0], 4)
    assert P.sample_times(1.0, 4, 150) == ([0.5], 4)                       # shorter than a step: one frame, its middle
    assert P.sample_times(0.0, 4, 150) == ([0.0], 4)                       # a still
    t, step = P.sample_times(3600, 4, 150)                                 # an hour-long interview does not flood the index
    assert len(t) == 150 and step == 24.0 and t[0] == 12.0 and t[-1] == 3588.0


def test_blank_frames():
    assert P.is_blank(np.zeros((18, 32))) and P.is_blank(np.full((18, 32), 200.0))          # black; flat colour
    bars = np.zeros((18, 32)); bars[:, 12:20] = np.linspace(40, 220, 8)                    # vertical video with black bars: kept
    assert not P.is_blank(bars)
    assert P.is_blank(np.full((18, 32), 6.0) + np.random.default_rng(0).normal(0, 1, (18, 32)))   # a fade's first frame


def test_pick_media_prefers_a_video_file_then_a_still_and_never_an_audio_mxf(tmp_path, monkeypatch):
    v1, v2, pic = tmp_path / "a.mov", tmp_path / "b.mp4", tmp_path / "p.jpg"
    for f in (v1, v2, pic):
        f.write_bytes(b"x")
    vid_mxf, aud_mxf = tmp_path / "CLIP.V1.mxf", tmp_path / "CLIP.A1.mxf"
    vid_mxf.write_bytes(b"x"); aud_mxf.write_bytes(b"x")
    table = {str(v1): (True, 5.0), str(v2): (True, 60.0), str(vid_mxf): (True, 12.0), str(aud_mxf): (False, 12.0)}
    monkeypatch.setattr(P, "probe", lambda p, cache=None: table.get(p, (False, 0.0)))
    monkeypatch.setattr(P.mediaindex, "umid_key", lambda u: u)
    lk = {"V": str(vid_mxf), "A": str(aud_mxf)}
    both = [clip("c", media=[("linked", str(v1), "u"), ("source_file", str(v2), "u"), ("source_file", str(pic), "u"), ("managed", "", "A"), ("managed", "", "V")])]
    assert P.pick_media(both, lk) == (str(v2), "video", 60.0)                                   # the longest video file
    assert P.pick_media([clip("s", audio=0, media=[("source_file", str(pic), "u"), ("managed", "", "V")])], lk) == (str(pic), "still", 0.0)
    assert P.pick_media([clip("m", media=[("managed", "", "A"), ("managed", "", "V")])], lk) == (str(vid_mxf), "video", 12.0)
    assert P.pick_media([clip("a", media=[("managed", "", "A")])], lk) == (None, None, 0.0)     # audio half only: nothing to look at
    assert P.pick_media([clip("gone", media=[("linked", str(tmp_path / "gone.mov"), "u")])], lk) == (None, None, 0.0)


def _unit(*xs):
    v = np.array(xs, "float32")
    return v / np.linalg.norm(v)


def _fixture(monkeypatch, tmp_path):
    """Three sources in a 3-d picture space: axis 0 = skyline, axis 1 = party, axis 2 = everything else."""
    root = str(tmp_path / "picture")
    monkeypatch.setattr(P, "ROOT", root)
    monkeypatch.setattr(P, "_show", lambda p: "SHOW")
    monkeypatch.setattr(P.biblemod, "load", lambda n: {"cast": [{"name": "Ann Lee", "code": "ANN", "aliases": []}]})
    monkeypatch.setenv("BINRUNNER_OUTPUTS", str(tmp_path / "out"))
    monkeypatch.setenv("BINRUNNER_PICTURE_FLOOR", "0.5")
    monkeypatch.setenv("BINRUNNER_PICTURE_LIKE_FLOOR", "0.9")
    os.makedirs(os.path.join(root, "SHOW"))
    data = {
        "drone-11111111": ("city drone", ["VIDEO/B-ROLL"], [(2, _unit(1, 0, .1)), (6, _unit(1, 0, .2)), (10, _unit(.2, 0, 1)), (30, _unit(.9, 0, .3))]),
        "party-22222222": ("Ann Lee party", ["VIDEO/SOCIAL"], [(2, _unit(0, 1, .1)), (6, _unit(.6, .7, 0)), (10, _unit(0, 1, .3))]),
        "talk-33333333": ("interview", ["VIDEO/INTERVIEWS"], [(12, _unit(.1, .1, 1)), (36, _unit(0, .2, 1))]),
        "old-44444444": ("old model", ["VIDEO/B-ROLL"], [(2, _unit(1, 0, 0))]),
    }
    idx = {"show": "SHOW", "sources": {}}
    for stem, (name, bins, rows) in data.items():
        np.savez(os.path.join(root, "SHOW", stem + ".npz"), emb=np.stack([v for _, v in rows]).astype("float16"),
                 t=np.array([t for t, _ in rows], "float32"), step=np.float32(24.0 if stem.startswith("talk") else 4.0),
                 model=np.array("other/model" if stem.startswith("old") else P.model_id()))
        idx["sources"][stem] = {"key": "/m/" + stem, "names": [name], "bins": bins, "seconds": 60, "media": "/m/" + stem + ".mov"}
    idx["sources"]["never-55555555"] = {"key": "/m/never", "names": ["never"], "bins": ["VIDEO/B-ROLL"], "seconds": 9}
    idx["sources"]["gone-66666666"] = {"key": "/m/gone", "names": ["gone"], "bins": ["VIDEO/B-ROLL"], "seconds": 9, "unplayable": "no local copy with picture"}
    json.dump(idx, open(os.path.join(root, "SHOW", "index.json"), "w"))
    words = {"skyline": _unit(1, 0, 0), "party": _unit(0, 1, 0), "a submarine": _unit(-1, -1, -1), "people": _unit(0, 1, 0)}
    monkeypatch.setattr(P, "text_vectors", lambda lines: np.stack([words[l] for l in lines]))


def test_search_merges_neighbouring_frames_into_shots(monkeypatch, tmp_path):
    _fixture(monkeypatch, tmp_path)
    r = P.search("SHOW", "skyline", write_sheet=False)
    assert r["ok"] and r["searched"] == {"sources": 3, "frames": 9}                  # the other model's source is not searched
    d = [h for h in r["hits"] if h["source"] == "drone-11111111"]
    assert [(h["t_start"], h["t_end"]) for h in d] == [(0.0, 8.0), (28.0, 32.0)]     # 2 s + 6 s are one shot; 10 s is not skyline; 30 s is a second shot
    assert d[0]["at"] == "00:00:02" and d[0]["like"] == "city drone@2" and d[0]["thumb"].endswith("drone-11111111/00002000.jpg")
    assert [h["source"] for h in r["hits"]][-1] == "party-22222222" and r["total"] == 3      # the mixed party frame is a weaker hit
    assert r["not_searched"] == "2 source(s) not indexed yet (picture_index); 1 with no local copy with picture"


def test_search_floor_says_nothing_found(monkeypatch, tmp_path):
    _fixture(monkeypatch, tmp_path)
    r = P.search("SHOW", "a submarine", write_sheet=False)
    assert r["ok"] and r["nothing_found"] and r["hits"] == [] and r["best_below_floor"] < 0.5
    assert P.search("SHOW", "  ").get("refused")


def test_search_not_words_who_where_and_per_clip(monkeypatch, tmp_path):
    _fixture(monkeypatch, tmp_path)
    assert {h["source"] for h in P.search("SHOW", "skyline", not_words="people", write_sheet=False)["hits"]} == {"drone-11111111"}
    assert [h["source"] for h in P.search("SHOW", "party", who="Ann", write_sheet=False)["hits"]] == ["party-22222222"]
    assert P.search("SHOW", "skyline", where="SOCIAL", write_sheet=False)["hits"][0]["source"] == "party-22222222"
    assert len([h for h in P.search("SHOW", "skyline", per_clip=1, write_sheet=False)["hits"] if h["source"] == "drone-11111111"]) == 1


def test_search_like_a_frame(monkeypatch, tmp_path):
    _fixture(monkeypatch, tmp_path)
    r = P.search("SHOW", like="city drone@2", write_sheet=False)
    assert [(h["source"], h["t_start"]) for h in r["hits"]] == [("drone-11111111", 4.0), ("drone-11111111", 28.0)]   # the frame itself is not its own hit
    assert P.search("SHOW", like="no such clip@3").get("refused")


def test_index_tool_refuses_an_unknown_stage_and_names_the_extra(monkeypatch, tmp_path):
    assert "unknown stage" in P.picture_index("SHOW", stage="go")["refused"]
    assert "binrunner[picture]" in P.NEED


# ---- second check (2026-12-17): the yes/no model decides found vs nothing found, never reorders ----
def _res(tmp_path, n):
    hits = []
    for i in range(n):
        p = tmp_path / f"t{i}.jpg"; p.write_bytes(b"x")
        hits.append({"clip": f"c{i}", "thumb": str(p)})
    return {"hits": hits, "shown": n}


def test_second_check_nothing_found_moves_hits_to_closest(tmp_path, monkeypatch):
    from avidmcp import picture as P
    monkeypatch.setattr(P, "match_probs", lambda q, thumbs: [0.001] * len(thumbs))
    r = P.second_check(_res(tmp_path, 12), "an astronaut in space")
    assert r["nothing_found"] and r["hits"] == [] and r["shown"] == 0
    assert len(r["closest"]) == 8 and r["second_check"]["checked"] == 12      # first 8, then the rest


def test_second_check_found_keeps_order_and_adds_match(tmp_path, monkeypatch):
    from avidmcp import picture as P
    calls = []
    def fake(q, thumbs):
        calls.append(len(thumbs)); return [0.01] * (len(thumbs) - 1) + [0.4]
    monkeypatch.setattr(P, "match_probs", fake)
    r = _res(tmp_path, 12); before = [h["clip"] for h in r["hits"]]
    P.second_check(r, "a city skyline")
    assert not r.get("nothing_found") and [h["clip"] for h in r["hits"]] == before
    assert calls == [8] and r["hits"][7]["match"] == 0.4 and "match" not in r["hits"][8]


def test_second_check_late_hit_saves_the_search(tmp_path, monkeypatch):
    from avidmcp import picture as P
    monkeypatch.setattr(P, "match_probs", lambda q, thumbs: [0.0] * (len(thumbs) - 1) + ([0.5] if len(thumbs) == 4 else [0.0]))
    r = P.second_check(_res(tmp_path, 12), "a test")
    assert not r.get("nothing_found") and len(r["hits"]) == 12


def test_second_check_unavailable_changes_nothing(tmp_path, monkeypatch):
    from avidmcp import picture as P
    monkeypatch.setattr(P, "match_probs", lambda q, thumbs: None)
    r = P.second_check(_res(tmp_path, 5), "a church")
    assert r["second_check"]["ran"] is False and len(r["hits"]) == 5 and not r.get("nothing_found")
