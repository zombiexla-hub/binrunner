"""quotecut: in and out points for paper-cut bites, placed from the QUOTED WORDS (Phase 4).

Why: a paper cut's timecodes are loose. They are snapped to transcript line boundaries, and a whole interview
can sit a minute off once its media changes. Its quotes are exact. So the timecodes are only hints for where
to listen; the cut points come from the words.

Per bite:
  1. coarse  the quote's first and last words are searched in the line-level transcript, near the hint. An
             interview whose good matches agree on an offset lends that offset to its weak matches.
  2. fine    whisper.cpp with DTW word times over a window around each end. The frame comes from the measured
             pauses in the source audio (DTW alone is only good to about +/-0.2 s).
  3. out     audible end of the last quoted word + air, capped INSIDE the pause that follows (max 0.48 s).
             With no pause: one frame past the level dip between the two words. That join is only good to
             about +/-2 frames (neither the level nor whisper resolves it finer), so it gets its own marker.
  4. in      the paper cut's own in is kept when it gives at most `max_lead` s of lead-in AND sits in a pause
             (a lead-in that starts clean). Otherwise the bite starts at the head of the silence right before
             its first quoted word (at most `max_lead` s of air; no words from before the quote).
  5. gate    re-listen, both ends: the last 5 s before the out are transcribed again and must END on the last
             quoted word (more words follow -> the out steps back 2 frames and is checked again); the first
             4 s after the in must BEGIN on the first quoted word (other words first -> the in steps later).
  6. marker  one Blue "cut in here" marker per bite, on its first quoted word; one White marker on the last
             frame of each ending that has no pause after it (trim by ear).

A plan row: {"interview", "quote", "quote_end", "in_s", "out_s", "speaker"}; in_s/out_s are optional hints.
Nothing here touches Avid or a bin: the result is a frame plan for papercut.build plus a report.
"""
from __future__ import annotations
import ast, difflib, hashlib, json, os, re, statistics, subprocess, tempfile
from concurrent.futures import ThreadPoolExecutor
import numpy as np
from . import outclean as oc

MAX_LEAD = 2.0          # seconds of lead-in a bite may carry before its first quoted word
AIR_MAX = 0.48          # most air left after the last quoted word
CLEAN_PAUSE = 0.15      # a pause at least this long counts as a clean place to start a lead-in
TIGHT_IN = 0.16         # a tight in sits this far before the first quoted word (inside the pause)
JOIN_AIR = 0.04         # an ending with no pause after it is cut this far past the level dip (1 frame at 25)
N_WORDS = 7             # words of the quote used to find each end


def norm(t):
    return re.sub(r"[^a-z0-9']", "", t.lower())


def _sim(a, b):
    return difflib.SequenceMatcher(None, a, b).ratio()


def tc_s(tc, fps):
    h, m, s, f = (int(x) for x in re.split(r"[:;]", str(tc).strip()))
    return (h * 60 + m) * 60 + s + f / fps


# ───────────────────────────── plan in ─────────────────────────────

def _selects_py(path):
    """Paper cut data file: add(speaker, clip, in, out, beat, quote[, note]) calls and
    STRINGOUT = [(clip, in), ...]. Parsed with ast; the file is never executed."""
    sel, order = [], None
    for node in ast.parse(open(path).read()).body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call) and getattr(node.value.func, "id", "") == "add":
            a = [ast.literal_eval(x) for x in node.value.args]
            sel.append({"speaker": a[0], "interview": a[1], "in": a[2], "out": a[3], "quote": a[5]})
        elif isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "STRINGOUT":
            order = ast.literal_eval(node.value)
    return sel, order


