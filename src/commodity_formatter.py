"""Anomaly-focused HTML (primary email) and plain-text renderer for the daily commodity anomaly & attribution report."""

from __future__ import annotations

import html

from .commodity_market import VarietyTechnicals, detect_daily_anomalies
from .commodity_summarizer import CommodityCloseReport
from .models import format_bjt

SEP = "━━━━━━━━━━━━━━━━━━━━━━━━"


def _resolve_anomalies(report: CommodityCloseReport) -> list[VarietyTechnicals]:
    if report.anomalies:
        return list(report.anomalies)
    return detect_daily_anomalies(report.varieties, report.global_varieties)


def build_commodity_subject(report: CommodityCloseReport) -> str:
    anomalies = _resolve_anomalies(report)
    top_preview = " / ".join(
        f"{v.name.replace('COMEX ', '').replace('CBOT ', '').replace('ICE ', '')}{v.chg_1d_pct:+.1f}%"
        for v in anomalies[:3]
    )
    return f"每日商品异动复盘 ({report.market_date}) | {top_preview}（共{len(anomalies)}项异动）"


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


def _chip_style(val: float) -> tuple[str, str]:
    if val > 0.05:
        return "#991b1b", "#fee2e2"
    if val < -0.05:
        return "#166534", "#dcfce7"
    return "#374151", "#f3f4f6"


def render_commodity_plain_text(report: CommodityCloseReport) -> str:
    """Render concise anomaly-only plain-text fallback."""
    all_vars = list(report.varieties) + list(report.global_varieties)
    v_map: dict[str, VarietyTechnicals] = {v.symbol: v for v in all_vars}
    anomalies = _resolve_anomalies(report)
    mode_txt = report.llm_model if report.used_llm else "量化直出"

    lines: list[str] = [
        f"每日商品异动与驱动复盘（{report.market_date} 收盘）",
        f"当日显著异动 {len(anomalies)} 个品种 · 归并 {len(report.focus_varieties[:6])} 条异动主线｜{mode_txt}",
        SEP,
        "一、核心结论",
    ]
    for idx, item in enumerate(report.executive_summary[:3], start=1):
        lines.append(f"{idx}. {item}")

    lines.append("")
    lines.append("二、当日异动品种与原因拆解")
    for idx, fv in enumerate(report.focus_varieties[:6], start=1):
        syms: list[str] = []
        for s in [fv["symbol"], *(fv.get("related_symbols") or [])]:
            if s in v_map and s not in syms:
                syms.append(s)
        badges = " / ".join(
            f"{v_map[s].name}({v_map[s].chg_1d_pct:+.2f}%)" for s in syms[:6]
        )
        title = fv["name"] or (v_map[fv["symbol"]].name if fv["symbol"] in v_map else fv["symbol"])
        lines.append(f"{idx}. {title} [{fv['driver_type']}]  {badges}")
        lines.append(f"   异动原因：{fv['news_driver']}")
        lines.append(f"   跟踪观察：{fv['watch_point']}")

    lines.append("")
    lines.append(f"三、当日异动品种行情速查（仅列触发异动阈值的 {len(anomalies)} 项）")
    for v in anomalies:
        oi_txt = f"仓{v.oi_chg_pct:+.1f}%" if v.market == "domestic" else "外盘基准"
        reason = v.anomaly_reason or v.ma_alignment
        lines.append(
            f"  {v.name}({v.symbol})  {_fmt_price(v.close)}  "
            f"日{v.chg_1d_pct:+.2f}% / 5日{v.chg_5d_pct:+.2f}%  [{oi_txt}｜{reason}]"
        )

    return "\n".join(lines).strip() + "\n"


def render_commodity_markdown(report: CommodityCloseReport) -> str:
    return render_commodity_plain_text(report)


