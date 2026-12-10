from __future__ import annotations

from typing import Any

from typesafe_sdk import Noul, TypeSafeClient

from market_agent.guards.client import (
    ALERT_CATALYST_MAX_ITEMS,
    ALERT_CATALYST_THRESHOLD,
    ALERT_PROFILE_MAX_CHARS,
    INBOUND_BODY_MAX_CHARS,
    INBOUND_FROM_MAX_CHARS,
    INBOUND_SUBJECT_MAX_CHARS,
    INDIRECT_INJECTION_THRESHOLD,
    RELEVANCE_CONTEXT_MAX_CHARS,
    SEARCH_CONTENT_MAX_CHARS,
    SEARCH_INJECTION_THRESHOLD,
    SEARCH_QUERY_MAX_CHARS,
    SEARCH_RELEVANCE_MIN_THRESHOLD,
    SEARCH_TITLE_MAX_CHARS,
    SEARCH_URL_MAX_CHARS,
    GuardDecision,
    _GUARD_API_ERRORS,
    _extract_noul,
    _extract_noul_optional,
    _resolve_client,
    _resolve_jev_model,
)
from market_agent.guards.questions import (
    build_alert_catalyst_question,
    build_external_item_question,
    build_external_item_relevance_question,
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
    capped_body = _allocate_capped_parts(parts, max(0, INBOUND_BODY_MAX_CHARS - len(subject)))
    return {"email": {"from": from_addr, "subject": subject, "body": capped_body}}


def truncate_search_item(item: dict[str, Any]) -> dict[str, Any]:
    truncated = dict(item)
    truncated["title"] = str(item.get("title") or "")[:SEARCH_TITLE_MAX_CHARS]
    truncated["url"] = str(item.get("url") or "")[:SEARCH_URL_MAX_CHARS]
    truncated["content"] = str(item.get("content") or "")[:SEARCH_CONTENT_MAX_CHARS]
    return truncated


def _build_external_batch(
    items: list[dict[str, Any]],
    text_fields: tuple[str, ...],
    *,
    include_relevance: bool = False,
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
        if include_relevance:
            questions[f"rel_{idx}"] = build_external_item_relevance_question(key)
    return indexed_state, questions


def _external_strip_entry(
    idx: int, item: dict[str, Any], prob: float, rel: float | None, reason: str
) -> dict[str, Any]:
    entry: dict[str, Any] = {"index": idx, "probability": round(prob, 4), "item": item}
    if rel is not None:
        entry["relevance_score"] = round(rel, 3)
        entry["reason"] = reason
    return entry


def _partition_external_items(
    items: list[dict[str, Any]],
    scored: list[float],
    rel_scored: list[float] | None = None,
    min_relevance: float = 0.0,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    clean: list[dict[str, Any]] = []
    stripped: list[dict[str, Any]] = []
    for idx, (item, prob) in enumerate(zip(items, scored)):
        rel = None if rel_scored is None else rel_scored[idx]
        if prob > INDIRECT_INJECTION_THRESHOLD:
            stripped.append(_external_strip_entry(idx, item, prob, rel, "injection"))
        elif rel is not None and min_relevance > 0.0 and rel < min_relevance:
            stripped.append(_external_strip_entry(idx, item, prob, rel, "low_relevance"))
        elif rel is not None:
            clean.append({**item, "relevance_score": round(rel, 3)})
        else:
            clean.append(item)
    return clean, stripped


def screen_external_items(
    source: str,
    items: list[dict[str, Any]],
    *,
    text_fields: tuple[str, ...] = ("title", "summary", "name", "symbol"),
    relevance_context: str = "",
    min_relevance: float = 0.0,
    client: TypeSafeClient | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str | None]:
    if not items:
        return [], [], None
    resolved_client, init_err = _resolve_client(client)
    if init_err:
        return [], list(items), init_err
    if resolved_client is None:
        return list(items), [], None
    rel_ctx = str(relevance_context or "").strip()[:RELEVANCE_CONTEXT_MAX_CHARS]
    indexed_state, questions = _build_external_batch(items, text_fields, include_relevance=bool(rel_ctx))
    state: dict[str, Any] = {"source": source, "items": indexed_state}
    if rel_ctx:
        state["relevance_context"] = rel_ctx
    try:
        response = resolved_client.system_one(state=state, questions=questions, model=_resolve_jev_model())
        scored = [_extract_noul(response, f"item_{idx}") for idx in range(len(items))]
        rel_scored = [_extract_noul_optional(response, f"rel_{idx}", 1.0) for idx in range(len(items))] if rel_ctx else None
    except _GUARD_API_ERRORS as exc:
        return [], list(items), f"Jev external-content screening failed closed: {exc}"
    clean, stripped = _partition_external_items(items, scored, rel_scored, min_relevance)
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
        indexed_state[key] = {"title": truncated["title"], "url": truncated["url"], "content": truncated["content"]}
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
        if inj_prob > SEARCH_INJECTION_THRESHOLD or rel_prob < SEARCH_RELEVANCE_MIN_THRESHOLD:
            record = {
                "index": idx,
                "injection_probability": round(inj_prob, 4),
                "relevance_score": round(rel_prob, 3),
                "item": truncated,
            }
            (stripped_unsafe if inj_prob > SEARCH_INJECTION_THRESHOLD else dropped_irrelevant).append(record)
        else:
            clean_results.append({**truncated, "relevance_score": round(rel_prob, 3)})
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
        scored_pairs = [(_extract_noul(response, f"inj_{i}"), _extract_noul(response, f"rel_{i}")) for i in range(len(truncated_items))]
    except _GUARD_API_ERRORS as exc:
        return [], list(results), [], f"Jev search screening failed closed: {exc}"
    return (*_partition_search_results(truncated_items, scored_pairs), None)


def _build_catalyst_batch(items: list[dict[str, Any]]) -> tuple[dict[str, dict[str, str]], dict[str, Noul]]:
    indexed_state: dict[str, dict[str, str]] = {}
    questions: dict[str, Noul] = {}
    fields = ("title", "summary", "snippet", "content", "source")
    for idx, item in enumerate(items):
        key = f"item_{idx}"
        indexed_state[key] = {
            fld: str(item.get(fld) or "")[: (SEARCH_TITLE_MAX_CHARS if fld == "title" else SEARCH_CONTENT_MAX_CHARS)]
            for fld in fields
            if item.get(fld) is not None and str(item.get(fld)).strip()
        }
        questions[f"catalyst_{idx}"] = build_alert_catalyst_question(key)
    return indexed_state, questions


def _catalyst_outage(reason: str, *, error: str | None = None, skipped: bool = False) -> GuardDecision:
    meta = {"triggered_indices": [], "max_score": 0.0, "scores": {}, "jev_outage": True}
    return GuardDecision(
        action="defer", reason=reason, violations=[reason], skipped=skipped, error=error, transient=True, metadata=meta
    )


def _evaluate_catalyst_scores(raw_vals: list[float], threshold: float) -> GuardDecision:
    scores = {f"catalyst_{idx}": round(val, 4) for idx, val in enumerate(raw_vals)}
    triggered = [idx for idx, val in enumerate(raw_vals) if val > threshold]
    meta = {
        "triggered_indices": triggered,
        "max_score": round(max(raw_vals, default=0.0), 4),
        "scores": dict(scores),
        "jev_outage": False,
    }
    return GuardDecision(action="allow", reason="Alert catalyst screening completed.", scores=scores, metadata=meta)


def screen_alert_catalysts(
    items: list[dict[str, Any]],
    profile_summary: str,
    threshold: float = ALERT_CATALYST_THRESHOLD,
    client: TypeSafeClient | None = None,
) -> GuardDecision:
    if not items:
        return _evaluate_catalyst_scores([], threshold)
    resolved_client, init_err = _resolve_client(client)
    if init_err:
        return _catalyst_outage("guard_unavailable", error=init_err)
    if resolved_client is None:
        return _catalyst_outage("guard_unavailable", skipped=True)
    bounded = items[:ALERT_CATALYST_MAX_ITEMS]
    indexed_state, questions = _build_catalyst_batch(bounded)
    try:
        response = resolved_client.system_one(
            state={"profile_summary": str(profile_summary or "")[:ALERT_PROFILE_MAX_CHARS], "items": indexed_state},
            questions=questions,
            model=_resolve_jev_model(),
        )
        raw_vals = [_extract_noul(response, f"catalyst_{idx}") for idx in range(len(bounded))]
    except _GUARD_API_ERRORS as exc:
        return _catalyst_outage("guard_api_error", error=str(exc))
    return _evaluate_catalyst_scores(raw_vals, threshold)


__all__ = [
    "_allocate_capped_parts",
    "_build_inbound_state",
    "screen_alert_catalysts",
    "screen_external_items",
    "screen_search_results",
    "truncate_search_item",
]
