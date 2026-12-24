"""pull (Phase 2, Day AE): "pull every bite where X talks about Y" -> a pull bin of subclips.

  search   Marker Studio transcripts (~/Movies/Marker Studio/<project>/*-transcript.timing.jsonl, written by
           `transcribe`) for a query, optionally limited to one cast member (bible cast name/code/aliases).
           Query: words (all must appear in the bite), "quoted phrases", a|b alternatives. Neighbouring hit
           segments merge into one bite; each bite gets `context_s` of handle either side.
  plan     each bite -> the interview clip to cut it from (the managed '.new.NN' transcode when it is full
           length, else the linked master) and head/end frames at that clip's own edit rate
  apply    duplicate project only, one writer at a time: 'BR PULLS <date>' bin, one subclip per bite named
           '<who> | <first words> | <source TC>', verified by reading the bin back. Never touches the
           interview bin (subclips are created INTO the BR bin).
"""
import datetime as dt, glob, json, os, re, time

from . import bible as biblemod, config, paths, project as proj, store, tools
from .transcripts import base_name, _config

OUT_ROOT = os.path.expanduser(config.setting("transcripts", "~/Movies/Binrunner Transcripts"))


def _terms(query):
    """-> list of alternatives; each alternative = list of required terms (phrases kept whole)."""
    alts = []
    for alt in query.split("|"):
        terms = [t.strip().lower() for t in re.findall(r'"([^"]+)"|(\S+)', alt) for t in t if t.strip()]
        if terms:
            alts.append(terms)
    return alts


# Transcripts carry no speaker labels. the editor's 2026-11-07 review flagged a pull that was the INTERVIEWER talking
# ("You mentioned you leaned on your pastor.") and one that opened on the cast's reply filler ("no that's a good
# point..."). Strong question openers only: "when you / why do you / are you" also start real cast lines.
_INTERVIEWER = re.compile(
    r"^\W*(so,?\s+|and\s+|okay,?\s+|ok,?\s+)?(you mentioned|you said|you talked about|tell me|talk (to me )?about|"
    r"can you (tell|talk|speak|describe|explain)|could you (tell|talk|speak|describe)|how would you describe|"
    r"have you (ever|done|met|talked)|describe)\b", re.I)   # not "do you know": Greta's Bend line quotes it
_ACK = re.compile(r"\b(good|great|interesting) (point|question)\b", re.I)


def is_interviewer(text):
    return bool(_INTERVIEWER.search(text or ""))


def speaker_labels(project_name, interview, n):
    """Per-segment voice labels from `speakers` ('cast' | 'iv' | 'mixed' | None), or None when the interview has
    none that fit its transcript."""
    try:
        from . import speakers
        lab = speakers.labels_for(speakers._show(project_name), interview)
    except Exception:
        return None
    return lab if lab and len(lab) == n else None


def is_iv(segs, labels, i):
    """Is segment i the interviewer? The voice decides when it is labelled; the wording test is the fallback
    (no labels, a segment too short to tell, or both voices in one segment)."""
    l = labels[i] if labels else None
    if l in ("iv", "setup"):                  # 'setup' = crew / camera talk before the interview (voicesplit)
        return True
    if l == "cast":
        return False
    return is_interviewer(segs[i]["text"])


_SHORT_MAX = 3


def _term_re(term, whole_short=False):
    """A term matches the START of a word ("marr" finds "married"); `pull` keeps that on purpose for word endings.
    With whole_short (speech_search), a single word of up to `speech_whole_word_max` letters (default 3) matches the
    word and its own forms only (`_forms_re`): "mom" finds "mom", "moms", "mom's", not "moment"; "cry" finds "crying",
    not "crystal". Setting `speech_word_forms: off` narrows that to plural and possessive. A trailing * asks for the
    start-of-word match again: "cry*" finds "crystal" too."""
    core = term.rstrip("*")
    if not core:
        return r"\b" + re.escape(term)
    pat = r"\b" + re.escape(core)
    if whole_short and core == term and " " not in core:
        if len(re.sub(r"[^a-z0-9]", "", core)) <= int(config.setting("speech_whole_word_max", _SHORT_MAX)):
            if _off(config.setting("speech_word_forms", "1")) or not core.isalpha():
                return pat + r"(?:['\u2019]s|es|s)?\b"
            return _forms_re(core)
    return pat


