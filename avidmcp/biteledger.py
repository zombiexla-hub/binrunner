"""bite_ledger (Phase 4, Associate Editor; class R0: reads bin copies, writes a report + a local JSON ledger).

Which interview bites does a cut use, and where else has each bite been used?

  bite     one stretch of one interview heard in a sequence (audio tracks only). Interview time comes from the
           clip's own media chain, so a consolidated / decomposed '.new.NN' piece maps back to the same interview
           time as the full-length master (offset = the file mob's start inside its source).
  same     two uses are the same bite when they overlap by at least half of the shorter one (a trim is still the
           same bite).
  roles    current (bible bins.current_cut_bin) | old (old_cuts_bin) | stringout | copy (Binrunner / export / online
           copies: never counted as reuse) | other.
Output for one sequence (default: the live cut): every bite in record order with who, interview time, text from the
Marker Studio transcript, repeats inside the cut, and which other cuts carry it.
Transcripts have no speaker labels: a span can include the interviewer's question.
"""
from __future__ import annotations
import datetime as dt, json, os, re, shutil, tempfile, time

import avb

from . import bible as biblemod, binread, paths, project as proj, pull as P, store
from .mobid import norm_id
from .notesin import _segments
from .output import fps_of, frames_to_tc

REPORT_DIR = os.path.expanduser(os.environ.get("BINRUNNER_REPORTS", "~/.binrunner/reports"))
LEDGER_DIR = os.path.expanduser(os.environ.get("BINRUNNER_LEDGER", "~/.binrunner/ledger"))
SUFFIX = re.compile(r"(\.new\.\d+|\.Transcoded\.\d+|\.Copy\.\d+|\.sub\.\d+|\.(mov|mp4|mxf|wav|m4v))+$", re.I)
COPY_BIN = re.compile(r"(^|/)(BR |AAF EXPORTS|_BINRUNNER|_DUPLICATES)", re.I)
COPY_SEQ = re.compile(r"_EXPORT$|_ONLINE_\d{6}|\.Exported\.\d+|DISCARD_TEST|^BR[ _]", re.I)


def stem(name):
    return SUFFIX.sub("", name or "")


def _first_clip(mob):
    """First SourceClip with a real mob id on any picture/sound track (nested components included)."""
    for t in mob.tracks:
        if str(getattr(t, "media_kind", "")) not in ("picture", "sound"):
            continue
        cands = []
        comp = t.component
        if type(comp).__name__ == "SourceClip":
            cands = [comp]
        else:
            try:
                cands = list(binread._source_clips(comp))
            except Exception:
                cands = []
        for sc in cands:
            mid = str(sc.property_data.get("mob_id") or "")
            if mid and not mid.endswith("00000000.00000000.00000000"):
                return sc
    return None


def master_offset(mob, mobs):
    """Seconds from the start of the original recording to the start of this clip (0 for a full-length clip)."""
    secs, cur, hops = 0.0, mob, 0
    for _ in range(6):
        sc = _first_clip(cur)
        if sc is None:
            break
        rate = float(getattr(cur, "edit_rate", 0) or 0) or 25.0
        secs += int(sc.start_time or 0) / rate
        cur = mobs.get(norm_id(str(sc.mob_id)))
        if cur is None:
            break
        hops += 1
    return secs, hops


def role_of(bin_rel, seq_name, bible):
    bins = (bible or {}).get("bins") or {}
    if COPY_BIN.search(bin_rel) or COPY_SEQ.search(seq_name or ""):
        return "copy"
    if bin_rel == bins.get("current_cut_bin"):
        return "current"
    if bin_rel == bins.get("old_cuts_bin"):
        return "old"
    if "STRINGOUT" in (seq_name or "").upper() or "STRINGOUT" in bin_rel.upper():
        return "stringout"
    return "other"


