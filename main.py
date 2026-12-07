import calendar
import hashlib
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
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
MAX_SEEN = 1000
MAX_AI_ITEMS = 35
MAX_RECENT_ALERTS = 60
LOOKBACK_HOURS = int(os.getenv("LOOKBACK_HOURS") or "4")
MAX_ARTICLE_AGE_HOURS = max(LOOKBACK_HOURS, int(os.getenv("MAX_ARTICLE_AGE_HOURS") or "12"))
EVENT_MEMORY_HOURS = int(os.getenv("EVENT_MEMORY_HOURS") or "24")
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; MarketRadarBot/1.0)"}
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
BEIJING_TZ = timezone(timedelta(hours=8))
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_NON_WORD_RE = re.compile(r"[^\w\u4e00-\u9fff]+")
_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_URL_YMD_RE = re.compile(r"(?<!\d)(20\d{2})[/-](0[1-9]|1[0-2])[/-](0[1-9]|[12]\d|3[01])(?!\d)")
_URL_YM_RE = re.compile(r"/(20\d{2})/(0[1-9]|1[0-2])/")
_TZ_SPACE_RE = re.compile(r"\s+([+-]\d{2}:?\d{2})$")
_X_STATUS_RE = re.compile(r"https?://(?:x|twitter)\.com/([^/]+)/status/(\d+)", re.IGNORECASE)
_PUBLISHER_SUFFIX_RE = re.compile(r"\s+(?:[-|–—])\s+[^-|–—]{1,65}$")
_EN_WORD_RE = re.compile(r"[a-z0-9]{3,}")
_ZH_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")
_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were", "has", "have",
    "had", "will", "would", "could", "should", "into", "over", "after", "before", "about",
    "amid", "under", "between", "through", "during", "while", "where", "when", "what", "which",
    "their", "there", "these", "those", "says", "said", "report", "reports", "reportedly",
    "news", "update", "today", "just", "now", "more", "most", "new", "its", "not", "but", "out",
    "all", "can", "may", "how", "why", "who", "you", "your", "our", "his", "her", "they", "them",
}


# ==================== 2. 去重、事件记忆与抓取逻辑 ====================

def load_state(now: datetime | None = None) -> tuple[list, list]:
    """Load (seen_ids, recent_alerts) from seen.json; backwards-compatible with legacy list format."""
    if not SEEN_FILE.exists():
        return [], []
    try:
        raw = json.loads(SEEN_FILE.read_text(encoding="utf-8"))
    except Exception:
        return [], []

    if isinstance(raw, list):
        return raw, []

    if isinstance(raw, dict):
        seen_ids = raw.get("seen_ids") if isinstance(raw.get("seen_ids"), list) else []
        alerts = raw.get("recent_alerts") if isinstance(raw.get("recent_alerts"), list) else []
        now_ts = (now or datetime.now(timezone.utc)).timestamp()
        cutoff_ts = now_ts - EVENT_MEMORY_HOURS * 3600
        fresh_alerts = [
            a for a in alerts
            if isinstance(a, dict) and float(a.get("ts", 0) or 0) >= cutoff_ts
        ]
        return seen_ids, fresh_alerts[-MAX_RECENT_ALERTS:]

    return [], []


def save_state(seen_list: list, recent_alerts: list):
    payload = {
        "seen_ids": seen_list[-MAX_SEEN:],
        "recent_alerts": recent_alerts[-MAX_RECENT_ALERTS:],
    }
    SEEN_FILE.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def make_id(text: str) -> str:
    return hashlib.md5(text.strip().encode("utf-8")).hexdigest()[:12]


def is_relevant(text: str) -> bool:
    lower = text.lower()
    return any(k in lower for k in KEYWORDS)


def _clean_title(title: str) -> str:
    """Strip trailing ' - Publisher' suffix commonly added by Google News RSS."""
    return _PUBLISHER_SUFFIX_RE.sub("", (title or "").strip()).strip()


def _title_tokens(text: str) -> set[str]:
    """Extract meaningful content tokens (English words + Chinese bigrams) for fuzzy dedup."""
    cleaned = _clean_title(text).lower()
    tokens = {w for w in _EN_WORD_RE.findall(cleaned) if w not in _STOPWORDS}
    for run in _ZH_RUN_RE.findall(cleaned):
        for i in range(len(run) - 1):
            tokens.add(run[i : i + 2])
    return tokens


def _is_similar_headline(tokens_a: set[str], tokens_b: set[str]) -> bool:
    """Return True if two headlines share enough meaningful tokens to be the same story."""
    if len(tokens_a) < 3 or len(tokens_b) < 3:
        return False
    shared = len(tokens_a & tokens_b)
    if shared < 3:
        return False
    return (shared / min(len(tokens_a), len(tokens_b))) >= 0.55


