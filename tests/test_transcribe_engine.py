"""whisper.cpp fallback: JSON -> the transcript pair Binrunner reads (no whisper, no Avid)."""
import json, os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from avidmcp import transcribe as T


def test_write_pair():
    d = tempfile.mkdtemp()
    wj = {"transcription": [{"offsets": {"from": 1200, "to": 3400}, "text": " I moved here in May."},
                            {"offsets": {"from": 3400, "to": 3400}, "text": "  "},
                            {"offsets": {"from": 61000, "to": 64500}, "text": "Best decision ever."}]}
    jl = T.write_pair(wj, d, "Ana_Interview")
    rows = [json.loads(l) for l in open(jl)]
    assert rows == [{"t_start": 1.2, "t_end": 3.4, "text": "I moved here in May."},
                    {"t_start": 61.0, "t_end": 64.5, "text": "Best decision ever."}]
    md = open(os.path.join(d, "Ana_Interview-transcript.md")).read()
    assert "[00:01:01] Best decision ever." in md


def test_missing_model_is_a_clear_error():
    e = T.WhisperCpp(cli="whisper-cli", model="/nonexistent/ggml.bin")
    try:
        e.transcribe_file("/x.mov", tempfile.mkdtemp(), "S")
        assert False
    except RuntimeError as ex:
        assert "whisper_model" in str(ex)
