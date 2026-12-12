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

COMMODITY_SYSTEM_PROMPT = """你是一名严谨克制的大宗商品多资产策略研究员，负责生成【核心结论扎实、因果逻辑收敛、零过度推断、下文零冗余数据复述】的精简盘后复盘日报。
请严格依据提供的「国内 44 品种 + 海外 10 基准量化指标（含 causal_audit 因果预校验）」、「5 组跨品种比价（含实盘腿部拆解）」与「收敛去噪后的信息流」输出合法 JSON。

【归因收敛四铁律（最高优先级，严禁违反）】：
1. 三阶因果核验（时序 → 边际预期差 → 方向与量级匹配）：
   - 时序硬约束：驱动事件必须发生在收盘前；标记为 `滞后持仓数据`（如 CFTC 截至周二持仓）只能作为持仓结构背景，严禁写成当日日盘涨跌的直接触发原因；`session_scope` 为 `外盘夜盘(国内15:00已收盘)` 的消息仅可解释海外基准品种，严禁归因于国内已收盘品种。
   - 边际预期差约束：只有当日新增的硬事实（官方库存/仓单增减、产量/开工/发运变化、突发地缘停火/封航、关税/调保新政）才构成基本面驱动；已知长期静态背景或边缘行政琐事不得充当当日价格异动主因。
   - 方向与量级匹配：微小局部消息不能解释大级别破位或全板块普跌/普涨；若单品种消息方向与当日涨跌相反，必须如实写“受外盘/板块共振拖累，单品种消息未主导盘面”，严禁强行牵强附会。
2. 宁缺毋滥与诚实归因（区分直接催化、成本/板块传导、资金放大器）：
   - 必须核对每个品种的 `causal_audit` 字段：当 `verified_hard_facts` 为空或不足以解释涨跌时，严禁强凑弱相关消息！必须将 `driver_type` 设为 `成本与板块联动` 或 `资金与技术驱动`，如实写“无明确单品种新增边际消息，主要受[外盘成本锚/板块普跌或普涨]传导及[空头增仓/多头减仓/技术破位]驱动”。
   - 资金增减仓（增仓下行/减仓下行等）只是波动放大器而非基本面源头，严禁将资金行为虚构为供需恶化或改善。
3. 比价极值去宏大叙事化：
   - 解读跨品种比价极值时，严格依据 `interpretation` 中的【实盘腿部拆解】客观陈述分子与分母的实际涨跌强弱差（例如“沪银单日大跌而沪金抗跌推升金银比至95%分位”、“豆粕领跌而豆油相对抗跌推升油粕比至100%分位”），严禁脱离两腿实际涨跌机械套用“避险情绪占优”、“生柴驱动”、“衰退交易”等教科书套话。
4. 版式精简与客观语气：
   - executive_summary：写 3 条扎实克制的核心结论（1条市场宽度与内外盘/板块共振结构；1条当日经三阶核验确认的核心边际事实催化及脉冲/格局判断，无全局单一催化时如实写板块联动与资金主导；1条比价极值腿部强弱拆解与低波蓄势/超买超卖观察）。
   - focus_varieties：精选 Top 5 异动品种；卡片标题已含价格/涨跌幅/评分/均线/支撑阻力，正文严禁再复述行情数字！tech_comment 固定留空 `""`；news_driver 1句话（55字内）写清经核验的边际驱动或板块/资金联动逻辑；watch_point 1句话（45字内，标注【推断】）写清后续验证指标与证伪条件。
   - signal_highlights：squeeze_breakout_watch 与 divergence_watch 各最多 2 条，每条 35 字以内。
   - 陈述语气客观中性，禁止感叹号、设问、修辞，少用转折词（但是/然而/不过）。

输出必须是合法 JSON，不要附带任何额外解释文字。JSON Schema 如下：
{
  "executive_summary": [
    "核心结论1：市场宽度、内外盘联动与领涨领跌板块（1-2句）",
    "核心结论2：经核验的核心边际催化与传导逻辑，区分外生脉冲与供需变化（1-2句）",
    "核心结论3：跨品种比价极值（按两腿实际涨跌拆解）与技术变盘/超买超卖观察（1-2句）"
  ],
  "sector_summaries": [],
  "focus_varieties": [
    {
      "symbol": "代码，如 CU0 或 CL=F",
      "name": "品种名",
      "driver_type": "供需边际催化 / 外生事件脉冲 / 成本与板块联动 / 资金与技术驱动",
      "news_driver": "1句话：经核验的硬事实来源与边际逻辑，或如实写无单品种新消息、受外盘/板块与量仓驱动（55字内）",
      "tech_comment": "",
      "watch_point": "【推断】1句话：关键现货/库存/事件验证指标与价格证伪位（45字内）"
    }
  ],
  "signal_highlights": {
    "bullish_resonance": [],
    "bearish_resonance": [],
    "squeeze_breakout_watch": ["品种(代码)：低波蓄势区间与方向观察（35字内，最多2条）"],
    "divergence_watch": ["品种(代码)：背离或极端超买超卖提示（35字内，最多2条）"]
  }
}"""

