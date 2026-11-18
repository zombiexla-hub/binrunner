"""conform_check core on a synthetic walk (no bins, no Avid). Run: .venv/bin/python tests/test_conform.py"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from avidmcp import conform as C, mediaindex

U = "urn:smpte:umid:060a2b34.01010105.01010f10.13000000.%032x"


def walked():
    def man(n): return {"kind": "managed", "media_mob_id": U % n, "volume": "MEDIA_1"}
    def src(p): return {"kind": "source_file", "path": p}
    return {"length": 500, "tc_start": 0, "uses": [
        {"track": "A1", "rec": 0, "len": 100, "mob": "on", "src_in": 0},
        {"track": "A2", "rec": 100, "len": 50, "mob": "off", "src_in": 0},
        {"track": "A2", "rec": 200, "len": 50, "mob": "off", "src_in": 0},
        {"track": "A3", "rec": 300, "len": 25, "mob": "ph", "src_in": 0},
        {"track": "A4", "rec": 400, "len": 25, "mob": "net", "src_in": 0},
        {"track": "A5", "rec": 450, "len": 25, "mob": "ghost", "src_in": 0}],
        "sources": {
            "on": {"name": "ONLINE", "media": [man(1), src("/nope/ONLINE.wav")]},
            "off": {"name": "OFFLINE", "media": [man(2), src("/Volumes/X/Song PM.wav")]},
            "ph": {"name": "PH", "media": [man(3), src("/Volumes/X/still.png")]},
            "net": {"name": "NET", "media": [{"kind": "linked", "path": "/Volumes/NAS/a.wav"}]},
            "ghost": {"missing_mob": True}}}


def test_rules():
    idx = {mediaindex.umid_key(U % 1): ["/m/A01.x.mxf"], mediaindex.umid_key(U % 3): ["/m/A01.y.mxf"]}
    local = {"song pm.wav": ["/Volumes/MEDIA_1/MUSIC/Song PM.wav"]}
    rows, fs = C.check(walked(), idx, (1920, 1080), 25.0, {"/Volumes/X/still.png"}, 25, local_idx=local)
    rules = {(f["clip"], f["rule"]) for f in fs}
    assert ("ONLINE", "original_gone") in rules
    assert ("OFFLINE", "mxf_offline") in rules
    assert ("PH", "placeholder") in rules and ("PH", "mxf_offline") not in rules
    assert ("NET", "linked_network") in rules
    assert any(r == "missing_mob" for _, r in rules)
    by = {r["clip"]: r for r in rows}
    assert by["OFFLINE"]["status"] == "offline" and by["OFFLINE"]["uses"] == 2 and by["OFFLINE"]["first_tc"] == "00:00:04:00"
    assert by["OFFLINE"]["relink_candidates"] == ["/Volumes/MEDIA_1/MUSIC/Song PM.wav"]   # U+202F survives
    assert by["ONLINE"]["status"] == "info"


def test_video_mxf_pick():
    assert C._video_mxf(["/m/A01.a.mxf", "/m/V01.a.mxf"]) == "/m/V01.a.mxf"
    assert C._video_mxf(["/m/A01.a.mxf"]) == "/m/A01.a.mxf"
    assert C._video_mxf([]) is None


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
