# -*- coding: utf-8 -*-
"""
Telegram Emotional Story Video Bot - GitHub Actions edition
-----------------------------------------------------------
One run = one video: generate story -> images -> narration -> music -> MP4 -> Telegram -> exit.
Scheduling is done by .github/workflows/bot.yml (no loops, no web server).

- Gemini (3.x Flash + automatic fallback) -> emotional 5-scene story (JSON)
- Pollinations.ai (flux)     -> 9:16 images with no humans (validated with Pillow)
- edge-tts                   -> deep cinematic English narration (Shelby style)
- FFmpeg                     -> Ken-Burns zoom, ambient music mix, Telegram-safe MP4
- Arabic subtitles           -> arabic_reshaper + python-bidi + Pillow

Required environment variables (GitHub Secrets):
    GEMINI_API_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID

Optional: GEMINI_MODEL, GEMINI_FALLBACK_MODELS, ALLOW_FALLBACK_STORY, MUSIC_URL, VIDEO_W, VIDEO_H, VIDEO_FPS
Exit code: 0 on success, 1 on failure (so a failed run shows red in GitHub).
"""

import asyncio
import io
import json
import logging
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from urllib.parse import quote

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

GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.6-flash").strip()

VIDEO_W = int(os.environ.get("VIDEO_W", "1080"))
VIDEO_H = int(os.environ.get("VIDEO_H", "1920"))
FPS = int(os.environ.get("VIDEO_FPS", "24"))

# --- Mr. Shelby Voice Style (Deep, Raspy, Slow & Dramatic via free edge-tts) ---
VOICE = "en-US-ChristopherNeural"
VOICE_RATE = "-15%"
VOICE_PITCH = "-15Hz"

MUSIC_VOLUME = 0.12
MUSIC_FADE_SECONDS = 2
LEAD_IN = 0.3      # silence before narration in each scene (seconds)
TAIL_OUT = 0.5     # silence after narration in each scene (seconds)
FINAL_TAIL = 1.2   # extra tail on the last scene (seconds)
IMAGE_RETRIES = 5

# --- Gemini resilience settings ----------------------------------------------
DEFAULT_GEMINI_MODELS = [
    "gemini-3.6-flash",
    "gemini-flash-latest",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash",
]
_env_fallbacks = [m.strip() for m in os.environ.get("GEMINI_FALLBACK_MODELS", "").split(",") if m.strip()]
GEMINI_MODELS = list(dict.fromkeys([GEMINI_MODEL] + (_env_fallbacks or DEFAULT_GEMINI_MODELS)))
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_ATTEMPTS_PER_MODEL = 3     # tries on one model before moving to the next
GEMINI_TOTAL_BUDGET = 420         # max seconds spent talking to Gemini in one run
GEMINI_MAX_WAIT = 45              # longest single wait between retries (seconds)
GEMINI_MIN_INTERVAL = 3.0         # minimum gap between two Gemini calls (seconds)
IMAGE_MIN_INTERVAL = 4.0          # minimum gap between two image requests (seconds)
# If Gemini is completely unavailable, use a built-in story instead of failing.
# Set ALLOW_FALLBACK_STORY=0 to fail instead.
ALLOW_FALLBACK_STORY = os.environ.get("ALLOW_FALLBACK_STORY", "1").strip() != "0"
FALLBACK_VOICES = [VOICE, "en-US-EricNeural", "en-GB-RyanNeural"]

_last_call = {}


def throttle(name, min_interval):
    """Sleep so that two calls with the same name are at least min_interval apart."""
    wait = _last_call.get(name, 0.0) + min_interval - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    _last_call[name] = time.monotonic()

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
- Tone: human, warm, sincere, poetic. No clichأ©s, no preaching, no religion-specific content.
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
    raw = text[start : end + 1]
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        # tolerate trailing commas and raw control characters
        cleaned = re.sub(r",\s*([}\]])", r"\1", raw)
        return json.loads(cleaned, strict=False)


def _clip_words(text, limit):
    text = " ".join(str(text).split())
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0] or text[:limit]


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
            value = " ".join(str(scene.get(key, "")).split())
            if len(value) < 5:
                raise ValueError("Scene field missing: %s" % key)
            item[key] = value
        item["arabic_subtitle"] = _clip_words(item["arabic_subtitle"], 170)
        clean.append(item)
    title = str(data.get("title_ar", "")).strip() or "ظ‚طµط© ظ…ظ† ط§ظ„ظ‚ظ„ط¨"
    caption = str(data.get("caption_ar", "")).strip() or title
    return {"title_ar": title[:100], "caption_ar": caption, "scenes": clean}


