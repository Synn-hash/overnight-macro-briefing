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
    BriefingReport,
    NewsItem,
    SourceStatus,
    StructuredEntry,
    format_bjt,
)

SYSTEM_PROMPT = """你是一名资深大宗商品与多资产宏观策略研究员，负责将隔夜原始政策信息流提炼为高信噪比机构晨报。
请严格基于用户提供的 JSON 原始资讯，输出结构化中文隔夜宏观早报。

强制规范：
1. 事实与判断物理隔离：禁止编造任何数据、原话、时间或链接。所有条目必须严格来自输入的 raw_items，url 与 published_bjt 原样保留。
2. 客观中性陈述语气：禁止感叹号、设问、修辞、夸张形容词；少用转折词（如“但是”“然而”“不过”）。
3. 机构级去噪与信息密度：
   - 主动剔除无市场定价意义的花边新闻、纯情绪化媒体评论与重复转述；同一事件若同时有一手官方源和媒体源，合并并以一手官方源为主。
   - 重点保留涉及货币政策（利率路径/通胀/就业/缩表/FOMC 票委表态）、银行与金融监管（巴塞尔 III/FSOC/流动性）、财政与美债发债（财长表态/赤字/久期）、关税贸易与地缘制裁（俄乌/中东/能源供应）的实质增量。
   - 每条摘要需包含：具体数字/时间节点 + 核心政策机制 + 相对既有基线的边际变化（如无实质增量则在事实内客观写明）。
4. 跨资产传导链条（【推断】）：
   - 在 asset_implications 中按资产分项单独标注【推断】，写出清晰传导逻辑（事件 → 预期/风险溢价/供需变化 → 资产方向），覆盖：美债利率与美元、黄金、原油与能化、有色金属与风险偏好。
   - 若隔夜某类资产缺乏实质增量，直接写明“边际中性/无显著新增催化”，禁止强行解读。
5. 输出必须是合法 JSON，不要附带任何额外解释文字。JSON Schema 如下：
{
  "executive_summary": [
    "核心结论1（1句话，含主体、核心动作与关键量化信息）",
    "核心结论2"
  ],
  "asset_implications": [
    "【推断】美债与美元：...",
    "【推断】黄金：...",
    "【推断】原油与能源：...",
    "【推断】工业金属与风险偏好：..."
  ],
  "sections": {
    "trump": [
      {
        "time_bjt": "原样复制 published_bjt",
        "actor": "发声主体，如 Donald Trump / 白宫",
        "headline_zh": "精炼中文标题（25字以内）",
        "fact_summary": "客观中文摘要（2-3句，保留关键数字、时间窗口与政策原意）",
        "policy_bias": "标签，从 货币政策 / 施压央行 / 金融监管 / 财政发债 / 关税贸易 / 地缘能源 / 其他 中选1-2个",
        "source_name": "原样复制 source_name",
        "source_tier": "一手官方源 或 媒体补充源",
        "url": "原样复制 url"
      }
    ],
    "fed": [...],
    "treasury": [...]
  }
}
若某板块无有效市场增量，对应数组返回 []。"""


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


def _infer_rule_tag(text: str) -> str:
    lower = text.lower()
    if any(k in lower for k in ("tariff", "trade", "china", "export", "import")):
        return "关税贸易"
    if any(k in lower for k in ("rate", "inflation", "fomc", "federal reserve", "fed", "interest")):
        return "利率央行"
    if any(k in lower for k in ("ceasefire", "war", "iran", "russia", "ukraine", "sanction", "oil", "energy")):
        return "地缘能源"
    if any(k in lower for k in ("debt", "yield", "treasury", "bond", "fiscal", "tax", "capital", "bank")):
        return "财政金融"
    return "政策动态"


def build_rule_based_report(
    *,
    grouped_items: dict[str, list[NewsItem]],
    source_statuses: list[SourceStatus],
    generated_at: datetime,
    window_start: datetime,
    window_end: datetime,
    lookback_hours: int,
    warnings: list[str] | None = None,
) -> BriefingReport:
    """Build a deterministic structured briefing without calling an LLM API."""
    counts = {cat: len(grouped_items.get(cat, [])) for cat in CATEGORY_ORDER}
    total = sum(counts.values())

    exec_summary = [
        (
            f"覆盖窗口 {format_bjt(window_start)} 至 {format_bjt(window_end)}（近 {lookback_hours} 小时），"
            f"共采集去重后有效动态 {total} 条：特朗普 {counts['trump']} 条、美联储 {counts['fed']} 条、美国财政部 {counts['treasury']} 条。"
        )
    ]
    if total == 0:
        exec_summary.append("当前时间窗口内三大监控板块无新增官方发布或核心媒体记录。")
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
                    policy_bias=_infer_rule_tag(f"{item.title} {item.summary[:200]}"),
                    source_name=item.source_name,
                    source_tier="一手官方源" if item.is_official else "媒体补充源",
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
    use_llm: bool = True,
) -> BriefingReport:
    """Summarize collected items using an OpenAI-compatible LLM, falling back cleanly if unavailable."""
    warnings: list[str] = []
    total = sum(len(grouped_items.get(cat, [])) for cat in CATEGORY_ORDER)

    api_key = os.environ.get("LLM_API_KEY", "").strip()
    base_url = os.environ.get("LLM_BASE_URL", "https://api.deepseek.com/v1").strip()
    model = os.environ.get("LLM_MODEL", "deepseek-chat").strip()

    if not use_llm or not api_key or total == 0:
        if use_llm and not api_key and total > 0:
            warnings.append("未检测到 LLM_API_KEY，已自动降级为原文直出模式。")
        return build_rule_based_report(
            grouped_items=grouped_items,
            source_statuses=source_statuses,
            generated_at=generated_at,
            window_start=window_start,
            window_end=window_end,
            lookback_hours=lookback_hours,
            warnings=warnings,
        )

    # Allowed URL lookup to prevent model URL hallucination
    valid_urls = {
        item.url for cat in CATEGORY_ORDER for item in grouped_items.get(cat, [])
    }

    payload_data = {
        "window_bjt": f"{format_bjt(window_start)} ~ {format_bjt(window_end)}",
        "lookback_hours": lookback_hours,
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
                    # Drop or clear hallucinated URLs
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
                        source_tier=str(row.get("source_tier", "")).strip() or "一手官方源",
                        url=url,
                    )
                )
        entries_by_category[cat] = parsed_entries

    if not exec_summary:
        exec_summary = [
            f"隔夜（近 {lookback_hours} 小时）共监测到有效宏观政策动态 {total} 条，详见分板块记录。"
        ]

    return BriefingReport(
        generated_at=generated_at,
        window_start=window_start,
        window_end=window_end,
        lookback_hours=lookback_hours,
        used_llm=True,
        llm_model=model,
        executive_summary=exec_summary,
        asset_implications=asset_implications
        or ["【推断】模型未输出额外跨资产映射，请结合下方一手原文研判。"],
        entries_by_category=entries_by_category,
        raw_items_by_category=grouped_items,
        source_statuses=source_statuses,
        warnings=warnings,
    )
