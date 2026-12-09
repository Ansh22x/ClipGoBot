from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional
from urllib.parse import ParseResult, parse_qsl, parse_qs, urlencode, urlparse, urlunparse

import aiohttp

_URL_PATTERN = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)

_TRACKING_PARAMS = {
    "si",
    "igsh",
    "igshid",
    "fbclid",
    "gclid",
    "ref",
    "ref_src",
    "ref_url",
    "feature",
    "s",
    "share_id",
    "rdt",
    "epp",
    "invite_code",
}

_PLATFORM_PATH_PATTERNS: dict[str, re.Pattern[str]] = {
    "instagram": re.compile(r"^/(?:reel|reels|p|tv|share)/[^/?#]+|^/stories/[^/?#]+/[^/?#]+", re.IGNORECASE),
    "facebook": re.compile(
        r"^/(?:watch/?|reel/[^/?#]+|reels/[^/?#]+|videos/[^/?#]+|share/[^/?#]+|video\.php|story\.php|[^/?#]+/videos/\d+)",
        re.IGNORECASE,
    ),
    "tiktok": re.compile(r"^/@[^/?#]+/(?:video|photo)/\d+|^/(?:t|v|share)/[^/?#]+", re.IGNORECASE),
    "twitter": re.compile(r"^/(?:[^/?#]+/status|i/(?:web/)?status|status)/\d+", re.IGNORECASE),
    "reddit": re.compile(
        r"^/(?:r/[^/?#]+/(?:comments|s)/[^/?#]+|user/[^/?#]+/comments/[^/?#]+|comments/[^/?#]+|gallery/[^/?#]+)",
        re.IGNORECASE,
    ),
    "pinterest": re.compile(r"^/pin/[^/?#]+", re.IGNORECASE),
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
    "reddit": (
        "reddit.com",
        "redd.it",
        "v.redd.it",
    ),
    "pinterest": (
        "pin.it",
    ),
}

_PINTEREST_HOST_RE = re.compile(r"^(?:[a-z0-9-]+\.)*pinterest\.[a-z]{2,}(?:\.[a-z]{2,})?$", re.IGNORECASE)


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
    if _PINTEREST_HOST_RE.match(clean_host):
        return "pinterest"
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

    if platform == "reddit" and (_host_matches(host, "redd.it") or _host_matches(host, "v.redd.it")):
        return len(path.strip("/")) > 0

    if platform == "pinterest" and _host_matches(host, "pin.it"):
        return len(path.strip("/")) > 0

    pattern = _PLATFORM_PATH_PATTERNS.get(platform)
    return bool(pattern and pattern.match(path))


def strip_tracking_params(raw_url: str) -> str:
    """Strip fragment and tracking query parameters from a URL."""
    parsed = urlparse(raw_url.strip())
    kept_query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAMS
    ]
    return urlunparse(
        (
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            parsed.params,
            urlencode(kept_query, doseq=True),
            "",
        )
    )


def _is_reddit_share_link(raw_url: str) -> bool:
    parsed = urlparse(raw_url)
    host = (parsed.hostname or "").lower()
    return _host_matches(host, "reddit.com") and bool(
        re.match(r"^/r/[^/?#]+/s/[^/?#]+", parsed.path, re.IGNORECASE)
    )


class RedirectResolutionError(Exception):
    """Raised when a short/share link (e.g. Reddit /s/) cannot be resolved."""

    def __init__(self, user_message: str, detail: str = "") -> None:
        super().__init__(user_message)
        self.user_message = user_message
        self.detail = detail


def _needs_redirect_resolution(raw_url: str) -> bool:
    parsed = urlparse(raw_url)
    host = (parsed.hostname or "").lower()
    if _host_matches(host, "pin.it") or _host_matches(host, "redd.it"):
        return True
    return _is_reddit_share_link(raw_url)


async def resolve_and_clean_url(
    raw_url: str,
    proxy_url: Optional[str] = None,
    timeout: float = 8.0,
) -> str:
    """Resolve short links (pin.it, redd.it, Reddit /s/ share links) and strip tracking params."""
    target = raw_url.strip()
    if not _needs_redirect_resolution(target):
        return strip_tracking_params(target)

    is_reddit_share = _is_reddit_share_link(target)
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        )
    }
    client_timeout = aiohttp.ClientTimeout(total=timeout)

    connector = None
    http_proxy: Optional[str] = None
    if proxy_url:
        if proxy_url.lower().startswith("socks"):
            try:
                from aiohttp_socks import ProxyConnector  # type: ignore[import-untyped]

                connector = ProxyConnector.from_url(proxy_url)
            except ImportError:
                connector = None
        else:
            http_proxy = proxy_url

    try:
        async with aiohttp.ClientSession(
            timeout=client_timeout, headers=headers, connector=connector
        ) as session:
            async with session.head(target, allow_redirects=True, proxy=http_proxy) as resp:
                resolved = str(resp.url)
                status = resp.status
                if status in (403, 405, 429) or resolved == target:
                    async with session.get(target, allow_redirects=True, proxy=http_proxy) as get_resp:
                        resolved = str(get_resp.url)
                        status = get_resp.status

            cleaned = strip_tracking_params(resolved)
            if is_reddit_share and _is_reddit_share_link(cleaned):
                raise RedirectResolutionError(
                    "Could not resolve this Reddit share link (Reddit may be blocking the server). "
                    "Try opening it in your browser and sending the full post URL.",
                    detail=f"status={status} unresolved={cleaned}",
                )
            return cleaned
    except RedirectResolutionError:
        raise
    except Exception as exc:
        if is_reddit_share:
            raise RedirectResolutionError(
                "Could not resolve this Reddit share link (Reddit may be blocking the server). "
                "Try opening it in your browser and sending the full post URL.",
                detail=str(exc),
            ) from exc
        return strip_tracking_params(target)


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
