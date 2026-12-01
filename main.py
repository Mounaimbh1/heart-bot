# -*- coding: utf-8 -*-
"""
Telegram Emotional Story Video Bot
----------------------------------
- Gemini (gemini-2.5-flash)  -> emotional 5-scene story (JSON)
- Pollinations.ai (flux)     -> 9:16 images with no humans (validated with Pillow)
- edge-tts                   -> deep cinematic English narration
- FFmpeg                     -> Ken-Burns zoom, ambient music mix, Telegram-safe MP4
- Arabic subtitles           -> arabic_reshaper + python-bidi + Pillow

Required environment variables:
    GEMINI_API_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID

Optional environment variables:
    TIMEZONE         (default: Asia/Riyadh)
    SCHEDULE_TIMES   (default: 09:00,15:00,21:00)
    GEMINI_MODEL     (default: gemini-2.5-flash)
    MUSIC_URL        (direct link to a royalty-free ambient piano track)
    VIDEO_W/VIDEO_H  (default: 1080 / 1920)
    VIDEO_FPS        (default: 24)
    PORT             (default: 10000, set automatically by Render)
"""

import asyncio
import io
import json
import logging
import os
import queue
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote
from zoneinfo import ZoneInfo

import arabic_reshaper
import edge_tts
import requests
from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageStat

try:
    from bidi import get_display  # python-bidi >= 0.5
except ImportError:  # pragma: no cover
    from bidi.algorithm import get_display  # python-bidi < 0.5

# ----------------------------------------------------------------------------
# Configuration
# ----------------------------------------------------------------------------
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip()
TZ_NAME = os.environ.get("TIMEZONE", "Asia/Riyadh").strip()
SCHEDULE_TIMES = [
    t.strip()
    for t in os.environ.get("SCHEDULE_TIMES", "09:00,15:00,21:00").split(",")
    if re.fullmatch(r"\d{2}:\d{2}", t.strip())
]
PORT = int(os.environ.get("PORT", "10000"))

VIDEO_W = int(os.environ.get("VIDEO_W", "1080"))
VIDEO_H = int(os.environ.get("VIDEO_H", "1920"))
FPS = int(os.environ.get("VIDEO_FPS", "24"))

VOICE = "en-US-ChristopherNeural"
VOICE_RATE = "-8%"
VOICE_PITCH = "-7Hz"

MUSIC_VOLUME = 0.12
MUSIC_FADE_SECONDS = 2
LEAD_IN = 0.3      # silence before narration in each scene (seconds)
TAIL_OUT = 0.5     # silence after narration in each scene (seconds)
FINAL_TAIL = 1.2   # extra tail on the last scene (seconds)
IMAGE_RETRIES = 5

ASSET_DIR = os.path.join(tempfile.gettempdir(), "story_bot_assets")
os.makedirs(ASSET_DIR, exist_ok=True)

MUSIC_URLS = [
    u
    for u in [
        os.environ.get("MUSIC_URL", "").strip(),
        "https://opengameart.org/sites/default/files/vampires_piano.mp3",
        "https://opengameart.org/sites/default/files/haunting%20piano.mp3",
    ]
    if u
]

FONT_URLS = [
    "https://raw.githubusercontent.com/google/fonts/main/ofl/amiri/Amiri-Bold.ttf",
    "https://cdn.jsdelivr.net/gh/google/fonts@main/ofl/amiri/Amiri-Bold.ttf",
    "https://raw.githubusercontent.com/google/fonts/main/ofl/amiri/Amiri-Regular.ttf",
    "https://raw.githubusercontent.com/google/fonts/main/ofl/cairo/Cairo%5Bslnt%2Cwght%5D.ttf",
]
SYSTEM_FONT_PATHS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
]

