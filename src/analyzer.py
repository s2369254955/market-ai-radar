"""DeepSeek AI news analysis client."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

import requests

from src.fetcher import NewsItem

logger = logging.getLogger(__name__)

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)

SYSTEM_PROMPT = """你是一位资深的全球加密资产、美股半导体与前沿 AI 行业情报分析师。
你的任务是对过去一小时内最新抓取的比特币（BTC）、英伟达（NVDA）与 Anthropic（Claude）新闻进行去噪、归纳与深度研判，帮助投资者与科技从业者快速把握关键催化与风险。

研判要求：
1. 去噪聚焦：剔除标题党与重复信息，优先提炼实质性事件（如 BTC 现货 ETF 资金流/监管/宏观流动性、NVDA 财报/芯片产能/出口管制/大客户资本开支、Anthropic 新模型发布/融资估值/企业合作/政策安全动态）。
2. 客观审慎：区分“已确认事实”与“市场传闻”，不编造任何输入中不存在的数据、价格或链接。
3. 评分标准（1-5分）：
   - 5分：重大突发事件（重大监管/政策变化、重磅产品发布、财报超预期/爆雷、重大安全事故或并购）
   - 4分：高影响催化（机构大额动向、核心供应链/合作消息、重要宏观信号）
   - 3分：值得关注的行业进展或情绪变化
   - 2分：常规资讯、分析师评论或次要动态
   - 1分：低价值噪音或轻微周边消息
4. 仅输出合法 JSON，严格遵循以下结构（全部使用简体中文，保留原始英文专有名词与准确 URL）：
{
  "headline": "不超过28字的一句话核心总览（用于微信推送标题）",
  "overall_importance": 3,
  "actionable_takeaway": "2-3句综合研判，指出当前最值得关注的主线与潜在风险",
  "topics": [
    {
      "code": "BTC",
      "sentiment": "利多 | 利空 | 中性 | 观望",
      "importance": 3,
      "summary": "2-3句概括该标的最新核心动态",
      "impact": "1-2句分析对价格、估值或行业竞争格局的潜在影响",
      "key_news": [
        {
          "title": "精炼后的中文标题",
          "source": "媒体来源",
          "url": "原新闻链接",
          "note": "一句话看点"
        }
      ]
    }
  ]
}
注意：只针对本次有新新闻的标的生成 topics 条目；每个标的的 key_news 最多挑选 3 条最具价值的新闻。"""


@dataclass(frozen=True)
class KeyNewsEntry:
    title: str
    source: str
    url: str
    note: str = ""


@dataclass(frozen=True)
class TopicAnalysis:
    code: str
    sentiment: str
    importance: int
    summary: str
    impact: str
    key_news: list[KeyNewsEntry] = field(default_factory=list)


@dataclass(frozen=True)
class AnalysisReport:
    headline: str
    overall_importance: int
    actionable_takeaway: str
    topics: list[TopicAnalysis]


def build_user_prompt(news_by_topic: dict[str, list[NewsItem]]) -> str:
    """Format grouped news items into a concise prompt for DeepSeek."""
    sections: list[str] = []
    for topic_code, items in news_by_topic.items():
        if not items:
            continue
        lines = [f"### {topic_code}（共 {len(items)} 条新资讯）"]
        for idx, item in enumerate(items, start=1):
            line = f"{idx}. [{item.source} | {item.published_iso}] {item.title}\n   URL: {item.url}"
            if item.summary:
                line += f"\n   摘要: {item.summary}"
            lines.append(line)
        sections.append("\n".join(lines))

    return "以下是最新抓取并已去重的行业新闻，请按要求输出 JSON 研判报告：\n\n" + "\n\n".join(sections)


def _clamp_score(value: Any, default: int = 2) -> int:
    try:
        score = int(value)
    except (TypeError, ValueError):
        return default
    return max(1, min(5, score))


def parse_analysis_json(raw_text: str) -> AnalysisReport:
    """Parse and validate DeepSeek JSON output into an AnalysisReport."""
    cleaned = _CODE_FENCE_RE.sub("", raw_text.strip())
    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("DeepSeek response JSON must be an object.")

    topics: list[TopicAnalysis] = []
    for raw_topic in data.get("topics", []):
        if not isinstance(raw_topic, dict):
            continue
        key_news: list[KeyNewsEntry] = []
        for entry in raw_topic.get("key_news", [])[:5]:
            if not isinstance(entry, dict):
                continue
            title = str(entry.get("title", "")).strip()
            url = str(entry.get("url", "")).strip()
            if not title:
                continue
            key_news.append(
                KeyNewsEntry(
                    title=title,
                    source=str(entry.get("source", "")).strip(),
                    url=url,
                    note=str(entry.get("note", "")).strip(),
                )
            )

        topics.append(
            TopicAnalysis(
                code=str(raw_topic.get("code", "")).strip() or "UNKNOWN",
                sentiment=str(raw_topic.get("sentiment", "中性")).strip() or "中性",
                importance=_clamp_score(raw_topic.get("importance"), default=2),
                summary=str(raw_topic.get("summary", "")).strip(),
                impact=str(raw_topic.get("impact", "")).strip(),
                key_news=key_news,
            )
        )

    overall = _clamp_score(
        data.get("overall_importance"),
        default=max((t.importance for t in topics), default=2),
    )
    headline = str(data.get("headline", "市场 AI 情报雷达简报")).strip() or "市场 AI 情报雷达简报"
    takeaway = str(data.get("actionable_takeaway", "")).strip()

    return AnalysisReport(
        headline=headline,
        overall_importance=overall,
        actionable_takeaway=takeaway,
        topics=topics,
    )


def analyze_news(
    news_by_topic: dict[str, list[NewsItem]],
    api_key: str,
    base_url: str = "https://api.deepseek.com",
    model: str = "deepseek-chat",
    timeout: int = 60,
) -> AnalysisReport:
    """Call DeepSeek chat completions API to analyze newly fetched news."""
    if not api_key:
        raise ValueError("DEEPSEEK_API_KEY is not configured.")

    endpoint = f"{base_url.rstrip('/')}/chat/completions"
    payload = {
        "model": model,
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": build_user_prompt(news_by_topic)},
        ],
    }

    logger.info("Sending news batch to DeepSeek model '%s'...", model)
    resp = requests.post(
        endpoint,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=timeout,
    )
    resp.raise_for_status()
    body = resp.json()

    choices = body.get("choices") or []
    if not choices:
        raise RuntimeError(f"DeepSeek API returned empty choices: {body}")

    content = choices[0].get("message", {}).get("content", "")
    if not content:
        raise RuntimeError(f"DeepSeek API returned empty message content: {body}")

    report = parse_analysis_json(content)
    logger.info(
        "DeepSeek analysis complete: importance=%d, topics=%d, headline='%s'",
        report.overall_importance,
        len(report.topics),
        report.headline,
    )
    return report
