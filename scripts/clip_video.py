#!/usr/bin/env python3
"""
ClipStudio Auto — pemotong video otomatis pakai ffmpeg.
"""

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "settings.json"
PROCESSED_LOG = ROOT / "config" / "processed.json"
INPUT_DIR = ROOT / "input"
OUTPUT_DIR = ROOT / "output"

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm"}


def load_json(path, default):
    if path.exists():
        with open(path, "r") as f:
            return json.load(f)
    return default


def save_json(path, data):
    with open(path, "w") as f:
        json.dump(data, f, indent=2)


def get_duration(video_path: Path) -> float:
    result = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(video_path),
        ],
        capture_output=True, text=True, check=True,
    )
    return float(result.stdout.strip())


def detect_active_windows(video_path: Path, duration: float):
    result = subprocess.run(
        [
            "ffmpeg", "-i", str(video_path),
            "-af", "silencedetect=noise=-30dB:d=0.5",
            "-f", "null", "-",
        ],
        capture_output=True, text=True,
    )
    log = result.stderr

    silence_starts = [float(m) for m in re.findall(r"silence_start:\s*([\d.]+)", log)]
    silence_ends = [float(m) for m in re.findall(r"silence_end:\s*([\d.]+)", log)]

    silences = []
    for i, s in enumerate(silence_starts):
        e = silence_ends[i] if i < len(silence_ends) else duration
        silences.append((s, e))

    active = []
    cursor = 0.0
    for s, e in silences:
        if s > cursor:
            active.append((cursor, s))
        cursor = max(cursor, e)
    if cursor < duration:
        active.append((cursor, duration))

    if not active:
        active = [(0.0, duration)]

    active.sort(key=lambda w: w[1] - w[0], reverse=True)
    return active


def pick_clip_starts(active_windows, clip_duration, max_clips, total_duration):
    starts = []
    for win_start, win_end in active_windows:
        if len(starts) >= max_clips:
            break
        length = win_end - win_start
        if length < 2:
            continue
        candidate = max(0.0, win_start - 1.0)
        if candidate + clip_duration > total_duration:
            candidate = max(0.0, total_duration - clip_duration)
        if all(abs(candidate - s) >= clip_duration * 0.8 for s in starts):
            starts.append(candidate)

    i = 1
    while len(starts) < max_clips and total_duration > clip_duration:
        slot_count = max_clips + 1
        candidate = (total_duration - clip_duration) * (i / slot_count)
        if all(abs(candidate - s) >= clip_duration * 0.5 for s in starts):
            starts.append(candidate)
        i += 1
        if i > max_clips * 3:
            break

    starts.sort()
    return starts[:max_clips]


def build_filter(aspect_ratio: str, style: str, resolution: str, caption_text: str):
    width, height = resolution.split("x")
    if aspect_ratio == "16:9" and int(width) < int(height):
        width, height = height, width

    caption = caption_text.replace(":", "\\:").replace("'", "")

    if style == "blur_bars":
        filt = (
            f"[0:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"setsar=1[fg];"
            f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},gblur=sigma=20[bg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2[merged];"
            f"[merged]drawtext=text='{caption}':fontcolor=white:fontsize=42:"
            f"borderw=3:bordercolor=black:x=(w-text_w)/2:y=h-150[v]"
        )
    else:
        filt = (
            f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height}[cropped];"
            f"[cropped]drawtext=text='{caption}':fontcolor=white:fontsize=42:"
            f"borderw=3:bordercolor=black:x=(w-text_w)/2:y=h-150[v]"
        )
    return filt


def make_clip(video_path: Path, start: float, duration: float, out_path: Path,
              aspect_ratio: str, style: str, resolution: str, caption_text: str):
    filt = build_filter(aspect_ratio, style, resolution, caption_text)
    cmd = [
        "ffmpeg", "-y",
        "-ss", str(start), "-i", str(video_path), "-t", str(duration),
        "-filter_complex", filt,
        "-map", "[v]", "-map", "0:a?",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-c:a", "aac", "-b:a", "128k",
        str(out_path),
    ]
    subprocess.run(cmd, check=True, capture_output=True)


def process_video(video_path: Path, settings: dict):
    name = video_path.stem
    duration = get_duration(video_path)
    clip_duration = min(settings["clip_duration_seconds"], duration)
    max_clips = settings["max_clips_per_video"]

    active = detect_active_windows(video_path, duration)
    starts = pick_clip_starts(active, clip_duration, max_clips, duration)

    out_dir = OUTPUT_DIR / name
    out_dir.mkdir(parents=True, exist_ok=True)

    made = []
    for i, start in enumerate(starts, start=1):
        out_path = out_dir / f"clip_{i:02d}.mp4"
        make_clip(
            video_path, start, clip_duration, out_path,
            settings["aspect_ratio"], settings["style"],
            settings["output_resolution"], settings["caption_text"],
        )
        made.append(str(out_path.relative_to(ROOT)))
        print(f"  -> dibuat {out_path.name} (mulai {start:.1f}s)")

    return made


def main():
    INPUT_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    settings = load_json(CONFIG_PATH, {})
    processed = load_json(PROCESSED_LOG, {"done": []})

    videos = [
        p for p in INPUT_DIR.iterdir()
        if p.suffix.lower() in VIDEO_EXTS and p.name not in processed["done"]
    ]

    if not videos:
        print("Tidak ada video baru di input/ yang perlu diproses.")
        return

    summary = {}
    for video in videos:
        print(f"Memproses: {video.name}")
        try:
            made = process_video(video, settings)
            summary[video.name] = made
            processed["done"].append(video.name)
        except subprocess.CalledProcessError as e:
            print(f"  GAGAL memproses {video.name}: {e.stderr.decode(errors='ignore')[-500:]}",
                  file=sys.stderr)

    save_json(PROCESSED_LOG, processed)

    print("\nRingkasan:")
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