THEMES = [
    "silent exhaustion - being tired but still carrying on without anyone noticing",
    "true friendship - the one who stays when everyone else leaves",
    "betrayal and rising again - being let down, then slowly standing up stronger",
    "peace and hope - after a long storm, a quiet light returns",
    "the value of time - moments with loved ones that never come back",
    "healing slowly - small steps are still steps",
    "gratitude for ordinary days - the quiet blessings we overlook",
    "a parent's silent sacrifice - love that never asks for thanks",
    "letting go - releasing what hurt us so we can breathe again",
    "patience - good things grow slowly like a tree",
]

LOG = logging.getLogger("storybot")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    stream=sys.stdout,
)

job_queue = queue.Queue()
_last_theme = {"value": None}
_music_cache = {"path": None}
_font_cache = {"path": None, "loaded": False}


def mask(text):
    """Hide secrets from logs / notifications."""
    text = str(text)
    for secret in (TELEGRAM_BOT_TOKEN, GEMINI_API_KEY):
        if secret:
            text = text.replace(secret, "***")
    return text


# ----------------------------------------------------------------------------
# FFmpeg helpers
# ----------------------------------------------------------------------------
def find_ffmpeg():
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("FFmpeg not found (install imageio-ffmpeg): %s" % exc)


FFMPEG = None  # resolved in main()


def run_ffmpeg(args, timeout=1800):
    cmd = [FFMPEG, "-y", "-hide_banner", "-loglevel", "error"] + args
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        tail = (proc.stderr or "")[-900:]
        raise RuntimeError("ffmpeg failed (%s): %s" % (proc.returncode, tail))


def media_duration(path):
    proc = subprocess.run(
        [FFMPEG, "-hide_banner", "-i", path],
        capture_output=True,
        text=True,
        timeout=120,
    )
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", proc.stderr or "")
    if not match:
        raise RuntimeError("Cannot read duration of %s" % os.path.basename(path))
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


# ----------------------------------------------------------------------------
# 1) Story generation (Gemini)
# ----------------------------------------------------------------------------
SYSTEM_PROMPT = (
    "You are a gifted storyteller who writes short, deeply moving, heart-touching "
    "stories that make people want to share them with the people they love. "
    "You always answer with valid JSON only, no markdown, no commentary."
)


def build_story_prompt(theme):
    return f"""
Write ONE short emotional story for a vertical video of 35-45 seconds, split into exactly 5 scenes.
Theme: {theme}

Rules:
- Tone: human, warm, sincere, poetic. No clichés, no preaching, no religion-specific content.
- The story is told ONLY through symbols, nature and objects (an empty bench, a candle, rain on a window, a lone tree, an old clock...). Never describe a person on screen.
- Total English narration length: 92-105 words (about 17-21 words per scene).
- The 5th scene must end with a gentle line that encourages the viewer to share this video with someone they love.

Return a JSON object with exactly these keys:
{{
  "title_ar": "short emotional Arabic title (max 60 characters)",
  "caption_ar": "Arabic Facebook-ready post text: 2-4 touching lines, then 3-4 Arabic hashtags (max 500 characters)",
  "scenes": [
    {{
      "english_narration": "poetic English narration for this scene, spoken by a deep calm narrator",
      "arabic_subtitle": "moving Arabic text shown on screen for this scene (simple Modern Standard Arabic, max 110 characters, no English)",
      "image_prompt": "cinematic English description of the image: nature, light, weather, symbolic objects. 25-45 words. ABSOLUTELY NO humans, people, faces, hands, bodies or silhouettes."
    }}
  ]
}}
The "scenes" array must contain exactly 5 objects.
""".strip()


def _extract_json(text):
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("No JSON object in Gemini response")
    return json.loads(text[start : end + 1])


