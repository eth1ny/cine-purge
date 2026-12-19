import asyncio
from typing import Any, Dict, List, Optional
import httpx

from ..db import get_cached_platform, set_cached_platform

_WIKI_SEM = asyncio.Semaphore(2)
_WIKI_CLIENT: Optional[httpx.AsyncClient] = None

HEADERS = {
    "User-Agent": "CinePurgeBot/1.0 (https://github.com/local/cine-purge; local-tool@example.com)",
    "Accept": "application/json",
}


def _get_client() -> httpx.AsyncClient:
    global _WIKI_CLIENT
    if _WIKI_CLIENT is None or _WIKI_CLIENT.is_closed:
        _WIKI_CLIENT = httpx.AsyncClient(
            timeout=10.0,
            headers=HEADERS,
            follow_redirects=True,
            limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
        )
    return _WIKI_CLIENT


async def lookup_wikipedia_bridge(zh_query: str) -> Dict[str, Any]:
    """
    Free, no-API-key fallback: query Chinese Wikipedia for a film/TV title,
    resolve redirects, extract English/Japanese langlinks and Wikidata QID -> IMDb ID.
    """
    q = zh_query.strip()
    if not q:
        return {}
    cache_key = f"wiki:bridge:{q.lower()}"
    cached = get_cached_platform(cache_key)
    if cached is not None:
        return cached

    out: Dict[str, Any] = {}
    try:
        async with _WIKI_SEM:
            await asyncio.sleep(0.35)
            client = _get_client()
            # 1. Search Chinese Wikipedia
            s_resp = await client.get(
                "https://zh.wikipedia.org/w/api.php",
                params={"action": "opensearch", "search": q, "limit": 3, "format": "json"},
            )
            if s_resp.status_code != 200:
                return {}
            s_data = s_resp.json()
            titles: List[str] = s_data[1] if isinstance(s_data, list) and len(s_data) > 1 else []
            if not titles:
                return {}

            # 2. Query langlinks (en, ja) + Wikidata QID
            q_resp = await client.get(
                "https://zh.wikipedia.org/w/api.php",
                params={
                    "action": "query",
                    "redirects": "1",
                    "titles": titles[0],
                    "prop": "langlinks|pageprops",
                    "lllimit": 20,
                    "format": "json",
                },
            )
            if q_resp.status_code != 200:
                return {}
            pages = (q_resp.json().get("query") or {}).get("pages") or {}
            for _, page in pages.items():
                if not isinstance(page, dict) or page.get("missing") is not None:
                    continue
                out["zh_title"] = page.get("title")
                for ll in page.get("langlinks") or []:
                    if ll.get("lang") == "en" and ll.get("*"):
                        out["en_title"] = ll["*"]
                    elif ll.get("lang") == "ja" and ll.get("*"):
                        out["ja_title"] = ll["*"]
                qid = (page.get("pageprops") or {}).get("wikibase_item")
                if qid:
                    out["wikidata_id"] = qid
                    # 3. Fetch P345 (IMDb ID) from Wikidata entity JSON
                    wd_resp = await client.get(
                        f"https://www.wikidata.org/wiki/Special:EntityData/{qid}.json"
                    )
                    if wd_resp.status_code == 200:
                        ent = (wd_resp.json().get("entities") or {}).get(qid) or {}
                        p345 = ((ent.get("claims") or {}).get("P345") or [])
                        if p345:
                            imdb_val = (
                                ((p345[0].get("mainsnak") or {}).get("datavalue") or {}).get("value")
                            )
                            if isinstance(imdb_val, str) and imdb_val.startswith("tt"):
                                out["imdb_id"] = imdb_val
                break
        if out:
            set_cached_platform(cache_key, "wiki", q, None, out)
    except Exception:
        pass
    return out