EXTERNAL_ANCHOR_MAP: dict[str, tuple[str, str]] = {
    "AU0": ("GC=F", "COMEX黄金"),
    "AG0": ("SI=F", "COMEX白银"),
    "CU0": ("HG=F", "COMEX铜"),
    "SC0": ("CL=F", "WTI原油"),
    "FU0": ("BZ=F", "Brent原油"),
    "LU0": ("BZ=F", "Brent原油"),
    "TA0": ("CL=F", "WTI原油成本锚"),
    "PX0": ("CL=F", "WTI原油成本锚"),
    "EG0": ("CL=F", "WTI原油成本锚"),
    "PP0": ("CL=F", "WTI原油成本锚"),
    "L0": ("CL=F", "WTI原油成本锚"),
    "BR0": ("CL=F", "WTI原油成本锚"),
    "M0": ("ZS=F", "CBOT大豆成本锚"),
    "RM0": ("ZS=F", "CBOT大豆成本锚"),
    "Y0": ("ZS=F", "CBOT大豆成本锚"),
    "C0": ("ZC=F", "CBOT玉米"),
    "SR0": ("SB=F", "ICE原糖"),
    "CF0": ("CT=F", "ICE棉花"),
}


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
    """Select high-priority varieties (big 1D movers, strong breakouts, or hard-fact driven) for LLM focus."""
    scored: list[tuple[float, VarietyTechnicals]] = []
    for v in varieties:
        hard_cnt = sum(
            1
            for f in flashes_by_symbol.get(v.symbol, [])
            if f.evidence_type == "硬事实催化"
        )
        priority = (
            abs(v.chg_1d_pct) * 3.2
            + abs(v.tech_score) * 0.12
            + (6.0 if v.breakout_signal in ("突破20日新高", "跌破20日新低") else 0.0)
            + min(hard_cnt, 2) * 2.2
            + (2.0 if v.oi_flow_tag in ("增仓上行", "增仓下行") else 0.0)
        )
        scored.append((priority, v))
    scored.sort(key=lambda x: -x[0])
    return [v for _, v in scored[:limit]]


