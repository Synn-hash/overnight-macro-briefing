"""Render concise, mobile-friendly plain-text briefings (and optional HTML archive)."""

from __future__ import annotations

import html

from .models import (
    CATEGORY_LABELS,
    CATEGORY_ORDER,
    BriefingReport,
    format_bjt,
)

SEP = "━━━━━━━━━━━━━━━━━━━━━━━━"


def build_subject(report: BriefingReport) -> str:
    """Build a concise email subject line."""
    date_str = format_bjt(report.generated_at)[:10]
    counts = {
        cat: len(report.entries_by_category.get(cat, [])) for cat in CATEGORY_ORDER
    }
    extra_parts: list[str] = []
    if report.global_commodities:
        wti = next((q for q in report.global_commodities if q.symbol == "CL=F"), None)
        gold = next((q for q in report.global_commodities if q.symbol == "GC=F"), None)
        if wti and gold:
            extra_parts.append(f"WTI {wti.chg_1d_pct:+.1f}%/金 {gold.chg_1d_pct:+.1f}%")
    if report.ai_quotes:
        avg_1d = sum(q.chg_1d_pct for q in report.ai_quotes) / len(report.ai_quotes)
        extra_parts.append(f"AI {avg_1d:+.1f}%")
    suffix = " | " + " · ".join(extra_parts) if extra_parts else ""
    return (
        f"早盘精简提示 ({date_str}){suffix} "
        f"[政{counts['trump']+counts['fed']+counts['treasury']}·中东{counts['middle_east']}]"
    )


def _is_notable_alert(alert: str) -> bool:
    return any(k in alert for k in ("突破", "跌破", "上穿", "显著"))


def render_plain_text(report: BriefingReport, *, compact: bool = False) -> str:
    """Render a clean, scannable plain-text morning briefing optimized for phone email reading."""
    date_str = format_bjt(report.generated_at)[:10]
    mode_label = report.llm_model if report.used_llm else "规则直出"

    lines: list[str] = [
        f"隔夜宏观、商品与 AI 早盘提示（{date_str}）",
        f"窗口：{format_bjt(report.window_start)} ～ {format_bjt(report.window_end)}（近{report.lookback_hours}h｜{mode_label}）",
        SEP,
        "一、核心结论",
    ]
    for idx, bullet in enumerate(report.executive_summary[:4], start=1):
        lines.append(f"{idx}. {bullet}")

    # Combine morning open mapping (and fallback to asset_implications if present)
    mappings = report.morning_open_mapping or report.asset_implications
    if mappings:
        lines.append("")
        lines.append("二、09:00 早盘开盘与跨资产提示")
        for item in mappings[:5]:
            lines.append(f"• {item}")

    if report.global_commodities:
        trade_date = report.global_commodities[0].trade_date
        lines.append("")
        lines.append(SEP)
        lines.append(f"三、海外重点商品隔夜走势（{trade_date} 收盘）")
        for note in report.commodity_commentary[:2]:
            lines.append(f"• {note}")
        lines.append("")
        for q in report.global_commodities:
            alert_part = f"  [{q.tech_alert}]" if _is_notable_alert(q.tech_alert) else ""
            map_part = f" -> {q.domestic_map}" if (q.group != "宏观锚" and q.domestic_map) else ""
            lines.append(
                f"  {q.name}  {q.close:,.2f}  日{q.chg_1d_pct:+.2f}% / 5日{q.chg_5d_pct:+.2f}%{alert_part}{map_part}"
            )

    if report.ai_quotes:
        trade_date = report.ai_quotes[0].trade_date
        avg_1d = sum(q.chg_1d_pct for q in report.ai_quotes) / len(report.ai_quotes)
        up_cnt = sum(1 for q in report.ai_quotes if q.chg_1d_pct > 0)
        dn_cnt = sum(1 for q in report.ai_quotes if q.chg_1d_pct < 0)
        lines.append("")
        lines.append(SEP)
        lines.append(
            f"四、AI 核心资产隔夜变化（{trade_date}｜{up_cnt}涨{dn_cnt}跌，均{avg_1d:+.2f}%）"
        )
        for note in report.ai_commentary[:2]:
            lines.append(f"• {note}")
        lines.append("")
        # Sort by absolute daily move so biggest movers stand out, or keep clean group order
        for q in report.ai_quotes:
            lines.append(
                f"  {q.name}({q.symbol})  ${q.close:,.2f}  日{q.chg_1d_pct:+.2f}% / 5日{q.chg_5d_pct:+.2f}%"
            )

    lines.append("")
    lines.append(SEP)
    lines.append("五、隔夜宏观与中东要闻精选")

    max_per_cat = 2 if compact else 3
    any_news = False
    for cat in CATEGORY_ORDER:
        label = CATEGORY_LABELS[cat]
        entries = report.entries_by_category.get(cat, [])[:max_per_cat]
        if not entries:
            continue
        any_news = True
        lines.append("")
        lines.append(f"【{label}】")
        for idx, entry in enumerate(entries, start=1):
            t_short = entry.time_bjt[5:16] if len(entry.time_bjt) >= 16 else entry.time_bjt
            lines.append(f"{idx}. [{entry.policy_bias}] {entry.headline_zh}（{t_short}）")
            if entry.fact_summary:
                lines.append(f"   {entry.fact_summary}")
            # Keep short direct URLs (official/primary wires); skip long 200+ char Google News redirect blobs in plain text
            if entry.url and "news.google.com/rss/articles/" not in entry.url and len(entry.url) <= 130:
                lines.append(f"   来源：{entry.source_name} | {entry.url}")
            else:
                lines.append(f"   来源：{entry.source_name}")

    if not any_news:
        lines.append("本时间窗口内无新增重点政策与地缘记录。")

    failed_sources = [s for s in report.source_statuses if not s.ok]
    if report.warnings or failed_sources:
        lines.append("")
        lines.append(SEP)
        lines.append("运行提示：")
        for warn in report.warnings:
            lines.append(f"• {warn}")
        for src in failed_sources:
            lines.append(f"• 抓取失败：{src.source_name}（{src.error[:80]}）")

    lines.append("")
    lines.append("注：事实以原文链接为准；开盘映射与推断仅供投研参考，不构成投资建议。")
    return "\n".join(lines).strip() + "\n"


def render_markdown(report: BriefingReport, *, compact: bool = False) -> str:
    """Backwards-compatible alias returning the clean plain-text briefing."""
    return render_plain_text(report, compact=compact)


def render_html(report: BriefingReport) -> str:
    """Minimal pre-formatted HTML wrapper kept for PushPlus/browser preview compatibility."""
    esc = html.escape
    text = render_plain_text(report, compact=False)
    return (
        "<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'>"
        f"<title>{esc(build_subject(report))}</title></head>"
        "<body style='font-family:-apple-system,BlinkMacSystemFont,PingFang SC,Microsoft YaHei,monospace;"
        "line-height:1.7;max-width:760px;margin:16px auto;padding:0 14px;color:#111827;'>"
        f"<pre style='white-space:pre-wrap;word-wrap:break-word;font-family:inherit;font-size:14px;'>{esc(text)}</pre>"
        "</body></html>"
    )
