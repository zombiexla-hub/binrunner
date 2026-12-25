"""graphics: title cards and watermarks, as graphics with an alpha channel on a track of their own.

  stage="make"   apply=true: draw a title card from text, or place a logo as a watermark, as a full-frame ProRes 4444 file
                 with alpha (a new file on a local drive). link_media then brings it into the project.
  stage="plan"   where a linked graphic would go: over the whole cut (watermark) or from `at` for `seconds` (title card)
  stage="build"  apply=true, Avid closed: copies of the cuts with the graphic on a video track above everything, in a NEW bin
                 `_BINRUNNER/BR GFX <YYMMDD>[.n]` of a duplicate. The cuts themselves are not changed."""
from __future__ import annotations
import datetime as dt, json, os, re, shutil, subprocess, tempfile, time

import avb

from . import avbfx, binread, cutwalk, guard, musicedit, newbin, output, papercut, paths, project as proj, seqbuild, store
from .batchexport import RATES
from .mobid import norm_id

TOOL = "graphics"
PLACES = {f"{v} {h}".replace("middle center", "center"): (x, y) for v, y in (("top", 0), ("middle", 1), ("bottom", 2)) for h, x in (("left", 0), ("center", 1), ("right", 2))}
FONTS = ("/System/Library/Fonts/Supplemental/Baskerville.ttc", "/System/Library/Fonts/Helvetica.ttc")
NEED = "drawing graphics needs the optional extra: pip install 'binrunner[picture]' (pillow)"


def _pil():
    try:
        from PIL import Image, ImageDraw, ImageFont
        return Image, ImageDraw, ImageFont
    except ImportError:
        raise RuntimeError(NEED)