def pick_theme():
    options = [t for t in THEMES if t != _last_theme["value"]] or THEMES
    theme = random.choice(options)
    _last_theme["value"] = theme
    return theme


# ----------------------------------------------------------------------------
# Built-in stories: used ONLY if Gemini is completely unavailable, so a run
# never ends without a video.
# ----------------------------------------------------------------------------
FALLBACK_STORIES = [
    {
        "title_ar": "ط¶ظˆط، طµط؛ظٹط± ظٹظƒظپظٹ",
        "caption_ar": "ظ„ظٹط³ ط¹ظ„ظٹظƒ ط£ظ† طھظƒظˆظ† ظ‚ظˆظٹط§ظ‹ ط·ظˆط§ظ„ ط§ظ„ظˆظ‚طھ.\nط£ط­ظٹط§ظ†ط§ظ‹ ظٹظƒظپظٹ ط£ظ† طھط³طھظ…ط± ط¨ظ‡ط¯ظˆط،طŒ ظˆط£ظ† طھطھط°ظƒط± ط£ظ† ط§ظ„ط؛ط¯ ظ‚ط¯ ظٹظƒظˆظ† ط£ظ„ط·ظپ.\nط´ط§ط±ظƒظ‡ط§ ظ…ط¹ ظ…ظ† ظٹط­طھط§ط¬ ط¶ظˆط،ط§ظ‹ ط§ظ„ظٹظˆظ… ًں¤چ\n#ظ‚طµط© #ط£ظ…ظ„ #ظ…ط´ط§ط¹ط± #طھط­ظپظٹط²",
        "scenes": [
            {
                "english_narration": "Some nights the world feels heavy, and the only light you have is the small one you carry inside.",
                "arabic_subtitle": "ظپظٹ ط¨ط¹ط¶ ط§ظ„ظ„ظٹط§ظ„ظٹ ظٹط«ظ‚ظ„ ط§ظ„ط¹ط§ظ„ظ… ط¹ظ„ظ‰ ظ‚ظ„ط¨ظƒطŒ ظˆظ„ط§ ظٹط¨ظ‚ظ‰ ظ„ظƒ ط³ظˆظ‰ ط¶ظˆط، طµط؛ظٹط± طھط­ظ…ظ„ظ‡ ط¨ط¯ط§ط®ظ„ظƒ.",
                "image_prompt": "a single candle burning on a wooden windowsill at night, rain streaking the dark glass, warm golden flame reflected in droplets, soft bokeh city lights far away, quiet lonely mood",
            },
            {
                "english_narration": "You keep going, not because it is easy, but because stopping was never something your heart knew how to do.",
                "arabic_subtitle": "طھط³طھظ…ط±طŒ ظ„ط§ ظ„ط£ظ† ط§ظ„ط·ط±ظٹظ‚ ط³ظ‡ظ„طŒ ط¨ظ„ ظ„ط£ظ† ظ‚ظ„ط¨ظƒ ظ„ظ… ظٹطھط¹ظ„ظ… ظٹظˆظ…ط§ظ‹ ظƒظٹظپ ظٹطھظˆظ‚ظپ.",
                "image_prompt": "a long empty country road in heavy mist at dawn, wet asphalt reflecting pale light, bare trees on both sides, a single streetlamp glowing softly in the distance",
            },
            {
                "english_narration": "Nobody sees the quiet battles, the tired smiles, or the words you swallow when the house finally falls asleep.",
                "arabic_subtitle": "ظ„ط§ ط£ط­ط¯ ظٹط±ظ‰ ظ…ط¹ط§ط±ظƒظƒ ط§ظ„طµط§ظ…طھط©طŒ ظˆظ„ط§ ط§ظ„ظƒظ„ظ…ط§طھ ط§ظ„طھظٹ طھط¨طھظ„ط¹ظ‡ط§ ط­ظٹظ† ظٹظ†ط§ظ… ط§ظ„ط¬ظ…ظٹط¹.",
                "image_prompt": "an empty wooden chair beside a dim lamp in a quiet room, steam rising from an untouched cup of tea, moonlight through a curtain, soft shadows, melancholic atmosphere",
            },
            {
                "english_narration": "But look closely. Every flame that survived the wind learned to burn steadier. You are learning too.",
                "arabic_subtitle": "ظ„ظƒظ† ط§ظ†ط¸ط± ط¬ظٹط¯ط§ظ‹: ظƒظ„ ط´ط¹ظ„ط© ظ†ط¬طھ ظ…ظ† ط§ظ„ط±ظٹط­ طھط¹ظ„ظ…طھ ط£ظ† طھط­طھط±ظ‚ ط¨ط«ط¨ط§طھ ط£ظƒط«ط±. ظˆط£ظ†طھ طھطھط¹ظ„ظ… ط£ظٹط¶ط§ظ‹.",
                "image_prompt": "a small candle flame glowing steadily inside a glass lantern on a rocky hillside, wind-blown grass around it, stormy clouds starting to part with a ray of light, cinematic",
            },
            {
                "english_narration": "Rest tonight. Tomorrow will be gentler. And if this touched you, share it with someone who needs a little light.",
                "arabic_subtitle": "ط§ط±طھط­ ط§ظ„ظ„ظٹظ„ط©طŒ ظپط؛ط¯ط§ظ‹ ط³ظٹظƒظˆظ† ط£ظ„ط·ظپ. ظˆط¥ظ† ظ„ظ…ط³ظƒ ظ‡ط°ط§طŒ ظپط£ط±ط³ظ„ظ‡ ظ„ظ…ظ† ظٹط­طھط§ط¬ ط¶ظˆط،ط§ظ‹ طµط؛ظٹط±ط§ظ‹.",
                "image_prompt": "sunrise breaking over a calm misty valley, golden light touching a quiet lake, a single lantern resting on a stone ledge in the foreground, soft pastel sky, peaceful hopeful mood",
            },
        ],
    },
    {
        "title_ar": "ط§ظ„ط´ط¬ط±ط© ط§ظ„طھظٹ ط§ظ†طھط¸ط±طھ",
        "caption_ar": "ظƒظ„ ط´ظٹط، ط¬ظ…ظٹظ„ ظٹظ†ظ…ظˆ ط¨ط¨ط·ط،طŒ ط­طھظ‰ ظ„ظˆ ظ„ظ… ظٹط±ظ‡ ط£ط­ط¯.\nظƒظ† ظ„ط·ظٹظپط§ظ‹ ظ…ط¹ ظ†ظپط³ظƒطŒ ظپط£ظ†طھ ظپظٹ ط·ط±ظٹظ‚ظƒ.\nط´ط§ط±ظƒظ‡ط§ ظ…ط¹ ظ…ظ† ظ…ط§ ط²ط§ظ„ ظٹظ†ظ…ظˆ ًںŒ±\n#طµط¨ط± #ط£ظ…ظ„ #ظ‚طµط© #طھط­ظپظٹط²",
        "scenes": [
            {
                "english_narration": "A seed does not argue with the soil. It simply waits in the dark, trusting that light exists above.",
                "arabic_subtitle": "ط§ظ„ط¨ط°ط±ط© ظ„ط§ طھط¬ط§ط¯ظ„ ط§ظ„طھط±ط§ط¨طŒ ط¨ظ„ طھظ†طھط¸ط± ظپظٹ ط§ظ„ط¹طھظ…ط© ظˆط§ط«ظ‚ط© ط¨ط£ظ† ط§ظ„ظ†ظˆط± ظ…ظˆط¬ظˆط¯ ظپظٹ ط§ظ„ط£ط¹ظ„ظ‰.",
                "image_prompt": "a tiny green seedling pushing through dark moist soil, macro photograph, a single droplet of dew, first soft sunbeam entering from the top, shallow depth of field, hopeful quiet mood",
            },
            {
                "english_narration": "Seasons passed. Storms bent it, winters stripped it, and still it kept reaching, quietly, a little each day.",
                "arabic_subtitle": "ظ…ط±طھ ط§ظ„ظپطµظˆظ„طŒ ظˆط§ظ„ط¹ظˆط§طµظپ ط«ظ†طھظ‡ط§طŒ ظˆط§ظ„ط´طھط§ط، ط¬ط±ظ‘ط¯ظ‡ط§طŒ ظˆظ…ط¹ ط°ظ„ظƒ ظˆط§طµظ„طھ ط§ظ„ط§ظ…طھط¯ط§ط¯ ظ‚ظ„ظٹظ„ط§ظ‹ ظƒظ„ ظٹظˆظ….",
                "image_prompt": "a young sapling bending in strong wind on an open hillside, grey storm clouds, rain-soaked leaves, dramatic light breaking through the clouds, wide cinematic landscape",
            },
            {
                "english_narration": "Nobody clapped for the roots growing deeper underground. Yet that was where all its strength was being born.",
                "arabic_subtitle": "ظ„ظ… ظٹطµظپظ‘ظ‚ ط£ط­ط¯ ظ„ظ„ط¬ط°ظˆط± ظˆظ‡ظٹ طھظ†ظ…ظˆ ط¹ظ…ظٹظ‚ط§ظ‹ طھط­طھ ط§ظ„ط£ط±ط¶طŒ ظ„ظƒظ† ظ‡ظ†ط§ظƒ ظˆظڈظ„ط¯طھ ظƒظ„ ظ‚ظˆطھظ‡ط§.",
                "image_prompt": "cross-section view of tree roots spreading deep through earth, glowing faintly with warm golden light, dark rich soil texture, cinematic macro, mystical quiet atmosphere",
            },
            {
                "english_narration": "One morning, it stood tall, wide and calm, offering shade to the very winds that once tried to break it.",
                "arabic_subtitle": "ظˆظپظٹ طµط¨ط§ط­ظچ ظ…ط§طŒ ظˆظ‚ظپطھ ط´ط§ظ…ط®ط© ظ‡ط§ط¯ط¦ط©طŒ طھظ…ظ†ط­ ط¸ظ„ظ‡ط§ ظ„ظ„ط±ظٹط§ط­ ط°ط§طھظ‡ط§ ط§ظ„طھظٹ ط­ط§ظˆظ„طھ ظƒط³ط±ظ‡ط§.",
                "image_prompt": "a majestic lone oak tree on a green hill at golden hour, wide spreading branches, warm sunlight filtering through leaves, long soft shadow on the grass, rolling hills behind",
            },
            {
                "english_narration": "Be patient with yourself. You are growing, even when no one can see it. Share this with someone who is still growing.",
                "arabic_subtitle": "ظƒظ† طµط¨ظˆط±ط§ظ‹ ظ…ط¹ ظ†ظپط³ظƒطŒ ظپط£ظ†طھ طھظ†ظ…ظˆ ط­طھظ‰ ظ„ظˆ ظ„ظ… ظٹط±ظژ ط£ط­ط¯ ط°ظ„ظƒ. ط´ط§ط±ظƒظ‡ط§ ظ…ط¹ ظ…ظ† ظ…ط§ ط²ط§ظ„ ظٹظ†ظ…ظˆ.",
                "image_prompt": "a lone tree standing against a soft pink and golden sunrise sky, mist over a quiet meadow, dew on tall grass in the foreground, peaceful hopeful atmosphere, wide vertical composition",
            },
        ],
    },
    {
        "title_ar": "ظ‚ط¨ظ„ ط£ظ† ظٹظپظˆطھ ط§ظ„ط£ظˆط§ظ†",
        "caption_ar": "ط§ظ„ط£ظٹط§ظ… ط§ظ„طµط؛ظٹط±ط© ط§ظ„طھظٹ ظ†ط¤ط¬ظ„ظ‡ط§ ظ‡ظٹ ط£ط؛ظ„ظ‰ ظ…ط§ ظ†ظ…ظ„ظƒ.\nط§طھطµظ„ ط¨ظ…ظ† طھط­ط¨ ط§ظ„ظٹظˆظ…طŒ ظ„ط§ ط؛ط¯ط§ظ‹.\nط´ط§ط±ظƒظ‡ط§ ظ…ط¹ ظ…ظ† ظ„ط§ طھط±ظٹط¯ ط£ظ† طھظپظ‚ط¯ظ‡ ًں¤چ\n#ظˆظ‚طھ #ط­ط¨ #ظ‚طµط© #ظ…ط´ط§ط¹ط±",
        "scenes": [
            {
                "english_narration": "The old clock on the wall never hurried. It only reminded us, gently, that every moment is borrowed.",
                "arabic_subtitle": "ط§ظ„ط³ط§ط¹ط© ط§ظ„ظ‚ط¯ظٹظ…ط© ط¹ظ„ظ‰ ط§ظ„ط¬ط¯ط§ط± ظ„ظ… طھط³طھط¹ط¬ظ„ ظٹظˆظ…ط§ظ‹طŒ ظƒط§ظ†طھ ظپظ‚ط· طھط°ظƒظ‘ط±ظ†ط§ ط¨ظ„ط·ظپ ط£ظ† ظƒظ„ ظ„ط­ط¸ط© ظ…ط¹ط§ط±ط©.",
                "image_prompt": "an antique wall clock with a worn brass face in a dim wooden room, dust particles floating in a shaft of warm window light, vintage atmosphere, shallow depth of field",
            },
            {
                "english_narration": "We kept postponing the call, the visit, the simple dinner, believing tomorrow would always wait for us.",
                "arabic_subtitle": "ظƒظ†ط§ ظ†ط¤ط¬ظ„ ط§ظ„ظ…ظƒط§ظ„ظ…ط© ظˆط§ظ„ط²ظٹط§ط±ط© ظˆط§ظ„ط¹ط´ط§ط، ط§ظ„ط¨ط³ظٹط·طŒ ط¸ط§ظ†ظٹظ† ط£ظ† ط§ظ„ط؛ط¯ ط³ظٹظ†طھط¸ط±ظ†ط§ ط¯ط§ط¦ظ…ط§ظ‹.",
                "image_prompt": "a dining table set for dinner with warm lamp light, steaming dishes and two empty chairs, soft evening glow through a window, cozy but quiet atmosphere, cinematic still life",
            },
            {
                "english_narration": "Then one day the chairs stayed empty, and the silence in the house became the loudest sound we ever heard.",
                "arabic_subtitle": "ط«ظ… ط¬ط§ط، ظٹظˆظ… ط¨ظ‚ظٹطھ ظپظٹظ‡ ط§ظ„ظƒط±ط§ط³ظٹ ظپط§ط±ط؛ط©طŒ ظˆطµط§ط± طµظ…طھ ط§ظ„ط¨ظٹطھ ط£ط¹ظ„ظ‰ طµظˆطھ ط³ظ…ط¹ظ†ط§ظ‡.",
                "image_prompt": "an empty park bench under a bare tree in autumn, fallen golden leaves scattered, soft fog, low sunlight, melancholic and nostalgic atmosphere, wide vertical composition",
            },
            {
                "english_narration": "Love is not found in grand gestures. It lives in the small hours we give without counting.",
                "arabic_subtitle": "ط§ظ„ط­ط¨ ظ„ط§ ظٹط³ظƒظ† ظپظٹ ط§ظ„ظ…ظˆط§ظ‚ظپ ط§ظ„ظƒط¨ظٹط±ط©طŒ ط¨ظ„ ظپظٹ ط§ظ„ط³ط§ط¹ط§طھ ط§ظ„طµط؛ظٹط±ط© ط§ظ„طھظٹ ظ†ظ…ظ†ط­ظ‡ط§ ط¯ظˆظ† ط­ط³ط§ط¨.",
                "image_prompt": "a knitted blanket and an open book on a warm armchair beside a fireplace, glowing embers, soft golden light, cozy intimate atmosphere, empty room",
            },
            {
                "english_narration": "So call them tonight. Sit a little longer. And share this with someone you never want to lose.",
                "arabic_subtitle": "ظپط§طھطµظ„ ط¨ظ‡ظ… ط§ظ„ظ„ظٹظ„ط©طŒ ظˆط§ط¬ظ„ط³ ظ…ط¹ظ‡ظ… ظ‚ظ„ظٹظ„ط§ظ‹ ط£ط·ظˆظ„طŒ ظˆط´ط§ط±ظƒ ظ‡ط°ط§ ظ…ط¹ ظ…ظ† ظ„ط§ طھط±ظٹط¯ ط£ظ† طھظپظ‚ط¯ظ‡.",
                "image_prompt": "a cozy house with warm glowing windows at blue-hour dusk, soft light spilling over a garden path, deep blue sky with first stars, welcoming peaceful atmosphere",
            },
        ],
    },
]


