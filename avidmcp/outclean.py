"""Out-point cleaning for paper_cut_in (Phase 4).

A paper cut's out times come from line-level transcript times, so an out can land inside a word or in the
middle of a sentence. For every bite this looks at the SOURCE AUDIO around the planned out:
  1. pauses  = quiet runs in the audio. The only thing trusted for exact frames.
  2. words   = a whisper.cpp pass over the same window with DTW token times (word END times, about +/-0.15 s).
               Trusted for word order and rough position only.
  3. sentence ends = terminal punctuation from whisper, plus the punctuation of the existing line-level
               transcript carried onto the timed words by text alignment.
Rule (the editor, 2026-11-19, after hearing the first pass cut sentences short): an out only ever moves LATER.
The sentence being ended plays out whole with a handle of air after it; a few frames of the next sentence are
acceptable, a clipped wanted sentence is not. No sentence end in reach -> the next break in speech, FLAGGED.
Only `len` changes; in points are never touched. Returns a new plan plus one report row per bite.
"""
from __future__ import annotations
import difflib, json, os, re, subprocess, tempfile, wave
import numpy as np

SR = 16000
HOP = 0.01
PRE, POST = 12.0, 7.0
TERM = (".", "?", "!")


def _wav(media, t0, dur, path):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", f"{t0:.3f}", "-t", f"{dur:.3f}", "-i", media,
                    "-map", "0:a:0", "-ac", "1", "-ar", str(SR), "-c:a", "pcm_s16le", path], check=True, timeout=180)
    with wave.open(path) as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0


def _env_db(x):
    n = int(SR * HOP); w = 2 * n
    k = (len(x) - w) // n + 1
    if k <= 0:
        return np.zeros(0)
    idx = np.arange(k)[:, None] * n + np.arange(w)[None, :]
    return 20 * np.log10(np.sqrt((x[idx] ** 2).mean(axis=1) + 1e-12))


def levels(db):
    speech, floor = float(np.percentile(db, 90)), float(np.percentile(db, 5))
    thr = min(max(floor + 6.0, speech - 25.0), speech - 10.0)
    return {"speech_db": round(speech, 1), "floor_db": round(floor, 1), "thr_db": round(thr, 1)}


def pauses(db, thr, min_len):
    """[(start, end)] in seconds of runs quieter than thr and at least min_len long."""
    quiet = db < thr
    runs, i = [], 0
    while i < len(quiet):
        if quiet[i]:
            j = i
            while j < len(quiet) and quiet[j]:
                j += 1
            if (j - i) * HOP >= min_len - 1e-9:
                runs.append((i * HOP + HOP, j * HOP + HOP))
            i = j
        else:
            i += 1
    return runs


def _is_term(t):
    return t.rstrip("\"'”’)]").endswith(TERM)


def _norm(t):
    return re.sub(r"[^a-z0-9']", "", t.lower())


def words(wav_path, cli, model, dtw):
    """[{end, text}] one per word. end = DTW time of the word's last LETTER token (seconds in the window);
    punctuation tokens are glued on for their text only, because DTW parks them at the far side of a pause."""
    base = wav_path[:-4]
    subprocess.run([cli, "-m", model, "-f", wav_path, "-l", "en", "-dtw", dtw, "-nfa", "-ojf", "-of", base, "-np"],
                   check=True, capture_output=True, timeout=600)
    out = []
    for s in json.load(open(base + ".json"))["transcription"]:
        for t in s.get("tokens", []):
            tx = t["text"]
            if tx.startswith(("[_", "<|")) or not tx.strip():
                continue
            e = t.get("t_dtw", -1) / 100.0
            alnum = any(c.isalnum() for c in tx)
            if out and (not tx.startswith(" ") or not alnum):
                out[-1]["text"] += tx.strip()
                if alnum and e >= 0:
                    out[-1]["end"] = max(out[-1]["end"], e)
            elif alnum:
                out.append({"end": e, "text": tx.strip()})
    return [w for w in out if w["end"] >= 0 and _norm(w["text"])]


def carry_punctuation(ws, lines):
    """Mark words as sentence-final where the line-level transcript ends a sentence at the aligned word."""
    lw = [x for l in lines for x in l.split()]
    if not lw or sum(_is_term(x) for x in lw) == 0:
        return 0
    a, b = [_norm(x) for x in lw], [_norm(w["text"]) for w in ws]
    n = 0
    for blk in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks():
        for i in range(blk.size):
            if _is_term(lw[blk.a + i]) and not ws[blk.b + i]["term"]:
                ws[blk.b + i]["term"] = True; ws[blk.b + i]["src"] = "transcript"; n += 1
    return n


