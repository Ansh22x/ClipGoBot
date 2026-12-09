from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.enums import ParseMode

from bot.config import BASE_DIR, get_settings
from bot.handlers.commands import router as commands_router
from bot.handlers.media import build_media_router
from bot.services.cache import FileIdCache
from bot.services.updater import auto_update_loop
from bot.utils.logging import setup_logging
from bot.utils.ratelimit import DownloadQueue, RateLimiter

logger = logging.getLogger(__name__)


async def main() -> None:
    settings = get_settings()
    setup_logging(settings.log_level)

    download_dir = settings.resolved_download_dir
    os.makedirs(download_dir, exist_ok=True)
    logger.info(f"Download directory ready path={download_dir}")
    if not shutil.which("ffmpeg"):
        logger.warning("ffmpeg not found in PATH; video merging and MP3 extraction will fail")

    session: AiohttpSession | None = None
    if settings.use_custom_api_server:
        logger.info(
            f"Using local/custom Telegram Bot API server url={settings.tg_api_base_url} "
            f"local_mode={settings.local_api_mode} max_upload_mb={settings.max_upload_mb}"
        )
        session = AiohttpSession(
            api=TelegramAPIServer.from_base(
                settings.tg_api_base_url,
                is_local=settings.local_api_mode,
            ),
            timeout=600.0,
        )

    bot = Bot(
        token=settings.bot_token,
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )

    dp = Dispatcher()
    rate_limiter = RateLimiter(settings.rate_limit_seconds)
    download_queue = DownloadQueue(settings.max_concurrency)
    file_cache = FileIdCache(BASE_DIR / "data" / "cache.db")

    dp.include_router(commands_router)
    dp.include_router(build_media_router(settings, rate_limiter, download_queue, file_cache))

    updater_task = asyncio.create_task(
        auto_update_loop(settings.ytdlp_auto_update_hours),
        name="ytdlp-auto-updater",
    )

    logger.info("Starting Telegram bot polling")
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        logger.info("Shutting down bot...")
        updater_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await updater_task
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
