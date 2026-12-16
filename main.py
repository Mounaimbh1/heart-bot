# -*- coding: utf-8 -*-
import os
import re
import json
import asyncio
import subprocess
import requests
import yt_dlp
import edge_tts
from faster_whisper import WhisperModel
from deep_translator import GoogleTranslator

TIKTOK_USERNAME = "theinfographicsshow"
VOICE_NAME = "ar-SA-HamedNeural"
MAX_VIDEOS_PER_RUN = 1
MAX_DURATION_SECONDS = 65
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


def get_tiktok_video_ids(username):
    # ط§ظ„ط·ط±ظٹظ‚ط© 1: ط¹ط¨ط± yt-dlp ط§ظ„ظ…ط¨ط§ط´ط± ظ„طµظپط­ط© طھظٹظƒ طھظˆظƒ
    profile_url = f"https://www.tiktok.com/@{username}"
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "playlistend": 25,
    }
    ids = []
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(profile_url, download=False)
            for entry in info.get("entries", []):
                vid_id = str(entry.get("id") or "")
                dur = entry.get("duration")
                if vid_id and (dur is None or dur <= MAX_DURATION_SECONDS):
                    ids.append(vid_id)
    except Exception as e:
        print(f"yt-dlp profile fetch note: {e}")

    if ids:
        return list(dict.fromkeys(ids))

    # ط§ظ„ط·ط±ظٹظ‚ط© 2: ظ‚ط±ط§ط،ط© ظ…ط¹ط±ظپط§طھ ط§ظ„ظپظٹط¯ظٹظˆظ‡ط§طھ ظ…ظ† HTML ط§ظ„طµظپط­ط© ظ…ط¨ط§ط´ط±ط© ظƒط¨ط¯ظٹظ„ ط§ط­طھظٹط§ط·ظٹ
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept-Language": "en-US,en;q=0.9",
    }
    resp = requests.get(profile_url, headers=headers, timeout=30)
    found = re.findall(rf"/@{re.escape(username)}/video/(\d+)", resp.text)
    if not found:
        found = re.findall(r'"id":"(\d{18,20})"', resp.text)
    return list(dict.fromkeys(found))


def download_tiktok_video(username, vid_id, out_path):
    video_url = f"https://www.tiktok.com/@{username}/video/{vid_id}"
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "format": "mp4/best",
        "outtmpl": out_path,
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        ydl.download([video_url])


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
    all_ids = get_tiktok_video_ids(TIKTOK_USERNAME)
    new_ids = [vid for vid in all_ids if vid not in history]

    if not new_ids:
        print("No new TikTok videos found.")
        return

    processed_count = 0
    for vid_id in new_ids:
        if processed_count >= MAX_VIDEOS_PER_RUN:
            break

        raw_video = f"raw_{vid_id}.mp4"
        arabic_audio = f"voice_{vid_id}.mp3"
        final_video = f"ready_{vid_id}.mp4"

        try:
            print(f"Downloading TikTok video: {vid_id}")
            download_tiktok_video(TIKTOK_USERNAME, vid_id, raw_video)

            dur = get_duration(raw_video)
            if dur > MAX_DURATION_SECONDS or dur < 8:
                print(f"Skipping {vid_id}: duration {dur}s out of range")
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
            processed_count += 1
            print(f"Done: {vid_id}")

        except Exception as e:
            print(f"Error on {vid_id}: {e}")
        finally:
            for f in [raw_video, arabic_audio, final_video]:
                if os.path.exists(f):
                    os.remove(f)


if __name__ == "__main__":
    asyncio.run(main())
