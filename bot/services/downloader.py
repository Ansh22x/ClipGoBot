from __future__ import annotations

import asyncio
import logging
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Optional
from urllib.parse import quote_plus

import requests
import yt_dlp
from yt_dlp.networking.impersonate import ImpersonateTarget

from bot.config import BASE_DIR, Settings

logger = logging.getLogger(__name__)

MediaMode = Literal["video", "audio", "images"]


class DownloadError(Exception):
    """Error carrying a safe user-facing message and internal diagnostic details."""

    def __init__(
        self,
        user_message: str,
        detail: str = "",
        is_blocked: bool = False,
        extractor: str = "",
        alert_category: str = "",
    ) -> None:
        super().__init__(user_message)
        self.user_message = user_message
        self.detail = detail
        self.is_blocked = is_blocked
        self.extractor = extractor
        self.alert_category = alert_category

    @property
    def first_error_line(self) -> str:
        for line in self.detail.splitlines():
            stripped = line.strip()
            if stripped:
                return stripped[:250]
        return self.user_message


@dataclass
class DownloadResult:
    file_path: Path
    job_dir: Path
    mode: MediaMode
    title: str
    duration: int = 0
    width: int = 0
    height: int = 0
    thumbnail_path: Optional[Path] = None
    file_size: int = 0
    download_sec: float = 0.0
    processing_sec: float = 0.0
    extra_files: list[Path] = field(default_factory=list)

    def cleanup(self) -> None:
        shutil.rmtree(self.job_dir, ignore_errors=True)


class _YTDLPLogger:
    """Captures yt-dlp debug/warning/error output for server-side logging."""

    def __init__(self, verbose: bool = False) -> None:
        self.verbose = verbose
        self.messages: list[str] = []

    def debug(self, msg: str) -> None:
        if msg.startswith("[debug] "):
            if self.verbose:
                self.messages.append(msg)
        else:
            self.messages.append(msg)

    def info(self, msg: str) -> None:
        self.messages.append(msg)

    def warning(self, msg: str) -> None:
        self.messages.append(f"WARNING: {msg}")

    def error(self, msg: str) -> None:
        self.messages.append(f"ERROR: {msg}")


def map_ytdlp_error(raw_error: str) -> tuple[str, str]:
    """Convert raw yt-dlp/gallery-dl error text into (user_message, category)."""
    lower = raw_error.lower()
    if any(
        k in lower
        for k in (
            "unable to extract universal data for rehydration",
            "unexpected response from webpage request",
            "unable to solve js challenge",
        )
    ):
        return "TikTok is not allowing downloads from the server right now. Please try again later.", "tiktok_antibot"
    if any(
        k in lower
        for k in (
            "401 unauthorized",
            "http error 401",
            "login required",
            "redirect to login",
            "sign in to confirm your age",
            "cookies are required",
            "authentication",
            "must be logged in",
            "registered users",
            "empty media response",
            "instagram api is not granting access",
        )
    ):
        return "Login or fresh cookies are required to download this post.", "auth"
    if any(
        k in lower
        for k in (
            "sign in to confirm you’re not a bot",
            "sign in to confirm you're not a bot",
            "429",
            "403",
            "forbidden",
            "too many requests",
            "rate-limit",
            "rate limit",
        )
    ):
        return "This site is rate-limiting or blocking the server (403/429). The admin has been notified.", "blocked"
    if any(
        k in lower
        for k in (
            "private video",
            "this video is private",
            "only available to members",
            "nsfw",
            "over 18",
            "quarantined",
            "video unavailable",
            "this video is unavailable",
            "not available in your country",
            "geo-restricted",
            "has been removed",
            "deleted",
            "404",
            "not found",
        )
    ):
        return "This post is private, deleted, or unavailable.", "private_or_deleted"
    if any(
        k in lower
        for k in (
            "no video formats",
            "no formats found",
            "no video",
            "there is no video",
            "no media",
            "unable to extract",
            "could not find",
            "unsupported url",
        )
    ):
        return "No downloadable media was found in this post.", "no_media"
    if "ffmpeg" in lower or "ffprobe" in lower:
        return "Server configuration error: ffmpeg is missing.", "ffmpeg"
    return "Failed to download media. Please try another link or try again later.", "other"