def _off(v):
    return str(v).strip().lower() in ("0", "false", "no", "off")


_VOWELS = "aeiou"
# Forms no rule gives. Agent nouns and comparatives are listed, never made by rule: a rule that turns "win" into
# "winner" also turns "let" into "letter", "bet" into "better" and "mat" into "matter".
_EXTRA = {"win": "won winner winners", "run": "ran runner runners", "sit": "sat", "eat": "ate eaten", "buy": "bought buyer buyers",
          "pay": "paid", "fly": "flew flown", "man": "men", "die": "dying", "lie": "lying", "tie": "tying",
          "big": "bigger biggest", "hot": "hotter hottest", "sad": "sadder saddest", "fat": "fatter fattest",
          "mad": "madder maddest", "old": "older oldest", "new": "newer newest", "low": "lower lowest",
          "wet": "wetter wettest", "fit": "fitter fittest", "own": "owner owners", "sin": "sinner sinners",
          "rap": "rapper rappers"}


def _forms_re(core):
    """A short word and its OWN forms (the editor's stage C, 2026-12-16: a whole-word rule lost "crying" and "winners", a
    start-of-word rule brought "crystal", "crypto", "window" and "wine"). cry -> cries, cried, crying; win -> wins,
    winning, winner, won; car -> cars, not card, care or caring. English spelling decides the endings: a word that
    ends consonant-vowel-consonant doubles its last letter (winning), so "caring" cannot be a form of "car"."""
    w, last = core, core[-1]
    ends = [r"['\u2019]s", "s"]
    whole = []
    if last in "sxzo" or w.endswith(("ch", "sh")):
        ends.append("es")
    if len(w) >= 3:
        if w.endswith("ee"):
            ends.append("ing")                                       # see -> seeing (not seed, seer)
        elif last == "e":
            ends.append("d")                                         # use -> used
            whole.append(re.escape(w[:-1]) + "ing")                  # use -> using
        elif last == "y" and w[-2] not in _VOWELS:
            ends.append("ing")                                       # cry -> crying
            whole.append(re.escape(w[:-1]) + "(?:ies|ied)")          # cry -> cries, cried
        elif last not in _VOWELS + "wxy" and w[-2] in _VOWELS and w[-3] not in _VOWELS:
            ends.append(re.escape(last) + "(?:ing|ed)")              # win -> winning; hug -> hugged
        else:
            ends += ["ing", "ed"]                                    # ask -> asking, asked; pay -> paying
    whole += [re.escape(x) for x in _EXTRA.get(w, "").split()]
    # not the first half of a contraction: "won't" is not "won"
    return r"\b(?:" + "|".join([re.escape(w) + "(?:" + "|".join(ends) + ")?"] + whole) + r")\b(?!['\u2019]t\b)"


def _hit(text, alts, whole_short=False):
    t = text.lower()
    return any(all(re.search(_term_re(term, whole_short), t) for term in terms) for terms in alts)


def _close(a, b):
    """Clip names drift from the cast list (Mari/Marisol, Delia/Della): prefix of >= 4 letters, or one edit."""
    if not a or not b:
        return False
    if len(a) >= 4 and len(b) >= 4 and (a.startswith(b) or b.startswith(a)):
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1] <= 1 and len(a) >= 4


def _cast_match(who, interview, bible):
    if not who:
        return True
    w = who.lower()
    names = {w}
    for c in (bible or {}).get("cast") or []:
        keys = {str(c.get("name", "")).lower(), str(c.get("code", "")).lower(),
                str(c.get("name", "")).split(" ")[0].lower()} | {str(a).lower() for a in c.get("aliases") or []}
        if w in keys or any(_close(w, k) for k in keys if " " not in k):
            names |= keys
    iv = interview.lower()
    head = re.split(r"[_\s]", iv)[0]               # 'mari' from 'mari_interview_2'; 'priyainterview' stays whole
    head = head[:-len("interview")] if head.endswith("interview") and len(head) > 9 else head
    return any(n and len(n) >= 3 and n in iv for n in names) or any(_close(head, n) for n in names if " " not in n)


