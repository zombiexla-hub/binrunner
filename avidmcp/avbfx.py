"""Effects written from nothing: the objects Avid itself makes for an Audio Dissolve, clip gain and a 3D Warp resize
(read from cuts made in Media Composer), so a sequence built offline needs no Avid-made cut to copy them from."""
import math, uuid

DISSOLVE = "BLEND_AUDIO_DISSOLVE"
_LEVEL = uuid.UUID("8ba0916a-7c0b-41e4-b2da-c817048cbf5d")
_CURVE = uuid.UUID("8134fc48-3bd6-4904-9520-7a6360cc7127")
_LAST = uuid.UUID("8af7a5dc-367b-4919-afc7-5ca00a5bd558")
_PLUGIN = {"_EFFECT_PLUGIN_CACHE_INFO": "AVX2AudioDissolve ### Blend ### AVX2 ### Version 1.0",
           "_EFFECT_PLUGIN_TYPE": "AVX2", "_EFFECT_PLUGIN_NAME": "Audio Dissolve", "_EFFECT_PLUGIN_CLASS": "Blend",
           "_EFFECT_PLUGIN_MANUFACTURER_ID": "", "_EFFECT_PLUGIN_MANUFACTURER_NAME": "", "_EFFECT_PLUGIN_PRODUCT_ID": "",
           "_EFFECT_PLUGIN_PRODUCT_NAME": "", "_EFFECT_PLUGIN_VERSION": "1.0", "_EFFECT_PLUGIN_SKU": "",
           "_ATN_AUDIO_DISSOLVE_CURVETYPE": 0}


def _new(g, keep, cls, **props):
    o = getattr(g.create, cls)()
    for k, v in props.items():
        o.property_data[k] = v
    return keep(o)


def _attrs(g, keep, values):
    a = _new(g, keep, "Attributes")
    for k, v in values.items():
        a[k] = v
    return a


def _params(g, keep, *rows):
    plist = g.create.ParameterList()
    for uid, kind, value, *more in rows:
        control, sig = (list(more) + [None, True][len(more):])
        plist.append(_new(g, keep, "ParameterItem", uuid=uid, value_type=kind, value=value, name="", enable=True,
                          control_track=control, contribs_to_sig=sig))
    return keep(plist)


def _keyframes(g, keep, levels):
    keys = [_new(g, keep, "EffectParam", percent_time=at, level=lv, pos_x=0, floor_x=0, ceil_x=1000, pos_y=0, floor_y=0,
                 ceil_y=1000, scale_x=65536, scale_y=65536, crop_left=0, crop_right=0, crop_top=0, crop_bottom=0,
                 box=[-32768000, 32768000, -32768000, 32768000], box_xscale=False, box_yscale=False, box_xpos=False,
                 box_ypos=False, border_width=0, border_soft=0, splill_gain2=0, splill_gain=0, splill_soft2=0, splill_soft=0,
                 enable_key_flags=0, colors=[], user_param=bytearray(), selected=True) for at, lv in zip((0, 1 << 30), levels)]
    return _new(g, keep, "EffectParamList", orig_length=-1, window_offset=0, keyframe_size=168, parameters=keys)


def dissolve(g, keep, length, cutpoint, rate):
    """An Avid Audio Dissolve of `length` frames; the cut sits `cutpoint` frames into it (length = it ends on the cut).
    In the sequence both neighbours hold the overlap: each one's length includes the whole dissolve."""
    attrs = _attrs(g, keep, _PLUGIN)
    points = [_new(g, keep, "ParamControlPoint", offset=[n, 1], timescale=4, value=float(n), pp=[]) for n in (0, 1)]
    ramp = _new(g, keep, "ParamClip", left_bob=None, right_bob=None, edit_rate=rate, name=None, effect_id=None,
                attributes=None, session_attrs=None, precomputed=None, param_list=None, length=length, interp_kind=3,
                value_type=2, control_points=points, extrap_kind=1, fields=1)
    ramp.media_kind_id = 10
    plist = _params(g, keep, (_LEVEL, 2, 0.0, ramp), (_CURVE, 1, 0), (_LAST, 1, 1, None, False))
    kf = _keyframes(g, keep, (0, 1 << 30))
    tracks = [_new(g, keep, "Track", lock_number=0) for _ in range(2)]
    fx = _new(g, keep, "TransitionEffect", left_bob=None, right_bob=None, edit_rate=rate, name=None, effect_id=DISSOLVE,
              attributes=attrs, session_attrs=None, precomputed=None, param_list=plist, mc_mode=1, length=length,
              num_scalars=0, tracks=tracks, cutpoint=cutpoint, left_length=15, right_length=15, info_version=2,
              info_current=0, info_smooth=0, info_color_item=1, info_quality=1, info_is_reversed=0, info_aspect_on=False,
              keyframes=kf, info_force_software=False, info_never_hardware=False, trackman=None)
    fx.media_kind_id = 2
    return fx


