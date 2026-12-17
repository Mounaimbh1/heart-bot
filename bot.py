#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Realistic Moroccan Darija Dubbing Bot (100% free on GitHub Actions).

Key behavior:
- NO on-screen text/subtitles/names at all.
- Keeps original video music/SFX/tone as a ducked background bed under the dub.
- If original video has speech: transcribe with faster-whisper, adapt to Moroccan
  Darija, synthesize human-like Moroccan voice, and align each line EXACTLY to
  the original segment start/end using atempo + trim/pad for true sync.
- If original video has no speech: generate a scene-timed Moroccan Darija comedic
  dub calibrated to clip duration and scene cuts so nothing is too fast or slow.
- Natural prosody with ar-MA-JamalNeural / ar-MA-MounaNeural (+ fallbacks), mild
  emotion adjustments, no robotic pitch jumps.
- Supports YT_COOKIE for TikTok/YouTube downloading.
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
log = logging.getLogger("darija_dub")

BOT_TOKEN = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
CHAT_ID = (os.environ.get("TELEGRAM_CHAT_ID") or "").strip()

if not BOT_TOKEN or not CHAT_ID:
    log.error("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are required.")
    sys.exit(1)

API = f"https://api.telegram.org/bot{BOT_TOKEN}"
YT_COOKIE = (os.environ.get("YT_COOKIE") or "").strip()

STATE_PATH = Path(os.environ.get("STATE_FILE", "bot_state.json"))
CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "dubbot"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

AUTO_GENERATE = os.environ.get("AUTO_GENERATE", "1") == "1"
AUTO_INTERVAL_HOURS = float(os.environ.get("AUTO_INTERVAL_HOURS", "6"))
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "tiny")

TG_MAX_UPLOAD = 50 * 1024 * 1024

BROWSER_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# --------------------------------------------------------------------------- #
# Moroccan voices (human-like, natural prosody)
# --------------------------------------------------------------------------- #

MA_MALE = "ar-MA-JamalNeural"
MA_FEMALE = "ar-MA-MounaNeural"
MA_FALLBACKS = ["ar-DZ-IsmaelNeural", "ar-TN-HediNeural", "ar-EG-ShakirNeural"]

# Mild emotion adjustments (kept subtle so voice stays human, not robotic)
EMO = {
    "neutral":   {"rate": 0.0, "pitch": 0.0, "vol": 0.0},
    "excited":   {"rate": 5.0, "pitch": 2.0, "vol": 6.0},
    "suspense":  {"rate": -3.0, "pitch": -1.0, "vol": 2.0},
    "laugh":     {"rate": 4.0, "pitch": 1.5, "vol": 5.0},
    "sarcastic": {"rate": 0.0, "pitch": -1.0, "vol": 3.0},
}

# --------------------------------------------------------------------------- #
# Moroccan Darija adaptation rules
# --------------------------------------------------------------------------- #