def _transcript_dir(project):
    """<root>/<project>; a duplicate project (its bible `extends` the show) reads the show's transcripts."""
    d = os.path.join(OUT_ROOT, project)
    if not os.path.isdir(d):
        import yaml
        bp = biblemod.path_for(project)
        parent = (yaml.safe_load(open(bp)) or {}).get("extends") if os.path.exists(bp) else None
        if parent and not parent.startswith("_") and os.path.isdir(os.path.join(OUT_ROOT, parent)):
            d = os.path.join(OUT_ROOT, parent)
    return d


def load_transcripts(project):
    d = _transcript_dir(project)
    out = {}
    for f in sorted(glob.glob(os.path.join(glob.escape(d), "*-transcript.timing.jsonl"))):
        stem = os.path.basename(f)[: -len("-transcript.timing.jsonl")]
        segs = [json.loads(l) for l in open(f) if l.strip()]
        out[stem] = segs
    return out


def search(project, query, who=None, context_s=1.0, window=1, max_bites=40):
    """window = neighbouring segments joined when testing a match (a thought often spans two segments)."""
    name = os.path.basename(proj.find_project(project))
    b = biblemod.load(name)
    alts = _terms(query)
    bites = []
    for iv, segs in load_transcripts(name).items():
        if not _cast_match(who, iv, b):
            continue
        hit_idx = set()
        from . import voicesplit                  # lines holding both voices -> cast / interviewer pieces (2026-12-17)
        segs, labels = voicesplit.view(name, iv, segs)
        for i in range(len(segs)):
            if is_iv(segs, labels, i):
                continue                      # the interviewer echoing the word is not a bite
            joined = " ".join(s["text"] for s in segs[i:i + 1 + window])
            if _hit(segs[i]["text"], alts):
                hit_idx.add(i)
            elif window and _hit(joined, alts) and not any(_hit(s["text"], alts) for s in segs[i + 1:i + 1 + window]):
                # only when the terms are SPLIT across segments (none matches alone)
                hit_idx.update(range(i, min(len(segs), i + 1 + window)))
        # 1. merge real hits only (gap <= 2 s), as index ranges
        runs = []
        for i in sorted(hit_idx):
            if runs and segs[i]["t_start"] - segs[runs[-1][1]]["t_end"] <= 2.0:
                runs[-1][1] = i
            else:
                runs.append([i, i])
        # 2. each bite starts where its sentence starts and ends where it ends: at most ONE segment either side,
        #    never chaining into another bite (2026-11-06 answer key: the editor's Bend in-point is the setup line;
        #    the 'mute' punchline sits in the next segment). End-of-sentence = . ? ! (unpunctuated transcripts
        #    therefore always take the neighbour, which is why it is capped at one).
        open_end = lambda t: not re.search(r"[.?!]['\"]?$", t.strip())
        for k, (lo, hi) in enumerate(runs):
            prev_hi = runs[k - 1][1] if k else -1
            nxt_lo = runs[k + 1][0] if k + 1 < len(runs) else len(segs)
            pt = segs[lo - 1]["text"] if lo else ""
            if (lo - 1 > prev_hi and segs[lo]["t_start"] - segs[lo - 1]["t_end"] < 1.0 and open_end(pt)
                    and not is_iv(segs, labels, lo - 1) and not _ACK.search(pt)):
                lo -= 1
            if (hi + 1 < nxt_lo and segs[hi + 1]["t_start"] - segs[hi]["t_end"] < 1.0 and open_end(segs[hi]["text"])
                    and not is_iv(segs, labels, hi + 1)):
                hi += 1
            bites.append({"interview": iv, "t_start": segs[lo]["t_start"], "t_end": segs[hi]["t_end"],
                          "text": " ".join(x["text"] for x in segs[lo:hi + 1])})
    for x in bites:
        x["in_s"] = max(0.0, x["t_start"] - context_s)
        x["out_s"] = x["t_end"] + context_s
        x["tc"] = _hms(x["t_start"])
    kept = rank(bites, alts, max_bites)
    kept.sort(key=lambda x: (x["interview"], x["t_start"]))
    return {"project": name, "query": query, "who": who, "bites": kept, "total": len(bites),
            "ranked": len(bites) > max_bites, "interviews_searched": len(load_transcripts(name))}