def fallback_story():
    story = _validate_story(random.choice(FALLBACK_STORIES))
    story["_fallback"] = True
    return story


# ----------------------------------------------------------------------------
# Gemini client: rate-limit aware, model fallback, parameter degradation
# ----------------------------------------------------------------------------
class GeminiError(Exception):
    """kind: retry (same model, wait) | next_model | degrade (simplify request) | fatal"""

    def __init__(self, message, kind="retry", wait=None):
        super().__init__(message)
        self.kind = kind
        self.wait = wait


def _retry_delay(resp):
    """Seconds the server asks us to wait (Retry-After header or Gemini error details)."""
    header = resp.headers.get("Retry-After")
    if header:
        try:
            return float(header)
        except ValueError:
            pass
    try:
        err = resp.json().get("error") or {}
    except Exception:  # noqa: BLE001
        return None
    for detail in err.get("details") or []:
        delay = detail.get("retryDelay") if isinstance(detail, dict) else None
        match = re.match(r"([\d.]+)s", str(delay or ""))
        if match:
            return float(match.group(1))
    match = re.search(r"retry in ([\d.]+)\s*s", str(err.get("message", "")), re.I)
    return float(match.group(1)) if match else None


def _is_legacy_model(model):
    name = model.lower()
    return "2.5" in name or "2.0" in name


