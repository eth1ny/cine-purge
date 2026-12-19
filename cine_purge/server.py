import asyncio
import hashlib
import json
import time
from collections import defaultdict
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .alist_client import AListReadOnlyClient, ScannedUnit
from .config import ALIST_BASE_URL, STATIC_DIR
from .db import get_conn, get_setting, init_db, set_setting
from .ratings.douban import (
    fetch_douban_imdb_id,
    fetch_douban_rating,
    is_douban_login_required,
    is_douban_rate_limited,
    reset_douban_login_flag,
    search_douban,
)
from .ratings.ai_resolver import ai_extract_media_info, is_ai_configured
from .ratings.imdb import fetch_imdb_rating
from .ratings.imdb_index import build_local_imdb_index, clear_local_index_files, get_index_stats, is_index_ready
from .ratings.matcher import _pick_best_or_candidates, compute_combined_score, resolve_media_ratings
from .ratings.tmdb import fetch_tmdb_external_ids, get_tmdb_key
from .title_parser import ParsedMediaInfo, parse_media_name, to_pinyin_compact
from .tree_parser import parse_baidu_tree_file

app = FastAPI(title="Cine-Purge", version="0.1.0")
STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

_SCAN_STATE: Dict[str, Any] = {
    "running": False,
    "phase": "idle",
    "scan_root": "",
    "current_path": "",
    "processed": 0,
    "total": 0,
    "started_at": None,
    "error": None,
}
_SCAN_TASK: Optional[asyncio.Task] = None


@app.on_event("startup")
def _on_startup() -> None:
    init_db()
    import threading
    from .ratings.imdb import _ensure_ratings_loaded
    threading.Thread(target=_ensure_ratings_loaded, daemon=True).start()


def _item_id(source: str, full_path: str) -> str:
    return hashlib.sha1(f"{source}:{full_path}".encode("utf-8")).hexdigest()[:20]


def _get_alist_client() -> AListReadOnlyClient:
    token = get_setting("alist_token", "")
    base_url = get_setting("alist_url", ALIST_BASE_URL) or ALIST_BASE_URL
    return AListReadOnlyClient(base_url=base_url, token=token)


class LoginRequest(BaseModel):
    username: Optional[str] = None
    password: Optional[str] = None
    token: Optional[str] = None
    base_url: Optional[str] = None


class ScanAlistRequest(BaseModel):
    root_path: Optional[str] = None
    max_items: int = 0
    refresh: bool = False


class ScanTreeRequest(BaseModel):
    file_path: str
    max_items: int = 0


class SelectCandidateRequest(BaseModel):
    platform: str
    id: str
    media_type: Optional[str] = None
    title: Optional[str] = None
    year: Optional[int] = None
    url: Optional[str] = None


class SettingsRequest(BaseModel):
    tmdb_api_key: Optional[str] = None
    omdb_api_key: Optional[str] = None
    douban_cookie: Optional[str] = None
    ai_base_url: Optional[str] = None
    ai_api_key: Optional[str] = None
    ai_model: Optional[str] = None


class ExportRequest(BaseModel):
    ids: List[str]
    format: str = "csv"  # "csv" | "markdown"


class PurgeRequest(BaseModel):
    ids: List[str]
    mode: str = "trash"  # "trash" (move to /<drive>/_cine_purge_trash) | "delete" (permanent)


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/status")
async def get_status():
    client = _get_alist_client()
    alist_ok = False
    alist_auth_required = False
    alist_msg = ""
    try:
        res = await client.check_auth()
        code = res.get("code")
        if code == 200:
            alist_ok = True
            alist_msg = "connected"
        elif code == 401:
            alist_auth_required = True
            alist_msg = res.get("message", "Login required")
        else:
            alist_msg = res.get("message", "Unknown response")
    except Exception as e:
        alist_msg = str(e)

    omdb_key = (get_setting("omdb_api_key", "") or "").strip()
    return {
        "alist_url": client.base_url,
        "alist_connected": alist_ok,
        "alist_auth_required": alist_auth_required,
        "alist_message": alist_msg,
        "tmdb_configured": bool(get_tmdb_key()),
        "omdb_configured": bool(omdb_key),
        "douban_configured": bool((get_setting("douban_cookie", "") or "").strip()),
        "douban_need_login": is_douban_login_required(),
        "imdb_index": get_index_stats(),
        "scan": _SCAN_STATE,
    }


@app.post("/api/index/build")
def api_build_index():
    import threading
    threading.Thread(target=build_local_imdb_index, daemon=True).start()
    return {"ok": True}


@app.post("/api/index/clear")
def api_clear_index():
    return clear_local_index_files()


@app.post("/api/cache/clear-scan")
def api_clear_scan_cache():
    """Clear only scanned cloud-drive items; preserve IMDb offline index, rating_cache, and settings."""
    with get_conn() as conn:
        deleted = conn.execute("DELETE FROM media_items").rowcount
    return {"ok": True, "deleted_count": deleted}