def _score(text, alts, whole_short=False):
    """(distinct alternatives matched, total term hits): a bite that says more of what was asked ranks first."""
    t = text.lower()
    n_alt = sum(all(re.search(_term_re(term, whole_short), t) for term in terms) for terms in alts)
    n_hit = sum(len(re.findall(_term_re(term, whole_short), t)) for terms in alts for term in terms)
    return n_alt, n_hit


def rank(bites, alts, max_bites):
    """Too many bites for an editor: keep the best `max_bites`, best first, then spread across the cast
    (round-robin by interview within a score tier). Before 2026-11-07 the list was cut in alphabetical
    interview order, which silently dropped whoever sorts last (Lorna, Lena)."""
    if len(bites) <= max_bites:
        return list(bites)
    for b in bites:
        b["score"] = _score(b["text"], alts)
    out = []
    for tier in sorted({b["score"] for b in bites}, reverse=True):
        by_iv = {}
        for b in sorted((b for b in bites if b["score"] == tier), key=lambda x: x["t_start"]):
            by_iv.setdefault(b["interview"], []).append(b)
        queues = [by_iv[k] for k in sorted(by_iv)]
        while queues and len(out) < max_bites:
            for q in list(queues):
                if len(out) >= max_bites:
                    break
                out.append(q.pop(0))
                if not q:
                    queues.remove(q)
        if len(out) >= max_bites:
            break
    return out


def _hms(s):
    s = int(s)
    return f"{s // 3600:02d}:{(s // 60) % 60:02d}:{s % 60:02d}"


def _rate(er):
    try:
        return float(er)
    except (TypeError, ValueError):
        return 25.0


def plan(project, query, who=None, context_s=1.0, max_bites=40):
    res = search(project, query, who, context_s, max_bites=max_bites)
    name = res["project"]
    cfg = _config(name)
    r = tools.read_bin(name, cfg["bin"], kinds=["clip"], with_media=False, limit=10000)
    gens = {}
    for it in r.get("items", []):
        gens.setdefault(base_name(it["name"], cfg["generation_suffixes"]), []).append(it)
    jobs, skipped = [], []
    for bt in res["bites"]:
        g = gens.get(bt["interview"], [])
        master = next((x for x in g if x["name"] == bt["interview"]), None)
        full = lambda x: master is None or abs(x["length"] / _rate(x["edit_rate"]) - master["length"] / _rate(master["edit_rate"])) < 1.5
        newg = [x for x in g if x["name"] != bt["interview"] and full(x)]
        clip = (sorted(newg, key=lambda x: x["name"])[-1] if newg else master)
        if not clip:
            skipped.append({**bt, "why": "interview clip not in the bin"}); continue
        rate = _rate(clip["edit_rate"])
        head, end = int(bt["in_s"] * rate), min(int(bt["out_s"] * rate), int(clip["length"]) - 1)
        who_s = (who or bt["interview"].split("_")[0]).upper()
        words = " ".join(bt["text"].split()[:6])
        jobs.append({**bt, "clip": clip["name"], "mob_id": clip["mob_id"], "edit_rate": rate, "head_frame": head,
                     "end_frame": end, "name": f"{who_s} | {words} | {bt['tc']}"[:120]})
    stamp = dt.date.fromtimestamp(paths.now()).strftime("%y%m%d")
    return {**{k: res[k] for k in ("project", "query", "who", "total", "interviews_searched")},
            "project_path": proj.find_project(project), "jobs": jobs, "skipped": skipped, "interviews_bin": r.get("path") or cfg["bin"], "dest_bin": f"BR PULLS {stamp}"}


