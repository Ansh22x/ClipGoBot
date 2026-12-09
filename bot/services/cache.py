from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

logger = logging.getLogger(__name__)

_TRACKING_PARAMS = {
    "si",
    "igsh",
    "igshid",
    "fbclid",
    "gclid",
    "ref",
    "ref_src",
    "ref_url",
    "feature",
    "s",
    "t",
}


def normalize_url(raw_url: str) -> str:
    """Normalize a media URL by stripping fragments and common tracking query parameters."""
    parsed = urlparse(raw_url.strip())
    kept_query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAMS
    ]
    clean_path = parsed.path.rstrip("/") or "/"
    return urlunparse(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            clean_path,
            "",
            urlencode(kept_query, doseq=True),
            "",
        )
    )


@dataclass(frozen=True)
class CacheEntry:
    file_id: str
    media_type: str
    title: str
    duration: int
    width: int
    height: int


class FileIdCache:
    """SQLite cache mapping (normalized_url, quality) -> Telegram file_id."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._lock = threading.Lock()
        os.makedirs(self._db_path.parent, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, timeout=10)
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_db(self) -> None:
        with self._lock, contextlib.closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS file_cache (
                        url TEXT NOT NULL,
                        quality TEXT NOT NULL,
                        file_id TEXT NOT NULL,
                        media_type TEXT NOT NULL,
                        title TEXT NOT NULL DEFAULT '',
                        duration INTEGER NOT NULL DEFAULT 0,
                        width INTEGER NOT NULL DEFAULT 0,
                        height INTEGER NOT NULL DEFAULT 0,
                        updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        PRIMARY KEY (url, quality)
                    );
                    """
                )

    def _get_sync(self, url: str, quality: str) -> Optional[CacheEntry]:
        norm = normalize_url(url)
        with self._lock, contextlib.closing(self._connect()) as conn:
            row = conn.execute(
                """
                SELECT file_id, media_type, title, duration, width, height
                FROM file_cache
                WHERE url = ? AND quality = ?
                """,
                (norm, quality),
            ).fetchone()
        if not row:
            return None
        return CacheEntry(
            file_id=row[0],
            media_type=row[1],
            title=row[2],
            duration=row[3],
            width=row[4],
            height=row[5],
        )

    def _set_sync(
        self,
        url: str,
        quality: str,
        file_id: str,
        media_type: str,
        title: str,
        duration: int,
        width: int,
        height: int,
    ) -> None:
        norm = normalize_url(url)
        with self._lock, contextlib.closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO file_cache (url, quality, file_id, media_type, title, duration, width, height, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(url, quality) DO UPDATE SET
                        file_id = excluded.file_id,
                        media_type = excluded.media_type,
                        title = excluded.title,
                        duration = excluded.duration,
                        width = excluded.width,
                        height = excluded.height,
                        updated_at = CURRENT_TIMESTAMP;
                    """,
                    (norm, quality, file_id, media_type, title, duration, width, height),
                )

    def _delete_sync(self, url: str, quality: str) -> None:
        norm = normalize_url(url)
        with self._lock, contextlib.closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    "DELETE FROM file_cache WHERE url = ? AND quality = ?",
                    (norm, quality),
                )

    async def get(self, url: str, quality: str) -> Optional[CacheEntry]:
        return await asyncio.to_thread(self._get_sync, url, quality)

    async def set(
        self,
        url: str,
        quality: str,
        file_id: str,
        media_type: str,
        title: str = "",
        duration: int = 0,
        width: int = 0,
        height: int = 0,
    ) -> None:
        await asyncio.to_thread(
            self._set_sync, url, quality, file_id, media_type, title, duration, width, height
        )

    async def delete(self, url: str, quality: str) -> None:
        await asyncio.to_thread(self._delete_sync, url, quality)
