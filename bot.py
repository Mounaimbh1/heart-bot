#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
2D Rigged Cartoon Comedy Bot v3 — Uses Character Sheets (Head + Body + 4 Mouths).

- Extracts parts from sheet_char1 / sheet_char2 (PNG/JPG) automatically:
    * Removes white background via border flood-fill (keeps internal whites).
    * Slices HEAD, BODY, ARM+CUP, and 4 MOUTH states (closed/half/open/laugh).
    * Ignores text labels & FULL REFERENCE.
- Rigs head over body collar + composited mouth with soft oval feather (no seams).
- True animation at 30fps:
    * Lip-sync driven by audio RMS (closed/half/open/laugh)
    * Head nod/tilt, body bounce/squash/tilt, laugh shake
    * 5 camera shots over 25s (wide -> char1 -> char2 -> close laugh -> outro)
    * Real moving backgrounds (Pollinations cached) + cinematic multi-layer fallback
    * Weather particles (rain / snow / fire embers / sun dust / bokeh sparks)
- Saudi comedic dialogue (ar-SA-HamedNeural + ar-KW-FahedNeural) + laughs + SFX + music.
- 8 daily themes, 2 videos/day (09:00 & 18:00 Riyadh) + /new, queue, no watermark.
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
log = logging.getLogger("cartoon2d_v3")

BOT_TOKEN = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
CHAT_ID = (os.environ.get("TELEGRAM_CHAT_ID") or "").strip()

if not BOT_TOKEN or not CHAT_ID:
    log.error("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are required.")
    sys.exit(1)

API = f"https://api.telegram.org/bot{BOT_TOKEN}"

STATE_PATH = Path(os.environ.get("STATE_FILE", "bot_state.json"))
CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "aibot"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
SPRITE_DIR = CACHE_DIR / "sprites_v3"
SPRITE_DIR.mkdir(parents=True, exist_ok=True)
BG_DIR = CACHE_DIR / "backgrounds_v3"
BG_DIR.mkdir(parents=True, exist_ok=True)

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
TOTAL_DUR = SHOT_COUNT * SHOT_SEC  # 25s

TG_MAX_UPLOAD = 50 * 1024 * 1024

# Voices: two clearly distinct male Saudi/Gulf voices
VOICE_MAP = {
    "m1": ("ar-SA-HamedNeural", "+4%"),    # Char 1 (beanie) - energetic Saudi
    "m2": ("ar-KW-FahedNeural", "+5%"),    # Char 2 (cap) - distinct Gulf
    "m3": ("ar-AE-HamdanNeural", "+4%"),   # fallback laugh
    "f1": ("ar-SA-ZariyahNeural", "+5%"),  # fallback
}

# --------------------------------------------------------------------------- #
# Daily Themes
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
            ("m1", "يا جماعة الخير شوفوا هالزحمة!", 0.22, False),
            ("m2", "واااع! وش هالمكان كأنه فيلم!", 0.22, False),
            ("m1", "هههههههههه", 0.15, True),
            ("m2", "أقول وش رايك نطلب رامن؟", 0.22, False),
            ("m1", "والله إنك جوعان من الصبح!", 0.22, False),
            ("m2", "ههههههههه من جد!", 0.18, True),
            ("m1", "تابعنا يا جماعة عشان يجيك كل جديد!", 0.22, False),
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
            ("m2", "يا ساتر وش هالمنظر!", 0.22, False),
            ("m1", "والله إنه رومانسي مرة!", 0.22, False),
            ("m2", "هههههههههه", 0.15, True),
            ("m1", "طيب وين الحرمة اللي بتتفرج معك؟", 0.22, False),
            ("m2", "اسكت لا تفضحنا!", 0.22, False),
            ("m1", "ههههههههه والله فلة!", 0.18, True),
            ("m2", "شارك الفيديو وخل أصحابك يضحكون!", 0.22, False),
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
            ("m1", "يا جماعة شوفوا هالنار!", 0.22, False),
            ("m2", "والله إنها جلسة حلوة!", 0.22, False),
            ("m1", "هههههههههه", 0.15, True),
            ("m2", "أقول من اللي بيشوي اللحم؟", 0.22, False),
            ("m1", "أنت طبعاً مين غيره!", 0.22, False),
            ("m2", "ههههههههه من جد!", 0.18, True),
            ("m1", "لا تنسى اللايك والمتابعة يا جماعة!", 0.22, False),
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
            ("m2", "وش هذا الحر يا ساتر!", 0.22, False),
            ("m1", "والله إننا في تكساس!", 0.22, False),
            ("m2", "هههههههههه", 0.15, True),
            ("m1", "طيب وين التكاسي الحين؟", 0.22, False),
            ("m2", "اسأل عن الفلافل أول!", 0.22, False),
            ("m1", "ههههههههه والله فلة!", 0.18, True),
            ("m2", "دير لايك وتابعنا عشان يجيك كل جديد!", 0.22, False),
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
            ("m1", "يا جماعة شوفوا هالأبراج!", 0.22, False),
            ("m2", "ما شاء الله وش هالفخامة!", 0.22, False),
            ("m1", "هههههههههه", 0.15, True),
            ("m2", "أقول نشتري لنا سيارة فخمة؟", 0.22, False),
            ("m1", "حلم حلو بس اصبر للراتب!", 0.22, False),
            ("m2", "ههههههههه يا ساتر!", 0.18, True),
            ("m1", "تابعنا يا جماعة الخير!", 0.22, False),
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
            ("m2", "شوف برج إيفل وش كبره!", 0.22, False),
            ("m1", "والله إنه فلة تحت المطر!", 0.22, False),
            ("m2", "هههههههههه", 0.15, True),
            ("m1", "أقول وين الشمس الحين؟", 0.22, False),
            ("m2", "اسأل باريس مو أنا!", 0.22, False),
            ("m1", "ههههههههه من جد!", 0.18, True),
            ("m2", "شارك الفيديو مع أصحابك!", 0.22, False),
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
            ("m1", "يا ساتر وش هالبرد!", 0.22, False),
            ("m2", "والله إننا تجمدنا من جد!", 0.22, False),
            ("m1", "هههههههههه", 0.15, True),
            ("m2", "أقول وين القهوة الحين؟", 0.22, False),
            ("m1", "اصبر خلنا نلعب بالثلج!", 0.22, False),
            ("m2", "ههههههههه لا يا شيخ!", 0.18, True),
            ("m1", "لا تنسى اللايك والمتابعة!", 0.22, False),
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
            ("m1", "يا جماعة شوفوا هالزينة!", 0.22, False),
            ("m2", "والله إنه جو رهيب!", 0.22, False),
            ("m1", "هههههههههه", 0.15, True),
            ("m2", "أقول وش رايك نجرب المطاعم؟", 0.22, False),
            ("m1", "أنا جاهز من الحين!", 0.22, False),
            ("m2", "ههههههههه والله فلة!", 0.18, True),
            ("m1", "تابعنا عشان يجيك كل جديد!", 0.22, False),
        ],
    },
]

