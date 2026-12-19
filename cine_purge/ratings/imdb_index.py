import gzip
import sqlite3
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional
import httpx

from ..config import DATA_DIR
from .imdb import RATINGS_GZ_PATH, _ensure_ratings_loaded

BASICS_GZ_PATH = DATA_DIR / "title.basics.tsv.gz"
BASICS_URL = "https://datasets.imdbws.com/title.basics.tsv.gz"
INDEX_DB_PATH = DATA_DIR / "imdb_index.db"

ALLOWED_TYPES = {"movie", "tvSeries", "tvMiniSeries", "tvMovie"}
_BUILD_LOCK = threading.Lock()
_INDEX_STATE: Dict[str, Any] = {
    "building": False,
    "phase": "idle",
    "progress": 0,
    "total": 0,
    "error": None,
}


def norm_imdb_title(s: str) -> str:
    return "".join(ch.lower() for ch in s if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")


def is_index_ready() -> bool:
    if not INDEX_DB_PATH.exists():
        return False
    try:
        conn = sqlite3.connect(INDEX_DB_PATH, timeout=5.0)
        row = conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='imdb_titles'").fetchone()
        if not row or row[0] == 0:
            conn.close()
            return False
        cnt = conn.execute("SELECT COUNT(*) FROM imdb_titles").fetchone()[0]
        conn.close()
        return cnt > 1000
    except Exception:
        return False


def get_index_stats() -> Dict[str, Any]:
    size_bytes = 0
    for p in (BASICS_GZ_PATH, RATINGS_GZ_PATH, INDEX_DB_PATH):
        if p.exists():
            size_bytes += p.stat().st_size
    return {
        "ready": is_index_ready(),
        "building": _INDEX_STATE["building"],
        "phase": _INDEX_STATE["phase"],
        "progress": _INDEX_STATE["progress"],
        "total": _INDEX_STATE["total"],
        "error": _INDEX_STATE["error"],
        "disk_mb": round(size_bytes / (1024 * 1024), 1),
    }


def build_local_imdb_index() -> None:
    global _INDEX_STATE
    if not _BUILD_LOCK.acquire(blocking=False):
        return
    try:
        _INDEX_STATE.update({"building": True, "phase": "downloading", "progress": 0, "total": 0, "error": None})
        ratings_map = _ensure_ratings_loaded()

        if not BASICS_GZ_PATH.exists():
            with httpx.stream("GET", BASICS_URL, timeout=120.0, follow_redirects=True) as r:
                if r.status_code != 200:
                    raise RuntimeError(f"Download failed: HTTP {r.status_code}")
                total = int(r.headers.get("content-length") or 0)
                _INDEX_STATE["total"] = total
                tmp = BASICS_GZ_PATH.with_suffix(".tmp")
                downloaded = 0
                with tmp.open("wb") as f:
                    for chunk in r.iter_bytes(chunk_size=131072):
                        f.write(chunk)
                        downloaded += len(chunk)
                        _INDEX_STATE["progress"] = downloaded
                tmp.replace(BASICS_GZ_PATH)

        _INDEX_STATE.update({"phase": "indexing", "progress": 0, "total": 0})
        tmp_db = INDEX_DB_PATH.with_suffix(".tmp.db")
        if tmp_db.exists():
            tmp_db.unlink()

        conn = sqlite3.connect(tmp_db)
        conn.execute("PRAGMA journal_mode=OFF;")
        conn.execute("PRAGMA synchronous=OFF;")
        conn.execute(
            """
            CREATE TABLE imdb_titles (
                tconst TEXT PRIMARY KEY,
                norm_primary TEXT NOT NULL,
                norm_original TEXT NOT NULL,
                primary_title TEXT NOT NULL,
                original_title TEXT NOT NULL,
                year INTEGER,
                title_type TEXT NOT NULL,
                rating REAL NOT NULL,
                votes INTEGER NOT NULL
            )
            """
        )

        batch = []
        inserted = 0
        with gzip.open(BASICS_GZ_PATH, "rt", encoding="utf-8", errors="replace") as gz:
            next(gz, None)  # skip header
            for line in gz:
                parts = line.rstrip("\n").split("\t")
                if len(parts) < 6:
                    continue
                tconst, ttype, p_title, o_title, _, start_yr = parts[:6]
                if ttype not in ALLOWED_TYPES:
                    continue
                r_entry = ratings_map.get(tconst)
                if not r_entry:
                    continue
                yr = int(start_yr) if start_yr.isdigit() else None
                batch.append((
                    tconst,
                    norm_imdb_title(p_title),
                    norm_imdb_title(o_title),
                    p_title,
                    o_title,
                    yr,
                    ttype,
                    r_entry[0],
                    r_entry[1],
                ))
                if len(batch) >= 10000:
                    conn.executemany(
                        "INSERT OR IGNORE INTO imdb_titles VALUES (?,?,?,?,?,?,?,?,?)", batch
                    )
                    inserted += len(batch)
                    _INDEX_STATE["progress"] = inserted
                    batch.clear()

        if batch:
            conn.executemany(
                "INSERT OR IGNORE INTO imdb_titles VALUES (?,?,?,?,?,?,?,?,?)", batch
            )
            inserted += len(batch)
            _INDEX_STATE["progress"] = inserted

        conn.execute("CREATE INDEX idx_norm_primary ON imdb_titles(norm_primary);")
        conn.execute("CREATE INDEX idx_norm_original ON imdb_titles(norm_original);")
        conn.commit()
        conn.close()

        if INDEX_DB_PATH.exists():
            INDEX_DB_PATH.unlink()
        tmp_db.replace(INDEX_DB_PATH)
        _INDEX_STATE["phase"] = "done"
    except Exception as e:
        _INDEX_STATE["error"] = str(e)
        _INDEX_STATE["phase"] = "error"
    finally:
        _INDEX_STATE["building"] = False
        _BUILD_LOCK.release()


def lookup_local_imdb(queries: List[str], year: Optional[int] = None) -> List[Dict[str, Any]]:
    if not INDEX_DB_PATH.exists():
        return []
    norms = [norm_imdb_title(q) for q in queries if len(norm_imdb_title(q)) >= 2]
    if not norms:
        return []

    conn = sqlite3.connect(INDEX_DB_PATH, timeout=10.0)
    conn.row_factory = sqlite3.Row
    results: List[Dict[str, Any]] = []
    seen = set()
    try:
        placeholders = ",".join("?" for _ in norms)
        rows = conn.execute(
            f"""
            SELECT * FROM imdb_titles
            WHERE norm_primary IN ({placeholders}) OR norm_original IN ({placeholders})
            ORDER BY votes DESC
            LIMIT 12
            """,
            norms + norms,
        ).fetchall()
        # Prefix B-tree range fallback when exact match misses (e.g. "Baaghi 2" vs "Baaghi 2: A Rebel For Love")
        if not rows:
            longest = max(norms, key=len)
            if len(longest) >= 4:
                upper = longest[:-1] + chr(ord(longest[-1]) + 1)
                if year:
                    rows = conn.execute(
                        """
                        SELECT * FROM imdb_titles
                        WHERE ((norm_primary >= ? AND norm_primary < ?)
                               OR (norm_original >= ? AND norm_original < ?))
                          AND year = ?
                        ORDER BY votes DESC
                        LIMIT 12
                        """,
                        (longest, upper, longest, upper, int(year)),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """
                        SELECT * FROM imdb_titles
                        WHERE ((norm_primary >= ? AND norm_primary < ?)
                               OR (norm_original >= ? AND norm_original < ?))
                          AND votes >= 500
                        ORDER BY votes DESC
                        LIMIT 10
                        """,
                        (longest, upper, longest, upper),
                    ).fetchall()
        for r in rows:
            tc = r["tconst"]
            if tc in seen:
                continue
            seen.add(tc)
            results.append(
                {
                    "platform": "imdb",
                    "id": tc,
                    "title": r["primary_title"],
                    "sub_title": r["original_title"],
                    "year": r["year"],
                    "type": r["title_type"],
                    "rating": r["rating"],
                    "votes": r["votes"],
                    "url": f"https://www.imdb.com/title/{tc}/",
                }
            )
    finally:
        conn.close()
    return results


def clear_local_index_files() -> Dict[str, Any]:
    removed = []
    for p in (BASICS_GZ_PATH, RATINGS_GZ_PATH, INDEX_DB_PATH):
        if p.exists():
            p.unlink()
            removed.append(p.name)
    return {"removed": removed}
