#!/usr/bin/env python3
"""
Single-file pipeline: Elevenlabs.mp3 -> 1080x1920 @ 60fps 2D animation (Remotion), synced to the audio.

  python make_video.py              full run (resumes automatically if interrupted)
  python make_video.py --check      render 10 preview stills (one per scene) and stop
  python make_video.py --prep-only  only analyse audio, mix sound, write project

Needs: Python 3.9+, Node 18+, ffmpeg in PATH, internet on first run (npm + Chrome download).
"""
import os, sys, subprocess, shutil, json, time, math, re, hashlib, argparse, wave, zlib, struct

OUT = r"C:\Users\laptop villa\Documents\cnd"
AUDIO_NAME = "Elevenlabs.mp3"
FPS = 60
SR = 44100
CHUNK = 300                      # frames per resumable chunk (5 s)
SCENE_WEIGHTS = [.07, .11, .10, .11, .10, .12, .09, .12, .09, .09]   # share of narration per scene (edit freely)
HB = 0.85                        # bedroom heartbeat period (s)  -- must match JS
ECGP, RPK = 0.9, 0.25            # hospital ECG period / R-peak phase -- must match JS

ap = argparse.ArgumentParser()
ap.add_argument("--out", default=OUT)
ap.add_argument("--check", action="store_true")
ap.add_argument("--prep-only", action="store_true")
ap.add_argument("--chunk", type=int, default=CHUNK)
ap.add_argument("--concurrency", type=int, default=0)
ap.add_argument("--jpeg", action="store_true", help="faster, slightly lower quality frames (default PNG)")
ARGS = ap.parse_args()
OUT = ARGS.out
PROJ = os.path.join(OUT, "remotion_project")
RENDERS = os.path.join(OUT, "renders")
try: sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception: pass

# ----------------------------------------------------------------- progress UI
class Progress:
    STAGES = [("Setup & checks", 2), ("Audio analysis", 3), ("Sound design & mix", 5), ("Install Remotion", 4),
              ("Bundle project", 2), ("Render frames", 78), ("Assemble & verify", 6)]
    def __init__(s): s.t0 = time.time(); s.i = -1; s.st = time.time(); s.ended = True
    def start(s, name):
        if not s.ended: s.end()
        s.ended = False; s.i = [n for n, _ in s.STAGES].index(name); s.st = time.time(); s.show(0, "")
    def end(s):
        if s.ended: return
        s.ended = True; s.show(1, ""); print(f"  -> done in {time.time()-s.st:.1f}s")
    def show(s, frac, detail):
        done = sum(w for _, w in s.STAGES[:s.i]); cur = s.STAGES[s.i][1]
        pct = (done + cur * min(1, frac)) / sum(w for _, w in s.STAGES) * 100
        bar = int(pct / 2); el = time.time() - s.t0
        line = f"\r[{'#'*bar}{'-'*(50-bar)}] {pct:5.1f}% | {s.STAGES[s.i][0]:<20} | {detail} | elapsed {fmt(el)}"
        sys.stdout.write(line.ljust(150)[:150]); sys.stdout.flush()
PG = Progress()
def fmt(sec):
    sec = int(max(0, sec)); return f"{sec//3600:02d}:{sec%3600//60:02d}:{sec%60:02d}"
def log(msg): sys.stdout.write("\r" + " " * 150 + "\r" + msg + "\n"); sys.stdout.flush()

def need(cmd):
    p = shutil.which(cmd)
    if not p: sys.exit(f"ERROR: '{cmd}' not found in PATH. Install it and retry.")
    return p

# ----------------------------------------------------------------- stage 0: setup
PG.start("Setup & checks")
FFMPEG = need("ffmpeg"); FFPROBE = need("ffprobe"); NODE = need("node"); NPM = need("npm"); NPX = need("npx")
try:
    import numpy as np
    from scipy.signal import butter, sosfilt
except ImportError:
    log("Installing numpy + scipy ...")
    subprocess.check_call([sys.executable, "-m", "pip", "install", "numpy", "scipy"])
    import numpy as np
    from scipy.signal import butter, sosfilt
os.makedirs(OUT, exist_ok=True); os.makedirs(RENDERS, exist_ok=True)
src = os.path.join(OUT, AUDIO_NAME)
if not os.path.exists(src):
    for d in (os.path.dirname(os.path.abspath(__file__)), os.getcwd()):
        c = os.path.join(d, AUDIO_NAME)
        if os.path.exists(c): shutil.copy(c, src); break
if not os.path.exists(src): sys.exit(f"ERROR: put {AUDIO_NAME} inside {OUT}")

# ----------------------------------------------------------------- stage 1: audio analysis
PG.start("Audio analysis")
raw = subprocess.run([FFMPEG, "-v", "error", "-i", src, "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"],
                     capture_output=True, check=True).stdout
voice = np.frombuffer(raw, dtype=np.float32).astype(np.float64)
DUR = len(voice) / SR
TOTAL = int(math.ceil(DUR * FPS - 1e-9))          # video length in frames (audio padded to match exactly)
PG.show(.2, f"{DUR:.3f}s audio -> {TOTAL} frames @ {FPS}fps")
cs = np.concatenate([[0], np.cumsum(voice ** 2)])
half = int(SR / FPS)
ctr = ((np.arange(TOTAL) + .5) / FPS * SR).astype(int)
lo_i = np.clip(ctr - half, 0, len(voice)); hi_i = np.clip(ctr + half, 0, len(voice))
rms = np.sqrt((cs[hi_i] - cs[lo_i]) / np.maximum(hi_i - lo_i, 1))
env = np.clip(rms / max(np.percentile(rms, 97), 1e-6), 0, 1) ** .8
sm = np.zeros(TOTAL); v = 0.0
for i, x in enumerate(env):                       # fast attack, slower release -> natural lip flap
    v = x if x > v else v + (x - v) * .35
    sm[i] = v
env = sm
# beats (stress peaks)
beats = []
for i in range(12, TOTAL - 13):
    w = env[i - 12:i + 13]
    if env[i] == w.max() and env[i] > .55 and env[i] - env[i - 10:i].min() > .25:
        if not beats or i / FPS - beats[-1]["t"] > .3: beats.append({"t": round(i / FPS, 3), "s": round(float(env[i]), 3)})
bp = np.zeros(TOTAL)
for b in beats:
    f0 = int(b["t"] * FPS); n = min(40, TOTAL - f0)
    bp[f0:f0 + n] += b["s"] * np.exp(-np.arange(n) / 5.0)
bp = np.clip(bp, 0, 1)
# pauses -> scene cut points (cuts always land in silences between spoken phrases)
h10 = SR // 100; n10 = len(voice) // h10
e10 = np.sqrt((voice[:n10 * h10].reshape(n10, h10) ** 2).mean(1)); sil = e10 < np.percentile(e10, 98) * .06
pauses = []; i = 0
while i < n10:
    if sil[i]:
        j = i
        while j < n10 and sil[j]: j += 1
        if j - i >= 45: pauses.append((i + j) / 200)
        i = j
    else: i += 1
cuts = []; acc = 0
for w in SCENE_WEIGHTS[:-1]:
    acc += w; c = acc * DUR; prev = cuts[-1] if cuts else 0
    cand = [p for p in pauses if abs(p - c) < 9 and p > prev + 4.5 and p < DUR - 5]
    cuts.append(min(cand, key=lambda p: abs(p - c)) if cand else max(c, prev + 4.5))
bounds = [0.0] + cuts + [DUR]
scenes = [{"id": k, "s": round(bounds[k], 3), "e": round(bounds[k + 1], 3)} for k in range(len(SCENE_WEIGHTS))]
scenes[-1]["e"] = round(TOTAL / FPS, 3)

def pick(sc, n, lo, hi, minsep=1.2):
    a = sc["s"] + lo * (sc["e"] - sc["s"]); b = sc["s"] + hi * (sc["e"] - sc["s"])
    out = []
    for x in sorted([x for x in beats if a <= x["t"] <= b], key=lambda x: -x["s"]):
        if all(abs(x["t"] - o) >= minsep for o in out): out.append(x["t"])
        if len(out) == n: break
    j = 0
    while len(out) < n: out.append(a + (b - a) * (j + 1) / (n + 1)); j += 1
    return sorted(out)
SPEC = [(0, "thunder", 1, .45, .9, 2), (1, "heart", 2, .2, .92, 1.5), (1, "bell", 1, .08, .5, 2), (2, "heart", 2, .2, .92, 1.5),
        (3, "notif", 3, .12, .85, 1.6), (4, "horn", 1, .08, .4, 2), (4, "sting", 1, .55, .88, 2), (5, "impact", 4, .1, .95, 1.1),
        (6, "horn", 1, .15, .45, 2), (6, "crash", 1, .6, .92, 2), (8, "boing", 3, .1, .9, 1.3), (8, "trombone", 1, .8, .97, 2)]
events = []
for k, ty, n, lo, hi, ms in SPEC:
    for t in pick(scenes[k], n, lo, hi, ms): events.append({"k": k, "type": ty, "t": round(t, 3)})
for k in range(len(scenes) - 1):
    events.append({"k": k, "type": "whoosh", "t": round(scenes[k]["e"] - .45, 3)})
events.sort(key=lambda e: e["t"])
data = {"fps": FPS, "total": TOTAL, "dur": round(DUR, 3), "scenes": scenes, "events": events,
        "env": [round(float(x), 3) for x in env], "bp": [round(float(x), 3) for x in bp]}
PG.show(1, f"{len(beats)} stress beats, {len(pauses)} pauses, {len(events)} sound events")
PG.end()

# ----------------------------------------------------------------- stage 2: sound design + mix
PG.start("Sound design & mix")
def tt(d): return np.arange(int(d * SR)) / SR
def ex_(t, k): return np.exp(-t * k)
def nz(d, seed=0): return np.random.default_rng(seed).standard_normal(int(d * SR))
def _f(kind, x, fc):
    return sosfilt(butter(2, np.array(fc) / (SR / 2), kind, output="sos"), x)
def lp(x, fc): return _f("low", x, fc)
def hp(x, fc): return _f("high", x, fc)
def bpf(x, a, b): return _f("band", x, [a, b])
def nrm(x): return x / (np.max(np.abs(x)) + 1e-9)
def sine(f, d, k=6): t = tt(d); return np.sin(2 * np.pi * f * t) * ex_(t, k)
def sweep(f0, f1, d, k=5):
    t = tt(d); f = f0 * (f1 / f0) ** (t / d); return np.sin(2 * np.pi * np.cumsum(f) / SR) * ex_(t, k)
def gate(d, a=.004, r=None):
    t = tt(d); r = r or d * .4; return np.minimum(t / a, 1) * np.minimum((d - t) / r, 1)
def saw(f, d, h=8):
    t = tt(d); return sum(np.sin(2 * np.pi * f * n * t) / n for n in range(1, h + 1))
def cat(*parts, gaps=None):
    L = max(int(o * SR) + len(p) for o, p in parts); y = np.zeros(L)
    for o, p in parts: y[int(o * SR):int(o * SR) + len(p)] += p
    return y
def whoosh():
    d = 1.0; t = tt(d); n = nz(d, 3); g = lambda mu, s: np.exp(-((t - mu) / s) ** 2)
    return nrm(bpf(n, 250, 900) * g(.38, .16) + bpf(n, 900, 2800) * g(.48, .15) + bpf(n, 2800, 8000) * g(.58, .13))
def ping():
    a = cat((0, sine(1318, .7, 7)), (0, .6 * sine(1975, .6, 8))); return nrm(cat((0, a), (.13, a * .8)))
def impact():
    d = .7; return nrm(sweep(150, 38, d, 6) + .7 * lp(nz(d, 1), 900) * ex_(tt(d), 14) + .5 * lp(nz(d, 2), 4000) * ex_(tt(d), 40))
def crash():
    d = 1.6; t = tt(d); return nrm(lp(nz(d, 4), 6000) * ex_(t, 4) + sweep(95, 30, d, 3) + .6 * bpf(nz(d, 5), 1500, 5000) * ex_(t, 9))
def sting():
    d = 1.4; t = tt(d); x = sum(saw(f * (1 + .05 * t), d, 6) for f in (523, 554, 740)); return nrm(lp(x, 3000) * ex_(t, 2.2) + .3 * hp(nz(d, 6), 3000) * ex_(t, 6))
def sparkle():
    return nrm(cat(*[(i * .07, sine(f, .5, 7)) for i, f in enumerate((1568, 1976, 2349, 3136, 3951))]))
def bell():
    r = lambda: cat((0, sine(2500, .5, 9)), (0, .6 * sine(3750, .5, 11)), (0, .4 * sine(5200, .4, 14))); return nrm(cat((0, r()), (.17, r() * .8)))
def horn():
    d = .6; t = tt(d); x = sum(np.sin(2 * np.pi * f * n * t) / n for f in (392, 466) for n in (1, 2, 3)); return nrm(lp(x, 2500) * gate(d, .02, .1))
