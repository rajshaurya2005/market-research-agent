from __future__ import annotations

from typing import Any

from pydantic import ValidationError
from strands import tool

from market_agent.config_store import load_profile
from market_agent.db import (
    get_current_user_id,
    normalize_user_id,
    use_user_context,
)
from market_agent.email_renderer import (
    DEFAULT_AGENT_NAME,
    render_structured_email,
    sanitize_subject,
    validate_rendered_html,
)
from market_agent.jev_guard import (
    contains_sensitive_leak,
    extract_evidence_urls,
    get_evidence,
    screen_outbound_email,
)
from market_agent.schemas import OutboundEmailContent
from market_agent.tools.context import (
    _format_validation_error,
    _sanitize_error,
    get_scheduled_for,
    is_dry_run,
    resolve_tool_attr,
)
from market_agent.tools.mail_delivery import (
    _dispatch_validated_email,
    _resolve_recipient_and_thread,
)


def _resolve_mail_context(
    uid: str,
    profile: dict[str, Any],
    subject_candidates: tuple[str, ...],
    *,
    use_thread: bool,
) -> tuple[str, str, str, str, dict[str, str], dict[str, Any] | None]:
    agent_name = ((profile.get("agent") or {}).get("name") or "").strip() or DEFAULT_AGENT_NAME
    subject_candidate = DEFAULT_AGENT_NAME
    for raw in (*subject_candidates, agent_name):
        cleaned = sanitize_subject(raw)
        if cleaned:
            subject_candidate = cleaned
            break
    recipient, reply_to, resolved_subject, thread_headers = _resolve_recipient_and_thread(
        uid,
        profile,
        subject_candidate,
        use_thread=use_thread,
    )
    if not recipient:
        return (
            agent_name,
            recipient,
            reply_to,
            resolved_subject,
            thread_headers,
            {
                "status": "error",
                "error": "No recipient email configured (set user.email in profile or EMAIL_TO for default user).",
            },
        )
    return agent_name, recipient, reply_to, resolved_subject, thread_headers, None


def _validate_deterministic_mail(
    resolved_subject: str,
    html_body: str,
    plain_text: str,
) -> dict[str, Any] | None:
    html_violations = resolve_tool_attr("validate_rendered_html", validate_rendered_html)(
        html_body,
        allowed_urls=set(),
    )
    if html_violations:
        return {
            "status": "blocked",
            "reason": "Rendered HTML failed safety validation.",
            "violations": html_violations,
        }
    leak_fn = resolve_tool_attr("contains_sensitive_leak", contains_sensitive_leak)
    if leak_fn(f"{resolved_subject}\n{html_body}\n{plain_text}"):
        return {
            "status": "blocked",
            "reason": "Outbound email blocked due to sensitive data detection.",
            "violations": ["sensitive_leak"],
        }
    return None


def send_deterministic_email(
    user_id: str,
    subject_hint: str,
    html_body: str,
    plain_text: str,
    *,
    idempotency_key: str | None = None,
    dry_run: bool = False,
    count_rate_limit: bool = True,
    use_thread: bool = True,
) -> dict[str, Any]:
    uid = normalize_user_id(user_id)
    with use_user_context(uid):
        profile = resolve_tool_attr("load_profile", load_profile)(user_id=uid)
        _, recipient, reply_to, resolved_subject, thread_headers, err = _resolve_mail_context(
            uid,
            profile,
            (subject_hint,),
            use_thread=use_thread,
        )
        if err is not None:
            return err
        safe_plain = plain_text or ""
        blocked = _validate_deterministic_mail(resolved_subject, html_body, safe_plain)
        if blocked is not None:
            return blocked
        dispatch_fn = resolve_tool_attr("_dispatch_validated_email", _dispatch_validated_email)
        return dispatch_fn(
            uid=uid,
            recipient=recipient,
            resolved_reply_to=reply_to,
            resolved_subject=resolved_subject,
            html_body=html_body,
            plain_text=safe_plain,
            thread_headers=thread_headers,
            idempotency_key=idempotency_key,
            use_thread=use_thread,
            effective_dry_run=bool(dry_run) or is_dry_run(),
            count_rate_limit=bool(count_rate_limit),
        )


