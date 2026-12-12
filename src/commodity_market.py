"""Domestic commodity futures market data fetcher and quantitative technical strength engine."""

from __future__ import annotations

import json
import math
import re
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from .models import BJT

SINA_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Referer": "https://finance.sina.com.cn",
}

YAHOO_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
}


@dataclass
class OHLCVBar:
    date: str
    open: float
    high: float
    low: float
    close: float
    volume: float
    open_interest: float = 0.0
    settle: float = 0.0


@dataclass
class LiveQuote:
    symbol: str
    name: str
    time_str: str
    trade_date: str
    open: float
    high: float
    low: float
    close: float
    settle: float
    prev_settle: float
    volume: float
    open_interest: float


@dataclass
class VarietyTechnicals:
    symbol: str
    name: str
    exchange: str
    sector: str
    trade_date: str
    close: float
    chg_1d_pct: float
    chg_5d_pct: float
    chg_20d_pct: float
    oi: float
    oi_chg_pct: float
    vol_ratio_20d: float
    ma5: float
    ma10: float
    ma20: float
    ma60: float
    dist_ma20_pct: float
    ma_alignment: str
    rsi14: float
    macd_dif: float
    macd_dea: float
    macd_hist: float
    macd_signal: str
    atr14_pct: float
    pos_20d_pct: float
    pos_60d_pct: float
    high_20d: float
    low_20d: float
    breakout_signal: str
    oi_flow_tag: str
    tech_score: int  # -100 to +100
    tech_grade: str  # 强势多头 / 偏多 / 中性震荡 / 偏空 / 强势空头
    support: float
    resistance: float
    adx14: float = 0.0
    bb_width_pct60: float = 50.0
    regime_tag: str = "常规波动"
    market: str = "domestic"  # "domestic" | "global"
    domestic_map: str = ""
    prev_1d_pct: float = 0.0
    is_rollover: bool = False
    raw_unadj_chg_1d_pct: float = 0.0
    anomaly_score: float = 0.0
    anomaly_reason: str = ""
    matched_news: list[dict[str, Any]] = field(default_factory=list)

    def to_prompt_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "name": self.name,
            "sector": self.sector,
            "market": self.market,
            "domestic_map": self.domestic_map,
            "trade_date": self.trade_date,
            "close": self.close,
            "chg_1d_pct": round(self.chg_1d_pct, 2),
            "prev_1d_pct": round(self.prev_1d_pct, 2),
            "chg_5d_pct": round(self.chg_5d_pct, 2),
            "chg_20d_pct": round(self.chg_20d_pct, 2),
            "oi_chg_pct": round(self.oi_chg_pct, 2),
            "vol_ratio_20d": round(self.vol_ratio_20d, 2),
            "ma_alignment": self.ma_alignment,
            "dist_ma20_pct": round(self.dist_ma20_pct, 2),
            "rsi14": round(self.rsi14, 1),
            "adx14": round(self.adx14, 1),
            "bb_width_pct60": round(self.bb_width_pct60, 1),
            "regime_tag": self.regime_tag,
            "macd_signal": self.macd_signal,
            "pos_20d_pct": round(self.pos_20d_pct, 1),
            "pos_60d_pct": round(self.pos_60d_pct, 1),
            "breakout_signal": self.breakout_signal,
            "oi_flow_tag": self.oi_flow_tag,
            "tech_score": self.tech_score,
            "tech_grade": self.tech_grade,
            "support": self.support,
            "resistance": self.resistance,
            "anomaly_reason": self.anomaly_reason,
        }


@dataclass
class CrossVarietyRatio:
    """Institutional cross-commodity ratio or spread with 60-day percentile."""

    name: str
    formula_label: str
    value: float
    chg_5d_pct: float
    pct_60d: float
    interpretation: str

    def to_prompt_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "formula": self.formula_label,
            "value": round(self.value, 3),
            "chg_5d_pct": round(self.chg_5d_pct, 2),
            "pct_60d": round(self.pct_60d, 1),
            "interpretation": self.interpretation,
        }


@dataclass
class MacroAnchorQuote:
    symbol: str
    name: str
    trade_date: str
    close: float
    chg_1d_pct: float
    chg_5d_pct: float


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        f = float(val)
        return default if (math.isnan(f) or math.isinf(f)) else f
    except (TypeError, ValueError):
        return default


