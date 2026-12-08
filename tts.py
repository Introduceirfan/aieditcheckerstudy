#!/usr/bin/env python
"""Generate speech audio from text using Microsoft Edge TTS.

Pause markers (exact silence, requires ffmpeg):
    [jeda 1.5]  or  [pause:2]   -> inserts 1.5s / 2s of silence
Punctuation pauses (built into Edge TTS):
    comma ~0.5s, period / newline ~1.1s

Examples:
    .venv/Scripts/python tts.py "Halo dunia"
    .venv/Scripts/python tts.py "Teks panjang..." --voice id-ID-GadisNeural --rate +10% -o output/voice.mp3
    .venv/Scripts/python tts.py --input-file script.txt -o output/narasi.mp3
    .venv/Scripts/python tts.py "Pembuka. [jeda 2] Isi pesan." -o output/jeda.mp3
    echo "Teks dari stdin" | .venv/Scripts/python tts.py - -o output/stdin.mp3
    .venv/Scripts/python tts.py --list-voices
"""

import argparse
import asyncio
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import edge_tts

DEFAULT_VOICE = "id-ID-GadisNeural"
RETRIES = 4
BACKOFF_SECONDS = 2.0
SAMPLE_RATE = 24000

PAUSE_PATTERN = re.compile(r"\[(?:jeda|pause)\s*:?\s*(\d+(?:[.,]\d+)?)\s*(?:s|detik|sec)?\]", re.IGNORECASE)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Edge TTS text-to-speech")
    parser.add_argument("text", nargs="?", help="Text to speak, '-' to read stdin, or a path ending in .txt")
    parser.add_argument("-i", "--input-file", help="Read text from this file (UTF-8)")
    parser.add_argument("-o", "--output", default="output/speech.mp3", help="Output MP3 path")
    parser.add_argument("-v", "--voice", default=DEFAULT_VOICE, help=f"Voice name (default: {DEFAULT_VOICE})")
    parser.add_argument("-r", "--rate", default="+0%", help="Speed, e.g. +10%% or -20%%")
    parser.add_argument("-p", "--pitch", default="+0Hz", help="Pitch, e.g. +20Hz or -10Hz")
    parser.add_argument("--volume", default="+0%", help="Volume, e.g. +20%%")
    parser.add_argument("--retries", type=int, default=RETRIES, help=f"Attempts on connection errors (default: {RETRIES})")
    parser.add_argument("--list-voices", action="store_true", help="List voices for Indonesian (id-ID)")
    return parser.parse_args()


def read_text(args: argparse.Namespace) -> str:
    if args.input_file:
        return Path(args.input_file).read_text(encoding="utf-8").strip()
    if args.text == "-":
        return sys.stdin.read().strip()
    if args.text and args.text.lower().endswith(".txt") and Path(args.text).is_file():
        return Path(args.text).read_text(encoding="utf-8").strip()
    return (args.text or "").strip()


def find_ffmpeg() -> str | None:
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        return shutil.which("ffmpeg")


def split_with_pauses(text: str) -> list[tuple[str, str | float]]:
    parts: list[tuple[str, str | float]] = []
    pos = 0
    for match in PAUSE_PATTERN.finditer(text):
        chunk = text[pos : match.start()].strip()
        if chunk:
            parts.append(("text", chunk))
        parts.append(("pause", float(match.group(1).replace(",", "."))))
        pos = match.end()
    tail = text[pos:].strip()
    if tail:
        parts.append(("text", tail))
    return parts


async def synth_segment(text: str, voice: str, rate: str, pitch: str, volume: str, out: Path, retries: int) -> None:
    last_error: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            communicate = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch, volume=volume)
            await communicate.save(str(out))
            return
        except (edge_tts.exceptions.EdgeTTSException, OSError) as exc:
            last_error = exc
            if attempt < retries:
                wait = BACKOFF_SECONDS * attempt
                print(f"Attempt {attempt}/{retries} failed ({type(exc).__name__}), retrying in {wait:.0f}s...", file=sys.stderr)
                await asyncio.sleep(wait)
    out.unlink(missing_ok=True)
    raise last_error  # type: ignore[misc]


