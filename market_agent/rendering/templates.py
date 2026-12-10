from __future__ import annotations

from market_agent.rendering.command_replies import render_command_reply
from market_agent.rendering.formatters import (
    _coerce_retry_minutes,
    _format_schedule_bullet,
    _resolve_timezone,
    _summarize_watchlist,
)
from market_agent.rendering.sanitizer import sanitize_subject
from market_agent.rendering.structured import render_structured_email
from market_agent.rendering.styles import _resolve_agent_name
from market_agent.schemas import (
    OutboundEmailContent,
    OutboundMetricRow,
    OutboundSection,
)


def render_onboarding_email(
    agent_name: str,
    user_timezone: str,
) -> tuple[str, str, str]:
    resolved_agent = _resolve_agent_name(agent_name)
    tz = _resolve_timezone(user_timezone)
    subject_hint = sanitize_subject(f"Welcome to {resolved_agent}")
    content = OutboundEmailContent(
        title=f"Welcome to {resolved_agent}",
        subtitle=f"Default timezone: {tz}",
        summary=(
            "Your personal financial research agent is ready. All updates and replies stay "
            "inside this single email thread so you can manage watchlists, ask research "
            "questions, and adjust schedules simply by replying."
        ),
        sections=[
            OutboundSection(
                heading="Reply With Your Preferences",
                bullets=[
                    "Agent name: let me know what name you would like me to use.",
                    "Watchlist: share tickers, crypto assets, spot metals, or news topics to track (or ask for suggestions).",
                    "Strategy: describe your investing or trading style (e.g., intraday, swing, long-term) and risk tolerance.",
                    f"Timezone & timers: confirm your timezone (currently {tz}) and any recurring or one-shot schedules you want.",
                    "Format: note any length, tone, or briefing section preferences.",
                ],
            ),
            OutboundSection(
                heading="Quick Reply Commands",
                bullets=[
                    "PAUSE / STOP / UNSUBSCRIBE - pause automated scheduled updates.",
                    "RESUME / START - resume automated scheduled updates.",
                    "STATUS - view your profile status, watchlist, and schedule count.",
                    "SCHEDULES - list all configured recurring and one-shot timers.",
                    "HELP - show available quick commands anytime.",
                ],
            ),
        ],
    )
    html_body, plain_text = render_structured_email(
        content,
        allowed_urls=set(),
        agent_name=resolved_agent,
    )
    return subject_hint, html_body, plain_text


def render_cooldown_email(
    agent_name: str,
    retry_after_minutes: int,
) -> tuple[str, str, str]:
    resolved_agent = _resolve_agent_name(agent_name)
    minutes = _coerce_retry_minutes(retry_after_minutes)
    unit = "minute" if minutes == 1 else "minutes"
    subject_hint = sanitize_subject(f"{resolved_agent} - Temporary Cooldown Notice")
    content = OutboundEmailContent(
        title="Temporary Rate Limit Cooldown",
        subtitle=f"Please wait {minutes} {unit} before sending another request",
        summary=(
            "Your account temporarily reached its recent request limit. To protect "
            "reliability, new research runs are briefly paused until the cooldown window clears."
        ),
        metrics=[
            OutboundMetricRow(label="Retry After", value=f"{minutes} {unit}"),
            OutboundMetricRow(label="Status", value="Cooldown Active"),
        ],
        sections=[
            OutboundSection(
                heading="What Happens Next",
                bullets=[
                    f"Wait at least {minutes} {unit} before sending another research request.",
                    "Automated schedules will resume normally once the cooldown window ends.",
                    "You can still reply with PAUSE, RESUME, STATUS, SCHEDULES, or HELP.",
                ],
            )
        ],
    )
    html_body, plain_text = render_structured_email(
        content,
        allowed_urls=set(),
        agent_name=resolved_agent,
    )
    return subject_hint, html_body, plain_text


__all__ = [
    "_format_schedule_bullet",
    "_summarize_watchlist",
    "render_command_reply",
    "render_cooldown_email",
    "render_onboarding_email",
]
