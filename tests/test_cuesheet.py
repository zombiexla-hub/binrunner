"""cue_sheet core: title parsing, music/sfx classification, cue merging. Run: .venv/bin/python tests/test_cuesheet.py"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from avidmcp import cuesheet as Q

M = "/Volumes/D/MEDIA/SHOW/03_MUSIC/"


def test_parse():
    assert Q.parse_title(M + "Ana Rio - Blue Line (Instrumental).m4a") == ("Ana Rio", "Blue Line", "Instrumental", "blue line")
    assert Q.parse_title(M + "07 - Blue Line.mp3")[1:] == ("Blue Line", "Original", "blue line")
    a, t, v, k = Q.parse_title(M + "Paper Sky「Instrumental」- Mila Stone 4.wav")
    assert (a, t, v) == ("Mila Stone", "Paper Sky", "Instrumental")
    assert Q.parse_title(M + "Nova_VBmMU_iwe6U_audio48k.wav")[1:3] == ("Nova", "Original")
    assert Q.parse_title(M + "Singalong_-_Official_Karaoke_fPBktzITARA_audio48k.wav")[:3] == ("", "Singalong", "Instrumental")
    k1 = Q.parse_title(M + "Kay Lark - Night Drive (Instrumental) (Prod. By Someone) (1).m4a")[3]
    k2 = Q.parse_title(M + "Kay Lark - Night drive [Lyric Video].m4a")[3]
    assert k1 == k2 == "night drive", (k1, k2)
    assert Q.parse_title_x(M + "11 - Not In Town [Explicit].mp3")[4] is True


def test_classify():
    assert Q.classify(M + "x.wav", "x") == "music"
    assert Q.classify("/Volumes/D/MEDIA/Sound Effects/SFX for 25fps/PUNCH.wav", "PUNCH") == "sfx"
    assert Q.classify("/Volumes/D/MEDIA/SHOW/_AvidHandoff/Audio48k/a.wav", "a") == "music"
    assert Q.classify("/Volumes/D/MEDIA/SHOW/Interviews/a.mov", "a") is None
    assert Q.classify("", "TONE: 1000 Hz @ -20.0 dB.3") is None


def test_cues():
    src = {"v": {"name": "v"}, "i": {"name": "i"}, "s": {"name": "s"}}
    kinds = {"v": ("music", M + "07 - Blue Line.mp3"), "i": ("music", M + "Ana Rio - Blue Line (Instrumental).m4a"),
             "s": ("sfx", "/x/SFX/PUNCH.wav")}
    uses = [{"track": "A9", "rec": 0, "len": 100, "mob": "i"},
            {"track": "A10", "rec": 110, "len": 50, "mob": "v"},      # 10-frame gap < 1 s -> same cue
            {"track": "A9", "rec": 1000, "len": 50, "mob": "i"},      # reuse later -> new cue
            {"track": "A6", "rec": 5, "len": 5, "mob": "s"}]
    cues, sfx = Q.build_cues(uses, src, kinds, 25.0, 1.0)
    assert len(cues) == 2 and cues[0]["a"] == 0 and cues[0]["z"] == 160 and cues[0]["usage"] == "BV"
    assert cues[0]["artist"] == "Ana Rio" and cues[1]["usage"] == "BI" and cues[1]["cue"] == 2
    assert sfx == [{"file": "PUNCH.wav", "uses": 1, "frames": 5, "tracks": ["A6"]}]
    assert Q.mmss(160, 25) == "0:06"


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
