#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Saudi Funny Dubbing Bot — 100% free on GitHub Actions.

- FULL original audio removal (no overlap/noise).
- NO on-screen text/subtitles/names.
- Saudi human-like voices: ar-SA-HamedNeural / ar-SA-ZariyahNeural.
- Separates speech from laughter: laughter markers become real Saudi laugh clips.
- Real timing sync (fits dub lines to original/scene windows naturally).
- Accepts /new, new/, new, جديد, and video URLs.
- Sends immediate acknowledgment before downloading.
- Reports 409 Conflict / empty updates clearly in logs & Telegram.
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
    "ar-AE-FatimaNeural",
    "ar-KW-FahedNeural",
    "ar-EG-ShakirNeural",
    "ar-EG-SalmaNeural",
]

EMO = {
    "neutral":   {"rate": 0.0, "pitch": 0.0, "vol": 0.0},
    "excited":   {"rate": 5.0, "pitch": 2.0, "vol": 6.0},
    "punchline": {"rate": 7.0, "pitch": 3.0, "vol": 8.0},
    "suspense":  {"rate": -3.0, "pitch": -1.0, "vol": 2.0},
    "sarcastic": {"rate": 0.0, "pitch": -1.0, "vol": 3.0},
}

# --------------------------------------------------------------------------- #
# Saudi colloquial adaptation rules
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
    "يا ساتر!", "شوفوا!", "رهيب!", "فلة!", "يا زين!",
    "ما شاء الله!", "والله فلة!", "وش ذا؟!", "أقول وش!",
    "يا جماعة!", "الله يسعدك!", "منسدح من الضحك!",
    "وش هذا يا جماعة!", "شوفوا هالمزيون!", "والله إنه فلة!",
    "يا زين هالكلب!", "ما شاء الله عليه!", "وش هالحركات!",
    "شوفوا النظرة!", "أقول تراه فاهم!", "شكله يبغى يسوي مشكلة!",
    "هذا فلة مو طبيعي!", "رهيب والله!", "يا جماعة الخير!",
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
    "يا جماعة الخير شوفوا هذا الكلب وش يسوي الحين!",
    "والله إنه مضحك ويبغى يسوي مشكلة قدامنا!",
    "شوفوا هالحركات كأنه داخل بطولة عالمية!",
    "أقول تراه فاهم ويضحك علينا من قلب!",
    "هذا الكلب فلة مو طبيعي ويبغى يتفلسف!",
    "يا ساتر وش هالزين شوفوا العضلات والثقة!",
]

HELP_TEXT = (
    "🤖 بوت الدبلجة السعودية الكوميدية\n\n"
    "أرسل /new أو new/ أو جديد لتوليد فيديو مدبلج بالصوت السعودي فورًا.\n"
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
        desc = data.get("description")
        err_code = data.get("error_code")
        raise RuntimeError(f"Telegram {method} failed ({err_code}): {desc}")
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
# Clip source (free, no API keys)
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
# Speech transcription + Saudi adaptation + laugh detection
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
    lat = sum(1 for c in letters if c.isascii())
    return lat / len(letters)


def translate_to_arabic(text: str, src_lang: str) -> str:
    if not text or src_lang == "ar":
        return text
    try:
        from deep_translator import GoogleTranslator, MyMemoryTranslator
        lang_map = {"zh": "zh-CN", "iw": "he", "jw": "jv"}
        src = lang_map.get(src_lang, src_lang)
        try:
            return GoogleTranslator(source=src, target="ar").translate(text)
        except Exception:
            return MyMemoryTranslator(source=src, target="ar").translate(text)
    except Exception as exc:
        log.warning("translation failed: %s", exc)
        return text


def adapt_to_saudi(text: str) -> str:
    out = (text or "").strip()
    if not out:
        return out
    for pat, rep in SAUDI_RULES:
        out = re.sub(pat, rep, out)
    out = re.sub(r"[\"«»“”]", "", out).strip()
    if not out:
        return out
    if not any(m in out for m in SAUDI_MARKERS):
        if out.endswith("؟") or out.endswith("?"):
            out = "وش " + out
        else:
            out = "يا جماعة، " + out
    return out


def transcribe_segments(video: Path, workdir: Path):
    try:
        wav16k = workdir / "audio16k.wav"
        run([
            "ffmpeg", "-y", "-i", str(video),
            "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
            str(wav16k),
        ], timeout=300, cwd=workdir)

        from faster_whisper import WhisperModel
        model = WhisperModel(
            WHISPER_MODEL,
            device="cpu",
            compute_type="int8",
            download_root=str(CACHE_DIR / "whisper"),
        )
        kwargs = dict(beam_size=1, condition_on_previous_text=False, vad_filter=True)
        try:
            seg_iter, info = model.transcribe(str(wav16k), **kwargs)
        except Exception:
            kwargs.pop("vad_filter")
            seg_iter, info = model.transcribe(str(wav16k), **kwargs)

        segments = []
        for s in seg_iter:
            text = (s.text or "").strip()
            if text:
                segments.append({
                    "start": float(s.start),
                    "end": float(s.end),
                    "text": text,
                })
        lang = (getattr(info, "language", None) or "").lower()
        return segments, lang
    except Exception as exc:
        log.warning("transcription failed: %s", exc)
        return [], ""


# --------------------------------------------------------------------------- #
# Saudi TTS + laugh cache
# --------------------------------------------------------------------------- #

async def _edge_save(text: str, voice: str, out_mp3: Path,
                     rate: str, pitch: str, volume: str):
    import edge_tts
    comm = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch, volume=volume)
    audio = bytearray()
    async for chunk in comm.stream():
        if chunk["type"] == "audio":
            audio.extend(chunk["data"])
    out_mp3.write_bytes(audio)