def _build_body(model, prompt, opts):
    gen = {"maxOutputTokens": 8192}
    if opts["mime"]:
        gen["responseMimeType"] = "application/json"
    if _is_legacy_model(model):
        if opts["temp"]:
            gen["temperature"] = 1.0
        if opts["think"]:
            gen["thinkingConfig"] = {"thinkingBudget": 0}
    elif opts["think"]:
        # Gemini 3.x: sampling params are deprecated; keep reasoning short.
        gen["thinkingConfig"] = {"thinkingLevel": "low"}
    return {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": gen,
    }


def _degrade(opts):
    """Drop one optional request field after an HTTP 400. Returns False if nothing is left."""
    for key in ("think", "temp", "mime"):
        if opts[key]:
            opts[key] = False
            return True
    return False


def _call_gemini(model, body):
    """One HTTP call. Returns the response text or raises GeminiError."""
    throttle("gemini", GEMINI_MIN_INTERVAL)
    url = "%s/models/%s:generateContent" % (GEMINI_BASE, model)
    headers = {"Content-Type": "application/json", "x-goog-api-key": GEMINI_API_KEY}
    try:
        resp = requests.post(url, headers=headers, json=body, timeout=(15, 120))
    except requests.RequestException as exc:
        raise GeminiError("network error: %s" % exc, "retry")

    code = resp.status_code
    if code != 200:
        low = resp.text.lower()
        short = resp.text[:200].replace("\n", " ")
        if code == 429:
            delay = _retry_delay(resp)
            if "perday" in low or "per day" in low or "limit: 0" in low:
                raise GeminiError("daily quota exhausted for this model", "next_model")
            if delay is not None and delay > GEMINI_MAX_WAIT:
                raise GeminiError("rate limited, server asks %.0fs" % delay, "next_model")
            raise GeminiError("rate limited (429)", "retry", delay)
        if code in (408, 499, 500, 502, 503, 504):
            raise GeminiError("server busy (HTTP %s)" % code, "retry", _retry_delay(resp))
        if code == 401 or "api key not valid" in low or "api_key_invalid" in low:
            raise GeminiError("API key rejected (HTTP %s)" % code, "fatal")
        if code == 404:
            raise GeminiError("model not found / retired", "next_model")
        if code == 403:
            raise GeminiError("access denied: %s" % short, "next_model")
        if code == 400:
            raise GeminiError("bad request: %s" % short, "degrade")
        raise GeminiError("HTTP %s: %s" % (code, short), "retry")

    try:
        data = resp.json()
    except ValueError:
        raise GeminiError("response is not valid JSON", "retry")
    block = (data.get("promptFeedback") or {}).get("blockReason")
    if block:
        raise GeminiError("prompt blocked (%s)" % block, "retry")
    candidates = data.get("candidates") or []
    if not candidates:
        raise GeminiError("no candidates returned", "retry")
    cand = candidates[0]
    parts = (cand.get("content") or {}).get("parts") or []
    text = "".join(
        p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought")
    )
    if not text.strip():
        raise GeminiError("empty response (finishReason=%s)" % cand.get("finishReason"), "retry")
    return text


