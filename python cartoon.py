# -*- coding: utf-8 -*-
"""
make_cartoon.py  -  Remotion 2D PODCAST cartoon (1080x1920, 60 fps) driven 100% by Elevenlabs.mp3

    pip install numpy
    (Node.js 18+ and npm must be installed; everything else is installed automatically)

    python make_cartoon.py                 # full run / resume
    python make_cartoon.py --analyze-only  # print the audio -> scene sync table and stop
    python make_cartoon.py --fresh         # wipe saved renders and start over
    python make_cartoon.py --chunk 480 --concurrency 4

Format
  Podcast studio: the narrator (young guy, ~22) tells his story to Russel bhai (30-35, beard, full hair).
  Story scenes play as flashbacks with Russel's live reaction in a corner bubble.

Pipeline
  1 preflight + Remotion project files   4 sound design + voice-priority mix
  2 npm install (once)                   5 chunked render (resumable)
  3 audio analysis -> scene/shot sync    6 concat + mux  -> final_video.mp4
"""
import os, sys, re, json, math, time, shutil, struct, zlib, wave, hashlib, subprocess, argparse, glob
from pathlib import Path

try:
    import numpy as np
except ImportError:
    sys.exit("numpy missing.  Run:  pip install numpy")

# ----------------------------------------------------------------------------- config
OUT = Path(os.environ.get("CND_DIR", r"C:\Users\laptop villa\Documents\cnd"))
AUDIO = OUT / "Elevenlabs.mp3"
PROJ = OUT / "remotion_project"
RENDERS = OUT / "renders"
WORK = OUT / "work"
FINAL = OUT / "final_video.mp4"
FPS, W, H, SR = 60, 1080, 1920, 48000
TAIL = 0.9            # seconds of picture after the last spoken word
MINSCENE = 1.8        # seconds

STORY = [
    "কাহিনিটা অনেক মর্মান্তিক। প্রায় ২ বছর আগে, বন্ধুদের চক্করে পড়ে অনলাইনে একটা গার্লফ্রেন্ড বানাইছিলাম। বিশ্বাস করেন রাসেল ভাই, আগে বুঝলে জীবনে এই কাম আর করতাম না।",
    "প্রথম প্রথম সব ঠিকই চলতেছিল। রাত ২টা পর্যন্ত টেক্সটিং, সারাদিন কথা বলা—এইভাবেই চলতেছিল সবকিছু।",
    "কিন্তু আস্তে আস্তে আমার ধৈর্য হারায় ফেলতেছিলাম। কারণ, ওই মেয়েকে যতবার ভিডিও কল দিতে বলতাম, ততবারই বলত, “এখন না, পরে। আম্মু সামনে, আব্বু সামনে।”",
    "একদিন অনেক রাগের মাথায় ওকে বলেই ফেললাম, “তুমি যদি আজকে আমার ভিডিও কল না ধরো, তাহলে আমি বিষ খাব!”",
    "জানি, একটু বেশি বলে ফেলছিলাম। কিন্তু আমি জানতাম, আমার কচু গাছের সঙ্গে ফাঁসি দেওয়ার মতোও সাহস নাই!",
    "দিন শেষে সেই সময়টা চলেই আসল। আমি আর অপেক্ষা করতে পারতেছিলাম না। কল দিতেই ও ধরে ফেলল।",
    "স্ক্রিনে তাকায় দেখি, সত্যিই একটা সুন্দরী মেয়ে! আমরা প্রায় ১০-১৫ মিনিট কথা বললাম। কথা বলতে বলতে ও আমাকে বলল, “আজকে আমার বাসা ফাঁকা আছে। তুমি চাইলে আসতে পারিস।”",
    "আমি যে কেমন মানুষ, নিজেকে আর আটকায় রাখতে পারলাম না। ওর বাসায় চলে গেলাম।",
    "বাসায় যাওয়ার পর আমরা একটা রুমে গেলাম। বিশ্বাস করেন রাসেল ভাই, আমার মনে তখন যে কত ফুর্তি চলতেছিল, সেটা বলে বোঝাতে পারব না!",
    "কিন্তু আমার সেই আনন্দ বেশিক্ষণ টিকল না। হঠাৎ রুমে ঢুকল তিনজন বডিবিল্ডার টাইপের লোক। ঢুকেই এমন মারধর শুরু করল যে আমার একটা পা অবশ হয়ে গেল!",
    "বিশ্বাস করেন রাসেল ভাই, আমার মনে হয় আমি আমার তিন নম্বর পা দিয়েই হাসপাতালে গেছিলাম!",
    "সেই ঘটনার পর থেকে জীবনে আর কখনো অনলাইন ডেটিং করি নাই। নিজের সর্বনাশ করে ফেলব, তাও আর এইসবের দিকে যাব না!",
    "শিক্ষা: মেয়েদের পেছনে টাকা ওড়ানোর আগে এবং অনলাইনে কাউকে বিশ্বাস করার আগে, আমার পুন মারা খাওয়ার কথা মনে রাখবেন, গাইজ!",
]
NS = len(STORY)
# nominal shot boundaries per scene (fractions); snapped to real pauses in the voice
SHOTS = [[0, .38, .72, 1], [0, .4, .75, 1], [0, .3, .65, 1], [0, .55, 1], [0, .5, 1], [0, .4, 1], [0, .33, .62, 1],
         [0, .5, 1], [0, .55, 1], [0, .28, .5, .82, 1], [0, .5, 1], [0, .5, 1], [0, .5, 1]]
AMB = ['room', 'romance', 'night', 'night', 'room', 'night', 'night', 'street', 'romance', 'tense', 'hospital', 'room', 'room']
RIPPLE_SCENES = {11}      # scenes entered with the flashback/present ripple instead of the swipe
# (scene, shot, offset_seconds | 'NN%' | negative = from shot end, sfx)   /   ('loop', scene, shot, start, period, sfx)
EVS = [
    (0, 1, 0.0, 'ripple'), (0, 1, 1.3, 'boing'), (0, 2, 0.0, 'whoosh'), (0, 2, '45%', 'sadtrom'),
    (1, 0, 0.3, 'heart'), (1, 0, 1.6, 'heart'), (1, 1, 0.3, 'ping'), (1, 1, 0.9, 'heart'), (1, 1, 1.5, 'ping'),
    (1, 1, 2.7, 'ping'), (1, 2, 0.0, 'whoosh'), ('loop', 1, 2, 0.2, 0.25, 'tick'),
    ('loop', 2, 0, 0.3, 0.28, 'tap'), (2, 1, 0.2, 'buzz'), (2, 1, '35%', 'buzz'), (2, 1, '70%', 'buzz'),
    (2, 2, 0.0, 'stinger'),
    ('loop', 3, 0, 0.0, 0.14, 'tap'), (3, 0, '78%', 'whoosh'), (3, 1, 0.0, 'stinger'), (3, 1, '40%', 'gulp'),
    (4, 0, '35%', 'gulp'), (4, 0, '70%', 'cluck'), (4, 0, '82%', 'cluck'), (4, 1, 0.3, 'sadtrom'),
    ('loop', 5, 0, 0.131, 0.262, 'step'), ('loop', 5, 1, 0.0, 1.6, 'ring'), (5, 1, -0.7, 'pickup'), (5, 1, -0.45, 'sparkle'),
    (6, 0, 0.0, 'sparkle'), (6, 0, 0.5, 'boing'), (6, 1, 0.0, 'whoosh'), ('loop', 6, 1, 0.2, 0.5, 'tick'), (6, 2, 0.0, 'stinger'),
    (7, 0, 0.0, 'whoosh'), ('loop', 7, 0, 0.21, 0.42, 'step'), (7, 0, '50%', 'bell'), (7, 1, 0.0, 'whoosh'),
    (7, 1, -1.0, 'knock'), (7, 1, -0.6, 'creak'),
    (8, 0, 0.2, 'sparkle'), (8, 0, 0.9, 'heart'), (8, 0, 1.4, 'heart'), (8, 1, 0.0, 'whoosh'), ('loop', 8, 1, 0.2, 0.9, 'heartbeat'),
    (9, 0, 0.0, 'slam'), (9, 1, 0.0, 'stinger'), (9, 2, 0.0, 'whoosh'), (9, 3, 0.1, 'bonk'), (9, 3, 0.7, 'sadtrom'),
    (10, 0, '55%', 'ding'), ('loop', 10, 0, 0.3, 0.6, 'step'), ('loop', 10, 1, 0.0, 0.9, 'beep'), (10, 1, 0.0, 'whoosh'),
    (11, 1, 0.0, 'scratch'), (11, 1, '50%', 'stamp'),
    (12, 0, 0.0, 'whoosh'), (12, 0, '60%', 'ding'), (12, 1, 0.0, 'whoosh'), (12, 1, '35%', 'boing'), (12, 1, -0.8, 'sparkle'),
]
PRE = {'ripple': 0.14}
VOL = dict(ping=.5, heart=.3, tick=.25, tap=.35, buzz=.4, boing=.5, stinger=.5, gulp=.4, sadtrom=.35, ring=.35, pickup=.4,
           sparkle=.3, whoosh=.45, swipe=.5, ripple=.45, step=.4, bell=.3, knock=.5, creak=.25, heartbeat=.55, slam=.8,
           hit=.7, bonk=.55, ding=.4, beep=.3, stamp=.6, scratch=.35, cluck=.35)

# ----------------------------------------------------------------------------- console helpers
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
T0 = time.time()


def stage(n, name):
    print(f"\n[{n}/6] {name}   (+{time.time() - T0:5.0f}s)", flush=True)


def bar(done, total, width=32):
    r = 0 if total <= 0 else min(1.0, done / total)
    k = int(r * width)
    return "[" + "#" * k + "-" * (width - k) + f"] {r * 100:5.1f}%"


