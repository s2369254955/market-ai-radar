"""Unit tests for Market AI Radar pipeline."""

from __future__ import annotations

import argparse
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from src.analyzer import AnalysisReport, KeyNewsEntry, TopicAnalysis, build_user_prompt, parse_analysis_json
from src.config import Settings
from src.dedup import DedupStore, canonicalize_url, normalize_title
from src.fetcher import NewsItem, clean_html, split_google_news_title
from src.main import run
from src.notifier import build_push_title, render_html_report


class TestFetcherHelpers(unittest.TestCase):
    def test_clean_html_and_truncate(self) -> None:
        raw = "<p>Bitcoin &amp; <b>NVDA</b> rally   sharply!</p>"
        self.assertEqual(clean_html(raw), "Bitcoin & NVDA rally sharply!")
        self.assertTrue(clean_html("A" * 50, max_len=20).endswith("…"))

    def test_split_google_news_title(self) -> None:
        title, source = split_google_news_title("Nvidia unveils next-gen GPU - Reuters", "Google News")
        self.assertEqual(title, "Nvidia unveils next-gen GPU")
        self.assertEqual(source, "Reuters")


class TestDedupStore(unittest.TestCase):
    def test_canonicalize_url_strips_tracking_params(self) -> None:
        u1 = "https://Example.com/news/btc/?utm_source=rss&id=42&fbclid=xyz#top"
        u2 = "https://example.com/news/btc?id=42"
        self.assertEqual(canonicalize_url(u1), canonicalize_url(u2))

    def test_dedup_persistence_and_prune(self) -> None:
        now = datetime(2026, 12, 6, 8, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = Path(tmpdir) / "seen_news.json"
            store = DedupStore(state_path)

            item1 = NewsItem(
                topic="BTC",
                title="Bitcoin surges past key level",
                url="https://example.com/btc-1?utm_source=a",
                source="CoinDesk",
                published_at=now,
            )
            # Same headline syndicated under another URL
            item1_dup_title = NewsItem(
                topic="BTC",
                title="Bitcoin surges past key level!",
                url="https://other.example.com/repost",
                source="Yahoo",
                published_at=now,
            )
            # Same URL with different tracking params
            item1_dup_url = NewsItem(
                topic="BTC",
                title="Different headline same URL",
                url="https://example.com/btc-1?utm_medium=email",
                source="CoinDesk",
                published_at=now,
            )

            fresh = store.filter_new([item1, item1_dup_title, item1_dup_url])
            self.assertEqual(len(fresh), 1)
            self.assertEqual(fresh[0].title, item1.title)

            store.mark_seen(fresh, now=now - timedelta(days=10))
            store.save(now=now)

            # Reload and verify duplicate is filtered before prune
            reloaded = DedupStore(state_path)
            self.assertEqual(reloaded.filter_new([item1]), [])

            # Prune entries older than 7 days
            removed = reloaded.prune(retention_days=7, now=now)
            self.assertEqual(removed, 1)
            self.assertEqual(len(reloaded.filter_new([item1])), 1)

    def test_normalize_title(self) -> None:
        self.assertEqual(normalize_title("Anthropic's Claude 4.5!"), "anthropicsclaude45")


class TestAnalyzerAndNotifier(unittest.TestCase):
    def test_parse_analysis_json_handles_code_fence(self) -> None:
        payload = {
            "headline": "BTC 走强，英伟达与 Anthropic 宣布新算力合作",
            "overall_importance": 4,
            "actionable_takeaway": "关注机构 ETF 净流入与 AI 算力资本开支。",
            "topics": [
                {
                    "code": "BTC",
                    "sentiment": "利多",
                    "importance": 4,
                    "summary": "现货 ETF 单日净流入扩大。",
                    "impact": "短线提振加密市场流动性预期。",
                    "key_news": [
                        {
                            "title": "比特币现货 ETF 录得大额净流入",
                            "source": "CoinDesk",
                            "url": "https://example.com/btc",
                            "note": "机构买盘持续。",
                        }
                    ],
                }
            ],
        }
        raw = f"```json\n{json.dumps(payload, ensure_ascii=False)}\n```"
        report = parse_analysis_json(raw)
        self.assertEqual(report.overall_importance, 4)
        self.assertEqual(len(report.topics), 1)
        self.assertEqual(report.topics[0].code, "BTC")

        title = build_push_title(report)
        self.assertTrue(title.startswith("🔴"))
        html_out = render_html_report(report)
        self.assertIn("比特币 (BTC)", html_out)
        self.assertIn("https://example.com/btc", html_out)

    def test_render_html_escapes_untrusted_text(self) -> None:
        report = AnalysisReport(
            headline="<script>alert(1)</script>",
            overall_importance=2,
            actionable_takeaway="<b>safe</b>",
            topics=[
                TopicAnalysis(
                    code="Anthropic",
                    sentiment="中性",
                    importance=2,
                    summary="Claude <test>",
                    impact="Impact & check",
                    key_news=[KeyNewsEntry(title="News <i>1</i>", source="TC", url="javascript:alert(1)")],
                )
            ],
        )
        rendered = render_html_report(report)
        self.assertNotIn("<script>", rendered)
        self.assertNotIn("javascript:alert(1)", rendered)
        self.assertIn("&lt;script&gt;", rendered)

    def test_build_user_prompt(self) -> None:
        now = datetime(2026, 12, 6, 8, 0, tzinfo=timezone.utc)
        prompt = build_user_prompt(
            {
                "NVDA": [
                    NewsItem(
                        topic="NVDA",
                        title="Nvidia Q4 demand stays strong",
                        url="https://example.com/nvda",
                        source="Reuters",
                        published_at=now,
                        summary="Data center revenue keeps growing.",
                    )
                ]
            }
        )
        self.assertIn("NVDA", prompt)
        self.assertIn("Nvidia Q4 demand stays strong", prompt)


class TestMainPipeline(unittest.TestCase):
    def test_end_to_end_run_and_dedup_second_pass(self) -> None:
        now = datetime(2026, 12, 6, 8, 0, tzinfo=timezone.utc)
        sample_news = {
            "BTC": [
                NewsItem(
                    topic="BTC",
                    title="Bitcoin ETF inflows jump",
                    url="https://example.com/btc-etf",
                    source="CoinDesk",
                    published_at=now,
                )
            ],
            "NVDA": [],
            "Anthropic": [],
        }
        fake_report = AnalysisReport(
            headline="BTC ETF 资金大幅流入",
            overall_importance=3,
            actionable_takeaway="短线情绪偏暖。",
            topics=[],
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = Settings(
                deepseek_api_key="test-key",
                pushplus_token="test-token",
                state_file=Path(tmpdir) / "seen_news.json",
                min_importance_score=2,
            )
            args = argparse.Namespace(dry_run=False, skip_ai=False, force_notify=False)

            with (
                patch("src.main.fetch_all_topics", return_value=sample_news),
                patch("src.main.analyze_news", return_value=fake_report) as mock_analyze,
                patch("src.main.send_pushplus", return_value={"code": 200}) as mock_push,
            ):
                self.assertEqual(run(args, settings=cfg), 0)
                self.assertEqual(mock_analyze.call_count, 1)
                self.assertEqual(mock_push.call_count, 1)

                # Second run with identical news should be deduplicated completely
                self.assertEqual(run(args, settings=cfg), 0)
                self.assertEqual(mock_analyze.call_count, 1)
                self.assertEqual(mock_push.call_count, 1)


if __name__ == "__main__":
    unittest.main()
