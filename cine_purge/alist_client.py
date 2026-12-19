import asyncio
import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Callable, Dict, List, Optional
import httpx

from .config import ALIST_BASE_URL, VIDEO_EXTENSIONS

SEASON_DIR_RE = re.compile(
    r"^(?:s(?:eason)?\s*\d{1,2}|第[一二三四五六七八九十\d]+季)$", re.IGNORECASE
)
EPISODE_FILE_RE = re.compile(
    r"(?:s\d{1,2}e\d{1,3}|ep?\s*\d{1,3}|第\s*[一二三四五六七八九十\d]+\s*[集话夜回期]|^\d{1,3}$)",
    re.IGNORECASE,
)
YEAR_KEEP_RE = re.compile(r"(?<!\d)(?:19\d{2}|20[0-2]\d)(?!\d)")
EP_NUM_STRIP_RE = re.compile(r"(?<!\d)\d{1,3}(?!\d)")
DISC_DIR_NAMES = {"bdmv", "video_ts", "certificate"}


@dataclass
class ScannedUnit:
    source: str
    root_path: str
    full_path: str
    display_name: str
    parent_names: List[str]
    is_dir: bool
    file_count: int
    size_bytes: int
    is_video_unit: bool


OBFUSCATED_VIDEO_RE = re.compile(
    r"\.(?:mp4|mkv|avi|mov|wmv|flv|webm|m4v|ts|m2ts|mts|rmvb|rm|vob|iso|mpg|mpeg)\d+$",
    re.IGNORECASE,
)
ARCHIVE_EXTENSIONS = {".rar", ".zip", ".7z"}
YEAR_IN_NAME_RE = re.compile(r"(?<!\d)(?:19\d{2}|20[0-2]\d)(?!\d)")
MULTI_PART_TRAIL_RE = re.compile(r"\.part([2-9]|\d{2,})\.(?:rar|zip|7z)$", re.IGNORECASE)


def _is_video_file(name: str) -> bool:
    low = name.lower()
    ext = PurePosixPath(low).suffix
    if ext in VIDEO_EXTENSIONS or OBFUSCATED_VIDEO_RE.search(low):
        return True
    if ext in ARCHIVE_EXTENSIONS and not MULTI_PART_TRAIL_RE.search(low):
        return bool(YEAR_IN_NAME_RE.search(name))
    return False


def _looks_like_episode(filename: str) -> bool:
    stem = PurePosixPath(filename).stem.strip()
    return bool(EPISODE_FILE_RE.search(stem))


def _episode_skeleton(filename: str) -> str:
    stem = PurePosixPath(filename).stem.strip().lower()
    years = YEAR_KEEP_RE.findall(stem)
    s = EP_NUM_STRIP_RE.sub("#", stem)
    s = re.sub(r"(?<=[^\d])\d{1,3}(?=[^\d]|$)", "#", s)
    return f"{s}|{'_'.join(years)}"


def _is_episode_folder(video_files: List[dict | str]) -> bool:
    if len(video_files) < 2:
        return False
    names = [v["name"] if isinstance(v, dict) else v for v in video_files]
    if sum(1 for n in names if _looks_like_episode(n)) >= len(names) * 0.6:
        return True
    from collections import Counter
    skeletons = Counter(_episode_skeleton(n) for n in names)
    most_common_cnt = skeletons.most_common(1)[0][1]
    return most_common_cnt >= max(2, len(names) * 0.6)


