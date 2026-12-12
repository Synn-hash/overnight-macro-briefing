"""Concise, mobile-friendly plain-text renderer for the daily post-close commodity report."""

from __future__ import annotations

import html

from .commodity_market import VarietyTechnicals
from .commodity_summarizer import CommodityCloseReport
from .models import format_bjt

SEP = "━━━━━━━━━━━━━━━━━━━━━━━━"


def build_commodity_subject(report: CommodityCloseReport) -> str:
    up_cnt = sum(1 for v in report.varieties if v.chg_1d_pct > 0)
    dn_cnt = sum(1 for v in report.varieties if v.chg_1d_pct < 0)
    strong_b = sum(1 for v in report.varieties if v.tech_score >= 45)
    strong_s = sum(1 for v in report.varieties if v.tech_score <= -45)
    return (
        f"商品盘后精简复盘 ({report.market_date}) | "
        f"国内{up_cnt}涨{dn_cnt}跌 · 强多{strong_b}/强空{strong_s}"
    )


def _fmt_price(val: float) -> str:
    if val >= 1000:
        return f"{val:,.0f}"
    if val >= 100:
        return f"{val:,.1f}"
    return f"{val:,.2f}"


def _format_rank_line(v: VarietyTechnicals) -> str:
    oi_part = f" 仓{v.oi_chg_pct:+.1f}%" if v.market == "domestic" else ""
    extra = f"·{v.regime_tag}" if v.regime_tag in ("强趋势", "低波蓄势") else ""
    return (
        f"  {v.name}({v.symbol})  {_fmt_price(v.close)}  "
        f"日{v.chg_1d_pct:+.2f}% / 5日{v.chg_5d_pct:+.2f}%{oi_part}  "
        f"[{v.tech_grade}{v.tech_score:+d}｜{v.ma_alignment}｜ADX{v.adx14:.0f}{extra}]"
    )


