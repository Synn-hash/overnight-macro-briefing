"""Institutional HTML and Markdown renderer for the daily post-close domestic + global commodity report."""

from __future__ import annotations

import html

from .commodity_market import VarietyTechnicals
from .commodity_summarizer import CommodityCloseReport
from .models import format_bjt


def build_commodity_subject(report: CommodityCloseReport) -> str:
    up_cnt = sum(1 for v in report.varieties if v.chg_1d_pct > 0)
    dn_cnt = sum(1 for v in report.varieties if v.chg_1d_pct < 0)
    strong_b = sum(1 for v in report.varieties if v.tech_score >= 45)
    strong_s = sum(1 for v in report.varieties if v.tech_score <= -45)
    return (
        f"国内外大宗商品盘后复盘 ({report.market_date}) | "
        f"国内{up_cnt}涨{dn_cnt}跌 · 强多{strong_b}/强空{strong_s}"
    )


def _fmt_price(val: float) -> str:
    if val >= 1000:
        return f"{val:,.0f}"
    if val >= 100:
        return f"{val:,.1f}"
    return f"{val:,.2f}"


def _pct_color(val: float) -> str:
    # Unified red-up / green-down convention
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


def render_commodity_markdown(report: CommodityCloseReport) -> str:
    all_vars = list(report.varieties) + list(report.global_varieties)
    v_map: dict[str, VarietyTechnicals] = {v.symbol: v for v in all_vars}
    up_cnt = sum(1 for v in report.varieties if v.chg_1d_pct > 0)
    dn_cnt = sum(1 for v in report.varieties if v.chg_1d_pct < 0)
    g_up = sum(1 for g in report.global_varieties if g.chg_1d_pct > 0)
    g_dn = sum(1 for g in report.global_varieties if g.chg_1d_pct < 0)
    mode_txt = f"AI 汇总（{report.llm_model}）" if report.used_llm else "量化规则直出"

    lines: list[str] = [
        f"# 国内外大宗商品盘后消息驱动与技术形态日报｜{report.market_date}",
        f"> 行情截止：{report.market_date} 收盘｜生成时间：{format_bjt(report.generated_at)}｜模式：{mode_txt}",
        f"> 市场宽度：国内 {len(report.varieties)} 品种（{up_cnt}涨 {dn_cnt}跌）｜海外 {len(report.global_varieties)} 基准（{g_up}涨 {g_dn}跌）",
        "",
        "## 一、盘后核心结论",
    ]
    for item in report.executive_summary:
        lines.append(f"- {item}")

    if report.macro_anchors:
        lines.append("")
        lines.append("## 跨资产外盘锚定")
        lines.append(
            "- "
            + " ｜ ".join(
                f"{a.name} {_fmt_price(a.close)}（1D {a.chg_1d_pct:+.2f}% / 5D {a.chg_5d_pct:+.2f}%）"
                for a in report.macro_anchors
            )
        )

    if report.cross_ratios:
        lines.append("")
        lines.append("## 核心跨品种比价监测（60日分位）")
        for r in report.cross_ratios:
            lines.append(
                f"- **{r.name}**（{r.formula_label}）：{r.value:.2f}（5日 {r.chg_5d_pct:+.2f}%｜60日分位 {r.pct_60d:.0f}%）— {r.interpretation}"
            )

    lines.append("")
    lines.append("## 二、板块强弱总览")
    for sec in report.sector_summaries:
        lines.append(f"- **{sec['sector']}**（{sec['bias']}）：{sec['comment']}")

    lines.append("")
    lines.append("## 三、重点异动与多源消息驱动")
    for idx, fv in enumerate(report.focus_varieties, start=1):
        v = v_map.get(fv["symbol"])
        metrics = (
            f"收 {_fmt_price(v.close)}｜1D {v.chg_1d_pct:+.2f}%｜5D {v.chg_5d_pct:+.2f}%｜"
            f"ADX {v.adx14:.0f}({v.regime_tag})｜技术分 {v.tech_score:+d}（{v.tech_grade}）｜{v.oi_flow_tag}"
            if v
            else ""
        )
        lines.append(f"{idx}. **{fv['name']}（{fv['symbol']}）**｜{fv['driver_type']}｜{metrics}")
        lines.append(f"   - 消息驱动：{fv['news_driver']}")
        lines.append(f"   - 形态研判：{fv['tech_comment']}")
        lines.append(f"   - 关键观察：{fv['watch_point']}")

    lines.append("")
    lines.append("## 四、技术强弱、低波蓄势与背离信号清单")
    hl = report.signal_highlights
    lines.append("- **多头共振**：" + ("；".join(hl.get("bullish_resonance", [])) or "无"))
    lines.append("- **空头共振**：" + ("；".join(hl.get("bearish_resonance", [])) or "无"))
    lines.append("- **低波蓄势/变盘预警**：" + ("；".join(hl.get("squeeze_breakout_watch", [])) or "无"))
    lines.append("- **背离/极端波动提示**：" + ("；".join(hl.get("divergence_watch", [])) or "无"))

    lines.append("")
    lines.append(
        f"## 五、全市场全景表（国内 {len(report.varieties)} + 海外 {len(report.global_varieties)} 品种）"
    )
    lines.append(
        "| 板块 | 品种 | 收盘价 | 1D% | 5D% | 20D% | 持仓% | 均线结构 | ADX | 波动状态 | RSI | 20日分位 | 技术分 | 评级 |"
    )
    lines.append(
        "| :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- | ---: | :--- | ---: | ---: | ---: | :--- |"
    )
    for sec in report.sector_order:
        members = sorted(
            [v for v in report.varieties if v.sector == sec],
            key=lambda x: -x.tech_score,
        )
        for v in members:
            lines.append(
                f"| {v.sector} | {v.name}({v.symbol}) | {_fmt_price(v.close)} | {v.chg_1d_pct:+.2f}% | "
                f"{v.chg_5d_pct:+.2f}% | {v.chg_20d_pct:+.2f}% | {v.oi_chg_pct:+.1f}% | {v.ma_alignment} | "
                f"{v.adx14:.0f} | {v.regime_tag} | {v.rsi14:.0f} | {v.pos_20d_pct:.0f}% | {v.tech_score:+d} | {v.tech_grade} |"
            )

    if report.global_varieties:
        for g in sorted(report.global_varieties, key=lambda x: -x.tech_score):
            lines.append(
                f"| {g.sector} | {g.name}({g.symbol}) | {_fmt_price(g.close)} | {g.chg_1d_pct:+.2f}% | "
                f"{g.chg_5d_pct:+.2f}% | {g.chg_20d_pct:+.2f}% | — | {g.ma_alignment} | "
                f"{g.adx14:.0f} | {g.regime_tag} | {g.rsi14:.0f} | {g.pos_20d_pct:.0f}% | {g.tech_score:+d} | {g.tech_grade} |"
            )

    if report.flashes:
        lines.append("")
        lines.append("## 六、多源官方与核心商品快讯摘录（精选 18 条）")
        for fl in report.flashes[:18]:
            tag = "、".join(fl.matched_symbols[:3]) if fl.matched_symbols else "宏观商品"
            link_part = f" [原文]({fl.url})" if fl.url else ""
            lines.append(
                f"- `[{fl.time_str}]`（{fl.source_tier}｜{fl.source}｜{tag}）{fl.content[:180]}{link_part}"
            )

    lines.append("")
    lines.append("---")
    lines.append("注：红涨绿跌统一着色；ADX>=28 偏强趋势，布林带宽度60日分位<=18% 为低波蓄势；模型推断不构成投资建议。")
    return "\n".join(lines).strip() + "\n"


