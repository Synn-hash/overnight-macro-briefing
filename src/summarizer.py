"""OpenAI-compatible LLM summarizer with strict fact grounding and deterministic fallback."""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any

from .models import (
    CATEGORY_LABELS,
    CATEGORY_ORDER,
    AIAssetQuote,
    BriefingReport,
    GlobalCommodityQuote,
    NewsItem,
    SourceStatus,
    StructuredEntry,
    format_bjt,
)

SYSTEM_PROMPT = """你是一名资深大宗商品与多资产宏观策略研究员，负责同时生成【可直接转发微信群的纯文本早报正文】与【详细版 HTML 附件报告】所需的结构化 JSON。
请严格基于用户提供的 JSON 原始数据输出合法 JSON。

强制写作与归因规范：
1. 核心三主线（executive_summary，固定 3 条，顺序与前缀严格固定）：
   - 第 1 条固定以「宏观政策主线：」开头（1-2句，提炼美联储、美国财政部、白宫/特朗普最具定价意义的政策表态与利率/美元联动）。
   - 第 2 条固定以「海外商品与中东地缘主线：」开头（1-2句，提炼中东地缘/航运/OPEC/EIA等核心边际催化及原油、贵金属、工业金属等隔夜走势主因）。
   - 第 3 条固定以「AI资产主线：」开头（1-2句，提炼隔夜白宫/监管政策、芯片半导体、云厂商CapEx或电力基建板块的核心催化与表现）。
2. 早盘开盘与跨资产推断（morning_open_mapping，固定 4 条，顺序与前缀严格固定）：
   - 第 1 条固定以「【推断】美债与美元：」开头（1句，50字内，说明美元/美债走势对汇率、流动性与金融属性商品估值的影响）。
   - 第 2 条固定以「【推断】能源化工（SC/FU/LU/PX/PTA）：」开头（1句，55字内，基于外盘原油及地缘/库存催化给出国内能化开盘方向与关注点）。
   - 第 3 条固定以「【推断】贵金属与有色（AU/AG/CU）：」开头（1句，55字内，基于外盘金银铜与美元利率传导给出国内贵金属及有色开盘方向）。
   - 第 4 条固定以「【推断】农副软商品（M/Y/SR/CF）：」开头（1句，55字内，基于外盘美豆/美棉/原糖走势给出国内油脂油料及软商品开盘方向）。
3. HTML 详细附件补充字段（不复述表格数字）：
   - commodity_commentary：仅 1 条（65字内），只写海外商品隔夜核心边际驱动与格局/脉冲判断，不逐一复述表格涨跌幅。
   - ai_commentary：仅 1 条（65字内），只写 AI 资产隔夜自身核心事实催化，不强行外推大宗商品，不逐一复述个股涨跌幅。
   - sections（trump / fed / treasury / middle_east）：每板块严格最多 2 条真正有市场定价意义的增量（无增量返回 []），每条 fact_summary 1 句话（45字内），url 与 published_bjt 原样保留，中东板块末尾标注（实质变化 / 短线脉冲）。
4. 事实严格溯源与客观语气：
   - 禁止编造数据、原话、时间或链接；确认边际驱动与价格涨跌方向、时间及量级匹配，禁止强凑弱相关消息。
   - 客观中性陈述语气，禁止感叹号、设问、修辞，少用转折词（但是/然而/不过）。
5. 输出必须是合法 JSON，不要附带任何额外解释文字。JSON Schema 如下：
{
  "executive_summary": [
    "宏观政策主线：...",
    "海外商品与中东地缘主线：...",
    "AI资产主线：..."
  ],
  "morning_open_mapping": [
    "【推断】美债与美元：...",
    "【推断】能源化工（SC/FU/LU/PX/PTA）：...",
    "【推断】贵金属与有色（AU/AG/CU）：...",
    "【推断】农副软商品（M/Y/SR/CF）：..."
  ],
  "commodity_commentary": [
    "海外商品隔夜核心边际驱动与格局/脉冲判定（65字内）"
  ],
  "ai_commentary": [
    "AI隔夜自身核心事实催化（65字内）"
  ],
  "sections": {
    "trump": [
      {
        "time_bjt": "原样复制 published_bjt",
        "actor": "发声主体",
        "headline_zh": "精炼标题（20字内）",
        "fact_summary": "1句核心事实（45字内）",
        "policy_bias": "标签，从 货币政策 / 施压央行 / 金融监管 / 财政发债 / 关税贸易 / 地缘能源 / 其他 选1个",
        "source_name": "原样复制 source_name",
        "source_tier": "一手/主通讯社 或 媒体补充源",
        "url": "原样复制 url"
      }
    ],
    "fed": [...],
    "treasury": [...],
    "middle_east": [
      {
        "time_bjt": "原样复制 published_bjt",
        "actor": "核心主体",
        "headline_zh": "精炼标题（20字内）",
        "fact_summary": "1句核心事实 + 实质变化/短线脉冲判定（45字内）",
        "policy_bias": "标签，从 航运海峡 / 原油供应 / 冲突升级 / 停火外交 / 制裁动态 选1个",
        "source_name": "原样复制 source_name",
        "source_tier": "一手/主通讯社 或 媒体补充源",
        "url": "原样复制 url"
      }
    ]
  }
}"""


