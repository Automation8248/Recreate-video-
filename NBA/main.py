import os
import json
import random
import shutil
import subprocess
from datetime import datetime, timedelta, timezone

# Paths (script NBA folder ke andar se run hogi)
VIDEO_DIR = "video"
MUSIC_DIR = "music"
HISTORY_FILE = "history.json"
TEMP_OUTPUT_DIR = "temp_output"
TARGET_CLONE_DIR = "target_repo_temp"

# Environment Variables
GH_TOKEN = os.environ.get("GH_TOKEN")
TARGET_REPO = os.environ.get("TARGET_REPO", "Automation8248/Postza")
TARGET_FOLDER = os.environ.get("TARGET_FOLDER", "NBA_Shorts/Videos")

VALID_VIDEO_EXTS = (".mp4", ".mov", ".mkv", ".webm")
VALID_AUDIO_EXTS = (".mp3", ".wav", ".m4a", ".aac", ".ogg")
CLEANUP_DAYS = 7


def load_history():
    if not os.path.exists(HISTORY_FILE):
        return {}
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_history(data):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def get_random_music():
    if not os.path.exists(MUSIC_DIR):
        raise FileNotFoundError(f"Music folder nahi mila: {MUSIC_DIR}")
    music_files = [
        f for f in os.listdir(MUSIC_DIR)
        if f.lower().endswith(VALID_AUDIO_EXTS) and os.path.isfile(os.path.join(MUSIC_DIR, f))
    ]
    if not music_files:
        raise FileNotFoundError(f"{MUSIC_DIR} folder mein koi music file nahi hai.")
    return os.path.join(MUSIC_DIR, random.choice(music_files))


def process_video(input_path, music_path, output_path):
    """
    Copyright-safe tweaks:
    - Video: 5% zoom-crop, 1.04x speed, color grading, 9:16 blur background
    - Audio: 1.04x tempo match, subtle EQ, 80% original + 20% random music
    - Metadata: Completely stripped (-map_metadata -1)
    """
    filter_complex = (
        "[0:v]setpts=0.9615*PTS,crop=iw*0.95:ih*0.95,scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=20:5[bg];"
        "[0:v]setpts=0.9615*PTS,crop=iw*0.95:ih*0.95,scale=1080:-2:force_original_aspect_ratio=decrease,eq=contrast=1.06:saturation=1.10:brightness=0.02[fg];"
        "[bg][fg]overlay=(W-w)/2:(H-h)/2[vout];"
        "[0:a]atempo=1.04,highpass=f=60,volume=0.8[a0];"
        "[1:a]volume=0.2[a1];"
        "[a0][a1]amix=inputs=2:duration=first:normalize=0[aout]"
    )

    cmd = [
        "ffmpeg", "-y",
        "-i", input_path,
        "-stream_loop", "-1",
        "-i", music_path,
        "-filter_complex", filter_complex,
        "-map", "[vout]",
        "-map", "[aout]",
        "-map_metadata", "-1",
        "-c:v", "libx264",
        "-preset", "fast",
        "-crf", "23",
        "-c:a", "aac",
        "-b:a", "128k",
        "-movflags", "+faststart",
        output_path,
    ]
    subprocess.run(cmd, check=True)


def push_to_target_repo(edited_file_path, new_filename):
    """Edited video ko Automation8248/Postza ke NBA_Shorts/Videos folder mein push karega"""
    if not GH_TOKEN:
        raise ValueError("GH_TOKEN secret set nahi hai.")

    if os.path.exists(TARGET_CLONE_DIR):
        shutil.rmtree(TARGET_CLONE_DIR)

    repo_url = f"https://x-access-token:{GH_TOKEN}@github.com/{TARGET_REPO}.git"
    subprocess.run(["git", "clone", "--depth", "1", repo_url, TARGET_CLONE_DIR], check=True)

    dest_dir = os.path.join(TARGET_CLONE_DIR, TARGET_FOLDER)
    os.makedirs(dest_dir, exist_ok=True)
    shutil.copy2(edited_file_path, os.path.join(dest_dir, new_filename))

    subprocess.run(["git", "config", "user.name", "github-actions[bot]"], cwd=TARGET_CLONE_DIR, check=True)
    subprocess.run(["git", "config", "user.email", "github-actions[bot]@users.noreply.github.com"], cwd=TARGET_CLONE_DIR, check=True)
    subprocess.run(["git", "add", "."], cwd=TARGET_CLONE_DIR, check=True)
    subprocess.run(["git", "commit", "-m", f"Add edited NBA video: {new_filename}"], cwd=TARGET_CLONE_DIR, check=True)
    subprocess.run(["git", "push"], cwd=TARGET_CLONE_DIR, check=True)

    shutil.rmtree(TARGET_CLONE_DIR, ignore_errors=True)


def cleanup_old_videos(history):
    """1 week (7 days) se purane used videos ko folder aur history.json se delete karega"""
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=CLEANUP_DAYS)
    expired_files = []

    for filename, timestamp_str in list(history.items()):
        try:
            used_time = datetime.fromisoformat(timestamp_str)
            if used_time.tzinfo is None:
                used_time = used_time.replace(tzinfo=timezone.utc)
            if used_time <= cutoff:
                expired_files.append(filename)
        except Exception:
            continue

    for filename in expired_files:
        file_path = os.path.join(VIDEO_DIR, filename)
        if os.path.exists(file_path):
            os.remove(file_path)
            print(f"Deleted expired video (7+ days old): {filename}")
        history.pop(filename, None)
        print(f"Removed from history.json: {filename}")

    return history


def main():
    os.makedirs(TEMP_OUTPUT_DIR, exist_ok=True)
    history = load_history()

    all_videos = [
        f for f in os.listdir(VIDEO_DIR)
        if f.lower().endswith(VALID_VIDEO_EXTS) and os.path.isfile(os.path.join(VIDEO_DIR, f))
    ]
    unused_videos = [f for f in all_videos if f not in history]

    if unused_videos:
        selected_video = random.choice(unused_videos)
        selected_music = get_random_music()

        input_path = os.path.join(VIDEO_DIR, selected_video)
        timestamp_tag = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        new_filename = f"nba_short_{timestamp_tag}_{selected_video}"
        output_path = os.path.join(TEMP_OUTPUT_DIR, new_filename)

        print(f"Processing video: {selected_video} | Music: {os.path.basename(selected_music)}")
        process_video(input_path, selected_music, output_path)

        print(f"Pushing {new_filename} to {TARGET_REPO}/{TARGET_FOLDER}...")
        push_to_target_repo(output_path, new_filename)

        # History mein save karein
        history[selected_video] = datetime.now(timezone.utc).isoformat()
        save_history(history)
        print(f"Saved {selected_video} to history.json")

        # Temp folder clean karein
        shutil.rmtree(TEMP_OUTPUT_DIR, ignore_errors=True)
    else:
        print("Koi naya unused video nahi mila. Seedha 7-day cleanup check kar rahe hain...")

    # Sab hone ke baad 7-day cleanup check
    history = cleanup_old_videos(history)
    save_history(history)
    print("Automation aur cleanup complete.")


if __name__ == "__main__":
    main()
