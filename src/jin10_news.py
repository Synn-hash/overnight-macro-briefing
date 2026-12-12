"""Jin10 flash news fetcher (primary) and Eastmoney 7x24 commodity flash fetcher (backup), with commodity keyword matching."""

from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta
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

SYSTEMIC_MACRO_KEYWORDS = (
    "美联储",
    "鲍威尔",
    "非农",
    "央行",
    "降准",
    "降息",
    "LPR",
    "关税",
    "出口退税",
    "制裁",
    "OPEC",
    "EIA",
    "IEA",
    "USDA",
    "WASDE",
    "MPOB",
    "PMI",
    "社融",
    "CPI",
    "PPI",
    "发改委",
    "海关总署",
    "收储",
    "抛储",
)

OFFICIAL_CN_AGENCIES = (
    "上期所",
    "大商所",
    "郑商所",
    "广期所",
    "上期能源",
    "能源中心",
    "发改委",
    "统计局",
    "农业农村部",
    "商务部",
    "海关总署",
    "中钢协",
    "央行",
    "人民银行",
    "财政部",
    "工信部",
)

EQUITY_AND_ADMIN_NOISE_PATTERNS = (
    "担保函",
    "董事会",
    "股东大会",
    "减持股份",
    "增持股份",
    "回购股份",
    "可转债",
    "龙虎榜",
    "股权质押",
    "股份质押",
    "定增",
    "业绩说明会",
    "投资者关系",
    "证券简称",
    "瓦楞原纸",
    "胶版印刷纸",
)

PROPAGANDA_AND_WRAP_NOISE_PATTERNS = (
    "看着这片",
    "连续三年丰收",
    "高质量发展",
    "圆满收官",
    "大咖聊",
    "圆桌论坛",
    "夜盘收",
    "早盘收盘",
    "日间盘收",
    "期货收盘",
    "主力合约涨跌不一",
    "主力合约收涨",
    "主力合约收跌",
    "国内期市开盘",
    "期货夜盘开盘",
    "早盘开盘",
    "economic data due",
    "among data due",
    "Reframes Oil Supply Investment",
)

PRIMARY_DATA_RELEASE_MARKERS = (
    "【经济数据】",
    "上期所：",
    "上期所本周",
    "大商所仓单",
    "郑商所仓单",
    "SCFI",
    "上海出口集装箱运价指数",
    "海关总署：",
    "国家统计局：",
    "中钢协：",
    "EIA原油库存",
    "USDA出口销售",
    "MPOB月报",
)

LAGGED_POSITION_PATTERNS = ("CFTC", "投机净多", "投机净空", "COT报告")

OPINION_FORECAST_PATTERNS = (
    "研报",
    "机构观点",
    "机构称",
    "机构预计",
    "机构分析",
    "展望明年",
    "明年供需",
    "年度展望",
    "年度策略",
    "瑞银预计",
    "高盛预计",
    "摩根大通预计",
    "花旗预计",
    "澳新银行预计",
    "分析师认为",
    "分析师表示",
    "策略师认为",
)

HARD_FACT_PATTERNS = (
    "库存",
    "仓单",
    "累库",
    "去库",
    "产量",
    "开工率",
    "铁水",
    "疏港",
    "发运",
    "到港",
    "压榨",
    "进口",
    "出口",
    "停产",
    "检修",
    "减产",
    "复产",
    "罢工",
    "封航",
    "改道",
    "停火",
    "袭击",
    "制裁",
    "关税",
    "保证金",
    "手续费",
    "限仓",
    "提涨",
    "提降",
    "印标",
    "收储",
    "抛储",
    "公布值",
    "EIA",
    "USDA",
    "WASDE",
    "MPOB",
    "OPEC",
    "中钢协",
    "统计局",
    "海关",
)


@dataclass
class FlashNewsItem:
    news_id: str
    time_bjt: datetime
    source: str  # e.g. "国内交易所/部委官方定向" | "EIA Press Releases" | "金十数据" | "东方财富商品快讯"
    content: str
    important: bool = False
    source_tier: str = "财经快讯"  # "官方/交易所" | "国际官方" | "行业权威" | "财经权威" | "财经快讯"
    evidence_type: str = "常规行业资讯"  # "硬事实催化" | "常规行业资讯" | "滞后持仓数据" | "机构观点/远期预期"
    session_scope: str = "国内及全球有效窗口"  # "国内及全球有效窗口" | "外盘夜盘(国内15:00已收盘)"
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
            "evidence_type": self.evidence_type,
            "session_scope": self.session_scope,
            "important": self.important,
            "symbols": self.matched_symbols,
            "sectors": self.matched_sectors,
            "content": self.content[:260],
        }