def scan(project):
    """-> (masters {mob: {...}}, sequences [{name, mob_id, bin, role, length, edit_rate, uses[...]}], transcripts)."""
    from .online import muted_spans
    root = proj.find_project(project)
    name = os.path.basename(root)
    bible = biblemod.load(name) or {}
    tr = P.load_transcripts(name)
    masters, seqs = {}, []
    for b in proj.list_bins(root):
        paths.check_read(b["path"])
        tmp = tempfile.mkdtemp(prefix="binrunner-")
        c = os.path.join(tmp, "b.avb")
        try:
            shutil.copy2(b["path"], c)
            with avb.open(c) as f:
                mobs = {norm_id(str(m.mob_id)): m for m in f.content.mobs}
                for mid, m in mobs.items():
                    if getattr(m, "mob_type", "") != "MasterMob":
                        continue
                    st = stem(m.name)
                    if st in tr:
                        # a bin can hold a master without its file mob (hidden reference copy): the offset is then
                        # unknown there. Trust the bin where the chain resolves furthest (11-16: Priya pieces read 0).
                        off, hops = master_offset(m, mobs)
                        if mid not in masters or hops > masters[mid]["hops"]:
                            masters[mid] = {"name": m.name, "interview": st, "offset_s": off, "hops": hops,
                                            "rate": float(getattr(m, "edit_rate", 0) or 0) or 25.0}
                for bi in f.content.items:
                    m = bi.mob
                    if not bi.user_placed or binread._kind(m) != "sequence":
                        continue
                    na, tracks = 0, {}
                    for t in m.tracks:
                        if str(getattr(t, "media_kind", "")) == "sound":
                            na += 1
                            tracks[f"A{na}"] = _segments(t.component)
                    try:
                        muted = muted_spans(m)
                    except Exception:
                        muted = {}
                    seqs.append({"name": m.name, "mob_id": norm_id(str(m.mob_id)), "bin": b["bin"],
                                 "role": role_of(b["bin"], m.name, bible), "length": int(m.length or 0),
                                 "edit_rate": str(getattr(m, "edit_rate", "") or ""), "tracks": tracks, "muted": muted})
        except Exception as e:      # an unreadable bin must not sink the ledger
            seqs.append({"name": f"<unreadable bin: {type(e).__name__}>", "mob_id": "", "bin": b["bin"], "role": "error",
                         "length": 0, "edit_rate": "", "tracks": {}, "muted": {}})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    for s in seqs:
        uses, seen = [], set()
        for lab, segs in s.pop("tracks").items():
            for rec, ln, mid, src in segs:
                mm = masters.get(mid)
                if not mm or ln <= 0:
                    continue
                a = mm["offset_s"] + src / mm["rate"]
                z = a + ln / mm["rate"]
                k = (rec, mm["interview"], round(a * 25))
                if k in seen:
                    continue
                seen.add(k)
                mu = any(x <= rec and rec + ln <= y for x, y in s["muted"].get(lab, []))
                uses.append({"rec": rec, "len": ln, "track": lab, "interview": mm["interview"], "in_s": round(a, 2),
                             "out_s": round(z, 2), "muted": mu})
        s.pop("muted")
        fps = 25.0
        try:
            fps = fps_of(s["edit_rate"] or "25")[0]
        except Exception:
            pass
        merged = []
        for u in sorted(uses, key=lambda u: u["rec"]):
            p = merged[-1] if merged else None
            if (p and p["interview"] == u["interview"] and p["muted"] == u["muted"] and p["track"] == u["track"]
                    and abs(u["rec"] - (p["rec"] + p["len"])) <= fps * 0.5           # touching (a dissolve overlaps)
                    and -0.05 <= u["in_s"] - p["out_s"] <= 3.0):                    # and continuing in the interview
                p["len"] = u["rec"] + u["len"] - p["rec"]
                p["out_s"] = u["out_s"]
                p["pieces"] += 1
            else:
                merged.append({**u, "pieces": 1})
        s["uses"] = merged
    return masters, seqs, tr, bible, name


def _same(a, b):
    """Same bite: they share at least half of the shorter one AND a quarter of the longer one (a trim or an
    extension is the same bite; a 2 s bite inside a 40 min stringout use is not)."""
    ov = min(a["out_s"], b["out_s"]) - max(a["in_s"], b["in_s"])
    la, lb = a["out_s"] - a["in_s"], b["out_s"] - b["in_s"]
    return ov >= 0.5 * min(la, lb) and ov >= 0.25 * max(la, lb)


