"""voice split + set-up guard + sung lines (2026-12-17). Invented lines only."""
import json

from avidmcp import voicesplit as vs, soundtags as st


def _w(texts, step=0.4, t0=0.0):
    return [{"start": t0 + i * step, "end": t0 + (i + 1) * step, "text": t} for i, t in enumerate(texts)]


def test_words_take_the_voice_they_sit_in():
    words = _w("so that is my story okay and where did you grow up".split())
    track = [(c / 10, 0.3 if c / 10 < 2.4 else -0.3) for c in range(0, 45)]
    lab = vs.assign(words, track)
    pcs = vs.pieces(words, lab)
    assert [p["voice"] for p in pcs] == ["cast", "iv"]
    assert pcs[0]["text"].startswith("so that is my story") and pcs[1]["text"].endswith("grow up")


def test_a_two_word_blip_joins_its_neighbours():
    words = _w("one two three four five six seven eight".split())
    track = [(c / 10, -0.3 if 1.2 <= c / 10 <= 1.9 else 0.3) for c in range(0, 33)]
    assert set(vs.assign(words, track)) == {"cast"}


def _segs(rows):
    return [{"t_start": a, "t_end": b, "text": t} for a, b, t in rows]


def test_setup_block_ends_on_the_first_real_question():
    segs = _segs([(0, 6, "Can you tilt your camera a little"), (6, 12, "the light is behind you"),
                  (12, 18, "okay there you go perfect"), (18, 25, "So let's start easy, what's your name and where are you from"),
                  (25, 30, "My name is Ann and I'm from Ohio")])
    assert vs.setup_end(segs) == 18


def test_one_crew_word_alone_is_not_setup():
    segs = _segs([(0, 6, "she had that light in her eye"), (6, 12, "and we go way back"), (100, 110, "anyway")])
    assert vs.setup_end(segs) == 0.0


def test_crew_words_after_the_first_minute_are_not_setup():
    segs = _segs([(0, 6, "I grew up in Ohio"), (70, 76, "the camera was always on me"), (80, 86, "the lights everywhere")])
    assert vs.setup_end(segs) == 0.0


def test_view_marks_setup_lines_without_speaker_labels(monkeypatch):
    monkeypatch.setattr(vs.pullmod, "speaker_labels", lambda *a: None)
    segs = _segs([(0, 6, "tilt your camera"), (6, 12, "move the light"), (12, 18, "tell me your name"), (18, 24, "Ann")])
    s2, l2 = vs.view("show", "Ann_Interview", segs)
    assert l2 == ["setup", "setup", None, None] and s2[3]["src_i"] == 3
    assert vs.view("show", "Ann_Interview", segs, include_setup=True)[1] is None


def test_view_replaces_a_mixed_line_with_its_pieces(monkeypatch, tmp_path):
    monkeypatch.setattr(vs.pullmod, "speaker_labels", lambda *a: ["cast", "mixed", "cast"])
    p = tmp_path / "Ann_Interview.json"
    p.write_text(json.dumps({"split": {"1": [{"t_start": 6, "t_end": 8, "text": "and that was it", "voice": "cast"},
                                              {"t_start": 8, "t_end": 12, "text": "where did you grow up", "voice": "iv"}]}}))
    monkeypatch.setattr(vs, "_rec_path", lambda show, iv: str(p))
    segs = _segs([(0, 6, "I moved here in 2018"), (6, 12, "and that was it where did you grow up"), (12, 18, "Ohio")])
    s2, l2 = vs.view("show", "Ann_Interview", segs)
    assert l2 == ["cast", "cast", "iv", "cast"] and [x["src_i"] for x in s2] == [0, 1, 1, 2]


def test_sung_needs_singing_over_speech(monkeypatch):
    monkeypatch.setattr(st.config, "setting", lambda k, d=None: d)
    assert st.sung({"speech": 0.1, "singing": 0.6, "music": 0.8})
    assert not st.sung({"speech": 0.9, "singing": 0.35, "music": 0.4})       # talking over a song
    assert not st.sung({"speech": 0.5, "singing": 0.1, "music": 0.9})        # music bed under talk
    assert not st.sung(None)
    assert st.sung({"speech": 0.09, "singing": 0.19, "music": 0.58})        # rap vocal: music, no plain speech
    assert not st.sung({"speech": 0.4, "singing": 0.05, "music": 0.7})       # someone talking over a track
    over = {"speech": 0.24, "singing": 0.02, "music": 0.57}                  # dialogue over music (by ear, 2026-12-18)
    assert not st.sung(over) and st.over_music(over)
    lyric = {"speech": 0.01, "singing": 0.16, "music": 0.96}                 # a record's vocals, no plain speech
    assert st.sung(lyric) and not st.over_music(lyric)
    assert not st.over_music({"speech": 0.5, "singing": 0.1, "music": 0.9}) and not st.over_music(None)
