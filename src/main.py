"""Main orchestration entrypoint for Market AI Radar."""

from __future__ import annotations

import argparse
import logging
import sys

from src.analyzer import analyze_news
from src.config import TRACKED_TOPICS, Settings
from src.dedup import DedupStore
from src.fetcher import NewsItem, fetch_all_topics
from src.notifier import build_push_title, render_html_report, send_pushplus

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("market_ai_radar")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Market AI Radar: BTC / NVDA / Anthropic hourly news monitor.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch, deduplicate, and analyze without sending PushPlus alerts or writing seen_news.json.",
    )
    parser.add_argument(
        "--skip-ai",
        action="store_true",
        help="Skip DeepSeek AI analysis and PushPlus notification (useful for RSS/dedup smoke testing).",
    )
    parser.add_argument(
        "--force-notify",
        action="store_true",
        help="Ignore MIN_IMPORTANCE_SCORE threshold and push whenever new news is found.",
    )
    return parser.parse_args(argv)


def run(args: argparse.Namespace, settings: Settings | None = None) -> int:
    cfg = settings or Settings()
    store = DedupStore(cfg.state_file)
    pruned = store.prune(retention_days=cfg.retention_days)

    logger.info(
        "Fetching news for topics=%s (lookback=%dh, max_per_topic=%d)...",
        [t.code for t in TRACKED_TOPICS],
        cfg.lookback_hours,
        cfg.max_items_per_topic,
    )
    raw_by_topic = fetch_all_topics(
        topics=TRACKED_TOPICS,
        lookback_hours=cfg.lookback_hours,
        timeout=cfg.request_timeout,
    )

    unseen_by_topic: dict[str, list[NewsItem]] = {}
    all_unseen: list[NewsItem] = []
    for topic in TRACKED_TOPICS:
        candidates = raw_by_topic.get(topic.code, [])
        fresh = store.filter_new(candidates, max_items=cfg.max_items_per_topic)
        if fresh:
            unseen_by_topic[topic.code] = fresh
            all_unseen.extend(fresh)
        logger.info("Topic %s: %d fetched -> %d unseen", topic.code, len(candidates), len(fresh))

    if not all_unseen:
        logger.info("No new unseen news found across all topics. Nothing to push.")
        if pruned and not args.dry_run:
            store.save()
        return 0

    if args.skip_ai:
        logger.info("--skip-ai enabled; printing %d unseen items and exiting.", len(all_unseen))
        for item in all_unseen:
            print(f"[{item.topic}] ({item.source} | {item.published_iso}) {item.title}\n  {item.url}")
        return 0

    report = analyze_news(
        news_by_topic=unseen_by_topic,
        api_key=cfg.deepseek_api_key,
        base_url=cfg.deepseek_base_url,
        model=cfg.deepseek_model,
    )

    should_push = args.force_notify or report.overall_importance >= cfg.min_importance_score
    if not should_push:
        logger.info(
            "Report importance (%d) is below MIN_IMPORTANCE_SCORE (%d); skipping PushPlus notification.",
            report.overall_importance,
            cfg.min_importance_score,
        )
    elif args.dry_run:
        logger.info("--dry-run enabled; skipping PushPlus send. Title: %s", build_push_title(report))
        logger.info("Rendered HTML length: %d chars", len(render_html_report(report)))
    else:
        send_pushplus(
            report=report,
            token=cfg.pushplus_token,
            topic=cfg.pushplus_topic,
            channel=cfg.pushplus_channel,
            timeout=cfg.request_timeout,
        )

    if not args.dry_run:
        store.mark_seen(all_unseen)
        store.save()
        logger.info("Saved %d newly seen items to %s.", len(all_unseen), cfg.state_file)

    return 0


def main() -> None:
    args = parse_args()
    try:
        sys.exit(run(args))
    except Exception:
        logger.exception("Market AI Radar run failed.")
        sys.exit(1)


if __name__ == "__main__":
    main()