def parse_sina_kline_jsonp(text: str) -> list[OHLCVBar]:
    """Parse Sina InnerFuturesNewService.getDailyKLine JSONP response."""
    match = re.search(r"\((\[.*\])\)", text, flags=re.S)
    if not match:
        return []
    raw_list = json.loads(match.group(1))
    bars: list[OHLCVBar] = []
    for row in raw_list:
        close = _safe_float(row.get("c"))
        if close <= 0:
            continue
        bars.append(
            OHLCVBar(
                date=str(row.get("d", "")).strip(),
                open=_safe_float(row.get("o"), close),
                high=_safe_float(row.get("h"), close),
                low=_safe_float(row.get("l"), close),
                close=close,
                volume=_safe_float(row.get("v")),
                open_interest=_safe_float(row.get("p")),
                settle=_safe_float(row.get("s")),
            )
        )
    return bars


def parse_sina_hq_batch(text: str) -> dict[str, LiveQuote]:
    """Parse hq.sinajs.cn/list=nf_... batch response."""
    quotes: dict[str, LiveQuote] = {}
    for line in text.splitlines():
        m = re.match(r'^var hq_str_nf_([A-Za-z0-9]+)="([^"]*)";?', line.strip())
        if not m:
            continue
        sym, body = m.group(1).upper(), m.group(2)
        if not body:
            continue
        parts = body.split(",")
        if len(parts) < 18:
            continue
        close = _safe_float(parts[8])
        if close <= 0:
            continue
        quotes[sym] = LiveQuote(
            symbol=sym,
            name=parts[0].strip(),
            time_str=parts[1].strip(),
            trade_date=parts[17].strip(),
            open=_safe_float(parts[2], close),
            high=_safe_float(parts[3], close),
            low=_safe_float(parts[4], close),
            close=close,
            settle=_safe_float(parts[9]),
            prev_settle=_safe_float(parts[10]),
            open_interest=_safe_float(parts[13]),
            volume=_safe_float(parts[14]),
        )
    return quotes


def merge_completed_day_bar(bars: list[OHLCVBar], quote: LiveQuote | None) -> list[OHLCVBar]:
    """Append today's completed daytime close from hq snapshot if daily K-line lags at 16:00."""
    if not bars or quote is None:
        return bars
    if not quote.trade_date or quote.trade_date <= bars[-1].date:
        return bars
    # Only merge a completed daytime session (settle > 0 or timestamp >= 14:55:00), never an incomplete night-only session
    is_day_closed = quote.settle > 0 or ("145500" <= quote.time_str <= "163000")
    if not is_day_closed:
        return bars
    return bars + [
        OHLCVBar(
            date=quote.trade_date,
            open=quote.open,
            high=quote.high,
            low=quote.low,
            close=quote.close,
            volume=quote.volume,
            open_interest=quote.open_interest,
            settle=quote.settle,
        )
    ]


def _sma(values: list[float], period: int) -> float:
    if not values:
        return 0.0
    window = values[-period:] if len(values) >= period else values
    return sum(window) / len(window)


def _ema_series(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    k = 2.0 / (period + 1)
    result = [values[0]]
    for v in values[1:]:
        result.append(v * k + result[-1] * (1.0 - k))
    return result


def compute_rsi14(closes: list[float], period: int = 14) -> float:
    """Wilder's smoothed RSI(14)."""
    if len(closes) < period + 1:
        return 50.0
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(d, 0.0) for d in deltas]
    losses = [max(-d, 0.0) for d in deltas]

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(deltas)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period

    if avg_loss == 0.0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def compute_macd(closes: list[float]) -> tuple[float, float, float, str]:
    """Compute MACD(12, 26, 9) and classify signal."""
    if len(closes) < 30:
        return 0.0, 0.0, 0.0, "数据不足"
    ema12 = _ema_series(closes, 12)
    ema26 = _ema_series(closes, 26)
    dif_series = [a - b for a, b in zip(ema12, ema26)]
    dea_series = _ema_series(dif_series, 9)
    hist_series = [(d - e) * 2.0 for d, e in zip(dif_series, dea_series)]

    dif, dea, hist = dif_series[-1], dea_series[-1], hist_series[-1]
    prev_dif, prev_dea = dif_series[-2], dea_series[-2]

    if prev_dif <= prev_dea and dif > dea:
        signal = "金叉"
    elif prev_dif >= prev_dea and dif < dea:
        signal = "死叉"
    elif dif > dea and dif > 0:
        signal = "零上多头"
    elif dif > dea and dif <= 0:
        signal = "零下反弹"
    elif dif < dea and dif < 0:
        signal = "零下空头"
    else:
        signal = "零上回调"
    return dif, dea, hist, signal