def load_plan(path, fps=25.0, tsv=None):
    """Rows for cut_points from (a) a .json list of {interview, quote, [quote_end], [in], [out], [speaker]}
    (in/out = timecode strings, or in_s/out_s seconds), or (b) a paper cut data .py (see _selects_py) with an
    optional string-out .tsv beside it (interview, in, out per line: the snapped times actually planned).
    A paper cut often rewords the first line. `quote_head` gives the words as spoken, and the bite starts on
    them: a key on a .json row, or for a .py paper cut a file `as_spoken.json` beside it,
    {"<bite number>": {"quote_head": "..."}}."""
    if path.lower().endswith(".json"):
        rows = []
        for r in json.load(open(path)):
            t = lambda k: r[k + "_s"] if r.get(k + "_s") is not None else (tc_s(r[k], fps) if r.get(k) else None)
            rows.append({"interview": r["interview"], "quote": r.get("quote_head") or r["quote"],
                         "quote_end": r.get("quote_end") or r["quote"],
                         "in_s": t("in"), "out_s": t("out"), "speaker": r.get("speaker", "")})
        return rows
    sel, order = _selects_py(path)
    if not order:
        raise ValueError("no STRINGOUT list in " + os.path.basename(path))
    if tsv is None:
        cand = os.path.join(os.path.dirname(path), "stringout_plan.tsv")
        tsv = cand if os.path.exists(cand) else None
    lines = [l.rstrip("\n").split("\t") for l in open(tsv) if l.strip()] if tsv else None
    if lines is not None and (len(lines) != len(order) or any(l[0] != o[0] for l, o in zip(lines, order))):
        raise ValueError("string-out tsv and STRINGOUT do not list the same bites")
    key = {(s["interview"], s["in"]): s for s in sel}
    rows = []
    for n, (clip, i) in enumerate(order):
        first = key.get((clip, i))
        if first is None:
            raise ValueError(f"string-out row {n + 1} ({clip} {i}) has no select with a quote")
        in_s = tc_s(lines[n][1], fps) if lines else tc_s(i, fps)
        out_s = tc_s(lines[n][2], fps) if lines else tc_s(first["out"], fps)
        rows.append({"interview": clip, "quote": first["quote"], "quote_end": first["quote"], "in_s": in_s,
                     "out_s": out_s, "speaker": first["speaker"]})
    spoken = os.path.join(os.path.dirname(path), "as_spoken.json")
    if os.path.exists(spoken):
        for k, v in json.load(open(spoken)).items():
            if not (k.isdigit() and 1 <= int(k) <= len(rows)) or not (v.get("quote_head") or "").strip():
                raise ValueError(f"as_spoken.json: bite {k!r} is not a bite of this paper cut, or has no quote_head")
            rows[int(k) - 1]["quote"] = v["quote_head"]
    return rows


# ───────────────────────────── matching ─────────────────────────────

def line_words(segs):
    """[(start, end, word)] from line-level transcript segments, times spread evenly inside each line."""
    out = []
    for s in segs:
        ws = s["text"].split()
        d = (s["t_end"] - s["t_start"]) / max(1, len(ws))
        out += [(s["t_start"] + d * i, s["t_start"] + d * (i + 1), norm(w)) for i, w in enumerate(ws)]
    return [x for x in out if x[2]]


