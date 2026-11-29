#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
make_cartoon.py  -  Audio-driven 2D cartoon (Remotion) | 1080x1920 | 60 fps | resumable
pip install faster-whisper numpy imageio-ffmpeg rich
Needs Node.js 18+ (npm packages are installed automatically).
Re-run the same command at any time: finished render chunks are kept and skipped.
"""
import os, sys, re, json, math, time, wave, zlib, struct, shutil, hashlib, random, subprocess
from pathlib import Path
from functools import lru_cache

try:
    import numpy as np
    import imageio_ffmpeg
    from faster_whisper import WhisperModel
    from rich.console import Console
    from rich.progress import (Progress, SpinnerColumn, TextColumn, BarColumn, TaskProgressColumn,
                               MofNCompleteColumn, TimeElapsedColumn, TimeRemainingColumn)
except ImportError as e:
    sys.exit(f"Missing dependency: {e.name}\nRun: pip install faster-whisper numpy imageio-ffmpeg rich")

# ----------------------------------------------------------------------------- CONFIG
BASE = Path(r"C:\Users\laptop villa\Documents\cnd")
AUDIO = BASE / "Elevenlabs.mp3"
PROJ = BASE / "remotion_project"
RENDERS = BASE / "renders"
CACHE = BASE / "cache"
FINAL = BASE / "Kaillya_Cartoon_1080x1920_60fps.mp4"
FPS, W, H = 60, 1080, 1920
SR = 48000
SPF = SR // FPS                      # 800 audio samples per video frame (exact)
CHUNK_FRAMES = 300                   # 5 s per saved chunk
CRF = 14                             # lower = higher quality
IMAGE_FORMAT = "png"                 # lossless frame capture
CONCURRENCY = None                   # None = Remotion default (set an int to override)
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "medium")   # e.g. set WHISPER_MODEL=large-v3
VOICE_PEAK = 0.85                    # voice normalised to this peak
SFX_MASTER = 0.55                    # all effects scaled by this
SFX_CAP = 0.30                       # hard cap on effects peak (voice stays dominant)
DUCK_DEPTH = 0.60                    # effects dip this much while the voice speaks
VERSION = "1"

console = Console()
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()


def stage(n, total, msg):
    console.rule(f"[bold cyan][{n}/{total}] {msg}")


def sm(x):
    x = min(1.0, max(0.0, x))
    return x * x * (3 - 2 * x)


# ----------------------------------------------------------------------------- NODE PROJECT
def ensure_node_project():
    node, npm = shutil.which("node"), shutil.which("npm")
    if not node or not npm:
        sys.exit("Node.js 18+ and npm are required: https://nodejs.org")
    PROJ.mkdir(parents=True, exist_ok=True)
    pkg = PROJ / "package.json"
    if not pkg.exists():
        pkg.write_text(json.dumps({"name": "kaillya-cartoon", "version": "1.0.0", "private": True}), encoding="utf-8")
    nm = PROJ / "node_modules"
    if not ((nm / "remotion").exists() and (nm / "@remotion" / "renderer").exists() and (nm / "@remotion" / "bundler").exists()):
        cmd = [npm, "install", "--save-exact", "--no-audit", "--no-fund", "remotion@4", "@remotion/bundler@4",
               "@remotion/renderer@4", "react@18", "react-dom@18"]
        with console.status("npm install (first run only)..."):
            r = subprocess.run(cmd, cwd=PROJ, capture_output=True, text=True)
        if r.returncode:
            sys.exit((r.stdout + r.stderr)[-2500:])
    console.print("[green]Node project ready[/green]")


# ----------------------------------------------------------------------------- AUDIO ANALYSIS
def decode_audio():
    cmd = [FFMPEG, "-v", "error", "-i", str(AUDIO), "-f", "f32le", "-acodec", "pcm_f32le", "-ac", "2", "-ar", str(SR), "-"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype="<f4").reshape(-1, 2).copy()


def envelope(mono, total):
    m = np.zeros(total * SPF, np.float64)
    m[:min(len(m), len(mono))] = mono[:len(m)]
    blocks = (m ** 2).reshape(total, SPF).mean(axis=1)
    blocks = np.convolve(blocks, [0.25, 0.5, 0.25], "same")
    rms = np.sqrt(blocks)
    nz = rms[rms > 0]
    p = np.percentile(nz, 95) if len(nz) else 1.0
    raw = np.clip(rms / p, 0, 1)
    raw = np.where(raw < 0.07, 0.0, raw) ** 0.8
    out = np.zeros_like(raw)
    v = 0.0
    for i, x in enumerate(raw):                  # instant attack, fast release -> crisp mouth flaps
        v = x if x > v else v + (x - v) * 0.35
        out[i] = v
    return raw, out


def runs(mask):
    r, i, n = [], 0, len(mask)
    while i < n:
        if mask[i]:
            j = i
            while j < n and mask[j]:
                j += 1
            r.append((i, j))
            i = j
        else:
            i += 1
    return r


def transcribe(dur):
    st = AUDIO.stat()
    key = f"{st.st_size}-{int(st.st_mtime)}-{WHISPER_MODEL}-{VERSION}"
    cf = CACHE / "words.json"
    if cf.exists():
        d = json.loads(cf.read_text(encoding="utf-8"))
        if d.get("key") == key:
            console.print(f"[green]Transcript cache hit[/green] ({len(d['words'])} words, lang={d['lang']})")
            return d["words"]
    model = WhisperModel(WHISPER_MODEL, device="auto", compute_type="auto")
    segs, info = model.transcribe(str(AUDIO), word_timestamps=True, vad_filter=True, beam_size=5)
    words = []
    with Progress(SpinnerColumn(), TextColumn("{task.description}"), BarColumn(), TaskProgressColumn(),
                  TimeElapsedColumn(), console=console) as pg:
        t = pg.add_task(f"Transcribing for timing (model={WHISPER_MODEL}, lang={info.language})", total=dur)
        for sg in segs:
            for w in (sg.words or []):
                words.append({"w": w.word.strip(), "s": round(w.start, 3), "e": round(w.end, 3)})
            pg.update(t, completed=min(sg.end, dur))
        pg.update(t, completed=dur)
    cf.write_text(json.dumps({"key": key, "lang": info.language, "words": words}, ensure_ascii=False), encoding="utf-8")
    return words


def build_phrases(words, raw, total):
    ph, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        gap = (words[i + 1]["s"] - w["e"]) if i + 1 < len(words) else 9.0
        term = bool(re.search(r"[.!?।…]$", w["w"]))
        if gap > 0.30 or term or len(cur) >= 12:
            ph.append(dict(s=cur[0]["s"], e=cur[-1]["e"], txt=" ".join(x["w"] for x in cur), last=cur[-1],
                           gap=gap, term=term or gap > 0.45))
            cur = []
    if ph:
        return ph
    sil = [r for r in runs(raw == 0) if r[1] - r[0] >= 15]          # fallback: pure audio phrasing
    edges = [0] + [x for r in sil for x in r] + [total]
    for a, b in zip(edges[0::2], edges[1::2]):
        if b - a > 6:
            ph.append(dict(s=a / FPS, e=b / FPS, txt="", last=dict(w="", s=max(a, b - 18) / FPS, e=b / FPS), gap=0.6, term=True))
    return ph


# ----------------------------------------------------------------------------- DIRECTION
KW = {
    "wedding": ["wedding", "marriage", "bride", "groom", "married", "biye", "বিয়ে", "বিবাহ", "বিয়ের", "কনে", "হলুদ"],
    "tea": ["tea", "chai", "stall", "চা ", "চায়ের", "দোকান"],
    "night": ["night", "sleep", "midnight", "bedroom", "রাত", "ঘুম", "বিছানা", "অন্ধকার"],
    "family": ["family", "mother", "father", "uncle", "aunt", "relative", "cousin", "grand", "মা ", "বাবা", "চাচা", "মামা",
               "খালা", "ফুফু", "আত্মীয়", "পরিবার", "দাদি", "নানি", "দাদা", "নানা"],
    "street": ["street", "road", "neighbo", "friend", "football", "cricket", "রাস্তা", "পাড়া", "প্রতিবেশী", "বন্ধু", "গলি", "খেল"],
    "secret": ["secret", "truth", "reveal", "actually", "finally", "গোপন", "সত্যি", "আসলে", "রহস্য", "অবশেষে"],
    "muscle": ["muscle", "arm", "strong", "gym", "biceps", "পেশি", "হাত", "শক্তি", "ডান", "মাসল"],
    "joke": ["joke", "laugh", "funny", "haha", "tease", "mock", "হাস", "মজা", "ঠাট্টা", "ইয়ার্কি"],
    "dark": ["black", "dark", "skin", "complexion", "ugly", "কালো", "চেহারা", "রঙ", "দেখতে"],
    "sad": ["cry", "sad", "alone", "hurt", "কান্না", "কষ্ট", "দুঃখ", "কাঁদ"],
}
ARC = [(0.00, ("street", "day")), (0.10, ("teastall", "day")), (0.22, ("bedroom", "day")), (0.32, ("street", "day")),
       (0.42, ("family", "warm")), (0.55, ("wedding", "warm")), (0.68, ("family", "warm")),
       (0.78, ("street", "night")), (0.88, ("bedroom", "night"))]
EXPRS = ["smirk", "awkward", "deadpan", "embarrassed", "raised", "grin", "smirk"]
SYM = {"raised": "?!", "awkward": "hmm", "deadpan": "...", "embarrassed": "!?", "sad": "...", "grin": "HA!", "smirk": "heh"}


def plan(phrases, env, raw, total):
    rng = random.Random(7)
    fr = lambda s: int(round(s * FPS))
    cuts, target = [0], rng.uniform(3.0, 5.2) * FPS
    for i, p in enumerate(phrases):
        st = max(0, fr(p["s"]) - 3)
        if st <= cuts[-1]:
            continue
        L = st - cuts[-1]
        lp = i > 0 and phrases[i - 1]["gap"] >= 0.8
        if (L >= target or (lp and L >= 2 * FPS)) and total - st >= 2.2 * FPS:
            cuts.append(st)
            target = rng.uniform(3.0, 5.2) * FPS
    out = [0]
    for c in cuts[1:] + [total]:
        while c - out[-1] > 9 * FPS:
            out.append(out[-1] + int(rng.uniform(4, 6) * FPS))
        if c > out[-1]:
            out.append(c)
    if len(out) > 2 and out[-1] - out[-2] < int(1.5 * FPS):
        out.pop(-2)

    punches, lastp = [], -999
    for p in phrases:
        f = fr(p["last"]["s"])
        if (p["term"] or p["gap"] >= 0.5) and f >= FPS and f - lastp >= int(1.6 * FPS) and f < total - 6:
            punches.append(f)
            lastp = f
    laughs, lastl = [], -999
    for p in phrases:
        if p["gap"] >= 0.4:
            f = fr(p["last"]["e"]) + 5
            if f - lastl >= 2 * FPS and f < total - 10:
                laughs.append(f)
                lastl = f
    freezes = []
    for a, b in runs(raw == 0):
        if b - a >= int(0.8 * FPS) and a >= FPS:
            freezes.append([a + 8, a + 8 + min(b - a - 12, 40)])

    age_at = lambda f: sm((f / total - 0.04) / 0.80)
    shots, prev, tc = [], None, 0
    n = len(out) - 1
    for i, (a, b) in enumerate(zip(out[:-1], out[1:])):
        ph = [p for p in phrases if a <= p["s"] * FPS < b]
        text = " " + " ".join(p["txt"] for p in ph).lower() + " "
        fl = {k: any(w in text for w in v) for k, v in KW.items()}
        prog = (a + b) / 2 / total
        scene = [v for t, v in ARC if t <= prog][-1]
        if fl["wedding"]: scene = ("wedding", "warm")
        elif fl["tea"]: scene = ("teastall", "day")
        elif fl["family"]: scene = ("family", "warm")
        elif fl["night"]: scene = ("bedroom", "night")
        elif fl["street"]: scene = ("street", "day")
        last = i == n - 1
        if last: scene = ("bedroom", "night")
        a0, a1 = age_at(a), age_at(b)
        flex = fl["muscle"] or (i % 6 == 3 and a0 > 0.35)
        if i == 0: typ = "wide"
        elif last: typ = "reveal"
        elif i == n - 2 and n > 3: typ = "close"
        elif scene != prev: typ = "wide"
        elif flex: typ = "medium"
        elif fl["dark"]: typ = "close"
        else:
            typ = ["medium", "close", "medium", "close", "wide"][tc % 5]
            tc += 1
        if typ == "wide": cam = ["panL", "zoomIn", "panR"][i % 3]
        elif typ == "reveal": cam = "push"
        else: cam = "zoomOut" if (typ == "medium" and i % 4 == 2) else "zoomIn"
        if fl["sad"]: expr = "sad"
        elif "?" in text: expr = "raised"
        elif fl["dark"]: expr = "embarrassed"
        elif fl["joke"]: expr = "grin"
        elif fl["secret"] or last: expr = "smirk"
        else: expr = EXPRS[i % len(EXPRS)]
        pex = "raised" if "?" in text else rng.choice(["grin", "raised", "awkward"])
        if scene[0] == "wedding": outfit = "panjabi"
        elif last: outfit = "tee"
        elif a0 < 0.30: outfit = "uniform" if scene[0] in ("street", "teastall") else "tee"
        elif a0 < 0.70: outfit = "tee"
        else: outfit = "shirt"
        flexAt = -1
        if flex and typ == "medium":
            flexAt = int(a + 0.4 * (b - a))
            for w in sum(([x for x in p.get("_w", [])] for p in ph), []):
                pass
        bub = []
        for pf in [x for x in punches if a <= x < b][:1]:
            bub.append({"at": pf, "sym": SYM[pex], "who": "hero"})
        for lf in [x for x in laughs if a <= x < b][:1]:
            bub.append({"at": lf, "sym": "HA HA", "who": "ex"})
        shots.append(dict(s=a, e=b, scene=scene[0], tod=scene[1], type=typ, cam=cam, expr=expr, pex=pex,
                          a0=round(a0, 4), a1=round(a1, 4), outfit=outfit, flexAt=flexAt, bubbles=bub, seed=rng.randint(0, 99)))
        prev = scene
    return dict(fps=FPS, width=W, height=H, total=total, amp=[round(float(x), 2) for x in env],
                shots=shots, punches=punches, laughs=laughs, freezes=freezes)


# ----------------------------------------------------------------------------- SOUND DESIGN
RNG = np.random.default_rng(11)


def bp(x, lo, hi):
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1 / SR)
    return np.fft.irfft(X * ((f >= lo) & (f <= hi)), len(x)).astype(np.float32)


def _t(d): return np.arange(int(d * SR)) / SR
def _nrm(x): return x / (np.abs(x).max() + 1e-9)


def sweep(f0, f1, d, decay):
    t = _t(d)
    f = f0 * (f1 / f0) ** (t / d)
    return (np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * decay)).astype(np.float32)


def nburst(d, lo, hi, decay):
    t = _t(d)
    return (_nrm(bp(RNG.standard_normal(len(t)), lo, hi)) * np.exp(-t * decay) * np.minimum(1, t / 0.003)).astype(np.float32)


def g_whoosh():
    n = int(0.32 * SR)
    t = np.linspace(0, 1, n)
    return (_nrm(bp(RNG.standard_normal(n), 500, 6000)) * np.sin(np.pi * t ** 0.6) ** 2).astype(np.float32)


def g_boing():
    t = _t(0.5)
    f = 240 + 320 * np.exp(-t * 5) * (1 + 0.6 * np.sin(2 * np.pi * 11 * t))
    return (np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * 6)).astype(np.float32)


def g_scratch():
    d = 0.38
    t = _t(d)
    f = 1100 * (70 / 1100) ** (t / d)
    saw = 2 * ((np.cumsum(f) / SR) % 1) - 1
    return ((saw * 0.6 + RNG.standard_normal(len(t)) * 0.25) * np.exp(-t * 3.2) * np.minimum(1, t / 0.004)).astype(np.float32)


def g_ding(f=1800, d=0.6):
    t = _t(d)
    return ((np.sin(2 * np.pi * f * t) + 0.5 * np.sin(2 * np.pi * f * 2.76 * t)) * np.exp(-t * 7)).astype(np.float32)


def g_clink():
    t = _t(0.18)
    return ((np.sin(2 * np.pi * 3800 * t) + 0.6 * np.sin(2 * np.pi * 5300 * t)) * np.exp(-t * 28)).astype(np.float32)


def g_cricket():
    out = np.zeros(int(0.32 * SR), np.float32)
    t = _t(0.035)
    pulse = (np.sin(2 * np.pi * 4300 * t) * np.hanning(len(t))).astype(np.float32)
    for i in range(4):
        s = int(i * 0.06 * SR)
        out[s:s + len(pulse)] += pulse
    return out


def g_chirp():
    d = 0.09
    t = _t(d)
    f = 3200 + 1600 * t / d
    out = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.hanning(len(t)) * (0.7 + 0.3 * np.sin(2 * np.pi * 60 * t))
    return np.concatenate([out, np.zeros(int(0.05 * SR)), out * 0.8]).astype(np.float32)


def g_bell():
    a = g_ding(2350, 0.5) + 0.6 * g_ding(3170, 0.5)
    out = np.zeros(int(0.8 * SR), np.float32)
    out[:len(a)] += a
    out[int(0.22 * SR):int(0.22 * SR) + len(a)] += a * 0.8
    return out


def g_dhol():
    k = sweep(120, 55, 0.22, 14)
    return k + 0.5 * np.pad(nburst(0.1, 1500, 4500, 35), (0, len(k) - int(0.1 * SR)))[:len(k)]


def g_rimshot():
    out = np.zeros(int(0.95 * SR), np.float32)
    for off, sig in ((0.0, sweep(150, 50, 0.25, 12)), (0.16, nburst(0.2, 1500, 6000, 18)), (0.34, nburst(0.6, 6000, 12000, 6) * 0.5)):
        s = int(off * SR)
        out[s:s + len(sig)] += sig[:len(out) - s]
    return out


def g_impact():
    a = sweep(70, 30, 1.6, 2.4)
    b = nburst(1.2, 40, 400, 3.5) * 0.5
    a[:len(b)] += b
    return a


def g_riser(d=2.0):
    t = _t(d)
    e = (t / d) ** 2.2
    n = _nrm(bp(RNG.standard_normal(len(t)), 300, 3500))
    f = 90 * (500 / 90) ** (t / d)
    return ((n * 0.7 + np.sin(2 * np.pi * np.cumsum(f) / SR) * 0.5) * e).astype(np.float32)


GEN = {"whoosh": g_whoosh, "thud": lambda: sweep(140, 42, 0.45, 7), "boing": g_boing, "pop": lambda: sweep(420, 1200, 0.07, 40),
       "bloop": lambda: sweep(300, 800, 0.14, 18), "scratch": g_scratch, "ding": g_ding, "clink": g_clink,
       "cricket": g_cricket, "chirp": g_chirp, "bell": g_bell, "dhol": g_dhol, "rimshot": g_rimshot, "impact": g_impact}


@lru_cache(maxsize=None)
def S(name, v=0):
    return GEN[name]()


def add(buf, t, sig, g):
    i = int(t * SR)
    if i >= len(buf) or i + len(sig) <= 0:
        return
    s0, e = max(0, -i), min(len(sig), len(buf) - i)
    buf[i + s0:i + e] += sig[s0:e] * g


def mix_audio(stereo, data, total):
    N = total * SPF
    voice = np.zeros((N, 2), np.float32)
    voice[:min(N, len(stereo))] = stereo[:N]
    voice *= VOICE_PEAK / (np.abs(voice).max() or 1.0)
    rng = random.Random(3)
    fx = np.zeros(N, np.float32)
    shots = data["shots"]
    for i, s in enumerate(shots):
        t0, t1 = s["s"] / FPS, s["e"] / FPS
        night, sc = s["tod"] == "night", s["scene"]
        if i > 0: add(fx, t0 - 0.19, S("whoosh", i % 3), 0.45)
        for b in s["bubbles"]: add(fx, b["at"] / FPS, S("pop"), 0.40)
        if s["expr"] in ("embarrassed", "awkward"): add(fx, t0 + 0.25, S("bloop"), 0.30)
        if s["flexAt"] >= 0:
            tf = s["flexAt"] / FPS
            add(fx, tf, S("whoosh", 1), 0.30); add(fx, tf + 0.2, S("thud"), 0.70); add(fx, tf + 0.25, S("ding"), 0.35)
        t = t0 + rng.uniform(0.2, 1.2)
        while t < t1 - 0.3:
            if night: add(fx, t, S("cricket", rng.randint(0, 2)), 0.22); t += rng.uniform(0.5, 1.1)
            elif sc in ("street", "bedroom"): add(fx, t, S("chirp", rng.randint(0, 2)), 0.22); t += rng.uniform(1.0, 2.6)
            elif sc == "teastall": add(fx, t, S("clink"), 0.22); t += rng.uniform(1.6, 3.2)
            elif sc == "family": add(fx, t, S("clink"), 0.14); t += rng.uniform(2.5, 4.5)
            else: t += 2.0
        if sc == "street" and not night and rng.random() < 0.5:
            add(fx, t0 + rng.uniform(0.3, max(0.4, t1 - t0 - 1)), S("bell"), 0.30)
        if sc == "wedding":
            beat, tt = 60 / 124, t0
            while tt < t1:
                add(fx, tt, S("dhol"), 0.50); add(fx, tt + beat / 2, S("dhol"), 0.22); tt += beat
    for p in data["punches"]:
        add(fx, p / FPS, S("thud"), 0.90); add(fx, p / FPS, S("boing"), 0.35)
    for j, l in enumerate(data["laughs"]):
        if j % 3 == 2: add(fx, l / FPS, S("rimshot"), 0.40)
        else: add(fx, l / FPS, S("bloop"), 0.25)
    for a, b in data["freezes"]:
        add(fx, a / FPS, S("scratch"), 0.35); add(fx, a / FPS + 0.2, S("cricket"), 0.30); add(fx, a / FPS + 0.55, S("cricket", 1), 0.30)
    last = shots[-1]
    pl = [p for p in data["punches"] if last["s"] <= p < last["e"]]
    ti = (pl[-1] / FPS) if pl else (last["e"] / FPS - 0.7)
    d = max(0.8, min(2.2, ti - last["s"] / FPS - 0.1))
    add(fx, ti - d, g_riser(d), 0.50); add(fx, ti, S("impact"), 1.0)

    def bed(lo, hi, seed):
        r = np.random.default_rng(seed)
        x = bp(r.standard_normal(8 * SR), lo, hi)
        return (x / (x.std() + 1e-9)).astype(np.float32)

    beds = {"mur": bed(180, 1100, 1), "wind": bed(60, 500, 2), "room": bed(40, 160, 3)}
    AMB = {"street": {"mur": .5, "wind": .3}, "teastall": {"mur": .8}, "wedding": {"mur": 1.0}, "family": {"mur": .55},
           "bedroom_day": {"mur": .2, "wind": .2}, "bedroom_night": {"room": 1.0}, "street_night": {"wind": .5, "room": .4}}
    xs = np.arange(N, dtype=np.float64) / SPF
    centers = np.arange(total) + 0.5
    amb = np.zeros((N, 2), np.float32)
    for name, x in beds.items():
        g = np.zeros(total)
        for s in shots:
            key = s["scene"] if s["scene"] not in ("bedroom", "street") else f'{s["scene"]}_{"night" if s["tod"] == "night" else "day"}'
            if key == "street_day": key = "street"
            g[s["s"]:s["e"]] = AMB.get(key, {}).get(name, 0)
        g = np.convolve(g, np.ones(13) / 13, "same")
        gs = np.interp(xs, centers, g).astype(np.float32)
        loop = np.tile(x, int(math.ceil(N / len(x))))[:N]
        amb[:, 0] += loop * gs * 0.07
        amb[:, 1] += np.roll(loop, SR // 3) * gs * 0.07
    env = np.array(data["amp"], np.float64)
    duck_f = 1 - DUCK_DEPTH * np.convolve(env, np.ones(5) / 5, "same")
    duck = np.interp(xs, centers, duck_f).astype(np.float32)
    sfx = (fx[:, None] + amb) * duck[:, None] * SFX_MASTER
    pk = np.abs(sfx).max()
    if pk > SFX_CAP: sfx *= SFX_CAP / pk
    mix = voice + sfx
    pk = np.abs(mix).max()
    if pk > 0.98: mix *= 0.98 / pk
    return mix, float(np.abs(voice).max()), float(np.abs(sfx).max())


def write_wav(path, mix):
    pcm = (np.clip(mix, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def write_grain(path):
    r = np.random.default_rng(5)
    a = r.normal(200, 28, (512, 512))
    a = (a + np.roll(a, 1, 0) + np.roll(a, 1, 1)) / 3
    a = np.clip(a, 0, 255).astype(np.uint8)
    raw = b"".join(b"\x00" + a[y].tobytes() for y in range(512))
    ch = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", 512, 512, 8, 0, 0, 0, 0))
                     + ch(b"IDAT", zlib.compress(raw, 9)) + ch(b"IEND", b""))


# ----------------------------------------------------------------------------- PROJECT FILES + RENDER
def write_project(data):
    src, pub = PROJ / "src", PROJ / "public"
    src.mkdir(exist_ok=True); pub.mkdir(exist_ok=True)
    for name, content in JS_FILES.items():
        p = (PROJ / name) if "/" not in name and name.endswith(".cjs") else (src / name)
        if not p.exists() or p.read_text(encoding="utf-8") != content:
            p.write_text(content, encoding="utf-8")
    (src / "data.json").write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    write_grain(pub / "grain.png")
    h = hashlib.sha1()
    for p in sorted(src.glob("*")):
        h.update(p.read_bytes())
    h.update(f"{CRF}{IMAGE_FORMAT}{FPS}{VERSION}".encode())
    return h.hexdigest()[:10]


def kill(proc):
    try:
        if os.name == "nt": subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        else: proc.kill()
    except Exception:
        pass


def render_chunks(total, key):
    RENDERS.mkdir(exist_ok=True)
    n = math.ceil(total / CHUNK_FRAMES)
    chunks = []
    for i in range(n):
        a, b = i * CHUNK_FRAMES, min(total, (i + 1) * CHUNK_FRAMES) - 1
        out = RENDERS / f"chunk_{key}_{i:04d}.mp4"
        chunks.append(dict(i=i, start=a, end=b, out=str(out), tmp=str(RENDERS / f"_wip_{key}_{i:04d}.mp4")))
    stale = [p for p in RENDERS.glob("*.mp4") if key not in p.name]
    for p in stale: p.unlink()
    for p in RENDERS.glob(f"_wip_{key}_*.mp4"): p.unlink()
    if stale: console.print(f"[yellow]Removed {len(stale)} chunks from an older version of the animation/audio[/yellow]")
    todo = [c for c in chunks if not Path(c["out"]).exists()]
    done_frames = sum(c["end"] - c["start"] + 1 for c in chunks if Path(c["out"]).exists())
    console.print(f"Chunks: {n} total | {n - len(todo)} already rendered (resume) | {len(todo)} to render")
    if todo:
        cfg = PROJ / "render_cfg.json"
        cfg.write_text(json.dumps(dict(chunks=todo, crf=CRF, concurrency=CONCURRENCY, imageFormat=IMAGE_FORMAT)), encoding="utf-8")
        lens = {c["i"]: c["end"] - c["start"] + 1 for c in chunks}
        with Progress(SpinnerColumn(), TextColumn("[bold]{task.description}"), BarColumn(bar_width=None), TaskProgressColumn(),
                      MofNCompleteColumn(), TimeElapsedColumn(), TimeRemainingColumn(), console=console) as pg:
            tb = pg.add_task("Bundling project", total=100)
            tr = pg.add_task("Rendering frames", total=total, completed=done_frames)
            proc = subprocess.Popen([shutil.which("node"), "render.cjs", str(cfg)], cwd=PROJ, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", bufsize=1)
            base, tail = done_frames, []
            try:
                for line in proc.stdout:
                    line = line.strip()
                    m = None
                    if line.startswith("{"):
                        try: m = json.loads(line)
                        except Exception: m = None
                    if not m:
                        if line: tail = (tail + [line])[-30:]
                        continue
                    t = m["t"]
                    if t == "bundle": pg.update(tb, completed=m["p"])
                    elif t == "chunk_start": pg.update(tb, completed=100); pg.update(tr, description=f"Rendering chunk {m['i'] + 1}/{n}")
                    elif t == "frames": pg.update(tr, completed=base + m["r"], description=f"Rendering chunk {m['i'] + 1}/{n} (encoded {m['e']}/{lens[m['i']]})")
                    elif t == "chunk_done": base += lens[m["i"]]; pg.update(tr, completed=base)
                rc = proc.wait()
            except KeyboardInterrupt:
                kill(proc)
                console.print("\n[yellow]Interrupted. Finished chunks are saved - run the script again to resume.[/yellow]")
                sys.exit(130)
            if rc != 0:
                sys.exit("Render failed:\n" + "\n".join(tail))
    return [c["out"] for c in chunks]


def finalize(chunk_files, mix_path):
    lst = CACHE / "concat.txt"
    lst.write_text("".join(f"file '{Path(p).as_posix()}'\n" for p in chunk_files), encoding="utf-8")
    silent = CACHE / "video_silent.mp4"
    with console.status("Joining chunks (lossless copy)..."):
        subprocess.run([FFMPEG, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(silent)], check=True)
    with console.status("Muxing audio (AAC 320k)..."):
        subprocess.run([FFMPEG, "-y", "-v", "error", "-i", str(silent), "-i", str(mix_path), "-map", "0:v:0", "-map", "1:a:0",
                        "-c:v", "copy", "-c:a", "aac", "-b:a", "320k", "-ar", "48000", "-movflags", "+faststart", str(FINAL)], check=True)


# ----------------------------------------------------------------------------- MAIN
def main():
    t0 = time.time()
    if not AUDIO.exists():
        sys.exit(f"Audio not found: {AUDIO}")
    for d in (BASE, PROJ, RENDERS, CACHE): d.mkdir(parents=True, exist_ok=True)
    N = 8
    stage(1, N, "Node + Remotion setup"); ensure_node_project()
    stage(2, N, "Decoding audio, building 60 fps loudness envelope")
    stereo = decode_audio()
    dur = len(stereo) / SR
    total = int(math.ceil(dur * FPS))
    raw, env = envelope(stereo.mean(axis=1), total)
    console.print(f"Duration {dur:.2f}s -> {total} frames @ {FPS} fps | {math.ceil(total / CHUNK_FRAMES)} chunks")
    stage(3, N, "Transcribing for word-level timing"); words = transcribe(dur)
    stage(4, N, "Directing shots, camera, expressions, comedic beats")
    phrases = build_phrases(words, raw, total)
    data = plan(phrases, env, raw, total)
    console.print(f"{len(data['shots'])} shots | {len(data['punches'])} punch-ins | {len(data['laughs'])} laugh beats | {len(data['freezes'])} freeze-frames")
    stage(5, N, "Synthesising + mixing sound effects (voice stays dominant)")
    with console.status("Mixing..."):
        mix, vp, sp = mix_audio(stereo, data, total)
        mix_path = CACHE / "mix.wav"
        write_wav(mix_path, mix)
    console.print(f"Peak voice {vp:.2f} | peak effects {sp:.2f} (effects ducked under voice)")
    stage(6, N, "Writing Remotion project"); key = write_project(data)
    stage(7, N, "Rendering (resumable)"); chunk_files = render_chunks(total, key)
    stage(8, N, "Joining + muxing final video"); finalize(chunk_files, mix_path)
    console.rule("[bold green]DONE")
    console.print(f"{FINAL}\n{FINAL.stat().st_size / 1e6:.1f} MB | total time {(time.time() - t0) / 60:.1f} min")


# ============================================================================= REMOTION SOURCE
JS_UTIL = r"""
export const clamp=(x,a=0,b=1)=>Math.min(b,Math.max(a,x));
export const lerp=(a,b,t)=>a+(b-a)*t;
export const sm=(t)=>{t=clamp(t);return t*t*(3-2*t);};
export const eo=(t)=>1-Math.pow(1-clamp(t),3);
export const eob=(t)=>{t=clamp(t);const c=1.70158;return 1+(c+1)*Math.pow(t-1,3)+c*Math.pow(t-1,2);};
export const rnd=(n)=>{const x=Math.sin(n*127.1+311.7)*43758.5453;return x-Math.floor(x);};
export const mix=(a,b,t)=>{const h=(s)=>[1,3,5].map((i)=>parseInt(s.slice(i,i+2),16));const A=h(a),B=h(b);return '#'+A.map((v,i)=>Math.round(lerp(v,B[i],t)).toString(16).padStart(2,'0')).join('');};
export const C={navy:'#12203a',navy2:'#0b1427',brown:'#6b4f3a',brown2:'#4a3526',beige:'#cdbb9b',beige2:'#b39f7e',yellow:'#e8b84a',char:'#2b2b30',ink:'#120b09',cream:'#f4efe3'};
export const FONT='"Comic Sans MS","Chalkboard SE","Segoe UI Black","Arial Black",sans-serif';
"""

JS_INDEX = r"""
import {registerRoot} from 'remotion';
import {Root} from './Root.jsx';
registerRoot(Root);
"""

JS_ROOT = r"""
import React from 'react';
import {Composition} from 'remotion';
import {Main} from './Main.jsx';
import D from './data.json';
export const Root=()=>(<Composition id="Main" component={Main} durationInFrames={D.total} fps={D.fps} width={D.width} height={D.height}/>);
"""

JS_RENDER = r"""
const fs=require('fs'),path=require('path');
const {bundle}=require('@remotion/bundler');
const {renderMedia,selectComposition}=require('@remotion/renderer');
const out=(o)=>process.stdout.write(JSON.stringify(o)+'\n');
(async()=>{
 const cfg=JSON.parse(fs.readFileSync(process.argv[2],'utf8'));
 let lastB=-1;
 const serveUrl=await bundle({entryPoint:path.resolve(__dirname,'src','index.jsx'),publicDir:path.resolve(__dirname,'public'),
  onProgress:(p)=>{if(p!==lastB){lastB=p;out({t:'bundle',p});}}});
 const composition=await selectComposition({serveUrl,id:'Main',logLevel:'error'});
 for(const c of cfg.chunks){
  const n=c.end-c.start+1;
  out({t:'chunk_start',i:c.i});
  let last=-10;
  await renderMedia({composition,serveUrl,codec:'h264',outputLocation:c.tmp,frameRange:[c.start,c.end],muted:true,
   crf:cfg.crf,x264Preset:'slow',pixelFormat:'yuv420p',colorSpace:'bt709',imageFormat:cfg.imageFormat,
   concurrency:cfg.concurrency,logLevel:'error',timeoutInMilliseconds:180000,
   onProgress:(p)=>{if(p.renderedFrames-last>=3||p.renderedFrames===n){last=p.renderedFrames;out({t:'frames',i:c.i,r:p.renderedFrames,e:p.encodedFrames});}}});
  fs.renameSync(c.tmp,c.out);
  out({t:'chunk_done',i:c.i});
 }
 out({t:'done'});
})().catch((e)=>{console.error(e&&e.stack?e.stack:String(e));process.exit(1);});
"""

JS_FX = r"""
import React from 'react';
import {C,clamp,eo,eob,FONT} from './util.js';
export const Bubble=({x,y,sym,t,dur=56,scale=1})=>{
 if(t<0||t>dur) return null;
 const pop=eob(t/9),out=t>dur-8?1-(t-(dur-8))/8:1,wob=Math.sin(t*.5)*1.5;
 return (<g transform={`translate(${x},${y}) scale(${Math.max(0,pop*out*scale)}) rotate(${wob})`}>
  <path d="M -130 -60 Q -150 -110 -90 -112 Q -40 -150 20 -118 Q 90 -140 120 -90 Q 160 -50 120 -10 Q 110 30 60 22 L 40 70 L 10 24 Q -60 36 -100 10 Q -150 0 -130 -60 Z" fill="#f7f1e1" stroke={C.ink} strokeWidth="8" strokeLinejoin="round"/>
  <text x="0" y="-52" textAnchor="middle" dominantBaseline="middle" fontFamily={FONT} fontWeight="900" fontSize="60" fill={C.ink}>{sym}</text>
 </g>);
};
export const Burst=({x,y,t,r=190,n=9})=>{
 if(t<0||t>16) return null;
 const g=eo(t/6),fade=1-clamp((t-9)/7);
 return (<g opacity={fade} stroke={C.ink} strokeWidth="9" strokeLinecap="round">
  {Array.from({length:n},(_,i)=>{const a=(-150+120*i/(n-1))*Math.PI/180,c=Math.cos(a),s=Math.sin(a);
   return <line key={i} x1={x+c*r*.95} y1={y+s*r*.95} x2={x+c*r*(.95+.5*g)} y2={y+s*r*(.95+.5*g)}/>;})}
 </g>);
};
"""

JS_CHARS = r"""
import React from 'react';
import {C,lerp,rnd,mix} from './util.js';
// [lidL,lidR,browLy,browLrot,browRy,browRrot,mouthW,cornerL,cornerR,curve,open,pupil]
const EX={
 smirk:[.30,.42,-20,-8,4,14,46,6,-16,5,0,1],
 embarrassed:[.10,.10,-26,-16,-26,-16,40,0,0,12,0,.9],
 awkward:[.28,.28,-16,-12,-4,8,54,-4,-4,14,14,.9],
 raised:[0,0,-38,-4,-28,-4,22,0,0,-4,22,.8],
 sad:[.2,.2,-12,-20,-12,-20,36,16,16,-14,0,1.1],
 deadpan:[.52,.52,0,0,0,0,34,0,0,0,0,.75],
 grin:[.18,.18,-22,-6,-22,6,66,-12,-12,20,26,1],
};
const blend=(a,b,t)=>a.map((v,i)=>lerp(v,b[i],t));
const dirv=(a,sg)=>[sg*Math.sin(a*Math.PI/180),Math.cos(a*Math.PI/180)];
const adv=(p,d,L)=>[p[0]+d[0]*L,p[1]+d[1]*L];
const Chain=({segs})=>(
 <g strokeLinecap="round" strokeLinejoin="round">
  {segs.map((g,i)=><line key={'o'+i} x1={g[0][0]} y1={g[0][1]} x2={g[1][0]} y2={g[1][1]} stroke={C.ink} strokeWidth={g[2]+16}/>)}
  {segs.map((g,i)=><line key={'f'+i} x1={g[0][0]} y1={g[0][1]} x2={g[1][0]} y2={g[1][1]} stroke={g[3]} strokeWidth={g[2]}/>)}
 </g>);