def _parse_datetime(raw_str: str = "", parsed_struct=None) -> tuple[datetime | None, str]:
    """Parse RSS/Atom/ISO/HTML timestamp into (utc_datetime, Beijing time string)."""
    dt = None
    if parsed_struct:
        try:
            dt = datetime.fromtimestamp(calendar.timegm(parsed_struct), tz=timezone.utc)
        except Exception:
            dt = None

    if dt is None and raw_str:
        s = raw_str.strip()
        s_iso = _TZ_SPACE_RE.sub(r"\1", s)
        if s_iso.endswith(("Z", "z")):
            s_iso = s_iso[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(s_iso)
        except Exception:
            try:
                dt = parsedate_to_datetime(s)
            except Exception:
                for fmt in ("%B %d, %Y", "%b %d, %Y", "%Y/%m/%d", "%Y/%m/%d %H:%M:%S"):
                    try:
                        dt = datetime.strptime(s, fmt)
                        break
                    except Exception:
                        continue

    if dt is None:
        return None, ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt_utc = dt.astimezone(timezone.utc)
    bj_str = dt_utc.astimezone(BEIJING_TZ).strftime("%Y-%m-%d %H:%M (北京时间)")
    return dt_utc, bj_str


def _to_beijing_time(raw_str: str = "", parsed_struct=None) -> str:
    """Convert RSS/Atom/ISO timestamp into Beijing time (YYYY-MM-DD HH:MM 北京时间)."""
    _, bj_str = _parse_datetime(raw_str, parsed_struct)
    return bj_str


def resolve_google_news_url(url: str) -> str:
    """Decode a Google News RSS redirect URL into the underlying publisher article URL."""
    if not url or "news.google.com/" not in url or "/articles/" not in url:
        return url
    try:
        art_id = url.split("/articles/", 1)[1].split("?", 1)[0].strip("/")
        if not art_id:
            return url
        resp = requests.get(
            f"https://news.google.com/articles/{art_id}",
            headers=BROWSER_HEADERS,
            timeout=8,
        )
        if not resp.ok:
            return url
        sg = re.search(r'data-n-a-sg="([^"]+)"', resp.text)
        ts = re.search(r'data-n-a-ts="([^"]+)"', resp.text)
        if not (sg and ts):
            return url
        payload = [
            "garturlreq",
            [
                ["X", "X", ["X", "X"], None, None, 1, 1, "US:en", None, 1, None, None, None, None, None, 0, 1],
                "X", "X", 1, [1, 1, 1], 1, 1, None, 0, 0, None, 0,
            ],
            art_id,
            int(ts.group(1)),
            sg.group(1),
        ]
        batch_resp = requests.post(
            "https://news.google.com/_/DotsSplashUi/data/batchexecute",
            data={"f.req": json.dumps([[["Fbv4je", json.dumps(payload)]]])},
            headers={
                "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
                "User-Agent": BROWSER_HEADERS["User-Agent"],
            },
            timeout=8,
        )
        if not batch_resp.ok:
            return url
        for line in batch_resp.text.splitlines():
            if "garturlres" in line:
                outer = json.loads(line)
                inner = json.loads(outer[0][2])
                if isinstance(inner, list) and len(inner) > 1 and isinstance(inner[1], str) and inner[1].startswith("http"):
                    return inner[1]
    except Exception:
        pass
    return url


def _extract_date_from_url(url: str) -> datetime | None:
    """Extract an explicit calendar date (YYYY/MM/DD or YYYY/MM) from an article URL path."""
    m = _URL_YMD_RE.search(url)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=timezone.utc)
        except ValueError:
            pass
    m_ym = _URL_YM_RE.search(url)
    if m_ym:
        try:
            year, month = int(m_ym.group(1)), int(m_ym.group(2))
            last_day = calendar.monthrange(year, month)[1]
            return datetime(year, month, last_day, tzinfo=timezone.utc)
        except ValueError:
            pass
    return None


def _is_date_only_string(raw: str) -> bool:
    s = raw.strip()
    if _DATE_ONLY_RE.match(s):
        return True
    return not re.search(r"\d{1,2}:\d{2}", s)


def _extract_published_datetime_from_html(html: str) -> tuple[datetime | None, bool]:
    """Extract the original publication datetime (never modified time) from article HTML."""
    meta_names = (
        r"article:published_time|og:article:published_time|pubdate|publishdate|"
        r"publish-date|DC\.date\.issued|sailthru\.date|parsely-pub-date|"
        r"cXenseParse:recs:publishtime|date"
    )
    meta_patterns = (
        rf'<meta[^>]+(?:property|name)=["\'](?:{meta_names})["\'][^>]+content=["\']([^"\']+)["\']',
        rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\'](?:{meta_names})["\']',
    )
    for pat in meta_patterns:
        for m in re.finditer(pat, html, re.IGNORECASE):
            raw = m.group(1).strip()
            dt_utc, _ = _parse_datetime(raw)
            if dt_utc is not None:
                return dt_utc, _is_date_only_string(raw)

    article_types = {"NewsArticle", "Article", "ReportageNewsArticle", "BlogPosting", "LiveBlogPosting"}
    webpage_candidate = None
    for m in re.finditer(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        html,
        re.IGNORECASE | re.DOTALL,
    ):
        try:
            obj = json.loads(m.group(1).strip())
        except Exception:
            continue
        stack = [obj]
        while stack:
            cur = stack.pop()
            if isinstance(cur, list):
                stack.extend(cur)
            elif isinstance(cur, dict):
                t = cur.get("@type", "")
                types = set(t) if isinstance(t, list) else {t}
                raw_pub = cur.get("datePublished")
                if raw_pub and isinstance(raw_pub, str):
                    dt_utc, _ = _parse_datetime(raw_pub)
                    if dt_utc is not None:
                        if types & article_types:
                            return dt_utc, _is_date_only_string(raw_pub)
                        if "WebPage" in types and webpage_candidate is None:
                            webpage_candidate = (dt_utc, _is_date_only_string(raw_pub))
                if "@graph" in cur:
                    stack.append(cur["@graph"])

    if webpage_candidate is not None:
        return webpage_candidate

    m_re = re.search(r'"datePublished"\s*:\s*"([^"]+)"', html)
    if m_re:
        raw = m_re.group(1).strip()
        dt_utc, _ = _parse_datetime(raw)
        if dt_utc is not None:
            return dt_utc, _is_date_only_string(raw)

    return None, False


def _fetch_article_head_html(url: str, max_bytes: int = 262144) -> str:
    """Best-effort fetch of the first max_bytes of an HTML article page."""
    try:
        with requests.get(url, headers=BROWSER_HEADERS, timeout=8, stream=True, allow_redirects=True) as resp:
            if not resp.ok:
                return ""
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if ctype and "html" not in ctype and "xml" not in ctype:
                return ""
            chunks = []
            total = 0
            for chunk in resp.iter_content(chunk_size=16384):
                if not chunk:
                    continue
                chunks.append(chunk)
                total += len(chunk)
                if total >= max_bytes:
                    break
            return b"".join(chunks).decode("utf-8", errors="ignore")
    except Exception:
        return ""


def _is_stale_article(orig_dt: datetime, is_date_only: bool, now_utc: datetime) -> bool:
    if is_date_only:
        return orig_dt.date() < (now_utc - timedelta(days=1)).date()
    return orig_dt < (now_utc - timedelta(hours=MAX_ARTICLE_AGE_HOURS))


