#!/usr/bin/env python3
"""
Analyze photos for Shutterstock readiness using Gemini 2.5 Pro.

The script extracts EXIF metadata (GPS coordinates, date, camera info), compresses
imagery, batches five assets per request to Gemini, and prompts the model to
classify each file as commercial, editorial, or rejected. Results are exported to
CSV with the required Shutterstock columns.

Usage:
    python analyze_photos.py --input-folder test-19-photos --output stock_analysis.csv
"""

from __future__ import annotations

import argparse
import base64
import csv
import io
import json
import logging
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import google.generativeai as genai
from google.ai import generativelanguage as glm
from google.api_core import exceptions as gcloud_exceptions
from json_repair import repair_json
from geopy.geocoders import Nominatim
from geopy.exc import GeocoderServiceError, GeocoderUnavailable
from PIL import ExifTags, Image

Image.MAX_IMAGE_PIXELS = None

# Constants
# API_KEY = "AIzaSyD805HBpBcx0wSqFBsQpRe1XhoTX9T-Lg4" # secondary
API_KEY = "AIzaSyCAWEklwWNZVBwI-K_hDv7hR7sZShzA35k" # main
SUPPORTED_EXTENSIONS = {".jpg", ".jpeg"}
BATCH_SIZE = 5
MAX_REQUESTS_PER_MINUTE = 2
RATE_LIMIT_WINDOW_SECONDS = 60.0
RATE_LIMIT_SAFETY_BUFFER = 2.0
JPEG_QUALITY = 100
CHUNK_RETRIES = 5
CHUNK_RETRY_DELAY = 10.0
MAX_OUTPUT_TOKENS = 4096
LANDSCAPE_MAX = (4000, 3000)
PORTRAIT_MAX = (3000, 4000)
SHUTTERSTOCK_CATEGORIES = [
    "Abstract",
    "Animals/Wildlife",
    "Arts",
    "Backgrounds/Textures",
    "Beauty/Fashion",
    "Buildings/Landmarks",
    "Business/Finance",
    "Celebrities",
    "Education",
    "Food and Drink",
    "Healthcare/Medical",
    "Holidays",
    "Industrial",
    "Interiors",
    "Miscellaneous",
    "Nature",
    "Objects",
    "Parks/Outdoor",
    "People",
    "Religion",
    "Science",
    "Signs/Symbols",
    "Sports/Recreation",
    "Technology",
    "Transportation",
    "Vintage",
]

OUTPUT_HEADERS = [
    "filename",
    "analyzes-description",
    "description",
    "keywords",
    "categories",
    "editorial",
]

PARSER_LOG_PATH = Path("parser-logs.txt")

RESPONSE_SCHEMA = glm.Schema(
    type=glm.Type.ARRAY,
    items=glm.Schema(
        type=glm.Type.OBJECT,
        properties={
            "filename": glm.Schema(type=glm.Type.STRING),
            "analyzes-description": glm.Schema(type=glm.Type.STRING),
            "description": glm.Schema(type=glm.Type.STRING),
            "keywords": glm.Schema(
                type=glm.Type.ARRAY,
                items=glm.Schema(type=glm.Type.STRING),
            ),
            "categories": glm.Schema(
                type=glm.Type.ARRAY,
                items=glm.Schema(type=glm.Type.STRING),
            ),
            "editorial": glm.Schema(type=glm.Type.STRING),
        },
        required=[
            "filename",
            "analyzes-description",
            "description",
            "keywords",
            "categories",
            "editorial",
        ],
    ),
)

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%H:%M:%S",
)

# Mapping tag IDs to their string names (cached once)
EXIF_TAGS = {tag_id: tag_name for tag_id, tag_name in ExifTags.TAGS.items()}
GPS_TAGS = {tag_id: tag_name for tag_id, tag_name in ExifTags.GPSTAGS.items()}
GPS_INFO_TAG = 0x8825


def load_api_key() -> str:
    return API_KEY


def write_parser_log(message: str) -> None:
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with PARSER_LOG_PATH.open("a", encoding="utf-8") as log_file:
        log_file.write(f"{timestamp} | {message}\n")