def _spot(frame, box, place, margin):
    (W, H), (w, h), (x, y) = frame, box, PLACES[place]
    low = max(margin, round(H * 0.224)) if H > W and margin else margin          # phones draw their own buttons and text down there
    return (margin, (W - w) // 2, W - w - margin)[x], (margin, (H - h) // 2, H - h - low)[y]


def colour(v, alpha=255):
    m = re.fullmatch(r"#?([0-9a-fA-F]{6})", str(v).strip())
    if not m:
        raise ValueError(f"{v!r} is not a colour: write it as #F4EFE3")
    return tuple(int(m[1][k:k + 2], 16) for k in (0, 2, 4)) + (alpha,)


def title(frame, text, place, margin, size, font, ink, panel):
    """A title card: one row per line of text, wrapped to the frame, on a see-through panel unless panel is 'none'."""
    Image, Draw, Font = _pil()
    f = Font.truetype(font or next(p for p in FONTS if os.path.exists(p)), size)
    im = Image.new("RGBA", frame, (0, 0, 0, 0))
    d = Draw.Draw(im)
    pad = size // 2 if panel != "none" else 0
    room, rows = frame[0] - 2 * margin - 2 * pad, []
    for line in text.splitlines():
        cur = ""
        for w in line.split():
            t = (cur + " " + w).strip()
            if cur and d.textlength(t, font=f) > room:
                rows.append(cur); cur = w
            else:
                cur = t
        rows.append(cur)
    lh = int(size * 1.26)
    w, h = int(max(d.textlength(r, font=f) for r in rows)) + 2 * pad, lh * len(rows) + 2 * pad
    if w > frame[0] or h > frame[1]:
        raise ValueError("the text does not fit in the frame at this size")
    x, y = _spot(frame, (w, h), place, margin)
    if pad:
        d.rounded_rectangle([x, y, x + w, y + h], radius=size // 5, fill=colour(panel, 150))
    for n, r in enumerate(rows):
        rx = x + pad if PLACES[place][0] == 0 else x + (w - d.textlength(r, font=f)) / (2 if PLACES[place][0] == 1 else 1) - (0 if PLACES[place][0] == 1 else pad)
        d.text((rx, y + pad + n * lh), r, font=f, fill=colour(ink))
    return im


def watermark(frame, image, place, margin, width, opacity):
    Image, _, _ = _pil()
    logo = Image.open(paths.check_read(image)).convert("RGBA")
    if logo.getextrema()[3][0] == 255:
        raise ValueError("the logo has no see-through background, so it would show as a box: use a PNG with transparency")
    logo = logo.crop(logo.getchannel("A").getbbox())            # empty borders would put it off its place and size
    logo = logo.resize((width, max(1, round(logo.height * width / logo.width))), Image.LANCZOS)
    if logo.height > frame[1] or width > frame[0]:
        raise ValueError("the logo is larger than the frame at this width")
    logo.putalpha(logo.getchannel("A").point(lambda v: round(v * opacity / 100)))
    im = Image.new("RGBA", frame, (0, 0, 0, 0))
    im.paste(logo, _spot(frame, logo.size, place, margin))
    return im


def make(name, frame, text=None, image=None, place=None, size=None, opacity=70, font=None, ink="#F4EFE3", panel="#0C2540", seconds=None, fade=None,
         margin=None, rate="23.976", out_dir=None, apply=False):
    no = lambda why: {"ok": False, "stage": "make", "refused": why}
    m = re.fullmatch(r"(\d{3,4})\s*[xX]\s*(\d{3,4})", str(frame or "").strip())
    if not m or int(m[1]) % 2 or int(m[2]) % 2:
        return no("frame is the picture size of the project, such as 1080x1920")
    if bool(text) == bool(image):
        return no("give text (a title card) or image (a logo for a watermark), one of the two")
    if not re.fullmatch(r"[\w-]{1,60}", str(name or "")):
        return no("name the graphic: letters, digits, - and _")
    if str(rate) not in RATES:
        return no(f"rate is one of {', '.join(RATES)}")
    place = (place or ("bottom left" if text else "top right")).lower()
    seconds = float(seconds or (5 if text else 180))
    fade = float((0.45 if text else 0) if fade is None else fade)
    W, H = int(m[1]), int(m[2])
    size = int(size or (min(W, H) * (0.054 if text else 0.139)))
    margin = int(min(W, H) * 0.06 if margin is None else margin)
    if place not in PLACES or not 1 <= opacity <= 100 or not 0.5 <= seconds <= 600 or not 0 <= 2 * fade <= seconds or not 8 <= size <= max(W, H) or margin < 0:
        return no(f"place is one of {', '.join(PLACES)}; opacity 1 to 100; seconds 0.5 to 600; the two fades must fit in it")
    try:
        im = title((W, H), text, place, margin, size, font, ink, panel) if text else watermark((W, H), image, place, margin, size, opacity)
        folder = output.check_out_dir(out_dir or os.path.join(output.OUT_ROOT, "GRAPHICS"))
    except (ValueError, RuntimeError, OSError, output.OutputRefused) as e:
        return no(str(e))
    out = os.path.join(folder, f"{name}.mov")
    todo = {"ok": True, "stage": "make", "kind": "title card" if text else "watermark", "file": out, "frame": f"{W}x{H}", "place": place, "seconds": seconds, "fade": fade}
    if os.path.exists(out):
        return {**todo, "ok": False, "refused": f"{name}.mov is already there: give the graphic another name"}
    if not apply:
        return {**todo, "applied": False, "next": "apply=true draws it"}
    os.makedirs(folder, exist_ok=True)
    work = tempfile.mkdtemp(prefix="binrunner-")
    try:
        png, r = os.path.join(work, "card.png"), RATES[str(rate)].replace("//", "/")
        im.save(png)
        vf = "format=yuva444p12le" + (f",fade=t=in:st=0:d={fade}:alpha=1,fade=t=out:st={seconds - fade}:d={fade}:alpha=1" if fade else "")
        p = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-n", "-loop", "1", "-framerate", r, "-t", f"{seconds}", "-i", png, "-vf",
                            "scale=out_color_matrix=bt709," + vf + ",setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709", "-c:v", "prores_ks", "-profile:v", "4444",
                            "-alpha_bits", "16", "-vendor", "apl0", "-r", r, os.path.join(work, "g.mov")], capture_output=True, text=True)
        if p.returncode:
            return {**todo, "ok": False, "refused": "ffmpeg: " + p.stderr[-300:]}
        shutil.copy2(os.path.join(work, "g.mov"), out + ".part")
        os.rename(out + ".part", out)
        shutil.copy2(png, os.path.join(folder, f"{name}.png"))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return {**todo, "applied": True, "still": os.path.join(folder, f"{name}.png"),
            "next": "look at the still, link the file into the project with link_media (Avid open), then stage='plan' with clip and the sequences"}


# ───────── onto the cuts ─────────

