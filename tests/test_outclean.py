"""Out-point cleaning rule (avidmcp.outclean.decide) on synthetic audio levels: no ffmpeg, no whisper."""
import numpy as np
from avidmcp import outclean as oc


def _db(spans, total=10.0):
    """-20 dB speech everywhere except the quiet spans (-70 dB)."""
    db = np.full(int(total / oc.HOP), -20.0, dtype=np.float32)
    for a, b in spans:
        db[int(a / oc.HOP):int(b / oc.HOP)] = -70.0
    return db


def _w(*pairs):
    return [{"end": e, "text": t, "term": oc._is_term(t), "src": ""} for e, t in pairs]


def _run(rel, ws, spans):
    db = _db(spans)
    return oc.decide(rel, ws, db, oc.levels(db), 10.0)


def test_out_after_a_sentence_with_enough_air_is_kept():
    ws = _w((3.0, "that's"), (3.5, "it."), (5.2, "And"), (5.6, "then"))
    new, action, flag, _ = _run(4.2, ws, [(3.5, 5.0)])
    assert (new, action, flag) == (4.2, "clean", "")


def test_out_right_after_a_sentence_gets_its_handle():
    ws = _w((3.0, "that's"), (3.5, "it."), (5.2, "And"), (5.6, "then"))
    new, action, _, _ = _run(3.6, ws, [(3.5, 5.0)])
    assert action == "handle added after the sentence" and abs(new - (3.5 + 0.48)) < 0.03


def test_extends_to_sentence_end_plus_handle():
    ws = _w((3.0, "where"), (3.4, "that"), (3.9, "could"), (4.4, "change."), (6.2, "But"))
    new, action, flag, over = _run(3.5, ws, [(4.4, 6.0)])
    assert action == "extended to the sentence end" and flag == ""
    assert abs(new - (4.4 + 0.48)) < 0.03 and over == 4


def test_never_moves_earlier_when_the_out_clipped_the_next_sentence():
    # next sentence ends far away: keep the out, the clipped start of the next sentence is allowed
    ws = _w((3.0, "about"), (3.4, "that."), (4.3, "But"), (4.6, "of"), (7.5, "course"), (9.5, "strangers."))
    new, action, _, _ = _run(4.25, ws, [(3.4, 4.0)])
    assert new == 4.25 and action == "clean"


def test_short_next_sentence_is_finished_rather_than_clipped():
    ws = _w((3.0, "about"), (3.4, "that."), (4.3, "We're"), (4.9, "strangers."), (7.0, "Have"))
    new, action, _, _ = _run(4.25, ws, [(3.4, 4.0), (4.9, 6.5)])
    assert action == "extended to the sentence end" and abs(new - (4.9 + 0.48)) < 0.03


def test_no_sentence_end_finishes_the_word_and_flags():
    ws = _w((3.0, "I"), (3.4, "was"), (4.0, "freshening"), (5.0, "up"), (6.0, "on"), (7.0, "you"), (9.9, "today"))
    new, action, flag, _ = _run(3.6, ws, [(4.05, 4.25)])
    assert action == "finished the word" and flag.startswith("check") and new > 4.05


def test_long_extension_is_flagged():
    ws = _w((3.0, "I"), (3.4, "was"), (4.5, "freshening"), (5.5, "up"), (6.5, "on"), (7.6, "you."), (9.5, "So"))
    new, action, flag, _ = _run(3.6, ws, [(7.6, 9.0)])
    assert action == "extended to the sentence end" and flag.startswith("check: long extension") and new > 7.6


def test_punctuation_token_time_is_ignored():
    # DTW parks a full stop at the far side of the pause; the word still ends where its letters end
    db = _db([(3.5, 6.0)])
    ws = _w((3.45, "me."), (6.4, "Exactly."))
    assert oc.decide(4.0, ws, db, oc.levels(db), 10.0)[1] == "clean"                 # 0.5 s of air already


def test_carry_punctuation_from_line_transcript():
    ws = _w((1.0, "could"), (1.4, "all"), (1.8, "change"), (2.3, "tomorrow"), (2.6, "I"), (2.9, "could"))
    n = oc.carry_punctuation(ws, ["where that could all change", "tomorrow.", "I could get a movie"])
    assert n == 1 and ws[3]["term"] and ws[3]["src"] == "transcript"
