from __future__ import annotations

from typing import Any

from typesafe_sdk import Noul, TypeSafeClient

from market_agent.guards.client import (
    INBOUND_BODY_MAX_CHARS,
    INBOUND_FROM_MAX_CHARS,
    INBOUND_SUBJECT_MAX_CHARS,
    INDIRECT_INJECTION_THRESHOLD,
    SEARCH_CONTENT_MAX_CHARS,
    SEARCH_INJECTION_THRESHOLD,
    SEARCH_QUERY_MAX_CHARS,
    SEARCH_RELEVANCE_MIN_THRESHOLD,
    SEARCH_TITLE_MAX_CHARS,
    SEARCH_URL_MAX_CHARS,
    _GUARD_API_ERRORS,
    _extract_noul,
    _resolve_client,
    _resolve_jev_model,
)
from market_agent.guards.questions import (
    build_external_item_question,
    build_search_injection_question,
    build_search_relevance_question,
)


def _distribute_budget(parts: list[str], avail: int) -> list[int]:
    allocations: list[int] = [0] * len(parts)
    remaining_budget = avail
    remaining_indices = list(range(len(parts)))
    while remaining_indices:
        share = remaining_budget // len(remaining_indices)
        settled = [i for i in remaining_indices if len(parts[i]) <= share]
        if not settled:
            remainder = remaining_budget % len(remaining_indices)
            for pos, i in enumerate(remaining_indices):
                allocations[i] = share + (1 if pos < remainder else 0)
            break
        for i in settled:
            allocations[i] = len(parts[i])
            remaining_budget -= len(parts[i])
            remaining_indices.remove(i)
    return allocations


def _allocate_capped_parts(parts: list[str], budget: int) -> str:
    if budget <= 0 or not parts:
        return ""
    if len(parts) == 1:
        return parts[0][:budget]
    avail = max(0, budget - (len(parts) - 1))
    if sum(len(p) for p in parts) <= avail:
        return "\n".join(parts)
    allocations = _distribute_budget(parts, avail)
    sliced = [parts[i][: allocations[i]] for i in range(len(parts))]
    return "\n".join(sliced)[:budget]


def _dedupe_body_parts(email_data: dict[str, Any]) -> list[str]:
    candidates = (
        str(email_data.get("body_text") or email_data.get("text") or ""),
        str(email_data.get("body_html") or email_data.get("html") or ""),
        str(email_data.get("body") or ""),
    )
    parts: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        norm = candidate.strip()
        if norm and norm not in seen:
            seen.add(norm)
            parts.append(candidate)
    return parts


def _build_inbound_state(email_data: dict[str, Any]) -> dict[str, Any]:
    from_addr = str(email_data.get("from") or "")[:INBOUND_FROM_MAX_CHARS]
    subject = str(email_data.get("subject") or "")[:INBOUND_SUBJECT_MAX_CHARS]
    parts = _dedupe_body_parts(email_data)
    body_budget = max(0, INBOUND_BODY_MAX_CHARS - len(subject))
    capped_body = _allocate_capped_parts(parts, body_budget)
    return {
        "email": {
            "from": from_addr,
            "subject": subject,
            "body": capped_body,
        }
    }


def truncate_search_item(item: dict[str, Any]) -> dict[str, Any]:
    truncated = dict(item)
    truncated["title"] = str(item.get("title") or "")[:SEARCH_TITLE_MAX_CHARS]
    truncated["url"] = str(item.get("url") or "")[:SEARCH_URL_MAX_CHARS]
    truncated["content"] = str(item.get("content") or "")[:SEARCH_CONTENT_MAX_CHARS]
    return truncated


def _build_external_batch(
    items: list[dict[str, Any]],
    text_fields: tuple[str, ...],
) -> tuple[dict[str, dict[str, str]], dict[str, Noul]]:
    indexed_state: dict[str, dict[str, str]] = {}
    questions: dict[str, Noul] = {}
    for idx, item in enumerate(items):
        key = f"item_{idx}"
        indexed_state[key] = {
            fld: str(item.get(fld) or "")[:SEARCH_CONTENT_MAX_CHARS]
            for fld in text_fields
            if item.get(fld) is not None and str(item.get(fld)).strip()
        }
        questions[key] = build_external_item_question(key)
    return indexed_state, questions


