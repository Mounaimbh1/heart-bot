#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Saudi Funny Dubbing Bot — 100% free on GitHub Actions.

- Removes original audio completely (no overlap/noise).
- NO on-screen text/subtitles/names.
- Saudi human-like voices (ar-SA-HamedNeural / ar-SA-ZariyahNeural).
- Distinguishes speech vs laughter:
    * Transcribes original speech (faster-whisper) -> translates/adapts to Saudi.
    * Laughter markers become real human-like Saudi laugh clips.
    * Non-speech clips get a Saudi comedic script with separate laugh segments.
- Real timing sync: fits each line to its original/scene window naturally.
- Supports YT_COOKIE/YT_COOKIES for TikTok/YouTube links.
"""

from __future__ import annotations

import asyncio
import base64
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
import wave
from array import array
from pathlib import Path

import requests

# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(message)s",
    stream=sys.stdout,
)
log = logging.getLogger("saudi_dub")

BOT_TOKEN = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
CHAT_ID = (os.environ.get("TELEGRAM_CHAT_ID") or "").strip()

if not BOT_TOKEN or not CHAT_ID:
    log.error("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are required.")
    sys.exit(1)

API = f"https://api.telegram.org/bot{BOT_TOKEN}"

YT_COOKIE_RAW = (
    os.environ.get("YT_COOKIE")
    or os.environ.get("YT_COOKIES")
    or os.environ.get("YOUTUBE_COOKIES")
    or ""
).strip()

STATE_PATH = Path(os.environ.get("STATE_FILE", "bot_state.json"))
CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "dubbot"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
LAUGH_DIR = CACHE_DIR / "sa_laughs"
LAUGH_DIR.mkdir(parents=True, exist_ok=True)

AUTO_GENERATE = os.environ.get("AUTO_GENERATE", "1") == "1"
AUTO_INTERVAL_HOURS = float(os.environ.get("AUTO_INTERVAL_HOURS", "6"))
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "small")

TG_MAX_UPLOAD = 50 * 1024 * 1024

BROWSER_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# --------------------------------------------------------------------------- #
# Saudi voices
# --------------------------------------------------------------------------- #

SA_MALE = "ar-SA-HamedNeural"
SA_FEMALE = "ar-SA-ZariyahNeural"
SA_FALLBACKS = [
    "ar-AE-HamdanNeural",
    "ar-KW-FahedNeural",
    "ar-EG-ShakirNeural",
    "ar-EG-SalmaNeural",
]

# Emotion deltas: natural, not robotic
EMO = {
    "neutral":   {"rate": 0.0, "pitch": 0.0, "vol": 0.0},
    "excited":   {"rate": 5.0, "pitch": 2.0, "vol": 6.0},
    "punchline": {"rate": 7.0, "pitch": 3.0, "vol": 8.0},
    "suspense":  {"rate": -3.0, "pitch": -1.0, "vol": 2.0},
    "sarcastic": {"rate": 0.0, "pitch": -1.0, "vol": 3.0},
}

# --------------------------------------------------------------------------- #
# Saudi colloquial adaptation
# --------------------------------------------------------------------------- #

SAUDI_RULES = [
    (r"\bما هذا\b", "وش هذا"), (r"\bما هذه\b", "وش هذي"),
    (r"\bماذا يفعل\b", "وش يسوي"), (r"\bماذا\b", "وش"),
    (r"\bلماذا\b", "ليش"), (r"\bكيف\b", "كيف"),
    (r"\bأين\b", "وين"), (r"\bمتى\b", "متى"),
    (r"\bهذا\b", "هذا"), (r"\bهذه\b", "هذي"),
    (r"\bهؤلاء\b", "هذولا"), (r"\bذلك\b", "ذاك"),
    (r"\bالذي\b", "اللي"), (r"\bالتي\b", "اللي"),
    (r"\bالذين\b", "اللي"), (r"\bالآن\b", "الحين"),
    (r"\bجدا\b", "مرة"), (r"\bكثيرا\b", "مرة"),
    (r"\bكثير\b", "وايد"), (r"\bقليل\b", "شوي"),
    (r"\bسوف\b", "رح"), (r"\bليس\b", "مو"),
    (r"\bيوجد\b", "فيه"), (r"\bحقا\b", "صدق"),
    (r"\bحسنا\b", "طيب"), (r"\bطيب\b", "طيب"),
    (r"\bربما\b", "يمكن"), (r"\bدائما\b", "دايم"),
    (r"\bفقط\b", "بس"), (r"\bأيضا\b", "بعد"),
    (r"\bلكن\b", "بس"), (r"\bعندما\b", "لما"),
    (r"\bثم\b", "بعدين"), (r"\bهناك\b", "هناك"),
    (r"\bهنا\b", "هنا"), (r"\bسيارة\b", "سيارة"),
    (r"\bنقود\b", "فلوس"), (r"\bأموال\b", "فلوس"),
    (r"\bطعام\b", "أكل"), (r"\bعمل\b", "شغل"),
    (r"\bصديق\b", "يا صاحبي"), (r"\bأصدقاء\b", "الأصحاب"),
    (r"\bرجل\b", "رجل"), (r"\bامرأة\b", "حرمة"),
    (r"\bممتاز\b", "رهيب"), (r"\bرائع\b", "رهيب"),
    (r"\bجميل\b", "حلو"), (r"\bجيد\b", "زين"),
    (r"\bسيء\b", "شين"), (r"\bلا أصدق\b", "ما أصدق"),
    (r"\bيا إلهي\b", "يا ساتر"), (r"\bيا ربي\b", "يا ساتر"),
    (r"\bشكرا\b", "يعطيك العافية"), (r"\bمرحبا\b", "هلا"),
    (r"\bأهلا\b", "هلا"), (r"\bوداعا\b", "مع السلامة"),
    (r"\bيفعل\b", "يسوي"), (r"\bيعمل\b", "يشتغل"),
    (r"\bيذهب\b", "يروح"), (r"\bيجيء\b", "يجي"),
    (r"\bيرى\b", "يشوف"), (r"\bيقول\b", "يقول"),
    (r"\bيأكل\b", "ياكل"), (r"\bيشرب\b", "يشرب"),
    (r"\bينام\b", "ينام"), (r"\bيضحك\b", "يضحك"),
    (r"\bكثير من\b", "وايد من"), (r"\bهل\b", "وش"),
    (r"\bأريد\b", "أبغى"), (r"\bيجب\b", "لازم"),
    (r"\bمضحك\b", "مضحك"), (r"\bغريب\b", "غريب"),
]

SAUDI_MARKERS = (
    "وش", "ليش", "الحين", "مرة", "والله", "يا جماعة", "شوف",
    "أقول", "تراه", "يبغى", "يسوي", "فلة", "رهيب", "يا ساتر",
    "ما شاء", "طيب", "بس", "مو", "فيه", "وايد", "أبغى",
)

# --------------------------------------------------------------------------- #
# Saudi funny script bank
# --------------------------------------------------------------------------- #

HOOK_LINES = [
    "يا جماعة الخير شوفوا هذا الكلب!",
    "وش هذا يا جماعة الخير!",
    "يا ساتر وش ذا المنظر!",
    "شوفوا هالكلب وش يسوي الحين!",
    "أقول وش ذا الكلام يا جماعة!",
    "والله إنه فلة من جد!",
    "يا زين هالكلب ما شاء الله!",
    "استعدوا يا جماعة وشوفوا!",
]

CTA_LINES = [
    "تابعنا يا جماعة عشان يجيك كل جديد!",
    "شارك الفيديو يا جماعة وضحك أصحابك!",
    "لا تنسى اللايك والمتابعة يا جماعة!",
    "تابعنا واكتب رأيك في التعليقات!",
    "شارك الفيديو وخل أصحابك يضحكون!",
    "دير لايك وتابعنا يا جماعة الخير!",
]

GENERAL_LINES = [
    # ultra short
    "يا ساتر!", "شوفوا!", "رهيب!", "فلة!", "يا زين!",
    "ما شاء الله!", "والله فلة!", "وش ذا؟!", "أقول وش!",
    "يا جماعة!", "الله يسعدك!", "منسدح من الضحك!",
    # short
    "وش هذا يا جماعة!", "شوفوا هالمزيون!", "والله إنه فلة!",
    "يا زين هالكلب!", "ما شاء الله عليه!", "وش هالحركات!",
    "شوفوا النظرة!", "أقول تراه فاهم!", "شكله يبغى يسوي مشكلة!",
    "هذا فلة مو طبيعي!", "رهيب والله!", "يا جماعة الخير!",
    # medium
    "يا جماعة شوفوا هذا الكلب وش يسوي!",
    "والله إنه يضحك من قلبي!",
    "شوفوا العضلات والثقة هذي!",
    "هذا الكلب مدرسة في الكوميديا!",
    "أقول وش ذا الكلام يا جماعة!",
    "والله إنه يبغى يتفلسف علينا!",
    "شوفوا حركاته كأنه مدير شركة!",
    "أنا منسدح من الضحك عليه!",
    "تراه يفهم ويضحك علينا!",
    "يا الله من جد وش هذا!",
    "شوفوا هالكلب كأنه بطل عالمي!",
    "والله إنه فلة ويبغى يتفلسف!",
    "يا جماعة تراه يضحك علينا!",
    "هذا الكلب ما شاء الله عليه!",
    "شوفوا الثقة في النفس هذي!",
    # longer
    "يا جماعة الخير شوفوا هذا الكلب وش يسوي الحين!",
    "والله إنه مضحك ويبغى يسوي مشكلة قدامنا!",
    "شوفوا هالحركات كأنه داخل بطولة عالمية!",
    "أقول تراه فاهم ويضحك علينا من قلب!",
    "هذا الكلب فلة مو طبيعي ويبغى يتفلسف!",
    "يا ساتر وش هالزين شوفوا العضلات والثقة!",
]

HELP_TEXT = (
    "🤖 بوت الدبلجة السعودية الكوميدية\n\n"
    "أرسل /new لتوليد فيديو مدبلج بالصوت السعودي فورًا.\n"
    "أو أرسل رابط فيديو (TikTok/YouTube/Reels) وسأدبلجه بالصوت السعودي.\n"
    "أرسل /ping للتأكد من أن البوت يعمل."
)

# --------------------------------------------------------------------------- #
# Utilities
# --------------------------------------------------------------------------- #

def run(cmd, timeout: int = 1200, check: bool = True, cwd: Path | None = None) -> str:
    log.info("$ %s", " ".join(map(str, cmd))[:500])
    proc = subprocess.run(
        [str(c) for c in cmd],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=timeout,
        cwd=str(cwd) if cwd else None,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(f"command failed ({proc.returncode}): {(proc.stdout or '')[-1800:]}")
    return proc.stdout or ""


def tg(method: str, http_timeout: int = 60, **params):
    resp = requests.post(f"{API}/{method}", json=params, timeout=http_timeout)
    data = resp.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram {method} failed: {data.get('description')}")
    return data["result"]


def send_message(chat_id: str, text: str):
    try:
        return tg("sendMessage", chat_id=chat_id, text=text[:4000], disable_web_page_preview=True)
    except Exception as exc:
        log.warning("sendMessage failed: %s", exc)
        return None


def load_state() -> dict:
    if STATE_PATH.exists():
        try:
            data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("offset", 0)
                data.setdefault("processed", [])
                data.setdefault("seen_clips", [])
                data.setdefault("last_auto_gen", 0)
                return data
        except Exception as exc:
            log.warning("bad state file: %s", exc)
    return {"offset": 0, "processed": [], "seen_clips": [], "last_auto_gen": 0}


def save_state(state: dict):
    try:
        tmp = STATE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(STATE_PATH)
    except Exception as exc:
        log.warning("cannot save state: %s", exc)


def probe_duration(path: Path, cwd: Path | None = None) -> float:
    out = run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(path)],
        timeout=60,
        check=False,
        cwd=cwd,
    )
    for line in reversed(out.strip().splitlines()):
        try:
            return float(line.strip())
        except Exception:
            continue
    return 0.0


def prepare_yt_cookies(workdir: Path) -> Path | None:
    raw = YT_COOKIE_RAW
    if not raw:
        return None
    cookie_file = workdir / "cookies.txt"
    try:
        text = raw
        # Try base64 decode if needed
        if "# Netscape" not in text and "\t" not in text and " " not in text and len(text) > 80:
            try:
                decoded = base64.b64decode(text).decode("utf-8", errors="ignore")
                if "# Netscape" in decoded or "\t" in decoded:
                    text = decoded
            except Exception:
                pass

        if "# Netscape" in text or "\t" in text:
            cookie_file.write_text(text, encoding="utf-8")
        else:
            lines = ["# Netscape HTTP Cookie File"]
            expiry = str(int(time.time()) + 86400 * 30)
            pairs = []
            for chunk in re.split(r"[;\n]+", text):
                chunk = chunk.strip()
                if "=" in chunk:
                    k, v = chunk.split("=", 1)
                    pairs.append((k.strip(), v.strip()))
            for domain in (".youtube.com", ".tiktok.com"):
                for k, v in pairs:
                    lines.append(f"{domain}\tTRUE\t/\tFALSE\t{expiry}\t{k}\t{v}")
            cookie_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return cookie_file
    except Exception as exc:
        log.warning("cookie preparation failed: %s", exc)
        return None


# --------------------------------------------------------------------------- #
# Clip source (100% free, no API keys)
# --------------------------------------------------------------------------- #

SUBREDDITS = [
    "AnimalsBeingDerps",
    "AnimalsBeingJerks",
    "aww",
    "funny",
    "rarepuppers",
    "ContagiousLaughter",
    "Unexpected",
    "aivideo",
]


def _extract_video_from_post(post: dict):
    if post.get("over_18") or post.get("stickied"):
        return None
    post_id = post.get("id") or ""
    score = int(post.get("score") or 0)

    rv = None
    for key in ("secure_media", "media"):
        media = post.get(key)
        if isinstance(media, dict) and isinstance(media.get("reddit_video"), dict):
            rv = media["reddit_video"]
            break

    if rv:
        dur = float(rv.get("duration") or 0)
        if dur < 3 or dur > 90:
            return None
        url = rv.get("fallback_url") or rv.get("hls_url")
        if url:
            return {"id": post_id, "url": url, "score": score, "duration": dur}

    raw_url = (post.get("url_overridden_by_dest") or post.get("url") or "").strip()
    if raw_url.lower().endswith((".mp4", ".webm", ".mov")):
        return {"id": post_id, "url": raw_url, "score": score, "duration": 30.0}

    if "v.redd.it" in raw_url:
        return {"id": post_id, "url": raw_url, "score": score, "duration": 30.0, "ytdlp": True}

    return None


def fetch_candidates() -> list[dict]:
    headers = {"User-Agent": BROWSER_UA, "Accept": "application/json"}
    candidates: list[dict] = []
    seen_ids: set[str] = set()

    for sub in SUBREDDITS[:5]:
        try:
            r = requests.get(
                "https://api.pullpush.io/reddit/search/submission/",
                params={"subreddit": sub, "is_video": "true", "size": 50},
                headers=headers,
                timeout=25,
            )
            if r.status_code == 200:
                for post in r.json().get("data", []):
                    c = _extract_video_from_post(post)
                    if c and c["id"] not in seen_ids:
                        seen_ids.add(c["id"])
                        candidates.append(c)
        except Exception as exc:
            log.warning("pullpush %s failed: %s", sub, exc)

    if len(candidates) < 5:
        for sub in SUBREDDITS:
            try:
                r = requests.get(
                    f"https://www.reddit.com/r/{sub}/top.json",
                    params={"t": "week", "limit": 50},
                    headers=headers,
                    timeout=25,
                )
                if r.status_code == 200:
                    children = r.json().get("data", {}).get("children", [])
                    for ch in children:
                        post = ch.get("data", {})
                        c = _extract_video_from_post(post)
                        if c and c["id"] not in seen_ids:
                            seen_ids.add(c["id"])
                            candidates.append(c)
            except Exception as exc:
                log.warning("reddit %s failed: %s", sub, exc)

    candidates.sort(key=lambda x: x["score"], reverse=True)
    return candidates


def download_clip(candidate: dict, dest: Path, workdir: Path) -> Path:
    url = candidate["url"]
    if candidate.get("ytdlp"):
        template = str(dest.parent / (dest.stem + ".%(ext)s"))
        cmd = [
            sys.executable, "-m", "yt_dlp",
            "-f", "b[height<=720]/b",
            "--no-playlist", "--no-warnings",
            "-o", template,
        ]
        cookies = prepare_yt_cookies(workdir)
        if cookies:
            cmd += ["--cookies", str(cookies)]
        cmd.append(url)
        run(cmd, timeout=900, check=True)
        for p in sorted(dest.parent.glob(dest.stem + ".*")):
            if p.suffix.lower() in (".mp4", ".mkv", ".webm", ".mov", ".m4v"):
                return p
        raise RuntimeError("yt-dlp produced no video file")

    headers = {"User-Agent": BROWSER_UA}
    with requests.get(url, headers=headers, stream=True, timeout=300) as resp:
        resp.raise_for_status()
        with open(dest, "wb") as fh:
            for chunk in resp.iter_content(chunk_size=1 << 20):
                if chunk:
                    fh.write(chunk)
    if dest.stat().st_size < 50_000:
        raise RuntimeError("downloaded clip too small")
    return dest


def pick_and_download_clip(state: dict, workdir: Path) -> tuple[Path, str]:
    seen = set(state.get("seen_clips") or [])
    candidates = fetch_candidates()
    if not candidates:
        raise RuntimeError("لم يتم العثور على مقاطع فيديو من المصادر المجانية.")

    unseen = [c for c in candidates if c["id"] not in seen]
    if not unseen:
        unseen = candidates

    random.shuffle(unseen[:20])
    for cand in unseen[:12]:
        try:
            log.info("trying clip %s score=%s dur=%s", cand["id"], cand["score"], cand["duration"])
            path = download_clip(cand, workdir / "input.mp4", workdir)
            dur = probe_duration(path, cwd=workdir)
            if dur < 2:
                raise RuntimeError("invalid clip duration")
            return path, cand["id"]
        except Exception as exc:
            log.warning("clip %s failed: %s", cand["id"], exc)
            seen.add(cand["id"])

    raise RuntimeError("فشل تنزيل جميع المقاطع المرشحة.")


def download_custom_url(url: str, workdir: Path) -> Path:
    template = str(workdir / "custom_input.%(ext)s")
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "-f", "bv*[height<=720]+ba/b[height<=720]/b",
        "--merge-output-format", "mp4",
        "--no-playlist", "--no-warnings",
        "-o", template,
    ]
    cookies = prepare_yt_cookies(workdir)
    if cookies:
        cmd += ["--cookies", str(cookies)]
    cmd.append(url)
    run(cmd, timeout=1200, check=True)

    files = sorted(workdir.glob("custom_input.*"))
    for p in files:
        if p.suffix.lower() in (".mp4", ".mkv", ".webm", ".mov", ".m4v"):
            return p
    raise RuntimeError("تعذر استخراج الفيديو من الرابط")


# --------------------------------------------------------------------------- #
# Speech transcription + Saudi adaptation
# --------------------------------------------------------------------------- #

LAUGH_MARKER_RE = re.compile(
    r"(\[laughter\]|\(laughter\)|\[laugh[s]?\]|\(laugh[s]?\)|"
    r"ه{3,}|ها(ها)+|ha(ha)+|he(he)+|lol|lmao|rofl|😂|🤣|😹)",
    re.IGNORECASE,
)


def has_laugh_marker(text: str) -> bool:
    return bool(text and LAUGH_MARKER_RE.search(text))


def strip_laugh_markers(text: str) -> str:
    if not text:
        return ""
    t = LAUGH_MARKER_RE.sub(" ", text)
    t = re.sub(r"\[[^\]]*\]", " ", t)
    t = re.sub(r"\((?:laughter|laughs?|music|applause|inaudible|silence)\)", " ", t, flags=re.I)
    t = re.sub(r"[😀-🙏🤣😂😹😅😆]", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t.strip(" -–—,.;،؛؟?")


def latin_ratio(text: str) -> float:
    if not text:
        return 0.0
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return 0.0
   