def coarse_find(words, quote, near, head):
    """(score, time) of the quote's first (head) or last words in line_words; ties go to the one nearest `near`."""
    tw = [norm(x) for x in quote.split() if norm(x)]
    tw = tw[:N_WORDS] if head else tw[-N_WORDS:]
    tj, tset, best = " ".join(tw), set(tw), None
    for k in range(len(words)):
        seg0 = words[k:k + len(tw) + 3] if head else words[max(0, k - len(tw) - 2):k + 1]
        if len(tset & {x[2] for x in seg0}) < max(2, len(tset) // 2):
            continue
        for L in range(len(tw), len(tw) + 4):
            seg = words[k:k + L] if head else words[max(0, k - L + 1):k + 1]
            if len(seg) < len(tw):
                continue
            sc = _sim(tj, " ".join(x[2] for x in seg))
            t = seg[0][0] if head else seg[-1][1]
            kk = (round(sc, 2), -abs(t - near))
            if best is None or kk > best[0]:
                best = (kk, t)
    return (best[0][0], best[1]) if best else (0.0, None)


def tail_match(target, words, rel):
    """(score, index) of the word that ends `target` among whisper words [{end, text}]."""
    tw = [norm(x) for x in target.split() if norm(x)][-N_WORDS:]
    tj, best = " ".join(tw), None
    W = [norm(w["text"]) for w in words]
    for e in range(len(W)):
        if not W[e]:
            continue
        for L in range(len(tw), len(tw) + 5):
            a = e - L + 1
            if a < 0:
                break
            sc = _sim(tj, " ".join(x for x in W[a:e + 1] if x))
            if _sim(tw[-1], W[e]) < 0.6:
                sc *= 0.8
            kk = (round(sc, 2), -abs(words[e]["end"] - rel))
            if best is None or kk > best[0]:
                best = (kk, e)
    return (best[0][0], best[1]) if best else (0.0, None)


def head_match(target, words, rel):
    """(score, index) of the word that starts `target` among whisper words."""
    tw = [norm(x) for x in target.split() if norm(x)][:N_WORDS]
    tj, best = " ".join(tw), None
    W = [norm(w["text"]) for w in words]
    for s in range(len(W)):
        for L in range(len(tw), len(tw) + 5):
            seg = [x for x in W[s:s + L] if x]
            if len(seg) < len(tw) - 1:
                continue
            sc = _sim(tj, " ".join(seg))
            if _sim(tw[0], W[s]) < 0.6:
                sc *= 0.8
            kk = (round(sc, 2), -abs(words[s]["end"] - rel))
            if best is None or kk > best[0]:
                best = (kk, s)
    return (best[0][0], best[1]) if best else (0.0, None)


def find_head(quote, ws, rel, trusted=False):
    """(score, index, how) of the quote's first word among whisper words. Order: the first words as written;
    then the quote minus its first three words, walked back to the first word (spoken lines carry extra words
    near their start); then, when `trusted` (the transcript search already placed this quote here), a looser
    match of either kind within 4 s of `rel`."""
    near = lambda i: abs(ws[i]["end"] - rel) <= 4.0
    sc, si = head_match(quote, ws, rel)
    if si is not None and sc >= 0.6:
        return sc, si, "first words"
    sc2, s2 = head_match(" ".join(quote.split()[3:]), ws, rel)
    if s2 is not None and (sc2 >= 0.6 or (trusted and sc2 >= 0.5 and near(s2))):
        w0 = norm(quote.split()[0])
        back = [k for k in range(max(0, s2 - 10), s2) if _sim(w0, norm(ws[k]["text"])) >= 0.75]
        if back:
            return sc2, back[-1], "first words (after extra spoken words)"
        for k in range(s2 - 1, max(-1, s2 - 7), -1):          # the first words are said differently: back to the clause start
            if ws[k]["text"].rstrip("\"'”’)").endswith((",", ".", "?", "!", ";", ":")):
                return sc2, k + 1, "start of the spoken sentence (its first words differ from the paper cut)"
        return sc2, s2, "first words (after extra spoken words)"
    if trusted and si is not None and sc >= 0.5 and near(si):
        return sc, si, "first words (loose)"
    return max(sc, sc2), None, ""


# ───────────────────────────── cut rules ─────────────────────────────

def _pauses(db, min_len=0.06):
    return [q for q in oc.pauses(db, oc.levels(db)["thr_db"], 0.06) if q[1] - q[0] >= min_len - 1e-9]


def _dip(db, t, before=0.20, after=0.08):
    """Time of the quietest moment in [t - before, t + after] (smoothed level), or None outside the window."""
    sm = np.convolve(db, np.ones(5) / 5, mode="same") if len(db) else db
    i0, i1 = max(0, int((t - before) / oc.HOP)), min(len(sm), int((t + after) / oc.HOP) + 1)
    return (i0 + int(np.argmin(sm[i0:i1]))) * oc.HOP + oc.HOP if i1 > i0 else None


def place_out(ws, db, e):
    """(audible end of word e, pause after it, out), window seconds. Out = end + air that stays inside the
    pause; with no pause, one frame past the level dip between the two words (a join: good to about +/-2 frames)."""
    end, pz = oc.audible_ends(ws, _pauses(db), len(db) * oc.HOP)[e]
    if pz:
        return end, round(pz[1] - pz[0], 2), end + min(AIR_MAX, max(0.04, (pz[1] - pz[0]) - 0.04))
    sm = np.convolve(db, np.ones(5) / 5, mode="same")
    i0, i1 = max(0, int((end - 0.15) / oc.HOP)), min(len(sm), int((end + 0.15) / oc.HOP) + 1)
    dip = (i0 + int(np.argmin(sm[i0:i1]))) * oc.HOP + oc.HOP if i1 > i0 else end
    return dip, 0.0, dip + JOIN_AIR


def head_onset(ws, db, si):
    """(speech onset of word si, tight?, pauses). Onset = end of the pause before the word; tight = no pause."""
    fine = _pauses(db, 0.08)
    prev_end = ws[si - 1]["end"] if si else 0.0
    cand = [q for q in fine if prev_end - 0.4 <= q[1] <= ws[si]["end"]]
    if cand:
        return max(cand, key=lambda q: q[1])[1], False, fine
    return prev_end, True, fine


def place_in(onset, fine, hint, max_lead=MAX_LEAD, db=None):
    """(in, action, kept?), window seconds.
      1. The paper cut's own in (`hint`) stays when it is at most max_lead s before the first quoted word and
         sits in a clean pause: a lead-in that starts clean.
      2. Otherwise the bite starts at the head of the silence right before its first quoted word, with at most
         max_lead s of that silence. No words from before the quote come in.
      3. No silence there: at the level dip between the previous word and the first quoted word."""
    if hint is not None and -0.02 <= onset - hint <= max_lead + 0.04:
        for a, b in fine:
            if b - a >= CLEAN_PAUSE and a - 0.04 <= hint <= b + 0.20:
                t = max(a, min(hint, b - 0.04))
                if onset - t <= max_lead + 0.04:
                    return max(0.0, t), "kept the planned in: it starts on a pause, %.1f s before the quote" % (onset - t), True
    adj = [q for q in fine if abs(q[1] - onset) <= 0.05]
    if adj:
        a, b = adj[-1]
        t = max(a + (0.04 if b - a >= 0.2 else 0.0), onset - max_lead)
        return max(0.0, t), "starts in the silence before the first quoted word (%.1f s of air)" % (onset - t), False
    t = onset - 0.12
    if db is not None and len(db):
        sm = np.convolve(db, np.ones(5) / 5, mode="same")
        i0, i1 = max(0, int((onset - 0.15) / oc.HOP)), min(len(sm), int((onset + 0.15) / oc.HOP) + 1)
        if i1 > i0:
            t = (i0 + int(np.argmin(sm[i0:i1]))) * oc.HOP + oc.HOP - 0.04
    return max(0.0, t), "starts right on the first quoted word (no silence before it)", False


def gate_state(heard, want, tolerate=0):
    """'ok' = ends on the wanted word; 'extra' = the wanted word is there but more follows; else 'missing'.
    `tolerate` = how many words after it still count as ok (whisper names the next word from its first sliver
    when two words run together, so a join is allowed one)."""
    if not heard or not want:
        return "missing"
    if _sim(heard[-1], want[-1]) >= 0.75:
        return "ok"
    for back in (2, 3, 4):
        if len(heard) >= back and _sim(heard[-back], want[-1]) >= 0.75:
            return "ok" if back - 1 <= tolerate else "extra"
    return "missing"


def relisten(hear, out_f, want, fps=25.0, step=2, max_back=8, max_fwd=4, tolerate=0):
    """Re-listen gate. hear(t) -> normalised words of the 5 s that end at t seconds.
    Returns (out_f, 'ok' | 'unverified:<first state>', shift in frames, last words heard)."""
    h = hear(out_f / fps)
    st = first = gate_state(h, want, tolerate)
    shift = 0
    while st == "extra" and shift > -max_back * step:
        shift -= step
        h = hear((out_f + shift) / fps)
        st = gate_state(h, want, tolerate)
    if first == "missing":
        for k in range(1, max_fwd + 1):
            h2 = hear((out_f + k * step) / fps)
            s2 = gate_state(h2, want, tolerate)
            if s2 == "ok":
                shift, st, h = k * step, "ok", h2
                break
            if s2 == "extra":
                break
    if st != "ok":                      # never trim on an unconfirmed guess: the out stays, the bite is flagged
        shift = 0
    return out_f + shift, ("ok" if st == "ok" else "unverified:" + first), shift, " ".join(h[-6:])


def start_index(heard, want):
    """Where the first quoted word sits in what was heard: 0 = the cut starts on it, k > 0 = k other words come
    first, None = it is not at the start at all (clipped, or a different line)."""
    if not heard or not want:
        return None
    if _sim(heard[0], want[0]) >= 0.75:
        return 0
    glue = lambda ws: "".join(ws[:3]).replace("'", "")          # "i am passionate" is "i'm passionate"
    if heard[0][:1] == want[0][:1] and _sim(glue(heard), glue(want)) >= 0.8:
        return 0
    for k in (1, 2, 3, 4):
        if len(heard) > k and _sim(heard[k], want[0]) >= 0.75:
            if len(want) < 2 or len(heard) <= k + 1 or _sim(heard[k + 1], want[1]) >= 0.6:
                return k
            if len(want) > 2 and len(heard) > k + 2 and _sim(heard[k + 2], want[2]) >= 0.75:
                return k
    return None


def start_state(heard, want):
    k = start_index(heard, want)
    return "missing" if k is None else "ok" if k == 0 else "extra"


def relisten_in(hear, in_f, want, fps=25.0, max_jumps=4, step=4, max_back=3):
    """Re-listen gate for the start. hear(t) -> [{end, text}]: the words of the 4 s that start at t seconds, with
    each word's end counted from t. A start with other words before the first quoted word jumps to just after
    them and listens again; a clipped start steps earlier. Never moves on an unconfirmed guess.
    Returns (in_f, 'ok' | 'unverified:<first state>', shift in frames, first words heard)."""
    def listen(f):
        ws = [w for w in hear(max(0.0, f / fps)) if norm(w["text"])]
        return ws, start_index([norm(w["text"]) for w in ws], want)
    f = in_f
    ws, k = listen(f)
    first = "missing" if k is None else "ok" if k == 0 else "extra"
    jumps = 0
    while k and jumps < max_jumps:
        f += max(2, int(round(ws[k - 1]["end"] * fps)))
        jumps += 1
        ws, k = listen(f)
    if k is None:                                             # clipped from the start, or a jump went a little too far
        for b in range(1, max_back + 1):
            ws2, k2 = listen(f - b * step)
            if k2 == 0:
                f, ws, k = f - b * step, ws2, 0
                break
            if k2:                                            # one word too many now: the start is between the two tries
                ws3, k3 = listen(f - b * step + step // 2)
                if k3 == 0:
                    f, ws, k = f - b * step + step // 2, ws3, 0
                break
    if k != 0:
        f = in_f
    return f, ("ok" if k == 0 else "unverified:" + first), f - in_f, " ".join(w["text"] for w in ws[:6])


# ───────────────────────────── listening ─────────────────────────────

class Listener:
    """The source audio, as whisper.cpp hears it. window() = level envelope + DTW-timed words for a stretch;
    hear() = plain words of the 5 s before a time (the gate). Both cached on disk when cache_dir is set."""

    def __init__(self, cli="whisper-cli", model=None, dtw=None, language="en", cache_dir=None):
        self.cli, self.model, self.language, self.cache = cli, model, language, cache_dir
        base = os.path.basename(model or "").lower().removeprefix("ggml-").removesuffix(".bin")
        self.dtw = dtw or base.split("-q")[0].replace("-", ".")
        if cache_dir:
            os.makedirs(cache_dir, exist_ok=True)

    def _cp(self, kind, media, *parts):
        if not self.cache:
            return None
        k = hashlib.sha1(("|".join([media, str(os.path.getsize(media)), self.model or ""] + [str(p) for p in parts])).encode()).hexdigest()[:20]
        return os.path.join(self.cache, f"{kind}_{k}.json")

    def window(self, media, t0, dur):
        cp = self._cp("w", media, round(t0, 2), round(dur, 2))
        if cp and os.path.exists(cp):
            c = json.load(open(cp))
            return np.array(c["db"], dtype=np.float32), c["words"]
        with tempfile.TemporaryDirectory(prefix="br-quotecut-") as td:
            wav = os.path.join(td, "a.wav")
            db = oc._env_db(oc._wav(media, t0, dur, wav))
            ws = oc.words(wav, self.cli, self.model, self.dtw)
        if cp:
            json.dump({"db": [round(float(v), 2) for v in db], "words": ws}, open(cp, "w"))
        return db, ws

    def hear(self, media, t_end, span=5.0):
        return self._plain("h", media, max(0.0, t_end - span), min(span, t_end))

    def hear_start(self, media, t_start, span=4.0):
        """[{end, text}] for the `span` s that start at t_start; end = seconds after t_start (DTW)."""
        cp = self._cp("sw", media, round(t_start, 3), span)
        if cp and os.path.exists(cp):
            return json.load(open(cp))
        with tempfile.TemporaryDirectory(prefix="br-quotecut-") as td:
            wav = os.path.join(td, "a.wav")
            oc._wav(media, t_start, span, wav)
            ws = oc.words(wav, self.cli, self.model, self.dtw)
        if cp:
            json.dump(ws, open(cp, "w"))
        return ws

    def _plain(self, kind, media, t0, dur):
        cp = self._cp(kind, media, round(t0, 3), round(dur, 3))
        if cp and os.path.exists(cp):
            return json.load(open(cp))
        with tempfile.TemporaryDirectory(prefix="br-quotecut-") as td:
            wav = os.path.join(td, "a.wav")
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", f"{t0:.3f}", "-t",
                            f"{dur:.3f}", "-i", media, "-map", "0:a:0", "-ac", "1", "-ar", "16000",
                            "-c:a", "pcm_s16le", wav], check=True, timeout=120)
            subprocess.run([self.cli, "-m", self.model, "-f", wav, "-l", self.language, "-otxt", "-of", wav[:-4], "-np"],
                           capture_output=True, timeout=300)
            try:
                out = [x for x in (norm(t) for t in open(wav[:-4] + ".txt").read().split()) if x]
            except OSError:
                out = []
        if cp:
            json.dump(out, open(cp, "w"))
        return out