DARIJA_RULES = [
    (r"\bماذا\b", "أشنو"), (r"\bلماذا\b", "علاش"), (r"\bكيف\b", "كيفاش"),
    (r"\bأين\b", "فين"), (r"\bمتى\b", "فوقاش"), (r"\bهذا\b", "هاد"),
    (r"\bهذه\b", "هادي"), (r"\bهؤلاء\b", "هاد الناس"), (r"\bذلك\b", "ديك"),
    (r"\bالذي\b", "اللي"), (r"\bالتي\b", "اللي"), (r"\bالذين\b", "اللي"),
    (r"\bالآن\b", "دابا"), (r"\bجدا\b", "بزاف"), (r"\bكثيرا\b", "بزاف"),
    (r"\bسوف\b", "غادي"), (r"\bليس\b", "ماشي"), (r"\bيوجد\b", "كاين"),
    (r"\bإنه\b", "راه"), (r"\bإنها\b", "راه"), (r"\bحقا\b", "بصح"),
    (r"\bحسنا\b", "واخا"), (r"\bطيب\b", "صافي"), (r"\bربما\b", "واقيلا"),
    (r"\bدائما\b", "ديما"), (r"\bفقط\b", "غير"), (r"\bأيضا\b", "تاني"),
    (r"\bسيارة\b", "طوموبيل"), (r"\bنقود\b", "دراهم"), (r"\bأموال\b", "دراهم"),
    (r"\bطعام\b", "ماكلة"), (r"\bعمل\b", "خدمة"), (r"\bصديق\b", "أ صاحبي"),
    (r"\bرجل\b", "راجل"), (r"\bامرأة\b", "مرا"), (r"\bممتاز\b", "زوين بزاف"),
    (r"\bلا أصدق\b", "ما كنصدقش"), (r"\bيا إلهي\b", "يا لطيف"),
    (r"\bيا ربي\b", "يا لطيف"), (r"\bماذا يفعل\b", "أشنو كيدير"),
    (r"\bما هذا\b", "أشنو هادا"), (r"\bمن هذا\b", "شكون هادا"),
    (r"\bشكرا\b", "شكرا بزاف"), (r"\bكثير\b", "بزاف"), (r"\bقليل\b", "شوية"),
    (r"\bسريع\b", "دغيا"), (r"\bبطيء\b", "بشوية"), (r"\bجميل\b", "زوين"),
    (r"\bكبيره\b", "كبير"), (r"\bصغير\b", "صغير"), (r"\bقوي\b", "قوي"),
    (r"\bأنا\b", "أنا"), (r"\bأنت\b", "نتا"), (r"\bنحن\b", "حنا"),
    (r"\bهم\b", "هوما"), (r"\bكان\b", "كان"), (r"\bيكون\b", "كيكون"),
    (r"\bيفعل\b", "كيدير"), (r"\bيعمل\b", "كيخدم"), (r"\bيذهب\b", "كيمشي"),
    (r"\bيجيء\b", "كيجي"), (r"\bيرى\b", "كيشوف"), (r"\bيقول\b", "كيڭول"),
    (r"\bيأكل\b", "كياكل"), (r"\bيشرب\b", "كيشرب"), (r"\bينام\b", "كينعس"),
    (r"\bيضحك\b", "كيضحك"), (r"\bكثير من\b", "بزاف ديال"),
    (r"\bالآن\b", "دابا"), (r"\bهنا\b", "هنا"), (r"\bهناك\b", "تما"),
]

# Scene-reactive Moroccan Darija lines for non-speech clips
REACTION_LINES = [
    "شوف شوف شوف! أشنو هادا؟!",
    "واااع! راه كيدير حاجة خطيرة!",
    "والله غير مهلول هاد الكائن!",
    "راه كيبان بحال شي بطل عالمي!",
    "أ صاحبي شوف هاد الحركة!",
    "أولالا! عمرنا شفنا هاد الشي!",
    "هههههههههه والله غير مضحك!",
    "شوف النظرة اللي كيعطينا!",
    "واقيلا هادا غادي يدير شي حاجة كبيرة!",
    "صافي ضحكتيني من القلب!",
    "منقربوش ليه أحسن أ جماعة!",
    "شوف السرعة والثقة فالنفس!",
    "راه مولد بالذكاء الاصطناعي وباين عليه!",
    "هاد الوحش ماشي كيسامح بسرعة!",
    "تابعنا باش يوصلك كل شي مضحك!",
]

