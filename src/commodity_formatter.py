"""Concise, high-hierarchy HTML (primary email) and plain-text renderer for the post-close commodity report."""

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


def _pct_color(val: float) -> str:
    if val > 0.05:
        return "#b91c1c"
    if val < -0.05:
        return "#15803d"
    return "#4b5563"


def _grade_style(grade: str) -> tuple[str, str]:
    mapping = {
        "强势多头": ("#991b1b", "#fee2e2"),
        "偏多": ("#b45309", "#fef3c7"),
        "中性震荡": ("#374151", "#f3f4f6"),
        "偏空": ("#0f766e", "#ccfbf1"),
        "强势空头": ("#166534", "#dcfce7"),
    }
    return mapping.get(grade, ("#374151", "#f3f4f6"))


def _tier_style(tier: str) -> tuple[str, str]:
    mapping = {
        "官方/交易所": ("#991b1b", "#fee2e2"),
        "官方/数据直报": ("#991b1b", "#fee2e2"),
        "国际官方": ("#1e3a8a", "#dbeafe"),
        "行业权威": ("#065f46", "#d1fae5"),
        "财经权威": ("#3730a3", "#eef2ff"),
        "财经快讯": ("#4b5563", "#f3f4f6"),
    }
    return mapping.get(tier, ("#4b5563", "#f3f4f6"))


def _format_rank_line(v: VarietyTechnicals) -> str:
    oi_part = f" 仓{v.oi_chg_pct:+.1f}%" if v.market == "domestic" else ""
    extra = f"·{v.regime_tag}" if v.regime_tag in ("强趋势", "低波蓄势") else ""
    return (
        f"  {v.name}({v.symbol})  {_fmt_price(v.close)}  "
        f"日{v.chg_1d_pct:+.2f}% / 5日{v.chg_5d_pct:+.2f}%{oi_part}  "
        f"[{v.tech_grade}{v.tech_score:+d}｜{v.ma_alignment}｜ADX{v.adx14:.0f}{extra}]"
    )


def render_commodity_plain_text(report: CommodityCloseReport) -> str:
    """Render concise plain-text fallback."""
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

    if report.cross_ratios:
        lines.append("")
        lines.append("核心比价（60日分位）")
        for r in report.cross_ratios:
            lines.append(f"• {r.name}：{r.value:.2f}（5日{r.chg_5d_pct:+.1f}%｜60日分位 {r.pct_60d:.0f}%）")

    lines.append("")
    lines.append(f"二、重点异动与驱动（Top {len(report.focus_varieties[:5])}）")
    for idx, fv in enumerate(report.focus_varieties[:5], start=1):
        v = v_map.get(fv["symbol"])
        head = (
            f"{idx}. {v.name}({v.symbol}) [{fv['driver_type']}] {_fmt_price(v.close)} 日{v.chg_1d_pct:+.2f}% 评分{v.tech_score:+d}"
            if v
            else f"{idx}. {fv['name']}({fv['symbol']}) [{fv['driver_type']}]"
        )
        lines.append(head)
        lines.append(f"   驱动：{fv['news_driver']}")
        lines.append(f"   观察：{fv['watch_point']}")

    lines.append("")
    lines.append("三、强势多头 Top 5 / 强势空头 Top 5")
    for v in sorted(report.varieties, key=lambda x: -x.tech_score)[:5]:
        lines.append(_format_rank_line(v))
    for v in sorted(report.varieties, key=lambda x: x.tech_score)[:5]:
        lines.append(_format_rank_line(v))

    return "\n".join(lines).strip() + "\n"


def render_commodity_markdown(report: CommodityCloseReport) -> str:
    return render_commodity_plain_text(report)