def _build_ydl_opts(
    settings: Settings,
    job_dir: Path,
    platform: str,
    mode: MediaMode,
    max_height: int,
    ydl_logger: _YTDLPLogger,
    player_clients: Optional[list[str]] = None,
    verbose: bool = False,
    proxy_url: Optional[str] = None,
    impersonate: Optional[ImpersonateTarget] = None,
) -> dict[str, Any]:
    outtmpl = str(job_dir / "%(id)s.%(ext)s")

    extractor_args: dict[str, Any] = {}
    if player_clients:
        extractor_args["youtube"] = {"player_client": player_clients}
    if settings.yt_pot_provider_url:
        extractor_args["youtubepot-bgutilhttp"] = {"base_url": [settings.yt_pot_provider_url]}

    opts: dict[str, Any] = {
        "ignoreconfig": True,  # --no-config style safety
        "outtmpl": outtmpl,
        "noplaylist": True,
        "restrictfilenames": True,
        "quiet": not verbose,
        "no_warnings": not verbose,
        "verbose": verbose,
        "logger": ydl_logger,
        "socket_timeout": 30,
        "retries": 3,
        "fragment_retries": 3,
        "concurrent_fragment_downloads": 8,
        "js_runtimes": {"deno": {}},
        "remote_components": ["ejs:github"],
        "writethumbnail": mode == "video",
    }

    if settings.use_aria2c and shutil.which("aria2c"):
        opts["external_downloader"] = "aria2c"
        opts["external_downloader_args"] = {"default": ["-x", "8", "-s", "8", "-k", "1M"]}

    if extractor_args:
        opts["extractor_args"] = extractor_args

    if proxy_url:
        opts["proxy"] = proxy_url

    if impersonate is not None:
        opts["impersonate"] = impersonate

    cookies_path = settings.cookies_for_platform(platform)
    if cookies_path:
        opts["cookiefile"] = str(cookies_path)

    if mode == "audio":
        opts["format"] = "bestaudio/best"
        opts["postprocessors"] = [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }
        ]
    else:
        opts["format"] = (
            f"best[height<={max_height}][vcodec^=avc1][acodec^=mp4a][ext=mp4]/"
            f"best[height<={max_height}][ext=mp4]/"
            f"bestvideo[height<={max_height}][vcodec^=avc1][ext=mp4]+bestaudio[acodec^=mp4a][ext=m4a]/"
            f"bestvideo[height<={max_height}][ext=mp4]+bestaudio[ext=m4a]/"
            f"best[height<={max_height}]/best"
        )
        opts["merge_output_format"] = "mp4"
        opts["postprocessors"] = [
            {
                "key": "FFmpegVideoRemuxer",
                "preferedformat": "mp4",
            },
            {
                "key": "FFmpegThumbnailsConvertor",
                "format": "jpg",
                "when": "before_dl",
            },
        ]

    return opts


def _find_downloaded_files(job_dir: Path, mode: MediaMode) -> tuple[Optional[Path], Optional[Path]]:
    media_exts = {".mp3"} if mode == "audio" else {".mp4", ".mkv", ".webm", ".mov"}
    thumb_exts = {".jpg", ".jpeg", ".png", ".webp"}

    media_file: Optional[Path] = None
    thumb_file: Optional[Path] = None

    for item in sorted(job_dir.iterdir()):
        if not item.is_file():
            continue
        suffix = item.suffix.lower()
        if suffix in media_exts and media_file is None:
            media_file = item
        elif suffix in thumb_exts and thumb_file is None:
            thumb_file = item

    return media_file, thumb_file