def _verify_single_item(item: dict, now_utc: datetime) -> tuple[dict | None, str | None]:
    """Resolve Google News links and verify the article's true original publish date."""
    source = item.get("source") or ""
    if source.startswith(("TG/@", "X/@")):
        return item, None

    link = item.get("link") or ""
    if not link:
        return item, None

    real_url = resolve_google_news_url(link)
    updated = dict(item)
    if real_url and real_url != link:
        updated["link"] = real_url

    # X / Twitter status link: canonicalize, label X/@handle, and verify via Snowflake ID timestamp
    m_x = _X_STATUS_RE.search(real_url)
    if m_x:
        handle, status_id = m_x.group(1), m_x.group(2)
        updated["link"] = f"https://x.com/{handle}/status/{status_id}"
        updated["source"] = f"X/@{handle}"
        updated["title"] = _clean_title(updated.get("title", ""))
        try:
            ts_ms = (int(status_id) >> 22) + 1288834974657
            tweet_dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc)
            if _is_stale_article(tweet_dt, False, now_utc):
                return None, f"推文发布于 {tweet_dt.strftime('%Y-%m-%d %H:%M UTC')}"
            updated["published_ts"] = tweet_dt.timestamp()
            updated["published"] = tweet_dt.astimezone(BEIJING_TZ).strftime("%Y-%m-%d %H:%M (北京时间)")
        except Exception:
            pass
        return updated, None

    url_dt = _extract_date_from_url(real_url)
    if url_dt is not None and _is_stale_article(url_dt, True, now_utc):
        return None, f"URL日期 {url_dt.strftime('%Y-%m-%d')}"

    html = _fetch_article_head_html(real_url)
    if html:
        orig_dt, is_date_only = _extract_published_datetime_from_html(html)
        if orig_dt is not None:
            if _is_stale_article(orig_dt, is_date_only, now_utc):
                fmt = "%Y-%m-%d" if is_date_only else "%Y-%m-%d %H:%M UTC"
                return None, f"原文发布于 {orig_dt.strftime(fmt)}"
            if not is_date_only:
                rss_ts = float(updated.get("published_ts", 0) or 0)
                if rss_ts == 0 or orig_dt.timestamp() < rss_ts:
                    updated["published_ts"] = orig_dt.timestamp()
                    updated["published"] = orig_dt.astimezone(BEIJING_TZ).strftime("%Y-%m-%d %H:%M (北京时间)")

    return updated, None


def verify_items_freshness(
    items: list,
    now_utc: datetime,
    seen_set: set | None = None,
) -> tuple[list, list]:
    """Verify real article publish dates in parallel; returns (fresh_items, skipped_ids)."""
    if not items:
        return [], []

    seen_lookup = seen_set or set()
    fresh_items = []
    skipped_ids = []
    seen_links = set()

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda it: (it, _verify_single_item(it, now_utc)), items))

    for orig_item, (verified_item, reason) in results:
        if verified_item is None:
            skipped_ids.append(orig_item["id"])
            print(f"[INFO] 过滤陈旧新闻 ({reason}): {orig_item.get('title', '')[:90]}")
            continue
        link = verified_item.get("link") or ""
        canonical_id = make_id(link) if link else ""
        if (link and link in seen_links) or (canonical_id and canonical_id != orig_item["id"] and canonical_id in seen_lookup):
            skipped_ids.append(orig_item["id"])
            if canonical_id:
                skipped_ids.append(canonical_id)
            continue
        if link:
            seen_links.add(link)
            verified_item["canonical_id"] = canonical_id
        fresh_items.append(verified_item)

    fresh_items.sort(key=lambda x: float(x.get("published_ts", 0) or 0), reverse=True)
    return fresh_items, skipped_ids


def select_balanced_items(
    items: list,
    limit: int = MAX_AI_ITEMS,
    recent_alerts: list | None = None,
) -> list:
    """Deduplicate identical/near-duplicate headlines (within batch & vs recent alerts) and round-robin across sources."""
    seen_titles = set()
    kept_token_sets: list[set[str]] = []
    alert_token_sets: list[set[str]] = []
    for a in (recent_alerts or []):
        for field in ("title", "summary"):
            t = _title_tokens(a.get(field, ""))
            if len(t) >= 3:
                alert_token_sets.append(t)

    by_source: dict[str, list] = {}
    sorted_items = sorted(items, key=lambda x: float(x.get("published_ts", 0) or 0), reverse=True)
    for it in sorted_items:
        clean_t = _clean_title(it.get("title") or "")
        norm_title = _NON_WORD_RE.sub("", clean_t.lower())[:80]
        if norm_title and norm_title in seen_titles:
            continue

        tokens = _title_tokens(clean_t)
        if any(_is_similar_headline(tokens, prev) for prev in alert_token_sets):
            continue
        if any(_is_similar_headline(tokens, prev) for prev in kept_token_sets):
            continue

        if norm_title:
            seen_titles.add(norm_title)
        if len(tokens) >= 3:
            kept_token_sets.append(tokens)
        src = it.get("source", "other")
        by_source.setdefault(src, []).append(it)

    selected = []
    source_keys = list(by_source.keys())
    while len(selected) < limit and source_keys:
        next_keys = []
        for src in source_keys:
            bucket = by_source[src]
            if bucket:
                selected.append(bucket.pop(0))
                if len(selected) >= limit:
                    break
            if bucket:
                next_keys.append(src)
        source_keys = next_keys

    selected.sort(key=lambda x: float(x.get("published_ts", 0) or 0), reverse=True)
    return selected


def fetch_rss(
    name: str,
    url: str,
    seen_set: set,
    check_kw: bool = False,
    cutoff: datetime | None = None,
    max_entries: int = 10,
) -> list:
    items = []
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        feed = feedparser.parse(resp.content)
        for entry in feed.entries[:max_entries]:
            title = entry.get("title", "").strip()
            link = entry.get("link", "").strip()
            summary = re.sub(r"<[^>]+>", "", entry.get("summary", ""))[:260].strip()
            dt_utc, published = _parse_datetime(
                entry.get("published", "") or entry.get("updated", ""),
                entry.get("published_parsed") or entry.get("updated_parsed"),
            )
            if cutoff is not None and (dt_utc is None or dt_utc < cutoff):
                continue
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
                "published": published,
                "published_ts": dt_utc.timestamp() if dt_utc else 0.0,
            })
    except Exception as e:
        print(f"[WARN] RSS {name} 抓取失败: {e}")
    return items


def fetch_tg_channel(
    channel: str,
    seen_set: set,
    cutoff: datetime | None = None,
) -> list:
    items = []
    url = f"https://t.me/s/{channel}"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        soup = BeautifulSoup(resp.text, "html.parser")
        msgs = soup.select(".tgme_widget_message_wrap")[-10:]
        for wrap in msgs:
            text_el = wrap.select_one(".tgme_widget_message_text")
            link_el = wrap.select_one("a.tgme_widget_message_date")
            time_el = wrap.select_one("time")
            if not text_el:
                continue
            text = text_el.get_text(" ", strip=True)
            link = link_el["href"] if link_el and link_el.has_attr("href") else url
            dt_utc, published = _parse_datetime(time_el.get("datetime", "") if time_el else "")
            if cutoff is not None and (dt_utc is None or dt_utc < cutoff):
                continue
            uid = make_id(link)
            if uid in seen_set or not is_relevant(text):
                continue
            items.append({
                "id": uid,
                "source": f"TG/@{channel}",
                "title": text[:140],
                "summary": text[:300],
                "link": link,
                "published": published,
                "published_ts": dt_utc.timestamp() if dt_utc else 0.0,
            })
    except Exception as e:
        print(f"[WARN] TG {channel} 抓取失败: {e}")
    return items


