from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

router = Router(name="commands")

HELP_TEXT = (
    "<b>ClipGo Video Downloader</b>\n\n"
    "Send any link from:\n"
    "• YouTube & YouTube Shorts\n"
    "• Instagram Reels & Posts\n"
    "• Facebook Videos & Reels\n"
    "• TikTok\n"
    "• X / Twitter\n\n"
    "After sending a link, choose <b>Video (720p / 480p)</b> or <b>Audio (MP3)</b>."
)


@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    await message.answer(HELP_TEXT)


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(HELP_TEXT)