def _strip_json_fences(raw_text: str) -> str:
    text = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, flags=re.S)
    if fence_match:
        return fence_match.group(1).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        return text[start : end + 1]
    return text


def call_openai_compatible(
    *,
    base_url: str,
    api_key: str,
    model: str,
    payload_data: dict[str, Any],
    timeout: int = 180,
) -> dict[str, Any]:
    """Call an OpenAI-compatible /chat/completions endpoint using stdlib urllib."""
    endpoint = base_url.rstrip("/")
    if not endpoint.endswith("/chat/completions"):
        endpoint = f"{endpoint}/chat/completions"

    body: dict[str, Any] = {
        "model": model,
        "temperature": 0.15,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": (
                    "请依据以下隔夜采集到的原始数据生成结构化中文早报 JSON：\n"
                    + json.dumps(payload_data, ensure_ascii=False)
                ),
            },
        ],
    }
    reasoning_effort = os.environ.get("LLM_REASONING_EFFORT", "").strip().lower()
    if reasoning_effort in ("low", "medium", "high"):
        body["reasoning_effort"] = reasoning_effort

    req = urllib.request.Request(
        endpoint,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )

    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw_resp = json.loads(resp.read().decode("utf-8"))

    content = raw_resp["choices"][0]["message"]["content"]
    parsed = json.loads(_strip_json_fences(content))
    if not isinstance(parsed, dict):
        raise ValueError("LLM response root is not a JSON object")
    return parsed


def _infer_rule_tag(text: str, category: str = "") -> str:
    lower = text.lower()
    if category == "middle_east":
        if any(k in lower for k in ("hormuz", "red sea", "houthi", "shipping", "tanker")):
            return "航运海峡"
        if any(k in lower for k in ("oil", "blockade", "opec", "energy", "sanction")):
            return "原油供应"
        if any(k in lower for k in ("ceasefire", "talks", "truce", "diplom")):
            return "停火外交"
        return "冲突升级"
    if any(k in lower for k in ("tariff", "trade", "china", "export", "import")):
        return "关税贸易"
    if any(k in lower for k in ("rate", "inflation", "fomc", "federal reserve", "fed", "interest")):
        return "利率央行"
    if any(k in lower for k in ("ceasefire", "war", "iran", "russia", "ukraine", "sanction", "oil", "energy")):
        return "地缘能源"
    if any(k in lower for k in ("debt", "yield", "treasury", "bond", "fiscal", "tax", "capital", "bank")):
        return "财政金融"
    return "政策动态"


