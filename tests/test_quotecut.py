"""quotecut: cut points from the quoted words. Synthetic audio levels and a fake listener: no ffmpeg, no whisper."""
import json
import numpy as np
from avidmcp import outclean as oc, quotecut as qc

FPS = 25.0
TAPE = [(10.4, "So"), (10.8, "anyway"), (11.2, "I"), (11.5, "told"), (11.8, "her"), (12.0, "no."),
        (12.9, "I"), (13.3, "love"), (13.7, "this"), (14.1, "city"), (14.5, "so"), (15.0, "much."),
        (16.3, "And"), (16.7, "then"), (17.0, "we"), (17.3, "left.")]
QUIET = [(12.0, 12.6), (15.0, 16.0), (17.3, 19.0)]
SEGS = [{"t_start": 10.0, "t_end": 12.0, "text": "So anyway I told her no."},
        {"t_start": 12.6, "t_end": 15.0, "text": "I love this city so much."},
        {"t_start": 16.0, "t_end": 17.3, "text": "And then we left."}]


def _db(spans, total=10.0, t0=0.0):
    db = np.full(int(round(total / oc.HOP)), -20.0, dtype=np.float32)
    for a, b in spans:
        i, j = int(round((a - t0) / oc.HOP)), int(round((b - t0) / oc.HOP))
        db[max(0, i):max(0, j)] = -70.0
    return db


def _w(*pairs):
    return [{"end": e, "text": t} for e, t in pairs]


class FakeListener:
    """Plays TAPE: window() cuts levels + words for a stretch; hear() gives the words that end before a time."""

    def __init__(self, tape=TAPE, quiet=QUIET):
        self.tape, self.quiet, self.heard_at = tape, quiet, []

    def window(self, media, t0, dur):
        return _db(self.quiet, dur, t0), [{"end": round(e - t0, 3), "text": t} for e, t in self.tape if t0 < e <= t0 + dur]

    def hear(self, media, t_end, span=5.0):
        self.heard_at.append(t_end)
        prev = lambda e: max([x for x, _ in self.tape if x < e], default=0.0)
        # a word counts as heard once more than half of it is inside the cut
        return [qc.norm(t) for e, t in self.tape if t_end - span < e and (prev(e) + e) / 2 <= t_end]

    def hear_start(self, media, t, span=4.0):
        prev = lambda e: max([x for x, _ in self.tape if x < e], default=0.0)
        return [{"end": round(e - t, 3), "text": x} for e, x in self.tape if (prev(e) + e) / 2 >= t and e <= t + span]


# ───────── plan in ─────────

def test_load_plan_reads_quotes_with_ast_and_times_from_the_tsv(tmp_path):
    py = tmp_path / "papercut_data.py"
    py.write_text('import os\nB=[]\ndef add(*a): B.append(a)\n'
                  'add("ANN","Ann_Interview","00:00:10:00","00:00:20:00",0,"First line here.")\n'
                  'add("ANN","Ann_Interview","00:00:20:00","00:00:30:00",0,"Second line ends it.","note")\n'
                  'add("BEA","Bea_Interview","00:01:00:00","00:01:10:00",1,"Bea speaks now.")\n'
                  'STRINGOUT = [("Ann_Interview","00:00:10:00"), ("Bea_Interview","00:01:00:00")]\n'
                  'os.system("echo never run")\n')
    (tmp_path / "stringout_plan.tsv").write_text("Ann_Interview\t00:00:08:00\t00:00:30:12\tx\ty\tANN\t0\n"
                                                 "Bea_Interview\t00:01:00:00\t00:01:10:00\tx\ty\tBEA\t1\n")
    rows = qc.load_plan(str(py), FPS)
    assert [r["interview"] for r in rows] == ["Ann_Interview", "Bea_Interview"]
    assert rows[0]["in_s"] == 8.0 and abs(rows[0]["out_s"] - 30.48) < 1e-6          # the tsv's snapped times
    assert rows[0]["quote"] == rows[0]["quote_end"] == "First line here."           # one select per row: times are too loose to chain
    assert rows[1]["quote_end"] == "Bea speaks now." and rows[1]["speaker"] == "BEA"


