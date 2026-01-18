#!/usr/bin/env python3
"""Copy photos into Commercial/Editorial/Reject folders using stock analysis CSV.

The script expects a CSV with at least two columns: ``filename`` and ``editorial``.
Photos are located under the folder provided via ``--photos``. A sibling output
folder named ``<photos-folder>-sorted`` (or a user-provided ``--output``) is
created automatically, containing three subfolders: Commercial, Editorial, and
Reject. Files are copied, not moved.
"""

from __future__ import annotations

import argparse
import csv
import shutil
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, Tuple

CSV_PATH = Path("stock_analysis.csv")

EDITORIAL_BUCKETS = {
    "yes": "Editorial",
    "no": "Commercial",
    "reject": "Reject",
}

REQUIRED_COLUMNS = {"filename", "editorial"}
SUPPORTED_EXTENSIONS = {".jpg"}


@dataclass(frozen=True)
class Assignment:
    filename: str
    bucket: str


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Copy photos into Commercial/Editorial/Reject folders based on the CSV 'editorial' column.",
    )
    parser.add_argument(
        "--photos",
        required=True,
        help="Folder that contains the source photos to classify.",
    )
    parser.add_argument(
        "--output",
        help="Optional output folder. Defaults to '<photos>-sorted' next to the source folder.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Only print what would happen without copying files.",
    )
    return parser.parse_args()


def normalize_column_map(fieldnames: Iterable[str]) -> Dict[str, str]:
    mapping: Dict[str, str] = {}
    for name in fieldnames:
        mapping[name.lower().strip()] = name
    return mapping


def classify_editorial(value: str) -> str | None:
    normalized = (value or "").strip().lower()
    bucket = EDITORIAL_BUCKETS.get(normalized)
    return bucket


def load_assignments(csv_path: Path) -> Tuple[list[Assignment], Counter]:
    if not csv_path.is_file():
        raise FileNotFoundError(f"CSV file not found: {csv_path}")

    assignments: list[Assignment] = []
    stats: Counter = Counter()
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise ValueError("CSV file has no headers")
        column_map = normalize_column_map(reader.fieldnames)
        missing = REQUIRED_COLUMNS - set(column_map.keys())
        if missing:
            raise ValueError(
                f"CSV is missing required columns: {', '.join(sorted(missing))}. Present columns: {reader.fieldnames}"
            )
        filename_col = column_map["filename"]
        editorial_col = column_map["editorial"]

        for row in reader:
            filename = (row.get(filename_col) or "").strip()
            editorial_value = row.get(editorial_col, "")
            if not filename:
                stats["skipped_empty_filename"] += 1
                continue
            bucket = classify_editorial(editorial_value)
            assignments.append(Assignment(filename=filename, bucket=bucket))
            stats[bucket or "unknown"] += 1
    return assignments, stats


def index_photos(photo_root: Path) -> Dict[str, Path]:
    if not photo_root.exists():
        raise FileNotFoundError(f"Photo folder not found: {photo_root}")
    if not photo_root.is_dir():
        raise NotADirectoryError(f"Photo path is not a directory: {photo_root}")

    index: Dict[str, Path] = {}
    for path in photo_root.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
            continue
        key = path.name.lower()
        if key in index:
            # Keep the first occurrence and warn via print so the user can resolve duplicates.
            print(f"⚠️  Duplicate filename detected, keeping first occurrence: {path.name} ({path})")
            continue
        index[key] = path
    if not index:
        raise FileNotFoundError(f"No supported image files found under {photo_root}")
    return index


def ensure_output_structure(photo_root: Path, custom_output: str | None) -> Path:
    if custom_output:
        output_root = Path(custom_output).expanduser().resolve()
    else:
        output_root = photo_root.parent / f"{photo_root.name}-sorted"
    output_root.mkdir(parents=True, exist_ok=True)
    for bucket in {"Commercial", "Editorial", "Reject"}:
        (output_root / bucket).mkdir(exist_ok=True)
    return output_root


def resolve_destination(dest_dir: Path, filename: str) -> Path:
    dest_path = dest_dir / filename
    if not dest_path.exists():
        return dest_path
    stem = dest_path.stem
    suffix = dest_path.suffix
    counter = 1
    while True:
        candidate = dest_dir / f"{stem}_{counter}{suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def copy_files(
    assignments: Iterable[Assignment],
    photo_index: Dict[str, Path],
    output_root: Path,
    dry_run: bool,
) -> Tuple[int, int]:
    copied = 0
    missing = 0
    for assignment in assignments:
        source = photo_index.get(assignment.filename.lower())
        if source is None:
            missing += 1
            print(f"❌ Missing photo for '{assignment.filename}' (bucket {assignment.bucket})")
            continue
        dest_dir = output_root / assignment.bucket if assignment.bucket else output_root
        dest_path = resolve_destination(dest_dir, source.name)
        if dry_run:
            print(f"[DRY-RUN] {source} -> {dest_path}")
        else:
            shutil.copy2(source, dest_path)
            print(f"✅ Copied {source.name} → {assignment.bucket}/")
        copied += 1
    return copied, missing


def main() -> None:
    args = parse_args()
    csv_path = CSV_PATH
    photo_root = Path(args.photos).expanduser().resolve()

    print(f"📄 CSV file: {csv_path}")
    print(f"🖼️  Source photos: {photo_root}")
    assignments, csv_stats = load_assignments(csv_path)
    print(
        f"➡️  Loaded {len(assignments)} assignments "
        f"(Commercial: {csv_stats.get('Commercial', 0)}, "
        f"Editorial: {csv_stats.get('Editorial', 0)}, "
        f"Reject: {csv_stats.get('Reject', 0)}, "
        f"Unknown: {csv_stats.get('unknown', 0)})"
    )

    photo_index = index_photos(photo_root)
    print(f"📚 Indexed {len(photo_index)} photos under {photo_root}")

    output_root = ensure_output_structure(photo_root, args.output)
    print(f"📁 Output folder: {output_root}")

    copied, missing = copy_files(assignments, photo_index, output_root, args.dry_run)

    print("\n===== SUMMARY =====")
    print(f"Files copied: {copied}")
    print(f"Files missing: {missing}")
    if missing:
        print("Some rows referenced files that were not found. Please double-check the CSV and photo folder.")
    if args.dry_run:
        print("(Dry-run mode: no files were actually copied.)")


if __name__ == "__main__":
    main()
