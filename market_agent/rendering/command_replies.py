from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from market_agent.rendering.formatters import (
    _build_strategy_section,
    _format_schedule_bullet,
    _resolve_timezone,
    _schedule_overflow_note,
    _summarize_watchlist,
)
from market_agent.rendering.sanitizer import sanitize_subject
from market_agent.rendering.structured import render_structured_email
from market_agent.rendering.styles import _resolve_agent_name, _truncate
from market_agent.schemas import (
    OutboundEmailContent,
    OutboundMetricRow,
    OutboundSection,
)


@dataclass(frozen=True)
class _CommandContext:
    cmd: str
    resolved_agent: str
    tz: str
    onboarding_done: bool
    paused_flag: bool
    safe_profile: dict[str, Any]
    safe_schedules: list[dict[str, Any]]
    enabled_schedules: list[dict[str, Any]]


def _extract_dict_field(
    profile: dict[str, Any],
    section: str,
    key: str,
    default: Any = "",
) -> Any:
    block = profile.get(section)
    return block.get(key, default) if isinstance(block, dict) else default


def _filter_schedule_dicts(schedules: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    if not schedules:
        return []
    return [item for item in schedules if isinstance(item, dict)]


def _build_command_context(
    command: str,
    profile: dict[str, Any],
    schedules: list[dict[str, Any]],
) -> _CommandContext:
    safe_profile = profile if isinstance(profile, dict) else {}
    safe_schedules = _filter_schedule_dicts(schedules)
    raw_agent_name = _extract_dict_field(safe_profile, "agent", "name", "")
    raw_tz = _extract_dict_field(safe_profile, "user", "timezone", "")
    onboarding_done = bool(_extract_dict_field(safe_profile, "onboarding", "completed", False))
    return _CommandContext(
        cmd=(command or "").strip().upper(),
        resolved_agent=_resolve_agent_name(raw_agent_name),
        tz=_resolve_timezone(raw_tz),
        onboarding_done=onboarding_done,
        paused_flag=bool(safe_profile.get("paused", False)),
        safe_profile=safe_profile,
        safe_schedules=safe_schedules,
        enabled_schedules=[s for s in safe_schedules if s.get("enabled", True)],
    )


def _build_pause_reply(ctx: _CommandContext) -> tuple[str, OutboundEmailContent]:
    subject_hint = sanitize_subject(f"{ctx.resolved_agent} - Updates Paused")
    content = OutboundEmailContent(
        title="Scheduled Updates Paused",
        subtitle=f"Command acknowledged: {ctx.cmd}",
        summary=(
            "Automated scheduled updates are now paused. You will not receive "
            "scheduled briefings until you reply RESUME."
        ),
        metrics=[
            OutboundMetricRow(label="Delivery Status", value="Paused"),
            OutboundMetricRow(
                label="Configured Schedules",
                value=f"{len(ctx.enabled_schedules)} active / {len(ctx.safe_schedules)} total",
            ),
            OutboundMetricRow(label="Timezone", value=ctx.tz),
        ],
        sections=[
            OutboundSection(
                heading="Next Steps",
                bullets=[
                    "Reply RESUME or START anytime to turn automated briefings back on.",
                    "Reply STATUS or SCHEDULES to inspect your saved configuration.",
                    "Reply with any research question for an immediate on-demand briefing.",
                ],
            )
        ],
    )
    return subject_hint, content


def _build_resume_reply(ctx: _CommandContext) -> tuple[str, OutboundEmailContent]:
    subject_hint = sanitize_subject(f"{ctx.resolved_agent} - Updates Resumed")
    sched_bullets = [_format_schedule_bullet(s) for s in ctx.enabled_schedules[:15]]
    overflow_note = _schedule_overflow_note(
        len(ctx.enabled_schedules),
        overflow_label="active schedule(s)",
        empty_message=(
            "No active schedules are configured yet. Reply with a desired cadence to create one."
        ),
    )
    content = OutboundEmailContent(
        title="Scheduled Updates Resumed",
        subtitle=f"Command acknowledged: {ctx.cmd}",
        summary="Automated scheduled updates are active again according to your saved timers.",
        metrics=[
            OutboundMetricRow(label="Delivery Status", value="Active"),
            OutboundMetricRow(
                label="Active Schedules",
                value=f"{len(ctx.enabled_schedules)} of {len(ctx.safe_schedules)}",
            ),
            OutboundMetricRow(label="Timezone", value=ctx.tz),
        ],
        sections=[
            OutboundSection(
                heading="Active Schedules",
                bullets=sched_bullets,
                note=overflow_note,
            )
        ],
    )
    return subject_hint, content


def _build_status_reply(ctx: _CommandContext) -> tuple[str, OutboundEmailContent]:
    subject_hint = sanitize_subject(f"{ctx.resolved_agent} - Account Status")
    watchlist_bullets = _summarize_watchlist(ctx.safe_profile)
    sections: list[OutboundSection] = [
        OutboundSection(
            heading="Tracked Watchlist",
            bullets=watchlist_bullets,
            note="" if watchlist_bullets else "No watchlist items configured yet.",
        )
    ]
    strategy_section = _build_strategy_section(ctx.safe_profile)
    if strategy_section is not None:
        sections.append(strategy_section)

    effective_paused = ctx.paused_flag or (bool(ctx.safe_schedules) and not ctx.enabled_schedules)
    content = OutboundEmailContent(
        title="Account Status",
        subtitle=f"Timezone: {ctx.tz}",
        summary="Current configuration summary for your personal financial research agent.",
        metrics=[
            OutboundMetricRow(label="Agent", value=_truncate(ctx.resolved_agent, 80)),
            OutboundMetricRow(
                label="Delivery Status",
                value="Paused" if effective_paused else "Active",
            ),
            OutboundMetricRow(
                label="Onboarding",
                value="Completed" if ctx.onboarding_done else "Pending",
            ),
            OutboundMetricRow(
                label="Schedules",
                value=f"{len(ctx.enabled_schedules)} active / {len(ctx.safe_schedules)} total",
            ),
            OutboundMetricRow(label="Timezone", value=ctx.tz),
        ],
        sections=sections,
    )
    return subject_hint, content


def _build_schedules_reply(ctx: _CommandContext) -> tuple[str, OutboundEmailContent]:
    subject_hint = sanitize_subject(f"{ctx.resolved_agent} - Configured Schedules")
    disabled_count = len(ctx.safe_schedules) - len(ctx.enabled_schedules)
    sched_bullets = [_format_schedule_bullet(s) for s in ctx.safe_schedules[:15]]
    overflow_note = _schedule_overflow_note(
        len(ctx.safe_schedules),
        overflow_label="schedule(s)",
        empty_message=(
            "No schedules are currently configured. Reply with a cadence "
            "(e.g., daily at 09:00 or every 4 hours) to add one."
        ),
    )
    content = OutboundEmailContent(
        title="Configured Schedules",
        subtitle=f"Timezone: {ctx.tz}",
        summary=(
            f"You have {len(ctx.safe_schedules)} configured schedule(s): "
            f"{len(ctx.enabled_schedules)} active and {disabled_count} paused."
        ),
        metrics=[
            OutboundMetricRow(label="Total Schedules", value=str(len(ctx.safe_schedules))),
            OutboundMetricRow(label="Active", value=str(len(ctx.enabled_schedules))),
            OutboundMetricRow(label="Paused", value=str(disabled_count)),
            OutboundMetricRow(label="Timezone", value=ctx.tz),
        ],
        sections=[
            OutboundSection(
                heading="Schedule List",
                bullets=sched_bullets,
                note=overflow_note,
            )
        ],
    )
    return subject_hint, content


def _build_help_reply(ctx: _CommandContext) -> tuple[str, OutboundEmailContent]:
    subject_hint = sanitize_subject(f"{ctx.resolved_agent} - Command Help")
    subtitle = (
        "Supported quick reply commands"
        if ctx.cmd in {"", "HELP"}
        else _truncate(f"Unrecognized command '{ctx.cmd}' - supported quick commands below", 190)
    )
    content = OutboundEmailContent(
        title="Available Quick Commands",
        subtitle=subtitle,
        summary=(
            "Reply with any single command below for an instant response without waiting "
            "for a full research run."
        ),
        sections=[
            OutboundSection(
                heading="Quick Commands",
                bullets=[
                    "PAUSE / STOP / UNSUBSCRIBE - pause automated scheduled updates.",
                    "RESUME / START - resume automated scheduled updates.",
                    "STATUS - view agent status, timezone, watchlist, and strategy summary.",
                    "SCHEDULES - list all configured recurring and one-shot timers.",
                    "HELP - display this command reference.",
                ],
            ),
            OutboundSection(
                heading="Research & Profile Updates",
                bullets=[
                    "Reply with any market question, ticker, or topic for live research.",
                    "Reply with watchlist, timezone, or schedule edits to update your profile.",
                ],
            ),
        ],
    )
    return subject_hint, content


_COMMAND_HANDLERS: dict[str, Callable[[_CommandContext], tuple[str, OutboundEmailContent]]] = {
    "PAUSE": _build_pause_reply,
    "STOP": _build_pause_reply,
    "UNSUBSCRIBE": _build_pause_reply,
    "RESUME": _build_resume_reply,
    "START": _build_resume_reply,
    "STATUS": _build_status_reply,
    "SCHEDULES": _build_schedules_reply,
    "HELP": _build_help_reply,
}


def render_command_reply(
    command: str,
    profile: dict[str, Any],
    schedules: list[dict[str, Any]],
) -> tuple[str, str, str]:
    ctx = _build_command_context(command, profile, schedules)
    handler = _COMMAND_HANDLERS.get(ctx.cmd, _build_help_reply)
    subject_hint, content = handler(ctx)
    html_body, plain_text = render_structured_email(
        content,
        allowed_urls=set(),
        agent_name=ctx.resolved_agent,
    )
    return subject_hint, html_body, plain_text


__all__ = [
    "render_command_reply",
]
