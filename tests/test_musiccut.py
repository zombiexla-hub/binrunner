"""music_cut: the shot planner on made-up clips and hits, and the build on made-up bins. No Avid, no project."""
import pytest

from avidmcp import avbfx, musiccut, seqbuild
from test_musicedit import FPS, bins

HITS = [(k * 12, 1.5 if k % 8 == 0 else 0.6) for k in range(1, 130)]            # a beat every 12 frames, a strong one every 96


def clips(*lengths, **kw):
    return [{"n": n, "start": 0, "len": ln, "clip": f"C{n}", "mob": f"m{n}", "src_in": 0, "skip": None, "fill": 100, **kw} for n, ln in enumerate(lengths)]


def make(cl, total=1560, punch=40, shot=6.0):
    marks, strength = musiccut.grid(HITS, total, FPS)
    return musiccut.shots_for(cl, marks, strength, total, FPS, shot, punch)


def tiles(shots, total):
    pos = 0
    for s in shots:
        assert s["rec"] == pos
        pos += s["len"]
    assert pos == total


@pytest.mark.parametrize("lengths", [(900, 900, 900), (300,) * 12, (2000,), (200, 1500, 90, 700, 61)])
def test_shots_tile_the_song_and_stay_inside_their_clips(lengths):
    shots, why = make(clips(*lengths))
    assert why is None
    tiles(shots, 1560)
    for s in shots:
        assert s["len"] >= 60 and s["offset"] >= 0 and s["offset"] + s["len"] <= lengths[s["n"]]
    assert [s["n"] for s in shots] == sorted(s["n"] for s in shots)                 # the order of the source is kept


def test_cuts_land_on_strong_hits():
    shots, _ = make(clips(900, 900, 900, 900))
    strong = {f for f, s in HITS if s >= 1}
    assert sum(1 for s in shots[1:] if s["rec"] in strong) >= len(shots) - 2


def test_same_clip_twice_in_a_row_is_punched_in():
    shots, _ = make(clips(2000))
    assert [s["scale"] for s in shots] == [100 if k % 2 == 0 else 140 for k in range(len(shots))] and len(shots) > 5
    flat, _ = make(clips(900, 900), punch=0)
    assert len(flat) == 2 and {s["scale"] for s in flat} == {100}                   # no punch-in: no invisible cuts


def test_landscape_fill_is_multiplied():
    shots, _ = make(clips(2000, fill=320))
    assert {s["scale"] for s in shots} == {320, 448}


def test_too_little_footage_is_said():
    shots, why = make(clips(300, 300) + clips(5000, skip="a speed change"))
    assert shots is None and "usable footage" in why


@pytest.mark.parametrize("vertical", [False, True])
def test_the_cut_reads_back_as_planned(tmp_path, vertical):
    import avb
    src, tpl, song_id = bins(tmp_path)
    foot = str(tmp_path / "foot.avb")
    with seqbuild.Build(foot) as b:                                                 # a source sequence with two clips on V1
        t = next(iter(m for m in b.open(tpl).values()))
        seq = b.clone(t, "SELECTS")
        song = next(iter(b.open(src).values()))
        b.hidden["x"] = song
        v1 = next(x for x in seq.tracks if x.media_kind == "picture")
        from avidmcp import papercut
        b.lay(seq, v1, [papercut._clip(b.g, None, "picture", song.mob_id, 1, s, n, seq.edit_rate) for s, n in ((100, 900), (3000, 800))], seq.edit_rate)
        b.set_length(seq, 1700, [v1])
        sid = b.write()[0]
    cl = musiccut.footage(foot, sid)
    assert [(c["start"], c["len"], c["src_in"], c["skip"]) for c in cl] == [(0, 900, 100, None), (900, 800, 3000, None)]
    if vertical:
        cl = [dict(c, fill=320) for c in cl]
    shots, _ = make(cl, 720)
    r = {"mob_id": sid, "clips": cl, "shots": shots, "frames": 720, "music_option": 1}
    pieces = [{"in": 0, "len": 500, "dissolve": 0}, {"in": 900, "len": 220, "dissolve": 2}]
    m = {"mob_id": song_id, "audio_tracks": 2, "options": [{"frames": pieces, "fade_frames": 0}]}
    out = str(tmp_path / "out.avb")
    new = musiccut.write_bin(foot, r, m, src, out, "CUT")
    v = musiccut.verify(out, new, r, m)
    assert v["ok"], v
    r["shots"][1]["offset"] += 1
    assert not musiccut.verify(out, new, r, m)["ok"]


def test_gain_levels():
    assert avbfx.level(-5) == pytest.approx(301904700, abs=2) and avbfx.to_db(95470648) == -15.0
