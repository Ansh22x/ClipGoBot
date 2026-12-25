from __future__ import annotations

import html
import logging
import time
import traceback
import uuid
from pathlib import Path
from typing import Optional, cast

from aiogram import F, Router
import yt_dlp
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaDocument,
    InputMediaPhoto,
    InputMediaVideo,
    Message,
)

from bot.config import Settings
from bot.services.cache import CacheEntry, FileIdCache
from bot.services.downloader import DownloadError, DownloadResult, MediaMode, download_media
from bot.utils.ratelimit import DownloadQueue, RateLimiter
from bot.utils.urls import (
    RedirectResolutionError,
    ValidatedURL,
    extract_supported_url,
    resolve_and_clean_url,
)

logger = logging.getLogger(__name__)
_PHOTO_LIMIT_BYTES = 10 * 1024 * 1024


async def _send_cached_entry(status_msg: Message, entry: CacheEntry) -> Message:
    caption = entry.title[:1000] if entry.title else None
    if entry.media_type == "audio":
        return await status_msg.answer_audio(
            audio=entry.file_id,
            title=entry.title[:64] if entry.title else None,
            duration=entry.duration or None,
        )
    if entry.media_type == "document":
        return await status_msg.answer_document(
            document=entry.file_id,
            caption=caption,
        )
    return await status_msg.answer_video(
        video=entry.file_id,
        caption=caption,
        duration=entry.duration or None,
        width=entry.width or None,
        height=entry.height or None,
        supports_streaming=True,
    )


def _extract_sent_file_id(sent_msg: Message) -> tuple[Optional[str], str]:
    if sent_msg.video:
        return sent_msg.video.file_id, "video"
    if sent_msg.audio:
        return sent_msg.audio.file_id, "audio"
    if sent_msg.document:
        return sent_msg.document.file_id, "document"
    return None, "video"


async def _upload_images(status_msg: Message, result: DownloadResult) -> Optional[Message]:
    files = result.extra_files or [result.file_path]
    caption = result.title[:1000] if result.title else None

    if len(files) == 1:
        f = files[0]
        src = FSInputFile(f)
        if f.suffix.lower() == ".gif":
            return await status_msg.answer_animation(animation=src, caption=caption)
        if f.stat().st_size <= _PHOTO_LIMIT_BYTES:
            try:
                return await status_msg.answer_photo(photo=src, caption=caption)
            except Exception as photo_exc:
                logger.warning(f"send_photo failed, falling back to document: {photo_exc}")
                return await status_msg.answer_document(document=FSInputFile(f), caption=caption)
        return await status_msg.answer_document(document=src, caption=caption)

    last_sent: Optional[Message] = None
    for i in range(0, len(files), 10):
        chunk = files[i : i + 10]
        use_docs = any(
            p.suffix.lower() == ".gif" or (p.suffix.lower() not in {".mp4", ".mov", ".webm"} and p.stat().st_size > _PHOTO_LIMIT_BYTES)
            for p in chunk
        )
        media_items = []
        for idx, p in enumerate(chunk):
            item_caption = caption if (i == 0 and idx == 0) else None
            if use_docs:
                media_items.append(InputMediaDocument(media=FSInputFile(p), caption=item_caption))
            elif p.suffix.lower() in {".mp4", ".mov", ".webm"}:
                media_items.append(InputMediaVideo(media=FSInputFile(p), caption=item_caption, supports_streaming=True))
            else:
                media_items.append(InputMediaPhoto(media=FSInputFile(p), caption=item_caption))

        sent_list = await status_msg.answer_media_group(media=media_items)
        if sent_list:
            last_sent = sent_list[0]
    return last_sent


async def _upload_result(
    status_msg: Message,
    result: DownloadResult,
    use_shared_local_path: bool,
) -> Optional[Message]:
    if result.mode == "images":
        return await _upload_images(status_msg, result)
    async def _send_with_source(as_local_uri: bool) -> Message:
        media_src: str | FSInputFile = (
            result.file_path.resolve().as_uri() if as_local_uri else FSInputFile(result.file_path)
        )
        thumb_src: Optional[str | FSInputFile] = None
        if result.thumbnail_path and result.thumbnail_path.is_file():
            thumb_src = (
                result.thumbnail_path.resolve().as_uri()
                if as_local_uri
                else FSInputFile(result.thumbnail_path)
            )

        if result.mode == "audio":
            return await status_msg.answer_audio(
                audio=media_src,
                title=result.title[:64],
                duration=result.duration or None,
            )

        try:
            return await status_msg.answer_video(
                video=media_src,
                caption=result.title[:1000],
                duration=result.duration or None,
                width=result.width or None,
                height=result.height or None,
                thumbnail=thumb_src,
                supports_streaming=True,
            )
        except Exception as video_exc:
            if as_local_uri:
                raise
            logger.warning(f"send_video failed, falling back to document: {video_exc}")
            return await status_msg.answer_document(
                document=FSInputFile(result.file_path),
                caption=result.title[:1000],
            )

    if use_shared_local_path:
        try:
            return await _send_with_source(as_local_uri=True)
        except Exception as local_exc:
            logger.warning(f"Local path send failed, falling back to standard upload: {local_exc}")

    return await _send_with_source(as_local_uri=False)


