import asyncio
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Tuple

from ..title_parser import ParsedMediaInfo, to_pinyin_compact
from .douban import fetch_douban_rating, search_douban
from .imdb import fetch_imdb_rating, search_imdb
from .imdb_index import is_index_ready, lookup_local_imdb
from .tmdb import fetch_tmdb_external_ids, get_tmdb_key, search_tmdb_multi
from .wiki import lookup_wikipedia_bridge


def _norm(s: str) -> str:
    return "".join(ch.lower() for ch in s if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")


def _best_title_sim(
    titles: List[str],
    queries: List[str],
    pinyin_queries: Optional[List[str]] = None,
) -> float:
    best_sim = 0.0
    for q in queries:
        nq = _norm(q)
        if not nq:
            continue
        for t in titles:
            nt = _norm(t)
            if not nt:
                continue
            if nq == nt:
                best_sim = max(best_sim, 1.0)
            elif nq in nt or nt in nq:
                ratio = min(len(nq), len(nt)) / max(len(nq), len(nt))
                if ratio >= 0.65 or (nt.startswith(nq) and len(nq) >= 3):
                    best_sim = max(best_sim, 0.72 + 0.25 * ratio)
                else:
                    best_sim = max(best_sim, SequenceMatcher(None, nq, nt).ratio())
            else:
                best_sim = max(best_sim, SequenceMatcher(None, nq, nt).ratio())

    if pinyin_queries and best_sim < 0.9:
        for pq in pinyin_queries:
            if len(pq) < 4:
                continue
            for t in titles:
                pt = to_pinyin_compact(t)
                if len(pt) < 4:
                    continue
                if pq == pt:
                    best_sim = max(best_sim, 0.98)
                else:
                    ratio = SequenceMatcher(None, pq, pt).ratio()
                    if ratio >= 0.80:
                        best_sim = max(best_sim, ratio * 0.95)
    return best_sim


def _score_candidate(
    cand: Dict[str, Any],
    queries: List[str],
    target_year: Optional[int],
    media_type_hint: str = "unknown",
    zh_queries: Optional[List[str]] = None,
    foreign_queries: Optional[List[str]] = None,
    pinyin_queries: Optional[List[str]] = None,
) -> Tuple[float, float]:
    titles = [cand.get("title", ""), cand.get("sub_title", "")]
    best_sim = _best_title_sim(titles, queries, pinyin_queries=pinyin_queries)

    score = best_sim * 60.0
    cy = cand.get("year")
    if target_year and cy:
        if int(cy) == int(target_year):
            score += 40.0
        else:
            # Strict year mismatch: pass / reject
            score -= 100.0
    elif not target_year and best_sim >= 0.9:
        score += 15.0

    # Bilingual cross-verification bonus when file provides both Chinese and Foreign titles
    if zh_queries and foreign_queries:
        zh_sim = _best_title_sim(titles, zh_queries)
        fg_sim = _best_title_sim(titles, foreign_queries)
        if zh_sim >= 0.65 and fg_sim >= 0.65:
            score += 18.0

    # Media type consistency (e.g. TV/Anime folder vs feature film)
    ctype = str(cand.get("type", "")).lower()
    if media_type_hint == "tv" and ctype:
        if any(k in ctype for k in ("tv", "series", "mini")):
            score += 16.0
        elif ctype in ("movie", "feature"):
            score -= 18.0

    return score, best_sim


def _pick_best_or_candidates(
    raw_cands: List[Dict[str, Any]],
    queries: List[str],
    target_year: Optional[int],
    media_type_hint: str = "unknown",
    zh_queries: Optional[List[str]] = None,
    foreign_queries: Optional[List[str]] = None,
    pinyin_queries: Optional[List[str]] = None,
) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    if not raw_cands:
        return None, []
    unique: Dict[str, Dict[str, Any]] = {}
    for c in raw_cands:
        key = f"{c['platform']}:{c['id']}"
        if key not in unique:
            c_copy = dict(c)
            sc, sim = _score_candidate(
                c, queries, target_year, media_type_hint, zh_queries, foreign_queries, pinyin_queries
            )
            c_copy["_score"] = round(sc, 1)
            c_copy["_sim"] = round(sim, 3)
            unique[key] = c_copy
    ranked = sorted(unique.values(), key=lambda x: x["_score"], reverse=True)
    top = ranked[0]

    # Strict year check: if both target_year and candidate year are known and differ, NEVER match
    if target_year and top.get("year") and int(top["year"]) != int(target_year):
        return None, ranked[:5]

    # Conservative floor ("宁缺勿滥"): year match alone cannot rescue unrelated title (<0.62 similarity)
    if top["_sim"] < 0.62:
        return None, ranked[:5]
    if top["_score"] >= 68.0:
        return top, ranked[:5]
    if top["_score"] >= 58.0 and (
        len(ranked) == 1 or (top["_score"] - ranked[1]["_score"]) >= 12.0
    ):
        return top, ranked[:5]
    return None, ranked[:5]


def compute_combined_score(
    imdb_rating: Optional[float],
    douban_rating: Optional[float],
) -> Optional[float]:
    if imdb_rating is not None and douban_rating is not None:
        return round(float(douban_rating) * 0.6 + float(imdb_rating) * 0.4, 2)
    if douban_rating is not None:
        return round(float(douban_rating), 2)
    if imdb_rating is not None:
        return round(float(imdb_rating), 2)
    return None


async def resolve_media_ratings(
    parsed: ParsedMediaInfo,
    include_douban: bool = True,
    allow_wiki_bridge: bool = False,
) -> Dict[str, Any]:
    """
    Resolve ratings conservatively ("宁缺勿滥").
    """
    if parsed.is_non_cinema:
        return {
            "match_status": "unmatched",
            "matched_title": None,
            "matched_original_title": None,
            "matched_year": parsed.year,
            "imdb_id": None, "imdb_rating": None, "imdb_votes": None, "imdb_url": None,
            "douban_id": None, "douban_rating": None, "douban_votes": None, "douban_url": None,
            "combined_score": None,
            "candidates": [],
        }

    tmdb_best: Optional[Dict[str, Any]] = None
    tmdb_cands: List[Dict[str, Any]] = []
    tmdb_imdb_id: Optional[str] = None
    local_ready = is_index_ready()

    if not local_ready and get_tmdb_key():
        tmdb_raw: List[Dict[str, Any]] = []
        for q in parsed.all_queries[:2]:
            tmdb_raw.extend(await search_tmdb_multi(q, parsed.year))
        tmdb_best, tmdb_cands = _pick_best_or_candidates(tmdb_raw, parsed.all_queries, parsed.year)
        if tmdb_best:
            ext = await fetch_tmdb_external_ids(tmdb_best["media_type"], tmdb_best["id"])
            tmdb_imdb_id = ext.get("imdb_id")

    imdb_queries = list(parsed.foreign_queries[:2])
    wiki_imdb_id: Optional[str] = None
    if allow_wiki_bridge and not imdb_queries and parsed.zh_queries and not tmdb_imdb_id:
        wiki_info = await lookup_wikipedia_bridge(parsed.zh_queries[0])
        if wiki_info.get("imdb_id"):
            wiki_imdb_id = wiki_info["imdb_id"]
        for k in ("en_title", "ja_title"):
            if wiki_info.get(k) and wiki_info[k] not in imdb_queries:
                imdb_queries.append(wiki_info[k])

    douban_queries = (
        [tmdb_best["title"]] + parsed.zh_queries[:1]
        if tmdb_best and tmdb_best.get("title")
        else (parsed.zh_queries[:2] or parsed.all_queries[:2])
    )
    target_year = (tmdb_best or {}).get("year") or parsed.year

    # Fast local offline IMDb index lookup (0ms) — only when foreign/original queries exist
    local_imdb_best: Optional[Dict[str, Any]] = None
    local_imdb_cands: List[Dict[str, Any]] = []
    if local_ready and not tmdb_imdb_id and not wiki_imdb_id and imdb_queries:
        local_raw = await asyncio.to_thread(lookup_local_imdb, imdb_queries, target_year)
        local_imdb_best, local_imdb_cands = _pick_best_or_candidates(
            local_raw, parsed.all_queries + imdb_queries, target_year, parsed.media_type_hint, parsed.zh_queries, imdb_queries, parsed.pinyin_queries
        )

    async def _search_all_imdb():
        if tmdb_imdb_id or wiki_imdb_id:
            return []
        if local_ready and not (allow_wiki_bridge and not imdb_queries and parsed.zh_queries):
            return []
        qs = imdb_queries or parsed.zh_queries[:1]
        if not qs:
            return []
        out = []
        for q in qs:
            out.extend(await search_imdb(q, target_year))
        return out

    async def _search_all_douban():
        if not include_douban:
            return []
        out = []
        for q in douban_queries:
            out.extend(await search_douban(q, target_year))
        return out

    imdb_raw, douban_raw = await asyncio.gather(_search_all_imdb(), _search_all_douban())

    if tmdb_imdb_id:
        imdb_best = {
            "platform": "imdb",
            "id": tmdb_imdb_id,
            "title": (tmdb_best or {}).get("sub_title") or (tmdb_best or {}).get("title") or "",
            "year": target_year,
            "url": f"https://www.imdb.com/title/{tmdb_imdb_id}/",
        }
        imdb_cands = []
    elif wiki_imdb_id:
        imdb_best = {
            "platform": "imdb",
            "id": wiki_imdb_id,
            "title": imdb_queries[0] if imdb_queries else parsed.primary_title,
            "year": target_year,
            "url": f"https://www.imdb.com/title/{wiki_imdb_id}/",
        }
        imdb_cands = []
    elif local_imdb_best:
        imdb_best = local_imdb_best
        imdb_cands = local_imdb_cands
    elif local_ready:
        imdb_best = None
        imdb_cands = local_imdb_cands
    else:
        imdb_best, imdb_cands = _pick_best_or_candidates(
            imdb_raw, parsed.all_queries + imdb_queries, target_year, parsed.media_type_hint, parsed.zh_queries, imdb_queries, parsed.pinyin_queries
        )

    douban_best, douban_cands = _pick_best_or_candidates(
        douban_raw,
        ([tmdb_best["title"]] if tmdb_best and tmdb_best.get("title") else []) + parsed.all_queries,
        target_year,
        parsed.media_type_hint,
        parsed.zh_queries,
        parsed.foreign_queries,
        parsed.pinyin_queries,
    )

    if imdb_best and "rating" in imdb_best and imdb_best["rating"] is not None:
        imdb_detail = {
            "id": imdb_best["id"],
            "rating": imdb_best["rating"],
            "votes": imdb_best.get("votes"),
            "url": imdb_best["url"],
        }
    elif imdb_best:
        imdb_detail = await fetch_imdb_rating(imdb_best["id"])
    else:
        imdb_detail = None

    if douban_best and douban_best.get("rating") is not None:
        douban_detail = {
            "id": douban_best["id"],
            "rating": douban_best["rating"],
            "votes": douban_best.get("votes"),
            "url": douban_best["url"],
        }
    elif douban_best:
        douban_detail = await fetch_douban_rating(douban_best["id"])
    else:
        douban_detail = None

    imdb_rating = imdb_detail.get("rating") if imdb_detail else None
    douban_rating = douban_detail.get("rating") if douban_detail else None

    matched_title = (
        (douban_best or {}).get("title")
        or (tmdb_best or {}).get("title")
        or (imdb_best or {}).get("title")
        or parsed.primary_title
    )
    matched_original = (
        (tmdb_best or {}).get("sub_title")
        or (imdb_best or {}).get("title")
    )
    matched_year = (
        (tmdb_best or {}).get("year")
        or (imdb_best or {}).get("year")
        or (douban_best or {}).get("year")
        or parsed.year
    )

    combined = compute_combined_score(imdb_rating, douban_rating)
    has_any_confident = any([tmdb_best, imdb_best, douban_best])
    all_candidates = tmdb_cands[:3] + douban_cands[:3] + imdb_cands[:3]
    clean_candidates = [
        {k: v for k, v in c.items() if k not in ("_score", "_sim")} for c in all_candidates
    ]

    if has_any_confident:
        status = "matched"
    elif clean_candidates:
        status = "ambiguous"
    else:
        status = "unmatched"

    return {
        "match_status": status,
        "matched_title": matched_title if has_any_confident else None,
        "matched_original_title": matched_original if has_any_confident else None,
        "matched_year": matched_year if has_any_confident else parsed.year,
        "imdb_id": imdb_best["id"] if imdb_best else None,
        "imdb_rating": imdb_rating,
        "imdb_votes": imdb_detail.get("votes") if imdb_detail else None,
        "imdb_url": imdb_best["url"] if imdb_best else None,
        "douban_id": douban_best["id"] if douban_best else None,
        "douban_rating": douban_rating,
        "douban_votes": douban_detail.get("votes") if douban_detail else None,
        "douban_url": douban_best["url"] if douban_best else None,
        "combined_score": combined,
        "candidates": clean_candidates,
    }
