from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

DB_PATH = DATA_DIR / "cine_purge.db"
STATIC_DIR = BASE_DIR / "static"

ALIST_BASE_URL = "http://localhost:5244"
SERVER_HOST = "127.0.0.1"
SERVER_PORT = 8765

VIDEO_EXTENSIONS = {
    ".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm",
    ".m4v", ".ts", ".m2ts", ".mts", ".rmvb", ".rm", ".vob",
    ".iso", ".mpg", ".mpeg", ".3gp", ".f4v",
}

SUBTITLE_EXTENSIONS = {".srt", ".ass", ".ssa", ".sub", ".idx", ".vtt"}
