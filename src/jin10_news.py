"""Jin10 flash news fetcher (primary) and Eastmoney 7x24 commodity flash fetcher (backup), with commodity keyword matching."""

from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .fetchers import (
    adjust_gnews_window_url,
    http_get_text,
    parse_rss_items,
    strip_html,
)
from .models import BJT
from .processor import is_near_duplicate

JIN10_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "x-app-id": "bVBF4FyRTn5NJF5n",
    "x-version": "1.0.0",
}

EASTMONEY_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
}

# Short ASCII tickers that need word-boundary matching to avoid false positives (e.g. "PX", "PP", "TC")
ASCII_BOUNDARY_CACHE: dict[str, re.Pattern[str]] = {}

MACRO_COMMODITY_KEYWORDS = (
    "期货",
    "大宗商品",
    "上期所",
    "大商所",
    "郑商所",
    "广期所",
    "能源中心",
    "仓单",
    "持仓",
    "库存",
    "开工率",
    "美联储",
    "央行",
    "关税",
    "制裁",
    "OPEC",
    "EIA",
    "USDA",
    "MPOB",
    "PMI",
    "社融",
    "CPI",
    "PPI",
    "发改委",
    "工信部",
    "港口",
    "限产",
    "检修",
)


@dataclass
class FlashNewsItem:
    news_id: str
    time_bjt: datetime
    source: str  # e.g. "国内交易所/部委官方定向" | "EIA Press Releases" | "金十数据" | "东方财富商品快讯"
    content: str
    important: bool = False
    source_tier: str = "财经快讯"  # "官方/交易所" | "国际官方" | "行业权威" | "财经权威" | "财经快讯"
    url: str = ""
    matched_symbols: list[str] = field(default_factory=list)
    matched_sectors: list[str] = field(default_factory=list)

    @property
    def time_str(self) -> str:
        return self.time_bjt.strftime("%m-%d %H:%M")

    def to_prompt_dict(self) -> dict[str, Any]:
        return {
            "time": self.time_str,
            "source": self.source,
            "source_tier": self.source_tier,
            "important": self.important,
            "symbols": self.matched_symbols,
            "sectors": self.matched_sectors,
            "content": self.content[:260],
        }


def _parse_bjt_time(raw: str) -> datetime | None:
    text = (raw or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=BJT)
        except ValueError:
            continue
    return None


def _keyword_in_text(keyword: str, text: str) -> bool:
    if keyword.isascii() and len(keyword) <= 4:
        pat = ASCII_BOUNDARY_CACHE.get(keyword)
        if pat is None:
            pat = re.compile(rf"(?<![A-Za-z0-9]){re.escape(keyword)}(?![A-Za-z0-9])", re.I)
            ASCII_BOUNDARY_CACHE[keyword] = pat
        return bool(pat.search(text))
    return keyword.lower() in text.lower()


def _format_jin10_item(raw: dict[str, Any]) -> str:
    """Extract clean Chinese text from Jin10 type=0 flash or type=1 macro data card."""
    data = raw.get("data") or {}
    item_type = raw.get("type", 0)
    if item_type == 1:
        # Economic data release card
        country = str(data.get("country") or "").strip()
        name = str(data.get("name") or "").strip()
        actual = data.get("actual")
        consensus = data.get("consensus")
        previous = data.get("previous")
        unit = str(data.get("unit") or "").strip()
        if not name or actual is None:
            return ""
        parts = [f"【经济数据】{country}{name} 公布值 {actual}{unit}"]
        if consensus not in (None, ""):
            parts.append(f"预期 {consensus}{unit}")
        if previous not in (None, ""):
            parts.append(f"前值 {previous}{unit}")
        return "，".join(parts)

    content = strip_html(str(data.get("content") or ""))
    title = strip_html(str(data.get("title") or ""))
    if title and title not in content:
        content = f"【{title}】{content}" if content else title
    return content.replace("\n", " ").strip()


