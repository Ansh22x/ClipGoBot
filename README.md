# ClipGo Telegram Video Downloader Bot

Async Telegram bot built with **Python 3.11+**, **aiogram 3.x**, **yt-dlp (nightly)**, **Deno**, and **ffmpeg**.

Supports **YouTube**, **YouTube Shorts**, **Instagram Reels/Posts**, **Facebook Videos/Reels**, **TikTok**, and **X / Twitter** with **Video (720p / 480p)** and **Audio (MP3)** selection.

---

## Features

- Non-blocking `yt-dlp` execution in a thread executor (`asyncio.to_thread`)
- Auto-updates `yt-dlp` from the nightly (`--pre`) channel on startup and every 12 hours, hot-reloading without restarting
- Deno + `ejs:github` remote challenge solver for YouTube
- H.264 + AAC `.mp4` format preference for inline Telegram playback, plus automatic quality downgrade if over Telegram's 50 MB limit
- Optional self-hosted Telegram Bot API support (`LOCAL_BOT_API_URL`) for up to 2 GB uploads
- Per-user rate limiting, bounded concurrency queue, temp-file cleanup, and non-root Docker execution

---

## Setup (Local)

1. **Install system dependencies**:
   - Python 3.11+
   - `ffmpeg`
   - `deno` (JavaScript runtime for YouTube)

2. **Create a virtual environment and install dependencies**:
   ```bash
   python -m venv .venv
   # Linux/macOS:
   source .venv/bin/activate
   # Windows PowerShell:
   .venv\Scripts\Activate.ps1

   pip install -r requirements.txt
   pip install -U --pre "yt-dlp[default]"
   ```

3. **Configure environment variables**:
   ```bash
   cp .env.example .env
   ```
   Edit `.env` and set `BOT_TOKEN`.

4. **Run the bot**:
   ```bash
   python -m bot.main
   ```

---

## Environment Variables

| Variable | Required | Default | Description |
|---|---|---|---|
| `BOT_TOKEN` | Yes | — | Telegram bot token from `@BotFather`. |
| `COOKIES_FILE` | No | `None` | Path to Netscape-format `cookies.txt` for Instagram and age/login-gated YouTube videos. |
| `PROXY_URL` | No | `None` | HTTP/SOCKS5 proxy URL (useful when datacenter IPs are blocked). |
| `YT_POT_PROVIDER_URL` | No | `None` | Optional YouTube PO Token HTTP provider URL (off by default). |
| `LOCAL_BOT_API_URL` | No | `None` | Optional local Telegram Bot API URL (e.g. `http://tg-bot-api:8081`) to raise the upload cap from 50 MB to 2 GB. |
| `MAX_CONCURRENCY` | No | `3` | Maximum simultaneous downloads across all users. |
| `RATE_LIMIT_SECONDS` | No | `5.0` | Per-user cooldown between link requests. |
| `TEMP_DIR` | No | `downloads` | Directory for temporary download jobs (cleaned automatically after each job). |
| `YTDLP_AUTO_UPDATE_HOURS` | No | `12` | Interval in hours for background `yt-dlp` nightly updates. |
| `LOG_LEVEL` | No | `INFO` | Logging verbosity (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |

---

## How to Export Cookies from a Browser

1. Install a Netscape-format cookie exporter extension in Chrome/Firefox (e.g., **Get cookies.txt LOCALLY**).
2. Log into YouTube / Instagram in a private/incognito tab (or your main session), export cookies as **Netscape format**, and save as `data/cookies.txt`.
3. Set `COOKIES_FILE=data/cookies.txt` in `.env`.

> Keep `data/cookies.txt` private and never commit it to Git.

---

## Deploy with Docker

```bash
cp .env.example .env
# Edit .env with your BOT_TOKEN
docker compose up -d --build
docker compose logs -f bot
```

---

## Testing Without Telegram

Use `scripts/test_download.py` to test any URL directly with full verbose `yt-dlp` output:

```bash
python scripts/test_download.py "https://www.youtube.com/watch?v=jNQXAC9IVRw"
python scripts/test_download.py "https://www.youtube.com/shorts/..." --mode audio
```

---

## Troubleshooting

- **YouTube fails with JS challenge / signature errors**:
  - Ensure `deno --version` works in your environment/container.
  - Update `yt-dlp` to the latest nightly: `pip install -U --pre "yt-dlp[default]"`.
- **"Temporarily blocked, try again later" / 429 / Sign in to confirm you're not a bot**:
  - Datacenter IPs (Oracle/AWS/GCP) are frequently rate-limited by YouTube and Instagram. Set `PROXY_URL` to a residential/ISP proxy or provide fresh `COOKIES_FILE`.
- **Instagram / Facebook login required**:
  - Export fresh Netscape cookies from an active browser session to `data/cookies.txt` and set `COOKIES_FILE=data/cookies.txt`. Cookies expire periodically and must be refreshed.
- **File too large**:
  - Standard Telegram Bot API limits uploads to 50 MB. Enable the `tg-bot-api` service in `docker-compose.yml` and set `LOCAL_BOT_API_URL=http://tg-bot-api:8081` for up to 2 GB uploads.
