import os
import re
import csv
import json
import time
import uuid
import random
import shutil
import tempfile
import warnings
import subprocess
import requests
import gdown
import cv2
import numpy as np
from pathlib import Path
from datetime import datetime, timezone

# PyTorch/EasyOCR CPU warnings suppress karne ke liye
warnings.filterwarnings("ignore", category=UserWarning)

# True OS-level randomness (har run par alag seed)
SYS_RAND = random.SystemRandom()

# ==========================================
# CONFIGURATION (ALL OPTIONS KEPT INTACT)
# ==========================================
INPUT_DIR = Path("videos")
MUSIC_FILE = Path("music.txt")
IMAGE_FILE = Path("images.txt")
COOLING_FILE = Path("cooling_history.json")
MUSIC_HISTORY_FILE = Path("music_history.json")
IMAGE_HISTORY_FILE = Path("image_history.json")
LINKS_CSV = Path("output_links.csv")

# Target Repo Settings (Final video file yahan save hogi)
TARGET_REPO = "Automation8248/Postza"
TARGET_BRANCH = "main"
TARGET_SUBFOLDER = "Facebook Intresting Fact/Videos"
GH_TOKEN = os.environ.get("GH_TOKEN", "").strip()

MAX_DURATION_SEC = 125          # 2 minute max (+5s buffer)
COOLING_DAYS = 30               # 30 days cooling -> phir automatic delete
REMOVE_BURNED_CAPTIONS = True   # Ultra-fast auto-caption removal
MUTE_ORIGINAL_AUDIO = True      # True = Original audio 100% mute (best for copyright bypass)
AUDIO_MODE = "no_vocals"        # Sirf tab use hoga jab MUTE_ORIGINAL_AUDIO = False ho
ADD_BG_MUSIC = True             # music.txt se random Drive music add karega
BG_MUSIC_VOLUME = 0.80          # Fresh music volume (0.1 to 1.0)
ENABLE_SERVER_UPLOAD = True     # 12-server fallback uploader option
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}

INPUT_DIR.mkdir(exist_ok=True)

OCR_READER = None
if REMOVE_BURNED_CAPTIONS:
    import easyocr
    OCR_READER = easyocr.Reader(["en"], gpu=False, quantize=False)


# ==========================================
# COOLING & 30-DAY AUTO-DELETE MANAGER
# ==========================================
def load_cooling_history() -> dict:
    if COOLING_FILE.exists():
        try:
            return json.loads(COOLING_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_cooling_history(history: dict):
    COOLING_FILE.write_text(json.dumps(history, indent=2), encoding="utf-8")


def cleanup_expired_videos(history: dict, stage: str = "CHECK") -> dict:
    print(f"[{stage}] Checking for 30-day expired videos to delete...", flush=True)
    now_ts = time.time()
    cutoff_sec = COOLING_DAYS * 86400
    updated = {}
    deleted_count = 0

    for filename, used_ts in history.items():
        age_sec = now_ts - float(used_ts)
        age_days = age_sec / 86400
        video_path = INPUT_DIR / filename

        if age_sec >= cutoff_sec:
            if video_path.exists():
                video_path.unlink()
                deleted_count += 1
                print(f"[AUTO-DELETE] {filename} ({age_days:.1f} days complete) deleted from videos/.", flush=True)
            else:
                print(f"[CLEANUP] {filename} already removed, clearing from cooling log.", flush=True)
        else:
            updated[filename] = used_ts

    if deleted_count == 0:
        print(f"[{stage}] Koi bhi video 30 days se purani nahi hai.", flush=True)

    save_cooling_history(updated)
    return updated


# ==========================================
# HELPER: DURATION, AUDIO, DRIVE ID & JSON
# ==========================================
def get_duration(video_path: str) -> float:
    cmd = [
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", video_path
    ]
    return float(subprocess.check_output(cmd).decode().strip())


def has_audio_stream(media_path: str) -> bool:
    try:
        cmd = [
            "ffprobe", "-v", "error", "-select_streams", "a",
            "-show_entries", "stream=index", "-of", "csv=p=0", media_path
        ]
        out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL).decode().strip()
        return len(out) > 0
    except Exception:
        return False