def _sleep_backoff(attempt, server_wait, deadline):
    """Exponential backoff with jitter; honours the server's retry hint."""
    if server_wait is not None:
        wait = server_wait + 1.0
    else:
        wait = min(2 ** attempt * 2, GEMINI_MAX_WAIT)  # 4s, 8s, 16s ...
    wait = min(max(wait, 2.0), GEMINI_MAX_WAIT) + random.uniform(0, 2)
    wait = min(wait, max(deadline - time.monotonic(), 0))
    if wait > 0:
        LOG.info("Waiting %.1fs before retrying Gemini", wait)
        time.sleep(wait)


def _try_models(models, prompt, deadline, errors):
    """Try each model in order. Returns a validated story or None."""
    for model in models:
        opts = {"think": True, "temp": True, "mime": True}
        attempt = 0
        while attempt < GEMINI_ATTEMPTS_PER_MODEL:
            if time.monotonic() >= deadline:
                errors.append("time budget exhausted")
                return None
            attempt += 1
            try:
                text = _call_gemini(model, _build_body(model, prompt, opts))
                story = _validate_story(_extract_json(text))
                LOG.info("Story generated with %s (attempt %d)", model, attempt)
                return story
            except GeminiError as exc:
                LOG.warning(
                    "Gemini %s attempt %d/%d: %s [%s]",
                    model, attempt, GEMINI_ATTEMPTS_PER_MODEL, mask(exc), exc.kind,
                )
                errors.append("%s: %s" % (model, mask(exc)))
                if exc.kind == "fatal":
                    return None
                if exc.kind == "next_model":
                    break
                if exc.kind == "degrade":
                    if _degrade(opts):
                        attempt -= 1  # free retry with a simpler request
                        continue
                    break
                if attempt < GEMINI_ATTEMPTS_PER_MODEL:
                    _sleep_backoff(attempt, exc.wait, deadline)
            except (ValueError, KeyError, TypeError) as exc:
                LOG.warning("Gemini %s attempt %d: unusable story (%s)", model, attempt, mask(exc))
                errors.append("%s: bad story (%s)" % (model, mask(exc)))
                time.sleep(2 + random.random())
    return None


