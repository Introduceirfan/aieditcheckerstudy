#!/usr/bin/env python
"""Split naskah_asli.txt into one text file per person + a CSV manifest.

Output:
    scripts/001_nama_orang.txt   (narration text, intro stripped)
    manifest_narasi.csv          (no, nama, seksi, file, karakter, teks asli)
"""

import csv
import re
from pathlib import Path

ROOT = Path(__file__).parent
SOURCE = ROOT / "naskah_asli.txt"
OUT_DIR = ROOT / "scripts"
MANIFEST = ROOT / "manifest_narasi.csv"

ENTRY_RE = re.compile(r"^Harapan dari (.+?), dari section (.+?):\s*(.+)$")


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return slug or "tanpa_nama"


def normalize(text: str) -> str:
    text = re.sub(r"\bsection\b", "seksi", text, flags=re.IGNORECASE)
    text = re.sub(r"\bPT\b", "P T", text)
    text = re.sub(r"\bAccounting\b", "Akunting", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+([,.!?:])", r"\1", text)
    text = re.sub(r"\s{2,}", " ", text)
    return text.strip()


def main() -> None:
    entries = []
    for line in SOURCE.read_text(encoding="utf-8").splitlines():
        match = ENTRY_RE.match(line.strip())
        if match:
            entries.append((match.group(1).strip(), match.group(2).strip(), match.group(3).strip()))

    if not entries:
        raise SystemExit("No entries matched. Check naskah_asli.txt format.")

    OUT_DIR.mkdir(exist_ok=True)
    rows = []
    for i, (nama, seksi, wish) in enumerate(entries, start=1):
        stem = f"{i:03d}_{slugify(nama)}"
        narration = normalize(wish)
        (OUT_DIR / f"{stem}.txt").write_text(narration + "\n", encoding="utf-8")
        rows.append({
            "no": i,
            "nama": nama,
            "seksi": normalize(seksi),
            "file": f"{stem}.txt",
            "karakter": len(narration),
            "teks_narasi": narration,
            "teks_asli": wish,
        })

    with MANIFEST.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    total = sum(r["karakter"] for r in rows)
    print(f"Entries: {len(rows)}")
    print(f"Total narration chars: {total}")
    print(f"Avg per person: {total // len(rows)}")
    longest = max(rows, key=lambda r: r["karakter"])
    print(f"Longest: {longest['no']:03d} {longest['nama']} ({longest['karakter']} chars)")
    print(f"Wrote: {OUT_DIR} and {MANIFEST.name}")


if __name__ == "__main__":
    main()
