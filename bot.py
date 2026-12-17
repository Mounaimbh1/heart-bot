#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Telegram auto-dubbing bot — 100% free stack.
Stack: faster-whisper (ASR) + deep-translator (MT) + edge-tts (TTS) + ffmpeg (mux).

Required env:
    TELEGRAM_BOT_TOKEN
    TELEGRAM_CHAT_ID      -> القناة/الشات الوحيد المسموح له
Optional env:
    TARGET_LANG           (default: ar)
    WHISPER_MODEL         (default: small)
    TTS_VOICE             (default: voice mapped from TARGET_LANG)
    MAX_DURATION          (default: 600 seconds)
    STATE_FILE            (default: bot_state.json)
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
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
log = logging.getLogger("dubbot")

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

WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "small")
TARGET_LANG = os.environ.get("TARGET_LANG", "ar").lower()
TTS_VOICE = os.environ.get("TTS_VOICE", "").strip()
MAX_DURATION = int(os.environ.get("MAX_DURATION", "600"))

TG_MAX_DOWNLOAD = 20 * 1024 * 1024   # Telegram Bot API getFile limit
TG_MAX_UPLOAD = 50 * 1024 * 1024     # Telegram Bot API sendVideo limit
MAX_SEGMENTS = 400

VOICES = {
    "ar": "ar-EG-ShakirNeural",
    "en": "en-US-GuyNeural",
    "fr": "fr-FR-HenriNeural",
    "es": "es-ES-AlvaroNeural",
    "de": "de-DE-ConradNeural",
    "tr": "tr-TR-AhmetNeural",
    "ru": "ru-RU-DmitryNeural",
    "hi": "hi-IN-MadhurNeural",
    "id": "id-ID-ArdiNeural",
    "pt": "pt-BR-AntonioNeural",
    "it": "it-IT-DiegoNeural",
    "ja": "ja-JP-KeitaNeural",
    "ko": "ko-KR-InJoonNeural",
    "zh": "zh-CN-YunxiNeural",
}

LANG_MAP = {
    "zh": "zh-CN",
    "iw": "he",
    "jw": "jv",
}

ISO639 = {
    "ar": "ara", "en": "eng", "fr": "fra", "es": "spa", "de": "deu",
    "tr": "tur", "ru": "rus", "hi": "hin", "id": "ind", "pt": "por",
    "it": "ita", "ja": "jpn", "ko": "kor", "zh": "zho",
}

HELP_TEXT = (
    "🤖 بوت الدبلجة التلقائية\n\n"
    "أرسل مقطع فيديو (حتى 20MB) أو رابط فيديو، وسأعيده مدبلجًا.\n\n"
    "اختيار اللغة: أضف تعليقًا مثل: ar / en / fr / tr\n"
    "الأوامر: /help /ping"
)

# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def run(cmd, timeout: int = 1800, check: bool = True) -> str:
    """Run a subprocess and return stdout+stderr."""
    log.info("$ %s", " ".join(map(str, cmd))[:600])
    proc = subprocess.run(
        [str(c) for c in cmd],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=timeout,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(f"command failed ({proc.returncode}): {proc.stdout[-2000:]}")
    return proc.stdout or ""


def tg(method: str, timeout: int = 60, **params):
    """Call a Telegram Bot API method."""
    resp = requests.post(f"{API}/{method}", json=params, timeout=timeout)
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


class Status:
    """A single message that gets edited to show progress."""

    def __init__(self, chat_id: str, text: str):
        self.chat_id = chat_id
        self.msg_id = None
        try:
            res = tg("sendMessage", chat_id=chat_id, text=text)
            self.msg_id = res.get("message_id")
        except Exception as exc:
            log.warning("cannot send status: %s", exc)

    def update(self, text: str):
        if not self.msg_id:
            return
        try:
            tg("editMessageText", chat_id=self.chat_id, message_id=self.msg_id, text=text[:4000])
        except Exception as exc:
            log.debug("editMessageText: %s", exc)


def load_state() -> dict:
    if STATE_PATH.exists():
        try:
            data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("offset", 0)
                data.setdefault("processed", [])
                return data
        except Exception as exc:
            log.warning("bad state file: %s", exc)
    return {"offset": 0, "processed": []}


def save_state(state: dict):
    try:
        tmp = STATE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(STATE_PATH)
    except Exception as exc:
        log.warning("cannot save state: %s", exc)


def probe_duration(path: Path) -> float:
    out = run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(path)],
        timeout=120,
        check=False,
    )
    try:
        return float(out.strip().splitlines()[-1])
    except Exception:
        return 0.0