def render_commodity_html(report: CommodityCloseReport) -> str:
    """Render clean V1-header HTML focused strictly on daily anomalous varieties and their causes."""
    esc = html.escape
    all_vars = list(report.varieties) + list(report.global_varieties)
    v_map: dict[str, VarietyTechnicals] = {v.symbol: v for v in all_vars}
    anomalies = _resolve_anomalies(report)
    mode_txt = report.llm_model if report.used_llm else "量化直出"

    # Section 1: Initial V1 clean white Core Conclusions card
    exec_html = "".join(
        f'<li style="margin:7px 0;line-height:1.7;color:#1f2937;">{esc(bullet)}</li>'
        for bullet in report.executive_summary[:3]
    )

    # Section 2: Grouped Anomaly & Attribution Cards (3-6 cards, zero duplicate price narration)
    focus_cards: list[str] = []
    for fv in report.focus_varieties[:6]:
        linked_syms: list[str] = []
        for s in [fv["symbol"], *(fv.get("related_symbols") or [])]:
            if s in v_map and s not in linked_syms:
                linked_syms.append(s)

        primary_v = v_map.get(fv["symbol"])
        lead_chg = primary_v.chg_1d_pct if primary_v else 0.0
        border_c = "#b91c1c" if lead_chg > 0.1 else "#15803d" if lead_chg < -0.1 else "#64748b"

        chips_html_list: list[str] = []
        for s in linked_syms[:7]:
            vo = v_map[s]
            fg, bg = _chip_style(vo.chg_1d_pct)
            oi_extra = (
                f" 仓{vo.oi_chg_pct:+.0f}%"
                if (vo.market == "domestic" and abs(vo.oi_chg_pct) >= 12.0)
                else ""
            )
            chips_html_list.append(
                f'<span style="display:inline-block;margin:2px 5px 2px 0;padding:2px 7px;border-radius:4px;'
                f'background:{bg};color:{fg};font-size:11.5px;font-weight:600;">'
                f"{esc(vo.name)} {vo.chg_1d_pct:+.2f}%{esc(oi_extra)}</span>"
            )

        title_txt = fv["name"] or (primary_v.name if primary_v else fv["symbol"])
        chips_row = (
            f'<div style="margin:4px 0 6px;">{"".join(chips_html_list)}</div>'
            if chips_html_list
            else ""
        )

        focus_cards.append(
            f'<div style="border-left:3px solid {border_c};background:#ffffff;border-radius:0 6px 6px 0;'
            f'padding:11px 15px;margin:10px 0;box-shadow:0 1px 2px rgba(0,0,0,0.03);">'
            f'<div style="font-size:14.5px;line-height:1.45;">'
            f'<b style="color:#111827;">{esc(title_txt)}</b>&nbsp;&nbsp;'
            f'<span style="padding:2px 7px;border-radius:4px;background:#eef2ff;color:#3730a3;font-size:11px;font-weight:600;">{esc(fv["driver_type"])}</span>'
            f"</div>"
            f"{chips_row}"
            f'<div style="font-size:13px;color:#1f2937;line-height:1.65;"><b>异动原因：</b>{esc(fv["news_driver"])}</div>'
            f'<div style="font-size:12.5px;color:#4b5563;line-height:1.6;margin-top:3px;"><b>跟踪观察：</b>{esc(fv["watch_point"])}</div>'
            f"</div>"
        )

    # Section 3: Compact Table ONLY for Today's Anomalous Varieties (quiet varieties omitted)
    anom_rows: list[str] = []
    for v in anomalies:
        c1 = _pct_color(v.chg_1d_pct)
        c5 = _pct_color(v.chg_5d_pct)
        oi_cell = f"{v.oi_chg_pct:+.1f}%" if v.market == "domestic" else "外盘基准"
        reason_txt = v.anomaly_reason or v.ma_alignment
        anom_rows.append(
            "<tr>"
            f'<td style="padding:5px 8px;border-bottom:1px solid #e5e7eb;font-size:12.5px;font-weight:600;color:#111827;white-space:nowrap;">{esc(v.name)} <span style="color:#9ca3af;font-weight:400;">{esc(v.symbol)}</span></td>'
            f'<td style="padding:5px 8px;border-bottom:1px solid #e5e7eb;font-size:12.5px;text-align:right;color:#111827;">{esc(_fmt_price(v.close))}</td>'
            f'<td style="padding:5px 8px;border-bottom:1px solid #e5e7eb;font-size:12.5px;text-align:right;font-weight:700;color:{c1};">{v.chg_1d_pct:+.2f}%</td>'
            f'<td style="padding:5px 8px;border-bottom:1px solid #e5e7eb;font-size:12px;text-align:right;color:{c5};">{v.chg_5d_pct:+.2f}%</td>'
            f'<td style="padding:5px 8px;border-bottom:1px solid #e5e7eb;font-size:12px;text-align:right;color:#4b5563;white-space:nowrap;">{esc(oi_cell)}</td>'
            f'<td style="padding:5px 8px;border-bottom:1px solid #e5e7eb;font-size:11.5px;color:#374151;">{esc(reason_txt)}</td>'
            "</tr>"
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
  <div style="max-width:760px;margin:20px auto;background:#f9fafb;border:1px solid #e5e7eb;border-radius:10px;overflow:hidden;">
    <div style="background:#0f172a;color:#ffffff;padding:22px 24px;">
      <div style="font-size:12px;letter-spacing:1px;color:#94a3b8;text-transform:uppercase;">Daily Commodity Anomaly &amp; Attribution Briefing</div>
      <div style="font-size:21px;font-weight:700;margin-top:4px;">每日商品异动与驱动复盘｜{esc(report.market_date)}</div>
      <div style="font-size:12px;color:#cbd5e1;margin-top:8px;">
        仅展示当日显著异动品种（共筛选 {len(anomalies)} 个异动合约 · 归并 {len(report.focus_varieties[:6])} 条异动主线 ｜ {esc(mode_txt)}）
      </div>
    </div>

    <div style="padding:20px 24px;">
      <div style="background:#ffffff;border:1px solid #e5e7eb;border-radius:8px;padding:14px 18px;">
        <div style="font-size:15px;font-weight:700;color:#0f172a;margin-bottom:6px;">一、核心结论</div>
        <ul style="margin:0;padding-left:18px;font-size:14px;">
          {exec_html}
        </ul>
      </div>

      <div style="margin-top:20px;">
        <div style="font-size:15px;font-weight:700;color:#111827;border-bottom:2px solid #e5e7eb;padding-bottom:6px;margin-bottom:8px;">二、当日异动品种与原因拆解</div>
        {"".join(focus_cards)}
      </div>

      <div style="margin-top:20px;">
        <div style="font-size:15px;font-weight:700;color:#111827;border-bottom:2px solid #e5e7eb;padding-bottom:6px;margin-bottom:8px;">三、当日异动品种行情速查（共 {len(anomalies)} 项，无异动品种已省略）</div>
        <div style="overflow-x:auto;">
          <table style="width:100%;border-collapse:collapse;background:#ffffff;border:1px solid #e5e7eb;">
            <thead>
              <tr style="background:#f3f4f6;">
                <th style="padding:6px 8px;text-align:left;font-size:11.5px;color:#374151;">异动品种</th>
                <th style="padding:6px 8px;text-align:right;font-size:11.5px;color:#374151;">收盘</th>
                <th style="padding:6px 8px;text-align:right;font-size:11.5px;color:#374151;">当日 1D</th>
                <th style="padding:6px 8px;text-align:right;font-size:11.5px;color:#374151;">近 5D</th>
                <th style="padding:6px 8px;text-align:right;font-size:11.5px;color:#374151;">持仓变化</th>
                <th style="padding:6px 8px;text-align:left;font-size:11.5px;color:#374151;">异动特征</th>
              </tr>
            </thead>
            <tbody>{"".join(anom_rows)}</tbody>
          </table>
        </div>
      </div>

      {warn_html}

      <div style="margin-top:16px;font-size:11px;color:#9ca3af;line-height:1.6;">
        生成：{esc(format_bjt(report.generated_at))} ｜ 注：仅纳入触发日涨跌、持仓巨变或20日高低点突破阈值的异动合约；红涨绿跌着色；推断不构成投资建议。
      </div>
    </div>
  </div>
</body>
</html>"""