def boing():
    d = .8; t = tt(d); f = 180 + 420 * np.exp(-t * 7) + 40 * np.sin(2 * np.pi * 18 * t) * np.exp(-t * 4)
    return nrm(np.sin(2 * np.pi * np.cumsum(f) / SR) * ex_(t, 4))
def trombone():
    notes = [(233, .38), (220, .38), (208, .38)]; parts = []; o = 0
    for f, d in notes: parts.append((o, lp(saw(f, d), 1800) * gate(d, .03, .08))); o += d
    d = 1.1; t = tt(d); f = 196 * (1 - .22 * t / d) * (1 + .02 * np.sin(2 * np.pi * 6 * t))
    parts.append((o, lp(sum(np.sin(2 * np.pi * np.cumsum(f * n) / SR) / n for n in range(1, 9)), 1800) * gate(d, .03, .35)))
    return nrm(cat(*parts))
def thunder():
    d = 3.2; t = tt(d); r = lp(nz(d, 7), 320) * ex_(t, 1.0) * (1 + .5 * np.sin(2 * np.pi * 3.1 * t)); return nrm(r + .5 * hp(nz(d, 8), 1500) * ex_(t, 14))
SFX = {"whoosh": (whoosh, .22), "notif": (ping, .20), "impact": (impact, .32), "crash": (crash, .34), "sting": (sting, .24),
       "heart": (sparkle, .17), "bell": (bell, .15), "horn": (horn, .18), "boing": (boing, .22), "trombone": (trombone, .20), "thunder": (thunder, .30)}
CACHE = {k: v[0]() for k, v in SFX.items()}
PG.show(.2, "synthesised effects")

def amb(kind, d, seed):
    n = nz(d, seed); t = tt(d)
    if kind == "rain":
        x = bpf(n, 1200, 9000) * .6 + hp(n, 5000) * .15; rg = np.random.default_rng(seed + 1)
        for _ in range(int(d * 3)):
            o = int(rg.random() * (len(x) - 3000)); x[o:o + 2500] += .8 * np.sin(2 * np.pi * rg.uniform(1800, 3200) * tt(2500 / SR)) * ex_(tt(2500 / SR), 60)
    elif kind == "room": x = lp(n, 180) * .6 + .15 * np.sin(2 * np.pi * 100 * t)
    elif kind == "street": x = lp(n, 650) * (1 + .4 * np.sin(2 * np.pi * .15 * t + seed))
    elif kind == "night": x = lp(n, 300) * .5 + .12 * np.sin(2 * np.pi * 4300 * t) * (np.sin(2 * np.pi * 14 * t) > 0) * (np.sin(2 * np.pi * .3 * t) > -.2)
    else: x = .25 * np.sin(2 * np.pi * 120 * t) + .1 * np.sin(2 * np.pi * 240 * t) + hp(n, 3000) * .12 + lp(n, 250) * .3
    return x / (np.std(x) + 1e-9)
AMB = ["rain", "street", "room", "night", "night", "room", "street", "hospital", "night", "rain"]
AMBG = [.026, .026, .018, .020, .020, .018, .026, .018, .018, .026]
CHORD = [[110, 164.8, 220, 261.6], [261.6, 329.6, 392, 493.9], [174.6, 220, 261.6, 329.6], [98, 103.8, 146.8], [87.3, 92.5, 130.8],
         [55, 82.4, 110], [98, 110, 146.8], [220, 261.6, 329.6], [220, 261.6, 311.1], [196, 246.9, 293.7, 392]]
PLUCK = {1, 2, 9}
def music(k, d):
    t = tt(d); x = sum(np.sin(2 * np.pi * f * t + i) + .5 * np.sin(2 * np.pi * f * 1.003 * t) for i, f in enumerate(CHORD[k]))
    x = x * (1 + .25 * np.sin(2 * np.pi * (6 if k in (3, 4) else .25) * t))
    if k == 5: x = x * .3 + np.tile(np.pad(sine(55, .45, 9), (0, int(.05 * SR))), int(d / .5) + 2)[:len(t)] * 3
    if k in PLUCK:
        for j in range(int(d / .5)):
            f = CHORD[k][j % len(CHORD[k])] * 2; p = sine(f, .6, 5) * 1.5; o = int(j * .5 * SR); x[o:o + len(p)] += p[:max(0, len(x) - o)]
    return x / (np.std(x) + 1e-9)

N = int(round(TOTAL / FPS * SR))
V = np.zeros(N); V[:min(N, len(voice))] = voice[:N]; V = V / np.max(np.abs(V)) * .88
L = np.zeros(N); R = np.zeros(N); SL = np.zeros(N); SRr = np.zeros(N); BL = np.zeros(N); BR = np.zeros(N)
def put(buf, sig, t0, g=1.0):
    o = int(t0 * SR); a = max(0, -o); b = min(len(sig), N - o)
    if b > a: buf[o + a:o + b] += sig[a:b] * g
for k, sc in enumerate(scenes):
    t0 = max(0, sc["s"] - .4); d = sc["e"] - t0 + .4; fd = np.minimum(np.minimum(tt(d) / .5, 1), np.minimum((d - tt(d)) / .5, 1))
    put(BL, amb(AMB[k], d, 10 + k) * fd, t0, AMBG[k]); put(BR, amb(AMB[k], d, 50 + k) * fd, t0, AMBG[k])
    m = music(k, d) * fd; put(SL, m, t0, .022); put(SRr, m, t0, .022)
    PG.show(.2 + .5 * (k + 1) / len(scenes), f"ambience + music, scene {k+1}/{len(scenes)}")
rg = np.random.default_rng(5)
for e in events:
    fn, g = SFX[e["type"]]; pan = rg.uniform(-.3, .3)
    put(L, CACHE[e["type"]], e["t"], g * (1 - pan) ** .5); put(R, CACHE[e["type"]], e["t"], g * (1 + pan) ** .5)
s3 = scenes[3]; j = 0                                         # bedroom heartbeat (matches JS HB)
while s3["s"] + j * HB < s3["e"]:
    tb = s3["s"] + j * HB; gg = .08 + .16 * (tb - s3["s"]) / (s3["e"] - s3["s"]); th = sine(58, .25, 16)
    put(L, th, tb, gg); put(R, th, tb, gg); put(L, th * .7, tb + .22, gg); put(R, th * .7, tb + .22, gg); j += 1
s7 = scenes[7]; j = 0; bp_ = np.sin(2 * np.pi * 980 * tt(.09)) * gate(.09, .003, .05)   # hospital monitor beeps (match JS ECGP/RPK)
while s7["s"] + j * ECGP < s7["e"]:
    tb = s7["s"] + j * ECGP + RPK * ECGP; put(L, bp_, tb, .09); put(R, bp_, tb, .09); j += 1
# voice-driven ducking: effects/ambience/music always sit under the narration
vh = np.sqrt(np.convolve(V ** 2, np.ones(h10) / h10, "same"))
ve = np.clip(vh / (np.percentile(vh, 90) + 1e-9), 0, 1); 
ker = np.exp(-np.arange(int(.18 * SR)) / (.06 * SR)); ve = np.clip(np.convolve(ve, ker / ker.sum(), "same") * 1.3, 0, 1)
dsfx = 1 - .30 * ve; dbg = 1 - .55 * ve
mixL = V + L * dsfx + (BL + SL) * dbg; mixR = V + R * dsfx + (BR + SRr) * dbg
pk = max(np.max(np.abs(mixL)), np.max(np.abs(mixR)))
if pk > .97: mixL *= .97 / pk; mixR *= .97 / pk
sig = np.stack([mixL, mixR], 1)
WAV = os.path.join(OUT, "mix.wav")
with wave.open(WAV, "wb") as w:
    w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR); w.writeframes((sig * 32767).astype("<i2").tobytes())
PG.show(1, f"mix.wav {N/SR:.3f}s (voice peak {np.max(np.abs(V)):.2f}, effects <= {max(g for _, g in SFX.values()):.2f})")
PG.end()

# ----------------------------------------------------------------- project files (JS)
FILES = {}
FILES["package.json"] = json.dumps({"name": "story", "version": "1.0.0", "private": True,
    "dependencies": {"@remotion/cli": "4", "remotion": "4", "react": "18", "react-dom": "18"}}, indent=1)
