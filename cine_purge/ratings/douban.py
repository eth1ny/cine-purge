import asyncio
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote, unquote
import httpx
from bs4 import BeautifulSoup

from ..db import get_cached_platform, get_setting, set_cached_platform

_DOUBAN_SEM = asyncio.Semaphore(1)
_DOUBAN_CLIENT: Optional[httpx.AsyncClient] = None
_DOUBAN_NEED_LOGIN = False
_DOUBAN_RATE_LIMITED = False


def is_douban_login_required() -> bool:
    return _DOUBAN_NEED_LOGIN


def is_douban_rate_limited() -> bool:
    return _DOUBAN_RATE_LIMITED


def reset_douban_login_flag() -> None:
    global _DOUBAN_NEED_LOGIN, _DOUBAN_RATE_LIMITED
    _DOUBAN_NEED_LOGIN = False
    _DOUBAN_RATE_LIMITED = False


def _get_cookie() -> str:
    return " ".join((get_setting("douban_cookie", "") or "").splitlines()).strip()


def _with_cookie(base_headers: Dict[str, str]) -> Dict[str, str]:
    h = dict(base_headers)
    ck = _get_cookie()
    if ck:
        h["Cookie"] = ck
    return h


def _get_client() -> httpx.AsyncClient:
    global _DOUBAN_CLIENT
    if _DOUBAN_CLIENT is None or _DOUBAN_CLIENT.is_closed:
        _DOUBAN_CLIENT = httpx.AsyncClient(
            timeout=10.0,
            follow_redirects=True,
            limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
        )
    return _DOUBAN_CLIENT


SEARCH_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.douban.com/search",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

MOBILE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
    ),
    "Referer": "https://m.douban.com/",
}