@dataclass
class PhotoPayload:
    filename: str
    path: Path
    capture_date: Optional[str]
    human_date: Optional[str]
    gps_lat: Optional[float]
    gps_lon: Optional[float]
    gps_address: Optional[str]
    camera_make: Optional[str]
    camera_model: Optional[str]
    width: Optional[int]
    height: Optional[int]
    orientation: str
    compressed_jpeg: bytes

    def summarize(self) -> str:
        parts = [
            f"Filename: {self.filename}",
            f"Date from filename: {self.capture_date or 'unknown'}",
            f"Human-readable date: {self.human_date or 'unknown'}",
            f"Orientation: {self.orientation}",
        ]
        if self.gps_address:
            parts.append(f"Approximate address: {self.gps_address}")
        return " | ".join(parts)


class ReverseGeocoder:
    def __init__(self) -> None:
        self._geolocator = Nominatim(user_agent="shutterstock-photo-analyzer", timeout=10)
        self._cache: Dict[str, str] = {}

    def lookup(self, lat: Optional[float], lon: Optional[float]) -> Optional[str]:
        if lat is None or lon is None:
            return None
        cache_key = f"{round(lat, 4)}_{round(lon, 4)}"
        if cache_key in self._cache:
            return self._cache[cache_key]
        try:
            location = self._geolocator.reverse((lat, lon), language="en", exactly_one=True)
        except (GeocoderUnavailable, GeocoderServiceError) as exc:
            logging.warning("Reverse geocode failed for %.5f, %.5f: %s", lat, lon, exc)
            return None
        if location:
            self._cache[cache_key] = location.address
            time.sleep(1)  # be gentle with Nominatim
            return location.address
        return None


class RateLimiter:
    def __init__(self, max_requests: int, window_seconds: float, safety_buffer: float = 0.0) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.safety_buffer = safety_buffer
        self._timestamps: List[float] = []

    def _prune(self) -> None:
        cutoff = time.time() - self.window_seconds
        self._timestamps = [ts for ts in self._timestamps if ts >= cutoff]

    def wait_for_slot(self) -> None:
        while True:
            self._prune()
            if len(self._timestamps) < self.max_requests:
                return
            oldest = self._timestamps[0]
            target = oldest + self.window_seconds + self.safety_buffer
            sleep_for = target - time.time()
            if sleep_for <= 0:
                self._timestamps.pop(0)
                continue
            wait_time = max(sleep_for, 0.0)
            logging.info("Cooling down %.1fs to respect RPM limits", wait_time)
            time.sleep(wait_time)

    def mark(self) -> None:
        self._prune()
        self._timestamps.append(time.time())


def chunked(seq: Sequence[PhotoPayload], size: int) -> List[List[PhotoPayload]]:
    return [list(seq[i : i + size]) for i in range(0, len(seq), size)]


def infer_date_from_filename(filename: str) -> Optional[datetime]:
    match = re.search(r"(19|20)\d{6}", filename)
    if not match:
        return None
    try:
        return datetime.strptime(match.group(0), "%Y%m%d")
    except ValueError:
        return None


def _ratio_to_float(component: Any) -> float:
    if isinstance(component, tuple):
        if len(component) == 2:
            num, denom = component
            denom = float(denom) if denom else 1.0
            return float(num) / denom
        # Sometimes Pillow returns (value,) tuples
        if len(component) == 1:
            return _ratio_to_float(component[0])
    if hasattr(component, "numerator") and hasattr(component, "denominator"):
        denom = float(component.denominator) if component.denominator else 1.0
        return float(component.numerator) / denom
    return float(component)


def convert_to_degrees(value: Any) -> Optional[float]:
    try:
        if len(value) != 3:
            return None
        d, m, s = value
        deg = _ratio_to_float(d)
        minutes = _ratio_to_float(m)
        seconds = _ratio_to_float(s)
        return deg + (minutes / 60.0) + (seconds / 3600.0)
    except Exception:
        return None


def detect_orientation(width: Optional[int], height: Optional[int]) -> str:
    if width is None or height is None:
        return "landscape"
    return "landscape" if width >= height else "portrait"


def extract_gps(exif: Dict[str, Any]) -> tuple[Optional[float], Optional[float]]:
    gps_info = exif.get("GPSInfo")
    if not gps_info or not isinstance(gps_info, dict):
        return None, None
    gps_data: Dict[str, Any] = {}
    for key, val in gps_info.items():
        if isinstance(key, str):
            tag_name = key
        else:
            tag_name = GPS_TAGS.get(key)
        if tag_name:
            gps_data[tag_name] = val
    lat_value = gps_data.get("GPSLatitude")
    lat_ref = gps_data.get("GPSLatitudeRef")
    lon_value = gps_data.get("GPSLongitude")
    lon_ref = gps_data.get("GPSLongitudeRef")
    if not (lat_value and lat_ref and lon_value and lon_ref):
        return None, None
    lat = convert_to_degrees(lat_value)
    lon = convert_to_degrees(lon_value)
    if lat is None or lon is None:
        return None, None
    if lat_ref in ("S", "s"):
        lat = -lat
    if lon_ref in ("W", "w"):
        lon = -lon
    return lat, lon


