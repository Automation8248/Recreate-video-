#!/usr/bin/env python3
"""
True Crime Video Automation
===========================
Flow:
 1. history.json load karo + 30 din se purane used folders delete karo
 2. script/ ke andar se random UNUSED folder chuno
 3. script.json ke hisaab se voiceover (edge-tts) + clips jodkar video banao
 4. Video ko timestamp naam do (e.g. 20261220_093000.mp4)
 5. Automation8248/Postza repo mein upload karo:
        True crime/Videos/<timestamp>.mp4
        True crime/metadata/<timestamp>.json   (folder ki meta.json)
    (folders na ho to ban jaate hain, ho to waise hi rehte hain)
 6. history.json update karo
 7. Kisi bhi step par fail hua to Telegram (thread 8) par error bhejo

Required env / secrets:
    GH_TOKEN, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
"""

import asyncio
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

import edge_tts
import requests

# ------------------------------------------------------------------ config
BASE_DIR = Path(__file__).resolve().parent
SCRIPT_DIR = BASE_DIR / "script"
HISTORY_FILE = BASE_DIR / "history.json"
WORK_DIR = BASE_DIR / "_work"

SOCIAL_MEDIA_NAME = os.getenv("SOCIAL_MEDIA_NAME", "YouTube Shorts")
AUTOMATION_NAME = os.getenv("AUTOMATION_NAME", "True Crime Video Automation")
SOURCE_REPO = os.getenv("GITHUB_REPOSITORY", "unknown-repo")

TARGET_REPO = os.getenv("TARGET_REPO", "Automation8248/Postza")
TARGET_VIDEO_DIR = "True crime/Videos"
TARGET_META_DIR = "True crime/metadata"

TELEGRAM_THREAD_ID = int(os.getenv("TELEGRAM_THREAD_ID", "8"))

VOICE = os.getenv("TTS_VOICE", "en-US-AndrewNeural")
VOICE_RATE = os.getenv("TTS_RATE", "-8%")      # negative = slow, casual storytelling
VOICE_PITCH = os.getenv("TTS_PITCH", "-2Hz")
SCENE_PAD = 0.3                                 # voiceover ke baad chhota pause (sec)

KEEP_DAYS = 30
WIDTH, HEIGHT, FPS = 1080, 1920, 30
IST = ZoneInfo("Asia/Kolkata")

CLIP_RE = re.compile(r"^clip\.(\d+)\.(mp4|mov|mkv|webm|m4v)$", re.IGNORECASE)


# ------------------------------------------------------------------ helpers
def now():
    return datetime.now(IST)


def redact(text: str) -> str:
    """Logs / Telegram mein secrets leak na ho."""
    for key in ("GH_TOKEN", "TELEGRAM_BOT_TOKEN"):
        val = os.getenv(key)
        if val:
            text = text.replace(val, "***")
    return text


def run(cmd, cwd=None):
    result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(redact(
            f"Command failed: {' '.join(map(str, cmd))}\n{result.stderr[-1500:]}"
        ))
    return result.stdout


def media_duration(path: Path) -> float:
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
               "-of", "default=nw=1:nk=1", str(path)])
    return float(out.strip())


def send_telegram_error(folder_name: str, error_text: str):
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("[WARN] Telegram secrets set nahi hain, message nahi bheja.")
        return
    text = (
        "❌ Automation Failed\n\n"
        f"Social Media: {SOCIAL_MEDIA_NAME}\n"
        f"Automation: {AUTOMATION_NAME}\n"
        f"Repository: {SOURCE_REPO}\n"
        f"Folder: {folder_name}\n\n"
        f"Error:\n{redact(error_text)[:3000]}"
    )
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data={"chat_id": chat_id, "message_thread_id": TELEGRAM_THREAD_ID, "text": text},
            timeout=30,
        )
        print("[Telegram]", r.status_code)
    except Exception as exc:  # Telegram fail hone se main error na dab jaye
        print("[WARN] Telegram send failed:", redact(str(exc)))