FILES["src/index.jsx"] = r'''import {registerRoot} from 'remotion';
import {Root} from './Root';
registerRoot(Root);
'''
FILES["src/Root.jsx"] = r'''import React from 'react';
import {Composition} from 'remotion';
import {Story} from './Story';
import data from './data.json';
export const Root=()=><Composition id="Story" component={Story} durationInFrames={data.total} fps={data.fps} width={1080} height={1920}/>;
'''
FILES["src/kit.jsx"] = r'''import React,{createContext,useContext} from 'react';
export const Ctx=createContext(null);
export const useT=()=>useContext(Ctx);
export const clamp=(v,a=0,b=1)=>Math.min(b,Math.max(a,v));
export const lerp=(a,b,t)=>a+(b-a)*t;
export const eio=t=>{t=clamp(t);return t<.5?4*t*t*t:1-Math.pow(-2*t+2,3)/2};
export const eo=t=>1-Math.pow(1-clamp(t),3);
export const ob=t=>{t=clamp(t);return 1+2.7*Math.pow(t-1,3)+1.7*Math.pow(t-1,2)};
export const rnd=n=>{const x=Math.sin(n*127.1+311.7)*43758.5453;return x-Math.floor(x)};
export const C={ol:'#10121c',navy:'#0f1b3d',navy2:'#1b2a54',navy3:'#2b3a6e',brown:'#6b4a36',brown2:'#8a6347',brown3:'#3f2c22',grey:'#3a3d46',grey2:'#5c606b',grey3:'#8b8f99',yel:'#f3e3a3',yel2:'#d9c47a',wh:'#e9e6d8',red:'#a8453f',blue:'#9fc3d9',pink:'#c46a6a'};
export const Rc=({x,y,w,h,f,r=0,sw=6,o=1,...p})=><rect x={x} y={y} width={w} height={h} rx={r} fill={f} stroke={C.ol} strokeWidth={sw} opacity={o} {...p}/>;
export const Ci=({x,y,r,f,sw=6,...p})=><circle cx={x} cy={y} r={r} fill={f} stroke={C.ol} strokeWidth={sw} {...p}/>;
export const Pa=({d,f='none',sw=6,s=C.ol,...p})=><path d={d} fill={f} stroke={s} strokeWidth={sw} strokeLinejoin="round" strokeLinecap="round" {...p}/>;

const B=o=>({bl:0,br:0,bt:0,eo:1,ps:1,sm:.15,mo:0,bs:0,sw:0,te:0,vn:0,dz:0,...o});
export const EX={
 neutral:B({}),
 excited:B({bl:-9,br:-9,bt:-3,eo:1.15,ps:1.1,sm:1,mo:.55,bs:.35}),
 affection:B({bl:-3,br:-3,bt:-7,eo:.78,ps:1.2,sm:.75,bs:.95}),
 suspicion:B({bl:5,br:-7,bt:13,eo:.5,ps:.85,sm:-.25}),
 frustration:B({bl:9,br:9,bt:22,eo:.72,ps:.85,sm:-.75,mo:.2,vn:1}),
 nervous:B({bl:-6,br:-6,bt:-11,eo:1.1,ps:.7,sm:-.1,mo:.12,sw:1}),
 shock:B({bl:-16,br:-16,bt:0,eo:1.5,ps:.5,sm:0,mo:.95,sw:.4}),
 regret:B({bl:-4,br:-4,bt:-18,eo:.7,ps:1.25,sm:-1,mo:.4,te:1,sw:.3}),
 dizzy:B({bl:-2,br:-2,eo:1.2,sm:.4,mo:.3,dz:1}),
 laugh:B({bl:-6,br:-6,bt:-4,eo:.35,sm:1,mo:.9,bs:.3}),
};
export const POSE={
 down:{l:[-185,260],r:[185,260]},phone:{l:[-185,260],r:[80,40]},hide:{l:[-185,260],r:[150,300]},
 head:{l:[-110,-195],r:[110,-195]},point:{l:[-185,260],r:[340,20]},hips:{l:[-200,170],r:[200,170]},
 chest:{l:[-60,140],r:[60,140]},mouth:{l:[-185,260],r:[40,-45]},up:{l:[-230,-60],r:[230,-60]},
 wave:{l:[-185,260],r:[250,-120]},hold:{l:[-80,120],r:[80,120]},sofa:{l:[-120,200],r:[120,200]},
};
const seg=(keys,t,ramp)=>{let i=0;while(i<keys.length-1&&t>=keys[i+1][0])i++;return [keys[Math.max(0,i-1)][1],keys[i][1],eio((t-keys[i][0])/ramp)]};
export const exAt=(keys,t,ramp=.35)=>{const [a,b,k]=seg(keys,t,ramp);const A=EX[a],Bb=EX[b],o={};for(const q in A)o[q]=lerp(A[q],Bb[q],k);return o};
export const mixPose=(A,Bb,k)=>({l:[lerp(A.l[0],Bb.l[0],k),lerp(A.l[1],Bb.l[1],k)],r:[lerp(A.r[0],Bb.r[0],k),lerp(A.r[1],Bb.r[1],k)]});
export const poseAt=(keys,t,ramp=.5)=>{const [a,b,k]=seg(keys,t,ramp);return mixPose(POSE[a],POSE[b],k)};

const CL={young:'#6b4a36',old:'#1b2a54',girl:'#d8c27c',doc:'#d9d6c8',rival:'#3a3d46'};
const SK={young:'#c9a283',girl:'#d2ab8e',old:'#b98f72',doc:'#a98466',rival:'#bf9677'};
const SH={young:'#a88467',girl:'#b08d72',old:'#977257',doc:'#8a684f',rival:'#a07a5e'};
const ik=(sx,sy,hx,hy,side)=>{const L1=150,L2=150;const dx=hx-sx,dy=hy-sy;let d=Math.hypot(dx,dy)||1;const mx=L1+L2-2;if(d>mx){hx=sx+dx/d*mx;hy=sy+dy/d*mx;d=mx}
 const a=Math.atan2(hy-sy,hx-sx),c=Math.acos(clamp((L1*L1+d*d-L2*L2)/(2*L1*d),-1,1));
 const c1=[sx+Math.cos(a+c)*L1,sy+Math.sin(a+c)*L1],c2=[sx+Math.cos(a-c)*L1,sy+Math.sin(a-c)*L1];
 return [(c1[0]-c2[0])*side>0?c1:c2,[hx,hy]]};
const spiral=t=>{let d='M 0 0';for(let i=1;i<=36;i++){const a=i*.55+t*9,r=i*.62;d+=` L ${(Math.cos(a)*r).toFixed(1)} ${(Math.sin(a)*r).toFixed(1)}`}return d};
const Eye=({cx,ey,ps,lx,ly,dz,id,t})=><g transform={`translate(${cx} -130)`}>
 <clipPath id={id}><ellipse rx="25" ry={27*ey}/></clipPath>
 <ellipse rx="25" ry={27*ey} fill="#f4f0e2"/>
 <g clipPath={`url(#${id})`}>{dz>.5?<Pa d={spiral(t)} s="#1a1620" sw={4}/>:<><circle cx={lx*9} cy={ly*7} r={11*ps} fill="#1a1620"/><circle cx={lx*9+4} cy={ly*7-4} r="3.6" fill="#fff"/></>}</g>
 <ellipse rx="25" ry={27*ey} fill="none" stroke={C.ol} strokeWidth="5"/></g>;
const Arm=({sx,sy,el,h,col,sk})=>{const d=`M ${sx} ${sy} L ${el[0]} ${el[1]} L ${h[0]} ${h[1]}`;return <g><Pa d={d} sw={70}/><Pa d={d} s={col} sw={54}/><Ci x={h[0]} y={h[1]} r={30} f={sk}/></g>};
export const Phone=({s=1,on=true})=><g transform={`scale(${s})`}>
 {on&&<circle r="190" cx="0" cy="-30" fill="url(#glowC)" opacity=".5"/>}
 <rect x="-38" y="-70" width="76" height="140" rx="14" fill="#161827" stroke={C.ol} strokeWidth="6"/>
 <rect x="-30" y="-58" width="60" height="112" rx="8" fill={on?'#cfe6f2':'#1b2238'}/>
 {on&&[0,1,2].map(i=><rect key={i} x={-22+(i%2)*8} y={-48+i*24} width={36-(i%2)*8} height="12" rx="6" fill={i%2?C.navy3:C.navy2} opacity=".7"/>)}</g>;

export const Person=({who='young',x=0,y=0,s=1,flip=1,ex=EX.neutral,mouth=0,look=[0,0],pose=POSE.down,phone=false,tilt=0,dy=0,sq=1,sil=false,off=0,band=false,mw=1,children})=>{
 const {t}=useT();const e=ex,sk=SK[who],cl=CL[who],sh=SH[who];
 const uid=`${who}${Math.round(x)}_${Math.round(y)}_${Math.round(s*100)}`;
 const br=1+Math.sin((t+off)*1.85)*.012,bk=(t+off*1.7)%3.3,bl=bk<.15?Math.sin(bk/.15*Math.PI):0;
 const ey=Math.max(.05,e.eo*(1-bl*.96)),lx=look[0],ly=look[1];
 const mo=clamp(Math.max(e.mo,mouth)),sm=e.sm;
 const mwid=32*mw*(1+Math.max(sm,0)*.35)*(1-mo*.15),cy=-55,cn=cy-sm*9,tc=cy+sm*16,bc=tc+mo*70;
 const [elL,hL]=ik(-125,95,pose.l[0],pose.l[1],-1),[elR,hR]=ik(125,95,pose.r[0],pose.r[1],1);
 const hc=who==='old'?'#6c6e78':who==='doc'?'#8b8f99':'#171a2b',brw=(who==='old'||who==='doc')?'#4a4b55':'#12131f';
 const sw=((t*50)%50);
 return <g transform={`translate(${x} ${y}) scale(${flip*s/sq} ${s*sq})`} filter={sil?'url(#sil)':undefined}>
 {who==='girl'&&<Pa d="M -135 -230 C -190 -120 -200 120 -170 335 L 170 335 C 200 120 190 -120 135 -230 C 100 -300 -100 -300 -135 -230Z" f="#161726" sw={8}/>}
 <g transform={`translate(0 335) scale(1 ${br}) translate(0 -335)`}>
  <Pa d="M -150 335 L -150 125 Q -150 52 -72 42 L 72 42 Q 150 52 150 125 L 150 335 Z" f={cl} sw={8}/>
  <path d="M 40 42 L 72 42 Q 150 52 150 125 L 150 335 L 40 335 Z" fill="#000" opacity=".16"/>
  {who==='young'&&<g><Pa d="M -52 44 L 0 135 L 52 44 Z" f="#e6d49a"/><Pa d="M -52 44 L -78 170" /><Pa d="M 52 44 L 78 170"/><Pa d="M 0 135 L 0 335" sw={5}/></g>}
  {who==='old'&&<g><Pa d="M -95 48 Q 0 150 95 48 Q 60 20 0 20 Q -60 20 -95 48Z" f="#14203f" sw={7}/><Pa d="M -28 120 L -30 215"/><Pa d="M 28 120 L 30 215"/><Ci x={-30} y={220} r={9} f={C.yel2} sw={4}/><Ci x={30} y={220} r={9} f={C.yel2} sw={4}/><Pa d="M -95 300 Q 0 268 95 300" sw={5}/></g>}
  {who==='girl'&&<g><Pa d="M -52 44 Q 0 102 52 44" f={sk}/><Pa d="M -150 122 Q -125 62 -60 46 L -20 52 Q 40 200 72 335 L -12 335 Q -80 205 -150 152 Z" f={C.navy2} sw={7}/>{[0,1,2,3,4].map(i=><Ci key={i} x={-40+i*20} y={150} r={5} f={C.yel2} sw={2}/>)}</g>}
  {who==='doc'&&<g><Pa d="M -48 44 L 0 130 L 48 44 Z" f={C.navy2}/><Pa d="M -48 44 L -95 220"/><Pa d="M 48 44 L 95 220"/><Pa d="M -58 46 Q -70 200 0 232 Q 70 200 58 46" s="#222" sw={8}/><Ci x={0} y={238} r={18} f={C.grey2}/></g>}
  {who==='rival'&&<g><Pa d="M -48 44 L 0 130 L 48 44 Z" f={C.navy2}/><Pa d="M -62 44 L -26 124 L -96 150 Z" f="#2a2d36"/><Pa d="M 62 44 L 26 124 L 96 150 Z" f="#2a2d36"/></g>}
 </g>
 <g transform={`translate(0 ${dy+Math.sin((t+off)*1.9)*2.5}) rotate(${tilt+lx*3} 0 40)`}>
  <rect x="-34" y="-22" width="68" height="84" fill={sk} stroke={C.ol} strokeWidth="7"/><rect x="-30" y="-20" width="60" height="30" fill={sh} opacity=".7"/>
  <ellipse cx="-118" cy="-120" rx="20" ry="30" fill={sk} stroke={C.ol} strokeWidth="6"/><ellipse cx="118" cy="-120" rx="20" ry="30" fill={sk} stroke={C.ol} strokeWidth="6"/>
  <clipPath id={`hc${uid}`}><ellipse cx="0" cy="-125" rx="118" ry="132"/></clipPath>
  <ellipse cx="0" cy="-125" rx="118" ry="132" fill={sh}/>
  <g clipPath={`url(#hc${uid})`}><ellipse cx="-16" cy="-132" rx="118" ry="132" fill={sk}/></g>
  <ellipse cx="0" cy="-125" rx="118" ry="132" fill="none" stroke={C.ol} strokeWidth="8"/>
  {who==='old'&&<Pa d="M -112 -110 Q -120 14 0 24 Q 120 14 112 -110 Q 80 -50 0 -48 Q -80 -50 -112 -110Z" f="#3b3d46" sw={6}/>}
  <g transform={`translate(${lx*8} ${ly*4})`}>
   {e.bs>.02&&<g opacity={.6*e.bs} fill="#b5655c"><ellipse cx="-76" cy="-82" rx="24" ry="13"/><ellipse cx="76" cy="-82" rx="24" ry="13"/></g>}
   <Eye cx={-48} ey={ey} ps={e.ps} lx={lx} ly={ly} dz={e.dz} id={`el${uid}`} t={t}/><Eye cx={48} ey={ey} ps={e.ps} lx={lx} ly={ly} dz={e.dz} id={`er${uid}`} t={t}/>
   <Pa d="M -30 0 L 30 0" s={brw} sw={11} transform={`translate(-48 ${-184+e.bl}) rotate(${e.bt})`}/>
   <Pa d="M -30 0 L 30 0" s={brw} sw={11} transform={`translate(48 ${-184+e.br}) rotate(${-e.bt})`}/>
   <Pa d="M -7 -102 Q 0 -86 12 -93" sw={5}/>
   {who==='old'&&<g><Pa d="M -70 -98 Q -48 -88 -26 -98" sw={3} opacity=".6"/><Pa d="M 26 -98 Q 48 -88 70 -98" sw={3} opacity=".6"/><Pa d="M -42 -74 Q -20 -90 0 -78 Q 20 -90 42 -74 Q 20 -68 0 -70 Q -20 -68 -42 -74Z" f="#2f3039" sw={4}/></g>}
   {who==='rival'&&<Pa d="M -44 -72 Q -22 -90 0 -78 Q 22 -90 44 -72 Q 22 -66 0 -69 Q -22 -66 -44 -72Z" f="#101119" sw={4}/>}
   {mo>.06?<g><path d={`M ${-mwid} ${cn} Q 0 ${tc} ${mwid} ${cn} Q 0 ${bc} ${-mwid} ${cn} Z`} fill="#3b1a1c" stroke={C.ol} strokeWidth="5" strokeLinejoin="round"/>
     {mo>.35&&<ellipse cx="0" cy={(tc+bc)/2*.5+cn*.5+7} rx={mwid*.4} ry={6+mo*5} fill={C.red}/>}</g>
    :<Pa d={`M ${-mwid} ${cn} Q 0 ${tc} ${mwid} ${cn}`} sw={6}/>}
   {e.sw>.05&&<Pa d="M 0 0 C 8 14 14 22 0 30 C -14 22 -8 14 0 0Z" f={C.blue} sw={4} transform={`translate(98 ${-200+sw*e.sw*1.3})`} opacity={clamp(1.6-sw/40)*e.sw}/>}
   {e.te>.05&&[-48,48].map(c=><g key={c}>{[0,1,2].map(i=><Pa key={i} d="M 0 0 C 7 12 11 18 0 25 C -11 18 -7 12 0 0Z" f={C.blue} sw={4} transform={`translate(${c+(c<0?-6:6)*i*.5} ${-108+((t*190+i*80)%240)})`} opacity={clamp(1-((t*190+i*80)%240)/240)}/>)}<Pa d={`M ${c} -104 Q ${c+(c<0?-34:34)} -60 ${c+(c<0?-24:24)} -20`} s={C.blue} sw={6} opacity=".6"/></g>)}
  </g>
  {who==='young'&&<Pa d="M -126 -140 C -138 -250 -60 -292 10 -280 C 90 -290 142 -230 126 -140 C 112 -190 92 -215 55 -222 C 30 -200 -10 -205 -40 -218 C -80 -205 -112 -190 -126 -140 Z M -20 -278 Q 10 -318 50 -290 Q 20 -285 -20 -278Z" f={hc} sw={7}/>}
  {who==='old'&&<g><Pa d="M -122 -150 C -135 -215 -100 -245 -70 -250 C -95 -215 -100 -185 -108 -150 Z" f={hc} sw={5}/><Pa d="M 122 -150 C 135 -215 100 -245 70 -250 C 95 -215 100 -185 108 -150 Z" f={hc} sw={5}/><ellipse cx="-40" cy="-228" rx="26" ry="8" fill="#fff" opacity=".12"/>
    <Ci x={-48} y={-130} r={38} f="rgba(255,255,255,.08)" sw={7}/><Ci x={48} y={-130} r={38} f="rgba(255,255,255,.08)" sw={7}/><Pa d="M -10 -134 Q 0 -144 10 -134" sw={6}/></g>}
  {who==='girl'&&<g><Pa d="M -122 -150 C -130 -270 -20 -285 0 -262 C 20 -285 130 -270 122 -150 C 108 -200 80 -228 18 -240 L 0 -250 L -18 -240 C -80 -228 -108 -200 -122 -150Z" f="#161726" sw={7}/><Ci x={-120} y={-84} r={7} f={C.yel} sw={3}/><Ci x={120} y={-84} r={7} f={C.yel} sw={3}/><Ci x={0} y={-168} r={4} f={C.red} sw={0}/></g>}
  {who==='doc'&&<g><Pa d="M -124 -150 C -130 -255 130 -255 124 -150 C 100 -205 -100 -205 -124 -150Z" f={hc} sw={6}/><rect x="-84" y="-152" width="70" height="44" rx="10" fill="rgba(255,255,255,.08)" stroke={C.ol} strokeWidth="6"/><rect x="14" y="-152" width="70" height="44" rx="10" fill="rgba(255,255,255,.08)" stroke={C.ol} strokeWidth="6"/><Pa d="M -14 -134 L 14 -134" sw={5}/></g>}
  {who==='rival'&&<g><Pa d="M -124 -150 C -135 -250 -50 -285 20 -272 C 100 -270 140 -220 124 -150 C 110 -200 60 -230 -10 -225 C -70 -222 -110 -195 -124 -150Z" f="#101119" sw={7}/><rect x="-74" y="-268" width="62" height="30" rx="12" fill="#14141c" stroke={C.ol} strokeWidth="5"/><rect x="12" y="-268" width="62" height="30" rx="12" fill="#14141c" stroke={C.ol} strokeWidth="5"/></g>}
  {band&&<g><Pa d="M -122 -192 Q 0 -222 122 -192 L 122 -150 Q 0 -182 -122 -150 Z" f={C.wh} sw={6}/><g transform="translate(62 -196) rotate(14)"><Rc x={-30} y={-24} w={60} h={46} r={6} f={C.wh} sw={5}/><Pa d="M -18 0 L 18 0 M 0 -14 L 0 12" sw={4}/></g></g>}
 </g>
 <Arm sx={-125} sy={95} el={elL} h={hL} col={cl} sk={sk}/><Arm sx={125} sy={95} el={elR} h={hR} col={cl} sk={sk}/>
 {phone&&<g transform={`translate(${hR[0]} ${hR[1]-34}) rotate(-6)`}><Phone/></g>}
 {children}</g>};

export const Defs=()=><defs>
 <filter id="sil"><feColorMatrix type="matrix" values="0 0 0 0 .03  0 0 0 0 .04  0 0 0 0 .09  0 0 0 1 0"/></filter>
 <filter id="bl"><feGaussianBlur stdDeviation="7"/></filter>
 <linearGradient id="skyW" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stopColor="#222c5a"/><stop offset=".45" stopColor="#7a5a56"/><stop offset=".8" stopColor="#e0b97a"/><stop offset="1" stopColor="#f3e3a3"/></linearGradient>
 <linearGradient id="skyN" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stopColor="#070b1c"/><stop offset="1" stopColor="#1b2a54"/></linearGradient>
 <radialGradient id="glowY"><stop offset="0" stopColor="#f3e3a3" stopOpacity=".9"/><stop offset="1" stopColor="#f3e3a3" stopOpacity="0"/></radialGradient>
 <radialGradient id="glowC"><stop offset="0" stopColor="#cfe6f2" stopOpacity=".9"/><stop offset="1" stopColor="#cfe6f2" stopOpacity="0"/></radialGradient>
 <linearGradient id="cone" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stopColor="#f3e3a3" stopOpacity=".6"/><stop offset="1" stopColor="#f3e3a3" stopOpacity="0"/></linearGradient>
</defs>;

export const Heart=({x,y,s=1,r=0,f=C.pink,o=1})=><path d="M0 -12 C -34 -58 -92 -8 0 58 C 92 -8 34 -58 0 -12Z" transform={`translate(${x} ${y}) rotate(${r}) scale(${s})`} fill={f} stroke={C.ol} strokeWidth={6/Math.max(s,.2)} strokeLinejoin="round" opacity={o}/>;
export const Hearts=({x,y,ts,n=9})=>{if(ts>2.4)return null;return <g>{Array.from({length:n},(_,i)=>{const a=-Math.PI/2+(rnd(i+1)-.5)*1.6,v=260+rnd(i+7)*260;const px=x+Math.cos(a)*v*ts*.8+Math.sin(ts*5+i)*18,py=y+Math.sin(a)*v*ts*.8*(1-ts*.15);return <Heart key={i} x={px} y={py} s={(.45+rnd(i+3)*.5)*eo(ts*4)} r={(rnd(i)-.5)*40} o={clamp(1.8-ts*.75)} f={i%3?C.pink:C.yel}/>})}</g>};
export const Spark=({x,y,s=1,o=1})=><path d="M0 -20 Q 3 -3 20 0 Q 3 3 0 20 Q -3 3 -20 0 Q -3 -3 0 -20Z" transform={`translate(${x} ${y}) scale(${s})`} fill={C.yel} stroke={C.ol} strokeWidth={3/s} opacity={o}/>;
export const Burst=({x,y,ts,txt='BAM!',r=-8,s=1,f=C.yel})=>{if(ts>1.1)return null;const k=ob(ts*5),o=ts>.8?1-(ts-.8)/.3:1;
 const pts=Array.from({length:24},(_,i)=>{const a=i/24*Math.PI*2,rr=i%2?150:260;return `${(Math.cos(a)*rr).toFixed(1)},${(Math.sin(a)*rr*.8).toFixed(1)}`}).join(' ');
 return <g transform={`translate(${x} ${y}) rotate(${r}) scale(${s*k})`} opacity={o}><polygon points={pts} fill={C.red} stroke={C.ol} strokeWidth="10" strokeLinejoin="round" transform="scale(1.08)"/><polygon points={pts} fill={f} stroke={C.ol} strokeWidth="10" strokeLinejoin="round" transform="scale(.92)"/>
 <text x="0" y="36" textAnchor="middle" fontSize="120" fontFamily="Impact,'Arial Black',sans-serif" fill={C.ol}>{txt}</text></g>};
export const Notif=({ts})=>{if(ts>2.2)return null;const y=ts<.3?-260+eo(ts/.3)*350:ts>1.8?90-eo((ts-1.8)/.3)*350:90;
 return <g transform={`translate(70 ${y})`}><rect width="940" height="190" rx="44" fill="#14182a" opacity=".95" stroke={C.ol} strokeWidth="6"/><Ci x={100} y={95} r={52} f={C.navy3} sw={5}/><Heart x={100} y={92} s={.5}/>
 <rect x="190" y="44" width="420" height="30" rx="15" fill={C.grey3}/><rect x="190" y="96" width="640" height="26" rx="13" fill={C.grey2}/><rect x="190" y="140" width="300" height="20" rx="10" fill={C.grey2} opacity=".6"/><circle cx="880" cy="60" r="16" fill={C.pink}/></g>};
export const Stars=({x,y,n=5,rx=150,ry=36})=>{const {t}=useT();return <g>{Array.from({length:n},(_,i)=>{const a=t*4+i/n*Math.PI*2;return <Spark key={i} x={x+Math.cos(a)*rx} y={y+Math.sin(a)*ry} s={1.1+.3*Math.sin(a)}/>})}</g>};
export const Dust=({n=24,col='#f3e3a3',op=.35})=>{const {t}=useT();return <g>{Array.from({length:n},(_,i)=>{const x=rnd(i)*1180+Math.sin(t*.4+i)*30-50,y=(((rnd(i+50)*2100-t*(14+rnd(i+9)*26))%2100)+2100)%2100-90;return <circle key={i} cx={x} cy={y} r={2+rnd(i+3)*4} fill={col} opacity={op*(.4+.6*Math.abs(Math.sin(t*.8+i)))}/>})}</g>};
'''
FILES["src/scenes.jsx"] = r'''import React from 'react';
import {AbsoluteFill} from 'remotion';
import {useT,clamp,lerp,eio,eo,ob,rnd,C,Rc,Ci,Pa,EX,POSE,exAt,poseAt,mixPose,Person,Phone,Heart,Hearts,Spark,Burst,Notif,Dust,Stars,Defs} from './kit';
const HB=%HB%,ECGP=%ECGP%,RPK=%RPK%;
const LIGHT={
 warm:'radial-gradient(ellipse at 50% 38%,rgba(255,214,140,.26) 0%,rgba(255,170,90,.07) 52%,rgba(45,24,12,.42) 100%)',
 dark:'radial-gradient(ellipse at 50% 46%,rgba(60,80,140,0) 0%,rgba(6,10,28,.55) 70%,rgba(3,5,16,.85) 100%),rgba(8,14,44,.30)',
 drama:'radial-gradient(ellipse at 42% 28%,rgba(255,205,130,.20) 0%,rgba(0,0,0,0) 38%,rgba(0,0,0,.82) 100%)',
 cold:'radial-gradient(ellipse at 50% 40%,rgba(120,150,210,.10) 0%,rgba(5,8,22,.62) 100%)',
 hosp:'linear-gradient(rgba(220,235,225,.10),rgba(20,30,34,.30))',
 dawn:'radial-gradient(ellipse at 22% 30%,rgba(255,225,160,.30) 0%,rgba(10,14,34,.50) 85%)',
};
const Frame=({light,children})=><AbsoluteFill style={{background:'#05070f'}}>
 <svg width={1080} height={1920} viewBox="0 0 1080 1920" style={{position:'absolute',left:0,top:0}}><Defs/>{children}</svg>
 <div style={{position:'absolute',inset:0,background:LIGHT[light],pointerEvents:'none'}}/></AbsoluteFill>;
const Cam=({z=1.1,cx=540,cy=960,sh=0,rot=0,children})=>{const {f}=useT();const sx=(rnd(f*1.7)-.5)*sh,sy=(rnd(f*2.3+5)-.5)*sh;
 return <g transform={`translate(${540+sx} ${960+sy}) rotate(${rot}) scale(${z}) translate(${-cx} ${-cy})`}>{children}</g>};
const cam=(lp,a,b)=>{const k=eio(lp);return {z:lerp(a[0],b[0],k),cx:lerp(a[1],b[1],k),cy:lerp(a[2],b[2],k)}};
const qp=(a,b,c,u)=>[(1-u)*(1-u)*a[0]+2*(1-u)*u*b[0]+u*u*c[0],(1-u)*(1-u)*a[1]+2*(1-u)*u*b[1]+u*u*c[1]];
const BG=({f})=><Rc x={-100} y={-100} w={1280} h={2120} f={f} sw={0}/>;
const Rain=({id,w,h,op=1})=>{const {t}=useT();return <g><clipPath id={id}><rect width={w} height={h}/></clipPath><g clipPath={`url(#${id})`} opacity={op}>
 {Array.from({length:46},(_,i)=>{const x=rnd(i)*w*1.2,sp=900+rnd(i+9)*700,y=((t*sp+rnd(i+3)*h*2)%(h+120))-60;return <line key={i} x1={x} y1={y} x2={x-14} y2={y+46} stroke="#9fb4d8" strokeWidth="2.5" opacity={.35+rnd(i+5)*.4}/>})}
 {Array.from({length:12},(_,i)=><circle key={'d'+i} cx={rnd(i+20)*w} cy={(t*(20+rnd(i+30)*30)+rnd(i+40)*h)%h} r={3+rnd(i)*3} fill="#b9c8e6" opacity=".5"/>)}</g></g>};
const Fan=({x,y,sp=1.2})=>{const {t}=useT();return <g transform={`translate(${x} ${y})`}><Rc x={-6} y={-220} w={12} h={190} f={C.grey} sw={4}/>
 <g transform="scale(1 .32)"><g transform={`rotate(${t*360*sp})`}>{[0,120,240].map(a=><ellipse key={a} cx="150" cy="0" rx="130" ry="20" fill={C.grey2} stroke={C.ol} strokeWidth="7" transform={`rotate(${a})`}/>)}</g></g><Ci x={0} y={0} r={24} f={C.grey} sw={6}/></g>};
const Win=({x,y,w,h,sky,children})=>{const {t}=useT();const s=Math.sin(t*1.1)*10;return <g transform={`translate(${x} ${y})`}><Rc x={0} y={0} w={w} h={h} f={sky} sw={10}/>{children}
 {[1,2].map(i=><line key={i} x1={w*i/3} y1="0" x2={w*i/3} y2={h} stroke={C.ol} strokeWidth="7"/>)}{[1,2,3].map(i=><line key={'h'+i} x1="0" y1={h*i/4} x2={w} y2={h*i/4} stroke={C.ol} strokeWidth="7"/>)}
 <Pa d={`M -30 -20 Q ${40+s} ${h*.5} -10 ${h+20} L -50 ${h+20} L -50 -20Z`} f="#7a5a4a"/><Pa d={`M ${w+30} -20 Q ${w-40-s} ${h*.5} ${w+10} ${h+20} L ${w+50} ${h+20} L ${w+50} -20Z`} f="#7a5a4a"/></g>};
const Skyline=({speed,seed,base,hmin,hmax,cols,win=true,period=1500})=>{const {t}=useT();const off=-((t*speed)%period);const w=period/10;
 return <g transform={`translate(${off} 0)`}>{[0,1].map(c=><g key={c} transform={`translate(${c*period} 0)`}>{Array.from({length:10},(_,i)=>{const h=hmin+rnd(seed+i)*(hmax-hmin),x=i*w;
  return <g key={i}><rect x={x} y={base-h} width={w-6} height={h+500} fill={cols[i%cols.length]} stroke={C.ol} strokeWidth="5"/>
  {win&&Array.from({length:Math.floor(h/70)},(_,r)=>[0,1].map(q=>{const lit=rnd(seed+i*13+r*3+q)>.45;return <rect key={r+'_'+q} x={x+16+q*(w/2-6)} y={base-h+24+r*70} width={w/2-34} height={40} fill={lit?C.yel:'#1b2238'} opacity={lit?.9:.8}/>}))}</g>})}</g>)}</g>};
const Back=({x,y,s=1,hair='#0b0e1a',long=false,bp=0})=><g transform={`translate(${x} ${y-bp*6}) scale(${s})`} filter="url(#bl)">
 <Pa d="M -330 700 L -300 330 Q -280 190 -120 160 L 120 160 Q 280 190 300 330 L 330 700 Z" f="#0a0d1c" sw={0}/>
 {long&&<Pa d="M -250 -120 C -330 100 -300 480 -250 700 L 250 700 C 300 480 330 100 250 -120 Z" f={hair} sw={0}/>}
 <ellipse cx="0" cy="0" rx="230" ry="270" fill={hair}/><path d="M -230 0 C -230 -190 -60 -290 40 -266" fill="none" stroke="#e0b97a" strokeWidth="7" opacity=".5" strokeLinecap="round"/></g>;

/* ---------- 0 & 9 : present-day narrator ---------- */
const Narr=({final})=>{const T=useT();const {t,lt,lp,env,bp,since}=T;
 const ex=final?exAt([[0,'neutral'],[3.2,'regret'],[7,'neutral']],lt):exAt([[0,'neutral'],[2.6,'nervous'],[5.2,'regret']],lt);
 const th=since('thunder'),fl=th<1.2?Math.exp(-th*6)*(.6+.4*Math.sin(th*40)):0,dawn=final?eio((lp-.3)/.5):0;
 const c=final?cam(lp,[1.35,540,1010],[1.04,540,960]):cam(lp,[1.02,540,960],[1.38,540,1030]);
 return <Frame light={final?'dawn':'cold'}><Cam {...c}>
  <BG f="#14213f"/>{Array.from({length:12},(_,i)=><rect key={i} x={i*100-60} y={-100} width={44} height={2120} fill="#fff" opacity=".022"/>)}
  <g transform="translate(110 250)"><Rc x={0} y={0} w={380} h={640} f="#0a1128" sw={10}/><Rc x={0} y={0} w={380} h={640} f="#e9d9a0" sw={0} o={dawn}/><Rain id={final?'rn2':'rn1'} w={380} h={640} op={1-dawn*.9}/>
   <Pa d="M 190 0 L 190 640 M 0 320 L 380 320" sw={10}/><Rc x={-14} y={-14} w={408} h={668} f="none" sw={14}/></g>
  <g transform="translate(650 300) rotate(-2)"><Rc x={0} y={0} w={270} h={320} f={C.brown3} sw={9}/><Rc x={22} y={22} w={226} h={276} f="#d9c9a0" sw={5}/>
   <clipPath id="pf"><rect x="22" y="22" width="226" height="276"/></clipPath><g clipPath="url(#pf)"><Rc x={22} y={22} w={226} h={276} f="#e0b97a" sw={0}/>
   <Person who="young" x={95} y={235} s={.27} ex={EX.excited} off={1}/><Person who="girl" x={175} y={240} s={.27} flip={-1} ex={EX.affection} off={2}/></g><polygon points="22,22 120,22 22,150" fill="#fff" opacity=".10"/></g>
  <Rc x={600} y={760} w={420} h={18} f={C.brown} sw={6}/>{[0,1,2,3,4].map(i=><Rc key={i} x={620+i*46} y={690-(i%2)*12} w={36} h={70+(i%2)*12} f={[C.navy3,C.brown2,C.grey2,C.yel2,C.navy2][i]} sw={5}/>)}
  <Person who="old" x={540} y={1250} s={1.9} ex={ex} mouth={clamp(env*1.3)} look={[Math.sin(t*.6)*.3,.1]} dy={-bp*8} tilt={Math.sin(t*.8)*1.5+bp*2}/>
  <Rc x={-100} y={1500} w={1280} h={520} f={C.brown3} sw={0}/><Rc x={-100} y={1488} w={1280} h={40} f={C.brown} sw={8}/>
  <g transform="translate(170 1480)"><Rc x={-45} y={-100} w={90} h={100} r={10} f={C.yel} sw={7}/><Pa d="M 45 -80 Q 85 -80 85 -50 Q 85 -20 45 -25" sw={8}/>
   {[0,1,2].map(i=><Pa key={i} d={`M ${-20+i*20} -110 q 12 -30 0 -55 q -12 -25 0 -50`} s="#cfd3dc" sw={6} opacity={.45*(.5+.5*Math.sin(t*2+i*2))} transform={`translate(0 ${-((t*30+i*20)%40)})`}/>)}</g>
  <g transform="translate(900 1490)"><polygon points="30,-345 -420,20 140,20" fill="url(#cone)" opacity=".45"/><circle cx="30" cy="-350" r="140" fill="url(#glowY)" opacity=".7"/>
   <Rc x={-60} y={-14} w={120} h={20} r={8} f={C.grey} sw={6}/><Pa d="M 0 -10 L -40 -230 L 40 -400" sw={16}/><Pa d="M 0 -10 L -40 -230 L 40 -400" s={C.grey2} sw={8}/><Pa d="M -20 -400 L 100 -420 L 70 -340 L -40 -330 Z" f={C.grey} sw={7}/></g>
 </Cam><rect width="1080" height="1920" fill="#dfe8ff" opacity={fl*.5}/><Dust n={18} col="#cfd8ff" op={.18}/></Frame>};

/* ---------- 1 : rickshaw ride, golden hour ---------- */
const Rick=()=>{const T=useT();const {t,lt,lp,since}=T;const hs=since('heart'),bl=since('bell');
 const c=cam(lp,[1.0,540,1010],[1.5,540,1190]),bob=Math.sin(t*8.5)*3+Math.sin(t*13)*1.5;
 const yE=exAt([[0,'excited'],[4,'laugh'],[7.5,'affection']],lt),gE=exAt([[0,'laugh'],[3.5,'excited'],[7,'affection']],lt);
 const lights=[0,1].flatMap(sg=>Array.from({length:8},(_,i)=>qp(sg?[540,420]:[-40,380],sg?[810,540]:[270,540],sg?[1120,380]:[540,420],i/7)));
 return <Frame light="warm"><Cam {...c}>
  <Rc x={-100} y={-100} w={1280} h={1500} f="url(#skyW)" sw={0}/><circle cx="720" cy="1030" r="480" fill="url(#glowY)" opacity=".8"/><circle cx="720" cy="1050" r="170" fill={C.yel}/>
  <Skyline speed={26} seed={3} base={1180} hmin={200} hmax={520} cols={['#4a3a58','#3b3358','#54405a']} win={false}/>
  <Skyline speed={80} seed={11} base={1380} hmin={260} hmax={640} cols={[C.brown,C.grey,'#4b3a35',C.navy2]}/>
  <Pa d="M -50 560 Q 300 650 700 540 T 1150 600" s={C.grey} sw={4}/><Pa d="M -50 600 Q 400 690 800 590 T 1150 640" s={C.grey} sw={4}/>
  {[0,1,2].map(i=><path key={i} d="M -18 0 Q -9 -10 0 0 Q 9 -10 18 0" fill="none" stroke={C.ol} strokeWidth="5" transform={`translate(${((t*60+i*330)%1300)-100} ${430+i*70+Math.sin(t*2+i)*14}) scale(1 ${.5+.6*Math.abs(Math.sin(t*9+i))})`}/>)}
  <Rc x={-100} y={1380} w={1280} h={700} f="#2e3038" sw={0}/><Rc x={-100} y={1380} w={1280} h={56} f="#575a64" sw={6}/>
  {Array.from({length:7},(_,i)=><rect key={i} x={((i*280-t*620)%1960+1960)%1960-300} y={1640} width={170} height={16} rx={8} fill={C.yel} opacity=".55"/>)}
  <Pa d="M -40 380 Q 270 540 540 420 T 1120 380" s={C.grey} sw={4}/>{lights.map((p,i)=><g key={i}><circle cx={p[0]} cy={p[1]+14} r={46} fill="url(#glowY)" opacity={.5+.4*Math.sin(t*3+i)}/><Ci x={p[0]} y={p[1]+14} r={10} f={C.yel} sw={3}/></g>)}
  <g transform={`translate(0 ${bob})`}>
   <Pa d="M 60 1110 Q 540 560 1020 1110" sw={78}/><Pa d="M 60 1110 Q 540 560 1020 1110" s={C.brown2} sw={60}/><Pa d="M 60 1110 Q 540 560 1020 1110" s={C.yel} sw={60} strokeDasharray="16 30" opacity=".55"/>
   {Array.from({length:15},(_,i)=>{const p=qp([60,1110],[540,560],[1020,1110],i/14),sw=Math.sin(t*3+i)*6;return <g key={i} transform={`translate(${p[0]} ${p[1]+30})`}><Pa d={`M 0 0 L ${sw} 46`} sw={4}/><Ci x={sw} y={52} r={9} f={C.yel2} sw={3}/></g>})}
   <Rc x={50} y={1090} w={26} h={400} f={C.brown3} sw={6}/><Rc x={1004} y={1090} w={26} h={400} f={C.brown3} sw={6}/>
   <Person who="young" x={350} y={1330} s={1.12} ex={yE} look={[.8,.1]} tilt={6+bp(T)*3} dy={-bp(T)*8} pose={POSE.sofa}/>
   <Person who="girl" x={730} y={1330} s={1.12} flip={-1} ex={gE} look={[.8,.1]} tilt={9} dy={-bp(T)*8} off={1.3} pose={POSE.hold}/>
   <Rc x={40} y={1440} w={1000} h={330} r={26} f={C.navy3} sw={8}/>
   {[0,1,2,3,4].map(i=><g key={i} transform={`translate(${140+i*200} 1605)`}>{[0,1,2,3,4,5].map(a=><Ci key={a} x={Math.cos(a*1.047)*30} y={Math.sin(a*1.047)*30} r={20} f={i%2?C.yel:C.brown2} sw={4}/>)}<Ci x={0} y={0} r={20} f={C.brown3} sw={4}/></g>)}
   <Rc x={40} y={1425} w={1000} h={34} r={16} f={C.brown2} sw={7}/></g>
  <Hearts x={540} y={1070} ts={hs}/>{bl<1&&[0,1,2].map(i=><circle key={i} cx={840} cy={1250} r={30+bl*300+i*60} fill="none" stroke={C.yel} strokeWidth="6" opacity={clamp(1-bl*1.1-i*.2)}/>)}
 </Cam><Dust n={26} op={.4}/></Frame>};
const bp=T=>T.bp;

/* ---------- 2 : living room ---------- */
const Living=()=>{const T=useT();const {t,lt,lp,since}=T;const hs=since('heart');
 const c=cam(lp,[1.0,540,1000],[1.5,540,1130]);
 const yE=exAt([[0,'excited'],[3.5,'laugh'],[7,'affection']],lt),gE=exAt([[0,'laugh'],[3,'affection'],[7,'laugh']],lt);
 return <Frame light="warm"><Cam {...c}>
  <BG f="#6b4a36"/><Rc x={-100} y={1080} w={1280} h={1000} f={C.navy2} sw={0}/><Rc x={-100} y={1074} w={1280} h={16} f={C.brown3} sw={4}/>
  <Win x={380} y={260} w={340} h={540} sky="#e0b97a"><circle cx="230" cy="380" r="90" fill={C.yel}/><Rc x={0} y={400} w={340} h={140} f="#4a3a58" sw={0}/></Win>
  <Fan x={540} y={120}/>
  <g transform="translate(170 360)"><Ci x={0} y={0} r={84} f={C.wh} sw={9}/>{[0,1,2,3].map(i=><line key={i} x1="0" y1="-68" x2="0" y2="-56" stroke={C.ol} strokeWidth="5" transform={`rotate(${i*90})`}/>)}<Pa d="M 0 0 L 0 -50" transform={`rotate(${t*6})`} sw={5}/><Pa d="M 0 0 L 34 0" transform={`rotate(${t*.5})`} sw={7}/></g>
  <g transform="translate(790 330) rotate(2)"><Rc x={0} y={0} w={190} h={240} f={C.brown3} sw={8}/><Rc x={18} y={18} w={154} h={204} f={C.yel2} sw={4}/><circle cx="95" cy="90" r="34" fill={C.pink}/><Rc x={18} y={150} w={154} h={72} f={C.navy3} sw={0}/></g>
  <g transform="translate(120 1480)"><Rc x={-70} y={0} w={140} h={300} f={C.brown3} sw={7}/><Pa d="M -50 -10 L -80 -150 L 80 -150 L 50 -10 Z" f={C.yel} sw={7}/><circle cx="0" cy="-90" r={260} fill="url(#glowY)" opacity={.55+.1*Math.sin(t*2.4)}/></g>
  <g transform="translate(960 1560)"><Pa d="M -40 0 L -50 120 L 50 120 L 40 0Z" f={C.brown3} sw={7}/>{[-60,-25,0,28,60].map((a,i)=><Pa key={i} d={`M 0 0 Q ${a*2} -120 ${a*1.5} -${200+i*14} Q ${a*.3} -110 0 0Z`} f={i%2?'#3f5a4a':'#4d6b56'} sw={6} transform={`rotate(${Math.sin(t*1.2+i)*2})`}/>)}</g>
  <Rc x={60} y={1330} w={960} h={300} r={60} f={C.brown2} sw={8}/>
  <Person who="young" x={420} y={1250} s={1.3} ex={yE} look={[.8,.1]} tilt={5} dy={-T.bp*8} pose={POSE.sofa}/>
  <Person who="girl" x={690} y={1285} s={1.3} flip={-1} ex={gE} look={[.8,.1]} tilt={9} dy={-T.bp*8} off={1.1} pose={POSE.hold}/>
  <Rc x={60} y={1560} w={960} h={240} r={40} f={C.brown} sw={8}/><Rc x={30} y={1380} w={110} h={400} r={50} f={C.brown2} sw={8}/><Rc x={940} y={1380} w={110} h={400} r={50} f={C.brown2} sw={8}/>
  <g transform="translate(250 1590) rotate(-12)"><Rc x={-60} y={-60} w={120} h={120} r={22} f={C.yel} sw={7}/><Heart x={0} y={0} s={.4}/></g>
  <Rc x={-100} y={1790} w={1280} h={300} f={C.brown3} sw={0}/>
  <Hearts x={555} y={1000} ts={hs}/>{hs<1.6&&[0,1,2,3].map(i=><Spark key={i} x={555+Math.cos(i*1.6+hs*3)*(120+hs*160)} y={1000+Math.sin(i*1.6+hs*3)*(100+hs*120)} s={1.2-hs*.5} o={1-hs/1.6}/>)}
 </Cam><Dust n={24} op={.35}/></Frame>};

/* ---------- 3 : bedroom, suspicion ---------- */
const Bed=()=>{const T=useT();const {t,lt,lp,since,times,rel,s0}=T;const ns=times('notif').map(rel),sn=since('notif');
 const hb=(()=>{const p=((t-s0)%HB)/HB;return Math.exp(-p*9)+(p>.26?.6*Math.exp(-(p-.26)*12):0)})();
 const c=cam(lp,[1.0,540,1000],[2.0,350,1090]);c.z+=.05*Math.exp(-sn*7);
 const yE=exAt([[0,'affection'],[Math.max(.5,(ns[0]||2)-.2),'suspicion'],[Math.max(1,(ns[2]||6)-.2),'frustration']],lt);
 const gE=exAt([[0,'affection'],[Math.max(.5,(ns[0]||2)-.1),'nervous']],lt);
 const hid=eio(sn<.15?sn/.15:sn<1.2?1:1-(sn-1.2)/.4);const gp=mixPose(POSE.phone,POSE.hide,sn<1.6?hid:0);
 const look=[.9,sn<.6?-.25:.3+Math.sin(t*1.3)*.1];
 return <Frame light="dark"><Cam {...c}>
  <BG f="#0e1630"/><Win x={150} y={240} w={300} h={540} sky="#0a1230"><circle cx="210" cy="150" r="60" fill={C.yel}/><circle cx="210" cy="150" r="200" fill="url(#glowY)" opacity=".35"/></Win><Fan x={650} y={110} sp={.3}/>
  <Rc x={760} y={300} w={260} h={720} f={C.brown3} sw={8}/><Pa d="M 890 300 L 890 1020" sw={6}/><Ci x={870} y={680} r={9} f={C.yel2} sw={3}/><Ci x={910} y={680} r={9} f={C.yel2} sw={3}/>
  <Rc x={40} y={900} w={1000} h={500} r={30} f={C.brown} sw={8}/>
  <ellipse cx="300" cy="1180" rx="190" ry="70" fill={C.wh} stroke={C.ol} strokeWidth="7"/><ellipse cx="780" cy="1200" rx="190" ry="70" fill={C.wh} stroke={C.ol} strokeWidth="7"/>
  <Person who="young" x={340} y={1260} s={1.3} ex={yE} look={look} tilt={4} dy={-T.bp*4} pose={POSE.sofa}/>
  <Person who="girl" x={760} y={1290} s={1.3} flip={-1} ex={gE} look={[.5,.9]} pose={gp} phone tilt={-3}/>
  <Rc x={-60} y={1460} w={1200} h={600} r={50} f={C.navy3} sw={9}/>{[0,1,2,3].map(i=><Pa key={i} d={`M ${60+i*280} 1480 Q ${100+i*280} 1620 ${40+i*280} 1780`} sw={5} opacity=".5"/>)}
  <g opacity=".12"><Rc x={-30} y={-100} w={1140} h={1500} f="#cfe6f2" sw={0}/>{[0,1,2,3,4,5,6].map(i=><line key={i} x1={i*180-30} y1="-100" x2={i*180-30} y2="1400" stroke="#cfe6f2" strokeWidth="4"/>)}</g>
  {sn<1.2&&[0,1,2].map(i=><circle key={i} cx={690} cy={1330} r={40+sn*300+i*55} fill="none" stroke={C.blue} strokeWidth="6" opacity={clamp(1-sn*.9-i*.2)}/>)}
 </Cam><rect width="1080" height="1920" fill="#7a1f2a" opacity={.10*hb+.14*hb*lp}/><Notif ts={sn}/><Dust n={14} col="#cfe6f2" op={.2}/></Frame>};

/* ---------- 4 : night street, the discovery ---------- */
const Stalk=()=>{const T=useT();const {t,lt,lp,since,times,rel}=T;const st=since('sting'),hn=since('horn'),ts0=times('sting')[0];
 let c=cam(lp,[1.0,540,960],[1.25,600,1050]);
 if(st<Infinity){const k=eo(st/.14);const base=cam(lp,[1.0,540,960],[1.25,600,1050]);c={z:lerp(base.z,2.0+.12*clamp(st/3),k),cx:lerp(base.cx,430,k),cy:lerp(base.cy,1400,k)}}
 const yE=exAt([[0,'suspicion'],[2,'nervous'],[Math.max(2.5,rel(ts0||5)),'shock'],[Math.max(3,rel(ts0||5)+2.2),'frustration']],lt);
 const sh=(34*Math.exp(-st*7)+8*Math.exp(-hn*8));
 return <Frame light="dark"><Cam {...c} sh={sh}>
  <Rc x={-100} y={-100} w={1280} h={1400} f="url(#skyN)" sw={0}/><Skyline speed={0} seed={21} base={1280} hmin={300} hmax={760} cols={[C.navy2,'#232a4a',C.grey]}/>
  <Rc x={-100} y={1280} w={1280} h={800} f="#1c1e27" sw={0}/><Rc x={-100} y={1280} w={1280} h={50} f="#3a3d46" sw={6}/>
  <polygon points="790,560 520,1330 1060,1330" fill="url(#cone)" opacity=".55"/><Rc x={824} y={560} w={14} h={760} f={C.grey} sw={5}/><Rc x={770} y={540} w={110} h={30} r={10} f={C.grey2} sw={5}/><circle cx="825" cy="580" r="120" fill="url(#glowY)" opacity=".8"/>
  <Pa d="M 560 800 L 1100 760 L 1100 1000 L 590 1000Z" f={C.grey} sw={7}/><Rc x={590} y={1000} w={500} h={20} f={C.brown3} sw={5}/>
  {[0,1,2].map(i=><Rc key={i} x={640+i*90} y={1010} w={60} h={90} r={10} f={[C.yel2,C.brown2,C.navy3][i]} sw={4}/>)}
  <ellipse cx="830" cy="1500" rx="360" ry="60" fill={C.yel} opacity=".12"/>
  <Person who="girl" x={745} y={1270} s={.62} ex={EX.laugh} pose={POSE.mouth} look={[.4,0]} tilt={4} off={.4}/><Person who="rival" x={915} y={1275} s={.66} flip={-1} ex={EX.laugh} look={[.6,0]} tilt={-5} off={1.2}/>
  <Rc x={560} y={1330} w={540} h={600} f={C.brown3} sw={7}/><Rc x={550} y={1316} w={560} h={30} f={C.brown2} sw={6}/>
  <Person who="young" x={430} y={1560} s={1.25} ex={yE} look={[.9,-.4]} tilt={st<Infinity?-4:3} dy={-T.bp*6}/>
  <Rc x={-120} y={-100} w={460} h={2200} f={C.grey} sw={8}/><Rc x={300} y={-100} w={40} h={2200} f="#232630" sw={0}/>
  <Rc x={-40} y={600} w={150} h={210} f={C.yel2} sw={4} o={.7}/><Rc x={90} y={1000} w={140} h={180} f={C.pink} sw={4} o={.55}/>
 </Cam><rect width="1080" height="1920" fill="#a8453f" opacity={.30*Math.exp(-st*6)}/><Burst x={760} y={560} ts={st} txt="!!" s={.9} r={6}/></Frame>};

/* ---------- 5 : confrontation ---------- */
const Confront=()=>{const T=useT();const {t,lt,lp,since,times,rel}=T;const imp=times('impact'),n=imp.filter(x=>x<=t).length,ts=since('impact'),st=n?ts:lt;
 let c;if(n===0)c={...cam(clamp(lt/3),[1.0,540,1080],[1.18,540,1090]),rot:0};else if((n-1)%2===0)c={z:1.5+.1*clamp(st/3),cx:790,cy:1130,rot:-2};else c={z:1.5+.1*clamp(st/3),cx:300,cy:1130,rot:2};
 const sh=26*Math.exp(-ts*8),th=Math.sin(t*2.1)*.12,bx=540+Math.sin(th)*520,by=-50+Math.cos(th)*520,sx=(540-bx)*1.0;
 const r0=rel(imp[0]||2.5),r2=rel(imp[2]||7);
 const yE=exAt([[0,'nervous'],[r0,'frustration'],[r2,'shock']],lt),gE=exAt([[0,'nervous'],[r0+.4,'frustration'],[r2,'shock']],lt);
 const yP=poseAt([[0,'hips'],[r0,'point'],[rel(imp[1]||4.5),'up'],[r2,'hips']],lt,.25);
 const mo=T.bp;
 return <Frame light="drama"><Cam {...c} sh={sh}>
  <BG f="#2e2a38"/><Rc x={-100} y={1500} w={1280} h={600} f={C.brown3} sw={0}/>{Array.from({length:8},(_,i)=><line key={i} x1={i*180-100} y1="1500" x2={i*260-400} y2="2020" stroke="#000" strokeWidth="4" opacity=".4"/>)}
  <Rc x={60} y={500} w={240} h={900} f={C.brown3} sw={8}/><g transform="translate(560 380) rotate(-4)"><Rc x={0} y={0} w={200} h={260} f={C.navy2} sw={8}/><Rc x={20} y={20} w={160} h={220} f={C.yel2} sw={4}/></g>
  <g opacity=".55"><Person sil who="young" x={300+sx} y={1180} s={2.4} ex={yE} pose={yP} off={.5}/><Person sil who="girl" x={800+sx} y={1180} s={2.4} flip={-1} ex={gE} off={1}/></g>
  <Rc x={-100} y={1380} w={1280} h={30} f="#000" sw={0} o={.25}/>
  <Pa d={`M 540 -100 L ${bx} ${by}`} sw={5}/><polygon points={`${bx-24},${by} ${bx-440},1760 ${bx+440},1760 ${bx+24},${by}`} fill="url(#cone)" opacity=".5"/><circle cx={bx} cy={by+10} r="190" fill="url(#glowY)" opacity=".8"/><Ci x={bx} y={by+10} r={26} f={C.yel} sw={6}/>
  <Person who="young" x={330} y={1250} s={1.3} ex={yE} pose={yP} look={[.9,0]} mouth={mo} dy={-mo*10} tilt={3+mo*3}/>
  <Person who="girl" x={750} y={1250} s={1.3} flip={-1} ex={gE} pose={POSE.chest} look={[.9,0]} mouth={mo} off={.8} dy={-mo*8} tilt={-3}/>
  <Rc x={80} y={1560} w={920} h={140} r={30} f={C.brown} sw={8}/>
 </Cam>
 {n>=1&&((n-1)%2===0?<Back x={90} y={1560} s={1.25} bp={T.bp}/>:<Back x={1000} y={1560} s={1.25} long hair="#0d0f1c" bp={T.bp}/>)}
 <rect width="1080" height="1920" fill="#fff" opacity={.35*Math.exp(-ts*18)}/>
 {n>=1&&<Burst x={540} y={620} ts={ts} txt={['BAM!','POW!','WHAM!','CRACK!'][(n-1)%4]} s={1.05} r={n%2?-8:8}/>}
 </Frame>};

/* ---------- 6 : danger ---------- */
const quad=(side,u0,u1,v0,v1)=>{const top=u=>[-60+500*u,60+500*u],bot=u=>[-60+500*u,1240-360*u];const P=(u,v)=>{const a=top(u),b=bot(u);return [a[0]+(b[0]-a[0])*v,a[1]+(b[1]-a[1])*v]};
 return [P(u0,v0),P(u1,v0),P(u1,v1),P(u0,v1)].map(p=>`${side?1080-p[0]:p[0]},${p[1]}`).join(' ')};
const Danger=()=>{const T=useT();const {t,lt,lp,since,times,rel,s0}=T;const tc=times('crash')[0]||(T.e0-3),ta=Math.max(s0+.8,tc-3.6);
 const a=clamp((t-ta)/(tc-ta)),vs=.04+Math.pow(a,2.4)*2.2,post=t>=tc,ts=t-tc,hn=since('horn');
 const fl=post?Math.exp(-ts*3.5):Math.pow(clamp((a-.8)/.2),2);const sh=post?40*Math.exp(-ts*5):8*Math.exp(-hn*8)+a*a*10;
 const kz=a>.55?eo((a-.55)/.12):0;const c={z:post?1.5:lerp(1.0,1.7,kz),cx:540,cy:lerp(1000,1330,post?1:kz)};
 const yE=exAt([[0,'frustration'],[Math.max(1,rel(tc)-2),'nervous'],[Math.max(1.5,rel(tc)-1.2),'shock'],[rel(tc)+.3,'dizzy']],lt);
 return <Frame light="dark"><Cam {...c} sh={sh}>
  <Rc x={-100} y={-100} w={1280} h={1000} f="url(#skyN)" sw={0}/><Rc x={-100} y={880} w={1280} h={1200} f="#12141c" sw={0}/>
  {[0,1].map(sd=><g key={sd}><polygon points={[[-60,60],[440,560],[440,880],[-60,1240]].map(p=>`${sd?1080-p[0]:p[0]},${p[1]}`).join(' ')} fill={sd?C.navy2:'#232a4a'} stroke={C.ol} strokeWidth="6"/>
   {[0,1,2].flatMap(cx=>[0,1,2,3,4].map(r=><polygon key={cx+'_'+r} points={quad(sd,.1+cx*.28,.28+cx*.28,.1+r*.17,.2+r*.17)} fill={rnd(cx*7+r+sd*3)>.4?C.yel:'#1b2238'} opacity=".85"/>))}</g>)}
  <polygon points="440,880 640,880 1500,1960 -420,1960" fill="#262831" stroke={C.ol} strokeWidth="6"/>
  {Array.from({length:10},(_,i)=>{const u=((i/10)+t*.5)%1,y=880+Math.pow(u,2.2)*1050;return <rect key={i} x={540-(3+u*28)} y={y} width={6+u*56} height={10+u*120} fill={C.yel} opacity=".7"/>})}
  {!post&&<g transform={`translate(540 ${900+a*60}) scale(${vs})`}><circle cx="0" cy="40" r="420" fill="url(#glowY)" opacity={.5+.5*a}/><Rc x={-260} y={-170} w={520} h={330} r={60} f={C.grey} sw={10}/><Rc x={-210} y={-140} w={420} h={150} r={30} f={C.navy2} sw={8}/><Pa d="M -120 -130 L -60 -20 M -40 -130 L 20 -20" s="#fff" sw={10} opacity=".2"/>
   <Ci x={-170} y={90} r={46} f="#fffbe0" sw={8}/><Ci x={170} y={90} r={46} f="#fffbe0" sw={8}/><Rc x={-90} y={60} w={180} h={70} r={10} f={C.grey2} sw={7}/></g>}
  {post&&<g><Rc x={-100} y={-100} w={1280} h={2120} f={C.navy} sw={0} o={.8}/>{Array.from({length:14},(_,i)=><Spark key={i} x={rnd(i)*1080} y={400+rnd(i+5)*1100} s={1+rnd(i+9)*1.6} o={clamp(1-ts*.4)}/>)}</g>}
  <Person who="young" x={540} y={1560} s={1.15} ex={yE} look={[post?0:-.9,post?0:-.3]} band={post} sq={post?1+.12*Math.exp(-ts*5)*Math.sin(ts*25):1} dy={-T.bp*6} pose={post?POSE.head:POSE.hips}/>
  {post&&<Stars x={540} y={1180} rx={170} ry={40}/>}
 </Cam><rect width="1080" height="1920" fill="#fffbe6" opacity={clamp(fl)}/><Burst x={540} y={700} ts={ts} txt="CRASH!" s={1.2} r={-6}/></Frame>};

/* ---------- 7 : hospital ---------- */
const Ecg=({x,y,w,h})=>{const {t,s0}=useT();const wv=p=>{const g=(m,s)=>Math.exp(-Math.pow((p-m)/s,2));return .15*g(.1,.03)-.18*g(RPK-.03,.012)+g(RPK,.011)-.3*g(RPK+.03,.012)+.3*g(.48,.05)};
 const pts=Array.from({length:110},(_,i)=>{const tt=t-(109-i)*.014,ph=(((tt-s0)%ECGP)+ECGP)%ECGP/ECGP;return `${x+i*w/109},${y+h/2-wv(ph)*h*.45}`}).join(' ');
 return <g><polyline points={pts} fill="none" stroke={C.yel} strokeWidth="5" strokeLinejoin="round"/><circle cx={x+w} cy={y+h/2} r="9" fill={C.yel}/></g>};
const Hosp=()=>{const T=useT();const {t,lt,lp,s0}=T;const c=cam(lp,[1.0,540,1000],[1.5,540,1140]);const fl=.85+.15*(rnd(Math.floor(t*14))>.1?1:.4);
 const yE=exAt([[0,'shock'],[3,'regret'],[7,'nervous']],lt),gE=exAt([[0,'nervous'],[4,'regret']],lt),dE=exAt([[0,'neutral'],[4,'suspicion']],lt);
 const beat=Math.exp(-((((t-s0)%ECGP)/ECGP-RPK+.0)*ECGP)*8);
 return <Frame light="hosp"><Cam {...c}>
  <BG f="#58645f"/><Rc x={-100} y={1000} w={1280} h={1100} f="#3f4d4b" sw={0}/><Rc x={-100} y={994} w={1280} h={14} f={C.wh} sw={4}/>
  <Rc x={160} y={50} w={760} h={44} r={10} f={C.wh} sw={7} o={fl}/><polygon points="180,94 900,94 1060,900 20,900" fill="url(#cone)" opacity={.22*fl}/>
  <g transform="translate(470 250)"><Rc x={0} y={0} w={150} h={150} r={12} f={C.wh} sw={8}/><Pa d="M 75 28 L 75 122 M 28 75 L 122 75" s={C.red} sw={28}/></g>
  <g transform="translate(760 420)"><Rc x={0} y={0} w={270} h={210} r={18} f={C.grey} sw={8}/><Rc x={16} y={16} w={238} h={150} r={8} f={C.navy} sw={4}/><Ecg x={26} y={30} w={218} h={120}/><Ci x={235} y={188} r={9} f={C.yel} sw={3} o={.4+beat*.6}/></g>
  <g transform="translate(110 400)"><Rc x={-8} y={0} w={16} h={1200} f={C.grey3} sw={5}/><Rc x={-70} y={-10} w={140} h={210} r={22} f="#cfe6f2" sw={7} o={.85}/><Rc x={-70} y={90} w={140} h={110} r={22} f={C.blue} sw={0} o={.7}/>
   <Ci x={0} y={230+((t*80)%50)} r={9} f={C.blue} sw={3}/><Pa d="M 0 200 Q 30 600 300 1050" s={C.blue} sw={6}/></g>
  <Rc x={140} y={1500} w={800} h={300} r={20} f={C.grey} sw={8}/><Rc x={140} y={1130} w={800} h={30} f={C.grey3} sw={7}/>
  <ellipse cx="540" cy="1200" rx="230" ry="70" fill={C.wh} stroke={C.ol} strokeWidth="7"/>
  <Person who="young" x={540} y={1270} s={1.45} ex={yE} band look={[.2,.4]} tilt={-3} pose={POSE.hold} dy={Math.sin(t*1.2)*2}/>
  <Pa d="M 150 1380 Q 540 1330 930 1380 L 930 1620 L 150 1620 Z" f="#8a96a8" sw={9}/>{[0,1,2].map(i=><Pa key={i} d={`M ${300+i*250} 1400 Q ${320+i*250} 1500 ${280+i*250} 1600`} sw={4} opacity=".45"/>)}
  <Person who="girl" x={190} y={1250} s={1.15} ex={gE} pose={POSE.chest} look={[.8,.2]} off={.7} tilt={-3}/>
  <Person who="doc" x={900} y={1230} s={1.15} flip={-1} ex={dE} pose={POSE.hold} look={[.8,.2]} off={1.4}/>
  <g transform="translate(850 1370) rotate(-10)"><Rc x={-60} y={-80} w={120} h={160} r={8} f={C.brown2} sw={6}/><Rc x={-48} y={-66} w={96} h={132} f={C.wh} sw={3}/>{[0,1,2,3].map(i=><line key={i} x1="-34" y1={-40+i*28} x2="34" y2={-40+i*28} stroke={C.grey} strokeWidth="5"/>)}</g>
 </Cam><Dust n={14} col="#e9e6d8" op={.18}/></Frame>};

/* ---------- 8 : exaggerated regret ---------- */
const Regret=()=>{const T=useT();const {t,lt,lp,since}=T;const bs=since('boing'),tr=since('trombone'),sl=eo(clamp(tr/.8));
 const c=cam(lp,[1.0,540,1150],[1.45,540,1090]);const sq=1+.25*Math.exp(-bs*6)*Math.sin(bs*30);
 const tear=(ex0)=>Array.from({length:18},(_,i)=>{const u=(t*1.6+i/18)%1,vx=(ex0<540?-1:1)*(120+rnd(i)*220),vy=-520-rnd(i+4)*300;return <Ci key={i} x={ex0+vx*u} y={1070+vy*u+900*u*u} r={11-u*4} f={C.blue} sw={4} opacity={1-u*.6}/>});
 const icons=[0,1,2,3,4,5].map(i=>{const a=t*.5+i*Math.PI/3,x=540+Math.cos(a)*430,y=900+Math.sin(a)*330;return <g key={i} transform={`translate(${x} ${y}) rotate(${Math.sin(t+i)*14})`}><Rc x={-85} y={-100} w={170} h={200} f={C.wh} sw={6}/><Rc x={-72} y={-88} w={144} h={140} f={[C.navy3,C.brown2,C.grey2][i%3]} sw={3}/>
  {i%3===0&&<Heart x={0} y={-20} s={.7}/>}{i%3===1&&<Rc x={-24} y={-62} w={48} h={86} r={8} f={C.yel} sw={4}/>}{i%3===2&&<text x="0" y="14" textAnchor="middle" fontSize="110" fontFamily="Impact,sans-serif" fill={C.red}>!</text>}</g>});
 return <Frame light="dark"><Cam {...c}>
  <BG f="#0c1430"/><g transform={`translate(540 900) rotate(${t*6})`}>{Array.from({length:18},(_,i)=><polygon key={i} points={`0,0 ${Math.cos(i*.349)*1700},${Math.sin(i*.349)*1700} ${Math.cos((i+1)*.349)*1700},${Math.sin((i+1)*.349)*1700}`} fill={i%2?'#16224a':'#0f1a3c'}/>)}</g>
  <circle cx="540" cy="1000" r="600" fill="url(#glowC)" opacity=".18"/>{icons}
  <Person who="young" x={540} y={1330+sl*50} s={2.1} ex={EX.regret} band pose={POSE.head} look={[0,.5]} mouth={clamp(.45+.25*Math.sin(t*10)+T.bp*.5)} sq={sq} tilt={-sl*8+Math.sin(t*5)*1.5} dy={Math.sin(t*9)*4}/>
  {tear(439)}{tear(641)}
  <text x="800" y="640" fontSize="150" fontFamily="Impact,sans-serif" fill={C.yel} stroke={C.ol} strokeWidth="8" transform={`rotate(${12+Math.sin(t*6)*5} 800 600)`}>?!</text>
 </Cam><Dust n={20} col="#9fc3d9" op={.3}/></Frame>};
export const SCENES=[()=><Narr/>,Rick,Living,Bed,Stalk,Confront,Danger,Hosp,Regret,()=><Narr final/>];
'''.replace("%HB%", str(HB)).replace("%ECGP%", str(ECGP)).replace("%RPK%", str(RPK))
FILES["src/Story.jsx"] = r'''import React from 'react';
import {useCurrentFrame,AbsoluteFill} from 'remotion';
import data from './data.json';
import GRAIN from './grain';
import {Ctx,clamp,eio,rnd} from './kit';
import {SCENES} from './scenes';
const FPS=data.fps,H=.35;
const Run=({k,f,t})=>{const s=data.scenes[k],evs=data.events.filter(e=>e.k===k),Sc=SCENES[k];
 const v={f,t,k,s0:s.s,e0:s.e,lt:Math.max(0,t-s.s),lp:clamp((t-s.s)/(s.e-s.s)),env:data.env[f]||0,bp:data.bp[f]||0,
  since:ty=>{let b=Infinity;for(const e of evs)if(e.type===ty&&e.t<=t)b=Math.min(b,t-e.t);return b},
  times:ty=>evs.filter(e=>e.type===ty).map(e=>e.t),rel:x=>x-s.s};
 return <Ctx.Provider value={v}><Sc/></Ctx.Provider>};
export const Story=()=>{const f=useCurrentFrame(),t=f/FPS,sc=data.scenes;
 let i=sc.findIndex(s=>t>=s.s&&t<s.e);if(i<0)i=sc.length-1;
 let out=i,inc=-1,B=0;
 if(i<sc.length-1&&t>=sc[i].e-H){inc=i+1;B=sc[i].e}
 else if(i>0&&t<sc[i].s+H){out=i-1;inc=i;B=sc[i].s}
 const u=inc>=0?clamp((t-(B-H))/(2*H)):0,sn=Math.sin(Math.PI*u);
 const fadeIn=1-eio(t/.6),fadeOut=eio((t-(data.dur-1.0))/1.0);
 return <AbsoluteFill style={{background:'#000'}}>
  <AbsoluteFill style={inc>=0?{filter:`blur(${u*18}px) sepia(${u*.8}) brightness(${1+u*.5})`}:{}}><Run k={out} f={f} t={t}/></AbsoluteFill>
  {inc>=0&&<AbsoluteFill style={{clipPath:`circle(${eio(u)*75}% at 50% 50%)`,filter:`blur(${(1-u)*14}px) sepia(${(1-u)*.7})`}}><Run k={inc} f={f} t={t}/></AbsoluteFill>}
  {inc>=0&&<svg width="1080" height="1920" style={{position:'absolute',left:0,top:0}}>
   <circle cx="540" cy="960" r={eio(u)*75*15.6} fill="none" stroke="#f3e3a3" strokeWidth={26*sn} opacity={.85*sn} style={{filter:'blur(6px)'}}/>
   {Array.from({length:16},(_,j)=><circle key={j} cx={rnd(j)*1080} cy={rnd(j+9)*1920} r={18+rnd(j+3)*50} fill="#f3e3a3" opacity={.5*sn} style={{filter:'blur(8px)'}}/>)}</svg>}
  {inc>=0&&<AbsoluteFill style={{background:'#fff7d6',opacity:.55*Math.pow(sn,3)}}/>}
  <AbsoluteFill style={{background:`radial-gradient(ellipse at 50% 50%,rgba(0,0,0,0) 55%,rgba(0,0,0,.5) 100%)`}}/>
  <AbsoluteFill style={{backgroundImage:`url(${GRAIN})`,backgroundSize:'256px 256px',backgroundPosition:`${rnd(f)*256}px ${rnd(f+77)*256}px`,opacity:.14,mixBlendMode:'overlay'}}/>
  <AbsoluteFill style={{background:`rgba(255,235,190,${rnd(f*3)*.03})`}}/>
  {rnd(Math.floor(f/2)*3.1)>.94&&<div style={{position:'absolute',left:rnd(f)*1080,top:0,width:2,height:1920,background:'rgba(255,255,255,.16)'}}/>}
  <AbsoluteFill style={{background:'#000',opacity:Math.max(fadeIn,fadeOut)}}/></AbsoluteFill>};
'''
def make_grain():
    import random
    random.seed(7); S = 128
    rows = b"".join(b"\x00" + bytes(random.randint(70, 190) for _ in range(S)) for _ in range(S))
    def ch(t, d): return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    png = b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", S, S, 8, 0, 0, 0, 0)) + ch(b"IDAT", zlib.compress(rows, 9)) + ch(b"IEND", b"")
    import base64
    return "export default 'data:image/png;base64," + base64.b64encode(png).decode() + "';\n"
