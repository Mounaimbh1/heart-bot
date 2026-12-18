#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
2D Cutout Cartoon Comedy Bot — 100% Free on GitHub Actions.

- Extracts the two characters from ref_char1.jpg / ref_char2.jpg using GrabCut.
- True 2D rigging animation synced to audio:
    * Jaw/mouth drop Lip-Sync driven by audio RMS
    * Head nod/tilt, body squash & stretch, laugh shaking, arm/step motion
- 5 distinct camera shots over 25s with moving background + weather/SFX particles:
    (rain, fire embers, snow, sun rays, neon bokeh, fountain sparks)
- Saudi comedic dialogue with 2 distinct male Saudi/Gulf voices + separate laughs
  + synth SFX + soft music.
- Daily new theme (8 locations) while keeping the same two characters.
- Sends 2 videos/day (09:00, 18:00 Riyadh) + instant /new (or new/ or جديد).
- NO watermark, NO on-screen text, NO external video AI queue (never fails).
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import wave
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import cv2
import numpy as np
import requests
from PIL import Image, ImageDraw, ImageFilter

# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(message)s",
    stream=sys.stdout,
)
log = logging.getLogger("cartoon2d_bot")

BOT_TOKEN = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
CHAT_ID = (os.environ.get("TELEGRAM_CHAT_ID") or "").strip()

if not BOT_TOKEN or not CHAT_ID:
    log.error("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are required.")
    sys.exit(1)

API = f"https://api.telegram.org/bot{BOT_TOKEN}"

STATE_PATH = Path(os.environ.get("STATE_FILE", "bot_state.json"))
CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "aibot"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
SPRITE_DIR = CACHE_DIR / "sprites_v2"
SPRITE_DIR.mkdir(parents=True, exist_ok=True)
BG_DIR = CACHE_DIR / "backgrounds_v2"
BG_DIR.mkdir(parents=True, exist_ok=True)
LAUGH_DIR = CACHE_DIR / "laughs_v2"
LAUGH_DIR.mkdir(parents=True, exist_ok=True)

AUTO_GENERATE = os.environ.get("AUTO_GENERATE", "1") == "1"
AUTO_SLOTS = [s.strip() for s in (os.environ.get("AUTO_SLOTS") or "09:00,18:00").split(",") if s.strip()]
VIDEOS_PER_SLOT = int(os.environ.get("VIDEOS_PER_SLOT", "1"))
TIMEZONE = os.environ.get("TIMEZONE", "Asia/Riyadh")
MAX_JOBS_PER_RUN = int(os.environ.get("MAX_JOBS_PER_RUN", "2"))

W, H = 720, 1280
FPS = 30
SR = 44100
SHOT_COUNT = 5
SHOT_SEC = 5.0
TOTAL_DUR = SHOT_COUNT * SHOT_SEC  # 25.0s

TG_MAX_UPLOAD = 50 * 1024 * 1024

# Voices: two distinct male Saudi/Gulf voices
VOICE_MAP = {
    "m1": ("ar-SA-HamedNeural", "+4%"),    # energetic Saudi male (left character)
    "m2": ("ar-AE-HamdanNeural", "+5%"),   # distinct Gulf male (right character)
    "m3": ("ar-KW-FahedNeural", "+3%"),    # fallback / laugh male
    "f1": ("ar-SA-ZariyahNeural", "+4%"),  # fallback laugh
}

# --------------------------------------------------------------------------- #
# Daily Themes (8 unique locations + 5-shot prompts + Saudi dialogues)
# --------------------------------------------------------------------------- #

