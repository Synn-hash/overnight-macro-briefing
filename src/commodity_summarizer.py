"""Single-call LLM strategist summarizer for post-close domestic commodity report."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .commodity_market import (
    CrossVarietyRatio,
    MacroAnchorQuote,
    VarietyTechnicals,
)
from .jin10_news import FlashNewsItem
from .summarizer import _strip_json_fences

COMMODITY_SYSTEM_PROMPT = """你是一名资深大宗商品多资产策略研究员，负责生成【精简高信噪比、适合手机 2 分钟读完】的纯文本盘后复盘日报。
请严格依据提供的「国内 44 品种 + 海外 10 基准量化指标」、「5 组跨品种比价」与「多源官方/金十信息流」输出合法 JSON。

强制规范：
1. 严格精简、去冗存真：每个字段严守字数上限，禁止同义反复和流水账。
2. 事实严格溯源：禁止编造任何价格、涨跌幅、库存或消息来源；同时有官方源（交易所/部委/EIA/中钢协/统计局）与快讯时优先引官方源；无单品种催化直接写“盘面资金/技术驱动，无明确单品种新增消息”。
3. 投研第一性原理：区分「供需格局」、「外生脉冲（警惕回吐）」、「宏观联动」、「纯技术资金」，结合量仓行为、ADX(14)趋势强度与布林带宽度60日分位（<=18%低波蓄势）研判。
4. 客观中性陈述语气：禁止感叹号、设问、修辞与夸张形容词；少用转折词（但是/然而/不过）。
5. 字数与条数硬约束：
   - executive_summary：严格 3 条，每条 55 字以内（1条宽度与板块、1条核心官方/消息催化、1条比价/技术极值要点）。
   - sector_summaries：每板块 1 条，comment 严格控制在 35 字以内（只点出领涨领跌与核心驱动）。
   - focus_varieties：严格精选 Top 6 最具交易关注价值的异动品种；news_driver <= 55 字，tech_comment <= 45 字，watch_point <= 45 字（标注【推断】并给支撑/阻力与证伪点）。
   - signal_highlights：每组最多 3 条，每条 40 字以内。
