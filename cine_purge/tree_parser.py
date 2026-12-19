import re
from pathlib import Path, PurePosixPath
from typing import Dict, List

from .alist_client import DISC_DIR_NAMES, SEASON_DIR_RE, ScannedUnit, _is_episode_folder, _is_video_file

TREE_LINE_RE = re.compile(r"^([│\s]*)(├──|└──)\s+(.*)$")


def parse_baidu_tree_file(file_path: str | Path, max_lines: int = 0) -> Dict[str, List[ScannedUnit]]:
    """
    Parse Baidu Netdisk exported directory tree (.txt).
    Returns dict mapping root_path -> list of ScannedUnit.
    """
    path = Path(file_path)
    stack: List[str] = []
    # Build in-memory tree: node = {"name": str, "children": list, "is_file": bool}
    root_node: Dict = {"name": "", "children": [], "is_file": False}
    node_stack: List[Dict] = [root_node]

    with path.open("r", encoding="utf-8", errors="replace") as f:
        for idx, raw_line in enumerate(f):
            if max_lines and idx >= max_lines:
                break
            line = raw_line.rstrip("\r\n")
            m = TREE_LINE_RE.match(line)
            if not m:
                continue
            prefix, _, name = m.groups()
            name = name.strip()
            if not name:
                continue
            depth = len(prefix) // 4
            node = {"name": name, "children": [], "is_file": False}
            while len(node_stack) > depth + 1:
                node_stack.pop()
            parent = node_stack[-1]
            parent["children"].append(node)
            node_stack.append(node)

    # Mark leaf nodes with known file extensions as files
    def _mark_files(node: Dict) -> None:
        if not node["children"]:
            if PurePosixPath(node["name"]).suffix:
                node["is_file"] = True
        else:
            for c in node["children"]:
                _mark_files(c)

    _mark_files(root_node)

    results: Dict[str, List[ScannedUnit]] = {}
    for top in root_node["children"]:
        root_name = f"/{top['name']}"
        units: List[ScannedUnit] = []
        _collect_units(root_name, root_name, top, [], units)
        results[root_name] = units
    return results


def _count_files(node: Dict) -> tuple[int, bool]:
    if node["is_file"] or not node["children"]:
        return 1, _is_video_file(node["name"])
    cnt = 0
    has_v = False
    for c in node["children"]:
        cc, cv = _count_files(c)
        cnt += cc
        has_v = has_v or cv
    return cnt, has_v


def _collect_units(
    root_path: str,
    current_path: str,
    node: Dict,
    parent_names: List[str],
    units: List[ScannedUnit],
) -> None:
    children = node["children"]
    dirs = [c for c in children if not c["is_file"] and c["children"]]
    files = [c for c in children if c["is_file"] or not c["children"]]
    video_files = [f for f in files if _is_video_file(f["name"])]
    dir_names_lower = {d["name"].lower() for d in dirs}

    if current_path != root_path:
        if dir_names_lower & DISC_DIR_NAMES:
            cnt, _ = _count_files(node)
            units.append(
                ScannedUnit(
                    source="local_tree",
                    root_path=root_path,
                    full_path=current_path,
                    display_name=node["name"],
                    parent_names=parent_names[:-1],
                    is_dir=True,
                    file_count=cnt,
                    size_bytes=0,
                    is_video_unit=True,
                )
            )
            return

        if any(SEASON_DIR_RE.match(d["name"].strip()) for d in dirs) and not video_files:
            cnt, has_v = _count_files(node)
            if has_v:
                units.append(
                    ScannedUnit(
                        source="local_tree",
                        root_path=root_path,
                        full_path=current_path,
                        display_name=node["name"],
                        parent_names=parent_names[:-1],
                        is_dir=True,
                        file_count=cnt,
                        size_bytes=0,
                        is_video_unit=True,
                    )
                )
                return

        if _is_episode_folder([f["name"] for f in video_files]):
            units.append(
                ScannedUnit(
                    source="local_tree",
                    root_path=root_path,
                    full_path=current_path,
                    display_name=node["name"],
                    parent_names=parent_names[:-1],
                    is_dir=True,
                    file_count=len(files),
                    size_bytes=0,
                    is_video_unit=True,
                )
            )
            return

    for f in files:
        fname = f["name"]
        units.append(
            ScannedUnit(
                source="local_tree",
                root_path=root_path,
                full_path=f"{current_path}/{fname}",
                display_name=fname,
                parent_names=parent_names,
                is_dir=False,
                file_count=1,
                size_bytes=0,
                is_video_unit=_is_video_file(fname),
            )
        )

    for d in dirs:
        _collect_units(
            root_path,
            f"{current_path}/{d['name']}",
            d,
            parent_names + [d["name"]],
            units,
        )