def render_commodity_html(report: CommodityCloseReport) -> str:
    """Render initial-style clean HTML post-close briefing with zero redundant data recitation."""
    esc = html.escape
    all_vars = list(report.varieties) + list(report.global_varieties)
    v_map: dict[str, VarietyTechnicals] = {v.symbol: v for v in all_vars}
    up_cnt = sum(1 for v in report.varieties if v.chg_1d_pct > 0)
    dn_cnt = sum(1 for v in report.varieties if v.chg_1d_pct < 0)
    strong_b = sum(1 for v in report.varieties if v.tech_score >= 45)
    strong_s = sum(1 for v in report.varieties if v.tech_score <= -45)
    g_up = sum(1 for g in report.global_varieties if g.chg_1d_pct > 0)
    g_dn = sum(1 for g in report.global_varieties if g.chg_1d_pct < 0)
    mode_txt = report.llm_model if report.used_llm else "量化直出"

    # Initial V1 clean white Core Conclusions card
    exec_html = "".join(
        f'<li style="margin:7px 0;line-height:1.7;color:#1f2937;">{esc(bullet)}</li>'
        for bullet in report.executive_summary[:3]
    )

    # Compact Cross-Variety Ratio Strip (only 5 cells, 60D extreme highlighted)
    ratios_html = ""
    if report.cross_ratios:
        r_cells = []
        for r in report.cross_ratios:
            c5 = _pct_color(r.chg_5d_pct)
            extreme_bg = "#fff7ed" if (r.pct_60d >= 90 or r.pct_60d <= 10) else "#ffffff"
            r_cells.append(
                f'<td style="padding:7px 6px;border:1px solid #e5e7eb;background:{extreme_bg};text-align:center;">'
                f'<div style="font-size:11px;font-weight:600;color:#4b5563;">{esc(r.name)}</div>'
                f'<div style="font-size:14px;font-weight:700;color:#111827;margin-top:2px;">{r.value:.2f}</div>'
                f'<div style="font-size:11px;color:{c5};">5D {r.chg_5d_pct:+.1f}% · <b>{r.pct_60d:.0f}%分位</b></div>'
                f"</td>"
            )
        ratios_html = (
            '<div style="margin-top:14px;">'
            '<div style="font-size:12px;font-weight:600;color:#4b5563;margin-bottom:5px;">核心跨品种比价（60日分位）</div>'
            f'<table style="width:100%;border-collapse:collapse;"><tr>{"".join(r_cells)}</tr></table>'
            "</div>"
        )

    # Streamlined Top 5 Focus Varieties: metrics cleanly in header, ONLY 2 concise text lines (驱动 + 观察)
    focus_cards = []
    for fv in report.focus_varieties[:5]:
        v = v_map.get(fv["symbol"])
        if v:
            g_fg, g_bg = _grade_style(v.tech_grade)
            c_1d = _pct_color(v.chg_1d_pct)
            border_c = "#b91c1c" if v.tech_score >= 15 else "#15803d" if v.tech_score <= -15 else "#64748b"
            oi_txt = f" · {esc(v.oi_flow_tag)}" if (v.market == "domestic" and v.oi_flow_tag != "量仓平稳") else ""
            header_html = (
                f'<div style="font-size:13.5px;margin-bottom:5px;line-height:1.5;">'
                f'<b style="font-size:14.5px;color:#111827;">{esc(v.name)}</b> '
                f'<span style="font-size:11.5px;color:#6b7280;">{esc(v.symbol)}</span>&nbsp;&nbsp;'
                f'<b style="color:{c_1d};">{esc(_fmt_price(v.close))} ({v.chg_1d_pct:+.2f}%)</b>&nbsp;&nbsp;'
                f'<span style="padding:1px 6px;border-radius:4px;background:{g_bg};color:{g_fg};font-size:11px;font-weight:600;">{esc(v.tech_grade)} {v.tech_score:+d}</span>&nbsp;'
                f'<span style="padding:1px 6px;border-radius:4px;background:#eef2ff;color:#3730a3;font-size:11px;">{esc(fv["driver_type"])}</span>'
                f'<span style="font-size:11.5px;color:#6b7280;margin-left:6px;">{esc(v.ma_alignment)}{oi_txt} · 支撑 {esc(_fmt_price(v.support))} / 阻力 {esc(_fmt_price(v.resistance))}</span>'
                f"</div>"
            )
        else:
            border_c = "#64748b"
            header_html = f'<div style="font-size:14.5px;font-weight:700;color:#111827;margin-bottom:5px;">{esc(fv["name"])} ({esc(fv["symbol"])})</div>'

        focus_cards.append(
            f'<div style="border-left:3px solid {border_c};background:#ffffff;border-radius:0 6px 6px 0;'
            f'padding:10px 14px;margin:9px 0;box-shadow:0 1px 2px rgba(0,0,0,0.03);">'
            f"{header_html}"
            f'<div style="font-size:13px;color:#1f2937;line-height:1.6;"><b>驱动：</b>{esc(fv["news_driver"])}</div>'
            f'<div style="font-size:12.5px;color:#4b5563;line-height:1.6;margin-top:2px;"><b>观察：</b>{esc(fv["watch_point"])}</div>'
            f"</div>"
        )

    # Clean 6-column Leaderboard: Top 5 Bulls + Top 5 Bears + Top 8 Global Benchmarks
    def _rank_row(v: VarietyTechnicals) -> str:
        g_fg, g_bg = _grade_style(v.tech_grade)
        c1 = _pct_color(v.chg_1d_pct)
        c5 = _pct_color(v.chg_5d_pct)
        struct_txt = f"{v.ma_alignment}·{v.regime_tag}" if v.regime_tag in ("强趋势", "低波蓄势") else v.ma_alignment
        return (
            "<tr>"
            f'<td style="padding:5px 7px;border-bottom:1px solid #e5e7eb;font-size:12px;font-weight:600;color:#111827;white-space:nowrap;">{esc(v.name)} <span style="color:#9ca3af;font-weight:400;">{esc(v.symbol)}</span></td>'
            f'<td style="padding:5px 7px;border-bottom:1px solid #e5e7eb;font-size:12px;text-align:right;color:#111827;">{esc(_fmt_price(v.close))}</td>'
            f'<td style="padding:5px 7px;border-bottom:1px solid #e5e7eb;font-size:12px;text-align:right;font-weight:700;color:{c1};">{v.chg_1d_pct:+.2f}%</td>'
            f'<td style="padding:5px 7px;border-bottom:1px solid #e5e7eb;font-size:11.5px;text-align:right;color:{c5};">{v.chg_5d_pct:+.2f}%</td>'
            f'<td style="padding:5px 7px;border-bottom:1px solid #e5e7eb;font-size:11.5px;color:#374151;white-space:nowrap;">{esc(struct_txt)}</td>'
            f'<td style="padding:5px 7px;border-bottom:1px solid #e5e7eb;font-size:11px;text-align:center;white-space:nowrap;"><span style="padding:2px 6px;border-radius:4px;background:{g_bg};color:{g_fg};font-weight:600;">{esc(v.tech_grade)} {v.tech_score:+d}</span></td>'
            "</tr>"
        )

    top_bulls = sorted(report.varieties, key=lambda x: -x.tech_score)[:5]
    top_bears = sorted(report.varieties, key=lambda x: x.tech_score)[:5]
    lb_rows: list[str] = [
        '<tr style="background:#fef2f2;"><td colspan="6" style="padding:5px 8px;font-size:12px;font-weight:700;color:#991b1b;">国内强势多头 Top 5</td></tr>',
        *(_rank_row(v) for v in top_bulls),
        '<tr style="background:#f0fdf4;"><td colspan="6" style="padding:5px 8px;font-size:12px;font-weight:700;color:#166534;">国内强势空头 Top 5</td></tr>',
        *(_rank_row(v) for v in top_bears),
    ]
    if report.global_varieties:
        lb_rows.append(
            '<tr style="background:#fffbeb;"><td colspan="6" style="padding:5px 8px;font-size:12px;font-weight:700;color:#92400e;">海外核心商品基准</td></tr>'
        )
        lb_rows.extend(_rank_row(g) for g in sorted(report.global_varieties, key=lambda x: -x.tech_score))

    # Compact Signal Box (max 2 squeeze + 2 divergence)
    hl = report.signal_highlights
    sig_items: list[str] = []
    for x in hl.get("squeeze_breakout_watch", [])[:2]:
        sig_items.append(
            f'<li style="margin:4px 0;font-size:12.5px;color:#374151;line-height:1.55;"><b style="color:#b45309;">[低波蓄势]</b> {esc(x)}</li>'
        )
    for x in hl.get("divergence_watch", [])[:2]:
        sig_items.append(
            f'<li style="margin:4px 0;font-size:12.5px;color:#374151;line-height:1.55;"><b style="color:#4338ca;">[背离/极值]</b> {esc(x)}</li>'
        )
    signal_box_html = ""
    if sig_items:
        signal_box_html = (
            '<div style="margin-top:14px;background:#f8fafc;border:1px solid #cbd5e1;border-radius:8px;padding:12px 16px;">'
            '<div style="font-size:13.5px;font-weight:700;color:#0f172a;margin-bottom:4px;">变盘与极值信号提示</div>'
            f'<ul style="margin:0;padding-left:18px;">{"".join(sig_items)}</ul>'
            "</div>"
        )

    # Top 5 Official & Core Hard-Fact Flashes (diversified across symbols, max 2 per primary symbol)
    display_flashes = []
    sym_quota: dict[str, int] = {}
    for pool in (
        [f for f in report.flashes if f.evidence_type == "硬事实催化"],
        [
            f
            for f in report.flashes
            if f.evidence_type not in ("硬事实催化", "机构观点/远期预期", "滞后持仓数据")
        ],
    ):
        for f in pool:
            if len(display_flashes) >= 5:
                break
            primary_key = f.matched_symbols[0] if f.matched_symbols else "MACRO"
            if sym_quota.get(primary_key, 0) >= 2:
                continue
            sym_quota[primary_key] = sym_quota.get(primary_key, 0) + 1
            display_flashes.append(f)
        if len(display_flashes) >= 5:
            break
    flash_rows = []
    for fl in display_flashes:
        tag = "、".join(fl.matched_symbols[:2]) if fl.matched_symbols else "宏观"
        t_fg, t_bg = _tier_style(fl.source_tier)
        link_html = (
            f' <a href="{esc(fl.url)}" target="_blank" style="color:#1d4ed8;text-decoration:none;">[原文]</a>'
            if (fl.url and "news.google.com/rss/articles/" not in fl.url)
            else ""
        )
        flash_rows.append(
            f'<li style="margin:5px 0;font-size:12px;line-height:1.55;color:#374151;">'
            f'<span style="color:#6b7280;font-family:monospace;">[{esc(fl.time_str)}]</span> '
            f'<span style="padding:1px 5px;border-radius:3px;background:{t_bg};color:{t_fg};font-size:10.5px;font-weight:600;">{esc(fl.source_tier)}</span> '
            f'<span style="padding:1px 5px;border-radius:3px;background:#eef2ff;color:#3730a3;font-size:10.5px;">{esc(tag)}</span> '
            f'{esc(fl.content[:130])}{link_html}'
            f"</li>"
        )

    warn_html = ""
    if report.warnings:
        warn_html = (
            '<div style="margin-top:12px;padding:8px 12px;background:#fffbeb;border:1px solid #fde68a;'
            'border-radius:6px;font-size:11.5px;color:#92400e;">'
            f'运行提示：{"；".join(esc(w) for w in report.warnings)}'
            "</div>"
        )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{esc(build_commodity_subject(report))}</title>