FILES["src/grain.js"] = make_grain()
FILES["src/data.json"] = json.dumps(data, separators=(",", ":"))
for rel, txt in FILES.items():
    p = os.path.join(PROJ, rel); os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as fh: fh.write(txt)
if ARGS.prep_only:
    print(f"\nPrepared project in {PROJ}\nScenes (s): " + ", ".join(f"{s['s']:.1f}-{s['e']:.1f}" for s in scenes)); sys.exit(0)

# ----------------------------------------------------------------- helpers to run commands
def run_stream(cmd, cwd, on_line=None):
    p = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    buf = b""; tail = []
    while True:
        chunk = p.stdout.read1(4096) if hasattr(p.stdout, "read1") else p.stdout.read(1)
        if not chunk: break
        buf += chunk; parts = re.split(rb"[\r\n]", buf); buf = parts.pop()
        for ln in parts:
            s = ln.decode("utf-8", "replace").strip()
            if s:
                tail.append(s); tail = tail[-40:]
                if on_line: on_line(s)
    return p.wait(), tail

# ----------------------------------------------------------------- stage 3: install
PG.start("Install Remotion")
if not os.path.isdir(os.path.join(PROJ, "node_modules", "remotion")):
    PG.show(.1, "npm install (first run only, a few minutes)")
    code, tail = run_stream([NPM, "install", "--no-audit", "--no-fund"], PROJ, lambda s: PG.show(.5, s[:60]))
    if code: sys.exit("npm install failed:\n" + "\n".join(tail))
