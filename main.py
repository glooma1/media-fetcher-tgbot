import asyncio
import logging
import os
import re

from aiogram import Bot, Dispatcher, html
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramEntityTooLarge
from aiogram.types import (
    FSInputFile,
    InputMediaAudio,
    InputMediaPhoto,
    InputMediaVideo,
    Message,
    URLInputFile,
)

from modules.config import (
    BOT_TOKEN,
    DOWNLOADS_DELAY,
    DOWNLOADS_RETRIES,
    MAX_FILE_SIZE,
    MAX_FILE_SIZE_MB,
)
from modules.downloaders import (
    clean_file,
    get_generic_media,
    get_ig_post,
    get_short_video,
    get_x_post_content,
    get_ytmusic,
    get_tiktok_post
)
from modules.threads import get_threads_post
from modules.logger import setup_logging
from modules.speechtotext import speechtotext_router
from modules.llm import llm_router


logger = logging.getLogger(__name__)

dp = Dispatcher()

dp.include_router(speechtotext_router)
dp.include_router(llm_router)

# ===========================================================================
MEDIA_GROUP_SIZE = 10

CONTENT_PATTERNS = (
    ("tiktok.com", "tiktok"),
    ("youtube.com/shorts/", "youtube_shorts"),
    ("instagram.com/reel/", "instagram_reels"),
    ("instagram.com/p/", "instagram_post"),
    ("x.com/", "x_post"),
    ("twitter.com/", "x_post"),
    ("music.youtube.com/", "youtube_music"),
    ("threads.com/", "threads_post"),
    ("twitch.tv/", "twitch_clip"),
)

DOWNLOADERS = {
    "youtube_shorts": get_short_video,
    "instagram_reels": get_short_video,
    "twitch_clip": get_short_video,
    "instagram_post": get_ig_post,
    "youtube_music": get_ytmusic,
    "x_post": get_x_post_content,
    "threads_post": get_threads_post,
    "tiktok": get_tiktok_post,
    "generic": get_generic_media,
}

CONTENT_EMOJI = {
    "tiktok": "🪝",
    "tiktok_post": "🪝",
    "youtube_shorts": "🩳",
    "youtube_music": "🎵",
    "instagram_reels": "🔄",
    "instagram_post": "📸",
    "x_post": "𝕏",
    "threads_post": "🧵",
    "twitch_clip": "👾",
    "generic": "🌐",
}

URL_REGEX = re.compile(r"https?://[^\s<>\"'\)\]]+")


def extract_content_info(message: Message):
    text = message.text or message.caption or ""
    urls = URL_REGEX.findall(text)
    if not urls:
        return None

    for url in urls:
        for pattern, content_type in CONTENT_PATTERNS:
            if pattern in url:
                return {"url": url, "content_type": content_type}

    return {"url": urls[0], "content_type": "generic"}


async def with_retries(processing_msg: Message, get_function, url: str):
    result = None
    for attempt in range(1, DOWNLOADS_RETRIES + 1):
        if attempt > 1:
            try:
                await processing_msg.edit_text(f"⏳ Спроба {attempt}/{DOWNLOADS_RETRIES}...")
            except Exception as e:
                logger.error(f"Unable to edit message: {e}")

        result = await asyncio.to_thread(get_function, url)

        if not result.error:
            return result

        logger.warning(f"Attempt {attempt}/{DOWNLOADS_RETRIES} unsuccessful ({url}): {result.error}")

        if attempt < DOWNLOADS_RETRIES:
            await asyncio.sleep(DOWNLOADS_DELAY + 1)

    return result

# ===========================================================================

def get_media_input(media_file):
    if media_file.is_remote:
        return URLInputFile(media_file.path)
    return FSInputFile(media_file.path)


async def send_media_file(message: Message, media_file, caption, audio_title, header, author):
    media = get_media_input(media_file)

    if media_file.type in ("video", "gif"):
        await message.answer_video(
            video=media,
            caption=caption,
            supports_streaming=True,
            disable_notification=True,
        )
    elif media_file.type in ("photo", "image"):
        await message.answer_photo(
            photo=media,
            caption=caption,
            disable_notification=True,
        )
    else:
        await message.answer_audio(
            audio=media,
            caption=header,
            title=audio_title,
            performer=author,
            disable_notification=True,
        )