# --------------------------------------------------------------------------- #
# Telegram I/O
# --------------------------------------------------------------------------- #

def get_updates(offset: int):
    params = {"timeout": 0, "limit": 100, "allowed_updates": ["message"]}
    if offset:
        params["offset"] = offset
    return tg("getUpdates", timeout=30, **params) or []


def download_telegram_file(file_id: str, dest: Path) -> Path:
    info = tg("getFile", file_id=file_id)
    size = int(info.get("file_size") or 0)
    if size > TG_MAX_DOWNLOAD:
        raise RuntimeError(
            f"حجم الملف {size/1e6:.1f}MB يتجاوز حد Telegram للتنزيل (20MB)."
        )
    url = f"{FILE_API}/{info['file_path']}"
    with requests.get(url, stream=True, timeout=600) as resp:
        resp.raise_for_status()
        with open(dest, "wb") as fh:
            for chunk in resp.iter_content(chunk_size=1 << 20):
                if chunk:
                    fh.write(chunk)
    return dest


def download_url(url: str, dest: Path, max_duration: int) -> Path:
    """Download a video from a URL with yt-dlp."""
    template = str(dest.parent / (dest.stem + ".%(ext)s"))
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "-f", "bv*[height<=720][ext=mp4]+ba[ext=m4a]/b[height<=720]/b",
        "--merge-output-format", "mp4",
        "--no-playlist",
        "--no-warnings",
        "--match-filter", f"duration <= {max_duration}",
        "-o", template,
        url,
    ]
    run(cmd, timeout=2400)
    for candidate in sorted(dest.parent.glob(dest.stem + ".*")):
        if candidate.suffix.lower() in (".mp4", ".mkv", ".webm", ".mov", ".m4v"):
            return candidate
    raise RuntimeError("yt-dlp did not produce an output file")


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
# Speech recognition
# --------------------------------------------------------------------------- #

def transcribe(wav: Path):
    from faster_whisper import WhisperModel

    model = WhisperModel(
        WHISPER_MODEL,
        device="cpu",
        compute_type="int8",
        download_root=str(CACHE_DIR / "whisper"),
    )

    kwargs = dict(beam_size=1, condition_on_previous_text=False, vad_filter=True)
    try:
        seg_iter, info = model.transcribe(str(wav), **kwargs)
    except Exception as exc:
        log.warning("VAD unavailable (%s) — retrying without VAD", exc)
        kwargs.pop("vad_filter")
        seg_iter, info = model.transcribe(str(wav), **kwargs)

    segments = []
    for s in seg_iter:
        text = (s.text or "").strip()
        if text:
            segments.append({"start": float(s.start), "end": float(s.end), "text": text})

    language = (getattr(info, "language", None) or "en").lower()
    return segments, language


def merge_segments(segments, min_dur: float = 1.0, max_dur: float = 12.0):
    """Merge very short fragments so translation & TTS stay natural."""
    merged = []
    for seg in segments:
        if merged:
            prev = merged[-1]
            prev_dur = prev["end"] - prev["start"]
            too_short = prev_dur < min_dur or len(prev["text"].split()) < 3
            fits = (seg["end"] - prev["start"]) <= max_dur
            if too_short and fits:
                prev["end"] = seg["end"]
                prev["text"] = f'{prev["text"]} {seg["text"]}'.strip()
                continue
        merged.append(dict(seg))
    return merged


# --------------------------------------------------------------------------- #
# Translation (free, no API key)
# --------------------------------------------------------------------------- #

def _chunk_text(text: str, limit: int = 4000):
    if len(text) <= limit:
        return [text]
    parts, buf = [], ""
    for sentence in re.split(r"(?<=[.!?؟。！？\n])", text):
        if len(buf) + len(sentence) > limit and buf:
            parts.append(buf)
            buf = sentence
        else:
            buf += sentence
    if buf.strip():
        parts.append(buf)
    return parts


def _translate_chunk(chunk: str, src: str, tgt: str) -> str:
    from deep_translator import GoogleTranslator, MyMemoryTranslator

    src_code = LANG_MAP.get(src, src)
    tgt_code = LANG_MAP.get(tgt, tgt)

    # 1) Google (free endpoint via deep-translator)
    for attempt in range(3):
        try:
            return GoogleTranslator(source=src_code or "auto", target=tgt_code).translate(chunk)
        except Exception as exc:
            log.warning("Google translate attempt %d failed: %s", attempt + 1, exc)
            time.sleep(2 + attempt * 3)

    # 2) MyMemory fallback (500 chars per request)
    try:
        pieces = [chunk[i:i + 450] for i in range(0, len(chunk), 450)]
        out = [
            MyMemoryTranslator(source=src_code or "en", target=tgt_code).translate(p)
            for p in pieces
        ]
        return " ".join(out)
    except Exception as exc:
        log.error("All translators failed: %s", exc)

    return chunk


