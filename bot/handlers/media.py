from __future__ import annotations

import html
import logging
import traceback
import uuid
from typing import cast

from aiogram import F, Router
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from bot.config import Settings
from bot.services.downloader import DownloadError, DownloadResult, MediaMode, download_media
from bot.utils.ratelimit import DownloadQueue, RateLimiter
from bot.utils.urls import ValidatedURL, extract_first_url, validate_media_url

logger = logging.getLogger(__name__)


def build_media_router(
    settings: Settings,
    rate_limiter: RateLimiter,
    download_queue: DownloadQueue,
) -> Router:
    router = Router(name="media")
    # Short-lived map for inline button callbacks (Telegram limits callback_data to 64 bytes)
    pending_links: dict[str, tuple[int, ValidatedURL]] = {}

    @router.message(F.text & ~F.text.startswith("/"))
    async def handle_text_message(message: Message) -> None:
        if not message.text or not message.from_user:
            return

        raw_url = extract_first_url(message.text)
        if not raw_url:
            return

        validated = validate_media_url(raw_url)
        if not validated:
            await message.reply(
                "❌ Unsupported site or invalid URL.\n"
                "Supported: YouTube, Instagram, Facebook, TikTok, and X/Twitter."
            )
            return

        wait_seconds = rate_limiter.check(message.from_user.id)
        if wait_seconds > 0:
            await message.reply(f"⏳ Slow down! Please wait {wait_seconds}s before sending another link.")
            return

        token = uuid.uuid4().hex[:10]
        pending_links[token] = (message.from_user.id, validated)
        # Keep map bounded in memory
        if len(pending_links) > 1000:
            oldest_key = next(iter(pending_links))
            pending_links.pop(oldest_key, None)

        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="🎬 Video (720p)", callback_data=f"dl:{token}:video:720"),
                    InlineKeyboardButton(text="📱 Video (480p)", callback_data=f"dl:{token}:video:480"),
                ],
                [
                    InlineKeyboardButton(text="🎵 Audio (MP3)", callback_data=f"dl:{token}:audio:0"),
                ],
            ]
        )

        await message.reply(
            f"🔗 Detected <b>{validated.platform.title()}</b> link. Choose format:",
            reply_markup=keyboard,
        )

    @router.callback_query(F.data.startswith("dl:"))
    async def handle_download_callback(callback: CallbackQuery) -> None:
        if not callback.data or not callback.from_user or not callback.message:
            return

        parts = callback.data.split(":")
        if len(parts) != 4:
            await callback.answer("Invalid selection.", show_alert=True)
            return

        _, token, mode_str, height_str = parts
        entry = pending_links.get(token)
        if not entry:
            await callback.answer("This link has expired. Please send it again.", show_alert=True)
            return

        owner_id, validated = entry
        if callback.from_user.id != owner_id:
            await callback.answer("Only the user who sent the link can choose the format.", show_alert=True)
            return

        if download_queue.is_user_active(owner_id):
            await callback.answer("You already have a download in progress.", show_alert=True)
            return

        pending_links.pop(token, None)
        mode = cast(MediaMode, "audio" if mode_str == "audio" else "video")
        max_height = int(height_str) if height_str.isdigit() and int(height_str) > 0 else 720

        await callback.answer()
        status_msg = callback.message
        if not isinstance(status_msg, Message):
            return

        label = "Audio (MP3)" if mode == "audio" else f"Video ({max_height}p)"
        await status_msg.edit_text(f"⏳ Downloading {label}...")

        result: DownloadResult | None = None
        try:
            async with download_queue.slot(owner_id):
                result = await download_media(
                    settings=settings,
                    url=validated.url,
                    platform=validated.platform,
                    mode=mode,
                    max_height=max_height,
                )

            await status_msg.edit_text("📤 Uploading to Telegram...")
            media_input = FSInputFile(result.file_path)

            if result.mode == "audio":
                await status_msg.answer_audio(
                    audio=media_input,
                    title=result.title[:64],
                    duration=result.duration or None,
                )
            else:
                thumb_input = FSInputFile(result.thumbnail_path) if result.thumbnail_path else None
                try:
                    await status_msg.answer_video(
                        video=media_input,
                        caption=result.title[:1000],
                        duration=result.duration or None,
                        width=result.width or None,
                        height=result.height or None,
                        thumbnail=thumb_input,
                        supports_streaming=True,
                    )
                except Exception as send_exc:
                    logger.warning(f"send_video failed, falling back to document: {send_exc}")
                    await status_msg.answer_document(
                        document=FSInputFile(result.file_path),
                        caption=result.title[:1000],
                    )

            try:
                await status_msg.delete()
            except Exception:
                pass

        except DownloadError as exc:
            logger.error(traceback.format_exc())
            detail = (exc.detail or str(exc)).strip()
            if len(detail) > 3000:
                detail = "..." + detail[-3000:]
            await status_msg.edit_text(
                f"❌ {html.escape(exc.user_message)}\n\n"
                f"<b>Debug Error:</b>\n<pre>{html.escape(detail)}</pre>"
            )
        except Exception as e:
            logger.error(traceback.format_exc())
            err_text = str(e) or repr(e)
            if len(err_text) > 3000:
                err_text = err_text[:3000] + "..."
            await status_msg.edit_text(f"❌ Error: <pre>{html.escape(err_text)}</pre>")
        finally:
            if result is not None:
                result.cleanup()

    return router