def compute_atr14_pct(bars: list[OHLCVBar], period: int = 14) -> float:
    """Compute ATR(14) as a percentage of latest close."""
    if len(bars) < 2 or bars[-1].close <= 0:
        return 0.0
    trs: list[float] = []
    for i in range(1, len(bars)):
        prev_c = bars[i - 1].close
        b = bars[i]
        tr = max(b.high - b.low, abs(b.high - prev_c), abs(b.low - prev_c))
        trs.append(tr)
    window = trs[-period:] if len(trs) >= period else trs
    atr = sum(window) / len(window)
    return (atr / bars[-1].close) * 100.0


def compute_adx14(bars: list[OHLCVBar], period: int = 14) -> float:
    """Compute Wilder's ADX(14) to distinguish trending vs range-bound regimes."""
    if len(bars) < period * 2 + 1:
        return 0.0
    trs: list[float] = []
    plus_dms: list[float] = []
    minus_dms: list[float] = []
    for i in range(1, len(bars)):
        curr, prev = bars[i], bars[i - 1]
        tr = max(curr.high - curr.low, abs(curr.high - prev.close), abs(curr.low - prev.close))
        up_move = curr.high - prev.high
        down_move = prev.low - curr.low
        pdm = up_move if (up_move > down_move and up_move > 0) else 0.0
        mdm = down_move if (down_move > up_move and down_move > 0) else 0.0
        trs.append(tr)
        plus_dms.append(pdm)
        minus_dms.append(mdm)

    atr = sum(trs[:period])
    sm_pdm = sum(plus_dms[:period])
    sm_mdm = sum(minus_dms[:period])
    dx_list: list[float] = []

    for i in range(period, len(trs)):
        atr = atr - (atr / period) + trs[i]
        sm_pdm = sm_pdm - (sm_pdm / period) + plus_dms[i]
        sm_mdm = sm_mdm - (sm_mdm / period) + minus_dms[i]
        if atr <= 0:
            continue
        pdi = 100.0 * sm_pdm / atr
        mdi = 100.0 * sm_mdm / atr
        denom = pdi + mdi
        dx_list.append(100.0 * abs(pdi - mdi) / denom if denom > 0 else 0.0)

    if len(dx_list) < period:
        return sum(dx_list) / len(dx_list) if dx_list else 0.0
    adx = sum(dx_list[:period]) / period
    for dx in dx_list[period:]:
        adx = (adx * (period - 1) + dx) / period
    return adx


def compute_bb_width_pct60(closes: list[float], period: int = 20, lookback: int = 60) -> float:
    """Compute 60-day percentile rank of 20-day Bollinger Band width (low = volatility squeeze)."""
    if len(closes) < period + 5:
        return 50.0
    widths: list[float] = []
    start_idx = max(period, len(closes) - lookback)
    for end in range(start_idx, len(closes) + 1):
        win = closes[end - period : end]
        mean = sum(win) / period
        if mean <= 0:
            continue
        var = sum((x - mean) ** 2 for x in win) / period
        std = math.sqrt(var)
        widths.append((4.0 * std) / mean)
    if len(widths) < 2:
        return 50.0
    latest_w = widths[-1]
    less_or_eq = sum(1 for w in widths if w <= latest_w)
    return (less_or_eq / len(widths)) * 100.0