THEMES = [
    {
        "name": "tokyo_ramen",
        "palette": ((10, 14, 38), (75, 22, 65)),
        "weather": "rain",
        "lighting": "neon",
        "bg_prompts": [
            "rainy neon Tokyo street at night, ramen shops, glowing Japanese signs, wet road reflections, cinematic wide shot, 9:16",
            "close-up neon Tokyo alley, glowing lanterns, rain drops, bokeh lights, cinematic, 9:16",
            "Tokyo crosswalk at night, colorful signs, rain reflections, street food stalls, cinematic, 9:16",
            "neon Tokyo night street with vending machines and glowing billboards, rain, cinematic, 9:16",
            "wide cinematic Tokyo night boulevard, glowing signs, wet asphalt, 9:16",
        ],
        "dialogue": [
            ("m1", "يا جماعة الخير شوفوا هالزحمة!", 0.25, False),
            ("m2", "واااع! وش هالمكان كأنه فيلم!", 0.25, False),
            ("m1", "هههههههههه", 0.15, True),
            ("m2", "أقول وش رايك نطلب رامن؟", 0.25, False),
            ("m1", "والله إنك جوعان من الصبح!", 0.25, False),
            ("m2", "ههههههههه من جد!", 0.20, True),
            ("m1", "تابعنا يا جماعة عشان يجيك كل جديد!", 0.25, False),
        ],
    },
    {
        "name": "santorini_sunset",
        "palette": ((55, 95, 155), (250, 175, 105)),
        "weather": "sun",
        "lighting": "golden",
        "bg_prompts": [
            "Santorini Greece white cliff, blue domes, golden sunset over sea, cinematic wide shot, 9:16",
            "Santorini white balcony overlooking blue Aegean sea at sunset, warm golden light, cinematic, 9:16",
            "Santorini blue dome church and sunset sea view, warm cinematic light, 9:16",
            "Santorini cliffside path at golden hour, white walls, sea horizon, cinematic, 9:16",
            "wide Santorini sunset panorama with sea and islands, cinematic, 9:16",
        ],
        "dialogue": [
            ("m2", "يا ساتر وش هالمنظر!", 0.25, False),
            ("m1", "والله إنه رومانسي مرة!", 0.25, False),
            ("m2", "هههههههههه", 0.15, True),
            ("m1", "طيب وين الحرمة اللي بتتفرج معك؟", 0.25, False),
            ("m2", "اسكت لا تفضحنا!", 0.25, False),
            ("m1", "ههههههههه والله فلة!", 0.20, True),
            ("m2", "شارك الفيديو وخل أصحابك يضحكون!", 0.25, False),
        ],
    },
    {
        "name": "campfire_night",
        "palette": ((8, 14, 16), (190, 80, 22)),
        "weather": "fire",
        "lighting": "fire",
        "bg_prompts": [
            "dark pine forest camping at night, glowing campfire, tents, starry sky, cinematic wide shot, 9:16",
            "close-up glowing campfire in dark pine forest at night, sparks rising, tents behind, cinematic, 9:16",
            "camping log seating around bright campfire in dark forest, warm orange glow, cinematic, 9:16",
            "night forest campsite with lanterns, tents and campfire embers, cinematic, 9:16",
            "wide starry night pine forest campsite, glowing campfire, 9:16",
        ],
        "dialogue": [
            ("m1", "يا جماعة شوفوا هالنار!", 0.25, False),
            ("m2", "والله إنها جلسة حلوة!", 0.25, False),
            ("m1", "هههههههههه", 0.15, True),
            ("m2", "أقول من اللي بيشوي اللحم؟", 0.25, False),
            ("m1", "أنت طبعاً مين غيره!", 0.25, False),
            ("m2", "ههههههههه من جد!", 0.20, True),
            ("m1", "لا تنسى اللايك والمتابعة يا جماعة!", 0.25, False),
        ],
    },
    {
        "name": "elpaso_street",
        "palette": ((65, 120, 180), (235, 175, 95)),
        "weather": "dust",
        "lighting": "day",
        "bg_prompts": [
            "sunny El Paso Texas street, cacti, brick buildings, colorful murals, blue sky, cinematic wide shot, 9:16",
            "colorful El Paso mural wall with cacti and sunny street, cinematic, 9:16",
            "downtown El Paso brick shop fronts, cacti, sunny blue sky, cinematic, 9:16",
            "El Paso street with pickup truck and colorful signs, bright sun, cinematic, 9:16",
            "wide sunny El Paso Texas avenue with desert mountains in background, 9:16",
        ],
        "dialogue": [
            ("m2", "وش هذا الحر يا ساتر!", 0.25, False),
            ("m1", "والله إننا في تكساس!", 0.25, False),
            ("m2", "هههههههههه", 0.15, True),
            ("m1", "طيب وين التكاسي الحين؟", 0.25, False),
            ("m2", "اسأل عن الفلافل أول!", 0.25, False),
            ("m1", "ههههههههه والله فلة!", 0.20, True),
            ("m2", "دير لايك وتابعنا عشان يجيك كل جديد!", 0.25, False),
        ],
    },
    {
        "name": "dubai_night",
        "palette": ((10, 18, 46), (35, 125, 170)),
        "weather": "sparks",
        "lighting": "neon",
        "bg_prompts": [
            "Dubai skyline at night, glowing skyscrapers, fountains, luxury cars, neon lights, cinematic wide shot, 9:16",
            "Burj Khalifa glowing at night with fountains and city lights, cinematic, 9:16",
            "Dubai marina night walkway, yachts, glowing towers, reflections, cinematic, 9:16",
            "luxury Dubai boulevard at night with supercars and neon signs, cinematic, 9:16",
            "wide Dubai night skyline with water fountains and lights, 9:16",
        ],
        "dialogue": [
            ("m1", "يا جماعة شوفوا هالأبراج!", 0.25, False),
            ("m2", "ما شاء الله وش هالفخامة!", 0.25, False),
            ("m1", "هههههههههه", 0.15, True),
            ("m2", "أقول نشتري لنا سيارة فخمة؟", 0.25, False),
            ("m1", "حلم حلو بس اصبر للراتب!", 0.25, False),
            ("m2", "ههههههههه يا ساتر!", 0.20, True),
            ("m1", "تابعنا يا جماعة الخير!", 0.25, False),
        ],
    },
    {
        "name": "paris_rain",
        "palette": ((38, 44, 66), (125, 100, 115)),
        "weather": "rain",
        "lighting": "moody",
        "bg_prompts": [
            "Paris Eiffel Tower at dusk under light rain, wet street reflections, moody cinematic wide shot, 9:16",
            "Parisian cafe street in rain at dusk, glowing warm windows, Eiffel tower in distance, cinematic, 9:16",
            "Eiffel Tower close view under rainy twilight sky, Paris rooftops, cinematic, 9:16",
            "rainy Paris avenue with street lamps and wet cobblestones, cinematic, 9:16",
            "wide Paris twilight skyline with Eiffel Tower and rainy clouds, 9:16",
        ],
        "dialogue": [
            ("m2", "شوف برج إيفل وش كبره!", 0.25, False),
            ("m1", "والله إنه فلة تحت المطر!", 0.25, False),
            ("m2", "هههههههههه", 0.15, True),
            ("m1", "أقول وين الشمس الحين؟", 0.25, False),
            ("m2", "اسأل باريس مو أنا!", 0.25, False),
            ("m1", "ههههههههه من جد!", 0.20, True),
            ("m2", "شارك الفيديو مع أصحابك!", 0.25, False),
        ],
    },
    {
        "name": "alps_snow",
        "palette": ((115, 160, 215), (238, 244, 252)),
        "weather": "snow",
        "lighting": "day",
        "bg_prompts": [
            "Swiss Alps snowy mountain peaks, cable cars, bright winter daylight, cinematic wide shot, 9:16",
            "Swiss Alps snowy village with cable car and pine trees, bright day, cinematic, 9:16",
            "close view of snowy Alpine peak with cable car cabin, blue sky, cinematic, 9:16",
            "snowy Alpine ski slope with wooden chalet and mountains, cinematic, 9:16",
            "wide Swiss Alps winter panorama with snowy peaks, 9:16",
        ],
        "dialogue": [
            ("m1", "يا ساتر وش هالبرد!", 0.25, False),
            ("m2", "والله إننا تجمدنا من جد!", 0.25, False),
            ("m1", "هههههههههه", 0.15, True),
            ("m2", "أقول وين القهوة الحين؟", 0.25, False),
            ("m1", "اصبر خلنا نلعب بالثلج!", 0.25, False),
            ("m2", "ههههههههه لا يا شيخ!", 0.20, True),
            ("m1", "لا تنسى اللايك والمتابعة!", 0.25, False),
        ],
    },
    {
        "name": "riyadh_blvd",
        "palette": ((16, 12, 40), (165, 92, 42)),
        "weather": "sparks",
        "lighting": "warm",
        "bg_prompts": [
            "Riyadh Boulevard at night, glowing lights, fountains, festive crowd, warm cinematic wide shot, 9:16",
            "Riyadh Boulevard night fountain show with glowing lights and restaurants, cinematic, 9:16",
            "festive Riyadh night walkway with string lights and palm trees, cinematic, 9:16",
            "Riyadh Boulevard illuminated plaza at night, warm bokeh lights, cinematic, 9:16",
            "wide Riyadh night boulevard with fountains and warm festive lights, 9:16",
        ],
        "dialogue": [
            ("m1", "يا جماعة شوفوا هالزينة!", 0.25, False),
            ("m2", "والله إنه جو رهيب!", 0.25, False),
            ("m1", "هههههههههه", 0.15, True),
            ("m2", "أقول وش رايك نجرب المطاعم؟", 0.25, False),
            ("m1", "أنا جاهز من الحين!", 0.25, False),
            ("m2", "ههههههههه والله فلة!", 0.20, True),
            ("m1", "تابعنا عشان يجيك كل جديد!", 0.25, False),
        ],
    },
]

