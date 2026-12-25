"""graphics: the drawings and the bins, on made-up material. No Avid, no project."""
import os, subprocess

import pytest

from avidmcp import avbfx, graphics as G, papercut, seqbuild
from test_musicedit import bins, needs_ffmpeg

PIL = pytest.importorskip("PIL.Image")


def logo(tmp_path, solid=False):
    im = PIL.new("RGBA", (400, 300), (0, 0, 0, 255 if solid else 0))
    im.paste((255, 0, 0, 255), (100, 100, 200, 150))
    im.save(tmp_path / "logo.png")
    return str(tmp_path / "logo.png")


def test_watermark_is_cropped_sized_and_placed(tmp_path):
    im = G.watermark((1080, 1920), logo(tmp_path), "top right", 60, 150, 70)
    assert im.getbbox() == (1080 - 60 - 150, 60, 1080 - 60, 60 + 75)
    assert abs(im.getextrema()[3][1] - 178) <= 1
    with pytest.raises(ValueError):
        G.watermark((1080, 1920), logo(tmp_path, True), "top right", 60, 150, 70)


def test_title_wraps_and_stays_clear_of_the_phone_controls():
    im = G.title((1080, 1920), "One line that is much too long to fit across a vertical frame\nTwo", "bottom left", 64, 58, None, "#FFFFFF", "#000000")
    x0, y0, x1, y1 = im.getbbox()
    assert x0 == 64 and x1 <= 1080 - 64 + 1 and y1 <= 1920 * 0.78 and y1 - y0 > 3 * 58


@pytest.mark.parametrize("bad", [dict(frame="big"), dict(text="a", image="b"), dict(name="a/b"), dict(place="somewhere"), dict(seconds=5, fade=3), dict(ink="red"), dict(size=4000)])
def test_bad_requests_are_refused(tmp_path, monkeypatch, bad):
    monkeypatch.setattr(G.output, "OUT_ROOT", str(tmp_path))
    r = G.graphics(stage="make", apply=True, **{**dict(name="T", frame="1080x1920", text="Hello"), **bad})
    assert not r["ok"] and r["refused"] and not list(tmp_path.rglob("*.mov"))


@needs_ffmpeg
def test_make_writes_alpha_once(tmp_path, monkeypatch):
    monkeypatch.setattr(G.output, "OUT_ROOT", str(tmp_path))
    ask = dict(stage="make", name="T", frame="1080x1920", text="Hello", seconds=1, fade=0.2)
    assert not G.graphics(**ask)["applied"] and not list(tmp_path.rglob("*.mov"))
    r = G.graphics(**ask, apply=True)
    assert r["applied"] and os.path.exists(r["still"])
    assert G._raster([{"kind": "linked", "path": r["file"]}]) == (1080, 1920, True)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", "0.5", "-i", r["file"], "-frames:v", "1", "-pix_fmt", "rgba", "-f", "rawvideo", "-"], capture_output=True).stdout
    assert max(raw[3::4]) >= 250 and min(raw[3::4]) == 0
    assert not G.graphics(**ask, apply=True)["ok"]                                  # never overwritten


def test_bounds_match_what_avid_writes():
    assert "<Framing>-450/1 -800/1 900/1 1600/1</Framing>" in avbfx._bounds(1080, 1920)


@pytest.mark.parametrize("start,length", [(0, 900), (24, 120)])
def test_graphic_goes_on_top_and_nothing_else_changes(tmp_path, start, length):
    src, tpl, gid = bins(tmp_path)
    cut = str(tmp_path / "cut.avb")
    with seqbuild.Build(cut) as b:
        seq = b.clone(next(iter(b.open(tpl).values())), "CUT_BR")
        m = next(iter(b.open(src).values()))
        b.hidden["x"] = m
        v1 = next(t for t in seq.tracks if t.media_kind == "picture")
        b.lay(seq, v1, [papercut._clip(b.g, None, "picture", m.mob_id, 1, 0, 900, seq.edit_rate)], seq.edit_rate)
        b.set_length(seq, 900, [v1])
        sid = b.write()[0]
    assert G.video_tracks(cut, sid) == 1
    r = {"clip": "LOGO", "clip_bin": src, "clip_id": gid, "raster": [1080, 1920],
         "jobs": [{"source_bin": "cut.avb", "sequence": "CUT_BR", "mob_id": sid, "frames_total": 900, "start": start, "len": length, "track": 2}]}
    out = str(tmp_path / "gfx.avb")
    v = G.verify(str(tmp_path), out, G.write_bin(str(tmp_path), r, out, "260101"), r)
    assert v["ok"], v
