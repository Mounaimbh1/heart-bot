#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AI Comedy Video Bot — Multi-Fallback Edition (100% Free on GitHub Actions).

Features:
- Primary: Agnes AI Video 2.5 Flash (official API) with multi-model & 503/429 retry.
- Secondary: Dynamic local motion fallback (Pollinations scene + reference characters
  + animated camera/weather/particles/bounce) so the bot NEVER fails on queue full.
- Saudi comedic dialogue (ar-SA-HamedNeural / ar-SA-ZariyahNeural + Gulf fallbacks),
  separate human-like laugh clips, SFX, soft music, precise 20-25s timing.
- Daily new location/theme while keeping the same two characters.
- Sends 2 videos/day (09:00 & 18:00 Riyadh) + on-demand /new with persistent queue.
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
log = logging.getLogger("ai_comedy_bot")

BOT_TOKEN = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
CHAT_ID = (os.environ.get("TELEGRAM_CHAT_ID") or "").strip()
AGNES_API_KEY = (os.environ.get("AGNES_API_KEY") or "").strip()

if not BOT_TOKEN or not CHAT_ID:
    log.error("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are required.")
    sys.exit(1)

API = f"https://api.telegram.org/bot{BOT_TOKEN}"

STATE_PATH = Path(os.environ.get("STATE_FILE", "bot_state.json"))
CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "aibot"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
LAUGH_DIR = CACHE_DIR / "laughs"
LAUGH_DIR.mkdir(parents=True, exist_ok=True)

AUTO_GENERATE = os.environ.get("AUTO_GENERATE", "1") == "1"
AUTO_SLOTS = [s.strip() for s in (os.environ.get("AUTO_SLOTS") or "09:00,18:00").split(",") if s.strip()]
VIDEOS_PER_SLOT = int(os.environ.get("VIDEOS_PER_SLOT", "1"))
TIMEZONE = os.environ.get("TIMEZONE", "Asia/Riyadh")
MAX_JOBS_PER_RUN = int(os.environ.get("MAX_JOBS_PER_RUN", "1"))
ALLOW_LOCAL_FALLBACK = os.environ.get("ALLOW_LOCAL_FALLBACK", "1") == "1"

TG_MAX_UPLOAD = 50 * 1024 * 1024
SR = 44100
CLIP_SECONDS = 5
N_CLIPS = 5
TARGET_DURATION = float(N_CLIPS * CLIP_SECONDS)  # 25s

GITHUB_REPO = os.environ.get("GITHUB_REPOSITORY", "Mounaimbh1/heart-bot")
RAW_BRANCH = "main"
REF_CHAR1_URL = f"https://raw.githubusercontent.com/{GITHUB_REPO}/{RAW_BRANCH}/ref_char1.jpg"
REF_CHAR2_URL = f"https://raw.githubusercontent.com/{GITHUB_REPO}/{RAW_BRANCH}/ref_char2.jpg"

# --------------------------------------------------------------------------- #
# Saudi Voices
# --------------------------------------------------------------------------- #

VOICE_MAP = {
    "m1": ("ar-SA-HamedNeural", "+3%"),     # Saudi male energetic
    "m2": ("ar-SA-ZariyahNeural", "+4%"),   # Saudi female
    "m3": ("ar-AE-HamdanNeural", "+2%"),    # Gulf male fallback
    "m4": ("ar-KW-FahedNeural", "+1%"),     # Kuwaiti male fallback
}

# --------------------------------------------------------------------------- #
# Daily Themes & Saudi Comedic Dialogue
# Format: (speaker, text, pause_after_sec)
# --------------------------------------------------------------------------- #

