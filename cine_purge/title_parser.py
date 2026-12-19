import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import List, Optional

try:
    from guessit import guessit
except ImportError:
    guessit = None

try:
    from pypinyin import lazy_pinyin
except ImportError:
    lazy_pinyin = None

YEAR_RE = re.compile(r"(?<!\d)(19\d{2}|20[0-2]\d)(?!\d)")
BRACKET_TAG_RE = re.compile(r"[【\[]([^】\]]+)[】\]]")
NOISE_WORDS_RE = re.compile(
    r"\b(?:1080p|2160p|720p|480p|4k|8k|hdr|dv|dolby|atmos|aac|ac3|dts|flac|"
    r"web-?dl|webrip|bluray|bdrip|remux|h\.?264|h\.?265|x264|x265|hevc|av1|"
    r"10bit|8bit|proper|repack|uncut|extended|directors?\.?cut)\b",
    re.IGNORECASE,
)
CN_NOISE_RE = re.compile(
    r"(?:中英双?字|中文字幕|双语字幕|特效字幕|简繁字幕|内嵌字幕|硬字幕|中字|熟肉|生肉|"
    r"国日粤三音轨|国日粤双语|国日粤|国粤双语|三音轨|双音轨|多音轨|音轨|"
    r"国语|粤语|日语|英语|台配|双语|高清|超清|蓝光|原盘|未删减|完整版|加长版|修复版|"
    r"全\s*\d+\s*[季集话]|第\s*[一二三四五六七八九十\d]+\s*[季集话夜回]|"
    r"剧版\+影版|合集|合辑|系列|纪录片|电影版|剧场版|SP|OVA|OAD)",
    re.IGNORECASE,
)
LEADING_INDEX_RE = re.compile(r"^\d{1,3}[.\s、\-_]+(?=\D)")
PURE_NUM_PUNCT_RE = re.compile(r"^[\d\s\-.:：·—]+$")
SEASON_EP_RE = re.compile(r"\bs\d{1,2}(?:e\d{1,3})?\b|\bep?\s*\d{1,3}\b", re.IGNORECASE)
GENERIC_STEM_RE = re.compile(
    r"^(?:s\d{1,2}e\d{1,3}|ep?\s*\d{1,3}|\d{1,4}|bdmv|video_ts|stream|disc\s*\d*|cd\s*\d*)$",
    re.IGNORECASE,
)
KANA_RE = re.compile(r"[\u3040-\u309f\u30a0-\u30ff]")
LATIN_SEQ_RE = re.compile(r"[A-Za-z][A-Za-z0-9\s:'&!\-.,]*[A-Za-z0-9]|[A-Za-z]{2,}")
CJK_SEQ_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff][\u4e00-\u9fff\u3040-\u30ff\u3000-\u303f：:·—\-0-9\s]*")


NON_CINEMA_PATH_RE = re.compile(
    r"(?:现场留念|视频剪辑|Video\s*Editing|Selfmade|教程|ai\s*lessons|ASMR|音频版本|素材|Concerts?|Tour\b)",
    re.IGNORECASE,
)


MIXED_CJK_LATIN_RE = re.compile(r"[\u4e00-\u9fff][A-Za-z]{1,6}|[A-Za-z]{1,6}[\u4e00-\u9fff]")


def to_pinyin_compact(text: str) -> str:
    """Convert text to compact lowercase pinyin (alphanumeric only) for homophone/pinyin matching."""
    if not text:
        return ""
    if lazy_pinyin is not None:
        parts = lazy_pinyin(text, errors="default")
        joined = "".join(parts)
    else:
        joined = text
    return "".join(ch.lower() for ch in joined if ch.isalnum())


@dataclass
class ParsedMediaInfo:
    raw_name: str
    primary_title: str
    year: Optional[int] = None
    media_type_hint: str = "unknown"  # "movie" | "tv" | "unknown"
    is_non_cinema: bool = False
    has_mixed_pinyin: bool = False
    zh_queries: List[str] = field(default_factory=list)
    foreign_queries: List[str] = field(default_factory=list)
    pinyin_queries: List[str] = field(default_factory=list)
    all_queries: List[str] = field(default_factory=list)


def _clean_text(text: str) -> str:
    # Remove bracketed release tags like 【熟肉】 [1080p]
    def _keep_or_drop(m: re.Match) -> str:
        inner = m.group(1)
        if re.search(r"1080|720|2160|4k|字幕|熟肉|压制|web|bd|x26|h26|aac", inner, re.I):
            return " "
        return f" {inner} "

    s = BRACKET_TAG_RE.sub(_keep_or_drop, text)
    s = s.replace(".", " ").replace("_", " ")
    s = NOISE_WORDS_RE.sub(" ", s)
    s = CN_NOISE_RE.sub(" ", s)
    s = SEASON_EP_RE.sub(" ", s)
    s = re.sub(r"\b(?:1080|720|2160)\b", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" -·—:：")
    # Strip leading index number ONLY when followed by a real non-numeric title (e.g. "25 蜡笔小新" -> "蜡笔小新")
    # Preserves true number-titled films like "300", "2046", "1917" when nothing else follows!
    m_lead = LEADING_INDEX_RE.match(s)
    if m_lead:
        rest = s[m_lead.end():].strip()
        if len(rest) >= 2 and not PURE_NUM_PUNCT_RE.match(rest):
            s = rest
    return s


def _dedup_keep_order(items: List[str], allow_pure_number: bool = False) -> List[str]:
    seen = set()
    out = []
    for item in items:
        norm = item.strip()
        if not allow_pure_number and (len(norm) < 2 or PURE_NUM_PUNCT_RE.match(norm)):
            continue
        if allow_pure_number and (not norm or (PURE_NUM_PUNCT_RE.match(norm) and not norm.isdigit())):
            continue
        key = norm.lower()
        if key not in seen:
            seen.add(key)
            out.append(norm)
    return out