def audible_ends(ws, fine, wend):
    """For each word: (audible end, the pause right after it or None). A pause belongs to the last word whose
    DTW end falls before the pause is over, provided the pause starts within reach of that end."""
    out = [(w["end"], None) for w in ws]
    for a, b in fine:
        if b - a < 0.08:
            continue
        k = max((i for i, w in enumerate(ws) if w["end"] < b - 0.03), default=None)
        if k is None or not (ws[k]["end"] - 0.35 <= a <= ws[k]["end"] + 0.45):
            continue
        if out[k][1] is None or (b - a) > (out[k][1][1] - out[k][1][0]):
            out[k] = (a, (a, b))
    return out


def decide(rel, ws, db, lv, wend, max_extend=5.0, near_ahead=1.5, near_behind=1.0, handle=0.48, short_handle=0.32,
           tight_handle=0.40, break_reach=2.0):
    """rel = planned out (seconds, window time). Returns (new_rel, action, flag, words_over).

    Rule v2 (the editor, 2026-11-19): an out may only move LATER. The sentence being ended must play out whole, with
    air after it; running a few frames into the next sentence is fine, clipping the wanted one is not.
      A  the sentence in progress ends within `near_ahead` s        -> its end + handle
      B  else a sentence ended within `near_behind` s before the out -> keep the out (top up the handle)
      C  else the sentence in progress ends within `max_extend` s    -> its end + handle
      D  else no sentence end known: a break in speech within `break_reach` s + handle, else the word is
         finished; flagged either way
    An out that already sits in the pause right after a sentence only gets its handle topped up.
    """
    fine = pauses(db, lv["thr_db"], 0.06)
    big = [p for p in fine if p[1] - p[0] >= 0.12]
    sm = np.convolve(db, np.ones(5) / 5, mode="same") if len(db) else db
    ae = audible_ends(ws, fine, wend)

    def end_of(k):
        """(audible end of word k, handle to add, tight?)"""
        end, p = ae[k]
        if p:
            return p[0], (handle if p[1] - p[0] >= 0.40 else short_handle), False
        i0, i1 = max(0, int((end - 0.15) / HOP)), min(len(sm), int((end + 0.15) / HOP) + 1)
        est = (i0 + int(np.argmin(sm[i0:i1]))) * HOP + HOP if i1 > i0 else end
        return est, tight_handle, True

    def over(t):
        return sum(1 for e, _ in ae if e <= t + 0.08)

    def place(k, why_tight="tight: no pause after the sentence, a few frames of the next word are in"):
        end, h, tight = end_of(k)
        c = min(max(rel, end + h), wend)
        fl = why_tight if tight else ""
        if c - rel < 0.02:
            return rel, "clean", fl, max(over(rel), k + 1)
        return c, ("handle added after the sentence" if end <= rel + 0.02 else "extended to the sentence end"), fl, max(over(c), k + 1)

    nb = over(rel)                                            # words that are finished by the planned out
    if nb and ws[nb - 1]["term"]:
        end, p = ae[nb - 1]
        in_pause = any(a - 0.02 <= rel <= b + 0.02 for a, b in big)
        if in_pause or rel <= (p[1] + 0.05 if p else end + 0.10):   # out sits right after a sentence: nothing new begun
            return place(nb - 1)
    terms = [k for k, w in enumerate(ws) if w["term"]]
    cur = next((k for k in terms if k >= nb), None)           # the sentence in progress at the planned out
    prev = next((k for k in reversed(terms) if k < nb), None)
    ahead = end_of(cur)[0] - rel if cur is not None else None
    if cur is not None and ahead <= near_ahead:
        return place(cur)
    if prev is not None and rel - end_of(prev)[0] <= near_behind:
        return rel, "clean", "", nb                           # already past the sentence; the overlap is allowed
    if cur is not None and ahead <= max_extend:
        c, act, fl, ko = place(cur)
        return c, act, (fl or ("check: long extension to finish the sentence" if ahead > 3.0 else "")), ko
    why = "no sentence end within %.0f s" % max_extend
    brk = next((p for p in fine if p[1] - p[0] >= 0.30 and p[0] >= rel - 0.25 and p[0] - rel <= break_reach), None)
    if brk:
        c = min(max(rel, brk[0] + (handle if brk[1] - brk[0] >= 0.40 else short_handle)), wend)
        if c - rel < 0.02:
            return rel, "kept (already in a pause)", "check: " + why, nb
        return c, "extended to the next break in speech", "check: " + why, over(c)
    here = next((p for p in big if p[0] - 0.02 <= rel <= p[1] + 0.02), None)
    if here:
        return rel, "kept (already in a pause)", "check: " + why, nb
    if nb < len(ws):
        end, h, _ = end_of(nb)
        c = min(max(rel, end + h), wend)
        return c, "finished the word", "check: " + why, over(c)
    return rel, "kept", "check: " + why, nb


