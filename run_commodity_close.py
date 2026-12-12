"""CLI entrypoint for the daily 16:00 BJT domestic + global commodity post-close briefing."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.commodity_formatter import (
    build_commodity_subject,
    render_commodity_html,
    render_commodity_markdown,
)
from src.commodity_market import (
    compute_cross_variety_ratios,
    detect_daily_anomalies,
    fetch_domestic_technicals,
    fetch_global_commodity_technicals,
    fetch_macro_anchors,
)
from src.commodity_summarizer import summarize_commodity_close
from src.env_loader import get_bool_env, load_dotenv
from src.jin10_news import (
    fetch_eastmoney_commodity_flashes,
    fetch_jin10_flashes,
    fetch_official_and_authoritative_news,
    fetch_targeted_anomaly_drivers,
    filter_and_match_flashes,
    resolve_causal_news_window,
)
from src.models import BJT
from src.notifiers import send_email_message


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="每天 16:00 收盘后，采集国内 44 + 海外 10 大商品技术形态、跨品种比价及多源官方/快讯消息流并发送邮件复盘。"
    )
    parser.add_argument(
        "--config",
        default="commodities_config.json",
        help="品种与信息流配置文件路径（默认: commodities_config.json）",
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
        help="消息流回溯小时数（默认 24 小时）",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="覆盖大模型名（默认 COMMODITY_LLM_MODEL 或 gemini-4-neon）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅生成本地 output/commodity_latest.* 文件，不发送邮件",
    )
    parser.add_argument(
        "--no-llm",
        action="store_true",
        help="跳过大模型调用，直接输出纯量化规则复盘",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="忽略非交易日跳过逻辑（用于周末/节假日手动试跑）",
    )
    parser.add_argument(
        "--date",
        default=None,
        help="历史回溯指定交易日（格式 YYYY-MM-DD，切片截至该日收盘并按精确日期区间检索归因）",
    )
    parser.add_argument(
        "--output-dir",
        default="output",
        help="本地输出目录（默认: output）",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    args = parse_args(argv)
    base_dir = Path(__file__).resolve().parent
    load_dotenv(
        base_dir / args.env_file
        if not Path(args.env_file).is_absolute()
        else args.env_file
    )

    config_path = (
        Path(args.config)
        if Path(args.config).is_absolute()
        else base_dir / args.config
    )
    config = json.loads(config_path.read_text(encoding="utf-8"))

    import os

    env_hours_raw = os.environ.get("COMMODITY_LOOKBACK_HOURS", "").strip()
    explicit_hours = (
        args.hours
        if args.hours is not None
        else (int(env_hours_raw) if env_hours_raw.isdigit() else None)
    )
    dry_run = args.dry_run or get_bool_env("DRY_RUN", False)
    use_llm = (not args.no_llm) and (not get_bool_env("DISABLE_LLM", False))
    as_of_date = (args.date or "").strip() or None
    skip_non_trading = (not args.force) and (not as_of_date) and get_bool_env("SKIP_NON_TRADING_DAY", False)

    now_utc = datetime.now(timezone.utc)
    now_bjt = now_utc.astimezone(BJT)
    today_bjt = now_bjt.strftime("%Y-%m-%d")

    print(
        f"[1/5] 采集国内 {len(config.get('varieties', []))} 个活跃主力品种 K 线并计算技术形态与比价..."
    )
    varieties, klines, market_errors = fetch_domestic_technicals(config, as_of_date=as_of_date)
    if not varieties:
        print("错误: 未能获取任何国内商品行情数据。", market_errors)
        return 1

    date_counts = Counter(v.trade_date for v in varieties)
    market_date = date_counts.most_common(1)[0][0]
    cross_ratios = compute_cross_variety_ratios(klines)
    print(
        f"  - 成功计算 {len(varieties)} 个国内品种 + {len(cross_ratios)} 组跨品种比价 | 最新收盘日: {market_date}"
    )

    if skip_non_trading and market_date != today_bjt:
        print(
            f"[跳过] 今日 ({today_bjt}) 非国内期货交易日或收盘行情尚未更新（最新交易日 {market_date}），已自动跳过发信。"
        )
        return 0

    print(
        f"[2/5] 抓取海外 {len(config.get('global_varieties', []))} 大基准商品技术形态与宏观锚定..."
    )
    global_varieties, global_errors = fetch_global_commodity_technicals(config, as_of_date=market_date if as_of_date else None)
    macro_anchors = fetch_macro_anchors(config, as_of_date=market_date if as_of_date else None)
    anomalies = detect_daily_anomalies(varieties, global_varieties)
    print(
        f"  - 获取海外商品 {len(global_varieties)} 项、宏观锚定 {len(macro_anchors)} 项 | 识别当日显著异动品种 {len(anomalies)} 个"
    )
    if global_errors:
        print(f"  - 海外局部告警: {global_errors[:3]}")

    window_start_bjt, window_end_bjt, domestic_cutoff_bjt, lookback_hours = (
        resolve_causal_news_window(market_date, now_bjt, explicit_hours)
    )
    print(
        f"[3/5] 针对当日 {len(anomalies)} 个异动品种定向追索边际驱动与官方信息流（{window_start_bjt.strftime('%m-%d %H:%M')} ～ {window_end_bjt.strftime('%m-%d %H:%M')} BJT）..."
    )
    targeted_items, targeted_status = fetch_targeted_anomaly_drivers(
        anomalies=anomalies,
        window_start_bjt=window_start_bjt,
        window_end_bjt=window_end_bjt,
        timeout=int(config.get("request_timeout_seconds", 15)),
    )
    official_items, official_notes = fetch_official_and_authoritative_news(
        config=config,
        window_start_bjt=window_start_bjt,
        window_end_bjt=window_end_bjt,
    )
    jin10_items, jin10_status = fetch_jin10_flashes(
        window_start_bjt=window_start_bjt,
        window_end_bjt=window_end_bjt,
        max_pages=int(config.get("jin10_max_pages", 25)),
        timeout=int(config.get("request_timeout_seconds", 15)),
    )
    em_items, em_status = fetch_eastmoney_commodity_flashes(
        window_start_bjt=window_start_bjt,
        window_end_bjt=window_end_bjt,
        page_size=int(config.get("eastmoney_page_size", 50)),
        max_pages=int(config.get("eastmoney_max_pages", 2)),
        timeout=int(config.get("request_timeout_seconds", 15)),
    )
    print(f"  - 异动定向归因检索: {targeted_status}")
    for note in official_notes:
        print(f"  - {note}")
    print(f"  - 金十数据: {jin10_status}")
    print(f"  - 东方财富商品快讯: {em_status}")

    flashes, flashes_by_symbol = filter_and_match_flashes(
        targeted_items + official_items + jin10_items + em_items,
        config,
        domestic_cutoff_bjt=domestic_cutoff_bjt,
    )
    hard_fact_cnt = sum(1 for f in flashes if f.evidence_type == "硬事实催化")
    official_kept = sum(
        1 for f in flashes if f.source_tier in ("官方/交易所", "国际官方", "行业权威")
    )
    matched_var_cnt = sum(1 for v_list in flashes_by_symbol.values() if v_list)
    print(
        f"  - 收敛去噪后保留 {len(flashes)} 条（硬事实催化 {hard_fact_cnt} 条 / 官方及行业权威 {official_kept} 条），有效匹配 {matched_var_cnt} 个国内外品种"
    )

    source_notes = [
        f"行情来源：新浪国内主力连续日线（{len(varieties)} 品种，截至 {market_date}）+ Yahoo Finance 海外基准（{len(global_varieties)} 品种）",
        "多源信息流：" + "；".join(official_notes + [f"金十数据 {jin10_status}", f"东方财富 {em_status}"]),
    ]
    if market_errors or global_errors:
        source_notes.append(f"行情局部异常：{'; '.join((market_errors + global_errors)[:3])}")

    print("[4/5] 生成每日商品异动与驱动复盘日报...")
    report = summarize_commodity_close(
        generated_at=now_utc,
        market_date=market_date,
        lookback_hours=lookback_hours,
        varieties=varieties,
        macro_anchors=macro_anchors,
        flashes=flashes,
        flashes_by_symbol=flashes_by_symbol,
        sector_order=config.get("sector_order", []),
        source_notes=source_notes,
        global_varieties=global_varieties,
        cross_ratios=cross_ratios,
        anomalies=anomalies,
        use_llm=use_llm,
        model_override=args.model,
    )

    out_dir = (
        Path(args.output_dir)
        if Path(args.output_dir).is_absolute()
        else base_dir / args.output_dir
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    txt_text = render_commodity_markdown(report)
    html_text = render_commodity_html(report)

    dated_txt = out_dir / f"commodity_{market_date}.txt"
    dated_html = out_dir / f"commodity_{market_date}.html"
    dated_txt.write_text(txt_text, encoding="utf-8")
    dated_html.write_text(html_text, encoding="utf-8")
    if not as_of_date:
        stamp = now_bjt.strftime("%Y%m%d_%H%M")
        (out_dir / f"commodity_{stamp}.txt").write_text(txt_text, encoding="utf-8")
        (out_dir / f"commodity_{stamp}.html").write_text(html_text, encoding="utf-8")
        latest_txt = out_dir / "commodity_latest.txt"
        latest_html = out_dir / "commodity_latest.html"
        latest_txt.write_text(txt_text, encoding="utf-8")
        latest_html.write_text(html_text, encoding="utf-8")
        print(f"  - 已保存本地文件: {latest_html} / {dated_html}")
    else:
        print(f"  - 已保存历史回溯文件: {dated_html} / {dated_txt}")

    if dry_run:
        print("[5/5] Dry-run 模式已开启，跳过邮件发送。")
        return 0

    print("[5/5] 发送精简 HTML 盘后复盘邮件...")
    res = send_email_message(
        subject=build_commodity_subject(report),
        plain_body=txt_text,
        html_body=html_text,
        sender_display_name="光大资配石忆宁",
        plain_only=False,
    )
    status_txt = "跳过" if not res.enabled else ("成功" if res.ok else "失败")
    print(f"  - [{res.channel}] {status_txt}: {res.detail}")
    return 0 if (not res.enabled or res.ok) else 1


if __name__ == "__main__":
    raise SystemExit(main())