def parse_media_name(
    display_name: str, parent_names: Optional[List[str]] = None, is_dir: bool = False
) -> ParsedMediaInfo:
    parent_names = parent_names or []
    stem = display_name if is_dir else PurePosixPath(display_name).stem
    full_ctx = " / ".join(parent_names + [display_name])
    is_non_cinema = bool(NON_CINEMA_PATH_RE.search(full_ctx))

    # Detect TV hint
    tv_hint = is_dir or bool(
        re.search(r"全\d+季|s\d{1,2}e\d{1,3}|season\s*\d+|第.+季|剧版", display_name, re.I)
    )
    media_type_hint = "tv" if tv_hint else "unknown"

    # Choose best text source: if stem is generic or too short after cleaning, walk up parents
    cleaned_stem = _clean_text(YEAR_RE.sub(" ", stem))
    source_text = stem
    if GENERIC_STEM_RE.match(stem.strip()) or len(cleaned_stem) < 2:
        for p in reversed(parent_names):
            cp = _clean_text(YEAR_RE.sub(" ", p))
            if len(cp) >= 2 and not re.match(r"^(?:s\d+|season\s*\d+)$", cp, re.I):
                source_text = p
                break

    # Extract year: if there are >=2 years (e.g. "1917 2019" or "2046 2004"), the LAST year is release year
    # and the earlier number (e.g. "1917" / "2046") stays in the title!
    year: Optional[int] = None
    years = YEAR_RE.findall(source_text)
    if not years:
        for p in reversed(parent_names):
            years = YEAR_RE.findall(p)
            if years:
                break
    if years:
        year = int(years[-1])
        # Remove only the LAST occurrence of the release year so "2046 2004" keeps "2046"
        idx = source_text.rfind(str(year))
        without_year = (source_text[:idx] + " " + source_text[idx + len(str(year)):]) if idx >= 0 else source_text
    else:
        without_year = source_text

    cleaned = _clean_text(without_year)

    # Use guessit if available for English title extraction
    guess_title = ""
    if guessit is not None:
        try:
            g = guessit(source_text)
            if isinstance(g.get("title"), str):
                guess_title = g["title"].strip()
        except Exception:
            pass

    # Split CJK vs Latin chunks
    latin_chunks = [c.strip(" -.:") for c in LATIN_SEQ_RE.findall(cleaned)]
    cjk_chunks = [c.strip(" -·—:：") for c in CJK_SEQ_RE.findall(cleaned)]

    zh_queries: List[str] = []
    foreign_queries: List[str] = []
    pinyin_queries: List[str] = []
    has_mixed_pinyin = bool(MIXED_CJK_LATIN_RE.search(cleaned))

    for c in cjk_chunks:
        if KANA_RE.search(c):
            foreign_queries.append(c)
        else:
            zh_queries.append(c)

    for l in latin_chunks:
        # Skip short English/pinyin fragments glued directly to CJK (e.g. 刺客everyday01, 黑客D国, 黑客di国)
        if cjk_chunks and len(l.split()) == 1 and re.search(rf"[\u4e00-\u9fff]{re.escape(l)}|{re.escape(l)}[\u4e00-\u9fff]", cleaned):
            continue
        foreign_queries.append(l)

    if has_mixed_pinyin:
        # Reconstruct mixed-pinyin form (e.g. "黑客D国" / "黑客di国") into compact pinyin + CJK prefix fallback
        py_full = to_pinyin_compact(cleaned)
        if len(py_full) >= 4:
            pinyin_queries.append(py_full)
        # Also extract CJK-only fragments >= 2 chars (e.g. "黑客") for search recall
        cjk_only = re.sub(r"[A-Za-z]+", " ", cleaned)
        for seg in re.findall(r"[\u4e00-\u9fff]{2,}", cjk_only):
            zh_queries.append(seg)
    elif cleaned:
        py_full = to_pinyin_compact(cleaned)
        if len(py_full) >= 4:
            pinyin_queries.append(py_full)

    if guess_title:
        gt_clean = _clean_text(guess_title)
        if re.search(r"[\u4e00-\u9fff]", gt_clean) and not KANA_RE.search(gt_clean):
            zh_queries.append(gt_clean)
        elif not (has_mixed_pinyin and len(gt_clean.split()) <= 2):
            foreign_queries.append(gt_clean)

    is_pure_number_title = cleaned.isdigit() and 1 <= len(cleaned) <= 4
    all_queries = _dedup_keep_order(
        zh_queries + foreign_queries + [cleaned], allow_pure_number=is_pure_number_title
    )
    zh_queries = _dedup_keep_order(
        zh_queries + ([cleaned] if not zh_queries else []), allow_pure_number=is_pure_number_title
    )
    foreign_queries = _dedup_keep_order(
        foreign_queries + ([cleaned] if is_pure_number_title else []), allow_pure_number=is_pure_number_title
    )
    pinyin_queries = _dedup_keep_order(pinyin_queries)

    primary_title = all_queries[0] if all_queries else stem

    return ParsedMediaInfo(
        raw_name=display_name,
        primary_title=primary_title,
        year=year,
        media_type_hint=media_type_hint,
        is_non_cinema=is_non_cinema,
        has_mixed_pinyin=has_mixed_pinyin,
        zh_queries=zh_queries,
        foreign_queries=foreign_queries,
        pinyin_queries=pinyin_queries,
        all_queries=all_queries,
    )