def infer_emotion(text: str) -> str:
    t = text.strip()
    if any(k in t for k in ("وش", "ليش", "يا ساتر", "شوفوا", "والله")) or t.endswith("!"):
        return "excited"
    if "..." in t:
        return "suspense"
    if "؟" in t or "?" in t:
        return "sarcastic"
    return "neutral"


def synth_tts(text: str, out_mp3: Path, voice_hint: int = 0) -> bool:
    emo_name = infer_emotion(text)
    emo = EMO.get(emo_name, EMO["neutral"])

    rate = max(-10.0, min(12.0, emo["rate"]))
    pitch = max(-4.0, min(5.0, emo["pitch"]))
    vol = max(-5.0, min(12.0, emo["vol"]))

    rate_s = f"{rate:+.0f}%"
    pitch_s = f"{pitch:+.0f}Hz"
    vol_s = f"{vol:+.0f}%"

    primary = SA_MALE if voice_hint % 2 == 0 else SA_FEMALE
    voices = [primary, SA_FEMALE if primary == SA_MALE else SA_MALE] + SA_FALLBACKS

    tried = set()
    for v in voices:
        if v in tried:
            continue
        tried.add(v)
        for attempt in range(2):
            try:
                asyncio.run(_edge_save(text, v, out_mp3, rate_s, pitch_s, vol_s))
                if out_mp3.exists() and out_mp3.stat().st_size > 1000:
                    return True
            except Exception as exc:
                log.warning("edge-tts %s attempt %d failed: %s", v, attempt + 1, exc)
                time.sleep(1.0 + attempt)

    try:
        from gtts import gTTS
        gTTS(text=text, lang="ar", slow=False).save(str(out_mp3))
        return out_mp3.exists()
    except Exception as exc:
        log.error("gTTS fallback failed: %s", exc)
        return False


def ensure_laugh_cache():
    specs = [
        ("sa_laugh_m1", "ههههههههههه", SA_MALE, "+4%", "+0Hz"),
        ("sa_laugh_f1", "هاهاهاهاهاها", SA_FEMALE, "+5%", "+0Hz"),
        ("sa_laugh_m2", "هههههههه والله فلة", SA_MALE, "+3%", "+0Hz"),
        ("sa_laugh_f2", "هاهاهاها من جد", SA_FEMALE, "+4%", "+0Hz"),
    ]
    for name, text, voice, rate, pitch in specs:
        mp3 = LAUGH_DIR / f"{name}.mp3"
        wav = LAUGH_DIR / f"{name}.wav"
        if wav.exists() and wav.stat().st_size > 2000:
            continue
        try:
            asyncio.run(_edge_save(text, voice, mp3, rate, pitch, "+0%"))
            run([
                "ffmpeg", "-y", "-i", str(mp3),
                "-ar", "44100", "-ac", "1", "-c:a", "pcm_s16le", str(wav),
            ], timeout=120, check=False)
        except Exception as exc:
            log.warning("laugh cache %s failed: %s", name, exc)


