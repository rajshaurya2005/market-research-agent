from __future__ import annotations

import os
from collections.abc import Sequence
from typing import Any

from strands.models import Model, ModelRouter
from strands_harness import create_harness

from market_agent.dispatcher.config import (
    DEFAULT_MAX_OUTPUT_TOKENS,
    DEFAULT_MODEL,
    DEFAULT_THINKING_LEVEL,
    UNIVERSAL_OPERATING_RULES,
    ExecutionBudgetHook,
    resolve_dispatcher_attr,
)
from market_agent.research.model_factory import build_model, parse_model_spec
from market_agent.tools import ALL_AGENT_TOOLS


def _build_model_config(
    model_spec: Model | ModelRouter | str | None = None,
    thinking_level: str = DEFAULT_THINKING_LEVEL,
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
) -> tuple[Any, str]:
    if isinstance(model_spec, (Model, ModelRouter)):
        return model_spec, "auto"
    raw = (model_spec or os.getenv("MARKET_AGENT_MODEL", DEFAULT_MODEL)).strip() or DEFAULT_MODEL
    provider, _ = parse_model_spec(raw)
    builder = resolve_dispatcher_attr("build_model", build_model)
    kwargs: dict[str, Any] = {
        "thinking_level": thinking_level,
        "max_output_tokens": max_output_tokens,
    }
    if provider == "google":
        gemini_cls = resolve_dispatcher_attr("GeminiModel", None)
        if gemini_cls is not None:
            kwargs["model_cls"] = gemini_cls
    return builder(raw, **kwargs), "auto"


def _tool_name(tool_obj: Any) -> str:
    return str(getattr(tool_obj, "tool_name", "") or getattr(tool_obj, "__name__", "")).strip()


def _expected_tool_names() -> set[str]:
    tools = resolve_dispatcher_attr("ALL_AGENT_TOOLS", ALL_AGENT_TOOLS)
    return {name for tool_obj in tools if (name := _tool_name(tool_obj))}


def _resolve_selected_tools(tools_override: Sequence[str] | None) -> tuple[list[Any], set[str]]:
    all_tools = list(resolve_dispatcher_attr("ALL_AGENT_TOOLS", ALL_AGENT_TOOLS))
    by_name = {name: tool_obj for tool_obj in all_tools if (name := _tool_name(tool_obj))}
    if tools_override is None:
        return all_tools, set(by_name)
    if isinstance(tools_override, str):
        raise ValueError("tools_override must be a sequence of tool names, not a string.")

    selected: list[Any] = []
    seen: set[str] = set()
    unknown: list[str] = []
    for raw_name in tools_override:
        name = str(raw_name).strip()
        if name not in by_name:
            unknown.append(name)
        elif name not in seen:
            seen.add(name)
            selected.append(by_name[name])
    if unknown:
        raise ValueError(f"Unknown tool(s) in tools_override: {sorted(set(unknown))}")
    return selected, seen


def _verify_tool_registry(agent: Any, expected_names: set[str]) -> None:
    actual_tools = getattr(agent, "tool_names", None)
    if not isinstance(actual_tools, (list, tuple, set, frozenset)):
        return
    actual_set = set(actual_tools)
    if actual_set != expected_names or len(actual_tools) != len(expected_names):
        raise RuntimeError(
            f"Harness tool registry mismatch: expected {sorted(expected_names)}, got {sorted(actual_set)}."
        )


def build_agent(
    session_id: str | None = None,
    *,
    use_session: bool = False,
    budget_hook: ExecutionBudgetHook | None = None,
    tools_override: Sequence[str] | None = None,
    instructions_override: str | None = None,
    model_spec: Model | ModelRouter | str | None = None,
    thinking_level: str = DEFAULT_THINKING_LEVEL,
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
):
    model_arg, effort_arg = _build_model_config(
        model_spec=model_spec,
        thinking_level=thinking_level,
        max_output_tokens=max_output_tokens,
    )
    hook = budget_hook if budget_hook is not None else ExecutionBudgetHook()
    session_arg: bool | dict[str, str] = (
        {"id": session_id} if session_id else True
    ) if use_session else False

    tools, expected_names = _resolve_selected_tools(tools_override)
    instructions = instructions_override if instructions_override is not None else UNIVERSAL_OPERATING_RULES
    harness_factory = resolve_dispatcher_attr("create_harness", create_harness)
    agent = harness_factory(
        model=model_arg,
        effort=effort_arg,
        instructions=instructions,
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
    _verify_tool_registry(agent, expected_names)
    return agent


__all__ = [
    "_build_model_config",
    "_expected_tool_names",
    "_resolve_selected_tools",
    "build_agent",
]