PG.show(.8, "checking headless Chrome")
code, tail = run_stream([NPX, "remotion", "browser", "ensure"], PROJ, lambda s: PG.show(.9, s[:60]))
PG.end()

# ----------------------------------------------------------------- invalidate stale chunks if anything changed
fmt_img = "jpeg" if ARGS.jpeg else "png"
h = hashlib.sha1()
for rel in sorted(FILES): h.update(rel.encode()); h.update(FILES[rel].encode())
h.update(f"{fmt_img}{ARGS.chunk}".encode()); digest = h.hexdigest()[:12]
sf = os.path.join(RENDERS, ".state.json")
old = json.load(open(sf)).get("hash") if os.path.exists(sf) else None
if old != digest:
    for fn in os.listdir(RENDERS):
        if fn.startswith("chunk_"): os.remove(os.path.join(RENDERS, fn))
    json.dump({"hash": digest}, open(sf, "w")); shutil.rmtree(os.path.join(PROJ, "bundle"), ignore_errors=True)
    if old: log("Project/audio changed since last run -> old chunks discarded.")
else: log("Same project as last run -> finished chunks will be reused.")

# ----------------------------------------------------------------- stage 4: bundle
PG.start("Bundle project")
target = os.path.join(PROJ, "bundle")
if not os.path.exists(os.path.join(target, "index.html")):
    code, tail = run_stream([NPX, "remotion", "bundle", "src/index.jsx", "--out-dir=bundle"], PROJ, lambda s: PG.show(.5, s[:60]))
    if code or not os.path.exists(os.path.join(target, "index.html")):
        log("bundle failed, falling back to entry point per render"); target = "src/index.jsx"