def build_media_router(
    settings: Settings,
    rate_limiter: RateLimiter,
    download_queue: DownloadQueue,
    file_cache: FileIdCache,
) -> Router:
    router = Router(name="media")
    # Short-lived map for inline button callbacks (Telegram limits callback_data to 64 bytes)
    pending_links: dict[str, tuple[int, ValidatedURL]] = {}
    last_tiktok_alert_ts: float = 0.0

    @router.message(F.text & ~F.text.startswith("/"))
    async def handle_text_message(message: Message) -> None:
        if not message.text or not message.from_user:
            return

        validated = extract_supported_url(message.text)
        if not validated:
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

        top_h = settings.max_height
        low_h = 480 if top_h > 480 else 360
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text=f"🎬 Video ({top_h}p)", callback_data=f"dl:{token}:video:{top_h}"),
                    InlineKeyboardButton(text=f"📱 Video ({low_h}p)", callback_data=f"dl:{token}:video:{low_h}"),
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
        max_height = int(height_str) if height_str.isdigit() and int(height_str) > 0 else settings.max_height
        quality_key = "audio" if mode == "audio" else f"video:{max_height}"

        await callback.answer()
        status_msg = callback.message
        if not isinstance(status_msg, Message):
            return

        # Resolve short links (pin.it) through scoped proxy & strip tracking params
        try:
            target_url = await resolve_and_clean_url(
                validated.url,
                proxy_url=settings.proxy_for_url(validated.url),
            )
        except RedirectResolutionError as exc:
            logger.error(f"RedirectResolutionError url={validated.url} detail={exc.detail}")
            await status_msg.edit_text(f"❌ {html.escape(exc.user_message)}")
            return

        # 1. Check file_id cache before downloading
        cached = await file_cache.get(target_url, quality_key)
        if cached:
            try:
                t0 = time.perf_counter()
                await _send_cached_entry(status_msg, cached)
                upload_sec = time.perf_counter() - t0
                logger.info(
                    f"Cache hit platform={validated.platform} quality={quality_key} "
                    f"upload_sec={upload_sec:.2f}"
                )
                try:
                    await status_msg.delete()
                except Exception:
                    pass
                return
            except Exception as cache_exc:
                logger.warning(f"Cached file_id rejected, removing and re-downloading: {cache_exc}")
                await file_cache.delete(target_url, quality_key)

        label = "Audio (MP3)" if mode == "audio" else f"Video ({max_height}p)"
        await status_msg.edit_text(f"⏳ Downloading {label}...")

        result: DownloadResult | None = None
        try:
            async with download_queue.slot(owner_id):
                result = await download_media(
                    settings=settings,
                    url=target_url,
                    platform=validated.platform,
                    mode=mode,
                    max_height=max_height,
                )

            await status_msg.edit_text("📤 Uploading to Telegram...")
            up_start = time.perf_counter()
            use_shared = settings.local_api_mode and settings.shared_download_dir
            sent_msg = await _upload_result(status_msg, result, use_shared_local_path=use_shared)
            upload_sec = time.perf_counter() - up_start

            logger.info(
                f"Job timing platform={validated.platform} quality={quality_key} mode={result.mode} "
                f"download_sec={result.download_sec:.2f} processing_sec={result.processing_sec:.2f} "
                f"upload_sec={upload_sec:.2f} size_mb={result.file_size / (1024 * 1024):.2f}"
            )

            if sent_msg is not None and result.mode != "images":
                file_id, media_type = _extract_sent_file_id(sent_msg)
                if file_id:
                    await file_cache.set(
                        url=target_url,
                        quality=quality_key,
                        file_id=file_id,
                        media_type=media_type,
                        title=result.title,
                        duration=result.duration,
                        width=result.width,
                        height=result.height,
                    )

            try:
                await status_msg.delete()
            except Exception:
                pass

        except DownloadError as exc:
            nonlocal last_tiktok_alert_ts
            logger.error(
                f"DownloadError category={exc.alert_category} extractor={exc.extractor} "
                f"user_msg={exc.user_message!r} detail={exc.detail}"
            )
            await status_msg.edit_text(f"❌ {html.escape(exc.user_message)}")
            if exc.alert_category in ("blocked", "auth", "tiktok_antibot"):
                now = time.monotonic()
                should_notify = True
                if exc.alert_category == "tiktok_antibot":
                    if last_tiktok_alert_ts > 0 and (now - last_tiktok_alert_ts) < 3600:
                        should_notify = False
                    else:
                        last_tiktok_alert_ts = now

                if exc.alert_category == "tiktok_antibot":
                    ytdlp_ver = getattr(yt_dlp.version, "__version__", "unknown")
                    title = f"🛡️ <b>TikTok anti-bot/extractor failure</b> (yt-dlp {html.escape(ytdlp_ver)})"
                elif exc.alert_category == "blocked":
                    title = "🚨 <b>Site Block Alert (403/429)</b>"
                else:
                    title = "🔑 <b>Cookies / Login Required Alert</b>"

                logger.error(
                    f"ADMIN_ALERT ({exc.alert_category}): extractor={exc.extractor} on {target_url} | {exc.first_error_line}"
                )
                if should_notify and status_msg.bot and settings.admin_ids:
                    alert = (
                        f"{title}\n"
                        f"<b>Extractor:</b> <code>{html.escape(exc.extractor or validated.platform)}</code>\n"
                        f"<b>URL:</b> <code>{html.escape(target_url)}</code>\n"
                        f"<b>Error:</b> <code>{html.escape(exc.first_error_line)}</code>"
                    )
                    for admin_id in settings.admin_ids:
                        try:
                            await status_msg.bot.send_message(admin_id, alert)
                        except Exception:
                            pass
        except PermissionError as exc:
            logger.error(traceback.format_exc())
            await status_msg.edit_text("❌ Server storage permission error. Please contact the bot admin.")
        except Exception:
            logger.error(traceback.format_exc())
            await status_msg.edit_text("❌ Failed to process your request. Please try again later.")
        finally:
            if result is not None:
                result.cleanup()

    return router