def clean(plan, media_map, fps=25.0, cli="whisper-cli", model=None, dtw="small.en", transcript_dir=None,
          max_extend=5.0, cache_dir=None, log=print):
    """plan rows {interview,in_f,len,label}; media_map {interview: {"media": path, "dur": seconds}}."""
    new, report, tcache = [], [], {}
    if cache_dir:
        os.makedirs(cache_dir, exist_ok=True)

    def tlines(name, a, b):
        if not transcript_dir:
            return []
        if name not in tcache:
            p = os.path.join(transcript_dir, f"{name}-transcript.timing.jsonl")
            tcache[name] = [json.loads(l) for l in open(p)] if os.path.exists(p) else []
        return [s["text"] for s in tcache[name] if s["t_end"] > a and s["t_start"] < b]

    with tempfile.TemporaryDirectory(prefix="br-outclean-") as td:
        for n, r in enumerate(plan, 1):
            mm = media_map.get(r["interview"]) or {}
            row = {"bite": n, "interview": r["interview"], "in_f": r["in_f"], "old_len": r["len"]}
            if not mm.get("media") or not os.path.exists(mm["media"]):
                new.append(dict(r)); report.append({**row, "new_len": r["len"], "moved_f": 0, "action": "kept", "flag": "no source audio"})
                continue
            T = (r["in_f"] + r["len"]) / fps
            t0 = max(0.0, T - PRE)
            dur = min(T + POST, mm.get("dur") or 1e9) - t0
            wavp = os.path.join(td, f"b{n:03d}.wav")
            cp = os.path.join(cache_dir, f"b{n:03d}_{r['interview']}_{r['in_f']}_{r['len']}.json") if cache_dir else None
            if cp and os.path.exists(cp):
                c = json.load(open(cp)); db, ws = np.array(c["db"], dtype=np.float32), c["words"]
            else:
                db = _env_db(_wav(mm["media"], t0, dur, wavp))
                ws = words(wavp, cli, model, dtw)
                if cp:
                    json.dump({"db": [round(float(v), 2) for v in db], "words": ws}, open(cp, "w"))
            for w in ws:
                w["term"] = _is_term(w["text"]); w["src"] = "whisper" if w["term"] else ""
            lv = levels(db)
            carried = carry_punctuation(ws, tlines(r["interview"], t0, t0 + dur))
            rel = T - t0
            new_rel, action, flag, k_over = decide(rel, ws, db, lv, dur, max_extend=max_extend)
            out_f = int(round((t0 + new_rel) * fps))
            if mm.get("dur"):
                out_f = min(out_f, int(mm["dur"] * fps))
            out_f = max(r["in_f"] + r["len"], out_f)          # never shorter than the paper cut asked for
            nl = out_f - r["in_f"]
            chk = out_f / fps - t0
            fine = pauses(db, lv["thr_db"], 0.06)
            inp = lambda t: any(a - 0.02 <= t <= b + 0.02 for a, b in fine)
            if nl == r["len"] and not action.startswith(("clean", "kept")):
                action = "clean"
            new.append({**r, "len": nl})
            report.append({**row, "new_len": nl, "moved_f": nl - r["len"], "action": action, "flag": flag,
                           "old_out_in_pause": inp(rel), "new_out_in_pause": inp(chk),
                           "ends_on": " ".join(w["text"] for w in ws[:k_over])[-70:],
                           "next_words": " ".join(w["text"] for w in ws[k_over:])[:40],
                           "sentence_marks": sum(w["term"] for w in ws), "from_transcript": carried, **lv})
            log(f"{n:3d} {r['interview']:22s} {nl - r['len']:+4d} f  {action}  {flag}")
    return new, report
