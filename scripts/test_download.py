from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

# Allow running directly as `python scripts/test_download.py <url>`
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from bot.config import Settings
from bot.services.downloader import DownloadError, download_media
from bot.utils.logging import setup_logging
from bot.utils.urls import RedirectResolutionError, resolve_and_clean_url, validate_media_url


async def run_test(url: str, mode: str, height: int) -> int:
    setup_logging("INFO")
    validated = validate_media_url(url)
    if not validated:
        print(f"[ERROR] Invalid or unsupported URL: {url}")
        return 1

    # Load .env if present, using a dummy token so Telegram is not required
    try:
        settings = Settings()  # type: ignore[call-arg]
    except Exception:
        settings = Settings(BOT_TOKEN="test-only-dummy-token")  # type: ignore[call-arg]

    try:
        target_url = await resolve_and_clean_url(
            validated.url,
            proxy_url=settings.proxy_for_url(validated.url),
        )
    except RedirectResolutionError as exc:
        print(f"[FAIL] user_msg={exc.user_message!r} detail={exc.detail}")
        return 2

    print(f"Testing platform={validated.platform} url={target_url} mode={mode} max_height={height}")
    result = None
    try:
        result = await download_media(
            settings=settings,
            url=target_url,
            platform=validated.platform,
            mode="audio" if mode == "audio" else "video",
            max_height=height,
            verbose=True,
        )
        size_mb = round(result.file_size / (1024 * 1024), 2)
        print(
            f"[PASS] mode={result.mode} title={result.title!r} file={result.file_path.name} "
            f"files={len(result.extra_files) or 1} size={size_mb}MB duration={result.duration}s dims={result.width}x{result.height}"
        )
        return 0
    except DownloadError as exc:
        print(f"[FAIL] user_msg={exc.user_message!r}")
        if exc.detail:
            print("--- yt-dlp detail ---")
            print(exc.detail)
        return 2
    finally:
        if result is not None:
            result.cleanup()


def main() -> None:
    parser = argparse.ArgumentParser(description="Test ClipGo downloader without Telegram")
    parser.add_argument("url", help="Media URL to download")
    parser.add_argument("--mode", choices=["video", "audio"], default="video")
    parser.add_argument("--height", type=int, default=720)
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run_test(args.url, args.mode, args.height)))


if __name__ == "__main__":
    main()
