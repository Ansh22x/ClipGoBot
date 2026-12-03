from __future__ import annotations

import asyncio
import importlib
import logging
import sys

import yt_dlp

logger = logging.getLogger(__name__)


async def update_ytdlp_and_reload() -> bool:
    """Update yt-dlp from the nightly/pre-release channel and reload the module."""
    cmd = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--no-cache-dir",
        "-U",
        "--pre",
        "yt-dlp",
    ]
    logger.info("Starting yt-dlp nightly update check")
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=180)
        out_str = stdout.decode("utf-8", errors="replace").strip()
        err_str = stderr.decode("utf-8", errors="replace").strip()

        if proc.returncode != 0:
            logger.warning(f"yt-dlp update failed rc={proc.returncode} stderr={err_str}")
            return False

        importlib.reload(yt_dlp)
        version = getattr(yt_dlp.version, "__version__", "unknown")
        logger.info(f"yt-dlp update complete version={version} output={out_str.splitlines()[-1] if out_str else ''}")
        return True
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning(f"yt-dlp update error: {exc}")
        return False


async def auto_update_loop(interval_hours: int = 12) -> None:
    """Run yt-dlp nightly update on startup and every `interval_hours`."""
    await update_ytdlp_and_reload()
    sleep_seconds = max(1, interval_hours) * 3600
    while True:
        await asyncio.sleep(sleep_seconds)
        await update_ytdlp_and_reload()
