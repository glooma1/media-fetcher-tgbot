import os
import logging
import yt_dlp
import uuid
import instaloader
import re
import requests
import socket
import ipaddress

from urllib.parse import urlparse
from modules.config import DOWNLOADS_PATH, DOWNLOADS_RETRIES, MAX_FILE_SIZE
from dataclasses import dataclass, field
from contextvars import ContextVar

logger = logging.getLogger(__name__)

# Enable both runtimes if present (Docker image ships deno, local dev may
# only have node). Missing runtimes are ignored by yt-dlp.
YDL_JS_RUNTIMES = {'deno': {}, 'node': {}}

AUDIO_EXTENSIONS = {'mp3', 'm4a', 'opus', 'ogg', 'wav', 'flac', 'aac'}

# Per-request temporary directory (set in main.py, copied into to_thread)
download_dir: ContextVar[str] = ContextVar('download_dir', default=DOWNLOADS_PATH)


def new_path(ext: str) -> str:
    return os.path.join(download_dir.get(), f'{uuid.uuid4()}.{ext}')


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
    retry: bool = True

class Rejected(Exception):
    """Permanent failure: retrying will not help."""

def clean_file(media: Media):
    if not media.is_remote and media.path and os.path.exists(media.path):
        try:
            os.remove(media.path)
            logger.info(f"Removed {media.path}")
        except Exception as e:
            logger.error(f"Unable to delete {media.path}: {e}")

# ==================================================================================

def run_ydl(url: str, opts: dict):
    """Download a single item. Returns (info, file_path)."""
    reasons = []

    class YdlLogger:
        def debug(self, msg):
            if 'larger than max-filesize' in msg:
                reasons.append(f'Файл завеликий (ліміт {MAX_FILE_SIZE // 1024 // 1024} МБ)')
        info = warning = debug
        def error(self, msg):
            logger.error(msg)

    def skip_live(info, *, incomplete=False):
        if info.get('is_live'):
            reasons.append('Прямі трансляції не підтримуються')
            return reasons[-1]
        return None

    opts = {
        **opts,
        'logger': YdlLogger(),
        'match_filter': skip_live,
        'noplaylist': True,
        # do not walk through playlists/channels
        'extract_flat': 'in_playlist',
    }

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        if info.get('_type') == 'playlist':
            raise Rejected('Плейлисти та канали не підтримуються')

        downloads = info.get('requested_downloads') or [{}]
        file_path = downloads[0].get('filepath') or ydl.prepare_filename(info)

    if reasons:
        raise Rejected(reasons[0])
    if not os.path.exists(file_path):
        raise FileNotFoundError('File missing')

    return info, file_path


def is_public_url(url: str) -> bool:
    """Basic SSRF guard. Does not cover redirects."""
    try:
        host = urlparse(url).hostname
        addresses = socket.getaddrinfo(host, None)
        return bool(host) and all(
            ipaddress.ip_address(a[4][0].split('%')[0]).is_global for a in addresses
        )
    except (OSError, ValueError):
        return False


# Reels, Tiktok, Yt-shorts
def get_short_video(url: str):
    logger.info(f"Fetching short video: {url}")

    ydl_opts = {
            'format': 'best[ext=mp4][vcodec^=avc1]/best[ext=mp4]/best',
            'outtmpl': new_path('%(ext)s'),
            'quiet': True,
            'noplaylist': True,
            'socket_timeout': 30,
            'retries': DOWNLOADS_RETRIES,
            'max_filesize': MAX_FILE_SIZE,
            'js_runtimes': YDL_JS_RUNTIMES,
            'extractor_args': {'youtube': {'player_client': ['android_vr', 'ios', 'tv_downgraded', 'web_safari']}}
        }

    try:
        info, file_path = run_ydl(url, ydl_opts)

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
        return PulledData(error=str(e), retry=not isinstance(e, Rejected))

# Yt-music
def get_ytmusic(url: str):
    logger.info(f"Fetching yt-music: {url}")

    ydl_opts = {
            'format': 'bestaudio/best',
            'outtmpl': new_path('%(ext)s'),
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
        # file_path is the final .mp3 produced by the postprocessor
        info, file_path = run_ydl(url, ydl_opts)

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
        return PulledData(error=str(e), retry=not isinstance(e, Rejected))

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
            file_path = new_path(item['ext'])
            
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

    if not is_public_url(url):
        return PulledData(error="Це посилання недоступне", retry=False)

    ydl_opts = {
        'format': 'bv*[height<=720]+ba/b[height<=720]/bv*+ba/b',
        'merge_output_format': 'mp4',
        'outtmpl': new_path('%(ext)s'),
        'quiet': True,
        'socket_timeout': 30,
        'retries': DOWNLOADS_RETRIES,
        'max_filesize': MAX_FILE_SIZE,
        'js_runtimes': YDL_JS_RUNTIMES,
    }

    try:
        info, file_path = run_ydl(url, ydl_opts)

        title = info.get('title') or "Без назви"
        caption = info.get('description') or title
        author = info.get('uploader') or info.get('uploader_id') or info.get('channel') or 'Unknown'
        ext = os.path.splitext(file_path)[1].lstrip('.').lower()
        is_audio = info.get('vcodec') == 'none' or ext in AUDIO_EXTENSIONS

        logger.info(f"Generic media download complete ({url})")
        return PulledData(
            files=[Media(path=file_path, type="audio" if is_audio else "video")],
            caption=caption,
            author=author,
            title=title,
        )
    except Exception as e:
        logger.error(f"Generic media download error {url}: {e}")
        return PulledData(error=str(e), retry=not isinstance(e, Rejected))
