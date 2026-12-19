import gzip
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote
import httpx

from ..config import DATA_DIR
from ..db import get_cached_platform, get_setting, set_cached_platform

RATINGS_GZ_PATH = DATA_DIR / "title.ratings.tsv.gz"
RATINGS_URL = "https://datasets.imdbws.com/title.ratings.tsv.gz"

_RATINGS_LOCK = threading.Lock()
_RATINGS_MAP: Optional[Dict[str, Tuple[float, int]]] = None
_IMDB_CLIENT: Optional[httpx.AsyncClient] = None


def _get_client() -> httpx.AsyncClient:
    global _IMDB_CLIENT
    if _IMDB_CLIENT is None or _IMDB_CLIENT.is_closed:
        _IMDB_CLIENT = httpx.AsyncClient(
            timeout=10.0,
            headers=HEADERS,
            follow_redirects=True,
            limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
        )
    return _IMDB_CLIENT

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}


def _ensure_ratings_loaded() -> Dict[str, Tuple[float, int]]:
    global _RATINGS_MAP
    if _RATINGS_MAP is not None:
        return _RATINGS_MAP
    with _RATINGS_LOCK:
        if _RATINGS_MAP is not None:
            return _RATINGS_MAP
        if not RATINGS_GZ_PATH.exists():
            try:
                with httpx.stream("GET", RATINGS_URL, timeout=60.0, follow_redirects=True) as r:
                    if r.status_code == 200:
                        tmp = RATINGS_GZ_PATH.with_suffix(".tmp")
                        with tmp.open("wb") as f:
                            for chunk in r.iter_bytes(chunk_size=65536):
                                f.write(chunk)
                        tmp.replace(RATINGS_GZ_PATH)
            except Exception:
                pass

        mapping: Dict[str, Tuple[float, int]] = {}
        if RATINGS_GZ_PATH.exists():
            try:
                with gzip.open(RATINGS_GZ_PATH, "rt", encoding="utf-8") as gz:
                    next(gz, None)  # skip header: tconst averageRating numVotes
                    for line in gz:
                        parts = line.rstrip("\n").split("\t")
                        if len(parts) == 3:
                            mapping[parts[0]] = (float(parts[1]), int(parts[2]))
            except Exception:
                pass
        _RATINGS_MAP = mapping
        return _RATINGS_MAP


async def search_imdb(query: str, year: Optional[int] = None) -> List[Dict[str, Any]]:
    q = query.strip()
    if not q:
        return []
    cache_key = f"imdb:search:{q.lower()}"
    cached = get_cached_platform(cache_key)
    if cached is not None:
        return cached

    url = f"https://v3.sg.media-imdb.com/suggestion/x/{quote(q)}.json"
    results: List[Dict[str, Any]] = []
    try:
        client = _get_client()
        resp = await client.get(url)
        if resp.status_code == 200:
                data = resp.json()
                for item in data.get("d", [])[:8]:
                    iid = item.get("id", "")
                    if not iid.startswith("tt"):
                        continue
                    results.append(
                        {
                            "platform": "imdb",
                            "id": iid,
                            "title": item.get("l", ""),
                            "year": item.get("y"),
                            "type": item.get("q", ""),
                            "url": f"https://www.imdb.com/title/{iid}/",
                        }
                    )
        if results:
            set_cached_platform(cache_key, "imdb", q, year, results)
    except Exception:
        pass
    return results


async def fetch_imdb_rating(imdb_id: str) -> Dict[str, Any]:
    import asyncio
    url = f"https://www.imdb.com/title/{imdb_id}/"
    ratings_map = await asyncio.to_thread(_ensure_ratings_loaded)
    entry = ratings_map.get(imdb_id)
    if entry:
        return {"id": imdb_id, "rating": entry[0], "votes": entry[1], "url": url}

    # Optional OMDb API fallback (useful for brand-new titles not yet in TSV)
    omdb_key = (get_setting("omdb_api_key", "") or "").strip()
    if omdb_key:
        cache_key = f"omdb:detail:{imdb_id}"
        cached = get_cached_platform(cache_key)
        if cached is not None:
            return cached
        try:
            client = _get_client()
            resp = await client.get(
                "https://www.omdbapi.com/",
                params={"apikey": omdb_key, "i": imdb_id},
            )
            if resp.status_code == 200:
                data = resp.json()
                if data.get("Response") == "True":
                    raw_r = data.get("imdbRating")
                    raw_v = (data.get("imdbVotes") or "").replace(",", "")
                    rating = float(raw_r) if raw_r and raw_r != "N/A" else None
                    votes = int(raw_v) if raw_v.isdigit() else None
                    out = {"id": imdb_id, "rating": rating, "votes": votes, "url": url}
                    if rating is not None:
                        set_cached_platform(cache_key, "omdb", imdb_id, None, out)
                    return out
        except Exception:
            pass

    return {"id": imdb_id, "rating": None, "votes": None, "url": url}
