"""Window filtering, deduplication, state tracking, and categorization."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .models import CATEGORY_ORDER, NewsItem

ALNUM_RE = re.compile(r"[^a-z0-9\u4e00-\u9fff]+")


def normalize_title(title: str) -> str:
    """Normalize a headline for near-duplicate detection."""
    return ALNUM_RE.sub(" ", title.lower()).strip()


def title_tokens(title: str) -> set[str]:
    return {tok for tok in normalize_title(title).split() if len(tok) > 2}


def is_near_duplicate(title_a: str, title_b: str, threshold: float = 0.72) -> bool:
    """Check whether two headlines likely describe the exact same item."""
    norm_a = normalize_title(title_a)
    norm_b = normalize_title(title_b)
    if not norm_a or not norm_b:
        return False
    if norm_a == norm_b:
        return True
    toks_a = title_tokens(title_a)
    toks_b = title_tokens(title_b)
    if not toks_a or not toks_b:
        return False
    overlap = len(toks_a & toks_b)
    smaller = min(len(toks_a), len(toks_b))
    return smaller >= 4 and (overlap / smaller) >= threshold


def load_seen_state(state_path: Path) -> dict[str, str]:
    """Load previously pushed item IDs mapped to ISO timestamps."""
    if not state_path.is_file():
        return {}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items()}
    except (json.JSONDecodeError, OSError):
        pass
    return {}


def save_seen_state(
    state_path: Path,
    seen: dict[str, str],
    new_items: list[NewsItem],
    *,
    now_utc: datetime,
    retention_days: int = 14,
) -> None:
    """Persist pushed item IDs and prune entries older than retention_days."""
    cutoff = now_utc - timedelta(days=retention_days)
    pruned: dict[str, str] = {}
    for item_id, ts in seen.items():
        try:
            dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            if dt >= cutoff:
                pruned[item_id] = ts
        except ValueError:
            continue

    now_iso = now_utc.astimezone(timezone.utc).isoformat()
    for item in new_items:
        pruned[item.item_id] = now_iso

    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps(pruned, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def filter_and_organize(
    raw_items: list[NewsItem],
    *,
    window_start: datetime,
    window_end: datetime,
    config: dict[str, Any],
    seen_ids: set[str] | None = None,
) -> dict[str, list[NewsItem]]:
    """Filter items into the time window, deduplicate, prioritize official sources, and cap per category."""
    seen_ids = seen_ids or set()
    max_per_cat = config.get("max_items_per_category", {})
    max_sup = int(config.get("max_supplemental_per_category", 5))

    # Step 1: Time window + optional cross-run seen_ids filter
    in_window = [
        item
        for item in raw_items
        if window_start <= item.published_at <= window_end
        and item.item_id not in seen_ids
    ]

    # Step 2: Sort official sources first, then newest first
    in_window.sort(key=lambda x: (not x.is_official, -x.published_at.timestamp()))

    # Step 3: Deduplicate by canonical URL and near-duplicate title per category
    grouped: dict[str, list[NewsItem]] = {cat: [] for cat in CATEGORY_ORDER}
    seen_urls: set[str] = set()

    for item in in_window:
        if item.category not in grouped:
            continue
        canonical_url = item.url.strip().rstrip("/").lower()
        if canonical_url in seen_urls:
            continue

        bucket = grouped[item.category]
        if any(is_near_duplicate(item.title, existing.title) for existing in bucket):
            continue

        # Enforce supplemental media cap while keeping official items unrestricted up to category cap
        if not item.is_official:
            sup_count = sum(1 for existing in bucket if not existing.is_official)
            if sup_count >= max_sup:
                continue

        cap = int(max_per_cat.get(item.category, 12))
        if len(bucket) >= cap:
            continue

        seen_urls.add(canonical_url)
        bucket.append(item)

    # Step 4: Within each category, sort chronologically newest first while keeping official priority clear
    for cat in CATEGORY_ORDER:
        grouped[cat].sort(key=lambda x: (not x.is_official, -x.published_at.timestamp()))

    return grouped