PG.end()
conc = [f"--concurrency={ARGS.concurrency}"] if ARGS.concurrency else []

if ARGS.check:
    os.makedirs(os.path.join(OUT, "stills"), exist_ok=True)
    for k, s in enumerate(scenes):
        fr = int((s["s"] + (s["e"] - s["s"]) * .6) * FPS); o = os.path.join(OUT, "stills", f"scene_{k+1:02d}.png")
        PG.show(0, f"still {k+1}/10")
        code, tail = run_stream([NPX, "remotion", "still", target, "Story", o, f"--frame={fr}", "--timeout=240000"], PROJ)
        log(f"scene {k+1}: {'ok' if code == 0 else 'FAILED ' + tail[-1]}")
    print(f"\nStills in {os.path.join(OUT, 'stills')}"); sys.exit(0)

# ----------------------------------------------------------------- stage 5: render (resumable)
PG.start("Render frames")
chunks = [(i, a, min(a + ARGS.chunk, TOTAL) - 1) for i, a in enumerate(range(0, TOTAL, ARGS.chunk))]
path = lambda i, a, b: os.path.join(RENDERS, f"chunk_{i:04d}_{a}-{b}.mp4")
done = sum(b - a + 1 for i, a, b in chunks if os.path.exists(path(i, a, b)))
if done: log(f"Resuming: {done}/{TOTAL} frames already rendered.")
sess_t0 = time.time(); sess_frames = 0
def stat(frames, ci, extra=""):
    sp = sess_frames / max(time.time() - sess_t0, 1e-6) if sess_frames else 0
    eta = (TOTAL - frames) / sp if sp else 0
    PG.show(frames / TOTAL, f"chunk {ci+1}/{len(chunks)} | frame {frames}/{TOTAL} | {sp:.2f} fps | ETA {fmt(eta) if sp else '--:--:--'}{extra}")
