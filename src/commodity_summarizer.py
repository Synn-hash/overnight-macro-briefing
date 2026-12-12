"""Single-call LLM strategist summarizer for post-close domestic commodity report."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .commodity_market import MacroAnchorQuote, VarietyTechnicals
from .jin10_news import FlashNewsItem
from .summarizer import _strip_json_fences

COMMODITY_SYSTEM_PROMPT = """你是一名资深大宗商品多资产策略研究员。请严格依据提供的「全市场 44 个国内主力期货收盘量化技术指标」与「金十数据 / 东方财富商品快讯」，撰写高信噪比中文盘后复盘日报。

强制研究与输出规范：
1. 严格以输入数据为准：禁止编造任何价格、涨跌幅、持仓变化、库存数字或消息来源；若某品种异动但输入快讯中未出现明确催化，必须客观注明“盘面资金/技术驱动，金十快讯未见明确单品种增量消息”。
2. 遵循商品投研第一性原理：
   - 对每一条消息驱动，明确判定属于「供需/格局驱动」、「脉冲式外生冲击（警惕回吐）」还是「宏观/情绪联动」。
   - 结合量仓行为（增仓上行 / 增仓下行 / 减仓反弹 / 减仓回调）与技术形态强弱分（-100至+100）验证趋势质量：识别“消息+技术共振”与“消息与盘面背离”。