def compute_technicals(
    meta: dict[str, Any],
    bars: list[OHLCVBar],
) -> VarietyTechnicals | None:
    """Compute full technical indicators and transparent -100..+100 strength score."""
    if len(bars) < 25:
        return None
    recent = bars[-150:]
    closes = [b.close for b in recent]
    latest = recent[-1]
    prev = recent[-2]

    c = latest.close
    prev_ref = prev.settle if prev.settle > 0 else prev.close
    raw_chg_1d = ((c - prev_ref) / prev_ref * 100.0) if prev_ref > 0 else 0.0
    open_gap_pct = ((latest.open - prev_ref) / prev_ref * 100.0) if (prev_ref > 0 and latest.open > 0) else 0.0
    intraday_pct = ((c - latest.open) / latest.open * 100.0) if latest.open > 0 else raw_chg_1d
    prev2 = recent[-3]
    prev2_ref = prev2.settle if prev2.settle > 0 else prev2.close
    prev_1d = ((prev.close - prev2_ref) / prev2_ref * 100.0) if prev2_ref > 0 else 0.0
    c5 = closes[-6] if len(closes) >= 6 else closes[0]
    c20 = closes[-21] if len(closes) >= 21 else closes[0]
    chg_5d = ((c - c5) / c5 * 100.0) if c5 > 0 else 0.0
    chg_20d = ((c - c20) / c20 * 100.0) if c20 > 0 else 0.0

    oi_chg_pct = (
        ((latest.open_interest - prev.open_interest) / prev.open_interest * 100.0)
        if prev.open_interest > 0 and latest.open_interest > 0
        else 0.0
    )

    # Detect unadjusted Sina XX0 main-contract rollover switch day (e.g. 01 -> 05 switch with term-structure jump):
    # Prior expiring contract OI was shrinking, then OI jumps >=6% with an open price gap >=2.1% (or extreme gap >=5.5%).
    market_type = meta.get("market", "domestic")
    prev_oi_shrinking = (
        len(recent) >= 6
        and recent[-5].open_interest > 0
        and prev.open_interest < recent[-5].open_interest * 0.985
    )
    is_rollover = (
        market_type == "domestic"
        and abs(open_gap_pct) >= 2.1
        and oi_chg_pct >= 6.0
        and (prev_oi_shrinking or abs(open_gap_pct) >= 5.5 or oi_chg_pct >= 22.0)
    )
    # On rollover switch day, use new main contract's real open-to-close return instead of fake term-structure jump
    chg_1d = intraday_pct if is_rollover else raw_chg_1d
    avg_vol_20 = _sma([b.volume for b in recent[-21:-1]], 20)
    vol_ratio = (latest.volume / avg_vol_20) if avg_vol_20 > 0 else 1.0

    ma5 = _sma(closes, 5)
    ma10 = _sma(closes, 10)
    ma20 = _sma(closes, 20)
    ma60 = _sma(closes, 60)
    dist_ma20 = ((c - ma20) / ma20 * 100.0) if ma20 > 0 else 0.0

    # Moving average alignment classification
    if c > ma5 > ma10 > ma20 and ma20 >= ma60 * 0.995:
        ma_alignment = "多头排列"
        ma_score = 35
    elif c < ma5 < ma10 < ma20 and ma20 <= ma60 * 1.005:
        ma_alignment = "空头排列"
        ma_score = -35
    elif c > ma20 and ma5 >= ma20:
        ma_alignment = "偏多结构"
        ma_score = 18
    elif c < ma20 and ma5 <= ma20:
        ma_alignment = "偏空结构"
        ma_score = -18
    else:
        ma_alignment = "均线缠绕"
        ma_score = 0

    rsi14 = compute_rsi14(closes)
    dif, dea, hist, macd_signal = compute_macd(closes)
    atr_pct = compute_atr14_pct(recent)
    adx14 = compute_adx14(recent)
    bb_width_pct60 = compute_bb_width_pct60(closes)

    if bb_width_pct60 <= 18.0:
        regime_tag = "低波蓄势"
    elif adx14 >= 28.0:
        regime_tag = "强趋势"
    elif adx14 >= 20.0:
        regime_tag = "趋势延续"
    else:
        regime_tag = "震荡整理"

    win20 = recent[-20:]
    win60 = recent[-60:] if len(recent) >= 60 else recent
    high_20d = max(b.high for b in win20)
    low_20d = min(b.low for b in win20)
    high_60d = max(b.high for b in win60)
    low_60d = min(b.low for b in win60)

    pos_20d = (
        ((c - low_20d) / (high_20d - low_20d) * 100.0)
        if high_20d > low_20d
        else 50.0
    )
    pos_60d = (
        ((c - low_60d) / (high_60d - low_60d) * 100.0)
        if high_60d > low_60d
        else 50.0
    )

    prev_high_20 = max(b.high for b in recent[-21:-1])
    prev_low_20 = min(b.low for b in recent[-21:-1])
    prev_ma20 = _sma(closes[:-1], 20)

    if c >= prev_high_20:
        breakout_signal = "突破20日新高"
        breakout_bonus = 10
    elif c <= prev_low_20:
        breakout_signal = "跌破20日新低"
        breakout_bonus = -10
    elif prev.close <= prev_ma20 and c > ma20:
        breakout_signal = "上穿MA20"
        breakout_bonus = 5
    elif prev.close >= prev_ma20 and c < ma20:
        breakout_signal = "跌破MA20"
        breakout_bonus = -5
    else:
        breakout_signal = "区间运行"
        breakout_bonus = 0

    # Momentum score (±25)
    mom_score = 0.0
    mom_score += max(-10.0, min(10.0, chg_5d * 2.0))
    mom_score += max(-7.0, min(7.0, chg_20d * 0.7))
    if macd_signal in ("金叉", "零上多头"):
        mom_score += 8.0
    elif macd_signal in ("死叉", "零下空头"):
        mom_score -= 8.0
    elif macd_signal == "零下反弹":
        mom_score += 3.0
    elif macd_signal == "零上回调":
        mom_score -= 3.0

    # Position & breakout score (±25)
    pos_score = ((pos_20d - 50.0) / 50.0) * 10.0 + ((pos_60d - 50.0) / 50.0) * 5.0 + breakout_bonus

    # RSI & OI-Price confirmation (±15)
    rsi_score = max(-10.0, min(10.0, (rsi14 - 50.0) / 3.0))
    if chg_1d >= 0.25 and oi_chg_pct >= 1.0:
        oi_flow_tag = "增仓上行"
        flow_score = 5.0
    elif chg_1d <= -0.25 and oi_chg_pct >= 1.0:
        oi_flow_tag = "增仓下行"
        flow_score = -5.0
    elif chg_1d >= 0.25 and oi_chg_pct <= -1.0:
        oi_flow_tag = "减仓反弹"
        flow_score = 1.0
    elif chg_1d <= -0.25 and oi_chg_pct <= -1.0:
        oi_flow_tag = "减仓回调"
        flow_score = -1.0
    else:
        oi_flow_tag = "量仓平稳"
        flow_score = 0.0

    raw_score = ma_score + mom_score + pos_score + rsi_score + flow_score
    tech_score = int(round(max(-100.0, min(100.0, raw_score))))

    if tech_score >= 45:
        tech_grade = "强势多头"
    elif tech_score >= 15:
        tech_grade = "偏多"
    elif tech_score > -15:
        tech_grade = "中性震荡"
    elif tech_score > -45:
        tech_grade = "偏空"
    else:
        tech_grade = "强势空头"

    # Key support & resistance levels
    support = round(min(ma20, c) if c > ma20 else low_20d, 2)
    resistance = round(high_20d if c >= ma20 else max(ma20, c), 2)

    return VarietyTechnicals(
        symbol=meta["symbol"],
        name=meta["name"],
        exchange=meta["exchange"],
        sector=meta["sector"],
        trade_date=latest.date,
        close=round(c, 2),
        chg_1d_pct=chg_1d,
        chg_5d_pct=chg_5d,
        chg_20d_pct=chg_20d,
        oi=latest.open_interest,
        oi_chg_pct=oi_chg_pct,
        vol_ratio_20d=vol_ratio,
        ma5=round(ma5, 2),
        ma10=round(ma10, 2),
        ma20=round(ma20, 2),
        ma60=round(ma60, 2),
        dist_ma20_pct=dist_ma20,
        ma_alignment=ma_alignment,
        rsi14=rsi14,
        macd_dif=round(dif, 3),
        macd_dea=round(dea, 3),
        macd_hist=round(hist, 3),
        macd_signal=macd_signal,
        atr14_pct=atr_pct,
        pos_20d_pct=pos_20d,
        pos_60d_pct=pos_60d,
        high_20d=round(high_20d, 2),
        low_20d=round(low_20d, 2),
        breakout_signal=breakout_signal,
        oi_flow_tag=oi_flow_tag,
        tech_score=tech_score,
        tech_grade=tech_grade,
        support=support,
        resistance=resistance,
        adx14=round(adx14, 1),
        bb_width_pct60=round(bb_width_pct60, 1),
        regime_tag=regime_tag,
        market=market_type,
        domestic_map=meta.get("domestic_map", ""),
        prev_1d_pct=prev_1d,
        is_rollover=is_rollover,
        raw_unadj_chg_1d_pct=raw_chg_1d,
    )


