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