def _render_and_screen_email(
    content: OutboundEmailContent,
    *,
    agent_name: str,
    resolved_subject: str,
) -> tuple[str | None, str | None, dict[str, Any] | None]:
    evidence = resolve_tool_attr("get_evidence", get_evidence)()
    allowed_urls = resolve_tool_attr("extract_evidence_urls", extract_evidence_urls)(evidence)
    render_fn = resolve_tool_attr("render_structured_email", render_structured_email)
    try:
        html_body, plain_text = render_fn(content, allowed_urls=allowed_urls, agent_name=agent_name)
    except (ValueError, TypeError) as exc:
        tag = "ungrounded_external_links" if "Unverified outbound URL" in str(exc) else "html_safety_violation"
        return None, None, {"status": "blocked", "reason": _sanitize_error(exc), "violations": [tag]}
    html_violations = resolve_tool_attr("validate_rendered_html", validate_rendered_html)(
        html_body,
        allowed_urls=allowed_urls,
    )
    if html_violations:
        return None, None, {
            "status": "blocked",
            "reason": "Rendered HTML failed safety validation.",
            "violations": html_violations,
        }
    decision = resolve_tool_attr("screen_outbound_email", screen_outbound_email)(
        resolved_subject,
        html_body,
        evidence,
    )
    if decision.action != "allow":
        return None, None, {
            "status": "blocked",
            "reason": decision.reason,
            "violations": decision.violations,
            "scores": decision.scores,
            "error": _sanitize_error(decision.error) if decision.error else None,
            "instruction": (
                "Regenerate the email fixing the reported violations using only verified tool evidence "
                "and call send_email again."
            ),
        }
    return html_body, plain_text, None


def _resolve_send_idempotency_key(uid: str, idempotency_key: str | None) -> str | None:
    scheduled_slot = get_scheduled_for()
    if not scheduled_slot:
        return idempotency_key
    if scheduled_slot.startswith("schedule/"):
        return scheduled_slot[:256]
    return f"schedule/{uid}/{scheduled_slot}"[:256]


def _execute_send_email(
    raw_content: dict[str, Any],
    *,
    subject: str,
    idempotency_key: str | None,
    use_thread: bool,
) -> dict[str, Any]:
    try:
        content = OutboundEmailContent.model_validate(raw_content)
    except ValidationError as exc:
        return {"status": "error", "error": _format_validation_error(exc)}
    uid = resolve_tool_attr("get_current_user_id", get_current_user_id)()
    profile = resolve_tool_attr("load_profile", load_profile)()
    agent_name, recipient, reply_to, resolved_subject, thread_headers, err = _resolve_mail_context(
        uid,
        profile,
        (subject, content.title),
        use_thread=use_thread,
    )
    if err is not None:
        return err
    html_body, plain_text, blocked = _render_and_screen_email(
        content,
        agent_name=agent_name,
        resolved_subject=resolved_subject,
    )
    if blocked is not None or html_body is None:
        return blocked or {"status": "blocked", "reason": "Email blocked."}
    dispatch_fn = resolve_tool_attr("_dispatch_validated_email", _dispatch_validated_email)
    return dispatch_fn(
        uid=uid,
        recipient=recipient,
        resolved_reply_to=reply_to,
        resolved_subject=resolved_subject,
        html_body=html_body,
        plain_text=plain_text or "",
        thread_headers=thread_headers,
        idempotency_key=_resolve_send_idempotency_key(uid, idempotency_key),
        use_thread=use_thread,
        effective_dry_run=is_dry_run(),
        count_rate_limit=True,
    )


@tool
def send_email(
    title: str,
    summary: str = "",
    subtitle: str = "",
    metrics: list[dict[str, Any]] | None = None,
    sections: list[dict[str, Any]] | None = None,
    links: list[dict[str, Any]] | None = None,
    subject: str = "",
    idempotency_key: str | None = None,
    use_thread: bool = True,
) -> dict[str, Any]:
    """Render and send a structured email to the active user via Resend.

    The recipient and Reply-To are strictly locked to the active user's SQLite profile.
    When `use_thread=True` (default), keeps every email in one continuous thread using the
    canonical thread subject (`Re: <root subject>`) and `In-Reply-To`/`References` headers.

    Args:
        title: Main email heading (required, 1..160 chars).
        summary: Optional executive summary paragraph (max 1500 chars).
        subtitle: Optional subtitle line (e.g. local date/timestamp, max 200 chars).
        metrics: Optional list of metric rows, each {"label": str, "value": str, "change": str (optional)}.
        sections: Optional list of sections, each {"heading": str, "bullets": list[str], "note": str (optional)}.
        links: Optional list of verified source links, each {"title": str, "url": str} (must appear in tool evidence).
        subject: Optional email subject line (defaults to `title`; reused as root subject for the first thread email).
        idempotency_key: Optional Resend idempotency key (max 256 chars) to prevent duplicate sends.
        use_thread: If True (default), thread this email onto the existing conversation chain.
    """
    return _execute_send_email(
        {
            "title": title,
            "subtitle": subtitle or "",
            "summary": summary or "",
            "metrics": metrics or [],
            "sections": sections or [],
            "links": links or [],
        },
        subject=subject,
        idempotency_key=idempotency_key,
        use_thread=use_thread,
    )
