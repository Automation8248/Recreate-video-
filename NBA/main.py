import os
import json
import random
import shutil
import subprocess
from datetime import datetime, timedelta, timezone

# Paths (script NBA folder ke andar se run hogi)
VIDEO_DIR = "video"
MUSIC_DIR = "music"
HOOK_FILE = "hook.txt"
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

DEFAULT_HOOKS = [
    "UNREAL NBA MOMENT",
    "WAIT FOR THE FINISH",
    "PURE BASKETBALL IQ",
    "CLUTCH PLAY OF THE NIGHT",
]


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


def get_random_hook():
    """NBA/hook.txt se randomly ek hook title select karega"""
    if os.path.exists(HOOK_FILE):
        with open(HOOK_FILE, "r", encoding="utf-8") as f:
            hooks = [
                line.strip().replace("*", "").replace("#", "").replace("[", "").replace("]", "")
                for line in f
                if line.strip()
            ]
        if hooks:
            return random.choice(hooks)
    return random.choice(DEFAULT_HOOKS)


def probe_video(input_path):
    """Video ki duration, resolution (width, height), aur audio stream check karega"""
    cmd_dur = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        input_path,
    ]
    dur_out = subprocess.check_output(cmd_dur).decode("utf-8").strip()
    duration = float(dur_out) if dur_out else 15.0

    cmd_dim = [
        "ffprobe", "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=width,height",
        "-of", "csv=s=x:p=0",
        input_path,
    ]
    dim_out = subprocess.check_output(cmd_dim).decode("utf-8").strip()
    if "x" in dim_out:
        w_str, h_str = dim_out.split("x")[:2]
        orig_w, orig_h = int(w_str), int(h_str)
    else:
        orig_w, orig_h = 1080, 1920

    cmd_aud = [
        "ffprobe", "-v", "error",
        "-select_streams", "a",
        "-show_entries", "stream=index",
        "-of", "csv=p=0",
        input_path,
    ]
    aud_out = subprocess.check_output(cmd_aud).decode("utf-8").strip()
    has_audio = len(aud_out) > 0
    return duration, orig_w, orig_h, has_audio


def build_chunks(duration):
    """Continuous frame matching todne ke liye 2.3-3.1s ke micro-cuts banayega"""
    if duration <= 3.5:
        return [(0.0, duration, 1.12, 1.07)]

    chunks = []
    curr = 0.0
    idx = 0
    while curr < duration - 0.8:
        seg_len = random.uniform(2.3, 3.1)
        end = min(curr + seg_len, duration)
        if duration - end < 0.8:
            end = duration
        zoom = 1.08 if idx % 2 == 0 else 1.20
        speed = random.choice([1.06, 1.08, 1.10])
        chunks.append((round(curr, 3), round(end, 3), zoom, speed))
        curr = end + 0.08
        idx += 1

    return chunks