def extract_drive_id(url: str):
    patterns = [
        r"/file/d/([a-zA-Z0-9_-]+)",
        r"[?&]id=([a-zA-Z0-9_-]+)",
        r"/uc\?.*id=([a-zA-Z0-9_-]+)"
    ]
    for pat in patterns:
        m = re.search(pat, url)
        if m:
            return m.group(1)
    return None


def load_json_list(path: Path) -> list:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return []
    return []


def save_json_list(path: Path, data: list):
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


# ==========================================
# HELPER: RANDOM B-ROLL IMAGE DOWNLOADER (images.txt)
# ==========================================
def download_valid_image(work_dir: Path):
    if not IMAGE_FILE.exists():
        print("    [WARN] images.txt file nahi mili!", flush=True)
        return None

    all_links = [
        line.strip() for line in IMAGE_FILE.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    if not all_links:
        print("    [WARN] images.txt khali hai!", flush=True)
        return None

    used_links = load_json_list(IMAGE_HISTORY_FILE)
    unused_links = [u for u in all_links if u not in used_links]

    if not unused_links:
        print("    -> Saari images ek baar use ho chuki hain, list reset kar rahe hain.", flush=True)
        used_links = []
        unused_links = list(all_links)

    SYS_RAND.shuffle(unused_links)

    for idx, url in enumerate(unused_links):
        img_path = str(work_dir / f"broll_img_{idx}_{int(time.time())}.jpg")
        print(f"    -> Trying random unused image ({idx + 1}/{len(unused_links)}): {url}", flush=True)

        try:
            file_id = extract_drive_id(url)
            if file_id:
                gdown.download(id=file_id, output=img_path, quiet=True)
            else:
                gdown.download(url=url, output=img_path, quiet=True, fuzzy=True)
        except Exception as e:
            print(f"    -> gdown image failed: {e}", flush=True)

        if os.path.exists(img_path) and cv2.imread(img_path) is not None:
            used_links.append(url)
            save_json_list(IMAGE_HISTORY_FILE, used_links)
            print("    [OK] Valid B-roll image downloaded & logged.", flush=True)
            return img_path

        try:
            direct_url = url
            file_id = extract_drive_id(url)
            if file_id:
                direct_url = f"https://drive.google.com/uc?export=download&id={file_id}"
            r = requests.get(direct_url, timeout=60, allow_redirects=True)
            if r.status_code == 200 and len(r.content) > 2000:
                with open(img_path, "wb") as f:
                    f.write(r.content)
                if cv2.imread(img_path) is not None:
                    used_links.append(url)
                    save_json_list(IMAGE_HISTORY_FILE, used_links)
                    print("    [OK] Valid B-roll image downloaded via direct request & logged.", flush=True)
                    return img_path
        except Exception as e:
            print(f"    -> Direct image download failed: {e}", flush=True)

        print("    [FAIL] Invalid image/private Drive link, next image try kar rahe hain...", flush=True)

    return None


# ==========================================
# STEP 1: ULTRA-FAST CAPTION REMOVAL
# ==========================================
def remove_shorts_captions(input_video: str, output_video: str, work_dir: Path):
    if not REMOVE_BURNED_CAPTIONS:
        shutil.copy2(input_video, output_video)
        return

    cap = cv2.VideoCapture(input_video)
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    y_start, y_end = int(h * 0.08), int(h * 0.96)

    scan_step = max(int(fps // 2), 12)
    scale = 0.4

    print(f"    -> Pass 1/2: Ultra-fast OCR scan ({total_frames} frames, step={scan_step})...", flush=True)
    detected_rects = {}
    frame_idx = 0

    while True:
        ret, frame = cap.read()
        if not ret:
            break

        if frame_idx % scan_step == 0:
            roi = frame[y_start:y_end, 0:w]
            small_roi = cv2.resize(roi, (0, 0), fx=scale, fy=scale)
            results = OCR_READER.readtext(small_roi)
            rects = []
            for (bbox, text, conf) in results:
                if conf > 0.20:
                    xs = [int(p[0] / scale) for p in bbox]
                    ys = [int(p[1] / scale) + y_start for p in bbox]
                    x1 = max(0, min(xs) - 12)
                    y1 = max(0, min(ys) - 12)
                    x2 = min(w, max(xs) + 12)
                    y2 = min(h, max(ys) + 12)
                    if x2 > x1 and y2 > y1:
                        rects.append((x1, y1, x2, y2))
            if rects:
                detected_rects[frame_idx] = rects

        frame_idx += 1

    cap.release()

    print("    -> Pass 2/2: Fast box-blurring captions...", flush=True)
    cap = cv2.VideoCapture(input_video)
    out = cv2.VideoWriter(output_video, cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))

    frame_idx = 0
    while True:
        ret, frame = cap.read()
        if not ret:
            break

        nearest_key = round(frame_idx / scan_step) * scan_step
        rects = (
            detected_rects.get(nearest_key)
            or detected_rects.get(nearest_key - scan_step)
            or detected_rects.get(nearest_key + scan_step)
        )

        if rects:
            for (x1, y1, x2, y2) in rects:
                region = frame[y1:y2, x1:x2]
                if region.size > 0:
                    frame[y1:y2, x1:x2] = cv2.GaussianBlur(region, (51, 51), 0)

        out.write(frame)
        frame_idx += 1

    cap.release()
    out.release()


# ==========================================
# STEP 2: OPTIONAL AUDIO CLEAN (IF NOT MUTED)
# ==========================================
def clean_audio(input_video: str, output_video: str, work_dir: Path, mode: str = AUDIO_MODE):
    if MUTE_ORIGINAL_AUDIO or not has_audio_stream(input_video):
        shutil.copy2(input_video, output_video)
        return

    raw_wav = str(work_dir / f"temp_audio_{int(time.time())}.wav")
    subprocess.run([
        "ffmpeg", "-y", "-i", input_video,
        "-vn", "-acodec", "pcm_s16le", "-ar", "48000", "-ac", "2", raw_wav
    ], check=True)

    if mode == "deepfilter":
        df_dir = work_dir / "df_out"
        df_dir.mkdir(exist_ok=True)
        subprocess.run(["deepFilter", raw_wav, "-o", str(df_dir)], check=True)
        clean_wav = str(df_dir / Path(raw_wav).name)
    elif mode in ("keep_vocals", "no_vocals"):
        demucs_dir = work_dir / "demucs_out"
        subprocess.run(["demucs", "--two-stems=vocals", "-d", "cpu", raw_wav, "-o", str(demucs_dir)], check=True)
        stem = "vocals.wav" if mode == "keep_vocals" else "no_vocals.wav"
        clean_wav = str(demucs_dir / "htdemucs" / Path(raw_wav).stem / stem)
    else:
        raise ValueError("Invalid AUDIO_MODE")

    subprocess.run([
        "ffmpeg", "-y", "-i", input_video, "-i", clean_wav,
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
        "-map", "0:v:0", "-map", "1:a:0", "-sn", output_video
    ], check=True)


# ==========================================
# STEP 3: Z++ ANTI-AI BYPASS + 60/40 IMAGE SPLIT-SCREEN
# ==========================================
def make_video_fully_unique(input_video: str, output_video: str, work_dir: Path):
    duration = get_duration(input_video)

    trim_start = 2.0 if duration > 12 else 0.0
    trim_end = max(duration - 2.0, trim_start + 3.0) if duration > 12 else duration

    r_shift = SYS_RAND.choice([-5, -4, 4, 5])
    g_shift = SYS_RAND.choice([-4, -3, 3, 4])
    b_shift = SYS_RAND.choice([-5, -4, 4, 5])

    zoom = round(SYS_RAND.uniform(1.12, 1.17), 3)
    brightness = round(SYS_RAND.uniform(-0.05, 0.05), 3)
    contrast = round(SYS_RAND.uniform(1.06, 1.14), 3)
    saturation = round(SYS_RAND.uniform(1.08, 1.18), 3)
    gamma = round(SYS_RAND.uniform(0.95, 1.06), 3)
    hue_shift = round(SYS_RAND.uniform(-10.0, 10.0), 2)
    speed = round(SYS_RAND.uniform(1.12, 1.16), 3)
    pts_factor = round(1.0 / speed, 5)
    crf_val = str(SYS_RAND.choice([21, 22, 23]))
    gop_size = str(SYS_RAND.choice([25, 40, 55]))

    jump_cut_expr = "lt(mod(t,2.0),1.65)"
    eff_dur = max((trim_end - trim_start) / speed, 1.0)

    broll_img = download_valid_image(work_dir)

    unique_id = uuid.uuid4().hex[:16]
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000000Z")
    chosen_encoder = SYS_RAND.choice([
        "Apple iPhone 16 Pro Max",
        "Samsung Galaxy S25 Ultra",
        "Google Pixel 9 Pro",
        "Sony Alpha ZV-E10 II"
    ])

    if broll_img:
        print("    -> Applying Z++ Bypass + 60% Top Video / 40% Bottom Image (1080x1920)...", flush=True)
        filter_complex = (
            f"[0:v]trim=start={trim_start}:end={trim_end},setpts=PTS-STARTPTS,"
            f"select='{jump_cut_expr}',setpts=N/FRAME_RATE/TB,"
            f"hflip,"
            f"lutrgb=r='clip(val+{r_shift},0,255)':g='clip(val+{g_shift},0,255)':b='clip(val+{b_shift},0,255)',"
            f"scale=iw*{zoom}:ih*{zoom},"
            f"crop=iw/{zoom}:ih/{zoom}:x='(iw-ow)/2+sin(t*2.4)*10':y='(ih-oh)/2+cos(t*2.1)*10',"
            f"eq=brightness={brightness}:contrast={contrast}:saturation={saturation}:gamma={gamma},"
            f"hue=h={hue_shift},unsharp=5:5:0.9:5:5:0.0,noise=alls=8:allf=t+u,"
            f"setpts={pts_factor}*PTS,"
            f"scale=1080:1152:force_original_aspect_ratio=increase,crop=1080:1152,"
            f"drawgrid=w=44:h=44:t=1:c=white@0.06,setsar=1,format=yuv420p[top_vid];"
            f"[1:v]scale=1080:768:force_original_aspect_ratio=increase,crop=1080:768,setsar=1,format=yuv420p[bot_img];"
            f"[top_vid][bot_img]vstack=inputs=2:shortest=1,"
            f"drawbox=x=0:y=1148:w=1080:h=8:color=white@0.9:t=fill,"
            f"drawbox=x=0:y=1910:w='iw*(t/{eff_dur})':h=10:color=yellow@0.9:t=fill[vout]"
        )
        cmd = [
            "ffmpeg", "-y",
            "-i", input_video,
            "-loop", "1", "-t", str(round(eff_dur + 2, 2)), "-i", broll_img,
            "-filter_complex", filter_complex,
            "-map", "[vout]",
            "-shortest"
        ]
    else:
        print("    [WARN] Image nahi mili, Z++ blurred-frame fallback use kar rahe hain.", flush=True)
        tilt_rad = round(SYS_RAND.uniform(-0.02, 0.02), 4)
        filter_complex = (
            f"[0:v]trim=start={trim_start}:end={trim_end},setpts=PTS-STARTPTS,"
            f"select='{jump_cut_expr}',setpts=N/FRAME_RATE/TB,"
            f"hflip,"
            f"lutrgb=r='clip(val+{r_shift},0,255)':g='clip(val+{g_shift},0,255)':b='clip(val+{b_shift},0,255)',"
            f"scale=iw*{zoom}:ih*{zoom},"
            f"crop=iw/{zoom}:ih/{zoom}:x='(iw-ow)/2+sin(t*2.4)*10':y='(ih-oh)/2+cos(t*2.1)*10',"
            f"eq=brightness={brightness}:contrast={contrast}:saturation={saturation}:gamma={gamma},"
            f"hue=h={hue_shift},unsharp=5:5:0.9:5:5:0.0,noise=alls=8:allf=t+u,vignette=PI/4,"
            f"setpts={pts_factor}*PTS,split=2[bg][fg];"
            f"[bg]boxblur=25:8,eq=brightness=-0.12[bg_blur];"
            f"[fg]scale=iw*0.80:ih*0.80,rotate={tilt_rad}:fillcolor=black@0,"
            f"drawgrid=w=44:h=44:t=1:c=white@0.06[fg_tilt];"
            f"[bg_blur][fg_tilt]overlay=(W-w)/2:(H-h)/2,"
            f"drawbox=x=0:y=ih-10:w='iw*(t/{eff_dur})':h=10:color=yellow@0.9:t=fill[vout]"
        )
        cmd = [
            "ffmpeg", "-y",
            "-i", input_video,
            "-filter_complex", filter_complex,
            "-map", "[vout]"
        ]

    if MUTE_ORIGINAL_AUDIO or not has_audio_stream(input_video):
        cmd += ["-an"]
    else:
        cmd += ["-map", "0:a:0", "-af", f"atempo={speed}", "-c:a", "aac", "-b:a", "192k"]

    cmd += [
        "-dn",
        "-map_metadata", "-1",
        "-map_chapters", "-1",
        "-metadata", f"title=Fact_{unique_id}",
        "-metadata", f"comment=UID_{unique_id}",
        "-metadata", f"encoder={chosen_encoder}",
        "-metadata", f"creation_time={now_iso}",
        "-c:v", "libx264", "-preset", "superfast", "-crf", crf_val,
        "-g", gop_size,
        "-pix_fmt", "yuv420p",
        "-r", "30",
        "-movflags", "+faststart",
        output_video
    ]
    subprocess.run(cmd, check=True)


# ==========================================
# STEP 4: TRUE NON-REPEATING RANDOM MUSIC (music.txt)
# ==========================================
def download_valid_music(work_dir: Path):
    if not MUSIC_FILE.exists():
        print("    [WARN] music.txt file nahi mili!", flush=True)
        return None

    all_links = [
        line.strip() for line in MUSIC_FILE.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    if not all_links:
        print("    [WARN] music.txt khali hai!", flush=True)
        return None

    used_links = load_json_list(MUSIC_HISTORY_FILE)
    unused_links = [u for u in all_links if u not in used_links]

    if not unused_links:
        print("    -> Saare music tracks ek baar use ho chuke, list reset kar rahe hain.", flush=True)
        used_links = []
        unused_links = list(all_links)

    SYS_RAND.shuffle(unused_links)

    for idx, url in enumerate(unused_links):
        music_path = str(work_dir / f"bg_music_{idx}_{int(time.time())}.audio")
        print(f"    -> Trying random unused music ({idx + 1}/{len(unused_links)}): {url}", flush=True)

        try:
            file_id = extract_drive_id(url)
            if file_id:
                gdown.download(id=file_id, output=music_path, quiet=True)
            else:
                gdown.download(url=url, output=music_path, quiet=True, fuzzy=True)
        except Exception as e:
            print(f"    -> gdown failed: {e}", flush=True)

        if os.path.exists(music_path) and has_audio_stream(music_path):
            used_links.append(url)
            save_json_list(MUSIC_HISTORY_FILE, used_links)
            print("    [OK] Unique random music downloaded & logged.", flush=True)
            return music_path

        try:
            direct_url = url
            file_id = extract_drive_id(url)
            if file_id:
                direct_url = f"https://drive.google.com/uc?export=download&id={file_id}"
            r = requests.get(direct_url, timeout=60, allow_redirects=True)
            if r.status_code == 200 and len(r.content) > 5000:
                with open(music_path, "wb") as f:
                    f.write(r.content)
                if has_audio_stream(music_path):
                    used_links.append(url)
                    save_json_list(MUSIC_HISTORY_FILE, used_links)
                    print("    [OK] Unique random music downloaded via direct request & logged.", flush=True)
                    return music_path
        except Exception as e:
            print(f"    -> Direct download failed: {e}", flush=True)

        print("    [FAIL] Invalid audio/private Drive link, next random track try kar rahe hain...", flush=True)

    return None


def add_final_bg_music(input_video: str, output_video: str, work_dir: Path):
    if not ADD_BG_MUSIC:
        shutil.copy2(input_video, output_video)
        return

    music_path = download_valid_music(work_dir)
    if not music_path:
        print("    [WARN] Koi bhi music download nahi ho paya, bina music ke aage badh rahe hain.", flush=True)
        shutil.copy2(input_video, output_video)
        return

    pitch = round(SYS_RAND.uniform(0.97, 1.03), 3)
    unique_id = uuid.uuid4().hex[:14]
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000000Z")
    chosen_encoder = SYS_RAND.choice(["Apple iPhone 16 Pro Max", "Samsung Galaxy S25 Ultra", "Google Pixel 9 Pro"])

    if has_audio_stream(input_video):
        filter_complex = (
            f"[0:a]volume=0.70[a0];"
            f"[1:a]asetrate=48000*{pitch},aresample=48000,volume={BG_MUSIC_VOLUME}[a1];"
            f"[a0][a1]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[aout]"
        )
    else:
        filter_complex = f"[1:a]asetrate=48000*{pitch},aresample=48000,volume={BG_MUSIC_VOLUME}[aout]"

    cmd = [
        "ffmpeg", "-y",
        "-i", input_video,
        "-stream_loop", "-1", "-i", music_path,
        "-filter_complex", filter_complex,
        "-map", "0:v:0", "-map", "[aout]",
        "-map_metadata", "-1",
        "-metadata", f"title=Fact_{unique_id}",
        "-metadata", f"comment=UID_{unique_id}",
        "-metadata", f"encoder={chosen_encoder}",
        "-metadata", f"creation_time={now_iso}",
        "-c:v", "copy",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
        "-shortest", "-movflags", "+faststart",
        output_video
    ]
    subprocess.run(cmd, check=True)
    print("    [SUCCESS] Fresh random music merged into final video!", flush=True)


# ==========================================
# STEP 5: 12 SERVERS FALLBACK UPLOADER
# ==========================================
HEADERS = {"User-Agent": "Mozilla/5.0 (ShortsAutoBot/1.0)"}

def upload_catbox(p):
    with open(p, "rb") as f:
        r = requests.post("https://catbox.moe/user/api.php", data={"reqtype": "fileupload"}, files={"fileToUpload": f}, headers=HEADERS, timeout=120)
    r.raise_for_status()
    return r.text.strip()

def upload_litterbox(p):
    with open(p, "rb") as f:
        r = requests.post("https://litterbox.catbox.moe/resources/internals/api.php", data={"reqtype": "fileupload", "time": "72h"}, files={"fileToUpload": f}, headers=HEADERS, timeout=120)
    r.raise_for_status()
    return r.text.strip()

def upload_0x0(p):
    with open(p, "rb") as f:
        r = requests.post("https://0x0.st", files={"file": f}, headers=HEADERS, timeout=120)
    r.raise_for_status()
    return r.text.strip()

def upload_uguu(p):
    with open(p, "rb") as f:
        r = requests.post("https://uguu.se/upload", files={"files[]": f}, headers=HEADERS, timeout=120)
    r.raise_for_status()
    return r.json()["files"][0]["url"]

def upload_quax(p):
    with open(p, "rb") as f:
        r = requests.post("https://qu.ax/upload.php", files={"files[]": f}, headers=HEADERS, timeout=120)
    r.raise_for_status()
    return r.json()["files"][0]["url"]

def upload_tmpfiles(p):
    with open(p, "rb") as f:
        r = requests.post("https://tmpfiles.org/api/v1/upload", files={"file": f}, headers=HEADERS, timeout=120)
    r.raise_for_status()
    return r.json()["data"]["url"].replace("tmpfiles.org/", "tmpfiles.org/dl/")

def upload_tempsh(p):
    with open(p, "rb") as f:
        r = requests.post("https://temp.sh/upload", files={"file": f}, headers=HEADERS, timeout=120)
    r.raise_for_status()
    return r.text.strip()

def upload_x0at(p):
    with open(p, "rb") as f:
        r = requests.post("https://x0.at/", files={"file": f}, headers=HEADERS, timeout=120)
    r.raise_for_status()
    return r.text.strip()

def upload_bashupload(p):
    with open(p, "rb") as f:
        r = requests.put(f"https://bashupload.com/{os.path.basename(p)}", data=f, headers=HEADERS, timeout=120)
    r.raise_for_status()
    for line in r.text.splitlines():
        if "https://bashupload.com/" in line:
            return line.split()[-1].strip()
    raise RuntimeError("No URL returned")

def upload_fileio(p):
    with open(p, "rb") as f:
        r = requests.post("https://file.io", files={"file": f}, headers=HEADERS, timeout=120)
    r.raise_for_status()
    return r.json()["link"]

def upload_pomf(p):
    with open(p, "rb") as f:
        r = requests.post("https://pomf.lain.la/upload.php", files={"files[]": f}, headers=HEADERS, timeout=120)
    r.raise_for_status()
    return r.json()["files"][0]["url"]

def upload_gofile(p):
    with open(p, "rb") as f:
        r = requests.post("https://upload.gofile.io/uploadfile", files={"file": f}, headers=HEADERS, timeout=120)
    r.raise_for_status()
    return r.json()["data"]["downloadPage"]

SERVERS = [
    ("Catbox.moe", upload_catbox),
    ("Litterbox", upload_litterbox),
    ("0x0.st", upload_0x0),
    ("Uguu.se", upload_uguu),
    ("Qu.ax", upload_quax),
    ("Tmpfiles.org", upload_tmpfiles),
    ("Temp.sh", upload_tempsh),
    ("x0.at", upload_x0at),
    ("Bashupload", upload_bashupload),
    ("File.io", upload_fileio),
    ("Pomf.lain.la", upload_pomf),
    ("GoFile.io", upload_gofile),
]


def upload_with_fallback(video_path: str):
    if not ENABLE_SERVER_UPLOAD:
        return "DISABLED", "DISABLED"
    for name, func in SERVERS:
        try:
            print(f"    -> Trying {name}...", flush=True)
            url = func(video_path)
            if url and url.startswith("http"):
                print(f"    [SUCCESS] {name}: {url}", flush=True)
                return name, url
        except Exception as e:
            print(f"    [FAIL] {name}: {e}", flush=True)
    return "ALL_FAILED", "FAILED"


def save_link_to_csv(filename: str, server_name: str, direct_link: str, target_file: str):
    file_exists = LINKS_CSV.exists()
    headers = ["Timestamp", "Video_File", "Server_Used", "Direct_Link", "Target_Repo_Path"]
    with open(LINKS_CSV, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if not file_exists:
            writer.writerow(headers)
        writer.writerow([
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            filename,
            server_name,
            direct_link,
            target_file
        ])


# ==========================================
# STEP 6: PUSH VIDEO FILE TO TARGET GITHUB REPO
# ==========================================
def push_video_to_target_repo(video_path: str, output_filename: str) -> str:
    if not GH_TOKEN:
        raise RuntimeError("GH_TOKEN secret missing! GitHub Secrets mein GH_TOKEN add karein.")

    remote_url = f"https://x-access-token:{GH_TOKEN}@github.com/{TARGET_REPO}.git"

    with tempfile.TemporaryDirectory() as clone_dir:
        subprocess.run(
            ["git", "clone", "--depth", "1", "--branch", TARGET_BRANCH, remote_url, clone_dir],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )

        dest_folder = Path(clone_dir) / TARGET_SUBFOLDER
        dest_folder.mkdir(parents=True, exist_ok=True)
        dest_file = dest_folder / output_filename
        shutil.copy2(video_path, dest_file)

        subprocess.run(["git", "-C", clone_dir, "config", "user.email", "action@github.com"], check=True)
        subprocess.run(["git", "-C", clone_dir, "config", "user.name", "GitHub Action"], check=True)
        subprocess.run(["git", "-C", clone_dir, "add", str(dest_file)], check=True)
        subprocess.run(["git", "-C", clone_dir, "commit", "-m", f"Auto: Add processed video {output_filename}"], check=True)
        subprocess.run(["git", "-C", clone_dir, "push", "origin", TARGET_BRANCH], check=True)

        print(f"    [PUSHED] Saved video to {TARGET_REPO}/{TARGET_SUBFOLDER}/{output_filename}", flush=True)
        return f"{TARGET_SUBFOLDER}/{output_filename}"


# ==========================================
# MAIN BATCH RUNNER
# ==========================================
def process_all_videos():
    # 1. Automation RUN hone par cleanup check
    cooling_history = load_cooling_history()
    cooling_history = cleanup_expired_videos(cooling_history, stage="START CHECK")

    videos = [
        p for p in INPUT_DIR.iterdir()
        if p.is_file()
        and p.suffix.lower() in VIDEO_EXTS
        and p.name not in cooling_history
    ]

    if not videos:
        print("No new videos to process (all are either done or in 30-day cooling).", flush=True)
    else:
        for video_file in videos:
            print(f"\n>>> Processing: {video_file.name}", flush=True)
            try:
                if video_file.stat().st_size < 10_000:
                    print(f"  [SKIP] {video_file.name} corrupted ya LFS pointer file hai (size < 10KB).", flush=True)
                    continue

                duration = get_duration(str(video_file))
                if duration > MAX_DURATION_SEC:
                    print(f"  [SKIP] {video_file.name} is {duration:.1f}s (2 min limit se zyada).", flush=True)
                    continue

                with tempfile.TemporaryDirectory() as tmp:
                    work_dir = Path(tmp)
                    step1 = str(work_dir / "s1_nocap.mp4")
                    step2 = str(work_dir / "s2_audio.mp4")
                    step3 = str(work_dir / "s3_split_unique.mp4")

                    unique_tag = uuid.uuid4().hex[:8]
                    final_name = f"fact_{unique_tag}.mp4"
                    final_out = str(work_dir / final_name)

                    print("  [1/6] Removing auto-captions (Ultra-Fast)...", flush=True)
                    remove_shorts_captions(str(video_file), step1, work_dir)

                    print("  [2/6] Handling original audio...", flush=True)
                    clean_audio(step1, step2, work_dir)

                    print("  [3/6] Applying Z++ bypass & 60/40 Image Split-Screen...", flush=True)
                    make_video_fully_unique(step2, step3, work_dir)

                    print("  [4/6] Adding final random copyright-free music from music.txt...", flush=True)
                    add_final_bg_music(step3, final_out, work_dir)

                    if not os.path.exists(final_out) or os.path.getsize(final_out) < 1000:
                        print("  [WARN] final_out missing/empty after music step, using step3 fallback.", flush=True)
                        shutil.copy2(step3, final_out)

                    print(f"  [5/6] Pushing final video file directly to {TARGET_REPO}...", flush=True)
                    target_path = push_video_to_target_repo(final_out, final_name)

                    print("  [6/6] Uploading with 12-server fallback...", flush=True)
                    server_name, direct_link = upload_with_fallback(final_out)
                    save_link_to_csv(video_file.name, server_name, direct_link, target_path)

                cooling_history[video_file.name] = time.time()
                save_cooling_history(cooling_history)
                print(f"<<< DONE: {video_file.name} (30-day cooling started) -> {target_path}", flush=True)

            except Exception as e:
                print(f"[ERROR] Failed on {video_file.name}: {e}", flush=True)

    # 2. Automation COMPLETE hone ke baad dubara cleanup check
    cooling_history = load_cooling_history()
    cleanup_expired_videos(cooling_history, stage="POST-RUN CHECK")


if __name__ == "__main__":
    process_all_videos()