def _parse_www_search_items(html_items: List[str]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for html in html_items[:8]:
        soup = BeautifulSoup(html, "html.parser")
        a = soup.select_one("h3 a")
        if not a:
            continue
        href = unquote(a.get("href", ""))
        m_id = re.search(r"movie\.douban\.com/subject/(\d+)", href)
        if not m_id:
            continue
        sid = m_id.group(1)
        title = a.get_text(strip=True)

        r_el = soup.select_one(".rating_nums")
        rating_val: Optional[float] = None
        if r_el:
            try:
                rating_val = float(r_el.get_text(strip=True))
            except ValueError:
                pass

        votes_val: Optional[int] = None
        v_el = soup.select_one(".rating-info")
        if v_el:
            m_v = re.search(r"(\d+)\s*人评价", v_el.get_text())
            if m_v:
                votes_val = int(m_v.group(1))

        cast_el = soup.select_one(".subject-cast")
        cast_text = cast_el.get_text(" ", strip=True) if cast_el else ""
        sub_title = ""
        m_orig = re.search(r"原名[:：]\s*([^/]+)", cast_text)
        if m_orig:
            sub_title = m_orig.group(1).strip()
        yr_int: Optional[int] = None
        m_yr = re.findall(r"(?<!\d)(19\d{2}|20[0-2]\d)(?!\d)", cast_text)
        if m_yr:
            yr_int = int(m_yr[-1])

        out.append(
            {
                "platform": "douban",
                "id": sid,
                "title": title,
                "sub_title": sub_title,
                "year": yr_int,
                "type": "movie",
                "rating": rating_val,
                "votes": votes_val,
                "url": f"https://movie.douban.com/subject/{sid}/",
            }
        )
    return out


async def search_douban(query: str, year: Optional[int] = None) -> List[Dict[str, Any]]:
    global _DOUBAN_NEED_LOGIN, _DOUBAN_RATE_LIMITED
    if _DOUBAN_RATE_LIMITED:
        return []
    q = query.strip()
    if not q:
        return []
    cache_key = f"douban:search:v4:{q.lower()}"
    cached = get_cached_platform(cache_key)
    if cached is not None:
        return cached

    results: List[Dict[str, Any]] = []
    has_cookie = bool(_get_cookie())
    try:
        async with _DOUBAN_SEM:
            client = _get_client()

            # 1. Primary: www.douban.com/j/search?cat=1002 with adaptive 20s cooldown retry
            w_url = f"https://www.douban.com/j/search?q={quote(q)}&cat=1002"
            for attempt in range(3):
                await asyncio.sleep(0.85)
                w_resp = await client.get(w_url, headers=_with_cookie(SEARCH_HEADERS))
                if w_resp.status_code == 200:
                    try:
                        w_data = w_resp.json()
                        if "访问超限" in str(w_data.get("msg", "")):
                            if attempt < 2:
                                await asyncio.sleep(20.0)
                                continue
                            _DOUBAN_RATE_LIMITED = True
                            return []
                        items = w_data.get("items") or []
                        results = _parse_www_search_items(items)
                        break
                    except Exception:
                        break
                break

            # 2. Fallback: subject_suggest
            if not results:
                s_url = f"https://movie.douban.com/j/subject_suggest?q={quote(q)}"
                s_resp = await client.get(s_url, headers=_with_cookie({**SEARCH_HEADERS, "Referer": "https://movie.douban.com/"}))
                if s_resp.status_code == 200:
                    try:
                        s_data = s_resp.json()
                        if isinstance(s_data, list):
                            for item in s_data[:8]:
                                sid = str(item.get("id", ""))
                                if not sid:
                                    continue
                                yr = item.get("year")
                                try:
                                    yr_int = int(yr) if yr else None
                                except (ValueError, TypeError):
                                    yr_int = None
                                results.append(
                                    {
                                        "platform": "douban",
                                        "id": sid,
                                        "title": item.get("title", ""),
                                        "sub_title": item.get("sub_title", ""),
                                        "year": yr_int,
                                        "type": item.get("type", ""),
                                        "url": f"https://movie.douban.com/subject/{sid}/",
                                    }
                                )
                    except Exception:
                        pass

            # 3. Last resort when no cookie: m.douban.com rexxar search
            if not results and not has_cookie:
                m_url = f"https://m.douban.com/rexxar/api/v2/search?q={quote(q)}&type=movie"
                resp = await client.get(m_url, headers=MOBILE_HEADERS)
                if resp.status_code == 403:
                    _DOUBAN_NEED_LOGIN = True
                elif resp.status_code == 200:
                    _DOUBAN_NEED_LOGIN = False
                    data = resp.json()
                    items = ((data.get("subjects") or {}).get("items")) or []
                    for it in items[:8]:
                        t = it.get("target") or it
                        sid = str(t.get("id", ""))
                        if not sid:
                            continue
                        yr = t.get("year")
                        try:
                            yr_int = int(yr) if yr else None
                        except (ValueError, TypeError):
                            yr_int = None
                        r_obj = t.get("rating") or {}
                        r_val = r_obj.get("value")
                        r_cnt = r_obj.get("count")
                        results.append(
                            {
                                "platform": "douban",
                                "id": sid,
                                "title": t.get("title", ""),
                                "sub_title": t.get("card_subtitle", ""),
                                "year": yr_int,
                                "type": it.get("target_type", "movie"),
                                "rating": float(r_val) if r_val and float(r_val) > 0 else None,
                                "votes": int(r_cnt) if r_cnt else None,
                                "url": f"https://movie.douban.com/subject/{sid}/",
                            }
                        )

            if results:
                _DOUBAN_NEED_LOGIN = False
                set_cached_platform(cache_key, "douban", q, year, results)
    except Exception:
        pass
    return results


async def fetch_douban_rating(douban_id: str) -> Dict[str, Any]:
    cache_key = f"douban:detail:v2:{douban_id}"
    cached = get_cached_platform(cache_key)
    if cached is not None:
        return cached

    url = f"https://movie.douban.com/subject/{douban_id}/"
    result: Dict[str, Any] = {"id": douban_id, "rating": None, "votes": None, "url": url}
    try:
        async with _DOUBAN_SEM:
            await asyncio.sleep(0.12)
            headers = _with_cookie({**MOBILE_HEADERS, "Referer": f"https://m.douban.com/movie/subject/{douban_id}/"})
            client = _get_client()
            for kind in ("movie", "tv"):
                api_url = f"https://m.douban.com/rexxar/api/v2/{kind}/{douban_id}?ck=&for_mobile=1"
                resp = await client.get(api_url, headers=headers)
                if resp.status_code == 200:
                    data = resp.json()
                    rating_obj = data.get("rating") or {}
                    val = rating_obj.get("value")
                    cnt = rating_obj.get("count")
                    if val is not None and float(val) > 0:
                        result["rating"] = float(val)
                        result["votes"] = int(cnt) if cnt is not None else None
                        if data.get("title"):
                            result["title"] = data["title"]
                        break
        if result["rating"] is not None:
            set_cached_platform(cache_key, "douban", douban_id, None, result)
    except Exception:
        pass
    return result


async def fetch_douban_imdb_id(douban_id: str) -> Optional[str]:
    """Fetch IMDb tt-ID from a Douban subject page (cached)."""
    cache_key = f"douban:imdb_id:{douban_id}"
    cached = get_cached_platform(cache_key)
    if cached is not None:
        return cached.get("imdb_id")

    url = f"https://movie.douban.com/subject/{douban_id}/"
    imdb_id: Optional[str] = None
    try:
        async with _DOUBAN_SEM:
            await asyncio.sleep(0.35)
            client = _get_client()
            resp = await client.get(url, headers=_with_cookie({**SEARCH_HEADERS, "Referer": "https://movie.douban.com/"}))
            if resp.status_code == 200:
                m = re.search(r"IMDb:</span>\s*(tt\d{6,9})", resp.text) or re.search(r"(tt\d{6,9})", resp.text)
                if m:
                    imdb_id = m.group(1)
        set_cached_platform(cache_key, "douban", douban_id, None, {"imdb_id": imdb_id})
    except Exception:
        pass
    return imdb_id
