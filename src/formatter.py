"""Render structured briefings into concise Markdown (WeCom/WeChat) and institutional HTML (Email/PushPlus)."""

from __future__ import annotations

import html

from .models import (
    CATEGORY_LABELS,
    CATEGORY_ORDER,
    BriefingReport,
    format_bjt,
)


def build_subject(report: BriefingReport) -> str:
    """Build a concise email / push notification subject line."""
    date_str = format_bjt(report.generated_at)[:10]
    counts = {
        cat: len(report.entries_by_category.get(cat, [])) for cat in CATEGORY_ORDER
    }
    return (
        f"隔夜宏观政策早报 ({date_str}) | "
        f"特朗普{counts['trump']} · 美联储{counts['fed']} · 财政部{counts['treasury']}"
    )


def render_markdown(report: BriefingReport, *, compact: bool = False) -> str:
    """Render briefing into Markdown suitable for WeCom, ServerChan, or local archiving."""
    date_str = format_bjt(report.generated_at)[:10]
    mode_label = (
        f"AI 汇总（{report.llm_model}）" if report.used_llm else "原文直出（规则清洗）"
    )
    lines: list[str] = [
        f"# 隔夜宏观政策早报｜{date_str}",
        f"> 覆盖窗口：{format_bjt(report.window_start)} ～ {format_bjt(report.window_end)}（近 {report.lookback_hours} 小时）",
        f"> 生成模式：{mode_label}｜有效条数：{report.total_items} 条",
        "",
        "## 一、核心结论",
    ]
    for bullet in report.executive_summary:
        lines.append(f"- {bullet}")

    lines.append("")
    lines.append("## 二、跨资产映射（推断）")
    for bullet in report.asset_implications:
        lines.append(f"- {bullet}")

    section_nums = {"trump": "三", "fed": "四", "treasury": "五"}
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
    lines.append("注：事实摘录严格来源于原始信源链接；跨资产映射为模型辅助推断，不构成投资建议。")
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

    sections_html: list[str] = []
    badge_colors = {
        "trump": ("#991b1b", "#fef2f2"),
        "fed": ("#1e3a8a", "#eff6ff"),
        "treasury": ("#065f46", "#ecfdf5"),
    }

    for cat in CATEGORY_ORDER:
        label = CATEGORY_LABELS[cat]
        entries = report.entries_by_category.get(cat, [])
        fg, bg = badge_colors[cat]

        if not entries:
            body_html = (
                '<p style="margin:8px 0 0;color:#6b7280;font-size:14px;">'
                "本时间窗口内无新增官方发布或核心媒体记录。</p>"
            )
        else:
            cards: list[str] = []
            for entry in entries:
                tier_bg = "#eef2ff" if "官方" in entry.source_tier else "#f3f4f6"
                tier_fg = "#3730a3" if "官方" in entry.source_tier else "#4b5563"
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
                <span style="font-size:16px;font-weight:700;color:#111827;">{esc(label)}</span>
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
            f'<td style="padding:5px 8px;border-bottom:1px solid #e5e7eb;font-size:12px;color:#374151;">{esc(CATEGORY_LABELS.get(src.category, src.category))}</td>'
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
  <div style="max-width:760px;margin:20px auto;background:#f9fafb;border:1px solid #e5e7eb;border-radius:10px;overflow:hidden;">
    <div style="background:#0f172a;color:#ffffff;padding:22px 24px;">
      <div style="font-size:12px;letter-spacing:1px;color:#94a3b8;text-transform:uppercase;">Overnight Macro Policy Briefing</div>
      <div style="font-size:21px;font-weight:700;margin-top:4px;">隔夜宏观政策早报｜{esc(date_str)}</div>
      <div style="font-size:12px;color:#cbd5e1;margin-top:8px;line-height:1.6;">
        覆盖窗口：{esc(format_bjt(report.window_start))} ～ {esc(format_bjt(report.window_end))}（近 {report.lookback_hours} 小时）<br>
        生成模式：{esc(mode_label)}｜统计：特朗普 {counts['trump']} 条 · 美联储 {counts['fed']} 条 · 财政部 {counts['treasury']} 条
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

      {"".join(sections_html)}

      {warnings_html}

      <div style="margin-top:24px;padding-top:14px;border-top:1px solid #e5e7eb;">
        <div style="font-size:13px;font-weight:600;color:#4b5563;margin-bottom:8px;">信源抓取状态</div>
        <table style="width:100%;border-collapse:collapse;background:#ffffff;border:1px solid #e5e7eb;">
          <thead>
            <tr style="background:#f3f4f6;">
              <th style="padding:6px 8px;text-align:left;font-size:12px;color:#374151;">板块</th>
              <th style="padding:6px 8px;text-align:left;font-size:12px;color:#374151;">信源</th>
              <th style="padding:6px 8px;text-align:left;font-size:12px;color:#374151;">状态</th>
              <th style="padding:6px 8px;text-align:right;font-size:12px;color:#374151;">原始条数</th>
            </tr>
          </thead>
          <tbody>
            {"".join(health_rows)}
          </tbody>
        </table>
      </div>

      <div style="margin-top:18px;font-size:11px;color:#9ca3af;line-height:1.6;">
        声明：本早报由自动化脚本按固定窗口抓取公开官方信源与财经媒体整理而成。事实摘录以原文链接为准，跨资产映射为模型辅助推断，不构成投资建议。
      </div>
    </div>
  </div>
</body>
</html>
"""
