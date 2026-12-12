"""Render structured briefings into concise Markdown (WeCom/WeChat) and institutional HTML (Email/PushPlus)."""

from __future__ import annotations

import html

from .models import (
    CATEGORY_LABELS,
    CATEGORY_ORDER,
    BriefingReport,
    format_bjt,
)

HEALTH_CATEGORY_LABELS = {
    **CATEGORY_LABELS,
    "global_commodities": "海外重点大宗商品",
    "ai_assets": "AI 资产行情与催化",
}


def _pct_color(val: float) -> str:
    # Unified red-up / green-down convention across both morning and post-close briefings
    if val > 0.05:
        return "#b91c1c"
    if val < -0.05:
        return "#15803d"
    return "#4b5563"


def _alert_style(alert: str) -> tuple[str, str]:
    if "新高" in alert or "上穿" in alert or "大涨" in alert:
        return ("#991b1b", "#fee2e2")
    if "新低" in alert or "跌破" in alert or "大跌" in alert:
        return ("#166534", "#dcfce7")
    return ("#4b5563", "#f3f4f6")


def build_subject(report: BriefingReport) -> str:
    """Build a concise email / push notification subject line."""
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
        extra_parts.append(f"AI({avg_1d:+.1f}%)")
    suffix = " · " + " · ".join(extra_parts) if extra_parts else ""
    return (
        f"早盘宏观、商品与AI提示 ({date_str}) | "
        f"特朗普{counts['trump']} · 美联储{counts['fed']} · 财政部{counts['treasury']} · 中东{counts['middle_east']}{suffix}"
    )


def render_markdown(report: BriefingReport, *, compact: bool = False) -> str:
    """Render briefing into Markdown suitable for WeCom, ServerChan, or local archiving."""
    date_str = format_bjt(report.generated_at)[:10]
    mode_label = (
        f"AI 汇总（{report.llm_model}）" if report.used_llm else "原文直出（规则清洗）"
    )
    lines: list[str] = [
        f"# 隔夜宏观政策、海外大宗、中东地缘与 AI 资产早报｜{date_str}",
        f"> 覆盖窗口：{format_bjt(report.window_start)} ～ {format_bjt(report.window_end)}（近 {report.lookback_hours} 小时）",
        f"> 生成模式：{mode_label}｜资讯：{report.total_items} 条｜海外商品：{len(report.global_commodities)} 项｜AI 标的：{len(report.ai_quotes)} 只",
        "",
        "## 一、核心结论",
    ]
    for bullet in report.executive_summary:
        lines.append(f"- {bullet}")

    lines.append("")
    lines.append("## 二、跨资产映射（推断）")
    for bullet in report.asset_implications:
        lines.append(f"- {bullet}")

    if report.global_commodities:
        trade_date = report.global_commodities[0].trade_date
        lines.append("")
        lines.append(f"## 三、海外重点大宗商品隔夜走势、驱动与 09:00 早盘映射（{trade_date} 收盘）")
        for note in report.commodity_commentary:
            lines.append(f"- {note}")
        if report.morning_open_mapping:
            lines.append("")
            lines.append("### 09:00 国内早盘开盘映射提示")
            for m in report.morning_open_mapping:
                lines.append(f"- {m}")
        lines.append("")
        lines.append("| 板块 | 标的 | 收盘 | 1D% | 5D% | 20D% | 关键位触发 | 国内映射 |")
        lines.append("| :--- | :--- | ---: | ---: | ---: | ---: | :--- | :--- |")
        for q in report.global_commodities:
            lines.append(
                f"| {q.group} | {q.name}({q.symbol}) | {q.close:,.2f} | {q.chg_1d_pct:+.2f}% | "
                f"{q.chg_5d_pct:+.2f}% | {q.chg_20d_pct:+.2f}% | {q.tech_alert} | {q.domestic_map} |"
            )

    if report.ai_quotes:
        trade_date = report.ai_quotes[0].trade_date
        lines.append("")
        lines.append(f"## 四、AI 核心资产隔夜价格变化（美股 {trade_date} 收盘）")
        for note in report.ai_commentary:
            lines.append(f"- {note}")
        lines.append("")
        lines.append("| 分组 | 标的 | 收盘价(USD) | 1D% | 5D% | 20D% |")
        lines.append("| :--- | :--- | ---: | ---: | ---: | ---: |")
        for q in report.ai_quotes:
            lines.append(
                f"| {q.group} | {q.name}({q.symbol}) | {q.close:,.2f} | {q.chg_1d_pct:+.2f}% | {q.chg_5d_pct:+.2f}% | {q.chg_20d_pct:+.2f}% |"
            )

    section_nums = {
        "trump": "五",
        "fed": "六",
        "treasury": "七",
        "middle_east": "八",
    }
    for cat in CATEGORY_ORDER:
        label = CATEGORY_LABELS[cat]
        entries = report.entries_by_category.get(cat, [])
        lines.append("")
        lines.append(f"## {section_nums[cat]}、{label}（{len(entries)} 条）")
        if not entries:
            lines.append("- 本时间窗口内无新增记录。")
            continue

        max_render = 6 if compact else len(entries)
        for idx, entry in enumerate(entries[:max_render], start=1):
            link_part = f" [原文]({entry.url})" if entry.url else ""
            lines.append(
                f"{idx}. **{entry.headline_zh}**（{entry.time_bjt}｜{entry.policy_bias}｜{entry.source_tier}）"
            )
            if entry.fact_summary:
                summary_text = entry.fact_summary
                if compact and len(summary_text) > 160:
                    summary_text = summary_text[:157].rstrip() + "..."
                lines.append(f"   - {summary_text}（来源：{entry.source_name}）{link_part}")
            else:
                lines.append(f"   - 来源：{entry.source_name}{link_part}")

        if compact and len(entries) > max_render:
            lines.append(
                f"- 其余 {len(entries) - max_render} 条完整内容详见电子邮件或本地存档。"
            )

    failed_sources = [s for s in report.source_statuses if not s.ok]
    if report.warnings or failed_sources:
        lines.append("")
        lines.append("## 附：运行告警与信源健康")
        for warn in report.warnings:
            lines.append(f"- {warn}")
        for src in failed_sources:
            lines.append(f"- 抓取失败：{src.source_name}（{src.error[:120]}）")

    lines.append("")
    lines.append("---")
    lines.append("注：事实摘录严格来源于原始信源链接；海外商品与 AI 资产行情取自 Yahoo Finance 公开日线（红涨绿跌）；推断不构成投资建议。")
    return "\n".join(lines).strip() + "\n"


