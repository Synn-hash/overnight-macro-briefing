"""Render concise, high-hierarchy HTML (primary email) and plain-text morning briefings."""

from __future__ import annotations

import html
import re

from .models import (
    BJT,
    CATEGORY_LABELS,
    CATEGORY_ORDER,
    BriefingReport,
    format_bjt,
)

SEP = "━━━━━━━━━━━━━━━━━━━━━━━━"
WECHAT_MORNING_DISCLAIMER = "（仅信息梳理，供内部参考，须进一步核实，不构成任何投资建议，请勿外传）"
MAINLINE_LABELS = (
    "宏观政策主线：",
    "海外商品与中东地缘主线：",
    "AI资产主线：",
)


def build_wechat_morning_subject(report: BriefingReport) -> str:
    """Build clean YYMMDD subject matching the fixed WeChat morning template."""
    yymmdd = report.generated_at.astimezone(BJT).strftime("%y%m%d")
    return f"隔夜宏观与市场早报（{yymmdd}）"


def render_wechat_morning_text(report: BriefingReport) -> str:
    """Render exact fixed WeChat/email plain-text template requested by user."""
    yymmdd = report.generated_at.astimezone(BJT).strftime("%y%m%d")
    blocks: list[str] = [f"[太阳]隔夜宏观与市场早报（{yymmdd}）"]

    strip_mainline_re = re.compile(
        r"^(?:\d+[、.\s]*)?(?:宏观政策(?:主线)?|海外商品与(?:中东)?地缘(?:主线)?|AI\s*资产(?:主线)?)[：:]\s*"
    )
    for idx, raw_bullet in enumerate(report.executive_summary[:3], start=1):
        cleaned = strip_mainline_re.sub("", raw_bullet.strip())
        label = MAINLINE_LABELS[idx - 1] if idx <= len(MAINLINE_LABELS) else ""
        blocks.append(f"{idx}、{label}{cleaned}")

    mappings = report.morning_open_mapping or report.asset_implications
    for raw_map in mappings[:4]:
        m = re.sub(r"^[•\-\*\s]+", "", raw_map.strip())
        if not m:
            continue
        if not m.startswith("【推断】"):
            m = f"【推断】{m}"
        blocks.append(m)

    blocks.append(WECHAT_MORNING_DISCLAIMER)
    return "\n\n".join(blocks) + "\n"


def _pct_color(val: float) -> str:
    if val > 0.05:
        return "#b91c1c"
    if val < -0.05:
        return "#15803d"
    return "#4b5563"


def _is_notable_alert(alert: str) -> bool:
    return any(k in alert for k in ("突破", "跌破", "上穿", "显著"))


def _alert_badge_style(alert: str) -> tuple[str, str]:
    if "新高" in alert or "上穿" in alert or "大涨" in alert:
        return ("#991b1b", "#fee2e2")
    if "新低" in alert or "跌破" in alert or "大跌" in alert:
        return ("#166534", "#dcfce7")
    return ("#6b7280", "#f3f4f6")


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


def render_plain_text(report: BriefingReport, *, compact: bool = False) -> str:
    """Render concise plain-text fallback."""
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
        for q in report.ai_quotes:
            lines.append(
                f"  {q.name}({q.symbol})  ${q.close:,.2f}  日{q.chg_1d_pct:+.2f}% / 5日{q.chg_5d_pct:+.2f}%"
            )

    lines.append("")
    lines.append(SEP)
    lines.append("五、隔夜宏观与中东要闻精选")

    max_per_cat = 2 if compact else 3
    for cat in CATEGORY_ORDER:
        label = CATEGORY_LABELS[cat]
        entries = report.entries_by_category.get(cat, [])[:max_per_cat]
        if not entries:
            continue
        lines.append("")
        lines.append(f"【{label}】")
        for idx, entry in enumerate(entries, start=1):
            t_short = entry.time_bjt[5:16] if len(entry.time_bjt) >= 16 else entry.time_bjt
            lines.append(f"{idx}. [{entry.policy_bias}] {entry.headline_zh}（{t_short}）")
            if entry.fact_summary:
                lines.append(f"   {entry.fact_summary}")
            if entry.url and "news.google.com/rss/articles/" not in entry.url and len(entry.url) <= 130:
                lines.append(f"   来源：{entry.source_name} | {entry.url}")
            else:
                lines.append(f"   来源：{entry.source_name}")

    lines.append("")
    lines.append("注：事实以原文链接为准；开盘映射与推断仅供投研参考，不构成投资建议。")
    return "\n".join(lines).strip() + "\n"


def render_markdown(report: BriefingReport, *, compact: bool = False) -> str:
    return render_plain_text(report, compact=compact)