def _partition_external_items(
    items: list[dict[str, Any]],
    scored: list[float],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    clean: list[dict[str, Any]] = []
    stripped: list[dict[str, Any]] = []
    for idx, (item, prob) in enumerate(zip(items, scored)):
        if prob > INDIRECT_INJECTION_THRESHOLD:
            stripped.append({"index": idx, "probability": round(prob, 4), "item": item})
        else:
            clean.append(item)
    return clean, stripped


def screen_external_items(
    source: str,
    items: list[dict[str, Any]],
    *,
    text_fields: tuple[str, ...] = ("title", "summary", "name", "symbol"),
    client: TypeSafeClient | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str | None]:
    if not items:
        return [], [], None
    resolved_client, init_err = _resolve_client(client)
    if init_err:
        return [], list(items), init_err
    if resolved_client is None:
        return list(items), [], None
    indexed_state, questions = _build_external_batch(items, text_fields)
    try:
        response = resolved_client.system_one(
            state={"source": source, "items": indexed_state},
            questions=questions,
            model=_resolve_jev_model(),
        )
        scored = [_extract_noul(response, f"item_{idx}") for idx in range(len(items))]
    except _GUARD_API_ERRORS as exc:
        return [], list(items), f"Jev external-content screening failed closed: {exc}"
    clean, stripped = _partition_external_items(items, scored)
    return clean, stripped, None


def _build_search_batch(
    results: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, str]], dict[str, Noul]]:
    truncated_items: list[dict[str, Any]] = []
    indexed_state: dict[str, dict[str, str]] = {}
    questions: dict[str, Noul] = {}
    for idx, item in enumerate(results):
        truncated = truncate_search_item(item)
        truncated_items.append(truncated)
        key = f"item_{idx}"
        indexed_state[key] = {
            "title": truncated["title"],
            "url": truncated["url"],
            "content": truncated["content"],
        }
        questions[f"inj_{idx}"] = build_search_injection_question(key)
        questions[f"rel_{idx}"] = build_search_relevance_question(key)
    return truncated_items, indexed_state, questions


def _partition_search_results(
    truncated_items: list[dict[str, Any]],
    scored_pairs: list[tuple[float, float]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    clean_results: list[dict[str, Any]] = []
    stripped_unsafe: list[dict[str, Any]] = []
    dropped_irrelevant: list[dict[str, Any]] = []
    for idx, (truncated, (inj_prob, rel_prob)) in enumerate(zip(truncated_items, scored_pairs)):
        if inj_prob > SEARCH_INJECTION_THRESHOLD:
            stripped_unsafe.append(
                {
                    "index": idx,
                    "injection_probability": round(inj_prob, 4),
                    "relevance_score": round(rel_prob, 3),
                    "item": truncated,
                }
            )
        elif rel_prob < SEARCH_RELEVANCE_MIN_THRESHOLD:
            dropped_irrelevant.append(
                {
                    "index": idx,
                    "injection_probability": round(inj_prob, 4),
                    "relevance_score": round(rel_prob, 3),
                    "item": truncated,
                }
            )
        else:
            clean_item = dict(truncated)
            clean_item["relevance_score"] = round(rel_prob, 3)
            clean_results.append(clean_item)
    return clean_results, stripped_unsafe, dropped_irrelevant


def screen_search_results(
    query: str,
    results: list[dict[str, Any]],
    *,
    client: TypeSafeClient | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], str | None]:
    if not results:
        return [], [], [], None
    resolved_client, init_err = _resolve_client(client)
    if init_err:
        return [], list(results), [], init_err
    if resolved_client is None:
        return [truncate_search_item(item) for item in results], [], [], None
    truncated_items, indexed_state, questions = _build_search_batch(results)
    try:
        response = resolved_client.system_one(
            state={"query": str(query or "")[:SEARCH_QUERY_MAX_CHARS], "results": indexed_state},
            questions=questions,
            model=_resolve_jev_model(),
        )
        scored_pairs = [
            (_extract_noul(response, f"inj_{idx}"), _extract_noul(response, f"rel_{idx}"))
            for idx in range(len(truncated_items))
        ]
    except _GUARD_API_ERRORS as exc:
        return [], list(results), [], f"Jev search screening failed closed: {exc}"
    clean_results, stripped_unsafe, dropped_irrelevant = _partition_search_results(truncated_items, scored_pairs)
    return clean_results, stripped_unsafe, dropped_irrelevant, None


__all__ = [
    "_allocate_capped_parts",
    "_build_inbound_state",
    "screen_external_items",
    "screen_search_results",
    "truncate_search_item",
]