def render_commodity_html(report: CommodityCloseReport) -> str:
    esc = html.escape
    all_vars = list(report.varieties) + list(report.global_varieties)
    v_map: dict[str, VarietyTechnicals] = {v.symbol: v for v in all_vars}
    up_cnt = sum(1 for v in report.varieties if v.chg_1d_pct > 0)
    dn_cnt = sum(1 for v in report.varieties if v.chg_1d_pct < 0)
    flat_cnt = len(report.varieties) - up_cnt - dn_cnt
    g_up = sum(1 for g in report.global_varieties if g.chg_1d_pct > 0)
    g_dn = sum(1 for g in report.global_varieties if g.chg_1d_pct < 0)
    strong_b = sum(1 for v in report.varieties if v.tech_score >= 45)
    strong_s = sum(1 for v in report.varieties if v.tech_score <= -45)
    mode_txt = f"AI 汇总（{report.llm_model}）" if report.used_llm else "量化规则直出"

    exec_html = "".join(
        f'<li style="margin:6px 0;line-height:1.65;color:#1f2937;">{esc(x)}</li>'
        for x in report.executive_summary
    )

    anchor_html = ""
    if report.macro_anchors:
        cells = []
        for a in report.macro_anchors:
            c1 = _pct_color(a.chg_1d_pct)
            cells.append(
                f'<td style="padding:7px 8px;border:1px solid #e5e7eb;background:#ffffff;text-align:center;">'
                f'<div style="font-size:11px;color:#6b7280;">{esc(a.name)}</div>'
                f'<div style="font-size:13px;font-weight:700;color:#111827;margin-top:2px;">{esc(_fmt_price(a.close))}</div>'
                f'<div style="font-size:11px;color:{c1};font-weight:600;">1D {a.chg_1d_pct:+.2f}% · 5D {a.chg_5d_pct:+.2f}%</div>'
                f"</td>"
            )
        anchor_html = (
            '<div style="margin-top:14px;">'
            '<div style="font-size:12px;font-weight:600;color:#4b5563;margin-bottom:6px;">外盘与宏观跨资产锚定</div>'
            f'<table style="width:100%;border-collapse:collapse;"><tr>{"".join(cells)}</tr></table>'
            "</div>"
        )

    ratios_html = ""
    if report.cross_ratios:
        r_cells = []
        for r in report.cross_ratios:
            c5 = _pct_color(r.chg_5d_pct)
            r_cells.append(
                f'<td style="padding:7px 8px;border:1px solid #e5e7eb;background:#ffffff;text-align:center;">'
                f'<div style="font-size:11px;font-weight:600;color:#0f172a;">{esc(r.name)}</div>'
                f'<div style="font-size:13px;font-weight:700;color:#111827;margin-top:2px;">{r.value:.2f}</div>'
                f'<div style="font-size:11px;color:{c5};">5D {r.chg_5d_pct:+.1f}% · 60D分位 {r.pct_60d:.0f}%</div>'
                f"</td>"
            )
        ratios_html = (
            '<div style="margin-top:12px;">'
            '<div style="font-size:12px;font-weight:600;color:#4b5563;margin-bottom:6px;">核心跨品种比价监测（60日分位）</div>'
            f'<table style="width:100%;border-collapse:collapse;"><tr>{"".join(r_cells)}</tr></table>'
            "</div>"
        )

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
            f'<td style="padding:8px 10px;border-bottom:1px solid #e5e7eb;font-weight:600;color:#111827;white-space:nowrap;font-size:13px;">{esc(sec["sector"])}</td>'
            f'<td style="padding:8px 8px;border-bottom:1px solid #e5e7eb;white-space:nowrap;"><span style="padding:2px 7px;border-radius:4px;background:{b_bg};color:{b_fg};font-size:11px;font-weight:600;">{esc(bias)}</span></td>'
            f'<td style="padding:8px 10px;border-bottom:1px solid #e5e7eb;color:#374151;font-size:13px;line-height:1.55;">{esc(sec["comment"])}</td>'
            "</tr>"
        )

    focus_cards = []
    for fv in report.focus_varieties:
        v = v_map.get(fv["symbol"])
        if v:
            g_fg, g_bg = _grade_style(v.tech_grade)
            c_1d = _pct_color(v.chg_1d_pct)
            border_c = "#b91c1c" if v.tech_score >= 15 else "#15803d" if v.tech_score <= -15 else "#64748b"
            header_meta = (
                f'<span style="font-size:15px;font-weight:700;color:#111827;">{esc(v.name)}</span> '
                f'<span style="font-size:12px;color:#6b7280;">{esc(v.symbol)} · {esc(v.sector)}</span>'
                f'&nbsp;&nbsp;<span style="padding:2px 7px;border-radius:4px;background:{g_bg};color:{g_fg};font-size:11px;font-weight:600;">{esc(v.tech_grade)} ({v.tech_score:+d})</span>'
                f'&nbsp;<span style="padding:2px 7px;border-radius:4px;background:#eef2ff;color:#3730a3;font-size:11px;">{esc(fv["driver_type"])}</span>'
            )
            oi_part = (
                f'持仓 {v.oi_chg_pct:+.1f}%（{esc(v.oi_flow_tag)}）｜ '
                if v.market == "domestic"
                else ""
            )
            stats_line = (
                f'<div style="font-size:12px;color:#374151;margin:6px 0 8px;padding:6px 10px;background:#f8fafc;border-radius:4px;">'
                f'收盘 <b>{esc(_fmt_price(v.close))}</b> ｜ '
                f'日涨跌 <b style="color:{c_1d};">{v.chg_1d_pct:+.2f}%</b> ｜ '
                f'5日 {v.chg_5d_pct:+.2f}% ｜ '
                f'{oi_part}'
                f'{esc(v.ma_alignment)} · ADX {v.adx14:.0f}（{esc(v.regime_tag)}） · RSI {v.rsi14:.0f} ｜ '
                f'支撑 {esc(_fmt_price(v.support))} / 阻力 {esc(_fmt_price(v.resistance))}'
                f"</div>"
            )
        else:
            border_c = "#64748b"
            header_meta = f'<span style="font-size:15px;font-weight:700;color:#111827;">{esc(fv["name"])} ({esc(fv["symbol"])})</span>'
            stats_line = ""

        focus_cards.append(
            f"""
            <div style="border-left:3px solid {border_c};background:#ffffff;border-radius:0 6px 6px 0;padding:12px 14px;margin:12px 0;box-shadow:0 1px 2px rgba(0,0,0,0.04);">
              <div>{header_meta}</div>
              {stats_line}
              <div style="font-size:13px;color:#1f2937;line-height:1.65;margin-bottom:4px;"><b>消息驱动：</b>{esc(fv["news_driver"])}</div>
              <div style="font-size:13px;color:#374151;line-height:1.65;margin-bottom:4px;"><b>形态研判：</b>{esc(fv["tech_comment"])}</div>
              <div style="font-size:13px;color:#475569;line-height:1.65;"><b>关键观察：</b>{esc(fv["watch_point"])}</div>
            </div>
            """
        )

    hl = report.signal_highlights

    def _ul(items: list[str]) -> str:
        if not items:
            return '<div style="font-size:13px;color:#6b7280;">无</div>'
        return '<ul style="margin:4px 0 0;padding-left:18px;">' + "".join(
            f'<li style="margin:4px 0;font-size:13px;color:#374151;line-height:1.55;">{esc(x)}</li>'
            for x in items
        ) + "</ul>"

    def _render_var_row(v: VarietyTechnicals) -> str:
        g_fg, g_bg = _grade_style(v.tech_grade)
        c1 = _pct_color(v.chg_1d_pct)
        c5 = _pct_color(v.chg_5d_pct)
        c20 = _pct_color(v.chg_20d_pct)
        oi_str = f"{v.oi_chg_pct:+.1f}%" if v.market == "domestic" else "—"
        regime_color = "#b45309" if v.regime_tag == "低波蓄势" else "#1e3a8a" if v.regime_tag == "强趋势" else "#4b5563"
        return (
            "<tr>"
            f'<td style="padding:5px 5px;border-bottom:1px solid #e5e7eb;font-size:12px;font-weight:600;color:#111827;white-space:nowrap;">{esc(v.name)} <span style="color:#9ca3af;font-weight:400;">{esc(v.symbol)}</span></td>'
            f'<td style="padding:5px 5px;border-bottom:1px solid #e5e7eb;font-size:12px;text-align:right;color:#111827;">{esc(_fmt_price(v.close))}</td>'
            f'<td style="padding:5px 5px;border-bottom:1px solid #e5e7eb;font-size:12px;text-align:right;font-weight:600;color:{c1};">{v.chg_1d_pct:+.2f}%</td>'
            f'<td style="padding:5px 5px;border-bottom:1px solid #e5e7eb;font-size:12px;text-align:right;color:{c5};">{v.chg_5d_pct:+.2f}%</td>'
            f'<td style="padding:5px 5px;border-bottom:1px solid #e5e7eb;font-size:12px;text-align:right;color:{c20};">{v.chg_20d_pct:+.2f}%</td>'
            f'<td style="padding:5px 5px;border-bottom:1px solid #e5e7eb;font-size:11px;text-align:right;color:#374151;">{oi_str}</td>'
            f'<td style="padding:5px 5px;border-bottom:1px solid #e5e7eb;font-size:11px;color:#374151;white-space:nowrap;">{esc(v.ma_alignment)}</td>'
            f'<td style="padding:5px 5px;border-bottom:1px solid #e5e7eb;font-size:11px;text-align:right;color:#374151;">{v.adx14:.0f}</td>'
            f'<td style="padding:5px 5px;border-bottom:1px solid #e5e7eb;font-size:11px;color:{regime_color};font-weight:600;white-space:nowrap;">{esc(v.regime_tag)}</td>'
            f'<td style="padding:5px 5px;border-bottom:1px solid #e5e7eb;font-size:11px;text-align:right;color:#374151;">{v.rsi14:.0f}</td>'
            f'<td style="padding:5px 5px;border-bottom:1px solid #e5e7eb;font-size:11px;text-align:center;white-space:nowrap;"><span style="padding:2px 6px;border-radius:4px;background:{g_bg};color:{g_fg};font-weight:600;">{esc(v.tech_grade)} {v.tech_score:+d}</span></td>'
            "</tr>"
        )

    scorecard_rows: list[str] = []
    for sec in report.sector_order:
        members = sorted(
            [v for v in report.varieties if v.sector == sec],
            key=lambda x: -x.tech_score,
        )
        if not members:
            continue
        scorecard_rows.append(
            f'<tr style="background:#f1f5f9;">'
            f'<td colspan="11" style="padding:6px 8px;font-size:12px;font-weight:700;color:#0f172a;">国内 · {esc(sec)}（{len(members)} 品种）</td>'
            f"</tr>"
        )
        for v in members:
            scorecard_rows.append(_render_var_row(v))

    if report.global_varieties:
        scorecard_rows.append(
            f'<tr style="background:#fef3c7;">'
            f'<td colspan="11" style="padding:6px 8px;font-size:12px;font-weight:700;color:#92400e;">海外核心大宗基准（{len(report.global_varieties)} 品种，Yahoo Finance 6月日线量化）</td>'
            f"</tr>"
        )
        for g in sorted(report.global_varieties, key=lambda x: -x.tech_score):
            scorecard_rows.append(_render_var_row(g))

    flash_rows = []
    for fl in report.flashes[:18]:
        tag = "、".join(fl.matched_symbols[:3]) if fl.matched_symbols else "宏观商品"
        t_fg, t_bg = _tier_style(fl.source_tier)
        link_html = (
            f' <a href="{esc(fl.url)}" target="_blank" style="color:#1d4ed8;text-decoration:none;">[原文]</a>'
            if fl.url
            else ""
        )
        flash_rows.append(
            f'<li style="margin:6px 0;font-size:12px;line-height:1.6;color:#374151;">'
            f'<span style="color:#6b7280;font-family:monospace;">[{esc(fl.time_str)}]</span> '
            f'<span style="padding:1px 5px;border-radius:3px;background:{t_bg};color:{t_fg};font-size:11px;font-weight:600;">{esc(fl.source_tier)}</span> '
            f'<span style="padding:1px 5px;border-radius:3px;background:#eef2ff;color:#3730a3;font-size:11px;">{esc(tag)}</span> '
            f'{esc(fl.content[:210])}'
            f' <span style="color:#9ca3af;">（{esc(fl.source)}）</span>{link_html}'
            f"</li>"
        )

    notes_html = "".join(
        f'<div style="font-size:11px;color:#6b7280;">• {esc(n)}</div>'
        for n in (report.source_notes + report.warnings)
    )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{esc(build_commodity_subject(report))}</title>
