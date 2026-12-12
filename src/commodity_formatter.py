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
        lines.append("二、核心比价（60日分位）")
        for r in report.cross_ratios:
            lines.append(f"• {r.name}：{r.value:.2f}（5日{r.chg_5d_pct:+.1f}%｜60日分位 {r.pct_60d:.0f}%）")

    if report.sector_summaries:
        lines.append("")
        lines.append("三、板块强弱速览")
        for sec in report.sector_summaries:
            lines.append(f"• {sec['sector']}（{sec['bias']}）：{sec['comment']}")

    lines.append("")
    lines.append(f"四、重点异动与驱动（Top {len(report.focus_varieties[:6])}）")
    for idx, fv in enumerate(report.focus_varieties[:6], start=1):
        v = v_map.get(fv["symbol"])
        head = (
            f"{idx}. {v.name}({v.symbol}) [{fv['driver_type']}] {_fmt_price(v.close)} 日{v.chg_1d_pct:+.2f}% 评分{v.tech_score:+d}"
            if v
            else f"{idx}. {fv['name']}({fv['symbol']}) [{fv['driver_type']}]"
        )
        lines.append(head)
        lines.append(f"   驱动：{fv['news_driver']}")
        lines.append(f"   形态：{fv['tech_comment']} | 观察：{fv['watch_point']}")

    lines.append("")
    lines.append("五、强势多头 Top 6 / 强势空头 Top 6")
    for v in sorted(report.varieties, key=lambda x: -x.tech_score)[:6]:
        lines.append(_format_rank_line(v))
    for v in sorted(report.varieties, key=lambda x: x.tech_score)[:6]:
        lines.append(_format_rank_line(v))

    return "\n".join(lines).strip() + "\n"


def render_commodity_markdown(report: CommodityCloseReport) -> str:
    return render_commodity_plain_text(report)