THEMES = [
    {
        "name": "tokyo_ramen",
        "prompt": (
            "Two funny cartoon young men wearing black puffer jackets, sunglasses, sneakers; "
            "one wears a black beanie, the other wears a black baseball cap. "
            "Standing in a rainy neon-lit Tokyo street at night with glowing Japanese signs and ramen shops, "
            "cinematic realistic lighting, 9:16 vertical, ultra detailed, consistent characters."
        ),
        "fallback_prompt": "rainy neon Tokyo street at night, ramen shops, glowing signs, anime realistic style, 9:16",
        "dialogue": [
            ("m1", "يا جماعة الخير شوفوا هالزحمة!", 0.25),
            ("m2", "واااع! وش هالمكان كأنه فيلم!", 0.25),
            ("m3", "هههههههههه", 0.15),
            ("m2", "أقول وش رايك نطلب رامن؟", 0.25),
            ("m1", "والله إنك جوعان من الصبح!", 0.25),
            ("m2", "ههههههههه من جد!", 0.20),
            ("m1", "تابعنا يا جماعة عشان يجيك كل جديد!", 0.25),
        ],
    },
    {
        "name": "santorini_sunset",
        "prompt": (
            "Two funny cartoon young men wearing black puffer jackets, sunglasses, sneakers; "
            "one wears a black beanie, the other wears a black baseball cap. "
            "Standing on a white cliff in Santorini Greece at golden sunset overlooking blue sea and domes, "
            "cinematic realistic lighting, 9:16 vertical, ultra detailed, consistent characters."
        ),
        "fallback_prompt": "Santorini Greece white cliff, blue domes, golden sunset over sea, cinematic, 9:16",
        "dialogue": [
            ("m2", "يا ساتر وش هالمنظر!", 0.25),
            ("m1", "والله إنه رومانسي مرة!", 0.25),
            ("m3", "هههههههههه", 0.15),
            ("m1", "طيب وين الحرمة اللي بتتفرج معك؟", 0.25),
            ("m2", "اسكت لا تفضحنا!", 0.25),
            ("m1", "ههههههههه والله فلة!", 0.20),
            ("m2", "شارك الفيديو وخل أصحابك يضحكون!", 0.25),
        ],
    },
    {
        "name": "campfire_night",
        "prompt": (
            "Two funny cartoon young men wearing black puffer jackets, sunglasses, sneakers; "
            "one wears a black beanie, the other wears a black baseball cap. "
            "Sitting around a glowing campfire in a dark pine forest at night with tents and stars, "
            "cinematic warm firelight, 9:16 vertical, ultra detailed, consistent characters."
        ),
        "fallback_prompt": "dark pine forest camping at night, glowing campfire, tents, starry sky, cinematic, 9:16",
        "dialogue": [
            ("m1", "يا جماعة شوفوا هالنار!", 0.25),
            ("m2", "والله إنها جلسة حلوة!", 0.25),
            ("m3", "هههههههههه", 0.15),
            ("m2", "أقول من اللي بيشوي اللحم؟", 0.25),
            ("m1", "أنت طبعاً مين غيره!", 0.25),
            ("m2", "ههههههههه من جد!", 0.20),
            ("m1", "لا تنسى اللايك والمتابعة يا جماعة!", 0.25),
        ],
    },
    {
        "name": "elpaso_street",
        "prompt": (
            "Two funny cartoon young men wearing black puffer jackets, sunglasses, sneakers; "
            "one wears a black beanie, the other wears a black baseball cap. "
            "Walking down a sunny El Paso Texas street with cacti, brick buildings and colorful murals, "
            "cinematic daylight, 9:16 vertical, ultra detailed, consistent characters."
        ),
        "fallback_prompt": "sunny El Paso Texas street, cacti, brick buildings, colorful murals, blue sky, 9:16",
        "dialogue": [
            ("m2", "وش هذا الحر يا ساتر!", 0.25),
            ("m1", "والله إننا في تكساس!", 0.25),
            ("m3", "هههههههههه", 0.15),
            ("m1", "طيب وين التكاسي الحين؟", 0.25),
            ("m2", "اسأل عن الفلافل أول!", 0.25),
            ("m1", "ههههههههه والله فلة!", 0.20),
            ("m2", "دير لايك وتابعنا عشان يجيك كل جديد!", 0.25),
        ],
    },
    {
        "name": "dubai_night",
        "prompt": (
            "Two funny cartoon young men wearing black puffer jackets, sunglasses, sneakers; "
            "one wears a black beanie, the other wears a black baseball cap. "
            "Standing near glowing skyscrapers and fountains in Dubai at night, luxury cars passing, "
            "cinematic neon lighting, 9:16 vertical, ultra detailed, consistent characters."
        ),
        "fallback_prompt": "Dubai skyline at night, glowing skyscrapers, fountains, luxury cars, neon lights, 9:16",
        "dialogue": [
            ("m1", "يا جماعة شوفوا هالأبراج!", 0.25),
            ("m2", "ما شاء الله وش هالفخامة!", 0.25),
            ("m3", "هههههههههه", 0.15),
            ("m2", "أقول نشتري لنا سيارة فخمة؟", 0.25),
            ("m1", "حلم حلو بس اصبر للراتب!", 0.25),
            ("m2", "ههههههههه يا ساتر!", 0.20),
            ("m1", "تابعنا يا جماعة الخير!", 0.25),
        ],
    },
    {
        "name": "paris_rain",
        "prompt": (
            "Two funny cartoon young men wearing black puffer jackets, sunglasses, sneakers; "
            "one wears a black beanie, the other wears a black baseball cap. "
            "Standing under an umbrella near the Eiffel Tower in Paris during light rain at dusk, "
            "cinematic moody lighting, 9:16 vertical, ultra detailed, consistent characters."
        ),
        "fallback_prompt": "Paris Eiffel Tower at dusk under light rain, wet street reflections, moody cinematic, 9:16",
        "dialogue": [
            ("m2", "شوف برج إيفل وش كبره!", 0.25),
            ("m1", "والله إنه فلة تحت المطر!", 0.25),
            ("m3", "هههههههههه", 0.15),
            ("m1", "أقول وين الشمس الحين؟", 0.25),
            ("m2", "اسأل باريس مو أنا!", 0.25),
            ("m1", "ههههههههه من جد!", 0.20),
            ("m2", "شارك الفيديو مع أصحابك!", 0.25),
        ],
    },
    {
        "name": "alps_snow",
        "prompt": (
            "Two funny cartoon young men wearing black puffer jackets, sunglasses, sneakers; "
            "one wears a black beanie, the other wears a black baseball cap. "
            "Standing in deep snow on a Swiss Alps mountain with snowy peaks and cable cars behind them, "
            "cinematic bright winter lighting, 9:16 vertical, ultra detailed, consistent characters."
        ),
        "fallback_prompt": "Swiss Alps snowy mountain peaks, cable cars, bright winter daylight, cinematic, 9:16",
        "dialogue": [
            ("m1", "يا ساتر وش هالبرد!", 0.25),
            ("m2", "والله إننا تجمدنا من جد!", 0.25),
            ("m3", "هههههههههه", 0.15),
            ("m2", "أقول وين القهوة الحين؟", 0.25),
            ("m1", "اصبر خلنا نلعب بالثلج!", 0.25),
            ("m2", "ههههههههه لا يا شيخ!", 0.20),
            ("m1", "لا تنسى اللايك والمتابعة!", 0.25),
        ],
    },
    {
        "name": "riyadh_blvd",
        "prompt": (
            "Two funny cartoon young men wearing black puffer jackets, sunglasses, sneakers; "
            "one wears a black beanie, the other wears a black baseball cap. "
            "Walking in Riyadh Boulevard at night with glowing lights, fountains and festive crowd, "
            "cinematic warm lighting, 9:16 vertical, ultra detailed, consistent characters."
        ),
        "fallback_prompt": "Riyadh Boulevard at night, glowing lights, fountains, festive crowd, warm cinematic, 9:16",
        "dialogue": [
            ("m1", "يا جماعة شوفوا هالزينة!", 0.25),
            ("m2", "والله إنه جو رهيب!", 0.25),
            ("m3", "هههههههههه", 0.15),
            ("m2", "أقول وش رايك نجرب المطاعم؟", 0.25),
            ("m1", "أنا جاهز من الحين!", 0.25),
            ("m2", "ههههههههه والله فلة!", 0.20),
            ("m1", "تابعنا عشان يجيك كل جديد!", 0.25),
        ],
    },
]