def translate_text(text: str, src: str, tgt: str) -> str:
    text = (text or "").strip()
    if not text or src == tgt:
        return text
    return " ".join(_translate_chunk(c, src, tgt) for c in _chunk_text(text))


# --------------------------------------------------------------------------- #
# TTS (edge-tts free, gTTS fallback)
# --------------------------------------------------------------------------- #

async def _edge_save(text: str, voice: str, out_path: Path):
    import edge_tts
    communicate = edge_tts.Communicate(text, voice, rate="+0%")
    await communicate.save(str(out_path))


def tts_to_file(text: str, voice: str, out_path: Path, retries: int = 3) -> bool:
    text = (text or "").strip()
    if not text:
        return False

    for attempt in range(retries):
        try:
            asyncio.run(_edge_save(text, voice, out_path))
            if out_path.exists() and out_path.stat().st_size > 1000:
                return True
        except Exception as exc:
            log.warning("edge-tts attempt %d failed: %s", attempt + 1, exc)
            time.sleep(3 + attempt * 3)

    # Fallback: gTTS
    try:
        from gtts import gTTS
        gTTS(text=text, lang=voice[:2], slow=False).save(str(out_path))
        return out_path.exists()
    except Exception as exc:
        log.error("TTS completely failed: %s", exc)
        return False


def _atempo_chain(tempo: float):
    """Build a chain of atempo filters (each in the 0.5–2.0 range)."""
    filters = []
    while tempo > 2.0:
        filters.append("atempo=2.0")
        tempo /= 2.0
    if tempo < 0.5:
        filters.append(f"atempo={max(tempo, 0.5):.4f}")
    elif abs(tempo - 1.0) > 1e-3:
        filters.append(f"atempo={tempo:.4f}")
    return filters


def make_silence(duration: float, out_wav: Path):
    run([
        "ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
        "-t", f"{max(duration, 0.01):.3f}",
        "-c:a", "pcm_s16le", "-ar", "44100", "-ac", "1", str(out_wav),
    ], timeout=120)


def render_segment(text: str, out_wav: Path, window: float, tts_mp3: Path, voice: str) -> bool:
    """Synthesize `text` and fit it exactly into `window` seconds."""
    if window <= 0.05 or not tts_to_file(text, voice, tts_mp3):
        return False

    spoken = probe_duration(tts_mp3)
    if spoken <= 0.01:
        return False

    tempo = 1.0
    if spoken > window:
        tempo = min(spoken / window, 3.0)

    filters = _atempo_chain(tempo)
    filters.append("apad")
    filters.append(f"atrim=0:{window:.3f}")
    filters.append("afade=t=in:st=0:d=0.01")
    if window > 0.15:
        filters.append(f"afade=t=out:st={window - 0.05:.3f}:d=0.05")

    try:
        run([
            "ffmpeg", "-y", "-i", str(tts_mp3),
            "-af", ",".join(filters),
            "-ar", "44100", "-ac", "1", "-c:a", "pcm_s16le",
            str(out_wav),
        ], timeout=300)
        return out_wav.exists()
    except Exception as exc:
        log.error("render_segment failed: %s", exc)
        return False


def build_dub_audio(segments, total_duration: float, voice: str, workdir: Path) -> Path:
    """Assemble a dubbed track perfectly aligned with the original timeline."""
    parts = []
    cursor = 0.0

    for i, seg in enumerate(segments[:MAX_SEGMENTS]):
        start = max(seg["start"], cursor)
        end = min(seg["end"], total_duration)
        if end - start < 0.15:
            continue

        if start > cursor + 0.02:
            gap = workdir / f"gap_{i:04d}.wav"
            make_silence(start - cursor, gap)
            parts.append(gap)

        seg_wav = workdir / f"seg_{i:04d}.wav"
        ok = render_segment(
            seg["text"], seg_wav, end - start,
            workdir / f"tts_{i:04d}.mp3", voice,
        )
        if ok:
            parts.append(seg_wav)
        else:
            gap = workdir / f"gap_{i:04d}.wav"
            make_silence(end - start, gap)
            parts.append(gap)

        cursor = end

    if total_duration > cursor + 0.02:
        tail = workdir / "gap_tail.wav"
        make_silence(total_duration - cursor, tail)
        parts.append(tail)

    if not parts:
        silent = workdir / "dub.wav"
        make_silence(total_duration, silent)
        return silent

    listfile = workdir / "concat.txt"
    listfile.write_text(
        "\n".join(f"file '{p.as_posix()}'" for p in parts),
        encoding="utf-8",
    )

    dub = workdir / "dub.wav"
    run([
        "ffmpeg", "-y", "-f", "concat", "-safe", "0",
        "-i", str(listfile),
        "-ar", "44100", "-ac", "1", "-c:a", "pcm_s16le",
        str(dub),
    ], timeout=600)
    return dub