def _build_rule_ai_commentary(ai_quotes: list[AIAssetQuote]) -> list[str]:
    if not ai_quotes:
        return ["本次运行未获取到 AI 资产最新收盘行情。"]
    avg_1d = sum(q.chg_1d_pct for q in ai_quotes) / len(ai_quotes)
    up_cnt = sum(1 for q in ai_quotes if q.chg_1d_pct > 0)
    dn_cnt = sum(1 for q in ai_quotes if q.chg_1d_pct < 0)
    top_up = max(ai_quotes, key=lambda q: q.chg_1d_pct)
    top_dn = min(ai_quotes, key=lambda q: q.chg_1d_pct)
    trade_date = ai_quotes[0].trade_date
    return [
        (
            f"截至美股 {trade_date} 收盘，监测 {len(ai_quotes)} 只 AI 核心资产 {up_cnt} 涨 {dn_cnt} 跌，等权均涨跌 {avg_1d:+.2f}%；"
            f"领涨 {top_up.name}({top_up.symbol}, {top_up.chg_1d_pct:+.2f}%)，领跌 {top_dn.name}({top_dn.symbol}, {top_dn.chg_1d_pct:+.2f}%)。"
        )
    ]


def _build_rule_commodity_commentary(
    quotes: list[GlobalCommodityQuote],
) -> tuple[list[str], list[str]]:
    commodities = [q for q in quotes if q.group != "宏观锚"]
    if not commodities:
        return ["本次运行未获取到海外重点大宗商品收盘行情。"], []
    up_cnt = sum(1 for q in commodities if q.chg_1d_pct > 0)
    dn_cnt = sum(1 for q in commodities if q.chg_1d_pct < 0)
    top_up = max(commodities, key=lambda q: q.chg_1d_pct)
    top_dn = min(commodities, key=lambda q: q.chg_1d_pct)
    alerts = [
        f"{q.name}({q.chg_1d_pct:+.2f}%, {q.tech_alert})"
        for q in commodities
        if any(k in q.tech_alert for k in ("突破", "跌破", "上穿", "显著"))
    ]
    commentary = [
        (
            f"海外 {len(commodities)} 大基准商品 {up_cnt} 涨 {dn_cnt} 跌；领涨 {top_up.name}({top_up.chg_1d_pct:+.2f}%)，"
            f"领跌 {top_dn.name}({top_dn.chg_1d_pct:+.2f}%)。"
        )
    ]
    if alerts:
        commentary.append("关键位与显著异动触发：" + "；".join(alerts[:5]) + "。")
    mapping = [
        f"国内早盘重点观察外盘异动品种映射：{q.name}({q.chg_1d_pct:+.2f}%) → 对应国内 {q.domestic_map}。"
        for q in sorted(commodities, key=lambda x: -abs(x.chg_1d_pct))[:3]
    ]
    return commentary, mapping


def build_rule_based_report(
    *,
    grouped_items: dict[str, list[NewsItem]],
    source_statuses: list[SourceStatus],
    generated_at: datetime,
    window_start: datetime,
    window_end: datetime,
    lookback_hours: int,
    global_commodities: list[GlobalCommodityQuote] | None = None,
    ai_quotes: list[AIAssetQuote] | None = None,
    warnings: list[str] | None = None,
) -> BriefingReport:
    """Build a deterministic structured briefing without calling an LLM API."""
    global_commodities = list(global_commodities or [])
    ai_quotes = list(ai_quotes or [])
    counts = {cat: len(grouped_items.get(cat, [])) for cat in CATEGORY_ORDER}
    total = sum(counts.values())

    exec_summary = [
        (
            f"覆盖窗口 {format_bjt(window_start)} 至 {format_bjt(window_end)}（近 {lookback_hours} 小时），"
            f"共采集去重后有效动态 {total} 条：特朗普 {counts['trump']} 条、美联储 {counts['fed']} 条、"
            f"美国财政部 {counts['treasury']} 条、中东地缘 {counts['middle_east']} 条。"
        )
    ]
    comm_commentary, open_mapping = _build_rule_commodity_commentary(global_commodities)
    if global_commodities:
        exec_summary.append(comm_commentary[0])
    if ai_quotes:
        exec_summary.extend(_build_rule_ai_commentary(ai_quotes))
    if total == 0:
        exec_summary.append("当前时间窗口内监控板块无新增官方发布或核心媒体记录。")
    else:
        for cat in CATEGORY_ORDER:
            items = grouped_items.get(cat, [])
            if items:
                top = items[0]
                exec_summary.append(
                    f"{CATEGORY_LABELS[cat]}最新一条（{top.published_bjt}）：{top.title}"
                )

    entries_by_category: dict[str, list[StructuredEntry]] = {}
    for cat in CATEGORY_ORDER:
        entries: list[StructuredEntry] = []
        for item in grouped_items.get(cat, []):
            snippet = item.summary.replace("\n", " ").strip()
            if len(snippet) > 320:
                snippet = snippet[:317].rstrip() + "..."
            if not snippet:
                snippet = "详见原文链接。"
            entries.append(
                StructuredEntry(
                    category=cat,
                    time_bjt=item.published_bjt,
                    actor=item.author or CATEGORY_LABELS[cat],
                    headline_zh=item.title,
                    fact_summary=snippet,
                    policy_bias=_infer_rule_tag(f"{item.title} {item.summary[:200]}", cat),
                    source_name=item.source_name,
                    source_tier="一手/主通讯社" if item.is_official else "媒体补充源",
                    url=item.url,
                )
            )
        entries_by_category[cat] = entries

    return BriefingReport(
        generated_at=generated_at,
        window_start=window_start,
        window_end=window_end,
        lookback_hours=lookback_hours,
        used_llm=False,
        llm_model="rule-based",
        executive_summary=exec_summary,
        asset_implications=[
            "当前为原文直出模式（未配置 LLM_API_KEY 或已启用 --no-llm），未生成模型跨资产推断。"
        ],
        entries_by_category=entries_by_category,
        raw_items_by_category=grouped_items,
        source_statuses=source_statuses,
        global_commodities=global_commodities,
        commodity_commentary=comm_commentary,
        morning_open_mapping=open_mapping,
        ai_quotes=ai_quotes,
        ai_commentary=_build_rule_ai_commentary(ai_quotes),
        warnings=list(warnings or []),
    )