def test_load_plan_json_with_timecodes_or_no_times(tmp_path):
    p = tmp_path / "plan.json"
    p.write_text(json.dumps([{"interview": "A", "quote": "One two.", "in": "00:00:01:00", "out": "00:00:02:12"},
                             {"interview": "A", "quote": "Three four."}]))
    rows = qc.load_plan(str(p), FPS)
    assert rows[0]["in_s"] == 1.0 and rows[0]["out_s"] == 2.48 and rows[1]["in_s"] is None and rows[1]["quote_end"] == "Three four."


def test_load_plan_takes_the_first_words_as_spoken(tmp_path):
    p = tmp_path / "plan.json"
    p.write_text(json.dumps([{"interview": "A", "quote": "I'm at the lake by myself. He talks.", "quote_head": "So I've got a lake day"}]))
    r = qc.load_plan(str(p), FPS)[0]
    assert r["quote"] == "So I've got a lake day" and r["quote_end"] == "I'm at the lake by myself. He talks."   # start as spoken, end on the paper cut's line
    py = tmp_path / "papercut_data.py"
    py.write_text('B=[]\ndef add(*a): B.append(a)\n'
                  'add("ANN","Ann_Interview","00:00:10:00","00:00:20:00",0,"First line here.")\n'
                  'add("BEA","Bea_Interview","00:01:00:00","00:01:10:00",1,"Bea speaks now.")\n'
                  'STRINGOUT = [("Ann_Interview","00:00:10:00"), ("Bea_Interview","00:01:00:00")]\n')
    (tmp_path / "as_spoken.json").write_text(json.dumps({"2": {"quote_head": "Well Bea talks"}}))
    rows = qc.load_plan(str(py), FPS)
    assert rows[0]["quote"] == "First line here." and rows[1]["quote"] == "Well Bea talks" and rows[1]["quote_end"] == "Bea speaks now."
    (tmp_path / "as_spoken.json").write_text(json.dumps({"9": {"quote_head": "no such bite"}}))
    try:
        qc.load_plan(str(py), FPS)
        assert False, "a bite number outside the paper cut must be refused"
    except ValueError:
        pass


# ───────── matching ─────────

def test_coarse_find_locates_both_ends_of_a_quote():
    lw = qc.line_words(SEGS)
    sh, th = qc.coarse_find(lw, "I love this city so much.", 0.0, True)
    st, tt = qc.coarse_find(lw, "I love this city so much.", 0.0, False)
    assert sh == 1.0 and abs(th - 12.6) < 0.01 and st == 1.0 and abs(tt - 15.0) < 0.01


def test_head_and_tail_match_pick_the_right_words():
    ws = _w(*TAPE)
    assert qc.tail_match("I love this city so much.", ws, 15.0) == (1.0, 11)
    assert qc.head_match("I love this city so much.", ws, 12.9) == (1.0, 6)
    sc, si, how = qc.find_head("Well, honestly, look, love this city so much.", ws, 12.9)     # extra words up front
    assert si is not None and 5 <= si <= 7


# ───────── out ─────────

def test_out_gets_air_but_stays_inside_the_pause():
    ws = _w((3.0, "that's"), (3.5, "it."), (5.2, "And"))
    end, pause, out = qc.place_out(ws, _db([(3.5, 5.0)]), 1)
    assert abs(end - 3.51) < 0.02 and abs(out - (end + qc.AIR_MAX)) < 1e-6          # long pause: the full air
    end, pause, out = qc.place_out(ws, _db([(3.5, 3.7)]), 1)
    assert out < 3.71 and abs(out - (end + 0.16)) < 0.02                            # short pause: capped inside it


def test_out_with_no_pause_never_reaches_into_the_next_word():
    ws = _w((3.0, "that's"), (3.5, "it"), (3.9, "and"))
    end, pause, out = qc.place_out(ws, _db([]), 1)
    assert pause == 0.0 and out <= 3.5 + 0.20


# ───────── in ─────────

FINE = [(2.0, 2.6), (3.30, 3.40), (4.0, 4.5)]


def test_in_keeps_the_paper_cuts_own_start_when_clean_and_within_two_seconds():
    t, act, kept = qc.place_in(4.5, FINE, 2.55)
    assert kept and t == 2.55 and "kept" in act


def test_in_takes_only_the_silence_before_the_quote_when_the_lead_in_is_over_two_seconds():
    t, act, kept = qc.place_in(4.5, FINE, 1.0)
    assert not kept and abs(t - 4.04) < 1e-6                      # head of the silence, no words before the quote


