"""Music registry (the editor 2026-11-16): the source of truth for what a music file IS, keyed by the source file's name.

Clip names come from however a file was imported ('Beyonce_VBmMU_iwe6U_audio48k.wav'); the cue sheet must not
depend on them. One entry per source file: title, artist, version, explicit, composer, publisher, pro, licence,
source (where it came from), status:
  proposed   Binrunner's best guess (YouTube page title via oEmbed when the file name carries a video id,
             else the file's own tags, else the file name). NOT verified.
  confirmed  a person said so (music_registry action='set' / 'confirm').
File: ~/.binrunner/music/registry.yaml (local, never the NAS). reconcile() only ADDS missing entries; it never
changes a confirmed one.
"""
from __future__ import annotations
import datetime as dt, json, os, re, subprocess, urllib.parse, urllib.request

import yaml

from .cutwalk import nfc

REG = os.path.expanduser(os.environ.get("BINRUNNER_MUSIC_REGISTRY", "~/.binrunner/music/registry.yaml"))
FIELDS = ("title", "artist", "version", "explicit", "composer", "publisher", "pro", "licence", "source", "note")
YT_ID = re.compile(r"_([A-Za-z0-9_-]{11})_audio48k$")
CHANNEL_JUNK = re.compile(r"\s*(VEVO| - Topic|Official)$", re.I)


def key(path_or_name):
    return nfc(os.path.basename(path_or_name or ""))


def load():
    if not os.path.exists(REG):
        return {}
    return {e["file"]: e for e in (yaml.safe_load(open(REG, encoding="utf-8")) or []) if e.get("file")}


def save(reg):
    os.makedirs(os.path.dirname(REG), exist_ok=True)
    tmp = REG + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        yaml.safe_dump(sorted(reg.values(), key=lambda e: e["file"].lower()), f, allow_unicode=True, sort_keys=False, width=200)
    os.replace(tmp, REG)


def _oembed(video_id, timeout=10):
    from . import config
    if str(config.setting("youtube_lookup", True)).lower() == "false":
        return None
    q = urllib.parse.urlencode({"format": "json", "url": f"https://www.youtube.com/watch?v={video_id}"})
    try:
        with urllib.request.urlopen("https://www.youtube.com/oembed?" + q, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def _tags(path):
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags=title,artist,composer,publisher",
                              "-of", "json", path], capture_output=True, text=True, timeout=20).stdout
        return {k.lower(): v for k, v in ((json.loads(out).get("format") or {}).get("tags") or {}).items()}
    except Exception:
        return {}


def _from_text(text, channel=""):
    """(artist, title, version, explicit) from a page title or a tag title: strips the artist prefix, version and
    quality words, a trailing '| Channel', stray quotes."""
    from .cuesheet import parse_title_x
    t0 = re.sub(r"[\"\u201c\u201d]\s*(instrumental|karaoke)\s*[\"\u201c\u201d]", "(Instrumental)", text or "", flags=re.I)
    parts = [p.strip() for p in t0.replace("/", "-").split("|")]
    if len(parts) > 1:
        norm = lambda s: re.sub(r"[^a-z0-9]", "", s.lower())
        ch = norm(channel)
        parts = [p for i, p in enumerate(parts) if i == 0 or not (ch and norm(p) and (norm(p) in ch or ch in norm(p)))]
        t0 = " | ".join(parts)
    a, t, v, _k, x = parse_title_x(t0 + ".x")
    return a, t.strip(" \"\u201c\u201d'|-"), v, bool(x)


