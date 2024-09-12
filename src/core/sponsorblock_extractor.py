"""SponsorBlock background extractor.

Hits the public crowd-sourced SponsorBlock API and turns the response into a
clean per-job artifact with normalized segments, plus a transcript-friendly
"non_content_seconds" total so downstream UIs can dim/skip those ranges.

The API is anonymous, free, and rate-limited per IP rather than per key.
We hash the video id for the optional skipSegments/<sha256-prefix> endpoint
that some clients prefer for cache locality, but the simple ?videoID= query
is fine for our volume.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from backend.jobs.store import job_dir, write_json


SPONSORBLOCK_ENDPOINT = "https://sponsor.ajay.app/api/skipSegments"
CATEGORIES: tuple[str, ...] = (
    "sponsor", "selfpromo", "interaction", "intro", "outro",
    "preview", "music_offtopic", "filler", "poi_highlight", "exclusive_access",
)
ACTION_TYPES: tuple[str, ...] = ("skip", "mute", "full", "poi", "chapter")
TIMEOUT_SECONDS = 6


def fetch_sponsorblock(job_id: str, video_id: str | None) -> dict[str, Any] | None:
    if not video_id:
        return None
    query = urllib.parse.urlencode(
        [
            ("videoID", video_id),
            *[("category", category) for category in CATEGORIES],
            *[("actionType", action) for action in ACTION_TYPES],
        ]
    )
    url = f"{SPONSORBLOCK_ENDPOINT}?{query}"
    request = urllib.request.Request(url, headers={"User-Agent": "Goldenboy/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            if response.status == 404:
                payload = _empty_payload(video_id, reason="no_segments_found")
                write_json(job_dir(job_id) / "sponsorblock.json", payload)
                return payload
            raw = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            payload = _empty_payload(video_id, reason="no_segments_found")
            write_json(job_dir(job_id) / "sponsorblock.json", payload)
            return payload
        return _empty_payload(video_id, reason=f"http_{exc.code}")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return _empty_payload(video_id, reason=f"network_error:{type(exc).__name__}")

    try:
        raw_segments = json.loads(raw) or []
    except json.JSONDecodeError:
        return _empty_payload(video_id, reason="parse_error")

    segments = [
        {
            "uuid": entry.get("UUID"),
            "category": entry.get("category"),
            "action_type": entry.get("actionType"),
            "start": _safe_float(entry.get("segment", [None, None])[0]),
            "end": _safe_float(entry.get("segment", [None, None])[1]),
            "votes": entry.get("votes"),
            "locked": bool(entry.get("locked", 0)),
            "description": entry.get("description") or None,
        }
        for entry in raw_segments
        if isinstance(entry, dict) and isinstance(entry.get("segment"), (list, tuple))
    ]
    segments.sort(key=lambda seg: (seg["start"] or 0))

    non_content = sum(
        max(0.0, (seg["end"] or 0) - (seg["start"] or 0))
        for seg in segments
        if seg["action_type"] in {"skip", "mute"}
    )
    by_category: dict[str, int] = {}
    for seg in segments:
        category = seg["category"] or "unknown"
        by_category[category] = by_category.get(category, 0) + 1

    payload = {
        "source": "sponsorblock.ajay.app",
        "video_id": video_id,
        "count": len(segments),
        "non_content_seconds": round(non_content, 2),
        "by_category": by_category,
        "segments": segments,
    }
    write_json(job_dir(job_id) / "sponsorblock.json", payload)
    return payload


def _empty_payload(video_id: str, *, reason: str) -> dict[str, Any]:
    return {
        "source": "sponsorblock.ajay.app",
        "video_id": video_id,
        "count": 0,
        "non_content_seconds": 0.0,
        "by_category": {},
        "segments": [],
        "note": reason,
    }


def _safe_float(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None
