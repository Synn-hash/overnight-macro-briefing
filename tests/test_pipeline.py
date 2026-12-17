"""Unit tests for the overnight macro intelligence briefing pipeline."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from run_briefing import resolve_lookback_hours
from src.fetchers import (
    adjust_gnews_window_url,
    extract_article_excerpt,
    parse_rss_items,
    parse_treasury_html,
)
from src.formatter import (
    build_subject,
    build_wechat_morning_subject,
    render_html,
    render_markdown,
    render_wechat_morning_text,
)
from src.models import AIAssetQuote, GlobalCommodityQuote, NewsItem, SourceStatus
from src.notifiers import split_text_by_utf8_bytes
from src.processor import filter_and_organize
from src.summarizer import build_rule_based_report


SAMPLE_TRUMP_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:truth="https://truthsocial.com/ns" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:tt="https://www.trumpstruth.org/rss-extensions">
  <channel>
    <title>Trump's Truth</title>
    <item>
      <title>Tariff update on imported steel and aluminum</title>
      <link>https://www.trumpstruth.org/statuses/1001</link>
      <description>&lt;p&gt;We are reviewing tariff rates on imported metals effective next month.&lt;/p&gt;</description>
      <dc:creator>Donald J. Trump</dc:creator>
      <pubDate>Fri, 11 Dec 2026 20:00:00 +0000</pubDate>
      <truth:originalUrl>https://truthsocial.com/@realDonaldTrump/1001</truth:originalUrl>
      <tt:postType>original</tt:postType>
      <tt:removed>false</tt:removed>
    </item>
    <item>
      <title>RT: Someone else post</title>
      <link>https://www.trumpstruth.org/statuses/1002</link>
      <description>&lt;p&gt;Retruth body&lt;/p&gt;</description>
      <pubDate>Fri, 11 Dec 2026 19:00:00 +0000</pubDate>
      <truth:originalUrl>https://truthsocial.com/@realDonaldTrump/1002</truth:originalUrl>
      <tt:postType>retruth</tt:postType>
      <tt:removed>false</tt:removed>
    </item>
  </channel>
</rss>
"""

SAMPLE_FED_RSS = """\ufeff<?xml version="1.0" encoding="utf-8" ?>
<rss version="2.0">
  <channel>
    <title>FRB: Speeches and Testimony</title>
    <item>
      <title>Cook, Continuous Improvement in Financial Stability Analysis</title>
      <link>https://www.federalreserve.gov/newsevents/speech/cook20261211a.htm</link>
      <description>Speech At the New York Association for Business Economics</description>
      <pubDate>Fri, 11 Dec 2026 19:15:00 GMT</pubDate>
    </item>
    <item>
      <title>Federal Reserve Board issues enforcement action against small bank</title>
      <link>https://www.federalreserve.gov/newsevents/pressreleases/enf20261211a.htm</link>
      <description>Routine enforcement order</description>
      <pubDate>Fri, 11 Dec 2026 18:00:00 GMT</pubDate>
    </item>
  </channel>
</rss>
"""

SAMPLE_TREASURY_HTML = """
<div>
  <span class=date-format><time datetime=2026-12-11T21:30:00Z class=datetime>December 11, 2026</time></span>
  <span></span>
  <h3 class=featured-stories__headline><a href=/news/press-releases/sb0711/ hreflang=en>Treasury Announces Quarterly Refunding Guidance</a></h3>
</div>
"""