def propose(path, online=True):
    """Best guess for one file. Never confirmed."""
    from .cuesheet import parse_title_x
    name = key(path)
    stem = os.path.splitext(name)[0]
    artist, title, version, _k, explicit = parse_title_x(path)
    e = {"file": name, "title": title, "artist": artist, "version": version, "explicit": bool(explicit), "composer": "",
         "publisher": "", "pro": "", "licence": "", "source": "", "status": "proposed", "basis": "file name"}
    m = YT_ID.search(stem)
    if m and online:
        o = _oembed(m.group(1))
        if o and o.get("title"):
            a2, t2, v2, x2 = _from_text(o["title"], o.get("author_name") or "")
            ch = CHANNEL_JUNK.sub("", o.get("author_name") or "").strip()
            e.update(title=t2 or title, artist=a2 or ch, explicit=bool(explicit or x2),
                     version="Instrumental" if "Instrumental" in (version, v2) else "Original",
                     source=f"https://www.youtube.com/watch?v={m.group(1)}", basis="YouTube page title",
                     source_title=o["title"], source_channel=o.get("author_name") or "")
            return e
        e["source"] = f"https://www.youtube.com/watch?v={m.group(1)}"
        e["basis"] = "file name (no YouTube title)"
    if path and os.path.exists(path):
        t = _tags(path)
        if t.get("title"):
            a3, t3, v3, x3 = _from_text(t["title"])
            e.update(title=t3 or t["title"], artist=t.get("artist") or a3 or artist, composer=t.get("composer", ""),
                     publisher=t.get("publisher", ""), basis="file tags", explicit=bool(e["explicit"] or x3),
                     version="Instrumental" if "Instrumental" in (version, v3) else "Original")
    return e


def reconcile(paths, online=True, write=True, refresh=False):
    """Add a proposed entry for every file not in the registry (refresh=True also re-proposes entries nobody has
    confirmed). Never changes a confirmed entry. Returns {added, known, entries}."""
    reg = load()
    added = []
    for p in sorted(set(paths), key=lambda x: key(x).lower()):
        k = key(p)
        if not k or (k in reg and not (refresh and reg[k].get("status") != "confirmed")):
            continue
        reg[k] = {**propose(p, online), "added": dt.date.today().isoformat()}
        added.append(k)
    if write and added:
        save(reg)
    ks = [key(p) for p in paths]
    return {"added": added, "known": len(set(ks)) - len(added),
            "entries": [reg[k] for k in sorted(set(ks), key=str.lower) if k in reg]}


def set_entry(file, confirm=True, **fields):
    reg = load()
    k = key(file)
    e = reg.get(k) or {"file": k, "status": "proposed"}
    bad = [f for f in fields if f not in FIELDS]
    if bad:
        raise ValueError(f"unknown field(s) {bad}; allowed: {FIELDS}")
    e.update({f: v for f, v in fields.items() if v is not None})
    if confirm:
        e["status"] = "confirmed"
        e["confirmed"] = dt.date.today().isoformat()
        e.pop("basis", None)
    reg[k] = e
    save(reg)
    return e


def music_registry(action="list", project=None, sequence=None, file=None, files=None, online=True, refresh=False, **fields):
    """list | reconcile (project[, sequence]: every music file the cut uses) | set (file + fields -> confirmed) |
    confirm (files: accept the proposals as they are)."""
    if action == "list":
        reg = load()
        return {"registry": REG, "entries": sorted(reg.values(), key=lambda e: e["file"].lower()),
                "proposed": sum(1 for e in reg.values() if e.get("status") != "confirmed")}
    if action == "reconcile":
        from .cuesheet import cue_sheet
        cs = cue_sheet(project, sequence, write_file=False)
        r = reconcile(cs.get("music_files") or [], online=online, refresh=refresh)
        return {"registry": REG, "sequence": cs["sequence"], **r,
                "to_confirm": [e["file"] for e in r["entries"] if e.get("status") != "confirmed"]}
    if action == "set":
        return {"registry": REG, "entry": set_entry(file, **fields)}
    if action == "confirm":
        return {"registry": REG, "confirmed": [set_entry(f)["file"] for f in (files or ([file] if file else []))]}
    return {"ok": False, "refused": f"unknown action {action!r}"}