def summarize_briefing(
    *,
    grouped_items: dict[str, list[NewsItem]],
    source_statuses: list[SourceStatus],
    generated_at: datetime,
    window_start: datetime,
    window_end: datetime,
    lookback_hours: int,
    global_commodities: list[GlobalCommodityQuote] | None = None,
    global_commodity_catalysts: list[NewsItem] | None = None,
    ai_quotes: list[AIAssetQuote] | None = None,
    ai_catalysts: list[NewsItem] | None = None,
    use_llm: bool = True,
) -> BriefingReport:
    """Summarize collected items + global commodities + AI quotes using an OpenAI-compatible LLM."""
    warnings: list[str] = []
    global_commodities = list(global_commodities or [])
    global_commodity_catalysts = list(global_commodity_catalysts or [])
    ai_quotes = list(ai_quotes or [])
    ai_catalysts = list(ai_catalysts or [])
    total = sum(len(grouped_items.get(cat, [])) for cat in CATEGORY_ORDER)

    api_key = os.environ.get("LLM_API_KEY", "").strip()
    base_url = os.environ.get("LLM_BASE_URL", "https://api.deepseek.com/v1").strip()
    model = os.environ.get("LLM_MODEL", "deepseek-chat").strip()

    if not use_llm or not api_key or (total == 0 and not ai_quotes and not global_commodities):
        if use_llm and not api_key and (total > 0 or ai_quotes or global_commodities):
            warnings.append("未检测到 LLM_API_KEY，已自动降级为原文直出模式。")
        return build_rule_based_report(
            grouped_items=grouped_items,
            source_statuses=source_statuses,
            generated_at=generated_at,
            window_start=window_start,
            window_end=window_end,
            lookback_hours=lookback_hours,
            global_commodities=global_commodities,
            ai_quotes=ai_quotes,
            warnings=warnings,
        )

    valid_urls = {
        item.url for cat in CATEGORY_ORDER for item in grouped_items.get(cat, [])
    }

    payload_data = {
        "window_bjt": f"{format_bjt(window_start)} ~ {format_bjt(window_end)}",
        "lookback_hours": lookback_hours,
        "global_commodities_quotes": [q.to_prompt_dict() for q in global_commodities],
        "global_commodity_catalysts": [
            {
                "published_bjt": it.published_bjt,
                "source_name": it.source_name,
                "source_tier": "一手官方/专业源" if it.is_official else "媒体聚合源",
                "title": it.title,
                "summary": it.summary[:240],
            }
            for it in global_commodity_catalysts
        ],
        "ai_assets_quotes": [q.to_prompt_dict() for q in ai_quotes],
        "ai_catalyst_headlines": [
            {
                "published_bjt": it.published_bjt,
                "source_name": it.source_name,
                "title": it.title,
            }
            for it in ai_catalysts
        ],
        "raw_items": {
            cat: [item.to_prompt_dict() for item in grouped_items.get(cat, [])]
            for cat in CATEGORY_ORDER
        },
    }

    try:
        llm_data = call_openai_compatible(
            base_url=base_url,
            api_key=api_key,
            model=model,
            payload_data=payload_data,
        )
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError, json.JSONDecodeError) as exc:
        warnings.append(f"大模型汇总调用失败（{type(exc).__name__}: {exc}），已降级为原文直出模式。")
        return build_rule_based_report(
            grouped_items=grouped_items,
            source_statuses=source_statuses,
            generated_at=generated_at,
            window_start=window_start,
            window_end=window_end,
            lookback_hours=lookback_hours,
            global_commodities=global_commodities,
            ai_quotes=ai_quotes,
            warnings=warnings,
        )

    exec_summary = [
        str(x).strip()
        for x in llm_data.get("executive_summary", [])
        if str(x).strip()
    ]
    asset_implications = [
        str(x).strip()
        for x in llm_data.get("asset_implications", [])
        if str(x).strip()
    ]
    commodity_commentary = [
        str(x).strip()
        for x in llm_data.get("commodity_commentary", [])
        if str(x).strip()
    ]
    morning_open_mapping = [
        str(x).strip()
        for x in llm_data.get("morning_open_mapping", [])
        if str(x).strip()
    ]
    ai_commentary = [
        str(x).strip()
        for x in llm_data.get("ai_commentary", [])
        if str(x).strip()
    ]
    sections_raw = llm_data.get("sections", {})
    if not isinstance(sections_raw, dict):
        sections_raw = {}

    entries_by_category: dict[str, list[StructuredEntry]] = {}
    for cat in CATEGORY_ORDER:
        parsed_entries: list[StructuredEntry] = []
        raw_list = sections_raw.get(cat, [])
        if isinstance(raw_list, list):
            for row in raw_list:
                if not isinstance(row, dict):
                    continue
                url = str(row.get("url", "")).strip()
                if url and url not in valid_urls:
                    url = ""
                parsed_entries.append(
                    StructuredEntry(
                        category=cat,
                        time_bjt=str(row.get("time_bjt", "")).strip() or "时间未知",
                        actor=str(row.get("actor", "")).strip() or CATEGORY_LABELS[cat],
                        headline_zh=str(row.get("headline_zh", "")).strip() or "无标题",
                        fact_summary=str(row.get("fact_summary", "")).strip(),
                        policy_bias=str(row.get("policy_bias", "")).strip() or "宏观政策",
                        source_name=str(row.get("source_name", "")).strip() or "未知来源",
                        source_tier=str(row.get("source_tier", "")).strip() or "一手/主通讯社",
                        url=url,
                    )
                )
        entries_by_category[cat] = parsed_entries

    if not exec_summary:
        exec_summary = [
            f"隔夜（近 {lookback_hours} 小时）共监测到有效宏观与中东地缘动态 {total} 条，详见分板块记录。"
        ]

    rule_comm, rule_map = _build_rule_commodity_commentary(global_commodities)
    return BriefingReport(
        generated_at=generated_at,
        window_start=window_start,
        window_end=window_end,
        lookback_hours=lookback_hours,
        used_llm=True,
        llm_model=model,
        executive_summary=exec_summary,
        asset_implications=asset_implications
        or ["【推断】模型未输出额外跨资产映射，请结合下方原文研判。"],
        entries_by_category=entries_by_category,
        raw_items_by_category=grouped_items,
        source_statuses=source_statuses,
        global_commodities=global_commodities,
        commodity_commentary=commodity_commentary or rule_comm,
        morning_open_mapping=morning_open_mapping or rule_map,
        ai_quotes=ai_quotes,
        ai_commentary=ai_commentary or _build_rule_ai_commentary(ai_quotes),
        warnings=warnings,
    )
