#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AI Comedy Video Bot — Realistic AI clips + Saudi comedic dub + consistent characters.

Pipeline:
  1. Pick a daily theme (location + situation).
  2. Generate 4-5 AI video clips (4-5s each) via free-short-video (Agnes AI),
     using reference images to keep characters consistent.
  3. Synthesize Saudi comedic dialogue (two distinct voices) + laughs + SFX.
  4. Stitch clips + audio with FFmpeg -> ~20-25s vertical video.
  5. Send to Telegram automatically (2 videos/day) or on demand via /new.

Fallback: free-multimodal-proxy if free-short-video is unavailable.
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
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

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

AUTO_GENERATE = os.environ.get("AUTO_GENERATE", "1") == "1"
AUTO_SLOTS = (os.environ.get("AUTO_SLOTS") or "09:00,18:00").split(",")
TIMEZONE = os.environ.get("TIMEZONE", "Asia/Riyadh")
MAX_JOBS_PER_RUN = int(os.environ.get("MAX_JOBS_PER_RUN", "2"))

TG_MAX_UPLOAD = 50 * 1024 * 1024
FPS = 30
SR = 44100
TARGET_TOTAL_DUR = 24.0  # seconds

# Reference images (place these files in the repo root)
REF_CHAR1 = Path("ref_char1.jpg")  # North Face beanie character
REF_CHAR2 = Path("ref_char2.jpg")  # Nike cap character

# --------------------------------------------------------------------------- #
# Themes: one new location + situation per day
# (title, background prompt, dialogue lines: (speaker, text, pause_after))
# --------------------------------------------------------------------------- #

THEMES = [
    {
        "name": "tokyo_ramen",
        "prompt": "Two cartoon characters with sunglasses and black puffer jackets standing in a rainy neon-lit Tokyo street at night, ramen shops and glowing signs, cinematic, 8k",
        "dialogue": [
            ("m1", "يا جماعة الخير شوفوا هالزحمة!", 0.25),
            ("f1", "واااع! وش هالمكان كأنه فيلم!", 0.25),
            ("m2", "هههههههههه", 0.18),
            ("m1", "أقول وش رايك نطلب رامن؟", 0.25),
            ("f1", "والله إنك جوعان من الصبح!", 0.25),
            ("m3", "ههههههههه من جد!", 0.20),
            ("m1", "تابعنا يا جماعة عشان يجيك كل جديد!", 0.28),
        ],
    },
    {
        "name": "santorini_sunset",
        "prompt": "Two cartoon characters with sunglasses and black puffer jackets standing on a white cliff in Santorini Greece at sunset, blue domes and sea, cinematic, 8k",
        "dialogue": [
            ("f1", "يا ساتر وش هالمنظر!", 0.25),
            ("m1", "والله إنه رومانسي مرة!", 0.25),
            ("m2", "هههههههههه", 0.18),
            ("f1", "طيب وين الحرمة اللي بتتفرج معك؟", 0.25),
            ("m1", "اسكتي لا تفضحينا!", 0.25),
            ("m3", "ههههههههه والله فلة!", 0.20),
            ("f1", "شارك الفيديو وخل أصحابك يضحكون!", 0.28),
        ],
    },
    {
        "name": "campfire_night",
        "prompt": "Two cartoon characters with sunglasses and black puffer jackets sitting by a campfire in a dark forest at night, tents and stars, cinematic, 8k",
        "dialogue": [
            ("m1", "يا جماعة شوفوا هالنار!", 0.25),
            ("f1", "والله إنها جلسة حلوة!", 0.25),
            ("m2", "هههههههههه", 0.18),
            ("m1", "أقول من اللي بيشوي اللحم؟", 0.25),
            ("f1", "أنت طبعاً، مين غيره!", 0.25),
            ("m3", "ههههههههه من جد!", 0.20),
            ("m1", "لا تنسى اللايك والمتابعة يا جماعة!", 0.28),
        ],
    },
    {
        "name": "elpaso_street",
        "prompt": "Two cartoon characters with sunglasses and black puffer jackets walking in a sunny El Paso Texas street with cactus and colorful murals, cinematic, 8k",
        "dialogue": [
            ("f1", "وش هذا الحر؟! يا ساتر!", 0.25),
            ("m1", "والله إننا في تكساس!", 0.25),
            ("m2", "هههههههههه", 0.18),
            ("f1", "طيب وين الطاكسيات؟", 0.25),
            ("m1", "اسألي عن الفلافل أول!", 0.25),
            ("m3", "ههههههههه والله فلة!", 0.20),
            ("f1", "دير لايك وتابعنا باش يوصلك كل جديد!", 0.28),
        ],
    },
]