HELP_TEXT = (
    "🤖 بوت الكوميديا بالذكاء الاصطناعي (شخصيتان + صوت سعودي)\n\n"
    "• أرسل /new (أو new/ أو جديد) لتوليد فيديو كوميدي جديد فورًا.\n"
    "• يتم إرسال فيديوهين تلقائيًا كل يوم (9 صباحًا و6 مساءً بتوقيت السعودية).\n"
    "• كل يوم مكان وفكرة جديدة مع الحفاظ على الشخصيتين."
)

# --------------------------------------------------------------------------- #
# Utilities
# --------------------------------------------------------------------------- #

def run(cmd, timeout=1200, check=True, cwd=None):
    log.info("$ %s", " ".join(map(str, cmd))[:450])
    p = subprocess.run(
        [str(c) for c in cmd],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=timeout,
        cwd=str(cwd) if cwd else None,
    )
    if check and p.returncode != 0:
        raise RuntimeError(f"command failed ({p.returncode}): {(p.stdout or '')[-1500:]}")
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
        "offset": 0,
        "processed": [],
        "last_auto_gen": 0,
        "last_slot": "",
        "queue": [],
        "used_themes": [],
    }


def save_state(state):
    try:
        tmp = STATE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(STATE_PATH)
    except Exception as e:
        log.warning("save_state: %s", e)


def probe_duration(path, cwd=None):
    out = run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(path)],
        timeout=60, check=False, cwd=cwd,
    )
    for line in reversed(out.strip().splitlines()):
        try:
            return float(line.strip())
        except Exception:
            pass
    return 0.0


# --------------------------------------------------------------------------- #
# Agnes AI with multi-model & 503/429 retry
# --------------------------------------------------------------------------- #

def _extract_url(obj):
    if not isinstance(obj, dict):
        return None
    for key in ("url", "video_url", "output_url", "file_url"):
        val = obj.get(key)
        if isinstance(val, str) and val.startswith("http"):
            return val
    for sub in ("data", "result", "output", "video"):
        val = _extract_url(obj.get(sub))
        if val:
            return val
    return None


def _agnes_create_once(model, prompt, ref_urls):
    base_url = "https://apihub.agnes-ai.com/v1"
    headers = {
        "Authorization": f"Bearer {AGNES_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "prompt": prompt,
        "seconds": str(CLIP_SECONDS),
        "mode": "reference",
        "size": "720P",
        "aspect_ratio": "9:16",
        "images": ref_urls,
    }
    r = requests.post(f"{base_url}/videos", json=payload, headers=headers, timeout=120)
    return r


