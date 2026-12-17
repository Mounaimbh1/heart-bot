#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Moroccan Darija Funny Shorts Bot — 100% free stack on GitHub Actions.
Features:
  - Real moving funny/AI clips (PullPush / Reddit public JSON / yt-dlp)
  - Moroccan Darija voices (ar-MA-JamalNeural / ar-MA-MounaNeural)
  - Expressive per-line prosody (rate/pitch/volume) for comedic interaction
  - Synthesized comedic SFX (vine boom, boing, whoosh, scratch, pop, riser)
  - Scene-cut detection via ffmpeg to react to video motion
  - Optional speech transcription (faster-whisper tiny) + MSA->Moroccan Darija adaptation
  - Burned-in synchronized Moroccan ASS subtitles + Telegram delivery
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
import struct
import subprocess
import sys
import tempfile
import time
import wave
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
log = logging.getLogger("funny_darija")

BOT_TOKEN = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
CHAT_ID = (os.environ.get("TELEGRAM_CHAT_ID") or "").strip()

if not BOT_TOKEN or not CHAT_ID:
    log.error("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are required.")
    sys.exit(1)

API = f"https://api.telegram.org/bot{BOT_TOKEN}"
FILE_API = f"https://api.telegram.org/file/bot{BOT_TOKEN}"

STATE_PATH = Path(os.environ.get("STATE_FILE", "bot_state.json"))
CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "dubbot"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

AUTO_GENERATE = os.environ.get("AUTO_GENERATE", "1") == "1"
AUTO_INTERVAL_HOURS = float(os.environ.get("AUTO_INTERVAL_HOURS", "6"))
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "tiny")

TG_MAX_DOWNLOAD = 20 * 1024 * 1024
TG_MAX_UPLOAD = 50 * 1024 * 1024

BROWSER_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# أصوات مغربية أصلية مع بدائل
MA_VOICES = ["ar-MA-JamalNeural", "ar-MA-MounaNeural"]
FALLBACK_VOICES = ["ar-EG-ShakirNeural", "ar-SA-HamedNeural"]

# إعدادات النبرة التفاعلية حسب الانفعال
EMOTIONS = {
    "shock":     {"rate": "+24%", "pitch": "+28Hz", "volume": "+35%", "sfx": "boom"},
    "hype":      {"rate": "+30%", "pitch": "+35Hz", "volume": "+30%", "sfx": "pop"},
    "ironic":    {"rate": "+6%",  "pitch": "-16Hz", "volume": "+10%", "sfx": "scratch"},
    "suspense":  {"rate": "-10%", "pitch": "-12Hz", "volume": "+15%", "sfx": "riser"},
    "punchline": {"rate": "+18%", "pitch": "+22Hz", "volume": "+30%", "sfx": "boom"},
    "cta":       {"rate": "+15%", "pitch": "+15Hz", "volume": "+20%", "sfx": "whoosh"},
}

HELP_TEXT = (
    "🤖 بوت الفيديوهات الكوميدية بالدارجة المغربية\n\n"
    "أرسل /new لتوليد فيديو كوميدي متحرك جديد فورًا.\n"
    "أو أرسل رابط فيديو وسأحوّله لفيديو كوميدي مغربي بنبرة تفاعلية.\n"
    "أرسل /ping للتأكد من أن البوت يعمل."
)

# --------------------------------------------------------------------------- #
# Moroccan Darija comedic scripts (emotion, text, pause_after_sec)
# --------------------------------------------------------------------------- #

