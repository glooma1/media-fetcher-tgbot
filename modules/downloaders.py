import os
import logging
import yt_dlp
import uuid
import instaloader
import re
import requests

from urllib.parse import urlparse
from modules.config import DOWNLOADS_PATH, DOWNLOADS_RETRIES, MAX_FILE_SIZE
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

# Enable both runtimes if present (Docker image ships deno, local dev may
# only have node). Missing runtimes are ignored by yt-dlp.
YDL_JS_RUNTIMES = {'deno': {}, 'node': {}}


# ==================================================================================
@dataclass
class Media:
    path: str
    type: str # "video" | "photo" | "audio" | "gif"
    is_remote: bool = False

@dataclass
class PulledData:
    files: list[Media] = field(default_factory=list)
    caption: str = ""
    author: str = ""
    title: str = ""
    error: str = None

def clean_file(media: Media):
    if not media.is_remote and media.path and os.path.exists(media.path):
        try:
            os.remove(media.path)
            logger.info(f"Removed {media.path}")
        except Exception as e:
            logger.error(f"Unable to delete {media.path}: {e}")

# ==================================================================================

# Reels, Tiktok, Yt-shorts
def get_short_video(url: str):
    logger.info(f"Fetching short video: {url}")

    ydl_opts = {
            'format': 'best[ext=mp4][vcodec^=avc1]/best[ext=mp4]/best',
            'outtmpl': f'{DOWNLOADS_PATH}{uuid.uuid4()}.%(ext)s',
            'quiet': True,
            'noplaylist': True,
            'socket_timeout': 30,
            'retries': DOWNLOADS_RETRIES,
            'max_filesize': MAX_FILE_SIZE,
            'js_runtimes': YDL_JS_RUNTIMES,
            'extractor_args': {'youtube': {'player_client': ['android_vr', 'ios', 'tv_downgraded', 'web_safari']}}
        }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            file_path = ydl.prepare_filename(info)

            if not os.path.exists(file_path):
                raise FileNotFoundError('File missing')

            caption = info.get('description') or info.get('title') or "Без опису"
            author = info.get('uploader') or info.get('uploader_id') or 'Unknown'

            logger.info(f"Short video download complete ({url})")

            return PulledData(
                files=[Media(path=file_path, type="video")],
                caption=caption,
                author=author
            )

    except Exception as e:
        logger.error(f"Short video download error {url}: {e}")
        return PulledData(error=str(e))

# Yt-music
def get_ytmusic(url: str):
    logger.info(f"Fetching yt-music: {url}")

    ydl_opts = {
            'format': 'bestaudio/best',
            'outtmpl': f'{DOWNLOADS_PATH}{uuid.uuid4()}.%(ext)s',
            'quiet': True,
            'noplaylist': True,
            'socket_timeout': 30,
            'retries': DOWNLOADS_RETRIES,
            'max_filesize': MAX_FILE_SIZE,
            'js_runtimes': YDL_JS_RUNTIMES,
            'extractor_args': {'youtube': {'player_client': ['web_music', 'tv_downgraded', 'ios', 'android']}},
            'postprocessors': [
                {
                    'key': 'FFmpegExtractAudio',
                    'preferredcodec': 'mp3',
                    'preferredquality': '320',
                },
                {
                    'key': 'FFmpegMetadata',
                },
            ],
        }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)

            original_file_path = ydl.prepare_filename(info)
            file_path = os.path.splitext(original_file_path)[0] + ".mp3"

            if not os.path.exists(file_path):
                raise FileNotFoundError('File missing')

            title = info.get('track') or info.get('title') or "Unknown track"
            artist = info.get('artist') or info.get('uploader') or info.get('uploader_id') or 'Unknown'

            logger.info(f"Yt-music download complete ({url})")

            return PulledData(
                files=[Media(path=file_path, type="audio")],
                caption=title,
                author=artist,
                title=title
            )

    except Exception as e:
        logger.error(f"Yt-music downloading error {url}: {e}")
        return PulledData(error=str(e))