def hms(s):
    s = int(max(0, s))
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def run(cmd, cwd=None, quiet=True):
    r = subprocess.run([str(c) for c in cmd], cwd=cwd, capture_output=quiet, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        sys.exit(f"\nCommand failed: {' '.join(str(c) for c in cmd)}\n{(r.stdout or '')[-1500:]}\n{(r.stderr or '')[-2500:]}")
    return r


# ----------------------------------------------------------------------------- Remotion project sources
ROOT_TSX = r'''// @ts-nocheck
import React from 'react';
import {Composition} from 'remotion';
import {Main} from './Main';
import D from './data.json';
export const Root = () => <Composition id="Main" component={Main} durationInFrames={D.total} fps={D.fps} width={1080} height={1920} />;
'''

INDEX_TS = r'''import {registerRoot} from 'remotion';
import {Root} from './Root';
registerRoot(Root);
'''

RENDER_CJS = r'''const path = require('path');
const fs = require('fs');
const os = require('os');
const {bundle} = require('@remotion/bundler');
const {renderMedia, selectComposition, ensureBrowser} = require('@remotion/renderer');
const say = (o) => console.log('@@' + JSON.stringify(o));
(async () => {
  const [outDir, chunkS, totalS, concS] = process.argv.slice(2);
  const chunk = parseInt(chunkS, 10), total = parseInt(totalS, 10);
  const conc = parseInt(concS, 10) || Math.max(2, Math.floor(os.cpus().length * 0.6));
  try { await ensureBrowser(); } catch (e) {}
  say({type: 'bundling'});
  const serveUrl = await bundle({entryPoint: path.join(__dirname, 'src', 'index.ts'), publicDir: path.join(__dirname, 'public'), onProgress: () => {}});
  const comp = await selectComposition({serveUrl, id: 'Main', inputProps: {}});
  const n = Math.ceil(total / chunk);
  for (let i = 0; i < n; i++) {
    const a = i * chunk, b = Math.min(total - 1, a + chunk - 1), frames = b - a + 1;
    const fin = path.join(outDir, 'chunk_' + String(i).padStart(4, '0') + '.mp4');
    if (fs.existsSync(fin)) { say({type: 'skip', i, n, frames}); continue; }
    const part = fin.replace('.mp4', '.part.mp4');
    if (fs.existsSync(part)) fs.unlinkSync(part);
    await renderMedia({
      composition: comp, serveUrl, codec: 'h264', outputLocation: part, frameRange: [a, b], crf: 15,
      pixelFormat: 'yuv420p', imageFormat: 'jpeg', jpegQuality: 96, muted: true, concurrency: conc,
      timeoutInMilliseconds: 240000, onProgress: (p) => say({type: 'p', i, n, done: p.renderedFrames, frames}),
    });
    fs.renameSync(part, fin);
    say({type: 'done', i, n, frames});
  }
  say({type: 'finished'});
})().catch((e) => { console.error(e && e.stack ? e.stack : e); process.exit(1); });
'''

MAIN_TSX = r'''// @ts-nocheck
import React from 'react';
import {AbsoluteFill, useCurrentFrame, staticFile} from 'remotion';
import D from './data.json';

const W = 1080, H = 1920, BX = -400, BW = 1900;
const C = {navy: '#16233f', navyD: '#0b1226', brown: '#6b4f3a', brownD: '#3e2c1f', grey: '#3a3d45', greyL: '#8a8f98', yellow: '#f3e3a3', yellowD: '#cdb978', ink: '#15121a', white: '#efeadb', red: '#b5493f'};
const clamp = (x, a = 0, b = 1) => Math.min(b, Math.max(a, x));
const ease = (x) => { x = clamp(x); return x * x * (3 - 2 * x); };
const lerp = (a, b, t) => a + (b - a) * t;
const rnd = (n) => { const x = Math.sin(n * 127.1 + 311.7) * 43758.5453; return x - Math.floor(x); };
const hex = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));
const mixC = (a, b, t) => { const A = hex(a), B = hex(b); return 'rgb(' + A.map((v, i) => Math.round(v + (B[i] - v) * t)).join(',') + ')'; };
const AMP = D.amp, SC = D.scenes;
const ampAt = (f) => AMP[clamp(Math.round(f), 0, AMP.length - 1)] || 0;
const walkPh = (sf, per) => sf / 60 * Math.PI / per;

// ---------------------------------------------------------------- events (shared with the audio mixer)
const EV = {};
D.events.forEach((e) => { (EV[e.t] = EV[e.t] || []).push(e.f); });
Object.keys(EV).forEach((k) => EV[k].sort((a, b) => a - b));
const since = (t, f) => { const a = EV[t]; if (!a) return 9999; let r = 9999; for (let i = 0; i < a.length; i++) { if (a[i] <= f) r = f - a[i]; else break; } return r; };
const lastEv = (t, f) => { const s = since(t, f); return s >= 9999 ? -9999 : f - s; };
const countEv = (t, f) => { const a = EV[t]; if (!a) return 0; let n = 0; for (let i = 0; i < a.length; i++) { if (a[i] <= f) n++; else break; } return n; };
const SHAKES = [['hit', 26, 5], ['slam', 46, 9], ['stinger', 14, 6], ['knock', 8, 4], ['stamp', 22, 6], ['bonk', 14, 5]];
const shake = (f) => {
  let a = 0;
  for (const [t, m, k] of SHAKES) { const s = since(t, f); if (s < 45) a += m * Math.exp(-s / k); }
  return [(rnd(f * 1.3) - .5) * 2 * a, (rnd(f * 2.1 + 9) - .5) * 2 * a, (rnd(f * 3.7) - .5) * a * .05];
};

// ---------------------------------------------------------------- expressions
const EX0 = {ba: 0, bh: 0, eo: 1, mc: .2, mw: 1, bl: 0, sw: 0, ps: 1, mo: 0, vein: 0, tear: 0, steam: 0};
const EXD = {
  neutral: {}, excited: {ba: -8, bh: -10, eo: 1.25, mc: 1, mw: 1.25, bl: .3, ps: 1.15},
  affection: {ba: -10, bh: -4, eo: .85, mc: .85, bl: 1, ps: 1.3}, suspicion: {ba: 16, bh: 3, eo: .5, mc: -.1, mw: .7, ps: .8},
  frustration: {ba: 24, bh: 6, eo: .8, mc: -.7, ps: .8, vein: 1}, angry: {ba: 32, bh: 9, eo: .85, mc: -.95, mw: 1.25, ps: .75, vein: 1, steam: 1},
  nervous: {ba: -14, bh: -6, eo: 1.1, mc: -.25, mw: .8, sw: 1, ps: .7}, shock: {ba: -12, bh: -20, eo: 1.5, mc: -.2, mw: .5, sw: 1, ps: .4, mo: .75},
  regret: {ba: -22, bh: -4, eo: .7, mc: -1, mw: 1.2, ps: 1.1, tear: 1}, smug: {ba: 10, bh: -2, eo: .62, mc: .75, mw: .95},
  awe: {ba: -10, bh: -14, eo: 1.3, mc: .5, ps: 1.2, mo: .5, bl: .4}, sad: {ba: -18, bh: -2, eo: .8, mc: -.8, mw: .9},
  laugh: {ba: -8, bh: -8, eo: .42, mc: 1, mw: 1.3, bl: .6, ps: 1},
};
const EXP = {}; Object.keys(EXD).forEach((k) => { EXP[k] = {...EX0, ...EXD[k]}; });
const mixE = (a, b, k) => { const o = {}; for (const key in a) o[key] = a[key] + (b[key] - a[key]) * k; return o; };

// ---------------------------------------------------------------- characters
// hero = the narrator two years ago, nar = the same guy on the podcast (young, ~22), rus = Russel bhai (30-35, full hair, short beard)
const KD = {
  hero: {sk: '#c8997b', top: '#16233f', pants: '#3b3f48', shoe: '#2b2624', hair: 'messy', hc: '#17141a', b: 1, hd: 1, beard: 0, specs: 0},
  nar: {sk: '#c8997b', top: '#6b4f3a', pants: '#2f3239', shoe: '#2b2624', hair: 'messy', hc: '#17141a', b: 1, hd: 1, beard: 0, specs: 0},
  rus: {sk: '#bf9072', top: '#3f4f63', pants: '#2c3038', shoe: '#2b2624', hair: 'side', hc: '#17141a', b: 1.12, hd: 1.03, beard: 3, specs: 0, lines: 1},
  girl: {sk: '#dcb698', top: '#a64b6a', pants: '#2a3350', shoe: '#5a4636', hair: 'long', hc: '#1b1319', b: .86, hd: 1, beard: 0, specs: 0, fem: 1},
  fa: {sk: '#bf9072', top: '#7a5a3f', pants: '#2c3038', shoe: '#2b2624', hair: 'curly', hc: '#1d1a1f', b: 1.05, hd: 1, beard: 0, specs: 0},
  fb: {sk: '#d0a283', top: '#5e6470', pants: '#1f2a44', shoe: '#2b2624', hair: 'crop', hc: '#201c22', b: .95, hd: 1, beard: 0, specs: 0},
  dad: {sk: '#c09373', top: '#5e6470', pants: '#2c3038', shoe: '#2b2624', hair: 'crop', hc: '#1d1a1f', b: 1.1, hd: 1, beard: 1, specs: 0},
  bb1: {sk: '#b88567', top: '#2d3038', pants: '#262a33', shoe: '#1b1a1f', hair: 'bald', hc: '#000', b: 1.75, hd: .78, beard: 2, specs: 0, tank: 1},
  bb2: {sk: '#a9795c', top: '#6b4f3a', pants: '#2b2f3a', shoe: '#1b1a1f', hair: 'crop', hc: '#111', b: 1.7, hd: .8, beard: 1, specs: 0, tank: 1},
  bb3: {sk: '#c19272', top: '#16233f', pants: '#262a33', shoe: '#1b1a1f', hair: 'crop', hc: '#0d0d10', b: 1.85, hd: .76, beard: 2, specs: 0, tank: 1},
};
const STAR = (() => { let s = ''; for (let i = 0; i < 10; i++) { const r = i % 2 ? 6 : 15, a = -Math.PI / 2 + i * Math.PI / 5; s += Math.cos(a) * r + ',' + Math.sin(a) * r + ' '; } return s; })();
const HEART = 'M0 7 C-17 -5 -17 -20 -7 -20 C-3 -20 0 -16 0 -13 C0 -16 3 -20 7 -20 C17 -20 17 -5 0 7Z';
const burst = (r1, r2, n, rot = 0) => { let s = ''; for (let i = 0; i < n * 2; i++) { const r = i % 2 ? r2 : r1, a = rot + i * Math.PI / n; s += Math.cos(a) * r + ',' + Math.sin(a) * r + ' '; } return s; };
const Limb = ({a, b, w, col}) => (<g><line x1={a[0]} y1={a[1]} x2={b[0]} y2={b[1]} stroke={C.ink} strokeWidth={w + 10} strokeLinecap="round" /><line x1={a[0]} y1={a[1]} x2={b[0]} y2={b[1]} stroke={col} strokeWidth={w} strokeLinecap="round" /></g>);

const hairFront = (st, col) => {
  const P = {fill: col, stroke: C.ink, strokeWidth: 8, strokeLinejoin: 'round'};
  if (st === 'messy') return (<g><path d="M-80 -8 C-96 -96 -46 -126 0 -122 C52 -126 96 -92 80 -8 C74 -46 44 -70 12 -62 C-8 -82 -52 -66 -80 -8Z" {...P} /><path d="M-52 -96 L-70 -128 L-34 -108Z M-6 -116 L-4 -150 L22 -114Z M40 -104 L66 -130 L66 -92Z" {...P} /></g>);
  if (st === 'side') return (<g><path d="M-80 -10 C-96 -104 -30 -134 24 -130 C78 -126 100 -88 80 -10 C72 -50 44 -72 6 -68 C-28 -66 -60 -48 -80 -10Z" {...P} /><path d="M6 -68 C-6 -90 -30 -110 -50 -116" stroke={C.ink} strokeWidth="4" fill="none" strokeLinecap="round" /><path d="M-30 -112 C0 -124 40 -120 62 -100" stroke="#4a4552" strokeWidth="5" fill="none" strokeLinecap="round" opacity=".6" /></g>);
  if (st === 'long') return (<g>
    <path d="M-80 -8 C-94 -102 94 -102 80 -8 C72 -42 50 -68 6 -78 C-36 -68 -64 -42 -80 -8Z" {...P} />
    <path d="M-80 -8 C-90 30 -84 70 -68 98 C-74 56 -70 20 -62 -10Z" {...P} /><path d="M80 -8 C90 30 84 70 68 98 C74 56 70 20 62 -10Z" {...P} /><g><path d="M-66 80 Q-98 150 -82 224 Q-74 280 -88 322" stroke={C.ink} strokeWidth="44" fill="none" strokeLinecap="round" /><path d="M-66 80 Q-98 150 -82 224 Q-74 280 -88 322" stroke={col} strokeWidth="32" fill="none" strokeLinecap="round" />{[[-80, 120], [-88, 164], [-86, 208], [-80, 252], [-84, 296]].map(([bx, by], i) => <path key={i} d={'M' + (bx - 15) + ' ' + (by - 8) + ' L' + (bx + 15) + ' ' + (by + 8)} stroke={C.ink} strokeWidth="4" strokeLinecap="round" />)}<circle cx="-88" cy="326" r="14" fill="#d96a85" stroke={C.ink} strokeWidth="4" /></g>
    <path d="M6 -78 C-14 -60 -30 -40 -44 -20" stroke="#4a3a44" strokeWidth="4" fill="none" strokeLinecap="round" opacity=".7" />
    <g transform="translate(-54 -64)"><g fill="#d96a85" stroke={C.ink} strokeWidth="4">{[0, 72, 144, 216, 288].map((a) => <circle key={a} cx={Math.cos(a * Math.PI / 180) * 12} cy={Math.sin(a * Math.PI / 180) * 12} r="10" />)}</g><circle r="7" fill={C.yellow} stroke={C.ink} strokeWidth="3" /></g></g>);
  if (st === 'crop') return <path d="M-79 -20 C-84 -96 84 -96 79 -20 C62 -50 -62 -50 -79 -20Z" {...P} />;
  if (st === 'curly') return (<g {...P}>{[-60, -30, 0, 30, 60].map((x, i) => <circle key={i} cx={x} cy={-72 + Math.abs(x) * .35} r={30} />)}<path d="M-78 -18 C-70 -60 70 -60 78 -18 C60 -44 -60 -44 -78 -18Z" /></g>);
  return null;
};

const Char = (p) => {
  const {k = 'hero', x = 0, y = 0, s = 1, flip = false, ex = 'neutral', ex2 = null, ek = 0, mo = 0, look = [0, 0], f = 0, armL = [8, 6], armR = [8, 6],
    walk = null, lean = 0, sit = false, crutch = false, bandage = false, phone = false, fx = null, seed = 1, op = 1, rot = 0, sil = false, bandHead = false, sq = 1, tilt = 0, hp = false} = p;
  const d = KD[k], e = mixE(EXP[ex], EXP[ex2 || ex], ease(ek));
  const fem = !!d.fem, af = fem ? .8 : 1;
  const col = (c) => (sil ? '#07080d' : c);
  const b = d.b, bw = 62 * b, hx = bw * .45, ab = b > 1.3 ? 1.45 : 1;
  const bp = (f + seed * 77) % 210, blink = bp < 9 ? Math.max(.08, Math.abs(bp - 4.5) / 4.5) : 1;
  const br = Math.sin(f * .06 + seed) * 2.5;
  const bob = walk !== null ? -Math.abs(Math.sin(walk)) * 12 : 0;
  const swg = walk !== null ? Math.sin(walk) * 26 : 0;
  const m = clamp(Math.max(mo, e.mo));
  const headT = Math.sin(f * .045 + seed) * 1.5 + lean * .4 + tilt + m * Math.sin(f * .33) * 1.6;
  const aR = crutch ? [14, 0] : armR;
  const ws = bw * 1.12, ww = bw * (b > 1.3 ? .6 : .95);
  const rad = (v) => v * Math.PI / 180;
  const arm = (a, sg, showPhone) => {
    const sx = sg * (bw + 4), sy = -330;
    const x1 = sx + sg * 95 * Math.sin(rad(a[0])), y1 = sy + 95 * Math.cos(rad(a[0]));
    const x2 = x1 + sg * 90 * Math.sin(rad(a[0] + a[1])), y2 = y1 + 90 * Math.cos(rad(a[0] + a[1]));
    return (<g><Limb a={[sx, sy]} b={[x1, y1]} w={36 * ab * af} col={col(d.tank ? d.sk : d.top)} /><Limb a={[x1, y1]} b={[x2, y2]} w={30 * ab * af} col={col(d.sk)} />
      <circle cx={x2} cy={y2} r={19 * ab * af} fill={col(d.sk)} stroke={C.ink} strokeWidth="7" />
      {showPhone && <g transform={'translate(' + x2 + ' ' + (y2 - 20) + ')'}><rect x="-24" y="-44" width="48" height="84" rx="9" fill="#0e0f14" stroke={C.ink} strokeWidth="5" /><rect x="-18" y="-36" width="36" height="66" rx="5" fill="#f3e3a3" opacity=".9" /></g>}</g>);
  };
  const shoe = (cx) => <ellipse cx={cx} cy={-12} rx={34 * Math.sqrt(b)} ry="15" fill={col(d.shoe)} stroke={C.ink} strokeWidth="7" />;
  let legs;
  if (sit) {
    legs = [0, 1].map((i) => { const ox = i ? 0 : 14, lx = (i ? hx : -hx) * .35; return (<g key={i}><Limb a={[lx, -200]} b={[lx + 130 + ox, -196]} w={44 * b} col={col(d.pants)} /><Limb a={[lx + 130 + ox, -196]} b={[lx + 138 + ox, -30]} w={40 * b} col={col(d.pants)} /><ellipse cx={lx + 152 + ox} cy={-14} rx={34 * Math.sqrt(b)} ry="15" fill={col(d.shoe)} stroke={C.ink} strokeWidth="7" />
      {bandage && i === 1 && <g><rect x={lx + 116 + ox} y="-140" width="44" height="86" rx="10" fill={C.white} stroke={C.ink} strokeWidth="6" /><line x1={lx + 116 + ox} y1="-110" x2={lx + 160 + ox} y2="-96" stroke={C.ink} strokeWidth="4" /><line x1={lx + 116 + ox} y1="-84" x2={lx + 160 + ox} y2="-70" stroke={C.ink} strokeWidth="4" /></g>}</g>); });
  } else {
    legs = (<g>
      <g transform={'rotate(' + swg + ' ' + (-hx) + ' -200)'}><Limb a={[-hx, -200]} b={[-hx, -26]} w={44 * b} col={col(d.pants)} />{shoe(-hx + 10)}</g>
      <g transform={'rotate(' + (-swg) + ' ' + hx + ' -200)'}><Limb a={[hx, -200]} b={[hx, -26]} w={44 * b} col={col(d.pants)} />{shoe(hx + 10)}
        {bandage && <g><rect x={hx - 26 * b} y="-124" width={52 * b} height="78" rx="10" fill={C.white} stroke={C.ink} strokeWidth="6" /><line x1={hx - 26 * b} y1="-96" x2={hx + 26 * b} y2="-84" stroke={C.ink} strokeWidth="4" /><line x1={hx - 26 * b} y1="-70" x2={hx + 26 * b} y2="-58" stroke={C.ink} strokeWidth="4" /></g>}</g></g>);
  }
  const torso = fem ? (<g>
    <path d={'M' + (-ws) + ' -336 Q0 -364 ' + ws + ' -336 L' + (ws * .62) + ' -240 Q' + (ws * .8) + ' -160 ' + (ws * 1.2) + ' -84 Q0 -66 ' + (-ws * 1.2) + ' -84 Q' + (-ws * .8) + ' -160 ' + (-ws * .62) + ' -240Z'} fill={col(d.top)} stroke={C.ink} strokeWidth="8" strokeLinejoin="round" />
    <path d={'M' + (-ws * 1.17) + ' -102 Q0 -84 ' + (ws * 1.17) + ' -102'} stroke={col('#f3e3a3')} strokeWidth="9" fill="none" />
    <path d="M-26 -352 Q0 -320 26 -352Z" fill={col(d.sk)} stroke={C.ink} strokeWidth="5" strokeLinejoin="round" />
    <path d={'M' + (-ws * 1.04) + ' -334 Q0 -296 ' + (ws * 1.04) + ' -334 L' + (ws * .96) + ' -308 Q0 -270 ' + (-ws * .96) + ' -308Z'} fill={col('#efe3b0')} stroke={C.ink} strokeWidth="6" strokeLinejoin="round" />
    <path d={'M' + (-ws * .92) + ' -312 L' + (-ws * .5) + ' -296 L' + (-ws * .64) + ' -140 L' + (-ws * 1.04) + ' -150Z'} fill={col('#efe3b0')} stroke={C.ink} strokeWidth="6" strokeLinejoin="round" />
    <path d={'M' + (ws * .92) + ' -312 L' + (ws * .5) + ' -296 L' + (ws * .64) + ' -140 L' + (ws * 1.04) + ' -150Z'} fill={col('#efe3b0')} stroke={C.ink} strokeWidth="6" strokeLinejoin="round" />
  </g>) : (<g>
    <path d={'M' + (-ws) + ' -338 Q0 -372 ' + ws + ' -338 L' + ww + ' -196 Q0 -180 ' + (-ww) + ' -196Z'} fill={col(d.top)} stroke={C.ink} strokeWidth="8" strokeLinejoin="round" />
    <path d={'M' + (ws * .25) + ' -352 L' + ws + ' -338 L' + ww + ' -196 Q' + (ww * .3) + ' -186 ' + (ww * .25) + ' -196Z'} fill="#000" opacity=".2" />
    {!sil && <path d="M-24 -358 Q0 -332 24 -358" stroke={C.ink} strokeWidth="6" fill="none" />}
  </g>);
  const beard = d.beard ? <path d="M-74 8 C-80 92 80 92 74 8 C60 40 40 40 0 38 C-40 40 -60 40 -74 8Z" fill="#17141a" opacity={d.beard === 3 ? .78 : d.beard === 2 ? .95 : .45} /> : null;
  const mw = 26 * e.mw * (fem ? .85 : 1), my = 50, mc = e.mc, o = 4 + m * 36;
  const mk = fem ? '#6b1d2e' : C.ink;
  const mouth = m < .07
    ? (fem ? <path d={'M' + (-mw * .8) + ' ' + (my - mc * 5) + ' Q' + (-mw * .35) + ' ' + (my - mc * 5 - 9) + ' 0 ' + (my - mc * 5 - 3) + ' Q' + (mw * .35) + ' ' + (my - mc * 5 - 9) + ' ' + (mw * .8) + ' ' + (my - mc * 5) + ' Q0 ' + (my + mc * 14 + 8) + ' ' + (-mw * .8) + ' ' + (my - mc * 5) + 'Z'} fill="#c2485b" stroke={C.ink} strokeWidth="5" strokeLinejoin="round" />
      : <path d={'M' + (-mw) + ' ' + (my - mc * 7) + ' Q0 ' + (my + mc * 16) + ' ' + mw + ' ' + (my - mc * 7)} stroke={C.ink} strokeWidth="7" fill="none" strokeLinecap="round" />)
    : (<g><path d={'M' + (-mw) + ' ' + (my - mc * 5) + ' Q0 ' + (my - 4 - mc * 8) + ' ' + mw + ' ' + (my - mc * 5) + ' Q0 ' + (my + o * 1.6) + ' ' + (-mw) + ' ' + (my - mc * 5) + 'Z'} fill="#4a1a22" stroke={mk} strokeWidth="7" strokeLinejoin="round" />
      {m > .25 && <path d={'M' + (-mw * .7) + ' ' + (my - mc * 5 + 3) + ' Q0 ' + (my - mc * 7 + 2) + ' ' + (mw * .7) + ' ' + (my - mc * 5 + 3) + ' L' + (mw * .6) + ' ' + (my - mc * 5 + 12) + ' Q0 ' + (my - mc * 7 + 10) + ' ' + (-mw * .6) + ' ' + (my - mc * 5 + 12) + 'Z'} fill="#f3efe3" />}
      <ellipse cx="0" cy={my + o * .55} rx={mw * .45} ry={Math.max(2, o * .2)} fill="#c4585f" /></g>);
  const eyes = [-1, 1].map((sx) => {
    const cx = sx * (fem ? 30 : 32), rx = fem ? 15 : 19, ry = Math.max(2.5, 22 * e.eo * blink * (fem ? 1.1 : 1)), px = cx + look[0] * 8, py = 2 + look[1] * Math.min(6, Math.max(0, ry - 5));
    const by = -34 + e.bh, ba = e.ba * .45;
    return (<g key={sx}><ellipse cx={cx} cy="2" rx={rx} ry={ry} fill="#f6f3ea" stroke={C.ink} strokeWidth="6" />
      {ry > 6 && (fx === 'heart' ? <path d={HEART} transform={'translate(' + cx + ' 6) scale(' + (1.1 + Math.sin(f * .3) * .12) + ')'} fill="#c0392b" stroke={C.ink} strokeWidth="3" />
        : fx === 'star' ? <polygon points={STAR} transform={'translate(' + cx + ' 2) scale(' + (1 + Math.sin(f * .25) * .1) + ') rotate(' + (f * 3) + ')'} fill="#f3d36a" stroke={C.ink} strokeWidth="2.5" />
        : <g><circle cx={px} cy={py} r={Math.min(9 * e.ps, ry - 1.5)} fill={C.ink} /><circle cx={px - 3} cy={py - 3} r="2.8" fill="#fff" /></g>)}
      {fem && !sil && ry > 6 && <g stroke={C.ink} strokeLinecap="round" fill="none"><path d={'M' + (cx - rx) + ' 0 Q' + cx + ' ' + (2 - ry - 6) + ' ' + (cx + rx) + ' 0'} strokeWidth="10" /><path d={'M' + (cx + sx * rx) + ' -2 l' + (sx * 16) + ' -12 M' + (cx + sx * rx) + ' 6 l' + (sx * 18) + ' -4 M' + (cx + sx * (rx - 8)) + ' ' + (2 - ry) + ' l' + (sx * 8) + ' -14'} strokeWidth="6" /></g>}
      {!sil && <line x1={sx * 14} y1={by + ba} x2={sx * 50} y2={by - ba} stroke={C.ink} strokeWidth={fem ? 6 : 9} strokeLinecap="round" />}
      {e.tear > .05 && <g opacity={e.tear}><rect x={cx - 6} y="22" width="12" height={52 + Math.sin(f * .4 + sx) * 12} rx="6" fill="#9fd3ea" stroke={C.ink} strokeWidth="3" /><ellipse cx={cx} cy={78 + Math.sin(f * .4 + sx) * 12} rx="14" ry="10" fill="#9fd3ea" stroke={C.ink} strokeWidth="3" /></g>}
      {d.specs ? <circle cx={cx} cy="2" r="27" fill="rgba(255,255,255,.1)" stroke={C.ink} strokeWidth="6" /> : null}</g>);
  });
  const sy = (f * 1.4 + seed * 30) % 70;
  const earX = fem ? 66 : 76;
  return (
    <g transform={'translate(' + x + ' ' + y + ') rotate(' + rot + ') scale(' + (flip ? -s : s) + ' ' + s + ')'} opacity={op}>
      {!rot && <ellipse cx="0" cy="2" rx={90 * b} ry="14" fill="#000" opacity=".22" />}
      <g transform={'translate(0 ' + (bob + br * .3) + ') scale(' + (1 / Math.sqrt(sq)) + ' ' + sq + ')'}>
        {legs}
        {torso}
        {arm(armL, -1, false)}{arm(aR, 1, phone)}
        {crutch && <g><line x1={bw + 16} y1="-325" x2={bw + 90} y2="-6" stroke={C.ink} strokeWidth="22" strokeLinecap="round" /><line x1={bw + 16} y1="-325" x2={bw + 90} y2="-6" stroke="#a77b4d" strokeWidth="11" strokeLinecap="round" /><line x1={bw - 6} y1="-326" x2={bw + 40} y2="-318" stroke={C.ink} strokeWidth="22" strokeLinecap="round" /><line x1={bw - 6} y1="-326" x2={bw + 40} y2="-318" stroke="#a77b4d" strokeWidth="11" strokeLinecap="round" /></g>}
        <Limb a={[0, -358]} b={[0, -392]} w={(fem ? 30 : 40) * Math.min(b, 1.3)} col={col(d.sk)} />
        <g transform={'translate(0 ' + (-440 + br) + ') rotate(' + headT + ') scale(' + d.hd + ')'}>
          {d.hair === 'long' && <path d="M-84 -14 C-100 60 -86 100 -50 112 L50 112 C86 100 100 60 84 -14Z" fill={col(d.hc)} stroke={C.ink} strokeWidth="8" strokeLinejoin="round" />}
          <ellipse cx={-earX} cy="6" rx="12" ry="20" fill={col(d.sk)} stroke={C.ink} strokeWidth="6" /><ellipse cx={earX} cy="6" rx="12" ry="20" fill={col(d.sk)} stroke={C.ink} strokeWidth="6" />
          {fem && !sil && [-1, 1].map((sg) => <g key={sg}><circle cx={sg * earX} cy="30" r="7" fill="#e8c14f" stroke={C.ink} strokeWidth="3" /><circle cx={sg * earX} cy="46" r="5" fill="#e8c14f" stroke={C.ink} strokeWidth="3" /></g>)}
          {fem ? <path d="M-68 -10 C-70 -70 -40 -88 0 -88 C40 -88 70 -70 68 -10 C66 50 36 90 0 92 C-36 90 -66 50 -68 -10Z" fill={col(d.sk)} stroke={C.ink} strokeWidth="8" strokeLinejoin="round" />
            : <ellipse cx="0" cy="0" rx="76" ry="88" fill={col(d.sk)} stroke={C.ink} strokeWidth="8" />}
          {!fem && <path d="M34 -84 C86 -56 86 50 34 86 C62 40 62 -40 34 -84Z" fill="#000" opacity=".14" />}
          {beard}
          {!sil && d.lines ? <path d="M-42 26 Q-50 44 -40 62 M42 26 Q50 44 40 62 M-34 -52 Q0 -60 34 -52" stroke={C.ink} strokeWidth="3.5" fill="none" strokeLinecap="round" opacity=".45" /> : null}
          {!sil && <g>
            <ellipse cx="-50" cy="30" rx="16" ry="9" fill="#c9605a" opacity={clamp(e.bl * .5 + (fem ? .3 : 0))} /><ellipse cx="50" cy="30" rx="16" ry="9" fill="#c9605a" opacity={clamp(e.bl * .5 + (fem ? .3 : 0))} />
            <path d={fem ? 'M2 16 Q9 26 0 27' : 'M2 14 Q14 28 0 30'} stroke={C.ink} strokeWidth="5" fill="none" strokeLinecap="round" />{mouth}</g>}
          {eyes}
          {d.specs ? <line x1="-5" y1="0" x2="5" y2="0" stroke={C.ink} strokeWidth="5" /> : null}
          {!sil && hairFront(d.hair, d.hc)}
          {bandHead && <g><path d="M-76 -34 Q0 -62 76 -34 L76 -8 Q0 -36 -76 -8Z" fill={C.white} stroke={C.ink} strokeWidth="5" /><rect x="30" y="-58" width="34" height="30" rx="5" fill={C.white} stroke={C.ink} strokeWidth="4" /></g>}
          {hp && !sil && <g><path d="M-86 -6 C-96 -138 96 -138 86 -6" fill="none" stroke={C.ink} strokeWidth="20" strokeLinecap="round" /><path d="M-86 -6 C-96 -138 96 -138 86 -6" fill="none" stroke="#3a3f4d" strokeWidth="10" strokeLinecap="round" />
            {[-1, 1].map((sg) => <rect key={sg} x={sg > 0 ? 72 : -106} y="-30" width="34" height="68" rx="15" fill="#2b2f3a" stroke={C.ink} strokeWidth="6" />)}</g>}
          {!sil && e.sw > .05 && [64, -64].map((px, i) => <path key={i} transform={'translate(' + px + ' ' + (-50 + ((sy + i * 30) % 70)) + ')'} d="M0 -14 C10 0 8 12 0 12 C-8 12 -10 0 0 -14Z" fill="#bfe3f2" stroke={C.ink} strokeWidth="3" opacity={e.sw * (1 - ((sy + i * 30) % 70) / 70)} />)}
          {!sil && e.vein > .05 && <g opacity={e.vein} transform={'translate(50 -66) scale(' + (1 + Math.sin(f * .4) * .15) + ')'}><path d="M-9 0 L9 0 M0 -9 L0 9" stroke="#a83232" strokeWidth="5" strokeLinecap="round" /></g>}
          {!sil && e.steam > .05 && [-1, 1].map((sg) => [0, 1, 2].map((i) => { const q = ((f * 2 + i * 20) % 60) / 60; return <circle key={sg + '-' + i} cx={sg * (92 + q * 14)} cy={-10 - q * 80} r={10 + q * 16} fill={C.white} stroke={C.ink} strokeWidth="3" opacity={(1 - q) * e.steam} />; }))}
        </g>
      </g>
    </g>);
};

// ---------------------------------------------------------------- fx + small props
const Heart = ({x, y, s = 1, c = '#c0392b', r = 0, o = 1}) => <path d={HEART} transform={'translate(' + x + ' ' + y + ') rotate(' + r + ') scale(' + s + ')'} fill={c} stroke={C.ink} strokeWidth={3 / s} opacity={o} />;
const Hearts = ({f, x, y, n = 6, spread = 160, rise = 420, s = 1.6}) => (<g>{Array.from({length: n}, (_, i) => { const q = ((f * 1.1 + i * (100 / n) * 1.2) % 100) / 100; return <Heart key={i} x={x + Math.sin(i * 2.3 + q * 5) * spread * .5 + (i % 3 - 1) * spread * .3} y={y - q * rise} s={s * (.6 + rnd(i) * .8) * (1 - q * .3)} o={Math.sin(Math.PI * q)} r={Math.sin(i + q * 6) * 18} />; })}</g>);
const WORDS = ['WHAM', 'THWACK', 'BAM', 'POW', 'CRUNCH', 'BONK'];
const Pow = ({x, y, f, f0, word, s = 1, rot = -8}) => {
  const d = f - f0; if (d < 0 || d > 22) return null;
  const sc = d < 5 ? ease(d / 5) * 1.25 : 1.25 - (d - 5) * .01, o = d > 16 ? 1 - (d - 16) / 6 : 1;
  return (<g transform={'translate(' + x + ' ' + y + ') rotate(' + rot + ') scale(' + (sc * s) + ')'} opacity={o}><polygon points={burst(120, 70, 11, .2)} fill="#f3d36a" stroke={C.ink} strokeWidth="9" strokeLinejoin="round" />
    <text textAnchor="middle" y="24" fontSize="76" fontFamily="Impact, 'Arial Black', sans-serif" fill="#b5493f" stroke={C.ink} strokeWidth="7" paintOrder="stroke">{word}</text></g>);
};
const Dizzy = ({x, y, f, r = 110, n = 4}) => (<g>{Array.from({length: n}, (_, i) => { const a = f * .12 + i * 2 * Math.PI / n; return <polygon key={i} points={STAR} transform={'translate(' + (x + Math.cos(a) * r) + ' ' + (y + Math.sin(a) * r * .35) + ') scale(' + (1.4 + Math.sin(a) * .4) + ')'} fill="#f3d36a" stroke={C.ink} strokeWidth="3" />; })}</g>);
const Clock = ({x, y, r = 80, m = 0}) => (<g transform={'translate(' + x + ' ' + y + ')'}><circle r={r} fill={C.white} stroke={C.ink} strokeWidth="8" />
  {Array.from({length: 12}, (_, i) => <line key={i} x1="0" y1={-r + 8} x2="0" y2={-r + (i % 3 ? 16 : 26)} stroke={C.ink} strokeWidth="4" transform={'rotate(' + (i * 30) + ')'} />)}
  <line x1="0" y1="0" x2="0" y2={-r * .5} stroke={C.ink} strokeWidth="7" strokeLinecap="round" transform={'rotate(' + (m / 2) + ')'} /><line x1="0" y1="0" x2="0" y2={-r * .78} stroke={C.ink} strokeWidth="5" strokeLinecap="round" transform={'rotate(' + (m * 6) + ')'} /><circle r="7" fill={C.ink} /></g>);
const SpeedLines = ({f, n = 36, r0 = 260, r1 = 1500}) => (<g opacity=".75">{Array.from({length: n}, (_, i) => { const a = i / n * Math.PI * 2 + Math.floor(f / 2) * .13, w = .05 + rnd(i + Math.floor(f / 2)) * .05; return <polygon key={i} points={(540 + Math.cos(a) * r0) + ',' + (960 + Math.sin(a) * r0) + ' ' + (540 + Math.cos(a - w) * r1) + ',' + (960 + Math.sin(a - w) * r1) + ' ' + (540 + Math.cos(a + w) * r1) + ',' + (960 + Math.sin(a + w) * r1)} fill={C.white} opacity={.35 + rnd(i * 3) * .4} />; })}</g>);
const Bill = ({x, y, r, f, i}) => (<g transform={'translate(' + x + ' ' + y + ') rotate(' + r + ')'}><path d={'M-40 0 Q-90 ' + (-50 + Math.sin(f * .4 + i) * 40) + ' -110 ' + (-10 + Math.sin(f * .4 + i) * 30) + ' Q-70 10 -40 14Z'} fill={C.white} stroke={C.ink} strokeWidth="5" /><path d={'M40 0 Q90 ' + (-50 + Math.sin(f * .4 + i) * 40) + ' 110 ' + (-10 + Math.sin(f * .4 + i) * 30) + ' Q70 10 40 14Z'} fill={C.white} stroke={C.ink} strokeWidth="5" />
  <rect x="-50" y="-34" width="100" height="62" rx="8" fill={C.yellow} stroke={C.ink} strokeWidth="6" /><circle cx="0" cy="-3" r="17" fill={C.yellowD} stroke={C.ink} strokeWidth="4" /></g>);
const Bulb = ({x, y, s = 1, f}) => (<g transform={'translate(' + x + ' ' + y + ') scale(' + s + ')'}>{Array.from({length: 8}, (_, i) => <line key={i} x1="0" y1="-120" x2="0" y2="-170" stroke={C.yellow} strokeWidth="10" strokeLinecap="round" transform={'rotate(' + (i * 45 + 22) + ')'} opacity={.6 + Math.sin(f * .4 + i) * .4} />)}<circle r="80" fill={C.yellow} stroke={C.ink} strokeWidth="9" /><rect x="-34" y="76" width="68" height="46" rx="10" fill={C.greyL} stroke={C.ink} strokeWidth="8" /></g>);

// ---------------------------------------------------------------- podcast studio
const FOAM = (() => { const o = []; for (let r = 0; r < 7; r++) for (let c = 0; c < 12; c++) { const x = -300 + c * 160, y = -120 + r * 160;
  o.push(<g key={r + '-' + c}><rect x={x} y={y} width="150" height="150" rx="8" fill={(r + c) % 2 ? '#252b3d' : '#2c3347'} stroke={C.ink} strokeWidth="5" /><path d={'M' + x + ' ' + y + ' L' + (x + 150) + ' ' + (y + 150) + ' M' + (x + 150) + ' ' + y + ' L' + x + ' ' + (y + 150)} stroke="#1a1e2c" strokeWidth="4" /></g>); } return o; })();
const Studio = ({f}) => { const pl = .75 + Math.sin(f * .08) * .25; return (
  <g>
    <rect x={BX} y="-300" width={BW} height="1900" fill="#1a1e2c" />{FOAM}
    <rect x="780" y="780" width="300" height="16" fill="#5a4030" stroke={C.ink} strokeWidth="6" />
    <rect x="800" y="710" width="40" height="70" fill={C.red} stroke={C.ink} strokeWidth="5" /><rect x="850" y="690" width="36" height="90" fill={C.yellowD} stroke={C.ink} strokeWidth="5" /><rect x="895" y="720" width="50" height="60" fill="#3e5ea8" stroke={C.ink} strokeWidth="5" />
    <g transform="translate(-10 0)"><rect x="40" y="1000" width="90" height="120" rx="12" fill="#6b4f3a" stroke={C.ink} strokeWidth="7" />{[-60, -20, 20, 60].map((dx, i) => <path key={i} d={'M85 1000 Q' + (85 + dx * 1.6) + ' ' + (880 - (i % 2) * 40) + ' ' + (85 + dx * 2.4) + ' ' + (900 - (i % 2) * 20) + ' Q' + (85 + dx * 1.2) + ' 960 85 1000Z'} fill="#3e5a3a" stroke={C.ink} strokeWidth="5" />)}</g>
    <text x="540" y="740" textAnchor="middle" fontSize="88" fontFamily="Impact, 'Arial Black', sans-serif" fill="#f3d36a" stroke={C.ink} strokeWidth="7" paintOrder="stroke" opacity={.85 + .1 * Math.sin(f * .07)}>RUSSEL BHAI SHOW</text>
    <g transform="translate(540 880)"><circle r="130" fill="url(#glow)" opacity={.25 * pl} /><rect x="-120" y="-42" width="240" height="84" rx="16" fill="#2a0f12" stroke={C.ink} strokeWidth="7" /><text textAnchor="middle" y="20" fontSize="62" fontFamily="Impact, 'Arial Black', sans-serif" fill="#e0453a" opacity={pl} stroke={C.ink} strokeWidth="2">ON AIR</text></g>
  </g>); };
const StudioCrutch = () => (<g><line x1="60" y1="1480" x2="110" y2="1040" stroke={C.ink} strokeWidth="24" strokeLinecap="round" /><line x1="60" y1="1480" x2="110" y2="1040" stroke="#a77b4d" strokeWidth="12" strokeLinecap="round" /><line x1="84" y1="1052" x2="150" y2="1062" stroke={C.ink} strokeWidth="24" strokeLinecap="round" /><line x1="84" y1="1052" x2="150" y2="1062" stroke="#a77b4d" strokeWidth="12" strokeLinecap="round" /></g>);
const Cup = ({x}) => (<g transform={'translate(' + x + ' 1440)'}><path d="M-22 -42 L22 -42 L16 0 L-16 0Z" fill={C.white} stroke={C.ink} strokeWidth="5" strokeLinejoin="round" /><path d="M22 -32 q20 4 0 20" fill="none" stroke={C.ink} strokeWidth="5" /><ellipse cx="0" cy="-42" rx="22" ry="6" fill="#8a5a3a" stroke={C.ink} strokeWidth="4" /></g>);
const Mic = ({x}) => (<g transform={'translate(' + x + ' 1440)'}><rect x="-7" y="-56" width="14" height="56" fill="#2b2d35" stroke={C.ink} strokeWidth="5" /><ellipse cx="0" cy="-70" rx="26" ry="32" fill="#4a4e5a" stroke={C.ink} strokeWidth="7" /><path d="M-18 -82 H18 M-21 -70 H21 M-18 -58 H18" stroke="#2b2d35" strokeWidth="4" /></g>);
const Table = () => (<g>
  <rect x="-200" y="1470" width="1500" height="900" fill="#3b2a1e" stroke={C.ink} strokeWidth="8" /><rect x="-200" y="1660" width="1500" height="10" fill={C.yellowD} opacity=".5" />
  <rect x="-200" y="1440" width="1500" height="48" rx="10" fill="#6b4f3a" stroke={C.ink} strokeWidth="8" />
  <Cup x={470} /><Cup x={640} /><Mic x={300} /><Mic x={800} /></g>);
const Pod = ({f, rr, n = {}, crutch = true}) => {
  const N = {ex: 'neutral', ex2: null, ek: 0, mo: 0, armL: [8, 6], armR: [8, 6], look: [1, 0], tilt: 0, ...n};
  return (<g><Studio f={f} />{crutch && <StudioCrutch />}
    <Char k="nar" hp x={300} y={1860} s={1.45} ex={N.ex} ex2={N.ex2} ek={N.ek} mo={N.mo} look={N.look} armL={N.armL} armR={N.armR} tilt={N.tilt} f={f} seed={3} />
    <Char k="rus" hp x={800} y={1860} s={1.45} flip ex={rr.ex} ex2={rr.ex2} ek={rr.ek} mo={rr.mo} sq={rr.sq} look={[-1, 0]} tilt={Math.sin(f * .07) * 3} f={f} seed={6} />
    <Table /></g>);
};
// Russel's live reaction to the story (per scene: start / end expression)
const REACT = [['neutral', 'smug'], ['smug', 'excited'], ['suspicion', 'shock'], ['shock', 'laugh'], ['laugh', 'laugh'], ['smug', 'suspicion'], ['suspicion', 'excited'],
  ['excited', 'shock'], ['awe', 'smug'], ['shock', 'laugh'], ['laugh', 'laugh'], ['smug', 'laugh'], ['laugh', 'laugh']];
const rusR = (i, f, ps) => { const [a, b] = REACT[i], lau = a === 'laugh' || (b === 'laugh' && ps > .3), w = Math.abs(Math.sin(f * .42));
  return {ex: a, ex2: b, ek: clamp(ps * 1.4 - .1), mo: lau ? .25 + .45 * w : 0, sq: lau ? 1 + w * .035 : 1}; };
const RPip = ({f, rr}) => (<g transform="translate(895 1735)"><circle r="150" fill="#1a1e2c" stroke={C.ink} strokeWidth="10" /><clipPath id="rpc"><circle r="144" /></clipPath>
  <g clipPath="url(#rpc)"><rect x="-150" y="-150" width="300" height="300" fill="#252b3d" /><rect x="-90" y="-130" width="180" height="40" rx="10" fill="#2a0f12" /><text textAnchor="middle" y="-100" fontSize="32" fontFamily="Impact, 'Arial Black', sans-serif" fill="#e0453a">ON AIR</text>
    <Char k="rus" hp x={0} y={470} s={1.1} ex={rr.ex} ex2={rr.ex2} ek={rr.ek} mo={rr.mo} sq={rr.sq} look={[-1, 0]} tilt={Math.sin(f * .07) * 3} f={f} seed={6} /></g>
  <circle r="150" fill="none" stroke={C.yellow} strokeWidth="6" /><rect x="-76" y="118" width="152" height="38" rx="19" fill={C.yellow} stroke={C.ink} strokeWidth="5" /><text textAnchor="middle" y="146" fontSize="26" fontFamily="Impact, 'Arial Black', sans-serif" fill={C.ink}>RUSSEL BHAI</text></g>);

// ---------------------------------------------------------------- backgrounds
const LivingRoom = ({f}) => (
  <g>
    <rect x={BX} y="-300" width={BW} height="1560" fill="#5b4a3b" />
    <rect x={BX} y="1250" width={BW} height="1100" fill="#2d2c34" />
    {Array.from({length: 11}, (_, i) => <line key={i} x1={-400 + i * 170} y1="1250" x2={-900 + i * 310} y2="2300" stroke="#22212a" strokeWidth="5" />)}
    <rect x={BX} y="1228" width={BW} height="36" fill="#3e2c1f" stroke={C.ink} strokeWidth="6" />
    <rect x="640" y="230" width="340" height="560" fill="#e9dc9f" stroke={C.ink} strokeWidth="12" /><line x1="810" y1="230" x2="810" y2="790" stroke={C.ink} strokeWidth="10" /><line x1="640" y1="510" x2="980" y2="510" stroke={C.ink} strokeWidth="10" />
    <path d="M600 210 L690 210 Q720 500 680 820 L600 820Z" fill="#7a6a4a" stroke={C.ink} strokeWidth="8" /><path d="M1020 210 L930 210 Q900 500 940 820 L1020 820Z" fill="#7a6a4a" stroke={C.ink} strokeWidth="8" />
    <rect x="110" y="300" width="300" height="220" fill={C.white} stroke={C.ink} strokeWidth="10" /><rect x="130" y="320" width="260" height="180" fill={C.yellowD} />
    <circle cx="215" cy="450" r="26" fill={C.navy} stroke={C.ink} strokeWidth="5" /><circle cx="325" cy="450" r="26" fill={C.navy} stroke={C.ink} strokeWidth="5" /><path d="M200 420 Q270 340 340 420Z" fill={C.red} stroke={C.ink} strokeWidth="5" />
    <Clock x={500} y={400} r={56} m={f * .02 + 400} />
    <g transform={'translate(540 40) rotate(' + (f * 4) + ')'}><line x1="0" y1="0" x2="0" y2="-60" stroke={C.ink} strokeWidth="8" />{[0, 120, 240].map((a) => <ellipse key={a} cx="0" cy="-120" rx="26" ry="100" fill={C.greyL} stroke={C.ink} strokeWidth="6" transform={'rotate(' + a + ')'} />)}<circle r="28" fill={C.brown} stroke={C.ink} strokeWidth="7" /></g>
    <rect x="90" y="880" width="900" height="330" rx="70" fill="#7a5a3f" stroke={C.ink} strokeWidth="10" /><rect x="60" y="1000" width="150" height="360" rx="50" fill="#6b4f3a" stroke={C.ink} strokeWidth="10" /><rect x="870" y="1000" width="150" height="360" rx="50" fill="#6b4f3a" stroke={C.ink} strokeWidth="10" />
    <rect x="150" y="1130" width="780" height="210" rx="40" fill="#8a6847" stroke={C.ink} strokeWidth="10" /><line x1="540" y1="1140" x2="540" y2="1330" stroke={C.ink} strokeWidth="6" />
  </g>);

const Bedroom = ({f, lamp = 1}) => (
  <g>
    <rect x={BX} y="-300" width={BW} height="1620" fill="#17233f" /><rect x={BX} y="1320" width={BW} height="1000" fill="#3a2a20" /><rect x={BX} y="1300" width={BW} height="34" fill="#241912" stroke={C.ink} strokeWidth="6" />
    <rect x="80" y="240" width="380" height="540" fill="#080d20" stroke={C.ink} strokeWidth="12" />
    <path d="M300 340 A74 74 0 1 0 380 450 A58 58 0 1 1 300 340Z" fill={C.yellow} />
    {[[140, 320], [210, 420], [390, 300], [160, 560], [400, 610], [260, 690]].map(([x, y], i) => <circle key={i} cx={x} cy={y} r={3 + Math.sin(f * .1 + i) * 1.5} fill={C.yellow} />)}
    <line x1="270" y1="240" x2="270" y2="780" stroke={C.ink} strokeWidth="10" /><line x1="80" y1="510" x2="460" y2="510" stroke={C.ink} strokeWidth="10" />
    <rect x="640" y="400" width="220" height="300" fill="#2d3f6b" stroke={C.ink} strokeWidth="10" /><circle cx="750" cy="510" r="50" fill={C.yellow} /><path d="M650 690 L720 580 L780 660 L820 600 L850 690Z" fill={C.navy} />
    <rect x="260" y="1120" width="860" height="330" rx="30" fill="#4a3526" stroke={C.ink} strokeWidth="10" /><rect x="280" y="1060" width="820" height="200" rx="40" fill="#34487a" stroke={C.ink} strokeWidth="10" />
    <path d="M280 1160 Q690 1200 1100 1160" stroke="#26365e" strokeWidth="14" fill="none" /><rect x="990" y="960" width="200" height="160" rx="50" fill={C.white} stroke={C.ink} strokeWidth="10" />
    <rect x="-10" y="1020" width="210" height="300" fill="#4a3526" stroke={C.ink} strokeWidth="10" /><rect x="70" y="900" width="14" height="120" fill={C.ink} /><path d="M20 910 L135 910 L112 810 L43 810Z" fill={C.yellow} stroke={C.ink} strokeWidth="8" />
    <circle cx="77" cy="880" r="520" fill="url(#glow)" opacity={.35 * lamp * (1 + Math.sin(f * .31) * .03)} />
  </g>);

const GirlRoom = ({f, door = 0, lamp = 1}) => (
  <g>
    <rect x={BX} y="-300" width={BW} height="1620" fill="#6e5d49" /><rect x={BX} y="1300" width={BW} height="1000" fill="#2f2a30" /><rect x={BX} y="1280" width={BW} height="34" fill="#3e2c1f" stroke={C.ink} strokeWidth="6" />
    <rect x="-40" y="360" width="280" height="920" fill="#5a4030" stroke={C.ink} strokeWidth="10" /><line x1="100" y1="360" x2="100" y2="1280" stroke={C.ink} strokeWidth="8" /><circle cx="80" cy="820" r="10" fill={C.yellow} stroke={C.ink} strokeWidth="4" /><circle cx="120" cy="820" r="10" fill={C.yellow} stroke={C.ink} strokeWidth="4" />
    <rect x="330" y="300" width="300" height="440" fill="#0e1630" stroke={C.ink} strokeWidth="10" /><circle cx="520" cy="420" r="40" fill={C.yellow} opacity=".9" /><line x1="480" y1="300" x2="480" y2="740" stroke={C.ink} strokeWidth="8" />
    <path d="M300 280 L400 280 Q420 520 380 760 L300 760Z" fill="#1d2d52" stroke={C.ink} strokeWidth="7" /><path d="M660 280 L560 280 Q540 520 580 760 L660 760Z" fill="#1d2d52" stroke={C.ink} strokeWidth="7" />
    {Array.from({length: 7}, (_, i) => <Heart key={i} x={280 + i * 110} y={190 + Math.sin(i * 1.2) * 20 + (i % 2) * 10} s={1.1} c={i % 2 ? '#b5493f' : C.yellow} />)}
    <rect x="250" y="1150" width="540" height="230" rx="30" fill="#4a3526" stroke={C.ink} strokeWidth="10" /><rect x="262" y="1096" width="516" height="140" rx="30" fill="#e9dc9f" stroke={C.ink} strokeWidth="10" /><rect x="266" y="1040" width="150" height="90" rx="30" fill={C.white} stroke={C.ink} strokeWidth="9" /><Heart x={640} y={1130} s={2.4} c="#b5493f" />
    <rect x="790" y="410" width="240" height="890" fill={door > .02 ? '#ece0a6' : '#0a0c14'} stroke={C.ink} strokeWidth="12" />
    <g transform={'translate(1030 0) scale(' + Math.max(.06, 1 - door * .94) + ' 1) translate(-1030 0)'}><rect x="790" y="410" width="240" height="890" fill="#6b4f3a" stroke={C.ink} strokeWidth="12" /><rect x="820" y="450" width="180" height="300" fill="#5a4030" stroke={C.ink} strokeWidth="6" /><rect x="820" y="790" width="180" height="440" fill="#5a4030" stroke={C.ink} strokeWidth="6" /><circle cx="822" cy="880" r="14" fill={C.yellow} stroke={C.ink} strokeWidth="5" /></g>
    <circle cx="520" cy="900" r="440" fill="url(#glow)" opacity={.22 * lamp * (1 + Math.sin(f * .27) * .03)} />
  </g>);

const FAR = [[0, 150, 640], [150, 170, 860], [320, 140, 600], [460, 200, 940], [660, 160, 720], [820, 130, 820], [950, 140, 660]];
const FARN = (() => { const o = []; FAR.forEach(([x, w, h], i) => { o.push(<rect key={'b' + i} x={x} y={1180 - h} width={w} height={h + 140} fill="#0f1830" />); for (let r = 0; r < Math.floor(h / 90); r++) for (let c = 0; c < Math.floor(w / 55); c++) if (rnd(i * 31 + r * 7 + c) > .62) o.push(<rect key={'w' + i + '-' + r + '-' + c} x={x + 14 + c * 50} y={1180 - h + 26 + r * 90} width="26" height="38" fill="#e6d48f" opacity=".75" />); }); return o; })();
const MID = [[0, 240, '#5a4636'], [240, 200, '#3b3f52'], [440, 260, '#6b4f3a'], [700, 180, '#2f3544'], [880, 210, '#5a4636']];
const MIDN = (() => { const o = []; MID.forEach(([x, w, c], i) => { o.push(<rect key={'m' + i} x={x} y="940" width={w} height="460" fill={c} stroke={C.ink} strokeWidth="8" />); o.push(<rect key={'s' + i} x={x + 14} y="1170" width={w - 28} height="220" fill="#1a1d27" stroke={C.ink} strokeWidth="6" />); o.push(<rect key={'a' + i} x={x} y="1130" width={w} height="46" fill={i % 2 ? C.yellowD : '#9a5a4a'} stroke={C.ink} strokeWidth="6" />); o.push(<rect key={'g' + i} x={x + 24} y="990" width="46" height="70" fill="#e6d48f" stroke={C.ink} strokeWidth="5" />); if (w > 200) o.push(<rect key={'h' + i} x={x + w - 80} y="990" width="46" height="70" fill="#e6d48f" stroke={C.ink} strokeWidth="5" />); });
  o.push(<g key="pole"><rect x="338" y="600" width="18" height="800" fill="#2b2d35" stroke={C.ink} strokeWidth="5" /><rect x="296" y="640" width="102" height="14" fill="#2b2d35" stroke={C.ink} strokeWidth="5" /><path d="M347 650 Q887 820 1427 650" stroke={C.ink} strokeWidth="4" fill="none" /><path d="M300 650 Q840 810 1380 650" stroke={C.ink} strokeWidth="4" fill="none" /></g>); return o; })();
const Rickshaw = ({x, y, s = 1, f}) => (
  <g transform={'translate(' + x + ' ' + y + ') scale(' + s + ')'}>
    {[-70, 150].map((cx) => (<g key={cx}><circle cx={cx} cy="0" r="60" fill="none" stroke={C.ink} strokeWidth="14" /><circle cx={cx} cy="0" r="44" fill="none" stroke={C.greyL} strokeWidth="5" />{[0, 60, 120].map((a) => <line key={a} x1={cx} y1="-44" x2={cx} y2="44" stroke={C.greyL} strokeWidth="4" transform={'rotate(' + (a + f * 6) + ' ' + cx + ' 0)'} />)}</g>))}
    <path d="M-120 -30 L-100 -140 L130 -140 L150 -30Z" fill="#b5493f" stroke={C.ink} strokeWidth="8" /><path d="M-100 -140 Q10 -330 140 -140Z" fill={C.yellowD} stroke={C.ink} strokeWidth="8" />
    <circle cx="230" cy="-236" r="34" fill="#b98c6f" stroke={C.ink} strokeWidth="7" /><path d="M200 -200 L260 -200 L250 -90 L210 -90Z" fill="#5e6470" stroke={C.ink} strokeWidth="7" /><line x1="150" y1="-30" x2="230" y2="-90" stroke={C.ink} strokeWidth="10" />
  </g>);
const Street = ({f, scroll = 0, rick = false}) => {
  const far = (scroll * .12) % 1080, mid = (scroll * .4) % 1080, near = (scroll * 1) % 1080;
  return (<g>
    <rect x={BX} y="-300" width={BW} height="1600" fill="url(#sky)" /><circle cx="860" cy="260" r="64" fill={C.yellow} opacity=".9" />
    <g transform={'translate(' + (-far) + ' 0)'}>{[0, 1].map((i) => <g key={i} transform={'translate(' + (i * 1080) + ' 0)'}>{FARN}</g>)}</g>
    <g transform={'translate(' + (-mid) + ' 0)'}>{[0, 1].map((i) => <g key={i} transform={'translate(' + (i * 1080) + ' 0)'}>{MIDN}</g>)}</g>
    <rect x={BX} y="1390" width={BW} height="1000" fill="#25272f" /><rect x={BX} y="1390" width={BW} height="120" fill="#3f4049" stroke={C.ink} strokeWidth="6" />
    {Array.from({length: 8}, (_, i) => <rect key={i} x={i * 320 - near % 320 - 300} y="1790" width="180" height="18" rx="8" fill={C.greyL} />)}
    {rick && <Rickshaw x={((f * 9) % 2200) - 300} y="1620" s={.9} f={f} />}
    <g transform={'translate(' + (-near) + ' 0)'}>{[0, 1].map((i) => (<g key={i} transform={'translate(' + (i * 1080) + ' 0)'}><polygon points="80,730 200,730 330,1500 -50,1500" fill={C.yellow} opacity=".07" /><rect x="130" y="700" width="20" height="800" fill="#2b2d35" stroke={C.ink} strokeWidth="6" /><ellipse cx="140" cy="700" rx="46" ry="20" fill={C.yellow} stroke={C.ink} strokeWidth="6" /><circle cx="140" cy="730" r="320" fill="url(#glow)" opacity=".5" /></g>))}</g>
  </g>);
};
const Facade = ({f, door = 0}) => (
  <g>
    <rect x={BX} y="-300" width={BW} height="1100" fill="url(#sky)" /><rect x={BX} y="300" width={BW} height="1250" fill="#3b4052" />
    {Array.from({length: 12}, (_, i) => <line key={i} x1={BX} y1={420 + i * 100} x2={BX + BW} y2={420 + i * 100} stroke="#323648" strokeWidth="4" />)}
    {[[120, 520], [700, 520]].map(([x, y], i) => (<g key={i}><rect x={x} y={y} width="260" height="300" fill="#e6d48f" stroke={C.ink} strokeWidth="10" /><line x1={x + 130} y1={y} x2={x + 130} y2={y + 300} stroke={C.ink} strokeWidth="8" />{[1, 2, 3].map((k) => <line key={k} x1={x} y1={y + k * 75} x2={x + 260} y2={y + k * 75} stroke={C.ink} strokeWidth="5" />)}</g>))}
    <rect x={BX} y="1500" width={BW} height="800" fill="#25272f" /><rect x={BX} y="1480" width={BW} height="40" fill="#4a4a52" stroke={C.ink} strokeWidth="6" />
    <polygon points="640,1500 900,1500 1000,1900 560,1900" fill={C.yellow} opacity={door * .5} />
    <rect x="640" y="940" width="260" height="560" fill="#ece0a6" stroke={C.ink} strokeWidth="12" />
    <g transform={'translate(900 0) scale(' + Math.max(.06, 1 - door * .94) + ' 1) translate(-900 0)'}><rect x="640" y="940" width="260" height="560" fill="#6b4f3a" stroke={C.ink} strokeWidth="12" /><rect x="670" y="980" width="200" height="190" fill="#5a4030" stroke={C.ink} strokeWidth="6" /><rect x="670" y="1210" width="200" height="250" fill="#5a4030" stroke={C.ink} strokeWidth="6" /><circle cx="672" cy="1260" r="14" fill={C.yellow} stroke={C.ink} strokeWidth="5" /></g>
    <rect x="620" y="860" width="300" height="26" rx="10" fill={C.white} stroke={C.ink} strokeWidth="6" opacity={rnd(Math.floor(f / 3)) > .15 ? 1 : .35} />
    <circle cx="770" cy="880" r="300" fill="url(#glow)" opacity=".35" /><circle cx="930" cy="1210" r="14" fill={C.red} stroke={C.ink} strokeWidth="4" />
  </g>);
const Taro = ({x, y, f, s = 1, wilt = 1}) => (<g transform={'translate(' + x + ' ' + y + ') scale(' + s + ')'}>{[[-90, -60, -70], [0, -110, 0], [90, -70, 60], [-40, -160, -30], [50, -170, 25]].map(([lx, ly, rt], i) => (<g key={i}><path d={'M0 0 Q' + (lx * .4) + ' ' + (ly * 1.5) + ' ' + lx + ' ' + (ly * 2)} stroke="#3e5a3a" strokeWidth="14" fill="none" strokeLinecap="round" />
  <g transform={'translate(' + lx + ' ' + (ly * 2) + ') rotate(' + (rt + wilt * (rt >= 0 ? 35 : -35) + Math.sin(f * .05 + i) * 3) + ')'}><path d="M0 0 C-70 -20 -80 100 0 170 C80 100 70 -20 0 0Z" fill="#587a52" stroke={C.ink} strokeWidth="7" /><path d="M0 0 L0 150" stroke="#3e5a3a" strokeWidth="5" /></g></g>))}</g>);
const Garden = ({f}) => (
  <g>
    <rect x={BX} y="-300" width={BW} height="1700" fill="#c9bb86" /><rect x={BX} y="500" width={BW} height="800" fill="#6b4f3a" /><rect x="120" y="640" width="300" height="360" fill="#3b4052" stroke={C.ink} strokeWidth="10" /><line x1="270" y1="640" x2="270" y2="1000" stroke={C.ink} strokeWidth="8" />
    <rect x={BX} y="1280" width={BW} height="1100" fill="#4a3b2c" /><rect x={BX} y="1262" width={BW} height="30" fill="#3e2c1f" stroke={C.ink} strokeWidth="6" />
    {Array.from({length: 12}, (_, i) => <rect key={i} x={-300 + i * 150} y="540" width="14" height="740" fill="#3e2c1f" opacity=".5" />)}
    <Taro x={800} y={1480} f={f} s={1.4} />
  </g>);
const Chicken = ({x, y, f, s = 1, flip = false}) => { const b = Math.abs(Math.sin(f * .3)) * 10; return (
  <g transform={'translate(' + x + ' ' + (y - b) + ') scale(' + (flip ? -s : s) + ' ' + s + ')'}><line x1="-10" y1="20" x2={-10 + Math.sin(f * .3) * 14} y2="62" stroke="#cdb978" strokeWidth="9" strokeLinecap="round" /><line x1="20" y1="20" x2={20 - Math.sin(f * .3) * 14} y2="62" stroke="#cdb978" strokeWidth="9" strokeLinecap="round" />
    <path d="M-60 -6 L-104 -56 L-70 -52Z" fill={C.white} stroke={C.ink} strokeWidth="6" /><path d="M-60 0 C-70 -60 -10 -90 40 -60 C70 -40 60 0 20 20 C-10 30 -50 30 -60 0Z" fill={C.white} stroke={C.ink} strokeWidth="7" />
    <circle cx="52" cy="-84" r="28" fill={C.white} stroke={C.ink} strokeWidth="7" /><path d="M34 -108 Q42 -134 52 -112 Q62 -134 70 -108Z" fill="#b5493f" stroke={C.ink} strokeWidth="5" /><path d="M76 -90 L104 -80 L76 -72Z" fill={C.yellowD} stroke={C.ink} strokeWidth="5" /><circle cx="58" cy="-88" r="5" fill={C.ink} /></g>); };
const Ecg = ({f, x, y, w, h}) => {
  const spd = 4.5, head = (f * spd) % w, A = [], B = [];
  for (let xx = 0; xx <= w; xx += 3) {
    const age = ((head - xx + w) % w) / spd, tf = f - age, q = since('beep', Math.floor(tf));
    const v = q < 2 ? -(q / 2) * .7 : q < 4 ? -.7 + ((q - 2) / 2) * 1.5 : q < 6 ? .8 - ((q - 4) / 2) * .8 : 0;
    if (age < 2.5) continue;
    (xx < head ? A : B).push((x + xx) + ',' + (y + v * h / 2));
  }
  return (<g fill="none" stroke={C.yellow} strokeWidth="5" strokeLinejoin="round"><polyline points={A.join(' ')} /><polyline points={B.join(' ')} /></g>);
};
const Hospital = ({f}) => { const bf = since('beep', f); return (
  <g>
    <rect x={BX} y="-300" width={BW} height="1600" fill="#4b5058" /><rect x={BX} y="760" width={BW} height="540" fill="#bdb58f" opacity=".5" /><rect x={BX} y="1290" width={BW} height="1100" fill="#2a2d34" /><rect x="300" y="-40" width="480" height="90" fill={C.yellow} stroke={C.ink} strokeWidth="8" />
    <g transform="translate(540 330)"><rect x="-70" y="-70" width="140" height="140" rx="20" fill={C.white} stroke={C.ink} strokeWidth="8" /><path d="M-18 -50 H18 V-18 H50 V18 H18 V50 H-18 V18 H-50 V-18 H-18Z" fill={C.red} stroke={C.ink} strokeWidth="5" /></g>
    <rect x="60" y="380" width="240" height="320" fill="#0e1630" stroke={C.ink} strokeWidth="10" /><line x1="180" y1="380" x2="180" y2="700" stroke={C.ink} strokeWidth="8" />
    <rect x="740" y="480" width="290" height="230" rx="18" fill="#171a22" stroke={C.ink} strokeWidth="10" /><rect x="756" y="496" width="258" height="198" rx="8" fill="#0d1018" /><Ecg f={f} x={756} y={620} w={258} h={110} /><circle cx="1000" cy="510" r="9" fill={bf < 6 ? '#c0392b' : '#4a2a2a'} />
    <rect x="130" y="860" width="12" height="470" fill={C.greyL} stroke={C.ink} strokeWidth="5" /><rect x="70" y="850" width="130" height="12" fill={C.greyL} stroke={C.ink} strokeWidth="5" /><path d="M80 870 L190 870 L172 990 Q135 1010 98 990Z" fill={C.yellow} opacity=".85" stroke={C.ink} strokeWidth="6" /><circle cx="136" cy={1020 + ((f * 3) % 80)} r="7" fill={C.yellow} stroke={C.ink} strokeWidth="2" />
    <rect x="200" y="1160" width="640" height="150" rx="30" fill={C.white} stroke={C.ink} strokeWidth="10" /><rect x="190" y="1050" width="30" height="300" fill={C.greyL} stroke={C.ink} strokeWidth="8" /><rect x="820" y="1100" width="30" height="250" fill={C.greyL} stroke={C.ink} strokeWidth="8" />
    <circle cx="240" cy="1360" r="26" fill={C.ink} /><circle cx="800" cy="1360" r="26" fill={C.ink} />
  </g>); };

// ---------------------------------------------------------------- phone ui
const Icon = ({kind, x, y, f}) => {
  if (kind === 'heart') return <Heart x={x} y={y + 8} s={3.4} />;
  if (kind === 'cam') return (<g transform={'translate(' + x + ' ' + y + ')'}><rect x="-48" y="-32" width="66" height="64" rx="12" fill={C.white} stroke={C.ink} strokeWidth="6" /><path d="M24 -10 L56 -30 L56 30 L24 10Z" fill={C.white} stroke={C.ink} strokeWidth="6" strokeLinejoin="round" /></g>);
  if (kind === 'x') return (<g transform={'translate(' + x + ' ' + y + ')'}><circle r="44" fill="#b5493f" stroke={C.ink} strokeWidth="7" /><path d="M-20 -20 L20 20 M20 -20 L-20 20" stroke={C.white} strokeWidth="11" strokeLinecap="round" /></g>);
  if (kind === 'clock') return <Clock x={x} y={y} r={46} m={f * 4} />;
  if (kind === 'parents') return (<g transform={'translate(' + x + ' ' + y + ')'}>{[-42, 42].map((dx, i) => (<g key={i} transform={'translate(' + dx + ' 0)'}><circle r="34" fill="#c09373" stroke={C.ink} strokeWidth="6" /><path d="M-18 -10 L-6 -4 M18 -10 L6 -4" stroke={C.ink} strokeWidth="5" strokeLinecap="round" /><path d="M-14 18 Q0 8 14 18" stroke={C.ink} strokeWidth="5" fill="none" strokeLinecap="round" />{i === 1 && <path d="M-16 8 Q0 0 16 8" stroke={C.ink} strokeWidth="6" fill="none" />}</g>))}</g>);
  return null;
};
const Chat = ({f, sp, sl, items, typing = true}) => {
  let y = 540; const out = [];
  items.forEach((it, i) => {
    const h = it.icon ? 130 : 44 + (it.lines || 1) * 36, yy = y; y += h + 20;
    const age = (sp - it.u) * sl; if (age < 0) return;
    const sc = ease(age / 9), bx = it.side === 'l' ? 250 : 830 - it.w;
    out.push(<g key={i} transform={'translate(' + (bx + it.w / 2) + ' ' + (yy + h / 2) + ') scale(' + (.6 + .4 * sc) + ') translate(' + (-it.w / 2) + ' ' + (-h / 2) + ')'} opacity={sc}>
      <rect x="0" y="0" width={it.w} height={h} rx="36" fill={it.side === 'l' ? '#efe3b0' : '#3e5ea8'} stroke={C.ink} strokeWidth="5" />
      {it.icon ? <Icon kind={it.icon} x={it.w / 2} y={h / 2} f={age} /> : Array.from({length: it.lines || 1}, (_, k) => <rect key={k} x="30" y={26 + k * 36} width={it.w - 60 - (k % 2) * 60} height="16" rx="8" fill={it.side === 'l' ? '#8a7d4f' : '#b4c6ee'} />)}</g>);
  });
  const nx = items.find((it) => sp < it.u && sp > it.u - .12);
  return (<g>
    <path d="M216 506 L216 428 Q216 356 288 356 L792 356 Q864 356 864 428 L864 506Z" fill="#243459" /><circle cx="290" cy="440" r="36" fill={C.yellow} stroke={C.ink} strokeWidth="5" /><rect x="345" y="418" width="170" height="16" rx="8" fill="#8f9ab8" /><rect x="345" y="448" width="110" height="12" rx="6" fill="#56638a" />
    {out}{typing && nx && <g transform={'translate(' + (nx.side === 'l' ? 270 : 700) + ' 1440)'}>{[0, 1, 2].map((i) => <circle key={i} cx={i * 34} cy={Math.sin(f * .3 + i) * 7} r="11" fill="#8f9ab8" />)}</g>}</g>);
};
const CallLive = ({f, ampG = 0, ampH = 0, timer = null, exG = 'smug', exG2 = null, ekG = 0, glam = false, lookG = [0, 0], exH = 'awe', pip = true}) => {
  const ts = timer === null ? null : Math.floor(timer), tstr = ts === null ? '' : String(Math.floor(ts / 60)).padStart(2, '0') + ':' + String(ts % 60).padStart(2, '0');
  return (<g>
    <clipPath id="scr"><rect x="216" y="356" width="648" height="1208" rx="72" /></clipPath><clipPath id="pip"><rect x="628" y="520" width="196" height="246" rx="24" /></clipPath>
    <g clipPath="url(#scr)"><rect x="216" y="356" width="648" height="1208" fill="#cdbf8a" />
      {glam && Array.from({length: 14}, (_, i) => <polygon key={i} points={'540,980 ' + (540 + Math.cos(i * .45 + f * .01) * 900) + ',' + (980 + Math.sin(i * .45 + f * .01) * 900) + ' ' + (540 + Math.cos(i * .45 + .2 + f * .01) * 900) + ',' + (980 + Math.sin(i * .45 + .2 + f * .01) * 900)} fill={C.white} opacity=".28" />)}
      <rect x="260" y="520" width="150" height="330" fill="#16233f" stroke={C.ink} strokeWidth="8" /><rect x="470" y="1180" width="400" height="400" fill="#8a6847" stroke={C.ink} strokeWidth="8" />
      <Char k="girl" x={540} y={1650} s={1.7} ex={exG} ex2={exG2} ek={ekG} mo={ampG} f={f} look={lookG} armL={[18, 30]} armR={[18, 30]} seed={5} />
      <rect x="216" y="356" width="648" height="120" fill="#000" opacity=".25" /></g>
    {pip && <g><rect x="628" y="520" width="196" height="246" rx="24" fill="#16233f" stroke={C.yellow} strokeWidth="6" /><g clipPath="url(#pip)"><Char k="hero" x={726} y={920} s={.95} ex={exH} mo={ampH} f={f} fx={exH === 'awe' ? 'star' : null} seed={3} /></g></g>}
    {timer !== null && <text x="540" y="470" textAnchor="middle" fontSize="46" fill={C.yellow} fontFamily="Consolas, monospace" stroke={C.ink} strokeWidth="2">{tstr}</text>}
  </g>);
};
const CallRing = ({f}) => (<g><rect x="216" y="356" width="648" height="1208" rx="72" fill="#10172d" />
  {[0, 1, 2].map((i) => { const q = (f * .02 + i / 3) % 1; return <circle key={i} cx="540" cy="820" r={110 + q * 260} fill="none" stroke={C.yellow} strokeWidth="6" opacity={1 - q} />; })}
  <circle cx="540" cy="820" r="110" fill="#243459" stroke={C.yellow} strokeWidth="7" /><circle cx="540" cy="790" r="36" fill="#8f9ab8" /><path d="M470 880 Q540 800 610 880Z" fill="#8f9ab8" />
  <circle cx="360" cy="1350" r="72" fill="#b5493f" stroke={C.ink} strokeWidth="7" /><path d="M335 1325 L385 1375 M385 1325 L335 1375" stroke={C.white} strokeWidth="11" strokeLinecap="round" />
  <g transform={'translate(720 1350) scale(' + (1 + Math.sin(f * .3) * .08) + ')'}><circle r="72" fill="#4c8a63" stroke={C.ink} strokeWidth="7" /><path d="M-26 -12 Q0 -40 26 -12 L12 4 Q0 -4 -12 4Z" fill={C.white} stroke={C.ink} strokeWidth="4" transform="rotate(135) translate(0 8)" /></g></g>);
const AppGrid = ({f}) => (<g><rect x="216" y="356" width="648" height="1208" rx="72" fill="#16233f" />
  {Array.from({length: 12}, (_, i) => { const cx = 300 + (i % 3) * 200, cy = 560 + Math.floor(i / 3) * 230, hot = i === 5; return (<g key={i}><rect x={cx - 70} y={cy - 70} width="140" height="140" rx="34" fill={hot ? '#b5493f' : ['#5e6470', '#6b4f3a', '#3b4052', '#cdb978'][i % 4]} stroke={C.ink} strokeWidth="6" />{hot && <Heart x={cx} y={cy + 8} s={3.6} c="#f6dcdc" />}</g>); })}</g>);
const PhoneBig = ({f, shake: sk = 0, children}) => { const sx = sk ? (rnd(f * 3.1) - .5) * sk : 0, sy = sk ? (rnd(f * 5.3) - .5) * sk : 0; return (
  <g transform={'translate(' + sx + ' ' + sy + ')'}><rect x="190" y="330" width="700" height="1260" rx="96" fill="#0d0e13" stroke={C.ink} strokeWidth="10" /><rect x="216" y="356" width="648" height="1208" rx="72" fill="#1b2747" />{children}<rect x="436" y="368" width="208" height="30" rx="15" fill="#0d0e13" /></g>); };
const Pip = ({f, amp}) => (<g transform="translate(830 1520)"><circle r="170" fill="#252b3d" stroke={C.ink} strokeWidth="10" /><clipPath id="pipc"><circle r="165" /></clipPath><g clipPath="url(#pipc)"><Char k="nar" hp x={0} y={480} s={1.1} ex="frustration" mo={amp} f={f} look={[-1, 0]} /></g></g>);

// ---------------------------------------------------------------- scenes
const Cm = ({f, c, children}) => {
  const k = ease(c.k), sh = shake(f);
  const z = lerp(c.z0, c.z1, k), cx = lerp(c.x0, c.x1, k) + Math.sin(f * .017) * 3, cy = lerp(c.y0, c.y1, k) + Math.cos(f * .013) * 3;
  const r = lerp(c.r0 || 0, c.r1 || 0, k) + Math.sin(f * .021) * .25 + sh[2];
  return <g transform={'translate(' + (540 + sh[0]) + ' ' + (960 + sh[1]) + ') rotate(' + r + ') scale(' + z + ') translate(' + (-cx) + ' ' + (-cy) + ')'}>{children}</g>;
};
const Light = ({w = {}, f}) => (
  <g pointerEvents="none">
    {w.warm > 0 && <g><rect x="0" y="0" width={W} height={H} fill="url(#gw)" opacity={w.warm * (1 + Math.sin(f * .37) * .03 + Math.sin(f * .91) * .02)} /><rect width={W} height={H} fill="#f0a94d" opacity={.07 * w.warm} /></g>}
    {w.dark > 0 && <rect width={W} height={H} fill="#080d1e" opacity={.45 * w.dark} />}
    {w.drama > 0 && <g><rect width={W} height={H} fill="#03050c" opacity={.38 * w.drama} /><polygon points="1080,260 1080,1560 180,1850 330,1050" fill="url(#beam)" opacity={w.drama} /><polygon points="0,0 560,0 0,980" fill="#000" opacity={.34 * w.drama} /></g>}
    {w.cool > 0 && <rect width={W} height={H} fill="#1b2d4f" opacity={.2 * w.cool} />}
    <rect width={W} height={H} fill="url(#gv)" opacity={w.vig === undefined ? .8 : w.vig} />
  </g>);

const IT1 = [{side: 'l', w: 320, lines: 1, u: .04}, {side: 'r', w: 380, lines: 2, u: .22}, {side: 'l', w: 200, icon: 'heart', u: .42}, {side: 'r', w: 200, icon: 'heart', u: .56}, {side: 'l', w: 360, lines: 2, u: .72}];
const IT2 = [{side: 'r', w: 210, icon: 'cam', u: .03}, {side: 'l', w: 300, icon: 'parents', u: .2}, {side: 'r', w: 210, icon: 'cam', u: .4}, {side: 'l', w: 240, icon: 'clock', u: .55}, {side: 'r', w: 210, icon: 'cam', u: .72}, {side: 'l', w: 240, icon: 'x', u: .86}];

const S0 = ({f, si, sp, amp, rr}) => {
  if (si === 0) return [<g><Cm f={f} c={{x0: 550, y0: 1240, z0: 1, x1: 530, y1: 1260, z1: 1.1, k: sp}}><Pod f={f} rr={rr} n={{ex: 'regret', ex2: 'nervous', ek: .5 + .5 * Math.sin(f * .02), mo: amp, armR: [55 + amp * 45 + Math.sin(f * .2) * 8, 45], look: [1, .1]}} /></Cm><Light w={{warm: .5, vig: .7}} f={f} /></g>, true];
  if (si === 1) return [<g><Cm f={f} c={{x0: 540, y0: 1010, z0: 1, x1: 540, y1: 960, z1: 1.16, k: sp}}><LivingRoom f={f} />
    <Char k="fa" x={170} y={1530} s={1.35} ex="smug" mo={amp * .5} f={f} look={[1, 0]} seed={2} armR={[55 + Math.sin(f * .14) * 14, 10]} phone />
    <Char k="hero" x={540} y={1550} s={1.35} ex="nervous" f={f} look={[-1, .2]} seed={3} armL={[20, 40]} armR={[18, 30]} />
    <Char k="fb" x={910} y={1530} s={1.35} flip ex="excited" mo={amp * .5} f={f} look={[-1, 0]} seed={4} armR={[55 + Math.sin(f * .14 + 2) * 14, 10]} phone /></Cm><Light w={{warm: 1}} f={f} /></g>, false];
  return [<g><Cm f={f} c={{x0: 300, y0: 1290, z0: 1.5, x1: 300, y1: 1270, z1: 1.8, k: sp}}><Pod f={f} rr={rr} n={{ex: 'regret', ex2: 'sad', ek: sp, mo: amp, look: [.4, .2]}} /></Cm><Light w={{warm: .5, vig: .8}} f={f} /></g>, true];
};
const S1 = ({f, si, sf, sl, sp, amp}) => {
  if (si === 0) return [<g><Cm f={f} c={{x0: 600, y0: 1010, z0: 1, x1: 640, y1: 1000, z1: 1.22, k: sp}}><Bedroom f={f} /><Clock x={560} y={330} r={70} m={120} />
    <Char k="hero" x={660} y={1370} s={1.45} flip sit phone ex="affection" ek={.5 + .5 * Math.sin(f * .05)} fx="heart" f={f} armR={[40, 95]} /><Hearts f={f} x={600} y={1000} n={6} /></Cm><Light w={{warm: 1}} f={f} /></g>, false];
  if (si === 1) return [<g><Cm f={f} c={{x0: 540, y0: 960, z0: 1, x1: 540, y1: 900, z1: 1.18, k: sp}}><rect x={BX} y="-300" width={BW} height="2600" fill="#16233f" /><PhoneBig f={f}><Chat f={sf} sp={sp} sl={sl} items={IT1} /></PhoneBig><Hearts f={f} x={540} y={800} n={7} spread={420} rise={600} /></Cm><Light w={{warm: .7}} f={f} /></g>, false];
  const cyc = sp * 3, ang = cyc * Math.PI * 2, day = (Math.sin(ang - Math.PI / 2) + 1) / 2;
  return [<g><rect x={BX} y="-300" width={BW} height="2600" fill={mixC('#0b1226', '#e7d59a', day)} />
    <circle cx={540 + Math.cos(ang - Math.PI / 2) * 380} cy={620 - Math.sin(ang - Math.PI / 2) * 380} r="70" fill="#f3d36a" stroke={C.ink} strokeWidth="8" />
    <circle cx={540 + Math.cos(ang + Math.PI / 2) * 380} cy={620 - Math.sin(ang + Math.PI / 2) * 380} r="56" fill={C.white} stroke={C.ink} strokeWidth="8" />
    <Clock x={540} y={1000} r={250} m={sp * 6000} /><Char k="hero" x={540} y={1860} s={1.1} phone ex="affection" fx="heart" f={f} armR={[40, 95]} /><Hearts f={f} x={540} y={1450} n={5} /><Light w={{warm: .6, vig: .6}} f={f} /></g>, false];
};
const S2 = ({f, si, sf, sl, sp, amp}) => {
  if (si === 0) return [<g><Cm f={f} c={{x0: 620, y0: 1010, z0: 1, x1: 650, y1: 960, z1: 1.3, k: sp}}><Bedroom f={f} lamp={.5} />
    <Char k="hero" x={660} y={1370} s={1.45} flip sit phone ex="frustration" ex2="angry" ek={sp} mo={amp} f={f} armR={[40 + Math.sin(f * .45) * 8, 95]} /></Cm><Light w={{dark: .7}} f={f} /></g>, false];
  if (si === 1) return [<g><Cm f={f} c={{x0: 540, y0: 960, z0: 1, x1: 540, y1: 900, z1: 1.15, k: sp}}><rect x={BX} y="-300" width={BW} height="2600" fill="#0b1226" />
    <PhoneBig f={f} shake={since('buzz', f) < 18 ? 8 : 0}><Chat f={sf} sp={sp} sl={sl} items={IT2} /></PhoneBig></Cm><Light w={{dark: .5}} f={f} /></g>, false];
  const g = 1.6 + sp * .3;
  return [<g><Cm f={f} c={{x0: 520, y0: 1000, z0: 1, x1: 470, y1: 900, z1: 1.35, k: sp}}><GirlRoom f={f} lamp={.4} />
    <Char k="dad" sil x={760} y={1560} s={g * 1.15} flip ex="angry" f={f} seed={7} /><Char k="girl" sil x={200} y={1560} s={g} ex="angry" f={f} seed={8} />
    <Char k="girl" x={480} y={1440} s={1.6} phone ex="nervous" mo={amp} look={[1, .3]} f={f} armR={[40, 95]} seed={5} /></Cm><Light w={{dark: .6}} f={f} /></g>, false];
};
const S3 = ({f, si, sp, amp}) => {
  if (si === 0) { const q = clamp((sp - .72) / .25); return [<g><Cm f={f} c={{x0: 540, y0: 1100, z0: 1, x1: 540, y1: 930, z1: 1.55, k: sp}}><Bedroom f={f} lamp={.4} />
    <Char k="hero" x={540} y={1640} s={1.6} phone ex="angry" mo={amp} f={f} armR={[70 + Math.sin(f * .5) * 10, 100]} armL={[35 + Math.sin(f * .4) * 10, 60]} lean={Math.sin(f * .3) * 4} />
    {q > 0 && <g transform={'translate(' + lerp(620, 1300, q) + ' ' + lerp(1500, 200, q) + ') scale(' + (1 - q * .4) + ')'}><rect x="-110" y="-50" width="220" height="100" rx="40" fill="#3e5ea8" stroke={C.ink} strokeWidth="6" /><rect x="-70" y="-22" width="140" height="14" rx="7" fill="#b4c6ee" /><rect x="-70" y="6" width="100" height="14" rx="7" fill="#b4c6ee" /></g>}</Cm><Light w={{dark: .8, drama: .3}} f={f} /></g>, false]; }
  const ex = Math.floor(f / 14) % 2;
  return [<g><Cm f={f} c={{x0: 540, y0: 1000, z0: 1, x1: 540, y1: 940, z1: 1.35, k: sp}}><GirlRoom f={f} lamp={.4} /><Char k="girl" x={500} y={1500} s={1.9} phone ex="shock" ex2="nervous" ek={sp} look={[ex ? .5 : -.5, .3]} f={f} armR={[40, 95]} seed={5} />
    <text x="760" y="780" fontSize="170" fontFamily="Impact, 'Arial Black', sans-serif" fill="#b5493f" stroke={C.ink} strokeWidth="9" paintOrder="stroke" transform={'rotate(' + (10 + Math.sin(f * .5) * 4) + ' 760 780)'}>!!</text></Cm><Light w={{dark: .7}} f={f} /></g>, false];
};
const S4 = ({f, si, sf, sp, amp}) => {
  if (si === 0) { const cx = lerp(-100, 1250, clamp((sp - .45) / .5)); return [<g><Cm f={f} c={{x0: 560, y0: 1000, z0: 1, x1: 600, y1: 1050, z1: 1.2, k: sp}}><Garden f={f} />
    <Char k="hero" x={330} y={1560} s={1.5} ex="nervous" ex2="shock" ek={clamp((sp - .5) * 2)} look={[1, -.2]} f={f} armL={[14, 40]} armR={[14, 40]} tilt={Math.sin(f * .08) * 3} />
    {sp > .4 && <Chicken x={cx} y={1620} f={f} s={1.2} />}</Cm><Light w={{warm: .6}} f={f} /></g>, false]; }
  return [<g><Cm f={f} c={{x0: 540, y0: 960, z0: 1, x1: 560, y1: 940, z1: 1.12, k: sp}}><Garden f={f} />
    <g transform={'translate(' + ((rnd(f) - .5) * 5) + ' ' + ((rnd(f + 5) - .5) * 5) + ')'}><Char k="hero" x={540} y={2290} s={3.4} ex="nervous" mo={amp * .5} look={[1, .3]} f={f} /></g></Cm><Light w={{warm: .6}} f={f} /></g>, false];
};
const S5 = ({f, si, sf, sl, sp, amp}) => {
  if (si === 0) { const px = 540 + Math.sin(sf * .03) * 260, dir = Math.cos(sf * .03) < 0, w = walkPh(sf, .262); return [<g><Cm f={f} c={{x0: 540, y0: 1000, z0: 1, x1: 540, y1: 1000, z1: 1.12, k: sp}}><Bedroom f={f} lamp={.4} /><Clock x={560} y={330} r={70} m={sf * 9} />
    <Char k="hero" x={px} y={1640} s={1.4} flip={!dir} walk={w} ex="frustration" ex2="nervous" ek={sp} f={f} armR={[Math.sin(w) * 30 + 10, 20]} armL={[-Math.sin(w) * 30 + 10, 20]} /></Cm><Light w={{dark: .7}} f={f} /></g>, false]; }
  const pk = since('pickup', f), on = pk < 9999, flash = on && pk < 8 ? (1 - pk / 8) * .9 : 0;
  return [<g><Cm f={f} c={{x0: 540, y0: 960, z0: 1, x1: 540, y1: 940, z1: 1.2, k: sp}}><rect x={BX} y="-300" width={BW} height="2600" fill="#0b1226" />
    <PhoneBig f={f} shake={!on && since('ring', f) < 60 ? 10 : 0}>{on ? <CallLive f={f} exG="smug" glam pip={false} /> : <CallRing f={f} />}</PhoneBig></Cm><Light w={{dark: .5}} f={f} /><rect width={W} height={H} fill="#fff" opacity={flash} /></g>, false];
};
const S6 = ({f, si, sf, sl, sp, amp}) => {
  if (si === 0) return [<g><Cm f={f} c={{x0: 540, y0: 960, z0: 1, x1: 540, y1: 920, z1: 1.2, k: sp}}><rect x={BX} y="-300" width={BW} height="2600" fill="#0b1226" /><g transform="translate(0 -120)"><PhoneBig f={f}><CallLive f={f} glam exG="smug" ekG={0} exH="awe" /></PhoneBig></g>
    {[0, 1, 2, 3, 4, 5].map((i) => { const q = ((f * .02 + i / 6) % 1); return <polygon key={i} points={STAR} transform={'translate(' + (540 + Math.cos(i * 1.4) * (260 + q * 260)) + ' ' + (700 + Math.sin(i * 1.4) * (260 + q * 260)) + ') scale(' + (2 + q * 2) + ')'} fill={C.yellow} stroke={C.ink} strokeWidth="2" opacity={1 - q} />; })}</Cm><Light w={{warm: .5}} f={f} /></g>, false];
  if (si === 1) return [<g><Cm f={f} c={{x0: 540, y0: 960, z0: 1, x1: 540, y1: 930, z1: 1.18, k: sp}}><rect x={BX} y="-300" width={BW} height="2600" fill="#16233f" /><PhoneBig f={f}><CallLive f={f} timer={sp * 900} ampG={ampAt(f - 8) * .8} ampH={amp * .6} exG="excited" exH="excited" /></PhoneBig><Hearts f={f} x={540} y={900} n={6} spread={500} rise={600} /></Cm><Light w={{warm: .8}} f={f} /></g>, false];
  return [<g><Cm f={f} c={{x0: 540, y0: 960, z0: 1.3, x1: 540, y1: 900, z1: 1.55, k: sp}}><rect x={BX} y="-300" width={BW} height="2600" fill="#0b1226" /><PhoneBig f={f}><CallLive f={f} timer={780 + sp * 60} ampG={amp} exG="smug" exG2="suspicion" ekG={sp} lookG={[1, 0]} exH="excited" ampH={0} /></PhoneBig></Cm><Light w={{dark: .6, drama: .3}} f={f} /></g>, false];
};
const S7 = ({f, si, sf, sl, sp, rem}) => {
  if (si === 0) { const w = walkPh(sf, .42); return [<g><Cm f={f} c={{x0: 540, y0: 1100, z0: 1.05, x1: 560, y1: 1080, z1: 1.2, k: sp}}><Street f={f} scroll={sf * 7} rick />
    <Char k="hero" x={540} y={1640} s={1.3} walk={w} ex="excited" f={f} armR={[Math.sin(w) * 32 + 8, 18]} armL={[-Math.sin(w) * 32 + 8, 18]} lean={4} /></Cm><Light w={{dark: .45, warm: .25}} f={f} /></g>, false]; }
  const dr = ease((.8 - rem) / .6), knock = rem < 1.2 && rem > .8;
  return [<g><Cm f={f} c={{x0: 540, y0: 1100, z0: 1, x1: 640, y1: 1100, z1: 1.25, k: sp}}><Facade f={f} door={dr} />
    <Char k="hero" x={330} y={1560} s={1.5} ex="excited" ex2="nervous" ek={.5 + .5 * Math.sin(f * .1)} f={f} armR={knock ? [80 + Math.sin(f * 1.1) * 18, 20] : [150 + Math.sin(f * .3) * 10, 90]} armL={[14, 10]} look={[1, 0]} /></Cm><Light w={{dark: .45, warm: .2}} f={f} /></g>, false];
};
const S8 = ({f, si, sf, sp, amp}) => {
  if (si === 0) return [<g><Cm f={f} c={{x0: 560, y0: 1050, z0: 1, x1: 560, y1: 1010, z1: 1.18, k: sp}}><GirlRoom f={f} door={1} />
    <Char k="girl" x={470} y={1390} s={1.3} sit flip={false} ex="smug" f={f} seed={5} armR={[30, 40]} />
    <Char k="hero" x={700} y={1520} s={1.4} flip ex="excited" ex2="affection" ek={.5 + .5 * Math.sin(f * .1)} sq={1 + Math.sin(f * .25) * .05} f={f} armL={[100 + Math.sin(f * .3) * 20, 30]} armR={[100 - Math.sin(f * .3) * 20, 30]} /><Hearts f={f} x={600} y={1000} n={8} spread={500} /></Cm><Light w={{warm: 1}} f={f} /></g>, false];
  return [<g><Cm f={f} c={{x0: 540, y0: 960, z0: 1, x1: 540, y1: 930, z1: 1.1, k: sp}}><GirlRoom f={f} door={1} lamp={1 - sp * .7} /><Char k="hero" x={540} y={2290} s={3.4} ex="affection" fx="heart" mo={0} f={f} /><Hearts f={f} x={540} y={1100} n={6} spread={600} rise={700} /></Cm>
    <Light w={{warm: 1 - sp * .6, dark: sp * .55}} f={f} /></g>, false];
};
const S9 = ({f, si, sf, sl, sp, amp}) => {
  if (si === 0) return [<g><Cm f={f} c={{x0: 540, y0: 1000, z0: 1, x1: 760, y1: 1060, z1: 1.5, k: sp}}><GirlRoom f={f} door={1} lamp={.3} />
    {[0, 1, 2].map((i) => <Char key={i} k={['bb1', 'bb2', 'bb3'][i]} sil x={[830, 905, 980][i]} y={1300 + i * 8} s={1.1} flip={i !== 0} ex="angry" f={f} seed={10 + i} />)}
    <Char k="girl" x={300} y={1390} s={1.3} sit ex="smug" f={f} seed={5} /><Char k="hero" x={620} y={1480} s={1.4} flip ex="shock" f={f} seed={3} armL={[60, 40]} armR={[60, 40]} />
    <Pow x={620} y={760} f={f} f0={lastEv('slam', f)} word="BAM!" s={1.3} /></Cm><Light w={{drama: 1}} f={f} /></g>, false];
  if (si === 1) return [<g><rect x={BX} y="-300" width={BW} height="2600" fill="#1b1220" /><SpeedLines f={f} /><g transform={'translate(' + ((rnd(f * 2) - .5) * 14) + ' ' + ((rnd(f * 3) - .5) * 14) + ')'}><Char k="hero" x={540} y={2900} s={5} ex="shock" look={[Math.sin(f * .9), Math.cos(f * 1.1) * .5]} f={f} /></g><Light w={{drama: .6, dark: .3}} f={f} /></g>, false];
  if (si === 2) { const n = countEv('hit', f), lh = lastEv('hit', f); const cloud = Array.from({length: 9}, (_, i) => { const a = i / 9 * Math.PI * 2 + f * .04, j = Math.floor(f / 3); return <circle key={i} cx={540 + Math.cos(a) * (150 + rnd(i + j) * 60)} cy={1260 + Math.sin(a) * (120 + rnd(i * 3 + j) * 50)} r={110 + rnd(i * 7 + j) * 40} fill={i % 2 ? '#d9d3c2' : '#b9b3a4'} stroke={C.ink} strokeWidth="8" />; });
    const limbs = Array.from({length: 7}, (_, i) => { const j = Math.floor(f / 3), a = rnd(i * 13 + j) * 6.283, r = 180 + rnd(i * 5 + j) * 160; return i % 2 ? <ellipse key={i} cx={540 + Math.cos(a) * r} cy={1260 + Math.sin(a) * r * .8} rx="46" ry="26" fill="#2b2624" stroke={C.ink} strokeWidth="7" transform={'rotate(' + (a * 57) + ' ' + (540 + Math.cos(a) * r) + ' ' + (1260 + Math.sin(a) * r * .8) + ')'} /> : <circle key={i} cx={540 + Math.cos(a) * r} cy={1260 + Math.sin(a) * r * .8} r="40" fill="#b88567" stroke={C.ink} strokeWidth="7" />; });
    return [<g><Cm f={f} c={{x0: 540, y0: 1100, z0: 1, x1: 540, y1: 1180, z1: 1.2, k: sp}}><GirlRoom f={f} door={1} lamp={.3} />
      <Char k="bb1" x={150} y={1620} s={1.2} ex="angry" f={f} seed={10} armR={[100 + Math.sin(f * .9) * 40, 50]} /><Char k="bb2" x={930} y={1620} s={1.2} flip ex="angry" f={f} seed={11} armR={[100 - Math.sin(f * .9) * 40, 50]} /><Char k="bb3" x={540} y={1180} s={1.0} ex="angry" f={f} seed={12} armR={[120 + Math.sin(f * 1.1) * 40, 40]} />
      <Char k="hero" x={540} y={1580} s={.85} ex="shock" f={f} seed={3} rot={Math.sin(f * .6) * 10} />{cloud}{limbs}<SpeedLines f={f} n={20} r0={420} r1={1400} />
      {n > 0 && <Pow x={200 + rnd(n * 3) * 680} y={720 + rnd(n * 7) * 700} f={f} f0={lh} word={WORDS[n % WORDS.length]} s={1.1} rot={(rnd(n) - .5) * 40} />}</Cm><Light w={{drama: .9}} f={f} /></g>, false]; }
  const lx = lerp(980, 1700, ease((sp - .55) / .45));
  return [<g><Cm f={f} c={{x0: 560, y0: 1050, z0: 1.15, x1: 540, y1: 1000, z1: 1, k: sp}}><GirlRoom f={f} door={1} lamp={.3} />
    <Char k="hero" x={880} y={1580} s={1.2} rot={-90} ex="regret" f={f} seed={3} bandage /><Dizzy x={350} y={1450} f={f} r={120} />
    <g stroke="#9fd3ea" strokeWidth="7" fill="none" strokeLinecap="round" opacity={.6 + Math.sin(f * .6) * .4}><path d="M820 1500 l24 -30 l-24 -22 l24 -30" /><path d="M900 1500 l24 -30 l-24 -22 l24 -30" /></g>
    <Char k="bb1" x={lx} y={1420} s={1} flip ex="smug" walk={walkPh(sf, .5)} f={f} seed={10} /><Char k="bb2" x={lx + 170} y={1440} s={1} flip ex="smug" walk={walkPh(sf, .5)} f={f} seed={11} /><Char k="bb3" x={lx + 340} y={1420} s={1} flip ex="smug" walk={walkPh(sf, .5)} f={f} seed={12} /></Cm><Light w={{drama: .8, dark: .3}} f={f} /></g>, false];
};
const S10 = ({f, si, sf, sl, sp, amp}) => {
  if (si === 0) { const x = lerp(220, 600, ease(sp)), w = walkPh(sf, .6), dg = since('ding', f), p3 = dg < 9999 ? clamp(dg / 40) : 0;
    return [<g><Cm f={f} c={{x0: 540, y0: 1050, z0: 1, x1: 560, y1: 1000, z1: 1.2, k: sp}}><Hospital f={f} />
      <Char k="hero" x={x} y={1560} s={1.5} crutch bandage bandHead walk={w * .6} ex="regret" ex2="sad" ek={sp} f={f} armL={[12, 12]} />
      {dg < 150 && [[x - 40, 1, 0], [x + 44, 2, 12], [x + 228, 3, 24]].map(([nx, n, dl], i) => { const q = clamp((dg - dl) / 12); return q > 0 ? <g key={i} transform={'translate(' + nx + ' 1690) scale(' + ease(q) * 1.1 + ')'}><circle r="44" fill={C.yellow} stroke={C.ink} strokeWidth="8" /><text textAnchor="middle" y="20" fontSize="60" fontFamily="Impact, 'Arial Black', sans-serif" fill={C.ink}>{n}</text></g> : null; })}
      {dg < 150 && p3 > 0 && <circle cx={x + 228} cy="1690" r={60 + (dg % 30)} fill="none" stroke={C.yellow} strokeWidth="6" opacity={1 - (dg % 30) / 30} />}</Cm><Light w={{cool: .7, warm: .3}} f={f} /></g>, false]; }
  return [<g><Cm f={f} c={{x0: 600, y0: 1000, z0: 1, x1: 700, y1: 960, z1: 1.3, k: sp}}><Hospital f={f} /><Char k="hero" x={500} y={1450} s={1.5} sit bandHead ex="sad" f={f} />
    <path d="M380 1120 L840 1120 L860 1420 L360 1420Z" fill="#9aa3b5" stroke={C.ink} strokeWidth="9" strokeLinejoin="round" /><path d="M380 1170 Q600 1210 840 1170" stroke="#7b8498" strokeWidth="10" fill="none" /></Cm><Light w={{cool: .7, warm: .2}} f={f} /></g>, false];
};
const S11 = ({f, si, sf, sl, sp, amp, rr}) => {
  if (si === 0) { const g = clamp((amp - .2) * 3), tilt = Math.sin(f * .3) * 5 * g; return [<g><Cm f={f} c={{x0: 550, y0: 1240, z0: 1.05, x1: 470, y1: 1250, z1: 1.3, k: sp}}>
    <Pod f={f} rr={rr} n={{ex: 'frustration', ex2: 'angry', ek: sp, mo: amp, tilt, look: [1, 0], armL: [60, 40], armR: [110 + Math.sin(f * .3) * 14, 40]}} /></Cm><Light w={{warm: .5, vig: .7}} f={f} /></g>, true]; }
  const st = since('stamp', f), q = st < 9999 ? ease(st / 8) : 0;
  return [<g><Cm f={f} c={{x0: 540, y0: 960, z0: 1, x1: 540, y1: 940, z1: 1.15, k: sp}}><rect x={BX} y="-300" width={BW} height="2600" fill="#0b1226" /><PhoneBig f={f}><AppGrid f={f} /></PhoneBig>
    {q > 0 && <g transform={'translate(540 960) scale(' + (2.2 - q * 1.2) + ')'} opacity={q}><circle r="290" fill="none" stroke="#b5493f" strokeWidth="46" /><line x1="-205" y1="-205" x2="205" y2="205" stroke="#b5493f" strokeWidth="46" strokeLinecap="round" /></g>}</Cm><Pip f={f} amp={amp} /><Light w={{cool: .8, dark: .3}} f={f} /></g>, true];
};
const S12 = ({f, si, sf, sl, sp, amp, rr}) => {
  if (si === 0) { const gl = since('ding', f); return [<g><Cm f={f} c={{x0: 300, y0: 1290, z0: 1.5, x1: 300, y1: 1270, z1: 1.75, k: sp}}>
    <Pod f={f} rr={rr} n={{ex: 'smug', ex2: 'excited', ek: sp, mo: amp, look: [1, 0], armR: [100 + Math.sin(f * .25) * 14, 30]}} />
    {Array.from({length: 5}, (_, i) => { const q = ((f * .012 + i / 5) % 1); return <Bill key={i} x={lerp(-60, 660, q)} y={800 + i * 55 - q * 100 + Math.sin(f * .1 + i) * 30} r={Math.sin(f * .08 + i) * 20} f={f} i={i} />; })}
    {gl < 9999 && <Bulb x={330} y={900} s={clamp(gl / 10) * .7} f={f} />}</Cm><Light w={{warm: .5, vig: .8}} f={f} /></g>, true]; }
  return [<g><Cm f={f} c={{x0: 550, y0: 1250, z0: 1.1, x1: 550, y1: 1230, z1: 1, k: sp}}>
    <Pod f={f} rr={rr} n={{ex: 'smug', ex2: 'laugh', ek: sp, mo: amp, look: [1, 0], armR: [150, 10], armL: [12, 30]}} /></Cm><Light w={{warm: .5, vig: .7}} f={f} /></g>, true];
};
const SCENES = [S0, S1, S2, S3, S4, S5, S6, S7, S8, S9, S10, S11, S12];

// ---------------------------------------------------------------- global overlays
const Defs = () => (<defs>
  <radialGradient id="gw" cx="50%" cy="38%" r="75%"><stop offset="0" stopColor="#ffe9a8" stopOpacity=".42" /><stop offset="1" stopColor="#ffe9a8" stopOpacity="0" /></radialGradient>
  <radialGradient id="gv" cx="50%" cy="50%" r="72%"><stop offset=".55" stopColor="#000" stopOpacity="0" /><stop offset="1" stopColor="#000" stopOpacity=".62" /></radialGradient>
  <radialGradient id="glow"><stop offset="0" stopColor="#fff3b8" stopOpacity=".9" /><stop offset="1" stopColor="#fff3b8" stopOpacity="0" /></radialGradient>
  <linearGradient id="beam" x1="1" y1="0" x2="0" y2="0"><stop offset="0" stopColor="#f6e7a6" stopOpacity=".5" /><stop offset="1" stopColor="#f6e7a6" stopOpacity="0" /></linearGradient>
  <linearGradient id="sky" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stopColor="#070b1a" /><stop offset="1" stopColor="#1d2a4d" /></linearGradient>
</defs>);
const Notif = ({f}) => { const d = since('ping', f); if (d > 70) return null; const q = d < 10 ? ease(d / 10) : d > 58 ? 1 - ease((d - 58) / 12) : 1;
  return (<g transform={'translate(0 ' + (-220 + q * 250) + ')'}><rect x="60" y="0" width="960" height="150" rx="40" fill="#1b2747" stroke={C.yellow} strokeWidth="5" opacity=".96" /><circle cx="140" cy="75" r="42" fill={C.yellow} stroke={C.ink} strokeWidth="5" /><Heart x={140} y={82} s={1.5} /><rect x="210" y="44" width="420" height="20" rx="10" fill="#cdd5ea" /><rect x="210" y="84" width="300" height="16" rx="8" fill="#7b88ad" /><circle cx="950" cy="75" r="14" fill="#c0392b" /></g>); };
const Rec = ({f}) => { const on = Math.floor(f / 30) % 2 === 0, sec = 2472 + Math.floor(f / 60), p = (n) => String(n).padStart(2, '0'), tm = p(Math.floor(sec / 3600)) + ':' + p(Math.floor(sec % 3600 / 60)) + ':' + p(sec % 60);
  return (<g><circle cx="86" cy="104" r="14" fill="#d33" stroke={C.ink} strokeWidth="3" opacity={on ? 1 : .25} /><text x="112" y="117" fontSize="36" fontFamily="Consolas, monospace" fill={C.white} stroke={C.ink} strokeWidth="1.5" paintOrder="stroke">{'REC ' + tm}</text></g>); };
const Lower = ({f}) => { if (f < 40 || f > 330) return null; const q = f < 70 ? ease((f - 40) / 30) : f > 300 ? 1 - ease((f - 300) / 30) : 1;
  return (<g transform={'translate(' + (-720 + q * 760) + ' 1650)'}>
    <rect x="0" y="0" width="560" height="70" rx="10" fill={C.yellow} stroke={C.ink} strokeWidth="6" /><text x="24" y="52" fontSize="42" fontFamily="Impact, 'Arial Black', sans-serif" fill={C.ink}>HOST: RUSSEL BHAI</text>
    <rect x="0" y="82" width="560" height="70" rx="10" fill={C.navy} stroke={C.ink} strokeWidth="6" /><text x="24" y="134" fontSize="42" fontFamily="Impact, 'Arial Black', sans-serif" fill={C.yellow}>GUEST: THE VICTIM</text></g>); };
const Overlays = ({f}) => {
  const out = [];
  SC.forEach((s, i) => { if (i === 0 || s.tr !== 'swipe') return; const q = (f - (s.s - 6)) / 16; if (q < 0 || q > 1) return; const ty = -2000 + 5920 * q;
    out.push(<g key={'sw' + i} transform="rotate(-8 540 960)"><rect x="-700" y={ty - 2000} width="2500" height="4000" fill={C.navyD} /><rect x="-700" y={ty + 1960} width="2500" height="44" fill={C.yellow} /><rect x="-700" y={ty - 2004} width="2500" height="44" fill={C.yellow} /></g>); });
  (EV.ripple || []).forEach((fe, i) => { const d = f - fe; if (d < -8 || d > 26) return; const fl = d < 0 ? ease((d + 8) / 8) : Math.max(0, 1 - d / 14);
    out.push(<g key={'rp' + i}><rect width={W} height={H} fill="#f6efd2" opacity={fl * .95} />{d > 0 && [0, 1, 2].map((j) => <circle key={j} cx="540" cy="960" r={Math.max(0, d * 55 - j * 140)} fill="none" stroke={C.yellow} strokeWidth="14" opacity={Math.max(0, 1 - d / 26)} />)}</g>); });
  const sl = since('slam', f); if (sl < 4) out.push(<rect key="sl" width={W} height={H} fill="#fff" opacity={(1 - sl / 4) * .7} />);
  const st = since('stinger', f); if (st < 8) out.push(<rect key="st" width={W} height={H} fill="#8a1f1f" opacity={.28 * (1 - st / 8)} />);
  const fe = D.total - f;
  if (fe < 70) { const r = fe > 12 ? lerp(0, 1500, (fe - 12) / 58) : 0; out.push(<circle key="iris" cx="540" cy="1000" r={r + 1500} fill="none" stroke="#05070d" strokeWidth="3000" />); }
  if (f < 24) out.push(<rect key="fi" width={W} height={H} fill="#05070d" opacity={1 - f / 24} />);
  return <g><Rec f={f} /><Lower f={f} />{out}<Notif f={f} /></g>;
};

export const Main = () => {
  const f = useCurrentFrame();
  let i = SC.length - 1;
  for (let j = 0; j < SC.length; j++) { if (f < SC[j].e) { i = j; break; } }
  const sc = SC[i]; let si = 0;
  for (let j = 0; j < sc.shots.length - 1; j++) { if (f >= sc.shots[j]) si = j; }
  const s0 = sc.shots[si], sl = sc.shots[si + 1] - s0, sf = f - s0;
  const ps = clamp((f - sc.s) / Math.max(1, sc.e - sc.s - 1));
  const rr = rusR(i, f, ps);
  const ctx = {f, i, si, sf, sl, sp: clamp(sf / Math.max(1, sl - 1)), amp: ampAt(f), rem: (sl - sf) / 60, ps, rr};
  const [node, present] = SCENES[i](ctx);
  const g = Math.floor(f / 2);
  return (
    <AbsoluteFill style={{background: '#05070d'}}>
      <div style={{position: 'absolute', inset: 0}}>
        <svg width={W} height={H} viewBox={'0 0 ' + W + ' ' + H}><Defs />{node}{!present && <RPip f={f} rr={rr} />}<Overlays f={f} /></svg>
      </div>
      <div style={{position: 'absolute', inset: 0, backgroundImage: 'url(' + staticFile('grain.png') + ')', backgroundSize: '512px 512px', backgroundPosition: Math.floor(rnd(g) * 512) + 'px ' + Math.floor(rnd(g + 99) * 512) + 'px', opacity: .2, mixBlendMode: 'overlay'}} />
    </AbsoluteFill>);
};
'''


# ----------------------------------------------------------------------------- tooling
def find_exe(name):
    p = shutil.which(name)
    return p


def find_ffmpeg():
    p = shutil.which("ffmpeg")
    if p:
        return p
    for c in glob.glob(str(PROJ / "node_modules" / "@remotion" / "compositor-*" / "ffmpeg*")):
        if Path(c).is_file() and not c.endswith((".dll", ".so", ".dylib", ".txt")):
            return c
    return None


def write_if_changed(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_text(encoding="utf-8") == text:
        return
    path.write_text(text, encoding="utf-8")


def write_png_gray(path, arr):
    h, w = arr.shape
    raw = b"".join(b"\x00" + arr[y].tobytes() for y in range(h))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")
    path.write_bytes(png)


def setup_project(node, npm):
    (PROJ / "src").mkdir(parents=True, exist_ok=True)
    (PROJ / "public").mkdir(exist_ok=True)
    RENDERS.mkdir(parents=True, exist_ok=True)
    WORK.mkdir(parents=True, exist_ok=True)
    write_if_changed(PROJ / "src" / "Main.tsx", MAIN_TSX)
    write_if_changed(PROJ / "src" / "Root.tsx", ROOT_TSX)
    write_if_changed(PROJ / "src" / "index.ts", INDEX_TS)
    write_if_changed(PROJ / "render.cjs", RENDER_CJS)
    write_if_changed(PROJ / "tsconfig.json", json.dumps({"compilerOptions": {"target": "ES2020", "module": "ESNext", "moduleResolution": "node", "jsx": "react-jsx", "strict": False, "resolveJsonModule": True, "esModuleInterop": True, "skipLibCheck": True}, "include": ["src"]}, indent=2))
    if not (PROJ / "public" / "grain.png").exists():
        g = np.random.default_rng(3).normal(128, 46, (256, 256)).clip(0, 255).astype(np.uint8)
        write_png_gray(PROJ / "public" / "grain.png", g)
    pj = PROJ / "package.json"
    ver = None
    if pj.exists():
        try:
            ver = json.loads(pj.read_text(encoding="utf-8"))["dependencies"]["remotion"]
        except Exception:
            ver = None
    if not ver:
        ver = "4.0.250"
        try:
            r = subprocess.run([npm, "view", "remotion@4", "version"], capture_output=True, text=True, timeout=90)
            vs = [tuple(map(int, v.split("."))) for v in re.findall(r"(\d+\.\d+\.\d+)", r.stdout)]
            if vs:
                ver = ".".join(map(str, max(vs)))
        except Exception:
            pass
    deps = {"remotion": ver, "@remotion/cli": ver, "@remotion/bundler": ver, "@remotion/renderer": ver, "react": "18.3.1", "react-dom": "18.3.1"}
    write_if_changed(pj, json.dumps({"name": "cartoon", "private": True, "version": "1.0.0", "dependencies": deps}, indent=2))
    return ver


def npm_install(npm):
    pj = PROJ / "package.json"
    stamp = PROJ / "node_modules" / ".installed"
    h = hashlib.sha1(pj.read_bytes()).hexdigest()
    if stamp.exists() and stamp.read_text() == h:
        print("   node_modules up to date - skipped")
        return
    print("   npm install (first run: 1-3 min) ", end="", flush=True)
    p = subprocess.Popen([npm, "install", "--no-audit", "--no-fund", "--loglevel=error"], cwd=PROJ, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    tail = []
    for line in p.stdout:
        tail.append(line)
        print(".", end="", flush=True)
    p.wait()
    print()
    if p.returncode != 0:
        sys.exit("npm install failed:\n" + "".join(tail[-25:]))
    stamp.write_text(h)


# ----------------------------------------------------------------------------- audio analysis
def load_wav(path):
    with wave.open(str(path), "rb") as w:
        n, sr, ch = w.getnframes(), w.getframerate(), w.getnchannels()
        raw = w.readframes(n)
    x = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768
    if ch > 1:
        x = x.reshape(-1, ch).mean(1)
    return x, sr


def frame_env(x):
    hop = SR // FPS
    n = int(math.ceil(len(x) / hop))
    cs = np.concatenate([[0], np.cumsum(x.astype(np.float64) ** 2)])
    c = (np.arange(n) + .5) * hop
    a = np.clip((c - hop * .75).astype(int), 0, len(x))
    b = np.clip((c + hop * .75).astype(int), 0, len(x))
    return np.sqrt(np.maximum(cs[b] - cs[a], 0) / np.maximum(b - a, 1))


def mouth_curve(env):
    out = np.zeros_like(env)
    v = 0.0
    for i, e in enumerate(env):
        t = min(1.0, (e ** .8) * 1.15)
        v += (t - v) * (.65 if t > v else .35)
        out[i] = v if v > .05 else 0.0
    return out


def find_silences(env, min_frames):
    q = env < .07
    res, i, n = [], 0, len(env)
    while i < n:
        if q[i]:
            j = i
            while j < n and q[j]:
                j += 1
            if j - i >= min_frames and i > 0 and j < n:
                res.append(((i + j) / 2 / FPS, (j - i) / FPS))
            i = j
        else:
            i += 1
    return res


def pick_boundaries(cands, E, dur):
    K = len(E)
    pts = sorted(cands + [(e, 0.0) for e in E])
    M = len(pts)
    sig = .07 * dur
    INF = 1e18
    dp = [[INF] * M for _ in range(K)]
    pr = [[-1] * M for _ in range(K)]

    def cost(j, k):
        t, g = pts[j]
        if t < MINSCENE or t > dur - MINSCENE:
            return INF
        return ((t - E[k]) / sig) ** 2 - 3.0 * min(g, 1.2)
    for j in range(M):
        dp[0][j] = cost(j, 0)
    for k in range(1, K):
        for j in range(M):
            c = cost(j, k)
            if c >= INF:
                continue
            best, bi = INF, -1
            for i in range(j):
                if pts[j][0] - pts[i][0] >= MINSCENE and dp[k - 1][i] < best:
                    best, bi = dp[k - 1][i], i
            if bi >= 0:
                dp[k][j] = best + c
                pr[k][j] = bi
    j = min(range(M), key=lambda jj: dp[K - 1][jj])
    if dp[K - 1][j] >= INF:
        return list(E)
    res = []
    for k in range(K - 1, -1, -1):
        res.append(pts[j][0])
        j = pr[k][j]
    return res[::-1]


def pick_hits(env, f0, f1):
    d = np.zeros(len(env))
    d[3:] = np.maximum(0, env[3:] - env[:-3])
    cand = [(d[f], f) for f in range(f0 + 4, f1 - 4) if d[f] > .18]
    cand.sort(reverse=True)
    acc = []
    for _, f in cand:
        if all(abs(f - a) >= 18 for a in acc):
            acc.append(f)
    acc.sort()
    full = list(acc)
    prev = f0 + 4
    for a in acc + [f1 - 6]:
        t = prev + 28
        while a - t > 14:
            full.append(t)
            t += 28
        prev = a
    return sorted(set(full)) or [f0 + 6, f0 + 34]


def analyze(ffmpeg):
    WORK.mkdir(parents=True, exist_ok=True)
    wav = WORK / "voice.wav"
    run([ffmpeg, "-y", "-i", AUDIO, "-ac", "1", "-ar", str(SR), "-c:a", "pcm_s16le", wav])
    x, sr = load_wav(wav)
    dur = len(x) / sr
    total = int(math.ceil((dur + TAIL) * FPS))
    rms = frame_env(x)
    rms = np.concatenate([rms, np.zeros(max(0, total - len(rms)))])[:total]
    ref = np.percentile(rms[rms > 1e-4], 95) if np.any(rms > 1e-4) else 1.0
    env = rms / ref
    mouth = mouth_curve(env)
    weights = np.array([len(re.sub(r"\s+", "", t)) for t in STORY], dtype=float)
    E = list(np.cumsum(weights)[:-1] / weights.sum() * dur)
    big = find_silences(env, 13)
    small = find_silences(env, 6)
    bounds = pick_boundaries(big, E, dur)
    edges = [0.0] + bounds + [total / FPS]
    scenes = []
    for k in range(NS):
        t0, t1 = edges[k], edges[k + 1]
        s, e = int(round(t0 * FPS)), int(round(t1 * FPS))
        if k == NS - 1:
            e = total
        shots = [s]
        for fr in SHOTS[k][1:-1]:
            tn = t0 + fr * (t1 - t0)
            best, bs = tn, 1e9
            for t, g in small:
                if abs(t - tn) <= .18 * (t1 - t0) and t0 + .7 <= t <= t1 - .7:
                    sc = abs(t - tn) - .6 * min(g, 1.0)
                    if sc < bs:
                        bs, best = sc, t
            fb = int(round(best * FPS))
            if fb - shots[-1] < 40:
                fb = shots[-1] + 40
            shots.append(fb)
        shots.append(e)
        for q in range(1, len(shots) - 1):          # keep order if the clamp pushed a boundary too far
            shots[q] = min(shots[q], e - 40 * (len(shots) - 1 - q))
        scenes.append({"s": s, "e": e, "shots": shots, "tr": "ripple" if k in RIPPLE_SCENES else "swipe"})
    events = []

    def add(f, t):
        events.append({"f": int(f), "t": t})
    for spec in EVS:
        if spec[0] == "loop":
            _, sc, sh, st, per, typ = spec
            a, b = scenes[sc]["shots"][sh], scenes[sc]["shots"][sh + 1]
            t = a + st * FPS
            while t < b - .25 * FPS:
                add(t, typ)
                t += per * FPS
        else:
            sc, sh, off, typ = spec
            a, b = scenes[sc]["shots"][sh], scenes[sc]["shots"][sh + 1]
            if isinstance(off, str):
                fr = a + (b - a) * float(off.rstrip("%")) / 100
            elif off < 0:
                fr = b + off * FPS
            else:
                fr = a + off * FPS
            if a <= fr < b - 3:
                add(fr, typ)
    for k, s in enumerate(scenes):
        if k == 0:
            continue
        if s["tr"] == "swipe":
            add(s["s"] - 6, "swipe")
        else:
            add(s["s"], "ripple")
    h0, h1 = scenes[9]["shots"][2], scenes[9]["shots"][3]
    for fr in pick_hits(env, h0, h1):
        add(fr, "hit")
    events.sort(key=lambda e: e["f"])
    data = {"fps": FPS, "total": total, "amp": [round(float(v), 3) for v in mouth], "scenes": scenes, "events": events}
    (PROJ / "src" / "data.json").write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    return x, dur, total, mouth, scenes, events


# ----------------------------------------------------------------------------- sound design
RNG = np.random.default_rng(11)


def T(d): return np.arange(int(d * SR)) / SR
def sn(f, t): return np.sin(2 * np.pi * f * t)
def ex(t, k): return np.exp(-t * k)
def noise(d): return RNG.standard_normal(int(d * SR)).astype(np.float32)


def chirp(f0, f1, d):
    fr = np.geomspace(f0, f1, int(d * SR))
    return np.sin(2 * np.pi * np.cumsum(fr) / SR)


def band(x, lo, hi):
    X = np.fft.rfft(x)
    fr = np.fft.rfftfreq(len(x), 1 / SR)
    X[(fr < lo) | (fr > hi)] = 0
    return np.fft.irfft(X, len(x)).astype(np.float32)


def fade(x, a=.004):
    n = min(int(a * SR), len(x) // 2)
    x = x.astype(np.float32).copy()
    if n > 0:
        x[:n] *= np.linspace(0, 1, n)
        x[-n:] *= np.linspace(1, 0, n)
    return x


def place(buf, x, at):
    out = np.zeros(max(len(buf), int(at * SR) + len(x)), np.float32)
    out[:len(buf)] = buf
    out[int(at * SR):int(at * SR) + len(x)] += x
    return out


def whoosh(d, rise=False):
    t = T(d)
    bell = (t / d) ** 2 if rise else np.sin(np.pi * t / d) ** 2
    return band(noise(d), 250, 2500) * bell + .6 * band(noise(d), 2500, 9000) * bell ** 2


def sparkle(gain=1.0):
    y = np.zeros(1, np.float32)
    for i, fq in enumerate([1568, 1976, 2349, 2637, 3136, 3951]):
        t = T(.4)
        y = place(y, ((sn(fq, t) + .3 * sn(fq * 2, t)) * ex(t, 9)).astype(np.float32), i * .06)
    return y * gain


def trom(f0, d, vib=0):
    t = T(d)
    f = f0 * (1 + vib * .02 * np.sin(2 * np.pi * 5.5 * t))
    ph = 2 * np.pi * np.cumsum(f) / SR
    y = sum(np.sin(h * ph) / h for h in range(1, 7))
    return (y * (.55 + .45 * np.sin(np.pi * np.minimum(1, t / .18))) * np.minimum(1, t * 40) * np.minimum(1, (d - t) * 25)).astype(np.float32)


def make_sfx(typ, idx=0):
    if typ == 'ping': t = T(.7); y = (sn(1318, t) * .6 + sn(1976, t) * .4) * ex(t, 6)
    elif typ == 'heart': t = T(.22); y = chirp(420, 1100, .22) * ex(t, 16)
    elif typ == 'tick': t = T(.05); y = sn(2200, t) * ex(t, 120) + band(noise(.05), 2000, 8000) * ex(t, 150) * .3
    elif typ == 'tap': t = T(.08); y = sn(240, t) * ex(t, 55) + band(noise(.08), 800, 4000) * ex(t, 120) * .5
    elif typ == 'buzz': t = T(.4); y = (sn(150, t) + .5 * sn(300, t)) * (.65 + .35 * np.sign(sn(26, t))) * np.minimum(1, t * 60) * np.minimum(1, (.4 - t) * 40)
    elif typ == 'boing': t = T(.7); y = np.sin(2 * np.pi * np.cumsum(170 * (1 + 2.4 * ex(t, 6) * (1 + .45 * sn(20, t)))) / SR) * ex(t, 4.5)
    elif typ == 'stinger': t = T(1.0); y = (sn(55, t) + sn(58.7, t) + .6 * sn(110, t) + .25 * sn(1480, t) + .2 * sn(1568, t) * sn(6, t)) * np.minimum(1, t * 50) * ex(t, 2.2) + band(noise(1.0), 80, 400) * .3 * ex(t, 3)
    elif typ == 'gulp': t = T(.3); y = chirp(300, 90, .3) * ex(t, 9) + band(noise(.3), 100, 700) * ex(t, 40) * .4
    elif typ == 'sadtrom': y = np.concatenate([trom(311, .42), trom(293, .42), trom(277, .42), trom(262, 1.1, 1)])
    elif typ == 'ring':
        t = T(1.0); gate = ((t < .4) | ((t > .5) & (t < .9))).astype(np.float32)
        y = (sn(440, t) + sn(480, t)) * np.convolve(gate, np.ones(200) / 200, 'same') * .5
    elif typ == 'pickup': y = np.concatenate([fade(sn(700, T(.07))), fade(sn(1050, T(.09)))])
    elif typ == 'sparkle': y = sparkle()
    elif typ == 'whoosh': y = whoosh(.55)
    elif typ == 'swipe': y = whoosh(.4)
    elif typ == 'ripple': y = np.concatenate([whoosh(.28, True), sparkle(.6)])
    elif typ == 'step': t = T(.12); y = sn(95, t) * ex(t, 35) + band(noise(.12), 100, 900) * ex(t, 45) * .8
    elif typ == 'bell':
        t = T(.4); a = ((sn(2093, t) + .5 * sn(3136, t)) * ex(t, 9)).astype(np.float32); y = place(a, a, .16)
    elif typ == 'knock':
        y = np.zeros(1, np.float32)
        for i in range(3):
            t = T(.1); y = place(y, (sn(170, t) * ex(t, 40) + band(noise(.1), 200, 2000) * ex(t, 70) * .6).astype(np.float32), i * .2)
    elif typ == 'creak':
        d = .9; t = T(d); fr = 130 + 60 * np.sin(2 * np.pi * 1.7 * t) + 40 * t; saw = 2 * ((np.cumsum(fr) / SR) % 1) - 1
        y = band(saw.astype(np.float32), 150, 1800) * (.6 + .4 * sn(9, t)) * np.sin(np.pi * t / d)
    elif typ == 'heartbeat':
        t = T(.2); a = (sn(58, t) * ex(t, 22)).astype(np.float32); y = place(place(np.zeros(int(.5 * SR), np.float32), a, 0), a * .7, .22)
    elif typ == 'slam': t = T(1.0); y = chirp(95, 32, 1.0) * ex(t, 5) + band(noise(1.0), 50, 1500) * ex(t, 10) * .9 + band(noise(1.0), 1500, 6000) * ex(t, 40) * .5
    elif typ == 'hit':
        b = [150, 130, 170][idx % 3]; t = T(.4)
        y = chirp(b, 45, .4) * ex(t, 11) + band(noise(.4), 150, 3500) * ex(t, 28) * .8 + sn(900 + 80 * (idx % 3), t) * ex(t, 60) * .3
    elif typ == 'bonk': t = T(.35); y = (sn(420, t) + .6 * sn(640, t)) * ex(t, 20)
    elif typ == 'ding': t = T(1.4); y = (sn(880, t) + .5 * sn(1760, t) + .25 * sn(2640, t)) * ex(t, 3.2)
    elif typ == 'beep': y = fade(sn(1000, T(.14)), .01)
    elif typ == 'stamp': t = T(.5); y = chirp(120, 50, .5) * ex(t, 12) + band(noise(.5), 300, 4000) * ex(t, 35)
    elif typ == 'scratch':
        t = T(.4); n = len(t); saw = 2 * ((np.cumsum(np.geomspace(1400, 200, n)) / SR) % 1) - 1
        y = (saw * .6 + band(noise(.4), 1000, 8000) * .4) * np.sin(np.pi * t / .4)
    elif typ == 'cluck':
        y = np.zeros(1, np.float32)
        for i in range(3):
            t = T(.06); y = place(y, (chirp(900, 500, .06) * ex(t, 35)).astype(np.float32), i * .11)
    else: y = np.zeros(int(.1 * SR), np.float32)
    y = np.asarray(y, np.float32)
    return y / (np.max(np.abs(y)) + 1e-9)


def box(m, secs):
    k = int(secs * SR)
    mp = np.pad(m, (k // 2, k - k // 2 - 1), mode="edge")
    cs = np.cumsum(np.concatenate([[0], mp]))
    return ((cs[k:] - cs[:-k]) / k).astype(np.float32)


def ambience(kind, N):
    t = np.arange(N) / SR
    room = band(RNG.standard_normal(N).astype(np.float32), 60, 500) * .6 + (sn(50, t) * .1).astype(np.float32)
    def crick():
        g = ((t * 1.7) % 1 < .35) * (.5 + .5 * np.sign(np.sin(2 * np.pi * 36 * t)))
        g2 = ((t * 1.3 + .4) % 1 < .3) * (.5 + .5 * np.sign(np.sin(2 * np.pi * 31 * t)))
        return (np.sin(2 * np.pi * 4300 * t) * g * .25 + np.sin(2 * np.pi * 4600 * t) * g2 * .2).astype(np.float32)
    if kind == 'room': y = room
    elif kind == 'night': y = crick() + room * .6
    elif kind == 'street': y = band(RNG.standard_normal(N).astype(np.float32), 80, 900) * (.6 + .4 * np.sin(2 * np.pi * .08 * t)) + crick() * .4
    elif kind == 'hospital': y = (sn(120, t) * .1).astype(np.float32) + band(RNG.standard_normal(N).astype(np.float32), 2000, 6000) * .04 + room * .4
    elif kind == 'tense': y = ((sn(55, t) + sn(58.3, t) + .5 * sn(82.4, t)) * (.6 + .4 * np.sin(2 * np.pi * .2 * t)) * .25).astype(np.float32) + band(RNG.standard_normal(N).astype(np.float32), 30, 200) * .5
    else: y = room * .6 + (sum(sn(f, t) for f in (261.6, 329.6, 392.0, 523.3)) * .05 * (.5 + .5 * np.sin(2 * np.pi * .1 * t))).astype(np.float32)
    y = np.asarray(y, np.float32)
    return y / (np.max(np.abs(y)) + 1e-9)


def build_mix(voice, mouth, scenes, events, total, ffmpeg):
    N = int(round(total / FPS * SR))
    v = np.zeros(N, np.float32)
    v[:min(N, len(voice))] = voice[:N]
    v *= .9 / (np.max(np.abs(v)) + 1e-9)
    duck = np.interp(np.arange(N) / (SR / FPS), np.arange(len(mouth)), np.convolve(mouth, np.ones(9) / 9, 'same')).astype(np.float32)
    sfx = np.zeros(N, np.float32)
    cache, hitn = {}, 0
    for e in events:
        typ = e["t"]
        if typ == "hit":
            key = ("hit", hitn % 3); hitn += 1
        else:
            key = (typ, 0)
        if key not in cache:
            cache[key] = make_sfx(*key) * VOL.get(typ, .4)
        a = int(round((e["f"] / FPS - PRE.get(typ, 0)) * SR))
        a = max(0, a)
        y = cache[key][:max(0, N - a)]
        sfx[a:a + len(y)] += y
    amb = np.zeros(N, np.float32)
    for kind in sorted(set(AMB)):
        m = np.zeros(N, np.float32)
        for k, s in enumerate(scenes):
            if AMB[k] == kind:
                m[int(s["s"] / FPS * SR):min(N, int(s["e"] / FPS * SR))] = 1
        if m.any():
            amb += ambience(kind, N) * box(m, .8)
    sfx_bus = sfx * .5 * (1 - .6 * np.clip(duck, 0, 1))
    amb_bus = amb * .1 * (1 - .5 * np.clip(duck, 0, 1))
    L = v + sfx_bus + amb_bus
    R = v + np.roll(sfx_bus, 380) + np.roll(amb_bus, 1100)
    pk = max(np.max(np.abs(L)), np.max(np.abs(R)))
    if pk > .97:
        L *= .97 / pk
        R *= .97 / pk
        v *= .97 / pk
    act = duck > .25
    if act.any():
        rv, rs = np.sqrt(np.mean(v[act] ** 2)), np.sqrt(np.mean((sfx_bus + amb_bus)[act] ** 2)) + 1e-9
        print(f"   voice vs. effects while speaking: voice is {20 * math.log10(rv / rs):4.1f} dB louder")
    wavp = WORK / "mix.wav"
    st = (np.stack([L, R], 1) * 32767).astype(np.int16)
    with wave.open(str(wavp), "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR); w.writeframes(st.tobytes())
    return wavp


# ----------------------------------------------------------------------------- render + assemble
def render(node, total, chunk, conc):
    n = int(math.ceil(total / chunk))
    done_frames, sess_frames, t_start = 0, 0, time.time()
    cmd = [node, "render.cjs", str(RENDERS), str(chunk), str(total), str(conc)]
    p = subprocess.Popen(cmd, cwd=PROJ, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", bufsize=1)
    log, cur = [], 0
    for line in p.stdout:
        if not line.startswith("@@"):
            log.append(line)
            continue
        m = json.loads(line[2:])
        ty = m["type"]
        if ty == "bundling":
            print("   bundling project ...", flush=True)
        elif ty == "skip":
            done_frames += m["frames"]
            print(f"   chunk {m['i'] + 1}/{n} already rendered - skipped", flush=True)
        elif ty == "p":
            cur = m["done"]
            fr = done_frames + cur
            el = time.time() - t_start
            fps_now = (sess_frames + cur) / el if el > 1 else 0
            eta = (total - fr) / fps_now if fps_now > .05 else 0
            print(f"\r   {bar(fr, total)}  {fr}/{total} fr  chunk {m['i'] + 1}/{n}  {fps_now:5.2f} fps  elapsed {hms(el)}  ETA {hms(eta)}   ", end="", flush=True)
        elif ty == "done":
            done_frames += m["frames"]; sess_frames += m["frames"]; cur = 0
            print(f"\n   chunk {m['i'] + 1}/{n} saved", flush=True)
    p.wait()
    if p.returncode != 0:
        sys.exit("\nRender failed (finished chunks are kept - just run the script again):\n" + "".join(log[-30:]))
    print()


def assemble(ffmpeg, mix, total, chunk):
    n = int(math.ceil(total / chunk))
    files = [RENDERS / f"chunk_{i:04d}.mp4" for i in range(n)]
    miss = [f.name for f in files if not f.exists()]
    if miss:
        sys.exit("Missing chunks: " + ", ".join(miss))
    lst = WORK / "concat.txt"
    lst.write_text("".join(f"file '{f.as_posix()}'\n" for f in files), encoding="utf-8")
    silent = WORK / "silent.mp4"
    print("   joining chunks ...")
    run([ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", silent])
    print("   muxing audio ...")
    run([ffmpeg, "-y", "-i", silent, "-i", mix, "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-b:a", "256k", "-ar", "48000", "-movflags", "+faststart", "-shortest", FINAL])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fresh", action="store_true", help="delete saved renders and start over")
    ap.add_argument("--analyze-only", action="store_true", help="print the sync table and stop")
    ap.add_argument("--chunk", type=int, default=480, help="frames per saved chunk (default 480 = 8 s)")
    ap.add_argument("--concurrency", type=int, default=0, help="parallel browser tabs (default: 60%% of cores)")
    a = ap.parse_args()

    print("=" * 72 + "\n  Remotion 2D podcast cartoon  |  1080x1920  |  60 fps  |  audio-driven\n" + "=" * 72)
    stage(1, "Preflight + project files")
    node, npm = find_exe("node"), find_exe("npm")
    if not node or not npm:
        sys.exit("Node.js / npm not found. Install Node 18+ from https://nodejs.org and re-run.")
    if not AUDIO.exists():
        sys.exit(f"Audio not found: {AUDIO}")
    print(f"   node {subprocess.run([node, '-v'], capture_output=True, text=True).stdout.strip()}   audio {AUDIO.name} ({AUDIO.stat().st_size // 1024} KB)")
    ver = setup_project(node, npm)
    print(f"   Remotion {ver}   project: {PROJ}")
    stage(2, "Dependencies")
    npm_install(npm)
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        sys.exit("ffmpeg not found (neither on PATH nor in Remotion's compositor package).")
    stage(3, "Audio analysis -> scene / shot sync")
    voice, dur, total, mouth, scenes, events = analyze(ffmpeg)
    print(f"   voice {dur:.2f}s -> {total} frames @ {FPS} fps   ({len(events)} sound events)")
    print("   scene  start     end       frames  shots")
    for k, s in enumerate(scenes):
        print(f"   {k + 1:>2}     {s['s'] / FPS:7.2f}s  {s['e'] / FPS:7.2f}s  {s['e'] - s['s']:>6}  " + " ".join(f"{(s['shots'][q + 1] - s['shots'][q]) / FPS:.1f}s" for q in range(len(s['shots']) - 1)))
    if a.analyze_only:
        return
    stage(4, "Sound design + voice-priority mix")
    mix = build_mix(voice, mouth, scenes, events, total, ffmpeg)
    print(f"   mix saved: {mix}")
    stage(5, "Rendering (resumable - every chunk is saved)")
    sig = hashlib.sha1(((PROJ / "src" / "data.json").read_bytes() + MAIN_TSX.encode("utf-8") + ROOT_TSX.encode("utf-8") + f"{a.chunk}".encode())).hexdigest()
    sigf = RENDERS / ".signature"
    if a.fresh or not sigf.exists() or sigf.read_text() != sig:
        old = list(RENDERS.glob("chunk_*.mp4"))
        if old:
            print(f"   {'--fresh' if a.fresh else 'animation / audio / chunk size changed'}: removing {len(old)} old chunk(s)")
        for f in RENDERS.glob("chunk_*.mp4"):
            f.unlink()
        sigf.write_text(sig)
    have = len(list(RENDERS.glob("chunk_*.mp4")))
    if have:
        print(f"   resuming: {have} chunk(s) already saved")
    render(node, total, a.chunk, a.concurrency)
    stage(6, "Assemble final video")
    assemble(ffmpeg, mix, total, a.chunk)
    print(f"\nDONE  ->  {FINAL}   ({FINAL.stat().st_size / 1e6:.1f} MB, total {hms(time.time() - T0)})")


if __name__ == "__main__":
    main()
