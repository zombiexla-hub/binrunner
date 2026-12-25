"""music_edit: the edit finder on made-up songs, the dissolve and the sequence on made-up bins. No Avid, no project."""
import os, shutil, wave

import numpy as np
import pytest

from avidmcp import guard, musicedit, musicfit, newbin, sense

FPS = 24000 / 1001
needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")


def song(path, bars=16, beat=0.5005, sr=48000):
    """A loop of four different bars, a kick on every beat: it repeats every 4 bars (8.008 s = 192 frames)."""
    n = int(beat * sr)
    t = np.arange(n) / sr
    kick = np.sin(2 * np.pi * 60 * t) * np.exp(-t * 18)
    out = []
    for b in range(bars * 4):
        k = b % 16
        tone = 0.25 * np.sin(2 * np.pi * (220 * 2 ** ((k * 5 % 12) / 12)) * t) * np.exp(-t * 4)
        out.append(kick * 0.7 + tone)
    y = (np.concatenate(out) * 0.8 * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr); w.writeframes(y.tobytes())
    return len(y) / sr


@pytest.mark.parametrize("given,want", [("0:30", 30), ("1:05.5", 65.5), (30, 30), ("12.5", 12.5)])
def test_seconds(given, want):
    assert musicedit.seconds(given) == want


@pytest.mark.parametrize("bad", ["1:75", "abc", "-3", "1:2:3", ""])
def test_seconds_refuses(bad):
    with pytest.raises(ValueError):
        musicedit.seconds(bad)


@needs_ffmpeg
def test_a_repeating_song_gets_a_clean_edit(tmp_path):
    full = song(tmp_path / "s.wav")
    s = musicfit.analyse(str(tmp_path / "s.wav"), FPS)
    assert abs(s["end"] - full) < 1
    best = musicfit.fit(s, s["end"] - 8.008, 0.5)[0]
    assert len(best["edits"]) == 1 and best["alike"] > 0.95
    e = best["edits"][0]
    assert e["kind"] == "jump" and abs((e["in"] - e["out"]) - 8.008) < 0.03       # exactly one phrase is taken out


@needs_ffmpeg
def test_a_loop_makes_it_longer(tmp_path):
    song(tmp_path / "s.wav")
    s = musicfit.analyse(str(tmp_path / "s.wav"), FPS)
    best = musicfit.fit(s, s["end"] + 8.008, 0.5)[0]
    assert any(e["kind"] == "loop" for e in best["edits"]) and best["length"] > s["end"]


@needs_ffmpeg
def test_render_is_as_long_as_the_frames(tmp_path):
    song(tmp_path / "s.wav")
    pieces = [{"in": 0, "len": 200, "dissolve": 0}, {"in": 392, "len": 100, "dissolve": 2}]
    got = musicfit.render(str(tmp_path / "s.wav"), pieces, FPS, str(tmp_path / "o.wav"))
    assert abs(got - 300 / FPS) < 0.001