def _discover_models(exclude):
    """Ask the API which Flash models exist right now (used if every known name failed)."""
    try:
        resp = requests.get(
            GEMINI_BASE + "/models",
            headers={"x-goog-api-key": GEMINI_API_KEY},
            params={"pageSize": 200},
            timeout=30,
        )
        if resp.status_code != 200:
            return []
        skip = ("image", "tts", "live", "audio", "embedding", "robotics", "exp", "thinking", "omni", "gemma")
        found = []
        for item in resp.json().get("models", []):
            name = str(item.get("name", "")).split("/")[-1]
            low = name.lower()
            if "generateContent" not in (item.get("supportedGenerationMethods") or []):
                continue
            if "flash" not in low or any(bad in low for bad in skip) or name in exclude:
                continue
            found.append(name)
        found.sort(reverse=True)  # newest version string first
        return found[:4]
    except Exception as exc:  # noqa: BLE001
        LOG.warning("Model discovery failed: %s", mask(exc))
        return []


def generate_story():
    theme = pick_theme()
    LOG.info("Theme: %s", theme)
    prompt = build_story_prompt(theme)
    deadline = time.monotonic() + GEMINI_TOTAL_BUDGET
    errors = []

    LOG.info("Gemini model chain: %s", ", ".join(GEMINI_MODELS))
    story = _try_models(GEMINI_MODELS, prompt, deadline, errors)

    if story is None and time.monotonic() < deadline and not any("API key" in e for e in errors):
        extra = _discover_models(set(GEMINI_MODELS))
        if extra:
            LOG.info("Trying models discovered from the API: %s", ", ".join(extra))
            story = _try_models(extra, prompt, deadline, errors)

    if story is not None:
        return story

    summary = " | ".join(errors[-4:]) or "unknown error"
    if not ALLOW_FALLBACK_STORY:
        raise RuntimeError("Story generation failed: %s" % summary)
    LOG.error("Gemini unavailable (%s). Using a built-in story so the run still succeeds.", summary)
    print("::warning::Gemini unavailable - used built-in story. Check GEMINI_API_KEY / quota / model names.")
    return fallback_story()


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
    models = ["flux", "flux", "turbo", "flux", "turbo"]  # switch engine if flux is overloaded
    for attempt in range(1, IMAGE_RETRIES + 1):
        throttle("image", IMAGE_MIN_INTERVAL)
        retry_after = None
        try:
            params = {
                "width": VIDEO_W,
                "height": VIDEO_H,
                "model": models[(attempt - 1) % len(models)],
                "nologo": "true",
                "enhance": "false",
                "seed": random.randint(1, 99999999),
            }
            resp = requests.get(url, params=params, headers=headers, timeout=(15, 180))
            if resp.status_code != 200:
                try:
                    retry_after = float(resp.headers.get("Retry-After", ""))
                except ValueError:
                    retry_after = None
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
            if attempt < IMAGE_RETRIES:
                delay = min(max(retry_after or 0, 4 * attempt), 40) + random.uniform(0, 2)
                time.sleep(delay)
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
# 4) Narration (edge-tts - Mr. Shelby style)
# ----------------------------------------------------------------------------
async def _tts(text, path, voice, rate, pitch):
    communicate = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch)
    await asyncio.wait_for(communicate.save(path), timeout=90)


