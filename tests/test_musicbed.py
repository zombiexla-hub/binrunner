"""music_bed: the choice of songs and the bins it writes, on made-up material. No Avid, no project."""
import pytest

from avidmcp import musicbed as M, papercut, seqbuild
from test_musicedit import bins

O = lambda q, a=1.0: [{"quality": q, "alike": a}]


def test_songs_are_not_repeated_while_another_fits():
    got = M.choose({"a": {"x": O("clean"), "y": O("fade")}, "b": {"x": O("clean"), "y": O("fade")}}, ["x", "y"])
    assert {got["a"][0], got["b"][0]} == {"x", "y"}


def test_a_cut_with_one_choice_gets_it():
    got = M.choose({"a": {"x": O("clean"), "y": O("clean")}, "b": {"x": O("clean")}, "c": {}}, ["x", "y"])
    assert got["b"][0] == "x" and got["a"][0] == "y" and "c" not in got


def test_better_edits_win():
    assert M.choose({"a": {"x": O("by_ear"), "y": O("clean")}}, ["x", "y"])["a"][0] == "y"


@pytest.mark.parametrize("tracks,sides,fade", [([1, 2], 2, 0), ([3, 4], 2, 24), ([5, 6], 1, 0)])
def test_music_goes_under_and_nothing_else_changes(tmp_path, tracks, sides, fade):
    src, tpl, song = bins(tmp_path)
    cut = str(tmp_path / "cut.avb")
    with seqbuild.Build(cut) as b:                                                 # picture only, 900 frames
        seq = b.clone(next(iter(b.open(tpl).values())), "CUT_BR")
        m = next(iter(b.open(src).values()))
        b.hidden["x"] = m
        v1 = next(t for t in seq.tracks if t.media_kind == "picture")
        b.lay(seq, v1, [papercut._clip(b.g, None, "picture", m.mob_id, 1, 0, 900, seq.edit_rate)], seq.edit_rate)
        b.set_length(seq, 900, [v1])
        sid = b.write()[0]
    assert not any(M.used_tracks(cut, sid).values())
    job = {"source_bin": "cut.avb", "sequence": "CUT_BR", "mob_id": sid, "frames_total": 900, "tracks": tracks, "song_bin": src, "song_id": song,
           "audio_tracks": sides, "pieces": [{"in": 0, "len": 500, "dissolve": 0}, {"in": 900, "len": 380, "dissolve": 2}], "fade_frames": fade}
    if fade:
        job["pieces"] = [{"in": 0, "len": 900, "dissolve": 0}]
    r = {"level": -15.0, "jobs": [job]}
    out = str(tmp_path / "bed.avb")
    v = M.verify(str(tmp_path), out, M.write_bin(str(tmp_path), r, out, "260101"), r)
    assert v["ok"], v
