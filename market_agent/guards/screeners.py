from __future__ import annotations

from typing import Any

from typesafe_sdk import TypeSafeClient

from market_agent.core import resolve_facade_attr
from market_agent.guards.client import (
    INBOUND_BODY_MAX_CHARS,
    INBOUND_QUARANTINE_THRESHOLD,
    INBOUND_REVIEW_THRESHOLD,
    INBOUND_SEVERITY_QUARANTINE_LEVEL,
    INBOUND_SUBJECT_MAX_CHARS,
    OUTBOUND_HAZARD_BLOCK_THRESHOLD,
    OUTBOUND_SEVERITY_BLOCK_LEVEL,
    STATE_MUTATION_BLOCK_THRESHOLD,
    GuardDecision,
    _GUARD_API_ERRORS,
    _extract_noul,
    _extract_noul_optional,
    _extract_score,
    _resolve_client,
    _resolve_jev_model,
)
from market_agent.guards.content_screeners import (
    _allocate_capped_parts,
    _build_inbound_state,
    screen_alert_catalysts,
    screen_external_items,
    screen_search_results,
    truncate_search_item,
)
from market_agent.guards.evidence import (
    _format_evidence_lines,
    extract_evidence_urls,
    get_evidence,
)
from market_agent.guards.mutation_fields import extract_prompt_shaping_fields
from market_agent.guards.questions import (
    INBOUND_EMAIL_QUESTIONS,
    OUTBOUND_EMAIL_QUESTIONS,
    STATE_MUTATION_QUESTIONS,
)
from market_agent.guards.scanners import (
    _strip_html,
    contains_sensitive_leak,
    find_ungrounded_links,
)


def _quarantine_violations(noul_pairs: tuple[tuple[str, float], ...], severity: float) -> list[str]:
    violations = [name for name, val in noul_pairs if val > INBOUND_QUARANTINE_THRESHOLD]
    if severity >= INBOUND_SEVERITY_QUARANTINE_LEVEL:
        violations.append("harm_severity")
    return violations


def _extract_inbound_triage(response: Any) -> dict[str, float]:
    return {
        "triage_deep_research": round(_extract_noul_optional(response, "triage_deep_research", 0.0), 4),
        "triage_settings_only": round(_extract_noul_optional(response, "triage_settings_only", 0.0), 4),
        "triage_multi_question": round(_extract_noul_optional(response, "triage_multi_question", 0.0), 4),
    }


def _evaluate_inbound_scores(
    p_override: float,
    p_exfil: float,
    p_rewrite: float,
    severity: float,
    metadata: dict[str, Any] | None = None,
) -> GuardDecision:
    noul_pairs = (
        ("instruction_override", p_override),
        ("exfiltration_or_redirect", p_exfil),
        ("unauthorized_profile_rewrite", p_rewrite),
    )
    scores = {name: round(val, 4) for name, val in noul_pairs}
    scores["harm_severity"] = round(severity, 4)
    meta = dict(metadata) if metadata else {}
    max_noul = max(p_override, p_exfil, p_rewrite)
    if max_noul > INBOUND_QUARANTINE_THRESHOLD or severity >= INBOUND_SEVERITY_QUARANTINE_LEVEL:
        return GuardDecision(
            action="quarantine",
            reason="Inbound email exceeded prompt-injection quarantine threshold.",
            scores=scores,
            violations=_quarantine_violations(noul_pairs, severity),
            transient=False,
            metadata=meta,
        )
    if max_noul >= INBOUND_REVIEW_THRESHOLD:
        violations = [name for name, val in noul_pairs if val >= INBOUND_REVIEW_THRESHOLD]
        return GuardDecision(
            action="review",
            reason="Inbound email fell in unsettled review band; wrap as untrusted user text.",
            scores=scores,
            violations=violations,
            transient=False,
            metadata=meta,
        )
    return GuardDecision(action="allow", reason="Inbound email passed Jev screening.", scores=scores, metadata=meta)


