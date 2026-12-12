"""Unit tests for the daily post-close domestic commodity briefing pipeline."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

from src.commodity_formatter import (
    build_commodity_subject,
    render_commodity_html,
    render_commodity_markdown,
)
from src.commodity_market import (
    LiveQuote,
    OHLCVBar,
    compute_adx14,
    compute_bb_width_pct60,
    compute_cross_variety_ratios,
    compute_rsi14,
    compute_technicals,
    merge_completed_day_bar,
    parse_sina_hq_batch,
    parse_sina_kline_jsonp,
)
from src.commodity_summarizer import build_rule_based_commodity_report
from src.jin10_news import (
    FlashNewsItem,
    _format_jin10_item,
    filter_and_match_flashes,
)
from src.models import BJT


class CommodityCloseTests(unittest.TestCase):
    def test_parse_sina_kline_and_hq_merge(self) -> None:
        raw_jsonp = (
            '/*<script>*/\nvar _X=([{"d":"2026-12-10","o":"90000","h":"91000","l":"89500",'
            '"c":"90500","v":"100000","p":"180000","s":"90400"}]);'
        )
        bars = parse_sina_kline_jsonp(raw_jsonp)
        self.assertEqual(len(bars), 1)
        self.assertEqual(bars[0].close, 90500.0)

        # Incomplete night-only session should NOT be merged into daily bars
        night_quote = LiveQuote(
            symbol="CU0",
            name="铜连续",
            time_str="010000",
            trade_date="2026-12-11",
            open=91000,
            high=91500,
            low=90800,
            close=91200,
            settle=0.0,
            prev_settle=90400,
            volume=30000,
            open_interest=182000,
        )
        self.assertEqual(len(merge_completed_day_bar(bars, night_quote)), 1)

        # Completed daytime close (settle > 0) SHOULD be appended
        day_quote = LiveQuote(
            symbol="CU0",
            name="铜连续",
            time_str="150000",
            trade_date="2026-12-11",
            open=91000,
            high=92000,
            low=90800,
            close=91800,
            settle=91500,
            prev_settle=90400,
            volume=120000,
            open_interest=185000,
        )
        merged = merge_completed_day_bar(bars, day_quote)
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[-1].date, "2026-12-11")

    def test_parse_sina_hq_batch(self) -> None:
        sample = 'var hq_str_nf_LC0="碳酸锂连续,150337,80500.000,84100.000,79700.000,83720.000,83720.000,83740.000,83720.000,81320.000,83060.000,4,11,316285.000,199844,,碳酸锂,2026-12-11,1";'
        parsed = parse_sina_hq_batch(sample)
        self.assertIn("LC0", parsed)
        self.assertEqual(parsed["LC0"].close, 83720.0)
        self.assertEqual(parsed["LC0"].trade_date, "2026-12-11")

    def test_compute_technicals_uptrend_scores_strong_bull(self) -> None:
        bars = [
            OHLCVBar(
                date=f"2026-10-{i+1:02d}" if i < 30 else f"2026-11-{i-29:02d}",
                open=100.0 + i * 1.0,
                high=102.0 + i * 1.0,
                low=99.0 + i * 1.0,
                close=101.0 + i * 1.0,
                volume=10000.0 + i * 50.0,
                open_interest=50000.0 + i * 600.0,
                settle=100.8 + i * 1.0,
            )
            for i in range(60)
        ]
        meta = {"symbol": "CU0", "name": "沪铜", "exchange": "SHFE", "sector": "有色金属"}
        tech = compute_technicals(meta, bars)
        self.assertIsNotNone(tech)
        assert tech is not None
        self.assertEqual(tech.ma_alignment, "多头排列")
        self.assertGreaterEqual(tech.tech_score, 45)
        self.assertEqual(tech.tech_grade, "强势多头")
        self.assertGreater(compute_rsi14([b.close for b in bars]), 70.0)
        self.assertGreater(compute_adx14(bars), 25.0)
        self.assertGreaterEqual(compute_bb_width_pct60([b.close for b in bars]), 0.0)

    def test_cross_variety_ratios_and_official_tier_priority(self) -> None:
        klines = {}
        for sym, base in (("AU0", 780.0), ("AG0", 10000.0), ("CU0", 90000.0), ("RB0", 3000.0), ("HC0", 3150.0), ("I0", 650.0), ("Y0", 8200.0), ("M0", 2900.0)):
            klines[sym] = [
                OHLCVBar(f"2026-11-{i+1:02d}", base, base + 5, base - 5, base + i * 0.5, 10000)
                for i in range(20)
            ]
        ratios = compute_cross_variety_ratios(klines)
        names = [r.name for r in ratios]
        self.assertEqual(names, ["金银比", "铜金比", "螺矿比", "卷螺差", "油粕比"])

        now_bjt = datetime(2026, 12, 11, 15, 30, tzinfo=BJT)
        flashes = [
            FlashNewsItem("1", now_bjt, "金十数据", "原油市场午后波动加大", False, source_tier="财经快讯"),
            FlashNewsItem("2", now_bjt, "EIA Press Releases", "EIA reports weekly crude oil inventory draw", True, source_tier="国际官方"),
        ]
        cfg = {
            "promo_block_keywords": [],
            "varieties": [{"symbol": "SC0", "name": "原油", "sector": "能源与航运", "keywords": ["原油", "crude oil"]}],
            "global_varieties": [],
        }
        kept, _ = filter_and_match_flashes(flashes, cfg)
        self.assertEqual(len(kept), 2)
        self.assertEqual(kept[0].source_tier, "国际官方")

    def test_jin10_format_and_keyword_matching(self) -> None:
        # Economic data card (type=1)
        data_card = {
            "type": 1,
            "data": {
                "country": "美国",
                "name": "EIA原油库存",
                "actual": "-250",
                "consensus": "-100",
                "previous": "80",
                "unit": "万桶",
            },
        }
        formatted = _format_jin10_item(data_card)
        self.assertIn("EIA原油库存", formatted)
        self.assertIn("-250万桶", formatted)

        now_bjt = datetime(2026, 12, 11, 15, 30, tzinfo=BJT)
        flashes = [
            FlashNewsItem("1", now_bjt, "金十数据", "【金十】国际糖业组织预计全球白糖缺口扩大", True),
            FlashNewsItem("2", now_bjt, "金十数据", "下载金十期货盯盘神器，限时免费领取VIP", False),
            FlashNewsItem("3", now_bjt, "金十数据", "纯属APP娱乐八卦新闻与商品无关", False),
        ]
        cfg = {
            "promo_block_keywords": ["期货盯盘神器", "免费领取"],
            "varieties": [
                {"symbol": "SR0", "name": "白糖", "sector": "农产品与软商品", "keywords": ["白糖", "原糖"]}
            ],
        }
        kept, by_sym = filter_and_match_flashes(flashes, cfg)
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].matched_symbols, ["SR0"])
        self.assertEqual(len(by_sym["SR0"]), 1)

    def test_rule_based_commodity_report_renders(self) -> None:
        bars = [
            OHLCVBar(
                date=f"2026-11-{(i % 28) + 1:02d}",
                open=500.0 + i,
                high=505.0 + i,
                low=498.0 + i,
                close=502.0 + i,
                volume=20000.0,
                open_interest=80000.0 + i * 500,
                settle=501.0 + i,
            )
            for i in range(40)
        ]
        tech = compute_technicals(
            {"symbol": "SC0", "name": "原油", "exchange": "INE", "sector": "能源与航运"},
            bars,
        )
        assert tech is not None
        report = build_rule_based_commodity_report(
            generated_at=datetime(2026, 12, 11, 8, 0, tzinfo=timezone.utc),
            market_date="2026-12-11",
            lookback_hours=24,
            varieties=[tech],
            macro_anchors=[],
            flashes=[],
            flashes_by_symbol={"SC0": []},
            sector_order=["能源与航运"],
            source_notes=["test"],
        )
        self.assertIn("2026-12-11", build_commodity_subject(report))
        self.assertIn("原油", render_commodity_markdown(report))
        self.assertIn("<!DOCTYPE html>", render_commodity_html(report))


if __name__ == "__main__":
    unittest.main()