# ------------------------------------------------------------------ history
def load_history() -> dict:
    data = {}
    if HISTORY_FILE.exists():
        try:
            data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            data = {}
    used = data.get("used", {})
    return {"used": used if isinstance(used, dict) else {}}


def save_history(history: dict):
    HISTORY_FILE.write_text(json.dumps(history, indent=2, ensure_ascii=False), encoding="utf-8")


def cleanup_old_folders(history: dict):
    """Used folders ko 30 din baad delete karo (disk + history dono se)."""
    cutoff = now() - timedelta(days=KEEP_DAYS)
    for name, ts in list(history["used"].items()):
        try:
            used_at = datetime.fromisoformat(ts)
        except (TypeError, ValueError):
            continue
        if used_at.tzinfo is None:
            used_at = used_at.replace(tzinfo=IST)
        if used_at < cutoff:
            target = SCRIPT_DIR / name
            if target.exists():
                shutil.rmtree(target)
                print(f"[Cleanup] {name} delete kiya (30+ din purana)")
            del history["used"][name]


def pick_folder(history: dict) -> Path:
    if not SCRIPT_DIR.exists():
        raise RuntimeError(f"'script' folder nahi mila: {SCRIPT_DIR}")
    unused = [
        d for d in SCRIPT_DIR.iterdir()
        if d.is_dir() and not d.name.startswith(".") and d.name not in history["used"]
    ]
    if not unused:
        raise RuntimeError("Koi unused folder nahi bacha. script/ mein naye folders add karo.")
    return random.choice(unused)


# ------------------------------------------------------------------ script + clips
def load_scenes(folder: Path) -> list:
    path = folder / "script.json"
    if not path.exists():
        raise FileNotFoundError(f"script.json missing in {folder.name}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data.get("scenes") or data.get("script") or []
    if not data:
        raise RuntimeError("script.json khali hai")
    return data


def find_clips(folder: Path) -> dict:
    """clip.N.mp4 / Clip.N.mp4 (C ya c) -> {N: path}"""
    clips = {}
    for f in folder.iterdir():
        m = CLIP_RE.match(f.name)
        if m:
            clips[int(m.group(1))] = f
    if not clips:
        raise FileNotFoundError(f"{folder.name} mein koi clip.N.mp4 nahi mili")
    return clips


def resolve_clip(scene: dict, idx: int, clips: dict) -> Path:
    m = CLIP_RE.match(str(scene.get("clip_file", "")).strip())
    num = int(m.group(1)) if m else idx
    if num in clips:
        return clips[num]
    raise FileNotFoundError(f"Scene {idx}: clip '{scene.get('clip_file')}' nahi mili")


# ------------------------------------------------------------------ video build
async def _tts(text: str, out: Path):
    await edge_tts.Communicate(text, VOICE, rate=VOICE_RATE, pitch=VOICE_PITCH).save(str(out))


def make_voice(text: str, out: Path):
    last = None
    for attempt in range(3):
        try:
            asyncio.run(_tts(text, out))
            if out.exists() and out.stat().st_size > 0:
                return
        except Exception as exc:
            last = exc
    raise RuntimeError(f"TTS fail hua: {last}")


def build_scene(clip: Path, audio: Path, duration: float, out: Path):
    vf = (f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase,"
          f"crop={WIDTH}:{HEIGHT},fps={FPS},format=yuv420p")
    run([
        "ffmpeg", "-y",
        "-stream_loop", "-1", "-i", str(clip),
        "-i", str(audio),
        "-map", "0:v:0", "-map", "1:a:0",
        "-vf", vf, "-af", "apad",
        "-t", f"{duration:.3f}",
        "-c:v", "libx264", "-preset", "medium", "-crf", "20",
        "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "192k",
        str(out),
    ])


def create_video(folder: Path, output: Path):
    scenes = load_scenes(folder)
    clips = find_clips(folder)
    WORK_DIR.mkdir(parents=True, exist_ok=True)

    scene_files = []
    for i, sc in enumerate(scenes, 1):
        clip = resolve_clip(sc, i, clips)
        audio = WORK_DIR / f"vo_{i}.mp3"
        make_voice(sc["voiceover"], audio)

        planned = float(sc.get("duration", 0))
        duration = max(planned, media_duration(audio) + SCENE_PAD)

        scene_out = WORK_DIR / f"scene_{i}.mp4"
        build_scene(clip, audio, duration, scene_out)
        scene_files.append(scene_out)
        print(f"[Scene {i}] {clip.name} -> {duration:.1f}s")

    list_file = WORK_DIR / "list.txt"
    list_file.write_text(
        "\n".join(f"file '{f.resolve().as_posix()}'" for f in scene_files), encoding="utf-8"
    )
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(list_file),
         "-c", "copy", str(output)])
    print(f"[Video] {output.name} ({media_duration(output):.1f}s)")