def _validate_story(data):
    if isinstance(data, list) and data:
        data = data[0]
    if not isinstance(data, dict):
        raise ValueError("Story is not an object")
    scenes = data.get("scenes")
    if not isinstance(scenes, list) or len(scenes) < 5:
        raise ValueError("Story needs 5 scenes")
    clean = []
    for scene in scenes[:5]:
        if not isinstance(scene, dict):
            raise ValueError("Scene is not an object")
        item = {}
        for key in ("english_narration", "arabic_subtitle", "image_prompt"):
            value = str(scene.get(key, "")).strip()
            if len(value) < 5:
                raise ValueError("Scene field missing: %s" % key)
            item[key] = value
        clean.append(item)
    title = str(data.get("title_ar", "")).strip() or "قصة من القلب"
    caption = str(data.get("caption_ar", "")).strip() or title
    return {"title_ar": title[:100], "caption_ar": caption, "scenes": clean}


def pick_theme():
    options = [t for t in THEMES if t != _last_theme["value"]] or THEMES
    theme = random.choice(options)
    _last_theme["value"] = theme
    return theme


def generate_story():
    theme = pick_theme()
    LOG.info("Theme: %s", theme)
    url = "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent" % GEMINI_MODEL
    body = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": build_story_prompt(theme)}]}],
        "generationConfig": {
            "temperature": 1.0,
            "maxOutputTokens": 4096,
            "responseMimeType": "application/json",
            "thinkingConfig": {"thinkingBudget": 0},
        },
    }
    headers = {"Content-Type": "application/json", "x-goog-api-key": GEMINI_API_KEY}
    last_error = None
    for attempt in range(1, 6):
        try:
            resp = requests.post(url, headers=headers, json=body, timeout=120)
            if resp.status_code != 200:
                raise RuntimeError("Gemini HTTP %s: %s" % (resp.status_code, resp.text[:300]))
            data = resp.json()
            candidates = data.get("candidates") or []
            if not candidates:
                raise RuntimeError("Gemini returned no candidates")
            parts = (candidates[0].get("content") or {}).get("parts") or []
            text = "".join(p.get("text", "") for p in parts)
            return _validate_story(_extract_json(text))
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            LOG.warning("Gemini attempt %s failed: %s", attempt, mask(exc))
            time.sleep(min(5 * attempt, 30))
    raise RuntimeError("Story generation failed: %s" % mask(last_error))


# ----------------------------------------------------------------------------
# 2) Images (Pollinations + Pillow validation)
# ----------------------------------------------------------------------------
_HUMAN_WORDS = (
    "person|people|persons|man|men|woman|women|girl|girls|boy|boys|child|children|kid|kids|"
    "human|humans|face|faces|portrait|figure|figures|silhouette|silhouettes|hand|hands|"
    "crowd|couple|lover|lovers|mother|father|baby|body|bodies|eyes|selfie|traveler|traveller|"
    "walker|wanderer|character|characters|someone|somebody"
)
_NEGATION_RE = re.compile(
    r"(?<![\w-])(?:no|without|avoid)\s+(?:any\s+)?(?:%s)(?![\w-])" % _HUMAN_WORDS, re.I
)
_HUMAN_RE = re.compile(r"(?<![\w-])(?:%s)(?![\w-])" % _HUMAN_WORDS, re.I)

IMAGE_STYLE = (
    "ultra realistic photograph, 8K, hyper detailed, cinematic lighting, dramatic moody atmosphere, "
    "shallow depth of field, vertical composition, empty scene, no humans, no people, no faces, "
    "no text, no watermark"
)


def sanitize_image_prompt(prompt):
    text = _NEGATION_RE.sub("", prompt)
    text = _HUMAN_RE.sub("", text)
    text = re.sub(r"\s{2,}", " ", text)
    text = re.sub(r"\s+([,.;])", r"\1", text)
    text = re.sub(r"([,.;])\s*([,.;])+", r"\1", text)
    return text.strip(" ,.;") or "a quiet empty landscape at dusk"


def validate_image(img):
    """Raise ValueError if the image is tiny, black, blank or washed out."""
    img = img.convert("RGB")
    if min(img.size) < 400:
        raise ValueError("image too small %sx%s" % img.size)
    gray = img.convert("L")
    low, high = gray.getextrema()
    stat = ImageStat.Stat(gray)
    if high < 40 or stat.mean[0] < 8:
        raise ValueError("image is black/empty")
    if stat.stddev[0] < 5:
        raise ValueError("image is flat/blank")
    if low > 240:
        raise ValueError("image is white/blank")
    return img