def _raster(media):
    for m in media:
        if m["kind"] == "linked" and m.get("path") and paths.exists(m["path"]):
            r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height,pix_fmt", "-of", "json", m["path"]], capture_output=True, text=True)
            s = (json.loads(r.stdout or "{}").get("streams") or [None])[0]
            if s:
                return s["width"], s["height"], bool(re.match(r"yuva|gbrap|rgba|bgra|argb|abgr|ya", s["pix_fmt"]))
    return None


def find_graphic(root, clip, bin=None):
    """(bin path, item) of the graphic's master clip. Avid shows a linked file with alpha as "Matte Key: <name>" and keeps
    the clip itself out of sight in the same bin; both names find it."""
    want, rows = re.sub(r"^matte key:\s*", "", clip.strip(), flags=re.I).lower(), {}
    for p in musicedit._bins(root, bin):
        if not any(i["kind"] in ("clip", "effect") and i["video_tracks"] and want in i["name"].lower() for i in binread.read_bin(p, with_media=False).to_dict()["items"]):
            continue
        work = tempfile.mkdtemp(prefix="binrunner-")
        try:
            with avb.open(shutil.copy2(p, os.path.join(work, "g.avb"))) as f:
                raw = {str(i.mob.mob_id): i.mob for i in f.content.items}
                for k, m in raw.items():
                    if m.mob_type == "MasterMob" and want in (m.name or "").lower() and any(t.media_kind == "picture" for t in m.tracks):
                        media = [{"kind": x.kind, "path": x.path, "media_mob_id": x.media_mob_id} for x in binread._media_for(m, raw)]
                        rows.setdefault(k, (p, {"mob_id": k, "name": m.name, "length": int(m.length), "edit_rate": next(float(t.component.edit_rate) for t in m.tracks if t.media_kind == "picture"), "media": media}))
        finally:
            shutil.rmtree(work, ignore_errors=True)
    rows = [r for r in rows.values() if r[1]["name"].lower() == want] or list(rows.values())
    if len(rows) != 1:
        raise LookupError(f"no clip called {clip!r} in this project: link the graphic first (link_media)" if not rows else
                          f"{clip!r} fits several clips, name one: {sorted({r[1]['name'] for r in rows})[:12]}")
    return rows[0]


def plan(project, clip, sequences=None, bin=None, at=None, seconds=None):
    t0 = time.time()
    root = proj.find_project(project)
    pname = guard.project_name(root)
    no = lambda why, **k: {"ok": False, "stage": "plan", "refused": why, **k}
    gbin, item = find_graphic(root, clip)
    ras = _raster(item["media"])
    if not ras or not ras[2]:
        return no("the graphic's file is not on this Mac" if not ras else f"{item['name']} has no alpha channel: it would cover the picture")
    names = [sequences] if isinstance(sequences, str) else list(sequences or [])
    if names:
        found = [seqbuild.find_sequence(root, n, bin) for n in names]
    elif bin:
        p = proj.resolve_bin(root, bin)
        found = [(p, i) for i in binread.read_bin(p, with_media=False).to_dict()["items"] if i["kind"] == "sequence"]
    else:
        return no("name the cuts, or a bin to put the graphic on every sequence in it")
    start_s = musicedit.seconds(at) if at is not None else 0.0
    jobs, skipped, seen = [], [], set()
    for p, it in found:
        if it["mob_id"] in seen:
            continue
        seen.add(it["mob_id"])
        fps = seqbuild.exact_rate(it["edit_rate"])
        start = int(round(start_s * fps))
        whole = at is None and seconds is None
        n = it["length"] - start if whole else min(it["length"] - start, int(round(float(seconds) * fps)) if seconds else item["length"])
        why = (f"the cut runs at {it['edit_rate']}, the graphic at {item['edit_rate']}" if abs(seqbuild.exact_rate(item["edit_rate"]) - fps) > 0.01 else
               f"the cut is shorter than {start_s:g} s" if n <= 0 else
               f"the graphic lasts {item['length'] / fps:.0f} s, {n / fps:.0f} s are needed: make a longer one" if n > item["length"] else None)
        if why:
            skipped.append({"cut": it["name"], "why": why}); continue
        jobs.append({"source_bin": os.path.relpath(p, root), "sequence": it["name"], "mob_id": it["mob_id"], "frames_total": it["length"], "start": start, "len": n,
                     "track": video_tracks(p, it["mob_id"]) + 1, "fps": fps})
    if not jobs:
        return no("the graphic fits none of these cuts", skipped=skipped)
    out = os.path.join(newbin.REPORT_DIR, pname, "graphics_" + dt.datetime.now().strftime("%y%m%d_%H%M%S_%f")[:20])
    os.makedirs(out)
    json.dump({"when": dt.datetime.now().isoformat(timespec="seconds"), "clip": item["name"], "clip_bin": os.path.relpath(gbin, root), "clip_id": item["mob_id"],
               "source": musicedit._stamp(item), "raster": ras[:2], "jobs": jobs}, open(os.path.join(out, "run.json"), "w"), indent=1)
    store.log_run(store.connect(), TOOL, pname, t0, True, f"plan: {item['name']} on {len(jobs)} cuts", {"run": out})
    return {"ok": True, "stage": "plan", "run": out, "graphic": item["name"], "cuts": [{"cut": j["sequence"], "from": round(j["start"] / j["fps"], 2),
            "seconds": round(j["len"] / j["fps"], 2), "track": f"V{j['track']}"} for j in jobs], "skipped": skipped,
            "next": "stage='build' with apply=true (Avid closed) writes copies with the graphic in a new bin"}


