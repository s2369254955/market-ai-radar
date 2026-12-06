"""PushPlus WeChat notification renderer and sender."""

from __future__ import annotations

import html
import logging
from datetime import datetime, timedelta, timezone

import requests

from src.analyzer import AnalysisReport

logger = logging.getLogger(__name__)

PUSHPLUS_API_URL = "https://www.pushplus.plus/send"
BEIJING_TZ = timezone(timedelta(hours=8))

_TOPIC_LABELS = {
    "BTC": "比特币 (BTC)",
    "NVDA": "英伟达 (NVDA)",
    "Anthropic": "Anthropic (Claude)",
}

_SENTIMENT_STYLES = {
    "利多": ("#15803d", "#dcfce7"),
    "利空": ("#b91c1c", "#fee2e2"),
    "中性": ("#334155", "#f1f5f9"),
    "观望": ("#a16207", "#fef9c3"),
}


def _importance_badge(score: int) -> tuple[str, str, str]:
    if score >= 4:
        return f"高优 {score}/5", "#b91c1c", "#fee2e2"
    if score == 3:
        return f"关注 {score}/5", "#b45309", "#fef3c7"
    return f"常规 {score}/5", "#1d4ed8", "#dbeafe"


def render_html_report(report: AnalysisReport, now: datetime | None = None) -> str:
    """Render an AnalysisReport into mobile-friendly HTML for PushPlus WeChat."""
    current_bj = (now or datetime.now(timezone.utc)).astimezone(BEIJING_TZ)
    time_str = current_bj.strftime("%Y-%m-%d %H:%M (UTC+8)")
    imp_label, imp_fg, imp_bg = _importance_badge(report.overall_importance)

    parts: list[str] = [
        '<div style="font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Helvetica,Arial,sans-serif;'
        'color:#1e293b;line-height:1.6;max-width:680px;margin:0 auto;">',
        '<div style="background:#0f172a;color:#f8fafc;padding:16px 18px;border-radius:10px;margin-bottom:14px;">',
        f'<div style="font-size:12px;color:#94a3b8;margin-bottom:6px;">Market AI Radar · {html.escape(time_str)}</div>',
        f'<div style="font-size:18px;font-weight:700;margin-bottom:8px;">{html.escape(report.headline)}</div>',
        f'<span style="display:inline-block;font-size:12px;font-weight:600;padding:2px 8px;border-radius:999px;'
        f'color:{imp_fg};background:{imp_bg};">{html.escape(imp_label)}</span>',
        "</div>",
    ]

    if report.actionable_takeaway:
        parts.append(
            '<div style="background:#f8fafc;border-left:4px solid #2563eb;padding:12px 14px;'
            'border-radius:6px;margin-bottom:14px;font-size:14px;">'
            '<div style="font-weight:700;color:#0f172a;margin-bottom:4px;">综合研判</div>'
            f'<div>{html.escape(report.actionable_takeaway)}</div>'
            "</div>"
        )

    for topic in report.topics:
        label = _TOPIC_LABELS.get(topic.code, topic.code)
        sent_fg, sent_bg = _SENTIMENT_STYLES.get(topic.sentiment, ("#334155", "#f1f5f9"))
        t_imp_label, t_imp_fg, t_imp_bg = _importance_badge(topic.importance)

        parts.append(
            '<div style="border:1px solid #e2e8f0;border-radius:10px;padding:14px 16px;'
            'margin-bottom:12px;background:#ffffff;">'
            '<div style="margin-bottom:8px;">'
            f'<span style="font-size:16px;font-weight:700;color:#0f172a;margin-right:8px;">{html.escape(label)}</span>'
            f'<span style="display:inline-block;font-size:12px;font-weight:600;padding:2px 8px;border-radius:999px;'
            f'color:{sent_fg};background:{sent_bg};margin-right:6px;">{html.escape(topic.sentiment)}</span>'
            f'<span style="display:inline-block;font-size:12px;font-weight:600;padding:2px 8px;border-radius:999px;'
            f'color:{t_imp_fg};background:{t_imp_bg};">{html.escape(t_imp_label)}</span>'
            "</div>"
        )

        if topic.summary:
            parts.append(
                f'<div style="font-size:14px;margin-bottom:6px;"><strong>核心动态：</strong>'
                f"{html.escape(topic.summary)}</div>"
            )
        if topic.impact:
            parts.append(
                f'<div style="font-size:14px;color:#334155;margin-bottom:8px;"><strong>影响研判：</strong>'
                f"{html.escape(topic.impact)}</div>"
            )

        if topic.key_news:
            parts.append('<ul style="margin:6px 0 0 0;padding-left:18px;font-size:13px;">')
            for news in topic.key_news:
                title_html = html.escape(news.title)
                if news.url.startswith(("http://", "https://")):
                    safe_url = html.escape(news.url, quote=True)
                    link_html = f'<a href="{safe_url}" style="color:#2563eb;text-decoration:none;">{title_html}</a>'
                else:
                    link_html = title_html
                source_html = f" <span style='color:#64748b;'>[{html.escape(news.source)}]</span>" if news.source else ""
                note_html = f"<div style='color:#475569;margin-top:2px;'>{html.escape(news.note)}</div>" if news.note else ""
                parts.append(f'<li style="margin-bottom:6px;">{link_html}{source_html}{note_html}</li>')
            parts.append("</ul>")

        parts.append("</div>")

    parts.append(
        '<div style="font-size:12px;color:#94a3b8;text-align:center;margin-top:10px;">'
        "Powered by DeepSeek AI · Automated via GitHub Actions"
        "</div></div>"
    )
    return "".join(parts)


def build_push_title(report: AnalysisReport) -> str:
    """Build a concise WeChat notification title."""
    prefix = "🔴" if report.overall_importance >= 4 else ("🟡" if report.overall_importance == 3 else "📡")
    title = f"{prefix} {report.headline}"
    return title[:95]


def send_pushplus(
    report: AnalysisReport,
    token: str,
    topic: str = "",
    channel: str = "wechat",
    timeout: int = 20,
) -> dict:
    """Send the rendered HTML report to WeChat via PushPlus."""
    if not token:
        raise ValueError("PUSHPLUS_TOKEN is not configured.")

    payload: dict[str, str] = {
        "token": token,
        "title": build_push_title(report),
        "content": render_html_report(report),
        "template": "html",
        "channel": channel or "wechat",
    }
    if topic:
        payload["topic"] = topic

    logger.info("Sending PushPlus alert: %s", payload["title"])
    resp = requests.post(PUSHPLUS_API_URL, json=payload, timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    if data.get("code") != 200:
        raise RuntimeError(f"PushPlus API returned error: {data}")

    logger.info("PushPlus notification sent successfully.")
    return data