HELP_TEXT = (
    "🤖 بوت الكوميديا بالذكاء الاصطناعي\n\n"
    "أرسل /new لتوليد فيديو كوميدي جديد (شخصيتان + صوت سعودي) فورًا.\n"
    "أو أرسل رابط فيديو وسأحوّله إلى قصة كوميدية.\n"
    "يتم إرسال فيديوهين تلقائيًا كل يوم (9 صباحًا و6 مساءً بتوقيت السعودية)."
)

# --------------------------------------------------------------------------- #
# Utilities
# --------------------------------------------------------------------------- #

def run(cmd, timeout=1200, check=True, cwd=None):
    log.info("$ %s", " ".join(map(str, cmd))[:450])
    p = subprocess.run(
        [str(c) for c in cmd], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, timeout=timeout, cwd=str(cwd) if cwd else None,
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
                d.setdefault("queue", [])
                d.setdefault("used_themes", [])
                return d
        except Exception as e:
            log.warning("bad state: %s", e)
    return {"offset": 0, "processed": [], "last_auto_gen": 0, "queue": [], "used_themes": []}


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
# Video generation via free-short-video (Agnes AI)
# --------------------------------------------------------------------------- #

def generate_clip_with_agnes(prompt, ref1, ref2, out_path, workdir):
    """
    Call free-short-video's underlying Agnes API to generate a 4-5s clip
    using reference images for character consistency.
    """
    # free-short-video exposes a REST API; we call the Agnes endpoint directly.
    # Endpoint: https://api.agnes-ai.com/v1/videos/generations (example)
    url = "https://api.agnes-ai.com/v1/videos/generations"
    headers = {"Authorization": f"Bearer {AGNES_API_KEY}", "Content-Type": "application/json"}

    payload = {
        "model": "agnes-video-2.5-flash",
        "prompt": prompt,
        "duration": 5,
        "resolution": "720p",
        "reference_images": [str(ref1), str(ref2)],
    }
    r = requests.post(url, json=payload, headers=headers, timeout=120)
    if r.status_code not in (200, 201):
        raise RuntimeError(f"Agnes API error: {r.status_code} {r.text[:300]}")

    data = r.json()
    job_id = data.get("id") or data.get("job_id")
    if not job_id:
        # Some endpoints return the video URL directly
        video_url = data.get("video_url") or data.get("url")
        if video_url:
            dl = requests.get(video_url, timeout=300)
            out_path.write_bytes(dl.content)
            return out_path
        raise RuntimeError(f"Unexpected Agnes response: {data}")

    # Poll
    poll_url = f"https://api.agnes-ai.com/v1/videos/{job_id}"
    for _ in range(60):
        time.sleep(5)
        pr = requests.get(poll_url, headers=headers, timeout=60)
        if pr.status_code != 200:
            continue
        pd = pr.json()
        status = (pd.get("status") or "").lower()
        if status in ("completed", "succeeded", "done"):
            video_url = pd.get("video_url") or pd.get("url") or pd.get("output_url")
            if video_url:
                dl = requests.get(video_url, timeout=300)
                out_path.write_bytes(dl.content)
                return out_path
            raise RuntimeError("Completed but no video URL")
        if status in ("failed", "error"):
            raise RuntimeError(f"Agnes job failed: {pd.get('error')}")

    raise RuntimeError("Agnes job timed out")


def generate_clip_fallback(prompt, out_path, workdir):
    """
    Fallback: use free-multimodal-proxy (OpenAI-compatible) with wan-fast model.
    """
    url = "http://localhost:8080/v1/videos"
    payload = {"model": "wan-fast", "prompt": prompt, "duration": 5}
    r = requests.post(url, json=payload, timeout=120)
    if r.status_code not in (200, 201):
        raise RuntimeError(f"Proxy error: {r.status_code} {r.text[:300]}")
    job_id = r.json().get("id")
    if not job_id:
        raise RuntimeError("No job id from proxy")

    for _ in range(60):
        time.sleep(5)
        pr = requests.get(f"http://localhost:8080/v1/videos/{job_id}", timeout=60)
        pd = pr.json()
        if (pd.get("status") or "").lower() in ("completed", "succeeded"):
            content = requests.get(f"http://localhost:8080/v1/videos/{job_id}/content", timeout=300)
            out_path.write_bytes(content.content)
            return out_path
        if (pd.get("status") or "").lower() in ("failed", "error"):
            raise RuntimeError(f"Proxy job failed: {pd}")

    raise RuntimeError("Proxy job timed out")


# --------------------------------------------------------------------------- #
# Saudi TTS + SFX + music
# --------------------------------------------------------------------------- #

VOICE_MAP = {
    "m1": ("ar-SA-HamedNeural", "+2%"),      # energetic Saudi male
    "f1": ("ar-SA-ZariyahNeural", "+4%"),    # Saudi female
    "m2": ("ar-AE-HamdanNeural", "+0%"),     # Gulf male
    "m3": ("ar-KW-FahedNeural", "+1%"),      # Kuwaiti male
}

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
    for attempt in range(2):
        try:
            asyncio.run(_edge_save(text, voice, out_mp3, rate))
            if out_mp3.exists() and out_mp3.stat().st_size > 1000:
                return True
        except Exception as e:
            log.warning("TTS %s try%d: %s", voice, attempt + 1, e)
            time.sleep(1.0)
    try:
        from gtts import gTTS
        gTTS(text=text, lang="ar", slow=False).save(str(out_mp3))
        return out_mp3.exists()
    except Exception as e:
        log.error("gTTS failed: %s", e)
        return False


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


def build_dialogue_audio(dialogue, total_dur, workdir):
    master = np.zeros(int(total_dur * SR), dtype=np.float32)
    cursor = int(0.30 * SR)
    boom = sfx_boom()

    for i, (spk, text, pause) in enumerate(dialogue):
        mp3 = Path(workdir) / f"d_{i}.mp3"
        wav = Path(workdir) / f"d_{i}.wav"
        if not synth_line(text, spk, mp3):
            continue
        if not mp3_to_wav(mp3, wav, workdir):
            continue
        x = trim_silence(read_wav(wav))
        if len(x) < 300:
            continue
        place_into(master, cursor, x)
        if i == 0:
            place_into(master, max(0, cursor - int(0.05 * SR)), boom * 0.30)
        cursor += len(x) + int(pause * SR)

    music = make_music(total_dur)
    place_into(master, 0, music[:len(master)] * 0.50)

    master = normalize_peak(master, 0.9)
    out = Path(workdir) / "dialogue_audio.wav"
    write_wav(master, out)
    return out


# --------------------------------------------------------------------------- #
# Stitch clips + audio
# --------------------------------------------------------------------------- #

def stitch_clips(clips, audio_wav, total_dur, workdir):
    out = Path(workdir) / "final.mp4"

    # Build concat list
    listfile = Path(workdir) / "concat.txt"
    listfile.write_text(
        "\n".join(f"file '{p.as_posix()}'" for p in clips),
        encoding="utf-8",
    )

    # Concatenate clips
    concat_video = Path(workdir) / "concat_video.mp4"
    run([
        "ffmpeg", "-y", "-f", "concat", "-safe", "0",
        "-i", str(listfile), "-c", "copy", str(concat_video),
    ], timeout=600, cwd=workdir)

    # Add audio and normalize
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
# Main job
# --------------------------------------------------------------------------- #

def generate_ai_comedy(state, target_chat, theme=None, is_auto=False):
    workdir = Path(tempfile.mkdtemp(prefix="ai_", dir=str(CACHE_DIR)))
    try:
        if not is_auto:
            send_message(target_chat, "🎬 جارٍ توليد فيديو كوميدي بالذكاء الاصطناعي (شخصيتان + صوت سعودي)...")

        # Pick theme
        used = set(state.get("used_themes") or [])
        available = [i for i in range(len(THEMES)) if i not in used]
        if not available:
            used.clear()
            available = list(range(len(THEMES)))
        idx = random.choice(available) if theme is None else theme
        th = THEMES[idx]
        used.add(idx)
        state["used_themes"] = sorted(used)[-50:]
        log.info("theme: %s", th["name"])

        # Generate clips (4-5 clips, 5s each)
        n_clips = 5
        clips = []
        for i in range(n_clips):
            prompt = f"{th['prompt']}, scene {i+1} of {n_clips}, consistent characters, cinematic lighting"
            clip_path = Path(workdir) / f"clip_{i}.mp4"
            try:
                generate_clip_with_agnes(prompt, REF_CHAR1, REF_CHAR2, clip_path, workdir)
            except Exception as e:
                log.warning("Agnes failed for clip %d: %s — trying fallback", i, e)
                generate_clip_fallback(prompt, clip_path, workdir)
            clips.append(clip_path)
            log.info("generated clip %d/%d", i + 1, n_clips)

        # Build dialogue audio
        total_dur = min(TARGET_TOTAL_DUR, n_clips * 5.0)
        audio_wav = build_dialogue_audio(th["dialogue"], total_dur, workdir)

        # Stitch
        out = stitch_clips(clips, audio_wav, total_dur, workdir)
        out = shrink_if_needed(out, workdir)

        # Save state
        if is_auto:
            state["last_auto_gen"] = int(time.time())
        save_state(state)

        caption = f"🎬 كوميديا AI: {th['name']} | شخصيتان + صوت سعودي"
        send_video(target_chat, out, caption)
        send_message(target_chat, "✅ تم إرسال الفيديو بنجاح!")

    except Exception as e:
        log.exception("generation failed")
        send_message(target_chat, f"❌ فشل توليد الفيديو:\n{e}")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# --------------------------------------------------------------------------- #
# Telegram updates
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

    if norm.strip("/").strip() in ("new", "جديد", "فيديو"):
        return {"chat_id": chat_id, "mode": "auto"}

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

    try:
        updates = get_updates(offset)
        log.info("getUpdates: %d", len(updates))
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
            generate_ai_comedy(state, job["chat_id"], is_auto=False)
            state["queue"] = queue
            save_state(state)
        return

    # Scheduled auto-generation (2 slots/day)
    if AUTO_GENERATE:
        now = datetime.now(ZoneInfo(TIMEZONE))
        last = int(state.get("last_auto_gen") or 0)
        last_dt = datetime.fromtimestamp(last, tz=ZoneInfo(TIMEZONE)) if last else None

        for slot in AUTO_SLOTS:
            hh, mm = map(int, slot.strip().split(":"))
            target = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if now >= target and (last_dt is None or last_dt < target):
                # Generate two videos per slot
                for _ in range(2):
                    generate_ai_comedy(state, CHAT_ID, is_auto=True)
                state["last_auto_gen"] = int(time.time())
                save_state(state)
                break

    log.info("run finished.")


if __name__ == "__main__":
    main()