@app.get("/api/settings")
def get_app_settings():
    t_key = get_tmdb_key()
    o_key = (get_setting("omdb_api_key", "") or "").strip()
    d_ck = (get_setting("douban_cookie", "") or "").strip()
    ai_key = (get_setting("ai_api_key", "") or "").strip()
    ai_url = (get_setting("ai_base_url", "https://api.openai.com/v1") or "https://api.openai.com/v1").strip()
    ai_model = (get_setting("ai_model", "gpt-4o-mini") or "gpt-4o-mini").strip()
    return {
        "tmdb_configured": bool(t_key),
        "tmdb_masked": f"{t_key[:4]}...{t_key[-4:]}" if len(t_key) > 10 else ("已配置" if t_key else ""),
        "omdb_configured": bool(o_key),
        "omdb_masked": f"{o_key[:3]}...{o_key[-3:]}" if len(o_key) > 8 else ("已配置" if o_key else ""),
        "douban_configured": bool(d_ck),
        "ai_configured": bool(ai_key),
        "ai_masked": f"{ai_key[:4]}...{ai_key[-4:]}" if len(ai_key) > 10 else ("已配置" if ai_key else ""),
        "ai_base_url": ai_url,
        "ai_model": ai_model,
    }


@app.post("/api/settings")
def save_app_settings(req: SettingsRequest):
    if req.tmdb_api_key is not None:
        set_setting("tmdb_api_key", req.tmdb_api_key.strip())
    if req.omdb_api_key is not None:
        set_setting("omdb_api_key", req.omdb_api_key.strip())
    if req.douban_cookie is not None:
        set_setting("douban_cookie", req.douban_cookie.strip())
        reset_douban_login_flag()
    if req.ai_base_url is not None:
        set_setting("ai_base_url", req.ai_base_url.strip())
    if req.ai_api_key is not None:
        set_setting("ai_api_key", req.ai_api_key.strip())
    if req.ai_model is not None:
        set_setting("ai_model", req.ai_model.strip())
    return {"ok": True, "tmdb_configured": bool(get_tmdb_key()), "ai_configured": is_ai_configured()}


@app.post("/api/alist/login")
async def alist_login(req: LoginRequest):
    if req.base_url:
        set_setting("alist_url", req.base_url.strip().rstrip("/"))
    client = _get_alist_client()

    if req.token:
        client.token = req.token.strip()
        res = await client.check_auth()
        if res.get("code") != 200:
            raise HTTPException(status_code=401, detail=res.get("message", "Invalid token"))
        set_setting("alist_token", client.token)
        return {"ok": True}

    if not req.username or not req.password:
        raise HTTPException(status_code=400, detail="Username and password or token required")

    try:
        token = await client.login(req.username, req.password)
        set_setting("alist_token", token)
        return {"ok": True}
    except Exception as e:
        raise HTTPException(status_code=401, detail=str(e))


@app.get("/api/alist/browse")
async def browse_alist(path: str = Query("/")):
    client = _get_alist_client()
    norm_path = "/" + path.strip("/") if path.strip("/") else "/"
    try:
        entries = await client.list_dir(norm_path)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
    dirs = [
        {
            "name": e["name"],
            "path": f"{norm_path.rstrip('/')}/{e['name']}" if norm_path != "/" else f"/{e['name']}",
        }
        for e in entries
        if e.get("is_dir")
    ]
    parent = "/"
    if norm_path != "/":
        parts = norm_path.strip("/").split("/")[:-1]
        parent = "/" + "/".join(parts) if parts else "/"
    return {"path": norm_path, "parent": parent, "dirs": dirs}