def fetch_jin10_flashes(
    *,
    window_start_bjt: datetime,
    window_end_bjt: datetime,
    max_pages: int = 25,
    timeout: int = 12,
) -> tuple[list[FlashNewsItem], str]:
    """Paginate Jin10 flash API backward across the lookback window."""
    items: list[FlashNewsItem] = []
    seen_ids: set[str] = set()
    max_time_cursor: str | None = None

    # If window_end is in the past (e.g. historical testing), anchor max_time to window_end
    now_bjt = datetime.now(BJT)
    if (now_bjt - window_end_bjt).total_seconds() > 600:
        max_time_cursor = window_end_bjt.strftime("%Y-%m-%d %H:%M:%S")

    try:
        for page in range(max_pages):
            url = "https://flash-api.jin10.com/get_flash_list?channel=-8200&vip=1"
            if max_time_cursor:
                url += "&max_time=" + urllib.parse.quote(max_time_cursor)
            req = urllib.request.Request(url, headers=JIN10_HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            batch = payload.get("data") or []
            if not batch:
                break

            oldest_dt: datetime | None = None
            new_in_page = 0
            for raw in batch:
                nid = str(raw.get("id") or "")
                if not nid or nid in seen_ids:
                    continue
                seen_ids.add(nid)
                dt = _parse_bjt_time(str(raw.get("time") or ""))
                if dt is None:
                    continue
                if oldest_dt is None or dt < oldest_dt:
                    oldest_dt = dt
                if dt > window_end_bjt or dt < window_start_bjt:
                    continue
                text = _format_jin10_item(raw)
                if len(text) < 10:
                    continue
                items.append(
                    FlashNewsItem(
                        news_id=f"j10_{nid}",
                        time_bjt=dt,
                        source="金十数据",
                        content=text,
                        important=bool(raw.get("important")),
                    )
                )
                new_in_page += 1

            if oldest_dt is None or oldest_dt < window_start_bjt:
                break
            next_cursor = oldest_dt.strftime("%Y-%m-%d %H:%M:%S")
            if next_cursor == max_time_cursor and new_in_page == 0:
                break
            max_time_cursor = next_cursor
            if page < max_pages - 1:
                time.sleep(0.2)

        return items, f"OK（抓取 {len(items)} 条原始快讯）"
    except Exception as exc:
        return items, f"FAIL（{type(exc).__name__}: {exc}）"


def fetch_eastmoney_commodity_flashes(
    *,
    window_start_bjt: datetime,
    window_end_bjt: datetime,
    page_size: int = 50,
    max_pages: int = 2,
    timeout: int = 12,
) -> tuple[list[FlashNewsItem], str]:
    """Fetch Eastmoney 7x24 commodity flash column (fastColumn=106) as high-reliability supplement."""
    items: list[FlashNewsItem] = []
    seen_ids: set[str] = set()
    sort_end = ""
    try:
        for _ in range(max_pages):
            url = (
                "https://np-weblist.eastmoney.com/comm/web/getFastNewsList"
                f"?client=web&biz=web_724&fastColumn=106&sortEnd={urllib.parse.quote(sort_end)}"
                f"&pageSize={page_size}&req_trace=1"
            )
            req = urllib.request.Request(url, headers=EASTMONEY_HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            data = payload.get("data") or {}
            batch = data.get("fastNewsList") or []
            if not batch:
                break

            oldest_dt: datetime | None = None
            for raw in batch:
                code = str(raw.get("code") or "")
                if not code or code in seen_ids:
                    continue
                seen_ids.add(code)
                dt = _parse_bjt_time(str(raw.get("showTime") or ""))
                if dt is None:
                    continue
                if oldest_dt is None or dt < oldest_dt:
                    oldest_dt = dt
                if dt > window_end_bjt or dt < window_start_bjt:
                    continue
                title = strip_html(str(raw.get("title") or ""))
                summary = strip_html(str(raw.get("summary") or ""))
                content = summary if (summary and len(summary) >= len(title)) else title
                if title and title not in content:
                    content = f"【{title}】{content}"
                content = content.replace("\n", " ").strip()
                if len(content) < 10:
                    continue
                items.append(
                    FlashNewsItem(
                        news_id=f"em_{code}",
                        time_bjt=dt,
                        source="东方财富商品快讯",
                        content=content,
                        important=False,
                    )
                )

            sort_end = str(data.get("sortEnd") or "")
            if not sort_end or (oldest_dt is not None and oldest_dt < window_start_bjt):
                break
        return items, f"OK（抓取 {len(items)} 条商品快讯）"
    except Exception as exc:
        return items, f"FAIL（{type(exc).__name__}: {exc}）"


def fetch_official_and_authoritative_news(
    *,
    config: dict[str, Any],
    window_start_bjt: datetime,
    window_end_bjt: datetime,
) -> tuple[list[FlashNewsItem], list[str]]:
    """Fetch official exchange/agency RSS (EIA/Mining/OilPrice/CN exchanges) & Sina futures roll."""
    src_cfg = config.get("official_news_sources") or {}
    timeout = int(config.get("request_timeout_seconds", 15))
    lookback_hours = max(
        1, int(round((window_end_bjt - window_start_bjt).total_seconds() / 3600))
    )
    items: list[FlashNewsItem] = []
    notes: list[str] = []

    # 1. Sina Futures Roll API
    sina_cfg = src_cfg.get("sina_futures_roll") or {}
    if sina_cfg.get("enabled"):
        name = sina_cfg["name"]
        tier = sina_cfg.get("source_tier", "财经权威")
        try:
            raw_txt = http_get_text(sina_cfg["url"], timeout=timeout, retries=2)
            arr = (json.loads(raw_txt).get("result") or {}).get("data") or []
            cnt = 0
            for idx, row in enumerate(arr):
                ctime = row.get("ctime")
                if not ctime:
                    continue
                dt = datetime.fromtimestamp(int(ctime), tz=BJT)
                if dt < window_start_bjt or dt > window_end_bjt:
                    continue
                title = strip_html(str(row.get("title") or ""))
                intro = strip_html(str(row.get("intro") or ""))
                media = str(row.get("media_name") or "").strip()
                content = f"【{title}】{intro}" if (intro and intro not in title) else title
                if media and media not in content:
                    content = f"{content}（{media}）"
                if len(content) < 10:
                    continue
                items.append(
                    FlashNewsItem(
                        news_id=f"sina_{row.get('docid', idx)}",
                        time_bjt=dt,
                        source=name,
                        source_tier=tier,
                        content=content[:320],
                        url=str(row.get("url") or ""),
                        important=False,
                    )
                )
                cnt += 1
            notes.append(f"{name}: OK（{cnt} 条）")
        except Exception as exc:
            notes.append(f"{name}: FAIL（{type(exc).__name__}）")

    # 2. Official & Authoritative RSS feeds (CN exchanges/ministries, EIA, OPEC/USDA/LME, Mining, OilPrice)
    for feed in src_cfg.get("rss_feeds") or []:
        if not feed.get("enabled"):
            continue
        name = feed["name"]
        tier = feed.get("source_tier", "官方/权威")
        url = adjust_gnews_window_url(feed["url"], lookback_hours)
        is_off = tier in ("官方/交易所", "国际官方")
        try:
            xml_text = http_get_text(url, timeout=timeout, retries=2)
            parsed = parse_rss_items(
                xml_text,
                category="commodity_official",
                source_name=name,
                is_official=is_off,
            )
            cnt = 0
            for it in parsed:
                dt_bjt = it.published_at.astimezone(BJT)
                if dt_bjt < window_start_bjt or dt_bjt > window_end_bjt:
                    continue
                body = it.summary.replace("\n", " ").strip()
                title_clean = it.title.strip()
                if "news.google.com" in url or not body or title_clean.lower()[:20] in body.lower():
                    content = title_clean
                else:
                    content = f"{title_clean}：{body[:160]}"
                items.append(
                    FlashNewsItem(
                        news_id=f"off_{it.item_id}",
                        time_bjt=dt_bjt,
                        source=it.source_name,
                        source_tier=tier,
                        content=content[:320],
                        url=it.url,
                        important=is_off,
                    )
                )
                cnt += 1
            notes.append(f"{name}: OK（{cnt} 条）")
        except Exception as exc:
            notes.append(f"{name}: FAIL（{type(exc).__name__}）")

    return items, notes


TIER_PRIORITY = {
    "官方/交易所": 0,
    "国际官方": 1,
    "行业权威": 2,
    "财经权威": 3,
    "财经快讯": 4,
}


def filter_and_match_flashes(
    raw_flashes: list[FlashNewsItem],
    config: dict[str, Any],
) -> tuple[list[FlashNewsItem], dict[str, list[FlashNewsItem]]]:
    """Filter promo spam, keep commodity/macro relevant items, deduplicate, and match to domestic & global varieties."""
    promo_blocks = [kw.lower() for kw in config.get("promo_block_keywords", [])]
    all_varieties = list(config.get("varieties", [])) + list(
        config.get("global_varieties", [])
    )

    # Prioritize official/exchange/international agency sources first, then Jin10 important, then newest
    ordered = sorted(
        raw_flashes,
        key=lambda x: (
            TIER_PRIORITY.get(x.source_tier, 5),
            x.source != "金十数据",
            not x.important,
            -x.time_bjt.timestamp(),
        ),
    )

    kept: list[FlashNewsItem] = []
    by_symbol: dict[str, list[FlashNewsItem]] = {v["symbol"]: [] for v in all_varieties}

    for item in ordered:
        text_lower = item.content.lower()
        if any(bad in text_lower for bad in promo_blocks):
            continue
        if item.content.startswith("国内新闻 1.") or "贺岁档" in item.content:
            continue

        matched_syms: list[str] = []
        matched_secs: list[str] = []
        for v in all_varieties:
            if any(_keyword_in_text(kw, item.content) for kw in v.get("keywords", [])):
                matched_syms.append(v["symbol"])
                if v["sector"] not in matched_secs:
                    matched_secs.append(v["sector"])

        is_official_tier = item.source_tier in ("官方/交易所", "国际官方", "行业权威")
        is_macro_commodity = any(
            _keyword_in_text(kw, item.content) for kw in MACRO_COMMODITY_KEYWORDS
        )
        if not matched_syms and not is_official_tier and not (item.important and is_macro_commodity):
            continue

        if any(is_near_duplicate(item.content[:100], existing.content[:100], threshold=0.65) for existing in kept):
            continue

        item.matched_symbols = matched_syms
        item.matched_sectors = matched_secs
        kept.append(item)
        for sym in matched_syms:
            if len(by_symbol[sym]) < 4:
                by_symbol[sym].append(item)

    kept.sort(
        key=lambda x: (
            TIER_PRIORITY.get(x.source_tier, 5),
            -int(x.important),
            -x.time_bjt.timestamp(),
        )
    )
    return kept, by_symbol