UNITY = 1 << 29            # clip gain 0 dB (checked against cuts mixed by hand: 301904700 is -5 dB)


TOP_DB = 12.0                 # the bin keeps this level in 31 bits: +12 dB is the most it holds


def level(db):
    if db > TOP_DB:
        raise ValueError(f"clip gain of {db:+} dB: a bin holds +{TOP_DB:g} dB at most")
    return int(round(UNITY * 10 ** (db / 20.0)))


def to_db(value):
    return round(20 * math.log10(value / UNITY), 1) if value > 0 else -math.inf


def gain(g, keep, clip, db, rate):
    """`clip` with Avid clip gain of `db` on it."""
    t = _new(g, keep, "Track", index=1, lock_number=0, component=clip)
    fx = _new(g, keep, "PanVolumeEffect", left_bob=None, right_bob=None, edit_rate=rate, name=None,
              effect_id="Audio Pan Volume", attributes=_attrs(g, keep, {"_IGNORE_TRACKING": 0}), session_attrs=None,
              precomputed=None, param_list=None, mc_mode=0, length=int(clip.length), num_scalars=0, tracks=[t], left_length=15,
              right_length=15, info_version=2, info_current=0, info_smooth=0, info_color_item=1, info_quality=1,
              info_is_reversed=0, info_aspect_on=False, keyframes=None, info_force_software=False, info_never_hardware=False,
              trackman=None, level=level(db), pan=16384, suppress_validation=False, level_set=True, pan_set=False,
              supports_seperate_gain=1, is_trim_gain_effect=0)
    fx.media_kind_id = 2
    return fx


_WARP = {"_BORDER_FIXED": 0, "_EFFECT_PLUGIN_TYPE": "AVX2", "_EFFECT_PLUGIN_NAME": "3DWarp", "_EFFECT_PLUGIN_CLASS": "AVX2 Effect",
         "_EFFECT_PLUGIN_MANUFACTURER_ID": "3d780682-77e9-11d6-94d9-00306542a024", "_EFFECT_PLUGIN_MANUFACTURER_NAME": "Avid",
         "_EFFECT_PLUGIN_PRODUCT_ID": "1cf8c0c4-8536-45ab-aace-02abfeed5fdd", "_EFFECT_PLUGIN_PRODUCT_NAME": "",
         "_EFFECT_PLUGIN_VERSION": "1.0", "_EFFECT_PLUGIN_SKU": "", "_IGNORE_TRACKING": 0}
_wid = lambda x: uuid.UUID(f"8d56{x}-847e-11d5-935a-50f857c10000")
SCALE_X = _wid("81b3")


def resize(g, keep, seg, percent, rate):
    """The picture segment `seg` inside an Avid 3D Warp that scales it to `percent` from the middle of the frame."""
    n = int(seg.length)

    def fill(length):
        f = _new(g, keep, "Filler", left_bob=None, right_bob=None, edit_rate=rate, attributes=None, length=length)
        f.media_kind = "picture"
        return f

    def track(index, comps, scope):
        q = g.create.Sequence(edit_rate=rate, media_kind="picture")
        q.components = comps
        ref = _new(g, keep, "TrackRef", left_bob=None, right_bob=None, edit_rate=rate, name=None, effect_id=None, attributes=None,
                   session_attrs=None, precomputed=None, param_list=None, length=2147483647, relative_scope=scope,
                   relative_track=-1)
        ref.media_kind_id = 1
        return _new(g, keep, "Track", index=index, component=keep(q), filler_proxy=ref, lock_number=0)
    rows = [("812b", 1, 1), ("81a1", 2, 0.59), ("81a2", 2, 0.0), ("81a4", 2, 0.0), ("81b2", 2, 1.0), ("81b3", 2, float(percent)),
            ("81b4", 2, float(percent)), ("81d0", 2, 0.0), ("81ed", 2, 1.0), ("81fc", 2, 255.0), ("821c", 2, 0.0), ("828e", 1, 0)]
    fx = _new(g, keep, "TrackEffect", left_bob=None, right_bob=None, edit_rate=rate, name=None, effect_id="EFF2_SBLEND",
              attributes=_attrs(g, keep, _WARP), session_attrs=None, precomputed=None,
              param_list=_params(g, keep, *((_wid(a), k, v) for a, k, v in rows)), mc_mode=0, length=n, num_scalars=0,
              tracks=[track(1, [fill(n)], 1), track(2, [fill(0), seg, fill(0)], 0)], left_length=15, right_length=15,
              info_version=2, info_current=0, info_smooth=0, info_color_item=1, info_quality=1, info_is_reversed=0,
              info_aspect_on=True, keyframes=_keyframes(g, keep, (1 << 30, 1 << 30)), info_force_software=False,
              info_never_hardware=False, trackman=None)
    fx.media_kind_id = 1
    return fx