@app.get("/api/roots")
async def list_roots():
    # Live AList roots
    alist_roots: List[Dict[str, Any]] = []
    client = _get_alist_client()
    try:
        res = await client.check_auth()
        if res.get("code") == 200:
            alist_roots = await client.list_roots()
    except Exception:
        pass

    # Cached roots in DB
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT root_path,
                   COUNT(*) AS total_count,
                   SUM(CASE WHEN match_status = 'matched' THEN 1 ELSE 0 END) AS matched_count,
                   SUM(CASE WHEN match_status = 'ambiguous' THEN 1 ELSE 0 END) AS ambiguous_count,
                   SUM(size_bytes) AS total_size
            FROM media_items
            GROUP BY root_path
            ORDER BY root_path ASC
            """
        ).fetchall()
    db_roots = [dict(r) for r in rows]
    return {"alist_roots": alist_roots, "scanned_roots": db_roots}


async def _process_units(units: List[ScannedUnit]) -> None:
    global _SCAN_STATE
    _SCAN_STATE["phase"] = "resolving"
    _SCAN_STATE["total"] = len(units)
    _SCAN_STATE["processed"] = 0
    _SCAN_STATE["started_at"] = time.time()

    # 1. Batch-fetch already resolved IDs & batch-insert non-media + pending items in ONE transaction
    with get_conn() as conn:
        resolved_ids = {
            row["id"]
            for row in conn.execute(
                "SELECT id FROM media_items WHERE match_status IN ('matched', 'ambiguous')"
            ).fetchall()
        }
        non_media_rows = []
        pending_rows = []
        to_resolve: List[ScannedUnit] = []

        for u in units:
            uid = _item_id(u.source, u.full_path)
            if not u.is_video_unit:
                non_media_rows.append(
                    (uid, u.source, u.root_path, u.full_path, u.display_name, 1 if u.is_dir else 0, u.file_count, u.size_bytes)
                )
            elif uid in resolved_ids:
                _SCAN_STATE["processed"] += 1
            else:
                pending_rows.append(
                    (uid, u.source, u.root_path, u.full_path, u.display_name, 1 if u.is_dir else 0, u.file_count, u.size_bytes)
                )
                to_resolve.append(u)

        if non_media_rows:
            conn.executemany(
                """
                INSERT INTO media_items(
                    id, source, root_path, full_path, display_name, is_dir,
                    file_count, size_bytes, media_type, match_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'other', 'non_media')
                ON CONFLICT(id) DO UPDATE SET
                    size_bytes = excluded.size_bytes,
                    file_count = excluded.file_count,
                    updated_at = CURRENT_TIMESTAMP
                """,
                non_media_rows,
            )
            _SCAN_STATE["processed"] += len(non_media_rows)

        if pending_rows:
            conn.executemany(
                """
                INSERT INTO media_items(
                    id, source, root_path, full_path, display_name, is_dir,
                    file_count, size_bytes, match_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending')
                ON CONFLICT(id) DO UPDATE SET
                    size_bytes = excluded.size_bytes,
                    file_count = excluded.file_count
                """,
                pending_rows,
            )

        # Clean up stale child file rows when a folder is now grouped as a single TV/disc unit
        for u in units:
            if u.is_dir:
                conn.execute(
                    "DELETE FROM media_items WHERE source = ? AND root_path = ? AND full_path LIKE ?",
                    (u.source, u.root_path, f"{u.full_path.rstrip('/')}/%"),
                )

    if not to_resolve:
        return

    local_fast = is_index_ready()
    sem = asyncio.Semaphore(32)
    batch_updates: List[tuple] = []
    batch_lock = asyncio.Lock()

    async def _flush_batch():
        if not batch_updates:
            return
        rows_to_write = batch_updates.copy()
        batch_updates.clear()
        with get_conn() as conn:
            conn.executemany(
                """
                UPDATE media_items SET
                    size_bytes = ?, file_count = ?, parsed_title = ?, parsed_year = ?,
                    media_type = ?, match_status = ?, matched_title = ?, matched_original_title = ?,
                    matched_year = ?, imdb_id = ?, imdb_rating = ?, imdb_votes = ?, imdb_url = ?,
                    douban_id = ?, douban_rating = ?, douban_votes = ?, douban_url = ?,
                    combined_score = ?, candidates_json = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                rows_to_write,
            )

    async def _handle_one(u: ScannedUnit):
        async with sem:
            uid = _item_id(u.source, u.full_path)
            parsed = parse_media_name(u.display_name, u.parent_names, u.is_dir)
            _SCAN_STATE["current_path"] = u.full_path
            res = await resolve_media_ratings(parsed, include_douban=False)

            row_tuple = (
                u.size_bytes,
                u.file_count,
                parsed.primary_title,
                parsed.year,
                parsed.media_type_hint,
                res["match_status"],
                res["matched_title"],
                res["matched_original_title"],
                res["matched_year"],
                res["imdb_id"],
                res["imdb_rating"],
                res["imdb_votes"],
                res["imdb_url"],
                res["douban_id"],
                res["douban_rating"],
                res["douban_votes"],
                res["douban_url"],
                res["combined_score"],
                json.dumps(res["candidates"], ensure_ascii=False),
                uid,
            )
            async with batch_lock:
                batch_updates.append(row_tuple)
                if len(batch_updates) >= 200:
                    await _flush_batch()
            _SCAN_STATE["processed"] += 1

    await asyncio.gather(*[_handle_one(u) for u in to_resolve])
    async with batch_lock:
        await _flush_batch()