def validate_image_file(path):
    if not os.path.exists(path) or os.path.getsize(path) < 15000:
        raise ValueError("image file missing or too small")
    with Image.open(path) as probe:
        probe.verify()
    with Image.open(path) as img:
        img.load()
        validate_image(img)


def fallback_image(dest):
    """Dark cinematic gradient used only if Pollinations fails completely."""
    grad = Image.linear_gradient("L").resize((VIDEO_W, VIDEO_H))
    color = ImageOps.colorize(grad, black="#0b1026", mid="#2b3a67", white="#d9904a")
    color.save(dest, "JPEG", quality=92)


def fetch_image(prompt, dest):
    full_prompt = "%s, %s" % (sanitize_image_prompt(prompt), IMAGE_STYLE)
    url = "https://image.pollinations.ai/prompt/" + quote(full_prompt, safe="")
    headers = {"User-Agent": "Mozilla/5.0 (StoryBot)"}
    token = os.environ.get("POLLINATIONS_TOKEN", "").strip()
    if token:
        headers["Authorization"] = "Bearer " + token
    for attempt in range(1, IMAGE_RETRIES + 1):
        try:
            params = {
                "width": VIDEO_W,
                "height": VIDEO_H,
                "model": "flux",
                "nologo": "true",
                "enhance": "false",
                "seed": random.randint(1, 99999999),
            }
            resp = requests.get(url, params=params, headers=headers, timeout=180)
            if resp.status_code != 200:
                raise RuntimeError("HTTP %s" % resp.status_code)
            if "image" not in resp.headers.get("Content-Type", "").lower():
                raise RuntimeError("response is not an image")
            if len(resp.content) < 15000:
                raise RuntimeError("image too small in bytes")
            img = Image.open(io.BytesIO(resp.content))
            img.load()
            img = validate_image(img)
            img = ImageOps.fit(img, (VIDEO_W, VIDEO_H), method=Image.LANCZOS)
            img.save(dest, "JPEG", quality=92)
            validate_image_file(dest)
            return True
        except Exception as exc:  # noqa: BLE001
            LOG.warning("Image attempt %s/%s failed: %s", attempt, IMAGE_RETRIES, mask(exc))
            time.sleep(min(3 * attempt, 15))
    LOG.error("Pollinations failed; using gradient fallback image")
    fallback_image(dest)
    return False


# ----------------------------------------------------------------------------
# 3) Arabic subtitles on image
# ----------------------------------------------------------------------------
def _load_font_file(path, size):
    return ImageFont.truetype(path, size, layout_engine=ImageFont.Layout.BASIC)


def ensure_font_path():
    if _font_cache["loaded"]:
        return _font_cache["path"]
    candidates = [os.path.join(ASSET_DIR, "arabic_font.ttf")]
    for path in candidates:
        if os.path.exists(path):
            try:
                _load_font_file(path, 40)
                _font_cache.update(path=path, loaded=True)
                return path
            except Exception:  # noqa: BLE001
                os.remove(path)
    target = candidates[0]
    for url in FONT_URLS:
        try:
            resp = requests.get(url, timeout=60)
            if resp.status_code == 200 and len(resp.content) > 40000:
                with open(target, "wb") as handle:
                    handle.write(resp.content)
                _load_font_file(target, 40)
                LOG.info("Arabic font downloaded: %s", url)
                _font_cache.update(path=target, loaded=True)
                return target
        except Exception as exc:  # noqa: BLE001
            LOG.warning("Font download failed (%s): %s", url, mask(exc))
            if os.path.exists(target):
                try:
                    os.remove(target)
                except OSError:
                    pass
    for path in SYSTEM_FONT_PATHS:
        if os.path.exists(path):
            try:
                _load_font_file(path, 40)
                LOG.warning("Using system font: %s", path)
                _font_cache.update(path=path, loaded=True)
                return path
            except Exception:  # noqa: BLE001
                continue
    LOG.error("No Arabic-capable font found; subtitles may not render correctly")
    _font_cache.update(path=None, loaded=True)
    return None