def test_in_ignores_a_paper_cut_start_that_is_mid_speech_or_in_a_blip():
    assert qc.place_in(4.5, FINE, 3.0)[2] is False                # mid-speech
    assert qc.place_in(4.5, FINE, 3.35)[2] is False               # a 0.1 s gap between words is not a clean pause
    assert abs(qc.place_in(4.5, FINE, None)[0] - 4.04) < 1e-6     # no timecode at all


def test_in_takes_at_most_two_seconds_of_air():
    assert abs(qc.place_in(4.5, [(1.0, 4.5)], None)[0] - 2.5) < 1e-6


def test_in_with_no_silence_before_the_word_starts_on_the_word():
    assert abs(qc.place_in(4.5, [], None)[0] - 4.38) < 1e-6
    t, act, kept = qc.place_in(4.5, [(2.0, 2.6)], None, db=_db([(2.0, 2.6)]))
    assert 4.3 <= t <= 4.5 and "no silence" in act


# ───────── gate ─────────

def _hear(table):
    return lambda t: table[int(round(t * FPS))]


def test_gate_steps_back_until_the_bite_ends_on_the_wanted_word():
    h = _hear({100: ["so", "much", "and"], 98: ["so", "much", "and"], 96: ["so", "much"]})
    assert qc.relisten(h, 100, ["so", "much"], FPS)[:3] == (96, "ok", -4)


def test_gate_moves_later_when_the_last_word_is_clipped():
    h = _hear({100: ["city", "so"], 102: ["city", "so", "much"]})
    assert qc.relisten(h, 100, ["so", "much"], FPS)[:3] == (102, "ok", 2)


def test_gate_never_trims_on_an_unconfirmed_guess():
    h = lambda t: ["so", "much", "and", "then"]
    out, st, shift, _ = qc.relisten(h, 100, ["so", "much"], FPS)
    assert (out, shift) == (100, 0) and st.startswith("unverified")


def _timed(table):
    return lambda t: [{"end": 0.3 * (i + 1), "text": w} for i, w in enumerate(table[int(round(t * FPS))])]


def test_start_gate_jumps_past_words_that_are_not_in_the_quote():
    h = _timed({100: ["you", "know", "its", "a"], 115: ["its", "a", "clique"]})       # "know" ends 0.6 s in = 15 frames
    assert qc.relisten_in(h, 100, ["its", "a", "clique"], FPS)[:3] == (115, "ok", 15)


def test_start_gate_steps_earlier_when_the_first_word_is_clipped():
    h = _timed({100: ["a", "clique", "of"], 96: ["its", "a", "clique"]})
    assert qc.relisten_in(h, 100, ["its", "a", "clique"], FPS)[:3] == (96, "ok", -4)


def test_start_gate_steps_back_when_a_jump_went_too_far():
    h = _timed({100: ["you", "know", "its", "a"], 115: ["a", "clique", "of"], 111: ["its", "a", "clique"]})
    assert qc.relisten_in(h, 100, ["its", "a", "clique"], FPS)[:3] == (111, "ok", 11)


def test_start_gate_finds_the_frame_between_clipped_and_one_word_too_many():
    h = _timed({100: ["definitely", "more"], 96: ["mean", "im", "definitely"], 98: ["im", "definitely", "more"]})
    assert qc.relisten_in(h, 100, ["im", "definitely", "more"], FPS)[:3] == (98, "ok", -2)


def test_start_gate_sees_the_quote_behind_a_near_miss_second_word():
    assert qc.start_index(["oftentimes", "people", "will", "write", "in"], ["people", "would", "write", "in"]) == 1


def test_start_gate_reads_contractions_as_the_same_start():
    assert qc.start_state(["i", "am", "passionate"], ["i'm", "passionate", "i'm"]) == "ok"
    assert qc.start_state(["a", "clique", "of"], ["its", "a", "clique"]) == "missing"


def test_start_gate_never_moves_on_an_unconfirmed_guess():
    out, st, shift, _ = qc.relisten_in(lambda t: [{"end": 0.3, "text": "something"}, {"end": 0.6, "text": "else"}], 100, ["its", "a", "clique"], FPS)
    assert (out, shift) == (100, 0) and st.startswith("unverified")