def _generate_thumbnail_ffmpeg(video_path: Path, out_dir: Path) -> Optional[Path]:
    thumb_path = out_dir / f"{video_path.stem}_thumb.jpg"
    try:
        proc = subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-ss",
                "00:00:01",
                "-i",
                str(video_path),
                "-vframes",
                "1",
                "-q:v",
                "4",
                str(thumb_path),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
        if proc.returncode == 0 and thumb_path.is_file() and thumb_path.stat().st_size > 0:
            return thumb_path
    except Exception as exc:
        logger.debug(f"Thumbnail generation skipped: {exc}")
    return None


_GALLERY_DL_TRIGGER_PHRASES = (
    "no video formats",
    "no formats found",
    "unable to extract",
    "no video",
    "there is no video",
    "unsupported url",
    "no media",
    "could not find",
)

_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
_VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov"}


def _should_try_gallery_dl(raw_error: str) -> bool:
    lower = raw_error.lower()
    return any(phrase in lower for phrase in _GALLERY_DL_TRIGGER_PHRASES)


def _sync_gallery_dl_fallback(
    settings: Settings,
    url: str,
    platform: str,
    job_dir: Path,
    proxy_url: Optional[str] = None,
) -> tuple[Optional[DownloadResult], str]:
    """Fallback to gallery-dl for image-only posts (Pinterest, Reddit galleries, etc.)."""
    if not shutil.which("gallery-dl"):
        return None, "gallery-dl binary not installed"

    for leftover in job_dir.iterdir():
        if leftover.is_file():
            leftover.unlink(missing_ok=True)

    cmd = ["gallery-dl", "--no-mtime", "-D", str(job_dir)]
    cookies_path = settings.cookies_for_platform(platform)
    if cookies_path:
        cmd.extend(["--cookies", str(cookies_path)])
    if proxy_url:
        cmd.extend(["--proxy", proxy_url])
    cmd.extend(["--", url])

    dl_start = time.perf_counter()
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=60,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, "gallery-dl timed out after 60s"
    except Exception as exc:
        return None, f"gallery-dl error: {exc}"

    download_sec = time.perf_counter() - dl_start
    stdout_str = (proc.stdout or "").strip()
    stderr_str = (proc.stderr or "").strip()
    if stdout_str:
        logger.info(f"gallery-dl stdout platform={platform} rc={proc.returncode}:\n{stdout_str}")
    if stderr_str:
        logger.warning(f"gallery-dl stderr platform={platform} rc={proc.returncode}:\n{stderr_str}")

    files = sorted(
        (
            p
            for p in job_dir.rglob("*")
            if p.is_file() and p.suffix.lower() in (_IMAGE_EXTS | _VIDEO_EXTS)
        ),
        key=lambda p: (p.stat().st_mtime_ns, p.name),
    )
    if not files:
        detail = "\n".join(part for part in (stderr_str, stdout_str) if part).strip()
        if not detail:
            detail = f"gallery-dl exited rc={proc.returncode} with no output files"
        return None, detail

    total_size = sum(p.stat().st_size for p in files)
    if len(files) == 1 and files[0].suffix.lower() in _VIDEO_EXTS:
        thumb = _generate_thumbnail_ffmpeg(files[0], job_dir)
        return (
            DownloadResult(
                file_path=files[0],
                job_dir=job_dir,
                mode="video",
                title=f"{platform.title()} Video",
                thumbnail_path=thumb,
                file_size=total_size,
                download_sec=download_sec,
            ),
            "",
        )

    return (
        DownloadResult(
            file_path=files[0],
            job_dir=job_dir,
            mode="images",
            title=f"{platform.title()} Media",
            file_size=total_size,
            download_sec=download_sec,
            extra_files=files,
        ),
        "",
    )