def detect_daily_anomalies(
    varieties: list[VarietyTechnicals],
    global_varieties: list[VarietyTechnicals],
    *,
    max_items: int = 14,
    min_items: int = 4,
) -> list[VarietyTechnicals]:
    """Filter ONLY varieties that experienced a meaningful daily anomaly (excluding fake rollover jumps)."""
    all_v = list(varieties) + list(global_varieties)
    triggered: list[VarietyTechnicals] = []
    scored_all: list[VarietyTechnicals] = []

    for v in all_v:
        abs_1d = abs(v.chg_1d_pct)
        atr_thresh = max(1.6, 1.45 * v.atr14_pct) if v.atr14_pct > 0 else 2.0
        is_price_shock = abs_1d >= 2.0 or abs_1d >= atr_thresh
        # Do NOT count OI jump or unadjusted 20D high/low break on a main-contract rollover switch day as an anomaly
        is_oi_surge = (
            v.market == "domestic"
            and (not v.is_rollover)
            and abs(v.oi_chg_pct) >= 12.0
            and abs_1d >= 1.0
        )
        is_key_breakout = (
            (not v.is_rollover)
            and v.breakout_signal in ("突破20日新高", "跌破20日新低")
            and abs_1d >= 1.3
        )

        reasons: list[str] = []
        if v.is_rollover:
            reasons.append(f"主力换月日(新主力日内{v.chg_1d_pct:+.2f}%)")
        elif abs_1d >= 4.0:
            reasons.append("单日重挫" if v.chg_1d_pct < 0 else "单日暴涨")
        elif is_price_shock:
            reasons.append("显著下跌" if v.chg_1d_pct < 0 else "显著上涨")

        if (not v.is_rollover) and v.breakout_signal != "区间运行":
            reasons.append(v.breakout_signal)

        if v.market == "domestic" and not v.is_rollover:
            if abs(v.oi_chg_pct) >= 18.0:
                reasons.append(f"持仓巨变{v.oi_chg_pct:+.1f}%")
            elif abs(v.oi_chg_pct) >= 6.0:
                reasons.append(f"{v.oi_flow_tag}(仓{v.oi_chg_pct:+.1f}%)")
            elif v.oi_flow_tag != "量仓平稳":
                reasons.append(v.oi_flow_tag)
        elif v.market == "global" and v.vol_ratio_20d >= 1.5:
            reasons.append(f"放量{v.vol_ratio_20d:.1f}x")

        v.anomaly_reason = " · ".join(reasons) if reasons else v.ma_alignment
        eff_oi_weight = 0.0 if v.is_rollover else (min(abs(v.oi_chg_pct), 25.0) * 0.14 if v.market == "domestic" else 0.0)
        eff_brk_weight = 0.0 if v.is_rollover else (4.0 if v.breakout_signal in ("突破20日新高", "跌破20日新低") else 0.0)
        v.anomaly_score = (
            abs_1d * 3.5
            + eff_oi_weight
            + eff_brk_weight
            + (1.5 if v.vol_ratio_20d >= 1.5 else 0.0)
        )
        scored_all.append(v)
        if is_price_shock or is_oi_surge or is_key_breakout:
            triggered.append(v)

    triggered.sort(key=lambda x: -x.anomaly_score)
    if len(triggered) < min_items:
        scored_all.sort(key=lambda x: -x.anomaly_score)
        return scored_all[:min_items]
    return triggered[:max_items]


