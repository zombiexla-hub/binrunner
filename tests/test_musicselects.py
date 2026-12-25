"""music_selects: what is heard in a song, what is picked, and the sequence, on made-up material. No Avid, no project."""
import pytest

from avidmcp import musicselects as M
from test_musicedit import FPS, bins, needs_ffmpeg, song


@needs_ffmpeg
@pytest.mark.parametrize("beat,want", [(0.5005, 119.9), (0.4, 150), (0.75, 80)])
def test_tempo(tmp_path, beat, want):
    song(tmp_path / "s.wav", beat=beat)
    got = M.listen(str(tmp_path / "s.wav"))["bpm"]
    assert min(abs(got * f - want) for f in (0.5, 1, 2)) < 2                       # a beat can read as half or double


def test_noise_free_silence_has_no_tempo():
    assert M.tempo([0.0] * 1000) is None


def test_energy_ranks_the_songs_against_each_other():
    e = M.energies({k: {"loud": v, "busy": v, "beats": v} for k, v in (("a", 1), ("b", 2), ("c", 3))})
    assert [M.level_of(e[k]) for k in "abc"] == ["low", "mid", "high"]
    assert M.level_of(M.energies({"x": {}})["x"]) == "mid"


def test_the_peak_is_the_fullest_passage_and_starts_on_a_hit():
    rms = [0.1] * 300 + [0.9] * 100 + [0.1] * 200
    s = {"start": 0.0, "end": 60.0, "rms": rms, "hits": [5.0, 30.0, 45.0]}
    assert M.stretch(s, "peak", 10) == (30.0, 40.0)
    assert M.stretch(s, "open", 10) == (0.0, 10.0) and M.stretch(s, "end", 10) == (50.0, 60.0)
    assert M.stretch(s, "peak", 90) == (0.0, 60.0)


ROWS = [{"song": n, "bpm": b, "energy": e, "score": k} for n, b, e, k in (("C", 120, "high", .9), ("A", 90, "low", .1), ("b", None, "mid", .5))]


def test_pick():
    names = lambda **k: [r["song"] for r in M.pick(list(ROWS), **k)]
    assert names() == ["C", "A", "b"] and names(order="name") == ["A", "b", "C"] and names(order="bpm") == ["A", "C", "b"]
    assert names(order="energy", count=2) == ["A", "b"] and names(bpm="110-130") == ["C"] and names(bpm=92) == ["A"]
    assert names(energy=["low", "mid"]) == ["A", "b"]


@pytest.mark.parametrize("bad", ["fast", "130-110", "-5"])
def test_bpm_refuses(bad):
    with pytest.raises(ValueError):
        M.bpm_range(bad)


def row(song_bin="b", song_id="i", sides=2, end=60.0):
    return {"song": "S", "song_bin": song_bin, "song_id": song_id, "source": [], "audio_tracks": sides, "media": "m", "bpm": 120, "energy": "mid",
            "clip_frames": 10 ** 6, "heard": {"start": 0.0, "end": end, "rms": [0.1] * int(end * 10), "hits": [0.0, 10.0, 20.0]}}


def test_stretches_that_are_mostly_the_same_music_come_once():
    got = M.lay_out([row(end=14.0)], "selects", ["open", "peak", "end"], 10, 24, 1)
    assert [i["part"] for i in got] == ["open"]
    assert M.lay_out([row()], "selects", ["open", "end"], 10, 24, 1)[1]["rec"] == 264


@pytest.mark.parametrize("sides", [1, 2])
@pytest.mark.parametrize("kind", ["selects", "playlist"])
def test_the_sequence_reads_back_as_planned(tmp_path, kind, sides):
    src, tpl, sid = bins(tmp_path)
    items = M.lay_out([row(src, sid, sides, 40.0), row(src, sid, sides, 30.0)], kind, ["open", "end"], 8, FPS, 1)
    r = {"kind": kind, "frames": items[-1]["rec"] + items[-1]["len"], "items": items}
    import avb
    with avb.open(tpl) as f:
        name = next(i.mob.name for i in f.content.items if i.mob.mob_type == "CompositionMob")
    out = str(tmp_path / "sel.avb")
    v = M.verify(out, M.write_bin(str(tmp_path), r, out, "SEL_BR", tpl, name), r)
    assert v["ok"], v
    r["items"][0]["in"] += 1
    assert not M.verify(out, _id(out), r)["ok"]


def _id(path):
    import avb
    with avb.open(path) as f:
        return next(str(i.mob.mob_id) for i in f.content.items if i.user_placed)
