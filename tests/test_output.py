"""output: naming, never-overwrite, local-only folder, file check, distribution log (no Avid).

Run: .venv/bin/python tests/test_output.py
"""
import json, os, sys, tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from avidmcp import output as O


def test_fps_tc():
    assert O.fps_of("25") == (25.0, 25)
    f, n = O.fps_of("30000/1001")
    assert n == 30 and abs(f - 29.97) < 0.01
    assert O.frames_to_tc(10354, 25) == "00:06:54:04"
    assert O.frames_to_tc(90000, 25) == "01:00:00:00"


def test_version_name():
    assert O.version_name("SHOW_101_RCv2_261107", "RC", "261107") == "SHOW_101_RCv2_261107_RC_261107"
    taken = ["CUT_REVIEW_261107.mov", "CUT_REVIEW_261107_TCW.mp4"]
    assert O.version_name("CUT", "REVIEW", "261107", taken) == "CUT_REVIEW_261107_v2"
    assert O.version_name("CUT", "REVIEW", "261107", taken + ["CUT_REVIEW_261107_v2.mov"]) == "CUT_REVIEW_261107_v3"
    assert O.version_name("a b/c", "FC", "261107") == "a_b_c_FC_261107"
    for bad in ("review", "R", "TOO-LONG-STAGE-NAME", ""):
        try:
            O.version_name("CUT", bad, "261107"); assert False, bad
        except O.OutputRefused:
            pass


def test_out_dir_refusals():
    for bad in ("/Volumes/NAS/Content-Creation/x", os.path.expanduser("~/Documents/Avid Projects/X/out")):
        try:
            O.check_out_dir(bad); assert False, bad
        except O.OutputRefused:
            pass
    d = tempfile.mkdtemp()
    assert O.check_out_dir(d) == os.path.normpath(d)


def test_out_dir_on_a_drive_that_is_not_plugged_in():
    try:
        O.check_out_dir("/Volumes/NO SUCH DRIVE 261222/EXPORTS/X/261222"); assert False
    except O.OutputRefused as e:
        assert "not mounted" in str(e)


def test_check_file():
    ok, bad = O.check_file({"duration": 414.16, "video": ["prores"], "audio": ["pcm_s16le"]}, 10354, 25.0)
    assert ok, bad
    ok, bad = O.check_file({"duration": 400.0, "video": ["prores"], "audio": ["pcm"]}, 10354, 25.0)
    assert not ok and "duration" in bad[0]
    ok, bad = O.check_file({"duration": 414.16, "video": [], "audio": ["pcm"]}, 10354, 25.0)
    assert not ok and bad == ["no video stream"]
    assert O.check_file({"error": "boom"}, 1, 25.0)[0] is False


def test_preflight():
    class It: pass
    it = It()
    it.media = [{"kind": "linked", "path": "/nonexistent/a.mov", "exists": False},
                {"kind": "linked", "path": "/Volumes/NAS/x/b.mov"},
                {"kind": "managed", "path": ""}]
    rules = {p["rule"]: p["count"] for p in O.preflight(it)}
    assert rules == {"linked_media_missing": 1, "linked_media_network": 1}
    it.media = []
    assert O.preflight(it) == []


def test_distribution_log():
    O.LOG_ROOT = tempfile.mkdtemp()
    p = {"project": "SHOW", "sequence": "CUT", "mob_id": "x", "stage": "REVIEW", "to": ["Dana"],
         "tc_start": "00:00:00:00", "tc_end": "00:06:54:04"}
    d = O.log_distribution(p, {"export_file": "/t/CUT_REVIEW_261107.mov", "review_file": "/t/CUT_REVIEW_261107_TCW.mp4",
                               "sha256": "ab", "ok": True})
    rows = [json.loads(l) for l in open(os.path.join(d, "distribution.jsonl"))]
    assert rows[0]["to"] == ["Dana"] and rows[0]["ok"] is True
    md = open(os.path.join(d, "distribution.md")).read()
    assert "CUT_REVIEW_261107_TCW.mp4" in md and "Dana" in md


def test_locator_path_u202f():
    from avidmcp.binread import locator_path
    full = "/Vol/Stills/Screenshot 2026-07-08 at 12.39.14\u202fPM.png"
    assert locator_path({"path_posix": "/Vol/Stills/Screenshot 2026-07-08 at 12.39.14", "path_utf8": full}) == full
    assert locator_path({"path_posix": "/a/b.mov", "path_utf8": "/a/b.mov"}) == "/a/b.mov"
    assert locator_path({"path_posix": "/a/b.mov", "path_utf8": "/other/c.mov"}) == "/a/b.mov"
    assert locator_path({"path_utf8": "/a/b.mov"}) == "/a/b.mov"
    assert locator_path({}) == ""


def test_drop_frame_tc():
    # SMPTE 29.97 DF reference points
    assert O.frames_to_tc(1800, 30, drop=True) == "00:01:00;02"     # first frame of minute 1 skips ;00 ;01
    assert O.frames_to_tc(1799, 30, drop=True) == "00:00:59;29"
    assert O.frames_to_tc(17982, 30, drop=True) == "00:10:00;00"   # tenth minute keeps ;00
    assert O.frames_to_tc(107892, 30, drop=True) == "01:00:00;00"  # one real hour of 29.97
    assert O.frames_to_tc(107892, 30) == "00:59:56:12"             # the same frames counted non-drop
    assert O.frames_to_tc(0, 25) == "00:00:00:00"
    assert O.ff_rate(29.97002997) == "30000/1001" and O.ff_rate(25.0) == "25" and O.ff_rate(23.976) == "24000/1001"


def test_verify_aaf_real():
    """Verify against the duplicate project AAF exported 2026-11-09 when it is on this Mac (skip elsewhere)."""
    import glob
    hits = glob.glob(os.path.expanduser("~/Movies/Binrunner Outputs/*/*/*_TURNOVER_*.aaf"))
    if not hits:
        return
    probe, ok, bad = O.verify_aaf(hits[0], 11884, 25.0)
    assert probe["sound_tracks"] >= 1 and probe["length_frames"] > 0
    _, ok2, bad2 = O.verify_aaf(hits[0], probe["length_frames"] + 50, 25.0)
    assert not ok2 and "frames" in bad2[0]


def test_exported_names():
    from avidmcp.aafexports import EXPORTED
    assert EXPORTED.search("CUT.Consolidated.01.Exported.03") and EXPORTED.search("CUT.Exported.01.Exported.01")
    assert not EXPORTED.search("CUT.Consolidated.01") and not EXPORTED.search("CUT_EXPORTED_v1")


if __name__ == "__main__":
    for k, v in list(globals().items()):
        if k.startswith("test_"):
            v(); print("ok", k)