def process_video(input_path, music_path, output_path):
    """Multi-layer anti-copyright video & audio processing with uniform chunk dimensions"""
    duration, orig_w, orig_h, has_audio = probe_video(input_path)
    chunks = build_chunks(duration)
    hook_text = get_random_hook()
    print(f"Selected Hook Title: {hook_text}")

    # Hook text ko temp file mein save karein taaki special characters FFmpeg ko break na karein
    hook_temp_path = os.path.join(TEMP_OUTPUT_DIR, "current_hook.txt")
    with open(hook_temp_path, "w", encoding="utf-8") as hf:
        hf.write(hook_text)

    # Har chunk ke liye exact uniform even resolution calculate karein
    aspect = orig_h / orig_w
    fg_w = 960
    fg_h = int(round((fg_w * aspect) / 2) * 2)
    if fg_h > 1680:
        fg_h = 1680
        fg_w = int(round((fg_h / aspect) / 2) * 2)
    fg_w = max(fg_w, 2)
    fg_h = max(fg_h, 2)

    music_tempo = random.choice([0.98, 1.01, 1.03])
    hue_shift = random.choice([-4, -2, 2, 4])

    filter_parts = []
    v_concat_labels = []
    a_concat_labels = []
    edited_duration = 0.0

    for i, (start, end, zoom, speed) in enumerate(chunks):
        edited_duration += (end - start) / speed
        # Har chunk ko crop ke baad exact fg_w x fg_h par scale karein taaki concat fail na ho
        v_chain = (
            f"[0:v]trim=start={start}:end={end},setpts=(PTS-STARTPTS)/{speed},"
            f"fps=30,hflip,crop=iw/{zoom}:ih/{zoom}:(iw-ow)/2:(ih-oh)/2,"
            f"scale={fg_w}:{fg_h},setsar=1,format=yuv420p[vc{i}]"
        )
        filter_parts.append(v_chain)
        v_concat_labels.append(f"[vc{i}]")

        if has_audio:
            a_chain = (
                f"[0:a]atrim=start={start}:end={end},asetpts=PTS-STARTPTS,"
                f"atempo={speed},aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo[ac{i}]"
            )
            filter_parts.append(a_chain)
            a_concat_labels.append(f"[ac{i}]")

    n_chunks = len(chunks)
    edited_duration = max(edited_duration, 1.0)

    # Concat video chunks + color shift + subtle pixel noise
    filter_parts.append(
        f"{''.join(v_concat_labels)}concat=n={n_chunks}:v=1:a=0,"
        f"hue=h={hue_shift}:s=1.12,eq=contrast=1.07:brightness=0.02,"
        f"noise=alls=4:allf=t+u[v_base]"
    )

    # Blurred full-screen BG + white framed center card
    filter_parts.append("[v_base]split=2[v_bg_src][v_fg_src]")
    filter_parts.append(
        "[v_bg_src]scale=1080:1920:force_original_aspect_ratio=increase,"
        "crop=1080:1920,boxblur=30:8[bg]"
    )
    filter_parts.append(
        "[v_fg_src]pad=iw+16:ih+16:8:8:color=white@0.85[fg]"
    )
    filter_parts.append("[bg][fg]overlay=(W-w)/2:(H-h)/2[v_framed]")

    # Bottom animated progress bar
    filter_parts.append("color=c=red:s=1080x14[pbar]")
    filter_parts.append(
        f"[v_framed][pbar]overlay=x='-W+(W*(t/{edited_duration:.2f}))':y=1906:shortest=1[v_bar]"
    )

    # Top hook text banner from hook.txt
    font_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    if os.path.exists(font_path):
        filter_parts.append(
            f"[v_bar]drawtext=fontfile={font_path}:textfile='{hook_temp_path}':expansion=none:"
            f"fontcolor=white:fontsize=54:box=1:boxcolor=black@0.75:boxborderw=22:"
            f"x=(w-text_w)/2:y=140[vout]"
        )
    else:
        filter_parts.append("[v_bar]null[vout]")

    # Audio chain: Commentator voice frequencies stripped (lowpass=320Hz) + 92% music
    if has_audio:
        filter_parts.append(
            f"{''.join(a_concat_labels)}concat=n={n_chunks}:v=0:a=1,"
            f"lowpass=f=320,volume=0.08[a_orig]"
        )
        filter_parts.append(f"[1:a]atempo={music_tempo},volume=0.92[a_bgm]")
        filter_parts.append("[a_orig][a_bgm]amix=inputs=2:duration=first:normalize=0[aout]")
    else:
        filter_parts.append(f"[1:a]atempo={music_tempo},volume=0.95[aout]")

    filter_complex = ";".join(filter_parts)
    crf_val = random.choice(["22", "23"])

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
        "-crf", crf_val,
        "-c:a", "aac",
        "-b:a", "128k",
        "-shortest",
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

    try:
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
    finally:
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

    try:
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
            base_name = os.path.splitext(selected_video)[0]
            new_filename = f"nba_short_{timestamp_tag}_{base_name}.mp4"
            output_path = os.path.join(TEMP_OUTPUT_DIR, new_filename)

            print(f"Processing video: {selected_video} | Music: {os.path.basename(selected_music)}")
            process_video(input_path, selected_music, output_path)

            print(f"Pushing {new_filename} to {TARGET_REPO}/{TARGET_FOLDER}...")
            push_to_target_repo(output_path, new_filename)

            # History mein save karein
            history[selected_video] = datetime.now(timezone.utc).isoformat()
            save_history(history)
            print(f"Saved {selected_video} to history.json")
        else:
            print("Koi naya unused video nahi mila. Seedha 7-day cleanup check kar rahe hain...")

        # Sab hone ke baad 7-day cleanup check
        history = cleanup_old_videos(history)
        save_history(history)
        print("Automation aur cleanup complete.")
    finally:
        shutil.rmtree(TEMP_OUTPUT_DIR, ignore_errors=True)


if __name__ == "__main__":
    main()