MA_SCRIPTS = [
    [
        ("shock",     "وووواع! شوفو هاد الكائن الله يرحم والديه!", 0.35),
        ("ironic",    "واش هادا كلب ولا مدير شركة كيبغي يخلص لينا السولدي؟", 0.40),
        ("hype",      "شوف هاد النظرة أ خويا! كأنو هو اللي خالص الإيجار!", 0.35),
        ("suspense",  "صراحة لو لقيتو فالزنقة غادي ندوز ليه الطريق...", 0.35),
        ("punchline", "هاد الوحش ماشي كيسامح بسرعة! تابعنا أ صاحبي!", 0.35),
    ],
    [
        ("shock",     "واش راكم كتشوفو هاد الشي؟ والله غير مهلول!", 0.30),
        ("hype",      "راه واقف تما بحال شي بطل عالمي!", 0.35),
        ("ironic",    "أول مرة كنشوف كائن عندو هاد الثقة فالنفس!", 0.40),
        ("suspense",  "غير شوف العضلات وشنو كيدير دابا...", 0.35),
        ("punchline", "الحقيقة هادا ماشي حيوان، هادا نيت شخصية كرتونية!", 0.30),
        ("cta",       "دير لايك وتابعنا باش يوصلك كل شي مضحك!", 0.30),
    ],
    [
        ("suspense",  "تسنى تسنى... شوف أشنو غادي يوقع دابا!", 0.40),
        ("hype",      "آاااه ها هو دارها! شوف الحركة!", 0.30),
        ("ironic",    "أصاحبي هادا كيبغي غير يستعرض قدام الكاميرا!", 0.40),
        ("shock",     "عمرنا شفنا هاد الشي فحياتنا!", 0.35),
        ("punchline", "الله ياخد العقل! هاد القالب كيضحك بزاف!", 0.35),
    ],
    [
        ("shock",     "شوفو الموظف الجديد داخل للاجتماع!", 0.35),
        ("ironic",    "داخل بحال شي مدير عام كيبغي يزيد فالرواتب!", 0.40),
        ("hype",      "شوف الثقة! حتى المدير خاف منو!", 0.35),
        ("suspense",  "غير وإلا طلب الزيادة غادي يعطيوه ديراكت...", 0.40),
        ("punchline", "واش نتا شبه لهاد الوحش فاش كتكون فالخدمة؟", 0.35),
    ],
    [
        ("shock",     "يا لطيف! شوف شكون طلع معانا فالطوموبيل!", 0.35),
        ("hype",      "راه مساند يديه بحال شي باتمان!", 0.35),
        ("ironic",    "كيبان ليا هو اللي غادي يسوق ماشي حنا!", 0.40),
        ("suspense",  "غير شوف النظرة اللي كيعطينا دابا...", 0.40),
        ("punchline", "واخا أ صاحبي، صافي بقى هادا كيحميك فكل طريق!", 0.35),
    ],
    [
        ("shock",     "واع راك كتشوف! هادا مولد بالذكاء الاصطناعي!", 0.30),
        ("hype",      "شوف العضلات! واقيلا دار لي جيم!", 0.35),
        ("ironic",    "عندو هيبة أكثر مني ومنك مجموعين!", 0.40),
        ("suspense",  "دابا شوف الحركة اللي غادي يدير...", 0.35),
        ("punchline", "والله غير ضحكتيني من القلب! شارك الفيديو!", 0.35),
    ],
    [
        ("hype",      "أولالا! شوف السرعة والحركة!", 0.30),
        ("shock",     "هادا كيدير أكشن فالنص النهار!", 0.35),
        ("ironic",    "ولا كأنو تيصور ففيلم هوليوود!", 0.40),
        ("suspense",  "غير شوف أشنو غادي يدير من بعد...", 0.35),
        ("punchline", "أنا لو كنت مكانو كون طحت من أول ثانية!", 0.35),
    ],
    [
        ("shock",     "لحظة واحدة بس! أشنو هادا؟!", 0.30),
        ("hype",      "والله غير عجبني هاد الوحش!", 0.35),
        ("ironic",    "كيبان ليا راه عارف راسو مشهور دابا!", 0.40),
        ("suspense",  "شوف العينين مزيان... راه مخطط لشي حاجة!", 0.40),
        ("punchline", "صافي ضحكتي معايا؟ كتب في التعليقات وشارك!", 0.35),
    ],
]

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
                data.setdefault("used_scripts", [])
                data.setdefault("last_auto_gen", 0)
                return data
        except Exception as exc:
            log.warning("bad state file: %s", exc)
    return {
        "offset": 0,
        "processed": [],
        "seen_clips": [],
        "used_scripts": [],
        "last_auto_gen": 0,
    }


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
        if dur < 3 or dur > 60:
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