# ------------------------------------------------------------------ upload
def upload_to_postza(video: Path, folder: Path, stamp: str):
    token = os.getenv("GH_TOKEN")
    if not token:
        raise RuntimeError("GH_TOKEN secret set nahi hai")

    meta_src = folder / "meta.json"
    if not meta_src.exists():
        raise FileNotFoundError(f"meta.json missing in {folder.name}")
    meta = json.loads(meta_src.read_text(encoding="utf-8"))

    with tempfile.TemporaryDirectory() as tmp:
        repo_dir = Path(tmp) / "repo"
        run(["git", "clone", "--depth", "1",
             f"https://x-access-token:{token}@github.com/{TARGET_REPO}.git", str(repo_dir)])
        branch = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_dir).strip()

        video_dir = repo_dir / TARGET_VIDEO_DIR
        meta_dir = repo_dir / TARGET_META_DIR
        video_dir.mkdir(parents=True, exist_ok=True)   # exist kare to kuch nahi hota
        meta_dir.mkdir(parents=True, exist_ok=True)

        video_name = f"{stamp}.mp4"
        shutil.copy2(video, video_dir / video_name)

        # meta.json mein video ki reference jod do (baaki fields jaisi ki taisi)
        meta["video_file"] = video_name
        meta["video_url"] = (f"https://raw.githubusercontent.com/{TARGET_REPO}/{branch}/"
                             f"{quote(TARGET_VIDEO_DIR)}/{video_name}")
        meta["source_folder"] = folder.name
        meta["created_at"] = now().isoformat()
        (meta_dir / f"{stamp}.json").write_text(
            json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")

        run(["git", "config", "user.name", "github-actions[bot]"], cwd=repo_dir)
        run(["git", "config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com"],
            cwd=repo_dir)
        run(["git", "add", "-A"], cwd=repo_dir)
        run(["git", "commit", "-m", f"Add True Crime video {stamp}"], cwd=repo_dir)
        try:
            run(["git", "push", "origin", "HEAD"], cwd=repo_dir)
        except RuntimeError:
            run(["git", "pull", "--rebase"], cwd=repo_dir)
            run(["git", "push", "origin", "HEAD"], cwd=repo_dir)
    print(f"[Upload] {TARGET_REPO}/{TARGET_VIDEO_DIR}/{video_name} done")


# ------------------------------------------------------------------ main
def main():
    folder_name = "N/A (folder select hone se pehle fail)"
    try:
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            raise RuntimeError("ffmpeg/ffprobe install nahi hai")

        history = load_history()
        cleanup_old_folders(history)

        folder = pick_folder(history)
        folder_name = folder.name
        print(f"[Select] {folder_name}")

        stamp = now().strftime("%Y%m%d_%H%M%S")
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        video = WORK_DIR / f"{stamp}.mp4"

        create_video(folder, video)
        upload_to_postza(video, folder, stamp)

        # Sab successful -> history save (workflow ise repo mein commit karega)
        history["used"][folder_name] = now().isoformat()
        save_history(history)
        shutil.rmtree(WORK_DIR, ignore_errors=True)
        print("[Done] Automation successful")

    except Exception as exc:
        tb = traceback.format_exc()
        print(redact(tb), file=sys.stderr)
        send_telegram_error(folder_name, f"{type(exc).__name__}: {exc}\n\n{tb[-1200:]}")
        sys.exit(1)


if __name__ == "__main__":
    main()