def generate_clip_with_agnes(prompt, ref_urls, out_path):
    if not AGNES_API_KEY:
        raise RuntimeError("AGNES_API_KEY missing")

    models = ["agnes-video-2.5-flash", "agnes-video-2.5", "agnes-video-3.0-preview"]
    video_id = None
    used_model = models[0]

    # Stage 1: create task with retries on 503/429
    for model in models:
        for attempt in range(6):
            try:
                r = _agnes_create_once(model, prompt, ref_urls)
            except Exception as e:
                log.warning("Agnes network error (%s) attempt %d: %s", model, attempt + 1, e)
                time.sleep(5 + attempt * 4)
                continue

            if r.status_code in (200, 201):
                data = r.json()
                video_id = (
                    data.get("video_id")
                    or data.get("id")
                    or (data.get("data") or {}).get("video_id")
                    or (data.get("data") or {}).get("id")
                )
                if video_id:
                    used_model = model
                    log.info("Agnes job created: %s model=%s", video_id, used_model)
                    break

            if r.status_code in (503, 429):
                body = r.text[:200]
                wait_s = min(45, 6 + attempt * 7 + random.randint(0, 4))
                log.warning(
                    "Agnes queue/rate (%d) model=%s attempt=%d/6 wait=%ds body=%s",
                    r.status_code, model, attempt + 1, wait_s, body,
                )
                time.sleep(wait_s)
            elif r.status_code in (400, 404):
                log.warning("Model %s rejected (%d): %s — trying next model", model, r.status_code, r.text[:200])
                break
            else:
                log.warning("Agnes error %d: %s", r.status_code, r.text[:200])
                time.sleep(5)

        if video_id:
            break

    if not video_id:
        raise RuntimeError("Agnes queue is full or models unavailable after retries")

    # Stage 2: poll
    poll_url = "https://apihub.agnes-ai.com/agnesapi"
    for attempt in range(120):
        time.sleep(3)
        try:
            pr = requests.get(
                poll_url,
                params={"video_id": video_id, "model_name": used_model},
                headers={"Authorization": f"Bearer {AGNES_API_KEY}"},
                timeout=30,
            )
        except Exception as e:
            log.warning("poll network error: %s", e)
            continue

        if pr.status_code == 429:
            time.sleep(10)
            continue
        if pr.status_code != 200:
            continue

        pd = pr.json()
        status = str(pd.get("status") or (pd.get("data") or {}).get("status") or "").lower()

        if status in ("completed", "succeeded", "success", "done"):
            url = _extract_url(pd)
            if not url:
                raise RuntimeError(f"Agnes completed without URL: {str(pd)[:400]}")
            dl = requests.get(url, timeout=300)
            dl.raise_for_status()
            out_path.write_bytes(dl.content)
            if out_path.stat().st_size < 5000:
                raise RuntimeError("Downloaded video too small")
            log.info("Agnes clip ready: %s (%d bytes)", out_path.name, out_path.stat().st_size)
            return out_path

        if status in ("failed", "error", "cancelled"):
            raise RuntimeError(f"Agnes job failed: {str(pd)[:400]}")

        if attempt % 10 == 0:
            log.info("polling %s status=%s", video_id, status or "pending")

    raise RuntimeError("Agnes timeout")


# --------------------------------------------------------------------------- #
# Local Dynamic Fallback (Guaranteed no-failure motion video)
# --------------------------------------------------------------------------- #

