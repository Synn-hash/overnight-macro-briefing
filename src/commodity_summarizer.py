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
    detect_daily_anomalies,
)
from .jin10_news import FlashNewsItem
from .summarizer import _strip_json_fences

COMMODITY_SYSTEM_PROMPT = """你是一名严谨敏锐的大宗商品多资产策略研究员，负责撰写【每日商品异动与驱动复盘】。
注意产品定位：读者不需要看全市场平庸震荡品种的固定流水账，只关心【今天哪些品种发生了显著异动、背后的真实边际原因是什么、内在传导逻辑如何】。

核心归因与写作准则：
1. 聚焦异动、同源产业链自动归并：
   - 仅围绕 `anomalous_varieties_detail` 中当日真正触发异动的品种展开。
   - 【重要】同受单一核心驱动影响的产业链异动品种必须合并为 1 张异动卡片，不要拆成多张重复卡片！例如：中东停火缓和预期驱动外盘 WTI/Brent 与内盘 SC原油/高低硫燃油/PX/PTA 同步大跌时，合并为 1 张“原油与能化芳烃链”卡片，并在 `related_symbols` 填入全部关联异动代码；贵金属（沪银/沪金）受美联储利率/美元驱动同步异动时合并为 1 张“贵金属（沪银·沪金）”卡片。独立异动品种（如集运欧线、尿素等）单独成卡。全文共输出 3～6 张异动卡片（当日异动少则少输出，绝不硬凑）。
2. 深挖真实边际原因与跨时区传导：
   - 优先核查 `异动定向归因`、`官方/数据直报`、`官方/交易所` 及重点快讯中的核心定价事件（如中东停火/缓和预期、政局与议会限制开战投票、港口复运、俄乌停火、美联储鹰派加息与美元走强、上海航交所 SCFI 运价、交易所库存/仓单变化等）。
   - 注意内外盘时差传导：核对 `external_anchor_check` 中的外盘 `当日涨跌` 与 `前一美盘涨跌(prev_1d)`。若外盘前一交易日夜盘已因宏观/地缘事件大跌，次日内盘日盘出现大幅补跌（而外盘次日企稳），须准确指出“受隔夜/前日外盘因[具体事件]重挫传导补跌”。
   - 主次分明：若同时存在主导利空（如中东与俄乌停火缓和预期压低战争溢价）与局部反向扰动（如个别船只遇袭或口头封锁），直接点明“虽有局部扰动，市场主导交易[核心预期]致风险溢价回吐”。
3. 严禁强凑因果与数据复述：
   - 经定向检索与快讯核对后，若某异动品种确无突发消息面催化，必须诚实归因为 `板块共振与空头增仓` 或 `资金/换月异动`（连续合约单日持仓变动超 18% 须提示可能含主力换月移仓或资金集中进出，不得虚构基本面故事）。
   - 卡片抬头已由程序自动渲染关联品种代码与涨跌幅徽章，正文 `news_driver` 严禁再把一串涨跌幅和收盘价念一遍！只写【边际触发事件 + 内在传导逻辑】。
4. 扎实写好顶部核心结论（executive_summary）：
   - 写 2～3 条高信息密度结论，直接点明当日最大异动主线及其核心驱动原因（不写“44品种几涨几跌”的机械统计套话）。
5. 客观中性陈述语气：禁止感叹号、设问、修辞，少用转折词（但是/然而/不过）。

输出必须是合法 JSON，不要附带任何额外解释文字。JSON Schema 如下：
{
  "executive_summary": [
    "核心异动主线1：最大异动板块/链条及核心边际原因与传导路径（1-2句）",
    "核心异动主线2：次大异动主线（如宏观利率美元对贵金属/有色的压制，或关键品种分化逻辑，1-2句）",
    "核心异动主线3：独立品种异动（如航运/化工/农产单品种事件或巨量持仓异动，1-2句）"
  ],
  "sector_summaries": [],
  "focus_varieties": [
    {
      "symbol": "首要代表品种代码，必须来自有效代码集合，如 SC0 或 AG0 或 EC0",
      "related_symbols": ["同源联动的其他当日异动品种代码，如 CL=F, BZ=F, LU0, FU0, PX0, TA0；单品种填 []"],
      "name": "异动主题或品种名称，如 原油与能化芳烃链重挫 / 贵金属（沪银·沪金）大幅回落 / 集运欧线逆势突破",
      "driver_type": "4-6字精准驱动分类，如 地缘停火预期 / 宏观利率美元 / 地缘与现货共振 / 板块与空头增仓 / 资金或换月异动",
      "news_driver": "1-2句话（85字内）：讲透经核验的边际触发事件与价格传导内在逻辑，不复述价格数字",
      "tech_comment": "",
      "watch_point": "【推断】1句话（45字内）：核心后续验证事件/指标与代表品种关键价位证伪条件"
    }
  ],
  "signal_highlights": {
    "bullish_resonance": [],
    "bearish_resonance": [],
    "squeeze_breakout_watch": [],
    "divergence_watch": []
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
    focus_varieties: list[dict[str, Any]]
    signal_highlights: dict[str, list[str]]
    global_varieties: list[VarietyTechnicals] = field(default_factory=list)
    cross_ratios: list[CrossVarietyRatio] = field(default_factory=list)
    anomalies: list[VarietyTechnicals] = field(default_factory=list)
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

    # External cost/benchmark check (includes previous US session move to bridge overnight time-zone lag)
    ext_check = "无直接外盘成本锚"
    anchor_spec = EXTERNAL_ANCHOR_MAP.get(v.symbol)
    if anchor_spec:
        g_sym, g_label = anchor_spec
        g_obj = global_map.get(g_sym)
        if g_obj is not None:
            ext_check = (
                f"对应外盘 {g_label}({g_sym}) 最新日涨跌 {g_obj.chg_1d_pct:+.2f}%、"
                f"前一美盘交易日涨跌 {g_obj.prev_1d_pct:+.2f}%（5日累计 {g_obj.chg_5d_pct:+.2f}%）"
            )

    # Flow amplifier role (explicitly framed as amplifier, with main-contract rollover caveat for >=18% OI jumps)
    if v.market == "domestic":
        rollover_note = "；注：连续合约单日持仓变动超18%可能含主力换月移仓口径跳变，勿单独夸大为单边逼仓" if abs(v.oi_chg_pct) >= 18.0 else ""
        flow_map = {
            "增仓下行": f"空头主动增仓(持仓{v.oi_chg_pct:+.1f}%)放大跌势【资金放大器{rollover_note}】",
            "减仓下行": f"多头减仓离场(持仓{v.oi_chg_pct:+.1f}%)带动回落【平仓驱动{rollover_note}】",
            "增仓上行": f"多头主动增仓(持仓{v.oi_chg_pct:+.1f}%)放大涨势【资金放大器{rollover_note}】",
            "减仓上行": f"空头回补减仓(持仓{v.oi_chg_pct:+.1f}%)推动反弹【空平驱动{rollover_note}】",
        }
        flow_role = flow_map.get(v.oi_flow_tag, f"量仓平稳(持仓{v.oi_chg_pct:+.1f}%){rollover_note}")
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
    anomalies: list[VarietyTechnicals] | None = None,
    warnings: list[str] | None = None,
) -> CommodityCloseReport:
    """Deterministic anomaly-focused fallback report when LLM API is unavailable or disabled."""
    global_varieties = list(global_varieties or [])
    cross_ratios = list(cross_ratios or [])
    anomalies = list(anomalies) if anomalies is not None else detect_daily_anomalies(varieties, global_varieties)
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

    focus_varieties: list[dict[str, Any]] = []
    for v in anomalies[:6]:
        news_list = flashes_by_symbol.get(v.symbol, [])
        if news_list:
            news_txt = f"[{news_list[0].time_str} {news_list[0].source_tier}/{news_list[0].source}] {news_list[0].content[:140]}"
            driver_type = "事件与消息催化"
        else:
            news_txt = "检索窗口内未见明确单品种突发消息，主要受板块联动与盘面资金/技术破位驱动。"
            driver_type = "资金与技术驱动"
        focus_varieties.append(
            {
                "symbol": v.symbol,
                "related_symbols": [],
                "name": v.name,
                "driver_type": driver_type,
                "news_driver": news_txt,
                "tech_comment": "",
                "watch_point": f"【推断】跟踪量仓延续性，关键支撑 {v.support}，阻力 {v.resistance}。",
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
        anomalies=anomalies,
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
    anomalies: list[VarietyTechnicals] | None = None,
    use_llm: bool = True,
    model_override: str | None = None,
) -> CommodityCloseReport:
    """Summarize daily anomalous varieties and their targeted marginal drivers in 1 LLM call."""
    warnings: list[str] = []
    global_varieties = list(global_varieties or [])
    cross_ratios = list(cross_ratios or [])
    anomalies = list(anomalies) if anomalies is not None else detect_daily_anomalies(varieties, global_varieties)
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
            anomalies=anomalies,
            warnings=warnings,
        )

    sector_stats = _compute_sector_stats(varieties, sector_order)
    sec_map = {s["sector"]: s for s in sector_stats}
    global_map = {g.symbol: g for g in global_varieties}
    anomaly_symbols = [v.symbol for v in anomalies]

    # Build compact payload focused strictly on today's anomalous varieties & their targeted causal news
    eligible_flashes = [
        fl for fl in flashes if fl.evidence_type != "机构观点/远期预期"
    ]
    top_flashes: list[dict[str, Any]] = []
    seen_flash_ids: set[str] = set()
    # 1) Targeted anomaly attribution items & hard-fact official items matched to anomalous varieties first
    for sym in anomaly_symbols:
        for fl in flashes_by_symbol.get(sym, [])[:4]:
            if fl.news_id not in seen_flash_ids and len(top_flashes) < 34:
                seen_flash_ids.add(fl.news_id)
                top_flashes.append(fl.to_prompt_dict())
    # 2) Systemic macro / geopolitical flashes (e.g. Fed rate hike, ceasefire, USD, tariffs) up to 46 total
    for fl in eligible_flashes:
        if len(top_flashes) >= 46:
            break
        if fl.news_id not in seen_flash_ids and (
            not fl.matched_symbols
            or any(s in anomaly_symbols for s in fl.matched_symbols)
            or fl.source_tier in ("异动定向归因", "官方/数据直报", "官方/交易所")
        ):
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

    payload_data = {
        "market_date": market_date,
        "lookback_hours": lookback_hours,
        "valid_anomaly_symbols": anomaly_symbols,
        "macro_anchors": [
            {
                "name": a.name,
                "close": a.close,
                "chg_1d_pct": round(a.chg_1d_pct, 2),
                "chg_5d_pct": round(a.chg_5d_pct, 2),
            }
            for a in macro_anchors
        ],
        "sector_context": sector_stats,
        "anomalous_varieties_detail": [_with_audit(v) for v in anomalies],
        "global_benchmarks_context": [
            {
                "symbol": g.symbol,
                "name": g.name,
                "chg_1d_pct": round(g.chg_1d_pct, 2),
                "prev_1d_pct": round(g.prev_1d_pct, 2),
                "chg_5d_pct": round(g.chg_5d_pct, 2),
            }
            for g in global_varieties
        ],
        "targeted_and_official_news": top_flashes,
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
                    "请仅针对以下当日显著异动品种及其定向检索归因信息流，输出【每日商品异动与驱动复盘】JSON（同源产业链异动请合并成一张卡片）：\n"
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
            anomalies=anomalies,
            warnings=warnings,
        )

    valid_symbols = {v.symbol for v in varieties} | {g.symbol for g in global_varieties}
    exec_summary = [
        str(x).strip() for x in parsed.get("executive_summary", []) if str(x).strip()
    ]
    sector_summaries: list[dict[str, str]] = []
    focus_varieties: list[dict[str, Any]] = []
    for row in parsed.get("focus_varieties") or []:
        if not isinstance(row, dict):
            continue
        prim_sym = str(row.get("symbol", "")).strip().upper()
        raw_rel = row.get("related_symbols") or []
        rel_syms = [
            str(s).strip().upper()
            for s in (raw_rel if isinstance(raw_rel, list) else [])
            if str(s).strip().upper() in valid_symbols
            and str(s).strip().upper() != prim_sym
        ]
        if prim_sym not in valid_symbols and rel_syms:
            prim_sym = rel_syms.pop(0)
        if prim_sym not in valid_symbols:
            continue
        focus_varieties.append(
            {
                "symbol": prim_sym,
                "related_symbols": rel_syms,
                "name": str(row.get("name", "")).strip(),
                "driver_type": str(row.get("driver_type", "")).strip() or "综合异动",
                "news_driver": str(row.get("news_driver", "")).strip(),
                "tech_comment": "",
                "watch_point": str(row.get("watch_point", "")).strip(),
            }
        )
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
        anomalies=anomalies,
        source_notes=source_notes,
        warnings=warnings,
    )
