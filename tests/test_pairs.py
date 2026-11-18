"""pairs.py tests (synthetic audio, no Avid). Run: .venv/bin/python tests/test_pairs.py"""
import os, sys, tempfile, subprocess
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from avidmcp import pairs

SR = 16000
rng = np.random.default_rng(7)


def wav(x):
    f = tempfile.NamedTemporaryFile(suffix=".wav", delete=False); f.close()
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", "-", f.name],
                   input=x.astype(np.float32).tobytes(), check=True)
    return f.name


def song(seconds=120):
    t = np.arange(int(seconds * SR)) / SR
    beat = (np.sin(2 * np.pi * 2 * t) > 0.95) * rng.normal(0, 1, t.size)        # periodic drums
    chords = sum(np.sin(2 * np.pi * f * t) * (np.sin(2 * np.pi * t / p) > 0) for f, p in ((110, 7), (165, 11), (220, 13)))
    return 0.6 * beat + 0.3 * chords + 0.05 * rng.normal(0, 1, t.size)


def test_names():
    assert pairs.norm_title("07 - Man I Need") == pairs.norm_title("Olivia Dean - Man I Need (Instrumental)") == "man i need"
    assert pairs.norm_title("01 - The Fate of Ophelia (Instrumental)") == "the fate of ophelia"
    assert pairs.is_instrumental("Kesha - Tik Tok (Official Instrumental HQ) 4.wav")
    assert not pairs.is_instrumental("01 - Self Aware")


def test_offset_sign_and_ready():
    base = song()
    vocals = 0.5 * rng.normal(0, 1, base.size)
    orig = base + vocals
    inst = np.concatenate([np.zeros(SR), base])          # instrumental has 1.0 s extra lead-in
    r = pairs.check_pair(wav(orig), wav(inst))
    assert abs(r["offset_s"] + 1.0) < 0.01, r
    assert r["verdict"] == "READY", r


def test_unrelated_is_review():
    r = pairs.check_pair(wav(song()), wav(rng.normal(0, 1, 120 * SR)))
    assert r["verdict"] == "REVIEW", r


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
