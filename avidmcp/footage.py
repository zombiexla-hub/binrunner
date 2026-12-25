"""Look at footage the way an assistant does on a first pass: where is the camera steady, and where is the subject in frame.

Works on the media file with ffmpeg and numpy; the subject test uses an object detector (the optional picture extra). Results are kept per file, so a second pass over the same footage takes no time."""
import hashlib, json, math, os, subprocess, sys, tempfile

import numpy as np

from . import config, paths

CACHE = os.path.expanduser(os.environ.get("BINRUNNER_FOOTAGE", "~/.binrunner/footage"))
RATE = 12                       # frames a second looked at for shake
JOLT, JOLT_MEAN, SHAKE_MIN_S = 0.50, 1.5, 0.34      # percent of the frame's long side per step, set on hand-checked footage
SUBJECT_STEP = 1.0
SHAKE_COST, SUBJECT_COST = 0.25, 0.55      # seconds of work per second of footage (measured on 4K ProRes, M4)
SURE, MAYBE = 0.20, 0.10        # the subject is there / might be there (a doubtful stretch counts beside a sure one). Set on 14 shoot days cut by an editor


def _key(path, what):
    st = os.stat(path)
    return os.path.join(CACHE, hashlib.sha1(f"{path}|{st.st_size}|{int(st.st_mtime)}|{what}".encode()).hexdigest() + ".json")


def _cached(path, what, make):
    k = _key(path, what)
    if os.path.exists(k):
        return json.load(open(k))
    v = make()
    os.makedirs(CACHE, exist_ok=True)
    tmp = f"{k}.{os.getpid()}.tmp"
    json.dump(v, open(tmp, "w"))
    os.replace(tmp, k)
    return v


def _size(path):
    r = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", path, "-an", "-frames:v", "1", "-vf", "scale=240:-2",
                        "-f", "image2pipe", "-c:v", "pgm", "-"], capture_output=True)
    head = r.stdout[:20].split()
    if len(head) < 3 or head[0] != b"P5":
        raise RuntimeError(f"ffmpeg could not read the picture of {os.path.basename(path)}")
    return int(head[1]), int(head[2])


def shift(prev, cur, window):
    """How far the picture moved between two frames, in pixels, to a fraction of a pixel (phase correlation)."""
    a, b = np.fft.rfft2(prev * window), np.fft.rfft2(cur * window)
    x = b * np.conj(a)
    r = np.fft.irfft2(x / (np.abs(x) + 1e-9), s=prev.shape)
    h, w = r.shape
    y0, x0 = divmod(int(np.argmax(r)), w)
    ys, xs = np.arange(y0 - 2, y0 + 3), np.arange(x0 - 2, x0 + 3)
    p = np.maximum(r[np.ix_(ys % h, xs % w)], 0)
    total = p.sum()
    if total <= 0:
        return 0.0, 0.0
    dy, dx = float((p.sum(1) * ys).sum() / total), float((p.sum(0) * xs).sum() / total)
    return dx - w if dx > w / 2 else dx, dy - h if dy > h / 2 else dy


def jolts(path):
    """Per 1/12 s: how much the camera's movement changed since the step before. A smooth pan is near 0."""
    def make():
        w, h = _size(path)
        win = np.outer(np.hanning(h), np.hanning(w)).astype(np.float32)
        p = subprocess.Popen(["ffmpeg", "-v", "error", "-nostdin", "-i", path, "-an", "-vf", f"fps={RATE},scale={w}:{h},format=gray",
                              "-f", "rawvideo", "-"], stdout=subprocess.PIPE)
        prev, last, out = None, None, []
        while True:
            buf = p.stdout.read(w * h)
            if len(buf) < w * h:
                break
            cur = np.frombuffer(buf, np.uint8).reshape(h, w).astype(np.float32)
            cur = cur - cur.mean()
            if prev is not None:
                d = shift(prev, cur, win)
                out.append(round(0.0 if last is None else math.hypot(d[0] - last[0], d[1] - last[1]) / max(w, h) * 100, 3))
                last = d
            prev = cur
        if p.wait():
            raise RuntimeError(f"ffmpeg stopped while reading {os.path.basename(path)}")
        return out
    return _cached(paths.check_read(path), "jolts2", make)


def shaky(path):
    """[(start, end)] in seconds where the picture shakes."""
    j, out, run = jolts(path), [], None
    for q in range(len(j) + 1):
        w = j[max(0, q - 3):q + 4]
        bad = q < len(j) and (float(np.median(w)) > JOLT or sum(w) / len(w) > JOLT_MEAN)
        if bad and run is None:
            run = q
        if not bad and run is not None:
            if (q - run) / RATE >= SHAKE_MIN_S:
                out.append((max(0.0, run / RATE - 0.1), q / RATE + 0.1))
            run = None
    return merge(out)


def _subject_key(subject):
    return f"subject2:{config.setting('subject_model', 'owlv2')}:{','.join(words_of(subject))}"


def waiting(files, subject, steady):
    """[(file, seconds of work)] not looked at yet."""
    from . import picture
    out = []
    for f in files:
        if os.path.exists(_key(f, "failed")):           # a file that cannot be read is not tried in the background again
            continue
        secs = None
        for what, cost, on in (("jolts2", SHAKE_COST, steady), (_subject_key(subject) if subject else "", SUBJECT_COST, subject)):
            if on and not os.path.exists(_key(f, what)):
                secs = picture.probe(f)[1] if secs is None else secs
                out.append((f, secs * cost))
    return out


def _pid():
    return os.path.join(CACHE, "scan.pid")


def scanning():
    """True while a background scan runs."""
    try:
        pid = int(open(_pid()).read())
        cmd = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True).stdout
        return "avidmcp.footage" in cmd
    except (OSError, ValueError):
        return False


