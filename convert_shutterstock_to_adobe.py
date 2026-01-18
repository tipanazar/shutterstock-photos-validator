#!/usr/bin/env python3
"""Convert a Shutterstock-formatted CSV into the Adobe Stock CSV template."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from typing import Dict, Iterable, List, Tuple

ADOBE_HEADERS = ("Filename", "Title", "Keywords", "Category", "Releases")
DEFAULT_OUTPUT_SUFFIX = "_adobe.csv"
RELEASE_COLUMN_CANDIDATES = (
    "Releases",
    "Release",
    "Model Release",
    "Property Release",
    "ModelRelease",
    "PropertyRelease",
)

DEFAULT_CATEGORY_MAP = {
    "animals": 1,
    "animals/wildlife": 1,
    "wildlife": 1,
    "buildings": 2,
    "architecture": 2,
    "buildings/landmarks": 2,
    "landmarks": 2,
    "business": 3,
    "drinks": 4,
    "environment": 5,
    "nature": 11,
    "landscape": 11,
    "parks": 11,
    "parks/outdoor": 11,
    "outdoor": 11,
    "lifestyle": 12,
    "people": 13,
    "plants": 14,
    "flowers": 14,
    "culture": 15,
    "religion": 15,
    "culture and religion": 15,
    "technology": 19,
    "transport": 20,
    "transportation": 20,
    "travel": 21,
    "sports": 18,
    "sports/recreation": 18,
    "recreation": 18,
    "industrial": 10,
    "industry": 10,
    "healthcare": 16,
    "medical": 16,
    "healthcare/medical": 16,
    "science": 16,
    "miscellaneous": 5,
    "nature & landscape": 11,
    "technology & science": 19,
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Read a Shutterstock CSV export and emit a CSV that follows the Adobe Stock "
            "metadata template."
        )
    )
    parser.add_argument(
        "input_csv",
        nargs="?",
        default="shutterstock_upload.csv",
        help="Path to the Shutterstock-formatted CSV (default: shutterstock_upload.csv)",
    )
    parser.add_argument(
        "--output",
        "-o",
        default=None,
        help=(
            "Optional output CSV path. Defaults to <input_stem>_adobe.csv next to the input file."
        ),
    )
    parser.add_argument(
        "--category-map",
        type=Path,
        help="Optional JSON file that maps Shutterstock category labels to Adobe category numbers.",
    )
    parser.add_argument(
        "--default-category",
        type=int,
        default=11,
        help="Adobe category ID to use when a label cannot be mapped (default: 11 Landscape).",
    )
    parser.add_argument(
        "--max-title-length",
        type=int,
        default=70,
        help="Trim titles to this many characters to satisfy Adobe's 70 character limit.",
    )
    parser.add_argument(
        "--max-keywords",
        type=int,
        default=50,
        help="Limit keywords to this many entries (Adobe allows up to 50).",
    )
    return parser.parse_args()


def load_category_map(custom_map_path: Path | None) -> Dict[str, int]:
    mapping = {key.lower(): value for key, value in DEFAULT_CATEGORY_MAP.items()}
    if custom_map_path:
        data = json.loads(custom_map_path.read_text(encoding="utf-8"))
        for key, value in data.items():
            mapping[key.lower()] = int(value)
    return mapping


def read_rows(path: Path) -> List[dict]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise SystemExit("CSV is missing headers.")
        rows: List[dict] = []
        for row in reader:
            row.pop(None, None)
            rows.append(row)
    return rows


def pick_release_column(rows: Iterable[dict]) -> str | None:
    if not rows:
        return None
    first_row = rows[0]
    for candidate in RELEASE_COLUMN_CANDIDATES:
        if candidate in first_row:
            return candidate
    return None


def sanitize_title(description: str, max_length: int) -> str:
    cleaned = " ".join(description.replace(",", " ").split()).strip()
    if len(cleaned) <= max_length:
        return cleaned
    return cleaned[:max_length].rstrip()


def normalize_keywords(raw: str, max_keywords: int) -> str:
    tokens = [token.strip() for token in raw.split(",")]
    unique: List[str] = []
    seen = set()
    for token in tokens:
        if not token:
            continue
        lowered = token.lower()
        if lowered in seen:
            continue
        seen.add(lowered)
        unique.append(token)
        if len(unique) >= max_keywords:
            break
    return ", ".join(unique)


def resolve_category(raw_categories: str, mapping: Dict[str, int], default_id: int) -> Tuple[str, List[str]]:
    if not raw_categories:
        return str(default_id), []
    unmapped: List[str] = []
    for label in raw_categories.split(","):
        normalized = label.strip().lower()
        if not normalized:
            continue
        if normalized in mapping:
            return str(mapping[normalized]), []
        unmapped.append(label.strip())
    return str(default_id), unmapped


def convert_rows(
    rows: Iterable[dict],
    mapping: Dict[str, int],
    default_category: int,
    title_limit: int,
    keyword_limit: int,
    release_column: str | None,
) -> Tuple[List[dict], List[str]]:
    converted: List[dict] = []
    unresolved_categories: List[str] = []
    for row in rows:
        filename = (row.get("Filename", "") or "").strip()
        description = row.get("Description", "") or ""
        keywords = row.get("Keywords", "") or ""
        raw_categories = row.get("Categories", "") or ""
        release_value = (row.get(release_column, "") if release_column else "") or ""

        category_value, missing_labels = resolve_category(raw_categories, mapping, default_category)
        unresolved_categories.extend(missing_labels)

        converted.append(
            {
                "Filename": filename,
                "Title": sanitize_title(description, title_limit),
                "Keywords": normalize_keywords(keywords, keyword_limit),
                "Category": category_value,
                "Releases": release_value.strip(),
            }
        )
    return converted, unresolved_categories


def write_rows(path: Path, rows: Iterable[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=ADOBE_HEADERS, quoting=csv.QUOTE_MINIMAL)
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    args = parse_args()
    input_path = Path(args.input_csv)
    if not input_path.exists():
        raise SystemExit(f"File not found: {input_path}")

    rows = read_rows(input_path)
    category_map = load_category_map(args.category_map)
    release_column = pick_release_column(rows)

    converted_rows, unresolved = convert_rows(
        rows,
        category_map,
        args.default_category,
        args.max_title_length,
        args.max_keywords,
        release_column,
    )

    output_path = Path(args.output) if args.output else input_path.with_name(
        f"{input_path.stem}{DEFAULT_OUTPUT_SUFFIX}"
    )
    write_rows(output_path, converted_rows)

    print(f"Wrote {len(converted_rows)} rows to {output_path}.")
    if unresolved:
        missing = sorted({label for label in unresolved if label})
        if missing:
            print(
                "Unmapped categories detected (using default for these labels): "
                + ", ".join(missing)
            )


if __name__ == "__main__":
    main()
