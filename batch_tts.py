#!/usr/bin/env python
"""Generate Edge TTS narration in small batches from naskah_natural.txt.

The script parses [01]..[73] (and optional [F-01]..) blocks, then generates
the next N entries that do not have an audio file yet. Run it again to
continue where the previous run stopped.

Examples:
    .venv/Scripts/python batch_tts.py                 # next 5 files
    .venv/Scripts/python batch_tts.py --count 5       # same, explicit
    .venv/Scripts/python batch_tts.py --start 6 --count 5
    .venv/Scripts/python batch_tts.py --include-bonus --count 3
    .venv/Scripts/python batch_tts.py --force --start 1 --count 5
"""

import argparse
import asyncio
import csv
import re
import sys
from datetime import datetime
from pathlib import Path

import edge_tts

import tts

ROOT = Path(__file__).parent
DEFAULT_NASKAH = ROOT / "naskah_natural.txt"
MANIFEST = ROOT / "manifest_generate.csv"

HEADER_RE = re.compile(r"^\[([0-9]+|F-[0-9]+)\]\s+(.+?)\s+\((.+)\)\s*$")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Batch Edge TTS from a script file")
    parser.add_argument("--naskah", default=str(DEFAULT_NASKAH), help="Script file path")
    parser.add_argument("--voice", default="id-ID-ArdiNeural", help="Voice name")
    parser.add_argument("--rate", default="-6%", help="Speech rate (default: -6%%)")
    parser.add_argument("--pitch", default="+0Hz", help="Pitch (default: +0Hz)")
    parser.add_argument("--volume", default="+0%", help="Volume (default: +0%%)")
    parser.add_argument("--start", type=int, help="1-based entry to start from (default: first missing)")
    parser.add_argument("--count", type=int, default=5, help="How many files this run (default: 5)")
    parser.add_argument("--delay", type=float, default=1.5, help="Seconds between requests (default: 1.5)")
    parser.add_argument("--retries", type=int, default=4, help="Attempts per file")
    parser.add_argument("--outdir", default="output", help="Output directory")
    parser.add_argument("--include-bonus", action="store_true", help="Include [F-01].. bonus entries")
    parser.add_argument("--force", action="store_true", help="Regenerate even if file exists")
    return parser.parse_args()


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return slug or "tanpa_nama"


def file_prefix(code: str) -> str:
    return f"{int(code):03d}" if code.isdigit() else code.replace("-", "")


def parse_naskah(path: Path, include_bonus: bool) -> list[dict]:
    entries: list[dict] = []
    current: dict | None = None
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        match = HEADER_RE.match(line)
        if match:
            code, nama, seksi = match.groups()
            current = {"kode": code, "nama": nama.strip(), "seksi": seksi.strip(), "parts": []}
            entries.append(current)
            continue
        if current and line and not line.startswith("==="):
            current["parts"].append(line)
    result = []
    for entry in entries:
        is_bonus = entry["kode"].startswith("F-")
        if is_bonus and not include_bonus:
            continue
        text = " ".join(entry["parts"]).strip()
        if not text:
            continue
        entry["teks"] = text
        entry["prefix"] = file_prefix(entry["kode"])
        entry["output"] = f"{entry['prefix']}_{slugify(entry['nama'])}.mp3"
        result.append(entry)
    return result


def load_manifest() -> dict[str, dict]:
    if not MANIFEST.exists():
        return {}
    with MANIFEST.open(encoding="utf-8-sig", newline="") as fh:
        return {row["kode"]: row for row in csv.DictReader(fh)}


def save_manifest(rows: dict[str, dict]) -> None:
    fields = ["kode", "nama", "seksi", "karakter", "file", "status", "bytes", "detik", "error", "waktu"]
    with MANIFEST.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        for key in sorted(rows, key=lambda k: (k.startswith("F"), int(re.sub(r"\D", "", k) or 0))):
            writer.writerow({f: rows[key].get(f, "") for f in fields})


def record(rows: dict[str, dict], entry: dict, out: Path, status: str, error: str = "") -> None:
    size = out.stat().st_size if out.exists() else 0
    rows[entry["kode"]] = {
        "kode": entry["kode"],
        "nama": entry["nama"],
        "seksi": entry["seksi"],
        "karakter": len(entry["teks"]),
        "file": out.name,
        "status": status,
        "bytes": size,
        "detik": round(size / 6000, 1) if size else 0,  # Edge TTS is 48 kbps CBR
        "error": error,
        "waktu": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


async def run() -> int:
    args = parse_args()
    naskah = Path(args.naskah)
    if not naskah.exists():
        print(f"Naskah not found: {naskah}", file=sys.stderr)
        return 1

    entries = parse_naskah(naskah, args.include_bonus)
    outdir = ROOT / args.outdir
    outdir.mkdir(exist_ok=True)
    rows = load_manifest()

    def out_path(entry: dict) -> Path:
        return outdir / entry["output"]

    start = args.start
    if start is None:
        for i, entry in enumerate(entries, start=1):
            path = out_path(entry)
            if args.force or not path.exists() or path.stat().st_size == 0:
                start = i
                break
        if start is None:
            print("All entries already generated. Use --force to regenerate.")
            return 0

    if not 1 <= start <= len(entries):
        print(f"--start must be between 1 and {len(entries)}", file=sys.stderr)
        return 1

    batch = entries[start - 1 : start - 1 + args.count]
    print(f"Batch: entries {start}-{start + len(batch) - 1} of {len(entries)}")
    for entry in batch:
        print(f"  [{entry['kode']}] {entry['nama']} ({entry['seksi']}) -> {entry['output']}")

    generated = skipped = 0
    for i, entry in enumerate(batch):
        out = out_path(entry)
        if out.exists() and out.stat().st_size > 0 and not args.force:
            print(f"Skip existing: {out.name}")
            record(rows, entry, out, "skipped")
            skipped += 1
            continue
        try:
            await tts.synthesize(entry["teks"], args.voice, args.rate, args.pitch, args.volume, out, args.retries)
        except (edge_tts.exceptions.EdgeTTSException, OSError, RuntimeError) as exc:
            print(f"FAILED [{entry['kode']}] {entry['nama']}: {exc}", file=sys.stderr)
            record(rows, entry, out, "failed", str(exc))
            save_manifest(rows)
            print("Stopping this batch. Wait a minute, then rerun the same command to resume.", file=sys.stderr)
            return 2
        record(rows, entry, out, "generated")
        save_manifest(rows)
        generated += 1
        if i < len(batch) - 1:
            await asyncio.sleep(args.delay)

    save_manifest(rows)
    done = sum(1 for e in entries if out_path(e).exists() and out_path(e).stat().st_size > 0)
    print(f"Done: {generated} generated, {skipped} skipped. Progress: {done}/{len(entries)}")
    if done < len(entries):
        print("Next: rerun the same command to continue with the next files.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))