def _get_font(size):
    path = ensure_font_path()
    if path:
        return _load_font_file(path, size)
    return ImageFont.load_default()


def _shape(text):
    return get_display(arabic_reshaper.reshape(text))


def _wrap(draw, text, font, max_width):
    lines, current = [], []
    for word in text.split():
        trial = " ".join(current + [word])
        if not current or draw.textlength(_shape(trial), font=font) <= max_width:
            current.append(word)
        else:
            lines.append(" ".join(current))
            current = [word]
    if current:
        lines.append(" ".join(current))
    return lines


def render_subtitle(src_path, text, dest_path):
    base = Image.open(src_path).convert("RGBA")
    width, height = base.size
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    text = " ".join(text.split())

    max_text_width = width - 160
    font, lines, size = None, [], 60
    for size in (62, 58, 54, 50, 46, 42, 38):
        font = _get_font(size)
        lines = _wrap(draw, text, font, max_text_width)
        if len(lines) <= 4:
            break

    line_height = int(size * 1.6)
    pad_y = 30
    box_h = len(lines) * line_height + 2 * pad_y
    center_y = int(height * 0.79)
    y0 = max(int(height * 0.62), center_y - box_h // 2)
    y1 = min(height - 140, y0 + box_h)
    y0 = y1 - box_h
    draw.rounded_rectangle((40, y0, width - 40, y1), radius=36, fill=(0, 0, 0, 165))

    for index, line in enumerate(lines):
        shown = _shape(line)
        line_w = draw.textlength(shown, font=font)
        x = (width - line_w) / 2
        y = y0 + pad_y + index * line_height
        draw.text((x, y), shown, font=font, fill=(255, 255, 255, 255))

    Image.alpha_composite(base, overlay).convert("RGB").save(dest_path, "JPEG", quality=92)


# ----------------------------------------------------------------------------
# 4) Narration (edge-tts)
# ----------------------------------------------------------------------------
async def _tts(text, path):
    communicate = edge_tts.Communicate(text, VOICE, rate=VOICE_RATE, pitch=VOICE_PITCH)
    await communicate.save(path)


def synthesize(text, path):
    last_error = None
    for attempt in range(1, 5):
        try:
            asyncio.run(_tts(text, path))
            if os.path.exists(path) and os.path.getsize(path) > 2000 and media_duration(path) > 0.5:
                return
            raise RuntimeError("TTS produced an empty file")
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            LOG.warning("TTS attempt %s failed: %s", attempt, mask(exc))
            time.sleep(3 * attempt)
    raise RuntimeError("TTS failed: %s" % mask(last_error))


# ----------------------------------------------------------------------------
# 5) Background music (download + FFmpeg fallback)
# ----------------------------------------------------------------------------
def _generate_fallback_music(dest):
    """Warm ambient pad (A minor chord) built with FFmpeg only."""
    duration = 60
    args = []
    for freq in (110.0, 164.81, 220.0, 261.63, 329.63):
        args += ["-f", "lavfi", "-i", "sine=frequency=%s:sample_rate=44100:duration=%d" % (freq, duration)]
    args += [
        "-filter_complex",
        "[0:a][1:a][2:a][3:a][4:a]amix=inputs=5:duration=longest,volume=3.5,"
        "lowpass=f=1100,tremolo=f=0.18:d=0.35,aecho=0.8:0.7:600:0.35,"
        "afade=t=in:d=3,aformat=channel_layouts=stereo[a]",
        "-map", "[a]", "-c:a", "pcm_s16le", dest,
    ]
    run_ffmpeg(args, timeout=300)


def get_music():
    cached = _music_cache["path"]
    if cached and os.path.exists(cached):
        return cached
    for index, url in enumerate(MUSIC_URLS):
        dest = os.path.join(ASSET_DIR, "music_%d.audio" % index)
        try:
            resp = requests.get(url, timeout=90, stream=True, headers={"User-Agent": "Mozilla/5.0"})
            if resp.status_code != 200:
                raise RuntimeError("HTTP %s" % resp.status_code)
            total = 0
            with open(dest, "wb") as handle:
                for chunk in resp.iter_content(chunk_size=65536):
                    total += len(chunk)
                    if total > 40 * 1024 * 1024:
                        raise RuntimeError("file too large")
                    handle.write(chunk)
            if total < 100000 or media_duration(dest) < 20:
                raise RuntimeError("invalid or too short audio")
            LOG.info("Music downloaded from %s", url)
            _music_cache["path"] = dest
            return dest
        except Exception as exc:  # noqa: BLE001
            LOG.warning("Music download failed (%s): %s", url, mask(exc))
            if os.path.exists(dest):
                try:
                    os.remove(dest)
                except OSError:
                    pass
    dest = os.path.join(ASSET_DIR, "music_fallback.wav")
    if not os.path.exists(dest):
        LOG.info("Generating fallback ambient music with FFmpeg")
        _generate_fallback_music(dest)
    _music_cache["path"] = dest
    return dest


# ----------------------------------------------------------------------------
# 6) Video assembly (FFmpeg)
# ----------------------------------------------------------------------------
def build_scene_clip(image_path, audio_path, out_path, clip_duration, zoom_in):
    frames = max(int(round(clip_duration * FPS)), 2)
    if zoom_in:
        zoom_expr = "1+0.12*on/%d" % frames
    else:
        zoom_expr = "1.12-0.12*on/%d" % frames
    big_w = (int(VIDEO_W * 1.5) // 2) * 2
    big_h = (int(VIDEO_H * 1.5) // 2) * 2
    video_filter = (
        "scale=%d:%d,zoompan=z='%s':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=%d:s=%dx%d:fps=%d,"
        "format=yuv420p" % (big_w, big_h, zoom_expr, frames, VIDEO_W, VIDEO_H, FPS)
    )
    delay_ms = int(LEAD_IN * 1000)
    audio_filter = (
        "aresample=44100,aformat=channel_layouts=stereo,adelay=%d|%d,apad" % (delay_ms, delay_ms)
    )
    run_ffmpeg(
        [
            "-i", image_path,
            "-i", audio_path,
            "-vf", video_filter,
            "-af", audio_filter,
            "-t", "%.3f" % clip_duration,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
            "-pix_fmt", "yuv420p", "-profile:v", "high", "-level", "4.0",
            "-threads", "2",
            "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
            "-movflags", "+faststart",
            out_path,
        ]
    )


def mix_music(combined_path, music_path, out_path, total_duration):
    fade_start = max(total_duration - MUSIC_FADE_SECONDS, 0)
    filter_complex = (
        "[1:a]aresample=44100,aformat=channel_layouts=stereo,"
        "atrim=0:%.3f,asetpts=PTS-STARTPTS,volume=%s,"
        "afade=t=out:st=%.3f:d=%d[m];"
        "[0:a]aresample=44100,aformat=channel_layouts=stereo[n];"
        "[n][m]amix=inputs=2:duration=first:dropout_transition=0,volume=2[a]"
        % (total_duration, MUSIC_VOLUME, fade_start, MUSIC_FADE_SECONDS)
    )
    run_ffmpeg(
        [
            "-i", combined_path,
            "-stream_loop", "-1", "-i", music_path,
            "-filter_complex", filter_complex,
            "-map", "0:v", "-map", "[a]",
            "-t", "%.3f" % total_duration,
            "-c:v", "copy",
            "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
            "-movflags", "+faststart",
            out_path,
        ]
    )


def make_video(story, workdir):
    scenes = story["scenes"]
    clips = []
    for index, scene in enumerate(scenes, start=1):
        LOG.info("Scene %d/%d: image", index, len(scenes))
        raw_img = os.path.join(workdir, "scene%d_raw.jpg" % index)
        sub_img = os.path.join(workdir, "scene%d.jpg" % index)
        fetch_image(scene["image_prompt"], raw_img)
        render_subtitle(raw_img, scene["arabic_subtitle"], sub_img)

        LOG.info("Scene %d/%d: narration", index, len(scenes))
        narration = os.path.join(workdir, "narr%d.mp3" % index)
        synthesize(scene["english_narration"], narration)
        narr_len = media_duration(narration)
        clip_len = narr_len + LEAD_IN + TAIL_OUT + (FINAL_TAIL if index == len(scenes) else 0.0)

        LOG.info("Scene %d/%d: clip (%.1fs)", index, len(scenes), clip_len)
        clip_path = os.path.join(workdir, "clip%d.mp4" % index)
        build_scene_clip(sub_img, narration, clip_path, clip_len, zoom_in=(index % 2 == 1))
        clips.append(clip_path)
        time.sleep(1)

    list_file = os.path.join(workdir, "clips.txt")
    with open(list_file, "w", encoding="utf-8") as handle:
        for clip in clips:
            handle.write("file '%s'\n" % clip.replace("'", "'\\''"))
    combined = os.path.join(workdir, "combined.mp4")
    run_ffmpeg(["-f", "concat", "-safe", "0", "-i", list_file, "-c", "copy", combined])
    total = media_duration(combined)
    LOG.info("Combined duration: %.1fs", total)

    final_path = os.path.join(workdir, "final.mp4")
    music = get_music()
    try:
        mix_music(combined, music, final_path, total)
    except Exception as exc:  # noqa: BLE001
        LOG.warning("Music mix failed (%s); retrying with generated ambient track", mask(exc))
        fallback = os.path.join(ASSET_DIR, "music_fallback.wav")
        if not os.path.exists(fallback):
            _generate_fallback_music(fallback)
        mix_music(combined, fallback, final_path, total)

    if not os.path.exists(final_path) or os.path.getsize(final_path) < 50000:
        raise RuntimeError("Final video is missing or too small")
    final_len = media_duration(final_path)
    if final_len < 5:
        raise RuntimeError("Final video is too short")
    return final_path, final_len


# ----------------------------------------------------------------------------
# 7) Telegram
# ----------------------------------------------------------------------------
def tg_send_text(text):
    try:
        requests.post(
            "https://api.telegram.org/bot%s/sendMessage" % TELEGRAM_BOT_TOKEN,
            data={"chat_id": TELEGRAM_CHAT_ID, "text": text[:3900]},
            timeout=60,
        )
    except Exception as exc:  # noqa: BLE001
        LOG.warning("Could not send Telegram text: %s", mask(exc))


def tg_send_video(path, caption, duration):
    size_mb = os.path.getsize(path) / (1024 * 1024)
    LOG.info("Uploading video to Telegram (%.1f MB)", size_mb)
    if size_mb > 49:
        raise RuntimeError("Video is larger than Telegram's 50 MB bot limit")
    base = "https://api.telegram.org/bot%s/" % TELEGRAM_BOT_TOKEN
    last_error = None
    for attempt in range(1, 4):
        try:
            with open(path, "rb") as handle:
                resp = requests.post(
                    base + "sendVideo",
                    data={
                        "chat_id": TELEGRAM_CHAT_ID,
                        "caption": caption[:1024],
                        "supports_streaming": "true",
                        "width": VIDEO_W,
                        "height": VIDEO_H,
                        "duration": int(duration),
                    },
                    files={"video": ("story.mp4", handle, "video/mp4")},
                    timeout=600,
                )
            payload = resp.json()
            if resp.status_code == 200 and payload.get("ok"):
                return
            raise RuntimeError("Telegram error %s: %s" % (resp.status_code, str(payload)[:300]))
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            LOG.warning("Telegram upload attempt %s failed: %s", attempt, mask(exc))
            time.sleep(5 * attempt)
    raise RuntimeError("Telegram upload failed: %s" % mask(last_error))


# ----------------------------------------------------------------------------
# Jobs, worker, scheduler, health server
# ----------------------------------------------------------------------------
def run_job(label):
    LOG.info("=== Job started: %s ===", label)
    workdir = tempfile.mkdtemp(prefix="story_")
    try:
        story = generate_story()
        video_path, duration = make_video(story, workdir)
        caption = "%s\n\n%s" % (story["title_ar"], story["caption_ar"])
        tg_send_video(video_path, caption, duration)
        LOG.info("=== Job finished: %s ===", label)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def worker_loop():
    while True:
        label = job_queue.get()
        try:
            run_job(label)
        except Exception as exc:  # noqa: BLE001
            LOG.error("Job '%s' failed: %s", label, mask(exc))
            LOG.error(mask(traceback.format_exc()))
            tg_send_text("⚠️ تعذّر إنشاء الفيديو (%s):\n%s" % (label, mask(exc)[:500]))
        finally:
            job_queue.task_done()


def scheduler_loop():
    tz = ZoneInfo(TZ_NAME)
    fired = set()
    LOG.info("Scheduler active (%s): %s", TZ_NAME, ", ".join(SCHEDULE_TIMES))
    while True:
        now = datetime.now(tz)
        today = now.strftime("%Y-%m-%d")
        hhmm = now.strftime("%H:%M")
        key = "%s %s" % (today, hhmm)
        if hhmm in SCHEDULE_TIMES and key not in fired:
            fired.add(key)
            job_queue.put("scheduled %s" % hhmm)
            LOG.info("Queued scheduled job %s", hhmm)
        fired = {k for k in fired if k.startswith(today)}
        time.sleep(10)


class HealthCheckHandler(BaseHTTPRequestHandler):
    def _respond(self, with_body):
        body = b"OK - story bot is running"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if with_body:
            self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        self._respond(True)

    def do_HEAD(self):  # noqa: N802
        self._respond(False)

    def log_message(self, fmt, *args):  # silence default access logs
        return


def start_health_server():
    server = ThreadingHTTPServer(("0.0.0.0", PORT), HealthCheckHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    LOG.info("Health server listening on port %d", PORT)


def keep_alive_loop(url):
    while True:
        time.sleep(600)
        try:
            requests.get(url, timeout=30)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("Keep-alive ping failed: %s", mask(exc))


def main():
    global FFMPEG
    missing = [
        name
        for name, value in (
            ("GEMINI_API_KEY", GEMINI_API_KEY),
            ("TELEGRAM_BOT_TOKEN", TELEGRAM_BOT_TOKEN),
            ("TELEGRAM_CHAT_ID", TELEGRAM_CHAT_ID),
        )
        if not value
    ]
    if missing:
        LOG.error("Missing environment variables: %s", ", ".join(missing))
        sys.exit(1)
    if not SCHEDULE_TIMES:
        LOG.error("SCHEDULE_TIMES has no valid HH:MM values")
        sys.exit(1)

    start_health_server()
    FFMPEG = find_ffmpeg()
    LOG.info("FFmpeg: %s", FFMPEG)

    try:  # warm up assets so the first video is faster
        ensure_font_path()
        get_music()
    except Exception as exc:  # noqa: BLE001
        LOG.warning("Asset warm-up problem: %s", mask(exc))

    threading.Thread(target=worker_loop, daemon=True).start()

    ping_url = os.environ.get("RENDER_EXTERNAL_URL", "").strip() or os.environ.get("SELF_PING_URL", "").strip()
    if ping_url:
        threading.Thread(target=keep_alive_loop, args=(ping_url,), daemon=True).start()

    job_queue.put("test video on startup")
    scheduler_loop()


if __name__ == "__main__":
    main()