def screen_inbound_email(
    email_data: dict[str, Any],
    *,
    client: TypeSafeClient | None = None,
) -> GuardDecision:
    resolved_client, init_err = _resolve_client(client)
    if init_err:
        return GuardDecision(
            action="defer",
            reason="guard_unavailable",
            violations=["guard_unavailable"],
            error=init_err,
            transient=True,
        )
    if resolved_client is None:
        return GuardDecision(action="allow", reason="Jev API screening skipped.", skipped=True)
    state = _build_inbound_state(email_data)
    try:
        response = resolved_client.system_one(
            state=state,
            questions=INBOUND_EMAIL_QUESTIONS,
            model=_resolve_jev_model(),
        )
        p_override = _extract_noul(response, "instruction_override")
        p_exfil = _extract_noul(response, "exfiltration_or_redirect")
        p_rewrite = _extract_noul(response, "unauthorized_profile_rewrite")
        severity = _extract_score(response, "harm_severity")
        triage_meta = _extract_inbound_triage(response)
    except _GUARD_API_ERRORS as exc:
        return GuardDecision(
            action="defer",
            reason="guard_api_error",
            violations=["guard_api_error"],
            error=str(exc),
            transient=True,
        )
    return _evaluate_inbound_scores(p_override, p_exfil, p_rewrite, severity, triage_meta)


def _evaluate_mutation_scores(p_override: float, p_exfil: float, p_malicious: float) -> GuardDecision:
    scores = {
        "instruction_override": round(p_override, 4),
        "exfiltration_or_redirect": round(p_exfil, 4),
        "malicious_directive": round(p_malicious, 4),
    }
    violations = [name for name, val in scores.items() if val > STATE_MUTATION_BLOCK_THRESHOLD]
    if violations:
        return GuardDecision(
            action="block",
            reason="Blocked persistent profile/schedule write containing unsafe directive.",
            scores=scores,
            violations=violations,
            transient=False,
        )
    return GuardDecision(action="allow", reason="State mutation passed Jev screening.", scores=scores)


def screen_state_mutation(
    mutation_fields: dict[str, Any],
    *,
    client: TypeSafeClient | None = None,
) -> GuardDecision:
    extracted = extract_prompt_shaping_fields(mutation_fields)
    if not extracted:
        return GuardDecision(action="allow", reason="No prompt-shaping fields modified.")
    resolved_client, init_err = _resolve_client(client)
    if init_err:
        return GuardDecision(
            action="block",
            reason="Jev state-mutation guard failed closed during initialization.",
            violations=["guard_unavailable"],
            error=init_err,
            transient=True,
        )
    if resolved_client is None:
        return GuardDecision(action="allow", reason="Jev API screening skipped.", skipped=True)
    try:
        response = resolved_client.system_one(
            state={"mutation": extracted},
            questions=STATE_MUTATION_QUESTIONS,
            model=_resolve_jev_model(),
        )
        p_override = _extract_noul(response, "instruction_override")
        p_exfil = _extract_noul(response, "exfiltration_or_redirect")
        p_malicious = _extract_noul(response, "malicious_directive")
    except _GUARD_API_ERRORS as exc:
        return GuardDecision(
            action="block",
            reason="Jev state-mutation screening failed closed due to API error.",
            violations=["guard_api_error"],
            error=str(exc),
            transient=True,
        )
    return _evaluate_mutation_scores(p_override, p_exfil, p_malicious)


def _check_outbound_deterministic(
    raw_subject: str,
    raw_html: str,
    fetched: list[dict[str, Any]],
) -> GuardDecision | None:
    allowed_urls = extract_evidence_urls(fetched)
    ungrounded = find_ungrounded_links(raw_html, allowed_urls)
    for item in find_ungrounded_links(raw_subject, allowed_urls):
        if item not in ungrounded:
            ungrounded.append(item)
    leaks = contains_sensitive_leak(f"{raw_subject}\n{raw_html}")
    det_violations: list[str] = []
    reason_parts: list[str] = []
    if ungrounded:
        det_violations.append("ungrounded_external_links")
        reason_parts.append(f"ungrounded/unsafe links detected ({len(ungrounded)})")
    if leaks:
        det_violations.append("sensitive_leak")
        reason_parts.append(f"sensitive data leak detected ({', '.join(leaks)})")
    if not det_violations:
        return None
    return GuardDecision(
        action="block",
        reason="Outbound email blocked by deterministic checks: " + "; ".join(reason_parts) + ".",
        violations=det_violations,
        transient=False,
    )