@needs_ffmpeg
def test_silence_is_refused(tmp_path):
    with wave.open(str(tmp_path / "q.wav"), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(48000); w.writeframes(b"\0\0" * 48000 * 10)
    with pytest.raises(ValueError):
        musicfit.analyse(str(tmp_path / "q.wav"), FPS)


def test_frames_stay_inside_the_clip():
    plan = {"pieces": [(0.0, 10.0), (20.0, 30.0)]}
    f = musicfit.frames(plan, 24, 2, limit=700)
    assert f == [{"in": 0, "len": 240, "dissolve": 0}, {"in": 480, "len": 220, "dissolve": 2}]
    with pytest.raises(ValueError):
        musicfit.frames({"pieces": [(0.0, 10.0), (0.04, 5.0)]}, 24, 2)             # no music before the in point to dissolve from


def test_fade_needs_a_long_enough_song():
    assert musicfit.fade_out({"end": 20.0}, 30) is None
    assert musicfit.fade_out({"end": 40.0}, 30)["pieces"] == [(0.0, 30.0)]


@pytest.mark.parametrize("args,word", [
    (dict(clip=None), "needs clip"), (dict(clip="x"), "one of the two"), (dict(clip="x", length=30, sequence="y"), "one of the two"),
    (dict(clip="x", length=5), "8 seconds"), (dict(clip="x", length=30, ending="z"), "ending"), (dict(clip="x", length=30, dissolve=0), "dissolve"),
])
def test_bad_calls_are_refused(monkeypatch, tmp_path, args, word):
    monkeypatch.setattr(musicedit.proj, "find_project", lambda p: str(tmp_path))
    out = musicedit.music_edit("Show", **args)
    assert out["ok"] is False and word in out["refused"]


def bins(tmp_path, rate=23.976):
    """A source bin (one stereo song clip) and a template bin (one sequence) made with pyavb."""
    import avb
    from avb.file import AVBFile
    src, tpl = str(tmp_path / "src.avb"), str(tmp_path / "tpl.avb")

    def write(path, name, kinds, mob_type, usage, length):
        f = AVBFile()
        keep = [f.content]
        m = f.create.Composition(mob_type=mob_type); m.name = name; m.length = length; m.edit_rate = rate
        m.mob_type_id = {"MasterMob": 2, "CompositionMob": 1}[mob_type]; m.usage_code = usage
        tracks = []
        for kind, i in kinds:
            t = f.create.Track(); t.index = i
            if kind == "timecode":
                c = f.create.Timecode(); c.media_kind = kind; c.edit_rate = rate; c.length = length; c.start = 86400; c.fps = 24
            else:
                c = f.create.Filler(); c.media_kind = kind; c.edit_rate = rate; c.length = length
            t.component = c; tracks.append(t); keep += [t, c]
        m.tracks = tracks
        it = f.create.BinItem(); it.mob = m; it.x = it.y = 0; it.keyframe = 0; it.user_placed = True
        f.content.items = [it]
        for o in keep + [m, it]:
            o.mark_modified()
        sid = str(m.mob_id)
        f.write(path)
        return sid
    sid = write(src, "Theme", [("sound", 1), ("sound", 2)], "MasterMob", 0, 5000)
    write(tpl, "TPL", [("timecode", 1), ("picture", 1), ("sound", 1), ("sound", 2)], "CompositionMob", 0, 100)
    return src, tpl, sid


@pytest.mark.parametrize("pieces,fade,tracks", [
    ([{"in": 0, "len": 300, "dissolve": 0}, {"in": 900, "len": 200, "dissolve": 2}], 0, 2),
    ([{"in": 0, "len": 300, "dissolve": 0}, {"in": 900, "len": 200, "dissolve": 24}, {"in": 2000, "len": 90, "dissolve": 24}], 0, 1),
    ([{"in": 0, "len": 400, "dissolve": 0}], 48, 2),
])
def test_the_sequence_reads_back_as_planned(tmp_path, pieces, fade, tracks):
    src, tpl, song_id = bins(tmp_path)
    out = str(tmp_path / "out.avb")
    sid = musicedit.write_bin(src, song_id, pieces, tracks, out, "EDIT", tpl, "TPL", fade)
    v = musicedit.verify(out, sid, song_id, pieces, tracks, fade)
    assert v["readback_mismatches"] == [] and v["shared_objects"] == 0 and v["container"] and v["ok"], v
    wrong = [dict(pieces[0], len=pieces[0]["len"] - 1)] + pieces[1:]
    assert not musicedit.verify(out, sid, song_id, wrong, tracks, fade)["ok"]          # and a wrong plan does not pass


def test_new_bins_only_go_into_a_duplicate_with_avid_closed(monkeypatch, tmp_path):
    dest = str(tmp_path / "_BINRUNNER" / "BR MUSIC 260101.avb")
    monkeypatch.setattr(guard, "may_write", lambda r: False)
    monkeypatch.setattr(guard, "why_not", lambda r: "not a duplicate project")
    with pytest.raises(guard.WriteRefused, match="duplicate"):
        newbin.check_target(str(tmp_path), dest, "x")
    monkeypatch.setattr(guard, "may_write", lambda r: True)
    monkeypatch.setattr(sense, "avid_running", lambda: True)
    with pytest.raises(guard.WriteRefused, match="Avid is running"):
        newbin.check_target(str(tmp_path), dest, "x")


def test_next_name_counts_up(tmp_path):
    os.makedirs(tmp_path / "_BINRUNNER")
    assert newbin.next_name(str(tmp_path), "BR MUSIC", "260101")[1] == "BR MUSIC 260101.avb"
    (tmp_path / "_BINRUNNER" / "BR MUSIC 260101.avb").write_bytes(b"x")
    assert newbin.next_name(str(tmp_path), "BR MUSIC", "260101")[1] == "BR MUSIC 260101.2.avb"
