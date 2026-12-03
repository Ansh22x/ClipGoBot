from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlparse

_URL_PATTERN = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)

PLATFORM_DOMAINS: dict[str, tuple[str, ...]] = {
    "youtube": (
        "youtube.com",
        "youtu.be",
        "youtube-nocookie.com",
    ),
    "instagram": (
        "instagram.com",
        "instagr.am",
    ),
    "facebook": (
        "facebook.com",
        "fb.watch",
        "fb.com",
    ),
    "tiktok": (
        "tiktok.com",
    ),
    "twitter": (
        "twitter.com",
        "x.com",
        "fxtwitter.com",
        "vxtwitter.com",
    ),
}


@dataclass(frozen=True)
class ValidatedURL:
    url: str
    platform: str


def _host_matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith(f".{domain}")


def detect_platform(host: str) -> Optional[str]:
    clean_host = host.lower().strip(".")
    for platform, domains in PLATFORM_DOMAINS.items():
        if any(_host_matches(clean_host, d) for d in domains):
            return platform
    return None


def extract_first_url(text: str) -> Optional[str]:
    if not text:
        return None
    match = _URL_PATTERN.search(text)
    if not match:
        return None
    candidate = match.group(0).rstrip(".,!?)>]'\"")
    return candidate


def validate_media_url(raw_url: str) -> Optional[ValidatedURL]:
    """Validate URL scheme, host, and protect against CLI option injection."""
    if not raw_url:
        return None

    candidate = raw_url.strip()
    if candidate.startswith("-"):
        return None

    try:
        parsed = urlparse(candidate)
    except ValueError:
        return None

    if parsed.scheme.lower() not in ("http", "https"):
        return None
    if not parsed.netloc or not parsed.hostname:
        return None
    # Disallow embedded credentials in URLs
    if parsed.username or parsed.password:
        return None

    platform = detect_platform(parsed.hostname)
    if not platform:
        return None

    return ValidatedURL(url=candidate, platform=platform)
