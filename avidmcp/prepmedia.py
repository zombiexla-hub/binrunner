"""prep_media: media prep outside Avid (Phase 1 duty, class R1: writes NEW files only, never touches Avid,
a bin, an Avid project folder or the NAS).

Modes
  pair_mux   original + instrumental -> one 4-channel WAV (A1-2 original, A3-4 instrumental), the
             instrumental shifted by the measured offset and loudness-matched to the original. Link it in
             Avid and the two are in sync by construction: the fallback if Group Clips ever breaks.
             Each output is re-measured after writing; it only counts if ch1-2 vs ch3-4 line up (< 1 frame).
  loudness   integrated loudness (LUFS) + true peak of every clip in a bin (R0, writes nothing)
  burn_tc    H.264 review copy with a timecode window burned in (top centre), for a file you name

apply=False (default) returns the plan. Outputs go to `out_dir` (default: <media volume>/BINRUNNER_PREP/<date>/,
next to the source media), never overwrite, and get a receipt in the store.
"""
import datetime as dt, hashlib, json, os, re, subprocess, time

import numpy as np

from . import mediaindex, pairs, paths, store, tools, project as proj

SR_OUT = 48000


class WriteRefused(PermissionError):
    pass


def _check_write(path):
    if paths.is_denied(path) or paths.on_network(os.path.normpath(os.path.expanduser(path))):   # text first: no NAS stat
        raise WriteRefused(f"refused: {path} is on a denied/network volume")
    rp = os.path.realpath(path)
    if paths.is_denied(rp) or paths.on_network(rp):
        raise WriteRefused(f"refused: {path} is on a denied/network volume")
    for root in paths.project_roots():
        if paths.inside(rp, root):
            raise WriteRefused(f"refused: {path} is inside the Avid projects folder")
    if os.path.exists(rp):
        raise WriteRefused(f"refused: {path} exists (prep_media never overwrites)")
    return path


def _ff(args, timeout=600):
    r = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", *args], capture_output=True, text=True, timeout=timeout)
    if r.returncode:
        raise RuntimeError(r.stderr[-400:])
    return r


def loudness(path):
    """Integrated loudness (LUFS) and true peak (dBTP) via ffmpeg ebur128."""
    r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-i", path, "-vn", "-af", "ebur128=peak=true",
                        "-f", "null", "-"], capture_output=True, text=True, timeout=600)
    tail = r.stderr[r.stderr.rfind("Summary:"):]
    i = re.search(r"I:\s+(-?[\d.]+) LUFS", tail)
    tp = re.search(r"Peak:\s+(-?[\d.]+) dBFS", tail)
    return {"lufs": float(i.group(1)) if i else None, "true_peak": float(tp.group(1)) if tp else None}


def _inputs(item, lk):
    """Playable audio for a clip: its source file if present (stereo, original quality), else its managed
    MXF channel files (OP-Atom: one mono file per channel)."""
    for m in item.get("media", []):
        if m.get("kind") in ("source_file", "linked") and m.get("path") and os.path.exists(m["path"]):
            return [m["path"]], "source"
    mx = []
    for m in item.get("media", []):
        if m.get("kind") == "managed" and m.get("media_mob_id"):
            p = lk.get(mediaindex.umid_key(m["media_mob_id"]))
            if p and os.path.exists(p) and p not in mx:
                mx.append(p)
    return (mx, "managed") if mx else ([], None)


def _stereo_chain(idx, files, label):
    """Filter-graph fragment that turns 1 stereo/mono file or N mono MXFs into one stereo stream [label]."""
    if len(files) == 1:
        return f"[{idx}:a]aresample={SR_OUT},aformat=channel_layouts=stereo[{label}]", idx + 1
    ins = "".join(f"[{idx + k}:a]" for k in range(min(2, len(files))))
    n = min(2, len(files))
    return (f"{ins}amerge=inputs={n},aresample={SR_OUT},aformat=channel_layouts=stereo[{label}]"
            if n == 2 else f"[{idx}:a]aresample={SR_OUT},aformat=channel_layouts=stereo[{label}]"), idx + n