for ci, (i, a, b) in enumerate(chunks):
    outp = path(i, a, b)
    if os.path.exists(outp): continue
    tmp = outp + ".part.mp4"; n = b - a + 1; seen = [0]
    def ol(s, a=a, ci=ci, n=n):
        m = re.search(r"Rendered\s+(\d+)\s*/\s*(\d+)", s) or re.search(r"Rendering[^\d]*(\d+)\s*/\s*(\d+)", s)
        if m: seen[0] = max(seen[0], int(m.group(1))); stat(done + min(seen[0], n), ci)
    stat(done, ci)
    cmd = [NPX, "remotion", "render", target, "Story", tmp, f"--frames={a}-{b}", "--codec=h264", "--crf=14", "--pixel-format=yuv420p",
           "--muted", f"--image-format={fmt_img}", "--x264-preset=medium", "--timeout=240000", "--overwrite"] + conc
    code, tail = run_stream(cmd, PROJ, ol)
    if (code or not os.path.exists(tmp)) and target != "src/index.jsx":
        log("render from bundle failed, retrying from source entry"); target = "src/index.jsx"; cmd[3] = target
        code, tail = run_stream(cmd, PROJ, ol)
    if code or not os.path.exists(tmp): sys.exit("\nRender failed:\n" + "\n".join(tail) + "\n(Run again - finished chunks are kept.)")
    os.replace(tmp, outp); done += n; sess_frames += n; stat(done, ci)