HELP_TEXT = (
    "🤖 بوت الكوميديا الكرتونية 2D المتحركة\n\n"
    "• أرسل /new (أو new/ أو جديد) لتوليد فيديو كرتوني متحرك جديد فورًا.\n"
    "• يتم إرسال فيديوهين تلقائيًا كل يوم (9 صباحًا و6 مساءً بتوقيت السعودية).\n"
    "• كل يوم مكان وفكرة جديدة مع الحفاظ على الشخصيتين بنفس الشكل."
)

# --------------------------------------------------------------------------- #
# Basic helpers
# --------------------------------------------------------------------------- #

def run(cmd, timeout=900, check=True, cwd=None):
    log.info("$ %s", " ".join(map(str, cmd))[:450])
    p = subprocess.run(
        [str(c) for c in cmd], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, timeout=timeout, cwd=str(cwd) if cwd else None,
    )
    if check and p.returncode != 0:
        raise RuntimeError(f"command failed ({p.returncode}): {(p.stdout or '')[-1200:]}")
    return p.stdout or ""


def tg(method, http_timeout=60, **params):
    r = requests.post(f"{API}/{method}", json=params, timeout=http_timeout)
    d = r.json()
    if not d.get("ok"):
        raise RuntimeError(f"Telegram {method} failed ({d.get('error_code')}): {d.get('description')}")
    return d["result"]


def send_message(chat_id, text):
    try:
        return tg("sendMessage", chat_id=chat_id, text=text[:4000], disable_web_page_preview=True)
    except Exception as e:
        log.warning("sendMessage failed: %s", e)
        return None


def send_video(chat_id, path, caption):
    with open(path, "rb") as fh:
        r = requests.post(
            f"{API}/sendVideo",
            data={"chat_id": chat_id, "caption": caption[:1000], "supports_streaming": "true"},
            files={"video": (path.name, fh, "video/mp4")},
            timeout=900,
        )
    d = r.json()
    if not d.get("ok"):
        raise RuntimeError(f"sendVideo failed: {d.get('description')}")


def load_state():
    if STATE_PATH.exists():
        try:
            d = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                d.setdefault("offset", 0)
                d.setdefault("processed", [])
                d.setdefault("last_auto_gen", 0)
                d.setdefault("last_slot", "")
                d.setdefault("queue", [])
                d.setdefault("used_themes", [])
                return d
        except Exception as e:
            log.warning("bad state: %s", e)
    return {
        "offset": 0, "processed": [], "last_auto_gen": 0,
        "last_slot": "", "queue": [], "used_themes": [],
    }


def save_state(state):
    try:
        tmp = STATE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(STATE_PATH)
    except Exception as e:
        log.warning("save_state: %s", e)


# --------------------------------------------------------------------------- #
# Character cutout extraction (GrabCut) + Sprites
# --------------------------------------------------------------------------- #