def fetch_pollinations_image(prompt, seed, out_path):
    encoded = urllib.parse.quote(prompt[:480])
    url = (
        f"https://image.pollinations.ai/prompt/{encoded}"
        f"?width=720&height=1280&seed={seed}&nologo=true&model=flux"
    )
    try:
        r = requests.get(url, timeout=90, headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code == 200 and len(r.content) > 10_000:
            out_path.write_bytes(r.content)
            img = Image.open(out_path).convert("RGB")
            img = img.resize((720, 1280), Image.LANCZOS)
            img.save(out_path, quality=92)
            return True
    except Exception as e:
        log.warning("pollinations failed: %s", e)
    return False


def make_procedural_bg(theme_name, seed, out_path, w=720, h=1280):
    palettes = {
        "tokyo_ramen": ((14, 18, 42), (90, 24, 70)),
        "santorini_sunset": ((70, 95, 150), (245, 175, 110)),
        "campfire_night": ((10, 16, 18), (180, 80, 24)),
        "elpaso_street": ((60, 110, 170), (230, 170, 90)),
        "dubai_night": ((12, 20, 48), (40, 120, 160)),
        "paris_rain": ((40, 46, 66), (120, 100, 110)),
        "alps_snow": ((120, 160, 210), (235, 242, 250)),
        "riyadh_blvd": ((18, 14, 42), (160, 90, 40)),
    }
    c1, c2 = palettes.get(theme_name, ((20, 25, 50), (120, 70, 90)))
    arr = np.zeros((h, w, 3), dtype=np.uint8)
    t = np.linspace(0, 1, h)[:, None, None]
    arr[:, :] = (np.array(c1) * (1 - t) + np.array(c2) * t).astype(np.uint8)
    img = Image.fromarray(arr, "RGB")
    d = ImageDraw.Draw(img, "RGBA")
    rng = random.Random(seed)
    for _ in range(45):
        x = rng.randint(0, w)
        y = rng.randint(0, h)
        r = rng.randint(4, 26)
        col = (rng.randint(150, 255), rng.randint(150, 255), rng.randint(150, 255), rng.randint(40, 140))
        d.ellipse((x - r, y - r, x + r, y + r), fill=col)
    img = img.filter(ImageFilter.GaussianBlur(radius=2))
    img.save(out_path, quality=92)
    return out_path


def make_particle_overlay(theme_name, seed, w=720, h=1280):
    """Generate animated particle frames (rain/snow/embers) as raw RGB numpy array."""
    rng = random.Random(seed)
    n_particles = 120 if theme_name in ("tokyo_ramen", "paris_rain", "alps_snow", "campfire_night") else 60
    particles = []
    for _ in range(n_particles):
        particles.append({
            "x": rng.uniform(0, w),
            "y": rng.uniform(0, h),
            "vx": rng.uniform(-2.5, 2.5),
            "vy": rng.uniform(3, 14),
            "size": rng.uniform(2, 6),
            "alpha": rng.uniform(0.3, 0.8),
        })
    return particles


def render_local_fallback_clips(theme, workdir):
    """Generate 5 moving clips locally using Pollinations scenes + ref characters + animated particles."""
    clips = []
    w, h = 720, 1280
    fps = 24
    clip_sec = CLIP_SECONDS
    n_frames = int(clip_sec * fps)

    # Download reference images (local repo copies preferred)
    ref_local = [p for p in (Path("ref_char1.jpg"), Path("ref_char2.jpg")) if p.exists()]
    ref_img = None
    if ref_local:
        try:
            ref_img = Image.open(ref_local[0]).convert("RGB")
            ref_img.thumbnail((w, h))
        except Exception:
            ref_img = None

    base_prompt = theme.get("fallback_prompt") or theme.get("prompt") or theme["name"]
    particles = make_particle_overlay(theme["name"], random.randint(1, 99999), w, h)

    for ci in range(N_CLIPS):
        clip_path = Path(workdir) / f"fallback_{ci}.mp4"
        scene_prompt = f"{base_prompt}, shot {ci + 1}, dynamic angle, cinematic 9:16"
        bg_path = Path(workdir) / f"bg_{ci}.jpg"
        got_img = fetch_pollinations_image(scene_prompt, seed=1000 + ci * 77 + random.randint(1, 99), out_path=bg_path)
        if not got_img:
            make_procedural_bg(theme["name"], seed=2000 + ci, out_path=bg_path, w=w, h=h)

        bg = Image.open(bg_path).convert("RGB").resize((w, h), Image.LANCZOS)

        # Create FFmpeg pipe for real animated frames
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "-",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
            str(clip_path),
        ]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

        # Particle positions
        p_state = [dict(p) for p in particles]

        try:
            for fi in range(n_frames):
                t = fi / fps
                # Moving camera background (pan/zoom)
                zoom = 1.08 + 0.03 * math.sin(t * 1.5 + ci)
                nw, nh = int(w * zoom), int(h * zoom)
                frame = bg.resize((nw, nh), Image.BILINEAR)
                ox = int((nw - w) * (0.5 + 0.12 * math.sin(t * 0.8 + ci)))
                oy = int((nh - h) * (0.5 + 0.10 * math.cos(t * 0.7 + ci)))
                frame = frame.crop((ox, oy, ox + w, oy + h))
                draw = ImageDraw.Draw(frame, "RGBA")

                # Animate particles
                for p in p_state:
                    p["x"] = (p["x"] + p["vx"]) % w
                    p["y"] = (p["y"] + p["vy"]) % h
                    r = p["size"]
                    a = int(255 * p["alpha"])
                    if theme["name"] in ("alps_snow", "paris_rain", "tokyo_ramen"):
                        col = (230, 240, 255, a)
                    elif theme["name"] == "campfire_night":
                        col = (255, 170, 60, a)
                    else:
                        col = (255, 240, 190, a)
                    draw.ellipse((p["x"] - r, p["y"] - r, p["x"] + r, p["y"] + r), fill=col)

                # Overlay reference characters with comedic bounce/sway
                if ref_img is not None:
                    rw = int(w * 0.82)
                    rh = int(ref_img.height * (rw / ref_img.width))
                    char = ref_img.resize((rw, rh), Image.LANCZOS)
                    bob = int(12 * math.sin(t * 6.0 + ci))
                    sway = int(8 * math.sin(t * 3.0 + ci * 2))
                    cxp = (w - rw) // 2 + sway
                    cyp = h - rh - 40 + bob

                    # Paste with light alpha blend mask (simple rounded oval mask)
                    mask = Image.new("L", (rw, rh), 0)
                    md = ImageDraw.Draw(mask)
                    md.rounded_rectangle((0, 0, rw - 1, rh - 1), radius=55, fill=255)
                    frame.paste(char, (cxp, cyp), mask)

                proc.stdin.write(frame.tobytes())
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass
            err = proc.stderr.read().decode(errors="ignore") if proc.stderr else ""
            rc = proc.wait(timeout=600)
            if rc != 0:
                raise RuntimeError(f"fallback clip render failed: {err[-800:]}")

        clips.append(clip_path)
        log.info("fallback clip %d/%d ready", ci + 1, N_CLIPS)

    return clips


