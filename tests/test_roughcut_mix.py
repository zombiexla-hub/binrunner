"""rough_cut and rough_mix: the footage maths and the bins they write, on made-up material. No Avid, no project."""
import numpy as np
import pytest

from avidmcp import avbfx, footage, papercut, roughcut, roughmix, seqbuild
from test_musicedit import bins, needs_ffmpeg


def test_shift_finds_a_move():
    rng = np.random.default_rng(1)
    big = np.cumsum(np.cumsum(rng.normal(size=(200, 300)), 0), 1).astype(np.float32)
    big = (big - big.mean()) / big.std() + rng.normal(size=big.shape) * 0.3
    win = np.outer(np.hanning(120), np.hanning(200))
    dx, dy = footage.shift(big[20:140, 30:230], big[24:144, 25:225], win)
    assert (round(dx), round(dy)) == (5, -4)


def test_shaky_marks_the_rough_stretch(monkeypatch):
    monkeypatch.setattr(footage, "jolts", lambda p: [0.1] * 60 + [2.0] * 24 + [0.1] * 60)
    (a, b), = footage.shaky("x")
    assert 4.6 < a < 5.0 and 7.0 < b < 7.4


def test_subject_spans_bridge_and_need_a_sure_frame():
    s = [(t + 0.5, v) for t, v in enumerate([0, .5, 0, 0, .05, 0, 0, 0, 0, 0, 0, 0, .05, 0, 0])]
    assert footage.subject_spans(s, 15) == [(0.5 - 0.25, 5.75 - 0.0)] or footage.subject_spans(s, 15)[0][1] < 7
    assert len(footage.subject_spans(s, 15)) == 1                                  # the lone doubtful frame at 12 s does not count


def test_without():
    assert footage.without([(0, 10)], [(2, 3), (9, 12)]) == [(0, 2), (3, 9)]
    assert footage.without([(0, 10)], [(0, 10)]) == []


@pytest.mark.parametrize("spec,want", [("A1", {1}), ("a1-a4", {1, 2, 3, 4}), ("A1-3", {1, 2, 3}), ("A1,A5", {1, 5})])
def test_tracks_of(spec, want):
    assert roughmix.tracks_of(spec) == want


@pytest.mark.parametrize("bad", [None, {}, {"V1": -5}, {"A1": "loud"}, {"A1": 90}, {"A1-A2": -5, "A2": -6}, {"A3-A1": 0}, {"A1": "-90 LUFS"}])
def test_bad_levels(bad):
    with pytest.raises(ValueError):
        roughmix.read_levels(bad)


def cut(tmp_path):
    """A source bin with a sequence: three clips on V1 and A1, two on A2 with a hole."""
    src, tpl, _ = bins(tmp_path)
    out = str(tmp_path / "cut.avb")
    with seqbuild.Build(out) as b:
        seq = b.clone(next(iter(b.open(tpl).values())), "DAY")
        m = next(iter(b.open(src).values()))
        b.hidden["x"] = m
        r = seq.edit_rate
        clip = lambda kind, s, n: papercut._clip(b.g, None, kind, m.mob_id, 1, s, n, r)
        laid = []
        for t in seq.tracks:
            if t.media_kind in ("picture", "sound"):
                mid = b.filler("sound", 200, r) if (t.media_kind, t.index) == ("sound", 2) else clip(t.media_kind, 1000, 200)
                b.lay(seq, t, [clip(t.media_kind, 0, 300), mid, clip(t.media_kind, 2000, 400)], r)
                laid.append(t)
        b.set_length(seq, 900, laid)
        sid = b.write()[0]
    return out, sid


def test_rough_cut_keeps_everything_in_sync(tmp_path):
    src, sid = cut(tmp_path)
    r = {"mob_id": sid, "ranges": [(50, 200), (250, 350), (420, 500), (600, 900)], "frames": 630}
    out = str(tmp_path / "out.avb")
    new = roughcut.write_bin(src, r, out, "CUT")
    v = roughcut.verify(out, new, src, r)
    assert v["ok"], v
    assert not roughcut.verify(out, new, src, dict(r, ranges=[(51, 201)] + r["ranges"][1:]))["ok"]