# ───────────────────────────── the run ─────────────────────────────

def _coarse(rows, transcripts):
    """Where to listen for each bite's first and last words (source seconds), from the line-level transcript."""
    lw, raw = {}, []
    for r in rows:
        name = r["interview"]
        if name not in lw:
            lw[name] = line_words(transcripts.get(name) or [])
        w, hin, hout = lw[name], r.get("in_s"), r.get("out_s")
        hs, ht = coarse_find(w, r["quote"], hin if hin is not None else 0.0, True) if w else (0.0, None)
        near = hout if hout is not None else (ht if ht is not None else 0.0)
        ts, tt = coarse_find(w, r["quote_end"], near, False) if w else (0.0, None)
        raw.append((hs, ht, ts, tt))
    offs = {}
    for r, (hs, ht, ts, tt) in zip(rows, raw):
        if r.get("in_s") is not None and ht is not None and hs >= 0.75:
            offs.setdefault(r["interview"], []).append(ht - r["in_s"])
        if r.get("out_s") is not None and tt is not None and ts >= 0.75:
            offs.setdefault(r["interview"], []).append(tt - r["out_s"])
    med = {k: statistics.median(v) for k, v in offs.items()}
    out = []
    for r, (hs, ht, ts, tt) in zip(rows, raw):
        m, notes = med.get(r["interview"], 0.0), []

        def pick(sc, t, hint, what, nudge):
            if t is not None and sc >= 0.6 and (hint is None or abs((t - hint) - m) <= 15.0):
                return t, False
            if hint is not None:
                if t is not None and sc >= 0.75:
                    notes.append(f"{what} matched far from the rest of this interview; listened near the paper cut's time instead")
                return hint + m + nudge, True
            return None, False
        th, wide_h = pick(hs, ht, r.get("in_s"), "first words", 4.0)
        t2, wide_t = pick(ts, tt, r.get("out_s"), "last words", 0.0)
        if th is not None and t2 is not None and t2 <= th and r.get("in_s") is not None and r.get("out_s") is not None:
            t2, wide_t = th + max(1.0, r["out_s"] - r["in_s"]), True
        out.append({"th": th, "tt": t2, "wide_h": wide_h, "wide_t": wide_t, "offset_s": round(m, 1), "notes": notes,
                    "coarse_head": hs, "coarse_tail": ts})
    return out


