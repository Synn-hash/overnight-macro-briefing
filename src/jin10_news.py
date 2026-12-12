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

from .fetchers import strip_html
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
    source: str  # "金十数据" | "东方财富商品快讯"
    content: str
    important: bool = False
    matched_symbols: list[str] = field(default_factory=list)
    matched_sectors: list[str] = field(default_factory=list)

    @property
    def time_str(self) -> str:
        return self.time_bjt.strftime("%m-%d %H:%M")

    def to_prompt_dict(self) -> dict[str, Any]:
        return {
            "time": self.time_str,
            "source": self.source,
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


def filter_and_match_flashes(
    raw_flashes: list[FlashNewsItem],
    config: dict[str, Any],
) -> tuple[list[FlashNewsItem], dict[str, list[FlashNewsItem]]]:
    """Filter promo spam, keep commodity/macro relevant items, deduplicate, and match to varieties."""
    promo_blocks = [kw.lower() for kw in config.get("promo_block_keywords", [])]
    varieties = config.get("varieties", [])

    # Prioritize Jin10 first, then important items, then newest first
    ordered = sorted(
        raw_flashes,
        key=lambda x: (x.source != "金十数据", not x.important, -x.time_bjt.timestamp()),
    )

    kept: list[FlashNewsItem] = []
    by_symbol: dict[str, list[FlashNewsItem]] = {v["symbol"]: [] for v in varieties}

    for item in ordered:
        text_lower = item.content.lower()
        if any(bad in text_lower for bad in promo_blocks):
            continue
        # Skip multi-item daily news digest blocks unrelated to commodities
        if item.content.startswith("国内新闻 1.") or "贺岁档" in item.content:
            continue

        matched_syms: list[str] = []
        matched_secs: list[str] = []
        for v in varieties:
            if any(_keyword_in_text(kw, item.content) for kw in v.get("keywords", [])):
                matched_syms.append(v["symbol"])
                if v["sector"] not in matched_secs:
                    matched_secs.append(v["sector"])

        is_macro_commodity = any(
            _keyword_in_text(kw, item.content) for kw in MACRO_COMMODITY_KEYWORDS
        )
        if not matched_syms and not (item.important and is_macro_commodity):
            continue

        # Deduplicate near-identical flash headlines
        if any(is_near_duplicate(item.content[:100], existing.content[:100], threshold=0.65) for existing in kept):
            continue

        item.matched_symbols = matched_syms
        item.matched_sectors = matched_secs
        kept.append(item)
        for sym in matched_syms:
            if len(by_symbol[sym]) < 4:
                by_symbol[sym].append(item)

    # Chronological newest first for display
    kept.sort(key=lambda x: (-int(x.important), -x.time_bjt.timestamp()))
    return kept, by_symbol
