"""CLI entrypoint for the daily 16:00 BJT domestic commodity post-close briefing."""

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
from src.commodity_market import fetch_domestic_technicals, fetch_macro_anchors
from src.commodity_summarizer import summarize_commodity_close
from src.env_loader import get_bool_env, get_int_env, load_dotenv
from src.jin10_news import (
    fetch_eastmoney_commodity_flashes,
    fetch_jin10_flashes,
    filter_and_match_flashes,
)
from src.models import BJT
from src.notifiers import send_email_message


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="每天 16:00 国内商品期货收盘后，采集 44 个活跃主力品种技术形态与金十数据快讯并发送邮件复盘。"
    )
    parser.add_argument(
        "--config",
        default="commodities_config.json",
        help="品种与快讯配置文件路径（默认: commodities_config.json）",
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
        help="金十快讯回溯小时数（默认 24 小时）",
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

    lookback_hours = (
        args.hours
        if args.hours is not None
        else get_int_env("COMMODITY_LOOKBACK_HOURS", int(config.get("lookback_hours", 24)))
    )
    dry_run = args.dry_run or get_bool_env("DRY_RUN", False)
    use_llm = (not args.no_llm) and (not get_bool_env("DISABLE_LLM", False))
    skip_non_trading = (not args.force) and get_bool_env("SKIP_NON_TRADING_DAY", False)

    now_utc = datetime.now(timezone.utc)
    now_bjt = now_utc.astimezone(BJT)
    today_bjt = now_bjt.strftime("%Y-%m-%d")

    print(f"[1/5] 采集国内 {len(config.get('varieties', []))} 个活跃商品主力 K 线并计算技术形态...")
    varieties, market_errors = fetch_domestic_technicals(config)
    if not varieties:
        print("错误: 未能获取任何国内商品行情数据。", market_errors)
        return 1

    # Determine canonical market trade date (majority latest trade_date across varieties)
    date_counts = Counter(v.trade_date for v in varieties)
    market_date = date_counts.most_common(1)[0][0]
    print(f"  - 成功计算 {len(varieties)} 个品种技术指标 | 最新收盘交易日: {market_date}")
    if market_errors:
        print(f"  - 局部行情告警 ({len(market_errors)} 条): {market_errors[:3]}")

    if skip_non_trading and market_date != today_bjt:
        print(
            f"[跳过] 今日 ({today_bjt}) 非国内期货交易日或收盘行情尚未更新（最新交易日 {market_date}），已自动跳过发信以节省 API 与 Actions 额度。"
        )
        return 0

    print("[2/5] 抓取外盘宏观与大宗商品跨资产锚定...")
    macro_anchors = fetch_macro_anchors(config)
    print(f"  - 获取外盘锚定 {len(macro_anchors)} 项")

    window_end_bjt = now_bjt
    window_start_bjt = window_end_bjt - timedelta(hours=lookback_hours)
    print(
        f"[3/5] 抓取金十数据与东方财富商品快讯（{window_start_bjt.strftime('%m-%d %H:%M')} ～ {window_end_bjt.strftime('%m-%d %H:%M')} BJT）..."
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
    print(f"  - 金十数据: {jin10_status}")
    print(f"  - 东方财富商品快讯: {em_status}")

    flashes, flashes_by_symbol = filter_and_match_flashes(jin10_items + em_items, config)
    matched_var_cnt = sum(1 for v_list in flashes_by_symbol.values() if v_list)
    print(f"  - 清洗去重后保留商品相关快讯 {len(flashes)} 条，命中 {matched_var_cnt} 个具体品种")

    source_notes = [
        f"行情来源：新浪财经国内主力连续日线（覆盖 {len(varieties)} 品种，最新收盘日 {market_date}）",
        f"快讯来源：金十数据 {jin10_status}；东方财富商品快讯 {em_status}",
    ]
    if market_errors:
        source_notes.append(f"行情局部异常：{'; '.join(market_errors[:3])}")

    print("[4/5] 生成盘后消息驱动与技术形态综合日报...")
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
        use_llm=use_llm,
        model_override=args.model,
    )

    out_dir = (
        Path(args.output_dir)
        if Path(args.output_dir).is_absolute()
        else base_dir / args.output_dir
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = now_bjt.strftime("%Y%m%d_%H%M")
    md_text = render_commodity_markdown(report)
    html_text = render_commodity_html(report)

    (out_dir / f"commodity_{stamp}.md").write_text(md_text, encoding="utf-8")
    (out_dir / f"commodity_{stamp}.html").write_text(html_text, encoding="utf-8")
    latest_md = out_dir / "commodity_latest.md"
    latest_html = out_dir / "commodity_latest.html"
    latest_md.write_text(md_text, encoding="utf-8")
    latest_html.write_text(html_text, encoding="utf-8")
    print(f"  - 已保存本地文件: {latest_md} / {latest_html}")

    if dry_run:
        print("[5/5] Dry-run 模式已开启，跳过邮件发送。")
        return 0

    print("[5/5] 发送盘后复盘邮件...")
    res = send_email_message(
        subject=build_commodity_subject(report),
        plain_body=md_text,
        html_body=html_text,
        sender_display_name="大宗商品盘后复盘",
    )
    status_txt = "跳过" if not res.enabled else ("成功" if res.ok else "失败")
    print(f"  - [{res.channel}] {status_txt}: {res.detail}")
    return 0 if (not res.enabled or res.ok) else 1


if __name__ == "__main__":
    raise SystemExit(main())