async def send_media_group(message: Message, files, caption):
    media_group = []

    for index, media_file in enumerate(files):
        item_caption = caption if index == 0 else None
        media = get_media_input(media_file)

        if media_file.type in ("video", "gif"):
            media_group.append(
                InputMediaVideo(
                    media=media,
                    caption=item_caption,
                    supports_streaming=True,
                )
            )
        elif media_file.type == "audio":
            media_group.append(
                InputMediaAudio(
                    media=media,
                    caption=item_caption,
                )
            )
        else:
            media_group.append(
                InputMediaPhoto(
                    media=media,
                    caption=item_caption,
                )
            )

    await message.answer_media_group(
        media=media_group,
        disable_notification=True,
    )


async def send_media_files(message: Message, files, final_text, audio_title, header, author):
    if not files:
        await message.answer(final_text, disable_notification=True)
        return

    for start in range(0, len(files), MEDIA_GROUP_SIZE):
        chunk = files[start:start + MEDIA_GROUP_SIZE]
        caption = final_text if start == 0 else None

        if len(chunk) == 1 or any(f.type == "audio" for f in chunk):
            for idx, media_file in enumerate(chunk):
                await send_media_file(
                    message, media_file,
                    caption if idx == 0 else None,
                    audio_title, header, author,
                )
        else:
            await send_media_group(message, chunk, caption)

        if start + MEDIA_GROUP_SIZE < len(files):
            await asyncio.sleep(1)

@dp.message(extract_content_info)
async def handle_download_request(message: Message, url: str, content_type: str):
    logger.info(f"Request @{message.from_user.username or message.from_user.id} -> {content_type}: {url}")
    processing_msg = await message.reply("⏳ Завантажую...", disable_notification=True)

    downloader = DOWNLOADERS.get(content_type)
    if downloader is None:
        await processing_msg.edit_text("❌ Невідомий тип контенту.")
        return

    result = await with_retries(processing_msg, downloader, url)
    if result.error:
        await processing_msg.edit_text(f"❌ Помилка під час завантаження: <blockquote expandable>{result.error}</blockquote>")
        return

    sender = message.from_user.username or message.from_user.full_name
    header = f"<b>@{html.quote(sender)}</b> — <a href='{url}'>{CONTENT_EMOJI.get(content_type, '')}🔗</a>"
    author = html.quote(result.author or "")
    caption = html.quote((result.caption or "")[:800])
    final_text = f"{header}\n🎬 <b>{author}</b>\n<blockquote expandable>📝 {caption}\n</blockquote>"
    audio_title = html.quote(result.title or result.caption or "")

    success = False

    try:
        oversized = [
            f for f in result.files
            if not f.is_remote and f.path and os.path.exists(f.path)
            and os.path.getsize(f.path) > MAX_FILE_SIZE
        ]
        if oversized:
            await processing_msg.edit_text(
                f"❌ Файл завеликий (ліміт {MAX_FILE_SIZE_MB} МБ). "
                "Спробуйте джерело з меншою якістю."
            )
            return

        await send_media_files(message, result.files, final_text, audio_title, header, author)

        await processing_msg.delete()
        success = True

    except TelegramEntityTooLarge:
        await processing_msg.edit_text("❌ Файл (один з файлів) завеликий")
        
    except Exception as e:
        logger.error(f"Sending error: {e}")
        await processing_msg.edit_text(f"❌ Сталася помилка: {e}")

    finally:
        for media_file in result.files:
            clean_file(media_file)

    if success:
        try:
            await message.delete()
        except Exception as e:
            logger.warning(f"Unable to delete message: {e}")

# ===========================================================================

async def main():
    bot = Bot(token=BOT_TOKEN,
              default=DefaultBotProperties(parse_mode=ParseMode.HTML, link_preview_is_disabled=True))
    async with bot:
        await dp.start_polling(bot)


if __name__ == "__main__":
    setup_logging()
    asyncio.run(main())