def get_laugh_wav(workdir: Path, hint: int = 0) -> Path | None:
    ensure_laugh_cache()
    files = sorted(LAUGH_DIR.glob("sa_laugh_*.wav"))
    if not files:
        return None
    return files[hint % len(files)]


def wav_to_pcm(path: Path) -> array:
    with wave.open(str(path), "rb") as wf:
        return array("h", wf.readframes(wf.getnframes()))


def trim_silence_pcm(pcm: array, threshold: int = 260) -> array:
    if not pcm:
        return pcm
    start = 0
    end = len(pcm)
    while start < end and abs(pcm[start]) < threshold:
        start += 1
    while end > start and abs(pcm[end - 1]) < threshold:
        end -= 1
    start = max(0, start - 300)
    end = min(len(pcm), end + 600)
    return pcm[start:end]


def fit_audio_to_window(src_wav: Path, dst_wav: Path, target_dur: float, cwd: Path):
    src_dur = probe_duration(src_wav, cwd=cwd)
    if src_dur <= 0.05:
        run([
            "ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
            "-t", f"{max(target_dur, 0.1):.3f}",
            "-c:a", "pcm_s16le", "-ar", "44100", "-ac", "1", str(dst_wav),
        ], timeout=120, cwd=cwd)
        return

    tempo = 1.0
    if src_dur > target_dur * 1.03:
        tempo = min(src_dur / target_dur, 1.28)

    filters = []
    if abs(tempo - 1.0) > 0.01:
        filters.append(f"atempo={tempo:.4f}")
    filters.append("apad")
    filters.append(f"atrim=0:{target_dur:.3f}")
    if target_dur > 0.15:
        filters.append("afade=t=in:st=0:d=0.01")
        filters.append(f"afade=t=out:st={max(0.0, target_dur - 0.04):.3f}:d=0.04")

    run([
        "ffmpeg", "-y", "-i", str(src_wav),
        "-af", ",".join(filters),
        "-ar", "44100", "-ac", "1", "-c:a", "pcm_s16le",
        str(dst_wav),
    ], timeout=180, cwd=cwd)


def detect_scene_cuts(video: Path, max_dur: float = 90.0) -> list[float]:
    out = run([
        "ffmpeg", "-i", str(video), "-t", f"{max_dur}",
        "-vf", "select='gt(scene,0.28)',showinfo",
        "-f", "null", "-",
    ], timeout=120, check=False)
    cuts = []
    for m in re.finditer(r"pts_time:([0-9.]+)", out):
        try:
            ts = float(m.group(1))
            if ts > 0.4:
                cuts.append(ts)
        except Exception:
            pass
    uniq = []
    for c in cuts:
        if not uniq or c - uniq[-1] > 1.0:
            uniq.append(c)
    return uniq


# --------------------------------------------------------------------------- #
# Build synchronized Saudi dub (speech vs laugh separated)
# --------------------------------------------------------------------------- #