def _get_tiktok_impersonate_targets(preferred: str) -> list[ImpersonateTarget]:
    """Build ordered list of ImpersonateTarget values for TikTok, starting with preferred."""
    targets: list[ImpersonateTarget] = []
    seen_clients: set[str] = set()

    pref_str = (preferred or "chrome").strip()
    try:
        pref_target = ImpersonateTarget.from_str(pref_str)
        targets.append(pref_target)
        if pref_target.client:
            seen_clients.add(pref_target.client.lower())
    except Exception:
        targets.append(ImpersonateTarget.from_str("chrome"))
        seen_clients.add("chrome")

    try:
        with yt_dlp.YoutubeDL({"quiet": True, "ignoreconfig": True}) as ydl:
            available = ydl._get_available_impersonate_targets()
        for entry in available:
            t = entry[0] if isinstance(entry, tuple) else entry
            if not isinstance(t, ImpersonateTarget) or not t.client:
                continue
            client_key = t.client.lower()
            if client_key not in seen_clients:
                seen_clients.add(client_key)
                targets.append(t)
            if len(targets) >= 2:
                break
    except Exception as exc:
        logger.debug(f"Could not enumerate yt-dlp impersonate targets: {exc}")

    return targets


def _save_debug_page(url: str, platform: str, proxy_url: Optional[str]) -> None:
    """Save failing page HTML to debug/ when DEBUG_SAVE_PAGES=true."""
    debug_dir = BASE_DIR / "debug"
    debug_dir.mkdir(parents=True, exist_ok=True)
    out_file = debug_dir / f"{platform}_{int(time.time())}.html"
    proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else None
    try:
        try:
            from curl_cffi import requests as cffi_requests  # type: ignore[import-untyped]

            resp = cffi_requests.get(url, impersonate="chrome", timeout=10, proxies=proxies)
        except Exception:
            resp = requests.get(
                url,
                timeout=10,
                proxies=proxies,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
            )
        out_file.write_text(resp.text or "", encoding="utf-8", errors="replace")
        logger.info(f"Saved debug page status={resp.status_code} path={out_file}")
    except Exception as exc:
        logger.warning(f"Failed to save debug page for {url}: {exc}")


def _sync_tiktok_fallback_api(
    settings: Settings,
    url: str,
    job_dir: Path,
) -> tuple[Optional[DownloadResult], str]:
    """Optional third-party TikTok API fallback (disabled unless TIKTOK_FALLBACK_API is set)."""
    api_template = settings.tiktok_fallback_api
    if not api_template:
        return None, ""

    encoded = quote_plus(url)
    if "{url}" in api_template:
        endpoint = api_template.replace("{url}", encoded)
    else:
        sep = "&" if "?" in api_template else "?"
        endpoint = f"{api_template}{sep}url={encoded}"

    dl_start = time.perf_counter()
    try:
        resp = requests.get(endpoint, timeout=15)
        if resp.status_code >= 400:
            return None, f"TIKTOK_FALLBACK_API HTTP {resp.status_code}"
        payload = resp.json()
    except Exception as exc:
        return None, f"TIKTOK_FALLBACK_API error: {exc}"

    data = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else payload
    if not isinstance(data, dict):
        return None, "TIKTOK_FALLBACK_API returned invalid JSON"

    video_url = (
        data.get("hdplay")
        or data.get("play")
        or data.get("video_url")
        or data.get("url")
    )
    if not isinstance(video_url, str) or not video_url.startswith(("http://", "https://")):
        return None, "TIKTOK_FALLBACK_API returned no video URL"

    dst_path = job_dir / "tiktok_fallback.mp4"
    try:
        with requests.get(video_url, stream=True, timeout=60) as media_resp:
            media_resp.raise_for_status()
            with dst_path.open("wb") as fh:
                for chunk in media_resp.iter_content(chunk_size=65536):
                    if chunk:
                        fh.write(chunk)
    except Exception as exc:
        dst_path.unlink(missing_ok=True)
        return None, f"TIKTOK_FALLBACK_API download failed: {exc}"

    if not dst_path.is_file() or dst_path.stat().st_size == 0:
        return None, "TIKTOK_FALLBACK_API produced empty file"

    thumb = _generate_thumbnail_ffmpeg(dst_path, job_dir)
    title = str(data.get("title") or "TikTok Video")
    duration = int(data.get("duration") or 0)
    return (
        DownloadResult(
            file_path=dst_path,
            job_dir=job_dir,
            mode="video",
            title=title,
            duration=duration,
            thumbnail_path=thumb,
            file_size=dst_path.stat().st_size,
            download_sec=time.perf_counter() - dl_start,
        ),
        "",
    )


