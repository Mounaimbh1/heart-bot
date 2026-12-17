#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Funny Arabic Shorts Generator Bot — 100% free stack on GitHub Actions.
Workflow:
  1. Fetch a real moving funny/AI animal clip (no API key: PullPush / Reddit public JSON / yt-dlp).
  2. Pick a fresh Egyptian/Arabic comedic voiceover script (built-in bank, no paid API).
  3. Synthesize per-line voiceover with edge-tts (fallback gTTS) and measure exact timing.
  4. Build vertical 1080x1920 motion video:
       - blurred moving background (same clip)
       - centered full-motion foreground video
       - burned-in synchronized Arabic ASS subtitles (Noto Sans Arabic)
       - synthesized comedic boom SFX
  5. Send the final MP4 to Telegram (automatic or via /new / link).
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
log = logging.getLogger("funnyshorts")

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
TG_MAX_DOWNLOAD = 20 * 1024 * 1024
TG_MAX_UPLOAD = 50 * 1024 * 1024

BROWSER_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

VOICES = [
    "ar-EG-ShakirNeural",
    "ar-EG-SalmaNeural",
    "ar-SA-HamedNeural",
    "ar-SA-ZariyahNeural",
]

HELP_TEXT = (
    "🤖 بوت الفيديوهات الكوميدية التلقائي\n\n"
    "أرسل /new لتوليد فيديو كوميدي متحرك جديد فورًا.\n"
    "أو أرسل رابط فيديو (TikTok/YouTube/Reels) وسأحوّله لفيديو كوميدي عربي.\n"
    "أرسل /ping للتأكد من أن البوت يعمل."
)

