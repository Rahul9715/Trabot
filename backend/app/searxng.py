"""SearXNG client: parallel multi-query search with TTL cache and dedupe.
Every result carries the retrieval timestamp; nothing is invented when search fails."""
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import httpx
from .config import SEARXNG_URL, SEARXNG_CACHE_SECONDS

_cache: dict[tuple, tuple[float, list]] = {}


def search(query: str, n: int = 6, time_range: str | None = "day",
           categories: str = "news,general") -> list[dict]:
    key = (query, n, time_range, categories)
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < SEARXNG_CACHE_SECONDS:
        return hit[1]
    params = {"q": query, "format": "json", "categories": categories, "language": "en"}
    if time_range:
        params["time_range"] = time_range
    r = httpx.get(f"{SEARXNG_URL}/search", params=params, timeout=12)
    r.raise_for_status()
    got = datetime.now(timezone.utc).isoformat()
    out = [{
        "title": x.get("title", ""), "url": x.get("url", ""),
        "snippet": (x.get("content") or "")[:400],
        "published": x.get("publishedDate"), "engine": x.get("engine"),
        "query": query, "retrieved_at": got,
    } for x in r.json().get("results", []) if str(x.get("url", "")).startswith(("https://", "http://"))][:n]
    _cache[key] = (time.time(), out)
    return out


def gather(queries: list[str], per_query: int = 6, time_range: str | None = "day",
           max_total: int = 24) -> dict:
    """Run queries in parallel; return deduped sources plus per-query errors."""
    errors: list[str] = []

    def one(q):
        try:
            return search(q, per_query, time_range)
        except Exception as e:  # SearXNG down / blocked engine
            errors.append(f"{q}: {e}")
            return []

    with ThreadPoolExecutor(max_workers=min(6, max(1, len(queries)))) as ex:
        batches = list(ex.map(one, queries))
    seen, sources = set(), []
    for b in batches:
        for s in b:
            if s["url"] and s["url"] not in seen:
                seen.add(s["url"])
                sources.append(s)
    sources = sources[:max_total]
    for i, s in enumerate(sources, 1):
        s["ref"] = i
    return {"sources": sources, "errors": errors,
            "retrieved_at": datetime.now(timezone.utc).isoformat()}


def format_sources(sources: list[dict]) -> str:
    return "\n".join(
        f"[{s['ref']}] {s['title']} | {s.get('published') or 'date n/a'} | {s['url']}\n    {s['snippet']}"
        for s in sources)