def cluster(seqs):
    """Give every use a bite id shared by all uses of the same bite across sequences."""
    by_iv = {}
    for s in seqs:
        if s["role"] in ("stringout", "copy", "error"):      # stringouts hold whole interviews; copies are not reuse
            for u in s["uses"]:
                u["bite"] = None
            continue
        for u in s["uses"]:
            by_iv.setdefault(u["interview"], []).append(u)
    n = 0
    for iv, us in by_iv.items():
        us.sort(key=lambda u: (u["in_s"], u["out_s"]))
        cur = None
        for u in us:
            if cur is not None and _same(cur, u):
                u["bite"] = cur["bite"]
                cur = {"in_s": min(cur["in_s"], u["in_s"]), "out_s": max(cur["out_s"], u["out_s"]), "bite": cur["bite"]}
            else:
                n += 1
                u["bite"] = f"{iv}@{int(u['in_s'] // 60):02d}:{int(u['in_s'] % 60):02d}"
                cur = {"in_s": u["in_s"], "out_s": u["out_s"], "bite": u["bite"]}
    return n


def _who(interview, bible):
    for c in (bible or {}).get("cast") or []:
        try:
            if P._cast_match(c.get("name") or "", interview, bible):
                return c.get("name")
        except Exception:
            pass
    return ""


def _text(tr, interview, a, z, limit=220):
    t = " ".join(s["text"].strip() for s in tr.get(interview, []) if s["t_end"] > a + 0.2 and s["t_start"] < z - 0.2)
    t = re.sub(r"\s+", " ", t).strip()
    return t if len(t) <= limit else t[: limit - 1].rstrip() + "…"


def _mmss(s):
    return f"{int(s // 60):02d}:{s % 60:05.2f}"