def build_dub_audio(video: Path, clip_dur: float, segments: list[dict],
                    workdir: Path) -> tuple[Path, float]:
    sr = 44100
    timed_clips: list[tuple[float, Path]] = []

    if segments:
        log.info("Speech mode: %d segments", len(segments))
        for idx, seg in enumerate(segments[:35]):
            start = max(0.0, seg["start"])
            end = min(clip_dur, seg["end"])
            window = end - start
            if window < 0.30:
                continue

            raw_text = seg.get("text", "")
            has_laugh = has_laugh_marker(raw_text)
            speech_text = strip_laugh_markers(raw_text)

            # If segment is ONLY laughter (or almost only): put human laugh clip
            if has_laugh and (not speech_text or len(speech_text.split()) <= 1):
                laugh_path = get_laugh_wav(workdir, idx)
                if laugh_path:
                    fit_wav = workdir / f"laugh_{idx:02d}_fit.wav"
                    fit_audio_to_window(laugh_path, fit_wav, window, workdir)
                    timed_clips.append((start, fit_wav))
                continue

            if not speech_text:
                continue

            # Translate to Arabic if needed
            if seg.get("lang") and seg["lang"] != "ar":
                speech_text = translate_to_arabic(speech_text, seg["lang"])
            darija = adapt_to_saudi(speech_text)
            if not darija:
                continue

            # If speech is still mostly Latin, skip it to avoid English leakage
            if latin_ratio(darija) > 0.55:
                log.info("skip latin-like segment: %s", darija[:50])
                continue

            mp3 = workdir / f"seg_{idx:02d}.mp3"
            raw_wav = workdir / f"seg_{idx:02d}_raw.wav"
            fit_wav = workdir / f"seg_{idx:02d}_fit.wav"

            # If both speech and laugh in same window, split window 70/30
            speech_window = window
            if has_laugh and window >= 1.2:
                speech_window = max(0.7, window * 0.72)

            if not synth_tts(darija, mp3, voice_hint=idx):
                continue

            run([
                "ffmpeg", "-y", "-i", str(mp3),
                "-ar", str(sr), "-ac", "1", "-c:a", "pcm_s16le",
                str(raw_wav),
            ], timeout=120, cwd=workdir, check=False)

            pcm = trim_silence_pcm(wav_to_pcm(raw_wav))
            if len(pcm) > 400:
                with wave.open(str(raw_wav), "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(sr)
                    wf.writeframes(pcm.tobytes())

            fit_audio_to_window(raw_wav, fit_wav, speech_window, workdir)
            timed_clips.append((start, fit_wav))

            # Add laugh clip after speech inside remaining window
            if has_laugh and window >= 1.2:
                laugh_path = get_laugh_wav(workdir, idx + 1)
                if laugh_path:
                    laugh_window = max(0.35, window - speech_window)
                    laugh_wav = workdir / f"laugh_{idx:02d}_fit.wav"
                    fit_audio_to_window(laugh_path, laugh_wav, laugh_window, workdir)
                    timed_clips.append((start + speech_window, laugh_wav))

        total_dur = clip_dur

    else:
        log.info("Reaction mode: no speech detected -> Saudi comedic dub + laughs")
        cuts = detect_scene_cuts(video, max_dur=clip_dur)

        # Choose number of items based on duration (~1 item per 2.4-3.2s)
        n_items = max(2, min(10, int(round(clip_dur / 2.8))))

        if cuts:
            anchors = [0.25]
            for c in cuts:
                if 0.6 < c < clip_dur - 0.8:
                    anchors.append(c)
            step = clip_dur / (n_items + 0.5)
            while len(anchors) < n_items:
                anchors.append(min(clip_dur - 1.0, anchors[-1] + step))
            anchors = sorted(anchors)[:n_items]
        else:
            slot = clip_dur / n_items
            anchors = [i * slot + 0.2 for i in range(n_items)]

        hook = random.choice(HOOK_LINES)
        cta = random.choice(CTA_LINES)
        pool = GENERAL_LINES[:]
        random.shuffle(pool)

        # Build alternating speech / laugh items
        items = [("speech", hook)]
        for i in range(1, max(1, n_items - 1)):
            if i == n_items - 1 and n_items >= 3:
                items.append(("speech", cta))
            elif i % 2 == 0:
                items.append(("laugh", None))
            else:
                items.append(("speech", pool[(i - 1) % len(pool)]))

        for idx, (start_t, (kind, line)) in enumerate(zip(anchors, items)):
            next_start = anchors[idx + 1] if idx + 1 < len(anchors) else clip_dur
            window = max(0.6, min(next_start - start_t - 0.06, 4.0))

            if kind == "laugh":
                laugh_path = get_laugh_wav(workdir, idx)
                if not laugh_path:
                    continue
                fit_wav = workdir / f"react_laugh_{idx:02d}.wav"
                spoken = probe_duration(laugh_path, cwd=workdir)
                target = min(window, max(0.6, spoken + 0.05))
                fit_audio_to_window(laugh_path, fit_wav, target, workdir)
                timed_clips.append((start_t, fit_wav))
            else:
                mp3 = workdir / f"react_{idx:02d}.mp3"
                raw_wav = workdir / f"react_{idx:02d}_raw.wav"
                fit_wav = workdir / f"react_{idx:02d}_fit.wav"

                if not synth_tts(line, mp3, voice_hint=idx):
                    continue

                run([
                    "ffmpeg", "-y", "-i", str(mp3),
                    "-ar", str(sr), "-ac", "1", "-c:a", "pcm_s16le",
                    str(raw_wav),
                ], timeout=120, cwd=workdir, check=False)

                pcm = trim_silence_pcm(wav_to_pcm(raw_wav))
                if len(pcm) > 400:
                    with wave.open(str(raw_wav), "wb") as wf:
                        wf.setnchannels(1)
                        wf.setsampwidth(2)
                        wf.setframerate(sr)
                        wf.writeframes(pcm.tobytes())

                spoken_dur = probe_duration(raw_wav, cwd=workdir)
                target = min(window, max(0.6, spoken_dur + 0.08))
                if spoken_dur > window * 1.05:
                    target = window
                fit_audio_to_window(raw_wav, fit_wav, target, workdir)
                timed_clips.append((start_t, fit_wav))

        total_dur = clip_dur

    if not timed_clips:
        silent = workdir / "dub_silent.wav"
        run([
            "ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
            "-t", f"{clip_dur:.3f}",
            "-c:a", "pcm_s16le", "-ar", "44100", "-ac", "1", str(silent),
        ], timeout=120, cwd=workdir)
        return silent, clip_dur

    inputs = []
    filters = []
    mix_labels = []
    for i, (start, path) in enumerate(timed_clips):
        inputs.append(str(path))
        delay_ms = int(max(0, start) * 1000)
        filters.append(f"[{i}:a]adelay={delay_ms}:all=1[v{i}]")
        mix_labels.append(f"[v{i}]")

    mix_chain = "".join(mix_labels) + f"amix=inputs={len(mix_labels)}:duration=longest:normalize=0"
    filters.append(
        f"{mix_chain},apad,atrim=0:{clip_dur:.3f},"
        "highpass=f=65,"
        "equalizer=f=240:t=q:w=1.0:g=1.2,"
        "acompressor=threshold=-18dB:ratio=2.5:attack=15:release=150:makeup=2,"
        "loudnorm=I=-14:TP=-1.5:LRA=11[outv]"
    )

    dub_wav = workdir / "dub_voice.wav"
    cmd = ["ffmpeg", "-y"]
    for p in inputs:
        cmd += ["-i", p]
    cmd += [
        "-filter_complex", ";".join(filters),
        "-map", "[outv]",
        "-ar", "44100", "-ac", "1", "-c:a", "pcm_s16le",
        str(dub_wav),
    ]
    run(cmd, timeout=600, cwd=workdir)
    return dub_wav, clip_dur


# --------------------------------------------------------------------------- #
# Final render: NO original audio, NO text/subtitles
# --------------------------------------------------------------------------- #

def render_final_video(input_video: Path, dub_wav: Path, total_dur: float,
                       workdir: Path) -> Path:
    out = workdir / "output.mp4"

    video_fc = (
        "[0:v]split=2[bgsrc][fgsrc];"
        "[bgsrc]scale=1080:1920:force_original_aspect_ratio=increase,"
        "crop=1080:1920,boxblur=20:5,eq=brightness=-0.16[bg];"
        "[fgsrc]scale=1020:-2:force_original_aspect_ratio=decrease[fg];"
        "[bg][fg]overlay=(W-w)/2:(H-h)/2-60[vout]"
    )

    # Map ONLY video from input 0 and ONLY dub audio from input 1
    cmd = [
        "ffmpeg", "-y",
        "-i", str(input_video),
        "-i", str(dub_wav),
        "-filter_complex", video_fc,
        "-map", "[vout]",
        "-map", "1:a:0",
        "-t", f"{total_dur:.3f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
        "-movflags", "+faststart",
        "-shortest",
        str(out),
    ]
    run(cmd, timeout=1800, cwd=workdir)

    if not out.exists() or out.stat().st_size < 10_000:
        raise RuntimeError("فشل إنتاج الفيديو النهائي")
    return out


def shrink_if_needed(src: Path, workdir: Path) -> Path:
    if src.stat().st_size <= TG_MAX_UPLOAD:
        return src
    dst = workdir / "output_small.mp4"
    for crf, height in ((29, 1280), (33, 960), (36, 720)):
        try:
            run([
                "ffmpeg", "-y", "-i", str(src),
                "-vf", f"scale=-2:{height}",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf),
                "-c:a", "copy", "-movflags", "+faststart",
                str(dst),
            ], timeout=1200)
        except Exception:
            continue
        if dst.exists() and dst.stat().st_size <= TG_MAX_UPLOAD:
            return dst
    return src