def render_html(report: BriefingReport) -> str:
    """Render an institutional-grade responsive HTML briefing for email & PushPlus."""
    esc = html.escape
    date_str = format_bjt(report.generated_at)[:10]
    mode_label = (
        f"AI 汇总（{report.llm_model}）" if report.used_llm else "原文直出（规则清洗）"
    )
    counts = {
        cat: len(report.entries_by_category.get(cat, [])) for cat in CATEGORY_ORDER
    }

    exec_html = "".join(
        f'<li style="margin:6px 0;line-height:1.65;color:#1f2937;">{esc(item)}</li>'
        for item in report.executive_summary
    )
    asset_html = "".join(
        f'<li style="margin:6px 0;line-height:1.65;color:#374151;">{esc(item)}</li>'
        for item in report.asset_implications
    )

    # Section 3: Global benchmark commodities + 09:00 open mapping
    global_comm_html = ""
    if report.global_commodities:
        trade_date = report.global_commodities[0].trade_date
        comm_only = [q for q in report.global_commodities if q.group != "宏观锚"]
        up_c = sum(1 for q in comm_only if q.chg_1d_pct > 0)
        dn_c = sum(1 for q in comm_only if q.chg_1d_pct < 0)

        comm_notes_html = "".join(
            f'<li style="margin:4px 0;font-size:13px;color:#374151;line-height:1.6;">{esc(n)}</li>'
            for n in report.commodity_commentary
        )
        mapping_html = ""
        if report.morning_open_mapping:
            map_items = "".join(
                f'<li style="margin:4px 0;font-size:13px;color:#1e293b;line-height:1.6;">{esc(m)}</li>'
                for m in report.morning_open_mapping
            )
            mapping_html = (
                '<div style="background:#fff7ed;border:1px solid #fed7aa;border-radius:8px;padding:12px 16px;margin-bottom:10px;">'
                '<div style="font-size:13px;font-weight:700;color:#9a3412;margin-bottom:4px;">09:00 国内早盘开盘映射提示</div>'
                f'<ul style="margin:0;padding-left:18px;">{map_items}</ul>'
                "</div>"
            )

        groups_order: list[str] = []
        for q in report.global_commodities:
            if q.group not in groups_order:
                groups_order.append(q.group)

        gc_rows: list[str] = []
        for grp in groups_order:
            gc_rows.append(
                f'<tr style="background:#f1f5f9;">'
                f'<td colspan="7" style="padding:5px 8px;font-size:11px;font-weight:700;color:#0f172a;">{esc(grp)}</td>'
                f"</tr>"
            )
            for q in [x for x in report.global_commodities if x.group == grp]:
                c1 = _pct_color(q.chg_1d_pct)
                c5 = _pct_color(q.chg_5d_pct)
                c20 = _pct_color(q.chg_20d_pct)
                a_fg, a_bg = _alert_style(q.tech_alert)
                gc_rows.append(
                    "<tr>"
                    f'<td style="padding:6px 7px;border-bottom:1px solid #e5e7eb;font-size:12px;font-weight:600;color:#111827;white-space:nowrap;">{esc(q.name)} <span style="color:#9ca3af;font-weight:400;">{esc(q.symbol)}</span></td>'
                    f'<td style="padding:6px 7px;border-bottom:1px solid #e5e7eb;font-size:12px;text-align:right;color:#111827;">{q.close:,.2f}</td>'
                    f'<td style="padding:6px 7px;border-bottom:1px solid #e5e7eb;font-size:12px;text-align:right;font-weight:700;color:{c1};">{q.chg_1d_pct:+.2f}%</td>'
                    f'<td style="padding:6px 7px;border-bottom:1px solid #e5e7eb;font-size:12px;text-align:right;color:{c5};">{q.chg_5d_pct:+.2f}%</td>'
                    f'<td style="padding:6px 7px;border-bottom:1px solid #e5e7eb;font-size:12px;text-align:right;color:{c20};">{q.chg_20d_pct:+.2f}%</td>'
                    f'<td style="padding:6px 7px;border-bottom:1px solid #e5e7eb;font-size:11px;text-align:center;white-space:nowrap;"><span style="padding:2px 6px;border-radius:4px;background:{a_bg};color:{a_fg};font-weight:600;">{esc(q.tech_alert)}</span></td>'
                    f'<td style="padding:6px 7px;border-bottom:1px solid #e5e7eb;font-size:11px;color:#4b5563;white-space:nowrap;">{esc(q.domestic_map)}</td>'
                    "</tr>"
                )

        global_comm_html = f"""
        <div style="margin-top:20px;">
          <div style="display:flex;align-items:center;border-bottom:2px solid #e5e7eb;padding-bottom:6px;margin-bottom:10px;">
            <span style="font-size:16px;font-weight:700;color:#111827;">三、海外重点大宗商品隔夜走势与早盘映射</span>
            <span style="margin-left:8px;font-size:12px;padding:2px 8px;border-radius:10px;background:#fef3c7;color:#92400e;font-weight:600;">外盘 {esc(trade_date)} 收盘 · {up_c}涨{dn_c}跌</span>
          </div>
          <div style="background:#ffffff;border:1px solid #e5e7eb;border-radius:8px;padding:12px 16px;margin-bottom:10px;">
            <ul style="margin:0;padding-left:18px;">{comm_notes_html}</ul>
          </div>
          {mapping_html}
          <div style="overflow-x:auto;">
            <table style="width:100%;border-collapse:collapse;background:#ffffff;border:1px solid #e5e7eb;">
              <thead>
                <tr style="background:#0f172a;color:#ffffff;">
                  <th style="padding:7px 7px;text-align:left;font-size:11px;">海外基准</th>
                  <th style="padding:7px 7px;text-align:right;font-size:11px;">最新收盘</th>
                  <th style="padding:7px 7px;text-align:right;font-size:11px;">隔夜 1D%</th>
                  <th style="padding:7px 7px;text-align:right;font-size:11px;">5D%</th>
                  <th style="padding:7px 7px;text-align:right;font-size:11px;">20D%</th>
                  <th style="padding:7px 7px;text-align:center;font-size:11px;">技术触发</th>
                  <th style="padding:7px 7px;text-align:left;font-size:11px;">国内映射</th>
                </tr>
              </thead>
              <tbody>{"".join(gc_rows)}</tbody>
            </table>
          </div>
        </div>
        """

    # Section 4: AI Assets overnight price table & commentary
    ai_block_html = ""
    if report.ai_quotes:
        trade_date = report.ai_quotes[0].trade_date
        avg_1d = sum(q.chg_1d_pct for q in report.ai_quotes) / len(report.ai_quotes)
        up_cnt = sum(1 for q in report.ai_quotes if q.chg_1d_pct > 0)
        dn_cnt = sum(1 for q in report.ai_quotes if q.chg_1d_pct < 0)
        ai_notes_html = "".join(
            f'<li style="margin:4px 0;font-size:13px;color:#374151;line-height:1.6;">{esc(n)}</li>'
            for n in report.ai_commentary
        )

        groups_order = []
        for q in report.ai_quotes:
            if q.group not in groups_order:
                groups_order.append(q.group)

        ai_rows: list[str] = []
        for grp in groups_order:
            ai_rows.append(
                f'<tr style="background:#f1f5f9;">'
                f'<td colspan="5" style="padding:5px 8px;font-size:11px;font-weight:700;color:#0f172a;">{esc(grp)}</td>'
                f"</tr>"
            )
            for q in [x for x in report.ai_quotes if x.group == grp]:
                c1 = _pct_color(q.chg_1d_pct)
                c5 = _pct_color(q.chg_5d_pct)
                c20 = _pct_color(q.chg_20d_pct)
                ai_rows.append(
                    "<tr>"
                    f'<td style="padding:6px 8px;border-bottom:1px solid #e5e7eb;font-size:12px;font-weight:600;color:#111827;">{esc(q.name)} <span style="color:#9ca3af;font-weight:400;">{esc(q.symbol)}</span></td>'
                    f'<td style="padding:6px 8px;border-bottom:1px solid #e5e7eb;font-size:12px;text-align:right;color:#111827;">${q.close:,.2f}</td>'
                    f'<td style="padding:6px 8px;border-bottom:1px solid #e5e7eb;font-size:12px;text-align:right;font-weight:700;color:{c1};">{q.chg_1d_pct:+.2f}%</td>'
                    f'<td style="padding:6px 8px;border-bottom:1px solid #e5e7eb;font-size:12px;text-align:right;color:{c5};">{q.chg_5d_pct:+.2f}%</td>'
                    f'<td style="padding:6px 8px;border-bottom:1px solid #e5e7eb;font-size:12px;text-align:right;color:{c20};">{q.chg_20d_pct:+.2f}%</td>'
                    "</tr>"
                )

        avg_color = _pct_color(avg_1d)
        ai_block_html = f"""
        <div style="margin-top:20px;">
          <div style="display:flex;align-items:center;border-bottom:2px solid #e5e7eb;padding-bottom:6px;margin-bottom:10px;">
            <span style="font-size:16px;font-weight:700;color:#111827;">四、AI 核心资产隔夜价格变化</span>
            <span style="margin-left:8px;font-size:12px;padding:2px 8px;border-radius:10px;background:#eef2ff;color:#3730a3;font-weight:600;">美股 {esc(trade_date)} 收盘 · {up_cnt}涨{dn_cnt}跌 · 均 <span style="color:{avg_color};">{avg_1d:+.2f}%</span></span>
          </div>
          <div style="background:#ffffff;border:1px solid #e5e7eb;border-radius:8px;padding:12px 16px;margin-bottom:10px;">
            <ul style="margin:0;padding-left:18px;">{ai_notes_html}</ul>
          </div>
          <div style="overflow-x:auto;">
            <table style="width:100%;border-collapse:collapse;background:#ffffff;border:1px solid #e5e7eb;">
              <thead>
                <tr style="background:#0f172a;color:#ffffff;">
                  <th style="padding:7px 8px;text-align:left;font-size:11px;">标的</th>
                  <th style="padding:7px 8px;text-align:right;font-size:11px;">最新收盘</th>
                  <th style="padding:7px 8px;text-align:right;font-size:11px;">隔夜 1D%</th>
                  <th style="padding:7px 8px;text-align:right;font-size:11px;">5D%</th>
                  <th style="padding:7px 8px;text-align:right;font-size:11px;">20D%</th>
                </tr>
              </thead>
              <tbody>{"".join(ai_rows)}</tbody>
            </table>
          </div>
          <div style="font-size:11px;color:#9ca3af;margin-top:5px;">注：海外商品与 AI 资产涨跌幅均按国内习惯「红涨绿跌」着色，数据源为 Yahoo Finance 公开日线。</div>
        </div>
        """

    sections_html: list[str] = []
    badge_colors = {
        "trump": ("#991b1b", "#fef2f2"),
        "fed": ("#1e3a8a", "#eff6ff"),
        "treasury": ("#065f46", "#ecfdf5"),
        "middle_east": ("#b45309", "#fffbeb"),
    }
    section_nums = {
        "trump": "五",
        "fed": "六",
        "treasury": "七",
        "middle_east": "八",
    }

    for cat in CATEGORY_ORDER:
        label = CATEGORY_LABELS[cat]
        entries = report.entries_by_category.get(cat, [])
        fg, bg = badge_colors[cat]

        if not entries:
            body_html = (
                '<p style="margin:8px 0 0;color:#6b7280;font-size:14px;">'
                "本时间窗口内无新增核心记录。</p>"
            )
        else:
            cards: list[str] = []
            for entry in entries:
                is_primary = ("官方" in entry.source_tier) or ("一手" in entry.source_tier)
                tier_bg = "#eef2ff" if is_primary else "#f3f4f6"
                tier_fg = "#3730a3" if is_primary else "#4b5563"
                link_html = (
                    f'<a href="{esc(entry.url)}" target="_blank" '
                    f'style="color:#1d4ed8;text-decoration:none;font-weight:500;">查看原文 &rarr;</a>'
                    if entry.url
                    else ""
                )
                cards.append(
                    f"""
                    <div style="border-left:3px solid {fg};padding:10px 14px;margin:12px 0;background:#ffffff;border-radius:0 6px 6px 0;box-shadow:0 1px 2px rgba(0,0,0,0.04);">
                      <div style="font-size:12px;color:#6b7280;margin-bottom:5px;">
                        <span style="display:inline-block;padding:2px 7px;border-radius:4px;background:{tier_bg};color:{tier_fg};font-weight:600;margin-right:6px;">{esc(entry.source_tier)}</span>
                        <span style="display:inline-block;padding:2px 7px;border-radius:4px;background:{bg};color:{fg};margin-right:6px;">{esc(entry.policy_bias)}</span>
                        <span>{esc(entry.time_bjt)}</span>
                      </div>
                      <div style="font-size:15px;font-weight:600;color:#111827;line-height:1.5;margin-bottom:6px;">
                        {esc(entry.headline_zh)}
                      </div>
                      <div style="font-size:14px;color:#374151;line-height:1.68;margin-bottom:8px;">
                        {esc(entry.fact_summary)}
                      </div>
                      <div style="font-size:12px;color:#6b7280;">
                        来源：{esc(entry.source_name)}&nbsp;&nbsp;{link_html}
                      </div>
                    </div>
                    """
                )
            body_html = "".join(cards)

        sections_html.append(
            f"""
            <div style="margin-top:22px;">
              <div style="display:flex;align-items:center;border-bottom:2px solid #e5e7eb;padding-bottom:6px;margin-bottom:10px;">
                <span style="font-size:16px;font-weight:700;color:#111827;">{section_nums[cat]}、{esc(label)}</span>
                <span style="margin-left:8px;font-size:12px;padding:2px 8px;border-radius:10px;background:{bg};color:{fg};font-weight:600;">{len(entries)} 条</span>
              </div>
              {body_html}
            </div>
            """
        )

    health_rows: list[str] = []
    for src in report.source_statuses:
        status_badge = (
            '<span style="color:#065f46;font-weight:600;">正常</span>'
            if src.ok
            else f'<span style="color:#991b1b;font-weight:600;">失败 ({esc(src.error[:60])})</span>'
        )
        health_rows.append(
            f"<tr>"
            f'<td style="padding:5px 8px;border-bottom:1px solid #e5e7eb;font-size:12px;color:#374151;">{esc(HEALTH_CATEGORY_LABELS.get(src.category, src.category))}</td>'
            f'<td style="padding:5px 8px;border-bottom:1px solid #e5e7eb;font-size:12px;color:#374151;">{esc(src.source_name)}</td>'
            f'<td style="padding:5px 8px;border-bottom:1px solid #e5e7eb;font-size:12px;">{status_badge}</td>'
            f'<td style="padding:5px 8px;border-bottom:1px solid #e5e7eb;font-size:12px;color:#374151;text-align:right;">{src.fetched_count}</td>'
            f"</tr>"
        )

    warnings_html = ""
    if report.warnings:
        warn_items = "".join(
            f'<li style="margin:4px 0;font-size:12px;color:#92400e;">{esc(w)}</li>'
            for w in report.warnings
        )
        warnings_html = (
            '<div style="margin-top:16px;padding:10px 14px;background:#fffbeb;border:1px solid #fde68a;border-radius:6px;">'
            '<div style="font-size:13px;font-weight:600;color:#92400e;margin-bottom:4px;">运行提示</div>'
            f'<ul style="margin:0;padding-left:18px;">{warn_items}</ul>'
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
  <div style="max-width:820px;margin:20px auto;background:#f9fafb;border:1px solid #e5e7eb;border-radius:10px;overflow:hidden;">
    <div style="background:#0f172a;color:#ffffff;padding:22px 24px;">
      <div style="font-size:12px;letter-spacing:1px;color:#94a3b8;text-transform:uppercase;">Overnight Macro, Global Commodities, Geopolitics &amp; AI Assets</div>
      <div style="font-size:21px;font-weight:700;margin-top:4px;">隔夜宏观、海外大宗、中东地缘与 AI 资产早报｜{esc(date_str)}</div>
      <div style="font-size:12px;color:#cbd5e1;margin-top:8px;line-height:1.65;">
        覆盖窗口：{esc(format_bjt(report.window_start))} ～ {esc(format_bjt(report.window_end))}（近 {report.lookback_hours} 小时）<br>
        生成模式：{esc(mode_label)}｜海外商品 {len(report.global_commodities)} 项 · AI 标的 {len(report.ai_quotes)} 只 · 特朗普 {counts['trump']} · 美联储 {counts['fed']} · 财政部 {counts['treasury']} · 中东 {counts['middle_east']}
      </div>
    </div>

    <div style="padding:20px 24px;">
      <div style="background:#ffffff;border:1px solid #e5e7eb;border-radius:8px;padding:14px 18px;">
        <div style="font-size:15px;font-weight:700;color:#0f172a;margin-bottom:6px;">一、核心结论</div>
        <ul style="margin:0;padding-left:18px;font-size:14px;">
          {exec_html}
        </ul>
      </div>

      <div style="background:#f8fafc;border:1px solid #cbd5e1;border-radius:8px;padding:14px 18px;margin-top:14px;">
        <div style="font-size:15px;font-weight:700;color:#0f172a;margin-bottom:6px;">二、跨资产映射（推断）</div>
        <ul style="margin:0;padding-left:18px;font-size:14px;">
          {asset_html}
        </ul>
      </div>

      {global_comm_html}

      {ai_block_html}

      {"".join(sections_html)}

      {warnings_html}

      <div style="margin-top:24px;padding-top:14px;border-top:1px solid #e5e7eb;">
        <div style="font-size:13px;font-weight:600;color:#4b5563;margin-bottom:8px;">信源与行情抓取状态</div>
        <table style="width:100%;border-collapse:collapse;background:#ffffff;border:1px solid #e5e7eb;">
          <thead>
            <tr style="background:#f3f4f6;">
              <th style="padding:6px 8px;text-align:left;font-size:12px;color:#374151;">板块</th>
              <th style="padding:6px 8px;text-align:left;font-size:12px;color:#374151;">信源</th>
              <th style="padding:6px 8px;text-align:left;font-size:12px;color:#374151;">状态</th>
              <th style="padding:6px 8px;text-align:right;font-size:12px;color:#374151;">条数/标的数</th>
            </tr>
          </thead>
          <tbody>
            {"".join(health_rows)}
          </tbody>
        </table>
      </div>

      <div style="margin-top:18px;font-size:11px;color:#9ca3af;line-height:1.6;">
        声明：本早报由自动化脚本按固定窗口抓取公开官方信源、国际通讯社与 Yahoo Finance 公开日线整理而成。事实摘录以原文链接为准，09:00 开盘映射与跨资产推断不构成投资建议。
      </div>
    </div>
  </div>
</body>
</html>
"""