const headPath=(rx,ry,j)=>`M ${-rx} -10 C ${-rx} ${-ry*.85} ${-rx*.6} ${-ry} 0 ${-ry} C ${rx*.6} ${-ry} ${rx} ${-ry*.85} ${rx} -10 C ${rx} ${ry*.55} ${rx*j} ${ry} 0 ${ry} C ${-rx*j} ${ry} ${-rx} ${ry*.55} ${-rx} -10 Z`;
const Messy=({rx,ry,seed,sway,col})=>{
 const n=16,top=[],fr=[];
 for(let i=0;i<=n;i++){const a=Math.PI*(.97-.94*i/n),odd=i%2,r=1.03+(odd?.2+.18*rnd(seed+i):.02*rnd(seed+i*3));
  top.push([Math.cos(a)*rx*r+(odd?sway*(rnd(i+seed)-.5)*14:0),-Math.sin(a)*ry*r-6-(odd?sway*4:0)]);}
 for(let i=n;i>=0;i--){const x=lerp(-rx*.97,rx*.97,i/n);fr.push([x,-ry*(.56+(i%2?.10:-.02))+rnd(seed+i*5)*10]);}
 const f=(p)=>p[0].toFixed(1)+' '+p[1].toFixed(1);
 const d='M '+top.map(f).join(' L ')+' L '+fr.map(f).join(' L ')+' Z';
 return (<g>
  <path d={d} fill={col} stroke={C.ink} strokeWidth="8" strokeLinejoin="round"/>
  {[0,1,2].map((i)=>{const x=-rx*.5+i*rx*.5,y=-ry*1.05;return <path key={i} d={`M ${x} ${y} q ${10+sway*10} -34 ${22+i*8+sway*12} -52`} fill="none" stroke={C.ink} strokeWidth="9" strokeLinecap="round"/>;})}
  <path d={`M ${-rx*.55} ${-ry*.98} Q ${-rx*.1} ${-ry*1.12} ${rx*.35} ${-ry*1.0}`} fill="none" stroke="#2d2623" strokeWidth="9" strokeLinecap="round" opacity=".8"/>
 </g>);
};
const Mouth=({E,mo,uid})=>{
 const w=E[6],lc=E[7],rc=E[8],cu=E[9],op=E[10]+mo*58;
 const um=(lc+rc)/2+cu*1.5,lm=um+op*1.25+(op>2?4:0);
 const d=`M ${-w} ${lc} Q 0 ${um} ${w} ${rc} Q 0 ${lm} ${-w} ${lc} Z`,id=uid+'m';
 return (<g>
  {op>2&&<g><clipPath id={id}><path d={d}/></clipPath>
   <g clipPath={`url(#${id})`}><path d={d} fill="#2a0c0c"/>
    <rect x={-w} y={um-8} width={w*2} height={Math.min(op*.5,24)+8} fill={C.cream}/>
    {op>22&&<ellipse cx="0" cy={lm-4} rx={w*.55} ry={op*.32} fill="#b5473f"/>}</g></g>}
  <path d={d} fill="none" stroke={C.ink} strokeWidth="9" strokeLinejoin="round"/>
 </g>);
};
export const Person=(p)=>{
 const {x=0,y=0,s=1,age=1,skin='#8a5a3c',hair='short',hairCol='#14100e',outfit='tee',cols={},expr='deadpan',expr2=null,k=0,mo=0,look=[0,0],fa=0,seed=1,flip=false,gest=0,flexP=0,laugh=0,walk=false,sit=false,uid='p',sq=1,stache=false}=p;
 const top=cols.top||C.brown,bot=cols.bottom||C.char,acc=cols.accent||C.yellow;
 const shade=mix(skin,'#000000',.26),hi=mix(skin,'#ffffff',.15);
 const hs=lerp(.6,1,age),hd=lerp(1.32,1,age);
 const E=blend(EX[expr],EX[expr2||expr],k);
 const dom=(k>.5&&expr2)?expr2:expr;
 const sweat=dom==='embarrassed'||dom==='awkward',tears=dom==='sad';
 const sw=lerp(78,100,age),hw=sw*.88,shY=-600*hs,hipY=-300*hs;
 const bob=Math.sin(fa*.09+seed)*4+(walk?-Math.abs(Math.sin(fa*.16))*16:0)-mo*5+laugh*Math.sin(fa*1.3)*7;
 const headCY=shY-(14+150*hd);
 const rx=lerp(150,132,age),ry=lerp(148,162,age),jaw=lerp(.62,.5,age),hp=headPath(rx,ry,jaw);
 const longS=outfit==='panjabi',saree=outfit==='saree',lungi=outfit==='lungi',shorts=outfit==='uniform';
 // legs
 const lw=lerp(44,58,age),sgL=walk?Math.sin(fa*.16)*42:0,lift=(w)=>walk?Math.max(0,Math.cos(fa*.16+w))*16:0;
 const hipL=[-hw*.48,hipY+8],hipR=[hw*.48,hipY+8],ftL=[-hw*.55+sgL,-12-lift(0)],ftR=[hw*.55-sgL,-12-lift(Math.PI)];
 const part=(a,b,t)=>[lerp(a[0],b[0],t),lerp(a[1],b[1],t)];
 const legs=(shorts||lungi||saree)?[[hipL,ftL,lw,skin],[hipR,ftR,lw,skin]]:[[hipL,ftL,lw,bot],[hipR,ftR,lw,bot]];
 const legExtra=shorts?[[hipL,part(hipL,ftL,.42),lw+10,bot],[hipR,part(hipR,ftR,.42),lw+10,bot]]:[];
 const shoe=(f)=><ellipse cx={f[0]+(f[0]<0?-8:8)} cy={f[1]+14} rx={lerp(40,56,age)} ry="20" fill={C.char} stroke={C.ink} strokeWidth="8"/>;
 // torso
 const hemY=saree?-20*hs:longS?-120*hs:hipY+16,hemW=saree?sw*1.4:longS?sw*1.15:hw;
 const torso=`M ${-sw} ${shY+16} Q 0 ${shY-16} ${sw} ${shY+16} L ${hemW} ${hemY} Q 0 ${hemY+22} ${-hemW} ${hemY} Z`;
 const tcol=saree?top:top;
 // arms
 const L1=190*lerp(.72,1,age),L2=170*lerp(.72,1,age),aw=lerp(34,46,age),fw=lerp(30,40,age);
 const idleA=10+8*Math.sin(fa*.07+seed),idleB=14+6*Math.sin(fa*.05+seed*2);
 const fe=flexP;
 const arm=(sg)=>{
  const o=[sg*(sw-8),shY+26],f_=sg<0?fe:0;
  let a1=idleA+gest*(26+18*Math.sin(fa*.23+seed+(sg>0?1.7:0)))+(sg>0?4:0);
  let a2=idleB+gest*(38+26*Math.sin(fa*.19+seed+(sg>0?.9:0)));
  a1=lerp(a1,100,f_);a2=lerp(a2,82,f_);
  const el=adv(o,dirv(a1,sg),L1),ha=adv(el,dirv(a1+a2,sg),L2);
  const longSl=longS||saree,ac=longSl?top:skin;
  const mid=part(o,el,.55),sl=part(o,el,.45);
  return (<g key={sg}>
   <Chain segs={[[o,el,aw,ac],[el,ha,fw,ac]]}/>
   {f_>.02&&<g>
     <ellipse cx={mid[0]} cy={mid[1]-8-22*f_} rx={aw*.5+34*f_} ry={aw*.5+28*f_} fill={ac} stroke={C.ink} strokeWidth="8"/>
     <path d={`M ${mid[0]-30*f_} ${mid[1]-26*f_-14} Q ${mid[0]} ${mid[1]-50*f_-20} ${mid[0]+28*f_} ${mid[1]-26*f_-14}`} fill="none" stroke={mix(ac,'#ffffff',.25)} strokeWidth="8" strokeLinecap="round" opacity=".7"/>
     {Math.floor(fa/3)%2===0&&[0,1,2,3,4].map((i)=>{const a=(-160+i*35)*Math.PI/180;return <line key={i} x1={mid[0]+Math.cos(a)*(aw+50*f_)} y1={mid[1]-30+Math.sin(a)*(aw+50*f_)} x2={mid[0]+Math.cos(a)*(aw+90*f_)} y2={mid[1]-30+Math.sin(a)*(aw+90*f_)} stroke={C.yellow} strokeWidth="9" strokeLinecap="round"/>;})}
   </g>}
   {!longSl&&<Chain segs={[[o,sl,aw+8,top]]}/>}
   <circle cx={ha[0]} cy={ha[1]} r={lerp(26,34,age)} fill={skin} stroke={C.ink} strokeWidth="8"/>
  </g>);
 };
 // face
 const er=lerp(1.14,.96,age),ew=48*er,eh=58*er,ey=-16;
 const bt=(fa+seed*53)%200,blink=bt<7?Math.sin(bt/7*Math.PI):0;
 const lidL=Math.max(E[0],blink),lidR=Math.max(E[1],blink);
 const lx=look[0]*16*E[11],ly=look[1]*12;
 const eye=(cx,lid,sg,tag)=>{
  const lidY=-eh+2*eh*lid,sl=(lid>.04&&dom!=='deadpan')?13:0,yR=lidY+sg*sl,yL=lidY-sg*sl,cid=uid+tag;
  return (<g transform={`translate(${cx},${ey})`}>
   <clipPath id={cid}><ellipse cx="0" cy="0" rx={ew} ry={eh}/></clipPath>
   <g clipPath={`url(#${cid})`}>
    <ellipse cx="0" cy="0" rx={ew} ry={eh} fill={C.cream}/>
    <circle cx={lx} cy={ly} r={22*E[11]} fill={C.ink}/><circle cx={lx+7} cy={ly-8} r="6.5" fill="#fff"/>
    {lid>.02&&<polygon points={`${-ew-6},${-eh-8} ${ew+6},${-eh-8} ${ew+6},${yR} ${-ew-6},${yL}`} fill={skin}/>}
    {lid>.02&&<line x1={-ew-4} y1={yL} x2={ew+4} y2={yR} stroke={C.ink} strokeWidth="8"/>}
   </g>
   <ellipse cx="0" cy="0" rx={ew} ry={eh} fill="none" stroke={C.ink} strokeWidth="8"/>
  </g>);
 };
 const brow=(cx,yy,rot,sg)=>(<g transform={`translate(${cx},${ey-eh-20+yy}) rotate(${sg*rot})`}><path d="M -44 6 Q 0 -12 44 6" fill="none" stroke={C.ink} strokeWidth={lerp(13,18,age)} strokeLinecap="round"/></g>);
 const hairEl=()=>{
  if(hair==='messy') return <Messy rx={rx} ry={ry} seed={seed*7} sway={Math.sin(fa*.08+seed)} col={hairCol}/>;
  if(hair==='veil') return <path d={`M ${-rx*1.14} 60 C ${-rx*1.3} ${-ry*1.3} ${rx*1.3} ${-ry*1.3} ${rx*1.14} 60 L ${rx*.92} 40 C ${rx*.9} ${-ry*.6} ${-rx*.9} ${-ry*.6} ${-rx*.92} 40 Z`} fill={acc} stroke={C.ink} strokeWidth="8" strokeLinejoin="round"/>;
  if(hair==='bald') return <g>{[-1,1].map((q)=><ellipse key={q} cx={q*rx*.93} cy="-18" rx="14" ry="38" fill={hairCol} stroke={C.ink} strokeWidth="6"/>)}</g>;
  return (<g>
   <path d={`M ${-rx*.98} -14 C ${-rx*1.02} ${-ry*1.08} ${rx*1.02} ${-ry*1.08} ${rx*.98} -14 C ${rx*.7} ${-ry*.6} ${-rx*.7} ${-ry*.6} ${-rx*.98} -14 Z`} fill={hairCol} stroke={C.ink} strokeWidth="8" strokeLinejoin="round"/>
   {hair==='topi'&&<path d={`M ${-rx*.86} ${-ry*.58} Q 0 ${-ry*1.3} ${rx*.86} ${-ry*.58} Z`} fill="#e9e4d6" stroke={C.ink} strokeWidth="8" strokeLinejoin="round"/>}
   {hair==='bun'&&<circle cx="0" cy={-ry*1.1} r="44" fill={hairCol} stroke={C.ink} strokeWidth="8"/>}
  </g>);
 };
 const my=ry*.52;
 const body=(<g transform={`translate(0,${bob})`}>
  {!sit&&<g><Chain segs={legs}/>{legExtra.length>0&&<Chain segs={legExtra}/>}{shoe(ftL)}{shoe(ftR)}</g>}
  {sit&&<ellipse cx="0" cy={hipY+10} rx={hw*1.7} ry="60" fill={bot} stroke={C.ink} strokeWidth="8"/>}
  {lungi&&!sit&&<path d={`M ${-hw} ${hipY} L ${hw} ${hipY} L ${hw*1.12} ${-95*hs} Q 0 ${-80*hs} ${-hw*1.12} ${-95*hs} Z`} fill="url(#lungi)" stroke={C.ink} strokeWidth="8" strokeLinejoin="round"/>}
  <path d={torso} fill={tcol} stroke={C.ink} strokeWidth="9" strokeLinejoin="round"/>
  {outfit==='uniform'&&<path d={`M -16 ${shY+14} L 16 ${shY+14} L 22 ${shY+150} L 0 ${shY+175} L -22 ${shY+150} Z`} fill={C.navy} stroke={C.ink} strokeWidth="6"/>}
  {outfit==='shirt'&&<g><path d={`M -40 ${shY+4} L 0 ${shY+70} L -8 ${shY-6} Z`} fill={C.beige} stroke={C.ink} strokeWidth="5"/><path d={`M 40 ${shY+4} L 0 ${shY+70} L 8 ${shY-6} Z`} fill={C.beige} stroke={C.ink} strokeWidth="5"/></g>}
  {outfit==='tee'&&<path d={`M -40 ${shY+2} Q 0 ${shY+46} 40 ${shY+2}`} fill="none" stroke={C.ink} strokeWidth="7"/>}
  {longS&&<g><rect x="-14" y={shY+8} width="28" height={(hemY-shY)*.8} fill={acc} stroke={C.ink} strokeWidth="5" opacity=".9"/></g>}
  {saree&&<path d={`M ${-sw*.9} ${shY+10} L ${sw*.2} ${shY+6} L ${sw*1.1} ${hemY} L ${sw*.5} ${hemY} Z`} fill={acc} stroke={C.ink} strokeWidth="6" strokeLinejoin="round" opacity=".92"/>}
  <Chain segs={[[[0,shY+12],[0,headCY+ry*hd*.55],lerp(52,62,age),shade]]}/>
  {arm(-1)}{arm(1)}
  <g transform={`translate(0,${headCY}) scale(${hd})`}>
   {[-1,1].map((q)=><circle key={q} cx={q*rx} cy="6" r={lerp(34,27,age)} fill={shade} stroke={C.ink} strokeWidth="8"/>)}
   <clipPath id={uid+'hc'}><path d={hp}/></clipPath>
   <path d={hp} fill={shade}/>
   <g clipPath={`url(#${uid}hc)`}><ellipse cx={-rx*.2} cy={-ry*.14} rx={rx*1.02} ry={ry*1.04} fill={skin}/><ellipse cx={-rx*.45} cy={-ry*.6} rx={rx*.32} ry={ry*.1} fill={hi} opacity=".5" transform="rotate(-18)"/></g>
   <path d={hp} fill="none" stroke={C.ink} strokeWidth="9" strokeLinejoin="round"/>
   {hairEl()}
   {eye(-60,lidL,1,'eL')}{eye(60,lidR,-1,'eR')}
   {brow(-60,E[2],E[3],1)}{brow(60,E[4],E[5],-1)}
   <path d="M -10 20 Q 2 40 16 30" fill="none" stroke={C.ink} strokeWidth="6" strokeLinecap="round" opacity=".7"/>
   <ellipse cx="-6" cy="8" rx="12" ry="7" fill={hi} opacity=".45"/>
   {stache&&<path d={`M -40 ${my-24} Q -20 ${my-42} 0 ${my-28} Q 20 ${my-42} 40 ${my-24}`} fill="none" stroke={hairCol} strokeWidth="13" strokeLinecap="round" opacity=".9"/>}
   <g transform={`translate(0,${my})`}><Mouth E={E} mo={mo} uid={uid}/></g>
   {sweat&&[0,1,2].map((i)=>{const ph=((fa*1.1+i*17+seed*9)%46)/46;return <path key={i} d="M0 -16 C 10 0 12 10 0 14 C -12 10 -10 0 0 -16 Z" transform={`translate(${rx*(.68+.12*i)},${-ry*.55+ph*ry*.9}) scale(${1.2-.3*i})`} fill="#a9d6ee" stroke={C.ink} strokeWidth="5" opacity={1-ph*ph}/>;})}
   {tears&&[-1,1].map((q)=><path key={q} d={`M ${q*60} ${ey+eh-8} q ${q*10} 60 ${q*4} ${90+14*Math.sin(fa*.3)}`} fill="none" stroke="#7ec3e8" strokeWidth="14" strokeLinecap="round" opacity=".9"/>)}
  </g>
 </g>);
 return (<g transform={`translate(${x},${y+(sit?300*hs*s:0)}) scale(${(flip?-1:1)*s},${s*sq})`}>{body}</g>);
};
"""

JS_SCENES = r"""
import React from 'react';
import {C,lerp,rnd,mix} from './util.js';
export const LAY={street:{x:540,y:1560,s:.6},teastall:{x:860,y:1600,s:.62},wedding:{x:540,y:1610,s:.6},family:{x:540,y:1640,s:.62},bedroom:{x:580,y:1620,s:.64}};
export const headPos=(sc,age)=>{const l=LAY[sc],hs=lerp(.6,1,age),hd=lerp(1.32,1,age);return [l.x,l.y-l.s*(600*hs+14+150*hd)];};
const sk=(skin,hair,outfit,top,bottom,extra={})=>({skin,hair,outfit,cols:{top,bottom,accent:'#e8b84a'},...extra});
export const CAST={
 street:[{x:180,y:1520,s:.5,seed:3,...sk('#8f6446','topi','lungi','#d9cdb0','#6b4f3a')},{x:900,y:1530,s:.48,seed:5,...sk('#9c6e50','veil','saree','#7a3b2e','#2b2b30')},{x:770,y:1660,s:.34,seed:8,age:0,...sk('#a57753','short','uniform','#cdbb9b','#12203a')}],
 teastall:[{x:300,y:1500,s:.52,seed:2,...sk('#7e5640','bald','tee','#cdbb9b','#2b2b30')},{x:690,y:1440,s:.46,seed:6,sit:true,...sk('#9c6e50','topi','shirt','#2c3f63','#2b2b30')},{x:1010,y:1440,s:.46,seed:9,sit:true,...sk('#8f6446','short','lungi','#e0c27a','#6b4f3a')}],
 wedding:[{x:410,y:1240,s:.36,seed:4,sit:true,...sk('#9c6e50','veil','saree','#7a3b2e','#2b2b30')},{x:700,y:1240,s:.36,seed:7,sit:true,...sk('#8f6446','topi','panjabi','#e0c27a','#e9ddc3')},{x:130,y:1560,s:.5,seed:3,...sk('#8f6446','short','shirt','#2c3f63','#2b2b30')},{x:950,y:1560,s:.5,seed:5,...sk('#a57753','bun','saree','#e8b84a','#2b2b30')}],
 family:[{x:170,y:1500,s:.5,seed:3,sit:true,...sk('#8f6446','topi','panjabi','#cdbb9b','#e9ddc3')},{x:900,y:1500,s:.5,seed:5,sit:true,...sk('#9c6e50','veil','saree','#7a3b2e','#2b2b30')},{x:330,y:1330,s:.42,seed:8,sit:true,...sk('#7e5640','bald','shirt','#6b4f3a','#2b2b30')},{x:760,y:1330,s:.42,seed:2,sit:true,...sk('#a57753','bun','saree','#2c3f63','#2b2b30')}],
 bedroom:[],
};
const Sky=({night,f})=>(<g>
 <rect x="-300" y="-400" width="1680" height="2000" fill={night?'url(#gNight)':'url(#gDay)'}/>
 {night?<g><circle cx="830" cy="250" r="95" fill="#efe6c8" stroke={C.ink} strokeWidth="6"/><circle cx="800" cy="228" r="16" fill="#d6ccac"/><circle cx="858" cy="280" r="11" fill="#d6ccac"/>
  {Array.from({length:26},(_,i)=><circle key={i} cx={-100+rnd(i)*1300} cy={-100+rnd(i+50)*700} r={2+rnd(i+9)*3} fill="#f3e9c6" opacity={.5+.5*Math.sin(f*.05+i)}/>)}</g>
 :<g><circle cx="820" cy="270" r="150" fill="#f9e3a0" opacity=".45"/><circle cx="820" cy="270" r="95" fill="#f6d36a" stroke={C.ink} strokeWidth="6"/>
  {[0,1,2].map((i)=><ellipse key={i} cx={((f*(.3+.15*i)+i*420)%1700)-300} cy={170+i*120} rx={150+i*30} ry="34" fill="#f7ecd0" stroke={C.ink} strokeWidth="5" opacity=".9"/>)}</g>}
</g>);
const Skyline=({night,y})=>(<g opacity={night?1:.85}>{Array.from({length:9},(_,i)=>{const w=120+rnd(i)*90,h=260+rnd(i+4)*340,x=-120+i*150;
 return <g key={i}><rect x={x} y={y-h} width={w} height={h} fill={night?'#0f1b34':'#b8a78a'} stroke={C.ink} strokeWidth="5"/>
  {Array.from({length:Math.floor(h/80)},(_,r)=><rect key={r} x={x+18} y={y-h+20+r*80} width="26" height="34" fill={night&&rnd(i*9+r)>.5?'#f2c15a':(night?'#18264a':'#8e7d62')}/>)}</g>;})}</g>);