def _silent_audio(path, seconds):
    """Last resort so the video is still produced (subtitles remain on screen)."""
    run_ffmpeg(
        [
            "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
            "-t", "%.2f" % seconds, "-c:a", "pcm_s16le", "-f", "wav", path,
        ],
        timeout=120,
    )


def synthesize(text, path):
    last_error = None
    for attempt in range(1, 7):
        # attempts 1-2: configured voice, 3-4: second voice, 5-6: third voice
        voice = FALLBACK_VOICES[min((attempt - 1) // 2, len(FALLBACK_VOICES) - 1)]
        rate, pitch = VOICE_RATE, VOICE_PITCH
        try:
            if os.path.exists(path):
                os.remove(path)
            asyncio.run(_tts(text, path, voice, rate, pitch))
            if os.path.exists(path) and os.path.getsize(path) > 2000 and media_duration(path) > 0.5:
                return
            raise RuntimeError("TTS produced an empty file")
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            LOG.warning("TTS attempt %s (%s) failed: %s", attempt, voice, mask(exc))
            time.sleep(min(3 * attempt, 15))
    LOG.error("TTS failed (%s); using silent narration for this scene", mask(last_error))
    _silent_audio(path, max(len(text.split()) / 2.3, 4.0))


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


class UploadError(RuntimeError):
    """Telegram refused the upload for a reason retrying will not fix."""


def _compress_for_telegram(path):
    small = path + ".small.mp4"
    run_ffmpeg(
        [
            "-i", path,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "31",
            "-maxrate", "2M", "-bufsize", "4M", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart",
            small,
        ]
    )
    return small


def tg_send_video(path, caption, duration):
    size_mb = os.path.getsize(path) / (1024 * 1024)
    if size_mb > 49:
        LOG.warning("Video is %.1f MB; compressing for Telegram's 50 MB limit", size_mb)
        path = _compress_for_telegram(path)
        size_mb = os.path.getsize(path) / (1024 * 1024)
        if size_mb > 49:
            raise UploadError("Video is still larger than Telegram's 50 MB bot limit")
    LOG.info("Uploading video to Telegram (%.1f MB)", size_mb)
    base = "https://api.telegram.org/bot%s/" % TELEGRAM_BOT_TOKEN
    last_error = None
    for attempt in range(1, 6):
        delay = 5 * attempt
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
                    timeout=(30, 600),
                )
            try:
                payload = resp.json()
            except ValueError:
                payload = {}
            if resp.status_code == 200 and payload.get("ok"):
                return
            if resp.status_code in (401, 403, 404):
                raise UploadError(
                    "Telegram rejected the request (%s): %s"
                    % (resp.status_code, str(payload.get("description", ""))[:200])
                )
            if resp.status_code == 429:
                delay = float((payload.get("parameters") or {}).get("retry_after", delay)) + 1
            raise RuntimeError("Telegram error %s: %s" % (resp.status_code, str(payload)[:300]))
        except UploadError:
            raise
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            LOG.warning("Telegram upload attempt %s failed: %s", attempt, mask(exc))
            if attempt < 5:
                time.sleep(min(delay, 60))
    raise UploadError("Telegram upload failed: %s" % mask(last_error))


# ----------------------------------------------------------------------------
# Run (single cycle)
# ----------------------------------------------------------------------------
def run_job():
    story = generate_story()
    # If building the video fails with this story, retry once with a built-in story.
    candidates = [story]
    if ALLOW_FALLBACK_STORY and not story.get("_fallback"):
        candidates.append(fallback_story())
    last_error = None
    for number, current in enumerate(candidates, start=1):
        workdir = tempfile.mkdtemp(prefix="story_")
        try:
            video_path, duration = make_video(current, workdir)
            caption = "%s\n\n%s" % (current["title_ar"], current["caption_ar"])
            tg_send_video(video_path, caption, duration)
            return
        except UploadError:
            raise  # building again would not help
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            LOG.error("Video build attempt %d/%d failed: %s", number, len(candidates), mask(exc))
            LOG.error(mask(traceback.format_exc()))
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
    raise RuntimeError("Video build failed: %s" % mask(last_error))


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
        LOG.error("Missing environment variables (GitHub Secrets): %s", ", ".join(missing))
        return 1
    try:
        FFMPEG = find_ffmpeg()
        LOG.info("FFmpeg: %s", FFMPEG)
        run_job()
        LOG.info("Done: video sent to Telegram.")
        return 0
    except Exception as exc:  # noqa: BLE001
        LOG.error("Run failed: %s", mask(exc))
        LOG.error(mask(traceback.format_exc()))
        tg_send_text("âڑ ï¸ڈ طھط¹ط°ظ‘ط± ط¥ظ†ط´ط§ط، ط§ظ„ظپظٹط¯ظٹظˆ:\n%s" % mask(exc)[:500])
        return 1


if __name__ == "__main__":
    sys.exit(main())
