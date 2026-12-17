#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Clean Original Audio + Arabic Synced Subtitles Bot (100% free).

- Keeps original audio; removes noise only (afftdn + EQ + compression + loudnorm).
- NO black bars, NO watermark, NO on-screen names.
- Filters Whisper hallucinations (music/animal clips).
- Forces Arabic-only subtitles (never shows English).
- Accepts multiple links via persistent queue in bot_state.json.
"""

from __future__ import annotations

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
log = logging.getLogger("clean_subs_bot")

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

AUTO_GENERATE = os.environ.get("AUTO_GENERATE", "1") == "1"
AUTO_INTERVAL_HOURS = float(os.environ.get("AUTO_INTERVAL_HOURS", "6"))
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "small")
MAX_JOBS_PER_RUN = int(os.environ.get("MAX_JOBS_PER_RUN", "2"))

MAX_DURATION = 90.0
TG_MAX_UPLOAD = 50 * 1024 * 1024

BROWSER_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

HELP_TEXT = (
    "🤖 بوت التنظيف والترجمة العربية\n\n"
    "أرسل /new (أو new/ أو جديد) لتوليد فيديو منسق تلقائيًا.\n"
    "أو أرسل رابط فيديو (TikTok / YouTube / Reels) وسأضيف ترجمة عربية واضحة "
    "مع تنظيف الصوت وإزالة الضوضاء.\n"
    "أرسل /ping للتأكد من أن البوت يعمل."
)

HALLUCINATION_PHRASES = (
    "was state property",
    "thank you for watching",
    "thanks for watching",
    "please subscribe",
    "like and subscribe",
    "see you next time",
    "subtitles by",
    "transcription by",
    "amara.org",
    "subscribe to my channel",
    "bye bye",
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
        raise RuntimeError(
            f"Telegram {method} failed ({data.get('error_code')}): {data.get('description')}"
        )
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
                data.setdefault("queue", [])
                return data
        except Exception as exc:
            log.warning("bad state file: %s", exc)
    return {
        "offset": 0,
        "processed": [],
        "seen_clips": [],
        "last_auto_gen": 0,
        "queue": [],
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


def has_audio_stream(path: Path) -> bool:
    out = run(
        ["ffprobe", "-v", "error", "-select_streams", "a",
         "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)],
        timeout=60,
        check=False,
    )
    return "audio" in out.lower()


def has_arabic(text: str) -> bool:
    return bool(re.search(r"[\u0600-\u06FF]", text or ""))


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
# Free clip sources
# --------------------------------------------------------------------------- #

SUBREDDITS = [
    "AnimalsBeingDerps",
    "AnimalsBeingJerks",
    "funny",
    "ContagiousLaughter",
    "Unexpected",
    "aww",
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
                    for ch in r.json().get("data", {}).get("children", []):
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
        raise RuntimeError("لم يتم العثور على مقاطع من المصادر المجانية.")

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

    for p in sorted(workdir.glob("custom_input.*")):
        if p.suffix.lower() in (".mp4", ".mkv", ".webm", ".mov", ".m4v"):
            return p
    raise RuntimeError("تعذر استخراج الفيديو من الرابط")


# --------------------------------------------------------------------------- #
# Strict Arabic translation
# --------------------------------------------------------------------------- #

def translate_to_arabic_strict(text: str, src_lang: str) -> str:
    text = (text or "").strip()
    if not text:
        return ""
    if has_arabic(text):
        return text

    src = (src_lang or "auto").lower()
    if src in ("ar",):
        return text if has_arabic(text) else ""

    # 1) Direct Google Translate gtx endpoint (works from GitHub Actions usually)
    try:
        r = requests.get(
            "https://translate.googleapis.com/translate_a/single",
            params={"client": "gtx", "sl": src, "tl": "ar", "dt": "t", "q": text},
            headers={"User-Agent": BROWSER_UA},
            timeout=15,
        )
        if r.status_code == 200:
            data = r.json()
            translated = "".join(
                part[0] for part in data[0] if part and isinstance(part[0], str)
            ).strip()
            if has_arabic(translated):
                return translated
    except Exception as exc:
        log.warning("gtx translate failed: %s", exc)

    # 2) deep-translator Google
    try:
        from deep_translator import GoogleTranslator
        lang_map = {"zh": "zh-CN", "iw": "he", "jw": "jv"}
        src_code = lang_map.get(src, src)
        res = GoogleTranslator(source=src_code, target="ar").translate(text)
        if res and has_arabic(res):
            return res.strip()
    except Exception as exc:
        log.warning("deep-translator Google failed: %s", exc)

    # 3) MyMemory
    try:
        from deep_translator import MyMemoryTranslator
        lang_map = {"zh": "zh-CN", "iw": "he", "jw": "jv"}
        src_code = lang_map.get(src, src)
        res = MyMemoryTranslator(source=src_code, target="ar").translate(text)
        if res and has_arabic(res):
            return res.strip()
    except Exception as exc:
        log.warning("MyMemory failed: %s", exc)

    # Never return English/non-Arabic
    return ""


# --------------------------------------------------------------------------- #
# Build Arabic walking subtitles (filter hallucinations)
# --------------------------------------------------------------------------- #

def is_hallucination(seg, text: str) -> bool:
    try:
        no_speech = float(getattr(seg, "no_speech_prob", 0.0) or 0.0)
        avg_logprob = float(getattr(seg, "avg_logprob", 0.0) or 0.0)
    except Exception:
        no_speech, avg_logprob = 0.0, 0.0

    if no_speech > 0.6:
        return True
    if avg_logprob < -1.0:
        return True

    low = (text or "").strip().lower()
    if not low:
        return True
    for phrase in HALLUCINATION_PHRASES:
        if phrase in low:
            return True
    if re.fullmatch(r"[\.\,\-\!\?\s]+", low):
        return True
    return False


def build_walking_subtitles(video: Path, workdir: Path, duration: float):
    try:
        wav16k = workdir / "audio16k.wav"
        run([
            "ffmpeg", "-y", "-i", str(video),
            "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
            "-t", f"{duration:.2f}",
            str(wav16k),
        ], timeout=300, cwd=workdir)

        from faster_whisper import WhisperModel
        model = WhisperModel(
            WHISPER_MODEL,
            device="cpu",
            compute_type="int8",
            download_root=str(CACHE_DIR / "whisper"),
        )

        kwargs = dict(
            beam_size=1,
            condition_on_previous_text=False,
            vad_filter=True,
            word_timestamps=True,
        )
        try:
            seg_iter, info = model.transcribe(str(wav16k), **kwargs)
        except Exception:
            kwargs.pop("vad_filter")
            seg_iter, info = model.transcribe(str(wav16k), **kwargs)

        src_lang = (getattr(info, "language", None) or "en").lower()
        entries: list[tuple[float, float, str]] = []

        for seg in seg_iter:
            seg_text = (seg.text or "").strip()
            if not seg_text:
                continue
            if is_hallucination(seg, seg_text):
                log.info("skip hallucination segment: %s", seg_text[:60])
                continue

            s_start = max(0.0, float(seg.start))
            s_end = min(duration, float(seg.end))
            if s_end - s_start < 0.25:
                continue

            words = []
            if getattr(seg, "words", None):
                for w in seg.words:
                    wt = (w.word or "").strip()
                    if wt:
                        words.append((wt, float(w.start), float(w.end)))

            ar_text = translate_to_arabic_strict(seg_text, src_lang)
            if not ar_text or not has_arabic(ar_text):
                log.info("no arabic translation, skip: %s", seg_text[:60])
                continue

            if words:
                groups = [words[i:i + 3] for i in range(0, len(words), 3)]
            else:
                groups = []

            ar_words = ar_text.split()
            if not ar_words:
                continue

            n_chunks = max(1, len(groups) if groups else max(1, len(ar_words) // 3))
            if len(ar_words) < n_chunks:
                n_chunks = max(1, len(ar_words))

            chunks = []
            base = len(ar_words) // n_chunks
            rem = len(ar_words) % n_chunks
            idx = 0
            for ci in range(n_chunks):
                size = base + (1 if ci < rem else 0)
                if size > 0:
                    chunks.append(" ".join(ar_words[idx:idx + size]))
                    idx += size

            for ci, chunk in enumerate(chunks):
                if groups and ci < len(groups):
                    c_start = max(0.0, groups[ci][0][1])
                    c_end = min(duration, groups[ci][-1][2] + 0.08)
                else:
                    total = s_end - s_start
                    c_start = s_start + (total * ci / len(chunks))
                    c_end = s_start + (total * (ci + 1) / len(chunks))
                if c_end - c_start < 0.15:
                    c_end = min(duration, c_start + 0.35)
                entries.append((c_start, c_end, chunk))

        entries.sort(key=lambda x: x[0])
        cleaned = []
        for st, en, tx in entries:
            if cleaned and st < cleaned[-1][1] + 0.02:
                st = cleaned[-1][1] + 0.02
            if en > st + 0.1:
                cleaned.append((st, en, tx))
        return cleaned, src_lang
    except Exception as exc:
        log.warning("subtitle build failed: %s", exc)
        return [], ""


# --------------------------------------------------------------------------- #
# ASS subtitles: Arabic only, NO black bar, NO watermark
# --------------------------------------------------------------------------- #

def _fmt_ts(seconds: float) -> str:
    cs = int(round(max(seconds, 0) * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _escape_ass(text: str) -> str:
    return text.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", "\\N").strip()


def write_ass(entries, path: Path):
    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Sub,Noto Sans Arabic,78,&H0000FFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,6,2,2,60,60,300,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = []
    for st, en, text in entries:
        safe = _escape_ass(text)
        anim = r"{\fad(50,50)\fscx106\fscy106\t(0,70,\fscx100\fscy100)}"
        events.append(
            f"Dialogue: 0,{_fmt_ts(st)},{_fmt_ts(en)},Sub,,0,0,0,,{anim}{safe}"
        )

    path.write_text(header + "\n".join(events) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------- #
# Final render: denoise + burn Arabic subs ONLY (NO drawbox, NO watermark)
# --------------------------------------------------------------------------- #

def render_final(input_video: Path, subs_ass: Path, duration: float, workdir: Path) -> Path:
    out = workdir / "output.mp4"
    has_audio = has_audio_stream(input_video)

    # Vertical video + blurred moving background + moving foreground + ASS subtitles
    # NO drawbox (no black bars), NO watermark
    video_fc = (
        "[0:v]split=2[bgsrc][fgsrc];"
        "[bgsrc]scale=1080:1920:force_original_aspect_ratio=increase,"
        "crop=1080:1920,boxblur=20:5,eq=brightness=-0.18[bg];"
        "[fgsrc]scale=1020:-2:force_original_aspect_ratio=decrease[fg];"
        "[bg][fg]overlay=(W-w)/2:(H-h)/2-40[v1];"
        "[v1]ass=subs.ass[vout]"
    )

    if has_audio:
        audio_fc = (
            "[0:a]afftdn=nf=-25,"
            "highpass=f=75,"
            "lowpass=f=12000,"
            "acompressor=threshold=-18dB:ratio=2.2:attack=15:release=150:makeup=1.5,"
            "loudnorm=I=-14:TP=-1.5:LRA=11[aout]"
        )
        fc = f"{video_fc};{audio_fc}"
        cmd = [
            "ffmpeg", "-y",
            "-i", str(input_video),
            "-filter_complex", fc,
            "-map", "[vout]",
            "-map", "[aout]",
            "-t", f"{duration:.3f}",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
            "-movflags", "+faststart",
            str(out),
        ]
    else:
        cmd = [
            "ffmpeg", "-y",
            "-i", str(input_video),
            "-f", "lavfi", "-t", f"{duration:.3f}", "-i", "anullsrc=r=44100:cl=stereo",
            "-filter_complex", video_fc,
            "-map", "[vout]",
            "-map", "1:a",
            "-t", f"{duration:.3f}",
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
# Main job
# --------------------------------------------------------------------------- #

def generate_video(state: dict, target_chat: str,
                   custom_url: str | None = None, is_auto: bool = False):
    workdir = Path(tempfile.mkdtemp(prefix="clean_", dir=str(CACHE_DIR)))
    try:
        if not is_auto:
            send_message(target_chat, "✅ وصلني طلبك! جارٍ تنظيف الصوت وإضافة الترجمة العربية...")

        clip_path = None
        clip_id = None

        if custom_url:
            log.info("downloading custom url: %s", custom_url)
            try:
                clip_path = download_custom_url(custom_url, workdir)
                clip_id = f"url_{int(time.time())}"
            except Exception as exc:
                log.warning("custom url failed: %s", exc)
                send_message(target_chat, f"⚠️ تعذر تنزيل الرابط: {exc}\nسأستخدم مقطعًا تلقائيًا.")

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

        dur = probe_duration(clip_path, cwd=workdir)
        if dur < 1.5:
            raise RuntimeError("مدة الفيديو قصيرة جدًا.")

        if dur > MAX_DURATION:
            dur = MAX_DURATION
            trimmed = workdir / "trimmed.mp4"
            run(["ffmpeg", "-y", "-i", str(clip_path), "-t", f"{dur:.2f}", "-c", "copy", str(trimmed)],
                timeout=300, cwd=workdir, check=False)
            if trimmed.exists():
                clip_path = trimmed

        entries, src_lang = build_walking_subtitles(clip_path, workdir, dur)
        log.info("subtitle chunks: %d (lang=%s)", len(entries), src_lang)

        if not entries:
            # Arabic-only fallback when clip has no speech or only hallucinations
            entries = [(0.3, min(max(dur - 0.2, 1.5), 3.2), "شاهد حتى النهاية 🔥")]

        subs_ass = workdir / "subs.ass"
        write_ass(entries, subs_ass)

        out = render_final(clip_path, subs_ass, dur, workdir)
        out = shrink_if_needed(out, workdir)

        if out.stat().st_size > TG_MAX_UPLOAD:
            raise RuntimeError("حجم الفيديو النهائي يتجاوز 50MB.")

        state["seen_clips"] = (list(state.get("seen_clips") or []) + [clip_id])[-200:]
        if is_auto:
            state["last_auto_gen"] = int(time.time())
        save_state(state)

        caption = "🎬 فيديو بترجمة عربية واضحة وتنظيف للصوت"
        send_video(target_chat, out, caption)
        send_message(target_chat, "✅ تم إرسال الفيديو بنجاح!")

    except Exception as exc:
        log.exception("generation failed")
        send_message(target_chat, f"❌ فشل تجهيز الفيديو:\n{exc}")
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

    clean_cmd = norm.strip("/").strip()
    if clean_cmd in ("new", "جديد", "فيديو"):
        return {"chat_id": chat_id, "custom_url": None}

    url_match = re.search(r"https?://\S+", text)
    if url_match:
        return {"chat_id": chat_id, "custom_url": url_match.group(0)}

    return None


# --------------------------------------------------------------------------- #
# Entrypoint with persistent queue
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
    queue = list(state.get("queue") or [])
    log.info("state: offset=%s queue=%d seen_clips=%d",
             offset, len(queue), len(state.get("seen_clips") or []))

    try:
        updates = get_updates(offset)
        log.info("getUpdates returned %d update(s)", len(updates))
    except Exception as exc:
        log.error("getUpdates failed: %s", exc)
        if "409" in str(exc) or "Conflict" in str(exc):
            send_message(
                CHAT_ID,
                "⚠️ تعارض 409: يوجد Workflow قديم يعمل بنفس التوكن. احذفه من .github/workflows.",
            )
        else:
            send_message(CHAT_ID, f"⚠️ خطأ في getUpdates: {exc}")
        updates = []

    new_jobs = 0
    for upd in updates:
        uid = int(upd.get("update_id", 0))
        if uid not in processed:
            try:
                job = handle_update(upd, state)
                if job:
                    queue.append(job)
                    new_jobs += 1
            except Exception:
                log.exception("error handling update %s", uid)
            processed.add(uid)

        offset = max(offset, uid + 1)
        state["offset"] = offset
        state["processed"] = sorted(processed)[-200:]
        state["queue"] = queue
        save_state(state)

    if new_jobs:
        log.info("added %d new job(s) to queue (total=%d)", new_jobs, len(queue))

    if queue:
        todo = min(len(queue), MAX_JOBS_PER_RUN)
        send_message(CHAT_ID, f"📋 يوجد {len(queue)} طلب في الانتظار. جارٍ معالجة {todo} الآن...")

        for _ in range(todo):
            job = queue.pop(0)
            state["queue"] = queue
            save_state(state)
            generate_video(
                state,
                job["chat_id"],
                custom_url=job.get("custom_url"),
                is_auto=False,
            )
            state["queue"] = queue
            save_state(state)

        if queue:
            send_message(
                CHAT_ID,
                f"⏳ بقي {len(queue)} طلب في الطابور، سيتم معالجتها في الدورة القادمة (~5 دقائق).",
            )
        return

    if AUTO_GENERATE:
        last = int(state.get("last_auto_gen") or 0)
        if time.time() - last >= AUTO_INTERVAL_HOURS * 3600:
            generate_video(state, CHAT_ID, is_auto=True)

    log.info("run finished.")


if __name__ == "__main__":
    main()
