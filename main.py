# -*- coding: utf-8 -*-
import os
import json
import asyncio
import subprocess
import requests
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


def fetch_tiktok_videos(username, count=20):
    url = "https://www.tikwm.com/api/user/posts"
    headers = {
        "User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36",
        "Accept": "application/json",
    }
    params = {"unique_id": username, "count": count, "cursor": 0}
    resp = requests.get(url, params=params, headers=headers, timeout=30)
    resp.raise_for_status()
    payload = resp.json()
    if payload.get("code") != 0:
        raise RuntimeError(f"TikWM API error: {payload.get('msg')}")
    return payload.get("data", {}).get("videos", [])


def download_file(video_url, out_path):
    headers = {
        "User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36",
        "Referer": "https://www.tikwm.com/",
    }
    with requests.get(video_url, headers=headers, stream=True, timeout=90) as r:
        r.raise_for_status()
        with open(out_path, "wb") as f:
            for chunk in r.iter_content(chunk_size=65536):
                if chunk:
                    f.write(chunk)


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
    videos = fetch_tiktok_videos(TIKTOK_USERNAME, count=25)

    selected = []
    for v in videos:
        vid_id = str(v.get("video_id") or v.get("id") or "")
        duration = int(v.get("duration") or 0)
        play_url = v.get("hdplay") or v.get("play")
        if not vid_id or vid_id in history or not play_url:
            continue
        if duration > MAX_DURATION_SECONDS or duration < 8:
            continue
        selected.append((vid_id, play_url, v.get("title", "")))
        if len(selected) >= MAX_VIDEOS_PER_RUN:
            break

    if not selected:
        print("No new TikTok videos found.")
        return

    for vid_id, play_url, orig_title in selected:
        raw_video = f"raw_{vid_id}.mp4"
        arabic_audio = f"voice_{vid_id}.mp3"
        final_video = f"ready_{vid_id}.mp4"

        try:
            print(f"Downloading TikTok video: {vid_id}")
            download_file(play_url, raw_video)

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
