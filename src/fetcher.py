"""RSS news fetcher for BTC, NVDA, and Anthropic."""

from __future__ import annotations

import calendar
import html
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Iterable

import feedparser
import requests

from src.config import FeedSource, TopicConfig

logger = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36 MarketAIRadar/1.0"
)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class NewsItem:
    topic: str
    title: str
    url: str
    source: str
    published_at: datetime
    summary: str = ""

    @property
    def published_iso(self) -> str:
        return self.published_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def clean_html(raw: str, max_len: int = 280) -> str:
    """Strip HTML tags, unescape entities, and collapse whitespace."""
    if not raw:
        return ""
    text = _HTML_TAG_RE.sub(" ", raw)
    text = html.unescape(text)
    text = _WHITESPACE_RE.sub(" ", text).strip()
    if len(text) > max_len:
        return text[: max_len - 1].rstrip() + "…"
    return text


def split_google_news_title(raw_title: str, fallback_source: str) -> tuple[str, str]:
    """Extract clean headline and publisher name from Google News 'Headline - Source' titles."""
    cleaned = clean_html(raw_title, max_len=300)
    if " - " in cleaned:
        head, tail = cleaned.rsplit(" - ", 1)
        if head.strip() and 1 <= len(tail.strip()) <= 60:
            return head.strip(), tail.strip()
    return cleaned, fallback_source


def parse_entry_datetime(entry: dict) -> datetime | None:
    """Parse an RSS/Atom entry timestamp into a timezone-aware UTC datetime."""
    for key in ("published_parsed", "updated_parsed"):
        struct_time = entry.get(key)
        if struct_time:
            try:
                ts = calendar.timegm(struct_time)
                return datetime.fromtimestamp(ts, tz=timezone.utc)
            except (TypeError, ValueError, OverflowError):
                pass

    for key in ("published", "updated"):
        raw = entry.get(key)
        if raw:
            try:
                dt = parsedate_to_datetime(raw)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.astimezone(timezone.utc)
            except (TypeError, ValueError):
                pass

    return None


def _matches_keywords(title: str, summary: str, keywords: tuple[str, ...]) -> bool:
    if not keywords:
        return True
    haystack = f"{title} {summary}".lower()
    return any(kw.lower() in haystack for kw in keywords)


def fetch_feed(
    topic_code: str,
    feed: FeedSource,
    cutoff: datetime,
    timeout: int = 20,
    session: requests.Session | None = None,
) -> list[NewsItem]:
    """Fetch and parse a single RSS feed, returning items newer than cutoff."""
    client = session or requests.Session()
    try:
        resp = client.get(
            feed.url,
            timeout=timeout,
            headers={"User-Agent": USER_AGENT, "Accept": "application/rss+xml, application/xml, text/xml, */*"},
        )
        resp.raise_for_status()
    except requests.RequestException as exc:
        logger.warning("Failed to fetch feed '%s' (%s): %s", feed.name, feed.url, exc)
        return []

    parsed = feedparser.parse(resp.content)
    items: list[NewsItem] = []

    for entry in parsed.entries:
        url = (entry.get("link") or "").strip()
        raw_title = (entry.get("title") or "").strip()
        if not url or not raw_title:
            continue

        published_at = parse_entry_datetime(entry)
        if published_at is None:
            # Skip entries without a valid timestamp to avoid pulling stale items.
            continue
        if published_at < cutoff:
            continue

        entry_source = ""
        if isinstance(entry.get("source"), dict):
            entry_source = (entry["source"].get("title") or "").strip()

        if "news.google.com" in feed.url:
            title, parsed_source = split_google_news_title(raw_title, entry_source or feed.name)
            source = entry_source or parsed_source
        else:
            title = clean_html(raw_title, max_len=300)
            source = entry_source or feed.name

        raw_summary = entry.get("summary") or entry.get("description") or ""
        summary = clean_html(raw_summary, max_len=280)
        # Google News summary often duplicates the title + publisher; drop if redundant.
        if summary.lower().startswith(title.lower()[:40]):
            summary = ""

        if not _matches_keywords(title, summary, feed.keywords):
            continue

        items.append(
            NewsItem(
                topic=topic_code,
                title=title,
                url=url,
                source=source,
                published_at=published_at,
                summary=summary,
            )
        )

    logger.info("Feed '%s' returned %d recent items for %s", feed.name, len(items), topic_code)
    return items


def fetch_all_topics(
    topics: Iterable[TopicConfig],
    lookback_hours: int = 6,
    timeout: int = 20,
    now: datetime | None = None,
) -> dict[str, list[NewsItem]]:
    """Fetch recent news for all configured topics, sorted newest first."""
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff = current - timedelta(hours=max(1, lookback_hours))
    results: dict[str, list[NewsItem]] = {}

    with requests.Session() as session:
        for topic in topics:
            topic_items: list[NewsItem] = []
            for feed in topic.feeds:
                topic_items.extend(
                    fetch_feed(
                        topic_code=topic.code,
                        feed=feed,
                        cutoff=cutoff,
                        timeout=timeout,
                        session=session,
                    )
                )
            topic_items.sort(key=lambda item: item.published_at, reverse=True)
            results[topic.code] = topic_items

    return results
