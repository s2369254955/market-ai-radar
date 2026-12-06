import hashlib
import json
import os
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path

import feedparser
import requests
from bs4 import BeautifulSoup

# ==================== 1. 监控信源配置 ====================

RSS_FEEDS = {
    "GNews-BTC": "https://news.google.com/rss/search?q=(Bitcoin+OR+BTC+OR+%22Bitcoin+ETF%22+OR+MicroStrategy+OR+%22Federal+Reserve%22)+when:2h&hl=en-US&gl=US&ceid=US:en",
    "GNews-NVDA": "https://news.google.com/rss/search?q=(Nvidia+OR+NVDA+OR+Blackwell+OR+Rubin+OR+TSMC+OR+%22AI+chips%22)+when:2h&hl=en-US&gl=US&ceid=US:en",
    "GNews-Anthropic": "https://news.google.com/rss/search?q=(Anthropic+OR+%22Claude+AI%22+OR+%22Dario+Amodei%22)+when:2h&hl=en-US&gl=US&ceid=US:en",
    "CoinDesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "Cointelegraph": "https://cointelegraph.com/rss",
    "CNBC-Tech": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=19854910",
    "TechCrunch-AI": "https://techcrunch.com/category/artificial-intelligence/feed/",
    "NVIDIA-Blog": "https://blogs.nvidia.com/feed/",
}

TG_CHANNELS = [
    "watcherguru",
    "wublockchainenglish",
    "News_Of_Alpha",
]

X_ACCOUNTS = [
    "saylor",
    "EricBalchunas",
    "NickTimiraos",
    "SemiAnalysis_",
    "AnthropicAI",
    "DeItaone",
]

KEYWORDS = [
    "btc", "bitcoin", "crypto", "etf", "sec", "fed", "powell", "cpi", "fomc", "saylor", "microstrategy", "trump",
    "nvda", "nvidia", "blackwell", "rubin", "cuda", "tsmc", "jensen", "gpu", "semiconductor", "chip", "export control",
    "anthropic", "claude", "amodei", "openai", "gpt", "bedrock", "ai model", "datacenter", "hyperscaler"
]

SEEN_FILE = Path("seen.json")
MAX_SEEN = 500
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; MarketRadarBot/1.0)"}


# ==================== 2. 去重与抓取逻辑 ====================

def load_seen() -> list:
    if SEEN_FILE.exists():
        try:
            return json.loads(SEEN_FILE.read_text(encoding="utf-8"))
        except Exception:
            return []
    return []