def _sync_download_attempt(
    settings: Settings,
    url: str,
    platform: str,
    mode: MediaMode,
    max_height: int,
    verbose: bool = False,
) -> tuple[DownloadResult, list[str]]:
    if not shutil.which("ffmpeg"):
        raise DownloadError(
            "Server configuration error: ffmpeg is missing.",
            detail="ffmpeg executable not found in PATH",
        )

    base_temp = settings.resolved_download_dir
    base_temp.mkdir(parents=True, exist_ok=True)
    job_dir = base_temp / uuid.uuid4().hex
    job_dir.mkdir(parents=True, exist_ok=True)

    # Attempt player-client fallbacks on YouTube, or impersonate target fallbacks on TikTok
    strategies: list[tuple[Optional[list[str]], Optional[ImpersonateTarget]]]
    if platform == "youtube":
        strategies = [(None, None), (["android_vr", "web"], None), (["tv_simply", "web"], None)]
    elif platform == "tiktok":
        strategies = [(None, t) for t in _get_tiktok_impersonate_targets(settings.tiktok_impersonate)]
    else:
        strategies = [(None, None), (None, None)]

    all_logs: list[str] = []
    last_exc: Optional[Exception] = None
    last_impersonate_str = ""

    for attempt_idx, (clients, imp_target) in enumerate(strategies):
        # Clean partial files between retries
        for leftover in job_dir.iterdir():
            if leftover.is_file():
                leftover.unlink(missing_ok=True)

        if imp_target is not None:
            last_impersonate_str = str(imp_target)

        ydl_logger = _YTDLPLogger(verbose=verbose)
        scoped_proxy = settings.proxy_for_url(url)
        opts = _build_ydl_opts(
            settings=settings,
            job_dir=job_dir,
            platform=platform,
            mode=mode,
            max_height=max_height,
            ydl_logger=ydl_logger,
            player_clients=clients,
            verbose=verbose,
            proxy_url=scoped_proxy,
            impersonate=imp_target,
        )

        try:
            dl_start = time.perf_counter()
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
            download_sec = time.perf_counter() - dl_start

            proc_start = time.perf_counter()
            all_logs.extend(ydl_logger.messages)
            media_file, thumb_file = _find_downloaded_files(job_dir, mode)
            if not media_file or not media_file.exists():
                raise RuntimeError("yt-dlp finished without producing a media file")

            if mode == "video" and thumb_file is None:
                thumb_file = _generate_thumbnail_ffmpeg(media_file, job_dir)

            title = (info or {}).get("title") or f"{platform.title()} Media"
            duration = int((info or {}).get("duration") or 0)
            width = int((info or {}).get("width") or 0)
            height = int((info or {}).get("height") or 0)
            file_size = media_file.stat().st_size
            processing_sec = time.perf_counter() - proc_start

            return (
                DownloadResult(
                    file_path=media_file,
                    job_dir=job_dir,
                    mode=mode,
                    title=str(title),
                    duration=duration,
                    width=width,
                    height=height,
                    thumbnail_path=thumb_file,
                    file_size=file_size,
                    download_sec=download_sec,
                    processing_sec=processing_sec,
                ),
                all_logs,
            )
        except Exception as exc:
            last_exc = exc
            all_logs.extend(ydl_logger.messages)
            if scoped_proxy and imp_target is not None:
                logger.warning(
                    f"TikTok download failed via proxy with impersonate={imp_target} "
                    f"(note: TLS impersonation can break through some HTTP proxies): {exc}"
                )
            if mode != "audio" and _should_try_gallery_dl(str(exc)):
                logger.info(f"yt-dlp reported no video for {platform}; switching immediately to gallery-dl")
                break
            if attempt_idx < len(strategies) - 1:
                backoff = 1.5 * (2**attempt_idx)
                logger.warning(
                    f"Download attempt {attempt_idx + 1} failed platform={platform} "
                    f"clients={clients} impersonate={imp_target} retrying_in={backoff}s err={exc}"
                )
                time.sleep(backoff)

    combined_detail = "\n".join(all_logs[-30:])
    if last_exc:
        combined_detail = f"{last_exc}\n{combined_detail}".strip()

    extractor_name = f"yt-dlp ({platform}"
    if last_impersonate_str:
        extractor_name += f", impersonate={last_impersonate_str}"
    extractor_name += ")"

    error_source = combined_detail
    scoped_proxy = settings.proxy_for_url(url)
    if mode != "audio" and (platform == "tiktok" or _should_try_gallery_dl(combined_detail)):
        logger.info(f"yt-dlp failed for {platform}, trying gallery-dl fallback")
        g_res, g_err = _sync_gallery_dl_fallback(
            settings, url, platform, job_dir, proxy_url=scoped_proxy
        )
        if g_res is not None:
            return g_res, all_logs
        extractor_name = f"{extractor_name} + gallery-dl"
        if g_err:
            error_source = g_err
            combined_detail = f"[gallery-dl] {g_err}\n{combined_detail}".strip()

    if platform == "tiktok" and mode != "audio" and settings.tiktok_fallback_api:
        logger.info("gallery-dl failed for tiktok, trying configured TIKTOK_FALLBACK_API")
        api_res, api_err = _sync_tiktok_fallback_api(settings, url, job_dir)
        if api_res is not None:
            return api_res, all_logs
        if api_err:
            combined_detail = f"[fallback-api] {api_err}\n{combined_detail}".strip()

    if settings.debug_save_pages:
        _save_debug_page(url, platform, scoped_proxy)

    shutil.rmtree(job_dir, ignore_errors=True)
    # Preserve TikTok anti-bot classification even if gallery-dl returns a generic error
    user_msg, category = map_ytdlp_error(combined_detail if platform == "tiktok" else error_source)
    raise DownloadError(
        user_msg,
        detail=error_source,
        is_blocked=(category in ("blocked", "tiktok_antibot")),
        extractor=extractor_name,
        alert_category=category,
    )


