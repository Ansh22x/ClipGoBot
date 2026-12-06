from __future__ import annotations

import asyncio
import logging
import shutil
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Optional

import yt_dlp

from bot.config import Settings

logger = logging.getLogger(__name__)

MediaMode = Literal["video", "audio"]


class DownloadError(Exception):
    """Error carrying a safe user-facing message and internal diagnostic details."""

    def __init__(self, user_message: str, detail: str = "") -> None:
        super().__init__(user_message)
        self.user_message = user_message
        self.detail = detail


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


def map_ytdlp_error(raw_error: str) -> str:
    """Convert raw yt-dlp error text into a clean, safe user-facing message."""
    lower = raw_error.lower()
    if any(k in lower for k in ("private video", "this video is private", "only available to members")):
        return "This video is private."
    if any(
        k in lower
        for k in (
            "login required",
            "sign in to confirm your age",
            "cookies are required",
            "authentication",
            "must be logged in",
            "registered users",
        )
    ):
        return "Login required to download this video."
    if any(
        k in lower
        for k in (
            "sign in to confirm you’re not a bot",
            "sign in to confirm you're not a bot",
            "429",
            "too many requests",
            "rate-limit",
            "rate limit",
            "blocked",
        )
    ):
        return "Temporarily blocked, try again later."
    if any(
        k in lower
        for k in (
            "video unavailable",
            "this video is unavailable",
            "not available in your country",
            "geo-restricted",
            "has been removed",
            "deleted",
        )
    ):
        return "This video is unavailable or geo-restricted."
    if "unsupported url" in lower:
        return "Unsupported link."
    if "ffmpeg" in lower or "ffprobe" in lower:
        return "Server configuration error: ffmpeg is missing."
    return "Failed to download media. Please try another link or try again later."


def _build_ydl_opts(
    settings: Settings,
    job_dir: Path,
    mode: MediaMode,
    max_height: int,
    ydl_logger: _YTDLPLogger,
    player_clients: Optional[list[str]] = None,
    verbose: bool = False,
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
        "js_runtimes": {"deno": {}},
        "remote_components": ["ejs:github"],
        "writethumbnail": mode == "video",
    }

    if extractor_args:
        opts["extractor_args"] = extractor_args

    if settings.proxy_url:
        opts["proxy"] = settings.proxy_url

    cookies_path = settings.resolved_cookies_path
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
            f"bestvideo[height<={max_height}][vcodec^=avc1][ext=mp4]+bestaudio[acodec^=mp4a][ext=m4a]/"
            f"bestvideo[height<={max_height}][ext=mp4]+bestaudio[ext=m4a]/"
            f"best[height<={max_height}][ext=mp4]/"
            f"best[height<={max_height}]/best"
        )
        opts["merge_output_format"] = "mp4"
        opts["postprocessors"] = [
            {
                "key": "FFmpegThumbnailsConvertor",
                "format": "jpg",
                "when": "before_dl",
            }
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

    # Attempt player-client fallbacks on YouTube retries
    client_strategies: list[Optional[list[str]]]
    if platform == "youtube":
        client_strategies = [None, ["android_vr", "web"], ["tv_simply", "web"]]
    else:
        client_strategies = [None, None]

    all_logs: list[str] = []
    last_exc: Optional[Exception] = None

    for attempt_idx, clients in enumerate(client_strategies):
        # Clean partial files between retries
        for leftover in job_dir.iterdir():
            if leftover.is_file():
                leftover.unlink(missing_ok=True)

        ydl_logger = _YTDLPLogger(verbose=verbose)
        opts = _build_ydl_opts(
            settings=settings,
            job_dir=job_dir,
            mode=mode,
            max_height=max_height,
            ydl_logger=ydl_logger,
            player_clients=clients,
            verbose=verbose,
        )

        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)

            all_logs.extend(ydl_logger.messages)
            media_file, thumb_file = _find_downloaded_files(job_dir, mode)
            if not media_file or not media_file.exists():
                raise RuntimeError("yt-dlp finished without producing a media file")

            title = (info or {}).get("title") or f"{platform.title()} Media"
            duration = int((info or {}).get("duration") or 0)
            width = int((info or {}).get("width") or 0)
            height = int((info or {}).get("height") or 0)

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
                    file_size=media_file.stat().st_size,
                ),
                all_logs,
            )
        except Exception as exc:
            last_exc = exc
            all_logs.extend(ydl_logger.messages)
            if attempt_idx < len(client_strategies) - 1:
                backoff = 1.5 * (2**attempt_idx)
                logger.warning(
                    f"Download attempt {attempt_idx + 1} failed platform={platform} "
                    f"clients={clients} retrying_in={backoff}s err={exc}"
                )
                time.sleep(backoff)

    shutil.rmtree(job_dir, ignore_errors=True)
    combined_detail = "\n".join(all_logs[-30:])
    if last_exc:
        combined_detail = f"{last_exc}\n{combined_detail}".strip()
    raise DownloadError(map_ytdlp_error(combined_detail), detail=combined_detail)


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
