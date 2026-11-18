"""prep_media write guards (no Avid, no media needed).

Run: .venv/bin/python tests/test_prepmedia.py
"""
import os, sys, tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from avidmcp import prepmedia, paths


def _refused(p):
    try:
        prepmedia._check_write(p)
    except prepmedia.WriteRefused:
        return True
    return False


def test_refuses_nas_projects_and_overwrite():
    assert _refused("/Volumes/NAS/Content-Creation/x.wav")
    assert _refused(os.path.join(paths.project_roots()[0], "Show", "x.wav"))
    f = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
    assert _refused(f.name)
    os.remove(f.name)
    assert not _refused(f.name)


def test_safe_name_and_default_out():
    assert prepmedia._safe_name("01 - The Fate of Ophelia (Instrumental)") == "01_-_The_Fate_of_Ophelia_Instrumental"
    assert prepmedia._default_out("/Volumes/MEDIA_1/MEDIA/x.mp3").startswith("/Volumes/MEDIA_1/BINRUNNER_PREP/")


if __name__ == "__main__":
    for k, v in list(globals().items()):
        if k.startswith("test_"):
            v(); print("ok", k)