def bite_ledger(project, sequence=None, who=None, write_file=True):
    t0 = time.time()
    masters, seqs, tr, bible, name = scan(project)
    total_bites = cluster(seqs)
    real = [s for s in seqs if s["role"] in ("current", "old", "other")]
    if sequence:
        target = [s for s in seqs if s["name"] == sequence]
    else:
        target = [s for s in seqs if s["role"] == "current"]
    if len(target) != 1:
        return {"ok": False, "refused": f"{len(target)} sequence(s) match {sequence or 'the current cut bin'}: "
                                        f"{[s['bin'] + ' / ' + s['name'] for s in target][:6]}"}
    tg = target[0]
    fps, nominal = fps_of(tg["edit_rate"] or "25")
    if tg["role"] in ("stringout", "copy"):          # asked for by name: give its uses bite ids against the real cuts
        pool = [u for s in seqs if s["role"] in ("current", "old", "other") for u in s["uses"]]
        for u in tg["uses"]:
            m = next((x for x in pool if x["interview"] == u["interview"] and _same(x, u)), None)
            u["bite"] = m["bite"] if m else f"{u['interview']}@{int(u['in_s'] // 60):02d}:{int(u['in_s'] % 60):02d}"
    where, strung = {}, {}                   # bite -> {sequence name: role}; stringout uses per interview
    for s in seqs:
        if s is tg or s["role"] in ("copy", "error"):
            continue
        if s["role"] == "stringout":
            for u in s["uses"]:
                strung.setdefault(u["interview"], []).append((u["in_s"], u["out_s"], s["name"]))
            continue
        for u in s["uses"]:
            where.setdefault(u["bite"], {})[s["name"]] = s["role"]
    inside = {}
    for u in tg["uses"]:
        inside.setdefault(u["bite"], []).append(u)
    rows = []
    for u in tg["uses"]:
        person = _who(u["interview"], bible)
        if who and who.lower() not in (person or "").lower() and who.lower() not in u["interview"].lower():
            continue
        others = where.get(u["bite"], {})
        rows.append({"rec": frames_to_tc(u["rec"], nominal), "dur_s": round(u["len"] / fps, 2), "who": person,
                     "interview": u["interview"], "src_in": _mmss(u["in_s"]), "src_out": _mmss(u["out_s"]),
                     "track": u["track"], "muted": u["muted"], "bite": u["bite"], "pieces": u.get("pieces", 1),
                     # a repeat = the same words heard twice in this cut (real overlap in interview time), not two
                     # different parts of a longer bite another cut used whole
                     "repeats_in_cut": [frames_to_tc(x["rec"], nominal) for x in tg["uses"]
                                        if x is not u and x["interview"] == u["interview"] and _same(x, u)],
                     "old_cuts": sorted(k for k, r in others.items() if r in ("old", "other")),
                     "stringouts": sorted({n for a, z, n in strung.get(u["interview"], []) if a <= u["in_s"] + 0.5 and z >= u["out_s"] - 0.5}),
                     "text": _text(tr, u["interview"], u["in_s"], u["out_s"])})
    heard = [r for r in rows if not r["muted"]]
    by_who = {}
    for r in heard:
        w = by_who.setdefault(r["who"] or r["interview"], {"bites": 0, "seconds": 0.0})
        w["bites"] += 1
        w["seconds"] = round(w["seconds"] + r["dur_s"], 2)
    repeats = [r for r in rows if r["repeats_in_cut"]]
    new = [r for r in heard if not r["old_cuts"]]
    summary = {"sequence": tg["name"], "bin": tg["bin"], "bites": len(heard), "muted_bites": len(rows) - len(heard),
               "interview_seconds": round(sum(r["dur_s"] for r in heard), 1), "by_who": by_who,
               "repeated_inside_cut": [{"rec": r["rec"], "also_at": r["repeats_in_cut"], "who": r["who"],
                                        "text": r["text"][:80]} for r in repeats],
               "not_in_any_other_cut": len(new),
               "sequences_scanned": len(seqs), "real_cuts": len(real), "distinct_bites_in_project": total_bites}
    files = {}
    if write_file:
        d = os.path.join(REPORT_DIR, name); os.makedirs(d, exist_ok=True)
        stem_ = os.path.join(d, f"{dt.datetime.now():%y%m%d-%H%M}_bite_ledger_{tg['name'][:60]}".replace("/", "_"))
        esc = lambda x: str(x).replace("|", "/")
        md = [f"# Bite ledger: {tg['name']}", "",
              f"{name} · bin {tg['bin']} · {len(heard)} bites heard ({summary['interview_seconds']} s of interview)"
              + (f" · {summary['muted_bites']} muted" if summary["muted_bites"] else "")
              + f" · {len(real)} cuts compared · built {dt.datetime.now():%Y-%m-%d %H:%M}", "",
              "| Who | Bites | Seconds |", "|---|---|---|"]
        md += [f"| {esc(k)} | {v['bites']} | {v['seconds']} |" for k, v in sorted(by_who.items(), key=lambda kv: -kv[1]["seconds"])]
        if repeats:
            md += ["", "## Heard more than once in this cut"] + [
                f"- {r['rec']} (also at {', '.join(r['repeats_in_cut'])}): {esc(r['who'])}: {esc(r['text'][:100])}" for r in repeats]
        md += ["", "## Bites in record order",
               "| # | Rec TC | Who | Interview | Source in–out | Dur | Pieces | Other cuts | Text |", "|---|---|---|---|---|---|---|---|---|"]
        for i, r in enumerate(rows, 1):
            md.append(f"| {i} | {r['rec']} | {esc(r['who'])} | {esc(r['interview'])} | {r['src_in']}–{r['src_out']} | {r['dur_s']} | {r['pieces']} | "
                      f"{len(r['old_cuts'])}{' (MUTED)' if r['muted'] else ''} | {esc(r['text'])} |")
        md += ["", "Pieces = how many clips make up the bite (more than 1 = pauses or words trimmed out inside it). "
               "Source in–out is time inside the interview recording. Other cuts = cuts in the project (not Binrunner or "
               "export copies, not stringouts) that carry the same bite. Text comes from the transcript and can include the "
               "interviewer.", f"\n_Binrunner bite_ledger · read-only · {round(time.time() - t0, 1)} s_"]
        open(stem_ + ".md", "w", encoding="utf-8").write("\n".join(md) + "\n")
        os.makedirs(LEDGER_DIR, exist_ok=True)
        lp = os.path.join(LEDGER_DIR, f"{name}.json")
        json.dump({"project": name, "built": dt.datetime.now().isoformat(timespec="seconds"),
                   "sequences": [{k: s[k] for k in ("name", "bin", "role", "length", "edit_rate", "uses")} for s in seqs if s["uses"]]},
                  open(lp, "w"), ensure_ascii=False)
        files = {"md": stem_ + ".md", "ledger_json": lp}
    store.log_run(store.connect(), "bite_ledger", name, t0, True, f"{len(heard)} bites in {tg['name']}", {"bites": len(heard)})
    return {"ok": True, "project": name, **summary, "rows": rows, "files": files, "seconds": round(time.time() - t0, 1)}