def download_clip(candidate: dict, dest: Path) -> Path:
    url = candidate["url"]
    if candidate.get("ytdlp"):
        template = str(dest.parent / (dest.stem + ".%(ext)s"))
        run([
            sys.executable, "-m", "yt_dlp",
            "-f", "b[height<=720]/b",
            "--no-playlist", "--no-warnings",
            "-o", template,
            url,
        ], timeout=900, check=True)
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
            path = download_clip(cand, workdir / "input.mp4")
            dur = probe_duration(path, cwd=workdir)
            if dur < 2:
                raise RuntimeError("invalid clip duration")
            return path, cand["id"]
        except Exception as exc:
            log.warning("clip %s failed: %s", cand["id"], exc)
            seen.add(cand["id"])

    raise RuntimeError("فشل تنزيل جميع المقاطع المرشحة.")


# --------------------------------------------------------------------------- #
# Speech transcription + Moroccan Darija adaptation (optional)
# --------------------------------------------------------------------------- #

DARIJA_MAP = [
    (r"\bماذا\b", "أشنو"), (r"\bلماذا\b", "علاش"), (r"\bكيف\b", "كيفاش"),
    (r"\bأين\b", "فين"), (r"\bمتى\b", "فوقاش"), (r"\bهذا\b", "هاد"),
    (r"\bهذه\b", "هادي"), (r"\bهؤلاء\b", "هاد الناس"), (r"\bالذي\b", "اللي"),
    (r"\bالتي\b", "اللي"), (r"\bالذين\b", "اللي"), (r"\bالآن\b", "دابا"),
    (r"\bجدا\b", "بزاف"), (r"\bكثيرا\b", "بزاف"), (r"\bسوف\b", "غادي"),
    (r"\bليس\b", "ماشي"), (r"\bيوجد\b", "كاين"), (r"\bإنه\b", "راه"),
    (r"\bإنها\b", "راه"), (r"\bحقا\b", "بصح"), (r"\bحسنا\b", "واخا"),
    (r"\bطيب\b", "صافي"), (r"\bربما\b", "واقيلا"), (r"\bدائما\b", "ديما"),
    (r"\bفقط\b", "غير"), (r"\bأيضا\b", "تاني"), (r"\bسيارة\b", "طوموبيل"),
    (r"\bنقود\b", "دراهم"), (r"\bأموال\b", "دراهم"), (r"\bطعام\b", "ماكلة"),
    (r"\bعمل\b", "خدمة"), (r"\bصديق\b", "أ صاحبي"), (r"\bرجل\b", "راجل"),
    (r"\bامرأة\b", "مرا"), (r"\bممتاز\b", "زوين بزاف"), (r"\bلا أصدق\b", "ما كنصدقش"),
    (r"\bيا إلهي\b", "يا لطيف"), (r"\bيا ربي\b", "يا لطيف"),
]


def msa_to_moroccan(text: str) -> str:
    out = text.strip()
    for pat, rep in DARIJA_MAP:
        out = re.sub(pat, rep, out)
    # لمسات دارجة طبيعية إذا كان النص قصيرًا/رسميًا
    if out and not any(w in out for w in ["أشنو", "علاش", "بزاف", "دابا", "صافي", "واخا", "راه"]):
        out = "شوف أ صاحبي: " + out
    return out


def transcribe_if_speech(video: Path, workdir: Path) -> tuple[str | None, str | None]:
    """Returns (arabic_moroccan_text or None, detected_lang or None)."""
    try:
        wav16k = workdir / "probe16k.wav"
        run([
            "ffmpeg", "-y", "-i", str(video),
            "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
            "-t", "30", str(wav16k),
        ], timeout=180, cwd=workdir)

        from faster_whisper import WhisperModel
        model = WhisperModel(
            WHISPER_MODEL,
            device="cpu",
            compute_type="int8",
            download_root=str(CACHE_DIR / "whisper"),
        )
        seg_iter, info = model.transcribe(str(wav16k), beam_size=1, vad_filter=True)
        parts = [(s.text or "").strip() for s in seg_iter]
        raw = " ".join(p for p in parts if p).strip()
        lang = (getattr(info, "language", None) or "en").lower()

        if len(raw.split()) < 3:
            return None, lang

        if lang != "ar":
            from deep_translator import GoogleTranslator
            try:
                raw = GoogleTranslator(source=lang, target="ar").translate(raw)
            except Exception as exc:
                log.warning("translate failed: %s", exc)
                return None, lang

        darija = msa_to_moroccan(raw)
        return darija, lang
    except Exception as exc:
        log.warning("transcription skipped/failed: %s", exc)
        return None, None