class PipelineTests(unittest.TestCase):
    def test_parse_trump_truth_filters_retruths_and_uses_original_url(self) -> None:
        items = parse_rss_items(
            SAMPLE_TRUMP_RSS,
            category="trump",
            source_name="Trump Truth Social Archive",
            is_official=True,
            is_trump_truth=True,
            include_retruths=False,
        )
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].url, "https://truthsocial.com/@realDonaldTrump/1001")
        self.assertIn("tariff rates", items[0].summary)

    def test_parse_fed_rss_handles_bom_and_excludes_keywords(self) -> None:
        items = parse_rss_items(
            SAMPLE_FED_RSS,
            category="fed",
            source_name="Federal Reserve",
            is_official=True,
            exclude_title_keywords=["enforcement action"],
        )
        self.assertEqual(len(items), 1)
        self.assertIn("Cook", items[0].title)

    def test_parse_treasury_unquoted_html(self) -> None:
        items = parse_treasury_html(
            SAMPLE_TREASURY_HTML,
            source_name="U.S. Treasury Press Releases",
        )
        self.assertEqual(len(items), 1)
        self.assertEqual(
            items[0].url, "https://home.treasury.gov/news/press-releases/sb0711/"
        )
        self.assertEqual(items[0].published_at.year, 2026)

    def test_extract_article_excerpt(self) -> None:
        fake_html = (
            '<div class="field--name-field-news-body">'
            "<p>For Immediate Release</p>"
            "<p>For release at 11:45 a.m. EST <!-- Share --> text</p>"
            "<p>WASHINGTON - <!-- comment --> The U.S. Treasury today announced stable coupon auction sizes across tenors for the upcoming quarter.</p>"
            "</div>"
        )
        excerpt = extract_article_excerpt(fake_html, site="treasury")
        self.assertIn("stable coupon auction sizes", excerpt)
        self.assertNotIn("For Immediate Release", excerpt)
        self.assertNotIn("-->", excerpt)

    def test_trump_long_title_truncated_even_when_creator_present(self) -> None:
        long_title = "Tariff " * 40
        rss = SAMPLE_TRUMP_RSS.replace(
            "Tariff update on imported steel and aluminum", long_title
        )
        items = parse_rss_items(
            rss,
            category="trump",
            source_name="Trump Truth Social Archive",
            is_official=True,
            is_trump_truth=True,
        )
        self.assertEqual(len(items), 1)
        self.assertLessEqual(len(items[0].title), 120)
        self.assertTrue(items[0].title.endswith("..."))

    def test_window_filtering_and_deduplication(self) -> None:
        now = datetime(2026, 12, 12, 0, 0, tzinfo=timezone.utc)
        official = NewsItem(
            item_id="1",
            category="fed",
            title="Fed Governor Cook discusses financial stability analysis in New York",
            url="https://www.federalreserve.gov/a",
            published_at=now - timedelta(hours=4),
            source_name="Federal Reserve",
            is_official=True,
        )
        duplicate_media = NewsItem(
            item_id="2",
            category="fed",
            title="Fed Governor Cook discusses financial stability analysis in New York speech",
            url="https://news.google.com/b",
            published_at=now - timedelta(hours=3),
            source_name="Reuters",
            is_official=False,
        )
        too_old = NewsItem(
            item_id="3",
            category="fed",
            title="Old Fed statement from last week",
            url="https://www.federalreserve.gov/old",
            published_at=now - timedelta(hours=48),
            source_name="Federal Reserve",
            is_official=True,
        )

        grouped = filter_and_organize(
            [duplicate_media, official, too_old],
            window_start=now - timedelta(hours=24),
            window_end=now,
            config={"max_items_per_category": {"fed": 10}, "max_supplemental_per_category": 5},
        )
        self.assertEqual(len(grouped["fed"]), 1)
        self.assertTrue(grouped["fed"][0].is_official)

    def test_utf8_byte_splitter_respects_wecom_limit(self) -> None:
        long_md = "\n".join(f"- 第 {i} 条宏观政策摘要内容测试" * 4 for i in range(60))
        chunks = split_text_by_utf8_bytes(long_md, max_bytes=1200)
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(len(chunk.encode("utf-8")), 1250)

    def test_monday_48h_window_and_gnews_url_scaling(self) -> None:
        cfg = {"lookback_hours": 24, "monday_lookback_hours": 48}
        # Monday 2026-12-14 08:00 BJT = 2026-12-14 00:00 UTC
        monday_utc = datetime(2026, 12, 14, 0, 0, tzinfo=timezone.utc)
        # Tuesday 2026-12-15 08:00 BJT = 2026-12-15 00:00 UTC
        tuesday_utc = datetime(2026, 12, 15, 0, 0, tzinfo=timezone.utc)

        self.assertEqual(
            resolve_lookback_hours(
                cli_hours=None, config=cfg, now_utc=monday_utc, env_hours_raw="", env_monday_hours_raw=""
            ),
            48,
        )
        self.assertEqual(
            resolve_lookback_hours(
                cli_hours=None, config=cfg, now_utc=tuesday_utc, env_hours_raw="", env_monday_hours_raw=""
            ),
            24,
        )
        self.assertEqual(
            resolve_lookback_hours(
                cli_hours=72, config=cfg, now_utc=monday_utc, env_hours_raw="", env_monday_hours_raw=""
            ),
            72,
        )

        gnews_url = "https://news.google.com/rss/search?q=Fed+when:1d&hl=en-US"
        self.assertIn("when:2d", adjust_gnews_window_url(gnews_url, 48))
        self.assertIn("when:1d", adjust_gnews_window_url(gnews_url, 24))

    def test_eia_iso8859_and_est_date_parsing(self) -> None:
        eia_xml = """<?xml version="1.0" encoding="ISO-8859-1" ?>
        <rss version="2.0"><channel>
          <item>
            <title>Weekly crude oil inventory declines sharply</title>
            <link>https://www.eia.gov/todayinenergy/detail.php?id=99999</link>
            <description>Refinery runs increased across the Gulf Coast.</description>
            <pubDate>Wed, 9 Dec 2026  09:00:00 EST</pubDate>
          </item>
        </channel></rss>
        """
        items = parse_rss_items(
            eia_xml,
            category="global_commodity_catalyst",
            source_name="EIA Today in Energy",
            is_official=True,
        )
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].published_at.hour, 14)  # 09:00 EST = 14:00 UTC

    def test_include_keywords_filters_middle_east_rss(self) -> None:
        rss = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel>
          <item>
            <title>Oil tankers reroute around Strait of Hormuz amid Iran tensions</title>
            <link>https://example.com/me1</link>
            <description>Shipping disruption intensifies.</description>
            <pubDate>Fri, 11 Dec 2026 20:00:00 +0000</pubDate>
          </item>
          <item>
            <title>Local European football match ends in a draw</title>
            <link>https://example.com/sports1</link>
            <description>Sports update.</description>
            <pubDate>Fri, 11 Dec 2026 20:00:00 +0000</pubDate>
          </item>
        </channel></rss>
        """
        items = parse_rss_items(
            rss,
            category="middle_east",
            source_name="Al Jazeera Middle East",
            is_official=True,
            include_keywords=["iran", "hormuz", "israel"],
        )
        self.assertEqual(len(items), 1)
        self.assertIn("Hormuz", items[0].title)

    def test_rule_based_report_renders_markdown_and_html(self) -> None:
        now = datetime(2026, 12, 12, 0, 0, tzinfo=timezone.utc)
        item = NewsItem(
            item_id="abc",
            category="treasury",
            title="Treasury Releases Annual Report",
            url="https://home.treasury.gov/news/press-releases/sb0710/",
            published_at=now - timedelta(hours=5),
            source_name="U.S. Treasury",
            is_official=True,
            summary="The Council voted unanimously to update guidance.",
        )
        me_item = NewsItem(
            item_id="me1",
            category="middle_east",
            title="Oil tankers reroute near Strait of Hormuz",
            url="https://bbc.co.uk/me1",
            published_at=now - timedelta(hours=2),
            source_name="BBC Middle East",
            is_official=True,
            summary="Shipping insurers raise Gulf premiums.",
        )
        ai_quote = AIAssetQuote(
            symbol="NVDA",
            name="英伟达 NVIDIA",
            group="AI 算力芯片",
            trade_date="2026-12-11",
            close=127.53,
            chg_1d_pct=1.56,
            chg_5d_pct=4.12,
            chg_20d_pct=-2.30,
        )
        gc_quote = GlobalCommodityQuote(
            symbol="CL=F",
            name="WTI 原油",
            group="能源",
            domestic_map="SC/FU/LU/PX/PTA",
            trade_date="2026-12-11",
            close=77.20,
            chg_1d_pct=-5.75,
            chg_5d_pct=-7.16,
            chg_20d_pct=-10.20,
            dist_ma20_pct=-6.10,
            pos_20d_pct=4.5,
            tech_alert="跌破20日新低·显著大跌",
        )
        report = build_rule_based_report(
            grouped_items={"trump": [], "fed": [], "treasury": [item], "middle_east": [me_item]},
            source_statuses=[
                SourceStatus("treasury", "U.S. Treasury", "https://home.treasury.gov", True, 1)
            ],
            generated_at=now,
            window_start=now - timedelta(hours=24),
            window_end=now,
            lookback_hours=24,
            global_commodities=[gc_quote],
            ai_quotes=[ai_quote],
        )
        subject = build_subject(report)
        txt = render_markdown(report)
        html_doc = render_html(report)
        self.assertIn("政1", subject)
        self.assertIn("中东1", subject)
        self.assertIn("WTI", txt)
        self.assertIn("09:00 早盘开盘与跨资产提示", txt)
        self.assertNotIn("| :--- |", txt)
        self.assertIn("Treasury Releases Annual Report", txt)
        self.assertIn("NVDA", txt)
        self.assertIn("中东地缘局势", txt)
        self.assertIn("英伟达 NVIDIA", txt)
        self.assertIn("<!DOCTYPE html>", html_doc)
        self.assertIn("sb0710", txt)

        # Verify exact fixed WeChat plain-text morning template
        report.executive_summary = [
            "宏观政策主线：美联储维持鹰派立场。",
            "海外商品与地缘主线：油价反弹。",
            "AI 资产主线：半导体走强。",
        ]
        report.morning_open_mapping = [
            "【推断】美债与美元：美元偏强。",
            "【推断】能源化工（SC/FU/LU/PX/PTA）：能化高开。",
            "【推断】贵金属与有色（AU/AG/CU）：金银承压。",
            "【推断】农副软商品（M/Y/SR/CF）：窄幅震荡。",
        ]
        wechat_txt = render_wechat_morning_text(report)
        self.assertEqual(build_wechat_morning_subject(report), "隔夜宏观与市场早报（261212）")
        self.assertTrue(wechat_txt.startswith("[太阳]隔夜宏观与市场早报（261212）\n\n1、宏观政策主线：美联储维持鹰派立场。"))
        self.assertIn("\n\n2、海外商品与中东地缘主线：油价反弹。\n\n3、AI资产主线：半导体走强。\n\n", wechat_txt)
        self.assertNotIn("宏观政策主线：宏观政策主线：", wechat_txt)
        self.assertTrue(
            wechat_txt.strip().endswith("（仅信息梳理，供内部参考，须进一步核实，不构成任何投资建议，请勿外传）")
        )


if __name__ == "__main__":
    unittest.main()