HELP_TEXT = (
    "🤖 بوت الدبلجة المغربية الحقيقية\n\n"
    "أرسل /new لتوليد فيديو مدبلج بالدارجة المغربية فورًا.\n"
    "أو أرسل رابط فيديو (TikTok/YouTube/Reels) وسأدبلجه بالدارجة.\n"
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


def has_audio_stream(path: Path) -> bool:
    out = run(
        ["ffprobe", "-v", "error", "-select_streams", "a",
         "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)],
        timeout=60,
        check=False,
    )
    return "audio" in out.lower()


def prepare_yt_cookies(workdir: Path) -> Path | None:
    if not YT_COOKIE:
        return None
    cookie_file = workdir / "cookies.txt"
    try:
        if YT_COOKIE.startswith("# Netscape") or "\t" in YT_COOKIE:
            cookie_file.write_text(YT_COOKIE, encoding="utf-8")
        else:
            # Convert raw "k=v; k2=v2" cookie string to Netscape format
            lines = ["# Netscape HTTP Cookie File"]
            expiry = str(int(time.time()) + 86400 * 30)
            for part in YT_COOKIE.split(";"):
                part = part.strip()
                if "=" not in part:
                    continue
                k, v = part.split("=", 1)
                for domain in (".youtube.com", ".tiktok.com"):
                    lines.append(f"{domain}\tTRUE\t/\tFALSE\t{expiry}\t{k.strip()}\t{v.strip()}")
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
        "--geo-bypass",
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
# Speech transcription + translation/adaptation to Moroccan Darija
# --------------------------------------------------------------------------- #

def transcribe_segments(video: Path, workdir: Path):
    """Returns (segments_list, detected_lang). Each segment: dict(start,end,text)."""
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


def adapt_to_moroccan_darija(text: str) -> str:
    out = (text or "").strip()
    if not out:
        return out
    for pat, rep in DARIJA_RULES:
        out = re.sub(pat, rep, out)
    # Remove excessive punctuation/quotes
    out = re.sub(r"[\"«»“”]", "", out).strip()
    if not out:
        return out
    # Add natural Moroccan conversational touches if missing
    moroccan_markers = ("واش", "أشنو", "علاش", "كيفاش", "دابا", "بزاف", "غادي",
                        "راه", "ماشي", "واخا", "صافي", "واقيلا", "شوف", "أ صاحبي")
    if not any(m in out for m in moroccan_markers):
        if out.endswith("؟") or out.endswith("?"):
            out = "واش " + out
        else:
            out = "شوف أ صاحبي، " + out
    return out


# --------------------------------------------------------------------------- #
# Human-like TTS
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
    if any(k in t for k in ("ههه", "هاها")):
        return "laugh"
    if any(k in t for k in ("واا", "أوو", "أولالا", "يا لطيف", "واع")) or t.count("!") >= 2:
        return "excited"
    if "..." in t:
        return "suspense"
    if any(k in t for k in ("واش", "شكون", "علاش")) or "؟" in t:
        return "sarcastic"
    return "neutral"


def synth_tts(text: str, out_mp3: Path, voice_hint: int = 0) -> bool:
    emo_name = infer_emotion(text)
    emo = EMO.get(emo_name, EMO["neutral"])

    base_rate = 1.0 + emo["rate"] / 100.0
    base_pitch = emo["pitch"]
    base_vol = emo["vol"]

    primary = MA_MALE if voice_hint % 2 == 0 else MA_FEMALE
    voices = [primary, MA_FEMALE if primary == MA_MALE else MA_MALE] + MA_FALLBACKS

    rate_s = f"{base_rate * 100 - 100:+.0f}%"
    pitch_s = f"{base_pitch:+.0f}Hz"
    vol_s = f"{base_vol:+.0f}%"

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


# --------------------------------------------------------------------------- #
# Fit TTS audio to exact target window (sync!)
# --------------------------------------------------------------------------- #

def fit_audio_to_window(src_wav: Path, dst_wav: Path, target_dur: float, cwd: Path):
    """
    Adjust src_wav duration to target_dur naturally:
    - If too long: speed up via atempo (up to 1.35x), then trim gently if needed.
    - If too short: keep natural speed, pad silence at the end.
    """
    src_dur = probe_duration(src_wav, cwd=cwd)
    if src_dur <= 0.05:
        # silent fallback
        run([
            "ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
            "-t", f"{max(target_dur, 0.1):.3f}",
            "-c:a", "pcm_s16le", "-ar", "44100", "-ac", "1", str(dst_wav),
        ], timeout=120, cwd=cwd)
        return

    tempo = 1.0
    if src_dur > target_dur * 1.03:
        tempo = min(src_dur / target_dur, 1.35)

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


# --------------------------------------------------------------------------- #
# Scene cut detection
# --------------------------------------------------------------------------- #

def detect_scene_cuts(video: Path, max_dur: float = 60.0) -> list[float]:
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
# Build synchronized dubbed audio (speech mode vs reaction mode)
# --------------------------------------------------------------------------- #

def build_dub_audio(video: Path, clip_dur: float, segments: list[dict],
                    workdir: Path) -> tuple[Path, float]:
    """
    Returns (dub_voice_wav, total_dur).
    - If original speech segments exist: dub each segment in its exact window.
    - Otherwise: build short scene-timed Moroccan reaction lines fitting clip_dur.
    """
    sr = 44100
    timed_clips: list[tuple[float, Path]] = []

    if segments:
        log.info("Speech mode: dubbing %d original segments with exact timestamps", len(segments))
        for idx, seg in enumerate(segments[:30]):
            start = max(0.0, seg["start"])
            end = min(clip_dur, seg["end"])
            window = end - start
            if window < 0.35:
                continue

            raw_text = seg["text"]
            # Adapt/translate to Darija
            if seg.get("lang") and seg["lang"] != "ar":
                raw_text = translate_to_arabic(raw_text, seg["lang"])
            darija = adapt_to_moroccan_darija(raw_text)
            if not darija:
                continue

            mp3 = workdir / f"seg_{idx:02d}.mp3"
            raw_wav = workdir / f"seg_{idx:02d}_raw.wav"
            fit_wav = workdir / f"seg_{idx:02d}_fit.wav"

            if not synth_tts(darija, mp3, voice_hint=idx):
                continue

            run([
                "ffmpeg", "-y", "-i", str(mp3),
                "-ar", str(sr), "-ac", "1", "-c:a", "pcm_s16le",
                str(raw_wav),
            ], timeout=120, cwd=workdir, check=False)

            # Trim leading/trailing silence before fitting
            pcm = trim_silence_pcm(wav_to_pcm(raw_wav))
            if len(pcm) > 400:
                with wave.open(str(raw_wav), "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(sr)
                    wf.writeframes(pcm.tobytes())

            fit_audio_to_window(raw_wav, fit_wav, window, workdir)
            timed_clips.append((start, fit_wav))

        total_dur = clip_dur

    else:
        log.info("Reaction mode: no speech detected -> generating scene-timed Moroccan dub")
        cuts = detect_scene_cuts(video, max_dur=clip_dur)
        log.info("scene cuts: %s", cuts)

        # Choose number of lines based on clip duration (~1 line per 3-4.5s)
        if clip_dur <= 7:
            n_lines = 2
        elif clip_dur <= 14:
            n_lines = 3
        elif clip_dur <= 24:
            n_lines = 4
        elif clip_dur <= 36:
            n_lines = 5
        else:
            n_lines = 6

        # Space lines across duration
        if cuts:
            anchors = [0.25]
            for c in cuts:
                if 0.6 < c < clip_dur - 0.8:
                    anchors.append(c)
            # Fill up to n_lines evenly if not enough cuts
            step = clip_dur / (n_lines + 0.5)
            while len(anchors) < n_lines:
                anchors.append(min(clip_dur - 1.0, anchors[-1] + step))
            anchors = sorted(anchors)[:n_lines]
        else:
            slot = clip_dur / n_lines
            anchors = [i * slot + 0.2 for i in range(n_lines)]

        # Choose lines short enough to fit slots naturally
        shuffled = REACTION_LINES[:]
        random.shuffle(shuffled)
        chosen = shuffled[:n_lines]

        for idx, (start_t, line) in enumerate(zip(anchors, chosen)):
            next_start = anchors[idx + 1] if idx + 1 < len(anchors) else clip_dur
            window = max(0.7, min(next_start - start_t - 0.08, 4.2))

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

            # Fit to its natural spoken length if <= window, or compress gently to window
            spoken_dur = probe_duration(raw_wav, cwd=workdir)
            if spoken_dur <= window:
                # Keep natural speed; pad to window only slightly or leave natural
                fit_audio_to_window(raw_wav, fit_wav, spoken_dur + 0.05, workdir)
            else:
                fit_audio_to_window(raw_wav, fit_wav, window, workdir)

            timed_clips.append((start_t, fit_wav))

        total_dur = clip_dur

    # Mix all timed clips into a single continuous WAV of length clip_dur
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
    filters.append(f"{mix_chain},apad,atrim=0:{clip_dur:.3f}[outv]")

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
# Final render: vertical moving video + dub + original music/tone bed
# --------------------------------------------------------------------------- #

def render_final_video(input_video: Path, dub_wav: Path, total_dur: float,
                       workdir: Path) -> Path:
    out = workdir / "output.mp4"
    has_orig_audio = has_audio_stream(input_video)

    # Video filter: vertical 9:16 with blurred moving background + moving foreground (NO text!)
    video_fc = (
        "[0:v]split=2[bgsrc][fgsrc];"
        "[bgsrc]scale=1080:1920:force_original_aspect_ratio=increase,"
        "crop=1080:1920,boxblur=20:5,eq=brightness=-0.16[bg];"
        "[fgsrc]scale=1020:-2:force_original_aspect_ratio=decrease[fg];"
        "[bg][fg]overlay=(W-w)/2:(H-h)/2-60[vout]"
    )

    cmd = [
        "ffmpeg", "-y",
        "-stream_loop", "-1", "-i", str(input_video),
        "-i", str(dub_wav),
    ]

    if has_orig_audio:
        # Keep original video's music/tone/SFX as a soft ducked bed under the dub
        cmd += ["-i", str(input_video)]
        audio_fc = (
            "[2:a]volume=0.16,highpass=f=90,lowpass=f=9000[origbed];"
            "[1:a]volume=1.0[dub];"
            "[dub][origbed]amix=inputs=2:duration=longest:normalize=0,"
            "highpass=f=65,"
            "equalizer=f=240:t=q:w=1.0:g=1.2,"
            "acompressor=threshold=-18dB:ratio=2.5:attack=15:release=150:makeup=2,"
            "loudnorm=I=-14:TP=-1.5:LRA=11[outa]"
        )
        cmd += [
            "-filter_complex", f"{video_fc};{audio_fc}",
            "-map", "[vout]",
            "-map", "[outa]",
        ]
    else:
        audio_fc = (
            "[1:a]highpass=f=65,"
            "equalizer=f=240:t=q:w=1.0:g=1.2,"
            "acompressor=threshold=-18dB:ratio=2.5:attack=15:release=150:makeup=2,"
            "loudnorm=I=-14:TP=-1.5:LRA=11[outa]"
        )
        cmd += [
            "-filter_complex", f"{video_fc};{audio_fc}",
            "-map", "[vout]",
            "-map", "[outa]",
        ]

    cmd += [
        "-t", f"{total_dur:.3f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
        "-movflags", "+faststart",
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
        send_message(target_chat, "🎬 جارٍ تجهيز الدبلجة المغربية...")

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
                    "⚠️ تعذر تنزيل الرابط مباشرة، سأستخدم مقطعًا تلقائيًا بدلًا منه.",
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

        # Limit to reasonable length
        if clip_dur > 90:
            clip_dur = 90.0
            trimmed = workdir / "trimmed.mp4"
            run(["ffmpeg", "-y", "-i", str(clip_path), "-t", "90", "-c", "copy", str(trimmed)],
                timeout=300, cwd=workdir, check=False)
            if trimmed.exists():
                clip_path = trimmed

        # Transcribe original speech (if any)
        segments, src_lang = transcribe_segments(clip_path, workdir)
        for seg in segments:
            seg["lang"] = src_lang
        log.info("detected %d speech segments (lang=%s)", len(segments), src_lang)

        # Build synchronized dub audio
        dub_wav, total_dur = build_dub_audio(clip_path, clip_dur, segments, workdir)

        # Final video with original tone/music bed + dub, NO text on screen
        out = render_final_video(clip_path, dub_wav, total_dur, workdir)
        out = shrink_if_needed(out, workdir)

        if out.stat().st_size > TG_MAX_UPLOAD:
            raise RuntimeError("حجم الفيديو النهائي يتجاوز 50MB.")

        state["seen_clips"] = (list(state.get("seen_clips") or []) + [clip_id])[-200:]
        if is_auto:
            state["last_auto_gen"] = int(time.time())
        save_state(state)

        caption = "🎙️ دبلجة مغربية بالدارجة | أرسل /new لفيديو جديد"
        send_video(target_chat, out, caption)
        send_message(target_chat, "✅ تم إرسال الفيديو المدبلج بنجاح!")

    except Exception as exc:
        log.exception("generation failed")
        if not is_auto:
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

    log.info("incoming chat_id=%s type=%s configured=%s text=%s",
             chat_id, chat_type, CHAT_ID, text[:60])

    if chat_id != str(CHAT_ID) and chat_type != "private":
        log.info("ignoring unauthorised chat %s", chat_id)
        return None

    if text.startswith("/ping"):
        send_message(chat_id, "pong ✅ البوت يعمل")
        return None

    if text.startswith("/start") or text.startswith("/help"):
        send_message(chat_id, HELP_TEXT)
        return None

    if text.startswith("/new"):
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
    log.info("state loaded: offset=%s seen_clips=%d", offset, len(state.get("seen_clips") or []))

    pending_jobs = []
    try:
        updates = get_updates(offset)
    except Exception as exc:
        log.warning("getUpdates failed: %s", exc)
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