def send_video(chat_id: str, path: Path, caption: str):
    with open(path, "rb") as fh:
        resp = requests.post(
            f"{API}/sendVideo",
            data={"chat_id": chat_id, "caption": caption[:1000], "supports_streaming": "true"},
            files={"video": (path.name, fh, "video/mp4")},
            timeout=900,
        )
    data = resp.json()
    if not data.get("ok"):
        raise RuntimeError(f"sendVideo failed: {data.get('description')}")


# --------------------------------------------------------------------------- #
# Main generation job
# --------------------------------------------------------------------------- #

def generate_dubbed_video(state: dict, target_chat: str,
                          custom_url: str | None = None, is_auto: bool = False):
    workdir = Path(tempfile.mkdtemp(prefix="dub_", dir=str(CACHE_DIR)))
    try:
        # Immediate acknowledgment so user always sees response
        if not is_auto:
            send_message(target_chat, "✅ وصلني طلبك! جارٍ تجهيز الدبلجة السعودية...")

        clip_path = None
        clip_id = None

        if custom_url:
            log.info("downloading custom url: %s", custom_url)
            try:
                clip_path = download_custom_url(custom_url, workdir)
                clip_id = f"url_{int(time.time())}"
            except Exception as exc:
                log.warning("custom url failed: %s", exc)
                send_message(
                    target_chat,
                    f"⚠️ تعذر تنزيل الرابط: {exc}\nسأستخدم مقطعًا تلقائيًا بدلًا منه.",
                )

        if clip_path is None:
            clip_path, clip_id = pick_and_download_clip(state, workdir)

        normalized = workdir / "input.mp4"
        if clip_path.resolve() != normalized.resolve():
            run([
                "ffmpeg", "-y", "-i", str(clip_path),
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
                "-c:a", "aac", "-b:a", "128k", str(normalized),
            ], timeout=600, cwd=workdir, check=False)
            if normalized.exists():
                clip_path = normalized

        clip_dur = probe_duration(clip_path, cwd=workdir)
        if clip_dur < 1.5:
            raise RuntimeError("مدة الفيديو قصيرة جدًا.")

        if clip_dur > 90:
            clip_dur = 90.0
            trimmed = workdir / "trimmed.mp4"
            run(["ffmpeg", "-y", "-i", str(clip_path), "-t", "90", "-c", "copy", str(trimmed)],
                timeout=300, cwd=workdir, check=False)
            if trimmed.exists():
                clip_path = trimmed

        segments, src_lang = transcribe_segments(clip_path, workdir)
        for seg in segments:
            seg["lang"] = src_lang
        log.info("detected %d speech segments (lang=%s)", len(segments), src_lang)

        dub_wav, total_dur = build_dub_audio(clip_path, clip_dur, segments, workdir)
        out = render_final_video(clip_path, dub_wav, total_dur, workdir)
        out = shrink_if_needed(out, workdir)

        if out.stat().st_size > TG_MAX_UPLOAD:
            raise RuntimeError("حجم الفيديو النهائي يتجاوز 50MB.")

        state["seen_clips"] = (list(state.get("seen_clips") or []) + [clip_id])[-200:]
        if is_auto:
            state["last_auto_gen"] = int(time.time())
        save_state(state)

        caption = "🎙️ دبلجة سعودية كوميدية | أرسل /new لفيديو جديد"
        send_video(target_chat, out, caption)
        send_message(target_chat, "✅ تم إرسال الفيديو المدبلج بنجاح!")

    except Exception as exc:
        log.exception("generation failed")
        send_message(target_chat, f"❌ فشل إنتاج الدبلجة:\n{exc}")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# --------------------------------------------------------------------------- #