def extract_exif(path: Path) -> tuple[Dict[str, Any], Optional[int], Optional[int]]:
    try:
        with Image.open(path) as img:
            width, height = img.size
            exif_raw = img.getexif()
    except Exception as exc:
        logging.warning("Failed to read EXIF for %s: %s", path.name, exc)
        return {}, None, None
    exif_dict: Dict[str, Any] = {}
    for tag_id, value in exif_raw.items():
        tag_name = EXIF_TAGS.get(tag_id, tag_id)
        exif_dict[tag_name] = value
    try:
        gps_ifd = exif_raw.get_ifd(GPS_INFO_TAG)
    except Exception:
        gps_ifd = None
    if gps_ifd:
        gps_dict = {}
        for key, val in gps_ifd.items():
            tag_name = GPS_TAGS.get(key, key)
            gps_dict[tag_name] = val
        exif_dict["GPSInfo"] = gps_dict
    return exif_dict, width, height


def compress_image(path: Path, orientation: str) -> bytes:
    max_w, max_h = LANDSCAPE_MAX if orientation == "landscape" else PORTRAIT_MAX
    with Image.open(path) as img:
        img = img.convert("RGB")
        img.thumbnail((max_w, max_h))
        buffer = io.BytesIO()
        img.save(buffer, format="JPEG", quality=JPEG_QUALITY, optimize=True)
        return buffer.getvalue()


def build_payloads(folder: Path, geocoder: ReverseGeocoder) -> List[PhotoPayload]:
    payloads: List[PhotoPayload] = []
    for path in sorted(folder.iterdir()):
        if not path.is_file() or path.suffix.lower() not in SUPPORTED_EXTENSIONS:
            continue
        exif, width, height = extract_exif(path)
        lat, lon = extract_gps(exif)
        if lat is not None and lon is not None:
            address = geocoder.lookup(lat, lon)
        else:
            address = None
        capture_dt = infer_date_from_filename(path.name)
        human_date = capture_dt.strftime("%B %d, %Y") if capture_dt else None
        iso_date = capture_dt.strftime("%Y-%m-%d") if capture_dt else None
        orientation = detect_orientation(width, height)
        payload = PhotoPayload(
            filename=path.name,
            path=path,
            capture_date=iso_date,
            human_date=human_date,
            gps_lat=lat,
            gps_lon=lon,
            gps_address=address,
            camera_make=exif.get("Make"),
            camera_model=exif.get("Model"),
            width=width,
            height=height,
            orientation=orientation,
            compressed_jpeg=compress_image(path, orientation),
        )
        payloads.append(payload)
        write_parser_log(f"Prepared {payload.summarize()}")
    if not payloads:
        logging.error("No supported photos found in %s", folder)
        raise SystemExit(1)
    return payloads


def strip_code_fences(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9]*", "", text)
        text = re.sub(r"```$", "", text)
    return text.strip()


def normalize_keywords(value: Any) -> str:
    if isinstance(value, str):
        items = [item.strip() for item in re.split(r"[,;]", value) if item.strip()]
    else:
        items = [str(item).strip() for item in value or [] if str(item).strip()]
    return ", ".join(dict.fromkeys(items))[:512]


def normalize_categories(value: Any) -> str:
    if isinstance(value, str):
        raw = [item.strip() for item in value.split(",")]
    else:
        raw = [str(item).strip() for item in value or []]
    filtered: List[str] = []
    for item in raw:
        if item in SHUTTERSTOCK_CATEGORIES and item not in filtered:
            filtered.append(item)
    if not filtered and SHUTTERSTOCK_CATEGORIES:
        filtered.append("Miscellaneous")
    return ", ".join(filtered[:2])


def ensure_editorial_value(value: Any) -> str:
    normalized = str(value).strip().lower()
    if normalized not in {"yes", "no", "reject"}:
        return "reject"
    return normalized


def extract_response_text(response: genai.types.GenerateContentResponse) -> str:
    candidates = getattr(response, "candidates", None) or []
    for candidate in candidates:
        content = getattr(candidate, "content", None)
        if not content:
            continue
        parts = getattr(content, "parts", None) or []
        texts: List[str] = []
        for part in parts:
            text = getattr(part, "text", None)
            if text:
                texts.append(text)
        if texts:
            return "".join(texts)
    raise ValueError("Gemini response did not contain any text parts")