HELP_TEXT = (
    "🤖 بوت الكوميديا الكرتونية المتحركة 2D\n\n"
    "• أرسل /new (أو new/ أو جديد) لتوليد فيديو متحرك جديد فورًا.\n"
    "• يتم إرسال فيديوهين تلقائيًا كل يوم (9 صباحًا و6 مساءً بتوقيت السعودية).\n"
    "• كل يوم مكان وفكرة جديدة مع نفس الشخصيتين."
)

# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def run(cmd, timeout=900, check=True, cwd=None):
    log.info("$ %s", " ".join(map(str, cmd))[:400])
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
# Sheet extraction (White-bg removal + Region/Component slicing)
# --------------------------------------------------------------------------- #

def find_sheet(which: int) -> Path:
    cands = [
        f"sheet_char{which}.png", f"sheet_char{which}.jpg", f"sheet_char{which}.jpeg", f"sheet_char{which}.webp",
        f"ref_char{which}.png", f"ref_char{which}.jpg", f"ref_char{which}.jpeg",
    ]
    for c in cands:
        if Path(c).exists():
            return Path(c)
    raise RuntimeError(f"Character sheet {which} not found (expected sheet_char{which}.png/jpg)")


def remove_white_bg(img_rgb: Image.Image) -> Image.Image:
    """Flood-fill external white background to transparency; preserves internal whites."""
    arr = np.array(img_rgb)
    h, w, _ = arr.shape
    white = (arr[:, :, 0] > 242) & (arr[:, :, 1] > 242) & (arr[:, :, 2] > 242)
    mask = np.zeros((h + 2, w + 2), np.uint8)
    # Flood fill from multiple border points
    white_u8 = (white.astype(np.uint8) * 255)
    for x in range(0, w, max(1, w // 12)):
        for y in (0, h - 1):
            if white_u8[y, x] == 255 and mask[y + 1, x + 1] == 0:
                cv2.floodFill(white_u8.copy(), mask, (x, y), 128)
    # Do proper single mask flood fill on a copy
    flood_mask = np.zeros((h + 2, w + 2), np.uint8)
    work = white_u8.copy()
    border_pts = []
    for x in range(0, w, max(1, w // 20)):
        border_pts.append((x, 0))
        border_pts.append((x, h - 1))
    for y in range(0, h, max(1, h // 20)):
        border_pts.append((0, y))
        border_pts.append((w - 1, y))
    for (x, y) in border_pts:
        if work[y, x] == 255:
            cv2.floodFill(work, flood_mask, (x, y), 128)

    bg_white = (work == 128)
    alpha = np.where(bg_white, 0, 255).astype(np.uint8)
    # Slight erosion to cut white halo
    kernel = np.ones((3, 3), np.uint8)
    alpha = cv2.erode(alpha, kernel, iterations=1)
    alpha = cv2.GaussianBlur(alpha, (3, 3), 0)
    rgba = np.dstack([arr, alpha])
    return Image.fromarray(rgba, "RGBA")


def largest_component_crop(rgba_img: Image.Image, min_area_ratio=0.01) -> Image.Image | None:
    arr = np.array(rgba_img)
    alpha = arr[:, :, 3]
    binmask = (alpha > 40).astype(np.uint8)
    num, labels, stats, _ = cv2.connectedComponentsWithStats(binmask, 8)
    if num <= 1:
        return None
    h, w = binmask.shape
    min_area = h * w * min_area_ratio
    best_idx = -1
    best_area = 0
    for i in range(1, num):
        x, y, ww, hh, area = stats[i]
        if area < min_area:
            continue
        # ignore tiny text lines (wide & very short)
        if hh < h * 0.08 and ww > hh * 2.5:
            continue
        if area > best_area:
            best_area = area
            best_idx = i
    if best_idx < 0:
        return None
    x, y, ww, hh, _ = stats[best_idx]
    crop = arr[y:y + hh, x:x + ww].copy()
    # Zero out any other components inside this crop
    sub_labels = labels[y:y + hh, x:x + ww]
    keep = (sub_labels == best_idx)
    crop[:, :, 3] = np.where(keep, crop[:, :, 3], 0)
    return Image.fromarray(crop, "RGBA")


def extract_region(sheet_rgba: Image.Image, x0f, y0f, x1f, y1f) -> Image.Image | None:
    w, h = sheet_rgba.size
    box = (int(w * x0f), int(h * y0f), int(w * x1f), int(h * y1f))
    sub = sheet_rgba.crop(box)
    return largest_component_crop(sub)


def extract_all_from_sheet(sheet_path: Path, char_id: int):
    """Extract head, body, arm, and 4 mouths from a character sheet; cache to SPRITE_DIR."""
    out_dir = SPRITE_DIR / f"char{char_id}"
    out_dir.mkdir(parents=True, exist_ok=True)
    done_flag = out_dir / "done.flag"
    if done_flag.exists():
        parts = {k: Image.open(out_dir / f"{k}.png").convert("RGBA")
                 for k in ("head", "body", "arm", "mouth_closed", "mouth_half", "mouth_open", "mouth_laugh")}
        return parts

    log.info("Extracting sprite parts from %s ...", sheet_path)
    img = Image.open(sheet_path).convert("RGB")
    rgba = remove_white_bg(img)

    head = extract_region(rgba, 0.02, 0.04, 0.44, 0.37)
    body = extract_region(rgba, 0.27, 0.31, 0.74, 0.99)
    arm = extract_region(rgba, 0.69, 0.34, 0.99, 0.67)

    # Mouth quadrants (right-top area): closed, half, open, laugh
    mouth_closed = extract_region(rgba, 0.43, 0.08, 0.70, 0.19)
    mouth_half = extract_region(rgba, 0.69, 0.08, 0.98, 0.19)
    mouth_open = extract_region(rgba, 0.43, 0.18, 0.70, 0.30)
    mouth_laugh = extract_region(rgba, 0.69, 0.18, 0.98, 0.30)

    # Fallback if a quadrant missed due to label overlap: use full mouth region components
    mouths = [mouth_closed, mouth_half, mouth_open, mouth_laugh]
    if any(m is None for m in mouths):
        sub = rgba.crop((int(rgba.width * 0.42), int(rgba.height * 0.08),
                         rgba.width, int(rgba.height * 0.31)))
        arr = np.array(sub)
        binm = (arr[:, :, 3] > 40).astype(np.uint8)
        num, labels, stats, centroids = cv2.connectedComponentsWithStats(binm, 8)
        comps = []
        for i in range(1, num):
            x, y, ww, hh, area = stats[i]
            if area < 800:
                continue
            if hh < 35:  # ignore text labels
                continue
            comps.append((centroids[i][1], centroids[i][0], i, stats[i]))
        comps.sort(key=lambda t: (int(t[0] // (sub.height * 0.45)), t[1]))
        if len(comps) >= 4:
            mouths = []
            for idx in range(4):
                _, _, ci, (x, y, ww, hh, _) = comps[idx]
                crop = arr[y:y + hh, x:x + ww].copy()
                sub_l = labels[y:y + hh, x:x + ww]
                crop[:, :, 3] = np.where(sub_l == ci, crop[:, :, 3], 0)
                mouths.append(Image.fromarray(crop, "RGBA"))

    mouth_closed, mouth_half, mouth_open, mouth_laugh = mouths
    if head is None or body is None:
        raise RuntimeError(f"Failed extracting head/body from {sheet_path}")

    if arm is None:
        arm = Image.new("RGBA", (10, 10), (0, 0, 0, 0))
    for nm in ("mouth_closed", "mouth_half", "mouth_open", "mouth_laugh"):
        if locals()[nm] is None:
            raise RuntimeError(f"Failed extracting {nm} from {sheet_path}")

    parts = {
        "head": head, "body": body, "arm": arm,
        "mouth_closed": mouth_closed, "mouth_half": mouth_half,
        "mouth_open": mouth_open, "mouth_laugh": mouth_laugh,
    }
    for k, im in parts.items():
        im.save(out_dir / f"{k}.png")
    done_flag.write_text("ok", encoding="utf-8")
    log.info("char%d parts saved: head=%s body=%s", char_id, head.size, body.size)
    return parts


# --------------------------------------------------------------------------- #
# Rig preparation (scale & feather mouths)
# --------------------------------------------------------------------------- #

def feather_oval_mask(size, radii_frac=(0.42, 0.44), blur=10):
    w, h = size
    mask = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(mask)
    rx, ry = int(w * radii_frac[0]), int(h * radii_frac[1])
    cx, cy = w // 2, int(h * 0.46)
    d.ellipse((cx - rx, cy - ry, cx + rx, cy + ry), fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(radius=blur))
    return mask


def build_rig(parts, body_height=640):
    body = parts["body"]
    bw = max(120, int(body.width * (body_height / body.height)))
    body_s = body.resize((bw, body_height), Image.LANCZOS)

    # Head scaled relative to body shoulder width
    head = parts["head"]
    target_head_w = int(bw * 0.64)
    hw = target_head_w
    hh = max(80, int(head.height * (hw / head.width)))
    head_s = head.resize((hw, hh), Image.LANCZOS)

    # Mouth patches scaled relative to head
    mouths = {}
    for state in ("closed", "half", "open", "laugh"):
        m = parts[f"mouth_{state}"]
        mw = int(hw * 0.50)
        mh = max(20, int(m.height * (mw / m.width)))
        mr = m.resize((mw, mh), Image.LANCZOS)
        mask = feather_oval_mask((mw, mh), radii_frac=(0.40, 0.42), blur=max(4, mw // 18))
        mr.putalpha(Image.composite(mr.getchannel("A"), Image.new("L", (mw, mh), 0), mask))
        mouths[state] = mr

    return {
        "body": body_s,
        "head": head_s,
        "mouths": mouths,
        "body_w": bw,
        "body_h": body_height,
        "head_w": hw,
        "head_h": hh,
    }


def compose_character_frame(rig, amp, laugh_amp, tilt_head, tilt_body, squash, bob):
    """
    Returns RGBA canvas of size (rig_w, rig_h) with body + head(with mouth) composited.
    Anchor: feet at bottom center.
    """
    bw, bh = rig["body_w"], rig["body_h"]
    hw, hh = rig["head_w"], rig["head_h"]

    canvas_w = max(bw, hw) + 120
    canvas_h = bh + hh + 140
    canvas = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))

    # Body squash & stretch
    body = rig["body"]
    if abs(squash - 1.0) > 0.005:
        nw = max(40, int(bw * (2.0 - squash) if squash > 1 else bw * (1.0 + (1.0 - squash) * 0.5)))
        nh = max(40, int(bh * squash))
        body = body.resize((nw, nh), Image.BILINEAR)
    if abs(tilt_body) > 0.1:
        body = body.rotate(tilt_body, resample=Image.BILINEAR, expand=True)

    bcx = canvas_w // 2
    bcy = canvas_h - int(body.height * 0.48) + int(bob)
    canvas.alpha_composite(body, (bcx - body.width // 2, bcy - body.height // 2))

    # Choose mouth state
    if laugh_amp > 0.18:
        m_state = "laugh"
    elif amp < 0.10:
        m_state = "closed"
    elif amp < 0.38:
        m_state = "half"
    else:
        m_state = "open"

    head_img = rig["head"].copy()
    mouth = rig["mouths"][m_state]
    # Align mouth center on lower face (skin area)
    mx = int(hw * 0.53 - mouth.width / 2)
    my = int(hh * 0.72 - mouth.height / 2)
    # Composite mouth onto head copy using its alpha
    head_layer = Image.new("RGBA", head_img.size, (0, 0, 0, 0))
    head_layer.alpha_composite(head_img)
    head_layer.alpha_composite(mouth, (max(0, mx), max(0, my)))

    # Rotate head around neck pivot
    if abs(tilt_head) > 0.1:
        rot = head_layer.rotate(tilt_head, resample=Image.BILINEAR, expand=True)
    else:
        rot = head_layer

    # Neck position on body top center (collar opening)
    neck_x = bcx + int(math.sin(math.radians(tilt_body)) * 18)
    neck_y = bcy - int(body.height * 0.46)
    canvas.alpha_composite(rot, (neck_x - rot.width // 2, neck_y - int(rot.height * 0.88)))

    return canvas


# --------------------------------------------------------------------------- #
# Audio synthesis + Envelopes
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
        val = (np.sin(2 * np.pi * f0 * tt) + 0.28 * np.sin(4 * np.pi * f0 * tt)) * env * 0.065
        buf[start:start + seg] += val
        if k % 2 == 0:
            kk = min(int(0.12 * SR), n - start)
            tk = np.arange(kk) / SR
            fk = 95 * np.exp(-tk * 12) + 42
            pk = 2 * np.pi * np.cumsum(fk) / SR
            buf[start:start + kk] += (0.048 * np.exp(-tk * 22) * np.sin(pk)).astype(np.float32)
        k += 1
    return buf


def sfx_boom():
    t = np.arange(int(0.40 * SR)) / SR
    freq = 115 * np.exp(-t * 4.0) + 38
    phase = 2 * np.pi * np.cumsum(freq) / SR
    return (0.60 * np.exp(-t * 6.0) * np.sin(phase)).astype(np.float32)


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


def build_audio_and_events(dialogue, total_dur, workdir):
    master = np.zeros(int(total_dur * SR), dtype=np.float32)
    events = []
    cursor = int(0.20 * SR)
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
        max_slot = min(remaining / SR, 3.4 if not is_laugh else 1.6)
        x = fit_to_slot(x, max_slot)

        start_s = cursor / SR
        end_s = start_s + len(x) / SR
        spk_idx = 0 if spk == "m1" else 1
        events.append({
            "start": start_s, "end": end_s,
            "speaker_idx": spk_idx, "is_laugh": is_laugh,
            "pcm": x.copy(),
        })
        place_into(master, cursor, x)
        if i == 0:
            place_into(master, max(0, cursor - int(0.04 * SR)), boom * 0.22)
        pause_frames = int((0.08 if is_laugh else pause) * SR)
        cursor += len(x) + pause_frames

    music = make_music(total_dur)
    place_into(master, 0, music[:len(master)] * 0.38)
    master = normalize_peak(master, 0.9)
    audio_wav = Path(workdir) / "dialogue_audio.wav"
    write_wav(master, audio_wav)
    return audio_wav, events


def build_envelopes(events, total_dur):
    n_frames = int(total_dur * FPS)
    env0 = np.zeros(n_frames, dtype=np.float32)
    env1 = np.zeros(n_frames, dtype=np.float32)
    laugh = np.zeros(n_frames, dtype=np.float32)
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
            amp = min(1.0, rms * 8.5)
            if amp > 0.05:
                if ev["is_laugh"]:
                    laugh[fi] = max(laugh[fi], amp)
                    if ev["speaker_idx"] == 0:
                        env0[fi] = max(env0[fi], amp)
                    else:
                        env1[fi] = max(env1[fi], amp)
                else:
                    if ev["speaker_idx"] == 0:
                        env0[fi] = max(env0[fi], amp)
                    else:
                        env1[fi] = max(env1[fi], amp)

    def smooth(a, k=3):
        return np.convolve(a, np.ones(k, dtype=np.float32) / k, mode="same")
    return smooth(env0), smooth(env1), smooth(laugh)


# --------------------------------------------------------------------------- #
# Backgrounds (Pollinations + Rich Cinematic Fallback)
# --------------------------------------------------------------------------- #

def cover_crop_resize(img, w=W, h=H):
    ratio = max(w / img.width, h / img.height)
    nw, nh = int(img.width * ratio + 0.5), int(img.height * ratio + 0.5)
    img = img.resize((nw, nh), Image.LANCZOS)
    x0 = (nw - w) // 2
    y0 = (nh - h) // 2
    return img.crop((x0, y0, x0 + w, y0 + h))


def fetch_pollinations_bg(theme, idx, prompt):
    out = BG_DIR / f"{theme['name']}_{idx}.jpg"
    if out.exists() and out.stat().st_size > 15000:
        try:
            im = Image.open(out).convert("RGB")
            return cover_crop_resize(im)
        except Exception:
            pass

    enc = urllib.parse.quote(prompt[:420])
    seed = (abs(hash(theme["name"])) + idx * 1337) % 99999
    urls = [
        f"https://image.pollinations.ai/prompt/{enc}?width=720&height=1280&seed={seed}&nologo=true&model=flux",
        f"https://image.pollinations.ai/prompt/{enc}?width=720&height=1280&seed={seed}&nologo=true&model=turbo",
    ]
    for url in urls:
        try:
            r = requests.get(url, timeout=32, headers={"User-Agent": "Mozilla/5.0"})
            if r.status_code == 200 and len(r.content) > 15000:
                out.write_bytes(r.content)
                im = Image.open(out).convert("RGB")
                return cover_crop_resize(im)
        except Exception as e:
            log.warning("pollinations bg fail %s[%d]: %s", theme["name"], idx, e)
    return None


def draw_cinematic_fallback_bg(theme, idx):
    """Rich layered illustrated scene (sky, glow, silhouettes, reflections, bokeh)."""
    c1, c2 = theme["palette"]
    name = theme["name"]
    t = np.linspace(0, 1, H)[:, None, None]
    sky = (np.array(c1) * (1 - t) + np.array(c2) * t)
    # radial glow near horizon
    horizon = int(H * 0.56)
    yy, xx = np.mgrid[0:H, 0:W]
    dist = np.sqrt((xx - W * 0.5) ** 2 + (yy - horizon) ** 2)
    glow = np.clip(1.0 - dist / (H * 0.55), 0, 1) ** 2
    sky = np.clip(sky + glow[:, :, None] * np.array([90, 70, 50]), 0, 255).astype(np.uint8)
    img = Image.fromarray(sky, "RGB").convert("RGBA")

    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer, "RGBA")
    rng = random.Random(abs(hash(name)) + idx * 97)

    # Stars / bokeh in sky
    for _ in range(70):
        x = rng.randint(0, W)
        y = rng.randint(0, horizon - 40)
        r = rng.randint(1, 4)
        d.ellipse((x - r, y - r, x + r, y + r), fill=(255, 250, 220, rng.randint(80, 220)))

    # Distant hills / mountains
    pts = [(0, H)]
    for x in range(0, W + 40, 40):
        h = int(horizon - 50 - 120 * abs(math.sin(x * 0.006 + idx + rng.random() * 0.2)))
        pts.append((x, h))
    pts.append((W, H))
    d.polygon(pts, fill=(int(c1[0] * 0.7), int(c1[1] * 0.7), int(c2[2] * 0.6), 255))
    far = layer.filter(ImageFilter.GaussianBlur(radius=2))

    # Mid structures depending on theme
    mid = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    md = ImageDraw.Draw(mid, "RGBA")

    if name in ("tokyo_ramen", "dubai_night", "riyadh_blvd", "elpaso_street", "paris_rain"):
        # City skyline with glowing windows
        x = -20
        while x < W:
            bw = rng.randint(45, 95)
            bh = rng.randint(150, 420)
            if name == "dubai_night" and x > W * 0.42 and x < W * 0.62:
                bh = 580
            if name == "paris_rain" and x > W * 0.40 and x < W * 0.60:
                # Eiffel tower silhouette
                md.polygon([(x + bw * 0.5, horizon - 460), (x + bw * 0.2, horizon),
                            (x + bw * 0.8, horizon)], fill=(18, 16, 30, 255))
            else:
                md.rectangle((x, horizon - bh, x + bw, horizon), fill=(16, 20, 34, 245))
                for wy in range(horizon - bh + 16, horizon - 18, 30):
                    for wx in range(x + 10, x + bw - 12, 22):
                        if rng.random() > 0.35:
                            col = (255, 210, 95, 200) if rng.random() > 0.3 else (110, 220, 255, 180)
                            md.rectangle((wx, wy, wx + 10, wy + 14), fill=col)
            x += bw + rng.randint(4, 16)
        if name in ("tokyo_ramen", "paris_rain", "dubai_night", "riyadh_blvd"):
            # Wet ground / water reflection
            md.rectangle((0, horizon, W, H), fill=(int(c2[0] * 0.28), int(c2[1] * 0.28), int(c2[2] * 0.35), 255))
            refl = mid.crop((0, horizon - 320, W, horizon)).transpose(Image.FLIP_TOP_BOTTOM)
            refl = refl.filter(ImageFilter.GaussianBlur(radius=6))
            mid.alpha_composite(refl, (0, horizon + 8))
    elif name == "santorini_sunset":
        # White cliff + blue domes
        md.polygon([(0, horizon + 180), (W * 0.45, horizon - 20), (W, horizon + 140), (W, H), (0, H)],
                   fill=(235, 228, 220, 255))
        for dx, dy, r in ((W * 0.18, horizon - 60, 46), (W * 0.36, horizon - 10, 38)):
            md.ellipse((dx - r, dy - r, dx + r, dy + r), fill=(35, 110, 205, 255))
            md.rectangle((dx - r * 0.7, dy, dx + r * 0.7, dy + r * 0.6), fill=(245, 242, 238, 255))
        # Sea + sun path
        md.rectangle((0, horizon, W, H), fill=(38, 98, 155, 255))
        for y in range(horizon, H, 14):
            w_p = int(60 + (y - horizon) * 0.35)
            md.ellipse((W * 0.5 - w_p, y, W * 0.5 + w_p, y + 8), fill=(255, 205, 120, 90))
    elif name == "campfire_night":
        # Pine trees
        for i in range(14):
            tx = int(i * W / 12 + rng.randint(-20, 20))
            th = rng.randint(380, 680)
            for lvl in range(6):
                ww = 90 - lvl * 11
                yy = horizon - th + lvl * (th // 7)
                md.polygon([(tx, yy), (tx - ww, yy + 130), (tx + ww, yy + 130)], fill=(8, 22, 18, 255))
        md.rectangle((0, horizon, W, H), fill=(18, 16, 12, 255))
        # Fire glow
        fy = int(H * 0.80)
        for r, a in ((260, 35), (170, 70), (95, 130), (45, 220)):
            md.ellipse((W * 0.5 - r, fy - r * 0.55, W * 0.5 + r, fy + r * 0.55),
                       fill=(255, int(120 + r * 0.2), 25, a))
    elif name == "alps_snow":
        # Jagged snowy peaks
        pts = [(0, H), (0, horizon)]
        for x in range(0, W + 60, 60):
            pts.append((x, horizon - rng.randint(80, 260)))
        pts += [(W, H)]
        md.polygon(pts, fill=(235, 242, 250, 255))
        md.polygon([(W * 0.35, horizon - 290), (W * 0.62, horizon - 120), (W * 0.15, horizon - 60)],
                   fill=(185, 205, 228, 255))
        md.rectangle((0, horizon + 80, W, H), fill=(238, 244, 252, 255))

    mid = mid.filter(ImageFilter.GaussianBlur(radius=1.5))

    # Combine layers
    img.alpha_composite(far)
    img.alpha_composite(mid)

    # Foreground bokeh lights
    bokeh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    bd = ImageDraw.Draw(bokeh, "RGBA")
    for _ in range(38):
        x = rng.randint(0, W)
        y = rng.randint(int(H * 0.25), int(H * 0.92))
        r = rng.randint(10, 38)
        col = (rng.randint(180, 255), rng.randint(150, 240), rng.randint(90, 220), rng.randint(25, 75))
        bd.ellipse((x - r, y - r, x + r, y + r), fill=col)
    bokeh = bokeh.filter(ImageFilter.GaussianBlur(radius=6))
    img.alpha_composite(bokeh)
    return img.convert("RGB")


def get_theme_backgrounds(theme):
    bgs = []
    for i, prompt in enumerate(theme["bg_prompts"][:SHOT_COUNT]):
        bg = fetch_pollinations_bg(theme, i, prompt)
        if bg is None:
            bg = draw_cinematic_fallback_bg(theme, i)
        bgs.append(bg)
    while len(bgs) < SHOT_COUNT:
        bgs.append(bgs[-1])
    return bgs


# --------------------------------------------------------------------------- #
# Weather particles
# --------------------------------------------------------------------------- #

class Particles:
    def __init__(self, weather, seed=0):
        self.weather = weather
        rng = random.Random(seed)
        self.parts = []
        cnt = 140 if weather in ("rain", "snow", "fire") else 80
        for _ in range(cnt):
            self.parts.append({
                "x": rng.uniform(0, W),
                "y": rng.uniform(0, H),
                "vx": rng.uniform(-2.5, 2.5),
                "vy": rng.uniform(6, 18) if weather in ("rain", "snow") else rng.uniform(-5, -1.2),
                "r": rng.uniform(1.5, 5.2),
                "a": rng.uniform(0.25, 0.85),
                "ph": rng.uniform(0, 6.28),
            })

    def draw(self, img_rgba, t):
        overlay = Image.new("RGBA", img_rgba.size, (0, 0, 0, 0))
        d = ImageDraw.Draw(overlay, "RGBA")
        w = self.weather
        for p in self.parts:
            if w == "rain":
                x = (p["x"] - t * 280) % W
                y = (p["y"] + t * 760) % H
                d.line((x, y, x - 7, y + 30), fill=(205, 232, 255, int(190 * p["a"])), width=2)
            elif w == "snow":
                x = (p["x"] + math.sin(t * 2 + p["ph"]) * 40) % W
                y = (p["y"] + t * 130) % H
                r = p["r"] * 1.15
                d.ellipse((x - r, y - r, x + r, y + r), fill=(248, 252, 255, int(230 * p["a"])))
            elif w == "fire":
                x = (p["x"] + math.sin(t * 4 + p["ph"]) * 32) % W
                y = (H - 120 - ((t * 190 + p["y"]) % 850))
                r = p["r"] * (1.0 + 0.3 * math.sin(t * 12 + p["ph"]))
                d.ellipse((x - r, y - r, x + r, y + r), fill=(255, int(120 + 90 * p["a"]), 25, int(220 * p["a"])))
            elif w == "dust":
                x = (p["x"] + t * 55) % W
                y = (p["y"] + math.sin(t * 2 + p["ph"]) * 22) % H
                r = p["r"]
                d.ellipse((x - r, y - r, x + r, y + r), fill=(255, 236, 190, int(125 * p["a"])))
            else:  # sparks / sun
                x = (p["x"] + math.sin(t * 1.8 + p["ph"]) * 40) % W
                y = (p["y"] - t * 42 * (0.4 + p["a"])) % H
                r = p["r"] * 1.3
                d.ellipse((x - r, y - r, x + r, y + r), fill=(255, 228, 145, int(175 * (0.5 + 0.5 * math.sin(t * 4 + p["ph"])))))
        img_rgba.alpha_composite(overlay)


# --------------------------------------------------------------------------- #
# Renderer
# --------------------------------------------------------------------------- #

def render_video(theme, rig1, rig2, events, audio_wav, total_dur, workdir):
    n_frames = int(total_dur * FPS)
    env0, env1, laugh_env = build_envelopes(events, total_dur)
    bgs = get_theme_backgrounds(theme)
    parts = Particles(theme.get("weather", "sparks"), seed=abs(hash(theme["name"])) % 9999)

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
    light = theme.get("lighting", "neon")

    try:
        for fi in range(n_frames):
            t = fi / FPS
            shot = min(SHOT_COUNT - 1, fi // frames_per_shot)
            st = (fi % frames_per_shot) / FPS

            # Camera pan/zoom
            zoom = 1.08 + 0.04 * math.sin(st * 0.9 + shot)
            bg = bgs[shot]
            nw, nh = int(W * zoom), int(H * zoom)
            bg_rs = bg.resize((nw, nh), Image.BILINEAR)
            ox = int((nw - W) * (0.5 + 0.12 * math.sin(st * 0.7 + shot * 1.2)))
            oy = int((nh - H) * (0.5 + 0.09 * math.cos(st * 0.6 + shot)))
            frame = bg_rs.crop((ox, oy, ox + W, oy + H)).convert("RGBA")

            # Envelopes
            a0 = float(env0[fi])
            a1 = float(env1[fi])
            la = float(laugh_env[fi])

            # Shot framing
            if shot == 0:
                cx1, cy1, sc1 = W * 0.28, H * 0.60, 0.86
                cx2, cy2, sc2 = W * 0.72, H * 0.60, 0.86
            elif shot == 1:
                cx1, cy1, sc1 = W * 0.42, H * 0.58, 1.10
                cx2, cy2, sc2 = W * 0.84, H * 0.64, 0.74
            elif shot == 2:
                cx1, cy1, sc1 = W * 0.16, H * 0.64, 0.74
                cx2, cy2, sc2 = W * 0.58, H * 0.58, 1.10
            elif shot == 3:
                cx1, cy1, sc1 = W * 0.30, H * 0.58, 1.14
                cx2, cy2, sc2 = W * 0.70, H * 0.58, 1.14
            else:
                cx1, cy1, sc1 = W * 0.31, H * 0.60, 0.90
                cx2, cy2, sc2 = W * 0.69, H * 0.60, 0.90

            # Cut punch-in
            if st < 0.16:
                punch = 1.05 - 0.05 * (st / 0.16)
                sc1 *= punch
                sc2 *= punch

            # Motion
            bob_base = math.sin(t * 4.4) * 6.0
            laugh_shake = math.sin(t * 30.0) * 8.0 * la

            # Char 1
            amp_c1 = a0
            tilt_h1 = math.sin(t * 3.6) * 3.5 + math.sin(t * 21) * 2.8 * a0 + math.sin(t * 28) * 4.5 * la
            tilt_b1 = math.sin(t * 2.4) * 2.0 + math.sin(t * 26) * 3.0 * la
            squash1 = 1.0 + 0.035 * math.sin(t * 5.0) + (0.06 * la)
            c1_img = compose_character_frame(rig1, a0, la, tilt_h1, tilt_b1, squash1, bob_base + laugh_shake * 0.8 - a0 * 5)
            if abs(sc1 - 1.0) > 0.01:
                c1_img = c1_img.resize((max(10, int(c1_img.width * sc1)), max(10, int(c1_img.height * sc1))), Image.BILINEAR)
            frame.alpha_composite(c1_img, (int(cx1 - c1_img.width / 2), int(cy1 - c1_img.height * 0.52)))

            # Char 2
            tilt_h2 = -math.sin(t * 3.4 + 1.0) * 3.5 + math.sin(t * 22 + 1) * 2.8 * a1 + math.sin(t * 29 + 1) * 4.5 * la
            tilt_b2 = -math.sin(t * 2.3 + 0.7) * 2.0 + math.sin(t * 27 + 1) * 3.0 * la
            squash2 = 1.0 + 0.035 * math.sin(t * 5.2 + 1.2) + (0.06 * la)
            c2_img = compose_character_frame(rig2, a1, la, tilt_h2, tilt_b2, squash2, bob_base * 0.9 + laugh_shake * 0.8 - a1 * 5)
            if abs(sc2 - 1.0) > 0.01:
                c2_img = c2_img.resize((max(10, int(c2_img.width * sc2)), max(10, int(c2_img.height * sc2))), Image.BILINEAR)
            frame.alpha_composite(c2_img, (int(cx2 - c2_img.width / 2), int(cy2 - c2_img.height * 0.52)))

            # Lighting tint
            arr = np.array(frame.convert("RGB"), dtype=np.float32)
            if light == "fire":
                fl = 0.07 * (0.5 + 0.5 * math.sin(t * 18))
                arr += np.array([60 * fl, 28 * fl, 0])
            elif light == "golden":
                arr += np.array([16, 9, -4])
            elif light == "neon":
                arr += np.array([3, 5, 16])
            arr = np.clip(arr, 0, 255).astype(np.uint8)
            frame = Image.fromarray(arr, "RGB").convert("RGBA")

            parts.draw(frame, t)

            # Subtle vignette
            vig = Image.new("L", (W, H), 0)
            vd = ImageDraw.Draw(vig)
            vd.ellipse((-W * 0.22, -H * 0.12, W * 1.22, H * 1.12), fill=255)
            vig = vig.filter(ImageFilter.GaussianBlur(radius=85))
            black = Image.new("RGBA", (W, H), (0, 0, 0, 255))
            final_frame = Image.composite(frame, black, vig.point(lambda p: 205 + p // 5)).convert("RGB")

            proc.stdin.write(final_frame.tobytes())
    finally:
        try:
            proc.stdin.close()
        except Exception:
            pass
        err = proc.stderr.read().decode(errors="ignore") if proc.stderr else ""
        rc = proc.wait(timeout=600)
        if rc != 0:
            raise RuntimeError(f"ffmpeg failed: {err[-1000:]}")

    if not out.exists() or out.stat().st_size < 10_000:
        raise RuntimeError("Failed producing final video")
    return out


# --------------------------------------------------------------------------- #
# Main Job
# --------------------------------------------------------------------------- #

def generate_cartoon_video(state, target_chat, theme_idx=None, is_auto=False):
    workdir = Path(tempfile.mkdtemp(prefix="cartoon_", dir=str(CACHE_DIR)))
    try:
        if not is_auto:
            send_message(target_chat, "🎬 جارٍ تجهيز الفيديو الكرتوني المتحرك (Lip-Sync + خلفيات متحركة)...")

        sheet1 = find_sheet(1)
        sheet2 = find_sheet(2)
        parts1 = extract_all_from_sheet(sheet1, 1)
        parts2 = extract_all_from_sheet(sheet2, 2)
        rig1 = build_rig(parts1, body_height=640)
        rig2 = build_rig(parts2, body_height=640)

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

        audio_wav, events = build_audio_and_events(th["dialogue"], TOTAL_DUR, workdir)
        out = render_video(th, rig1, rig2, events, audio_wav, TOTAL_DUR, workdir)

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
# Telegram updates & Queue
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