def fetch_price_context() -> str:
    """Best-effort 0-cost fetch of BTC/NVDA prices, Fear & Greed index, and BTC funding rate."""
    parts = []

    # BTC: CoinGecko public endpoint
    try:
        resp = requests.get(
            "https://api.coingecko.com/api/v3/simple/price",
            params={"ids": "bitcoin", "vs_currencies": "usd", "include_24hr_change": "true"},
            headers=HEADERS,
            timeout=10,
        )
        if resp.ok:
            btc = resp.json().get("bitcoin", {})
            price = btc.get("usd")
            chg = btc.get("usd_24h_change")
            if price is not None and chg is not None:
                parts.append(f"BTC 现价约 ${price:,.0f} (24h {chg:+.2f}%)")
    except Exception:
        pass

    # NVDA: Yahoo Finance public chart endpoint (5d window + pre/post market if available)
    try:
        resp = requests.get(
            "https://query1.finance.yahoo.com/v8/finance/chart/NVDA",
            params={"range": "5d", "interval": "1d", "includePrePost": "true"},
            headers=HEADERS,
            timeout=10,
        )
        if resp.ok:
            result = (resp.json().get("chart", {}).get("result") or [None])[0]
            if result:
                meta = result.get("meta", {})
                price = meta.get("regularMarketPrice")
                prev = meta.get("chartPreviousClose")
                if price is not None and prev:
                    chg_5d = (price - prev) / prev * 100
                    nvda_str = f"NVDA 现价 ${price:,.2f} (近5日 {chg_5d:+.2f}%)"
                    for ext_key, ext_label in (("preMarketPrice", "盘前"), ("postMarketPrice", "盘后")):
                        ext_px = meta.get(ext_key)
                        if ext_px is not None and price:
                            ext_chg = (ext_px - price) / price * 100
                            nvda_str += f" · {ext_label} ${ext_px:,.2f} ({ext_chg:+.2f}%)"
                            break
                    parts.append(nvda_str)
    except Exception:
        pass

    # Nasdaq-100 Futures (NQ=F) for US tech/equity contract context
    try:
        resp = requests.get(
            "https://query1.finance.yahoo.com/v8/finance/chart/NQ=F",
            params={"range": "2d", "interval": "1d"},
            headers=HEADERS,
            timeout=10,
        )
        if resp.ok:
            result = (resp.json().get("chart", {}).get("result") or [None])[0]
            if result:
                meta = result.get("meta", {})
                price = meta.get("regularMarketPrice")
                prev = meta.get("chartPreviousClose")
                if price is not None and prev:
                    chg_nq = (price - prev) / prev * 100
                    parts.append(f"纳指100期货(NQ=F) {price:,.1f} ({chg_nq:+.2f}%)")
    except Exception:
        pass

    # Crypto Fear & Greed Index (Alternative.me)
    try:
        resp = requests.get("https://api.alternative.me/fng/?limit=1", headers=HEADERS, timeout=10)
        if resp.ok:
            fng = (resp.json().get("data") or [None])[0]
            if fng and fng.get("value"):
                parts.append(f"加密恐慌贪婪指数 {fng['value']} ({fng.get('value_classification', '')})")
    except Exception:
        pass

    # BTC Perpetual Derivatives Metrics: try Binance first, fallback to OKX if geo-blocked on US runners
    got_perp = False
    try:
        resp = requests.get(
            "https://fapi.binance.com/fapi/v1/premiumIndex",
            params={"symbol": "BTCUSDT"},
            headers=HEADERS,
            timeout=8,
        )
        if resp.ok:
            d = resp.json()
            mark = float(d.get("markPrice", 0) or 0)
            index = float(d.get("indexPrice", 0) or 0)
            funding = float(d.get("lastFundingRate", 0) or 0) * 100
            if mark > 0 and index > 0:
                basis_bps = (mark - index) / index * 10000
                parts.append(f"币安BTC永续 费率 {funding:+.4f}%/8h · 基差 {basis_bps:+.1f}bps")
                got_perp = True
    except Exception:
        pass

    if not got_perp:
        perp_bits = []
        try:
            resp = requests.get(
                "https://www.okx.com/api/v5/public/funding-rate",
                params={"instId": "BTC-USDT-SWAP"},
                headers=HEADERS,
                timeout=10,
            )
            if resp.ok:
                item = (resp.json().get("data") or [None])[0]
                if item and item.get("fundingRate"):
                    perp_bits.append(f"费率 {float(item['fundingRate']) * 100:+.4f}%/8h")
        except Exception:
            pass

        try:
            r_mark = requests.get(
                "https://www.okx.com/api/v5/public/mark-price",
                params={"instType": "SWAP", "instId": "BTC-USDT-SWAP"},
                headers=HEADERS,
                timeout=10,
            )
            r_idx = requests.get(
                "https://www.okx.com/api/v5/market/index-tickers",
                params={"instId": "BTC-USDT"},
                headers=HEADERS,
                timeout=10,
            )
            if r_mark.ok and r_idx.ok:
                mark = float(((r_mark.json().get("data") or [{}])[0]).get("markPx", 0) or 0)
                index = float(((r_idx.json().get("data") or [{}])[0]).get("idxPx", 0) or 0)
                if mark > 0 and index > 0:
                    basis_bps = (mark - index) / index * 10000
                    perp_bits.append(f"基差 {basis_bps:+.1f}bps")
        except Exception:
            pass

        try:
            r_ls = requests.get(
                "https://www.okx.com/api/v5/rubik/stat/contracts/long-short-account-ratio",
                params={"ccy": "BTC", "period": "1H"},
                headers=HEADERS,
                timeout=10,
            )
            if r_ls.ok:
                row = (r_ls.json().get("data") or [None])[0]
                if row and len(row) >= 2:
                    perp_bits.append(f"1H多空比 {float(row[1]):.2f}")
        except Exception:
            pass

        if perp_bits:
            parts.append("BTC永续(" + " · ".join(perp_bits) + ")")

    if not parts:
        return "未知（本次未获取到实时行情背景，请在评估 Priced-in 时注明信息不足并降低置信度）"
    return "；".join(parts)