def test_gate_allows_one_sliver_word_at_a_join_but_not_two():
    h = _hear({100: ["change", "tomorrow", "i"]})
    assert qc.relisten(h, 100, ["change", "tomorrow"], FPS, tolerate=1)[:3] == (100, "ok", 0)
    h = _hear({100: ["change", "tomorrow", "i", "could"], 98: ["change", "tomorrow", "i"]})
    assert qc.relisten(h, 100, ["change", "tomorrow"], FPS, tolerate=1)[:3] == (98, "ok", -2)


def test_run_marks_an_ending_that_has_no_pause_after_it(tmp_path):
    media = tmp_path / "ann.wav"
    media.write_bytes(b"x")
    rows = [{"interview": "Ann", "quote": "I love this city so much.", "quote_end": "I love this city so much.", "in_s": 12.32, "out_s": 15.0}]
    L = FakeListener(quiet=[(12.0, 12.6), (17.3, 19.0)])              # no pause between "much." and "And"
    res = qc.cut_points(rows, {"Ann": {"media": str(media), "dur": 20.0}}, {"Ann": SEGS}, FPS, L)
    d = res["report"][0]
    assert d["tight_join"] and res["summary"]["endings_with_no_pause"] == [1] and d["out_f"] <= 15.3 * FPS
    assert res["markers"][-1] == {"frame": d["out_f"] - d["in_f"] - 1, "color": "White", "comment": "[BR OUT 001] no pause after the last word: trim by ear"}


def test_head_falls_back_to_the_start_of_the_spoken_sentence():
    ws = _w((1.0, "healing,"), (1.4, "so"), (1.6, "it's"), (1.8, "a"), (2.2, "part"), (2.4, "of"), (2.6, "my"), (2.9, "healing"), (3.3, "journey."))
    sc, si, how = qc.find_head("Honestly this whole showroom is part of my healing journey.", ws, 2.0)
    assert si == 1 and how.startswith("start of the spoken sentence")              # after the comma, not on "part"


# ───────── the run ─────────

def _run(rows, tmp_path, **kw):
    media = tmp_path / "ann.wav"
    media.write_bytes(b"x")
    L = FakeListener()
    return qc.cut_points(rows, {"Ann": {"media": str(media), "dur": 20.0}}, {"Ann": SEGS}, FPS, L, **kw), L


def test_run_places_in_out_marker_from_the_words(tmp_path):
    rows = [{"interview": "Ann", "quote": "I love this city so much.", "quote_end": "I love this city so much.",
             "in_s": 12.32, "out_s": 14.0, "speaker": "ANN"}]
    res, L = _run(rows, tmp_path)
    d = res["report"][0]
    assert res["problems"] == [] and d["verify"] == "ok" and d["in_kept"] is True
    assert d["in_f"] == 308                                        # the paper cut's in: in the pause, 0.3 s before
    assert 15.3 * FPS <= d["out_f"] <= 15.6 * FPS                  # "much." + air, though the paper cut said 14.0
    assert res["plan"] == [{"interview": "Ann", "in_f": 308, "len": d["out_f"] - 308, "label": "Ann@00:12"}]
    assert res["markers"] == [{"frame": d["onset_f"] - 308, "color": "Blue", "comment": "[BR IN 001] Ann: I love this city so much."}]
    assert 12.55 * FPS <= d["onset_f"] <= 12.7 * FPS


def test_run_with_loose_timecodes_starts_tight_and_still_ends_on_the_quote(tmp_path):
    rows = [{"interview": "Ann", "quote": "I love this city so much.", "quote_end": "I love this city so much.",
             "in_s": 10.0, "out_s": 17.0, "speaker": "ANN"}]          # the timecodes take in both neighbours
    res, _ = _run(rows, tmp_path)
    d = res["report"][0]
    assert d["in_kept"] is False and 12.0 * FPS <= d["in_f"] <= 12.1 * FPS and d["out_f"] <= 15.6 * FPS     # the silence after "no.", none of its words
    assert d["verify_in"] == "ok" and res["summary"]["starts_confirmed"] == 1 and res["summary"]["endings_confirmed"] == 1


def test_run_without_any_timecode_finds_the_quote_in_the_transcript(tmp_path):
    rows = [{"interview": "Ann", "quote": "And then we left.", "quote_end": "And then we left.", "in_s": None, "out_s": None}]
    res, _ = _run(rows, tmp_path)
    d = res["report"][0]
    assert res["problems"] == [] and 15.0 * FPS <= d["in_f"] <= 15.1 * FPS and d["out_f"] >= 17.3 * FPS


