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

SYSTEM_PROMPT = """你是一名资深大宗商品与多资产宏观策略研究员，负责生成【极简高信噪比、适合手机 1-2 分钟读完】的纯文本隔夜早盘提示。
请严格基于用户提供的 JSON 原始数据输出结构化 JSON。

强制规范：
1. 极简克制、宁缺毋滥：严禁长篇大论和车轱辘重复。每个新闻板块最多只保留 2-3 条真正具备市场定价意义的增量事件；没有显著增量直接返回 [] 或 1 条。同一事件只提一次，不要在结论、映射和正文中重复展开。
2. 事实与判断严格分离：禁止编造任何价格、涨跌幅、数据、原话、时间或链接。新闻 url 与 published_bjt 原样保留；行情数字严格引用输入。
3. 客观中性陈述语气：禁止感叹号、设问、修辞与夸张形容词；少用转折词（如“但是”“然而”“不过”）。
4. 各字段字数硬约束：
   - executive_summary：严格 3 条，每条 45 字以内（1条宏观政策、1条海外大宗与中东地缘、1条 AI 资产）。
   - morning_open_mapping：严格 3-4 条，每条 60 字以内，标注【推断】，直接把隔夜宏观/地缘/外盘商品与 AI 资产映射到 09:00 国内开盘与美债美元（美债美元、能源化工、贵金属有色、农副软商品）。
   - commodity_commentary：严格 1-2 条，每条 65 字以内，只讲核心涨跌驱动与格局/脉冲判定，不复述整个行情表。
   - ai_commentary：严格 1-2 条，每条 65 字以内，只讲领涨领跌催化及对算力/电力/铜需求的边际影响。
   - sections（trump / fed / treasury / middle_east）：每板块最多 2-3 条，每条 fact_summary 控制在 55 字以内（1-2 句直奔要点，中东板块注明“实质变化”或“短线脉冲”）。
5. 输出必须是合法 JSON，不要附带任何额外解释文字。JSON Schema 如下：
{
  "executive_summary": [
    "宏观主线（45字内）",
    "商品与中东主线（45字内）",
    "AI资产主线（45字内）"
  ],
  "morning_open_mapping": [
    "【推断】美债与美元：...",
    "【推断】能源化工（SC/FU/LU/PX/PTA）：...",
    "【推断】贵金属与有色（AU/AG/CU）：...",
    "【推断】农副软商品（M/Y/SR/CF）：..."
  ],
  "commodity_commentary": [
    "海外商品核心驱动与格局/脉冲判定（65字内）"
  ],
  "ai_commentary": [
    "AI核心催化及对电力/铜需求映射（65字内）"
  ],
  "sections": {
    "trump": [
      {
        "time_bjt": "原样复制 published_bjt",
        "actor": "发声主体",
        "headline_zh": "精炼标题（20字内）",
        "fact_summary": "1-2句核心事实（55字内）",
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
        "fact_summary": "1-2句核心事实及实质变化/短线脉冲判定（55字内）",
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
