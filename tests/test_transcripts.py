"""transcripts.py tests (no Avid). Run: .venv/bin/python tests/test_transcripts.py"""
import os, sys, sqlite3, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from avidmcp import transcripts as T

SFX = [r"\.new\.\d+$"]


def test_names():
    assert T.base_name("Lena_Interview.new.01", SFX) == "Lena_Interview"
    assert T.base_name("Lena_Interview", SFX) == "Lena_Interview"
    assert T.slug("0528 FINAL ALL CAST DINNER.Grp.01") == "0528-final-all-cast-dinner-grp-01"
    assert T.slug("PriyaInterview") == "priyainterview"


def test_file_matching():
    d = tempfile.mkdtemp()
    names = ["2026-10-13-1425-0528-final-all-cast-dinner-grp-01-transcript.md",
             "2026-10-13-1425-0528-final-all-cast-dinner-grp-01-transcript.md.timing.jsonl",
             "Lena_Interview-FULL-transcript.txt", "unrelated.md", "notes.pdf", ".hidden.md"]
    for n in names:
        open(os.path.join(d, n), "w").write("x")
    files, notes = T.scan_dirs([d, os.path.join(d, "missing")])
    assert len(files) == 4, [f[0] for f in files]           # pdf + hidden skipped
    assert any("missing" in n for n in notes)
    hits = T.match_files("0528 FINAL ALL CAST DINNER.Grp.01", files)
    assert len(hits) == 2 and all("0528" in h[0] for h in hits)
    assert len(T.match_files("Lena_Interview", files)) == 1
    assert T.match_files("Odette_Interview", files) == []
    assert T.match_files("", files) == []                       # empty base never matches everything


def test_db_matching():
    d = tempfile.mkdtemp(); p = os.path.join(d, "ms.db")
    con = sqlite3.connect(p)
    con.execute("CREATE TABLE transcripts (id INTEGER PRIMARY KEY, group_name TEXT, created_at TEXT, session_date TEXT, "
                "fps TEXT, anchor_tc TEXT, tc_start TEXT, tc_end TEXT, marker_count INTEGER, transcript_path TEXT, "
                "markers_path TEXT, script_path TEXT, full_text TEXT, app_version TEXT, synced_to_notion INTEGER)")
    con.execute("INSERT INTO transcripts(group_name, created_at, marker_count, transcript_path) VALUES "
                "('Lena_Interview.new.01', '2026-10-13T17:36:12', 12, '/x/lena.md')")
    con.commit(); con.close()
    rows, note = T.read_db(p)
    assert len(rows) == 1 and "1 rows" in note
    assert len(T.match_db("Lena_Interview", rows, SFX)) == 1       # generation suffix stripped on the DB side too
    assert T.match_db("Mari_Interview", rows, SFX) == []
    rows2, note2 = T.read_db(os.path.join(d, "nope.db"))
    assert rows2 == [] and "missing" in note2


def test_denied_dir_is_skipped():
    files, notes = T.scan_dirs(["/Volumes/NAS/anything"])
    assert files == [] and any("not a local path" in n or "missing" in n for n in notes)


if __name__ == "__main__":
    for k, v in list(globals().items()):
        if k.startswith("test_") and callable(v):
            v(); print("ok", k)