def _default_out(src):
    vol = paths.volume_of(src)
    base = os.path.join("/Volumes", vol) if vol else os.path.expanduser("~/Movies")
    return os.path.join(base, "BINRUNNER_PREP", dt.date.fromtimestamp(paths.now()).strftime("%y%m%d"))


def _safe_name(s):
    return re.sub(r"[^\w.+-]+", "_", s).strip("_")[:80]


def verify_mux(path, edit_rate=25.0):
    """Re-measure the written file: ch1-2 (original) vs ch3-4 (instrumental) must line up within a frame."""
    def ch(cmap):
        r = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-af", f"pan=mono|c0={cmap}", "-ar", str(pairs.SR),
                            "-f", "f32le", "-"], capture_output=True, timeout=300)
        x = np.frombuffer(r.stdout, dtype=np.float32).astype(np.float64)
        return x - x.mean()
    a, b = ch("0.5*c0+0.5*c1"), ch("0.5*c2+0.5*c3")
    lag, ncc, psr = pairs._measure(a, b)
    off = lag / pairs.SR
    return {"residual_offset_s": round(off, 4), "ncc": round(ncc, 3),
            "in_sync": abs(off) < 1.0 / edit_rate and ncc >= pairs.MIN_NCC}


def pair_mux(project, bin_name="MUSIC", only=None, out_dir=None, apply=False, loudness_match=True, max_gain_db=12.0):
    t0 = time.time()
    name = os.path.basename(proj.find_project(project))
    pc = tools.pair_check(name, bin_name)
    lk = mediaindex.lookup()
    r = tools.read_bin(name, bin_name, kinds=["clip"], with_media=True, limit=5000)
    by_name = {i["name"]: i for i in r.get("items", [])}
    plan, skipped = [], []
    for row in pc["results"]:
        if only and not re.search(only, row["original"], re.I):
            continue
        if row.get("verdict") != "READY":
            skipped.append({"pair": f"{row['original']} + {row['instrumental']}", "why": f"verdict {row.get('verdict')}"})
            continue
        o, i = by_name.get(row["original"]), by_name.get(row["instrumental"])
        fo, ko = _inputs(o or {}, lk)
        fi, ki = _inputs(i or {}, lk)
        if not fo or not fi:
            skipped.append({"pair": f"{row['original']} + {row['instrumental']}", "why": "no playable audio"}); continue
        dest = os.path.join(out_dir or _default_out(fo[0]),
                            f"{_safe_name(row['original'])[:48]}__{_safe_name(row['instrumental'])[:28]}"
                            f"_{hashlib.sha1(row['instrumental'].encode()).hexdigest()[:6]}__4ch.wav")
        plan.append({"original": row["original"], "instrumental": row["instrumental"], "offset_s": row["offset_s"],
                     "inputs": {"original": fo, "instrumental": fi, "kinds": [ko, ki]}, "output": dest})
    out = {"project": name, "bin": pc.get("bin"), "apply": apply, "plan": plan, "skipped": skipped, "done": []}
    if not apply:
        out["note"] = f"{len(plan)} 4-ch file(s) planned; nothing written (apply=false)"
        return out
    for p in plan:
        rec = {"original": p["original"], "output": p["output"]}
        try:
            _check_write(p["output"])
            os.makedirs(os.path.dirname(p["output"]), exist_ok=True)
            gain = 0.0
            if loudness_match:
                lo, li = loudness(p["inputs"]["original"][0]), loudness(p["inputs"]["instrumental"][0])
                if lo["lufs"] is not None and li["lufs"] is not None:
                    raw = lo["lufs"] - li["lufs"]
                    gain = max(-max_gain_db, min(max_gain_db, raw))
                    if li["true_peak"] is not None and gain > -1.0 - li["true_peak"]:
                        gain = -1.0 - li["true_peak"]          # never push the instrumental past -1 dBTP (no clipping)
                    rec["gain_capped"] = abs(raw - gain) > 0.05
                rec["lufs"] = {"original": lo["lufs"], "instrumental": li["lufs"], "gain_db": round(gain, 2)}
            # re-measure on the EXACT files being muxed (pair_check may have measured other media: managed MXF
            # vs the source mp3/m4a differ by decoder delay — 88 ms on 'Man I Need', 2026-11-05)
            m = pairs.check_pair(p["inputs"]["original"][0], p["inputs"]["instrumental"][0])
            if m.get("verdict") != "READY":
                raise RuntimeError(f"re-measure on the mux inputs is {m.get('verdict')}: {'; '.join(m.get('reasons', []))}")
            p["offset_s"] = rec["offset_s"] = m["offset_s"]
            f_o, nxt = _stereo_chain(0, p["inputs"]["original"], "o")
            f_i, _ = _stereo_chain(nxt, p["inputs"]["instrumental"], "i0")
            off = p["offset_s"]
            shift = (f"adelay={int(round(off * 1000))}|{int(round(off * 1000))}" if off > 0
                     else f"atrim=start={-off:.4f},asetpts=PTS-STARTPTS") if abs(off) >= 0.0005 else "anull"
            graph = (f"{f_o};{f_i};[i0]{shift},volume={gain:.2f}dB,apad[i1];"
                     f"[o]apad[o1];[o1][i1]amerge=inputs=2,atrim=duration={_dur(p['inputs']['original'][0]):.3f}[out]")
            args = []
            for f in p["inputs"]["original"] + p["inputs"]["instrumental"]:
                args += ["-i", f]
            _ff(args + ["-filter_complex", graph, "-map", "[out]", "-c:a", "pcm_s24le", "-ar", str(SR_OUT), p["output"]])
            rec.update(verify_mux(p["output"]))
            rec["ok"] = rec["in_sync"]
        except Exception as e:
            rec.update(ok=False, error=f"{type(e).__name__}: {str(e)[:300]}")
        out["done"].append(rec)
        if not rec["ok"]:
            break   # stop at the first failure, like group_pair
    con = store.connect()
    ok = bool(out["done"]) and all(d["ok"] for d in out["done"])
    store.log_run(con, "prep_media", name, t0, ok,
                  f"pair_mux: {sum(d['ok'] for d in out['done'])}/{len(plan)} 4-ch files in sync", out)
    out["seconds"] = round(time.time() - t0, 1)
    return out