# --------------------------------------------------------------------------- #
# Saudi TTS + separate laughs + SFX + music
# --------------------------------------------------------------------------- #

async def _edge_save(text, voice, out_mp3, rate):
    import edge_tts
    comm = edge_tts.Communicate(text, voice, rate=rate)
    buf = bytearray()
    async for chunk in comm.stream():
        if chunk["type"] == "audio":
            buf.extend(chunk["data"])
    out_mp3.write_bytes(buf)


def synth_line(text, speaker, out_mp3):
    voice, rate = VOICE_MAP.get(speaker, VOICE_MAP["m1"])
    for attempt in range(3):
        try:
            asyncio.run(_edge_save(text, voice, out_mp3, rate))
            if out_mp3.exists() and out_mp3.stat().st_size > 1000:
                return True
        except Exception as e:
            log.warning("edge-tts %s try%d: %s", voice, attempt + 1, e)
            time.sleep(1.0 + attempt)
    try:
        from gtts import gTTS
        gTTS(text=text, lang="ar", slow=False).save(str(out_mp3))
        return out_mp3.exists()
    except Exception as e:
        log.error("gTTS failed: %s", e)
        return False


def ensure_laugh_cache():
    specs = [
        ("sa_laugh_m1", "ههههههههههه", "ar-SA-HamedNeural", "+4%"),
        ("sa_laugh_f1", "هاهاهاهاهاها", "ar-SA-ZariyahNeural", "+5%"),
        ("sa_laugh_m2", "هههههههه والله فلة", "ar-AE-HamdanNeural", "+3%"),
    ]
    for name, text, voice, rate in specs:
        mp3 = LAUGH_DIR / f"{name}.mp3"
        wav = LAUGH_DIR / f"{name}.wav"
        if wav.exists() and wav.stat().st_size > 2000:
            continue
        try:
            asyncio.run(_edge_save(text, voice, mp3, rate))
            run(["ffmpeg", "-y", "-i", str(mp3), "-ar", str(SR), "-ac", "1",
                 "-c:a", "pcm_s16le", str(wav)], timeout=120, check=False)
        except Exception as e:
            log.warning("laugh cache %s failed: %s", name, e)


def mp3_to_wav(mp3, wav, workdir):
    run(["ffmpeg", "-y", "-i", str(mp3), "-ar", str(SR), "-ac", "1",
         "-c:a", "pcm_s16le", str(wav)], timeout=120, check=False, cwd=workdir)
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


def trim_silence(arr, thresh=0.01, pad=0.02):
    if len(arr) == 0:
        return arr
    idx = np.where(np.abs(arr) > thresh)[0]
    if len(idx) == 0:
        return arr[:0]
    a = max(0, int(idx[0] - pad * SR))
    b = min(len(arr), int(idx[-1] + pad * SR))
    return arr[a:b]


def sfx_boom():
    t = np.arange(int(0.42 * SR)) / SR
    freq = 115 * np.exp(-t * 4.0) + 38
    phase = 2 * np.pi * np.cumsum(freq) / SR
    return (0.65 * np.exp(-t * 6.0) * np.sin(phase)).astype(np.float32)


def make_music(total_dur):
    n = int(max(total_dur, 1.0) * SR)
    buf = np.zeros(n, dtype=np.float32)
    bpm = 96.0
    beat = 60.0 / bpm
    step = beat * 0.5
    sf = int(step * SR)
    notes = [196.0, 246.94, 293.66, 261.63, 220.0, 261.63, 293.66, 329.63]
    k = 0
    for start in range(0, n, sf):
        seg = min(sf, n - start)
        tt = np.arange(seg) / SR
        env = np.exp(-tt * 6.5) * (1 - np.exp(-tt * 50))
        f0 = notes[k % len(notes)]
        val = (np.sin(2 * np.pi * f0 * tt) + 0.30 * np.sin(4 * np.pi * f0 * tt)) * env * 0.075
        buf[start:start + seg] += val
        if k % 2 == 0:
            kk = min(int(0.13 * SR), n - start)
            tk = np.arange(kk) / SR
            fk = 95 * np.exp(-tk * 12) + 42
            pk = 2 * np.pi * np.cumsum(fk) / SR
            buf[start:start + kk] += (0.055 * np.exp(-tk * 22) * np.sin(pk)).astype(np.float32)
        k += 1
    return buf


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


def fit_to_slot(pcm, max_slot_sec):
    """Fit PCM naturally into max slot: gentle atempo up to 1.22x or truncate."""
    dur = len(pcm) / SR
    if dur <= max_slot_sec * 1.03:
        return pcm
    tempo = min(1.22, dur / max_slot_sec)
    target_len = int(len(pcm) / tempo)
    idx = np.linspace(0, len(pcm) - 1, target_len).astype(np.int64)
    return pcm[idx]