def grabcut_crop(bgr_img, rect_frac=(0.12, 0.06, 0.76, 0.90)):
    h, w = bgr_img.shape[:2]
    x0 = int(w * rect_frac[0])
    y0 = int(h * rect_frac[1])
    rw = int(w * rect_frac[2])
    rh = int(h * rect_frac[3])
    mask = np.zeros((h, w), np.uint8)
    bgd = np.zeros((1, 65), np.float64)
    fgd = np.zeros((1, 65), np.float64)
    try:
        cv2.grabCut(bgr_img, mask, (x0, y0, rw, rh), bgd, fgd, 5, cv2.GC_INIT_WITH_RECT)
        fg = np.where((mask == 1) | (mask == 3), 255, 0).astype(np.uint8)
    except Exception as e:
        log.warning("grabCut failed: %s", e)
        fg = np.zeros((h, w), np.uint8)
        fg[y0:y0 + rh, x0:x0 + rw] = 255

    # Clean mask
    kernel = np.ones((7, 7), np.uint8)
    fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, kernel, iterations=2)
    fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, kernel, iterations=1)
    fg = cv2.GaussianBlur(fg, (9, 9), 0)

    # Fallback if grabCut returned tiny mask
    if np.count_nonzero(fg > 128) < h * w * 0.08:
        fg = np.zeros((h, w), np.uint8)
        cv2.ellipse(fg, (w // 2, int(h * 0.55)), (int(w * 0.40), int(h * 0.42)), 0, 0, 360, 255, -1)
        fg = cv2.GaussianBlur(fg, (15, 15), 0)

    ys, xs = np.where(fg > 40)
    if len(xs) < 20 or len(ys) < 20:
        return None
    x1, x2 = max(0, xs.min() - 4), min(w, xs.max() + 4)
    y1, y2 = max(0, ys.min() - 4), min(h, ys.max() + 4)

    rgba = cv2.cvtColor(bgr_img, cv2.COLOR_BGR2BGRA)
    rgba[:, :, 3] = fg
    crop = rgba[y1:y2, x1:x2]
    return Image.fromarray(cv2.cvtColor(crop, cv2.COLOR_BGRA2RGBA), "RGBA")


def build_character_sprites():
    """Extract char1 (beanie) and char2 (Nike cap) once and cache as PNGs."""
    s1 = SPRITE_DIR / "char1.png"
    s2 = SPRITE_DIR / "char2.png"
    if s1.exists() and s2.exists() and s1.stat().st_size > 3000 and s2.stat().st_size > 3000:
        return Image.open(s1).convert("RGBA"), Image.open(s2).convert("RGBA")

    # Allow user-uploaded transparent sprites to take priority
    if Path("char1.png").exists() and Path("char2.png").exists():
        c1 = Image.open("char1.png").convert("RGBA")
        c2 = Image.open("char2.png").convert("RGBA")
        c1.save(s1)
        c2.save(s2)
        return c1, c2

    ref_path = None
    for cand in ("ref_char1.jpg", "ref_char2.jpg"):
        if Path(cand).exists():
            ref_path = Path(cand)
            break
    if ref_path is None:
        raise RuntimeError("ref_char1.jpg not found in repo root")

    img_bgr = cv2.imread(str(ref_path))
    h, w = img_bgr.shape[:2]

    # Character 1: left half lower/mid region
    left_crop = img_bgr[int(h * 0.30):int(h * 0.99), int(w * 0.04):int(w * 0.55)]
    # Character 2: right half lower/mid region
    right_crop = img_bgr[int(h * 0.30):int(h * 0.99), int(w * 0.45):int(w * 0.97)]

    c1 = grabcut_crop(left_crop, (0.08, 0.08, 0.84, 0.88))
    c2 = grabcut_crop(right_crop, (0.08, 0.08, 0.84, 0.88))

    if c1 is None:
        c1 = Image.fromarray(cv2.cvtColor(left_crop, cv2.COLOR_BGR2RGBA), "RGBA")
    if c2 is None:
        c2 = Image.fromarray(cv2.cvtColor(right_crop, cv2.COLOR_BGR2RGBA), "RGBA")

    # Normalize height to 640px for crisp compositing
    def norm(im):
        ratio = 640.0 / max(1, im.height)
        nw = max(120, int(im.width * ratio))
        return im.resize((nw, 640), Image.LANCZOS)

    c1 = norm(c1)
    c2 = norm(c2)
    c1.save(s1)
    c2.save(s2)
    log.info("sprites built: c1=%s c2=%s", c1.size, c2.size)
    return c1, c2


# --------------------------------------------------------------------------- #
# Audio synthesis (Saudi dialogue + separate laughs + SFX + music)
# --------------------------------------------------------------------------- #

async def _edge_save(text, voice, out_mp3, rate):
    import edge_tts
    comm = edge_tts.Communicate(text, voice, rate=rate)
    buf = bytearray()
    async for chunk in comm.stream():
        if chunk["type"] == "audio":
            buf.extend(chunk["data"])
    out_mp3.write_bytes(buf)


def synth_line(text, speaker, out_mp3, is_laugh=False):
    voice, rate = VOICE_MAP.get(speaker, VOICE_MAP["m1"])
    if is_laugh:
        rate = "+8%"
    for attempt in range(3):
        try:
            asyncio.run(_edge_save(text, voice, out_mp3, rate))
            if out_mp3.exists() and out_mp3.stat().st_size > 800:
                return True
        except Exception as e:
            log.warning("edge-tts %s try%d: %s", voice, attempt + 1, e)
            time.sleep(0.8)
    try:
        from gtts import gTTS
        gTTS(text=text, lang="ar", slow=False).save(str(out_mp3))
        return out_mp3.exists()
    except Exception as e:
        log.error("gTTS failed: %s", e)
        return False


def mp3_to_wav(mp3, wav, workdir):
    run(["ffmpeg", "-y", "-i", str(mp3), "-ar", str(SR), "-ac", "1",
         "-c:a", "pcm_s16le", str(wav)], timeout=90, check=False, cwd=workdir)
    return wav.exists() and wav.stat().st_size > 200


def read_wav(path):
    with wave.open(str(path), "rb") as wf:
        raw = wf.readframes(wf.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def write_wav(arr, path):
    arr = np.clip(arr, -1.0, 1.0)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes((arr * 32767.0).astype(np.int16).tobytes())


def trim_silence(arr, thresh=0.012, pad=0.02):
    if len(arr) == 0:
        return arr
    idx = np.where(np.abs(arr) > thresh)[0]
    if len(idx) == 0:
        return arr[:0]
    a = max(0, int(idx[0] - pad * SR))
    b = min(len(arr), int(idx[-1] + pad * SR))
    return arr[a:b]


def fit_to_slot(pcm, max_slot_sec):
    dur = len(pcm) / SR
    if dur <= max_slot_sec * 1.03:
        return pcm
    tempo = min(1.25, dur / max_slot_sec)
    target_len = int(len(pcm) / tempo)
    idx = np.linspace(0, len(pcm) - 1, target_len).astype(np.int64)
    return pcm[idx]


def make_music(total_dur):
    n = int(max(total_dur, 1.0) * SR)
    buf = np.zeros(n, dtype=np.float32)
    bpm = 100.0
    beat = 60.0 / bpm
    step = beat * 0.5
    sf = int(step * SR)
    notes = [196.0, 246.94, 293.66, 261.63, 220.0, 261.63, 293.66, 329.63]
    k = 0
    for start in range(0, n, sf):
        seg = min(sf, n - start)
        tt = np.arange(seg) / SR
        env = np.exp(-tt * 7.0) * (1 - np.exp(-tt * 55))
        f0 = notes[k % len(notes)]
        val = (np.sin(2 * np.pi * f0 * tt) + 0.28 * np.sin(4 * np.pi * f0 * tt)) * env * 0.07
        buf[start:start + seg] += val
        if k % 2 == 0:
            kk = min(int(0.12 * SR), n - start)
            tk = np.arange(kk) / SR
            fk = 95 * np.exp(-tk * 12) + 42
            pk = 2 * np.pi * np.cumsum(fk) / SR
            buf[start:start + kk] += (0.05 * np.exp(-tk * 22) * np.sin(pk)).astype(np.float32)
        k += 1
    return buf


def sfx_boom():
    t = np.arange(int(0.42 * SR)) / SR
    freq = 115 * np.exp(-t * 4.0) + 38
    phase = 2 * np.pi * np.cumsum(freq) / SR
    return (0.65 * np.exp(-t * 6.0) * np.sin(phase)).astype(np.float32)


def place_into(master, start_idx, samples):
    if start_idx < 0:
        start_idx = 0
    end = min(len(master), start_idx + len(samples))
    if end > start_idx:
        master[start_idx:end] += samples[:end - start_idx]


def normalize_peak(arr, peak=0.9):
    m = float(np.max(np.abs(arr))) if len(arr) else 0.0
    if m > 1e-6:
        arr = arr * (peak / m)
    return np.clip(arr, -1.0, 1.0)


def build_audio_and_timeline(dialogue, total_dur, workdir):
    """
    Build mixed audio and return:
      - audio_wav path
      - events: list of {start, end, speaker_idx (0 or 1), is_laugh, pcm}
      - master_pcm (mixed)
    """
    master = np.zeros(int(total_dur * SR), dtype=np.float32)
    events = []
    cursor = int(0.25 * SR)
    boom = sfx_boom()

    for i, (spk, text, pause, is_laugh) in enumerate(dialogue):
        mp3 = Path(workdir) / f"d_{i}.mp3"
        wav = Path(workdir) / f"d_{i}.wav"
        if not synth_line(text, spk, mp3, is_laugh=is_laugh):
            continue
        if not mp3_to_wav(mp3, wav, workdir):
            continue
        x = trim_silence(read_wav(wav))
        if len(x) < 250:
            continue

        remaining = len(master) - cursor
        if remaining < int(0.35 * SR):
            break
        max_slot = min(remaining / SR, 3.6 if not is_laugh else 1.8)
        x = fit_to_slot(x, max_slot)

        start_s = cursor / SR
        end_s = start_s + len(x) / SR
        spk_idx = 0 if spk == "m1" else 1
        events.append({
            "start": start_s,
            "end": end_s,
            "speaker_idx": spk_idx,
            "is_laugh": is_laugh,
            "pcm": x.copy(),
        })

        place_into(master, cursor, x)
        if i == 0:
            place_into(master, max(0, cursor - int(0.04 * SR)), boom * 0.25)

        pause_frames = int((0.10 if is_laugh else pause) * SR)
        cursor += len(x) + pause_frames

    music = make_music(total_dur)
    place_into(master, 0, music[:len(master)] * 0.40)
    master = normalize_peak(master, 0.9)

    audio_wav = Path(workdir) / "dialogue_audio.wav"
    write_wav(master, audio_wav)
    return audio_wav, events, master


# --------------------------------------------------------------------------- #
# Per-frame animation envelopes (Lip-Sync & Laugh)
# --------------------------------------------------------------------------- #

def build_envelopes(events, master_pcm, total_dur):
    n_frames = int(total_dur * FPS)
    env0 = np.zeros(n_frames, dtype=np.float32)
    env1 = np.zeros(n_frames, dtype=np.float32)
    laugh_env = np.zeros(n_frames, dtype=np.float32)
    spf = SR // FPS

    for ev in events:
        pcm = ev["pcm"]
        start_f = int(ev["start"] * FPS)
        end_f = min(n_frames, int(ev["end"] * FPS) + 2)
        for fi in range(max(0, start_f), end_f):
            loc = fi - start_f
            s0 = loc * spf
            s1 = min(len(pcm), s0 + spf)
            if s1 <= s0:
                continue
            rms = float(np.sqrt(np.mean(pcm[s0:s1] ** 2)))
            amp = min(1.0, rms * 7.5)
            if amp > 0.05:
                if ev["is_laugh"]:
                    laugh_env[fi] = max(laugh_env[fi], amp)
                else:
                    if ev["speaker_idx"] == 0:
                        env0[fi] = max(env0[fi], amp)
                    else:
                        env1[fi] = max(env1[fi], amp)

    # Smooth envelopes
    def smooth(a, k=3):
        if len(a) < k:
            return a
        kernel = np.ones(k, dtype=np.float32) / k
        return np.convolve(a, kernel, mode="same")
    return smooth(env0), smooth(env1), smooth(laugh_env)


# --------------------------------------------------------------------------- #
# Background generation + procedural fallback
# --------------------------------------------------------------------------- #

def fetch_theme_backgrounds(theme):
    paths = []
    for idx, prompt in enumerate(theme["bg_prompts"]):
        out = BG_DIR / f"{theme['name']}_{idx}.jpg"
        if out.exists() and out.stat().st_size > 15000:
            paths.append(out)
            continue
        try:
            enc = urllib.parse.quote(prompt[:450])
            seed = abs(hash(theme["name"] + str(idx))) % 99999
            url = f"https://image.pollinations.ai/prompt/{enc}?width=720&height=1280&seed={seed}&nologo=true&model=flux"
            r = requests.get(url, timeout=35, headers={"User-Agent": "Mozilla/5.0"})
            if r.status_code == 200 and len(r.content) > 12000:
                out.write_bytes(r.content)
                im = Image.open(out).convert("RGB").resize((W, H), Image.LANCZOS)
                im.save(out, quality=92)
                paths.append(out)
                continue
        except Exception as e:
            log.warning("bg fetch failed %s[%d]: %s", theme["name"], idx, e)
        paths.append(None)
    return paths


def procedural_bg(theme, idx=0):
    c1, c2 = theme["palette"]
    arr = np.zeros((H, W, 3), dtype=np.uint8)
    t = np.linspace(0, 1, H)[:, None, None]
    arr[:, :] = (np.array(c1) * (1 - t) + np.array(c2) * t).astype(np.uint8)
    img = Image.fromarray(arr, "RGB")
    d = ImageDraw.Draw(img, "RGBA")
    rng = random.Random(hash(theme["name"]) + idx * 31)

    # Horizon / skyline / mountains / sea depending on theme
    horizon = int(H * (0.52 + 0.06 * (idx % 3)))
    d.rectangle((0, horizon, W, H), fill=(c2[0] // 2, c2[1] // 2, c2[2] // 2, 220))

    for i in range(14):
        bx = int(i * (W / 12) + rng.randint(-15, 15))
        bw = rng.randint(38, 78)
        bh = rng.randint(110, 340)
        d.rectangle((bx, horizon - bh, bx + bw, horizon), fill=(18, 22, 40, 240))
        for wy in range(horizon - bh + 18, horizon - 16, 34):
            if rng.random() > 0.35:
                d.rectangle((bx + 12, wy, bx + 24, wy + 14), fill=(255, 214, 110, 210))
                d.rectangle((bx + 40, wy, bx + 52, wy + 14), fill=(120, 225, 255, 180))

    # Glowing lights
    for _ in range(55):
        x = rng.randint(0, W)
        y = rng.randint(0, horizon)
        r = rng.randint(4, 20)
        col = (rng.randint(160, 255), rng.randint(150, 255), rng.randint(110, 255), rng.randint(40, 130))
        d.ellipse((x - r, y - r, x + r, y + r), fill=col)
    return img.filter(ImageFilter.GaussianBlur(radius=1.2))


# --------------------------------------------------------------------------- #
# Rigging & Compositing helpers
# --------------------------------------------------------------------------- #

def warp_jaw(head_rgba, jaw_open):
    """Stretch lower part of head smoothly downward to animate talking/laughing."""
    if jaw_open <= 0.02:
        return head_rgba
    arr = np.array(head_rgba)
    h, w, _ = arr.shape
    extra = int(h * 0.20 * jaw_open)
    if extra <= 0:
        return head_rgba
    out = np.zeros((h + extra, w, 4), dtype=np.uint8)
    split = int(h * 0.56)
    out[:split] = arr[:split]
    lower_src = arr[split:]
    lh = lower_src.shape[0]
    if lh <= 1:
        out[split:] = lower_src
        return Image.fromarray(out, "RGBA")
    lower_dst_h = lh + extra
    # Vertical stretch of lower jaw
    ys_src = np.linspace(0, lh - 1, lower_dst_h).astype(np.int32)
    stretched = lower_src[ys_src]
    out[split:split + lower_dst_h] = stretched
    return Image.fromarray(out, "RGBA")


def rotate_sprite(im, deg):
    if abs(deg) < 0.05:
        return im
    return im.rotate(deg, resample=Image.BILINEAR, expand=True)


def paste_sprite_onto(bg_np, sprite_rgba, cx, cy, scale=1.0, tilt=0.0):
    """Fast numpy alpha paste of RGBA sprite centered at (cx, cy)."""
    if abs(tilt) > 0.05:
        sprite_rgba = sprite_rgba.rotate(tilt, resample=Image.BILINEAR, expand=True)
    if abs(scale - 1.0) > 0.01:
        nw = max(10, int(sprite_rgba.width * scale))
        nh = max(10, int(sprite_rgba.height * scale))
        sprite_rgba = sprite_rgba.resize((nw, nh), Image.BILINEAR)

    arr = np.array(sprite_rgba)
    sh, sw, _ = arr.shape
    x0 = int(cx - sw / 2)
    y0 = int(cy - sh / 2)
    x1, y1 = x0 + sw, y0 + sh

    # Clip to screen
    sx0 = max(0, -x0)
    sy0 = max(0, -y0)
    dx0 = max(0, x0)
    dy0 = max(0, y0)
    dx1 = min(W, x1)
    dy1 = min(H, y1)
    if dx1 <= dx0 or dy1 <= dy0:
        return

    src = arr[sy0:sy0 + (dy1 - dy0), sx0:sx0 + (dx1 - dx0)].astype(np.float32)
    alpha = (src[:, :, 3:4] / 255.0)
    dst = bg_np[dy0:dy1, dx0:dx1].astype(np.float32)
    bg_np[dy0:dy1, dx0:dx1] = (src[:, :, :3] * alpha + dst * (1.0 - alpha)).astype(np.uint8)


# --------------------------------------------------------------------------- #
# Weather / Atmosphere particle renderer
# --------------------------------------------------------------------------- #

class ParticleSystem:
    def __init__(self, weather, seed=0):
        self.weather = weather
        rng = random.Random(seed)
        self.parts = []
        count = 130 if weather in ("rain", "snow", "fire", "dust") else 75
        for _ in range(count):
            self.parts.append({
                "x": rng.uniform(0, W),
                "y": rng.uniform(0, H),
                "vx": rng.uniform(-3.5, 3.5),
                "vy": rng.uniform(6, 18) if weather in ("rain", "snow") else rng.uniform(-6, -1.5),
                "r": rng.uniform(1.8, 5.5),
                "a": rng.uniform(0.25, 0.8),
                "ph": rng.uniform(0, 6.28),
            })

    def draw(self, img_pil, t):
        d = ImageDraw.Draw(img_pil, "RGBA")
        w = self.weather
        for p in self.parts:
            if w == "rain":
                x = (p["x"] - t * 340 * 0.28) % W
                y = (p["y"] + t * 680) % H
                d.line((x, y, x - 8, y + 34), fill=(200, 230, 255, int(200 * p["a"])), width=2)
            elif w == "snow":
                x = (p["x"] + math.sin(t * 2 + p["ph"]) * 40) % W
                y = (p["y"] + t * 140) % H
                r = p["r"] * 1.1
                d.ellipse((x - r, y - r, x + r, y + r), fill=(245, 250, 255, int(230 * p["a"])))
            elif w == "fire":
                x = (p["x"] + math.sin(t * 4 + p["ph"]) * 35) % W
                y = (H - 160 - ((t * 180 + p["y"]) % 900))
                r = p["r"] * (1.0 + 0.3 * math.sin(t * 12 + p["ph"]))
                col = (255, int(120 + 90 * p["a"]), 30, int(220 * p["a"]))
                d.ellipse((x - r, y - r, x + r, y + r), fill=col)
            elif w == "dust":
                x = (p["x"] + t * 55) % W
                y = (p["y"] + math.sin(t * 2 + p["ph"]) * 25) % H
                r = p["r"]
                d.ellipse((x - r, y - r, x + r, y + r), fill=(255, 235, 190, int(120 * p["a"])))
            else:  # sparks / bokeh
                x = (p["x"] + math.sin(t * 1.8 + p["ph"]) * 45) % W
                y = (p["y"] - t * 45 * (0.4 + p["a"])) % H
                r = p["r"] * 1.4
                col = (255, 225, 140, int(170 * (0.5 + 0.5 * math.sin(t * 4 + p["ph"]))))
                d.ellipse((x - r, y - r, x + r, y + r), fill=col)


# --------------------------------------------------------------------------- #
# Frame renderer (5 shots, camera movement, lip-sync, laugh shake)
# --------------------------------------------------------------------------- #

def render_cartoon_video(theme, sprites, events, audio_wav, total_dur, workdir):
    c1, c2 = sprites
    n_frames = int(total_dur * FPS)
    env0, env1, laugh_env = build_envelopes(events, None, total_dur)

    bgs_raw = fetch_theme_backgrounds(theme)
    bgs = []
    for i, p in enumerate(bgs_raw):
        if p is not None and p.exists():
            bgs.append(Image.open(p).convert("RGB").resize((W, H), Image.LANCZOS))
        else:
            bgs.append(procedural_bg(theme, i))
    while len(bgs) < SHOT_COUNT:
        bgs.append(bgs[-1])

    particles = ParticleSystem(theme.get("weather", "sparks"), seed=abs(hash(theme["name"])) % 9999)

    out = Path(workdir) / "cartoon_output.mp4"
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
        "-i", str(audio_wav),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", str(SR), "-ac", "2",
        "-af", "loudnorm=I=-14:TP=-1.5:LRA=11",
        "-t", f"{total_dur:.3f}", "-shortest", "-movflags", "+faststart", str(out),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    frames_per_shot = int(SHOT_SEC * FPS)

    try:
        for fi in range(n_frames):
            t = fi / FPS
            shot = min(SHOT_COUNT - 1, fi // frames_per_shot)
            shot_local_t = (fi % frames_per_shot) / FPS  # 0..5s inside shot

            # Camera zoom & pan per shot
            zoom = 1.08 + 0.04 * math.sin(shot_local_t * 0.9 + shot)
            nw, nh = int(W * zoom), int(H * zoom)
            bg = bgs[shot].resize((nw, nh), Image.BILINEAR)
            ox = int((nw - W) * (0.5 + 0.14 * math.sin(shot_local_t * 0.7 + shot * 1.3)))
            oy = int((nh - H) * (0.5 + 0.10 * math.cos(shot_local_t * 0.6 + shot)))
            bg = bg.crop((ox, oy, ox + W, oy + H))

            frame_np = np.array(bg, dtype=np.uint8)

            # Character motion dynamics
            a0 = float(env0[fi])
            a1 = float(env1[fi])
            la = float(laugh_env[fi])

            # Shot framing:
            # 0: wide both, 1: focus char1, 2: focus char2, 3: close-up both laughing, 4: wide outro
            if shot == 0:
                cx1, cy1, s1 = W * 0.30, H * 0.68, 0.92
                cx2, cy2, s2 = W * 0.70, H * 0.68, 0.92
            elif shot == 1:
                cx1, cy1, s1 = W * 0.42, H * 0.66, 1.18
                cx2, cy2, s2 = W * 0.82, H * 0.72, 0.82
            elif shot == 2:
                cx1, cy1, s1 = W * 0.18, H * 0.72, 0.82
                cx2, cy2, s2 = W * 0.58, H * 0.66, 1.18
            elif shot == 3:
                cx1, cy1, s1 = W * 0.32, H * 0.65, 1.22
                cx2, cy2, s2 = W * 0.68, H * 0.65, 1.22
            else:
                cx1, cy1, s1 = W * 0.33, H * 0.67, 0.96
                cx2, cy2, s2 = W * 0.67, H * 0.67, 0.96

            # Global shot cut punch-in
            if shot_local_t < 0.18:
                punch = 1.06 - 0.06 * (shot_local_t / 0.18)
                s1 *= punch
                s2 *= punch

            # Bounce / laugh shake
            common_bob = math.sin(t * 4.2) * 5.0
            laugh_shake = math.sin(t * 28.0) * 7.0 * la

            # Character 1
            jaw1 = min(1.0, a0 * 1.15 + la * 0.35)
            head1 = c1.crop((0, 0, c1.width, int(c1.height * 0.44)))
            body1 = c1.crop((0, int(c1.height * 0.40), c1.width, c1.height))
            head1_anim = warp_jaw(head1, jaw1)
            tilt1 = math.sin(t * 3.4) * 3.2 + (math.sin(t * 20) * 2.5 * a0) + (math.sin(t * 26) * 4.0 * la)
            by1 = cy1 + common_bob + laugh_shake * 0.8 - (a0 * 6.0)
            # Paste body then head
            body1_s = body1.resize((int(body1.width * s1), int(body1.height * s1)), Image.BILINEAR)
            paste_sprite_onto(frame_np, body1_s, cx1, by1 + body1_s.height * 0.18, 1.0, math.sin(t * 2.5) * 1.5)
            paste_sprite_onto(frame_np, head1_anim, cx1 + math.sin(t * 3.0) * 5, by1 - body1_s.height * 0.34, s1 * 1.03, tilt1)

            # Character 2
            jaw2 = min(1.0, a1 * 1.15 + la * 0.35)
            head2 = c2.crop((0, 0, c2.width, int(c2.height * 0.44)))
            body2 = c2.crop((0, int(c2.height * 0.40), c2.width, c2.height))
            head2_anim = warp_jaw(head2, jaw2)
            tilt2 = -math.sin(t * 3.2 + 1.0) * 3.2 + (math.sin(t * 21 + 1) * 2.5 * a1) + (math.sin(t * 27 + 1) * 4.0 * la)
            by2 = cy2 + common_bob + laugh_shake * 0.8 - (a1 * 6.0)
            body2_s = body2.resize((int(body2.width * s2), int(body2.height * s2)), Image.BILINEAR)
            paste_sprite_onto(frame_np, body2_s, cx2, by2 + body2_s.height * 0.18, 1.0, -math.sin(t * 2.5 + 0.7) * 1.5)
            paste_sprite_onto(frame_np, head2_anim, cx2 + math.sin(t * 3.1 + 0.8) * 5, by2 - body2_s.height * 0.34, s2 * 1.03, tilt2)

            # Theme lighting tint (subtle)
            light = theme.get("lighting", "neon")
            if light == "fire":
                flicker = 0.07 * (0.5 + 0.5 * math.sin(t * 18.0))
                frame_np = np.clip(frame_np.astype(np.float32) + np.array([55 * flicker, 25 * flicker, 0]), 0, 255).astype(np.uint8)
            elif light == "golden":
                frame_np = np.clip(frame_np.astype(np.float32) + np.array([18, 10, -4]), 0, 255).astype(np.uint8)
            elif light == "neon":
                frame_np = np.clip(frame_np.astype(np.float32) + np.array([4, 6, 18]), 0, 255).astype(np.uint8)

            frame_pil = Image.fromarray(frame_np, "RGB")
            particles.draw(frame_pil, t)

            # Subtle vignette for cinematic look
            vignette = Image.new("L", (W, H), 0)
            vd = ImageDraw.Draw(vignette)
            vd.ellipse((-W * 0.25, -H * 0.15, W * 1.25, H * 1.15), fill=255)
            vignette = vignette.filter(ImageFilter.GaussianBlur(radius=90))
            black = Image.new("RGB", (W, H), (0, 0, 0))
            frame_pil = Image.composite(frame_pil, black, vignette.point(lambda p: 190 + p // 4))

            proc.stdin.write(frame_pil.tobytes())
    finally:
        try:
            proc.stdin.close()
        except Exception:
            pass
        err = proc.stderr.read().decode(errors="ignore") if proc.stderr else ""
        rc = proc.wait(timeout=600)
        if rc != 0:
            raise RuntimeError(f"ffmpeg render failed: {err[-1000:]}")

    if not out.exists() or out.stat().st_size < 10_000:
        raise RuntimeError("فشل إنتاج الفيديو النهائي")
    return out


# --------------------------------------------------------------------------- #
# Job runner
# --------------------------------------------------------------------------- #

def generate_cartoon_video(state, target_chat, theme_idx=None, is_auto=False):
    workdir = Path(tempfile.mkdtemp(prefix="cartoon_", dir=str(CACHE_DIR)))
    try:
        if not is_auto:
            send_message(target_chat, "🎬 جارٍ تجهيز الفيديو الكرتوني المتحرك (شخصيتان + صوت سعودي)...")

        sprites = build_character_sprites()

        used = set(state.get("used_themes") or [])
        avail = [i for i in range(len(THEMES)) if i not in used]
        if not avail:
            used.clear()
            avail = list(range(len(THEMES)))
        idx = random.choice(avail) if theme_idx is None else theme_idx % len(THEMES)
        th = THEMES[idx]
        used.add(idx)
        state["used_themes"] = sorted(used)[-100:]
        log.info("theme: %s", th["name"])

        audio_wav, events, _ = build_audio_and_timeline(th["dialogue"], TOTAL_DUR, workdir)
        out = render_cartoon_video(th, sprites, events, audio_wav, TOTAL_DUR, workdir)

        # Shrink if needed
        if out.stat().st_size > TG_MAX_UPLOAD:
            small = Path(workdir) / "small.mp4"
            run(["ffmpeg", "-y", "-i", str(out), "-vf", "scale=-2:960",
                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "27",
                 "-c:a", "copy", "-movflags", "+faststart", str(small)], timeout=600)
            if small.exists():
                out = small

        if is_auto:
            state["last_auto_gen"] = int(time.time())
        save_state(state)

        caption = f"🎬 كوميديا كرتونية متحركة — {th['name']} | صوت سعودي"
        send_video(target_chat, out, caption)
        send_message(target_chat, "✅ تم إرسال الفيديو بنجاح!")

    except Exception as e:
        log.exception("generation failed")
        send_message(target_chat, f"❌ فشل توليد الفيديو:\n{e}")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# --------------------------------------------------------------------------- #
# Telegram updates & queue
# --------------------------------------------------------------------------- #

def get_updates(offset):
    params = {"timeout": 0, "limit": 100, "allowed_updates": ["message"]}
    if offset:
        params["offset"] = offset
    return tg("getUpdates", http_timeout=30, **params) or []


def handle_update(update):
    msg = update.get("message") or update.get("edited_message")
    if not msg:
        return None
    chat = msg.get("chat") or {}
    chat_id = str(chat.get("id"))
    chat_type = chat.get("type", "")
    text = (msg.get("text") or msg.get("caption") or "").strip()
    norm = text.strip().lower()

    if chat_id != str(CHAT_ID) and chat_type != "private":
        return None

    if norm in ("/ping", "ping"):
        send_message(chat_id, "pong ✅ البوت يعمل")
        return None
    if norm in ("/start", "/help", "help"):
        send_message(chat_id, HELP_TEXT)
        return None

    clean_cmd = norm.strip("/").strip()
    if clean_cmd in ("new", "جديد", "فيديو"):
        return {"chat_id": chat_id, "mode": "auto"}

    return None


def main():
    try:
        tg("deleteWebhook")
    except Exception as e:
        log.warning("deleteWebhook: %s", e)

    state = load_state()
    offset = int(state.get("offset") or 0)
    processed = set(state.get("processed") or [])
    queue = list(state.get("queue") or [])
    log.info("state: offset=%s queue=%d", offset, len(queue))

    try:
        updates = get_updates(offset)
    except Exception as e:
        log.error("getUpdates failed: %s", e)
        updates = []

    for upd in updates:
        uid = int(upd.get("update_id", 0))
        if uid not in processed:
            try:
                job = handle_update(upd)
                if job:
                    queue.append(job)
            except Exception:
                log.exception("update error %s", uid)
            processed.add(uid)
        offset = max(offset, uid + 1)
        state["offset"] = offset
        state["processed"] = sorted(processed)[-200:]
        state["queue"] = queue
        save_state(state)

    # 1) Process queue
    if queue:
        todo = min(len(queue), MAX_JOBS_PER_RUN)
        for _ in range(todo):
            job = queue.pop(0)
            state["queue"] = queue
            save_state(state)
            generate_cartoon_video(state, job["chat_id"], is_auto=False)
            state["queue"] = queue
            save_state(state)
        if queue:
            send_message(CHAT_ID, f"⏳ بقي {len(queue)} طلب في الطابور، سيتم معالجتها في الدورة القادمة.")
        return

    # 2) Daily schedule (2 videos/day: 09:00 and 18:00 Riyadh)
    if AUTO_GENERATE:
        now = datetime.now(ZoneInfo(TIMEZONE))
        last_slot = state.get("last_slot") or ""
        for slot in AUTO_SLOTS:
            hh, mm = map(int, slot.split(":"))
            target = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            slot_key = f"{now.date().isoformat()} {slot}"
            if now >= target and slot_key != last_slot:
                for _ in range(max(1, VIDEOS_PER_SLOT)):
                    queue.append({"chat_id": CHAT_ID, "mode": "auto"})
                state["last_slot"] = slot_key
                state["queue"] = queue
                save_state(state)
                todo = min(len(queue), MAX_JOBS_PER_RUN)
                for _ in range(todo):
                    job = queue.pop(0)
                    state["queue"] = queue
                    save_state(state)
                    generate_cartoon_video(state, job["chat_id"], is_auto=True)
                    state["queue"] = queue
                    save_state(state)
                break

    log.info("run finished.")


if __name__ == "__main__":
    main()
