import json
import sqlite3
from contextlib import contextmanager
from typing import Any, Optional
from .config import DB_PATH


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS rating_cache (
                cache_key TEXT PRIMARY KEY,
                platform TEXT NOT NULL,
                query TEXT NOT NULL,
                year INTEGER,
                payload_json TEXT NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS media_items (
                id TEXT PRIMARY KEY,
                source TEXT NOT NULL,
                root_path TEXT NOT NULL,
                full_path TEXT NOT NULL,
                display_name TEXT NOT NULL,
                is_dir INTEGER NOT NULL DEFAULT 0,
                file_count INTEGER NOT NULL DEFAULT 1,
                size_bytes INTEGER NOT NULL DEFAULT 0,
                parsed_title TEXT,
                parsed_year INTEGER,
                media_type TEXT,
                match_status TEXT NOT NULL DEFAULT 'pending',
                matched_title TEXT,
                matched_original_title TEXT,
                matched_year INTEGER,
                imdb_id TEXT,
                imdb_rating REAL,
                imdb_votes INTEGER,
                imdb_url TEXT,
                douban_id TEXT,
                douban_rating REAL,
                douban_votes INTEGER,
                douban_url TEXT,
                letterboxd_slug TEXT,
                letterboxd_rating REAL,
                letterboxd_votes INTEGER,
                letterboxd_url TEXT,
                combined_score REAL,
                candidates_json TEXT,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE INDEX IF NOT EXISTS idx_media_root ON media_items(root_path);
            CREATE INDEX IF NOT EXISTS idx_media_status ON media_items(match_status);
            """
        )


@contextmanager
def get_conn():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def get_setting(key: str, default: Optional[str] = None) -> Optional[str]:
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def get_cached_platform(cache_key: str) -> Optional[Any]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT payload_json FROM rating_cache WHERE cache_key = ?", (cache_key,)
        ).fetchone()
        if row:
            return json.loads(row["payload_json"])
    return None


def set_cached_platform(
    cache_key: str, platform: str, query: str, year: Optional[int], payload: Any
) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO rating_cache(cache_key, platform, query, year, payload_json, updated_at) "
            "VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP) "
            "ON CONFLICT(cache_key) DO UPDATE SET "
            "payload_json = excluded.payload_json, updated_at = CURRENT_TIMESTAMP",
            (cache_key, platform, query, year, json.dumps(payload, ensure_ascii=False)),
        )