def script_from_transcript(darija_text: str):
    """Break adapted Darija text into expressive comedic segments."""
    words = darija_text.split()
    chunks = []
    size = max(4, math.ceil(len(words) / 4))
    for i in range(0, len(words), size):
        chunks.append(" ".join(words[i:i + size]))

    emotions = ["shock", "ironic", "suspense", "punchline"]
    result = [("shock", "شوفو هاد الفيديو أ جماعة! أشنو هادا؟!", 0.30)]
    for idx, ch in enumerate(chunks[:4]):
        emo = emotions[min(idx, len(emotions) - 1)]
        result.append((emo, ch + "!", 0.30))
    result.append(("cta", "واش ضحكتي؟ شارك الفيديو وتابعنا أ صاحبو!", 0.30))
    return result


# --------------------------------------------------------------------------- #
# Voiceover + SFX + ASS subtitles
# --------------------------------------------------------------------------- #

async def _edge_save(text: str, voice: str, out_path: Path, rate: str, pitch: str, volume: str):
    import edge_tts
    communicate = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch, volume=volume)
    await communicate.save(str(out_path))


def synth_line_expressive(text: str, out_mp3: Path, emo: dict) -> bool:
    candidates = MA_VOICES + FALLBACK_VOICES
    for voice in candidates:
        for attempt in range(2):
            try:
                asyncio.run(_edge_save(
                    text, voice, out_mp3,
                    rate=emo["rate"], pitch=emo["pitch"], volume=emo["volume"],
                ))
                if out_mp3.exists() and out_mp3.stat().st_size > 1000:
                    return True
            except Exception as exc:
                log.warning("edge-tts %s attempt %d failed: %s", voice, attempt + 1, exc)
                time.sleep(1.5 + attempt * 2)

    try:
        from gtts import gTTS
        gTTS(text=text, lang="ar", slow=False).save(str(out_mp3))
        return out_mp3.exists()
    except Exception as exc:
        log.error("gTTS fallback failed: %s", exc)
        return False


