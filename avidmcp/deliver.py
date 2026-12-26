"""Upload files from a finished master: one encode per platform, to the platform's own published upload specification.

Specifications read 2026-12-22: Meta "IG User Media, Reel Specifications" and "Reels Publishing API"; TikTok "Content
Posting API Media Requirements"; YouTube Help "Recommended upload encoding settings".
Sound gets one gain for the whole file, toward -14 LUFS with the true peak under -1 dBTP. Nothing is compressed or limited,
so the mix stays as it was made. A file that exists is never overwritten."""
import json, os, re, struct, subprocess

from . import paths

PRESETS = {
    "instagram": {"vb": 12, "maxrate": 20, "gop_s": 2.0, "ab": 128, "max_s": 90, "min_s": 3, "max_bytes": None},
    "tiktok": {"vb": 16, "maxrate": 24, "gop_s": 2.0, "ab": 192, "max_s": 600, "min_s": 0, "max_bytes": 4 * 1024 ** 3},
    "youtube": {"vb": 8, "maxrate": 12, "gop_s": 0.5, "ab": 384, "max_s": 12 * 3600, "min_s": 0, "max_bytes": None},
}
TARGET_LUFS, PEAK_CEIL, GAIN_CEIL = -14.0, -1.0, -2.0          # aims the peak at -2: the AAC encode can overshoot by up to 0.7 dB
LONG_SIDE = 1920
B_DELAY, AAC_PRIMING = 2, 1024                                 # frames x264 holds back; samples of silence the AAC encoder puts first


def platforms_of(names):
    names = [names] if isinstance(names, str) else list(names or [])
    out = [n.strip().lower() for x in names for n in str(x).split(",") if n.strip()]
    bad = [n for n in out if n not in PRESETS]
    if bad:
        raise ValueError(f"unknown platform {', '.join(bad)}; known: {', '.join(PRESETS)}")
    return list(dict.fromkeys(out))


def probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration,size:stream=codec_type,codec_name,profile,width,height,pix_fmt,"
                        "r_frame_rate,has_b_frames,start_time,sample_rate,channels,bit_rate,color_primaries,color_transfer,color_space,field_order",
                        "-of", "json", path], capture_output=True, text=True)
    d = json.loads(r.stdout or "{}")
    pick = lambda k: next((s for s in d.get("streams") or [] if s.get("codec_type") == k), None)
    return pick("video"), pick("audio"), d.get("format") or {}


def loudness(path):
    """(LUFS, true peak in dBTP); (None, None) for a silent file."""
    r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-i", path, "-map", "0:a:0", "-af", "ebur128=peak=true:framelog=quiet", "-f", "null", "-"],
                       capture_output=True, text=True)
    t = r.stderr[r.stderr.rfind("Summary"):]
    i, p = re.search(r"I:\s*(-?[\d.]+) LUFS", t), re.search(r"Peak:\s*(-?[\d.]+) dBFS", t)
    return (float(i[1]), float(p[1])) if i and p and float(i[1]) > -69 else (None, None)


def atoms(path):
    """Top-level MP4 atoms in order, and whether moov holds an edit list."""
    order, elst, size, pos = [], False, os.path.getsize(path), 0
    with open(path, "rb") as f:
        while pos < size:
            f.seek(pos); h = f.read(8)
            if len(h) < 8:
                break
            n, typ = struct.unpack(">I4s", h)
            if n == 1:
                n = struct.unpack(">Q", f.read(8))[0]
            if n < 8:
                break
            order.append(typ.decode("latin1"))
            if typ == b"moov":
                f.seek(pos); elst = b"elst" in f.read(n)
            pos += n
    return order, elst


def frame(w, h):
    """The size to encode: the master's own shape, its long side at most 1920, both sides even."""
    k = min(1.0, LONG_SIDE / max(w, h))
    return int(round(w * k / 2)) * 2, int(round(h * k / 2)) * 2


def sound_delay(num, den):
    """Samples of silence that start the sound with the picture. Without an edit list (Meta and TikTok refuse one) the
    first frame plays B_DELAY frames into the file, while the sound would play right after the AAC encoder's own silence."""
    return max(0, round(B_DELAY * den / num * 48000) - AAC_PRIMING)


def refusals(v, a, seconds, platform):
    """Why a master cannot go to this platform."""
    p, out = PRESETS[platform], []
    if v is None or a is None:
        return ["the master has no " + ("picture" if v is None else "sound")]
    num, den = map(int, v["r_frame_rate"].split("/"))
    if a.get("channels") != 2:
        out.append(f"the sound is {a.get('channels')} channel{'' if a.get('channels') == 1 else 's'}, not stereo")
    if not 23 <= num / den <= 60:
        out.append(f"frame rate {num / den:.3f} is outside 23 to 60")
    if v.get("field_order", "progressive") not in ("progressive", "unknown"):
        out.append("the picture is interlaced")
    if not p["min_s"] <= seconds <= p["max_s"]:
        out.append(f"{seconds:.1f} s is outside {platform}'s {p['min_s']} to {p['max_s']} s")
    if platform in ("instagram", "tiktok") and v["width"] > v["height"]:
        out.append(f"{v['width']}x{v['height']} is landscape; {platform} plays vertical")
    return out


