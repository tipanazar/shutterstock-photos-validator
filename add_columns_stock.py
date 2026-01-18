#!/usr/bin/env python3
"""Add Shutterstock compliance columns to a CSV export."""

from __future__ import annotations

import argparse
import csv
from pathlib import Path
from typing import Iterable, List

DEFAULT_COLUMNS = ("Mature content", "illustration")
DEFAULT_VALUE = "no"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Append Shutterstock-required columns to an existing CSV. "
            "New columns are filled with the constant value 'no'."
        )
    )
    parser.add_argument(
        "csv_path",
        nargs="?",
        default="stock_analysis.csv",
        help="Path to the CSV file to update (default: stock_analysis.csv)",
    )
    parser.add_argument(
        "--output",
        "-o",
        default=None,
        help="Optional path to write the updated CSV. Defaults to in-place overwrite.",
    )
    parser.add_argument(
        "--value",
        default=DEFAULT_VALUE,
        help="Value to populate inside the added columns (default: 'no').",
    )
    return parser.parse_args()


def ensure_columns(fieldnames: List[str], rows: List[dict], columns: Iterable[str], value: str) -> List[str]:
    updated_fields = list(fieldnames)
    for column in columns:
        if column not in updated_fields:
            updated_fields.append(column)
        for row in rows:
            row[column] = value
    return updated_fields


def main() -> None:
    args = parse_args()
    csv_path = Path(args.csv_path)
    if not csv_path.exists():
        raise SystemExit(f"File not found: {csv_path}")

    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = reader.fieldnames
        if not fieldnames:
            raise SystemExit("CSV is missing headers.")
        rows: List[dict] = []
        for row in reader:
            row.pop(None, None)
            rows.append(row)

    new_fieldnames = ensure_columns(fieldnames, rows, DEFAULT_COLUMNS, args.value)

    output_path = Path(args.output) if args.output else csv_path
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with output_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=new_fieldnames, quoting=csv.QUOTE_ALL)
        writer.writeheader()
        writer.writerows(rows)

    print(
        f"Updated {output_path} with columns {', '.join(DEFAULT_COLUMNS)} "
        f"set to '{args.value}'."
    )


if __name__ == "__main__":
    main()