</head>
<body style="margin:0;padding:0;background:#f3f4f6;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif;">
  <div style="max-width:780px;margin:20px auto;background:#f9fafb;border:1px solid #e5e7eb;border-radius:10px;overflow:hidden;">
    <div style="background:#0f172a;color:#ffffff;padding:22px 24px;">
      <div style="font-size:12px;letter-spacing:1px;color:#94a3b8;text-transform:uppercase;">China &amp; Global Commodity Post-Close Briefing</div>
      <div style="font-size:21px;font-weight:700;margin-top:4px;">国内外大宗商品盘后复盘｜{esc(report.market_date)}</div>
      <div style="font-size:12px;color:#cbd5e1;margin-top:8px;">
        国内 {len(report.varieties)} 品种：<span style="color:#fca5a5;font-weight:600;">{up_cnt}涨</span> / <span style="color:#86efac;font-weight:600;">{dn_cnt}跌</span>（强多 {strong_b} · 强空 {strong_s}） ｜ 海外 {len(report.global_varieties)} 基准：{g_up}涨 {g_dn}跌 ｜ {esc(mode_txt)}
      </div>
    </div>

    <div style="padding:20px 24px;">
      <div style="background:#ffffff;border:1px solid #e5e7eb;border-radius:8px;padding:14px 18px;">
        <div style="font-size:15px;font-weight:700;color:#0f172a;margin-bottom:6px;">一、核心结论</div>
        <ul style="margin:0;padding-left:18px;font-size:14px;">
          {exec_html}
        </ul>
      </div>

      {ratios_html}

      <div style="margin-top:20px;">
        <div style="font-size:15px;font-weight:700;color:#111827;border-bottom:2px solid #e5e7eb;padding-bottom:6px;margin-bottom:8px;">二、重点异动与驱动（Top {len(report.focus_varieties[:5])}）</div>
        {"".join(focus_cards)}
      </div>

      <div style="margin-top:20px;">
        <div style="font-size:15px;font-weight:700;color:#111827;border-bottom:2px solid #e5e7eb;padding-bottom:6px;margin-bottom:8px;">三、技术形态强弱榜（强多 / 强空 Top 5 + 海外基准）</div>
        <div style="overflow-x:auto;">
          <table style="width:100%;border-collapse:collapse;background:#ffffff;border:1px solid #e5e7eb;">
            <thead>
              <tr style="background:#f3f4f6;">
                <th style="padding:6px 7px;text-align:left;font-size:11.5px;color:#374151;">品种</th>
                <th style="padding:6px 7px;text-align:right;font-size:11.5px;color:#374151;">收盘</th>
                <th style="padding:6px 7px;text-align:right;font-size:11.5px;color:#374151;">1D%</th>
                <th style="padding:6px 7px;text-align:right;font-size:11.5px;color:#374151;">5D%</th>
                <th style="padding:6px 7px;text-align:left;font-size:11.5px;color:#374151;">形态结构</th>
                <th style="padding:6px 7px;text-align:center;font-size:11.5px;color:#374151;">强弱评级</th>
              </tr>
            </thead>
            <tbody>{"".join(lb_rows)}</tbody>
          </table>
        </div>
      </div>

      {signal_box_html}

      <div style="margin-top:18px;background:#ffffff;border:1px solid #e5e7eb;border-radius:8px;padding:12px 16px;">
        <div style="font-size:14px;font-weight:700;color:#0f172a;margin-bottom:6px;">四、官方与核心快讯精选（Top 5）</div>
        <ul style="margin:0;padding-left:18px;">{"".join(flash_rows) or '<li style="font-size:12px;color:#9ca3af;">无匹配快讯。</li>'}</ul>
      </div>

      {warn_html}

      <div style="margin-top:16px;font-size:11px;color:#9ca3af;line-height:1.6;">
        生成：{esc(format_bjt(report.generated_at))} ｜ 注：涨跌幅红涨绿跌着色；技术评分基于全市场日线量化合成；推断不构成投资建议。
      </div>
    </div>
  </div>
</body>
</html>
"""