def _build_causal_audit(
    v: VarietyTechnicals,
    *,
    sec_map: dict[str, dict[str, Any]],
    global_map: dict[str, VarietyTechnicals],
    flashes_by_symbol: dict[str, list[FlashNewsItem]],
) -> dict[str, Any]:
    """Pre-compute objective causal verification hints so the LLM does not over-extrapolate weak headlines."""
    matched = flashes_by_symbol.get(v.symbol, [])
    hard_facts = [
        f"[{f.time_str} {f.source_tier}/{f.source}] {f.content[:180]}"
        for f in matched
        if f.evidence_type == "硬事实催化"
    ][:3]
    lagged_cot = [
        f"[滞后持仓背景·非当日直接触发 {f.time_str}] {f.content[:140]}"
        for f in matched
        if f.evidence_type == "滞后持仓数据"
    ][:1]

    # Sector co-movement check
    sec_info = sec_map.get(v.sector)
    if sec_info and sec_info["count"] >= 2:
        same_dir = (v.chg_1d_pct > 0 and sec_info["avg_1d_pct"] > 0.25) or (
            v.chg_1d_pct < 0 and sec_info["avg_1d_pct"] < -0.25
        )
        rel_txt = "与板块同向共振" if same_dir else "相对板块独立分化"
        sector_check = (
            f"{v.sector}板块 {sec_info['up']}涨{sec_info['down']}跌"
            f"（板块均涨跌 {sec_info['avg_1d_pct']:+.2f}%），{rel_txt}"
        )
    else:
        sector_check = f"所属板块：{v.sector}"

    # External cost/benchmark check
    ext_check = "无直接外盘成本锚"
    anchor_spec = EXTERNAL_ANCHOR_MAP.get(v.symbol)
    if anchor_spec:
        g_sym, g_label = anchor_spec
        g_obj = global_map.get(g_sym)
        if g_obj is not None:
            co_dir = (v.chg_1d_pct * g_obj.chg_1d_pct) > 0
            link_tag = "同向联动" if co_dir else "内外走势分化"
            ext_check = f"对应外盘 {g_label}({g_sym}) 日涨跌 {g_obj.chg_1d_pct:+.2f}%（{link_tag}）"

    # Flow amplifier role (explicitly framed as amplifier, not fundamental cause)
    if v.market == "domestic":
        flow_map = {
            "增仓下行": f"空头主动增仓(持仓{v.oi_chg_pct:+.1f}%)放大跌势【资金放大器】",
            "减仓下行": f"多头减仓离场(持仓{v.oi_chg_pct:+.1f}%)带动回落【平仓驱动】",
            "增仓上行": f"多头主动增仓(持仓{v.oi_chg_pct:+.1f}%)放大涨势【资金放大器】",
            "减仓上行": f"空头回补减仓(持仓{v.oi_chg_pct:+.1f}%)推动反弹【空平驱动】",
        }
        flow_role = flow_map.get(v.oi_flow_tag, f"量仓平稳(持仓{v.oi_chg_pct:+.1f}%)")
    else:
        flow_role = "外盘基准连续合约"

    if not hard_facts:
        guardrail = (
            "该品种窗口内无经核验的单品种硬事实催化；严禁强凑弱相关消息，"
            "必须依据板块共振、外盘锚联动及量仓结构归因为『成本与板块联动』或『资金与技术驱动』。"
        )
    else:
        guardrail = (
            "仅在 verified_hard_facts 与当日涨跌方向、时间及波动量级一致时采信为边际驱动；"
            "若消息偏局部或与涨跌方向相反，必须如实写受板块/外盘共振主导。"
        )

    return {
        "sector_resonance": sector_check,
        "external_anchor_check": ext_check,
        "flow_amplifier_role": flow_role,
        "verified_hard_facts": hard_facts,
        "lagged_positioning_note": lagged_cot,
        "attribution_guardrail": guardrail,
    }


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
    sec_map = {s["sector"]: s for s in sector_stats}
    global_map = {g.symbol: g for g in global_varieties}
    focus_candidates = _select_focus_candidates(varieties, flashes_by_symbol, limit=12)
    focus_symbols = {v.symbol for v in focus_candidates} | {g.symbol for g in global_varieties}

    # Build compact single-shot payload strictly excluding sell-side opinion/forecast noise
    eligible_flashes = [
        fl for fl in flashes if fl.evidence_type != "机构观点/远期预期"
    ]
    top_flashes: list[dict[str, Any]] = []
    seen_flash_ids: set[str] = set()
    # 1) Verified hard-fact official/exchange/international agency items first (up to 16)
    for fl in eligible_flashes:
        if len(top_flashes) >= 16:
            break
        if fl.evidence_type == "硬事实催化" and fl.source_tier in (
            "官方/交易所",
            "国际官方",
            "行业权威",
        ):
            seen_flash_ids.add(fl.news_id)
            top_flashes.append(fl.to_prompt_dict())
    # 2) Verified hard-fact flashes matched to focus & global varieties
    for sym in focus_symbols:
        for fl in flashes_by_symbol.get(sym, [])[:2]:
            if (
                fl.evidence_type == "硬事实催化"
                and fl.news_id not in seen_flash_ids
                and len(top_flashes) < 36
            ):
                seen_flash_ids.add(fl.news_id)
                top_flashes.append(fl.to_prompt_dict())
    # 3) Pad with remaining hard-fact or non-opinion items up to 42 total
    for fl in eligible_flashes:
        if len(top_flashes) >= 42:
            break
        if fl.news_id not in seen_flash_ids:
            seen_flash_ids.add(fl.news_id)
            top_flashes.append(fl.to_prompt_dict())

    def _with_audit(v: VarietyTechnicals) -> dict[str, Any]:
        d = v.to_prompt_dict()
        d["causal_audit"] = _build_causal_audit(
            v,
            sec_map=sec_map,
            global_map=global_map,
            flashes_by_symbol=flashes_by_symbol,
        )
        return d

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
        "global_varieties_detail": [_with_audit(g) for g in global_varieties],
        "focus_candidates_detail": [_with_audit(v) for v in focus_candidates],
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