6. 输出必须是合法 JSON，不要附带任何额外解释文字。JSON Schema 如下：
{
  "executive_summary": [
    "宽度与领涨领跌板块（55字内）",
    "最核心官方/消息驱动及持续性（55字内）",
    "比价极值与技术变盘/超买超卖提示（55字内）"
  ],
  "sector_summaries": [
    {
      "sector": "板块名（国内7大板块 + 海外核心基准）",
      "bias": "强势 / 偏强 / 分化 / 偏弱 / 弱势",
      "comment": "35字内极简总结"
    }
  ],
  "focus_varieties": [
    {
      "symbol": "代码，如 CU0 或 CL=F",
      "name": "品种名",
      "driver_type": "供需格局 / 外生脉冲 / 宏观联动 / 纯技术资金",
      "news_driver": "来源+核心事实（55字内）",
      "tech_comment": "均线/ADX/RSI/量仓要点（45字内）",
      "watch_point": "【推断】关键支撑阻力与证伪条件（45字内）"
    }
  ],
  "signal_highlights": {
    "bullish_resonance": ["品种(代码)：要点（40字内，最多3条）"],
    "bearish_resonance": ["品种(代码)：要点（40字内，最多3条）"],
    "squeeze_breakout_watch": ["品种(代码)：布林带低分位与区间上下沿（40字内，最多3条）"],
    "divergence_watch": ["品种(代码)：背离或极端RSI回吐提示（40字内，最多3条）"]
  }
}"""


@dataclass
class CommodityCloseReport:
    generated_at: datetime
    market_date: str
    lookback_hours: int
    used_llm: bool
    llm_model: str
    varieties: list[VarietyTechnicals]
    macro_anchors: list[MacroAnchorQuote]
    flashes: list[FlashNewsItem]
    sector_order: list[str]
    executive_summary: list[str]
    sector_summaries: list[dict[str, str]]
    focus_varieties: list[dict[str, str]]
    signal_highlights: dict[str, list[str]]
    global_varieties: list[VarietyTechnicals] = field(default_factory=list)
    cross_ratios: list[CrossVarietyRatio] = field(default_factory=list)
    source_notes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _compute_sector_stats(
    varieties: list[VarietyTechnicals], sector_order: list[str]
) -> list[dict[str, Any]]:
    stats: list[dict[str, Any]] = []
    for sec in sector_order:
        members = [v for v in varieties if v.sector == sec]
        if not members:
            continue
        avg_1d = sum(v.chg_1d_pct for v in members) / len(members)
        avg_5d = sum(v.chg_5d_pct for v in members) / len(members)
        avg_score = sum(v.tech_score for v in members) / len(members)
        up_cnt = sum(1 for v in members if v.chg_1d_pct > 0)
        down_cnt = sum(1 for v in members if v.chg_1d_pct < 0)
        top_up = max(members, key=lambda x: x.chg_1d_pct)
        top_dn = min(members, key=lambda x: x.chg_1d_pct)
        stats.append(
            {
                "sector": sec,
                "count": len(members),
                "up": up_cnt,
                "down": down_cnt,
                "avg_1d_pct": round(avg_1d, 2),
                "avg_5d_pct": round(avg_5d, 2),
                "avg_tech_score": round(avg_score, 1),
                "leader": f"{top_up.name}({top_up.chg_1d_pct:+.2f}%)",
                "laggard": f"{top_dn.name}({top_dn.chg_1d_pct:+.2f}%)",
            }
        )
    return stats


def _select_focus_candidates(
    varieties: list[VarietyTechnicals],
    flashes_by_symbol: dict[str, list[FlashNewsItem]],
    limit: int = 12,
) -> list[VarietyTechnicals]:
    """Select high-priority varieties (big 1D movers, strong breakouts, or news-driven) for LLM focus."""
    scored: list[tuple[float, VarietyTechnicals]] = []
    for v in varieties:
        priority = (
            abs(v.chg_1d_pct) * 3.0
            + abs(v.tech_score) * 0.12
            + (6.0 if v.breakout_signal in ("突破20日新高", "跌破20日新低") else 0.0)
            + min(len(flashes_by_symbol.get(v.symbol, [])), 3) * 2.5
            + (2.0 if v.oi_flow_tag in ("增仓上行", "增仓下行") else 0.0)
        )
        scored.append((priority, v))
    scored.sort(key=lambda x: -x[0])
    return [v for _, v in scored[:limit]]


def build_rule_based_commodity_report(
    *,
    generated_at: datetime,
    market_date: str,
    lookback_hours: int,
    varieties: list[VarietyTechnicals],
    macro_anchors: list[MacroAnchorQuote],
    flashes: list[FlashNewsItem],
    flashes_by_symbol: dict[str, list[FlashNewsItem]],
    sector_order: list[str],
    source_notes: list[str],
    global_varieties: list[VarietyTechnicals] | None = None,
    cross_ratios: list[CrossVarietyRatio] | None = None,
    warnings: list[str] | None = None,
) -> CommodityCloseReport:
    """Deterministic fallback report when LLM API is unavailable or disabled."""
    global_varieties = list(global_varieties or [])
    cross_ratios = list(cross_ratios or [])
    up_cnt = sum(1 for v in varieties if v.chg_1d_pct > 0)
    dn_cnt = sum(1 for v in varieties if v.chg_1d_pct < 0)
    strong_bull = [v for v in varieties if v.tech_score >= 45]
    strong_bear = [v for v in varieties if v.tech_score <= -45]
    squeeze_list = sorted(
        [v for v in (varieties + global_varieties) if v.bb_width_pct60 <= 18.0],
        key=lambda x: x.bb_width_pct60,
    )
    sec_stats = _compute_sector_stats(varieties, sector_order)
    sec_sorted = sorted(sec_stats, key=lambda x: -x["avg_1d_pct"])

    top_up = sorted(varieties, key=lambda x: -x.chg_1d_pct)[:3]
    top_dn = sorted(varieties, key=lambda x: x.chg_1d_pct)[:3]

    exec_summary = [
        (
            f"截至 {market_date} 收盘，国内 {len(varieties)} 个活跃主力商品上涨 {up_cnt} 个、下跌 {dn_cnt} 个（强多 {len(strong_bull)} / 强空 {len(strong_bear)}）；"
            f"海外 {len(global_varieties)} 大基准上涨 {sum(1 for g in global_varieties if g.chg_1d_pct > 0)} 个、下跌 {sum(1 for g in global_varieties if g.chg_1d_pct < 0)} 个。"
        ),
        (
            "国内涨幅居前："
            + "、".join(f"{v.name}({v.chg_1d_pct:+.2f}%)" for v in top_up)
            + "；跌幅居前："
            + "、".join(f"{v.name}({v.chg_1d_pct:+.2f}%)" for v in top_dn)
            + "。"
        ),
    ]
    if sec_sorted:
        exec_summary.append(
            f"板块维度，{sec_sorted[0]['sector']}领涨（均涨 {sec_sorted[0]['avg_1d_pct']:+.2f}%），"
            f"{sec_sorted[-1]['sector']}承压（均涨 {sec_sorted[-1]['avg_1d_pct']:+.2f}%）。"
        )

    sector_summaries: list[dict[str, str]] = []
    for st in sec_stats:
        bias = (
            "强势"
            if st["avg_1d_pct"] >= 0.8 and st["avg_tech_score"] >= 15
            else "偏强"
            if st["avg_1d_pct"] >= 0.3
            else "弱势"
            if st["avg_1d_pct"] <= -0.8 and st["avg_tech_score"] <= -15
            else "偏弱"
            if st["avg_1d_pct"] <= -0.3
            else "分化震荡"
        )
        sector_summaries.append(
            {
                "sector": st["sector"],
                "bias": bias,
                "comment": (
                    f"涨 {st['up']} 跌 {st['down']}，日均涨跌 {st['avg_1d_pct']:+.2f}%，均技术分 {st['avg_tech_score']:+.1f}；"
                    f"最强 {st['leader']}，最弱 {st['laggard']}。"
                ),
            }
        )

    focus_candidates = _select_focus_candidates(varieties, flashes_by_symbol, limit=8)
    focus_varieties: list[dict[str, str]] = []
    for v in focus_candidates:
        news_list = flashes_by_symbol.get(v.symbol, [])
        if news_list:
            news_txt = f"[{news_list[0].time_str} {news_list[0].source_tier}/{news_list[0].source}] {news_list[0].content[:140]}"
            driver_type = "消息联动"
        else:
            news_txt = "过去窗口官方及商品快讯未见明确单品种新增催化，偏盘面资金与技术驱动。"
            driver_type = "纯技术资金"
        focus_varieties.append(
            {
                "symbol": v.symbol,
                "name": v.name,
                "driver_type": driver_type,
                "news_driver": news_txt,
                "tech_comment": (
                    f"收 {v.close}（日 {v.chg_1d_pct:+.2f}% / 5日 {v.chg_5d_pct:+.2f}%），{v.ma_alignment}，"
                    f"ADX={v.adx14:.0f}（{v.regime_tag}），RSI={v.rsi14:.1f}，20日分位 {v.pos_20d_pct:.0f}%，{v.oi_flow_tag}。"
                ),
                "watch_point": f"参考支撑 {v.support}，阻力 {v.resistance}。",
            }
        )

    bullish_res = [
        f"{v.name}（{v.symbol}）：技术分 {v.tech_score:+d}（{v.tech_grade}），ADX {v.adx14:.0f}，{v.ma_alignment}，{v.oi_flow_tag}"
        for v in sorted(strong_bull, key=lambda x: -x.tech_score)[:4]
    ]
    bearish_res = [
        f"{v.name}（{v.symbol}）：技术分 {v.tech_score:+d}（{v.tech_grade}），ADX {v.adx14:.0f}，{v.ma_alignment}，{v.oi_flow_tag}"
        for v in sorted(strong_bear, key=lambda x: x.tech_score)[:4]
    ]
    squeeze_watch = [
        f"{v.name}（{v.symbol}）：布林带宽度60日分位 {v.bb_width_pct60:.0f}%（低波蓄势），参考区间 {v.support}～{v.resistance}"
        for v in squeeze_list[:4]
    ]
    div_watch = [
        f"{v.name}（{v.symbol}）：RSI(14)={v.rsi14:.1f}，{v.oi_flow_tag}，注意短线波动回归"
        for v in varieties
        if v.rsi14 >= 72 or v.rsi14 <= 28
    ][:3]

    return CommodityCloseReport(
        generated_at=generated_at,
        market_date=market_date,
        lookback_hours=lookback_hours,
        used_llm=False,
        llm_model="rule-based",
        varieties=varieties,
        macro_anchors=macro_anchors,
        flashes=flashes,
        sector_order=sector_order,
        executive_summary=exec_summary,
        sector_summaries=sector_summaries,
        focus_varieties=focus_varieties,
        signal_highlights={
            "bullish_resonance": bullish_res or ["当日无评分 >= 45 的强势多头品种。"],
            "bearish_resonance": bearish_res or ["当日无评分 <= -45 的强势空头品种。"],
            "squeeze_breakout_watch": squeeze_watch or ["当日无布林带宽度 <= 18% 分位的极度低波蓄势品种。"],
            "divergence_watch": div_watch or ["当日无极端超买/超卖（RSI>72 或 <28）品种。"],
        },
        global_varieties=global_varieties,
        cross_ratios=cross_ratios,
        source_notes=source_notes,
        warnings=list(warnings or []),
    )


def summarize_commodity_close(
    *,
    generated_at: datetime,
    market_date: str,
    lookback_hours: int,
    varieties: list[VarietyTechnicals],
    macro_anchors: list[MacroAnchorQuote],
    flashes: list[FlashNewsItem],
    flashes_by_symbol: dict[str, list[FlashNewsItem]],
    sector_order: list[str],
    source_notes: list[str],
    global_varieties: list[VarietyTechnicals] | None = None,
    cross_ratios: list[CrossVarietyRatio] | None = None,
    use_llm: bool = True,
    model_override: str | None = None,
) -> CommodityCloseReport:
    """Summarize full-market domestic+global technicals & multi-source official/flash news in 1 LLM call."""
    warnings: list[str] = []
    global_varieties = list(global_varieties or [])
    cross_ratios = list(cross_ratios or [])
    api_key = os.environ.get("LLM_API_KEY", "").strip()
    base_url = os.environ.get(
        "LLM_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai/"
    ).strip()
    model = (
        (model_override or "").strip()
        or os.environ.get("COMMODITY_LLM_MODEL", "").strip()
        or "gemini-4-neon"
    )

    if not use_llm or not api_key or not varieties:
        if use_llm and not api_key:
            warnings.append("未检测到 LLM_API_KEY，已自动降级为纯量化规则复盘模式。")
        return build_rule_based_commodity_report(
            generated_at=generated_at,
            market_date=market_date,
            lookback_hours=lookback_hours,
            varieties=varieties,
            macro_anchors=macro_anchors,
            flashes=flashes,
            flashes_by_symbol=flashes_by_symbol,
            sector_order=sector_order,
            source_notes=source_notes,
            global_varieties=global_varieties,
            cross_ratios=cross_ratios,
            warnings=warnings,
        )

    sector_stats = _compute_sector_stats(varieties, sector_order)
    focus_candidates = _select_focus_candidates(varieties, flashes_by_symbol, limit=12)
    focus_symbols = {v.symbol for v in focus_candidates} | {g.symbol for g in global_varieties}

    # Build compact single-shot payload prioritizing official/exchange sources + matched flashes
    top_flashes: list[dict[str, Any]] = []
    seen_flash_ids: set[str] = set()
    # 1) All official/exchange/international official items first (up to 18)
    for fl in flashes:
        if len(top_flashes) >= 18:
            break
        if fl.source_tier in ("官方/交易所", "国际官方", "行业权威"):
            seen_flash_ids.add(fl.news_id)
            top_flashes.append(fl.to_prompt_dict())
    # 2) Flashes matched to focus varieties
    for sym in focus_symbols:
        for fl in flashes_by_symbol.get(sym, [])[:2]:
            if fl.news_id not in seen_flash_ids and len(top_flashes) < 42:
                seen_flash_ids.add(fl.news_id)
                top_flashes.append(fl.to_prompt_dict())
    # 3) Pad with remaining top flashes up to 50 total
    for fl in flashes:
        if len(top_flashes) >= 50:
            break
        if fl.news_id not in seen_flash_ids:
            seen_flash_ids.add(fl.news_id)
            top_flashes.append(fl.to_prompt_dict())

    squeeze_candidates = [
        {
            "symbol": v.symbol,
            "name": v.name,
            "bb_width_pct60": v.bb_width_pct60,
            "adx14": v.adx14,
            "support": v.support,
            "resistance": v.resistance,
        }
        for v in sorted(
            [x for x in (varieties + global_varieties) if x.bb_width_pct60 <= 18.0],
            key=lambda x: x.bb_width_pct60,
        )[:6]
    ]

    payload_data = {
        "market_date": market_date,
        "lookback_hours": lookback_hours,
        "market_breadth": {
            "domestic_total": len(varieties),
            "domestic_up": sum(1 for v in varieties if v.chg_1d_pct > 0),
            "domestic_down": sum(1 for v in varieties if v.chg_1d_pct < 0),
            "strong_bull_count": sum(1 for v in varieties if v.tech_score >= 45),
            "strong_bear_count": sum(1 for v in varieties if v.tech_score <= -45),
            "global_total": len(global_varieties),
            "global_up": sum(1 for g in global_varieties if g.chg_1d_pct > 0),
            "global_down": sum(1 for g in global_varieties if g.chg_1d_pct < 0),
        },
        "macro_anchors": [
            {
                "name": a.name,
                "close": a.close,
                "chg_1d_pct": round(a.chg_1d_pct, 2),
                "chg_5d_pct": round(a.chg_5d_pct, 2),
            }
            for a in macro_anchors
        ],
        "cross_variety_ratios": [r.to_prompt_dict() for r in cross_ratios],
        "sector_stats": sector_stats,
        "global_varieties_detail": [g.to_prompt_dict() for g in global_varieties],
        "focus_candidates_detail": [v.to_prompt_dict() for v in focus_candidates],
        "squeeze_candidates": squeeze_candidates,
        "all_domestic_compact": [
            {
                "symbol": v.symbol,
                "name": v.name,
                "sector": v.sector,
                "chg_1d": round(v.chg_1d_pct, 2),
                "chg_5d": round(v.chg_5d_pct, 2),
                "oi_chg": round(v.oi_chg_pct, 2),
                "score": v.tech_score,
                "grade": v.tech_grade,
                "adx14": v.adx14,
                "bb_pct60": v.bb_width_pct60,
                "regime": v.regime_tag,
                "ma": v.ma_alignment,
                "breakout": v.breakout_signal,
                "flow": v.oi_flow_tag,
            }
            for v in varieties
        ],
        "multi_source_official_and_flashes": top_flashes,
    }

    endpoint = base_url.rstrip("/")
    if not endpoint.endswith("/chat/completions"):
        endpoint = f"{endpoint}/chat/completions"

    req_body = {
        "model": model,
        "temperature": 0.15,
        "messages": [
            {"role": "system", "content": COMMODITY_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": (
                    "请基于以下国内+海外全市场商品收盘量化指标、跨品种比价与多源官方/权威信息流生成结构化盘后复盘 JSON：\n"
                    + json.dumps(payload_data, ensure_ascii=False)
                ),
            },
        ],
    }

    try:
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(req_body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=180) as resp:
            raw_resp = json.loads(resp.read().decode("utf-8"))
        content = raw_resp["choices"][0]["message"]["content"]
        parsed = json.loads(_strip_json_fences(content))
        if not isinstance(parsed, dict):
            raise ValueError("LLM JSON root is not an object")
    except (
        urllib.error.URLError,
        TimeoutError,
        ValueError,
        KeyError,
        json.JSONDecodeError,
    ) as exc:
        warnings.append(f"大模型汇总调用失败（{type(exc).__name__}: {exc}），已降级为规则复盘。")
        return build_rule_based_commodity_report(
            generated_at=generated_at,
            market_date=market_date,
            lookback_hours=lookback_hours,
            varieties=varieties,
            macro_anchors=macro_anchors,
            flashes=flashes,
            flashes_by_symbol=flashes_by_symbol,
            sector_order=sector_order,
            source_notes=source_notes,
            global_varieties=global_varieties,
            cross_ratios=cross_ratios,
            warnings=warnings,
        )

    valid_symbols = {v.symbol for v in varieties} | {g.symbol for g in global_varieties}
    exec_summary = [
        str(x).strip() for x in parsed.get("executive_summary", []) if str(x).strip()
    ]
    sector_summaries = [
        {
            "sector": str(row.get("sector", "")).strip(),
            "bias": str(row.get("bias", "")).strip() or "分化震荡",
            "comment": str(row.get("comment", "")).strip(),
        }
        for row in (parsed.get("sector_summaries") or [])
        if isinstance(row, dict) and str(row.get("sector", "")).strip()
    ]
    focus_varieties = [
        {
            "symbol": str(row.get("symbol", "")).strip().upper(),
            "name": str(row.get("name", "")).strip(),
            "driver_type": str(row.get("driver_type", "")).strip() or "综合驱动",
            "news_driver": str(row.get("news_driver", "")).strip(),
            "tech_comment": str(row.get("tech_comment", "")).strip(),
            "watch_point": str(row.get("watch_point", "")).strip(),
        }
        for row in (parsed.get("focus_varieties") or [])
        if isinstance(row, dict)
        and str(row.get("symbol", "")).strip().upper() in valid_symbols
    ]
    raw_hl = parsed.get("signal_highlights") or {}
    signal_highlights = {
        "bullish_resonance": [
            str(x).strip() for x in raw_hl.get("bullish_resonance", []) if str(x).strip()
        ],
        "bearish_resonance": [
            str(x).strip() for x in raw_hl.get("bearish_resonance", []) if str(x).strip()
        ],
        "squeeze_breakout_watch": [
            str(x).strip() for x in raw_hl.get("squeeze_breakout_watch", []) if str(x).strip()
        ],
        "divergence_watch": [
            str(x).strip() for x in raw_hl.get("divergence_watch", []) if str(x).strip()
        ],
    }

    return CommodityCloseReport(
        generated_at=generated_at,
        market_date=market_date,
        lookback_hours=lookback_hours,
        used_llm=True,
        llm_model=model,
        varieties=varieties,
        macro_anchors=macro_anchors,
        flashes=flashes,
        sector_order=sector_order,
        executive_summary=exec_summary
        or [f"截至 {market_date} 收盘，已完成国内 {len(varieties)} + 海外 {len(global_varieties)} 品种技术形态与多源官方复盘。"],
        sector_summaries=sector_summaries,
        focus_varieties=focus_varieties,
        signal_highlights=signal_highlights,
        global_varieties=global_varieties,
        cross_ratios=cross_ratios,
        source_notes=source_notes,
        warnings=warnings,
    )