3. 客观中性陈述语气：禁止感叹号、设问、修辞与夸张形容词；少用转折词（如“但是”“然而”“不过”）。
4. 控制精炼度：重点异动品种聚焦 8–10 个（优先覆盖当日涨跌幅靠前、技术突破/极端强弱或有金十明确消息催化的活跃品种），不逐一流水账。
5. 输出必须是合法 JSON，不要附带任何额外说明文字。JSON Schema 如下：
{
  "executive_summary": [
    "核心结论1（当日全市场商品强弱宽度、领涨领跌板块及核心资金流向，带量化数字）",
    "核心结论2（当日最核心的宏观或品种消息催化及持续性判断）",
    "核心结论3（强弱分化格局下的交易观察重点）"
  ],
  "sector_summaries": [
    {
      "sector": "板块名（严格使用输入中的板块名）",
      "bias": "强势 / 偏强 / 分化震荡 / 偏弱 / 弱势",
      "comment": "1-2句客观总结该板块收盘强弱、代表品种与主要驱动"
    }
  ],
  "focus_varieties": [
    {
      "symbol": "品种代码，如 CU0",
      "name": "品种名，如 沪铜",
      "driver_type": "从 供需格局 / 外生脉冲 / 宏观联动 / 纯技术资金 中选1个",
      "news_driver": "基于金十/快讯的消息面驱动提炼（注明时间点与事实；无明确消息直接写无明显新增单品种催化）",
      "tech_comment": "结合输入中的均线排列、RSI、20日分位、突破信号与增减仓情况给出形态强弱研判",
      "watch_point": "【推断】后续关注的关键验证位（引用输入中的 support/resistance）与证伪条件"
    }
  ],
  "signal_highlights": {
    "bullish_resonance": [
      "品种名（代码）：简述多头技术强势与消息/增仓配合要点（最多4条）"
    ],
    "bearish_resonance": [
      "品种名（代码）：简述空头技术弱势与压力/增仓下行要点（最多4条）"
    ],
    "divergence_watch": [
      "品种名（代码）：简述消息与盘面背离、超买/超卖（RSI>70或<30）或减仓反弹警惕回吐要点（最多3条）"
    ]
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
    warnings: list[str] | None = None,
) -> CommodityCloseReport:
    """Deterministic fallback report when LLM API is unavailable or disabled."""
    up_cnt = sum(1 for v in varieties if v.chg_1d_pct > 0)
    dn_cnt = sum(1 for v in varieties if v.chg_1d_pct < 0)
    strong_bull = [v for v in varieties if v.tech_score >= 45]
    strong_bear = [v for v in varieties if v.tech_score <= -45]
    sec_stats = _compute_sector_stats(varieties, sector_order)
    sec_sorted = sorted(sec_stats, key=lambda x: -x["avg_1d_pct"])

    top_up = sorted(varieties, key=lambda x: -x.chg_1d_pct)[:3]
    top_dn = sorted(varieties, key=lambda x: x.chg_1d_pct)[:3]

    exec_summary = [
        (
            f"截至 {market_date} 收盘，监测 {len(varieties)} 个国内活跃主力商品中上涨 {up_cnt} 个、下跌 {dn_cnt} 个；"
            f"技术形态强势多头 {len(strong_bull)} 个、强势空头 {len(strong_bear)} 个。"
        ),
        (
            "涨幅居前："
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
            news_txt = f"[{news_list[0].time_str} {news_list[0].source}] {news_list[0].content[:140]}"
            driver_type = "消息联动"
        else:
            news_txt = "过去窗口金十及商品快讯未见明确单品种新增催化，偏盘面资金与技术驱动。"
            driver_type = "纯技术资金"
        focus_varieties.append(
            {
                "symbol": v.symbol,
                "name": v.name,
                "driver_type": driver_type,
                "news_driver": news_txt,
                "tech_comment": (
                    f"收 {v.close}（日 {v.chg_1d_pct:+.2f}% / 5日 {v.chg_5d_pct:+.2f}%），{v.ma_alignment}，"
                    f"RSI(14)={v.rsi14:.1f}，20日区间分位 {v.pos_20d_pct:.0f}%，{v.breakout_signal}，{v.oi_flow_tag}（持仓 {v.oi_chg_pct:+.1f}%）。"
                ),
                "watch_point": f"参考支撑 {v.support}，阻力 {v.resistance}。",
            }
        )

    bullish_res = [
        f"{v.name}（{v.symbol}）：技术分 {v.tech_score:+d}（{v.tech_grade}），{v.ma_alignment}，{v.oi_flow_tag}"
        for v in sorted(strong_bull, key=lambda x: -x.tech_score)[:4]
    ]
    bearish_res = [
        f"{v.name}（{v.symbol}）：技术分 {v.tech_score:+d}（{v.tech_grade}），{v.ma_alignment}，{v.oi_flow_tag}"
        for v in sorted(strong_bear, key=lambda x: x.tech_score)[:4]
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
            "divergence_watch": div_watch or ["当日无极端超买/超卖（RSI>72 或 <28）品种。"],
        },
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
    use_llm: bool = True,
    model_override: str | None = None,
) -> CommodityCloseReport:
    """Summarize full-market technicals + Jin10 news in a single cost-efficient LLM call."""
    warnings: list[str] = []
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
            warnings=warnings,
        )

    sector_stats = _compute_sector_stats(varieties, sector_order)
    focus_candidates = _select_focus_candidates(varieties, flashes_by_symbol, limit=14)
    focus_symbols = {v.symbol for v in focus_candidates}

    # Build compact single-shot payload (~3k-5k tokens) to conserve API credits
    top_flashes: list[dict[str, Any]] = []
    seen_flash_ids: set[str] = set()
    # First include flashes matched to focus varieties
    for sym in focus_symbols:
        for fl in flashes_by_symbol.get(sym, [])[:2]:
            if fl.news_id not in seen_flash_ids:
                seen_flash_ids.add(fl.news_id)
                top_flashes.append(fl.to_prompt_dict())
    # Then pad with remaining top Jin10 commodity/macro flashes up to 45 total
    for fl in flashes:
        if len(top_flashes) >= 45:
            break
        if fl.news_id not in seen_flash_ids:
            seen_flash_ids.add(fl.news_id)
            top_flashes.append(fl.to_prompt_dict())

    payload_data = {
        "market_date": market_date,
        "lookback_hours": lookback_hours,
        "market_breadth": {
            "total": len(varieties),
            "up": sum(1 for v in varieties if v.chg_1d_pct > 0),
            "down": sum(1 for v in varieties if v.chg_1d_pct < 0),
            "strong_bull_count": sum(1 for v in varieties if v.tech_score >= 45),
            "strong_bear_count": sum(1 for v in varieties if v.tech_score <= -45),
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
        "sector_stats": sector_stats,
        "focus_candidates_detail": [v.to_prompt_dict() for v in focus_candidates],
        "all_varieties_compact": [
            {
                "symbol": v.symbol,
                "name": v.name,
                "sector": v.sector,
                "chg_1d": round(v.chg_1d_pct, 2),
                "chg_5d": round(v.chg_5d_pct, 2),
                "oi_chg": round(v.oi_chg_pct, 2),
                "score": v.tech_score,
                "grade": v.tech_grade,
                "ma": v.ma_alignment,
                "breakout": v.breakout_signal,
                "flow": v.oi_flow_tag,
            }
            for v in varieties
        ],
        "jin10_and_commodity_flashes": top_flashes,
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
                    "请基于以下国内全市场活跃商品收盘量化指标与金十数据快讯生成结构化盘后复盘 JSON：\n"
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
            warnings=warnings,
        )

    valid_symbols = {v.symbol for v in varieties}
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
        or [f"截至 {market_date} 收盘，已完成 {len(varieties)} 个国内活跃商品技术形态与金十消息复盘。"],
        sector_summaries=sector_summaries,
        focus_varieties=focus_varieties,
        signal_highlights=signal_highlights,
        source_notes=source_notes,
        warnings=warnings,
    )