def scale_of(seg):
    """The percent a `resize` segment is scaled to, 100 for anything else."""
    if (seg.property_data.get("attributes") or {}).get("_EFFECT_PLUGIN_NAME") != "3DWarp":
        return 100.0
    return next((float(p.value) for p in seg.param_list if p.uuid == SCALE_X), 100.0)


MATTE_KEY = "EFF2_BLEND_MATTE_KEY"


def _bounds(w, h):
    """A clip's place in the frame, in Avid's units: 800 to the longer half side."""
    k = 1600 / max(w, h)
    x, y = round(w * k), round(h * k)
    box = f"{-x // 2}/1 {-y // 2}/1 {x}/1 {y}/1"
    return ('<?xml version="1.0" encoding="UTF-8" standalone="no" ?><Bounds>' + "".join(f"  <{n}>{box}</{n}>" for n in ("Framing", "Valid", "Essence", "Source"))
            + "</Bounds>")


def graphic(g, keep, mob_id, name, start, length, raster, rate):
    """A graphic with an alpha channel as Avid lays it over the picture below: its fill and its matte inside a Matte Key."""
    def ref(scope):
        r = _new(g, keep, "TrackRef", left_bob=None, right_bob=None, edit_rate=rate, name=None, effect_id=None, attributes=None,
                 session_attrs=None, precomputed=None, param_list=None, length=2147483647, relative_scope=scope, relative_track=-1)
        r.media_kind_id = 1
        return r

    def clip(kind):
        c = _new(g, keep, "SourceClip", left_bob=None, right_bob=None, edit_rate=rate, name=f"{name} ({kind})", effect_id=None,
                 attributes=_attrs(g, keep, {"_IMAGE_BOUNDS_OVERRIDE": _bounds(*raster)}), session_attrs=None, precomputed=None, param_list=None,
                 length=length, track_id=1, start_time=start, mob_id=mob_id)
        c.media_kind_id = 1
        return c
    below = g.create.Sequence(edit_rate=rate, media_kind="picture")
    f = _new(g, keep, "Filler", left_bob=None, right_bob=None, edit_rate=rate, attributes=None, length=length)
    f.media_kind = "picture"
    below.components = [f]
    tracks = [_new(g, keep, "Track", index=n, component=c, filler_proxy=ref(s), lock_number=0)
              for n, c, s in ((1, keep(below), 1), (2, clip("Graphic Fill"), 0), (3, clip("Alpha Matte"), 0))]
    fx = _new(g, keep, "TrackEffect", left_bob=None, right_bob=None, edit_rate=rate, name=None, effect_id=MATTE_KEY,
              attributes=_attrs(g, keep, {"_BORDER_FIXED": 0, "_IGNORE_TRACKING": 0}), session_attrs=None, precomputed=None,
              param_list=_params(g, keep, (_wid("813f"), 1, 1), (uuid.UUID("13b73311-161c-4031-bdda-b3df672fc6de"), 1, 0),
                                 (uuid.UUID("7d979c2f-e94f-4139-b154-638729b884db"), 1, 1), (_LAST, 1, 1, None, False)),
              mc_mode=0, length=length, num_scalars=0, tracks=tracks, left_length=0, right_length=length, info_version=2, info_current=0,
              info_smooth=0, info_color_item=1, info_quality=1, info_is_reversed=0, info_aspect_on=True,
              keyframes=_keyframes(g, keep, (1 << 30, 1 << 30)), info_force_software=False, info_never_hardware=False, trackman=None)
    fx.media_kind_id = 1
    return fx
