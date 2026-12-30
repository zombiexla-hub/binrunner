"""batch_export and the upload encodes, on made-up files. No Avid, no project."""
import json, os, subprocess

import pytest

from avidmcp import batchexport as B, deliver as D
from test_musicedit import needs_ffmpeg


def movie(path, size="1080x1920", secs=4, channels=2, rate="24000/1001"):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s={size}:r={rate}:d={secs}", "-f", "lavfi", "-i",
                    f"sine=440:r=48000:d={secs}", "-c:v", "prores_ks", "-profile:v", "0", "-ac", str(channels), "-c:a", "pcm_s16le", str(path)], check=True)
    return str(path)


@needs_ffmpeg
def test_upload_file_meets_the_specification(tmp_path):
    m = movie(tmp_path / "CUT_MASTER_260101.mov")
    out = B.upload_name(m, "instagram")
    assert out.endswith("DELIVER/INSTAGRAM/CUT_INSTAGRAM.mp4")
    r = D.encode(m, "instagram", out)
    assert r["ok"], r
    assert r["size"] == [1080, 1920] and r["true_peak"] <= -0.95
    again = D.encode(m, "instagram", out)
    assert again["exists"] and not again["ok"]                                     # never overwritten


@needs_ffmpeg
def test_masters_that_do_not_fit_are_refused(tmp_path):
    r = D.encode(movie(tmp_path / "a.mov", "640x360", 4, 1), "instagram", str(tmp_path / "a.mp4"))
    assert not r["ok"] and any("landscape" in p for p in r["problems"]) and any("stereo" in p for p in r["problems"])
    assert not os.path.exists(tmp_path / "a.mp4")


def test_frame_and_platform_names():
    assert D.frame(1080, 1920) == (1080, 1920) and D.frame(3840, 2160) == (1920, 1080)
    assert D.platforms_of("Instagram, tiktok") == ["instagram", "tiktok"]
    with pytest.raises(ValueError):
        D.platforms_of(["myspace"])


def test_masters_finds_only_this_sequence(tmp_path, monkeypatch):
    monkeypatch.setattr(B, "playable", lambda f: True)
    d = tmp_path / "260101"; d.mkdir()
    for n in ("CUT_1_MASTER_260101.mov", "CUT_1_MASTER_260101_v2.mov", "CUT_1B_MASTER_260101.mov", "CUT_1_REVIEW_260101.mov"):
        (d / n).write_bytes(b"0" * 1_300_000)
    (d / "CUT_1_MASTER_260102.mov").write_bytes(b"0" * 100)                        # Avid stopped after the header
    assert [os.path.basename(f) for f in B.masters(str(tmp_path), "CUT 1")] == ["CUT_1_MASTER_260101.mov", "CUT_1_MASTER_260101_v2.mov"]


def test_one_bad_cut_does_not_end_the_batch(tmp_path, monkeypatch):
    monkeypatch.setattr(B, "STATE", str(tmp_path))
    monkeypatch.setattr(B.store, "log_run", lambda *a, **k: None)
    monkeypatch.setattr(B.store, "connect", lambda: None)

    def export(project, sequence=None, **k):
        if sequence == "A":
            raise RuntimeError("boom")
        return {"ok": True, "export_file": f"/x/{sequence}_MASTER_260101.mov"}
    monkeypatch.setattr(B.output, "output", export)
    monkeypatch.setattr(B.deliver, "encode", lambda m, p, o: {"platform": p, "ok": True, "file": o})
    json.dump({"project": "P", "platforms": ["tiktok"], "export_setting": "S", "folder": "/x",
               "rows": [{"sequence": s, "master": None} for s in "AB"]}, open(tmp_path / "P.json", "w"))
    B.work("P")
    rows = [json.loads(x) for x in open(tmp_path / "P.log.jsonl")]
    assert [r["ok"] for r in rows] == [False, True] and "boom" in rows[0]["export"]