def render_html(report: BriefingReport) -> str:
    """Render clean initial-style HTML morning briefing with streamlined details below Core Conclusions."""
    esc = html.escape
    date_str = format_bjt(report.generated_at)[:10]
    mode_label = report.llm_model if report.used_llm else "规则直出"

    # Initial V1 clean white Core Conclusions card
    exec_html = "".join(
        f'<li style="margin:7px 0;line-height:1.7;color:#1f2937;">{esc(bullet)}</li>'
        for bullet in report.executive_summary[:4]
    )

    # Clean V1 slate-tinted Cross-Asset / 09:00 Opening Mapping card
    mappings = report.morning_open_mapping or report.asset_implications
    mapping_html = ""
    if mappings:
        map_rows = "".join(
            f'<li style="margin:6px 0;font-size:13.5px;color:#374151;line-height:1.65;">{esc(m)}</li>'
            for m in mappings[:4]
        )
        mapping_html = (
            '<div style="background:#f8fafc;border:1px solid #cbd5e1;border-radius:8px;'
            'padding:14px 18px;margin-top:14px;">'
            '<div style="font-size:15px;font-weight:700;color:#0f172a;margin-bottom:6px;">二、09:00 早盘开盘与跨资产提示</div>'
            f'<ul style="margin:0;padding-left:18px;">{map_rows}</ul>'
            "</div>"
        )

    # Streamlined Global Commodities block: 1 driver line + clean compact table
    global_comm_html = ""
    if report.global_commodities:
        trade_date = report.global_commodities[0].trade_date
        comm_only = [q for q in report.global_commodities if q.group != "宏观锚"]
        up_c = sum(1 for q in comm_only if q.chg_1d_pct > 0)
        dn_c = sum(1 for q in comm_only if q.chg_1d_pct < 0)
        driver_line = report.commodity_commentary[0] if report.commodity_commentary else ""
        notes_html = (
            f'<div style="font-size:13px;color:#374151;line-height:1.6;margin:0 0 8px;"><b>核心驱动：</b>{esc(driver_line)}</div>'
            if driver_line
            else ""
        )
        gc_rows: list[str] = []
        for q in report.global_commodities:
            c1 = _pct_color(q.chg_1d_pct)
            c5 = _pct_color(q.chg_5d_pct)
            if _is_notable_alert(q.tech_alert):
                afg, abg = _alert_badge_style(q.tech_alert)
                alert_cell = f'<span style="padding:2px 6px;border-radius:4px;background:{abg};color:{afg};font-size:11px;font-weight:600;">{esc(q.tech_alert)}</span>'
            else:
                alert_cell = '<span style="color:#9ca3af;font-size:11px;">—</span>'
            gc_rows.append(
                "<tr>"
                f'<td style="padding:5px 8px;border-bottom:1px solid #e5e7eb;font-size:12.5px;font-weight:600;color:#111827;white-space:nowrap;">{esc(q.name)}</td>'
                f'<td style="padding:5px 8px;border-bottom:1px solid #e5e7eb;font-size:12.5px;text-align:right;color:#111827;">{q.close:,.2f}</td>'
                f'<td style="padding:5px 8px;border-bottom:1px solid #e5e7eb;font-size:12.5px;text-align:right;font-weight:700;color:{c1};">{q.chg_1d_pct:+.2f}%</td>'
                f'<td style="padding:5px 8px;border-bottom:1px solid #e5e7eb;font-size:12px;text-align:right;color:{c5};">{q.chg_5d_pct:+.2f}%</td>'
                f'<td style="padding:5px 6px;border-bottom:1px solid #e5e7eb;text-align:center;white-space:nowrap;">{alert_cell}</td>'
                f'<td style="padding:5px 8px;border-bottom:1px solid #e5e7eb;font-size:11.5px;color:#475569;white-space:nowrap;">{esc(q.domestic_map)}</td>'
                "</tr>"
            )
        global_comm_html = f"""
        <div style="margin-top:20px;">
          <div style="display:flex;align-items:center;border-bottom:2px solid #e5e7eb;padding-bottom:6px;margin-bottom:8px;">
            <span style="font-size:15px;font-weight:700;color:#111827;">三、海外重点商品隔夜走势</span>
            <span style="margin-left:8px;font-size:11.5px;padding:2px 8px;border-radius:10px;background:#fef3c7;color:#92400e;font-weight:600;">{esc(trade_date)} · {up_c}涨{dn_c}跌</span>
          </div>
          {notes_html}
          <div style="overflow-x:auto;">
            <table style="width:100%;border-collapse:collapse;background:#ffffff;border:1px solid #e5e7eb;">
              <thead>
                <tr style="background:#f3f4f6;">
                  <th style="padding:6px 8px;text-align:left;font-size:11.5px;color:#374151;">海外基准</th>
                  <th style="padding:6px 8px;text-align:right;font-size:11.5px;color:#374151;">收盘</th>
                  <th style="padding:6px 8px;text-align:right;font-size:11.5px;color:#374151;">隔夜 1D</th>
                  <th style="padding:6px 8px;text-align:right;font-size:11.5px;color:#374151;">5D</th>
                  <th style="padding:6px 6px;text-align:center;font-size:11.5px;color:#374151;">异动信号</th>
                  <th style="padding:6px 8px;text-align:left;font-size:11.5px;color:#374151;">国内映射</th>
                </tr>
              </thead>
              <tbody>{"".join(gc_rows)}</tbody>
            </table>
          </div>
        </div>
        """

    # Streamlined AI Assets block: 1 catalyst line + clean compact table
    ai_block_html = ""
    if report.ai_quotes:
        trade_date = report.ai_quotes[0].trade_date
        avg_1d = sum(q.chg_1d_pct for q in report.ai_quotes) / len(report.ai_quotes)
        up_cnt = sum(1 for q in report.ai_quotes if q.chg_1d_pct > 0)
        dn_cnt = sum(1 for q in report.ai_quotes if q.chg_1d_pct < 0)
        avg_color = _pct_color(avg_1d)
        ai_driver = report.ai_commentary[0] if report.ai_commentary else ""
        ai_notes_html = (
            f'<div style="font-size:13px;color:#374151;line-height:1.6;margin:0 0 8px;"><b>核心催化：</b>{esc(ai_driver)}</div>'
            if ai_driver
            else ""
        )
        ai_rows: list[str] = []
        for q in report.ai_quotes:
            c1 = _pct_color(q.chg_1d_pct)
            c5 = _pct_color(q.chg_5d_pct)
            ai_rows.append(
                "<tr>"
                f'<td style="padding:5px 8px;border-bottom:1px solid #e5e7eb;font-size:12.5px;font-weight:600;color:#111827;">{esc(q.name)} <span style="color:#9ca3af;font-weight:400;">{esc(q.symbol)}</span></td>'
                f'<td style="padding:5px 8px;border-bottom:1px solid #e5e7eb;font-size:12.5px;text-align:right;color:#111827;">${q.close:,.2f}</td>'
                f'<td style="padding:5px 8px;border-bottom:1px solid #e5e7eb;font-size:12.5px;text-align:right;font-weight:700;color:{c1};">{q.chg_1d_pct:+.2f}%</td>'
                f'<td style="padding:5px 8px;border-bottom:1px solid #e5e7eb;font-size:12px;text-align:right;color:{c5};">{q.chg_5d_pct:+.2f}%</td>'
                "</tr>"
            )
        ai_block_html = f"""
        <div style="margin-top:20px;">
          <div style="display:flex;align-items:center;border-bottom:2px solid #e5e7eb;padding-bottom:6px;margin-bottom:8px;">
            <span style="font-size:15px;font-weight:700;color:#111827;">四、AI 核心资产隔夜变化</span>
            <span style="margin-left:8px;font-size:11.5px;padding:2px 8px;border-radius:10px;background:#eef2ff;color:#3730a3;font-weight:600;">{esc(trade_date)} · {up_cnt}涨{dn_cnt}跌 · 均 <span style="color:{avg_color};">{avg_1d:+.2f}%</span></span>
          </div>
          {ai_notes_html}
          <div style="overflow-x:auto;">
            <table style="width:100%;border-collapse:collapse;background:#ffffff;border:1px solid #e5e7eb;">
              <thead>
                <tr style="background:#f3f4f6;">
                  <th style="padding:6px 8px;text-align:left;font-size:11.5px;color:#374151;">标的</th>
                  <th style="padding:6px 8px;text-align:right;font-size:11.5px;color:#374151;">收盘</th>
                  <th style="padding:6px 8px;text-align:right;font-size:11.5px;color:#374151;">隔夜 1D</th>
                  <th style="padding:6px 8px;text-align:right;font-size:11.5px;color:#374151;">5D</th>
                </tr>
              </thead>
              <tbody>{"".join(ai_rows)}</tbody>
            </table>
          </div>
        </div>
        """

    # Streamlined News Digest (Top 2 per category, 1 line per item)
    badge_colors = {
        "trump": ("#991b1b", "#fef2f2"),
        "fed": ("#1e3a8a", "#eff6ff"),
        "treasury": ("#065f46", "#ecfdf5"),
        "middle_east": ("#b45309", "#fffbeb"),
    }
    news_blocks: list[str] = []
    for cat in CATEGORY_ORDER:
        entries = report.entries_by_category.get(cat, [])[:2]
        if not entries:
            continue
        label = CATEGORY_LABELS[cat]
        fg, bg = badge_colors[cat]
        item_html: list[str] = []
        for entry in entries:
            t_short = entry.time_bjt[5:16] if len(entry.time_bjt) >= 16 else entry.time_bjt
            link_html = (
                f' <a href="{esc(entry.url)}" target="_blank" style="color:#1d4ed8;text-decoration:none;">[原文]</a>'
                if entry.url
                else ""
            )
            item_html.append(
                f'<div style="padding:7px 0;border-bottom:1px dashed #e5e7eb;">'
                f'<div style="font-size:13.5px;font-weight:600;color:#111827;line-height:1.5;">'
                f'<span style="display:inline-block;padding:1px 6px;border-radius:3px;background:{bg};color:{fg};font-size:11px;font-weight:600;margin-right:6px;">{esc(entry.policy_bias)}</span>'
                f'{esc(entry.headline_zh)}'
                f'<span style="font-size:11px;color:#9ca3af;font-weight:400;margin-left:6px;">{esc(t_short)}</span>'
                f"</div>"
                f'<div style="font-size:13px;color:#374151;line-height:1.58;margin-top:2px;">'
                f'{esc(entry.fact_summary)} <span style="font-size:11px;color:#6b7280;">（{esc(entry.source_name)}）</span>{link_html}'
                f"</div>"
                f"</div>"
            )
        news_blocks.append(
            f'<div style="border-left:3px solid {fg};background:#ffffff;border-radius:0 6px 6px 0;'
            f'padding:9px 14px;margin:10px 0;box-shadow:0 1px 2px rgba(0,0,0,0.03);">'
            f'<div style="font-size:12.5px;font-weight:700;color:{fg};margin-bottom:2px;">{esc(label)}</div>'
            f'{"".join(item_html)}'
            f"</div>"
        )

    news_section_html = ""
    if news_blocks:
        news_section_html = (
            '<div style="margin-top:20px;">'
            '<div style="font-size:15px;font-weight:700;color:#111827;border-bottom:2px solid #e5e7eb;padding-bottom:6px;margin-bottom:8px;">五、隔夜要闻精选</div>'
            f'{"".join(news_blocks)}'
            "</div>"
        )

    failed_sources = [s for s in report.source_statuses if not s.ok]
    alert_footer = ""
    if report.warnings or failed_sources:
        errs = list(report.warnings) + [f"抓取失败：{s.source_name}" for s in failed_sources]
        alert_footer = (
            '<div style="margin-top:14px;padding:8px 12px;background:#fffbeb;border:1px solid #fde68a;'
            'border-radius:6px;font-size:11.5px;color:#92400e;">'
            f'运行提示：{"；".join(esc(x) for x in errs)}'
            "</div>"
        )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{esc(build_subject(report))}</title>