def start(files, subject, steady):
    """Look at the files in a process of its own, so the caller does not have to wait."""
    os.makedirs(CACHE, exist_ok=True)
    job = os.path.join(CACHE, "scan.json")
    json.dump({"files": files, "subject": subject, "steady": steady}, open(job, "w"))
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([root] + [p for p in [os.environ.get("PYTHONPATH")] if p]))
    log = open(os.path.join(CACHE, "scan.log"), "w")
    p = subprocess.Popen([sys.executable, "-m", "avidmcp.footage", job], stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                         start_new_session=True, env=env)
    open(_pid(), "w").write(str(p.pid))


def scan(job):
    j = json.load(open(job))
    for f in j["files"]:
        try:
            if j["steady"]:
                jolts(f)
            if j["subject"]:
                subject_scores(f, j["subject"])
            print("ok", f, flush=True)
        except Exception as e:                          # one unreadable file never stops the rest; the plan reports it
            print("failed", f, f"{type(e).__name__}: {e}", flush=True)
            json.dump(str(e)[:300], open(_key(f, "failed"), "w"))


_DETECTOR = {}


def model_here():
    """True when the subject model is on this Mac already; the first use downloads it from Hugging Face."""
    name = str(config.setting("subject_model", "google/owlv2-base-patch16-ensemble"))
    if os.path.isdir(os.path.expanduser(name)):
        return True
    try:
        from huggingface_hub import try_to_load_from_cache
    except ImportError:
        return False
    return all(isinstance(try_to_load_from_cache(name, f), str) for f in ("model.safetensors", "config.json", "preprocessor_config.json"))


def detector():
    """(model, processor, device): an open-vocabulary object detector. It finds things by plain words, however small in frame."""
    name = str(config.setting("subject_model", "google/owlv2-base-patch16-ensemble"))
    if name not in _DETECTOR:
        try:
            import torch
            from transformers import Owlv2ForObjectDetection, Owlv2Processor
        except ImportError as e:
            raise RuntimeError(f"the subject test needs the optional extra: pip install 'binrunner[picture]' [{e.name} is missing]")
        dev = "mps" if torch.backends.mps.is_available() else "cuda" if torch.cuda.is_available() else "cpu"
        try:
            here = model_here()                                       # once it is on this Mac nothing goes online
            _DETECTOR[name] = (Owlv2ForObjectDetection.from_pretrained(name, local_files_only=here).to(dev).eval(),
                               Owlv2Processor.from_pretrained(name, local_files_only=here), dev)
        except OSError as e:
            raise RuntimeError(f"the subject model {name} could not be loaded: {str(e)[:160]}")
    return _DETECTOR[name]


def find(frames, words):
    """Per picture: (score, [x0, y0, x1, y1] as fractions of the frame) of the best match to any of the words."""
    import torch
    from PIL import Image
    m, proc, dev = detector()
    out = []
    for f in frames:
        im = Image.open(f).convert("RGB")
        x = proc(text=[[w if w.startswith("a photo of") else "a photo of " + w for w in words]], images=im, return_tensors="pt").to(dev)
        with torch.no_grad():
            r = m(**x)
        s = torch.sigmoid(r.logits[0]).max(-1).values
        k, side = int(s.argmax()), max(im.size)                     # the model sees the frame padded to a square
        cx, cy, w, h = [float(v) * side for v in r.pred_boxes[0][k]]
        box = [(cx - w / 2) / im.width, (cy - h / 2) / im.height, (cx + w / 2) / im.width, (cy + h / 2) / im.height]
        out.append((float(s[k]), [round(min(1.0, max(0.0, v)), 3) for v in box]))
    return out


def words_of(subject):
    """'a peacock, a goose' -> each word looked for on its own."""
    return [w.strip().lower() for w in str(subject).split(",") if w.strip()]


def subject_scores(path, subject):
    """[(time, score, box)]: the best sight of `subject`, once a second."""
    def make():
        with tempfile.TemporaryDirectory(prefix="binrunner-") as d:
            r = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", path, "-an", "-vf",
                                f"fps={1 / SUBJECT_STEP:g},scale=960:960:force_original_aspect_ratio=decrease", "-q:v", "3", os.path.join(d, "%06d.jpg")],
                               capture_output=True)
            files = sorted(os.path.join(d, f) for f in os.listdir(d))
            if r.returncode or not files:
                raise RuntimeError(f"ffmpeg could not read the picture of {os.path.basename(path)}")
            return [[round((k + 0.5) * SUBJECT_STEP, 3), round(v, 4), box] for k, (v, box) in enumerate(find(files, words_of(subject)))]
    return _cached(paths.check_read(path), _subject_key(subject), make)


def subject_spans(scores, seconds, gap=4.0, pad=0.75, sure=SURE, maybe=MAYBE):
    """[(start, end)] where the subject is in frame. Short losses are bridged; a doubtful run needs one sure frame."""
    out, run = [], None
    h = SUBJECT_STEP / 2
    for t, v, *_ in scores:
        if v < maybe:
            continue
        if run and t - run[1] <= gap + h:
            run[1] = t + h; run[2] = max(run[2], v)
        else:
            run = [t - h, t + h, v]
            out.append(run)
    return merge([(max(0.0, a - pad), min(seconds, b + pad)) for a, b, v in out if v >= sure])


def merge(spans):
    out = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def without(spans, holes):
    """`spans` minus `holes`."""
    out = []
    for a, b in spans:
        for x, y in merge(holes):
            if y <= a or x >= b:
                continue
            if x > a:
                out.append((a, x))
            a = max(a, y)
        if b > a:
            out.append((a, b))
    return out


if __name__ == "__main__":
    scan(sys.argv[1])