# Instagram posts
def get_ig_post(url: str):
    logger.info(f"Fetching instagram post: {url}")

    try:
        match = re.search(r"instagram\.com/p/([^/?]+)", url)
        if not match:
            return PulledData(error="Не вдалося розпізнати посилання на пост")
        shortcode = match.group(1)

        L = instaloader.Instaloader(quiet=True)
        post = instaloader.Post.from_shortcode(L.context, shortcode)

        media_files = []

        if post.typename == 'GraphSidecar':
            for node in post.get_sidecar_nodes():
                if node.is_video:
                    media_files.append({"url": node.video_url, "ext": "mp4", "type": "video"})
                else:
                    media_files.append({"url": node.display_url, "ext": "jpg", "type": "photo"})

        elif post.is_video:  
            media_files.append({"url": post.video_url, "ext": "mp4", "type": "video"})

        else:
            media_files.append({"url": post.url, "ext": "jpg", "type": "photo"})

        downloaded_media = []
        for item in media_files:
            file_path = f"{DOWNLOADS_PATH}{uuid.uuid4()}.{item['ext']}"
            
            response = requests.get(item["url"], timeout=15)
            if response.status_code == 200:
                with open(file_path, "wb") as f:
                    f.write(response.content)
                downloaded_media.append(Media(path=file_path, type=item["type"]))
            else:
                logger.warning(f"Instagram (post) item fetch error {url}")

        if not downloaded_media:
            return PulledData(error="Не вдалося завантажити файли.")

        logger.info(f"Instagram post fetch complete ({url})")
        return PulledData(
            files=downloaded_media,
            caption= post.caption or "Без опису",
            author= post.owner_username or "Unknown"
        )

    except Exception as e:
        logger.error(f"Instagram fetch error {url}: {e}")
        return PulledData(error= str(e))

# Twitter/x posts
def get_x_post_content(url: str):
    logger.info(f"Fetching X/Twitter post: {url}")

    try:
        parsed = urlparse(url)
        path_parts = [p for p in parsed.path.split("/") if p]

        if len(path_parts) < 3 or "status" not in path_parts:
             return PulledData(error="Невірний формат посилання на пост")

        # user/status/123
        api_path = "/".join(path_parts[:3])
        api_url = f"https://api.vxtwitter.com/{api_path}"

        response = requests.get(api_url, timeout=10)

        if response.status_code != 200:
            logger.error(
                f"Failed to fetch data from vxtwitter API. "
                f"Status code: {response.status_code}, URL: {api_url}"
            )
            return PulledData(error=f"Не вдалося отримати дані. Код: {response.status_code}")

        data = response.json()

        caption = data.get("text", "")
        author = data.get("user_name", "Unknown")
        media_urls = []

        if "media_extended" in data:
            for item in data["media_extended"]:
                if item.get("type") in ("image", "video", "gif"):
                    media_urls.append(Media(path=item.get("url"), type=item.get("type"), is_remote=True))

        return PulledData(
            files= media_urls,
            caption= caption or "Без опису",
            author= author or "Unknown"
        )

    except Exception as e:
        logger.error(f"X/Twitter fetch error {url}: {e}")
        return PulledData(error=str(e))


# Tiktok posts
def get_tiktok_post(url: str) -> PulledData:
    logger.info(f"Fetching TikTok post: {url}")

    try:
        response = requests.get("https://tikwm.com/api/", params={"url": url}, timeout=15)
        response.raise_for_status()
        data = response.json().get("data", {})
    except Exception as e:
        logger.error(f"TikTok fetch error {url}: {e}")
        return PulledData(error=f"Не вдалося отримати дані TikTok: {e}")

    if not data:
        logger.warning(f"TikTok API returned no data for {url}")
        return PulledData(error="TikTok API не повернув дані (можливо, застаріле/приватне посилання).")

    images = data.get("images")
    if images:
        files = [Media(path=u, type="photo", is_remote=True) for u in images]
    else:
        video_url = data.get("play")
        if not video_url:
            logger.warning(f"TikTok API did not return media file for {url}")
            return PulledData(error="TikTok API не повернув медіафайл.")
        files = [Media(path=video_url, type="video", is_remote=True)]

    logger.info(f"TikTok fetch complete ({url})")
    return PulledData(
        files=files,
        author=data.get("author", {}).get("nickname", "Unknown"),
        caption=data.get("title", "") or "Без опису",
    )


# Generic yt-dlp fallback for any other supported site (YouTube, VK, SoundCloud, ...)
def get_generic_media(url: str) -> PulledData:
    logger.info(f"Fetching generic media: {url}")

    ydl_opts = {
        'format': 'best[height<=720]/best',
        'outtmpl': f'{DOWNLOADS_PATH}{uuid.uuid4()}.%(ext)s',
        'quiet': True,
        'noplaylist': True,
        'socket_timeout': 30,
        'retries': DOWNLOADS_RETRIES,
        'max_filesize': MAX_FILE_SIZE,
        'js_runtimes': YDL_JS_RUNTIMES,
    }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            file_path = ydl.prepare_filename(info)

            if not os.path.exists(file_path):
                raise FileNotFoundError('File missing')

            title = info.get('title') or "Без назви"
            caption = info.get('description') or title
            author = info.get('uploader') or info.get('uploader_id') or info.get('channel') or 'Unknown'
            has_video = info.get('vcodec') not in (None, 'none')
            media_type = "video" if has_video else "audio"

            logger.info(f"Generic media download complete ({url})")
            return PulledData(
                files=[Media(path=file_path, type=media_type)],
                caption=caption,
                author=author,
                title=title,
            )
    except Exception as e:
        logger.error(f"Generic media download error {url}: {e}")
        return PulledData(error=str(e))