async def download_media(
    settings: Settings,
    url: str,
    platform: str,
    mode: MediaMode = "video",
    max_height: int = 720,
    verbose: bool = False,
) -> DownloadResult:
    """Download media in a thread executor with automatic lower-quality fallback if > limit."""
    heights_to_try = [max_height]
    if mode == "video":
        for fallback_h in (480, 360):
            if fallback_h < max_height:
                heights_to_try.append(fallback_h)

    for idx, height in enumerate(heights_to_try):
        try:
            result, logs = await asyncio.to_thread(
                _sync_download_attempt,
                settings,
                url,
                platform,
                mode,
                height,
                verbose,
            )
        except DownloadError as exc:
            logger.error(f"Download failed platform={platform} url={url} detail={exc.detail}")
            raise

        if result.file_size <= settings.max_upload_bytes:
            if verbose and logs:
                logger.info("\n".join(logs))
            return result

        # File exceeds Telegram upload limit: clean up and try lower quality if available
        size_mb = round(result.file_size / (1024 * 1024), 1)
        limit_mb = round(settings.max_upload_bytes / (1024 * 1024))
        result.cleanup()

        if idx < len(heights_to_try) - 1:
            logger.info(
                f"File size {size_mb}MB exceeds {limit_mb}MB limit; retrying at {heights_to_try[idx + 1]}p"
            )
            continue

        raise DownloadError(
            f"This file is too large ({size_mb} MB) for Telegram's {limit_mb} MB limit, even at lower quality.",
            detail=f"size={size_mb}MB limit={limit_mb}MB",
        )

    raise DownloadError("Failed to download media.")