async def _run_alist_scan(root_path: Optional[str], max_items: int, refresh: bool = False) -> None:
    global _SCAN_STATE
    try:
        _SCAN_STATE.update(
            {"running": True, "phase": "listing", "scan_root": root_path or "/", "current_path": root_path or "/", "processed": 0, "total": 0, "started_at": time.time(), "error": None}
        )
        client = _get_alist_client()
        roots = [{"path": root_path}] if root_path else await client.list_roots()
        all_units: List[ScannedUnit] = []
        for r in roots:
            def _cb(p: str, cnt: int):
                _SCAN_STATE["current_path"] = p
                _SCAN_STATE["processed"] = cnt

            units = await client.walk_root(r["path"], progress_cb=_cb, refresh=refresh)
            all_units.extend(units)
        if max_items > 0:
            all_units = all_units[:max_items]
        await _process_units(all_units)
        _SCAN_STATE["phase"] = "done"
    except Exception as e:
        _SCAN_STATE["error"] = str(e)
        _SCAN_STATE["phase"] = "error"
    finally:
        _SCAN_STATE["running"] = False


async def _run_local_tree_scan(file_path: str, max_items: int) -> None:
    global _SCAN_STATE
    try:
        _SCAN_STATE.update(
            {"running": True, "phase": "listing", "current_path": file_path, "processed": 0, "total": 0, "started_at": time.time(), "error": None}
        )
        tree_map = await asyncio.to_thread(parse_baidu_tree_file, file_path)
        all_units: List[ScannedUnit] = []
        for _, units in tree_map.items():
            all_units.extend(units)
        if max_items > 0:
            all_units = all_units[:max_items]
        await _process_units(all_units)
        _SCAN_STATE["phase"] = "done"
    except Exception as e:
        _SCAN_STATE["error"] = str(e)
        _SCAN_STATE["phase"] = "error"
    finally:
        _SCAN_STATE["running"] = False


@app.post("/api/scan/alist")
async def start_alist_scan(req: ScanAlistRequest):
    global _SCAN_TASK
    if _SCAN_STATE["running"]:
        raise HTTPException(status_code=409, detail="Scan already running")
    _SCAN_TASK = asyncio.create_task(_run_alist_scan(req.root_path, req.max_items, req.refresh))
    return {"ok": True}


@app.post("/api/scan/stop")
async def stop_scan():
    global _SCAN_TASK
    if _SCAN_TASK and not _SCAN_TASK.done():
        _SCAN_TASK.cancel()
    _SCAN_STATE["running"] = False
    _SCAN_STATE["phase"] = "stopped"
    return {"ok": True}


class EnrichDoubanRequest(BaseModel):
    root_path: Optional[str] = None
    limit: int = 500


async def _run_douban_enrich(root_path: Optional[str], limit: int) -> None:
    global _SCAN_STATE
    try:
        reset_douban_login_flag()
        clauses = ["match_status IN ('matched', 'unmatched', 'ambiguous')", "douban_rating IS NULL"]
        params: List[Any] = []
        if root_path and root_path != "ALL":
            clauses.append("root_path = ?")
            params.append(root_path)
        where_sql = "WHERE " + " AND ".join(clauses)
        with get_conn() as conn:
            rows = conn.execute(
                f"SELECT id, display_name, is_dir, imdb_id, matched_title, matched_original_title, parsed_title, matched_year, imdb_rating FROM media_items {where_sql} ORDER BY CASE WHEN combined_score IS NULL THEN 1 ELSE 0 END ASC, combined_score ASC, size_bytes DESC LIMIT ?",
                params + [limit],
            ).fetchall()

        _SCAN_STATE.update({
            "running": True, "phase": "resolving", "scan_root": root_path or "全部", "current_path": "正在补全豆瓣评分...",
            "processed": 0, "total": len(rows), "started_at": time.time(), "error": None
        })
        sem = asyncio.Semaphore(2)

        async def _one(row):
            async with sem:
                if is_douban_login_required() or is_douban_rate_limited():
                    return
                parsed = parse_media_name(row["display_name"], [], bool(row["is_dir"]))
                queries = []
                for cand_q in (parsed.zh_queries + [row["parsed_title"], row["matched_title"], row["matched_original_title"]]):
                    if cand_q and cand_q not in queries:
                        queries.append(cand_q)

                raw_cands: List[Dict[str, Any]] = []
                for q in queries[:3]:
                    raw_cands.extend(await search_douban(q, row["matched_year"]))
                    if raw_cands or is_douban_rate_limited():
                        break

                mtype_hint = "tv" if row["is_dir"] else "unknown"
                best, _ = _pick_best_or_candidates(
                    raw_cands, queries, row["matched_year"], mtype_hint, parsed.zh_queries, parsed.foreign_queries
                )
                if not best and raw_cands and row["matched_year"]:
                    # Exact year fallback if title differs in translation
                    yr_matches = [c for c in raw_cands if c.get("year") == row["matched_year"]]
                    if len(yr_matches) == 1:
                        best = yr_matches[0]

                if best:
                    if best.get("rating") is not None:
                        rating_val = best["rating"]
                        votes_val = best.get("votes")
                    else:
                        detail = await fetch_douban_rating(best["id"])
                        rating_val = detail.get("rating")
                        votes_val = detail.get("votes")
                    if rating_val is not None:
                        imdb_id_val = row["imdb_id"]
                        imdb_rating_val = row["imdb_rating"]
                        imdb_votes_val = None
                        imdb_url_val = None
                        # Cross-bridge: if item had no IMDb ID (e.g. Chinese-only filename), grab tt-ID from Douban page!
                        if not imdb_id_val:
                            bridged_tt = await fetch_douban_imdb_id(best["id"])
                            if bridged_tt:
                                imdb_detail = await fetch_imdb_rating(bridged_tt)
                                imdb_id_val = bridged_tt
                                imdb_rating_val = imdb_detail.get("rating")
                                imdb_votes_val = imdb_detail.get("votes")
                                imdb_url_val = imdb_detail.get("url")
                        comb = compute_combined_score(imdb_rating_val, rating_val)
                        with get_conn() as conn:
                            if imdb_id_val and not row["imdb_id"]:
                                conn.execute(
                                    "UPDATE media_items SET match_status='matched', matched_title=COALESCE(matched_title, ?), douban_id=?, douban_rating=?, douban_votes=?, douban_url=?, imdb_id=?, imdb_rating=?, imdb_votes=?, imdb_url=?, combined_score=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                                    (best["title"], best["id"], rating_val, votes_val, best["url"], imdb_id_val, imdb_rating_val, imdb_votes_val, imdb_url_val, comb, row["id"]),
                                )
                            else:
                                conn.execute(
                                    "UPDATE media_items SET match_status='matched', matched_title=COALESCE(matched_title, ?), douban_id=?, douban_rating=?, douban_votes=?, douban_url=?, combined_score=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                                    (best["title"], best["id"], rating_val, votes_val, best["url"], comb, row["id"]),
                                )
                _SCAN_STATE["processed"] += 1

        await asyncio.gather(*[_one(r) for r in rows])
        if is_douban_rate_limited():
            _SCAN_STATE["error"] = "豆瓣触发访问频率限制（访问超限），请稍等 1-2 分钟后再继续点「补全豆瓣」。"
            _SCAN_STATE["phase"] = "error"
        elif is_douban_login_required():
            _SCAN_STATE["error"] = "豆瓣接口返回 403 需要登录 (code 103)，请在「索引与 API」填入你的豆瓣 Cookie 后重试。"
            _SCAN_STATE["phase"] = "error"
        else:
            _SCAN_STATE["phase"] = "done"
    except Exception as e:
        _SCAN_STATE["error"] = str(e)
        _SCAN_STATE["phase"] = "error"
    finally:
        _SCAN_STATE["running"] = False