# Telegram updates
# --------------------------------------------------------------------------- #

def get_updates(offset: int):
    params = {"timeout": 0, "limit": 100, "allowed_updates": ["message"]}
    if offset:
        params["offset"] = offset
    return tg("getUpdates", http_timeout=30, **params) or []


def handle_update(update: dict, state: dict):
    msg = update.get("message") or update.get("edited_message")
    if not msg:
        return None

    chat = msg.get("chat") or {}
    chat_id = str(chat.get("id"))
    chat_type = chat.get("type", "")
    text = (msg.get("text") or msg.get("caption") or "").strip()
    norm = text.strip().lower()

    log.info("incoming chat_id=%s type=%s configured=%s text=%s",
             chat_id, chat_type, CHAT_ID, text[:60])

    if chat_id != str(CHAT_ID) and chat_type != "private":
        log.info("ignoring unauthorised chat %s", chat_id)
        return None

    if norm.startswith("/ping") or norm == "ping":
        send_message(chat_id, "pong ✅ البوت يعمل")
        return None

    if norm.startswith("/start") or norm.startswith("/help") or norm == "help":
        send_message(chat_id, HELP_TEXT)
        return None

    # Accept /new, new/, new, جديد, /جديد, جديد/
    clean_cmd = norm.strip("/").strip()
    if clean_cmd in ("new", "جديد", "فيديو"):
        return {"chat_id": chat_id, "custom_url": None}

    url_match = re.search(r"https?://\S+", text)
    if url_match:
        return {"chat_id": chat_id, "custom_url": url_match.group(0)}

    return None


