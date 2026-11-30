#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ATOMIC PADU - one-file pipeline (Python + Remotion), 1080x1920 @ 60fps, no subtitles.

Run:   python make_atomic_padu.py            (re-run any time: it RESUMES from saved chunks)
       python make_atomic_padu.py --reset    (wipe saved renders and start over)

Needs: Python 3.9+, Node.js 18+ (npm), internet on first run (pip/npm/Chromium download).
Input : <OUT_DIR>/Elevenlabs.mp3
Output: <OUT_DIR>/Atomic_Padu.mp4   (+ saved chunks in <OUT_DIR>/renders)

SYNC METHOD (why audio and video line up):
  * The narration is decoded and its loudness envelope is measured per video frame (60/frame-grid).
  * Scene cuts are snapped to the REAL pauses in the narration.
  * Every sound effect / visual hit is placed on the exact frame where a chosen word is spoken
    (position inside a scene is mapped through "voiced time", so pauses don't skew it).
  * The narrator's mouth is driven by the real audio envelope, frame by frame.
  * The final audio is mixed in Python to exactly frames*800 samples (48 kHz / 60 fps), so the
    audio and video lengths are identical to the sample.
  * Optional manual nudge: create <OUT_DIR>/timings_override.json = [t1, t2, ... t8] (seconds into
    the narration where scenes 2..9 start) and re-run.
"""
import os, sys, json, math, shutil, subprocess, wave, hashlib, importlib, time
from pathlib import Path

# ----------------------------------------------------------------------------- settings
OUT_DIR = Path(r"C:\Users\laptop villa\Documents\cnd")
AUDIO = OUT_DIR / "Elevenlabs.mp3"
FINAL = OUT_DIR / "Atomic_Padu.mp4"
FPS, W, H = 60, 1080, 1920
SR = 48000
SPF = SR // FPS               # 800 samples per frame
LEAD_S, TAIL_S = 0.5, 1.8     # quiet establishing shot / hold after the last word
CHUNK = 240                   # frames per saved render chunk (4 s)
TOTAL_STEPS = 7

# ----------------------------------------------------------------------------- story + sync events
# (event name, marker word, 's', sfx name or None, sfx gain, offset seconds)
SCENES = [
 ("ক্লাস এইটে পড়ার সময় আমার এক ক্লাসমেটের পেটে সমস্যা হইছিল।",
  [("gurgle", "পেটে", "s", "gurgle", .22, 0), ("gurgle", "হইছিল", "s", "gurgle", .20, 0)]),
 ("আমি ওর ঠিক পেছনের বেঞ্চে বসতাম, তাই বুঝতে পারতেছিলাম ওর পেটে কিছু একটা সমস্যা হইছে।",
  [("sting", "বুঝতে", "s", "sting", .20, 0)]),
 ("ও আসলে পাদ দিতে চাইতেছিল, তাই একটা বুদ্ধি বের করল।",
  [("bulb", "বুদ্ধি", "s", "ding", .20, 0)]),
 ("ভাবল, পেন্সিল বক্সটা মেঝেতে ফেলে দিবে। পেন্সিল বক্স পড়ার শব্দে ওর পাদের আওয়াজ চাপা পড়ে যাবে!",
  [("simdrop", "ফেলে দিবে", "s", None, 0, 0), ("simimpact", "ফেলে দিবে", "s", "pbdrop", .12, .35),
   ("puff", "পাদের", "s", "blip", .10, 0), ("cover", "চাপা", "s", "pop", .20, 0)]),
 ("কিন্তু যেই না ও পেন্সিল বক্সটা ফেলে দিল, পুরো ক্লাসের সবাই একসাথে ওর দিকে তাকাল।",
  [("impact", "ফেলে দিল", "s", "pbdrop", .30, .585), ("gasp", "একসাথে", "s", "gasp", .22, 0),
   ("heart", "ওর দিকে", "s", "heart", .20, 0), ("freeze", "তাকাল", "s", "tick", .20, 0)]),
 ("আর ঠিক তখনই ও পাদ দিল। তাও আবার এত জোরে যে পুরো ক্লাস শুনতে পেল!",
  [("fart", "পাদ দিল", "s", "fart", .28, 0), ("boom", "জোরে", "s", "boom", .36, 0)]),
 ("আমারও মনে হইছিল, আমার মুখের সামনে কোনো বোমা ফাটছে! আমি তো প্রায় অজ্ঞান হয়ে গেছিলাম।",
  [("bomb", "বোমা", "s", "boom", .30, 0), ("ring", "বোমা", "s", "ring", .05, .35),
   ("faint", "অজ্ঞান", "s", "dizzy", .16, 0)]),
 ("তারপর থেকে আমি জীবনে আর কখনো ওর পেছনে বসি নাই।",
  [("run", "কখনো", "s", "whoosh", .20, 0), ("plop", "কখনো", "s", "thud", .22, .55)]),
 ("আর এখন আমরা ওকে অ্যাটমিক পাদু বলে ডাকি।",
  [("punch", "অ্যাটমিক", "s", "stinger", .30, 0), ("sparkle", "বলে", "s", "sparkle", .14, 0)]),
]

# ----------------------------------------------------------------------------- helpers
def step(i, msg):
    print(f"\n[{i}/{TOTAL_STEPS}] {msg}", flush=True)

def bar(done, total, label="", width=30):
    f = int(width * done / max(total, 1))
    sys.stdout.write(f"\r    [{'#'*f}{'.'*(width-f)}] {done}/{total} {label}   ")
    sys.stdout.flush()
    if done >= total: print()

def make_json_safe(obj):
    """Convert NumPy values nested in timeline data to built-in Python types."""
    if isinstance(obj, dict):
        return {make_json_safe(k): make_json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [make_json_safe(v) for v in obj]
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    if isinstance(obj, np.generic):
        return obj.item()
    return obj


def ensure(pkg, mod=None):
    try:
        importlib.import_module(mod or pkg)
    except ImportError:
        print(f"    installing {pkg} ...")
        r = subprocess.call([sys.executable, "-m", "pip", "install", "-q", pkg])
        if r != 0:
            subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "--break-system-packages", pkg])

# ----------------------------------------------------------------------------- audio analysis
def decode(ffmpeg, path):
    p = subprocess.run([ffmpeg, "-v", "error", "-i", str(path), "-f", "f32le", "-ac", "1",
                        "-ar", str(SR), "-"], capture_output=True, check=True)
    return np.frombuffer(p.stdout, dtype=np.float32).copy()

def analyze(x):
    nfr = -(-len(x) // SPF)
    xp = np.zeros(nfr * SPF, np.float32); xp[:len(x)] = x
    rms = np.sqrt((xp.reshape(nfr, SPF) ** 2).mean(1))
    env = np.clip(rms / (np.percentile(rms, 95) + 1e-9), 0, 1.4)
    sm = np.convolve(env, np.ones(3) / 3, "same")
    return xp, nfr, env, sm > 0.08

def scene_bounds(voiced, nfr):
    texts = [s[0] for s in SCENES]
    ov = OUT_DIR / "timings_override.json"
    if ov.exists():
        t = json.loads(ov.read_text())
        return [0] + [int(round(v * FPS)) for v in t]
    cum = np.cumsum(voiced)
    idx = np.where(voiced)[0]; v0, v1 = idx[0], idx[-1]
    pauses, i = [], v0
    while i < v1:
        if not voiced[i]:
            j = i
            while j <= v1 and not voiced[j]: j += 1
            if j - i >= 9: pauses.append((i, j))
            i = j
        else: i += 1
    lens = [len(t) for t in texts]; tot = sum(lens); V = cum[-1]
    bounds, prev = [0], 0
    for k in range(1, len(texts)):
        e = int(np.searchsorted(cum, sum(lens[:k]) / tot * V))
        best, bs = None, 1e9
        for a, b in pauses:
            c = (a + b) // 2
            if c <= prev + FPS: continue
            d = abs(c - e) / FPS
            if d > 1.6: continue
            sc = d - min((b - a) / FPS, .8) * 1.5
            if sc < bs: bs, best = sc, c
        if best is None: best = max(e, prev + FPS)
        bounds.append(best); prev = best
    return bounds

def build_timeline(x):
    xp, nfr, env, voiced = analyze(x)
    cum = np.cumsum(voiced)
    bounds = scene_bounds(voiced, nfr)
    lead, tail = int(LEAD_S * FPS), int(TAIL_S * FPS)
    total = lead + nfr + tail
    starts = [0] + [lead + b for b in bounds[1:]]
    events = []
    for k, (text, evs) in enumerate(SCENES):
        a = bounds[k]; b = bounds[k + 1] if k < len(SCENES) - 1 else nfr
        ca = cum[a - 1] if a > 0 else 0; cb = cum[b - 1]
        for name, marker, mode, sfx, gain, off in evs:
            pos = text.find(marker)
            if pos < 0:
                print(f"    WARNING: marker '{marker}' not in scene {k+1}; using mid-scene"); frac = .5
            else:
                frac = pos / len(text)
            tgt = ca + frac * (cb - ca)
            fi = int(np.clip(np.searchsorted(cum, tgt), a, b - 1))
            events.append(dict(f=lead + fi + int(round(off * FPS)), name=name, sfx=sfx, gain=gain))
    events.sort(key=lambda e: e["f"])
    lip = np.convolve(np.clip(env, 0, 1) ** 0.9, np.ones(3) / 3, "same")
    envfull = [0.0] * lead + [round(float(v), 2) for v in lip] + [0.0] * tail
    tl = dict(fps=FPS, w=W, h=H, total=total, lead=lead, scenes=starts, events=events, env=envfull)
    return tl, xp, nfr

# ----------------------------------------------------------------------------- synthetic sound effects
def make_sfx():
    rng = np.random.default_rng(7)
    tt = lambda d: np.arange(int(d * SR)) / SR
    lp = lambda x, k: np.convolve(x, np.ones(k) / k, "same")
    nrm = lambda x: x / (np.abs(x).max() + 1e-9)
    noise = lambda n: rng.standard_normal(n)

    def tone(f, d, dec=3.0, h=(1, .5, .25)):
        t = tt(d); return sum(a * np.sin(2 * np.pi * f * (i + 1) * t) for i, a in enumerate(h)) * np.exp(-t * dec)

    def at(buf, snd, sec):
        i = int(sec * SR); n = min(len(snd), len(buf) - i)
        if n > 0: buf[i:i + n] += snd[:n]

    S = {}
    def gurgle():
        t = tt(1.1); f = 90 + 50 * np.sin(2 * np.pi * 3.3 * t) + 30 * np.sin(2 * np.pi * 8 * t)
        x = np.sin(np.cumsum(2 * np.pi * f / SR)) * (0.5 + 0.5 * np.sin(2 * np.pi * 7 * t)) ** 2
        x = x + lp(noise(len(t)), 60) * 6 * (0.5 + 0.5 * np.sin(2 * np.pi * 11 * t))
        return nrm(x * np.sin(np.pi * t / 1.1) ** 0.7)
    S["gurgle"] = gurgle()
    S["sting"] = nrm(np.concatenate([tone(196, .28, 4), tone(185, .8, 3)]))
    t = tt(1.2); S["ding"] = nrm(np.sin(2*np.pi*1568*t)*np.exp(-t*4) + .5*np.sin(2*np.pi*2349*t)*np.exp(-t*6))
    d = 1.3; buf = np.zeros(int(d * SR)); t = tt(d)
    buf += np.sin(2*np.pi*90*t)*np.exp(-t*18) + lp(noise(len(t)), 8)*np.exp(-t*25)*1.5
    for s_, a_ in [(.08,.5),(.15,.45),(.22,.4),(.3,.35),(.41,.3),(.55,.2),(.7,.12)]:
        tc = tt(.12); at(buf, np.sin(2*np.pi*(1800+rng.random()*1500)*tc)*np.exp(-tc*60)*a_, s_)
    tb = tt(.4); at(buf, (np.sin(2*np.pi*100*tb)*np.exp(-tb*20))*.5, .38)
    S["pbdrop"] = nrm(buf)
    t = tt(.25); S["pop"] = nrm(np.sin(np.cumsum(2*np.pi*(250+1200*np.exp(-t*40))/SR))*np.exp(-t*22))
    t = tt(.2); S["blip"] = nrm(lp(noise(len(t)), 20) * np.sin(np.pi * t / .2) ** 2)
    buf = np.zeros(int(.9 * SR))
    for off in (0, .05, .09):
        tg = tt(.7); n = noise(len(tg)); e = np.where(tg < .18, (tg/.18)**1.5, np.exp(-(tg-.18)*7))
        at(buf, lp(n - lp(n, 40), 3) * e, off)
    S["gasp"] = nrm(buf)
    buf = np.zeros(int(2.2 * SR))
    for b_ in (0, .18, .7, .88, 1.4, 1.58):
        tc = tt(.4); at(buf, np.sin(2*np.pi*55*tc)*np.exp(-tc*14), b_)
    S["heart"] = nrm(buf)
    t = tt(.15); S["tick"] = nrm(np.sin(2*np.pi*1200*t)*np.exp(-t*90) + .6*np.sin(2*np.pi*80*t)*np.exp(-t*30))
    d = 1.5; t = tt(d); n = len(t)
    f = 60 + 45*np.exp(-t*1.8) + 10*np.sin(2*np.pi*5*t) + 0.4*lp(noise(n), 400)*600
    ph = np.cumsum(2*np.pi*np.maximum(f, 25)/SR)
    x = (np.sign(np.sin(ph))*.4 + np.sin(ph)*.6) * (0.6 + 0.4*np.sin(2*np.pi*28*t)) + lp(noise(n), 6)*.25
    x *= np.minimum(t/.03, 1) * np.clip((d - t)/(.4*d), 0, 1)
    S["fart"] = nrm(lp(x, 6))
    t = tt(3.0); f = 95*np.exp(-t*1.4) + 28
    x = np.sin(np.cumsum(2*np.pi*f/SR))*np.exp(-t*1.5) + lp(noise(len(t)), 30)*np.exp(-t*3)*1.5 + lp(noise(len(t)), 4)*np.exp(-t*10)*.8
    S["boom"] = nrm(x)
    t = tt(2.2); S["ring"] = nrm(np.sin(2*np.pi*4200*t)*np.minimum(t/.05, 1)*np.exp(-t*1.1))
    t = tt(.5); S["thud"] = nrm(np.sin(2*np.pi*70*t)*np.exp(-t*14) + lp(noise(len(t)), 10)*np.exp(-t*30)*.5)
    t = tt(1.3); f = 1800*np.exp(-t*2.2) + 300 + 40*np.sin(2*np.pi*9*t)
    S["dizzy"] = nrm(np.sin(np.cumsum(2*np.pi*f/SR))*np.minimum(t/.03, 1)*np.exp(-t*1.6))
    t = tt(.6); n = noise(len(t)); S["whoosh"] = nrm((lp(n, 8) - lp(n, 60)) * np.sin(np.pi*t/.6)**2)
    S["stinger"] = nrm(sum(tone(fr, 1.6, 2.2, (1, .6, .4, .3)) for fr in (220, 277, 330)))
    buf = np.zeros(int(1.0 * SR))
    for i in range(6): at(buf, tone(2000 + i*300, .4, 14, (1, .3)), i*.06)
    S["sparkle"] = nrm(buf)
    return S

def make_ambience(total_samples):
    rng = np.random.default_rng(3)
    t = np.arange(total_samples) / SR
    n = rng.standard_normal(total_samples)
    low = np.convolve(n, np.ones(200) / 200, "same")
    fan = np.convolve(n, np.ones(30) / 30, "same") * (1 + .5 * np.sin(2 * np.pi * 2.4 * t))
    x = low * 3 + fan * .8 + .15 * np.sin(2 * np.pi * 50 * t) + .06 * np.sin(2 * np.pi * 100 * t)
    return x / (np.abs(x).max() + 1e-9)

def mix_audio(tl, narr, nfr):
    total = tl["total"] * SPF
    lead = tl["lead"] * SPF
    nar = np.zeros(total, np.float32)
    nar[lead:lead + len(narr)] = narr[:total - lead]
    nar *= 0.89 / (np.abs(nar).max() + 1e-9)                  # narration peak ~ -1 dB (loudest element)
    duck = np.convolve(np.abs(nar), np.ones(2400) / 2400, "same")
    duck = np.clip(duck / (np.percentile(duck, 95) + 1e-9), 0, 1)
    side = make_ambience(total) * 0.05                         # room tone, very low
    sfx = make_sfx()
    evs = [e for e in tl["events"] if e["sfx"]]
    for i, e in enumerate(evs):
        snd = sfx[e["sfx"]] * e["gain"]                        # all effects peak <= 0.36 vs voice 0.89
        s = e["f"] * SPF; n = min(len(snd), total - s)
        if n > 0: side[s:s + n] += snd[:n]
        bar(i + 1, len(evs), f"sfx placed ({e['sfx']})")
    side *= (1 - 0.40 * duck)                                  # effects/ambience dip under the voice
    mix = nar + side
    pk = np.abs(mix).max()
    if pk > 0.97: mix *= 0.97 / pk
    pcm = (np.clip(mix, -1, 1) * 32767).astype("<i2")
    stereo = np.repeat(pcm[:, None], 2, axis=1)
    path = OUT_DIR / "mixed_audio.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR); w.writeframes(stereo.tobytes())
    return path

# ----------------------------------------------------------------------------- Remotion project files
PKG = '{"name":"atomic-padu","private":true,"type":"module"}\n'

INDEX_JSX = r'''import {registerRoot} from 'remotion';
import {Root} from './Root.jsx';
registerRoot(Root);
'''

ROOT_JSX = r'''import React from 'react';
import {Composition} from 'remotion';
import {Video} from './Video.jsx';
import T from './timeline.json';
export const Root = () => (
  <Composition id="Main" component={Video} durationInFrames={T.total} fps={T.fps} width={T.w} height={T.h} />
);
'''

RENDER_MJS = r'''import {bundle} from '@remotion/bundler';
import {renderMedia, selectComposition} from '@remotion/renderer';
import fs from 'node:fs'; import path from 'node:path'; import os from 'node:os';
const T = JSON.parse(fs.readFileSync('./src/timeline.json', 'utf8'));
const OUT = process.argv[2]; const CHUNK = Number(process.argv[3] || 240);
fs.mkdirSync(OUT, {recursive: true});
for (const f of fs.readdirSync(OUT)) if (f.endsWith('.part.mp4')) fs.unlinkSync(path.join(OUT, f));
const total = T.total, n = Math.ceil(total / CHUNK);
const fileOf = (i) => path.join(OUT, `chunk_${String(i).padStart(4, '0')}.mp4`);
const fmt = (s) => { s = Math.max(0, Math.round(s)); return `${Math.floor(s / 60)}m${String(s % 60).padStart(2, '0')}s`; };
let done = 0; const todo = [];
for (let i = 0; i < n; i++) {
  const s = i * CHUNK, e = Math.min(total - 1, s + CHUNK - 1);
  if (fs.existsSync(fileOf(i)) && fs.statSync(fileOf(i)).size > 1000) done += e - s + 1; else todo.push([i, s, e]);
}
console.log(`    ${n} chunks x ${CHUNK} frames | already saved: ${n - todo.length}/${n} chunks (${done}/${total} frames)`);
if (!todo.length) { console.log('    nothing left to render'); process.exit(0); }
console.log('    bundling project ...');
const serveUrl = await bundle({entryPoint: path.resolve('./src/index.jsx')});
const comp = await selectComposition({serveUrl, id: 'Main'});
const t0 = Date.now(); const startDone = done; let base = done;
for (const [i, s, e] of todo) {
  const part = fileOf(i) + '.part.mp4';
  await renderMedia({
    composition: comp, serveUrl, codec: 'h264', outputLocation: part, muted: true, frameRange: [s, e],
    crf: 15, pixelFormat: 'yuv420p', x264Preset: 'medium',
    concurrency: Math.max(2, Math.floor(os.cpus().length / 2)),
    onProgress: ({renderedFrames}) => {
      const d = base + renderedFrames, el = (Date.now() - t0) / 1000;
      const rate = (d - startDone) / Math.max(el, 1), eta = (total - d) / Math.max(rate, 0.01);
      process.stdout.write(`\r    chunk ${i + 1}/${n} | ${d}/${total} frames (${(d / total * 100).toFixed(1)}%) | ${rate.toFixed(1)} fps | ETA ${fmt(eta)}   `);
    },
  });
  fs.renameSync(part, fileOf(i)); base += e - s + 1;
  process.stdout.write(`\n    chunk ${i + 1}/${n} saved\n`);
}
console.log('    all chunks rendered');
'''

VIDEO_JSX = r'''import React from 'react';
import {AbsoluteFill, useCurrentFrame, interpolate, Easing} from 'remotion';
import T from './timeline.json';

const INK='#16182b',NAVY='#1f2a4a',BROWN='#6b4a32',BROWN_D='#4e3523',BROWN_L='#8a6444';
const clamp=(v,a=0,b=1)=>Math.min(b,Math.max(a,v));
const lerp=(a,b,t)=>a+(b-a)*t;
const EASE=Easing.bezier(0.45,0,0.2,1);
const kf=(x,xs,ys)=>interpolate(x,xs,ys,{extrapolateLeft:'clamp',extrapolateRight:'clamp',easing:EASE});
const rnd=(n)=>{const s=Math.sin(n*127.1+311.7)*43758.5453;return s-Math.floor(s);};
const pop=(s)=>s<0?0:1-Math.exp(-s*14)*Math.cos(s*22);
const EV={};T.events.forEach(e=>{(EV[e.name]=EV[e.name]||[]).push(e.f);});
const ef=(n,i=0)=>(EV[n]&&EV[n][i]!==undefined)?EV[n][i]:1e9;
const sceneOf=(g)=>{let k=0;T.scenes.forEach((s,i)=>{if(g>=s)k=i;});return k;};
const REST={l:[-135,-85],r:[135,-85]},UP={l:[-150,-370],r:[150,-370]},NOSE={l:[-24,-336],r:[24,-336]};
const mixArms=(a,b,u)=>({l:[lerp(a.l[0],b.l[0],u),lerp(a.l[1],b.l[1],u)],r:[lerp(a.r[0],b.r[0],u),lerp(a.r[1],b.r[1],u)]});
const G=4200, FLOORY=1790;
const bounce=(tau)=>{let v=900,t=tau;for(let i=0;i<3;i++){const d=2*v/G;if(t<d)return v*t-.5*G*t*t;t-=d;v*=.42;}return 0;};
let SP='M0 0';for(let i=1;i<70;i++){const a=i*.45,r=i*1.0;SP+=` L${(r*Math.cos(a)).toFixed(1)} ${(r*Math.sin(a)).toFixed(1)}`;}

const HAIR_A='M-128 -400 C-140 -560 -20 -585 70 -565 C130 -550 140 -470 128 -400 C100 -480 40 -505 -20 -497 C-70 -492 -110 -465 -128 -400 Z';
const HAIR_B='M-128 -400 L-138 -470 L-95 -505 L-100 -565 L-45 -535 L-20 -595 L25 -540 L70 -585 L90 -525 L135 -510 L128 -400 C100 -460 40 -485 -20 -480 C-70 -475 -105 -450 -128 -400 Z';
const HAIR_C='M-132 -385 C-150 -545 150 -545 132 -385 C105 -470 -105 -470 -132 -385 Z';
const hs=(id)=>id.split('').reduce((a,c)=>a+c.charCodeAt(0),0);

const Eye=({sd,id,look,open,lid,swirl,pup,skin,f})=>{
  const cx=sd*52,cy=-402,rx=38,ry=Math.max(2,46*open),cid=`e${id}${sd<0?'L':'R'}`;
  if(open<0.12) return <path d={`M${cx-32} ${cy} Q${cx} ${cy+24} ${cx+32} ${cy}`} fill="none" stroke={INK} strokeWidth={8} strokeLinecap="round"/>;
  const px=cx+look[0]*15,py=cy+look[1]*15,ly=cy-ry+ry*2*lid;
  return <g>
    <clipPath id={cid}><ellipse cx={cx} cy={cy} rx={rx} ry={ry}/></clipPath>
    <ellipse cx={cx} cy={cy} rx={rx} ry={ry} fill="#f7f3e4"/>
    <g clipPath={`url(#${cid})`}>
      {swirl?<path d={SP} transform={`translate(${cx} ${cy}) rotate(${f*14*sd}) scale(.5)`} fill="none" stroke={INK} strokeWidth={6}/>
        :<><circle cx={px} cy={py} r={pup} fill={INK}/><circle cx={px-5} cy={py-6} r={5} fill="#fff"/></>}
      {lid>0&&<rect x={cx-rx-2} y={cy-ry-2} width={rx*2+4} height={ry*2*lid+2} fill={skin[0]}/>}
    </g>
    {lid>0&&<line x1={cx-rx} x2={cx+rx} y1={ly} y2={ly} stroke={INK} strokeWidth={6}/>}
    <ellipse cx={cx} cy={cy} rx={rx} ry={ry} fill="none" stroke={INK} strokeWidth={7}/>
  </g>;
};

const MouthOpen=({a})=><g><ellipse rx={28+a*10} ry={6+a*30} fill="#4a1a22" stroke={INK} strokeWidth={7}/><ellipse cy={a*14} rx={(28+a*10)*.6} ry={(6+a*30)*.4} fill="#c4605f"/></g>;
const Mouth=({m,talk})=>{
  const sw={fill:'none',stroke:INK,strokeWidth:8,strokeLinecap:'round'};
  if(m==='talk'){ if(talk>0.07) return <MouthOpen a={clamp(talk)}/>; m='smile2'; }
  if(m==='laugh') return <MouthOpen a={clamp(talk)}/>;
  switch(m){
    case 'smile': return <path d="M-46 -6 Q0 36 46 -6" {...sw}/>;
    case 'smile2': return <path d="M-30 0 Q0 16 30 0" {...sw}/>;
    case 'awkward': return <g><path d="M-56 -6 Q0 44 56 -6 Z" fill="#f4efd8" stroke={INK} strokeWidth={7} strokeLinejoin="round"/><path d="M-30 6 V30 M-10 12 V36 M10 12 V36 M30 6 V30" stroke={INK} strokeWidth={4}/></g>;
    case 'wobble': return <path d="M-48 6 Q-32 -10 -16 6 T16 6 T48 6" {...sw}/>;
    case 'O': return <ellipse rx={24} ry={34} fill="#4a1a22" stroke={INK} strokeWidth={7}/>;
    case 'tongue': return <g><path d="M-34 0 Q0 60 34 0 Z" fill="#4a1a22" stroke={INK} strokeWidth={6}/><path d="M-14 22 Q0 70 14 22 Z" fill="#c4605f" stroke={INK} strokeWidth={5}/></g>;
    case 'frown': return <path d="M-40 15 Q0 -15 40 15" {...sw}/>;
    default: return <path d="M-34 0 L34 0" {...sw}/>;
  }
};

const Desk=({bag,pencil})=><g>
  <rect x={-300} y={-10} width={600} height={170} fill={BROWN} stroke={INK} strokeWidth={8}/>
  <rect x={-268} y={22} width={536} height={108} fill={BROWN_D} opacity={.35}/>
  <path d="M-300 78 H300" stroke={BROWN_D} strokeWidth={5}/>
  <rect x={-290} y={160} width={36} height={190} fill={BROWN_D} stroke={INK} strokeWidth={7}/>
  <rect x={254} y={160} width={36} height={190} fill={BROWN_D} stroke={INK} strokeWidth={7}/>
  <path d="M-340 -10 L340 -10 L300 -95 L-300 -95 Z" fill={BROWN_L} stroke={INK} strokeWidth={8} strokeLinejoin="round"/>
  <path d="M-250 -45 H-90 M-30 -68 H160 M60 -28 H270" stroke={BROWN} strokeWidth={4} strokeLinecap="round"/>
  <g transform="translate(-262 70)"><rect x={-42} y={0} width={84} height={118} rx={22} fill={bag} stroke={INK} strokeWidth={7}/><rect x={-26} y={50} width={52} height={40} rx={10} fill="#00000022" stroke={INK} strokeWidth={5}/></g>
  {pencil&&<PBox x={175} y={-62} rot={-6} s={.85}/>}
</g>;
const PBox=({x,y,rot=0,s=1})=><g transform={`translate(${x} ${y}) rotate(${rot}) scale(${s})`}>
  <rect x={-52} y={-20} width={104} height={40} rx={9} fill="#27345a" stroke={INK} strokeWidth={6}/>
  <rect x={-52} y={-4} width={104} height={9} fill="#e0c95a"/></g>;
const Pencil=({x,y,rot})=><g transform={`translate(${x} ${y}) rotate(${rot})`}>
  <rect x={-40} y={-5} width={74} height={11} fill="#e0c24f" stroke={INK} strokeWidth={4}/>
  <polygon points="34,-5 52,0.5 34,6" fill="#d9b88a" stroke={INK} strokeWidth={3}/><rect x={-48} y={-5} width={9} height={11} fill="#d98c8c" stroke={INK} strokeWidth={3}/></g>;

const Arm=({from,p,sh,skin})=><g>
  <line x1={from[0]} y1={from[1]} x2={p[0]} y2={p[1]} stroke={INK} strokeWidth={62} strokeLinecap="round"/>
  <line x1={from[0]} y1={from[1]} x2={p[0]} y2={p[1]} stroke={sh} strokeWidth={46} strokeLinecap="round"/>
  <circle cx={p[0]} cy={p[1]} r={30} fill={skin} stroke={INK} strokeWidth={7}/></g>;

const Boy=({id,x,y,s=1,skin,hair,hairC,shirt,shirtD,bag,look=[0,0],open=1,lid=0,brow=0,raise=0,mouth='flat',talk=0,sweat=0,blush=0,swirl=false,pup=15,arms=REST,tilt=0,sq=1,dx=0,dy=0,rot=0,desk=true,pencil=false,f=0})=>{
  const blink=((f+hs(id)*23)%200)<5?0.08:1, op=open>0.5?open*blink:open, sx=1+(1-sq)*0.8;
  const Hair=hair==='B'?HAIR_B:hair==='C'?HAIR_C:HAIR_A;
  return <g transform={`translate(${x+dx} ${y+dy}) rotate(${rot}) scale(${s*sx} ${s*sq})`}>
    {desk&&<ellipse cx={0} cy={352} rx={340} ry={26} fill="#000" opacity={.22}/>}
    <path d="M-118 10 L-112 -225 Q0 -280 112 -225 L118 10 Z" fill={shirt} stroke={INK} strokeWidth={8}/>
    <path d="M70 -240 Q100 -232 112 -225 L118 10 L80 10 Z" fill={shirtD}/>
    <path d="M-114 10 L-110 -205 Q-60 -170 0 -120 Q60 -170 110 -205 L114 10 Z" fill={NAVY} stroke={INK} strokeWidth={6}/>
    <rect x={-30} y={-292} width={60} height={50} fill={skin[1]} stroke={INK} strokeWidth={6}/>
    <path d="M-40 -262 L0 -200 L-56 -226 Z M40 -262 L0 -200 L56 -226 Z" fill="#f2edd6" stroke={INK} strokeWidth={5} strokeLinejoin="round"/>
    <g transform={`rotate(${tilt} 0 -270)`}>
      <circle cx={-120} cy={-390} r={28} fill={skin[1]} stroke={INK} strokeWidth={7}/><circle cx={120} cy={-390} r={28} fill={skin[1]} stroke={INK} strokeWidth={7}/>
      <ellipse cx={0} cy={-390} rx={122} ry={132} fill={skin[1]} stroke={INK} strokeWidth={8}/>
      <ellipse cx={-12} cy={-394} rx={106} ry={124} fill={skin[0]}/>
      {hair==='D'?<g transform="scale(-1 1)"><path d={HAIR_A} fill={hairC} stroke={INK} strokeWidth={8} strokeLinejoin="round"/></g>
        :<path d={Hair} fill={hairC} stroke={INK} strokeWidth={8} strokeLinejoin="round"/>}
      {blush>0&&<g opacity={clamp(blush)*.6}><ellipse cx={-78} cy={-340} rx={28} ry={16} fill="#c8564f"/><ellipse cx={78} cy={-340} rx={28} ry={16} fill="#c8564f"/></g>}
      <Eye sd={-1} id={id} look={look} open={op} lid={lid} swirl={swirl} pup={pup} skin={skin} f={f}/>
      <Eye sd={1} id={id} look={look} open={op} lid={lid} swirl={swirl} pup={pup} skin={skin} f={f}/>
      {[-1,1].map(sd=><line key={sd} x1={sd*52-30} y1={-466-raise} x2={sd*52+30} y2={-466-raise} transform={`rotate(${sd*brow*20} ${sd*52} ${-466-raise})`} stroke={hairC==='#1c1a22'?'#1c1a22':hairC} strokeWidth={11} strokeLinecap="round"/>)}
      <g transform="translate(0 -330)"><Mouth m={mouth} talk={talk}/></g>
      {sweat>0&&[0,1,2].map(k=>{const ph=((f*2.2+k*37)%100)/100;const sxp=(k%2?1:-1)*(100+k*8);
        return <path key={k} transform={`translate(${sxp} ${-470+ph*120}) scale(${.9+.3*clamp(sweat,0,1.4)})`} d="M0 -22 C14 -2 16 10 0 16 C-16 10 -14 -2 0 -22 Z" fill="#bfe6f2" stroke={INK} strokeWidth={4} opacity={Math.pow(1-ph,.6)*clamp(sweat)}/>;})}
    </g>
    {desk&&<Desk bag={bag} pencil={pencil}/>}
    <Arm from={[-100,-215]} p={arms.l} sh={shirt} skin={skin[0]}/><Arm from={[100,-215]} p={arms.r} sh={shirt} skin={skin[0]}/>
  </g>;
};

const Burst=({x,y,r,n=12,rot=0,fill='#efd98a',inner=.55,sw=7})=>{const pts=[];for(let i=0;i<n*2;i++){const a=i*Math.PI/n+rot,rr=i%2?r*inner:r;pts.push(`${x+Math.cos(a)*rr},${y+Math.sin(a)*rr}`);}
  return <polygon points={pts.join(' ')} fill={fill} stroke={INK} strokeWidth={sw} strokeLinejoin="round"/>;};
const Rings=({x,y,tau,n=3,max=700,w=14,color='#f3ecc8',speed=1.5,op=.85,gap=.12})=>tau<0?null:<g>{[...Array(n)].map((_,i)=>{const u=(tau-i*gap)*speed;if(u<0||u>1.2)return null;
  return <circle key={i} cx={x} cy={y} r={u*max} fill="none" stroke={color} strokeWidth={w*(1-u/1.3)} opacity={op*(1-u/1.2)}/>;})}</g>;
const SpeedLines=({a,seed})=>a<=0?null:<g opacity={a}>{[...Array(40)].map((_,i)=>{const ang=i/40*6.283+rnd(i+seed)*.12,r1=420+rnd(i*3+seed)*260,r2=1500;
  return <line key={i} x1={540+Math.cos(ang)*r1} y1={960+Math.sin(ang)*r1} x2={540+Math.cos(ang)*r2} y2={960+Math.sin(ang)*r2} stroke="#fff6d8" strokeWidth={4+rnd(i*7)*10} strokeLinecap="round"/>;})}</g>;
const Mush=({x,y,s,a=1})=><g transform={`translate(${x} ${y}) scale(${s})`} opacity={a}>
  <path d="M-40 0 C-30 -120 -60 -170 -30 -230 L30 -230 C60 -170 30 -120 40 0 Z" fill="#a98462" stroke={INK} strokeWidth={8}/>
  {[0,1].map(p=><g key={p}>{[[-110,-270,80],[110,-270,80],[0,-340,110],[-70,-340,70],[70,-340,70]].map(([cx,cy,r],i)=><circle key={i} cx={cx} cy={cy} r={r} fill="#c79a68" stroke={p?'none':INK} strokeWidth={8}/>)}</g>)}
  <circle cx={-30} cy={-360} r={50} fill="#e0bd8a"/></g>;
const Bulb=({x,y,s,glow})=><g transform={`translate(${x} ${y}) scale(${s})`}>
  <circle r={120*glow} fill="#fff3a6" opacity={.5}/>
  {[...Array(8)].map((_,i)=>{const a=i*Math.PI/4;return <line key={i} x1={Math.cos(a)*90} y1={Math.sin(a)*90} x2={Math.cos(a)*(90+30*glow)} y2={Math.sin(a)*(90+30*glow)} stroke={INK} strokeWidth={7} strokeLinecap="round"/>;})}
  <path d="M-34 40 C-70 0 -64 -62 0 -66 C64 -62 70 0 34 40 Z" fill="#ffe56e" stroke={INK} strokeWidth={7}/>
  <rect x={-26} y={40} width={52} height={34} rx={6} fill="#a9a9b8" stroke={INK} strokeWidth={6}/></g>;
const Excl=({x,y,u})=><g transform={`translate(${x} ${y}) scale(${u})`}><path d="M-14 -50 L14 -50 L8 10 L-8 10 Z" fill="#e2c35a" stroke={INK} strokeWidth={6}/><circle cy={32} r={11} fill="#e2c35a" stroke={INK} strokeWidth={6}/></g>;
const Stars=({x,y,f})=><g>{[0,1,2,3].map(i=>{const a=f*.12+i*1.571;return <Burst key={i} x={x+Math.cos(a)*150} y={y+Math.sin(a)*40} r={22} n={5} inner={.45} fill="#f0dc7c" sw={5} rot={a*2}/>;})}</g>;
const Badge=({x,y,s,f})=><g transform={`translate(${x} ${y}) scale(${s})`}>
  <circle r={150} fill="#ecdfa2" stroke={INK} strokeWidth={9}/>
  {[0,60,120].map((a,i)=><g key={a} transform={`rotate(${a+f*3})`}><ellipse rx={118} ry={42} fill="none" stroke={NAVY} strokeWidth={9}/>
    <circle cx={118*Math.cos(f*.12+i*2)} cy={42*Math.sin(f*.12+i*2)} r={12} fill="#b44c3f" stroke={INK} strokeWidth={5}/></g>)}
  <circle r={26} fill="#b44c3f" stroke={INK} strokeWidth={6}/></g>;
const Wisps=({f,x,y})=><g>{[0,1,2,3].map(i=>{const ph=((f*1.3+i*45)%180)/180;return <circle key={i} cx={x+Math.sin(ph*6+i)*30+(i-1.5)*40} cy={y-ph*320} r={16+ph*26} fill="#a7bb83" stroke={INK} strokeWidth={4} opacity={.55*(1-ph)}/>;})}</g>;
const Fan=({x,f})=><g transform={`translate(${x} 0)`}><line x1={0} y1={-10} x2={0} y2={64} stroke={INK} strokeWidth={8}/>
  <g transform={`translate(0 72) scale(1 .28) rotate(${(f*7)%360})`}>{[0,120,240].map(a=><rect key={a} x={10} y={-16} width={190} height={32} rx={16} transform={`rotate(${a})`} fill="#2c3556" stroke={INK} strokeWidth={8}/>)}<circle r={28} fill="#7a7f96" stroke={INK} strokeWidth={8}/></g></g>;

const Classroom=({f})=><g>
  <rect x={-300} y={-300} width={1680} height={950} fill="#d7cb93"/>
  <rect x={-300} y={-300} width={1680} height={380} fill="#b9ad78" opacity={.5}/>
  <rect x={-300} y={640} width={1680} height={270} fill="#667f60"/>
  <rect x={-300} y={632} width={1680} height={16} fill="#47603f" stroke={INK} strokeWidth={5}/>
  <rect x={-300} y={900} width={1680} height={1500} fill="#6a5744"/>
  {[930,1000,1090,1200,1340,1520,1740].map(y=><line key={y} x1={-300} x2={1380} y1={y} y2={y} stroke="#54432f" strokeWidth={5}/>)}
  <rect x={170} y={120} width={740} height={360} fill="#5b3f2a" stroke={INK} strokeWidth={8}/>
  <rect x={190} y={140} width={700} height={320} fill="#4f6b4e"/>
  <rect x={200} y={478} width={680} height={18} fill={BROWN_D} stroke={INK} strokeWidth={5}/>
  <g stroke="#e8e6d0" strokeWidth={6} fill="none" opacity={.65} strokeLinecap="round">
    <circle cx={300} cy={240} r={42}/><path d="M285 232 v6 M315 232 v6 M284 256 Q300 272 316 256"/>
    <path d="M420 200 l60 -40 l60 40 z"/><path d="M600 190 q30 -40 60 0 t60 0 t60 0"/><path d="M250 380 h120 M410 380 h90 M540 380 h160 M250 420 h200 M490 420 h120"/>
  </g>
  {[-60,940].map(x=><g key={x}><rect x={x} y={140} width={200} height={380} fill="#b9d1d6" stroke={INK} strokeWidth={8}/>
    <path d={`M${x+100} 140 V520 M${x} 330 H${x+200}`} stroke={NAVY} strokeWidth={9}/></g>)}
  <polygon points="140,150 140,520 760,1700 240,1700" fill="#fff2b0" opacity={.09}/>
  <polygon points="940,150 940,520 480,1700 880,1700" fill="#fff2b0" opacity={.07}/>
  <Fan x={300} f={f}/><Fan x={780} f={f+9}/>
</g>;

const A0={id:'A',x:360,y:1400,s:1,skin:['#c79f78','#a9805f'],hair:'A',hairC:'#1c1a22',shirt:'#e6d9a0',shirtD:'#c8b97a',bag:'#26335a'};
const B0={id:'B',x:730,y:1080,s:.85,skin:['#bd9370','#9c7556'],hair:'B',hairC:'#2b2118',shirt:'#86a07f',shirtD:'#6a8465',bag:'#3a4c78'};
const CROWD=[
  {id:'c0',x:120,hair:'C',hairC:'#1c1a22',shirt:'#d8cf9c',shirtD:'#b9ae78',skin:['#c4986f','#a57b59']},
  {id:'c1',x:330,hair:'D',hairC:'#3a2a1c',shirt:'#9fb39a',shirtD:'#7f957a',skin:['#b88c68','#9a7050']},
  {id:'c2',x:525,hair:'A',hairC:'#222029',shirt:'#e1d6a2',shirtD:'#c2b680',skin:['#cfa57f','#b08764']},
  {id:'c3',x:985,hair:'C',hairC:'#2a2118',shirt:'#8fa1b4',shirtD:'#74869a',skin:['#c09872','#a07956']},
].map(c=>({...c,y:790,s:.55,bag:'#2c385e'}));

const Bubble=({cx,cy,sc,children})=>sc<=0?null:<g>
  <g transform={`translate(${cx} ${cy}) scale(${sc})`}>
    {[0,1].map(p=><g key={p}>{[[-130,0,90],[0,-50,110],[130,0,90],[-60,50,80],[70,55,80]].map(([x,y,r],i)=><circle key={i} cx={x} cy={y} r={r} fill="#fbf7e3" stroke={p?'none':INK} strokeWidth={7}/>)}</g>)}
    {children}
  </g>
  <circle cx={cx-45} cy={cy+175*sc} r={24*sc} fill="#fbf7e3" stroke={INK} strokeWidth={6}/><circle cx={cx-80} cy={cy+225*sc} r={14*sc} fill="#fbf7e3" stroke={INK} strokeWidth={5}/>
</g>;

export const Video=()=>{
  const g=useCurrentFrame();
  const fz=ef('freeze');
  const frozenA=g>=fz&&g<fz+18, frozenB=g>=T.total-30;
  const gg=frozenB?T.total-30:(frozenA?fz:g);
  const t=gg/T.fps;
  const k=sceneOf(g), s0=T.scenes[k], s1=T.scenes[k+1]!==undefined?T.scenes[k+1]:T.total;
  const p=clamp((gg-s0)/(s1-s0));
  const S=(n,i=0)=>(gg-ef(n,i))/T.fps;
  const pulse=(n,d,i=0)=>{const s=S(n,i);return s>=0&&s<d?1-s/d:0;};
  const env=T.env[g]||0, lip=clamp(env);
  const gr=Math.max(pulse('gurgle',.8,0),pulse('gurgle',.8,1));

  let A={look:[0,0],open:1,lid:0,brow:0,raise:0,mouth:'flat',talk:0,sweat:0,blush:0,arms:REST,tilt:0,sq:1,dx:0,dy:0,rot:0};
  let B={...A,talk:lip};
  const C=CROWD.map((c,i)=>({look:[Math.sin(t*.6+i)*.2,-.5],open:1,lid:0,brow:0,raise:0,mouth:i%2?'flat':'smile2',talk:0,sweat:0,blush:0,arms:REST,tilt:Math.sin(t*1.3+i)*1.5,sq:1,dx:0,dy:0,rot:0}));
  let Bx=B0.x,By=B0.y,Bs=B0.s;

  if(k===0){
    A.sweat=1;A.brow=.9;A.mouth=p>.78?'awkward':'wobble';A.look=[Math.sin(t*6)*.8,Math.cos(t*4.3)*.5];A.open=1.12;
    A.dx=Math.sin(t*40)*(2+gr*5);A.tilt=Math.sin(t*3)*2;A.sq=1-.035*gr;
    B.mouth='talk';B.look=[-.7,.6];B.tilt=-3;
  }
  if(k===1){
    B.mouth='talk';B.lid=.5;B.brow=-.8;B.look=[-.9,.8];B.tilt=-5;
    A.sweat=1;A.mouth='awkward';A.look=[-.5,.2];A.dx=Math.sin(t*34)*1.8;A.brow=.5;
  }
  if(k===2){
    const bulb=S('bulb')>=0;
    B.mouth='talk';B.brow=.2;B.look=[-.8,-.3];
    if(!bulb){A.open=1.2;A.look=[.3,-.8];A.mouth='wobble';A.sweat=1;A.brow=.8;}
    else{A.lid=.3;A.brow=-.5;A.mouth='awkward';A.sweat=.4;A.look=[0,-.4];}
  }
  if(k===3){
    const rub=Math.sin(t*12)*14;
    A.lid=.35;A.brow=-.6;A.mouth='awkward';A.sweat=.35;A.look=[.2,-.6];A.arms={l:[-30+rub,-75],r:[30-rub,-75]};
    B.mouth='talk';B.brow=.5;B.look=[-.8,-.1];
  }
  const ti=S('impact');
  if(k===4){
    const swp=kf(ti,[-.6,-.5,-.4,.3],[0,1,1,0]);
    A.arms=mixArms(REST,{l:REST.l,r:[265,-100]},swp);
    if(ti<-.3){A.lid=.3;A.brow=-.6;A.mouth='awkward';A.sweat=.4;A.look=[.4,-.3];}
    else{A.open=1.3;A.brow=.9;A.mouth='awkward';A.sweat=1.3;A.look=S('gasp')<0?[.9,.1]:[Math.sin(t*7)*.9,Math.cos(t*5)*.5];A.dx=S('gasp')>=0?Math.sin(t*40)*2:0;}
    B.mouth='talk';B.look=[-.8,.1];B.raise=ti>-.3?10:0;B.open=ti>-.3?1.25:1;B.sweat=S('gasp')>=0?.5:0;
    C.forEach((c,i)=>{const ct=(gg-ef('gasp')-i*3)/60;if(ct>=0){const lx=clamp((360-CROWD[i].x)/300,-1,1)*.9;
      c.look=[lx,.8];c.open=1.25;c.brow=.7;c.sweat=.5;c.mouth=ct<.6?'O':'wobble';c.tilt=(lx>0?1:-1)*-5;}});
  }
  if(k===5){
    const tf=S('fart'),tb=S('boom');
    if(tf<0){A.open=1.3;A.brow=.9;A.mouth='awkward';A.sweat=1.3;A.look=[.6,0];}
    else if(tf<.9){A.open=.05;A.mouth='smile';A.sweat=.3;A.tilt=-6;}
    else{A.lid=.3;A.mouth='wobble';A.sweat=1.4;A.blush=1;A.look=[.8,.1];A.dx=Math.sin(t*34)*2;}
    if(tb<0){B.open=1.25;B.brow=.6;B.mouth='wobble';B.look=[-.6,.5];}
    else{B.dx=kf(tb,[0,.1,1],[0,70,40]);B.rot=kf(tb,[0,.1,1],[0,10,5]);B.open=1.45;B.mouth='O';B.brow=1;B.look=[-.6,.5];B.pup=9;B.sweat=1;B.arms=mixArms(REST,UP,kf(tb,[0,.2],[0,1]));}
    C.forEach((c,i)=>{const lx=clamp((360-CROWD[i].x)/300,-1,1)*.9;c.look=[lx,.8];c.brow=.7;c.sweat=.5;c.open=1.2;c.mouth='wobble';c.tilt=(lx>0?1:-1)*-5;
      if(tb>=0){c.open=1.35;c.mouth='O';c.brow=1;c.arms=mixArms(REST,i%2?UP:NOSE,clamp(tb/.2));c.dx=(lx>0?-1:1)*10*clamp(tb/.2);}});
  }
  const tbm=S('bomb'),tfa=S('faint');
  if(k===6){
    A.mouth='awkward';A.sweat=1;A.blush=1;A.look=[.8,.2];A.lid=.2;
    B.dx=kf(tbm,[0,.1,.6],[40,110,70]);B.rot=kf(tbm,[0,.1,.6],[5,16,10]);B.arms=UP;B.brow=1;B.sweat=1;B.look=[-.6,.5];B.open=1.4;
    B.mouth=(tbm>=0&&tbm<.25)?'O':'talk';B.swirl=tbm>=.5;
    if(tfa>=0){B.tilt=kf(tfa,[0,.6],[0,28]);B.dy=kf(tfa,[0,.7],[0,70]);B.arms=REST;}
    C.forEach((c,i)=>{const lx=clamp((360-CROWD[i].x)/300,-1,1)*.9;c.look=[lx,.8];
      if(tfa>=0){c.mouth='laugh';c.talk=.55+.45*Math.sin(t*18+i*2);c.lid=.55;c.open=.9;c.tilt=Math.sin(t*14+i)*5;}
      else{c.arms=i%2?UP:NOSE;c.mouth='O';c.open=1.3;c.brow=1;c.dx=(lx>0?-1:1)*10;}});
  }
  let Bdesk=true,seatEmpty=false;
  if(k===7){
    const rs=S('run'),ts=(gg-s0)/60,rec=kf(ts,[0,.4],[1,0]);
    A.mouth='awkward';A.sweat=.5;A.blush=1;A.look=[.8,.6];A.lid=.1;
    B.tilt=28*rec;B.dy=70*rec;B.rot=10*rec;B.dx=70;B.mouth='talk';B.look=[-.8,.4];B.sweat=.5;B.swirl=ts<.3;B.open=1.1;
    if(rs>=0){const u=clamp(rs/.55),e=u*u*(3-2*u);seatEmpty=true;
      Bx=800+80*e;By=1080+540*e-140*Math.sin(Math.PI*u);Bs=lerp(.85,1,e);B.dx=0;B.dy=0;B.tilt=0;B.rot=-8*Math.sin(Math.PI*u);B.sq=1+.12*Math.sin(Math.PI*u);
      B.arms=mixArms(REST,UP,.5);B.swirl=false;B.open=1.2;B.look=[.6,.3];Bdesk=S('plop')>=0;
      if(S('plop')>=0){const q=S('plop');B.sq=1-.14*Math.exp(-q*12)*Math.cos(q*30);B.arms=REST;B.mouth='talk';B.look=[-.9,-.2];B.lid=.2;B.sweat=.3;}}
    C.forEach((c,i)=>{c.mouth='laugh';c.talk=.5+.5*Math.sin(t*18+i*2);c.lid=.55;c.open=.9;c.tilt=Math.sin(t*14+i)*5;});
  }
  const tp=S('punch');
  if(k===8){
    Bx=880;By=1620;Bs=1;seatEmpty=true;
    B.mouth='talk';B.lid=.3;B.look=[-.9,-.2];B.sweat=.2;
    C.forEach((c,i)=>{c.mouth='laugh';c.talk=.5+.5*Math.sin(t*18+i*2);c.lid=.55;c.open=.9;c.tilt=Math.sin(t*14+i)*5;});
    if(tp<0){A.mouth='awkward';A.sweat=.6;A.blush=1;A.look=[.8,.6];}
    else{A.lid=.25;A.brow=-.3;A.mouth='smile';A.blush=.6;A.look=[0,-.1];A.sq=1+.02*Math.sin(t*6);}
  }

  // ---- camera
  let cz=1,cx=540,cy=960;
  if(k===0){cz=kf(p,[0,1],[1,1.6]);cx=kf(p,[0,1],[540,380]);cy=kf(p,[0,1],[960,1150]);}
  if(k===1){cz=kf(p,[0,1],[1.4,2.0]);cx=kf(p,[0,1],[600,720]);cy=kf(p,[0,1],[1000,800]);}
  if(k===2){cz=kf(p,[0,1],[1.45,1.6]);cx=kf(p,[0,1],[380,400]);cy=kf(p,[0,1],[1130,1020]);}
  if(k===3){cz=kf(p,[0,1],[1.3,1.5]);cx=kf(p,[0,1],[430,420]);cy=kf(p,[0,1],[980,950]);}
  if(k===4){const tg=S('gasp');
    if(tg<0){cz=kf(p,[0,.5],[1.3,1.45]);cx=470;cy=1250;}
    else{cz=kf(tg,[0,.15,1.6],[1.45,1.0,1.5]);cx=kf(tg,[0,.15,1.6],[470,540,400]);cy=kf(tg,[0,.15,1.6],[1250,960,1150]);}}
  if(k===5){const tb=S('boom');
    if(tb<0){cz=kf(p,[0,1],[1.7,2.1]);cx=380;cy=1100;}
    else{cz=kf(tb,[0,.08,1.8],[2.1,1.0,1.25]);cx=kf(tb,[0,.08,1.8],[380,540,640]);cy=kf(tb,[0,.08,1.8],[1100,960,1000]);}}
  if(k===6){cz=kf(p,[0,.08,1],[1.0,1.55,1.9]);cx=kf(p,[0,.08,1],[540,760,790]);cy=kf(p,[0,.08,1],[960,880,830]);}
  if(k===7){const tr=S('run');cz=kf(tr,[-5,0,.3,1.5],[1.5,1.5,1.0,1.1]);cx=kf(tr,[-5,0,.3,1.5],[780,780,600,620]);cy=kf(tr,[-5,0,.3,1.5],[880,880,1150,1250]);}
  if(k===8){if(tp<0){cz=1.1;cx=500;cy=1150;}else{cz=kf(tp,[0,.1,3],[1.1,2.0,2.35]);cx=kf(tp,[0,.1,3],[500,380,380]);cy=kf(tp,[0,.1,3],[1150,900,930]);}}
  cx+=Math.sin(t*.8)*5;cy+=Math.cos(t*1.1)*4;
  const dec=(n,amp,r)=>{const s=S(n);return s>=0?amp*Math.exp(-s*r):0;};
  const sa=dec('boom',30,5)+dec('fart',5,4)+dec('bomb',24,6)+dec('impact',9,10)+dec('punch',12,8);
  const shx=sa*(rnd(gg*1.7)-.5)*2,shy=sa*(rnd(gg*2.3+9)-.5)*2,shr=sa*(rnd(gg*3.1+4)-.5)*.05;
  const camT=`translate(${540+shx} ${960+shy}) rotate(${shr}) scale(${cz}) translate(${-cx} ${-cy})`;

  // ---- pencil box + pencils
  const pb=(()=>{ if(ti<-.585)return{x:510,y:1335,rot:0};
    if(ti<-.465){const u=(ti+.585)/.12;return{x:510+100*u,y:1335,rot:0};}
    if(ti<0){const q=ti+.465;return{x:610+70*(q/.465),y:1335+.5*G*q*q,rot:540*q};}
    return{x:680+Math.min(ti,.5)*40,y:FLOORY-bounce(ti),rot:251+kf(ti,[0,.5],[0,123])};})();
  const pens=ti>0?[-240,-120,60,200,330].map((v,j)=>{const vy=[520,660,480,720,560][j],tt=Math.min(ti,2*vy/G),h=vy*tt-.5*G*tt*tt;
    return{x:680+v*tt,y:FLOORY-10+j*6-Math.max(0,h),rot:j*70+v*.5*tt};}):[];

  // ---- fx values
  const tf=S('fart'),tbo=S('boom');
  const cloudU=tf>=0?clamp(tf/2.2):0,cloudB=tbo>=0?kf(tbo,[0,.6],[0,1]):0;
  const cloudA=k===5?1:(k===6?1-clamp(tbm/2):0);
  const bHead=[Bx+B.dx,By+B.dy-390*Bs];
  const vOp=k===4?kf(S('gasp'),[0,.6],[.35,.65]):k===5?(tbo<0?.65:kf(tbo,[0,1.5],[.8,.45])):k===6?.45:k===8?kf(tp,[0,.4],[.35,.6]):.35;
  const flash=Math.max(tbo>=0?clamp(1-tbo/.14):0,tbm>=0&&k===6?clamp(1-tbm/.16)*.8:0,tp>=0&&k===8?clamp(1-tp/.12)*.5:0);
  const spd=Math.max(k===5&&tbo>=0?clamp(1-tbo/.7)*.85:0,k===8&&tp>=0?clamp(1-tp/.9)*.8:0,k===7&&S('run')>=0&&S('run')<.55?.5:0);
  const bubU=k===2?pop((gg-s0-14)/60):k===3?1:0;
  const sd=Math.floor(gg/4);
  const bFront=(k===7&&S('run')>=0)||k===8;
  const BoyB=<Boy {...B0} {...B} x={Bx} y={By} s={Bs} desk={Bdesk} pencil f={gg}/>;

  return <AbsoluteFill style={{background:'#101018'}}>
    <svg width={T.w} height={T.h} viewBox={`0 0 ${T.w} ${T.h}`}>
      <defs>
        <filter id="boil" x="0" y="0" width="100%" height="100%"><feTurbulence type="fractalNoise" baseFrequency="0.014" numOctaves="2" seed={sd} result="n"/><feDisplacementMap in="SourceGraphic" in2="n" scale="7" xChannelSelector="R" yChannelSelector="G"/></filter>
        <radialGradient id="vg" cx="50%" cy="50%" r="75%"><stop offset="45%" stopColor="#080b1c" stopOpacity="0"/><stop offset="100%" stopColor="#080b1c" stopOpacity="1"/></radialGradient>
      </defs>
      <g filter="url(#boil)"><g transform={camT}>
        <Classroom f={gg}/>
        {CROWD.map((c,i)=><Boy key={c.id} {...c} {...C[i]} pencil f={gg}/>)}
        {k>=4&&k<=5&&S('gasp')>=0&&CROWD.map((c,i)=><Excl key={i} x={c.x} y={440-(i%2)*10} u={pop(S('gasp')-i*.05)*.8}/>)}
        {k===8&&tp>=0&&<Mush x={360} y={1250} s={1.5*pop(tp)} a={.95}/>}
        {!bFront&&BoyB}
        {seatEmpty&&<g transform={`translate(${B0.x+70} ${B0.y}) scale(${B0.s})`}><Desk bag={B0.bag} pencil/></g>}
        <Boy {...A0} {...A} desk f={gg}/>
        <PBox x={pb.x} y={pb.y} rot={pb.rot}/>
        {pens.map((q,i)=><Pencil key={i} {...q}/>)}
        {bFront&&BoyB}
        {cloudA>0&&cloudU>0&&<g opacity={.8*cloudA}>{[...Array(8)].map((_,j)=>{const bs=1+cloudB*.8;
          return <circle key={j} cx={360+(j-3.5)*70*(1+cloudB*.9)} cy={1560-cloudU*200-Math.abs(j-3.5)*10} r={(50+(j%3)*18)*(.4+cloudU*.9)*bs} fill={j%2?'#a7bb83':'#93a874'} stroke={INK} strokeWidth={5}/>;})}</g>}
        {k>=6&&<Wisps f={gg} x={360} y={1560}/>}
        {k===0&&<><Rings x={360} y={1500} tau={S('gurgle',0)} n={2} max={240} w={9} color="#cfd8a8"/><Rings x={360} y={1500} tau={S('gurgle',1)} n={2} max={240} w={9} color="#cfd8a8"/></>}
        <Rings x={600} y={1785} tau={k===4?ti:-1} n={2} max={380} w={12}/>
        <Rings x={360} y={1500} tau={k===5?tf:-1} n={2} max={420} w={12} color="#c9d8a0"/>
        {k===5&&tbo>=0&&<><Rings x={360} y={1480} tau={tbo} n={4} max={1100} w={22}/><Burst x={360} y={1480} r={kf(tbo,[0,.12,.5],[60,420,0])} rot={tbo*2}/></>}
        {k===6&&tbm>=0&&<><Rings x={bHead[0]} y={bHead[1]} tau={tbm} n={4} max={900} w={20}/><Burst x={bHead[0]} y={bHead[1]+40} r={kf(tbm,[0,.1,.55],[80,520,0])} fill="#e3b66e" rot={tbm*2}/>
          <Mush x={700} y={1050} s={kf(tbm,[0,1.8],[.1,1.5])} a={1-clamp((tbm-1.8)/1.2)}/></>}
        {k===6&&tbm>=.6&&<Stars x={bHead[0]} y={bHead[1]-170*Bs} f={gg}/>}
        {k===6&&<Rings x={bHead[0]} y={bHead[1]} tau={S('ring')} n={2} max={260} w={7} color="#fbf7e3" speed={.8}/>}
        {k===8&&tp>=0&&<g><Badge x={400} y={640} s={pop(tp)*.9} f={gg}/><Burst x={190} y={1010} r={26*pop(S('sparkle')+.3)} n={4} inner={.35} fill="#f6e9a0" sw={5}/><Burst x={560} y={950} r={30*pop(S('sparkle')+.3)} n={4} inner={.35} fill="#f6e9a0" sw={5}/></g>}
        {bubU>0&&<Bubble cx={440} cy={640} sc={bubU}>
          {k===2&&(S('bulb')<0?<path d={SP} transform={`rotate(${gg*6}) scale(1.1)`} fill="none" stroke={INK} strokeWidth={6}/>:<Bulb x={0} y={0} s={pop(S('bulb'))*.9} glow={.7+.3*Math.sin(t*14)}/>)}
          {k===3&&<g>
            <line x1={-150} y1={78} x2={150} y2={78} stroke={INK} strokeWidth={6} strokeLinecap="round"/>
            <rect x={-170} y={-8} width={120} height={14} fill={BROWN_L} stroke={INK} strokeWidth={5}/>
            {(()=>{const u=clamp(S('simdrop')/.35);const x=S('simdrop')<0?-110:lerp(-110,-70,u),y=S('simdrop')<0?-32:lerp(-32,56,u*u);return <PBox x={x} y={y} rot={u*200+(u>=1?14:0)} s={.6}/>;})()}
            {S('simimpact')>=0&&<Burst x={-70} y={50} r={kf(S('simimpact'),[0,.1,.5],[10,60,0])} sw={5}/>}
            {S('puff')>=0&&<g transform={`translate(95 20) scale(${pop(S('puff'))*(1-kf(S('cover'),[0,.25],[0,1]))})`}>{[[-18,0,22],[14,-8,26],[30,10,18],[0,14,20]].map(([x,y,r],i)=><circle key={i} cx={x} cy={y} r={r} fill="#a7bb83" stroke={INK} strokeWidth={5}/>)}</g>}
            {S('cover')>=0&&<><Burst x={40} y={0} r={pop(S('cover'))*150} n={10} sw={6}/><Rings x={40} y={0} tau={S('cover')} n={2} max={210} w={8} color="#f0dc82"/></>}
          </g>}
        </Bubble>}
      </g></g>
      <rect width={T.w} height={T.h} fill="url(#vg)" opacity={vOp}/>
      <rect width={T.w} height={T.h} fill="#8aa05a" opacity={k===5&&tf>=0?.1*clamp(tf/.8):0}/>
      <SpeedLines a={spd} seed={Math.floor(gg/2)}/>
      <rect width={T.w} height={T.h} fill="#fff8e0" opacity={flash}/>
    </svg>
  </AbsoluteFill>;
};
'''

# ----------------------------------------------------------------------------- main
def run(cmd, cwd=None):
    r = subprocess.run(cmd, cwd=cwd)
    if r.returncode != 0:
        sys.exit(f"\nCommand failed: {' '.join(map(str, cmd))}")

def main():
    global np
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if not AUDIO.exists():
        sys.exit(f"Audio not found: {AUDIO}")
    t_start = time.time()

    step(1, "Checking tools (python packages, node, npm)")
    ensure("numpy"); ensure("imageio-ffmpeg", "imageio_ffmpeg")
    import numpy as np_
    np = np_
    import imageio_ffmpeg
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    node, npm = shutil.which("node"), shutil.which("npm")
    if not node or not npm:
        sys.exit("Node.js not found. Install Node 18+ from https://nodejs.org then run again.")
    print(f"    ffmpeg: {ffmpeg}\n    node: {node}")

    step(2, "Analysing narration (loudness per frame, pauses, scene cuts, sync events)")
    narr = decode(ffmpeg, AUDIO)
    tl, narr_padded, nfr = build_timeline(narr)
    dur = len(narr) / SR
    print(f"    narration {dur:.2f}s -> video {tl['total']} frames = {tl['total']/FPS:.2f}s @ {FPS}fps")
    for i, s in enumerate(tl["scenes"]):
        print(f"    scene {i+1}: starts {s/FPS:6.2f}s (frame {s})")
    print(f"    {len(tl['events'])} sync events placed on exact spoken-word frames")

    step(3, "Synthesising sound effects + mixing (voice loudest, effects/room tone lower)")
    wav = mix_audio(tl, narr_padded, nfr)
    print(f"    wrote {wav.name}  ({tl['total']*SPF} samples = exactly {tl['total']} frames)")

    step(4, "Writing Remotion project")
    proj = OUT_DIR / "remotion_project"
    (proj / "src").mkdir(parents=True, exist_ok=True)
    files = {"package.json": PKG, "render.mjs": RENDER_MJS, "src/index.jsx": INDEX_JSX,
             "src/Root.jsx": ROOT_JSX, "src/Video.jsx": VIDEO_JSX,
             "src/timeline.json": json.dumps(make_json_safe(tl), separators=(",", ":"))}
    for name, txt in files.items():
        pf = proj / name
        if not pf.exists() and name == "package.json" or name != "package.json":
            pf.write_text(txt, encoding="utf-8")
    renders = OUT_DIR / "renders"
    renders.mkdir(exist_ok=True)
    sig = hashlib.sha1("".join(files[n] for n in sorted(files)).encode("utf-8")).hexdigest()
    sigf = renders / ".signature"
    if "--reset" in sys.argv or (sigf.exists() and sigf.read_text() != sig):
        print("    project/audio changed (or --reset): clearing old chunks")
        for f in renders.glob("chunk_*.mp4*"): f.unlink()
    sigf.write_text(sig)
    print(f"    project: {proj}")

    step(5, "Installing Remotion (first run only)")
    if not (proj / "node_modules" / "@remotion" / "renderer").exists():
        run([npm, "install", "--save-exact", "remotion", "@remotion/bundler", "@remotion/renderer", "react", "react-dom"], cwd=proj)
    else:
        print("    already installed")

    step(6, "Rendering 1080x1920 @ 60fps in saved chunks (safe to stop with Ctrl+C and re-run)")
    run([node, "render.mjs", str(renders), str(CHUNK)], cwd=proj)

    step(7, "Joining chunks and muxing the synced audio")
    chunks = sorted(renders.glob("chunk_*.mp4"))
    need = -(-tl["total"] // CHUNK)
    if len(chunks) != need:
        sys.exit(f"Expected {need} chunks, found {len(chunks)}. Re-run to continue.")
    lst = OUT_DIR / "concat.txt"
    lst.write_text("".join(f"file '{c.as_posix()}'\n" for c in chunks), encoding="utf-8")
    silent = OUT_DIR / "video_silent.mp4"
    run([ffmpeg, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(silent)])
    run([ffmpeg, "-y", "-v", "error", "-i", str(silent), "-i", str(wav), "-map", "0:v", "-map", "1:a",
         "-c:v", "copy", "-c:a", "aac", "-b:a", "256k", "-ar", "48000", "-movflags", "+faststart", str(FINAL)])
    print(f"\nDONE in {(time.time()-t_start)/60:.1f} min  ->  {FINAL}")

if __name__ == "__main__":
    main()
