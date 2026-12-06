from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional
from urllib.parse import ParseResult, parse_qs, urlparse

_URL_PATTERN = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)

_PLATFORM_PATH_PATTERNS: dict[str, re.Pattern[str]] = {
    "instagram": re.compile(r"^/(?:reel|reels|p|tv|share)/[^/?#]+|^/stories/[^/?#]+/[^/?#]+", re.IGNORECASE),
    "facebook": re.compile(
        r"^/(?:watch/?|reel/[^/?#]+|reels/[^/?#]+|videos/[^/?#]+|share/[^/?#]+|video\.php|story\.php|[^/?#]+/videos/\d+)",
        re.IGNORECASE,
    ),
    "tiktok": re.compile(r"^/@[^/?#]+/(?:video|photo)/\d+|^/(?:t|v|share)/[^/?#]+", re.IGNORECASE),
    "twitter": re.compile(r"^/(?:[^/?#]+/status|i/(?:web/)?status|status)/\d+", re.IGNORECASE),
}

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


def _is_valid_media_path(platform: str, parsed: ParseResult) -> bool:
    host = (parsed.hostname or "").lower()
    path = parsed.path or "/"

    if platform == "youtube":
        if _host_matches(host, "youtu.be"):
            return len(path.strip("/")) > 0
        if re.match(r"^/(?:shorts|live|embed|v|clip)/[^/?#]+", path, re.IGNORECASE):
            return True
        if path.rstrip("/") == "/watch":
            return bool(parse_qs(parsed.query).get("v"))
        return False

    if platform == "facebook" and _host_matches(host, "fb.watch"):
        return len(path.strip("/")) > 0

    if platform == "tiktok" and (_host_matches(host, "vm.tiktok.com") or _host_matches(host, "vt.tiktok.com")):
        return len(path.strip("/")) > 0

    pattern = _PLATFORM_PATH_PATTERNS.get(platform)
    return bool(pattern and pattern.match(path))


def extract_first_url(text: str) -> Optional[str]:
    if not text:
        return None
    match = _URL_PATTERN.search(text)
    if not match:
        return None
    return match.group(0).rstrip(".,!?)>]'\"")


def extract_supported_url(text: str) -> Optional[ValidatedURL]:
    """Scan text for URLs and return the first valid supported media link, or None."""
    if not text:
        return None
    for match in _URL_PATTERN.finditer(text):
        candidate = match.group(0).rstrip(".,!?)>]'\"")
        validated = validate_media_url(candidate)
        if validated is not None:
            return validated
    return None


def validate_media_url(raw_url: str) -> Optional[ValidatedURL]:
    """Validate URL scheme, host, media path, and protect against CLI option injection."""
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
    if not platform or not _is_valid_media_path(platform, parsed):
        return None

    return ValidatedURL(url=candidate, platform=platform)