PG.end()

# ----------------------------------------------------------------- stage 6: assemble, mux, verify
PG.start("Assemble & verify")
lst = os.path.join(RENDERS, "list.txt")
with open(lst, "w", encoding="utf-8") as fh:
    for i, a, b in chunks: fh.write("file '" + path(i, a, b).replace("\\", "/").replace("'", r"'\''") + "'\n")
silent = os.path.join(OUT, "video_silent.mp4"); final = os.path.join(OUT, "final_video.mp4")
subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", silent], check=True); PG.show(.5, "chunks joined")
subprocess.run([FFMPEG, "-v", "error", "-y", "-i", silent, "-i", WAV, "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "320k",
                "-movflags", "+faststart", final], check=True); PG.show(.8, "audio muxed")
def probe(p, sel, e):
    return subprocess.run([FFPROBE, "-v", "error", "-select_streams", sel, "-show_entries", e, "-of", "csv=p=0", p], capture_output=True, text=True).stdout.strip()
vd = float(probe(final, "v:0", "stream=duration") or 0); ad = float(probe(final, "a:0", "stream=duration") or 0)
nf = probe(final, "v:0", "stream=nb_frames"); wh = probe(final, "v:0", "stream=width,height,r_frame_rate")
PG.end()
print(f"\nDONE  ->  {final}\n  video {wh} frames={nf} (expected {TOTAL}) {vd:.3f}s | audio {ad:.3f}s | drift {abs(vd-ad)*1000:.0f} ms")