@app.post("/api/enrich/douban")
async def start_douban_enrich(req: EnrichDoubanRequest):
    global _SCAN_TASK
    if _SCAN_STATE["running"]:
        raise HTTPException(status_code=409, detail="Task already running")
    _SCAN_TASK = asyncio.create_task(_run_douban_enrich(req.root_path, req.limit))
    return {"ok": True}


async def _run_unresolved_enrich(root_path: Optional[str], limit: int) -> None:
    global _SCAN_STATE
    try:
        clauses = ["match_status IN ('unmatched', 'ambiguous')"]
        params: List[Any] = []
        if root_path and root_path != "ALL":
            clauses.append("(root_path = ? OR full_path LIKE ?)")
            params.extend([root_path, f"{root_path.rstrip('/')}/%"])
        where_sql = "WHERE " + " AND ".join(clauses)
        with get_conn() as conn:
            rows = conn.execute(
                f"SELECT id, root_path, full_path, display_name, is_dir FROM media_items {where_sql} ORDER BY size_bytes DESC LIMIT ?",
                params + [limit],
            ).fetchall()

        _SCAN_STATE.update({
            "running": True, "phase": "enrich_unresolved", "scan_root": root_path or "ALL",
            "total": len(rows), "processed": 0, "current_item": "", "error": None, "started_at": time.time(),
        })
        if not rows:
            _SCAN_STATE["phase"] = "done"
            return

        sem = asyncio.Semaphore(4)

        async def _one(row):
            async with sem:
                _SCAN_STATE["current_item"] = row["full_path"]
                parts = [p for p in row["full_path"].split("/") if p]
                parents = parts[:-1]
                parsed = parse_media_name(row["display_name"], parents, is_dir=bool(row["is_dir"]))
                res = await resolve_media_ratings(parsed, include_douban=False, allow_wiki_bridge=True)

                # Layer 3: Optional AI fallback when still unmatched and user configured AI API
                if res["match_status"] == "unmatched" and not parsed.is_non_cinema and is_ai_configured():
                    ai_data = await ai_extract_media_info(row["display_name"], parents)
                    if ai_data and not ai_data.get("is_non_cinema"):
                        zh = [ai_data["title_zh"]] if ai_data.get("title_zh") else []
                        fg = [ai_data["title_en"]] if ai_data.get("title_en") else []
                        all_q = [q for q in (zh + fg) if q]
                        if all_q:
                            ai_parsed = ParsedMediaInfo(
                                raw_name=row["display_name"],
                                primary_title=all_q[0],
                                year=ai_data.get("year") or parsed.year,
                                media_type_hint=ai_data.get("media_type") or parsed.media_type_hint,
                                is_non_cinema=False,
                                zh_queries=zh,
                                foreign_queries=fg,
                                pinyin_queries=[to_pinyin_compact(zh[0])] if zh else [],
                                all_queries=all_q,
                            )
                            res = await resolve_media_ratings(ai_parsed, include_douban=False, allow_wiki_bridge=True)

                if res["match_status"] in ("matched", "ambiguous"):
                    with get_conn() as conn:
                        conn.execute(
                            """
                            UPDATE media_items SET
                                parsed_title = ?, parsed_year = ?, match_status = ?,
                                matched_title = COALESCE(?, matched_title),
                                matched_original_title = COALESCE(?, matched_original_title),
                                matched_year = COALESCE(?, matched_year),
                                imdb_id = COALESCE(?, imdb_id),
                                imdb_rating = COALESCE(?, imdb_rating),
                                imdb_votes = COALESCE(?, imdb_votes),
                                imdb_url = COALESCE(?, imdb_url),
                                combined_score = COALESCE(?, combined_score),
                                candidates_json = ?,
                                updated_at = CURRENT_TIMESTAMP
                            WHERE id = ?
                            """,
                            (
                                parsed.primary_title, parsed.year, res["match_status"],
                                res["matched_title"], res["matched_original_title"], res["matched_year"],
                                res["imdb_id"], res["imdb_rating"], res["imdb_votes"], res["imdb_url"],
                                res["combined_score"], json.dumps(res["candidates"], ensure_ascii=False),
                                row["id"],
                            ),
                        )
                _SCAN_STATE["processed"] += 1

        await asyncio.gather(*[_one(r) for r in rows])
        _SCAN_STATE["phase"] = "done"
    except Exception as e:
        _SCAN_STATE["error"] = str(e)
        _SCAN_STATE["phase"] = "error"
    finally:
        _SCAN_STATE["running"] = False