def trim_silence(ffmpeg: str, src: Path, dst: Path) -> None:
    # Edge TTS pads each chunk with ~0.3s lead and ~0.9s tail silence;
    # strip both ends so [jeda N] really lasts N seconds.
    trim = ("silenceremove=start_periods=1:start_duration=0:start_threshold=-45dB"
            ":start_silence=0.03:detection=peak")
    subprocess.run(
        [ffmpeg, "-y", "-i", str(src), "-af", f"{trim},areverse,{trim},areverse",
         "-c:a", "libmp3lame", "-b:a", "48k", "-ar", str(SAMPLE_RATE), "-ac", "1", str(dst)],
        check=True, capture_output=True,
    )


def make_silence(ffmpeg: str, seconds: float, out: Path) -> None:
    subprocess.run(
        [ffmpeg, "-y", "-f", "lavfi", "-i", f"anullsrc=r={SAMPLE_RATE}:cl=mono", "-t", f"{seconds:.3f}",
         "-c:a", "libmp3lame", "-b:a", "48k", str(out)],
        check=True, capture_output=True,
    )


def concat_files(ffmpeg: str, files: list[Path], out: Path, workdir: Path) -> None:
    list_file = workdir / "concat.txt"
    lines = []
    for file in files:
        path = file.resolve().as_posix().replace("'", "'\\''")
        lines.append(f"file '{path}'")
    list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    subprocess.run(
        [ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(list_file),
         "-c:a", "libmp3lame", "-b:a", "48k", "-ar", str(SAMPLE_RATE), "-ac", "1", str(out)],
        check=True, capture_output=True,
    )


async def synthesize(text: str, voice: str, rate: str, pitch: str, volume: str, out: Path, retries: int) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    parts = split_with_pauses(text)
    has_pause = any(kind == "pause" for kind, _ in parts)

    if not has_pause:
        await synth_segment(text, voice, rate, pitch, volume, out, retries)
        print(f"Saved: {out} ({out.stat().st_size} bytes)")
        return

    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("Pause markers need ffmpeg. Install it with: .venv/Scripts/python -m pip install imageio-ffmpeg")

    workdir = Path(tempfile.mkdtemp(prefix="tts_parts_", dir=out.parent))
    try:
        files: list[Path] = []
        pause_count = 0
        for i, (kind, value) in enumerate(parts):
            if kind == "text":
                seg = workdir / f"seg_{i:03d}.mp3"
                await synth_segment(str(value), voice, rate, pitch, volume, seg, retries)
                trimmed = workdir / f"seg_{i:03d}_trim.mp3"
                trim_silence(ffmpeg, seg, trimmed)
                files.append(trimmed)
            else:
                sec = float(value)
                if sec <= 0:
                    continue
                sil = workdir / f"sil_{i:03d}.mp3"
                make_silence(ffmpeg, sec, sil)
                files.append(sil)
                pause_count += 1
        concat_files(ffmpeg, files, out, workdir)
        print(f"Saved: {out} ({out.stat().st_size} bytes, {pause_count} pause(s) inserted)")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


async def list_voices() -> None:
    voices = await edge_tts.list_voices()
    for v in voices:
        if v["Locale"].startswith("id-ID"):
            print(f"{v['ShortName']:<28} {v['Gender']:<6} {v.get('VoiceTag', {}).get('VoicePersonalities', '')}")


def main() -> int:
    args = parse_args()
    if args.list_voices:
        asyncio.run(list_voices())
        return 0
    text = read_text(args)
    if not text:
        print("No text given. Use --help for usage.", file=sys.stderr)
        return 1
    try:
        asyncio.run(synthesize(text, args.voice, args.rate, args.pitch, args.volume, Path(args.output), args.retries))
    except edge_tts.exceptions.EdgeTTSException as exc:
        print(f"Edge TTS error after retries: {exc}\nCheck your connection or try another voice.", file=sys.stderr)
        return 2
    except (RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"Audio stitching error: {exc}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
