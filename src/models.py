"""Data models for the overnight macro briefing pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

BJT = timezone(timedelta(hours=8))

CATEGORY_ORDER = ("trump", "fed", "treasury", "middle_east")
CATEGORY_LABELS = {
    "trump": "特朗普动态",
    "fed": "美联储表态",
    "treasury": "美国财政部表态",
    "middle_east": "中东地缘局势",
}


def format_bjt(dt: datetime | None) -> str:
    """Format a timezone-aware datetime as Beijing Time (UTC+8)."""
    if dt is None:
        return "时间未知"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(BJT).strftime("%Y-%m-%d %H:%M BJT")


@dataclass
class GlobalCommodityQuote:
    """Overnight global benchmark commodity / macro quote with lightweight technical trigger."""

    symbol: str
    name: str
    group: str
    domestic_map: str
    trade_date: str
    close: float
    chg_1d_pct: float
    chg_5d_pct: float
    chg_20d_pct: float
    dist_ma20_pct: float
    pos_20d_pct: float
    tech_alert: str

    def to_prompt_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "name": self.name,
            "group": self.group,
            "domestic_map": self.domestic_map,
            "trade_date": self.trade_date,
            "close": round(self.close, 2),
            "chg_1d_pct": round(self.chg_1d_pct, 2),
            "chg_5d_pct": round(self.chg_5d_pct, 2),
            "chg_20d_pct": round(self.chg_20d_pct, 2),
            "dist_ma20_pct": round(self.dist_ma20_pct, 2),
            "pos_20d_pct": round(self.pos_20d_pct, 1),
            "tech_alert": self.tech_alert,
        }


@dataclass
class AIAssetQuote:
    """Overnight / latest US close price metrics for a tracked AI asset."""

    symbol: str
    name: str
    group: str
    trade_date: str
    close: float
    chg_1d_pct: float
    chg_5d_pct: float
    chg_20d_pct: float

    def to_prompt_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "name": self.name,
            "group": self.group,
            "trade_date": self.trade_date,
            "close": round(self.close, 2),
            "chg_1d_pct": round(self.chg_1d_pct, 2),
            "chg_5d_pct": round(self.chg_5d_pct, 2),
            "chg_20d_pct": round(self.chg_20d_pct, 2),
        }


@dataclass
class NewsItem:
    """Normalized single event/post collected from an official or media feed."""

    item_id: str
    category: str  # "trump" | "fed" | "treasury" | "middle_east" | "ai_catalyst"
    title: str
    url: str
    published_at: datetime  # timezone-aware UTC
    source_name: str
    is_official: bool
    summary: str = ""
    author: str = ""
    post_type: str = ""
    raw_meta: dict[str, Any] = field(default_factory=dict)

    @property
    def published_bjt(self) -> str:
        return format_bjt(self.published_at)

    def to_prompt_dict(self) -> dict[str, Any]:
        return {
            "id": self.item_id,
            "category": self.category,
            "source_tier": "一手/主通讯社" if self.is_official else "媒体补充源",
            "source_name": self.source_name,
            "published_bjt": self.published_bjt,
            "published_utc": self.published_at.astimezone(timezone.utc).strftime(
                "%Y-%m-%d %H:%M UTC"
            ),
            "author": self.author,
            "title": self.title,
            "content": self.summary[:1200],
            "url": self.url,
        }


@dataclass
class SourceStatus:
    """Health record for a single feed/source fetch attempt."""

    category: str
    source_name: str
    url: str
    ok: bool
    fetched_count: int = 0
    error: str = ""


@dataclass
class StructuredEntry:
    """Single summarized entry rendered into Markdown and HTML briefings."""

    category: str
    time_bjt: str
    actor: str
    headline_zh: str
    fact_summary: str
    policy_bias: str
    source_name: str
    source_tier: str
    url: str


@dataclass
class BriefingReport:
    """Complete structured briefing output ready for multi-channel rendering."""

    generated_at: datetime
    window_start: datetime
    window_end: datetime
    lookback_hours: int
    used_llm: bool
    llm_model: str
    executive_summary: list[str]
    asset_implications: list[str]
    entries_by_category: dict[str, list[StructuredEntry]]
    raw_items_by_category: dict[str, list[NewsItem]]
    source_statuses: list[SourceStatus]
    global_commodities: list[GlobalCommodityQuote] = field(default_factory=list)
    commodity_commentary: list[str] = field(default_factory=list)
    morning_open_mapping: list[str] = field(default_factory=list)
    ai_quotes: list[AIAssetQuote] = field(default_factory=list)
    ai_commentary: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def total_items(self) -> int:
        return sum(len(items) for items in self.raw_items_by_category.values())