def test_rough_mix_sets_gain_and_nothing_else(tmp_path):
    src, sid = cut(tmp_path)
    clips = roughmix.survey(src, sid, {1: ("db", -5.0), 2: ("db", -12.0)}, 24)
    assert [(c["track"], c["at"], c["was"], c["db"]) for c in clips] == [
        ("A1", 0, 0.0, -5.0), ("A1", 300, 0.0, -5.0), ("A1", 500, 0.0, -5.0), ("A2", 0, 0.0, -12.0), ("A2", 500, 0.0, -12.0)]
    r = {"jobs": [{"source_bin": "cut.avb", "sequence": "DAY", "mob_id": sid, "clips": clips}]}
    out = str(tmp_path / "mix.avb")
    ids = roughmix.write_bin(str(tmp_path), r, out, "260101")
    v = roughmix.verify(str(tmp_path), out, ids, r)
    assert v["ok"], v
    again = roughmix.survey(out, ids[0], {1: ("db", -8.0)}, 24)                    # a mixed clip is set again, not wrapped twice
    assert {c["was"] for c in again} == {-5.0}
    r2 = {"jobs": [{"source_bin": "mix.avb", "sequence": "DAY", "mob_id": ids[0], "clips": again}]}
    out2 = str(tmp_path / "mix2.avb")
    v = roughmix.verify(str(tmp_path), out2, roughmix.write_bin(str(tmp_path), r2, out2, "260102"), r2)
    assert v["ok"], v


def test_rough_mix_leaves_a_track_out(tmp_path):
    src, sid = cut(tmp_path)
    want = {1: ("db", -5.0), 2: ("off", 0.0)}
    clips = roughmix.survey(src, sid, want, 24)
    j = {"source_bin": "cut.avb", "sequence": "DAY_BR", "mob_id": sid, "tracks": [1, 2], "off": [2], "clips": clips}
    r, out = {"label": "NOMUSIC", "jobs": [j]}, str(tmp_path / "off.avb")
    ids = roughmix.write_bin(str(tmp_path), r, out, "260101")
    v = roughmix.verify(str(tmp_path), out, ids, r)
    assert v["ok"], v
    assert not roughmix.survey(out, ids[0], {2: ("db", 0.0)}, 24) and len(roughmix.survey(out, ids[0], {1: ("db", 0.0)}, 24)) == 3
    from avidmcp import binread
    assert [i["name"] for i in binread.read_bin(out, with_media=False).to_dict()["items"] if i["kind"] == "sequence"] == ["DAY_NOMUSIC_260101_BR"]
    j["off"] = []                                                                  # a track that went missing unasked is caught
    assert not roughmix.verify(str(tmp_path), out, ids, r)["ok"]
    j["off"] = [1, 2]
    assert not roughmix.sounding(str(tmp_path), j)
    j["off"] = [2]
    assert roughmix.sounding(str(tmp_path), j)


def test_a_plan_from_an_older_version_still_builds():
    assert roughmix.tracks_planned({"levels": {"A10": ["db", -5.0], "A2": ["db", -5.0]}}, {"clips": []}) == [2, 10]
    assert roughmix.tracks_planned({"levels": {"MUSIC": ["off", 0.0]}}, {"tracks": [7], "clips": []}) == [7]


def test_tracks_by_name():
    names = {7: "SFX 1", 10: "MUSIC 1", 11: "MUSIC 2", 16: "MUSIC OPTIONS 1", 1: ""}
    want = roughmix.read_levels({"music": "off", "A7": -3})
    assert roughmix.resolve(want, names) == {7: ("db", -3.0), 10: ("off", 0.0), 11: ("off", 0.0), 16: ("off", 0.0)}
    assert set(roughmix.resolve(roughmix.read_levels({"MUSIC 1": False}), names)) == {10}
    for bad in ({"MUS": "off"}, {"MUSIC": "off", "A10": -3}, {"MUSIC": "off", "MUSIC 1": -3}):
        with pytest.raises(ValueError):
            roughmix.resolve(roughmix.read_levels(bad), names)


@needs_ffmpeg
def test_loudness_reads_a_tone(tmp_path):
    import subprocess
    f = str(tmp_path / "t.wav")
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=1000:r=48000:d=4,volume=-6dB", f], check=True)
    assert -30 < roughmix.loudness(f, 0, 4) < -20
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=48000", "-t", "3", f], check=True)
    assert roughmix.loudness(f, 0, 3) is None


def test_gain_stops_at_what_a_bin_holds():
    assert avbfx.level(12) < 2 ** 31
    with pytest.raises(ValueError):
        avbfx.level(12.5)
    with pytest.raises(ValueError):
        roughmix.read_levels({"A1": 20})


def test_a_very_quiet_clip_gets_the_most_and_is_reported(tmp_path, monkeypatch):
    src, sid = cut(tmp_path)
    monkeypatch.setattr(roughmix, "_sound_file", lambda *a: ("x", None))
    monkeypatch.setattr(roughmix, "loudness", lambda *a: -50.0)
    monkeypatch.setattr(roughmix.mediaindex, "lookup", dict)
    c = [c for c in roughmix.survey(src, sid, {1: ("lufs", -24.0)}, 24) if c["db"] is not None]
    assert c and all(x["db"] == 12.0 and x["short_by"] == 14.0 for x in c)
