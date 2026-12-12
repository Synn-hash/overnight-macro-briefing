"""CLI entrypoint for the overnight macro intelligence briefing pipeline."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.env_loader import get_bool_env, get_int_env, load_dotenv
from src.fetchers import (
    enrich_official_excerpts,
    fetch_ai_assets_and_catalysts,
    fetch_all_sources,
    fetch_global_commodities_and_catalysts,
)
from src.formatter import render_html, render_markdown
from src.models import BJT, CATEGORY_LABELS, CATEGORY_ORDER, format_bjt
from src.notifiers import dispatch_all
from src.processor import filter_and_organize, load_seen_state, save_seen_state
from src.summarizer import summarize_briefing


def resolve_lookback_hours(
    *,
    cli_hours: int | None,
    config: dict,
    now_utc: datetime,
    env_hours_raw: str | None = None,
    env_monday_hours_raw: str | None = None,
) -> int:
    """Resolve effective lookback hours: CLI override > explicit env > Monday 48h > default 24h."""
    if cli_hours is not None:
        return cli_hours
    if env_hours_raw is None:
        env_hours_raw = os.environ.get("LOOKBACK_HOURS", "")
    if env_hours_raw.strip():
        try:
            return int(env_hours_raw.strip())
        except ValueError:
            pass

    now_bjt = now_utc.astimezone(BJT)
    if now_bjt.weekday() == 0:  # Monday in Beijing Time
        if env_monday_hours_raw is None:
            env_monday_hours_raw = os.environ.get("MONDAY_LOOKBACK_HOURS", "")
        if env_monday_hours_raw.strip():
            try:
                return int(env_monday_hours_raw.strip())
            except ValueError:
                pass
        return int(config.get("monday_lookback_hours", 48))

    return int(config.get("lookback_hours", 24))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="定时抓取隔夜特朗普动态、美联储与美国财政部表态，并推送至企业微信、个人微信与邮件。"
    )
    parser.add_argument(
        "--config",
        default="config.json",
        help="信源与过滤配置文件路径（默认: config.json）",
    )
    parser.add_argument(
        "--env-file",
        default=".env",
        help="本地环境变量文件路径（默认: .env）",
    )
    parser.add_argument(
        "--hours",
        type=int,
        default=None,
        help="覆盖回溯小时数（默认读取环境变量 LOOKBACK_HOURS 或 config.json 中的 24 小时）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅采集、汇总并输出到本地 output/ 目录，不发送任何推送消息，不写入去重状态",
    )
    parser.add_argument(
        "--no-llm",
        action="store_true",
        help="强制跳过大模型 API 调用，直接输出规则清洗后的结构化原文早报",
    )
    parser.add_argument(
        "--output-dir",
        default="output",
        help="本地早报输出目录（默认: output）",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    # Ensure clean UTF-8 console output on Windows terminals
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    args = parse_args(argv)
    base_dir = Path(__file__).resolve().parent
    load_dotenv(base_dir / args.env_file if not Path(args.env_file).is_absolute() else args.env_file)

    config_path = (
        Path(args.config)
        if Path(args.config).is_absolute()
        else base_dir / args.config
    )
    config = json.loads(config_path.read_text(encoding="utf-8"))

    now_utc = datetime.now(timezone.utc)
    lookback_hours = resolve_lookback_hours(
        cli_hours=args.hours,
        config=config,
        now_utc=now_utc,
    )
    dry_run = args.dry_run or get_bool_env("DRY_RUN", False)
    use_llm = (not args.no_llm) and (not get_bool_env("DISABLE_LLM", False))
    enable_state_dedup = get_bool_env("ENABLE_STATE_DEDUP", False)

    window_end = now_utc
    window_start = now_utc - timedelta(hours=lookback_hours)

    print(
        f"[1/5] 开始采集信源、海外大宗与 AI 资产行情 | 覆盖窗口: {format_bjt(window_start)} ～ {format_bjt(window_end)}（近 {lookback_hours} 小时）"
    )
    raw_items, statuses = fetch_all_sources(config, lookback_hours=lookback_hours)
    global_commodities, global_comm_catalysts, gc_statuses = (
        fetch_global_commodities_and_catalysts(
            config, window_start=window_start, window_end=window_end
        )
    )
    ai_quotes, ai_catalysts, ai_statuses = fetch_ai_assets_and_catalysts(
        config, window_start=window_start, window_end=window_end
    )
    all_statuses = statuses + gc_statuses + ai_statuses
    for st in all_statuses:
        flag = "OK" if st.ok else f"FAIL ({st.error})"
        extra_labels = {
            "global_commodities": "海外大宗",
            "ai_assets": "AI 资产",
        }
        label = CATEGORY_LABELS.get(st.category, extra_labels.get(st.category, st.category))
        print(f"  - [{label}] {st.source_name}: {flag} | 抓取 {st.fetched_count} 条")

    state_path = base_dir / "state" / "seen_items.json"
    seen_map = load_seen_state(state_path) if enable_state_dedup else {}

    print("[2/5] 时间窗口过滤与去重...")
    grouped = filter_and_organize(
        raw_items,
        window_start=window_start,
        window_end=window_end,
        config=config,
        seen_ids=set(seen_map.keys()) if enable_state_dedup else None,
    )
    for cat in CATEGORY_ORDER:
        print(f"  - {CATEGORY_LABELS[cat]}: {len(grouped[cat])} 条")

    if config.get("fetch_article_excerpts", True):
        print("[3/5] 补抓官方声明/讲话正文摘录...")
        flat_items = [item for cat in CATEGORY_ORDER for item in grouped[cat]]
        enrich_official_excerpts(
            flat_items,
            max_chars=int(config.get("max_excerpt_chars", 1500)),
            timeout=int(config.get("request_timeout_seconds", 20)),
        )
    else:
        print("[3/5] 跳过官方正文补抓（config.json 已关闭）")

    print("[4/5] 生成结构化早报...")
    report = summarize_briefing(
        grouped_items=grouped,
        source_statuses=all_statuses,
        generated_at=now_utc,
        window_start=window_start,
        window_end=window_end,
        lookback_hours=lookback_hours,
        global_commodities=global_commodities,
        global_commodity_catalysts=global_comm_catalysts,
        ai_quotes=ai_quotes,
        ai_catalysts=ai_catalysts,
        use_llm=use_llm,
    )

    out_dir = (
        Path(args.output_dir)
        if Path(args.output_dir).is_absolute()
        else base_dir / args.output_dir
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = now_utc.astimezone(BJT).strftime("%Y%m%d_%H%M")
    md_text = render_markdown(report, compact=False)
    html_text = render_html(report)

    md_path = out_dir / f"briefing_{stamp}.md"
    html_path = out_dir / f"briefing_{stamp}.html"
    latest_md = out_dir / "latest.md"
    latest_html = out_dir / "latest.html"

    md_path.write_text(md_text, encoding="utf-8")
    html_path.write_text(html_text, encoding="utf-8")
    latest_md.write_text(md_text, encoding="utf-8")
    latest_html.write_text(html_text, encoding="utf-8")
    print(f"  - 已输出本地文件: {latest_md} / {latest_html}")

    if dry_run:
        print("[5/5] Dry-run 模式已开启，跳过外部推送与去重状态写入。")
        return 0

    print("[5/5] 执行多渠道推送...")
    results = dispatch_all(report)
    enabled_count = 0
    failed_count = 0
    for res in results:
        if res.enabled:
            enabled_count += 1
            if not res.ok:
                failed_count += 1
        status_txt = "跳过" if not res.enabled else ("成功" if res.ok else "失败")
        print(f"  - [{res.channel}] {status_txt}: {res.detail}")

    if enabled_count == 0:
        print("  - 提示: 当前未配置任何推送通道环境变量，仅保存本地 output/ 文件。")

    if enable_state_dedup and failed_count == 0:
        flat_items = [item for cat in CATEGORY_ORDER for item in grouped[cat]]
        save_seen_state(state_path, seen_map, flat_items, now_utc=now_utc)

    return 1 if failed_count > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