def test_setting_doc_changes_size_rate_and_mix():
    attr = lambda n, props: (f'<AvProp id="ATTR" name="OMFI:ATTB:Name" type="string">{n}</AvProp>\n<AvProp id="ATTR" name="OMFI:ATTB:StringAttribute" type="string">'
                             + json.dumps({"properties": [{"name": k, "value": v} for k, v in props.items()]}).replace('"', "&quot;") + "</AvProp>")
    v = {"custom.AspectRatio": "16//9", "descriptor.samplerate": "25//1", **{f"descriptor.{k}{x}": "1" for k in ("display", "sampled", "stored") for x in ("width", "height")}}
    xml = ('<x><AvClass id="SETG"/>\n    <AvClass id="EXst">\n<AvProp name="name" type="string">HD</AvProp>\n' + attr("AMAFI_1VidoEncoding", v) + "\n"
           + attr("AMAFI_1AudioCodec", {"custom.MixMode": "1"}) + "\n    </AvClass>\n</x>")
    doc = B.setting_doc(xml, "HD", "TALL", 1080, 1920, B.RATES["23.976"])
    assert ">TALL<" in doc and "9//16" in doc and "24000//1001" in doc and "1088" in doc          # not ProRes: stored width is padded to 16
    with pytest.raises(ValueError):
        B.setting_doc(xml, "nope", "TALL", 1080, 1920, "25//1")


def test_setting_is_found_in_an_older_profile(tmp_path, monkeypatch):
    block = lambda n: f'<x>\n    <AvClass id="EXst">\n<AvProp name="name" type="string">{n}</AvProp>\n    </AvClass>\n</x>'
    new, old = tmp_path / "new Settings.xml", tmp_path / "old Settings.xml"
    new.write_text(block("AAF")); old.write_text(block("ProRes HQ"))
    monkeypatch.setattr(B, "settings_files", lambda: [str(new), str(old)])
    assert ">ProRes HQ<" in B.settings_with("ProRes HQ") and ">AAF<" in B.settings_with("AAF")
    assert ">AAF<" in B.settings_with("nope")


def test_batch_stops_when_avid_stops_answering(tmp_path, monkeypatch):
    monkeypatch.setattr(B, "STATE", str(tmp_path))
    monkeypatch.setattr(B.store, "connect", lambda: None)
    monkeypatch.setattr(B.store, "log_run", lambda *a, **k: None)
    seen = []
    monkeypatch.setattr(B, "one", lambda p, row: seen.append(row["sequence"]) or (
        {"sequence": "A", "ok": True, "export": "ok"} if row["sequence"] == "A" else {"sequence": row["sequence"], "ok": False, "export": "API not answering: X"}))
    json.dump({"project": "P", "platforms": [], "export_setting": "S", "folder": "/x", "cuts": 3, "rows": [{"sequence": s, "master": None} for s in "ABC"]},
              open(tmp_path / "P.json", "w"))
    B.work("P")
    assert seen == ["A", "B"] and len(open(tmp_path / "P.log.jsonl").readlines()) == 1      # B is not marked failed: it is still to do
    monkeypatch.setattr(B.proj, "find_project", lambda p: "/x/P")
    out = B.status("P")
    assert "stopped answering at B" in out["note"] and "2 cuts left" in out["note"] and not out["failed"]


def test_half_written_master_does_not_count(tmp_path):
    f = tmp_path / "X.mov"
    f.write_bytes(b"\0" * 5000)
    assert not B.playable(str(f))


def gap(path):
    """Seconds from the first white frame to the first loud sample, as a player would show them."""
    v = subprocess.run(["ffprobe", "-v", "error", "-f", "lavfi", "-i", f"movie={path},signalstats", "-show_entries", "frame=pts_time:frame_tags=lavfi.signalstats.YAVG",
                        "-of", "csv=p=0"], capture_output=True, text=True).stdout.split()
    flash = next(float(x.split(",")[0]) for x in v if float(x.split(",")[1]) > 120 * (4 if "mov" in path else 1))
    a = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-vn", "-ac", "1", "-f", "s16le", "-"], capture_output=True).stdout
    return next(i for i, x in enumerate(memoryview(a).cast("h")) if abs(x) > 1500) / 48000 - flash


@needs_ffmpeg
@pytest.mark.parametrize("rate", ["24000/1001", "25/1", "30000/1001", "60/1"])
def test_sound_plays_with_its_picture(tmp_path, rate):
    """A flash and a click at the same moment in the master stay together in every upload file."""
    n, d = map(int, rate.split("/"))
    at = 24 * d / n
    m = str(tmp_path / "m.mov")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=black:s=270x480:r={rate}:d=4,drawbox=c=white:t=fill:enable='gte(n,24)'",
                    "-f", "lavfi", "-i", f"sine=f=1000:r=48000:d=4,volume=0:enable='lt(t,{at})'", "-ac", "2", "-c:v", "prores_ks", "-c:a", "pcm_s24le", m], check=True)
    for pf in D.PRESETS:
        out = str(tmp_path / f"{pf}.mp4")
        assert D.encode(m, pf, out)["ok"]
        assert abs(gap(out) - gap(m)) < 0.004, (pf, rate, gap(out), gap(m))