# --------------------------------------------------------------------------- #
# Subtitle + mux
# --------------------------------------------------------------------------- #

def _fmt_ts(seconds: float) -> str:
    ms = int(round(max(seconds, 0) * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_srt(segments, path: Path):
    lines = []
    for idx, seg in enumerate(segments, start=1):
        lines.append(str(idx))
        lines.append(f"{_fmt_ts(seg['start'])} --> {_fmt_ts(seg['end'])}")
        lines.append(seg["text"].strip())
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def mux_video(video: Path, audio: Path, srt: Path | None, out: Path, tgt_lang: str):
    base = ["ffmpeg", "-y", "-i", str(video), "-i", str(audio)]
    if srt and srt.exists():
        base += ["-i", str(srt)]
        maps = ["-map", "0:v:0", "-map", "1:a:0", "-map", "2:s:0"]
    else:
        maps = ["-map", "0:v:0", "-map", "1:a:0"]

    tail = ["-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2", "-movflags", "+faststart"]
    if srt and srt.exists():
        tail += ["-c:s", "mov_text", "-metadata:s:s:0", f"language={ISO639.get(tgt_lang, 'und')}"]

    try:
        run(base + maps + ["-c:v", "copy"] + tail + [str(out)], timeout=1800)
    except Exception as exc:
        log.warning("stream-copy mux failed (%s) — re-encoding video", exc)
        run(
            base + maps + ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23"] + tail + [str(out)],
            timeout=2400,
        )


def shrink_video(src: Path, dst: Path) -> Path:
    """Re-encode down until the file fits Telegram's 50MB upload limit."""
    for crf, height in ((28, 720), (32, 540), (36, 480)):
        try:
            run([
                "ffmpeg", "-y", "-i", str(src),
                "-vf", f"scale=-2:{height}",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf),
                "-c:a", "copy", "-movflags", "+faststart",
                str(dst),
            ], timeout=1800)
        except Exception:
            continue
        if dst.exists() and dst.stat().st_size <= TG_MAX_UPLOAD:
            return dst
    return dst


# --------------------------------------------------------------------------- #
# Pipeline
# --------------------------------------------------------------------------- #

def detect_target_lang(text: str, default: str) -> str:
    if not text:
        return default
    t = text.strip().lower()

    m = re.fullmatch(r"(?:lang[:=]\s*|to\s+|->\s*)?([a-z]{2})(?:-[a-z]{2})?", t)
    if m and m.group(1) in VOICES:
        return m.group(1)

    m = re.search(r"(?:lang[:=]\s*|to\s+)([a-z]{2})\b", t)
    if m and m.group(1) in VOICES:
        return m.group(1)

    return default


def process_video(src: Path, tgt_lang: str, status: "Status") -> Path:
    work = src.parent

    duration = probe_duration(src)
    if duration <= 1:
        raise RuntimeError("لا يمكن قراءة مدة الفيديو.")
    if duration > MAX_DURATION:
        raise RuntimeError(
            f"مدة الفيديو {duration/60:.1f} دقيقة تتجاوز الحد ({MAX_DURATION/60:.0f} دقيقة)."
        )

    status.update(f"🎧 استخراج الصوت... ({duration:.0f} ثانية)")
    wav16k = work / "audio16k.wav"
    run([
        "ffmpeg", "-y", "-i", str(src),
        "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
        str(wav16k),
    ])

    status.update("📝 التعرّف على الكلام (Whisper)...")
    segments, src_lang = transcribe(wav16k)
    if not segments:
        raise RuntimeError("لم يتم العثور على كلام في المقطع.")
    segments = merge_segments(segments)
    log.info("transcribed %d segments, lang=%s", len(segments), src_lang)

    if src_lang == tgt_lang:
        raise RuntimeError("لغة الفيديو مطابقة للغة الهدف — لا حاجة للدبلجة.")

    status.update(f"🌐 الترجمة من {src_lang} إلى {tgt_lang}...")
    for seg in segments:
        seg["text"] = translate_text(seg["text"], src_lang, tgt_lang)

    status.update("🔊 توليد الصوت المدبلج...")
    voice = TTS_VOICE if (TTS_VOICE and tgt_lang == TARGET_LANG) else VOICES.get(tgt_lang, "en-US-GuyNeural")
    dub = build_dub_audio(segments, duration, voice, work)

    status.update("🎬 الدمج النهائي مع الفيديو...")
    srt = work / "subs.srt"
    write_srt(segments, srt)

    out = work / "dubbed.mp4"
    mux_video(src, dub, srt, out, tgt_lang)
    if not out.exists() or out.stat().st_size < 1000:
        raise RuntimeError("فشل إنتاج الفيديو النهائي.")

    return out


def handle_update(update: dict):
    msg = update.get("message") or update.get("edited_message")
    if not msg:
        return

    chat = msg.get("chat") or {}
    chat_id = str(chat.get("id"))
    if chat_id != str(CHAT_ID):
        log.info("ignoring chat %s (not authorised)", chat_id)
        return

    text = (msg.get("text") or msg.get("caption") or "").strip()

    if text.startswith("/start") or text.startswith("/help"):
        send_message(chat_id, HELP_TEXT)
        return
    if text.startswith("/ping"):
        send_message(chat_id, "pong ✅")
        return

    media = None
    for key in ("video", "video_note", "animation", "audio", "voice", "document"):
        if key in msg:
            obj = msg[key]
            if key == "document":
                mime = (obj.get("mime_type") or "")
                if not mime.startswith("video/"):
                    continue
            media = (key, obj)
            break

    url_match = re.search(r"https?://\S+", text)
    url = url_match.group(0) if url_match else None

    if not media and not url:
        send_message(chat_id, "أرسل مقطع فيديو (≤ 20MB) أو رابط فيديو مع تعليق يحدد اللغة الهدف.")
        return

    tgt_lang = detect_target_lang(text, TARGET_LANG)
    workdir = Path(tempfile.mkdtemp(prefix="dub_", dir=str(CACHE_DIR)))
    status = None

    try:
        if media:
            kind, obj = media
            size = int(obj.get("file_size") or 0)
            if size and size > TG_MAX_DOWNLOAD:
                send_message(
                    chat_id,
                    f"⚠️ حجم الفيديو {size/1e6:.1f}MB يتجاوز حد Telegram للتنزيل (20MB).\n"
                    "أرسل رابطًا بدلًا من الملف.",
                )
                return
            status = Status(chat_id, "📥 جارٍ تنزيل الفيديو من Telegram...")
            src = workdir / "input.mp4"
            download_telegram_file(obj["file_id"], src)
        else:
            status = Status(chat_id, "📥 جارٍ تنزيل الفيديو من الرابط...")
            src = workdir / "input.mp4"
            src = download_url(url, src, MAX_DURATION)

        out = process_video(src, tgt_lang, status)

        if out.stat().st_size > TG_MAX_UPLOAD:
            status.update("🗜️ ضغط الفيديو ليتناسب مع حد Telegram...")
            out = shrink_video(out, workdir / "dubbed_small.mp4")

        if out.stat().st_size > TG_MAX_UPLOAD:
            send_message(
                chat_id,
                f"⚠️ الفيديو النهائي {out.stat().st_size/1e6:.1f}MB أكبر من حد الإرسال (50MB).",
            )
            return

        status.update("📤 جارٍ رفع الفيديو المدبلج...")
        send_video(chat_id, out, f"✅ تمّت الدبلجة إلى اللغة: {tgt_lang}")
        if status:
            status.update("✅ تمّت الدبلجة بنجاح.")

    except Exception as exc:
        log.exception("job failed")
        send_message(chat_id, f"❌ فشلت الدبلجة:\n{exc}")
        if status:
            status.update("❌ فشلت العملية.")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# --------------------------------------------------------------------------- #
# Entrypoint
# --------------------------------------------------------------------------- #

def main():
    state = load_state()
    offset = int(state.get("offset") or 0)
    processed = set(state.get("processed") or [])

    updates = get_updates(offset)
    if not updates:
        log.info("no new updates (offset=%s)", offset)
        return

    log.info("received %d update(s)", len(updates))

    for upd in updates:
        update_id = int(upd.get("update_id", 0))
        if update_id in processed:
            log.info("skipping already-processed update %s", update_id)
        else:
            try:
                handle_update(upd)
            except Exception:
                log.exception("unhandled error in update %s", update_id)

        processed.add(update_id)
        offset = max(offset, update_id + 1)

        state["offset"] = offset
        state["processed"] = sorted(processed)[-200:]
        save_state(state)

    log.info("done. next offset=%s", offset)


if __name__ == "__main__":
    main()