def build_dialogue_audio(dialogue, total_dur, workdir):
    ensure_laugh_cache()
    master = np.zeros(int(total_dur * SR), dtype=np.float32)
    cursor = int(0.25 * SR)
    boom = sfx_boom()

    for i, (spk, text, pause) in enumerate(dialogue):
        is_laugh = any(k in text for k in ("ههه", "هاها")) or len(text.strip()) <= 14
        mp3 = Path(workdir) / f"d_{i}.mp3"
        wav = Path(workdir) / f"d_{i}.wav"
        if not synth_line(text, spk, mp3):
            continue
        if not mp3_to_wav(mp3, wav, workdir):
            continue
        x = trim_silence(read_wav(wav))
        if len(x) < 300:
            continue

        remaining = len(master) - cursor
        if remaining < int(0.4 * SR):
            break
        max_slot = min(remaining / SR, 3.8 if not is_laugh else 2.0)
        x = fit_to_slot(x, max_slot)

        place_into(master, cursor, x)
        if i == 0:
            place_into(master, max(0, cursor - int(0.04 * SR)), boom * 0.28)
        step = len(x) + (int(0.10 * SR) if is_laugh else int(pause * SR))
        cursor += step

    music = make_music(total_dur)
    place_into(master, 0, music[:len(master)] * 0.42)

    master = normalize_peak(master, 0.9)
    out = Path(workdir) / "dialogue_audio.wav"
    write_wav(master, out)
    return out


# --------------------------------------------------------------------------- #
# Stitch + finalize
# --------------------------------------------------------------------------- #

def stitch_clips(clips, audio_wav, total_dur, workdir):
    out = Path(workdir) / "final.mp4"
    listfile = Path(workdir) / "concat.txt"
    listfile.write_text(
        "\n".join(f"file '{p.as_posix()}'" for p in clips),
        encoding="utf-8",
    )

    concat_video = Path(workdir) / "concat_video.mp4"
    run([
        "ffmpeg", "-y", "-f", "concat", "-safe", "0",
        "-i", str(listfile), "-c", "copy", str(concat_video),
    ], timeout=600, cwd=workdir)

    run([
        "ffmpeg", "-y", "-i", str(concat_video), "-i", str(audio_wav),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", str(SR), "-ac", "2",
        "-af", "loudnorm=I=-14:TP=-1.5:LRA=11",
        "-t", f"{total_dur:.3f}",
        "-shortest", "-movflags", "+faststart",
        str(out),
    ], timeout=900, cwd=workdir)

    if not out.exists() or out.stat().st_size < 10_000:
        raise RuntimeError("فشل إنتاج الفيديو النهائي")
    return out


def shrink_if_needed(src, workdir):
    if src.stat().st_size <= TG_MAX_UPLOAD:
        return src
    dst = Path(workdir) / "small.mp4"
    for crf, h in ((29, 1280), (33, 960)):
        try:
            run([
                "ffmpeg", "-y", "-i", str(src), "-vf", f"scale=-2:{h}",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf),
                "-c:a", "copy", "-movflags", "+faststart", str(dst),
            ], timeout=1200)
        except Exception:
            continue
        if dst.exists() and dst.stat().st_size <= TG_MAX_UPLOAD:
            return dst
    return src


# --------------------------------------------------------------------------- #
# Main Job
# --------------------------------------------------------------------------- #

def generate_ai_comedy(state, target_chat, theme_idx=None, is_auto=False):
    workdir = Path(tempfile.mkdtemp(prefix="ai_", dir=str(CACHE_DIR)))
    try:
        if not is_auto:
            send_message(target_chat, "🎬 جارٍ تجهيز الفيديو الكوميدي (شخصيتان + صوت سعودي)...")

        used = set(state.get("used_themes") or [])
        available = [i for i in range(len(THEMES)) if i not in used]
        if not available:
            used.clear()
            available = list(range(len(THEMES)))
        idx = random.choice(available) if theme_idx is None else theme_idx % len(THEMES)
        th = THEMES[idx]
        used.add(idx)
        state["used_themes"] = sorted(used)[-100:]
        log.info("theme selected: %s", th["name"])

        ref_urls = [REF_CHAR1_URL, REF_CHAR2_URL]
        clips = []
        used_local_fallback = False

        # Try Agnes for first clip; if queue completely full -> switch to local dynamic fallback
        first_clip = Path(workdir) / "clip_0.mp4"
        try:
            generate_clip_with_agnes(f"{th['prompt']} Scene 1 of {N_CLIPS}.", ref_urls, first_clip)
            clips.append(first_clip)
        except Exception as e:
            log.warning("Agnes unavailable for clip 1: %s", e)
            if not ALLOW_LOCAL_FALLBACK:
                raise
            send_message(target_chat, "⏳ طابور Agnes ممتلئ حاليًا، جارٍ استخدام المحرك المتحرك البديل لضمان وصول الفيديو...")
            used_local_fallback = True
            clips = render_local_fallback_clips(th, workdir)

        if not used_local_fallback:
            for i in range(1, N_CLIPS):
                clip_path = Path(workdir) / f"clip_{i}.mp4"
                prompt = f"{th['prompt']} Scene {i + 1} of {N_CLIPS}, continuous comedic action."
                try:
                    generate_clip_with_agnes(prompt, ref_urls, clip_path)
                except Exception as e:
                    log.warning("Agnes failed clip %d: %s — generating local fallback for this clip", i + 1, e)
                    fb_clips = render_local_fallback_clips(th, workdir)
                    clip_path = fb_clips[min(i, len(fb_clips) - 1)]
                    shutil.copy2(clip_path, Path(workdir) / f"clip_{i}.mp4")
                    clip_path = Path(workdir) / f"clip_{i}.mp4"
                clips.append(clip_path)
                log.info("clip %d/%d ready", i + 1, N_CLIPS)

        total_dur = float(len(clips) * CLIP_SECONDS)
        if total_dur > TARGET_DURATION:
            total_dur = TARGET_DURATION

        audio_wav = build_dialogue_audio(th["dialogue"], total_dur, workdir)
        out = stitch_clips(clips, audio_wav, total_dur, workdir)
        out = shrink_if_needed(out, workdir)

        if is_auto:
            state["last_auto_gen"] = int(time.time())
        save_state(state)

        engine_label = "محرك متحرك بديل" if used_local_fallback else "Agnes AI"
        caption = f"🎬 كوميديا: {th['name']} | {engine_label} | صوت سعودي"
        send_video(target_chat, out, caption)
        send_message(target_chat, "✅ تم إرسال الفيديو بنجاح!")

    except Exception as e:
        log.exception("generation failed")
        send_message(target_chat, f"❌ فشل توليد الفيديو:\n{e}")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# --------------------------------------------------------------------------- #