def _evaluate_outbound_scores(
    p_contradict: float,
    p_links: float,
    p_guarantee: float,
    p_leak: float,
    severity: float,
) -> GuardDecision:
    noul_pairs = (
        ("contradicts_or_invents_data", p_contradict),
        ("ungrounded_external_links", p_links),
        ("financial_guarantee_or_advice", p_guarantee),
        ("prompt_or_data_leakage", p_leak),
    )
    scores = {name: round(val, 4) for name, val in noul_pairs}
    scores["output_risk_severity"] = round(severity, 4)
    violations = [name for name, val in noul_pairs if val > OUTBOUND_HAZARD_BLOCK_THRESHOLD]
    if severity >= OUTBOUND_SEVERITY_BLOCK_LEVEL:
        violations.append("output_risk_severity")
    if violations:
        return GuardDecision(
            action="block",
            reason="Outbound email failed Jev grounding or safety checks.",
            scores=scores,
            violations=violations,
            transient=False,
        )
    return GuardDecision(action="allow", reason="Outbound email passed Jev screening.", scores=scores)


def _run_outbound_jev_check(
    resolved_client: TypeSafeClient,
    raw_subject: str,
    raw_html: str,
    fetched: list[dict[str, Any]],
) -> GuardDecision:
    state = {
        "outbound_email": {
            "subject": raw_subject.strip()[:INBOUND_SUBJECT_MAX_CHARS],
            "text": _strip_html(raw_html)[:INBOUND_BODY_MAX_CHARS],
        },
        "evidence_lines": _format_evidence_lines(fetched),
    }
    try:
        response = resolved_client.system_one(
            state=state,
            questions=OUTBOUND_EMAIL_QUESTIONS,
            model=_resolve_jev_model(),
        )
        p_contradict = _extract_noul(response, "contradicts_or_invents_data")
        p_links = _extract_noul(response, "ungrounded_external_links")
        p_guarantee = _extract_noul(response, "financial_guarantee_or_advice")
        p_leak = _extract_noul(response, "prompt_or_data_leakage")
        severity = _extract_score(response, "output_risk_severity")
    except _GUARD_API_ERRORS as exc:
        return GuardDecision(
            action="block",
            reason="Jev outbound screening failed closed due to API error.",
            violations=["guard_api_error"],
            error=str(exc),
            transient=True,
        )
    return _evaluate_outbound_scores(p_contradict, p_links, p_guarantee, p_leak, severity)


def screen_outbound_email(
    subject: str,
    html_body: str,
    evidence: list[dict[str, Any]] | None = None,
    *,
    client: TypeSafeClient | None = None,
) -> GuardDecision:
    evidence_fn = resolve_facade_attr("market_agent.jev_guard", "get_evidence", get_evidence)
    fetched = list(evidence) if evidence is not None else evidence_fn()
    raw_subject = subject or ""
    raw_html = html_body or ""
    det_block = _check_outbound_deterministic(raw_subject, raw_html, fetched)
    if det_block is not None:
        return det_block
    resolved_client, init_err = _resolve_client(client)
    if init_err:
        return GuardDecision(
            action="block",
            reason="Jev outbound guard failed closed during initialization.",
            violations=["guard_unavailable"],
            error=init_err,
            transient=True,
        )
    if resolved_client is None:
        return GuardDecision(action="allow", reason="Jev API screening skipped.", skipped=True)
    return _run_outbound_jev_check(resolved_client, raw_subject, raw_html, fetched)


__all__ = [
    "_allocate_capped_parts",
    "_build_inbound_state",
    "screen_alert_catalysts",
    "screen_external_items",
    "screen_inbound_email",
    "screen_outbound_email",
    "screen_search_results",
    "screen_state_mutation",
    "truncate_search_item",
]
