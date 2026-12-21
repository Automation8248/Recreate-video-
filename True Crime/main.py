#!/usr/bin/env python3
"""
True Crime Video Automation  (v2)
=================================
Flow:
 1. history.json load + 30 din se purane used folders delete
 2. script/ se random UNUSED folder select
 3. music.txt se random background music link -> download
 4. Voiceover: har sentence alag synthesize (thodi alag speed/pitch + natural pauses)
 5. Clips ke beech smooth crossfade (xfade), blink / hard cut nahi
 6. Word-by-word captions (key words yellow, baaki white) voiceover ke sync mein
 7. Voice 75% + music 25% (music loop ya trim video ke hisaab se)
 8. Timestamp naam se video -> Postza repo (Videos + metadata)
 9. history.json update; fail hone par Telegram (thread 8)

music.txt format (har line mein ek Google Drive / direct link, "Anyone with link"):
    https://drive.google.com/file/d/FILE_ID/view?usp=sharing
    https://drive.google.com/uc?export=download&id=FILE_ID
    # '#' se shuru hone wali lines ignore hoti hain

Secrets: GH_TOKEN, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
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
import wave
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
MUSIC_FILE = BASE_DIR / "music.txt"
WORK_DIR = BASE_DIR / "_work"

SOCIAL_MEDIA_NAME = os.getenv("SOCIAL_MEDIA_NAME", "YouTube Shorts")
AUTOMATION_NAME = os.getenv("AUTOMATION_NAME", "True Crime Video Automation")
SOURCE_REPO = os.getenv("GITHUB_REPOSITORY", "unknown-repo")

TARGET_REPO = os.getenv("TARGET_REPO", "Automation8248/Postza")
TARGET_VIDEO_DIR = "True crime/Videos"
TARGET_META_DIR = "True crime/metadata"

TELEGRAM_THREAD_ID = int(os.getenv("TELEGRAM_THREAD_ID", "8"))

# --- voice (natural storytelling)
VOICE = os.getenv("TTS_VOICE", "en-US-AndrewMultilingualNeural")
FALLBACK_VOICES = ["en-US-AndrewNeural", "en-US-GuyNeural"]
BASE_RATE = int(os.getenv("TTS_RATE_PERCENT", "-7"))    # negative = slow, casual
BASE_PITCH = int(os.getenv("TTS_PITCH_HZ", "-1"))
LEAD_IN = 0.25            # scene shuru hone ke baad voice se pehle ka pause
TAIL_OUT = 0.45           # scene ke end mein voice ke baad pause

# --- audio mix
VOICE_VOLUME = 0.75
MUSIC_VOLUME = 0.25

# --- video
WIDTH, HEIGHT, FPS = 1080, 1920, 30
TRANSITION_SEC = 0.5
TRANSITIONS = ["fade", "dissolve", "smoothleft", "smoothright", "smoothup"]
MAX_SLOWDOWN = 1.35       # chhoti clip ko itna tak slow karke stretch karenge, phir last frame hold

KEEP_DAYS = 30
IST = ZoneInfo("Asia/Kolkata")
CLIP_RE = re.compile(r"^clip\.(\d+)\.(mp4|mov|mkv|webm|m4v)$", re.IGNORECASE)

# yellow highlight ke liye keywords (numbers aur Capitalized naam apne aap yellow hote hain)
KEYWORDS = {
    "stolen", "stole", "murder", "murdered", "killed", "killer", "vanished", "missing",
    "mystery", "million", "billion", "twist", "suspect", "suspects", "reward", "charged",
    "weird", "empty", "disappeared", "victim", "unsolved", "secret", "dead", "death",
    "evidence", "heist", "robbery", "never", "nobody", "gone", "cops", "tapes",
}

_voice_order = [VOICE] + FALLBACK_VOICES


# ------------------------------------------------------------------ helpers
def now():
    return datetime.now(IST)


def redact(text: str) -> str:
    for key in ("GH_TOKEN", "TELEGRAM_BOT_TOKEN"):
        val = os.getenv(key)
        if val:
            text = text.replace(val, "***")
    return text


def run(cmd, cwd=None):
    result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(redact(
            f"Command failed: {' '.join(map(str, cmd))[:1500]}\n{result.stderr[-1800:]}"
        ))
    return result.stdout


def media_duration(path: Path) -> float:
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
               "-of", "default=nw=1:nk=1", str(path)])
    return float(out.strip())


def wav_duration(path: Path) -> float:
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / float(w.getframerate())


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
    except Exception as exc:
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
    return {
        "used": used if isinstance(used, dict) else {},
        "last_music": data.get("last_music", ""),
    }


def save_history(history: dict):
    HISTORY_FILE.write_text(json.dumps(history, indent=2, ensure_ascii=False), encoding="utf-8")


def cleanup_old_folders(history: dict):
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


# ------------------------------------------------------------------ background music
def drive_file_id(url: str):
    m = re.search(r"/file/d/([\w-]+)", url) or re.search(r"[?&]id=([\w-]+)", url)
    return m.group(1) if m else None


def download_music(url: str, dest: Path):
    if dest.exists():
        dest.unlink()
    if "drive.google.com" in url or "docs.google.com" in url:
        import gdown
        fid = drive_file_id(url)
        if not fid:
            raise RuntimeError("Drive link se file id nahi mili")
        res = gdown.download(id=fid, output=str(dest), quiet=True)
        if not res:
            raise RuntimeError("gdown download fail (file public hai?)")
    else:
        with requests.get(url, stream=True, timeout=60) as r:
            r.raise_for_status()
            with open(dest, "wb") as f:
                for chunk in r.iter_content(1024 * 256):
                    f.write(chunk)
    if not dest.exists() or dest.stat().st_size < 10_000:
        raise RuntimeError("Downloaded music file bahut chhoti / invalid hai")
    if media_duration(dest) < 1:      # HTML page ya corrupt file yahin pakdi jayegi
        raise RuntimeError("Music file valid audio nahi hai")


def fetch_background_music(history: dict):
    """music.txt se random link chuno (pichhli baar wala avoid karo agar 1 se zyada hain)."""
    if not MUSIC_FILE.exists():
        raise FileNotFoundError("music.txt nahi mili ('True Crime' folder mein rakho)")
    links = []
    for line in MUSIC_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and line not in links:
            links.append(line)
    if not links:
        raise RuntimeError("music.txt mein koi link nahi hai")

    order = random.sample(links, len(links))
    last = history.get("last_music", "")
    if len(order) > 1 and last in order:
        order.remove(last)
        order.append(last)          # last wala sabse aakhir mein try hoga

    dest = WORK_DIR / "music_raw"
    errors = []
    for url in order:
        try:
            download_music(url, dest)
            print(f"[Music] selected: {url}")
            return dest, url
        except Exception as exc:
            errors.append(f"{url} -> {exc}")
            print(f"[WARN] music link fail: {url} ({exc})")
    raise RuntimeError("Koi bhi music link download nahi hua:\n" + "\n".join(errors))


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


# ------------------------------------------------------------------ natural voice
def split_sentences(text: str) -> list:
    text = re.sub(r"\s*[—–]\s*", ", ", text.strip())
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", text) if p.strip()]
    merged = []
    for p in parts:
        if merged and len(p.split()) < 4:
            merged[-1] += " " + p
        else:
            merged.append(p)
    if len(merged) > 1 and len(merged[0].split()) < 4:
        merged[1] = merged[0] + " " + merged[1]
        merged.pop(0)
    return merged or [text]


async def _tts(text, out: Path, voice, rate, pitch):
    try:
        comm = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch, boundary="WordBoundary")
    except TypeError:                       # purana edge-tts version
        comm = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch)
    words = []
    with open(out, "wb") as f:
        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                start = chunk["offset"] / 1e7
                words.append((chunk["text"], start, start + chunk["duration"] / 1e7))
    return words


def synth_sentence(text: str, mp3: Path, rate_pct: int, pitch_hz: int) -> list:
    rate, pitch = f"{rate_pct:+d}%", f"{pitch_hz:+d}Hz"
    last = None
    for voice in list(_voice_order):
        for _ in range(2):
            try:
                words = asyncio.run(_tts(text, mp3, voice, rate, pitch))
                if mp3.exists() and mp3.stat().st_size > 0:
                    if voice != _voice_order[0]:
                        _voice_order.remove(voice)
                        _voice_order.insert(0, voice)
                    return words
            except Exception as exc:
                last = exc
    raise RuntimeError(f"TTS fail hua: {last}")


def estimate_words(text: str, dur: float) -> list:
    """WordBoundary na mile to characters ke hisaab se timing estimate karo."""
    toks = [re.sub(r"^[^\w$]+|[^\w%]+$", "", t) for t in re.sub(r"[—–]", " ", text).split()]
    toks = [t for t in toks if t]
    if not toks:
        return []
    weights = [len(t) + 2 for t in toks]
    usable = max(dur - 0.12, 0.1)
    t, out = 0.05, []
    for tok, w in zip(toks, weights):
        d = usable * w / sum(weights)
        out.append((tok, t, t + d))
        t += d
    return out


def synth_scene(idx: int, text: str) -> list:
    """Har sentence thodi alag speed/pitch ke saath -> human jaisa flow."""
    segs = []
    for j, sentence in enumerate(split_sentences(text)):
        mp3 = WORK_DIR / f"s{idx}_{j}.mp3"
        wav = WORK_DIR / f"s{idx}_{j}.wav"
        rate = max(-25, min(10, BASE_RATE + random.randint(-3, 2)))
        pitch = BASE_PITCH + random.randint(-2, 2)
        words = synth_sentence(sentence, mp3, rate, pitch)
        run(["ffmpeg", "-y", "-i", str(mp3), "-ar", "44100", "-ac", "2",
             "-c:a", "pcm_s16le", str(wav)])
        dur = wav_duration(wav)
        if not words:
            words = estimate_words(sentence, dur)
        words = [(w, max(0.0, s), min(dur, e)) for (w, s, e) in words]
        segs.append({"wav": wav, "dur": dur, "words": words})
    return segs


def render_voice(abs_segs: list, total: float, out: Path):
    """Sab sentences ko gaps ke saath jodkar ek voice track banao (+ halka mastering)."""
    cmd, parts, labels, prev_end = ["ffmpeg", "-y"], [], [], 0.0
    for idx, (start, wav, dur) in enumerate(abs_segs):
        gap = start - prev_end
        if gap > 0.005:
            parts.append(f"anullsrc=r=44100:cl=stereo:d={gap:.3f}[g{idx}]")
            labels.append(f"[g{idx}]")
        cmd += ["-i", str(wav)]
        parts.append(f"[{idx}:a]aformat=sample_fmts=fltp:sample_rates=44100:"
                     f"channel_layouts=stereo[s{idx}]")
        labels.append(f"[s{idx}]")
        prev_end = start + dur
    parts.append("".join(labels) + f"concat=n={len(labels)}:v=0:a=1[cat]")
    parts.append(
        f"[cat]apad=whole_dur={total:.3f},atrim=duration={total:.3f},"
        "highpass=f=80,"
        "acompressor=threshold=-20dB:ratio=2.5:attack=8:release=120:makeup=2,"
        "loudnorm=I=-16:TP=-1.5:LRA=11,aresample=44100[voice]"
    )
    cmd += ["-filter_complex", ";".join(parts), "-map", "[voice]",
            "-ar", "44100", "-ac", "2", str(out)]
    run(cmd)


# ------------------------------------------------------------------ captions (ASS)
def classify_words(words: list, extra_keys: set) -> list:
    """(text, start, end) -> (DISPLAY, start, end, is_yellow)"""
    out = []
    for idx, (txt, st, en) in enumerate(words):
        clean = re.sub(r"[^\w$%']", "", txt)
        low = clean.lower()
        yellow = False
        if clean:
            if low in extra_keys or low in KEYWORDS:
                yellow = True
            elif any(c.isdigit() for c in clean) or "$" in txt:
                yellow = True
            elif idx > 0 and clean[0].isupper() and clean not in {"I", "I'm", "I'll", "I've"}:
                yellow = True
            elif len(clean) >= 8 and random.random() < 0.25:
                yellow = True
        disp = re.sub(r"[{}\\]", "", txt).strip().upper()
        if disp:
            out.append((disp, st, en, yellow))
    return out


def group_words(cls_words: list, max_words=3, max_chars=18) -> list:
    groups, cur, chars = [], [], 0
    for w in cls_words:
        if cur and (len(cur) >= max_words or chars + len(w[0]) > max_chars):
            groups.append(cur)
            cur, chars = [], 0
        cur.append(w)
        chars += len(w[0]) + 1
    if cur:
        groups.append(cur)
    return groups


def group_text(group: list) -> str:
    parts = []
    for disp, _, _, yellow in group:
        color = "&H00FFFF&" if yellow else "&HFFFFFF&"     # yellow / white (BGR)
        parts.append("{\\c" + color + "}" + disp)
    pop = "{\\fscx112\\fscy112\\t(0,110,\\fscx100\\fscy100)}"
    return pop + " ".join(parts)


def ass_time(t: float) -> str:
    cs = int(round(max(0.0, t) * 100))
    return f"{cs // 360000}:{(cs // 6000) % 60:02d}:{(cs // 100) % 60:02d}.{cs % 100:02d}"


def write_ass(infos: list, path: Path):
    events = []
    for sc in infos:
        for sg in sc["segs"]:
            base = sc["start"] + sg["start"]
            groups = group_words(classify_words(sg["words"], sc["highlight"]))
            for gi, g in enumerate(groups):
                st = base + g[0][1]
                if gi + 1 < len(groups):
                    en = base + groups[gi + 1][0][1]
                else:
                    en = base + g[-1][2] + 0.15
                events.append((st, max(en, st + 0.15), group_text(g)))

    header = (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {WIDTH}\nPlayResY: {HEIGHT}\nWrapStyle: 0\nScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Default,DejaVu Sans,80,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,"
        "1,0,0,0,100,100,0,0,1,7,3,2,70,70,560,1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    lines = [f"Dialogue: 0,{ass_time(s)},{ass_time(e)},Default,,0,0,0,,{t}" for s, e, t in events]
    path.write_text(header + "\n".join(lines) + "\n", encoding="utf-8")


# ------------------------------------------------------------------ final render
def build_filter(infos, total, T, trans_names, voice_idx, music_idx):
    n = len(infos)
    L = []
    for k, info in enumerate(infos):
        extra = (T / 2 if k > 0 else 0) + (T / 2 if k < n - 1 else 0)
        L.append(info["dur"] + extra)

    chains = []
    for k, info in enumerate(infos):
        slow = 1.0
        cdur = info.get("clip_dur")
        if cdur and cdur < L[k]:
            slow = min(MAX_SLOWDOWN, L[k] / cdur)
        f = (f"[{k}:v]scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase,"
             f"crop={WIDTH}:{HEIGHT},setsar=1,fps={FPS},setpts=PTS-STARTPTS")
        if slow > 1.001:
            f += f",setpts=PTS*{slow:.4f},fps={FPS}"
        f += (f",tpad=stop_mode=clone:stop_duration=30,trim=duration={L[k]:.3f},"
              f"setpts=PTS-STARTPTS,format=yuv420p[v{k}]")
        chains.append(f)

    cur = "[v0]"
    R = L[0]
    for k in range(1, n):
        off = R - T
        chains.append(f"{cur}[v{k}]xfade=transition={trans_names[k - 1]}:"
                      f"duration={T:.3f}:offset={off:.3f}[x{k}]")
        R = R + L[k] - T
        cur = f"[x{k}]"
    chains.append(f"{cur}ass=captions.ass[vout]")

    fade_out_start = max(0.0, total - 1.5)
    chains.append(f"[{voice_idx}:a]volume={VOICE_VOLUME}[vo]")
    chains.append(
        f"[{music_idx}:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,"
        f"atrim=duration={total:.3f},asetpts=PTS-STARTPTS,"
        "loudnorm=I=-16:TP=-1.5:LRA=11,aresample=44100,"
        f"afade=t=in:st=0:d=1,afade=t=out:st={fade_out_start:.3f}:d=1.5,"
        f"volume={MUSIC_VOLUME}[mu]"
    )
    # amix har input ko 1/2 karta hai -> volume=2 se asli 75% / 25% wapas
    chains.append("[vo][mu]amix=inputs=2:duration=first:dropout_transition=0,"
                  "volume=2,alimiter=limit=0.95[aout]")
    return ";".join(chains)


def render_video(infos, total, voice_wav: Path, music: Path, output: Path):
    n = len(infos)
    T = min(TRANSITION_SEC, min(i["dur"] for i in infos) / 3) if n > 1 else 0.0

    def attempt(names):
        fg = build_filter(infos, total, T, names, voice_idx=n, music_idx=n + 1)
        cmd = ["ffmpeg", "-y"]
        for info in infos:
            cmd += ["-i", str(info["clip"].resolve())]
        cmd += ["-i", str(voice_wav.resolve()),
                "-stream_loop", "-1", "-i", str(music.resolve()),   # music loop; atrim se trim
                "-filter_complex", fg,
                "-map", "[vout]", "-map", "[aout]",
                "-t", f"{total:.3f}",
                "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
                "-r", str(FPS), "-c:a", "aac", "-b:a", "192k", "-ar", "44100",
                "-movflags", "+faststart", str(output.resolve())]
        run(cmd, cwd=WORK_DIR)          # cwd mein captions.ass hai

    names = [random.choice(TRANSITIONS) for _ in range(max(0, n - 1))]
    try:
        attempt(names)
    except RuntimeError as exc:
        print("[WARN] render fail, simple 'fade' transitions ke saath retry:", str(exc)[:300])
        attempt(["fade"] * max(0, n - 1))


def create_video(folder: Path, output: Path, music: Path):
    scenes = load_scenes(folder)
    clips = find_clips(folder)

    infos, t = [], 0.0
    for i, sc in enumerate(scenes, 1):
        clip = resolve_clip(sc, i, clips)
        segs = synth_scene(i, sc["voiceover"])

        cursor = LEAD_IN
        for j, sg in enumerate(segs):
            sg["start"] = cursor
            cursor += sg["dur"]
            if j < len(segs) - 1:
                cursor += random.uniform(0.22, 0.38)      # sentence ke beech natural pause
        needed = cursor + TAIL_OUT

        planned = float(sc.get("duration", 0) or 0)
        dur = max(needed, min(planned, needed + 1.0))

        try:
            clip_dur = media_duration(clip)
        except Exception:
            clip_dur = None
        infos.append({
            "clip": clip, "clip_dur": clip_dur, "start": t, "dur": dur, "segs": segs,
            "highlight": {str(w).lower() for w in sc.get("highlight", [])},
        })
        print(f"[Scene {i}] {clip.name} -> {dur:.1f}s ({len(segs)} sentences)")
        t += dur

    total = t
    abs_segs = [(info["start"] + sg["start"], sg["wav"], sg["dur"])
                for info in infos for sg in info["segs"]]
    voice_wav = WORK_DIR / "voice.wav"
    render_voice(abs_segs, total, voice_wav)
    write_ass(infos, WORK_DIR / "captions.ass")
    render_video(infos, total, voice_wav, music, output)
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
        video_dir.mkdir(parents=True, exist_ok=True)
        meta_dir.mkdir(parents=True, exist_ok=True)

        video_name = f"{stamp}.mp4"
        shutil.copy2(video, video_dir / video_name)

        meta["video_file"] = video_name
        meta["video_url"] = (f"https://raw.githubusercontent.com/{TARGET_REPO}/{branch}/"
                             f"{quote(TARGET_VIDEO_DIR)}/{video_name}")
        meta["source_folder"] = folder.name
        meta["created_at"] = now().isoformat()
        (meta_dir / f"{stamp}.json").write_text(
            json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")

        run(["git", "config", "user.name", "github-actions[bot]"], cwd=repo_dir)
        run(["git", "config", "user.email",
             "41898282+github-actions[bot]@users.noreply.github.com"], cwd=repo_dir)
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

        shutil.rmtree(WORK_DIR, ignore_errors=True)
        WORK_DIR.mkdir(parents=True, exist_ok=True)

        music_path, music_url = fetch_background_music(history)

        stamp = now().strftime("%Y%m%d_%H%M%S")
        video = WORK_DIR / f"{stamp}.mp4"

        create_video(folder, video, music_path)
        upload_to_postza(video, folder, stamp)

        history["used"][folder_name] = now().isoformat()
        history["last_music"] = music_url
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
