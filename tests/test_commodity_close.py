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
    detect_daily_anomalies,
    merge_completed_day_bar,
    parse_sina_hq_batch,
    parse_sina_kline_jsonp,
)
from src.commodity_summarizer import build_rule_based_commodity_report
from src.jin10_news import (
    FlashNewsItem,
    _format_jin10_item,
    classify_flash_evidence,
    filter_and_match_flashes,
    resolve_causal_news_window,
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
        self.assertIn("实盘腿部拆解", ratios[0].interpretation)
        self.assertNotIn("避险", ratios[0].interpretation)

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

    def test_causal_window_and_noise_convergence(self) -> None:
        # 1) Weekend run for Friday market_date caps window_end and domestic_cutoff (36h covers T-1 US close)
        sun_now = datetime(2026, 12, 13, 2, 0, tzinfo=BJT)
        w_start, w_end, dom_cut, eff_h = resolve_causal_news_window("2026-12-11", sun_now, None)
        self.assertEqual(eff_h, 36)
        self.assertEqual(dom_cut, datetime(2026, 12, 11, 16, 15, tzinfo=BJT))
        self.assertEqual(w_end, datetime(2026, 12, 12, 6, 0, tzinfo=BJT))
        self.assertEqual(w_start, datetime(2026, 12, 10, 4, 15, tzinfo=BJT))

        # 2) Monday close automatically expands lookback to 84h
        mon_now = datetime(2026, 12, 14, 16, 0, tzinfo=BJT)
        _, _, _, mon_h = resolve_causal_news_window("2026-12-14", mon_now, None)
        self.assertEqual(mon_h, 84)

        # 3) Noise filtering, broker-opinion quarantine, and post-close temporal barrier
        t_day = datetime(2026, 12, 11, 15, 20, tzinfo=BJT)
        t_night = datetime(2026, 12, 11, 23, 30, tzinfo=BJT)
        raw = [
            FlashNewsItem("n1", t_day, "国内交易所/部委官方定向", "上期所公告瓦楞原纸期货首批可交割商品 - 东方财富网", True, source_tier="官方/交易所"),
            FlashNewsItem("n2", t_day, "国内交易所/部委官方定向", "建发股份为建发仓储申请瓦楞原纸交割库出具2亿元担保函 - 凤凰网", True, source_tier="官方/交易所"),
            FlashNewsItem("n3", t_day, "国内交易所/部委官方定向", "看着这片金黄，1.4 万亿斤粮食产量连续三年丰收 - 手机新浪网", True, source_tier="官方/交易所"),
            FlashNewsItem("n4", t_day, "新浪财经期货滚动", "上期所原油期货夜盘收跌2.1%_7x24快讯_新浪财经 - 手机新浪网", False, source_tier="财经权威"),
            FlashNewsItem("n5", t_day, "国内交易所/部委官方定向", "20261211郑商所白糖期货持仓数据 - 泛糖科技", True, source_tier="官方/交易所"),
            FlashNewsItem("f1", t_day, "上期所", "上期所：本周电解铝库存增加6481吨", True, source_tier="官方/交易所"),
            FlashNewsItem("o1", t_day, "金十数据", "机构研报预计明年电解铝供需由紧转松", False, source_tier="财经快讯"),
            FlashNewsItem("c1", t_night, "金十数据", "CFTC显示COMEX白银投机净空头增加2169手", False, source_tier="财经快讯"),
            FlashNewsItem("g1", t_night, "EIA Press Releases", "WTI原油受停火协议冲击破位下跌", True, source_tier="国际官方"),
        ]
        cfg = {
            "promo_block_keywords": [],
            "varieties": [
                {"symbol": "AL0", "name": "沪铝", "sector": "有色金属", "keywords": ["电解铝", "沪铝"]},
                {"symbol": "SC0", "name": "原油", "sector": "能源与航运", "keywords": ["原油", "WTI"]},
                {"symbol": "AG0", "name": "沪银", "sector": "贵金属", "keywords": ["白银", "COMEX白银"]},
                {"symbol": "SR0", "name": "白糖", "sector": "农产品与软商品", "keywords": ["白糖"]},
            ],
            "global_varieties": [
                {"symbol": "CL=F", "name": "WTI 原油", "sector": "海外基准·能源", "keywords": ["WTI", "原油"]},
                {"symbol": "SI=F", "name": "COMEX 白银", "sector": "海外基准·金属", "keywords": ["COMEX白银", "白银"]},
            ],
        }
        kept, by_sym = filter_and_match_flashes(raw, cfg, domestic_cutoff_bjt=dom_cut)
        kept_ids = {x.news_id for x in kept}
        # All 5 noisy items must be rejected
        for bad_id in ("n1", "n2", "n3", "n4", "n5"):
            self.assertNotIn(bad_id, kept_ids)
        # Hard fact f1 matches AL0; broker forecast o1 is excluded from AL0 causal bucket
        self.assertEqual([x.news_id for x in by_sym["AL0"]], ["f1"])
        self.assertEqual(classify_flash_evidence("机构研报预计明年电解铝供需由紧转松"), "机构观点/远期预期")
        self.assertEqual(classify_flash_evidence("CFTC显示COMEX白银投机净空头增加2169手"), "滞后持仓数据")
        # Post-close night items g1 & c1 MUST NOT leak into domestic SC0 / AG0, only global CL=F / SI=F
        self.assertEqual(by_sym["SC0"], [])
        self.assertEqual(by_sym["AG0"], [])
        self.assertEqual([x.news_id for x in by_sym["CL=F"]], ["g1"])
        self.assertEqual(by_sym["CL=F"][0].session_scope, "外盘夜盘(国内15:00已收盘)")

    def test_detect_daily_anomalies_excludes_quiet_varieties(self) -> None:
        def _make_var(sym: str, name: str, last_mult: float, oi_mult: float = 1.0) -> object:
            bars = [
                OHLCVBar(f"2026-11-{(i % 28)+1:02d}", 100.0, 101.0, 99.0, 100.0, 10000, 50000, 100.0)
                for i in range(29)
            ]
            bars.append(
                OHLCVBar("2026-12-11", 100.0, 100.0 * max(1.01, last_mult), 100.0 * min(0.99, last_mult), 100.0 * last_mult, 20000, 50000 * oi_mult, 100.0 * last_mult)
            )
            t = compute_technicals({"symbol": sym, "name": name, "exchange": "SHFE", "sector": "测试"}, bars)
            assert t is not None
            return t

        v_oil = _make_var("SC0", "原油", 0.955, 1.20)
        v_ag = _make_var("AG0", "沪银", 0.932, 1.05)
        v_ec = _make_var("EC0", "集运欧线", 1.051, 1.04)
        v_ur = _make_var("UR0", "尿素", 1.015, 1.35)  # OI surge +35%
        v_quiet1 = _make_var("AP0", "苹果", 1.002, 1.00)
        v_quiet2 = _make_var("RU0", "天然橡胶", 0.998, 1.00)

        anom = detect_daily_anomalies([v_oil, v_ag, v_ec, v_ur, v_quiet1, v_quiet2], [])  # type: ignore[list-item]
        syms = [x.symbol for x in anom]
        self.assertIn("AG0", syms)
        self.assertIn("SC0", syms)
        self.assertIn("EC0", syms)
        self.assertIn("UR0", syms)
        self.assertNotIn("AP0", syms)
        self.assertNotIn("RU0", syms)

        # Rollover switch day (e.g. M2701 @ 3157 -> M2705 opening @ 2902 and closing @ 2930, +0.96% intraday)
        # must NOT be misclassified as a -7.19% crash anomaly!
        roll_bars = [
            OHLCVBar(f"2026-11-{(i % 28)+1:02d}", 3160.0, 3175.0, 3145.0, 3160.0, 600000, 1500000 - i * 4500, 3160.0)
            for i in range(29)
        ]
        roll_bars.append(
            OHLCVBar("2026-12-09", 2902.0, 2931.0, 2888.0, 2930.0, 499000, 1460000, 2915.0)
        )
        v_roll = compute_technicals({"symbol": "M0", "name": "豆粕", "exchange": "DCE", "sector": "农产"}, roll_bars)
        assert v_roll is not None
        self.assertTrue(v_roll.is_rollover)
        self.assertAlmostEqual(v_roll.chg_1d_pct, (2930.0 - 2902.0) / 2902.0 * 100.0, places=2)
        anom2 = detect_daily_anomalies([v_oil, v_ag, v_ec, v_ur, v_roll], [])  # type: ignore[list-item]
        self.assertNotIn("M0", [x.symbol for x in anom2])


if __name__ == "__main__":
    unittest.main()