class AListReadOnlyClient:
    """Strictly read-only AList v3 API client with connection pooling & high concurrency."""

    def __init__(self, base_url: str = ALIST_BASE_URL, token: Optional[str] = None):
        self.base_url = base_url.rstrip("/")
        self.token = token or ""

    def _headers(self) -> Dict[str, str]:
        h = {"Content-Type": "application/json"}
        if self.token:
            h["Authorization"] = self.token
        return h

    def _make_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=30.0,
            trust_env=False,
            limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
        )

    async def check_auth(self) -> Dict[str, Any]:
        async with self._make_client() as client:
            resp = await client.post(
                f"{self.base_url}/api/fs/list",
                headers=self._headers(),
                json={"path": "/", "password": "", "page": 1, "per_page": 1, "refresh": False},
            )
            return resp.json()

    async def login(self, username: str, password: str) -> str:
        async with self._make_client() as client:
            resp = await client.post(
                f"{self.base_url}/api/auth/login",
                json={"username": username, "password": password},
            )
            data = resp.json()
            if data.get("code") != 200:
                raise RuntimeError(data.get("message") or "AList login failed")
            token = data["data"]["token"]
            self.token = token
            return token

    async def list_dir(
        self,
        path: str,
        per_page: int = 500,
        refresh: bool = False,
        client: Optional[httpx.AsyncClient] = None,
    ) -> List[Dict[str, Any]]:
        """Fetch ALL pages of a directory from AList (handles AList per_page caps)."""
        all_entries: List[Dict[str, Any]] = []
        page = 1
        page_size = per_page if per_page > 0 else 500

        async def _fetch_page(c: httpx.AsyncClient, pg: int) -> Dict[str, Any]:
            payload = {
                "path": path,
                "password": "",
                "page": pg,
                "per_page": page_size,
                "refresh": refresh and pg == 1,
            }
            resp = await c.post(
                f"{self.base_url}/api/fs/list", headers=self._headers(), json=payload
            )
            return resp.json()

        own_client = client is None
        c = self._make_client() if own_client else client
        try:
            while True:
                data = await _fetch_page(c, page)
                if data.get("code") != 200:
                    raise RuntimeError(f"AList list_dir({path}) failed: {data.get('message')}")
                d = data.get("data") or {}
                content = d.get("content") or []
                total = int(d.get("total") or 0)
                all_entries.extend(content)
                if not content or (total > 0 and len(all_entries) >= total) or (total == 0 and len(content) < page_size):
                    break
                page += 1
        finally:
            if own_client:
                await c.aclose()

        return all_entries

    async def list_roots(self) -> List[Dict[str, Any]]:
        items = await self.list_dir("/")
        return [
            {"name": item["name"], "path": f"/{item['name']}"}
            for item in items
            if item.get("is_dir")
        ]

    async def mkdir(self, path: str) -> None:
        async with self._make_client() as client:
            resp = await client.post(
                f"{self.base_url}/api/fs/mkdir",
                headers=self._headers(),
                json={"path": path},
            )
            data = resp.json()
            # 200 = created; ignore "exist" error if folder already exists
            if data.get("code") != 200 and "exist" not in str(data.get("message", "")).lower():
                raise RuntimeError(f"AList mkdir({path}) failed: {data.get('message')}")

    async def move_items(self, src_dir: str, dst_dir: str, names: List[str]) -> None:
        if not names:
            return
        async with self._make_client() as client:
            resp = await client.post(
                f"{self.base_url}/api/fs/move",
                headers=self._headers(),
                json={"src_dir": src_dir, "dst_dir": dst_dir, "names": names},
            )
            data = resp.json()
            if data.get("code") != 200:
                raise RuntimeError(f"AList move({src_dir} -> {dst_dir}) failed: {data.get('message')}")

    async def remove_items(self, dir_path: str, names: List[str]) -> None:
        if not names:
            return
        async with self._make_client() as client:
            resp = await client.post(
                f"{self.base_url}/api/fs/remove",
                headers=self._headers(),
                json={"dir": dir_path, "names": names},
            )
            data = resp.json()
            if data.get("code") != 200:
                raise RuntimeError(f"AList remove({dir_path}) failed: {data.get('message')}")

    async def _sum_dir_stats(
        self,
        path: str,
        client: httpx.AsyncClient,
        sem: asyncio.Semaphore,
        max_depth: int = 8,
    ) -> tuple[int, int, bool]:
        if max_depth <= 0:
            return 0, 0, False
        async with sem:
            entries = await self.list_dir(path, client=client)
        total_size = 0
        total_files = 0
        has_video = False
        sub_tasks = []
        for e in entries:
            name = e["name"]
            if e.get("is_dir"):
                sub_path = f"{path.rstrip('/')}/{name}"
                sub_tasks.append(self._sum_dir_stats(sub_path, client, sem, max_depth - 1))
            else:
                total_size += int(e.get("size") or 0)
                total_files += 1
                if _is_video_file(name):
                    has_video = True
        if sub_tasks:
            for s, c, v in await asyncio.gather(*sub_tasks):
                total_size += s
                total_files += c
                has_video = has_video or v
        return total_size, total_files, has_video

    async def walk_root(
        self,
        root_path: str,
        progress_cb: Optional[Callable[[str, int], None]] = None,
        concurrency: int = 16,
        refresh: bool = False,
    ) -> List[ScannedUnit]:
        units: List[ScannedUnit] = []
        sem = asyncio.Semaphore(concurrency)
        async with self._make_client() as client:
            await self._walk_dir(
                root_path, root_path, [], units, progress_cb, client, sem, refresh
            )
        return units

    async def _walk_dir(
        self,
        root_path: str,
        current_path: str,
        parent_names: List[str],
        units: List[ScannedUnit],
        progress_cb: Optional[Callable[[str, int], None]],
        client: httpx.AsyncClient,
        sem: asyncio.Semaphore,
        refresh: bool = False,
    ) -> None:
        if progress_cb:
            progress_cb(current_path, len(units))

        async with sem:
            entries = None
            for attempt in range(3):
                try:
                    entries = await self.list_dir(current_path, refresh=refresh, client=client)
                    break
                except Exception:
                    if attempt == 2:
                        return
                    await asyncio.sleep(0.5 * (attempt + 1))
            if entries is None:
                return

        dirs = [e for e in entries if e.get("is_dir")]
        files = [e for e in entries if not e.get("is_dir")]

        dir_names_lower = {d["name"].lower() for d in dirs}
        video_files = [f for f in files if _is_video_file(f["name"])]

        if current_path != root_path:
            if dir_names_lower & DISC_DIR_NAMES:
                size_b, cnt, _ = await self._sum_dir_stats(
                    current_path, client, sem, max_depth=4
                )
                units.append(
                    ScannedUnit(
                        source="alist",
                        root_path=root_path,
                        full_path=current_path,
                        display_name=PurePosixPath(current_path).name,
                        parent_names=parent_names[:-1],
                        is_dir=True,
                        file_count=max(cnt, 1),
                        size_bytes=size_b,
                        is_video_unit=True,
                    )
                )
                return

            has_season_subdirs = any(SEASON_DIR_RE.match(d["name"].strip()) for d in dirs)
            if has_season_subdirs and not video_files:
                size_b, cnt, has_vid = await self._sum_dir_stats(
                    current_path, client, sem, max_depth=3
                )
                if has_vid:
                    units.append(
                        ScannedUnit(
                            source="alist",
                            root_path=root_path,
                            full_path=current_path,
                            display_name=PurePosixPath(current_path).name,
                            parent_names=parent_names[:-1],
                            is_dir=True,
                            file_count=max(cnt, 1),
                            size_bytes=size_b,
                            is_video_unit=True,
                        )
                    )
                    return

            if _is_episode_folder(video_files):
                if dirs:
                    total_size, total_cnt, _ = await self._sum_dir_stats(current_path, client, sem, max_depth=8)
                else:
                    total_size = sum(int(f.get("size") or 0) for f in files)
                    total_cnt = len(files)
                units.append(
                    ScannedUnit(
                        source="alist",
                        root_path=root_path,
                        full_path=current_path,
                        display_name=PurePosixPath(current_path).name,
                        parent_names=parent_names[:-1],
                        is_dir=True,
                        file_count=total_cnt,
                        size_bytes=total_size,
                        is_video_unit=True,
                    )
                )
                return

        for f in files:
            fname = f["name"]
            fpath = f"{current_path.rstrip('/')}/{fname}"
            units.append(
                ScannedUnit(
                    source="alist",
                    root_path=root_path,
                    full_path=fpath,
                    display_name=fname,
                    parent_names=parent_names,
                    is_dir=False,
                    file_count=1,
                    size_bytes=int(f.get("size") or 0),
                    is_video_unit=_is_video_file(fname),
                )
            )

        if dirs:
            await asyncio.gather(
                *[
                    self._walk_dir(
                        root_path,
                        f"{current_path.rstrip('/')}/{d['name']}",
                        parent_names + [d["name"]],
                        units,
                        progress_cb,
                        client,
                        sem,
                        refresh,
                    )
                    for d in dirs
                ],
                return_exceptions=True,
            )
