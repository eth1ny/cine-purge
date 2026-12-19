import asyncio
from typing import Any, Dict, List, Optional
import httpx

from ..db import get_cached_platform, get_setting, set_cached_platform

_TMDB_CLIENT: Optional[httpx.AsyncClient] = None
_TMDB_SEM = asyncio.Semaphore(25)


def _get_client() -> httpx.AsyncClient:
    global _TMDB_CLIENT
    if _TMDB_CLIENT is None or _TMDB_CLIENT.is_closed:
        _TMDB_CLIENT = httpx.AsyncClient(
            timeout=10.0,
            follow_redirects=True,
            limits=httpx.Limits(max_connections=40, max_keepalive_connections=20),
        )
    return _TMDB_CLIENT


def get_tmdb_key() -> str:
    return (get_setting("tmdb_api_key", "") or "").strip()


def _tmdb_auth(key: str) -> tuple[Dict[str, str], Dict[str, str]]:
    """Support both TMDB v3 API Key (32-char hex) and v4 Read Access Token (JWT)."""
    if len(key) > 45 and "." in key:
        return {"Authorization": f"Bearer {key}"}, {}
    return {}, {"api_key": key}


async def search_tmdb_multi(
    query: str, year: Optional[int] = None, language: str = "zh-CN"
) -> List[Dict[str, Any]]:
    key = get_tmdb_key()
    q = query.strip()
    if not key or not q:
        return []

    cache_key = f"tmdb:multi:{language}:{q.lower()}:{year or ''}"
    cached = get_cached_platform(cache_key)
    if cached is not None:
        return cached

    headers, params = _tmdb_auth(key)
    params.update({"query": q, "language": language, "include_adult": "false"})
    results: List[Dict[str, Any]] = []
    try:
        async with _TMDB_SEM:
            client = _get_client()
            resp = await client.get(
                "https://api.themoviedb.org/3/search/multi",
                headers=headers,
                params=params,
            )
            if resp.status_code == 200:
                for item in (resp.json().get("results") or [])[:8]:
                    mtype = item.get("media_type")
                    if mtype not in ("movie", "tv"):
                        continue
                    date_str = item.get("release_date") or item.get("first_air_date") or ""
                    yr_int = int(date_str[:4]) if len(date_str) >= 4 and date_str[:4].isdigit() else None
                    results.append(
                        {
                            "platform": "tmdb",
                            "id": str(item["id"]),
                            "media_type": mtype,
                            "title": item.get("title") or item.get("name") or "",
                            "sub_title": item.get("original_title") or item.get("original_name") or "",
                            "year": yr_int,
                            "tmdb_rating": item.get("vote_average"),
                            "url": f"https://www.themoviedb.org/{mtype}/{item['id']}",
                        }
                    )
        if results:
            set_cached_platform(cache_key, "tmdb", q, year, results)
    except Exception:
        pass
    return results


async def fetch_tmdb_external_ids(media_type: str, tmdb_id: str) -> Dict[str, Any]:
    key = get_tmdb_key()
    if not key:
        return {}
    cache_key = f"tmdb:ext:{media_type}:{tmdb_id}"
    cached = get_cached_platform(cache_key)
    if cached is not None:
        return cached

    headers, params = _tmdb_auth(key)
    out: Dict[str, Any] = {}
    try:
        async with _TMDB_SEM:
            client = _get_client()
            resp = await client.get(
                f"https://api.themoviedb.org/3/{media_type}/{tmdb_id}/external_ids",
                headers=headers,
                params=params,
            )
            if resp.status_code == 200:
                data = resp.json()
                if data.get("imdb_id"):
                    out["imdb_id"] = data["imdb_id"]
        if out:
            set_cached_platform(cache_key, "tmdb", tmdb_id, None, out)
    except Exception:
        pass
    return out
