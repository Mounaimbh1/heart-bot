# -*- coding: utf-8 -*-
import os
import json
import asyncio
import subprocess
import requests
import yt_dlp
import edge_tts
from faster_whisper import WhisperModel
from deep_translator import GoogleTranslator

CHANNEL_URL = "https://www.youtube.com/@TheInfographicsShow/shorts"
VOICE_NAME = "ar-SA-HamedNeural"
MAX_VIDEOS_PER_RUN = 1
MAX_DURATION_SECONDS = 62
HISTORY_FILE = "processed_videos.json"

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()


def load_history():
    if os.path.exists(HISTORY_FILE):
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return []


def save_history(history):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=2, ensure_ascii=False)


def has_cookies():
    return os.path.exists("cookies.txt") and os.path.getsize("cookies.txt") > 0


def get_base_ydl_opts():
    opts = {
        "quiet": True,
        "no_warnings": True,
        "sleep_requests": 1,
    }
    if has_cookies():
        opts["cookiefile"] = "cookies.txt"
    return opts


def get_new_short_ids(history, limit=1):
    ydl_opts = get_base_ydl_opts()
    ydl_opts.update({
        "extract_flat": True,
        "playlistend": 30,
    })
    new_ids = []
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(CHANNEL_URL, download=False)
        for entry in info.get("entries", []):
            vid_id = entry.get("id")
            duration = entry.get("duration")
            if not vid_id or vid_id in history:
                continue
            if duration is not None and duration > MAX_DURATION_SECONDS:
                continue
            new_ids.append(vid_id)
            if len(new_ids) >= limit:
                break
    return new_ids


def download_video(vid_id):
    url = f"https://www.youtube.com/shorts/{vid_id}"
    output_template = f"raw_{vid_id}.%(ext)s"
    final_raw = f"raw_{vid_id}.mp4"

    attempts = [
        {"use_cookies": True, "clients": ["web"]},
        {"use_cookies": True, "clients": ["mweb", "web"]},
        {"use_cookies": False, "clients": ["android_vr", "tv_embedded", "ios"]},
        {"use_cookies": True, "clients": None},
    ]

    last_err = None
    for cfg in attempts:
        for f in os.listdir("."):
            if f.startswith(f"raw_{vid_id}."):
                os.remove(f)

        ydl_opts = {
            "quiet": True,
            "no_warnings": True,
            "format": "bv*+ba/b",
            "outtmpl": output_template,
            "merge_output_format": "mp4",
        }
        if cfg["use_cookies"] and has_cookies():
            ydl_opts["cookiefile"] = "cookies.txt"
        if cfg["clients"]:
            ydl_opts["extractor_args"] = {"youtube": {"player_client": cfg["clients"]}}

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                ydl.download([url])
            if os.path.exists(final_raw):
                return final_raw
            for f in os.listdir("."):
                if f.startswith(f"raw_{vid_id}."):
                    os.rename(f, final_raw)
                    return final_raw
        except Exception as e:
            last_err = e
            continue

    raise last_err or RuntimeError("Failed to download video")


def get_duration(file_path):
    cmd = [
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", file_path
    ]
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    return float(result.stdout.strip())


def transcribe_and_translate(video_path):
    model = WhisperModel("base", device="cpu", compute_type="int8")
    segments, _ = model.transcribe(video_path, beam_size=5, language="en")
    english_text = " ".join([seg.text.strip() for seg in segments]).strip()
    if not english_text:
        return ""
    arabic_text = GoogleTranslator(source="en", target="ar").translate(english_text)
    return arabic_text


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


def send_to_telegram(video_path, caption):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID")
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendVideo"
    with open(video_path, "rb") as video_file:
        files = {"video": video_file}
        data = {
            "chat_id": TELEGRAM_CHAT_ID,
            "caption": caption[:1000],
            "supports_streaming": True
        }
        response = requests.post(url, data=data, files=files, timeout=180)
        response.raise_for_status()


async def main():
    history = load_history()
    new_ids = get_new_short_ids(history, limit=MAX_VIDEOS_PER_RUN)

    if not new_ids:
        print("No new shorts found.")
        return

    for vid_id in new_ids:
        raw_video = f"raw_{vid_id}.mp4"
        arabic_audio = f"voice_{vid_id}.mp3"
        final_video = f"ready_{vid_id}.mp4"

        try:
            print(f"Downloading: {vid_id}")
            download_video(vid_id)

            if get_duration(raw_video) > MAX_DURATION_SECONDS:
                print(f"Skipping {vid_id}: duration exceeds 62s")
                history.append(vid_id)
                save_history(history)
                continue

            print("Transcribing and translating...")
            arabic_text = transcribe_and_translate(raw_video)
            if not arabic_text:
                print(f"Skipping {vid_id}: no speech detected")
                history.append(vid_id)
                save_history(history)
                continue

            print("Generating Arabic voice...")
            await generate_arabic_voice(arabic_text, arabic_audio)

            print("Editing video and removing copyright fingerprint...")
            edit_and_merge_video(raw_video, arabic_audio, final_video)

            print("Sending to Telegram...")
            caption = f"ًںژ¬ ظپظٹط¯ظٹظˆ ظ…ط¯ط¨ظ„ط¬ ط¬ط§ظ‡ط² ظ„ظ„ظ†ط´ط±\n\nًں“‌ ط§ظ„ظ†طµ ط§ظ„ط¹ط±ط¨ظٹ:\n{arabic_text}"
            send_to_telegram(final_video, caption)

            history.append(vid_id)
            save_history(history)
            print(f"Done: {vid_id}")

        finally:
            for f in [raw_video, arabic_audio, final_video]:
                if os.path.exists(f):
                    os.remove(f)


if __name__ == "__main__":
    asyncio.run(main())