const Ground=({y,col,col2})=>(<g><rect x="-300" y={y} width="1680" height="1000" fill={col}/><rect x="-300" y={y} width="1680" height="26" fill={col2} stroke={C.ink} strokeWidth="6"/></g>);
const House=({x,y,w,h,wall,roof,kind,night,seed})=>{
 const cols=Math.max(1,Math.floor(w/110)),rows=Math.max(1,Math.floor(h/190)),wins=[];
 for(let r=0;r<rows;r++)for(let c=0;c<cols;c++){const wx=x+(c+.5)*w/cols-34,wy=y-h+40+r*180,lit=night&&rnd(seed+r*7+c)>.35;
  wins.push(<g key={r+'-'+c}><rect x={wx} y={wy} width="68" height="92" fill={lit?'#f2c15a':(night?'#1b2742':'#5a4a3c')} stroke={C.ink} strokeWidth="6"/>{[1,2,3].map((i)=><line key={i} x1={wx+i*17} y1={wy} x2={wx+i*17} y2={wy+92} stroke={C.ink} strokeWidth="3"/>)}</g>);}
 return (<g>
  <rect x={x} y={y-h} width={w} height={h} fill={wall} stroke={C.ink} strokeWidth="8"/>
  {kind==='tin'?<g><path d={`M ${x-18} ${y-h} L ${x+w*.18} ${y-h-90} L ${x+w*.82} ${y-h-90} L ${x+w+18} ${y-h} Z`} fill={roof} stroke={C.ink} strokeWidth="8"/>
    {Array.from({length:9},(_,i)=><line key={i} x1={x+w*.18+i*(w*.64/8)} y1={y-h-90} x2={x-10+i*((w+20)/8)} y2={y-h} stroke={C.ink} strokeOpacity=".45" strokeWidth="3"/>)}</g>
   :<g><rect x={x-10} y={y-h-26} width={w+20} height="26" fill={roof} stroke={C.ink} strokeWidth="8"/><rect x={x+w*.62} y={y-h-100} width={w*.24} height="74" fill={night?'#1e3350':'#3d5a78'} stroke={C.ink} strokeWidth="6"/></g>}
  {wins}
  <rect x={x+w/2-40} y={y-150} width="80" height="150" fill={C.brown2} stroke={C.ink} strokeWidth="7"/>
  <rect x={x+w/2-40} y={y-150} width="80" height="50" fill={C.yellow} opacity=".7"/>
 </g>);
};
const Rickshaw=({x,y,s,fa})=>(<g transform={`translate(${x},${y}) scale(${s})`}>
 <path d="M -190 -170 Q -190 -330 -60 -330 L 40 -330 L 60 -170 Z" fill={C.yellow} stroke={C.ink} strokeWidth="9"/>
 {[-120,-70,-20].map((q)=><line key={q} x1={q} y1="-325" x2={q+20} y2="-175" stroke="#b0452f" strokeWidth="12"/>)}
 <rect x="-170" y="-170" width="240" height="60" rx="10" fill="#b0452f" stroke={C.ink} strokeWidth="9"/>
 <line x1="70" y1="-170" x2="150" y2="-70" stroke={C.ink} strokeWidth="12"/>
 {[-120,150].map((cx)=><g key={cx}><circle cx={cx} cy="-70" r="70" fill="none" stroke={C.ink} strokeWidth="12"/>
  <g transform={`rotate(${fa*-9} ${cx} -70)`}>{[0,1,2,3,4,5].map((i)=><line key={i} x1={cx} y1="-70" x2={cx+70*Math.cos(i*Math.PI/3)} y2={-70+70*Math.sin(i*Math.PI/3)} stroke={C.ink} strokeWidth="3"/>)}</g></g>)}
 <circle cx="130" cy="-250" r="26" fill="#8f6446" stroke={C.ink} strokeWidth="7"/><rect x="100" y="-225" width="56" height="70" rx="14" fill={C.navy} stroke={C.ink} strokeWidth="7"/>
</g>);
const street=({fa,night})=>{
 const wall=['#cdbb9b','#8a6b4e','#e0c27a','#a38f70'],roof=[C.brown,C.brown2,C.char],hs=[{x:-80,w:330,h:520,k:'flat'},{x:260,w:300,h:380,k:'tin'},{x:590,w:270,h:560,k:'flat'},{x:880,w:300,h:400,k:'tin'}];
 return {bg:(<g>
  <Sky night={night} f={fa}/><Skyline night={night} y={1100}/>
  {hs.map((h,i)=><House key={i} x={h.x} y={1380} w={h.w} h={h.h} wall={night?mix(wall[i],'#0b1427',.55):wall[i]} roof={roof[i%3]} kind={h.k} night={night} seed={i*11}/>)}
  <Ground y={1380} col={night?'#1a2236':'#b9a57f'} col2={night?'#101829':'#8e7d62'}/>
  {Array.from({length:10},(_,i)=><rect key={i} x={-100+i*140} y={1700+rnd(i)*120} width="90" height="10" rx="5" fill={night?'#111a2c':'#a08e69'}/>)}
  {[130,950].map((px)=><g key={px}><rect x={px-11} y="330" width="22" height="1060" fill={C.brown2} stroke={C.ink} strokeWidth="6"/><rect x={px-70} y="380" width="140" height="16" fill={C.brown2} stroke={C.ink} strokeWidth="6"/></g>)}
  <path d="M 130 390 Q 540 520 950 390" fill="none" stroke={C.ink} strokeWidth="4"/><path d="M 60 400 Q 540 560 1020 400" fill="none" stroke={C.ink} strokeWidth="4"/>
  {[300,420,700].map((cx,i)=><ellipse key={i} cx={cx} cy={i===1?452:i===0?436:470} rx="22" ry="14" fill={C.ink}/>)}
  <path d="M 120 520 Q 300 560 480 520" fill="none" stroke="#e9e4d6" strokeWidth="10" opacity=".8"/>
  <Rickshaw x={((fa*1.8)%1700)-300} y={1410} s={.5} fa={fa}/>
 </g>),fg:null};
};
const tea=({fa,night})=>({bg:(<g>
 <rect x="-300" y="-400" width="1680" height="1900" fill={night?'#1a2236':'#b89c78'}/>
 <rect x="-300" y="300" width="1680" height="1150" fill="url(#brick)"/>
 {night&&<rect x="-300" y="300" width="1680" height="1150" fill={C.navy2} opacity=".5"/>}
 <Ground y={1440} col={night?'#1a2236':'#b39a74'} col2={night?'#101829':'#8e7d62'}/>
 <path d="M 20 520 L 760 440 L 800 560 L -20 620 Z" fill={C.char} stroke={C.ink} strokeWidth="8"/>
 {Array.from({length:12},(_,i)=><line key={i} x1={20+i*62} y1={520-i*6.5} x2={i*64-20} y2={620-i*5} stroke="#4a4a52" strokeWidth="4"/>)}
 {[40,730].map((px)=><rect key={px} x={px-13} y="600" width="26" height="840" fill={C.brown2} stroke={C.ink} strokeWidth="6"/>)}
 {Array.from({length:12},(_,i)=><g key={i} transform={`translate(${70+i*52},612) rotate(${Math.sin(fa*.05+i)*4})`}><line y2="30" stroke={C.ink} strokeWidth="3"/><rect y="30" x="-16" width="32" height="56" rx="4" fill={['#e8b84a','#b0452f','#2c3f63','#cdbb9b'][i%4]} stroke={C.ink} strokeWidth="5"/></g>)}
 <rect x="80" y="900" width="620" height="16" fill={C.brown2} stroke={C.ink} strokeWidth="6"/>
 {Array.from({length:6},(_,i)=><g key={i}><rect x={110+i*98} y="800" width="66" height="100" rx="10" fill="#d9cdb0" opacity=".85" stroke={C.ink} strokeWidth="5"/><rect x={116+i*98} y="840" width="54" height="56" fill={['#8a5a3c','#cdbb9b','#6b4f3a'][i%3]}/></g>)}
 <rect x="640" y="1440" width="470" height="20" fill={C.brown2} stroke={C.ink} strokeWidth="6"/>
 {[690,1060].map((q)=><rect key={q} x={q} y="1460" width="18" height="150" fill={C.brown2} stroke={C.ink} strokeWidth="5"/>)}
 {night&&<circle cx="400" cy="640" r="380" fill="url(#gGlow)" opacity=".7"/>}
</g>),fg:(<g>
 <rect x="20" y="1390" width="620" height="270" fill={C.brown} stroke={C.ink} strokeWidth="8"/>
 <rect x="0" y="1360" width="660" height="40" fill={C.brown2} stroke={C.ink} strokeWidth="8"/>
 {[100,180,260].map((q,i)=><g key={q}><path d={`M ${q} 1360 l 4 -36 h 48 l 4 36 Z`} fill={C.cream} stroke={C.ink} strokeWidth="5"/></g>)}
 <path d="M 470 1360 L 470 1290 Q 470 1240 530 1240 L 570 1240 Q 600 1240 600 1290 L 600 1360 Z" fill="#8a8f98" stroke={C.ink} strokeWidth="7"/>
 <path d="M 600 1270 Q 650 1260 650 1230" fill="none" stroke={C.ink} strokeWidth="9" strokeLinecap="round"/>
 {[0,1,2,3].map((i)=>{const ph=((fa*1.2+i*22)%80)/80;return <circle key={i} cx={650+Math.sin(ph*6+i)*14} cy={1220-ph*160} r={10+ph*22} fill="#f4efe3" opacity={.7*(1-ph)}/>;})}
</g>)});
const wedding=({fa})=>({bg:(<g>
 <rect x="-300" y="-400" width="1680" height="2800" fill="#14203a"/>
 {Array.from({length:12},(_,i)=><path key={i} d={`M ${-100+i*110} -100 L ${-45+i*110} 390 L ${10+i*110} -100 Z`} fill={['#e8b84a','#cdbb9b','#12203a'][i%3]} stroke={C.ink} strokeWidth="5"/>)}
 {[0,1,2].map((r)=><g key={r}><path d={`M -100 ${380+r*90} Q 540 ${520+r*90} 1180 ${380+r*90}`} fill="none" stroke={C.ink} strokeWidth="4"/>
  {Array.from({length:15},(_,i)=>{const t=i/14,bx=-100+t*1280,by=(1-t)*(1-t)*(380+r*90)+2*t*(1-t)*(520+r*90)+t*t*(380+r*90)+8;
   return <circle key={i} cx={bx} cy={by} r="11" fill="#ffe08a" opacity={.7+.3*Math.sin(fa*.12+i+r*2)} stroke={C.ink} strokeWidth="3"/>;})}</g>)}
 <rect x="170" y="620" width="740" height="560" fill="#2c3f63" stroke={C.ink} strokeWidth="9"/>
 {[190,160,125,90,55].map((r,i)=><circle key={r} cx="540" cy="880" r={r} fill={i%2?'#14203a':'none'} stroke={C.yellow} strokeWidth="7"/>)}
 {[190,350,730,890].map((gx,k)=><g key={gx}>{Array.from({length:14},(_,i)=><circle key={i} cx={gx+Math.sin(fa*.04+i)*4} cy={640+i*34} r="16" fill={i%2?'#e8a23a':'#e0742a'} stroke={C.ink} strokeWidth="4"/>)}</g>)}
 <rect x="130" y="1180" width="820" height="130" fill={C.brown} stroke={C.ink} strokeWidth="8"/>
 <rect x="300" y="1060" width="480" height="130" rx="24" fill={C.brown2} stroke={C.yellow} strokeWidth="8"/>
 <rect x="-300" y="1310" width="1680" height="1200" fill="#4a3526"/>
 {Array.from({length:14},(_,i)=><rect key={i} x="-300" y={1330+i*70} width="1680" height="6" fill="#6b4f3a" opacity=".6"/>)}
</g>),fg:(<g>
 {[60,1020].map((tx)=><g key={tx}><ellipse cx={tx} cy="1760" rx="150" ry="60" fill={C.cream} stroke={C.ink} strokeWidth="8"/><rect x={tx-18} y="1760" width="36" height="140" fill={C.cream} stroke={C.ink} strokeWidth="6"/><circle cx={tx} cy="1720" r="30" fill="#e8a23a" stroke={C.ink} strokeWidth="6"/></g>)}
</g>)});
const bedroom=({fa,night})=>({bg:(<g>
 <rect x="-300" y="-400" width="1680" height="2000" fill={night?'#17233f':'#cdbb9b'}/>
 {Array.from({length:9},(_,i)=><rect key={i} x={-120+i*160} y="-400" width="30" height="1900" fill={night?'#1b2a4c':'#c2af8c'}/>)}
 <rect x="-300" y="1500" width="1680" height="900" fill={night?'#3a2b20':'#8a6b4e'}/><rect x="-300" y="1500" width="1680" height="24" fill={night?'#241a13':'#6b4f3a'} stroke={C.ink} strokeWidth="6"/>
 <rect x="720" y="360" width="260" height="420" fill={night?'#0b1427':'#f2e2b8'} stroke={C.brown2} strokeWidth="16"/>
 {night?<g><circle cx="870" cy="480" r="46" fill="#efe6c8"/>{Array.from({length:8},(_,i)=><circle key={i} cx={750+rnd(i)*200} cy={390+rnd(i+3)*180} r="3" fill="#f3e9c6" opacity={.5+.5*Math.sin(fa*.06+i)}/>)}</g>
  :<polygon points="720,780 980,780 1100,1500 560,1500" fill="#ffe9a0" opacity=".16"/>}
 <line x1="850" y1="360" x2="850" y2="780" stroke={C.brown2} strokeWidth="10"/><line x1="720" y1="570" x2="980" y2="570" stroke={C.brown2} strokeWidth="10"/>
 <path d="M 690 340 L 760 340 L 740 800 L 690 800 Z" fill={C.navy} stroke={C.ink} strokeWidth="6"/><path d="M 1010 340 L 940 340 L 960 800 L 1010 800 Z" fill={C.navy} stroke={C.ink} strokeWidth="6"/>
 <g transform={`rotate(${fa*14} 540 130)`}>{[0,120,240].map((a)=><ellipse key={a} cx="540" cy="130" rx="150" ry="16" fill={C.char} stroke={C.ink} strokeWidth="5" transform={`rotate(${a} 540 130)`} transform-origin="540 130"/>)}</g>
 <line x1="540" y1="-300" x2="540" y2="120" stroke={C.ink} strokeWidth="8"/><circle cx="540" cy="130" r="26" fill={C.brown2} stroke={C.ink} strokeWidth="6"/>
 <rect x="80" y="760" width="400" height="18" fill={C.brown2} stroke={C.ink} strokeWidth="6"/>
 {Array.from({length:9},(_,i)=><rect key={i} x={96+i*42} y={680-rnd(i)*20} width="34" height={98+rnd(i)*20-18} fill={['#b0452f','#2c3f63','#e8b84a','#6b4f3a','#cdbb9b'][i%5]} stroke={C.ink} strokeWidth="4"/>)}
 <rect x="470" y="1030" width="40" height="470" fill="none"/>
 <rect x="-40" y="1260" width="560" height="250" fill={C.brown2} stroke={C.ink} strokeWidth="8"/>
 <rect x="-40" y="1220" width="540" height="110" rx="26" fill={C.brown} stroke={C.ink} strokeWidth="8"/>
 <rect x="-10" y="1180" width="170" height="70" rx="30" fill={C.beige} stroke={C.ink} strokeWidth="8"/>
 <path d="M 200 330 L -60 1250 L 520 1250 Z" fill="#e9e4d6" opacity={night?.12:.2} stroke={C.ink} strokeOpacity=".4" strokeWidth="4"/>
 <rect x="760" y="1250" width="300" height="250" fill={C.brown2} stroke={C.ink} strokeWidth="8"/>
 <rect x="900" y="1150" width="20" height="100" fill={C.char} stroke={C.ink} strokeWidth="5"/><path d="M 850 1150 L 970 1150 L 940 1050 L 880 1050 Z" fill={C.yellow} stroke={C.ink} strokeWidth="7"/>
 {night&&<circle cx="910" cy="1120" r={420+Math.sin(fa*.2)*4} fill="url(#gGlow)" opacity=".75"/>}
</g>),fg:null});
const family=({fa})=>({bg:(<g>
 <rect x="-300" y="-400" width="1680" height="2000" fill="#b89c78"/><rect x="-300" y="900" width="1680" height="700" fill="#8a6b4e"/><rect x="-300" y="896" width="1680" height="14" fill={C.ink}/>
 {[[120,360],[300,330],[780,350],[960,400]].map(([fx,fy],i)=><g key={i}><rect x={fx-70} y={fy} width="140" height="180" fill="#e9e4d6" stroke={C.brown2} strokeWidth="12"/><circle cx={fx} cy={fy+70} r="34" fill={['#8f6446','#4a352c','#9c6e50','#7e5640'][i]} stroke={C.ink} strokeWidth="5"/><rect x={fx-44} y={fy+112} width="88" height="50" rx="22" fill={['#2c3f63','#7a3b2e','#6b4f3a','#12203a'][i]} stroke={C.ink} strokeWidth="5"/></g>)}
 <circle cx="540" cy="460" r="86" fill={C.cream} stroke={C.ink} strokeWidth="9"/>
 <line x1="540" y1="460" x2={540+54*Math.sin(fa*.01)} y2={460-54*Math.cos(fa*.01)} stroke={C.ink} strokeWidth="8" strokeLinecap="round"/><line x1="540" y1="460" x2={540+34*Math.sin(fa*.001+1)} y2={460-34*Math.cos(fa*.001+1)} stroke={C.ink} strokeWidth="9" strokeLinecap="round"/>
 <circle cx="540" cy="900" r="700" fill="url(#gGlow)" opacity=".55"/>
 <rect x="-60" y="1280" width="1200" height="260" fill="#6b4f3a" stroke={C.ink} strokeWidth="8"/>
 <rect x="-100" y="1500" width="1280" height="700" fill="url(#mat)" stroke={C.ink} strokeWidth="8"/>
</g>),fg:(<g>
 <ellipse cx="540" cy="1860" rx="330" ry="80" fill={C.brown2} stroke={C.ink} strokeWidth="9"/>
 {[0,1,2].map((i)=><g key={i}><ellipse cx={420+i*120} cy="1840" rx="48" ry="16" fill={C.cream} stroke={C.ink} strokeWidth="6"/><path d={`M ${384+i*120} 1840 q 0 -30 36 -30 q 36 0 36 30 Z`} fill={C.cream} stroke={C.ink} strokeWidth="6"/></g>)}
 {[0,1].map((i)=>{const ph=((fa*1.1+i*30)%70)/70;return <circle key={i} cx={472+i*120+Math.sin(ph*6)*8} cy={1800-ph*100} r={8+ph*14} fill="#f4efe3" opacity={.6*(1-ph)}/>;})}
</g>)});
const SC={street,teastall:tea,wedding,bedroom,family};
export const Scene=(id,o)=>SC[id](o);
"""

JS_MAIN = r"""
import React,{useState,useEffect} from 'react';
import {AbsoluteFill,useCurrentFrame,staticFile,delayRender,continueRender} from 'remotion';
import D from './data.json';
import {Scene,LAY,CAST,headPos} from './scenes.jsx';
import {Person} from './chars.jsx';
import {Bubble,Burst} from './fx.jsx';
import {C,clamp,lerp,sm,eo,eob,rnd} from './util.js';
const OUT={uniform:{top:'#cdbb9b',bottom:C.navy,accent:C.navy},tee:{top:C.brown,bottom:C.char,accent:C.yellow},shirt:{top:'#2c3f63',bottom:C.char,accent:C.beige},panjabi:{top:'#e0c27a',bottom:'#e9ddc3',accent:C.brown}};
const shotAt=(f)=>{for(let i=D.shots.length-1;i>=0;i--) if(f>=D.shots[i].s) return D.shots[i];return D.shots[0];};
const animFrame=(f)=>{let d=0;for(const [a,b] of D.freezes){if(f>a) d+=Math.min(f,b)-a;}return f-d;};
const punchEnv=(f)=>{let m=0;for(const p of D.punches){const t=f-p;if(t>=0&&t<36){const v=t<4?eo(t/4):Math.pow(1-(t-4)/32,2);m=Math.max(m,v);}}return m;};
const laughEnv=(f)=>{let m=0;for(const l of D.laughs){const t=f-l;if(t>=0&&t<45) m=Math.max(m,t<5?t/5:1-(t-5)/40);}return m;};
const gestAmt=(f)=>{let s=0;for(let i=0;i<12;i++) s+=D.amp[Math.max(0,f-i)]||0;return s/12;};
export const Main=()=>{
 const f=useCurrentFrame();
 const [h]=useState(()=>delayRender('grain'));
 useEffect(()=>{const im=new Image();const done=()=>continueRender(h);im.onload=done;im.onerror=done;im.src=staticFile('grain.png');},[h]);
 const fa=animFrame(f),sh=shotAt(f),li=f-sh.s,len=sh.e-sh.s,t=li/len,first=sh===D.shots[0];
 const pe=punchEnv(f),le=laughEnv(f),amp=D.amp[Math.min(f,D.amp.length-1)]||0,g=gestAmt(f);
 const age=lerp(sh.a0,sh.a1,t),lay=LAY[sh.scene],night=sh.tod==='night';
 const [,hy]=headPos(sh.scene,age),hd=lerp(1.32,1,age);
 const walking=first&&li<110,hx=first?lerp(lay.x-300,lay.x,eo(li/110)):lay.x;
 const sc=Scene(sh.scene,{fa,night});
 // camera
 const ez=sm(t);let z,fx=hx,fy=960;
 if(sh.type==='wide'){fx=540;fy=960;z=sh.cam==='zoomIn'?lerp(1.0,1.12,ez):1.1;if(sh.cam==='panL')fx=540+lerp(40,-40,ez);if(sh.cam==='panR')fx=540+lerp(-40,40,ez);}
 else if(sh.type==='medium'){fy=hy+210*lay.s;z=sh.cam==='zoomOut'?lerp(1.75,1.45,ez):lerp(1.45,1.7,ez);}
 else if(sh.type==='close'){fy=hy+20*lay.s;z=sh.cam==='zoomOut'?lerp(2.95,2.5,ez):lerp(2.5,2.95,ez);}
 else {fy=hy-16*lay.s;z=lerp(2.6,5.0,Math.pow(t,1.6));}
 z*=1+.14*pe+(!first&&li<8?.06*(1-eo(li/8)):0);
 const sk=pe>0&&f-(D.punches.filter((p)=>p<=f).pop()||-99)<8?(1-(f-(D.punches.filter((p)=>p<=f).pop()))/8):0;
 const hw=540/z,hh=960/z;
 fx=clamp(fx,hw-220,1080-hw+220);fy=clamp(fy,hh-200,1920-hh+300);
 const cam=`translate(${540+Math.sin(f*2.9)*9*sk},${960+Math.cos(f*3.7)*7*sk}) scale(${z}) translate(${-fx},${-fy})`;
 // hero
 const ft=sh.flexAt>=0?f-sh.flexAt:-1;
 const fe=ft<0||ft>84?0:ft<12?eob(ft/12):ft>70?1-(ft-70)/14:1;
 const hero=(<Person x={hx} y={lay.y} s={lay.s} age={age} skin="#4a352c" hair="messy" hairCol="#0e0b0a" outfit={sh.outfit} cols={OUT[sh.outfit]}
  expr={sh.expr} expr2={sh.pex} k={clamp(pe*.9)} mo={Math.min(1,amp*1.15)} look={[Math.sin(fa*.031+1)*.8,Math.sin(fa*.023)*.3]}
  fa={fa} seed={4} gest={g} flexP={fe} walk={walking} uid="h" sq={1+.05*pe} stache={age>.55}/>);
 const extras=CAST[sh.scene].map((c,i)=>(<Person key={i} {...c} age={c.age===undefined?1:c.age} fa={fa} uid={'x'+i} laugh={le} mo={le*.9}
  expr="deadpan" expr2="grin" k={clamp(le*1.3)} flip={sh.seed%2===1} look={[Math.sin(fa*.02+i)*.7,0]}/>));
 const bubs=sh.bubbles.map((b,i)=>{
  const tt=f-b.at;if(tt<0||tt>56) return null;let bx,by;
  if(b.who==='ex'&&CAST[sh.scene].length){const c=CAST[sh.scene][0];bx=c.x;by=c.y-(c.sit?464:764)*c.s*(c.age===0?.75:1)-170;}
  else{bx=hx+(hx>540?-130:130);by=hy-165*hd*lay.s-120;}
  return <Bubble key={i} x={bx} y={by} sym={b.sym} t={tt} scale={lay.s*2.2}/>;});
 const bursts=D.punches.filter((p)=>f>=p&&f-p<=16).map((p)=><Burst key={p} x={hx} y={hy} t={f-p} r={300*lay.s}/>);
 const fz=D.freezes.find(([a,b])=>f>=a&&f<=b);
 const freezeB=fz?<Bubble x={hx+(hx>540?-130:130)} y={hy-165*hd*lay.s-120} sym="..." t={f-fz[0]} dur={fz[1]-fz[0]+14} scale={lay.s*2.2}/>:null;
 const vig=night?.75:sh.tod==='warm'?.6:.4;
 const shift=Math.floor(f/3);
 return (<AbsoluteFill style={{background:'#000',filter:fz?'saturate(.72) contrast(1.06)':undefined}}>
  <svg width={D.width} height={D.height} viewBox={`0 0 ${D.width} ${D.height}`} style={{display:'block'}}>
   <defs>
    <linearGradient id="gDay" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stopColor="#cfc3a0"/><stop offset="1" stopColor="#f0dfb2"/></linearGradient>
    <linearGradient id="gNight" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stopColor="#070d1e"/><stop offset="1" stopColor="#1b2c52"/></linearGradient>
    <radialGradient id="gGlow"><stop offset="0" stopColor="#ffd27a" stopOpacity=".9"/><stop offset="1" stopColor="#ffd27a" stopOpacity="0"/></radialGradient>
    <radialGradient id="gVig" cx="50%" cy="50%" r="75%"><stop offset=".5" stopColor="#000" stopOpacity="0"/><stop offset="1" stopColor="#000" stopOpacity={vig}/></radialGradient>
    <pattern id="brick" width="90" height="46" patternUnits="userSpaceOnUse"><rect width="90" height="46" fill="#8d6a4e"/><path d="M0 0H90M0 23H90M0 46H90M30 0V23M75 23V46" stroke="#4a3526" strokeWidth="4" fill="none"/></pattern>
    <pattern id="lungi" width="44" height="44" patternUnits="userSpaceOnUse"><rect width="44" height="44" fill="#2c3f63"/><path d="M0 0H44M0 22H44M0 0V44M22 0V44" stroke="#cdbb9b" strokeWidth="4" fill="none"/></pattern>
    <pattern id="mat" width="80" height="80" patternUnits="userSpaceOnUse"><rect width="80" height="80" fill="#6b4f3a"/><path d="M40 6L74 40L40 74L6 40Z" fill="#cdbb9b" stroke="#120b09" strokeWidth="3"/><circle cx="40" cy="40" r="10" fill="#e8b84a"/></pattern>
    <pattern id="grain" width="512" height="512" patternUnits="userSpaceOnUse" patternTransform={`translate(${(shift*37)%512} ${(shift*91)%512})`}><image href={staticFile('grain.png')} width="512" height="512"/></pattern>
   </defs>
   <g transform={cam}>
    {sc.bg}
    <g transform={`translate(${Math.sin(Math.floor(fa/6)*7.3)*1.4},${Math.cos(Math.floor(fa/6)*5.1)*1.2}) rotate(${Math.sin(Math.floor(fa/6)*3.9)*.18} ${hx} ${lay.y})`}>{extras}{hero}</g>
    {sc.fg}{bursts}{bubs}{freezeB}
   </g>
   {sh.tod==='day'&&<rect width={D.width} height={D.height} fill="#ffcf70" opacity=".32" style={{mixBlendMode:'soft-light'}}/>}
   {sh.tod==='warm'&&<g><rect width={D.width} height={D.height} fill="#ff9a3c" opacity=".42" style={{mixBlendMode:'soft-light'}}/><rect width={D.width} height={D.height} fill="#7a4a28" opacity=".14" style={{mixBlendMode:'multiply'}}/></g>}
   {night&&<g><rect width={D.width} height={D.height} fill="#0b1a44" opacity=".5" style={{mixBlendMode:'multiply'}}/><rect width={D.width} height={D.height} fill="#3a5aa0" opacity=".14" style={{mixBlendMode:'soft-light'}}/></g>}
   {pe>.08&&Array.from({length:28},(_,i)=>{const a=i*Math.PI*2/28+rnd(i)*.1,c=Math.cos(a),s=Math.sin(a);return <polygon key={i} points={`${540+c*1250},${960+s*1250} ${540+c*560-s*7},${960+s*560+c*7} ${540+c*560+s*7},${960+s*560-c*7}`} fill="#fff" opacity={.16*pe}/>;})}
   <rect width={D.width} height={D.height} fill="url(#gVig)"/>
   {fz&&<rect width={D.width} height={D.height} fill="#000" opacity=".14"/>}
   <rect width={D.width} height={D.height} fill="url(#grain)" opacity=".16" style={{mixBlendMode:'multiply'}}/>
   {!first&&li<6&&<rect width={D.width} height={D.height} fill="#fff" opacity={.3*(1-li/6)}/>}
  </svg>
 </AbsoluteFill>);
};
"""

JS_FILES = {"util.js": JS_UTIL, "index.jsx": JS_INDEX, "Root.jsx": JS_ROOT, "fx.jsx": JS_FX, "chars.jsx": JS_CHARS,
            "scenes.jsx": JS_SCENES, "Main.jsx": JS_MAIN, "render.cjs": JS_RENDER}

if __name__ == "__main__":
    main()