def test_run_reports_what_it_cannot_place_and_keeps_the_rest(tmp_path):
    rows = [{"interview": "Nobody", "quote": "x y z", "quote_end": "x y z", "in_s": 1.0, "out_s": 2.0},
            {"interview": "Ann", "quote": "Nothing like this was ever said at all.", "quote_end": "Nothing like this was ever said at all.",
             "in_s": None, "out_s": None},
            {"interview": "Ann", "quote": "I love this city so much.", "quote_end": "I love this city so much.", "in_s": 12.32, "out_s": 15.2}]
    res, _ = _run(rows, tmp_path)
    assert [p["bite"] for p in res["problems"]] == [1, 2] and len(res["plan"]) == 1
    assert res["markers"][0]["comment"].startswith("[BR IN 003]") and res["report"][2]["rec_in"] == 0


def test_interview_offset_carries_weak_matches():
    segs = [{"t_start": 100.0, "t_end": 102.0, "text": "alpha beta gamma delta epsilon zeta eta"},
            {"t_start": 110.0, "t_end": 112.0, "text": "one two three four five six seven"},
            {"t_start": 300.0, "t_end": 302.0, "text": "one two three four five six seven"}]
    rows = [{"interview": "A", "quote": "alpha beta gamma delta epsilon zeta eta", "quote_end": "alpha beta gamma delta epsilon zeta eta", "in_s": 40.0, "out_s": 42.0},
            {"interview": "A", "quote": "totally different words nobody ever said here", "quote_end": "totally different words nobody ever said here", "in_s": 50.0, "out_s": 52.0}]
    co = qc._coarse(rows, {"A": segs})
    assert co[0]["offset_s"] == 60.0 and abs(co[0]["th"] - 100.0) < 0.01          # this interview sits a minute late
    assert co[1]["wide_h"] and abs(co[1]["th"] - (50.0 + 60.0 + 4.0)) < 0.01       # so the weak bite listens there too


def test_run_start_gate_drops_a_filler_the_word_times_let_in(tmp_path):
    # the word clock says "I" starts right after the 12.0-12.6 pause, but "uh" is spoken there first
    tape = TAPE[:6] + [(12.75, "uh")] + TAPE[6:]
    media = tmp_path / "ann.wav"
    media.write_bytes(b"x")
    rows = [{"interview": "Ann", "quote": "Love this city so much.", "quote_end": "Love this city so much.", "in_s": 5.0, "out_s": 15.2}]
    res = qc.cut_points(rows, {"Ann": {"media": str(media), "dur": 20.0}}, {"Ann": SEGS}, FPS, FakeListener(tape))
    d = res["report"][0]
    assert d["verify_in"] == "ok" and d["verify_in_shift_f"] > 0 and "re-listen" in d["in_action"]
    assert d["in_f"] / FPS > 12.8                                   # past "uh" and "I", onto "love"


def test_stringout_turns_transcript_hits_into_quote_rows(monkeypatch):
    from avidmcp import papercutin as pci, pull
    hit = {"interview": "Ann_Interview", "t_start": 12.6, "t_end": 15.0, "text": "I love this city so much."}
    monkeypatch.setattr(pull, "search", lambda project, query, who, context_s=1.0, max_bites=40:
                        {"bites": [hit], "total": 1, "ranked": False, "interviews_searched": 1})
    seen = {}
    monkeypatch.setattr(pci, "plan", lambda project, rows=None, kind=None, extra=None, **k: seen.update(rows=rows, kind=kind) or {"ok": True})
    out = pci.stringout("Show", "city", who="ann")
    assert seen["kind"] == "stringout" and out["query"] == "city" and out["found"] == 1
    assert seen["rows"] == [{"interview": "Ann_Interview", "quote": hit["text"], "quote_end": hit["text"], "in_s": 12.6, "out_s": 15.0, "speaker": "ann"}]


def test_stringout_with_no_hits_says_so(monkeypatch):
    from avidmcp import papercutin as pci, pull
    monkeypatch.setattr(pull, "search", lambda *a, **k: {"bites": [], "total": 0, "ranked": False, "interviews_searched": 3})
    out = pci.stringout("Show", "nothing")
    assert out["ok"] is False and "no bites" in out["refused"]
