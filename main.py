# -*- coding: utf-8 -*-
import os
import re
import time
import asyncio
import subprocess
import requests
import yt_dlp
import edge_tts
from faster_whisper import WhisperModel
from deep_translator import GoogleTranslator

VOICE_NAME = "ar-SA-HamedNeural"
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
BASE_URL = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}"


def send_text(text):
    try:
        requests.post(
            f"{BASE_URL}/sendMessage",
            data={"chat_id": TELEGRAM_CHAT_ID, "text": text},
            timeout=30
        )
    except Exception as e:
        print(f"Failed to send text: {e}")


def send_video(video_path, caption):
    with open(video_path, "rb") as video_file:
        resp = requests.post(
            f"{BASE_URL}/sendVideo",
            data={
                "chat_id": TELEGRAM_CHAT_ID,
                "caption": caption[:1000],
                "supports_streaming": True
            },
            files={"video": video_file},
            timeout=180
        )
        resp.raise_for_status()


def get_pending_items():
    resp = requests.get(f"{BASE_URL}/getUpdates", params={"timeout": 10}, timeout=20)
    resp.raise_for_status()
    updates = resp.json().get("result", [])

    items = []
    max_update_id = None

    for upd in updates:
        uid = upd.get("update_id")
        if uid is not None:
            max_update_id = uid if max_update_id is None else max(max_update_id, uid)

        msg = upd.get("message") or {}
        chat_id = str(msg.get("chat", {}).get("id", ""))
        if TELEGRAM_CHAT_ID and chat_id != TELEGRAM_CHAT_ID:
            continue

        text = msg.get("text") or msg.get("caption") or ""
        urls = re.findall(r"https?://[^\s]+", text)
        for u in urls:
            items.append({"type": "url", "value": u})

        video_obj = msg.get("video") or msg.get("document")
        if video_obj:
            mime = video_obj.get("mime_type", "")
            if msg.get("video") or mime.startswith("video/"):
                items.append({"type": "file", "value": video_obj.get("file_id")})

    if max_update_id is not None:
        requests.get(f"{BASE_URL}/getUpdates", params={"offset": max_update_id + 1}, timeout=15)

    return items


def download_from_telegram(file_id, out_path):
    r = requests.get(f"{BASE_URL}/getFile", params={"file_id": file_id}, timeout=30)
    r.raise_for_status()
    file_path = r.json()["result"]["file_path"]
    dl_url = f"https://api.telegram.org/file/bot{TELEGRAM_BOT_TOKEN}/{file_path}"
    with requests.get(dl_url, stream=True, timeout=120) as stream:
        stream.raise_for_status()
        with open(out_path, "wb") as f:
            for chunk in stream.iter_content(chunk_size=65536):
                if chunk:
                    f.write(chunk)


def download_from_url(url, out_path):
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "format": "mp4/best",
        "outtmpl": out_path,
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        ydl.download([url])


def get_duration(file_path):
    cmd = [
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", file_path
    ]
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    return float(result.stdout.strip())


def format_mm_ss(seconds):
    mins = int(seconds) // 60
    secs = int(seconds) % 60
    return f"{mins:02d}:{secs:02d}"


def transcribe_and_translate(video_path, model):
    segments, _ = model.transcribe(video_path, beam_size=5, language="en")
    english_text = " ".join([seg.text.strip() for seg in segments]).strip()
    if not english_text:
        return ""
    return GoogleTranslator(source="en", target="ar").translate(english_text)


async def generate_arabic_voice(text, audio_path):
    communicate = edge_tts.Communicate(text, VOICE_NAME, rate="+6%")
    await communicate.save(audio_path)