def video_tracks(bin_path, mob_id):
    """The highest video track something plays on."""
    work = tempfile.mkdtemp(prefix="binrunner-")
    try:
        with avb.open(shutil.copy2(bin_path, os.path.join(work, "s.avb"))) as f:
            seq = next(i.mob for i in f.content.items if norm_id(str(i.mob.mob_id)) == norm_id(mob_id))
            return max([t.index for t in seq.tracks if t.media_kind == "picture" and seqbuild.parts(t)] or [1])
    finally:
        shutil.rmtree(work, ignore_errors=True)


def write_bin(root, r, out_path, tag):
    with seqbuild.Build(out_path) as b:
        for j in r["jobs"]:
            mobs, gmobs = b.open(os.path.join(root, j["source_bin"])), b.open(os.path.join(root, r["clip_bin"]))
            old, card = mobs[norm_id(j["mob_id"])], gmobs[norm_id(r["clip_id"])]
            b.carry(mobs, old)
            b.hidden.setdefault(norm_id(r["clip_id"]), card)
            b.carry(gmobs, card)
            seq = b.clone(old, f"{re.sub(r'_BR$', '', j['sequence'])}_GFX_{tag}_BR")
            for o in papercut._walk(seq):
                b.keep(o)
            rate, tr = seq.edit_rate, list(seq.tracks)
            t = next((t for t in tr if t.media_kind == "picture" and t.index == j["track"]), None)
            if t is None:
                t = next(x for x in old.tracks if x.media_kind == "picture").copy(b.g)
                t.index = j["track"]
                t.lock_number = 0
                for o in papercut._walk(t):
                    b.keep(o)
                tr.insert(max(k for k, x in enumerate(tr) if x.media_kind == "picture") + 1, t)
            fx = avbfx.graphic(b.g, b.keep, card.mob_id, r["clip"], 0, j["len"], r["raster"], rate)
            tail = j["frames_total"] - j["start"] - j["len"]
            b.lay(seq, t, ([b.filler("picture", j["start"], rate)] if j["start"] else []) + [fx] + ([b.filler("picture", tail, rate)] if tail else []), rate)
            for x in tr:                                               # Avid shows the track its monitor is on, and all below it
                s = x.property_data.get("session_attr") if x.media_kind == "picture" else None
                if s is not None:
                    s["_MONSTATE"] = int(x is t)
                    b.keep(s); b.keep(x)
            seq.tracks = tr
        return b.write()