def _dur(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                       capture_output=True, text=True, timeout=60)
    return float(r.stdout.strip() or 0)


def bin_loudness(project, bin_name, limit=200):
    name = os.path.basename(proj.find_project(project))
    lk = mediaindex.lookup()
    r = tools.read_bin(name, bin_name, kinds=["clip"], with_media=True, limit=limit)
    rows = []
    for it in r.get("items", []):
        if not it.get("audio_tracks"):
            continue
        f, k = _inputs(it, lk)
        rows.append({"clip": it["name"], **(loudness(f[0]) if f else {"lufs": None, "true_peak": None}), "media": k})
    vals = [x["lufs"] for x in rows if x["lufs"] is not None]
    return {"project": name, "bin": r.get("bin"), "clips": rows,
            "spread_lu": round(max(vals) - min(vals), 1) if vals else None}


def burn_tc(src, out=None, start_tc="00:00:00:00", rate=25, apply=False):
    paths.check_read(src)
    out = out or os.path.join(_default_out(src), os.path.splitext(os.path.basename(src))[0] + "_TCW.mp4")
    font = "/System/Library/Fonts/Menlo.ttc"
    vf = (f"drawtext=fontfile='{font}':timecode='{start_tc.replace(':', chr(92) + ':')}':rate={rate}:"
          "fontcolor=white:fontsize=h/22:box=1:boxcolor=black@0.6:boxborderw=8:x=(w-tw)/2:y=h/30")
    # yuv420p + faststart: a 4:2:2 DNx/ProRes source would otherwise give 4:2:2 H.264, which QuickTime,
    # browsers and phones refuse to play (2026-11-07)
    cmd = ["-i", src, "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out]
    if not apply:
        return {"apply": False, "output": out, "ffmpeg": cmd}
    _check_write(out)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    _ff(cmd, timeout=7200)
    return {"apply": True, "output": out, "ok": os.path.exists(out)}