</head>
<body style="margin:0;padding:0;background:#f3f4f6;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif;">
  <div style="max-width:880px;margin:18px auto;background:#f9fafb;border:1px solid #e5e7eb;border-radius:10px;overflow:hidden;">
    <div style="background:#0f172a;color:#ffffff;padding:22px 24px;">
      <div style="font-size:12px;letter-spacing:1px;color:#94a3b8;text-transform:uppercase;">China &amp; Global Commodity Post-Close Briefing</div>
      <div style="font-size:21px;font-weight:700;margin-top:4px;">国内外大宗商品盘后消息驱动与技术形态日报｜{esc(report.market_date)}</div>
      <div style="font-size:12px;color:#cbd5e1;margin-top:8px;line-height:1.7;">
        行情截止：{esc(report.market_date)} 收盘 ｜ 报告生成：{esc(format_bjt(report.generated_at))} ｜ 模式：{esc(mode_txt)}<br>
        国内 {len(report.varieties)} 品种：<span style="color:#fca5a5;font-weight:600;">上涨 {up_cnt}</span> · <span style="color:#86efac;font-weight:600;">下跌 {dn_cnt}</span> · 平 {flat_cnt}（强多 {strong_b} / 强空 {strong_s}） ｜ 海外 {len(report.global_varieties)} 基准：{g_up}涨 {g_dn}跌
      </div>
    </div>

    <div style="padding:20px 22px;">
      <div style="background:#ffffff;border:1px solid #e5e7eb;border-radius:8px;padding:14px 18px;">
        <div style="font-size:15px;font-weight:700;color:#0f172a;margin-bottom:6px;">一、盘后核心结论</div>
        <ul style="margin:0;padding-left:18px;font-size:14px;">{exec_html}</ul>
      </div>

      {anchor_html}
      {ratios_html}

      <div style="margin-top:20px;">
        <div style="font-size:15px;font-weight:700;color:#0f172a;margin-bottom:8px;">二、板块强弱与内外盘联动总览</div>
        <table style="width:100%;border-collapse:collapse;background:#ffffff;border:1px solid #e5e7eb;border-radius:6px;">
          <tbody>{"".join(sector_rows)}</tbody>
        </table>
      </div>

      <div style="margin-top:22px;">
        <div style="font-size:15px;font-weight:700;color:#0f172a;margin-bottom:6px;">三、重点异动与多源官方/快讯驱动拆解</div>
        {"".join(focus_cards)}
      </div>

      <div style="margin-top:20px;background:#ffffff;border:1px solid #e5e7eb;border-radius:8px;padding:14px 18px;">
        <div style="font-size:15px;font-weight:700;color:#0f172a;margin-bottom:8px;">四、技术强弱、低波蓄势与背离信号清单</div>
        <div style="font-size:13px;font-weight:700;color:#991b1b;margin-top:4px;">多头共振观察</div>
        {_ul(hl.get("bullish_resonance", []))}
        <div style="font-size:13px;font-weight:700;color:#166534;margin-top:10px;">空头共振观察</div>
        {_ul(hl.get("bearish_resonance", []))}
        <div style="font-size:13px;font-weight:700;color:#b45309;margin-top:10px;">低波蓄势 / 变盘预警（布林带宽度60日低分位）</div>
        {_ul(hl.get("squeeze_breakout_watch", []))}
        <div style="font-size:13px;font-weight:700;color:#4338ca;margin-top:10px;">背离与超买超卖提示</div>
        {_ul(hl.get("divergence_watch", []))}
      </div>

      <div style="margin-top:22px;">
        <div style="font-size:15px;font-weight:700;color:#0f172a;margin-bottom:8px;">五、全市场全景表（国内 {len(report.varieties)} + 海外 {len(report.global_varieties)} 品种）</div>
        <div style="overflow-x:auto;">
          <table style="width:100%;border-collapse:collapse;background:#ffffff;border:1px solid #e5e7eb;">
            <thead>
              <tr style="background:#0f172a;color:#ffffff;">
                <th style="padding:7px 5px;text-align:left;font-size:11px;">品种</th>
                <th style="padding:7px 5px;text-align:right;font-size:11px;">收盘价</th>
                <th style="padding:7px 5px;text-align:right;font-size:11px;">1D%</th>
                <th style="padding:7px 5px;text-align:right;font-size:11px;">5D%</th>
                <th style="padding:7px 5px;text-align:right;font-size:11px;">20D%</th>
                <th style="padding:7px 5px;text-align:right;font-size:11px;">持仓%</th>
                <th style="padding:7px 5px;text-align:left;font-size:11px;">均线结构</th>
                <th style="padding:7px 5px;text-align:right;font-size:11px;">ADX</th>
                <th style="padding:7px 5px;text-align:left;font-size:11px;">波动状态</th>
                <th style="padding:7px 5px;text-align:right;font-size:11px;">RSI</th>
                <th style="padding:7px 5px;text-align:center;font-size:11px;">强弱评级</th>
              </tr>
            </thead>
            <tbody>{"".join(scorecard_rows)}</tbody>
          </table>
        </div>
      </div>

      <div style="margin-top:22px;background:#ffffff;border:1px solid #e5e7eb;border-radius:8px;padding:14px 18px;">
        <div style="font-size:15px;font-weight:700;color:#0f172a;margin-bottom:6px;">六、多源官方与核心商品快讯摘录（精选 18 条）</div>
        <ul style="margin:0;padding-left:18px;">{"".join(flash_rows) or '<li style="font-size:12px;color:#6b7280;">当前窗口无匹配快讯。</li>'}</ul>
      </div>

      <div style="margin-top:18px;padding-top:12px;border-top:1px solid #e5e7eb;">
        {notes_html}
        <div style="font-size:11px;color:#9ca3af;margin-top:8px;line-height:1.6;">
          声明：涨跌幅按红涨绿跌着色；技术评分（-100至+100）由均线结构、短中期动量、区间分位/突破、RSI与量仓行为量化合成；ADX&ge;28代表强趋势，布林带宽度60日分位&le;18%为低波蓄势；模型推断不构成投资建议。
        </div>
      </div>
    </div>
  </div>
</body>
</html>
"""