def save_seen(seen_list: list):
    SEEN_FILE.write_text(
        json.dumps(seen_list[-MAX_SEEN:], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def make_id(text: str) -> str:
    return hashlib.md5(text.strip().encode("utf-8")).hexdigest()[:12]


def is_relevant(text: str) -> bool:
    lower = text.lower()
    return any(k in lower for k in KEYWORDS)


def fetch_rss(name: str, url: str, seen_set: set, check_kw: bool = False) -> list:
    items = []
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        feed = feedparser.parse(resp.content)
        for entry in feed.entries[:10]:
            title = entry.get("title", "").strip()
            link = entry.get("link", "").strip()
            summary = re.sub(r"<[^>]+>", "", entry.get("summary", ""))[:260].strip()
            uid = make_id(link or title)
            if not title or uid in seen_set:
                continue
            if check_kw and not is_relevant(f"{title} {summary}"):
                continue
            items.append({
                "id": uid,
                "source": name,
                "title": title,
                "summary": summary,
                "link": link,
            })
    except Exception as e:
        print(f"[WARN] RSS {name} 抓取失败: {e}")
    return items


def fetch_tg_channel(channel: str, seen_set: set) -> list:
    items = []
    url = f"https://t.me/s/{channel}"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        soup = BeautifulSoup(resp.text, "html.parser")
        msgs = soup.select(".tgme_widget_message_wrap")[-10:]
        for wrap in msgs:
            text_el = wrap.select_one(".tgme_widget_message_text")
            link_el = wrap.select_one("a.tgme_widget_message_date")
            if not text_el:
                continue
            text = text_el.get_text(" ", strip=True)
            link = link_el["href"] if link_el and link_el.has_attr("href") else url
            uid = make_id(link)
            if uid in seen_set or not is_relevant(text):
                continue
            items.append({
                "id": uid,
                "source": f"TG/@{channel}",
                "title": text[:140],
                "summary": text[:300],
                "link": link,
            })
    except Exception as e:
        print(f"[WARN] TG {channel} 抓取失败: {e}")
    return items


# ==================== 3. AI 大模型研判 ====================

SYSTEM_PROMPT = """你是一位资深的加密货币与美股科技股交易员兼行业分析师。
用户最核心关注的三个标的是：【比特币 (BTC)】、【英伟达 (NVDA)】、【Anthropic (Claude)】。

请你阅读过去一小时抓取的新闻与快讯，完成以下任务：
1. 严格降噪：忽略无关新闻、重复报道、纯水文、普通价格复盘或无实质影响的小道消息。
2. 仅筛选出真正可能影响 BTC、NVDA 或 Anthropic 价格/基本面/行业格局的重要信息（重要性 >= 7/10）。
3. 如果本小时【没有任何】值得提醒的重要消息，请严格只回复四个字（不要加任何标点或解释）：NO_ALERT
4. 如果有重要消息，请按以下简洁的 Markdown 格式用中文输出（最多精选 6 条，按重要性排序）：

### ⚡ 本小时核心风向
（用 1~2 句话总结当前对 BTC / NVDA / Anthropic 的整体情绪偏向）

---
#### 1. [🟢利多 / 🔴利空 / 🟡重点关注] 标的：BTC / NVDA / Anthropic
- **事件**：一句话说清发生了什么
- **影响判断**：简明分析为什么以及如何影响价格或竞争格局（1~2 句）
- **来源**：[查看原文](链接)
"""


def analyze_with_ai(items: list) -> str:
    news_lines = []
    for i, it in enumerate(items[:35], 1):
        news_lines.append(
            f"{i}. [{it['source']}] {it['title']}\n   摘要: {it['summary']}\n   链接: {it['link']}"
        )
    user_content = "以下是过去一小时的新增资讯：\n\n" + "\n\n".join(news_lines)

    provider = (os.getenv("LLM_PROVIDER") or "gemini").lower()

    if provider == "gemini":
        api_key = os.environ["GEMINI_API_KEY"]
        model = os.getenv("GEMINI_MODEL") or "gemini-2.5-flash"
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        payload = {
            "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"parts": [{"text": user_content}]}],
            "generationConfig": {"temperature": 0.2},
        }
        resp = requests.post(url, json=payload, timeout=60)
        resp.raise_for_status()
        return resp.json()["candidates"][0]["content"]["parts"][0]["text"].strip()

    else:
        api_key = os.environ["OPENAI_API_KEY"]
        base_url = (os.getenv("OPENAI_BASE_URL") or "https://openrouter.ai/api/v1").rstrip("/")
        model = os.getenv("OPENAI_MODEL") or "deepseek/deepseek-chat-v3-0324:free"
        resp = requests.post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "temperature": 0.2,
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user_content},
                ],
            },
            timeout=60,
        )
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"].strip()


# ==================== 4. 微信推送 (PushPlus) ====================

def send_wechat_pushplus(title: str, content: str):
    token = os.environ["PUSHPLUS_TOKEN"]
    resp = requests.post(
        "https://www.pushplus.plus/send",
        json={
            "token": token,
            "title": title,
            "content": content,
            "template": "markdown",
        },
        timeout=20,
    )
    resp.raise_for_status()
    res = resp.json()
    if res.get("code") != 200:
        raise RuntimeError(f"PushPlus 推送失败: {res}")
    print("[INFO] 微信推送成功！")


# ==================== 5. 主流程 ====================

def main():
    seen_list = load_seen()
    seen_set = set(seen_list)
    new_items = []

    for name, url in RSS_FEEDS.items():
        need_kw = not name.startswith("GNews-") and name != "NVIDIA-Blog"
        new_items.extend(fetch_rss(name, url, seen_set, check_kw=need_kw))

    for ch in TG_CHANNELS:
        new_items.extend(fetch_tg_channel(ch, seen_set))

    x_rss_base = os.getenv("X_RSS_BASE", "").rstrip("/")
    if x_rss_base:
        for handle in X_ACCOUNTS:
            new_items.extend(fetch_rss(f"X/@{handle}", f"{x_rss_base}/{handle}", seen_set, check_kw=False))

    print(f"[INFO] 本次抓取到 {len(new_items)} 条新增资讯")
    if not new_items:
        return

    for it in new_items:
        if it["id"] not in seen_set:
            seen_list.append(it["id"])
            seen_set.add(it["id"])
    save_seen(seen_list)

    report = analyze_with_ai(new_items)
    print(f"[INFO] AI 返回结果:\n{report[:300]}...")

    if "NO_ALERT" in report and len(report) < 30:
        print("[INFO] 本小时无重大影响事件，静默不推送。")
        return

    bj_time = (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%m-%d %H:%M")
    send_wechat_pushplus(f"📡 市场雷达 | BTC·NVDA·Anthropic ({bj_time})", report)


if __name__ == "__main__":
    main()