def _parse_json_list(val) -> list:
    if isinstance(val, list):
        return val
    if isinstance(val, str):
        try:
            parsed = json.loads(val)
            return parsed if isinstance(parsed, list) else []
        except Exception:
            return []
    return []


def fetch_consensus_context() -> str:
    """Best-effort 0-cost fetch of macro calendar forecasts (ForexFactory) and Polymarket implied odds."""
    sections = []

    # 1. ForexFactory weekly high-impact USD macro calendar
    try:
        resp = requests.get(
            "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
            headers=HEADERS,
            timeout=12,
        )
        if resp.ok:
            events = resp.json()
            macro_lines = []
            if isinstance(events, list):
                for ev in events:
                    if ev.get("country") != "USD" or ev.get("impact") != "High":
                        continue
                    title = (ev.get("title") or "").strip()
                    forecast = (ev.get("forecast") or "").strip()
                    previous = (ev.get("previous") or "").strip()
                    date_str = (ev.get("date") or "")[:10]
                    if not title or (not forecast and not previous):
                        continue
                    macro_lines.append(
                        f"- {date_str} {title}: 预期 {forecast or '无'} / 前值 {previous or '无'}"
                    )
                    if len(macro_lines) >= 6:
                        break
            if macro_lines:
                sections.append("【本周美国高优宏观数据一致预期 (ForexFactory)】\n" + "\n".join(macro_lines))
    except Exception as e:
        print(f"[WARN] ForexFactory 宏观预期抓取失败: {e}")

    # 2. Polymarket top-volume active markets related to Fed / BTC / NVDA / AI
    try:
        resp = requests.get(
            "https://gamma-api.polymarket.com/events",
            params={"active": "true", "closed": "false", "limit": 30, "order": "volume24hr", "ascending": "false"},
            headers=HEADERS,
            timeout=12,
        )
        if resp.ok:
            pm_events = resp.json()
            pm_keywords = ("fed", "fomc", "rate", "bitcoin", "btc", "nvidia", "nvda", "anthropic", "claude", "openai")
            pm_lines = []
            if isinstance(pm_events, list):
                for ev in pm_events:
                    title = (ev.get("title") or "").strip()
                    if not title or not any(k in title.lower() for k in pm_keywords):
                        continue
                    markets = ev.get("markets") or []
                    odds = []
                    for m in markets:
                        prices = _parse_json_list(m.get("outcomePrices"))
                        outcomes = _parse_json_list(m.get("outcomes"))
                        label = (m.get("groupItemTitle") or m.get("question") or "").strip()
                        if prices and outcomes:
                            try:
                                yes_prob = float(prices[0]) * 100
                                if yes_prob >= 3.0:
                                    odds.append((yes_prob, label or outcomes[0]))
                            except (TypeError, ValueError):
                                pass
                    odds.sort(reverse=True)
                    if odds:
                        summary_odds = ", ".join(f"{lbl} {prob:.0f}%" for prob, lbl in odds[:3])
                        pm_lines.append(f"- {title}: {summary_odds}")
                    if len(pm_lines) >= 4:
                        break
            if pm_lines:
                sections.append("【预测市场实时隐含概率 (Polymarket)】\n" + "\n".join(pm_lines))
    except Exception as e:
        print(f"[WARN] Polymarket 概率抓取失败: {e}")

    if not sections:
        return "未知（本次未获取到宏观日历或预测市场预期数据；如新闻原文提及一致预期请直接引用，否则按规则处理）"
    return "\n\n".join(sections)


# ==================== 3. AI 大模型研判 ====================