def _bite(n, r, co, mm, L, fps, max_lead):
    media, dur = mm["media"], (mm.get("dur") or 1e9)
    row = {"bite": n, "interview": r["interview"], "speaker": r.get("speaker", ""), "want_head": " ".join(r["quote"].split()[:8]),
           "want": " ".join(r["quote_end"].split()[-8:]), "interview_offset_s": co["offset_s"],
           "hint_in_f": None if r.get("in_s") is None else int(round(r["in_s"] * fps)),
           "hint_out_f": None if r.get("out_s") is None else int(round(r["out_s"] * fps))}
    flags, in_f, out_f, onset_f, tail_ok, in_kept = list(co["notes"]), None, None, None, False, None

    def win(center, pre, post):
        if center is None:
            return None
        t0 = max(0.0, center - pre)
        d = min(center + post, dur) - t0
        return (t0,) + L.window(media, t0, d) if d > 1.0 else None
    wh = win(co["th"], *((10.0, 14.0) if co["wide_h"] else (8.0, 8.0)))
    wt = win(co["tt"], *((22.0, 12.0) if co["wide_t"] else (10.0, 7.0)))
    # out: the tail window; a short bite's end is also inside the head window, heard a second time
    best = None
    for w in (wt, wh):
        if w is None or co["tt"] is None or not (w[0] <= co["tt"] <= w[0] + len(w[1]) * oc.HOP):
            continue
        sc, e = tail_match(r["quote_end"], w[2], co["tt"] - w[0])
        if e is not None and (best is None or sc > best[0] + 0.05):
            best = (sc, e, w)
    if best:
        row["score_tail"] = best[0]
    if best and best[0] >= 0.68:
        sc, e, (t0, db, ws) = best
        end, pause, o = place_out(ws, db, e)
        out_f, tail_ok = int(round((t0 + o) * fps)), True
        row.update(heard=" ".join(w["text"] for w in ws[max(0, e - 7):e + 1]), pause_after=pause,
                   after=" ".join(w["text"] for w in ws[e + 1:e + 7]), end_s=round(t0 + end, 2))
        if sc < 0.80:
            flags.append(f"loose match on the last words ({sc:.2f})")
    elif row["hint_out_f"] is not None:
        out_f = int(round((r["out_s"] + (co["offset_s"] if abs(co["offset_s"]) > 15 else 0.0)) * fps))
        flags.append("last quoted words not found: out left at the paper cut's time")
    # in
    if wh is not None:
        t0, db, ws = wh
        sc, si, how = find_head(r["quote"], ws, co["th"] - t0, trusted=co["coarse_head"] >= 0.75 and not co["wide_h"])
        row["score_head"] = sc
        if si is not None:
            onset, tight, fine = head_onset(ws, db, si)
            t, act, in_kept = place_in(onset, fine, None if r.get("in_s") is None else r["in_s"] - t0, max_lead, db)
            in_f, onset_f = int(round((t0 + t) * fps)), int(round((t0 + onset) * fps))
            row.update(in_action=act, head_how=how, heard_head=" ".join(w["text"] for w in ws[si:si + 8]),
                       before_head=" ".join(w["text"] for w in ws[max(0, si - 8):si]))
            if sc < 0.75:
                flags.append(f"loose match on the first words ({sc:.2f})")
            if how.startswith("start of the spoken sentence"):
                flags.append("first words differ from the paper cut: starts at the head of the spoken sentence, needs a listen")
                row["verify_in"] = "not run (the spoken start is worded differently)"
            elif not in_kept:                                 # start gate: the bite must begin on its first quoted word
                want = [x for x in (norm(w) for w in r["quote"].split()) if x]
                g_in, st, shift, heard = relisten_in(lambda x: L.hear_start(media, x), in_f, want, fps)
                row.update(verify_in=st, verify_in_shift_f=shift, verify_in_heard=heard)
                if shift > 0:                                 # words came before the quote: start later, on the next silence if one is close
                    p = g_in / fps - t0
                    nxt = [q for q in fine if q[1] > p and q[0] <= p + 0.4]
                    if nxt:
                        p = max(p, nxt[0][0] + (0.04 if nxt[0][1] - nxt[0][0] >= 0.2 else 0.0))
                        onset = nxt[0][1]
                    else:                                     # no silence: cut at the level dip before the word, if it still starts clean
                        d = _dip(db, p)
                        if d is not None and abs(d - p) > 0.02:
                            again = [norm(w["text"]) for w in L.hear_start(media, t0 + d) if norm(w["text"])]
                            if start_index(again, want) == 0:
                                p = d
                        onset = p + 0.08
                    in_f, onset_f = int(round((t0 + p) * fps)), int(round((t0 + onset) * fps))
                    row["in_action"] = "moved %.1f s later by the re-listen: other words came before the first quoted word" % ((in_f - int(round((t0 + t) * fps))) / fps)
                elif shift < 0:
                    in_f = g_in
                    row["in_action"] = "moved %.1f s earlier by the re-listen: the first quoted word was clipped" % (-shift / fps)
                if st != "ok":
                    flags.append("start not confirmed by the re-listen: needs a listen")
            else:
                row["verify_in"] = "kept (not re-listened: the paper cut's own start)"
            row["onset_s"] = round(onset_f / fps, 3)
    if in_f is None and row["hint_in_f"] is not None:
        in_f = int(round((r["in_s"] + (co["offset_s"] if abs(co["offset_s"]) > 15 else 0.0)) * fps))
        row["in_action"] = "left at the paper cut's time"
        flags.append("first quoted words not found: in left at the paper cut's time, no marker")
    if in_f is None or out_f is None:
        row.update(flags=flags, problem="could not be placed: the quote was not found and the plan gives no timecode")
        return row
    if tail_ok and out_f > in_f:
        want = [x for x in (norm(t) for t in r["quote_end"].split()) if x]
        join = row.get("pause_after") == 0.0                  # the next word follows with no pause
        out_f, st, shift, heard = relisten(lambda t: L.hear(media, t), out_f, want, fps, tolerate=1 if join else 0)
        row.update(verify=st, verify_shift_f=shift, verify_heard=heard, tight_join=join)
        if st != "ok":
            flags.append("ending not confirmed by the re-listen: needs a listen")
        elif join:
            row["out_note"] = "no pause after the last word: cut at the level dip, good to about 2 frames; trim by ear"
    else:
        row["verify"] = "not run"
    if out_f - in_f < int(fps):
        flags.append("very short")
        out_f = in_f + int(fps)
    out_f = min(out_f, int(dur * fps))
    if onset_f is not None:
        onset_f = max(onset_f, in_f + 2)                      # the cut-in marker sits on the first word, never before the in
    row.update(in_f=in_f, out_f=out_f, onset_f=onset_f, in_kept=in_kept, flags=flags)
    return row


