"""Persistent URL + normalized-title deduplication store."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from src.fetcher import NewsItem

logger = logging.getLogger(__name__)

_TRACKING_PARAM_PREFIXES = ("utm_", "fbclid", "gclid", "mc_", "ref", "oc")
_NON_ALNUM_RE = re.compile(r"[^\w\u4e00-\u9fff]+")


def canonicalize_url(url: str) -> str:
    """Normalize a URL by stripping common tracking parameters and fragments."""
    parsed = urlparse(url.strip())
    filtered_params = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if not k.lower().startswith(_TRACKING_PARAM_PREFIXES)
    ]
    filtered_params.sort()
    normalized = parsed._replace(
        scheme=parsed.scheme.lower() or "https",
        netloc=parsed.netloc.lower(),
        path=parsed.path.rstrip("/") or "/",
        query=urlencode(filtered_params),
        fragment="",
    )
    return urlunparse(normalized)


def normalize_title(title: str) -> str:
    """Normalize a headline so syndicated duplicates across outlets collide."""
    lowered = title.strip().lower()
    return _NON_ALNUM_RE.sub("", lowered)


def _short_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def item_hashes(item: NewsItem) -> tuple[str, str]:
    """Return (url_hash, title_hash) for a NewsItem."""
    return (
        _short_hash(canonicalize_url(item.url)),
        _short_hash(f"{item.topic.lower()}:{normalize_title(item.title)}"),
    )


class DedupStore:
    """JSON-backed deduplication store persisted in data/seen_news.json."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.items: dict[str, dict] = {}
        self._url_hashes: set[str] = set()
        self._title_hashes: set[str] = set()
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed to load dedup store %s (%s); starting fresh.", self.path, exc)
            return

        raw_items = data.get("items", {}) if isinstance(data, dict) else {}
        if not isinstance(raw_items, dict):
            return

        self.items = raw_items
        for entry in self.items.values():
            if not isinstance(entry, dict):
                continue
            if entry.get("url_hash"):
                self._url_hashes.add(entry["url_hash"])
            if entry.get("title_hash"):
                self._title_hashes.add(entry["title_hash"])

    def prune(self, retention_days: int = 7, now: datetime | None = None) -> int:
        """Remove entries older than retention_days."""
        current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        cutoff = current - timedelta(days=max(1, retention_days))
        kept: dict[str, dict] = {}
        removed = 0

        for key, entry in self.items.items():
            seen_raw = entry.get("seen_at") if isinstance(entry, dict) else None
            try:
                seen_dt = datetime.fromisoformat(seen_raw) if seen_raw else None
                if seen_dt and seen_dt.tzinfo is None:
                    seen_dt = seen_dt.replace(tzinfo=timezone.utc)
            except ValueError:
                seen_dt = None

            if seen_dt is None or seen_dt >= cutoff:
                kept[key] = entry
            else:
                removed += 1

        if removed:
            self.items = kept
            self._url_hashes = {e["url_hash"] for e in kept.values() if isinstance(e, dict) and e.get("url_hash")}
            self._title_hashes = {e["title_hash"] for e in kept.values() if isinstance(e, dict) and e.get("title_hash")}
            logger.info("Pruned %d expired entries from dedup store.", removed)

        return removed

    def filter_new(self, items: list[NewsItem], max_items: int | None = None) -> list[NewsItem]:
        """Return only items not previously seen (and deduplicated within the batch)."""
        batch_urls: set[str] = set()
        batch_titles: set[str] = set()
        fresh: list[NewsItem] = []

        for item in items:
            url_h, title_h = item_hashes(item)
            if (
                url_h in self._url_hashes
                or title_h in self._title_hashes
                or url_h in batch_urls
                or title_h in batch_titles
            ):
                continue

            batch_urls.add(url_h)
            batch_titles.add(title_h)
            fresh.append(item)
            if max_items is not None and len(fresh) >= max_items:
                break

        return fresh

    def mark_seen(self, items: list[NewsItem], now: datetime | None = None) -> None:
        """Record items as seen in memory."""
        timestamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
        for item in items:
            url_h, title_h = item_hashes(item)
            self.items[title_h] = {
                "topic": item.topic,
                "title": item.title,
                "url": item.url,
                "source": item.source,
                "url_hash": url_h,
                "title_hash": title_h,
                "seen_at": timestamp,
            }
            self._url_hashes.add(url_h)
            self._title_hashes.add(title_h)

    def save(self, now: datetime | None = None) -> None:
        """Persist the dedup store to disk atomically."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "updated_at": (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(),
            "items": dict(sorted(self.items.items())),
        }
        tmp_path = self.path.with_suffix(".json.tmp")
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp_path.replace(self.path)