@app.post("/api/enrich/unresolved")
async def start_unresolved_enrich(req: EnrichDoubanRequest):
    global _SCAN_TASK
    if _SCAN_STATE["running"]:
        raise HTTPException(status_code=409, detail="Task already running")
    _SCAN_TASK = asyncio.create_task(_run_unresolved_enrich(req.root_path, req.limit))
    return {"ok": True}


@app.post("/api/scan/local-tree")
async def start_local_tree_scan(req: ScanTreeRequest):
    global _SCAN_TASK
    if _SCAN_STATE["running"]:
        raise HTTPException(status_code=409, detail="Scan already running")
    if not Path(req.file_path).exists():
        raise HTTPException(status_code=404, detail="File not found")
    _SCAN_TASK = asyncio.create_task(_run_local_tree_scan(req.file_path, req.max_items))
    return {"ok": True}


@app.get("/api/items")
def get_items(
    root: str = Query("ALL"),
    sort: str = Query("rating_asc"),
    status: str = Query("auto"),
    platforms: str = Query("imdb,douban"),
    search: str = Query(""),
    limit: int = Query(2000),
):
    plat_set = {p.strip().lower() for p in platforms.split(",") if p.strip()}
    use_imdb = "imdb" in plat_set or not plat_set
    use_douban = "douban" in plat_set or not plat_set

    if use_imdb and use_douban:
        eff_score_sql = (
            "CASE WHEN douban_rating IS NOT NULL AND imdb_rating IS NOT NULL "
            "THEN ROUND(douban_rating * 0.6 + imdb_rating * 0.4, 2) "
            "WHEN douban_rating IS NOT NULL THEN douban_rating "
            "ELSE imdb_rating END"
        )
    elif use_douban:
        eff_score_sql = "douban_rating"
    else:
        eff_score_sql = "imdb_rating"

    clauses = []
    params: List[Any] = []

    if root and root != "ALL":
        clauses.append("(root_path = ? OR full_path LIKE ?)")
        params.extend([root, f"{root.rstrip('/')}/%"])

    if search.strip():
        q = f"%{search.strip()}%"
        clauses.append(
            "(display_name LIKE ? OR matched_title LIKE ? OR matched_original_title LIKE ? OR full_path LIKE ?)"
        )
        params.extend([q, q, q, q])

    # Sort-specific inclusion rules per user requirements:
    # - rating_asc / rating_desc: identified media works (or filter_status if explicitly requested)
    # - size_desc / size_asc: ALL files!
    # - year_desc / year_asc: ONLY identified media works!
    if status == "auto":
        if sort in ("rating_asc", "rating_desc"):
            clauses.append("match_status IN ('matched', 'ambiguous')")
        elif sort in ("year_desc", "year_asc"):
            clauses.append("match_status = 'matched' AND matched_year IS NOT NULL")
        # For size_desc / size_asc: no status filter -> includes ALL files!
    elif status != "all":
        clauses.append("match_status = ?")
        params.append(status)

    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""

    order_map = {
        "rating_asc": f"CASE WHEN ({eff_score_sql}) IS NULL THEN 1 ELSE 0 END ASC, ({eff_score_sql}) ASC, display_name ASC",
        "rating_desc": f"CASE WHEN ({eff_score_sql}) IS NULL THEN 1 ELSE 0 END ASC, ({eff_score_sql}) DESC, display_name ASC",
        "size_desc": "size_bytes DESC, display_name ASC",
        "size_asc": "size_bytes ASC, display_name ASC",
        "year_desc": f"CASE WHEN matched_year IS NULL THEN 1 ELSE 0 END ASC, matched_year DESC, ({eff_score_sql}) ASC",
        "year_asc": f"CASE WHEN matched_year IS NULL THEN 1 ELSE 0 END ASC, matched_year ASC, ({eff_score_sql}) ASC",
    }
    order_sql = order_map.get(sort, order_map["rating_asc"])

    sql = f"SELECT * FROM media_items {where_sql} ORDER BY {order_sql} LIMIT ?"
    sum_sql = (
        f"SELECT COUNT(*) AS total_items, "
        f"COALESCE(SUM(file_count), 0) AS total_files, "
        f"COALESCE(SUM(size_bytes), 0) AS total_bytes "
        f"FROM media_items {where_sql}"
    )

    with get_conn() as conn:
        sum_row = dict(conn.execute(sum_sql, params).fetchone())
        rows = conn.execute(sql, params + [limit]).fetchall()

    items = []
    for r in rows:
        d = dict(r)
        try:
            d["candidates"] = json.loads(d.get("candidates_json") or "[]")
        except Exception:
            d["candidates"] = []
        d.pop("candidates_json", None)
        items.append(d)

    return {"items": items, "count": len(items), "summary": sum_row}