def render_commodity_plain_text(report: CommodityCloseReport) -> str:
    """Render a scannable, concise plain-text post-close briefing (~1500-2000 chars)."""
    all_vars = list(report.varieties) + list(report.global_varieties)
    v_map: dict[str, VarietyTechnicals] = {v.symbol: v for v in all_vars}

    up_cnt = sum(1 for v in report.varieties if v.chg_1d_pct > 0)
    dn_cnt = sum(1 for v in report.varieties if v.chg_1d_pct < 0)
    strong_b = sum(1 for v in report.varieties if v.tech_score >= 45)
    strong_s = sum(1 for v in report.varieties if v.tech_score <= -45)
    g_up = sum(1 for g in report.global_varieties if g.chg_1d_pct > 0)
    g_dn = sum(1 for g in report.global_varieties if g.chg_1d_pct < 0)
    mode_txt = report.llm_model if report.used_llm else "量化直出"

    lines: list[str] = [
        f"国内外大宗商品盘后复盘（{report.market_date} 收盘）",
        f"国内{len(report.varieties)}品种：{up_cnt}涨{dn_cnt}跌（强多{strong_b}/强空{strong_s}）｜海外{len(report.global_varieties)}基准：{g_up}涨{g_dn}跌｜{mode_txt}",
        SEP,
        "一、核心结论",
    ]
    for idx, item in enumerate(report.executive_summary[:3], start=1):
        lines.append(f"{idx}. {item}")

    if report.cross_ratios or report.macro_anchors:
        lines.append("")
        lines.append("二、宏观锚与核心比价")
        if report.macro_anchors:
            anchor_str = " ｜ ".join(
                f"{a.name} {_fmt_price(a.close)}({a.chg_1d_pct:+.2f}%)"
                for a in report.macro_anchors
            )
            lines.append(f"• 外盘锚：{anchor_str}")
        for r in report.cross_ratios:
            lines.append(
                f"• {r.name}：{r.value:.2f}（5日{r.chg_5d_pct:+.1f}%｜60日分位 {r.pct_60d:.0f}%）"
            )

    if report.sector_summaries:
        lines.append("")
        lines.append(SEP)
        lines.append("三、板块强弱速览")
        for sec in report.sector_summaries:
            lines.append(f"• {sec['sector']}（{sec['bias']}）：{sec['comment']}")

    lines.append("")
    lines.append(SEP)
    lines.append(f"四、重点异动与驱动（Top {len(report.focus_varieties[:6])}）")
    for idx, fv in enumerate(report.focus_varieties[:6], start=1):
        v = v_map.get(fv["symbol"])
        if v:
            oi_txt = f" 仓{v.oi_chg_pct:+.1f}%({v.oi_flow_tag})" if v.market == "domestic" else ""
            head = (
                f"{idx}. {v.name}({v.symbol}) [{fv['driver_type']}]  "
                f"{_fmt_price(v.close)} 日{v.chg_1d_pct:+.2f}%/5日{v.chg_5d_pct:+.2f}%{oi_txt}  "
                f"评分{v.tech_score:+d}({v.tech_grade})"
            )
        else:
            head = f"{idx}. {fv['name']}({fv['symbol']}) [{fv['driver_type']}]"
        lines.append(head)
        lines.append(f"   驱动：{fv['news_driver']}")
        lines.append(f"   形态：{fv['tech_comment']}")
        lines.append(f"   观察：{fv['watch_point']}")

    lines.append("")
    lines.append(SEP)
    lines.append("五、技术形态强弱榜（替代大表，聚焦关键极值）")

    top_bulls = sorted(report.varieties, key=lambda x: -x.tech_score)[:6]
    top_bears = sorted(report.varieties, key=lambda x: x.tech_score)[:6]
    lines.append("【强势多头 Top 6】")
    for v in top_bulls:
        lines.append(_format_rank_line(v))

    lines.append("")
    lines.append("【强势空头 Top 6】")
    for v in top_bears:
        lines.append(_format_rank_line(v))

    hl = report.signal_highlights
    squeeze_items = hl.get("squeeze_breakout_watch", [])[:3]
    div_items = hl.get("divergence_watch", [])[:3]
    if squeeze_items:
        lines.append("")
        lines.append("【低波蓄势 / 变盘预警】")
        for s in squeeze_items:
            lines.append(f"• {s}")
    if div_items:
        lines.append("")
        lines.append("【背离与超买超卖提示】")
        for d in div_items:
            lines.append(f"• {d}")

    if report.global_varieties:
        lines.append("")
        lines.append("【海外核心商品速览】")
        for g in sorted(report.global_varieties, key=lambda x: -x.tech_score):
            lines.append(_format_rank_line(g))

    if report.flashes:
        lines.append("")
        lines.append(SEP)
        lines.append("六、官方与核心快讯精选（Top 8）")
        for fl in report.flashes[:8]:
            tag = "、".join(fl.matched_symbols[:2]) if fl.matched_symbols else "宏观"
            lines.append(
                f"• [{fl.time_str} {fl.source_tier}|{tag}] {fl.content[:130]}"
            )

    if report.warnings:
        lines.append("")
        lines.append("运行提示：" + "；".join(report.warnings))

    lines.append("")
    lines.append(
        f"生成：{format_bjt(report.generated_at)}｜注：技术评分基于主力日线量化合成，推断仅供投研参考，不构成投资建议。"
    )
    return "\n".join(lines).strip() + "\n"


def render_commodity_markdown(report: CommodityCloseReport) -> str:
    """Backwards-compatible alias returning clean plain-text post-close briefing."""
    return render_commodity_plain_text(report)


def render_commodity_html(report: CommodityCloseReport) -> str:
    """Minimal pre-formatted HTML wrapper kept for compatibility."""
    esc = html.escape
    text = render_commodity_plain_text(report)
    return (
        "<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'>"
        f"<title>{esc(build_commodity_subject(report))}</title></head>"
        "<body style='font-family:-apple-system,BlinkMacSystemFont,PingFang SC,Microsoft YaHei,monospace;"
        "line-height:1.7;max-width:780px;margin:16px auto;padding:0 14px;color:#111827;'>"
        f"<pre style='white-space:pre-wrap;word-wrap:break-word;font-family:inherit;font-size:14px;'>{esc(text)}</pre>"
        "</body></html>"
    )
