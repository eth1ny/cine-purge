import json
from typing import Any, Dict, List, Optional
import httpx

from ..db import get_cached_platform, get_setting, set_cached_platform


def is_ai_configured() -> bool:
    return bool((get_setting("ai_api_key", "") or "").strip())


async def ai_extract_media_info(
    display_name: str, parent_names: Optional[List[str]] = None
) -> Optional[Dict[str, Any]]:
    """
    Optional Layer-3 fallback: use an OpenAI-compatible chat endpoint to normalize
    messy/abbreviated/pinyin filenames into structured title + year + media_type.
    Only runs when the user has configured ai_api_key in Settings.
    """
    api_key = (get_setting("ai_api_key", "") or "").strip()
    if not api_key:
        return None
    base_url = (get_setting("ai_base_url", "https://api.openai.com/v1") or "https://api.openai.com/v1").strip().rstrip("/")
    model = (get_setting("ai_model", "gpt-4o-mini") or "gpt-4o-mini").strip()

    ctx = " / ".join((parent_names or [])[-2:] + [display_name])
    cache_key = f"ai:parse:{ctx.lower()}"
    cached = get_cached_platform(cache_key)
    if cached is not None:
        return cached

    prompt = (
        "Extract the canonical film or TV series metadata from this cloud-drive path/filename. "
        "Handle mixed Chinese+pinyin (e.g. 黑客D国 -> 黑客帝国), abbreviations, or messy release tags. "
        "If it is clearly personal footage/concert/tutorial/non-cinema, set is_non_cinema=true. "
        "Reply ONLY with valid JSON: "
        '{"title_zh": string|null, "title_en": string|null, "year": int|null, "media_type": "movie"|"tv"|"unknown", "is_non_cinema": bool}.\n'
        f"Path: {ctx}"
    )
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.post(
                f"{base_url}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={
                    "model": model,
                    "temperature": 0,
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
            if resp.status_code != 200:
                return None
            content = (((resp.json().get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
            if content.startswith("```"):
                content = content.strip("`").lstrip("json").strip()
            data = json.loads(content)
            if isinstance(data, dict):
                set_cached_platform(cache_key, "ai", ctx, data.get("year"), data)
                return data
    except Exception:
        return None
    return None