def render_commodity_html(report: CommodityCloseReport) -> str:
    """Render streamlined institutional HTML post-close briefing with prominent Core Conclusions."""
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

    # Prominent Hero Core Conclusions
    hero_items: list[str] = []
    for idx, bullet in enumerate(report.executive_summary[:3], start=1):
        hero_items.append(
            f'<div style="display:flex;align-items:flex-start;margin:10px 0;">'
            f'<span style="display:inline-block;min-width:24px;height:24px;line-height:24px;text-align:center;'
            f'border-radius:12px;background:#dc2626;color:#ffffff;font-size:12px;font-weight:700;margin-right:10px;flex-shrink:0;">0{idx}</span>'
            f'<span style="font-size:15px;font-weight:600;color:#0f172a;line-height:1.65;">{esc(bullet)}</span>'
            f"</div>"
        )

    # Compact Cross-Variety Ratio Strip
    ratios_html = ""
    if report.cross_ratios:
        r_cells = []
        for r in report.cross_ratios:
            c5 = _pct_color(r.chg_5d_pct)
            extreme_bg = "#fff7ed" if (r.pct_60d >= 90 or r.pct_60d <= 10) else "#ffffff"
            r_cells.append(
                f'<td style="padding:7px 6px;border:1px solid #e2e8f0;background:{extreme_bg};text-align:center;">'
                f'<div style="font-size:11px;font-weight:600;color:#475569;">{esc(r.name)}</div>'
                f'<div style="font-size:14px;font-weight:700;color:#0f172a;margin-top:2px;">{r.value:.2f}</div>'
                f'<div style="font-size:11px;color:{c5};">5D {r.chg_5d_pct:+.1f}% · <b>{r.pct_60d:.0f}%分位</b></div>'
                f"</td>"
            )
        ratios_html = (
            '<div style="margin-top:14px;">'
            '<div style="font-size:12px;font-weight:700;color:#475569;margin-bottom:5px;">核心跨品种比价（60日分位，极端分位高亮）</div>'
            f'<table style="width:100%;border-collapse:collapse;"><tr>{"".join(r_cells)}</tr></table>'
            "</div>"
        )

    # Compact Sector Glance
    sector_rows = []
    for sec in report.sector_summaries:
        bias = sec["bias"]
        b_fg, b_bg = (
            ("#991b1b", "#fee2e2")
            if "强" in bias
            else ("#166534", "#dcfce7")
            if "弱" in bias
            else ("#374151", "#f3f4f6")
        )
        sector_rows.append(
            "<tr>"
            f'<td style="padding:6px 8px;border-bottom:1px solid #e5e7eb;font-weight:600;color:#0f172a;white-space:nowrap;font-size:12.5px;">{esc(sec["sector"])}</td>'
            f'<td style="padding:6px 6px;border-bottom:1px solid #e5e7eb;white-space:nowrap;"><span style="padding:2px 6px;border-radius:4px;background:{b_bg};color:{b_fg};font-size:11px;font-weight:600;">{esc(bias)}</span></td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #e5e7eb;color:#334155;font-size:12.5px;line-height:1.5;">{esc(sec["comment"])}</td>'
            "</tr>"
        )

    # Streamlined Top 6 Focus Varieties
    focus_cards = []
    for fv in report.focus_varieties[:6]:
        v = v_map.get(fv["symbol"])
        if v:
            g_fg, g_bg = _grade_style(v.tech_grade)
            c_1d = _pct_color(v.chg_1d_pct)
            border_c = "#b91c1c" if v.tech_score >= 15 else "#15803d" if v.tech_score <= -15 else "#64748b"
            oi_txt = f" · 持仓 {v.oi_chg_pct:+.1f}%({esc(v.oi_flow_tag)})" if v.market == "domestic" else ""
            header_html = (
                f'<div style="display:flex;flex-wrap:wrap;align-items:center;gap:6px;margin-bottom:6px;">'
                f'<span style="font-size:14.5px;font-weight:700;color:#0f172a;">{esc(v.name)} <span style="font-size:12px;color:#64748b;font-weight:400;">{esc(v.symbol)}</span></span>'
                f'<span style="font-size:13px;font-weight:700;color:{c_1d};">{esc(_fmt_price(v.close))} ({v.chg_1d_pct:+.2f}%)</span>'
                f'<span style="padding:1px 6px;border-radius:4px;background:{g_bg};color:{g_fg};font-size:11px;font-weight:600;">{esc(v.tech_grade)} {v.tech_score:+d}</span>'
                f'<span style="padding:1px 6px;border-radius:4px;background:#eef2ff;color:#3730a3;font-size:11px;">{esc(fv["driver_type"])}</span>'
                f'<span style="font-size:11.5px;color:#64748b;">5D {v.chg_5d_pct:+.2f}%{oi_txt} · ADX {v.adx14:.0f}</span>'
                f"</div>"
            )
        else:
            border_c = "#64748b"
            header_html = f'<div style="font-size:14.5px;font-weight:700;color:#0f172a;margin-bottom:6px;">{esc(fv["name"])} ({esc(fv["symbol"])})</div>'

        focus_cards.append(
            f'<div style="border-left:3px solid {border_c};background:#ffffff;border-radius:0 6px 6px 0;'
            f'padding:10px 14px;margin:10px 0;box-shadow:0 1px 2px rgba(0,0,0,0.04);">'
            f"{header_html}"
            f'<div style="font-size:13px;color:#1e293b;line-height:1.6;"><b>驱动：</b>{esc(fv["news_driver"])}</div>'
            f'<div style="font-size:13px;color:#334155;line-height:1.6;margin-top:2px;"><b>形态：</b>{esc(fv["tech_comment"])}</div>'
            f'<div style="font-size:12.5px;color:#475569;line-height:1.6;margin-top:2px;"><b>观察：</b>{esc(fv["watch_point"])}</div>'
            f"</div>"
        )

    # Compact Technical Strength Leaderboard (Top 6 Bulls + Top 6 Bears + Global 10 — replaces 54-row giant table)
    def _rank_row(v: VarietyTechnicals) -> str:
        g_fg, g_bg = _grade_style(v.tech_grade)
        c1 = _pct_color(v.chg_1d_pct)
        c5 = _pct_color(v.chg_5d_pct)
        oi_str = f"{v.oi_chg_pct:+.1f}%" if v.market == "domestic" else "—"
        reg_c = "#b45309" if v.regime_tag == "低波蓄势" else "#1e3a8a" if v.regime_tag == "强趋势" else "#64748b"
        return (
            "<tr>"
            f'<td style="padding:5px 6px;border-bottom:1px solid #e5e7eb;font-size:12px;font-weight:600;color:#111827;white-space:nowrap;">{esc(v.name)} <span style="color:#94a3b8;font-weight:400;">{esc(v.symbol)}</span></td>'
            f'<td style="padding:5px 6px;border-bottom:1px solid #e5e7eb;font-size:12px;text-align:right;color:#111827;">{esc(_fmt_price(v.close))}</td>'
            f'<td style="padding:5px 6px;border-bottom:1px solid #e5e7eb;font-size:12px;text-align:right;font-weight:700;color:{c1};">{v.chg_1d_pct:+.2f}%</td>'
            f'<td style="padding:5px 6px;border-bottom:1px solid #e5e7eb;font-size:11.5px;text-align:right;color:{c5};">{v.chg_5d_pct:+.2f}%</td>'
            f'<td style="padding:5px 6px;border-bottom:1px solid #e5e7eb;font-size:11.5px;text-align:right;color:#475569;">{oi_str}</td>'
            f'<td style="padding:5px 6px;border-bottom:1px solid #e5e7eb;font-size:11.5px;color:#334155;white-space:nowrap;">{esc(v.ma_alignment)}</td>'
            f'<td style="padding:5px 6px;border-bottom:1px solid #e5e7eb;font-size:11px;color:{reg_c};font-weight:600;white-space:nowrap;">ADX {v.adx14:.0f}·{esc(v.regime_tag)}</td>'
            f'<td style="padding:5px 6px;border-bottom:1px solid #e5e7eb;font-size:11px;text-align:center;white-space:nowrap;"><span style="padding:2px 6px;border-radius:4px;background:{g_bg};color:{g_fg};font-weight:600;">{esc(v.tech_grade)} {v.tech_score:+d}</span></td>'
            "</tr>"
        )

    top_bulls = sorted(report.varieties, key=lambda x: -x.tech_score)[:6]
    top_bears = sorted(report.varieties, key=lambda x: x.tech_score)[:6]
    lb_rows: list[str] = [
        '<tr style="background:#fef2f2;"><td colspan="8" style="padding:5px 8px;font-size:12px;font-weight:700;color:#991b1b;">国内强势多头 Top 6</td></tr>',
        *(_rank_row(v) for v in top_bulls),
        '<tr style="background:#f0fdf4;"><td colspan="8" style="padding:5px 8px;font-size:12px;font-weight:700;color:#166534;">国内强势空头 Top 6</td></tr>',
        *(_rank_row(v) for v in top_bears),
    ]
    if report.global_varieties:
        lb_rows.append(
            f'<tr style="background:#fffbeb;"><td colspan="8" style="padding:5px 8px;font-size:12px;font-weight:700;color:#92400e;">海外核心商品基准（{len(report.global_varieties)} 品种）</td></tr>'
        )
        lb_rows.extend(_rank_row(g) for g in sorted(report.global_varieties, key=lambda x: -x.tech_score))

    # Compact Squeeze & Divergence Pills
    hl = report.signal_highlights
    squeeze_li = "".join(
        f'<li style="margin:3px 0;font-size:12.5px;color:#334155;">{esc(x)}</li>'
        for x in hl.get("squeeze_breakout_watch", [])[:3]
    )
    div_li = "".join(
        f'<li style="margin:3px 0;font-size:12.5px;color:#334155;">{esc(x)}</li>'
        for x in hl.get("divergence_watch", [])[:3]
    )

    # Top 8 Official & Core Flashes
    flash_rows = []
    for fl in report.flashes[:8]:
        tag = "、".join(fl.matched_symbols[:2]) if fl.matched_symbols else "宏观"
        t_fg, t_bg = _tier_style(fl.source_tier)
        link_html = (
            f' <a href="{esc(fl.url)}" target="_blank" style="color:#1d4ed8;text-decoration:none;">[原文]</a>'
            if (fl.url and "news.google.com/rss/articles/" not in fl.url)
            else ""
        )
        flash_rows.append(
            f'<li style="margin:5px 0;font-size:12px;line-height:1.55;color:#334155;">'
            f'<span style="color:#64748b;font-family:monospace;">[{esc(fl.time_str)}]</span> '
            f'<span style="padding:1px 5px;border-radius:3px;background:{t_bg};color:{t_fg};font-size:10.5px;font-weight:600;">{esc(fl.source_tier)}</span> '
            f'<span style="padding:1px 5px;border-radius:3px;background:#eef2ff;color:#3730a3;font-size:10.5px;">{esc(tag)}</span> '
            f'{esc(fl.content[:150])}{link_html}'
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
<body style="margin:0;padding:0;background:#f1f5f9;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif;">
  <div style="max-width:820px;margin:16px auto;background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;overflow:hidden;">
    <div style="background:#0f172a;color:#ffffff;padding:20px 22px;">
      <div style="font-size:11px;letter-spacing:1px;color:#94a3b8;text-transform:uppercase;">China &amp; Global Commodity Post-Close Briefing</div>
      <div style="font-size:20px;font-weight:700;margin-top:4px;">商品盘后精简复盘｜{esc(report.market_date)}</div>
      <div style="font-size:12px;color:#cbd5e1;margin-top:6px;">
        国内 {len(report.varieties)} 品种：<span style="color:#fca5a5;font-weight:600;">{up_cnt}涨</span> / <span style="color:#86efac;font-weight:600;">{dn_cnt}跌</span>（强多 {strong_b} · 强空 {strong_s}） ｜ 海外 {len(report.global_varieties)} 基准：{g_up}涨 {g_dn}跌 ｜ {esc(mode_txt)}
      </div>
    </div>

    <div style="padding:18px 20px;">
      <div style="background:#ffffff;border:1px solid #cbd5e1;border-left:5px solid #dc2626;border-radius:0 8px 8px 0;padding:16px 18px;box-shadow:0 2px 6px rgba(15,23,42,0.06);">
        <div style="font-size:13px;font-weight:700;letter-spacing:0.5px;color:#dc2626;margin-bottom:6px;">一、盘后核心结论（30 秒速览）</div>
        {"".join(hero_items)}
      </div>

      {ratios_html}

      <div style="margin-top:18px;">
        <div style="font-size:15px;font-weight:700;color:#0f172a;margin-bottom:6px;">二、板块强弱速览</div>
        <table style="width:100%;border-collapse:collapse;background:#ffffff;border:1px solid #e5e7eb;">
          <tbody>{"".join(sector_rows)}</tbody>
        </table>
      </div>

      <div style="margin-top:18px;">
        <div style="font-size:15px;font-weight:700;color:#0f172a;margin-bottom:4px;">三、重点异动与多源驱动（Top {len(report.focus_varieties[:6])}）</div>
        {"".join(focus_cards)}
      </div>

      <div style="margin-top:18px;">
        <div style="font-size:15px;font-weight:700;color:#0f172a;margin-bottom:6px;">四、技术形态强弱榜（强多 / 强空 Top 6 + 海外基准）</div>
        <div style="overflow-x:auto;">
          <table style="width:100%;border-collapse:collapse;background:#ffffff;border:1px solid #e5e7eb;">
            <thead>
              <tr style="background:#1e293b;color:#ffffff;">
                <th style="padding:6px 6px;text-align:left;font-size:11px;">品种</th>
                <th style="padding:6px 6px;text-align:right;font-size:11px;">收盘</th>
                <th style="padding:6px 6px;text-align:right;font-size:11px;">1D%</th>
                <th style="padding:6px 6px;text-align:right;font-size:11px;">5D%</th>
                <th style="padding:6px 6px;text-align:right;font-size:11px;">持仓%</th>
                <th style="padding:6px 6px;text-align:left;font-size:11px;">均线</th>
                <th style="padding:6px 6px;text-align:left;font-size:11px;">趋势/波动</th>
                <th style="padding:6px 6px;text-align:center;font-size:11px;">强弱评级</th>
              </tr>
            </thead>
            <tbody>{"".join(lb_rows)}</tbody>
          </table>
        </div>
      </div>

      <div style="margin-top:14px;background:#ffffff;border:1px solid #e5e7eb;border-radius:8px;padding:12px 16px;">
        <div style="font-size:13px;font-weight:700;color:#b45309;">低波蓄势 / 变盘预警</div>
        <ul style="margin:4px 0 8px;padding-left:18px;">{squeeze_li or '<li style="font-size:12px;color:#94a3b8;">无</li>'}</ul>
        <div style="font-size:13px;font-weight:700;color:#4338ca;">背离与超买超卖提示</div>
        <ul style="margin:4px 0 0;padding-left:18px;">{div_li or '<li style="font-size:12px;color:#94a3b8;">无</li>'}</ul>
      </div>

      <div style="margin-top:18px;background:#ffffff;border:1px solid #e5e7eb;border-radius:8px;padding:12px 16px;">
        <div style="font-size:14px;font-weight:700;color:#0f172a;margin-bottom:6px;">五、官方与核心快讯精选（Top 8）</div>
        <ul style="margin:0;padding-left:18px;">{"".join(flash_rows) or '<li style="font-size:12px;color:#94a3b8;">无匹配快讯。</li>'}</ul>
      </div>

      {warn_html}

      <div style="margin-top:16px;font-size:11px;color:#94a3b8;line-height:1.6;">
        生成：{esc(format_bjt(report.generated_at))} ｜ 注：涨跌幅红涨绿跌着色；技术评分（-100至+100）基于全市场日线量化合成，ADX&ge;28偏强趋势，布林带60日分位&le;18%为低波蓄势；推断不构成投资建议。
      </div>
    </div>
  </div>
</body>
</html>
"""
