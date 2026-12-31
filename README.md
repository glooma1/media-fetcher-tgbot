<h1>Media-fetcher-tgbot</h1>

A Telegram bot for downloading media from popular platforms (Tiktok, Reels, YtShorts/Music, X/Twitter, Threads, Twitch clips) and transcribing voice messages.

<blockquote>
<strong>This bot is intended for personal use only, with a small number of active users.</strong>
</blockquote>

## How it works

Send a link (in message text or as a photo/video caption) to the bot in any chat — it downloads the media with `yt-dlp` (or a platform-specific downloader), sends it back to the same chat, and deletes the temporary files. No permanent storage.

Links that don't match a known platform fall back to a generic `yt-dlp` downloader, so most video/audio sites supported by `yt-dlp` work out of the box.

## Configuration

Copy `.env.example` to `.env` and fill in values:

| Variable | Description |
|---|---|
| `BOT_TOKEN` | Telegram Bot API token |
| `DOWNLOADS_PATH` | Temporary download directory (created if missing) |
| `DOWNLOADS_RETRIES` / `DOWNLOADS_DELAY` | Download retry attempts / delay between attempts |
| `MAX_FILE_SIZE_MB` | Max file size to send (default `45`; Telegram Bot API limit is ~50 MB) |
| `OPENAI_*` | Speech-to-text and LLM features |

## Running

```bash
docker compose up -d --build
```

Requires Docker with the `Dockerfile` in the repository root.