def cut_points(rows, media_map, transcripts=None, fps=25.0, listener=None, max_lead=MAX_LEAD, workers=3, log=None):
    """rows: load_plan(). media_map: {interview: {"media": path, "dur": seconds}}. transcripts: {interview:
    [{t_start, t_end, text}]}. Returns {"plan", "report", "markers", "problems", "summary"}; plan rows feed
    papercut.build and hold only the bites that could be placed (any problem blocks a build)."""
    co = _coarse(rows, transcripts or {})

    def work(i):
        r, mm = rows[i], media_map.get(rows[i]["interview"]) or {}
        if not mm.get("media") or not os.path.exists(mm["media"]):
            return {"bite": i + 1, "interview": r["interview"], "flags": [], "problem": "no source audio found for this interview"}
        try:
            d = _bite(i + 1, r, co[i], mm, listener, fps, max_lead)
        except Exception as e:  # one bad bite never stops the rest
            d = {"bite": i + 1, "interview": r["interview"], "flags": [], "problem": f"{type(e).__name__}: {e}"[:200]}
        if log:
            log(f"{i + 1:3d} {r['interview']:24s} {d.get('problem') or d.get('verify')}  {'; '.join(d.get('flags') or [])}")
        return d
    with ThreadPoolExecutor(workers) as ex:
        done = list(ex.map(work, range(len(rows))))
    plan, markers, problems, pos = [], [], [], 0
    for r, d in zip(rows, done):
        if d.get("problem"):
            problems.append({"bite": d["bite"], "interview": d["interview"], "problem": d["problem"]})
            continue
        ln, s = d["out_f"] - d["in_f"], d["in_f"] / fps
        plan.append({"interview": r["interview"], "in_f": d["in_f"], "len": ln, "label": "%s@%02d:%02d" % (r["interview"], s // 60, s % 60)})
        mf = None
        if d["onset_f"] is not None and 0 <= d["onset_f"] - d["in_f"] < ln:
            mf = pos + d["onset_f"] - d["in_f"]
            markers.append({"frame": mf, "color": "Blue",
                            "comment": f"[BR IN {d['bite']:03d}] {(r.get('speaker') or '').title()}: {d['want_head']}"[:120]})
        if d.get("tight_join"):                               # a second marker where the editor's ear is needed
            markers.append({"frame": pos + ln - 1, "color": "White",
                            "comment": f"[BR OUT {d['bite']:03d}] no pause after the last word: trim by ear"})
        d.update(rec_in=pos, marker_frame=mf, lead_s=None if d["onset_f"] is None else round((d["onset_f"] - d["in_f"]) / fps, 2))
        pos += ln
    ok = [d for d in done if not d.get("problem")]
    summary = {"bites": len(rows), "placed": len(plan), "frames": pos, "problems": len(problems), "markers": len(markers),
               "endings_with_no_pause": [d["bite"] for d in ok if d.get("tight_join")],
               "ins_kept_from_paper_cut": sum(1 for d in ok if d.get("in_kept")),
               "ins_tight_to_quote": sum(1 for d in ok if d.get("in_kept") is False),
               "ins_moved_by_gate": sum(1 for d in ok if d.get("verify_in_shift_f")),
               "starts_confirmed": sum(1 for d in ok if d.get("verify_in") == "ok"),
               "endings_confirmed": sum(1 for d in ok if d.get("verify") == "ok"),
               "endings_moved_by_gate": sum(1 for d in ok if d.get("verify_shift_f")),
               "flagged": [{"bite": d["bite"], "flags": d["flags"]} for d in ok if d.get("flags")]}
    return {"plan": plan, "report": done, "markers": markers, "problems": problems, "summary": summary}