SYSTEM_PROMPT_SPEC = {
    "role": "中性宏观与事件驱动型市场分析师",
    "focus_targets": [
        "比特币 (BTC) 及加密流动性/ETF/宏观利率",
        "英伟达 (NVDA) 及 AI 算力芯片/台积电/出口管制",
        "Anthropic (Claude) 及前沿 AI 模型竞争格局",
    ],
    "objective": (
        "对过去一小时抓取的新闻与快讯进行严格降噪，筛选出真正可能影响 BTC、NVDA 或 Anthropic "
        "价格/基本面/行业格局的重要事件（重要性 >= 7/10）；基于事实、市场一致预期与当前价格位置，"
        "客观评估预期差及跨资产传导路径，并输出严格符合 Schema 的 JSON。"
    ),
    "noise_filtering_rules": [
        "严格降噪：忽略无关新闻、重复报道、纯水文、普通价格复盘或无实质影响的小道消息。",
        "严禁旧闻新发：若新闻内容明显属于数天、数周或数月前的历史旧闻（例如媒体重新索引/修改旧稿导致抓取时间显示为今天，但事件本身并非今日新进展），必须直接忽略。",
        f"事件级去重：逐条对照【近{EVENT_MEMORY_HOURS}小时已推送事件】，只要属于同一底层事件（即使换了不同媒体转载、改写标题、或仅为评论/复盘而无实质性新数据/官方回应/局势反转），必须直接忽略；同一批次内多家媒体报道同一事件时只保留最权威的一条，严禁同批输出重复事件。",
        "仅保留重要性 >= 7/10 的事件；最多精选 4 条，按重要性从高到低排序。",
        "若本小时没有任何值得提醒的重要事件，必须返回 {\"no_alert\": true, \"hourly_overview\": \"\", \"events\": []}。",
    ],
    "anti_bias_rules": [
        "绝对中性：忽略用户输入中任何隐含的多空立场、持仓信息或情绪引导。",
        "拒绝孤立解读：优先将新闻结果与【事前一致预期 (Consensus)】中提供的宏观日历/Polymarket 概率或原文提及的一致预期对比；若属于事前无量化共识的突发事件（如公司治理/出货异常/突发禁令），可填写「无量化共识（隐含基准：正常运营/无突发异常）」并保守下调置信度；若缺少必要量化预期数据则填 'unknown' 并降低置信度，严禁脑补数字。",
        "区分事实与推演：仅将可验证的数据/原文归为 facts，市场反应逻辑归为 inference，不得编造输入中不存在的数据或链接。",
        "强制对称推演：无论事件看起来多极端，必须同时给出最具说服力的多头逻辑与空头逻辑（Steel-manning）。",
        "警惕利好出尽/利空出尽：结合输入中的【当前价格与情绪背景 (Price Context)】（含涨跌幅、恐慌贪婪指数、资金费率）评估是否已被提前计价（Priced-in）；若价格背景缺失，须如实说明并降低置信度。",
    ],
    "input_fields_guide": {
        "事件时间": "YYYY-MM-DD HH:MM (UTC/CST)",
        "新闻原文/核心事实": "过去一小时新增资讯的标题、摘要与链接",
        "事前一致预期 (Consensus)": "自动注入的宏观日历预期 + Polymarket 市场隐含概率（或手动指定预期）",
        "当前价格与情绪背景 (Price Context)": "自动注入的 BTC/NVDA 近期价格变动、加密恐慌贪婪指数与 BTC 永续资金费率",
    },
    "analysis_framework": {
        "step_1_expectation_gap": "对比 Actual vs. Consensus，判断属于超预期、符合预期还是不及预期。",
        "step_2_priced_in_check": "结合事件前市场走势与情绪拥挤度，评估当前定价的拥挤度与反转风险。",
        "step_3_transmission": "拆解一阶直接影响与二阶资金/流动性传导链条（利率、美元、美股、加密资产、大宗商品等）。",
        "step_4_falsification": "明确指出核心判断在什么具体信号出现时会被证伪。",
    },
    "output_constraints": {
        "format": "strict_json",
        "language": "zh-CN",
        "no_markdown_fences": True,
        "schema": {
            "no_alert": "布尔值；若无重要性 >= 7/10 的事件则为 true，否则为 false",
            "hourly_overview": "1~2 句中性客观总结本小时对 BTC / NVDA / Anthropic 的核心风向与主要矛盾（no_alert 为 true 时留空）",
            "events": [
                {
                    "target": "BTC | NVDA | Anthropic | 跨标的",
                    "importance": "整数，7 到 10",
                    "source": "原始来源名称",
                    "link": "原始新闻链接",
                    "published_at": "新闻发布时间（北京时间，直接沿用输入中的 YYYY-MM-DD HH:MM (北京时间)）",
                    "event_summary": "一句话概括核心事实（不含情绪形容词）",
                    "expectation_gap": {
                        "consensus": "事前一致预期（若有量化预期直接引用；突发事件写隐含基准；缺失则填 unknown）",
                        "actual": "实际公布结果",
                        "surprise_direction": "positive | neutral | negative | unknown",
                        "surprise_magnitude": "high | medium | low | unknown",
                        "priced_in_assessment": "评估是否已被提前计价及理由",
                    },
                    "sentiment_score": {
                        "short_term_24h": "整数，-5（极度利空）到 +5（极度利好）",
                        "medium_term_1w_1m": "整数，-5 到 +5",
                        "confidence": "0.0 到 1.0 的浮点数",
                    },
                    "transmission_chain": [
                        {
                            "asset_class": "受影响标的或大类资产（如 US10Y / DXY / BTC / NVDA / 纳指）",
                            "direction": "bullish | bearish | volatile | neutral",
                            "timeframe": "intraday | swing | structural",
                            "mechanism": "具体传导逻辑（不超过 40 字）",
                        }
                    ],
                    "bull_case": {
                        "core_thesis": "最强多头逻辑",
                        "key_catalysts": ["支撑该逻辑的后续观察点"],
                    },
                    "bear_case": {
                        "core_thesis": "最强空头逻辑",
                        "key_catalysts": ["支撑该逻辑的后续观察点"],
                    },
                    "falsification_signals": [
                        "若出现某具体价格行为或后续数据，则上述主导判断失效"
                    ],
                    "derivatives_impact": {
                        "contract_targets": "受影响的币安合约标的（如 BTCUSDT 永续 / NVDA 美股合约 / 纳指联动）",
                        "perp_bias": "偏多 | 偏空 | 双向插针 | 观望",
                        "squeeze_risk": "轧空风险 | 多杀多清算风险 | 双向洗盘 | 低",
                        "volatility_regime": "消息脉冲易插针 | 趋势延续 | 窄幅震荡",
                        "funding_and_basis_note": "结合资金费率、基差、多空拥挤度及美股盘前/盘中/盘后/周末流动性，对合约价格传导与风控的一句话研判（不超过 60 字，严禁编造具体点位）",
                    },
                    "missing_info_warning": "当前输入缺失哪些关键信息导致判断受限",
                }
            ],
        },
    },
}

SYSTEM_PROMPT = json.dumps(SYSTEM_PROMPT_SPEC, ensure_ascii=False, indent=2)


def build_user_prompt(
    items: list,
    price_context: str | None = None,
    consensus_context: str | None = None,
    recent_alerts: list | None = None,
    now: datetime | None = None,
) -> str:
    current_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    current_cst = current_utc + timedelta(hours=8)
    time_str = f"{current_utc.strftime('%Y-%m-%d %H:%M')} UTC / {current_cst.strftime('%Y-%m-%d %H:%M')} CST"

    news_lines = []
    for i, it in enumerate(items[:MAX_AI_ITEMS], 1):
        pub_part = f" | {it['published']}" if it.get("published") else ""
        news_lines.append(
            f"{i}. [{it['source']}{pub_part}] {it['title']}\n"
            f"   摘要: {it['summary']}\n"
            f"   链接: {it['link']}"
        )

    consensus = os.getenv("MARKET_CONSENSUS") or consensus_context or "未知"
    context = os.getenv("PRICE_CONTEXT") or price_context or "未知"

    recent_block = ""
    if recent_alerts:
        alert_lines = [
            f"- [{a.get('time', '')}] [{a.get('target', '')}] {a.get('summary', '')}"
            for a in recent_alerts[-MAX_RECENT_ALERTS:]
            if a.get("summary")
        ]
        if alert_lines:
            recent_block = (
                f"\n\n【近{EVENT_MEMORY_HOURS}小时已推送事件（无实质新进展请勿重复播报）】：\n"
                + "\n".join(alert_lines)
            )

    return (
        f"【事件时间】：{time_str}\n\n"
        f"【新闻原文/核心事实】：\n" + "\n\n".join(news_lines) + "\n\n"
        f"【事前一致预期 (Consensus)】：\n{consensus}\n\n"
        f"【当前价格与情绪背景 (Price Context)】：\n{context}"
        f"{recent_block}"
    )


def parse_ai_json(raw_text: str) -> dict:
    cleaned = _CODE_FENCE_RE.sub("", raw_text.strip())
    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("AI response must be a JSON object.")
    return data


