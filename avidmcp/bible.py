"""The show bible: the house rules every Binrunner check lints against.

Two layers, both YAML in ~/.binrunner/bibles/ (never inside an Avid project):
  _house.yaml          the editor's own conventions, shared by every show
  <Project>.yaml       one per Avid project (file name = project folder name);
                       `extends: _house` merges the house file underneath it.
Merge rule: mappings merge key by key; lists and scalars in the show file
replace the house value.

Schema v1 (keys; all optional except show.name in a project bible):
  show:          {name, code, client, network, status, format: {fps, raster, codec}}
  cast:          [{name, code, aliases: [], release: RELEASED|NOT_RELEASED|PENDING,
                   minor: bool, mics: []}]
  naming:        {sequence, sequence_junk_suffixes: [], interview, tape, scene}  (regexes)
  bins:          {required: [], allow_extra: bool, never_touch: [], binrunner_prefix}
  tracks:        {video: {V1: ...}, audio: {A1-A8: ...}}
  locator_colors / clip_colors: {colour-or-hex: meaning}
  legal:         {flags: [str | {flag, terms: 'a|b "phrase"', who}], same_first_name: [], third_party_dirs: []}
  format:        {trt: 'M:SS[:FF]', trt_tolerance: 'M:SS', acts: [{name, min, max}]}   (act_timing)
  cue_sheet:     {music_dirs: [...], sfx_dirs: [...]}
  ghost_clips:   {name_pattern, rule}
  notes:         free text
"""
import copy, os, re

import yaml

BIBLE_DIR = os.path.expanduser(os.environ.get("BINRUNNER_BIBLES", "~/.binrunner/bibles"))
KNOWN = {"organisation", "sequence_labels", "online_cleanup",   # 2026-11-13 (the editor)
         "show", "extends", "version", "cast", "naming", "bins", "tracks", "locator_colors",
         "clip_colors", "legal", "ghost_clips", "notes", "decisions_open", "transcripts", "notes_in",
         "outputs", "cue_sheet", "format"}
RELEASE = {"RELEASED", "NOT_RELEASED", "PENDING"}


class BibleError(ValueError):
    pass


def path_for(name):
    return os.path.join(BIBLE_DIR, f"{name}.yaml")


def _merge(base, over):
    if isinstance(base, dict) and isinstance(over, dict):
        out = copy.deepcopy(base)
        for k, v in over.items():
            out[k] = _merge(out.get(k), v) if k in out else copy.deepcopy(v)
        return out
    return copy.deepcopy(over)


def _regexes(b):
    naming = b.get("naming") or {}
    for k, v in naming.items():
        if isinstance(v, str):
            yield f"naming.{k}", v
        elif isinstance(v, list):
            for i, x in enumerate(v):
                yield f"naming.{k}[{i}]", x
    gc = (b.get("ghost_clips") or {}).get("name_pattern")
    if gc:
        yield "ghost_clips.name_pattern", gc


def validate(b, is_project=True):
    if not isinstance(b, dict):
        return ["bible must be a mapping"]
    errs = [f"unknown key: {k}" for k in b if k not in KNOWN]
    if is_project and not (b.get("show") or {}).get("name"):
        errs.append("show.name is required")
    for where, rx in _regexes(b):
        try:
            re.compile(rx)
        except re.error as e:
            errs.append(f"{where}: bad regex {rx!r}: {e}")
    codes = set()
    for c in b.get("cast") or []:
        if not c.get("name") or not c.get("code"):
            errs.append(f"cast entry needs name and code: {c}")
            continue
        if c["code"] in codes:
            errs.append(f"duplicate cast code {c['code']}")
        codes.add(c["code"])
        if c.get("release") and c["release"] not in RELEASE:
            errs.append(f"cast {c['code']}: release must be one of {sorted(RELEASE)}")
    req = (b.get("bins") or {}).get("required")
    if req is not None and not isinstance(req, list):
        errs.append("bins.required must be a list")
    return errs


def _read(path):
    with open(path) as f:
        return yaml.safe_load(f) or {}


def load(project_name, resolve=True, _depth=0):
    """Return the merged bible for a project, or None if it has none."""
    p = path_for(project_name)
    if not os.path.exists(p):
        return None
    b = _read(p)
    errs = validate(b)
    if errs:
        raise BibleError(f"{p}: " + "; ".join(errs))
    if resolve and b.get("extends"):
        hp = path_for(b["extends"])
        if not os.path.exists(hp):
            raise BibleError(f"{p}: extends {b['extends']!r} but {hp} is missing")
        house = _read(hp)
        herrs = validate(house, is_project=False)
        if herrs:
            raise BibleError(f"{hp}: " + "; ".join(herrs))
        if house.get("extends") and _depth < 4:    # chains: duplicate -> show -> _house
            house = load(b["extends"], resolve=True, _depth=_depth + 1)
        b = _merge(house, b)
    return b