def verify(root, path, ids, r):
    """The graphic is where it was planned, and everything else plays as it did."""
    out, bad = seqbuild.check(path), []
    key = lambda u: (u["track"], u["rec"], u["len"], norm_id(u["mob"]), u["src_in"])
    with avb.open(path) as f:
        mobs = {norm_id(str(i.mob.mob_id)): i.mob for i in f.content.items}
        for j, sid in zip(r["jobs"], ids):
            t = next(t for t in mobs[norm_id(sid)].tracks if t.media_kind == "picture" and t.index == j["track"])
            got = [(pos, n, x.property_data.get("effect_id"), {norm_id(str(o.mob_id)) for o in papercut._walk(x) if type(o).__name__ == "SourceClip"}) for pos, n, x in seqbuild.parts(t)]
            if got != [(j["start"], j["len"], avbfx.MATTE_KEY, {norm_id(r["clip_id"])})]:
                bad.append(f"{j['sequence']}: V{j['track']} reads back as {got}")
            was = [key(u) for u in cutwalk.walk(os.path.join(root, j["source_bin"]), j["mob_id"])["uses"]]
            now = [key(u) for u in cutwalk.walk(path, sid)["uses"] if u["track"] != f"V{j['track']}"]
            if sorted(was) != sorted(now):
                bad.append(f"{j['sequence']}: the cut is not the same as before")
    out["readback_mismatches"] = bad[:10]
    out["ok"] = out["ok"] and not bad
    return out


def build(project, run=None, apply=False):
    t0 = time.time()
    root = proj.find_project(project)
    pname = guard.project_name(root)
    run = newbin.run_folder(pname, "graphics", run)
    r = json.load(open(os.path.join(run, "run.json")))
    tag, bin_name, dest = newbin.next_name(root, "BR GFX", dt.datetime.now().strftime("%y%m%d"))
    todo = {"ok": True, "stage": "build", "run": run, "bin": os.path.relpath(dest, root), "graphic": r["clip"], "cuts": len(r["jobs"]), "names": [j["sequence"] for j in r["jobs"]][:20]}
    if not apply:
        return {**todo, "applied": False, "next": "apply=true writes this bin (Avid must be closed)"}
    newbin.check_target(root, dest, "the cuts with the graphic")
    if musicedit._stamp(find_graphic(root, r["clip"], r["clip_bin"][:-4])[1]) != r["source"]:
        return {"ok": False, "stage": "build", "refused": "the graphic changed since this plan was made: run stage='plan' again"}
    for j in r["jobs"]:
        src = os.path.join(root, j["source_bin"])
        now = next((i for i in binread.read_bin(src, with_media=False).to_dict()["items"] if i["mob_id"] == j["mob_id"]), None)
        if not now or now["length"] != j["frames_total"] or video_tracks(src, j["mob_id"]) + 1 != j["track"]:
            return {"ok": False, "stage": "build", "refused": f"{j['sequence']} changed since this plan was made: run stage='plan' again"}
    work = tempfile.mkdtemp(prefix="graphics-", dir=os.path.expanduser("~/.binrunner"))
    try:
        built = os.path.join(work, bin_name)
        ids = write_bin(root, r, built, tag)
        v = verify(root, built, ids, r)
        if not v["ok"]:
            return {"ok": False, "stage": "build", "refused": "the bin did not pass its checks; nothing was written", "detail": v}
        h, why = newbin.place(root, built, dest, TOOL, run)
        if why:
            return {**todo, "ok": False, "applied": False, "refused": why}
    finally:
        shutil.rmtree(work, ignore_errors=True)
    json.dump({**todo, "mob_ids": ids, "sha256": h, "verify": v}, open(os.path.join(run, "receipt.json"), "w"), indent=1)
    store.log_run(store.connect(), TOOL, pname, t0, True, f"build: {todo['bin']} ({todo['cuts']} cuts)", {"run": run})
    return {**todo, "applied": True, "sha256": h, "verify": v, "undo": f"delete {os.path.relpath(dest, root)} with Avid closed",
            "next": f"open {pname} in Avid: the cuts with the graphic are in {todo['bin']}"}


def graphics(project=None, stage="plan", apply=False, name=None, frame=None, text=None, image=None, place=None, size=None, opacity=70, font=None,
             ink="#F4EFE3", panel="#0C2540", seconds=None, fade=None, margin=None, rate="23.976", clip=None, sequences=None, bin=None, at=None, run=None):
    if stage == "make":
        return make(name, frame, text, image, place, size, opacity, font, ink, panel, seconds, fade, margin, rate, None, apply)
    if not project:
        return {"ok": False, "stage": stage, "refused": "name the project"}
    if stage == "plan":
        return plan(project, clip, sequences, bin, at, seconds) if clip else {"ok": False, "stage": "plan", "refused": "stage='plan' needs clip (the linked graphic)"}
    if stage == "build":
        return build(project, run, apply)
    return {"ok": False, "refused": f"unknown stage {stage!r} (make, plan, build)"}