def _post_with_retry(
    url: str,
    *,
    json_body: dict,
    headers: dict | None = None,
    timeout: int = 60,
    retries: int = 2,
    delay: int = 5,
) -> requests.Response:
    """POST with lightweight retry on network errors, 429, or 5xx responses."""
    last_exc = None
    for attempt in range(retries + 1):
        try:
            resp = requests.post(url, headers=headers, json=json_body, timeout=timeout)
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < retries:
                print(f"[WARN] 请求返回 HTTP {resp.status_code}，{delay}s 后重试 ({attempt + 1}/{retries})...")
                time.sleep(delay)
                continue
            resp.raise_for_status()
            return resp
        except requests.RequestException as exc:
            last_exc = exc
            if attempt < retries:
                print(f"[WARN] 请求异常 ({exc})，{delay}s 后重试 ({attempt + 1}/{retries})...")
                time.sleep(delay)
            else:
                raise
    raise last_exc


def analyze_with_ai(
    items: list,
    price_context: str | None = None,
    consensus_context: str | None = None,
    recent_alerts: list | None = None,
) -> dict:
    user_content = build_user_prompt(
        items,
        price_context=price_context,
        consensus_context=consensus_context,
        recent_alerts=recent_alerts,
    )
    provider = (os.getenv("LLM_PROVIDER") or "gemini").lower()

    if provider == "gemini":
        api_key = os.environ["GEMINI_API_KEY"]
        model = os.getenv("GEMINI_MODEL") or "gemini-2.5-flash"
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        payload = {
            "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"parts": [{"text": user_content}]}],
            "generationConfig": {
                "temperature": 0.2,
                "responseMimeType": "application/json",
            },
        }
        resp = _post_with_retry(url, json_body=payload, timeout=120)
        raw = resp.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
        return parse_ai_json(raw)

    else:
        api_key = os.environ["OPENAI_API_KEY"]
        base_url = (os.getenv("OPENAI_BASE_URL") or "https://openrouter.ai/api/v1").rstrip("/")
        model = os.getenv("OPENAI_MODEL") or "deepseek/deepseek-chat-v3-0324:free"
        reasoning_effort = (os.getenv("OPENAI_REASONING_EFFORT") or "").strip().lower()
        body = {
            "model": model,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_content},
            ],
        }
        if reasoning_effort in ("none", "low", "high", "max"):
            body["reasoning_effort"] = reasoning_effort
        resp = _post_with_retry(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json_body=body,
            timeout=180,
        )
        raw = resp.json()["choices"][0]["message"]["content"].strip()
        return parse_ai_json(raw)


# ==================== 4. 报告格式化与微信推送 (PushPlus) ====================

def _score_badge(score) -> str:
    try:
        val = int(score)
    except (TypeError, ValueError):
        return str(score)
    if val >= 2:
        return f"🟢 {val:+d}"
    if val <= -2:
        return f"🔴 {val:+d}"
    return f"🟡 {val:+d}"


def _format_confidence(conf) -> str:
    try:
        val = float(conf)
    except (TypeError, ValueError):
        return str(conf)
    if val >= 0.8:
        label = "高"
    elif val >= 0.5:
        label = "中"
    else:
        label = "低·待核实"
    return f"{val:.2f} ({label})"


def format_report_markdown(data: dict, price_context: str = "", items: list | None = None) -> str:
    published_by_link = {
        it["link"]: it["published"]
        for it in (items or [])
        if it.get("link") and it.get("published")
    }

    lines = ["### ⚡ 本小时核心风向"]
    overview = data.get("hourly_overview", "").strip()
    if overview:
        lines.append(overview)
    if price_context and not price_context.startswith("未知"):
        lines.append(f"\n> **行情背景**：{price_context}")

    for idx, ev in enumerate(data.get("events", []), 1):
        target = ev.get("target", "跨标的")
        imp = ev.get("importance", "-")
        score = ev.get("sentiment_score") or {}
        st = _score_badge(score.get("short_term_24h", 0))
        mt = _score_badge(score.get("medium_term_1w_1m", 0))
        conf = _format_confidence(score.get("confidence", "unknown"))

        lines.append("\n---")
        lines.append(f"#### {idx}. 【{target}】重要度 {imp}/10 | 24h: {st} · 中期: {mt} · 置信度: {conf}")
        lines.append(f"- **核心事实**：{ev.get('event_summary', '')}")

        gap = ev.get("expectation_gap") or {}
        lines.append(
            f"- **预期差**：预期 `{gap.get('consensus', 'unknown')}` vs 实际 `{gap.get('actual', 'unknown')}`"
            f"（方向: `{gap.get('surprise_direction', 'unknown')}` / 幅度: `{gap.get('surprise_magnitude', 'unknown')}`）"
        )
        if gap.get("priced_in_assessment"):
            lines.append(f"- **Priced-in 评估**：{gap['priced_in_assessment']}")

        chain = ev.get("transmission_chain") or []
        if chain:
            lines.append("- **跨资产传导**：")
            for node in chain[:5]:
                lines.append(
                    f"  - `{node.get('asset_class', '')}` ({node.get('direction', '')} / {node.get('timeframe', '')})：{node.get('mechanism', '')}"
                )

        bull = ev.get("bull_case") or {}
        if bull.get("core_thesis"):
            cats = "；".join(bull.get("key_catalysts") or [])
            lines.append(f"- **🟢 多头推演**：{bull['core_thesis']}" + (f"（观察点：{cats}）" if cats else ""))

        bear = ev.get("bear_case") or {}
        if bear.get("core_thesis"):
            cats = "；".join(bear.get("key_catalysts") or [])
            lines.append(f"- **🔴 空头推演**：{bear['core_thesis']}" + (f"（观察点：{cats}）" if cats else ""))

        falsify = ev.get("falsification_signals") or []
        if falsify:
            lines.append("- **⚠️ 证伪信号**：" + "；".join(str(x) for x in falsify))

        deriv = ev.get("derivatives_impact") or {}
        if deriv:
            c_targets = deriv.get("contract_targets") or target
            bias = deriv.get("perp_bias", "观望")
            squeeze = deriv.get("squeeze_risk", "低")
            vol = deriv.get("volatility_regime", "消息脉冲易插针")
            note = deriv.get("funding_and_basis_note", "")
            lines.append(
                f"- **⚡ 合约影响（{c_targets}）**：`{bias}` · 风险：`{squeeze}` · 形态：`{vol}`"
            )
            if note:
                lines.append(f"  - 合约研判：{note}")

        if ev.get("missing_info_warning"):
            lines.append(f"- **信息缺口**：{ev['missing_info_warning']}")

        link = ev.get("link", "")
        source = ev.get("source", "查看原文")
        if link:
            lines.append(f"- **来源**：[{source}]({link})")

        pub_time = published_by_link.get(link) or ev.get("published_at") or ""
        if pub_time:
            lines.append(f"- **发布时间**：{pub_time}")

    return "\n".join(lines)