def _fmt_ts(seconds: float) -> str:
    cs = int(round(max(seconds, 0) * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def write_ass(lines: list[tuple[float, float, str, str]], path: Path):
    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Noto Sans Arabic,68,&H0000FFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,6,2,2,50,50,240,1
Style: Shock,Noto Sans Arabic,74,&H00FFFFFF,&H000000FF,&H0000D7FF,&H80000000,-1,0,0,0,100,100,0,0,1,7,2,2,50,50,240,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    for start, end, style, text in lines:
        safe = text.replace("\n", "\\N").strip()
        anim = r"{\fad(80,80)\fscx108\fscy108\t(0,90,\fscx100\fscy100)}"
        ev.append(f"Dialogue: 0,{_fmt_ts(start)},{_fmt_ts(end)},{style},,0,0,0,,{anim}{safe}")
    path.write_text(header + "\n".join(ev) + "\n", encoding="utf-8")


def synth_sfx(kind: str, path: Path, sr: int = 44100) -> Path:
    """Pure-Python comedic SFX generator."""
    if kind == "boom":
        dur = 0.55
        n = int(dur * sr)
        frames = bytearray()
        for i in range(n):
            t = i / sr
            freq = 115 * math.exp(-t * 4.0) + 36
            env = math.exp(-t * 6.5)
            val = int(32767 * 0.75 * env * math.sin(2 * math.pi * freq * t))
            frames += struct.pack("<h", max(-32768, min(32767, val)))
    elif kind == "pop":
        dur = 0.14
        n = int(dur * sr)
        frames = bytearray()
        for i in range(n):
            t = i / sr
            freq = 420 + 700 * (t / dur)
            env = math.exp(-t * 24)
            val = int(32767 * 0.55 * env * math.sin(2 * math.pi * freq * t))
            frames += struct.pack("<h", max(-32768, min(32767, val)))
    elif kind == "scratch":
        dur = 0.20
        n = int(dur * sr)
        frames = bytearray()
        prev = 0.0
        for i in range(n):
            t = i / sr
            noise = random.uniform(-1, 1)
            # simple low-pass + buzz
            prev = 0.7 * prev + 0.3 * noise
            env = math.exp(-t * 9)
            val = int(32767 * 0.45 * env * prev)
            frames += struct.pack("<h", max(-32768, min(32767, val)))
    elif kind == "riser":
        dur = 0.40
        n = int(dur * sr)
        frames = bytearray()
        for i in range(n):
            t = i / sr
            freq = 200 + 700 * (t / dur) ** 1.4
            env = (t / dur) * 0.65
            val = int(32767 * env * math.sin(2 * math.pi * freq * t))
            frames += struct.pack("<h", max(-32768, min(32767, val)))
    else:  # whoosh / boing
        dur = 0.34
        n = int(dur * sr)
        frames = bytearray()
        for i in range(n):
            t = i / sr
            env = math.sin(math.pi * min(t / dur, 1.0)) ** 2
            freq = 220 + 160 * math.sin(2 * math.pi * 8 * t)
            val = int(32767 * 0.38 * env * math.sin(2 * math.pi * freq * t))
            frames += struct.pack("<h", max(-32768, min(32767, val)))

    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(frames)
    return path


def detect_scene_cuts(video: Path, max_dur: float = 30.0) -> list[float]:
    """Detect action/scene peaks to trigger interactive reactions."""
    out = run([
        "ffmpeg", "-i", str(video), "-t", f"{max_dur}",
        "-vf", "select='gt(scene,0.28)',showinfo",
        "-f", "null", "-",
    ], timeout=120, check=False)
    cuts = []
    for m in re.finditer(r"pts_time:([0-9.]+)", out):
        try:
            ts = float(m.group(1))
            if ts > 0.5:
                cuts.append(ts)
        except Exception:
            pass
    # keep up to 4 evenly spread unique cuts
    uniq = []
    for c in cuts:
        if not uniq or c - uniq[-1] > 1.2:
            uniq.append(c)
    return uniq[:4]


def build_voiceover_and_subs(script: list[tuple[str, str, float]], workdir: Path,
                             scene_cuts: list[float]):
    """Returns (voiceover_wav, subs_ass, total_duration)."""
    sr = 44100
    master_pcm = bytearray()
    sub_entries: list[tuple[float, float, str, str]] = []
    cursor_frames = 0

    # Pre-generate SFX files
    sfx_cache = {}
    for kind in {"boom", "pop", "scratch", "riser", "whoosh"}:
        sfx_cache[kind] = synth_sfx(kind, workdir / f"sfx_{kind}.wav", sr)

    # Track where to put SFX (in frames)
    sfx_events: list[tuple[int, str, float]] = []

    for idx, item in enumerate(script):
        emo_name, line, pause_after = item
        emo = EMOTIONS.get(emo_name, EMOTIONS["shock"])

        mp3 = workdir / f"tts_{idx:02d}.mp3"
        wav = workdir / f"tts_{idx:02d}.wav"

        if not synth_line_expressive(line, mp3, emo):
            dur_frames = int(1.1 * sr)
            master_pcm += b"\x00\x00" * dur_frames
            cursor_frames += dur_frames + int(pause_after * sr)
            continue

        run([
            "ffmpeg", "-y", "-i", str(mp3),
            "-ar", str(sr), "-ac", "1", "-c:a", "pcm_s16le",
            str(wav),
        ], timeout=120, cwd=workdir)

        with wave.open(str(wav), "rb") as wf:
            frames = wf.readframes(wf.getnframes())
            n_frames = wf.getnframes()

        dur = n_frames / sr
        start_s = cursor_frames / sr
        end_s = start_s + dur + 0.12
        style = "Shock" if emo_name in ("shock", "hype", "punchline") else "Default"
        sub_entries.append((start_s, end_s, style, line))

        # Place SFX at start of line (slightly before voice)
        sfx_kind = emo["sfx"]
        if sfx_kind:
            sfx_events.append((max(0, cursor_frames - int(0.04 * sr)), sfx_kind, 0.28))

        master_pcm += frames
        pause_frames = int(pause_after * sr)
        master_pcm += b"\x00\x00" * pause_frames
        cursor_frames += n_frames + pause_frames

    # Tail
    tail_frames = int(0.45 * sr)
    master_pcm += b"\x00\x00" * tail_frames
    cursor_frames += tail_frames

    # Mix scene-cut extra SFX (interactive with video motion)
    total_frames = len(master_pcm) // 2
    for cut in scene_cuts:
        frame_pos = int(cut * sr)
        if 0 < frame_pos < total_frames - sr // 2:
            sfx_events.append((frame_pos, random.choice(["whoosh", "pop", "scratch"]), 0.22))

    # Mix PCM
    pcm = list(struct.unpack(f"<{total_frames}h", master_pcm))
    for frame_pos, kind, gain in sfx_events:
        with wave.open(str(sfx_cache[kind]), "rb") as wf:
            samples = struct.unpack(f"<{wf.getnframes()}h", wf.readframes(wf.getnframes()))
        for i, s in enumerate(samples):
            pos = frame_pos + i
            if pos >= total_frames:
                break
            mixed = int(pcm[pos] + s * gain)
            pcm[pos] = max(-32768, min(32767, mixed))

    master_pcm = struct.pack(f"<{total_frames}h", *pcm)
    voice_wav = workdir / "voiceover.wav"
    with wave.open(str(voice_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(master_pcm)

    subs_path = workdir / "subs.ass"
    write_ass(sub_entries, subs_path)
    total_dur = total_frames / sr
    return voice_wav, subs_path, total_dur


# --------------------------------------------------------------------------- #
# FFmpeg vertical motion render
# --------------------------------------------------------------------------- #

def render_vertical_video(input_video: Path, voice_wav: Path, subs_ass: Path,
                          total_dur: float, workdir: Path) -> Path:
    out = workdir / "output.mp4"
    filter_complex = (
        "[0:v]split=2[bgsrc][fgsrc];"
        "[bgsrc]scale=1080:1920:force_original_aspect_ratio=increase,"
        "crop=1080:1920,boxblur=20:5,eq=brightness=-0.18[bg];"
        "[fgsrc]scale=1020:-2:force_original_aspect_ratio=decrease[fg];"
        "[bg][fg]overlay=(W-w)/2:(H-h)/2-80[v1];"
        "[v1]ass=subs.ass[vout]"
    )

    run([
        "ffmpeg", "-y",
        "-stream_loop", "-1", "-i", "input.mp4",
        "-i", "voiceover.wav",
        "-filter_complex", filter_complex,
        "-map", "[vout]",
        "-map", "1:a:0",
        "-t", f"{total_dur:.3f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2",
        "-movflags", "+faststart",
        str(out),
    ], timeout=1800, cwd=workdir)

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
# Generation job
# --------------------------------------------------------------------------- #

def generate_funny_video(state: dict, target_chat: str,
                         custom_url: str | None = None, is_auto: bool = False):
    workdir = Path(tempfile.mkdtemp(prefix="funny_", dir=str(CACHE_DIR)))
    try:
        send_message(target_chat, "🎬 جارٍ تجهيز فيديو كوميدي متحرك بالدارجة المغربية...")

        clip_path = None
        clip_id = None

        if custom_url:
            log.info("downloading custom url: %s", custom_url)
            try:
                template = str(workdir / "input.%(ext)s")
                run([
                    sys.executable, "-m", "yt_dlp",
                    "-f", "b[height<=720]/b",
                    "--no-playlist", "--no-warnings",
                    "-o", template,
                    custom_url,
                ], timeout=900)
                candidates = sorted(workdir.glob("input.*"))
                if not candidates:
                    raise RuntimeError("no output file")
                clip_path = candidates[0]
                clip_id = f"url_{int(time.time())}"
            except Exception as exc:
                log.warning("custom url failed: %s", exc)
                send_message(
                    target_chat,
                    "⚠️ تعذر تنزيل الرابط (TikTok قد يحظر خوادم GitHub)، سأستخدم مقطعًا كوميديًا تلقائيًا بدلًا منه.",
                )

        if clip_path is None:
            clip_path, clip_id = pick_and_download_clip(state, workdir)

        # Normalize input to input.mp4 for ffmpeg filters
        normalized = workdir / "input.mp4"
        if clip_path.resolve() != normalized.resolve():
            run([
                "ffmpeg", "-y", "-i", str(clip_path),
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
                "-c:a", "aac", "-b:a", "128k", str(normalized),
            ], timeout=600, cwd=workdir)
            clip_path = normalized

        # 1) Detect scene cuts for reactive SFX
        scene_cuts = detect_scene_cuts(clip_path, max_dur=30.0)
        log.info("detected scene cuts: %s", scene_cuts)

        # 2) Try speech transcription -> Moroccan Darija; otherwise native Moroccan script
        script = None
        darija_text, orig_lang = transcribe_if_speech(clip_path, workdir)
        if darija_text:
            log.info("speech detected (%s) -> adapted Darija: %s", orig_lang, darija_text[:120])
            script = script_from_transcript(darija_text)
        else:
            log.info("no human speech detected -> using native Moroccan comedic script")
            used = set(state.get("used_scripts") or [])
            avail = [i for i in range(len(MA_SCRIPTS)) if i not in used]
            if not avail:
                used.clear()
                avail = list(range(len(MA_SCRIPTS)))
            idx = random.choice(avail)
            used.add(idx)
            state["used_scripts"] = sorted(used)[-100:]
            script = MA_SCRIPTS[idx]

        state["seen_clips"] = (list(state.get("seen_clips") or []) + [clip_id])[-200:]

        # 3) Build expressive voiceover + SFX + ASS
        voice_wav, subs_ass, total_dur = build_voiceover_and_subs(script, workdir, scene_cuts)

        # 4) Render vertical motion video
        out = render_vertical_video(clip_path, voice_wav, subs_ass, total_dur, workdir)
        out = shrink_if_needed(out, workdir)

        if out.stat().st_size > TG_MAX_UPLOAD:
            raise RuntimeError("حجم الفيديو النهائي يتجاوز 50MB.")

        caption = "😂 كوميديا مغربية بالدارجة | أرسل /new لفيديو جديد"
        send_video(target_chat, out, caption)
        send_message(target_chat, "✅ تم إرسال الفيديو بنجاح!")

        if is_auto:
            state["last_auto_gen"] = int(time.time())
        save_state(state)

    except Exception as exc:
        log.exception("generation failed")
        if not is_auto:
            send_message(target_chat, f"❌ فشل توليد الفيديو:\n{exc}")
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


def handle_update(update: dict, state: dict) -> bool:
    msg = update.get("message") or update.get("edited_message")
    if not msg:
        return False

    chat = msg.get("chat") or {}
    chat_id = str(chat.get("id"))
    chat_type = chat.get("type", "")
    text = (msg.get("text") or msg.get("caption") or "").strip()

    log.info("incoming chat_id=%s type=%s configured=%s text=%s",
             chat_id, chat_type, CHAT_ID, text[:60])

    if chat_id != str(CHAT_ID) and chat_type != "private":
        log.info("ignoring unauthorised chat %s", chat_id)
        return False

    if text.startswith("/ping"):
        send_message(chat_id, "pong ✅ البوت يعمل")
        return False

    if text.startswith("/start") or text.startswith("/help"):
        send_message(chat_id, HELP_TEXT)
        return False

    if text.startswith("/new"):
        generate_funny_video(state, chat_id)
        return True

    url_match = re.search(r"https?://\S+", text)
    if url_match:
        generate_funny_video(state, chat_id, custom_url=url_match.group(0))
        return True

    return False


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
    log.info("state loaded: offset=%s seen_clips=%d", offset, len(state.get("seen_clips") or []))

    triggered_in_run = False
    try:
        updates = get_updates(offset)
    except Exception as exc:
        log.warning("getUpdates failed: %s", exc)
        updates = []

    for upd in updates:
        uid = int(upd.get("update_id", 0))
        if uid not in processed:
            try:
                if handle_update(upd, state):
                    triggered_in_run = True
            except Exception:
                log.exception("error handling update %s", uid)
            processed.add(uid)

        offset = max(offset, uid + 1)
        state["offset"] = offset
        state["processed"] = sorted(processed)[-200:]
        save_state(state)

    if AUTO_GENERATE and not triggered_in_run:
        last = int(state.get("last_auto_gen") or 0)
        if time.time() - last >= AUTO_INTERVAL_HOURS * 3600:
            generate_funny_video(state, CHAT_ID, is_auto=True)

    log.info("run finished.")


if __name__ == "__main__":
    main()