@app.post("/api/items/{item_id}/select-candidate")
async def select_candidate(item_id: str, req: SelectCandidateRequest):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM media_items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Item not found")
        item = dict(row)

    imdb_rating = item["imdb_rating"]
    imdb_votes = item["imdb_votes"]
    imdb_id = item["imdb_id"]
    imdb_url = item["imdb_url"]

    douban_rating = item["douban_rating"]
    douban_votes = item["douban_votes"]
    douban_id = item["douban_id"]
    douban_url = item["douban_url"]

    if req.platform == "imdb":
        detail = await fetch_imdb_rating(req.id)
        imdb_id = req.id
        imdb_rating = detail.get("rating")
        imdb_votes = detail.get("votes")
        imdb_url = req.url or detail.get("url")
    elif req.platform == "douban":
        detail = await fetch_douban_rating(req.id)
        douban_id = req.id
        douban_rating = detail.get("rating")
        douban_votes = detail.get("votes")
        douban_url = req.url or detail.get("url")
    elif req.platform == "tmdb" and req.media_type:
        ext = await fetch_tmdb_external_ids(req.media_type, req.id)
        if ext.get("imdb_id"):
            imdb_id = ext["imdb_id"]
            detail = await fetch_imdb_rating(imdb_id)
            imdb_rating = detail.get("rating")
            imdb_votes = detail.get("votes")
            imdb_url = detail.get("url")

    combined = compute_combined_score(imdb_rating, douban_rating)
    matched_title = req.title or item["matched_title"] or item["parsed_title"]
    matched_year = req.year or item["matched_year"] or item["parsed_year"]

    with get_conn() as conn:
        conn.execute(
            """
            UPDATE media_items SET
                match_status = 'matched',
                matched_title = ?,
                matched_year = ?,
                imdb_id = ?, imdb_rating = ?, imdb_votes = ?, imdb_url = ?,
                douban_id = ?, douban_rating = ?, douban_votes = ?, douban_url = ?,
                combined_score = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (
                matched_title,
                matched_year,
                imdb_id, imdb_rating, imdb_votes, imdb_url,
                douban_id, douban_rating, douban_votes, douban_url,
                combined,
                item_id,
            ),
        )
        updated = dict(conn.execute("SELECT * FROM media_items WHERE id = ?", (item_id,)).fetchone())
    try:
        updated["candidates"] = json.loads(updated.get("candidates_json") or "[]")
    except Exception:
        updated["candidates"] = []
    updated.pop("candidates_json", None)
    return {"ok": True, "item": updated}


@app.post("/api/export")
def export_purge_list(req: ExportRequest):
    if not req.ids:
        raise HTTPException(status_code=400, detail="No items selected")
    placeholders = ",".join("?" for _ in req.ids)
    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT * FROM media_items WHERE id IN ({placeholders}) ORDER BY combined_score ASC, size_bytes DESC",
            req.ids,
        ).fetchall()

    items = [dict(r) for r in rows]
    total_bytes = sum(int(i.get("size_bytes") or 0) for i in items)
    total_gb = total_bytes / (1024 ** 3)

    if req.format == "markdown":
        lines = [
            "# Cine-Purge 待清理影视清单（只读评估）",
            "",
            f"- 选中条目数：{len(items)}",
            f"- 预计释放空间：{total_gb:.2f} GB",
            "",
            "| 路径 | 识别片名 | 年份 | IMDb | 豆瓣 | 综合分 | 体积 (GB) |",
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
        for i in items:
            title = i.get("matched_title") or i.get("parsed_title") or i.get("display_name")
            yr = i.get("matched_year") or i.get("parsed_year") or "—"
            im = f"{i['imdb_rating']:.1f}" if i.get("imdb_rating") is not None else "—"
            db = f"{i['douban_rating']:.1f}" if i.get("douban_rating") is not None else "—"
            cs = f"{i['combined_score']:.2f}" if i.get("combined_score") is not None else "—"
            gb = (i.get("size_bytes") or 0) / (1024 ** 3)
            lines.append(f"| `{i['full_path']}` | {title} | {yr} | {im} | {db} | {cs} | {gb:.2f} |")
        content = "\n".join(lines)
        return Response(
            content=content.encode("utf-8-sig"),
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="cine-purge-list.md"'},
        )

    import csv
    import io
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Root", "Full Path", "Display Name", "Matched Title", "Year", "IMDb", "Douban", "Combined Score", "Size (Bytes)", "Size (GB)"])
    for i in items:
        gb = (i.get("size_bytes") or 0) / (1024 ** 3)
        writer.writerow([
            i.get("root_path", ""),
            i.get("full_path", ""),
            i.get("display_name", ""),
            i.get("matched_title") or i.get("parsed_title") or "",
            i.get("matched_year") or i.get("parsed_year") or "",
            i.get("imdb_rating") if i.get("imdb_rating") is not None else "",
            i.get("douban_rating") if i.get("douban_rating") is not None else "",
            i.get("combined_score") if i.get("combined_score") is not None else "",
            i.get("size_bytes") or 0,
            f"{gb:.3f}",
        ])
    return Response(
        content=buf.getvalue().encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="cine-purge-list.csv"'},
    )


@app.post("/api/alist/purge")
async def purge_alist_items(req: PurgeRequest):
    if not req.ids:
        raise HTTPException(status_code=400, detail="No items selected")
    if req.mode not in ("trash", "delete"):
        raise HTTPException(status_code=400, detail="Invalid mode; must be 'trash' or 'delete'")

    placeholders = ",".join("?" for _ in req.ids)
    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT id, source, full_path FROM media_items WHERE id IN ({placeholders})",
            req.ids,
        ).fetchall()

    client = _get_alist_client()
    grouped: Dict[tuple[str, str], List[tuple[str, str]]] = defaultdict(list)
    errors: List[str] = []

    for r in rows:
        if r["source"] != "alist":
            errors.append(f"跳过非 AList 在线条目: {r['full_path']}")
            continue
        p = PurePosixPath(r["full_path"])
        parts = p.parts  # ('/', 'BaiduNetdisk', ...)
        if len(parts) < 3:
            errors.append(f"跳过根挂载目录: {r['full_path']}")
            continue
        drive_root = f"/{parts[1]}"
        parent_dir = str(p.parent)
        grouped[(drive_root, parent_dir)].append((r["id"], p.name))

    succeeded_ids: List[str] = []
    created_trash_dirs: set[str] = set()

    for (drive_root, parent_dir), entries in grouped.items():
        names = [e[1] for e in entries]
        item_ids = [e[0] for e in entries]
        try:
            if req.mode == "trash":
                trash_dir = f"{drive_root}/_cine_purge_trash"
                if parent_dir == trash_dir or parent_dir.startswith(f"{trash_dir}/"):
                    errors.append(f"已在隔离区中: {parent_dir}")
                    continue
                if trash_dir not in created_trash_dirs:
                    await client.mkdir(trash_dir)
                    created_trash_dirs.add(trash_dir)
                await client.move_items(parent_dir, trash_dir, names)
            else:
                await client.remove_items(parent_dir, names)
            succeeded_ids.extend(item_ids)
        except Exception as e:
            errors.append(str(e))

    if succeeded_ids:
        ph = ",".join("?" for _ in succeeded_ids)
        with get_conn() as conn:
            conn.execute(f"DELETE FROM media_items WHERE id IN ({ph})", succeeded_ids)

    return {
        "ok": len(errors) == 0,
        "mode": req.mode,
        "succeeded_count": len(succeeded_ids),
        "succeeded_ids": succeeded_ids,
        "errors": errors,
    }
