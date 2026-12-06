"""Configuration for tracked topics, RSS sources, and runtime settings."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STATE_FILE = PROJECT_ROOT / "data" / "seen_news.json"


@dataclass(frozen=True)
class FeedSource:
    name: str
    url: str
    keywords: tuple[str, ...] = ()


@dataclass(frozen=True)
class TopicConfig:
    code: str
    label: str
    feeds: tuple[FeedSource, ...]


TRACKED_TOPICS: tuple[TopicConfig, ...] = (
    TopicConfig(
        code="BTC",
        label="比特币 (BTC)",
        feeds=(
            FeedSource(
                name="Google News (BTC)",
                url="https://news.google.com/rss/search?q=(Bitcoin+OR+BTC)+when:1d&hl=en-US&gl=US&ceid=US:en",
            ),
            FeedSource(
                name="CoinDesk",
                url="https://www.coindesk.com/arc/outboundfeeds/rss/",
                keywords=("bitcoin", "btc", "spot etf", "microstrategy", "strategy"),
            ),
            FeedSource(
                name="Cointelegraph",
                url="https://cointelegraph.com/rss",
                keywords=("bitcoin", "btc"),
            ),
        ),
    ),
    TopicConfig(
        code="NVDA",
        label="英伟达 (NVDA)",
        feeds=(
            FeedSource(
                name="Google News (NVDA)",
                url="https://news.google.com/rss/search?q=(Nvidia+OR+NVDA)+when:1d&hl=en-US&gl=US&ceid=US:en",
            ),
            FeedSource(
                name="Yahoo Finance (NVDA)",
                url="https://finance.yahoo.com/rss/headline?s=NVDA",
            ),
        ),
    ),
    TopicConfig(
        code="Anthropic",
        label="Anthropic (Claude)",
        feeds=(
            FeedSource(
                name="Google News (Anthropic)",
                url="https://news.google.com/rss/search?q=(Anthropic+OR+%22Claude+AI%22)+when:1d&hl=en-US&gl=US&ceid=US:en",
            ),
            FeedSource(
                name="TechCrunch AI",
                url="https://techcrunch.com/category/artificial-intelligence/feed/",
                keywords=("anthropic", "claude"),
            ),
        ),
    ),
)


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    deepseek_api_key: str = field(default_factory=lambda: os.getenv("DEEPSEEK_API_KEY", "").strip())
    deepseek_base_url: str = field(
        default_factory=lambda: os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").strip().rstrip("/")
    )
    deepseek_model: str = field(default_factory=lambda: os.getenv("DEEPSEEK_MODEL", "deepseek-chat").strip())
    pushplus_token: str = field(default_factory=lambda: os.getenv("PUSHPLUS_TOKEN", "").strip())
    pushplus_topic: str = field(default_factory=lambda: os.getenv("PUSHPLUS_TOPIC", "").strip())
    pushplus_channel: str = field(default_factory=lambda: os.getenv("PUSHPLUS_CHANNEL", "wechat").strip() or "wechat")
    lookback_hours: int = field(default_factory=lambda: _int_env("LOOKBACK_HOURS", 6))
    max_items_per_topic: int = field(default_factory=lambda: _int_env("MAX_ITEMS_PER_TOPIC", 10))
    retention_days: int = field(default_factory=lambda: _int_env("RETENTION_DAYS", 7))
    min_importance_score: int = field(default_factory=lambda: _int_env("MIN_IMPORTANCE_SCORE", 1))
    request_timeout: int = field(default_factory=lambda: _int_env("REQUEST_TIMEOUT", 20))
    state_file: Path = field(default_factory=lambda: Path(os.getenv("STATE_FILE", str(DEFAULT_STATE_FILE))))
