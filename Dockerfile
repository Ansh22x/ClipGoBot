FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:/usr/local/bin:${PATH}"

# System dependencies: ffmpeg for merging/transcoding, curl/unzip for Deno
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    curl \
    ca-certificates \
    unzip \
    && rm -rf /var/lib/apt/lists/*

# Install Deno (JavaScript runtime required for YouTube EJS challenge solving)
RUN curl -fsSL https://deno.land/install.sh | sh \
    && cp /root/.deno/bin/deno /usr/local/bin/deno \
    && rm -rf /root/.deno

# Create non-root user and writable virtualenv so runtime yt-dlp auto-updates work without root
RUN useradd -m -u 1000 botuser \
    && python -m venv /opt/venv \
    && chown -R botuser:botuser /opt/venv

WORKDIR /app

COPY requirements.txt .
RUN /opt/venv/bin/pip install --no-cache-dir --upgrade pip \
    && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt \
    && /opt/venv/bin/pip install --no-cache-dir -U --pre "yt-dlp[default]"

COPY bot/ ./bot/
COPY scripts/ ./scripts/

RUN mkdir -p /app/data /app/downloads \
    && chown -R botuser:botuser /app /opt/venv

USER botuser

CMD ["python", "-m", "bot.main"]