def build_prompt_header(batch_size: int) -> str:
    return (
        "You are a Shutterstock compliance reviewer and metadata copywriter. "
        "For each photo you receive, decide if it is Commercial, Editorial, or must be Rejected. "
        "If Editorial, descriptions MUST follow 'City, State / Country - Month Day Year: Description'. "
        "Clean nature or landscape imagery without recognizable people, signage, or trademarked architecture should default to editorial=no (commercial). "
        "Only use editorial=reject when you explicitly describe a concrete Shutterstock policy violation that cannot be resolved by the contributor. "
    "Select at most TWO Shutterstock categories per photo strictly from this list: "
    f"{', '.join(SHUTTERSTOCK_CATEGORIES)}. "
        f"There are exactly {batch_size} photos in this batch. "
        f"Return JSON ONLY as an array of length {batch_size}, with one object per photo in the same order they were provided. "
        "Return JSON ONLY (no prose) formatted as an array where each entry is an object with the keys: "
        "filename, analyzes-description (short reasoning), description (approved copy), keywords (list of up to 49 single or two-word phrases), "
        "categories (list), editorial (yes|no|reject). Use editorial=yes for Editorial imagery, editorial=no for Commercial-ready assets, and editorial=reject if it violates policies. "
        "Explain rejection reasons in analyzes-description. Use all metadata provided when deciding. "
    "Even when you choose editorial=reject, you MUST still provide a rich description, keywords list, and up to two categories so the asset can be used later without re-prompting. "
    "Use editorial=reject ONLY when the asset clearly violates Shutterstock policies (e.g., illegal content, explicit IP issues, impossible technical flaws). Scenic top-down coastal, forest, or travel imagery with no identifiable private property should be approved for commercial use (editorial=no). If you describe an image as suitable for commercial or editorial use, editorial must be no or yes accordingly—never contradict yourself. "
        "Never reject solely because the capture date appears to be in the future relative to today—assume the metadata date is correct. "
        "All photos are already oriented correctly. Do NOT reject or flag orientation issues under any circumstance—always proceed as if the rotation is correct. "
        "Every filename in the response MUST exactly match one of the provided filenames, and no filenames may be omitted or repeated."
    )


def build_prompt_for_payload(payload: PhotoPayload, idx: int) -> str:
    sections = [
        f"Photo {idx + 1}: {payload.filename}",
        payload.summarize(),
        "Shot date (from filename): " + (payload.human_date or "unknown"),
    ]
    return "\n".join(sections)


def b64_image(data: bytes) -> str:
    return base64.b64encode(data).decode("utf-8")


def call_gemini(
    model: genai.GenerativeModel,
    payloads: Sequence[PhotoPayload],
    rate_limiter: RateLimiter,
    batch_index: int,
    total_batches: int,
    retries: int = 2,
    retry_delay: float = 5.0,
) -> List[Dict[str, Any]]:
    header = build_prompt_header(len(payloads))
    parts: List[Dict[str, Any]] = [{"text": header}]
    for idx, payload in enumerate(payloads):
        parts.append({"text": build_prompt_for_payload(payload, idx)})
        parts.append(
            {
                "inline_data": {
                    "mime_type": "image/jpeg",
                    "data": b64_image(payload.compressed_jpeg),
                }
            }
        )
    attempts = 0
    while True:
        attempts += 1
        logging.info(
            "Sending batch of %d photos to Gemini - [Batch %d/%d, Attempt %d/%d]",
            len(payloads),
            batch_index + 1,
            total_batches,
            attempts,
            retries + 1,
        )
        rate_limiter.wait_for_slot()
        rate_limiter.mark()
        try:
            response = model.generate_content(
                [
                    {
                        "role": "user",
                        "parts": parts,
                    }
                ],
                generation_config=genai.types.GenerationConfig(
                    response_mime_type="application/json",
                    response_schema=RESPONSE_SCHEMA,
                    temperature=0.2,
                    max_output_tokens=MAX_OUTPUT_TOKENS,
                ),
                request_options={"timeout": 120},
            )
        except gcloud_exceptions.ResourceExhausted as exc:
            logging.warning(
                "Gemini rate limit hit (attempt %d/%d): %s",
                attempts,
                retries + 1,
                exc,
            )
            if attempts > retries:
                raise
            sleep_for = retry_delay * attempts
            logging.info("Waiting %.1fs before retrying", sleep_for)
            time.sleep(sleep_for)
            continue
        try:
            text = extract_response_text(response)
        except ValueError as exc:
            logging.warning(
                "Gemini returned no text content (attempt %d/%d): %s",
                attempts,
                retries + 1,
                exc,
            )
            if attempts > retries:
                raise
            time.sleep(retry_delay)
            continue
        clean = strip_code_fences(text)
        try:
            data = json.loads(clean)
        except json.JSONDecodeError as exc:
            logging.info("Attempting to repair malformed JSON: %s", exc)
            try:
                repaired = repair_json(clean)
                data = json.loads(repaired)
            except Exception:
                logging.warning(
                    "Gemini returned malformed JSON (attempt %d/%d): %s",
                    attempts,
                    retries + 1,
                    exc,
                )
                logging.debug("Raw response: %s", clean)
                if attempts > retries:
                    raise
                time.sleep(retry_delay)
                continue
        if not isinstance(data, list):
            raise ValueError("Gemini response must be a list of objects")
        return data