def resolve_causal_news_window(
    market_date: str,
    now_bjt: datetime,
    explicit_hours: int | None = None,
) -> tuple[datetime, datetime, datetime, int]:
    """Align news retrieval strictly with the completed trading session of `market_date`.

    Returns (window_start_bjt, window_end_bjt, domestic_cutoff_bjt, effective_domestic_hours).
    Prevents post-close / weekend news from leaking backward into an earlier trading day's attribution.
    """
    m_dt = datetime.strptime(market_date, "%Y-%m-%d").replace(tzinfo=BJT)
    # Domestic daytime session closes at 15:00 BJT; exchange daily/weekly inventory & warrant releases finish by ~16:15 BJT
    domestic_cutoff_bjt = m_dt.replace(hour=16, minute=15)
    # Overseas session corresponding to market_date closes by 06:00 BJT the next morning
    global_cutoff_bjt = (m_dt + timedelta(days=1)).replace(hour=6, minute=0)

    if explicit_hours is not None and explicit_hours > 0:
        eff_hours = explicit_hours
    else:
        # Monday close covers Friday 15:15 -> Monday 16:15 (73h, incl. Friday night session & weekend shocks)
        eff_hours = 73 if m_dt.weekday() == 0 else 25

    window_end_bjt = min(now_bjt, global_cutoff_bjt)
    domestic_anchor_end = min(now_bjt, domestic_cutoff_bjt)
    window_start_bjt = domestic_anchor_end - timedelta(hours=eff_hours)
    return window_start_bjt, window_end_bjt, domestic_cutoff_bjt, eff_hours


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
    now_bjt = datetime.now(BJT)
    eff_max_pages = max(max_pages, 6) if (now_bjt - window_end_bjt).total_seconds() > 3600 else max_pages
    try:
        for _ in range(eff_max_pages):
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
    now_bjt = datetime.now(BJT)
    # Google News `when:Nd` is always relative to wall-clock `now`, so compute span from `now_bjt` to `window_start_bjt`
    wallclock_span_hours = max(
        1,
        int(round((max(now_bjt, window_end_bjt) - window_start_bjt).total_seconds() / 3600)) + 1,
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
        url = adjust_gnews_window_url(feed["url"], wallclock_span_hours)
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
                title_clean = _clean_portal_title(it.title.strip())
                if "news.google.com" in url or not body or title_clean.lower()[:20] in body.lower():
                    content = title_clean
                else:
                    content = f"{title_clean}：{body[:160]}"
                eff_tier = tier
                if name == "国内交易所/部委官方定向" and not any(
                    ag in content for ag in OFFICIAL_CN_AGENCIES
                ):
                    eff_tier = "财经快讯"
                items.append(
                    FlashNewsItem(
                        news_id=f"off_{it.item_id}",
                        time_bjt=dt_bjt,
                        source=it.source_name,
                        source_tier=eff_tier,
                        content=content[:320],
                        url=it.url,
                        important=(eff_tier in ("官方/交易所", "国际官方")),
                    )
                )
                cnt += 1
            notes.append(f"{name}: OK（{cnt} 条）")
        except Exception as exc:
            notes.append(f"{name}: FAIL（{type(exc).__name__}）")

    return items, notes


TIER_PRIORITY = {
    "官方/交易所": 0,
    "官方/数据直报": 0,
    "国际官方": 1,
    "行业权威": 2,
    "财经权威": 3,
    "财经快讯": 4,
}

EVIDENCE_PRIORITY = {
    "硬事实催化": 0,
    "常规行业资讯": 1,
    "滞后持仓数据": 2,
    "机构观点/远期预期": 3,
}


def _clean_portal_title(title: str) -> str:
    """Strip noisy portal suffixes from Google News / Sina aggregated headlines."""
    cleaned = re.sub(r"\|[^|]{2,40}_新浪[^\s]*", "", title)
    cleaned = re.sub(r"_7x24快讯_[^\s-]+", "", cleaned)
    cleaned = re.sub(
        r"\s+-\s+(?:东方财富网|手机新浪网|新浪财经|新浪网|凤凰网|腾讯网|网易|搜狐|和讯网|金融界|同花顺财经|泛糖科技|我的钢铁网|证券时报网)$",
        "",
        cleaned,
    )
    return cleaned.strip()


def _is_noise_or_tautology(content: str) -> bool:
    """Reject A-share corporate filings, propaganda retrospectives, empty table titles, and pure price-wrap recaps."""
    if any(pat in content for pat in EQUITY_AND_ADMIN_NOISE_PATTERNS):
        return True
    if any(pat in content for pat in PROPAGANDA_AND_WRAP_NOISE_PATTERNS):
        return True
    # Bare numberless daily data link titles, e.g. "20261211郑商所白糖期货持仓数据"
    if len(content) <= 38 and any(
        tag in content for tag in ("持仓数据", "仓单日报", "现货报价")
    ):
        if not any(ch in content for ch in ("增", "减", "升", "降", "涨", "跌", "%", "吨", "万手")):
            return True
    return False


def classify_flash_evidence(content: str) -> str:
    """Classify a flash item by causal credibility to prevent secondary opinions or lagged COT from posing as triggers."""
    upper = content.upper()
    if any(pat.upper() in upper for pat in LAGGED_POSITION_PATTERNS):
        return "滞后持仓数据"
    if any(pat in content for pat in OPINION_FORECAST_PATTERNS):
        return "机构观点/远期预期"
    if any(_keyword_in_text(pat, content) for pat in HARD_FACT_PATTERNS):
        return "硬事实催化"
    return "常规行业资讯"


def filter_and_match_flashes(
    raw_flashes: list[FlashNewsItem],
    config: dict[str, Any],
    *,
    domestic_cutoff_bjt: datetime | None = None,
) -> tuple[list[FlashNewsItem], dict[str, list[FlashNewsItem]]]:
    """Filter promo/equity/wrap noise, enforce domestic close causal cutoff, classify evidence, and match symbols."""
    promo_blocks = [kw.lower() for kw in config.get("promo_block_keywords", [])]
    domestic_vars = list(config.get("varieties", []))
    global_vars = list(config.get("global_varieties", []))
    domestic_sym_set = {v["symbol"] for v in domestic_vars}
    all_varieties = domestic_vars + global_vars

    # Pre-classify evidence type and promote verified structured official data releases
    for it in raw_flashes:
        it.content = _clean_portal_title(it.content)
        it.evidence_type = classify_flash_evidence(it.content)
        if it.source_tier == "财经快讯" and any(
            mk in it.content for mk in PRIMARY_DATA_RELEASE_MARKERS
        ):
            it.source_tier = "官方/数据直报"
            it.important = True
        if domestic_cutoff_bjt is not None and it.time_bjt > domestic_cutoff_bjt:
            it.session_scope = "外盘夜盘(国内15:00已收盘)"
        else:
            it.session_scope = "国内及全球有效窗口"

    ordered = sorted(
        raw_flashes,
        key=lambda x: (
            EVIDENCE_PRIORITY.get(x.evidence_type, 2),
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
        if _is_noise_or_tautology(item.content):
            continue

        after_domestic_close = (
            domestic_cutoff_bjt is not None and item.time_bjt > domestic_cutoff_bjt
        )

        matched_syms: list[str] = []
        matched_secs: list[str] = []
        for v in all_varieties:
            # Temporal causality barrier: events occurring AFTER domestic close cannot explain domestic daytime close
            if after_domestic_close and v["symbol"] in domestic_sym_set:
                continue
            if any(_keyword_in_text(kw, item.content) for kw in v.get("keywords", [])):
                matched_syms.append(v["symbol"])
                if v["sector"] not in matched_secs:
                    matched_secs.append(v["sector"])

        # Strict convergence: if no tracked variety is matched, only keep hard systemic macro/policy releases
        is_systemic_macro = any(
            _keyword_in_text(kw, item.content) for kw in SYSTEMIC_MACRO_KEYWORDS
        )
        if not matched_syms:
            if not is_systemic_macro:
                continue
            if item.evidence_type == "机构观点/远期预期":
                continue
            is_authoritative = item.source_tier in ("官方/交易所", "国际官方") or item.important
            if not is_authoritative:
                continue

        if any(is_near_duplicate(item.content[:100], existing.content[:100], threshold=0.65) for existing in kept):
            continue

        item.matched_symbols = matched_syms
        item.matched_sectors = matched_secs
        kept.append(item)
        for sym in matched_syms:
            # Only attach direct hard facts or industry news to per-symbol causal bucket; skip sell-side forecasts
            if item.evidence_type == "机构观点/远期预期":
                continue
            if len(by_symbol[sym]) < 4:
                by_symbol[sym].append(item)

    kept.sort(
        key=lambda x: (
            EVIDENCE_PRIORITY.get(x.evidence_type, 2),
            TIER_PRIORITY.get(x.source_tier, 5),
            -int(x.important),
            -x.time_bjt.timestamp(),
        )
    )
    return kept, by_symbol