# مكتبة سكربتات كوميدية عربية (مقسمة لسطور قصيرة لمزامنة الترجمة بدقة)
SCRIPTS = [
    [
        "يا جماعة الخير شوفوا الكائن ده",
        "أنا مش عارف ده كلب ولا مدير شركة",
        "بص على النظرة دي كأنه هو اللي بيدفع الإيجار",
        "لو شوفتوا في الشارع ابعدوا عنه",
        "ده شكله مش بيسامح بسرعة",
        "تابعنا عشان يوصلك كل جديد",
    ],
    [
        "اسمعوا بقى القصة من أولها",
        "صاحبنا ده قرر يفتح شركة عقارات",
        "وطبعاً مفيش حد يقدر يتفاوض معاه",
        "كل ما حد يسأل عن الإيجار يبصله بالشكل ده",
        "النتيجة إن الشقة اتباعت في ثانية",
        "شارك الفيديو لو ضحكت",
    ],
    [
        "لحظة واحدة بس",
        "هو ده بيعمل إيه في نص النهار ده",
        "أنا لو مكان اللي قدامه كنت جريت من زمان",
        "شوف العضلات دي كأنه داخل بطولة عالمية",
        "بس الحقيقة إنه بيدور على أكل",
        "كوميديا من الآخر بجد",
    ],
    [
        "حد شاف الموظف ده قبل كده",
        "ده داخل الاجتماع كأنه صاحب الشركة",
        "ولا كأنه هو اللي بيوزع الرواتب",
        "أنا متأكد إنه لو طلب زيادة هتجيبه فوراً",
        "شوفوا الثقة في النفس دي",
        "مين فيكم شبهه في الشغل",
    ],
    [
        "في موقف محرج حصل النهاردة",
        "صاحبنا ده كان ماشي في حاله",
        "وفجأة لقى الكاميرا قدامه",
        "فقرر يعمل حركة استعراضية",
        "النتيجة كانت صدمة للجميع",
        "اضحك من قلبك وشارك الفيديو",
    ],
    [
        "لو الحيوانات كان ليها اجتماعات",
        "فأكيد ده كان المدير بتاعهم",
        "شوف وقفته وقول لي مين يقدر يقف قدامه",
        "حتى الأسد نفسه هيطلب إذن قبل ما يدخل",
        "ده مش حيوان ده شخصية كرتونية حقيقية",
        "تابعنا لمزيد من المواقف المضحكة",
    ],
    [
        "مشهد لا يصدق",
        "شوفوا السرعة والحركة دي",
        "ولا كأنه بيلعب في فيلم أكشن",
        "والناس واقفة بتتفرج ومش مصدقة",
        "لو مكانه كنت وقعت من أول ثانية",
        "اكتب في التعليقات رأيك",
    ],
    [
        "فيه مثل بيقول العقل السليم",
        "بس صاحبنا ده فاهمها بطريقة تانية خالص",
        "شوف الحركات دي كأنه بيدير أوركسترا",
        "ومحدش فاهم هو عايز يوصل لإيه",
        "بس المهم إنه مبسوط وده اللي يهمنا",
        "متابعة ممتعة",
    ],
    [
        "استعدوا للمفاجأة",
        "اللي هتشوفوه دلوقتي مش طبيعي",
        "بصوا على رد الفعل ده",
        "ثانية واحدة وتلاقي الدنيا اتقلبت",
        "أنا شفت الفيديو خمس مرات ولسه بضحك",
        "شير لصاحبك اللي بيحب الكوميديا",
    ],
    [
        "في ناس بتتولد موهوبة",
        "وناس بتتعلم، وناس تانية ربنا كرمها",
        "بس ده كسر القاعدة خالص",
        "شوف الأداء والثقة دي",
        "لو شفته في الشارع هتطلب منه أوتوجراف",
        "كوميديا خفيفة تفرح القلب",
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
    """Telegram API call. Uses http_timeout to avoid clash with Telegram's 'timeout' param."""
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
                return data
        except Exception as exc:
            log.warning("bad state file: %s", exc)
    return {"offset": 0, "processed": [], "seen_clips": [], "used_scripts": []}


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
        # Pass page URL to yt-dlp fallback if needed
        return {"id": post_id, "url": raw_url, "score": score, "duration": 30.0, "ytdlp": True}

    return None


def fetch_candidates() -> list[dict]:
    headers = {"User-Agent": BROWSER_UA, "Accept": "application/json"}
    candidates: list[dict] = []
    seen_ids: set[str] = set()

    # Source 1: PullPush open Reddit archive (does not block datacenter IPs)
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

    # Source 2: Reddit public JSON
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
        unseen = candidates  # reset if all seen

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
# Voiceover + exact timing + ASS subtitles
# --------------------------------------------------------------------------- #

async def _edge_save(text: str, voice: str, out_path: Path):
    import edge_tts
    communicate = edge_tts.Communicate(text, voice, rate="+8%")
    await communicate.save(str(out_path))


def synth_line(text: str, voice: str, out_mp3: Path) -> bool:
    for attempt in range(3):
        try:
            asyncio.run(_edge_save(text, voice, out_mp3))
            if out_mp3.exists() and out_mp3.stat().st_size > 1000:
                return True
        except Exception as exc:
            log.warning("edge-tts attempt %d failed: %s", attempt + 1, exc)
            time.sleep(2 + attempt * 2)

    try:
        from gtts import gTTS
        gTTS(text=text, lang=voice[:2], slow=False).save(str(out_mp3))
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


def write_ass(lines: list[tuple[float, float, str]], path: Path):
    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Noto Sans Arabic,64,&H0000FFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,5,2,2,50,50,220,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    for start, end, text in lines:
        safe = text.replace("\n", "\\N").strip()
        ev.append(f"Dialogue: 0,{_fmt_ts(start)},{_fmt_ts(end)},Default,,0,0,0,,{{\\fad(100,100)}}{safe}")
    path.write_text(header + "\n".join(ev) + "\n", encoding="utf-8")


def _synth_boom_wav(path: Path, sample_rate: int = 44100):
    """Create a short low-frequency comedic boom SFX in pure Python."""
    n = int(0.45 * sample_rate)
    frames = bytearray()
    for i in range(n):
        t = i / sample_rate
        freq = 120 * math.exp(-t * 3.5) + 42
        env = math.exp(-t * 7.0)
        val = int(32767 * 0.65 * env * math.sin(2 * math.pi * freq * t))
        frames += struct.pack("<h", max(-32768, min(32767, val)))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(frames)


def build_voiceover_and_subs(script_lines: list[str], workdir: Path):
    """Returns (voiceover_wav, subs_ass, total_duration)."""
    sample_rate = 44100
    voice = random.choice(VOICES)
    log.info("using voice: %s", voice)

    master_pcm = bytearray()
    sub_entries: list[tuple[float, float, str]] = []
    cursor_frames = 0
    pause_frames = int(0.18 * sample_rate)

    for idx, line in enumerate(script_lines):
        mp3 = workdir / f"tts_{idx:02d}.mp3"
        wav = workdir / f"tts_{idx:02d}.wav"

        if not synth_line(line, voice, mp3):
            # fallback silence
            dur_frames = int(1.2 * sample_rate)
            master_pcm += b"\x00\x00" * dur_frames
            cursor_frames += dur_frames + pause_frames
            continue

        run([
            "ffmpeg", "-y", "-i", str(mp3),
            "-ar", str(sample_rate), "-ac", "1", "-c:a", "pcm_s16le",
            str(wav),
        ], timeout=120, cwd=workdir)

        with wave.open(str(wav), "rb") as wf:
            frames = wf.readframes(wf.getnframes())
            n_frames = wf.getnframes()

        dur = n_frames / sample_rate
        start_s = cursor_frames / sample_rate
        end_s = start_s + dur + 0.10
        sub_entries.append((start_s, end_s, line))

        master_pcm += frames
        master_pcm += b"\x00\x00" * pause_frames
        cursor_frames += n_frames + pause_frames

    # Add tail silence (0.5s)
    tail_frames = int(0.5 * sample_rate)
    master_pcm += b"\x00\x00" * tail_frames
    cursor_frames += tail_frames

    # Mix boom SFX at start
    boom = workdir / "boom.wav"
    _synth_boom_wav(boom, sample_rate)
    with wave.open(str(boom), "rb") as wf:
        boom_samples = struct.unpack(f"<{wf.getnframes()}h", wf.readframes(wf.getnframes()))

    pcm_samples = list(struct.unpack(f"<{len(master_pcm) // 2}h", master_pcm))
    for i, bs in enumerate(boom_samples[: len(pcm_samples)]):
        mixed = int(pcm_samples[i] * 0.9 + bs * 0.35)
        pcm_samples[i] = max(-32768, min(32767, mixed))
    master_pcm = struct.pack(f"<{len(pcm_samples)}h", *pcm_samples)

    voice_wav = workdir / "voiceover.wav"
    with wave.open(str(voice_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(master_pcm)

    subs_path = workdir / "subs.ass"
    write_ass(sub_entries, subs_path)

    total_dur = cursor_frames / sample_rate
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

def generate_funny_video(state: dict, target_chat: str, custom_url: str | None = None):
    workdir = Path(tempfile.mkdtemp(prefix="funny_", dir=str(CACHE_DIR)))
    try:
        send_message(target_chat, "🎬 جارٍ تجهيز فيديو كوميدي متحرك جديد...")

        if custom_url:
            log.info("downloading custom url: %s", custom_url)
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
                raise RuntimeError("تعذر تنزيل الفيديو من الرابط")
            clip_path = candidates[0]
            clip_id = f"url_{int(time.time())}"
        else:
            clip_path, clip_id = pick_and_download_clip(state, workdir)

        # اختيار سكربت غير مستخدم مؤخرًا
        used = set(state.get("used_scripts") or [])
        avail = [i for i in range(len(SCRIPTS)) if i not in used]
        if not avail:
            used.clear()
            avail = list(range(len(SCRIPTS)))
        script_idx = random.choice(avail)
        script_lines = SCRIPTS[script_idx]
        used.add(script_idx)
        state["used_scripts"] = sorted(used)[-100:]
        state["seen_clips"] = (list(state.get("seen_clips") or []) + [clip_id])[-200:]

        log.info("generating voiceover (%d lines)...", len(script_lines))
        voice_wav, subs_ass, total_dur = build_voiceover_and_subs(script_lines, workdir)

        log.info("rendering vertical motion video (%.1fs)...", total_dur)
        out = render_vertical_video(clip_path, voice_wav, subs_ass, total_dur, workdir)
        out = shrink_if_needed(out, workdir)

        if out.stat().st_size > TG_MAX_UPLOAD:
            raise RuntimeError("حجم الفيديو النهائي يتجاوز 50MB.")

        caption = "😂 فيديو كوميدي جديد | أرسل /new لآخر فيديو"
        send_video(target_chat, out, caption)
        send_message(target_chat, "✅ تم إرسال الفيديو بنجاح!")
        save_state(state)

    except Exception as exc:
        log.exception("generation failed")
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
    """Returns True if a /new or custom link generation was triggered."""
    msg = update.get("message") or update.get("edited_message")
    if not msg:
        return False

    chat = msg.get("chat") or {}
    chat_id = str(chat.get("id"))
    chat_type = chat.get("type", "")
    text = (msg.get("text") or msg.get("caption") or "").strip()

    log.info("incoming chat_id=%s type=%s configured=%s text=%s", chat_id, chat_type, CHAT_ID, text[:60])

    # السماح بالقناة/المجموعة المهيأة أو الدردشة الخاصة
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
    # إزالة أي webhook قديم حتى يعمل getUpdates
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

    # التوليد التلقائي المجدول إذا لم يتم التوليد عبر /new في نفس التشغيل
    if AUTO_GENERATE and not triggered_in_run:
        generate_funny_video(state, CHAT_ID)

    log.info("run finished.")


if __name__ == "__main__":
    main()