def align_results(chunk: Sequence[PhotoPayload], results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    records: Dict[str, Dict[str, Any]] = {}
    for item in results:
        filename = item.get("filename")
        if not filename:
            continue
        records[str(filename).strip()] = item
    aligned: List[Dict[str, Any]] = []
    for payload in chunk:
        if payload.filename not in records:
            raise ValueError(f"Gemini response missing entry for {payload.filename}")
        aligned.append(records[payload.filename])
    return aligned


def write_csv(rows: List[Dict[str, Any]], output_path: Path) -> None:
    with output_path.open("w", encoding="utf-8", newline="") as csvfile:
        writer = csv.DictWriter(csvfile, fieldnames=OUTPUT_HEADERS)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    logging.info("Saved analysis table to %s", output_path)


def analyze(folder: Path, output: Path) -> None:
    api_key = load_api_key()
    genai.configure(api_key=api_key)
    model = genai.GenerativeModel("gemini-2.5-pro")
    geocoder = ReverseGeocoder()
    rate_limiter = RateLimiter(
        max_requests=MAX_REQUESTS_PER_MINUTE,
        window_seconds=RATE_LIMIT_WINDOW_SECONDS,
        safety_buffer=RATE_LIMIT_SAFETY_BUFFER,
    )
    logging.info("Parsing photos...")
    try:
        PARSER_LOG_PATH.write_text("", encoding="utf-8")
    except OSError:
        logging.warning("Failed to reset %s; appending to existing log", PARSER_LOG_PATH)
    payloads = build_payloads(folder, geocoder)
    rows: List[Dict[str, Any]] = []
    chunks = chunked(payloads, BATCH_SIZE)
    total_batches = len(chunks)
    for batch_index, chunk in enumerate(chunks):
        attempt = 0
        while True:
            attempt += 1
            try:
                results = call_gemini(
                    model,
                    chunk,
                    rate_limiter,
                    batch_index,
                    total_batches,
                )
                aligned = align_results(chunk, results)
            except (ValueError, json.JSONDecodeError) as exc:
                if attempt >= CHUNK_RETRIES:
                    raise
                logging.warning(
                    "Chunk attempt %d/%d failed: %s. Retrying after %.1fs",
                    attempt,
                    CHUNK_RETRIES,
                    exc,
                    CHUNK_RETRY_DELAY,
                )
                time.sleep(CHUNK_RETRY_DELAY)
                continue
            break
        for payload, item in zip(chunk, aligned):
            row = {
                "filename": payload.filename,
                "analyzes-description": item.get("analyzes-description") or item.get("analysis") or "",
                "description": item.get("description", ""),
                "keywords": normalize_keywords(item.get("keywords")),
                "categories": normalize_categories(item.get("categories")),
                "editorial": ensure_editorial_value(item.get("editorial")),
            }
            rows.append(row)
    write_csv(rows, output)


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Analyze photos for Shutterstock submission.")
    parser.add_argument(
        "--input-folder",
        required=True,
        type=Path,
        help="Folder containing .jpg assets",
    )
    parser.add_argument(
        "--output",
        default="stock_analysis.csv",
        type=Path,
        help="Destination CSV file",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> None:
    args = parse_args(argv)
    folder = args.input_folder
    if not folder.exists() or not folder.is_dir():
        logging.error("Input folder %s does not exist or is not a directory", folder)
        raise SystemExit(1)
    analyze(folder, args.output)


if __name__ == "__main__":
    main()