def build_push_title(report_data: dict, bj_now: datetime) -> str:
    """Build a compact WeChat preview title (<= 16 chars) so it won't be truncated."""
    events = report_data.get("events") or []
    tags = []
    seen_targets = set()
    for ev in events:
        raw_t = str(ev.get("target") or "").strip()
        short_t = "Anthro" if raw_t.lower().startswith("anthro") else (raw_t[:6] or "市场")
        if short_t in seen_targets:
            continue
        seen_targets.add(short_t)
        st = (ev.get("sentiment_score") or {}).get("short_term_24h", 0)
        try:
            st_val = int(st)
        except (TypeError, ValueError):
            st_val = 0
        dot = "🟢" if st_val >= 2 else ("🔴" if st_val <= -2 else "🟡")
        tags.append(f"{dot}{short_t}({st_val:+d})")
        if len(tags) >= 2:
            break

    if not tags:
        return f"📡市场雷达 {bj_now.strftime('%H:%M')}"
    if len(tags) == 1:
        imp = events[0].get("importance", "")
        suffix = f" {imp}/10" if imp else ""
        return f"{tags[0]}{suffix}"
    return " ".join(tags)


def send_wechat_pushplus(title: str, content: str):
    token = os.environ["PUSHPLUS_TOKEN"]
    resp = _post_with_retry(
        "https://www.pushplus.plus/send",
        json_body={
            "token": token,
            "title": title,
            "content": content,
            "template": "markdown",
        },
        timeout=20,
        retries=2,
        delay=5,
    )
    res = resp.json()
    if res.get("code") != 200:
        raise RuntimeError(f"PushPlus 推送失败: {res}")
    print(f"[INFO] 微信推送成功！标题: {title}")


# ==================== 5. 主流程 ====================

def main():
    now_utc = datetime.now(timezone.utc)
    cutoff = now_utc - timedelta(hours=LOOKBACK_HOURS)
    seen_list, recent_alerts = load_state(now=now_utc)
    seen_set = set(seen_list)
    new_items = []

    for name, url in RSS_FEEDS.items():
        need_kw = not name.startswith("GNews-") and name != "NVIDIA-Blog"
        new_items.extend(fetch_rss(name, url, seen_set, check_kw=need_kw, cutoff=cutoff))

    for ch in TG_CHANNELS:
        new_items.extend(fetch_tg_channel(ch, seen_set, cutoff=cutoff))

    x_rss_base = os.getenv("X_RSS_BASE", "").rstrip("/")
    if x_rss_base:
        for handle in X_ACCOUNTS:
            new_items.extend(
                fetch_rss(f"X/@{handle}", f"{x_rss_base}/{handle}", seen_set, check_kw=False, cutoff=cutoff)
            )
    elif X_ACCOUNTS:
        x_query = "+OR+".join(f"site:x.com/{h}" for h in X_ACCOUNTS)
        x_gnews_url = (
            f"https://news.google.com/rss/search?q=({x_query})+when:{LOOKBACK_HOURS}h"
            "&hl=en-US&gl=US&ceid=US:en"
        )
        new_items.extend(
            fetch_rss("GNews-X", x_gnews_url, seen_set, check_kw=False, cutoff=cutoff, max_entries=20)
        )

    selected_items = select_balanced_items(new_items, limit=MAX_AI_ITEMS, recent_alerts=recent_alerts)
    selected_items, skipped_ids = verify_items_freshness(selected_items, now_utc, seen_set=seen_set)
    print(
        f"[INFO] 过去 {LOOKBACK_HOURS}h 内抓到 {len(new_items)} 条新增资讯，"
        f"过滤陈旧/重复链接 {len(skipped_ids)} 条，均衡去重后送入 AI {len(selected_items)} 条"
        f"（近 {EVENT_MEMORY_HOURS}h 已推事件记忆 {len(recent_alerts)} 条）"
    )
    if not selected_items:
        for sid in skipped_ids:
            if sid not in seen_set:
                seen_list.append(sid)
                seen_set.add(sid)
        save_state(seen_list, recent_alerts)
        return

    price_context = fetch_price_context()
    print(f"[INFO] 行情与情绪背景: {price_context}")

    consensus_context = fetch_consensus_context()
    print(f"[INFO] 市场一致预期:\n{consensus_context}")

    report_data = analyze_with_ai(
        selected_items,
        price_context=price_context,
        consensus_context=consensus_context,
        recent_alerts=recent_alerts,
    )
    print(f"[INFO] AI 返回结构化 JSON:\n{json.dumps(report_data, ensure_ascii=False, indent=2)[:800]}...")

    if report_data.get("no_alert") or not report_data.get("events"):
        print("[INFO] 本小时无重大影响事件，静默不推送。")
    else:
        markdown_report = format_report_markdown(report_data, price_context=price_context, items=selected_items)
        bj_now = now_utc.astimezone(BEIJING_TZ)
        push_title = build_push_title(report_data, bj_now)
        send_wechat_pushplus(push_title, markdown_report)

        title_by_link = {
            it["link"]: _clean_title(it.get("title", ""))
            for it in selected_items
            if it.get("link") and it.get("title")
        }
        bj_label = bj_now.strftime("%Y-%m-%d %H:%M (北京时间)")
        for ev in report_data.get("events", []):
            summary = (ev.get("event_summary") or "").strip()
            if summary:
                recent_alerts.append({
                    "time": bj_label,
                    "ts": now_utc.timestamp(),
                    "target": ev.get("target", ""),
                    "title": title_by_link.get(ev.get("link", ""), "")[:160],
                    "summary": summary[:160],
                })

    # 仅将实际送入 AI 研判的条目及已识别的陈旧/重复条目标记为已读，并在推送完成后再落盘
    for sid in skipped_ids:
        if sid not in seen_set:
            seen_list.append(sid)
            seen_set.add(sid)
    for it in selected_items:
        for uid in (it["id"], it.get("canonical_id", "")):
            if uid and uid not in seen_set:
                seen_list.append(uid)
                seen_set.add(uid)
    save_state(seen_list, recent_alerts)


if __name__ == "__main__":
    main()
