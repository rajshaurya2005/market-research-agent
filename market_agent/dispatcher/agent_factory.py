from __future__ import annotations

import os
from typing import Any

from strands.models.gemini import GeminiModel
from strands_harness import create_harness

from market_agent.dispatcher.config import (
    DEFAULT_MAX_OUTPUT_TOKENS,
    DEFAULT_MODEL,
    DEFAULT_THINKING_LEVEL,
    UNIVERSAL_OPERATING_RULES,
    ExecutionBudgetHook,
    resolve_dispatcher_attr,
)
from market_agent.tools import ALL_AGENT_TOOLS


def _build_model_config(model_spec: str | None = None) -> tuple[Any, str]:
    raw = (model_spec or os.getenv("MARKET_AGENT_MODEL", DEFAULT_MODEL)).strip() or DEFAULT_MODEL
    if raw.startswith("google/") or ("/" not in raw and raw.lower().startswith("gemini")):
        model_id = raw.split("/", 1)[1] if "/" in raw else raw
        gemini_cls = resolve_dispatcher_attr("GeminiModel", GeminiModel)
        model_obj = gemini_cls(
            model_id=model_id,
            params={
                "max_output_tokens": DEFAULT_MAX_OUTPUT_TOKENS,
                "thinking_config": {"thinking_level": DEFAULT_THINKING_LEVEL},
            },
        )
        return model_obj, "auto"
    return raw, DEFAULT_THINKING_LEVEL


def _expected_tool_names() -> set[str]:
    tools = resolve_dispatcher_attr("ALL_AGENT_TOOLS", ALL_AGENT_TOOLS)
    names: set[str] = set()
    for tool_obj in tools:
        name = str(getattr(tool_obj, "tool_name", "") or getattr(tool_obj, "__name__", "")).strip()
        if name:
            names.add(name)
    return names


def _verify_tool_registry(agent: Any, expected_count: int) -> None:
    actual_tools = getattr(agent, "tool_names", None)
    if not isinstance(actual_tools, (list, tuple, set, frozenset)):
        return
    expected = _expected_tool_names()
    actual_set = set(actual_tools)
    if actual_set != expected or len(actual_tools) != expected_count:
        raise RuntimeError(
            f"Harness tool registry mismatch: expected {sorted(expected)}, got {sorted(actual_set)}."
        )


def build_agent(
    session_id: str | None = None,
    *,
    use_session: bool = False,
    budget_hook: ExecutionBudgetHook | None = None,
):
    model_arg, effort_arg = _build_model_config()
    hook = budget_hook if budget_hook is not None else ExecutionBudgetHook()
    session_arg: bool | dict[str, str] = (
        {"id": session_id} if session_id else True
    ) if use_session else False

    tools = list(resolve_dispatcher_attr("ALL_AGENT_TOOLS", ALL_AGENT_TOOLS))
    harness_factory = resolve_dispatcher_attr("create_harness", create_harness)
    agent = harness_factory(
        model=model_arg,
        effort=effort_arg,
        instructions=UNIVERSAL_OPERATING_RULES,
        tools=tools,
        builtin_tools=[],
        builtin_plugins=[],
        background_tasks=False,
        caching=False,
        context_manager=False,
        memory=False,
        skills=False,
        session=session_arg,
        hooks=[hook],
    )
    _verify_tool_registry(agent, len(tools))
    return agent


__all__ = [
    "_build_model_config",
    "_expected_tool_names",
    "build_agent",
]