</head>
<body style="margin:0;padding:0;background:#f3f4f6;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif;">
  <div style="max-width:760px;margin:20px auto;background:#f9fafb;border:1px solid #e5e7eb;border-radius:10px;overflow:hidden;">
    <div style="background:#0f172a;color:#ffffff;padding:22px 24px;">
      <div style="font-size:12px;letter-spacing:1px;color:#94a3b8;text-transform:uppercase;">Overnight Macro, Commodities &amp; AI Briefing</div>
      <div style="font-size:21px;font-weight:700;margin-top:4px;">隔夜宏观与市场早报｜{esc(date_str)}</div>
      <div style="font-size:12px;color:#cbd5e1;margin-top:8px;">
        覆盖窗口：{esc(format_bjt(report.window_start))} ～ {esc(format_bjt(report.window_end))}（近 {report.lookback_hours} 小时 ｜ {esc(mode_label)}）
      </div>
    </div>

    <div style="padding:20px 24px;">
      <div style="background:#ffffff;border:1px solid #e5e7eb;border-radius:8px;padding:14px 18px;">
        <div style="font-size:15px;font-weight:700;color:#0f172a;margin-bottom:6px;">一、核心结论</div>
        <ul style="margin:0;padding-left:18px;font-size:14px;">
          {exec_html}
        </ul>
      </div>

      {mapping_html}

      {global_comm_html}

      {ai_block_html}

      {news_section_html}

      {alert_footer}

      <div style="margin-top:18px;font-size:11px;color:#9ca3af;line-height:1.6;">
        注：涨跌幅红涨绿跌着色，行情取自 Yahoo Finance 公开日线，事实以原文链接为准。（仅信息梳理，供内部参考，须进一步核实，不构成任何投资建议，请勿外传）
      </div>
    </div>
  </div>
</body>
</html>
"""