def _go(p, again):
    from .livebins import planned
    with planned(p, again):
        return apply(p)


def apply(p):
    from .mcapi import MCAPI
    from .guard import check_write, WriteRefused
    from .livebins import LiveBinError, Session, own_bin
    from . import binread, writer
    from .mobid import api_id, norm_id
    t0 = time.time()
    root = p["project_path"]
    rec = {"made": [], "failed": [], "verified_in_bin": 0}
    try:
        with writer.job("pull", p["project"]) as j:
            c = MCAPI(timeout=15.0)
            check_write(c, root)
            src = proj.resolve_bin(root, p["interviews_bin"])
            dest, _ = own_bin(c, root, p["dest_bin"])
            rec["dest_path"] = dest
            with Session(c, root, "pull", [src, dest]) as s:
                rec["backup"] = s.backup
                s.open(dest)
                s.open(src, read_only=True)
                have = {i.get("mob_name"): i.get("mob_id")
                        for i in c.stream("GetListOfBinItems", {"bin_path": dest, "bin_flags": ["subclips"]})}
                for k, job in enumerate(p["jobs"], 1):
                    j.step(f"subclip {k}/{len(p['jobs'])}")
                    if job["name"] in have:
                        rec["made"].append({"name": job["name"], "mob_id": have[job["name"]], "reused": True}); continue
                    body = {"destination_bin_path": dest, "mob_id": api_id(job["mob_id"]), "use_clip_bounds": False,
                            "use_marks_bounds": False, "head_frame": job["head_frame"], "end_frame": job["end_frame"],
                            "retain_marks": False, "retain_markers": False, "create_new_sequence": False,
                            "enabled_tracks_only": False, "clip_name": job["name"]}
                    try:
                        r = s.change("CreateSubClip", body, job["name"]).get("body", {})
                        if not r.get("mob_id"):
                            raise RuntimeError("no mob id returned")
                        rec["made"].append({"name": job["name"], "mob_id": r["mob_id"]})
                    except WriteRefused:
                        raise                                   # another project, or Avid is busy: stop here
                    except Exception as e:
                        rec["failed"].append({"name": job["name"], "error": f"{type(e).__name__}: {str(e)[:160]}"})
                s.save(dest, wait=any(not m.get("reused") for m in rec["made"]))
                got = binread.read_bin(dest, with_media=False)
                if got.error:
                    raise LiveBinError(f"cannot read {p['dest_bin']}: {got.error}")
                there = {norm_id(i.mob_id) for i in got.items}
                rec["verified_in_bin"] = sum(1 for m in rec["made"] if norm_id(m["mob_id"]) in there)
            rec["notes"] = s.notes
    except (WriteRefused, LiveBinError, writer.WriterBusy) as e:
        return {**rec, "ok": False, "refused" if not rec["made"] else "error": str(e)}
    rec["ok"] = not rec["failed"] and rec["verified_in_bin"] == len(p["jobs"])
    rec["seconds"] = round(time.time() - t0, 1)
    store.log_run(store.connect(), "pull", p["project"], t0, rec["ok"],
                  f"{rec['verified_in_bin']}/{len(p['jobs'])} bites in {p['dest_bin']} for {p['query']!r}", rec)
    return rec


def pull(project, query, who=None, context_s=1.0, max_bites=40, apply_=False):
    p = plan(project, query, who, context_s, max_bites)
    out = {**p, "jobs": [{k: j[k] for k in ("name", "interview", "clip", "tc", "text", "head_frame", "end_frame")}
                         for j in p["jobs"]]}
    if apply_:
        from . import confirm
        changed = confirm.changed_since_yes("pull", project, p)
        out["applied"] = {"ok": False, "refused": changed} if changed else _go(p, lambda: plan(project, query, who, context_s, max_bites))
        out["ok"] = out["applied"]["ok"]
    return out