def edit_and_merge_video(raw_video, arabic_audio, final_video):
    vid_dur = get_duration(raw_video)
    aud_dur = get_duration(arabic_audio)

    target_vid_dur = vid_dur * 0.96
    tempo = aud_dur / target_vid_dur
    tempo = max(0.85, min(1.45, tempo))

    vf_filter = (
        "setpts=0.96*PTS,"
        "crop=iw*0.94:ih*0.94:(iw-iw*0.94)/2:(ih-ih*0.94)/2,"
        "scale=1080:1920:flags=lanczos,"
        "eq=contrast=1.05:saturation=1.08:brightness=0.02"
    )
    af_filter = f"atempo={tempo:.3f}"

    cmd = [
        "ffmpeg", "-y",
        "-i", raw_video,
        "-i", arabic_audio,
        "-filter_complex", f"[0:v]{vf_filter}[v];[1:a]{af_filter}[a]",
        "-map", "[v]",
        "-map", "[a]",
        "-c:v", "libx264", "-preset", "fast", "-crf", "22",
        "-c:a", "aac", "-b:a", "192k",
        "-shortest",
        final_video
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


async def main():
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID")

    items = get_pending_items()
    if not items:
        print("No new links or videos sent to Telegram.")
        return

    count = len(items)
    # طھظ‚ط¯ظٹط± ط§ظ„ظˆظ‚طھ ط§ظ„ظ…طھظˆظ‚ط¹: ط­ظˆط§ظ„ظٹ 35 ط«ط§ظ†ظٹط© ظ„طھط­ظ…ظٹظ„ ظ†ظ…ظˆط°ط¬ ط§ظ„طµظˆطھ + 30 ط«ط§ظ†ظٹط© ظ„ظƒظ„ ظپظٹط¯ظٹظˆ
    est_seconds = 35 + (count * 30)
    est_time_str = format_mm_ss(est_seconds)

    send_text(
        f"âœ… طھظ… ط§ط³طھظ„ط§ظ… {count} ظپظٹط¯ظٹظˆ/ط±ط§ط¨ط· ط¨ظ†ط¬ط§ط­!
"
        f"âڈ³ ط§ظ†طھط¸ط± {est_time_str} ط¯ظ‚ظٹظ‚ط© طھظ‚ط±ظٹط¨ط§ظ‹ ط±ظٹط«ظ…ط§ ظٹطھظ… ط§ظ„طھظپط±ظٹط؛ ظˆط§ظ„ط¯ط¨ظ„ط¬ط© ظˆطھط¹ط¯ظٹظ„ ط§ظ„ظپظٹط¯ظٹظˆ..."
    )

    model = WhisperModel("base", device="cpu", compute_type="int8")

    for idx, item in enumerate(items, start=1):
        raw_video = f"raw_{idx}.mp4"
        arabic_audio = f"voice_{idx}.mp3"
        final_video = f"ready_{idx}.mp4"
        start_t = time.time()

        try:
            if item["type"] == "file":
                download_from_telegram(item["value"], raw_video)
            else:
                download_from_url(item["value"], raw_video)

            arabic_text = transcribe_and_translate(raw_video, model)
            if not arabic_text:
                send_text(f"âڑ ï¸ڈ ط§ظ„ظپظٹط¯ظٹظˆ ط±ظ‚ظ… ({idx}) ظ„ط§ ظٹط­طھظˆظٹ ط¹ظ„ظ‰ ظƒظ„ط§ظ… ط¥ظ†ط¬ظ„ظٹط²ظٹ ظˆط§ط¶ط­.")
                continue

            await generate_arabic_voice(arabic_text, arabic_audio)
            edit_and_merge_video(raw_video, arabic_audio, final_video)

            elapsed = format_mm_ss(time.time() - start_t)
            caption = (
                f"ًںژ¬ ط§ظ„ظپظٹط¯ظٹظˆ ط±ظ‚ظ… ({idx}/{count}) ط¬ط§ظ‡ط² ظ„ظ„ظ†ط´ط±!
"
                f"âڈ±ï¸ڈ ظ…ط¯ط© ط§ظ„ظ…ط¹ط§ظ„ط¬ط©: {elapsed}

"
                f"ًں“‌ ط§ظ„ظ†طµ ط§ظ„ط¹ط±ط¨ظٹ:
{arabic_text}"
            )
            send_video(final_video, caption)

        except Exception as e:
            send_text(f"â‌Œ طھط¹ط°ظ‘ط± ظ…ط¹ط§ظ„ط¬ط© ط§ظ„ط¹ظ†طµط± ط±ظ‚ظ… ({idx}): {str(e)[:200]}")
        finally:
            for f in [raw_video, arabic_audio, final_video]:
                if os.path.exists(f):
                    os.remove(f)


if __name__ == "__main__":
    asyncio.run(main())