def encode(master, platform, out):
    master, p = paths.check_read(master), PRESETS[platform]
    v, a, fmt = probe(master)
    seconds = float(fmt.get("duration") or 0)
    bad = refusals(v, a, seconds, platform)
    if bad:
        return {"platform": platform, "ok": False, "problems": bad}
    if os.path.exists(out):
        return {"platform": platform, "ok": False, "exists": True, "file": out, "problems": ["already there: " + os.path.basename(out)]}
    os.makedirs(os.path.dirname(out), exist_ok=True)
    num, den = map(int, v["r_frame_rate"].split("/"))
    w, h = frame(v["width"], v["height"])
    lufs, peak = loudness(master)
    gain = 0.0 if lufs is None else round(min(TARGET_LUFS - lufs, GAIN_CEIL - peak), 2)
    gop, part = max(1, round(num / den * p["gop_s"])), out + ".part.mp4"
    try:
        for attempt in range(4):
            r = subprocess.run(["ffmpeg", "-nostdin", "-y", "-hide_banner", "-nostats", "-v", "error", "-i", master, "-map", "0:v:0", "-map", "0:a:0",
                                "-vf", f"scale={w}:{h}:flags=lanczos:in_color_matrix=bt709:out_color_matrix=bt709,setsar=1,format=yuv420p,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv",
                                "-map_metadata", "-1", "-map_chapters", "-1", "-c:v", "libx264", "-profile:v", "high", "-preset", "slow",
                                "-b:v", f"{p['vb']}M", "-maxrate", f"{p['maxrate']}M", "-bufsize", f"{p['vb'] * 2}M",
                                "-x264-params", f"open-gop=0:keyint={gop}:min-keyint={gop}:scenecut=0:bframes=2:b-adapt=0:cabac=1",
                                "-r", f"{num}/{den}", "-fps_mode", "cfr", "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
                                "-color_range", "tv", "-af", f"volume={gain}dB,aresample=48000,adelay={sound_delay(num, den)}S:all=1", "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", f"{p['ab']}k",
                                "-movflags", "+faststart", "-use_editlist", "0", part], capture_output=True, text=True)
            if r.returncode or not os.path.exists(part):
                return {"platform": platform, "ok": False, "problems": ["ffmpeg: " + r.stderr[-300:]]}
            got, top = loudness(part)
            if top is None or top <= PEAK_CEIL or attempt == 3:
                break
            gain = round(gain - (top - PEAK_CEIL) - 0.3, 2)          # the AAC encode overshot: the same file again, a little lower
        failed = check(part, platform, (w, h), v["r_frame_rate"], seconds, top)
        os.rename(part, out)
    finally:
        if os.path.exists(part):
            os.remove(part)
    return {"platform": platform, "ok": not failed, "file": out, "problems": failed, "size": [w, h], "seconds": round(seconds, 2),
            "mb": round(os.path.getsize(out) / 1e6, 1), "gain_db": gain, "lufs": got, "true_peak": top}


def check(path, platform, size, rate, seconds, peak):
    """What the finished file misses of the platform's specification."""
    p, (v, a, fmt), (order, elst) = PRESETS[platform], probe(path), atoms(path)
    num, den = map(int, rate.split("/"))
    lead = float(v.get("start_time") or 0) - float(a.get("start_time") or 0)
    tests = {"sound starts with the picture": abs(lead - (sound_delay(num, den) + AAC_PRIMING) / 48000) < 0.002, "H.264 High": v["codec_name"] == "h264" and v.get("profile") == "High", "4:2:0 8-bit": v["pix_fmt"] == "yuv420p",
             f"{size[0]}x{size[1]}": (v["width"], v["height"]) == tuple(size), "frame rate kept": v["r_frame_rate"] == rate,
             "progressive": v.get("field_order", "progressive") == "progressive",
             "BT.709": (v.get("color_primaries"), v.get("color_transfer"), v.get("color_space")) == ("bt709",) * 3,
             "AAC 48 kHz stereo": (a["codec_name"], a["sample_rate"], a["channels"]) == ("aac", "48000", 2),
             "index at the front": "moov" in order and "mdat" in order and order.index("moov") < order.index("mdat"), "no edit list": not elst,
             "length kept": abs(float(fmt["duration"]) - lead - seconds) < 0.1, "true peak under -1 dBTP": peak is None or peak <= PEAK_CEIL + 0.05,
             "bitrate under the maximum": int(v.get("bit_rate") or 0) <= p["maxrate"] * 1_000_000,
             "file size": p["max_bytes"] is None or int(fmt["size"]) <= p["max_bytes"]}
    return ["not met: " + k for k, ok in tests.items() if not ok]
