"""Source fetchers for Trump Truth Social, Federal Reserve, U.S. Treasury, and supplemental media."""

from __future__ import annotations

import hashlib
import html
import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any

from .models import BJT, AIAssetQuote, GlobalCommodityQuote, NewsItem, SourceStatus

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml, application/xml, text/xml, text/html;q=0.9, */*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

TAG_RE = re.compile(r"<[^>]+>")
WHITESPACE_RE = re.compile(r"\s+")


def strip_html(raw: str) -> str:
    """Convert an HTML fragment into clean single-spaced plain text."""
    if not raw:
        return ""
    text = re.sub(r"<!--.*?-->", " ", raw, flags=re.S)
    text = re.sub(r"<(br|p|div|li|tr)[^>]*>", "\n", text, flags=re.I)
    text = TAG_RE.sub(" ", text)
    text = html.unescape(text)
    lines = [WHITESPACE_RE.sub(" ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line).strip()


def make_item_id(category: str, url: str, title: str, published_at: datetime) -> str:
    """Generate a deterministic short ID for deduplication."""
    key = f"{category}|{url.strip().lower()}|{title.strip().lower()[:120]}|{published_at.strftime('%Y%m%d%H')}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


TZ_ABBREV_OFFSETS = {
    "EST": "-0500",
    "EDT": "-0400",
    "CST": "-0600",
    "CDT": "-0500",
    "MST": "-0700",
    "MDT": "-0600",
    "PST": "-0800",
    "PDT": "-0700",
}


def parse_datetime_utc(raw: str | None) -> datetime | None:
    """Parse RFC-2822 or ISO-8601 timestamp into timezone-aware UTC datetime."""
    if not raw:
        return None
    text = WHITESPACE_RE.sub(" ", raw.strip())
    if not text:
        return None
    # Normalize US timezone abbreviations (e.g. EIA RSS "Wed, 9 Dec 2026 09:00:00 EST")
    for abbr, offset in TZ_ABBREV_OFFSETS.items():
        if text.endswith(f" {abbr}"):
            text = text[: -(len(abbr) + 1)] + f" {offset}"
            break
    # Try ISO-8601 first
    try:
        iso = text[:-1] + "+00:00" if text.endswith("Z") else text
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        pass
    # Try RFC-2822 (RSS pubDate)
    try:
        dt = parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def http_get_text(url: str, timeout: int = 20, retries: int = 2) -> str:
    """Fetch a URL as UTF-8 text (stripping UTF-8 BOM if present) with light retry."""
    last_exc: Exception | None = None
    for attempt in range(retries):
        req = urllib.request.Request(url, headers=DEFAULT_HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw_bytes = resp.read()
                return raw_bytes.decode("utf-8-sig", errors="replace")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            if attempt < retries - 1:
                time.sleep(1.5 * (attempt + 1))
    assert last_exc is not None
    raise last_exc


def _child_text(elem: ET.Element, local_names: tuple[str, ...]) -> str:
    """Return text of the first child matching any local tag name (ignoring namespace)."""
    for child in elem:
        tag = child.tag.split("}", 1)[-1] if "}" in child.tag else child.tag
        if tag in local_names and child.text:
            return child.text.strip()
    return ""


def parse_rss_items(
    xml_text: str,
    *,
    category: str,
    source_name: str,
    is_official: bool,
    is_trump_truth: bool = False,
    include_retruths: bool = False,
    exclude_title_keywords: list[str] | None = None,
    include_keywords: list[str] | None = None,
) -> list[NewsItem]:
    """Parse RSS 2.0 / Atom XML feed into normalized NewsItem records."""
    cleaned_xml = xml_text.lstrip("\ufeff").strip()
    cleaned_xml = re.sub(
        r'(<\?xml[^>]+encoding=["\'])[^"\']+(["\'])',
        r"\1UTF-8\2",
        cleaned_xml,
        count=1,
        flags=re.I,
    )
    root = ET.fromstring(cleaned_xml)

    # Collect <item> (RSS) or <entry> (Atom)
    raw_entries = root.findall("./channel/item")
    if not raw_entries:
        raw_entries = [
            el for el in root.iter() if (el.tag.split("}", 1)[-1] in ("item", "entry"))
        ]

    excluded = [kw.lower() for kw in (exclude_title_keywords or [])]
    included = [kw.lower() for kw in (include_keywords or [])]
    items: list[NewsItem] = []

    for entry in raw_entries:
        if is_trump_truth:
            post_type = _child_text(entry, ("postType",)).lower()
            removed = _child_text(entry, ("removed",)).lower()
            if removed == "true":
                continue
            if not include_retruths and post_type in ("retruth", "repost"):
                continue
        else:
            post_type = ""

        title = strip_html(_child_text(entry, ("title",)))
        link = _child_text(entry, ("link",))
        if not link:
            # Atom <link href="..."/>
            for child in entry:
                tag = child.tag.split("}", 1)[-1]
                if tag == "link" and child.attrib.get("href"):
                    link = child.attrib["href"].strip()
                    break

        if is_trump_truth:
            original_url = _child_text(entry, ("originalUrl",))
            if original_url:
                link = original_url

        pub_raw = _child_text(entry, ("pubDate", "published", "updated", "date"))
        published_at = parse_datetime_utc(pub_raw)
        if published_at is None:
            continue

        desc_raw = _child_text(entry, ("encoded", "description", "summary", "content"))
        summary = strip_html(desc_raw)
        author = _child_text(entry, ("creator", "author"))

        # Clean up Google News title suffix ("Headline - Publisher")
        item_source = source_name
        if not is_official and " - " in title:
            parts = title.rsplit(" - ", 1)
            if 2 <= len(parts[1]) <= 60:
                title, publisher = parts[0].strip(), parts[1].strip()
                item_source = f"{publisher} (via Google News)"

        if not title and summary:
            title = summary[:140] + ("..." if len(summary) > 140 else "")
        if not title or not link:
            continue

        title_lower = title.lower()
        if excluded and any(kw in title_lower for kw in excluded):
            continue
        if included:
            combined_lower = f"{title_lower} {summary.lower()}"
            if not any(kw in combined_lower for kw in included):
                continue

        # For Truth Social posts, truncate full-text titles cleanly while keeping full text in summary
        if is_trump_truth:
            if not author:
                author = "Donald J. Trump"
            if len(title) > 120:
                title = title[:117].rstrip() + "..."

        item_id = make_item_id(category, link, title, published_at)
        items.append(
            NewsItem(
                item_id=item_id,
                category=category,
                title=title,
                url=link,
                published_at=published_at,
                source_name=item_source,
                is_official=is_official,
                summary=summary,
                author=author,
                post_type=post_type,
            )
        )

    return items


class _TreasuryListParser(HTMLParser):
    """Parse release blocks on home.treasury.gov/news/press-releases* pages."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.records: list[dict[str, str]] = []
        self._current_datetime: str = ""
        self._in_headline_h3: bool = False
        self._in_headline_a: bool = False
        self._current_href: str = ""
        self._title_chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if tag == "time" and attr_map.get("datetime"):
            self._current_datetime = attr_map["datetime"].strip()
        elif tag == "h3" and "featured-stories__headline" in attr_map.get("class", ""):
            self._in_headline_h3 = True
        elif tag == "a" and self._in_headline_h3:
            href = attr_map.get("href", "").strip()
            if "/news/press-releases/" in href:
                self._in_headline_a = True
                self._current_href = href
                self._title_chunks = []

    def handle_data(self, data: str) -> None:
        if self._in_headline_a:
            self._title_chunks.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._in_headline_a:
            title = WHITESPACE_RE.sub(" ", "".join(self._title_chunks)).strip()
            if title and self._current_href and self._current_datetime:
                self.records.append(
                    {
                        "title": title,
                        "href": self._current_href,
                        "datetime": self._current_datetime,
                    }
                )
            self._in_headline_a = False
            self._current_href = ""
            self._title_chunks = []
        elif tag == "h3" and self._in_headline_h3:
            self._in_headline_h3 = False


def parse_treasury_html(
    html_text: str,
    *,
    source_name: str,
    base_url: str = "https://home.treasury.gov",
) -> list[NewsItem]:
    """Parse U.S. Treasury press releases / statements HTML listing page."""
    parser = _TreasuryListParser()
    parser.feed(html_text)
    items: list[NewsItem] = []

    for rec in parser.records:
        published_at = parse_datetime_utc(rec["datetime"])
        if published_at is None:
            continue
        url = urllib.parse.urljoin(base_url, rec["href"])
        title = rec["title"]
        item_id = make_item_id("treasury", url, title, published_at)
        items.append(
            NewsItem(
                item_id=item_id,
                category="treasury",
                title=title,
                url=url,
                published_at=published_at,
                source_name=source_name,
                is_official=True,
                summary="",
                author="U.S. Department of the Treasury",
            )
        )
    return items


def extract_article_excerpt(html_text: str, *, site: str, max_chars: int = 1500) -> str:
    """Extract clean opening paragraphs from an official Fed or Treasury article page."""
    if site == "fed":
        idx = html_text.find('id="article"')
        if idx == -1:
            idx = html_text.find("id=article")
        snippet = html_text[idx : idx + 20000] if idx != -1 else html_text[:20000]
    elif site == "treasury":
        idx = html_text.find("field--name-field-news-body")
        snippet = html_text[idx : idx + 20000] if idx != -1 else html_text[:20000]
    else:
        snippet = html_text[:16000]

    paragraphs = re.findall(r"<p[^>]*>(.*?)</p>", snippet, flags=re.S | re.I)
    collected: list[str] = []
    total_len = 0
    for raw_p in paragraphs:
        text = strip_html(raw_p)
        if len(text) < 35:
            continue
        lower = text.lower()
        if any(
            skip in lower
            for skip in (
                "for immediate release",
                "for release at",
                "return to top",
                "last update:",
                "media inquiries",
                "subscribe to press releases",
            )
        ):
            continue
        collected.append(text)
        total_len += len(text) + 1
        if total_len >= max_chars:
            break

    joined = "\n".join(collected)
    if len(joined) > max_chars:
        joined = joined[: max_chars - 3].rstrip() + "..."
    return joined


def enrich_official_excerpts(
    items: list[NewsItem],
    *,
    max_chars: int = 1500,
    timeout: int = 15,
    max_fetches: int = 10,
) -> None:
    """Fetch article body excerpts for recent official Fed & Treasury items in-place."""
    fetched = 0
    for item in items:
        if fetched >= max_fetches:
            break
        if not item.is_official:
            continue
        if item.category not in ("fed", "treasury"):
            continue
        if len(item.summary) >= 240:
            continue
        try:
            page_html = http_get_text(item.url, timeout=timeout, retries=1)
            excerpt = extract_article_excerpt(
                page_html, site=item.category, max_chars=max_chars
            )
            if excerpt:
                item.summary = excerpt
            fetched += 1
        except Exception:
            # Keep original RSS description / title if detail fetch fails
            continue


def adjust_gnews_window_url(url: str, lookback_hours: int) -> str:
    """Scale Google News RSS `when:1d` parameter automatically when lookback_hours exceeds 24h."""
    if "news.google.com/rss" not in url or lookback_hours <= 24:
        return url
    days = max(2, math.ceil(lookback_hours / 24))
    return re.sub(r"when:\d+d", f"when:{days}d", url)


def fetch_all_sources(
    config: dict[str, Any], *, lookback_hours: int = 24
) -> tuple[list[NewsItem], list[SourceStatus]]:
    """Fetch raw items across all configured Trump, Fed, and Treasury sources."""
    timeout = int(config.get("request_timeout_seconds", 20))
    sources_cfg = config.get("sources", {})
    all_items: list[NewsItem] = []
    statuses: list[SourceStatus] = []

    # 1. Trump sources
    trump_cfg = sources_cfg.get("trump", {})
    truth_cfg = trump_cfg.get("truth_social_rss", {})
    if truth_cfg.get("enabled"):
        name = truth_cfg["name"]
        url = truth_cfg["url"]
        try:
            xml_text = http_get_text(url, timeout=timeout)
            items = parse_rss_items(
                xml_text,
                category="trump",
                source_name=name,
                is_official=True,
                is_trump_truth=True,
                include_retruths=bool(truth_cfg.get("include_retruths", False)),
            )
            all_items.extend(items)
            statuses.append(SourceStatus("trump", name, url, True, len(items)))
        except Exception as exc:
            statuses.append(SourceStatus("trump", name, url, False, 0, str(exc)))

    for sup in trump_cfg.get("supplemental_rss", []):
        if not sup.get("enabled"):
            continue
        name, url = sup["name"], adjust_gnews_window_url(sup["url"], lookback_hours)
        try:
            xml_text = http_get_text(url, timeout=timeout)
            items = parse_rss_items(
                xml_text,
                category="trump",
                source_name=name,
                is_official=False,
            )
            all_items.extend(items)
            statuses.append(SourceStatus("trump", name, url, True, len(items)))
        except Exception as exc:
            statuses.append(SourceStatus("trump", name, url, False, 0, str(exc)))

    # 2. Federal Reserve sources
    fed_cfg = sources_cfg.get("fed", {})
    for feed in fed_cfg.get("official_rss", []):
        if not feed.get("enabled"):
            continue
        name, url = feed["name"], feed["url"]
        try:
            xml_text = http_get_text(url, timeout=timeout)
            items = parse_rss_items(
                xml_text,
                category="fed",
                source_name=name,
                is_official=True,
                exclude_title_keywords=feed.get("exclude_title_keywords"),
            )
            all_items.extend(items)
            statuses.append(SourceStatus("fed", name, url, True, len(items)))
        except Exception as exc:
            statuses.append(SourceStatus("fed", name, url, False, 0, str(exc)))

    for sup in fed_cfg.get("supplemental_rss", []):
        if not sup.get("enabled"):
            continue
        name, url = sup["name"], adjust_gnews_window_url(sup["url"], lookback_hours)
        try:
            xml_text = http_get_text(url, timeout=timeout)
            items = parse_rss_items(
                xml_text,
                category="fed",
                source_name=name,
                is_official=False,
            )
            all_items.extend(items)
            statuses.append(SourceStatus("fed", name, url, True, len(items)))
        except Exception as exc:
            statuses.append(SourceStatus("fed", name, url, False, 0, str(exc)))

    # 3. U.S. Treasury sources
    treasury_cfg = sources_cfg.get("treasury", {})
    for page in treasury_cfg.get("official_pages", []):
        if not page.get("enabled"):
            continue
        name, url = page["name"], page["url"]
        try:
            html_text = http_get_text(url, timeout=timeout)
            items = parse_treasury_html(html_text, source_name=name)
            all_items.extend(items)
            statuses.append(SourceStatus("treasury", name, url, True, len(items)))
        except Exception as exc:
            statuses.append(SourceStatus("treasury", name, url, False, 0, str(exc)))

    for sup in treasury_cfg.get("supplemental_rss", []):
        if not sup.get("enabled"):
            continue
        name, url = sup["name"], adjust_gnews_window_url(sup["url"], lookback_hours)
        try:
            xml_text = http_get_text(url, timeout=timeout)
            items = parse_rss_items(
                xml_text,
                category="treasury",
                source_name=name,
                is_official=False,
            )
            all_items.extend(items)
            statuses.append(SourceStatus("treasury", name, url, True, len(items)))
        except Exception as exc:
            statuses.append(SourceStatus("treasury", name, url, False, 0, str(exc)))

    # 4. Middle East geopolitics sources
    me_cfg = sources_cfg.get("middle_east", {})
    for feed in me_cfg.get("official_rss", []):
        if not feed.get("enabled"):
            continue
        name, url = feed["name"], feed["url"]
        try:
            xml_text = http_get_text(url, timeout=timeout)
            items = parse_rss_items(
                xml_text,
                category="middle_east",
                source_name=name,
                is_official=True,
                exclude_title_keywords=feed.get("exclude_title_keywords"),
                include_keywords=feed.get("include_keywords"),
            )
            all_items.extend(items)
            statuses.append(SourceStatus("middle_east", name, url, True, len(items)))
        except Exception as exc:
            statuses.append(SourceStatus("middle_east", name, url, False, 0, str(exc)))

    for sup in me_cfg.get("supplemental_rss", []):
        if not sup.get("enabled"):
            continue
        name, url = sup["name"], adjust_gnews_window_url(sup["url"], lookback_hours)
        try:
            xml_text = http_get_text(url, timeout=timeout)
            items = parse_rss_items(
                xml_text,
                category="middle_east",
                source_name=name,
                is_official=False,
            )
            all_items.extend(items)
            statuses.append(SourceStatus("middle_east", name, url, True, len(items)))
        except Exception as exc:
            statuses.append(SourceStatus("middle_east", name, url, False, 0, str(exc)))

    return all_items, statuses


def _fetch_single_yahoo_quote(ticker_cfg: dict[str, str], timeout: int = 15) -> AIAssetQuote | None:
    sym = ticker_cfg["symbol"]
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?range=2mo&interval=1d"
    raw = http_get_text(url, timeout=timeout, retries=2)
    payload = json.loads(raw)
    result = payload["chart"]["result"][0]
    timestamps = result.get("timestamp") or []
    closes_raw = result["indicators"]["quote"][0].get("close") or []
    paired = [
        (ts, float(c))
        for ts, c in zip(timestamps, closes_raw)
        if c is not None and float(c) > 0
    ]
    if len(paired) < 2:
        return None
    last_ts, last_c = paired[-1]
    prev_c = paired[-2][1]
    c5 = paired[-6][1] if len(paired) >= 6 else paired[0][1]
    c20 = paired[-21][1] if len(paired) >= 21 else paired[0][1]
    trade_date = (
        datetime.fromtimestamp(last_ts, tz=timezone.utc)
        .astimezone(BJT)
        .strftime("%Y-%m-%d")
    )
    return AIAssetQuote(
        symbol=sym,
        name=ticker_cfg["name"],
        group=ticker_cfg["group"],
        trade_date=trade_date,
        close=round(last_c, 2),
        chg_1d_pct=(last_c - prev_c) / prev_c * 100.0,
        chg_5d_pct=(last_c - c5) / c5 * 100.0,
        chg_20d_pct=(last_c - c20) / c20 * 100.0,
    )


def fetch_ai_assets_and_catalysts(
    config: dict[str, Any],
    *,
    window_start: datetime,
    window_end: datetime,
) -> tuple[list[AIAssetQuote], list[NewsItem], list[SourceStatus]]:
    """Fetch overnight AI asset price performance (Yahoo Finance) and brief catalyst headlines."""
    ai_cfg = config.get("ai_assets") or {}
    if not ai_cfg.get("enabled", False):
        return [], [], []

    timeout = int(config.get("request_timeout_seconds", 20))
    tickers = ai_cfg.get("tickers") or []
    quotes_by_sym: dict[str, AIAssetQuote] = {}
    statuses: list[SourceStatus] = []

    if tickers:
        ok_cnt = 0
        errs: list[str] = []
        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = {
                pool.submit(_fetch_single_yahoo_quote, t, timeout): t for t in tickers
            }
            for fut in as_completed(futs):
                t = futs[fut]
                try:
                    q = fut.result()
                    if q is not None:
                        quotes_by_sym[t["symbol"]] = q
                        ok_cnt += 1
                    else:
                        errs.append(f"{t['symbol']}: 空数据")
                except Exception as exc:
                    errs.append(f"{t['symbol']}: {type(exc).__name__}")

        statuses.append(
            SourceStatus(
                category="ai_assets",
                source_name="Yahoo Finance (AI 核心资产行情)",
                url="https://query1.finance.yahoo.com",
                ok=ok_cnt > 0,
                fetched_count=ok_cnt,
                error="; ".join(errs[:3]),
            )
        )

    ordered_quotes = [
        quotes_by_sym[t["symbol"]] for t in tickers if t["symbol"] in quotes_by_sym
    ]

    catalysts: list[NewsItem] = []
    lookback_hours = max(1, int(round((window_end - window_start).total_seconds() / 3600)))
    for feed in ai_cfg.get("catalyst_rss") or []:
        if not feed.get("enabled"):
            continue
        name, url = feed["name"], adjust_gnews_window_url(feed["url"], lookback_hours)
        try:
            xml_text = http_get_text(url, timeout=timeout)
            items = parse_rss_items(
                xml_text,
                category="ai_catalyst",
                source_name=name,
                is_official=False,
            )
            recent = [
                it
                for it in items
                if window_start <= it.published_at <= window_end
            ]
            recent.sort(key=lambda x: -x.published_at.timestamp())
            catalysts.extend(recent[:8])
            statuses.append(SourceStatus("ai_assets", name, url, True, len(recent)))
        except Exception as exc:
            statuses.append(SourceStatus("ai_assets", name, url, False, 0, str(exc)))

    return ordered_quotes, catalysts[:8], statuses


def _fetch_single_global_commodity(
    ticker_cfg: dict[str, str], timeout: int = 15
) -> GlobalCommodityQuote | None:
    sym = ticker_cfg["symbol"]
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?range=3mo&interval=1d"
    raw = http_get_text(url, timeout=timeout, retries=2)
    payload = json.loads(raw)
    result = payload["chart"]["result"][0]
    timestamps = result.get("timestamp") or []
    quote = result["indicators"]["quote"][0]
    closes_raw = quote.get("close") or []
    highs_raw = quote.get("high") or []
    lows_raw = quote.get("low") or []

    bars: list[tuple[int, float, float, float]] = []
    for ts, h, l, c in zip(timestamps, highs_raw, lows_raw, closes_raw):
        if c is None or float(c) <= 0:
            continue
        cf = float(c)
        hf = float(h) if (h is not None and float(h) > 0) else cf
        lf = float(l) if (l is not None and float(l) > 0) else cf
        bars.append((ts, hf, lf, cf))

    if len(bars) < 2:
        return None

    closes = [b[3] for b in bars]
    last_ts, _, _, last_c = bars[-1]
    prev_c = closes[-2]
    c5 = closes[-6] if len(closes) >= 6 else closes[0]
    c20 = closes[-21] if len(closes) >= 21 else closes[0]

    chg_1d = (last_c - prev_c) / prev_c * 100.0
    chg_5d = (last_c - c5) / c5 * 100.0
    chg_20d = (last_c - c20) / c20 * 100.0

    win20 = bars[-20:]
    ma20 = sum(b[3] for b in win20) / len(win20)
    dist_ma20 = (last_c - ma20) / ma20 * 100.0 if ma20 > 0 else 0.0
    high_20 = max(b[1] for b in win20)
    low_20 = min(b[2] for b in win20)
    pos_20 = (last_c - low_20) / (high_20 - low_20) * 100.0 if high_20 > low_20 else 50.0

    # Exception-only lightweight technical trigger for pre-market scan
    alerts: list[str] = []
    if len(bars) >= 21:
        prev_high_20 = max(b[1] for b in bars[-21:-1])
        prev_low_20 = min(b[2] for b in bars[-21:-1])
        prev_ma20 = sum(b[3] for b in bars[-21:-1]) / 20.0
        if last_c >= prev_high_20:
            alerts.append("突破20日新高")
        elif last_c <= prev_low_20:
            alerts.append("跌破20日新低")
        elif prev_c <= prev_ma20 and last_c > ma20:
            alerts.append("上穿MA20")
        elif prev_c >= prev_ma20 and last_c < ma20:
            alerts.append("跌破MA20")

    if chg_1d >= 2.5:
        alerts.append("显著大涨")
    elif chg_1d <= -2.5:
        alerts.append("显著大跌")

    tech_alert = "·".join(alerts) if alerts else ("MA20上方运行" if last_c >= ma20 else "MA20下方运行")
    trade_date = (
        datetime.fromtimestamp(last_ts, tz=timezone.utc)
        .astimezone(BJT)
        .strftime("%Y-%m-%d")
    )
    return GlobalCommodityQuote(
        symbol=sym,
        name=ticker_cfg["name"],
        group=ticker_cfg["group"],
        domestic_map=ticker_cfg.get("domestic_map", ""),
        trade_date=trade_date,
        close=round(last_c, 2),
        chg_1d_pct=chg_1d,
        chg_5d_pct=chg_5d,
        chg_20d_pct=chg_20d,
        dist_ma20_pct=dist_ma20,
        pos_20d_pct=pos_20,
        tech_alert=tech_alert,
    )


def fetch_global_commodities_and_catalysts(
    config: dict[str, Any],
    *,
    window_start: datetime,
    window_end: datetime,
) -> tuple[list[GlobalCommodityQuote], list[NewsItem], list[SourceStatus]]:
    """Fetch overnight global benchmark commodity quotes + official/wire catalysts."""
    gc_cfg = config.get("global_commodities") or {}
    if not gc_cfg.get("enabled", False):
        return [], [], []

    timeout = int(config.get("request_timeout_seconds", 20))
    tickers = gc_cfg.get("tickers") or []
    quotes_by_sym: dict[str, GlobalCommodityQuote] = {}
    statuses: list[SourceStatus] = []

    if tickers:
        ok_cnt = 0
        errs: list[str] = []
        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = {
                pool.submit(_fetch_single_global_commodity, t, timeout): t
                for t in tickers
            }
            for fut in as_completed(futs):
                t = futs[fut]
                try:
                    q = fut.result()
                    if q is not None:
                        quotes_by_sym[t["symbol"]] = q
                        ok_cnt += 1
                    else:
                        errs.append(f"{t['symbol']}: 空数据")
                except Exception as exc:
                    errs.append(f"{t['symbol']}: {type(exc).__name__}")

        statuses.append(
            SourceStatus(
                category="global_commodities",
                source_name="Yahoo Finance (海外重点大宗商品行情)",
                url="https://query1.finance.yahoo.com",
                ok=ok_cnt > 0,
                fetched_count=ok_cnt,
                error="; ".join(errs[:3]),
            )
        )

    ordered_quotes = [
        quotes_by_sym[t["symbol"]] for t in tickers if t["symbol"] in quotes_by_sym
    ]

    catalysts: list[NewsItem] = []
    lookback_hours = max(1, int(round((window_end - window_start).total_seconds() / 3600)))
    for feed in gc_cfg.get("catalyst_rss") or []:
        if not feed.get("enabled"):
            continue
        name = feed["name"]
        url = adjust_gnews_window_url(feed["url"], lookback_hours)
        is_off = bool(feed.get("is_official", False))
        try:
            xml_text = http_get_text(url, timeout=timeout)
            items = parse_rss_items(
                xml_text,
                category="global_commodity_catalyst",
                source_name=name,
                is_official=is_off,
            )
            recent = [
                it for it in items if window_start <= it.published_at <= window_end
            ]
            recent.sort(key=lambda x: -x.published_at.timestamp())
            catalysts.extend(recent[:6])
            statuses.append(SourceStatus("global_commodities", name, url, True, len(recent)))
        except Exception as exc:
            statuses.append(SourceStatus("global_commodities", name, url, False, 0, str(exc)))

    # Prioritize official EIA/Mining wires first, then newest
    catalysts.sort(key=lambda x: (not x.is_official, -x.published_at.timestamp()))
    return ordered_quotes, catalysts[:14], statuses
