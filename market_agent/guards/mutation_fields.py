from __future__ import annotations

from typing import Any

_SCHEDULE_META_KEYS = frozenset(
    {
        "id",
        "enabled",
        "kind",
        "every_minutes",
        "every_hours",
        "times",
        "run_at",
        "days",
        "window_start",
        "window_end",
        "timezone",
        "last_run_at",
        "next_run_at",
    }
)
_INBOX_META_KEYS = frozenset({"reply_to", "processed_email_ids"})
_THREAD_META_KEYS = frozenset({"root_message_id", "last_message_id", "references"})
_ONBOARDING_META_KEYS = frozenset({"completed", "intro_sent_at"})
_USER_META_KEYS = frozenset({"email", "timezone"})

_DIRECT_SECTIONS: tuple[str, ...] = ("agent", "strategy", "tracking", "briefing")
_FILTERED_SECTIONS: tuple[tuple[str, frozenset[str]], ...] = (
    ("onboarding", _ONBOARDING_META_KEYS),
    ("user", _USER_META_KEYS),
)
_HANDLED_SECTIONS = frozenset(
    {"agent", "strategy", "tracking", "briefing", "schedules", "inbox", "feedback_rules", "onboarding", "user"}
)
_SCHEDULE_BUCKET_KEYS: tuple[tuple[str, str], ...] = (
    ("labels", "schedules.label"),
    ("instructions", "schedules.scope.instructions"),
    ("scopes", "schedules.scope"),
    ("extra", "schedules.extra"),
)


def _clean_prompt_list(values: list[Any], next_depth: int) -> list[Any] | None:
    cleaned = [item for raw in values if (item := _clean_prompt_value(raw, depth=next_depth)) is not None]
    return cleaned or None


def _clean_prompt_dict(mapping: dict[Any, Any], next_depth: int) -> dict[str, Any] | None:
    cleaned = {
        str(k): item
        for k, raw in mapping.items()
        if (item := _clean_prompt_value(raw, depth=next_depth)) is not None
    }
    return cleaned or None


def _clean_prompt_value(value: Any, *, depth: int = 0) -> Any:
    if depth > 8 or value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        stripped = value.strip()
        return stripped if stripped else None
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, list):
        return _clean_prompt_list(value, depth + 1)
    if isinstance(value, dict):
        return _clean_prompt_dict(value, depth + 1)
    return None


def _extract_section_dict(
    section: Any,
    prefix: str,
    skip_keys: frozenset[str],
    extracted: dict[str, Any],
) -> None:
    if not isinstance(section, dict):
        return
    for key, raw in section.items():
        if key in skip_keys:
            continue
        cleaned = _clean_prompt_value(raw)
        if cleaned is not None:
            extracted[f"{prefix}.{key}"] = cleaned


def _extract_schedule_scope(scope: Any, buckets: dict[str, list[Any]]) -> None:
    if not isinstance(scope, dict):
        return
    instr = _clean_prompt_value(scope.get("instructions"))
    if isinstance(instr, str):
        buckets["instructions"].append(instr)
    rest = _clean_prompt_value({k: v for k, v in scope.items() if k != "instructions"})
    if isinstance(rest, dict):
        buckets["scopes"].append(rest)


def _extract_schedule_entry(sched: dict[str, Any], buckets: dict[str, list[Any]]) -> None:
    label = _clean_prompt_value(sched.get("label"))
    if isinstance(label, str):
        buckets["labels"].append(label)
    _extract_schedule_scope(sched.get("scope"), buckets)
    skip = _SCHEDULE_META_KEYS | {"label", "scope"}
    extra_fields = _clean_prompt_value({k: v for k, v in sched.items() if k not in skip})
    if isinstance(extra_fields, dict):
        buckets["extra"].append(extra_fields)


def _extract_schedules(schedules: Any, extracted: dict[str, Any]) -> None:
    if not isinstance(schedules, list):
        return
    buckets: dict[str, list[Any]] = {"labels": [], "instructions": [], "scopes": [], "extra": []}
    for sched in schedules:
        if isinstance(sched, dict):
            _extract_schedule_entry(sched, buckets)
    for bucket_name, target_key in _SCHEDULE_BUCKET_KEYS:
        if buckets[bucket_name]:
            extracted[target_key] = buckets[bucket_name]


def _extract_inbox(inbox: Any, extracted: dict[str, Any]) -> None:
    if not isinstance(inbox, dict):
        return
    for key, raw in inbox.items():
        if key in _INBOX_META_KEYS:
            continue
        if key == "thread" and isinstance(raw, dict):
            _extract_section_dict(raw, "inbox.thread", _THREAD_META_KEYS, extracted)
            continue
        cleaned = _clean_prompt_value(raw)
        if cleaned is not None:
            extracted[f"inbox.{key}"] = cleaned


def _extract_top_level_extras(mutation_fields: dict[str, Any], extracted: dict[str, Any]) -> None:
    for key, raw in mutation_fields.items():
        if key in extracted or key in _HANDLED_SECTIONS:
            continue
        cleaned = _clean_prompt_value(raw)
        if cleaned is not None:
            extracted[key] = cleaned


def extract_prompt_shaping_fields(mutation_fields: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(mutation_fields, dict):
        return {}
    extracted: dict[str, Any] = {}
    empty_skip: frozenset[str] = frozenset()
    for name in _DIRECT_SECTIONS:
        _extract_section_dict(mutation_fields.get(name), name, empty_skip, extracted)
    _extract_schedules(mutation_fields.get("schedules"), extracted)
    _extract_inbox(mutation_fields.get("inbox"), extracted)
    for name, skip_keys in _FILTERED_SECTIONS:
        _extract_section_dict(mutation_fields.get(name), name, skip_keys, extracted)
    feedback = _clean_prompt_value(mutation_fields.get("feedback_rules"))
    if feedback is not None:
        extracted["feedback_rules"] = feedback
    _extract_top_level_extras(mutation_fields, extracted)
    return extracted


__all__ = [
    "_INBOX_META_KEYS",
    "_ONBOARDING_META_KEYS",
    "_SCHEDULE_META_KEYS",
    "_THREAD_META_KEYS",
    "_USER_META_KEYS",
    "_clean_prompt_value",
    "extract_prompt_shaping_fields",
]