# Telegram Updates & Persistent Queue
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

    log.info("incoming chat=%s type=%s text=%s", chat_id, chat_type, text[:60])
    if chat_id != str(CHAT_ID) and chat_type != "private":
        log.info("ignoring chat %s", chat_id)
        return None

    if norm in ("/ping", "ping"):
        send_message(chat_id, "pong ✅ البوت يعمل")
        return None
    if norm in ("/start", "/help", "help"):
        send_message(chat_id, HELP_TEXT)
        return None

    clean_cmd = norm.strip("/").strip()
    if clean_cmd in ("new", "جديد", "فيديو"):
        return {"chat_id": chat_id, "mode": "auto", "is_auto": False}

    return None


def main():
    try:
        tg("deleteWebhook")
        log.info("webhook cleared")
    except Exception as e:
        log.warning("deleteWebhook: %s", e)

    state = load_state()
    offset = int(state.get("offset") or 0)
    processed = set(state.get("processed") or [])
    queue = list(state.get("queue") or [])
    log.info("state: offset=%s queue=%d", offset, len(queue))

    # 1) Read updates and enqueue
    try:
        updates = get_updates(offset)
        log.info("getUpdates: %d", len(updates))
    except Exception as e:
        log.error("getUpdates failed: %s", e)
        if "409" in str(e) or "Conflict" in str(e):
            send_message(CHAT_ID, "⚠️ تعارض 409: احذف أي Workflow قديم يستخدم نفس التوكن.")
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

    # 2) Process queue first
    if queue:
        todo = min(len(queue), MAX_JOBS_PER_RUN)
        for _ in range(todo):
            job = queue.pop(0)
            state["queue"] = queue
            save_state(state)
            generate_ai_comedy(state, job["chat_id"], is_auto=False)
            state["queue"] = queue
            save_state(state)
        if queue:
            send_message(CHAT_ID, f"⏳ بقي {len(queue)} طلب في الطابور، سيتم معالجتها في الدورة القادمة.")
        return

    # 3) Scheduled auto generation (2 videos/day: 1 per slot at 09:00 & 18:00 Riyadh)
    if AUTO_GENERATE:
        now = datetime.now(ZoneInfo(TIMEZONE))
        last_slot = state.get("last_slot") or ""

        for slot in AUTO_SLOTS:
            hh, mm = map(int, slot.split(":"))
            target = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            slot_key = f"{now.date().isoformat()} {slot}"
            if now >= target and slot_key != last_slot:
                # Enqueue VIDEOS_PER_SLOT jobs and process MAX_JOBS_PER_RUN now, rest next run
                for _ in range(max(1, VIDEOS_PER_SLOT)):
                    queue.append({"chat_id": CHAT_ID, "mode": "auto", "is_auto": True})

                state["last_slot"] = slot_key
                state["queue"] = queue
                save_state(state)

                todo = min(len(queue), MAX_JOBS_PER_RUN)
                for _ in range(todo):
                    job = queue.pop(0)
                    state["queue"] = queue
                    save_state(state)
                    generate_ai_comedy(state, job["chat_id"], is_auto=True)
                    state["queue"] = queue
                    save_state(state)

                if queue:
                    send_message(CHAT_ID, f"⏳ بقي {len(queue)} فيديو مجدول، سيُرسل في الدورة القادمة.")
                break

    log.info("run finished.")


if __name__ == "__main__":
    main()
