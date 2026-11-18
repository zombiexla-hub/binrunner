"""Cloud-link + codec lint rules. Run: .venv/bin/python tests/test_media_rules.py"""
import os, sys, subprocess, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from avidmcp import lint


def test_cloud_rx():
    hit = ["/Users/x/Library/CloudStorage/GoogleDrive-a@b.com/My Drive/whoosh.wav",
           "/Users/x/Library/Mobile Documents/com~apple~CloudDocs/a.mov", "/Users/x/Dropbox/a.mp4"]
    miss = ["/Volumes/MEDIA_1/MEDIA/a.mov", "/Users/x/Movies/drive_footage.mov"]
    assert all(lint.CLOUD_RX.search(p) for p in hit)
    assert not any(lint.CLOUD_RX.search(p) for p in miss)


def _make(codec, ext):
    f = tempfile.NamedTemporaryFile(suffix=ext, delete=False).name
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=d=1:s=128x72", "-c:v", codec, f],
                       capture_output=True)
    return f if r.returncode == 0 else None


def test_codec_probe():
    ok = _make("libx264", ".mp4") or _make("h264_videotoolbox", ".mp4")
    assert ok and lint._video_codec(ok) == "h264"
    bad = _make("libvpx-vp9", ".webm") or _make("libaom-av1", ".mkv")
    if bad:
        assert lint._video_codec(bad) not in lint.AMA_OK
    else:
        print("  (no VP9/AV1 encoder; negative case skipped)")


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)


def test_avid_offline_stale():
    from avidmcp.avidoffline import stale_offline
    clips = [{"name": "song", "mob_id": "m1", "media": [{"kind": "linked", "exists": True}]},
             {"name": "gone", "mob_id": "m2", "media": [{"kind": "linked", "exists": False}]},
             {"name": "fine", "mob_id": "m3", "media": [{"kind": "linked", "exists": True}]},
             {"name": "managed", "mob_id": "m4", "media": [{"kind": "managed", "exists": None}]}]
    cols = {"m1": "A1-2", "m2": "V1", "m3": "", "m4": "A1"}
    assert stale_offline(clips, cols) == [("song", "A1-2")]


if __name__ == "__main__":
    test_avid_offline_stale(); print("ok test_avid_offline_stale")
