#!/usr/bin/env python3
"""
Scan filenames listed in stock_analysis.csv and report which files are missing
from the new-sorted/ directory (searching recursively under part 1/ and part 2/).

Usage: python check_missing_in_new_sorted.py

Assumptions:
- CSV has a header column named "filename".
- We compare by basename (e.g., "IMG_123.jpg"), regardless of subfolder placement.
"""

import csv
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CSV_PATH = ROOT / "stock_analysis.csv"
NEW_SORTED_DIR = ROOT / "new-sorted"

# PART_DIRS = [NEW_SORTED_DIR / "part 1", NEW_SORTED_DIR / "part 2"]
PART_DIRS = [NEW_SORTED_DIR]


def read_csv_filenames(csv_path: Path) -> tuple[list[str], set[str]]:
    if not csv_path.exists():
        print(f"ERROR: CSV not found: {csv_path}", file=sys.stderr)
        sys.exit(1)
    filenames_list: list[str] = []
    filenames_set: set[str] = set()
    with csv_path.open("r", newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if "filename" not in reader.fieldnames:
            print("ERROR: CSV missing 'filename' column.", file=sys.stderr)
            sys.exit(1)
        for row in reader:
            name = (row.get("filename") or "").strip()
            if not name:
                continue
            base = os.path.basename(name)
            filenames_list.append(base)
            filenames_set.add(base)
    return filenames_list, filenames_set


def list_existing_basenames(dirs: list[Path]) -> set[str]:
    basenames: set[str] = set()
    for d in dirs:
        if not d.exists():
            # Skip non-existing part directories gracefully
            continue
        for root, _, files in os.walk(d):
            for fn in files:
                # Skip hidden/system files (e.g., .DS_Store)
                if fn.startswith('.'):
                    continue
                basenames.add(os.path.basename(fn))
    return basenames


def main() -> int:
    csv_list, csv_names = read_csv_filenames(CSV_PATH)
    existing_names = list_existing_basenames(PART_DIRS)

    missing = sorted(n for n in csv_names if n not in existing_names)
    extras = sorted(n for n in existing_names if n not in csv_names)

    print("Summary:")
    # Unique entries vs total rows (to reveal duplicates)
    print(f"- CSV rows: {len(csv_list)}")
    print(f"- CSV unique filenames: {len(csv_names)}")
    print(f"- Files in new-sorted: {len(existing_names)}")
    print(f"- Missing from new-sorted: {len(missing)}")
    if missing:
        print("Missing filenames:")
        for n in missing:
            print(f"  - {n}")
    else:
        print("No files missing. ✅")

    if extras:
        print(f"\nNote: {len(extras)} file(s) exist in new-sorted but not in the CSV:")
        for n in extras:
            print(f"  + {n}")

    # Report duplicates in CSV, if any
    from collections import Counter
    counts = Counter(csv_list)
    dups = [n for n, c in counts.items() if c > 1]
    if dups:
        print("\nDuplicates in CSV (same filename appears multiple rows):")
        for n in sorted(dups):
            print(f"  * {n} (x{counts[n]})")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