# --------------------------------------------------------------------------- #
# Entrypoint
# --------------------------------------------------------------------------- #

def main():
    try:
        tg("deleteWebhook")
        log.info("webhook cleared")
    except Exception as exc:
        log.warning("deleteWebhook failed: %s", exc)

    state = load_state()
    offset = int(state.get("offset") or 0)
    processed = set(state.get("processed") or [])
    log.info("state loaded: offset=%s seen_clips=%d processed=%d",
             offset, len(state.get("seen_clips") or []), len(processed))

    pending_jobs = []
    try:
        updates = get_updates(offset)
        log.info("getUpdates returned %d update(s)", len(updates))
    except Exception as exc:
        log.error("getUpdates failed: %s", exc)
        # Surface conflict / auth issues to the user instead of silent green
        if "409" in str(exc) or "Conflict" in str(exc):
            send_message(
                CHAT_ID,
                "⚠️ تعارض في البوت (409 Conflict): هناك Workflow قديم أو نسخة أخرى "
                "تستخدم نفس TELEGRAM_BOT_TOKEN وتقرأ الرسائل بدلًا من هذا البوت. "
                "احذف أي Workflow قديم من .github/workflows.",
            )
        else:
            send_message(CHAT_ID, f"⚠️ خطأ في getUpdates: {exc}")
        updates = []

    for upd in updates:
        uid = int(upd.get("update_id", 0))
        if uid not in processed:
            try:
                job = handle_update(upd, state)
                if job:
                    pending_jobs.append(job)
            except Exception:
                log.exception("error handling update %s", uid)
            processed.add(uid)

        offset = max(offset, uid + 1)
        state["offset"] = offset
        state["processed"] = sorted(processed)[-200:]
        save_state(state)

    if pending_jobs:
        for job in pending_jobs[:2]:
            generate_dubbed_video(
                state,
                job["chat_id"],
                custom_url=job.get("custom_url"),
                is_auto=False,
            )
        if len(pending_jobs) > 2:
            send_message(CHAT_ID, "⚠️ وصلت عدة طلبات؛ أنجزت أول طلبين.")
        return

    if AUTO_GENERATE:
        last = int(state.get("last_auto_gen") or 0)
        if time.time() - last >= AUTO_INTERVAL_HOURS * 3600:
            generate_dubbed_video(state, CHAT_ID, is_auto=True)

    log.info("run finished.")


if __name__ == "__main__":
    main()