def _fetch_single_sina_kline(symbol: str, timeout: int = 12) -> list[OHLCVBar]:
    url = (
        "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/"
        f"var%20_X=/InnerFuturesNewService.getDailyKLine?symbol={symbol}"
    )
    req = urllib.request.Request(url, headers=SINA_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        text = resp.read().decode("utf-8", errors="replace")
    return parse_sina_kline_jsonp(text)


def _fetch_sina_hq_batch(symbols: list[str], timeout: int = 12) -> dict[str, LiveQuote]:
    joined = ",".join(f"nf_{s}" for s in symbols)
    url = f"https://hq.sinajs.cn/list={joined}"
    req = urllib.request.Request(url, headers=SINA_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        text = resp.read().decode("gbk", errors="replace")
    return parse_sina_hq_batch(text)


def fetch_domestic_technicals(
    config: dict[str, Any],
    *,
    as_of_date: str | None = None,
) -> tuple[list[VarietyTechnicals], dict[str, list[OHLCVBar]], list[str]]:
    """Fetch K-lines + live quotes for all configured domestic commodities in parallel (optionally sliced <= as_of_date)."""
    varieties = config.get("varieties", [])
    timeout = int(config.get("request_timeout_seconds", 15))
    symbols = [v["symbol"] for v in varieties]
    errors: list[str] = []

    live_quotes: dict[str, LiveQuote] = {}
    if not as_of_date:
        try:
            live_quotes = _fetch_sina_hq_batch(symbols, timeout=timeout)
        except Exception as exc:
            errors.append(f"新浪实时快照抓取失败: {exc}")

    klines: dict[str, list[OHLCVBar]] = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        future_map = {
            pool.submit(_fetch_single_sina_kline, v["symbol"], timeout): v
            for v in varieties
        }
        for fut in as_completed(future_map):
            v = future_map[fut]
            sym = v["symbol"]
            try:
                bars = fut.result()
                merged = merge_completed_day_bar(bars, live_quotes.get(sym))
                if as_of_date:
                    merged = [b for b in merged if b.date <= as_of_date]
                klines[sym] = merged
            except Exception as exc:
                errors.append(f"{v['name']}({sym}) K线抓取失败: {exc}")

    results: list[VarietyTechnicals] = []
    for v in varieties:
        bars = klines.get(v["symbol"], [])
        tech = compute_technicals({**v, "market": "domestic"}, bars)
        if tech is not None:
            results.append(tech)
        else:
            errors.append(f"{v['name']}({v['symbol']}) 有效K线不足，跳过计算")

    return results, klines, errors


def _fetch_single_yahoo_kline(symbol: str, timeout: int = 15) -> list[OHLCVBar]:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?range=6mo&interval=1d"
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            req = urllib.request.Request(url, headers=YAHOO_HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            res = data["chart"]["result"][0]
            ts_list = res.get("timestamp") or []
            q = res["indicators"]["quote"][0]
            opens = q.get("open") or []
            highs = q.get("high") or []
            lows = q.get("low") or []
            closes = q.get("close") or []
            vols = q.get("volume") or []
            bars: list[OHLCVBar] = []
            for ts, o, h, l, c, v in zip(ts_list, opens, highs, lows, closes, vols):
                if c is None or float(c) <= 0:
                    continue
                cf = float(c)
                dt_str = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(BJT).strftime("%Y-%m-%d")
                bars.append(
                    OHLCVBar(
                        date=dt_str,
                        open=float(o) if (o is not None and float(o) > 0) else cf,
                        high=float(h) if (h is not None and float(h) > 0) else cf,
                        low=float(l) if (l is not None and float(l) > 0) else cf,
                        close=cf,
                        volume=float(v) if (v is not None and float(v) >= 0) else 0.0,
                    )
                )
            return bars
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                continue
    assert last_exc is not None
    raise last_exc


def fetch_global_commodity_technicals(
    config: dict[str, Any],
    *,
    as_of_date: str | None = None,
) -> tuple[list[VarietyTechnicals], list[str]]:
    """Fetch 6-month OHLCV for configured overseas benchmark commodities and compute technical scores."""
    global_vars = config.get("global_varieties") or []
    if not global_vars:
        return [], []
    timeout = int(config.get("request_timeout_seconds", 15))
    klines: dict[str, list[OHLCVBar]] = {}
    errors: list[str] = []

    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = {
            pool.submit(_fetch_single_yahoo_kline, v["symbol"], timeout): v
            for v in global_vars
        }
        for fut in as_completed(futs):
            v = futs[fut]
            try:
                bars = fut.result()
                if as_of_date:
                    bars = [b for b in bars if b.date <= as_of_date]
                klines[v["symbol"]] = bars
            except Exception as exc:
                errors.append(f"外盘 {v['name']}({v['symbol']}) K线抓取失败: {exc}")

    results: list[VarietyTechnicals] = []
    for v in global_vars:
        bars = klines.get(v["symbol"], [])
        tech = compute_technicals({**v, "market": "global"}, bars)
        if tech is not None:
            results.append(tech)
    return results, errors


def compute_cross_variety_ratios(
    klines: dict[str, list[OHLCVBar]],
) -> list[CrossVarietyRatio]:
    """Compute core institutional cross-commodity ratios/spreads with empirical leg decomposition (no macro dogma)."""
    specs = [
        ("金银比", "AU0 / (AG0/1000)", "AU0", "沪金", "AG0", "沪银", lambda a, b: a / (b / 1000.0)),
        ("铜金比", "(CU0/1000) / AU0", "CU0", "沪铜", "AU0", "沪金", lambda a, b: (a / 1000.0) / b),
        ("螺矿比", "RB0 / I0", "RB0", "螺纹", "I0", "铁矿", lambda a, b: a / b),
        ("卷螺差", "HC0 - RB0", "HC0", "热卷", "RB0", "螺纹", lambda a, b: a - b),
        ("油粕比", "Y0 / M0", "Y0", "豆油", "M0", "豆粕", lambda a, b: a / b),
    ]
    ratios: list[CrossVarietyRatio] = []
    for name, formula, sym_a, name_a, sym_b, name_b, fn in specs:
        bars_a = klines.get(sym_a) or []
        bars_b = klines.get(sym_b) or []
        if not bars_a or not bars_b:
            continue
        map_a = {b.date: b.close for b in bars_a[-100:] if b.close > 0}
        map_b = {b.date: b.close for b in bars_b[-100:] if b.close > 0}
        common_dates = sorted(set(map_a.keys()) & set(map_b.keys()))[-60:]
        if len(common_dates) < 10:
            continue
        series = [fn(map_a[d], map_b[d]) for d in common_dates]
        latest = series[-1]
        prev5 = series[-6] if len(series) >= 6 else series[0]
        chg_5d = ((latest - prev5) / abs(prev5) * 100.0) if prev5 != 0 else 0.0
        pct_60 = (sum(1 for x in series if x <= latest) / len(series)) * 100.0

        # Empirical leg decomposition over 1D & 5D to prevent macro over-interpretation
        d_now = common_dates[-1]
        d_prev1 = common_dates[-2]
        d_prev5 = common_dates[-6] if len(common_dates) >= 6 else common_dates[0]
        a_1d = (map_a[d_now] - map_a[d_prev1]) / map_a[d_prev1] * 100.0
        b_1d = (map_b[d_now] - map_b[d_prev1]) / map_b[d_prev1] * 100.0
        a_5d = (map_a[d_now] - map_a[d_prev5]) / map_a[d_prev5] * 100.0
        b_5d = (map_b[d_now] - map_b[d_prev5]) / map_b[d_prev5] * 100.0
        interp = (
            f"实盘腿部拆解：单日{name_a}({a_1d:+.2f}%) vs {name_b}({b_1d:+.2f}%)；"
            f"5日{name_a}({a_5d:+.2f}%) vs {name_b}({b_5d:+.2f}%)"
        )
        ratios.append(
            CrossVarietyRatio(
                name=name,
                formula_label=formula,
                value=round(latest, 2),
                chg_5d_pct=chg_5d,
                pct_60d=pct_60,
                interpretation=interp,
            )
        )
    return ratios


def fetch_macro_anchors(
    config: dict[str, Any],
    *,
    as_of_date: str | None = None,
) -> list[MacroAnchorQuote]:
    """Fetch global macro & commodity anchor quotes from Yahoo Finance (optionally sliced <= as_of_date)."""
    anchors = config.get("macro_anchors", [])
    timeout = int(config.get("request_timeout_seconds", 12))
    quotes: list[MacroAnchorQuote] = []

    for item in anchors:
        sym = item["symbol"]
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=1mo&interval=1d"
        try:
            req = urllib.request.Request(url, headers=YAHOO_HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            res = data["chart"]["result"][0]
            timestamps = res.get("timestamp", [])
            closes_raw = res["indicators"]["quote"][0].get("close", [])
            paired = []
            for ts, c in zip(timestamps, closes_raw):
                if c is None or c <= 0:
                    continue
                d_str = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(BJT).strftime("%Y-%m-%d")
                if as_of_date and d_str > as_of_date:
                    continue
                paired.append((ts, c, d_str))
            if len(paired) < 2:
                continue

            last_ts, last_c, trade_date = paired[-1]
            prev_c = paired[-2][1]
            c5 = paired[-6][1] if len(paired) >= 6 else paired[0][1]
            quotes.append(
                MacroAnchorQuote(
                    symbol=sym,
                    name=item["name"],
                    trade_date=trade_date,
                    close=round(float(last_c), 2),
                    chg_1d_pct=(last_c - prev_c) / prev_c * 100.0,
                    chg_5d_pct=(last_c - c5) / c5 * 100.0,
                )
            )
        except Exception:
            continue
    return quotes
