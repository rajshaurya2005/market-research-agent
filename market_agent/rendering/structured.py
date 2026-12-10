from __future__ import annotations

from html import escape as html_escape

from market_agent.rendering.sanitizer import (
    _normalize_allowed_urls,
    _normalize_url_for_match,
    validate_rendered_html,
)
from market_agent.rendering.styles import (
    DEFAULT_AGENT_NAME,
    NON_ADVICE_DISCLAIMER,
    QUICK_COMMANDS,
    _STYLE_BODY,
    _STYLE_CARD,
    _STYLE_COMMANDS,
    _STYLE_DISCLAIMER,
    _STYLE_FOOTER,
    _STYLE_H1,
    _STYLE_H2,
    _STYLE_HEADER,
    _STYLE_LI,
    _STYLE_LINK,
    _STYLE_NOTE,
    _STYLE_SECTION,
    _STYLE_SUBTITLE,
    _STYLE_SUMMARY,
    _STYLE_TABLE,
    _STYLE_TD_LABEL,
    _STYLE_TD_VALUE,
    _STYLE_TH,
    _STYLE_TH_RIGHT,
    _STYLE_UL,
    _STYLE_WRAPPER,
    _change_cell_style,
    _resolve_agent_name,
)
from market_agent.schemas import (
    OutboundEmailContent,
    OutboundLink,
    OutboundMetricRow,
    OutboundSection,
)


def _verify_content_links(
    links: list[OutboundLink],
    allowed_urls: set[str] | None,
) -> None:
    normalized_allowed = _normalize_allowed_urls(allowed_urls)
    if normalized_allowed is None:
        return
    unverified = [
        link.url
        for link in links
        if _normalize_url_for_match(link.url) not in normalized_allowed
    ]
    if unverified:
        raise ValueError(
            "Unverified outbound URL(s) not present in allowed_urls: "
            + ", ".join(unverified)
        )


def _append_metrics_block(
    metrics: list[OutboundMetricRow],
    html_parts: list[str],
    text_parts: list[str],
) -> None:
    html_parts.extend(
        [
            f'<table role="presentation" cellpadding="0" cellspacing="0" style="{_STYLE_TABLE}">',
            "<thead><tr>",
            f'<th style="{_STYLE_TH}">Metric</th>',
            f'<th style="{_STYLE_TH_RIGHT}">Value</th>',
            f'<th style="{_STYLE_TH_RIGHT}">Change</th>',
            "</tr></thead>",
            "<tbody>",
        ]
    )
    text_parts.extend(["", "Metrics:"])
    for row in metrics:
        change_display = row.change if row.change else "-"
        change_style = _change_cell_style(row.change)
        html_parts.append(
            "<tr>"
            f'<td style="{_STYLE_TD_LABEL}">{html_escape(row.label, quote=True)}</td>'
            f'<td style="{_STYLE_TD_VALUE}">{html_escape(row.value, quote=True)}</td>'
            f'<td style="{change_style}">{html_escape(change_display, quote=True)}</td>'
            "</tr>"
        )
        suffix = f" ({row.change})" if row.change else ""
        text_parts.append(f"- {row.label}: {row.value}{suffix}")
    html_parts.append("</tbody></table>")


def _append_section_block(
    section: OutboundSection,
    html_parts: list[str],
    text_parts: list[str],
) -> None:
    html_parts.append(f'<div style="{_STYLE_SECTION}">')
    html_parts.append(
        f'<h2 style="{_STYLE_H2}">{html_escape(section.heading, quote=True)}</h2>'
    )
    text_parts.extend(["", section.heading])
    if section.bullets:
        html_parts.append(f'<ul style="{_STYLE_UL}">')
        for bullet in section.bullets:
            html_parts.append(
                f'<li style="{_STYLE_LI}">{html_escape(bullet, quote=True)}</li>'
            )
            text_parts.append(f"- {bullet}")
        html_parts.append("</ul>")
    if section.note:
        html_parts.append(
            f'<p style="{_STYLE_NOTE}">{html_escape(section.note, quote=True)}</p>'
        )
        text_parts.append(f"Note: {section.note}")
    html_parts.append("</div>")


def _append_links_block(
    links: list[OutboundLink],
    html_parts: list[str],
    text_parts: list[str],
) -> None:
    html_parts.append(f'<div style="{_STYLE_SECTION}">')
    html_parts.append(f'<h2 style="{_STYLE_H2}">Verified Sources</h2>')
    html_parts.append(f'<ul style="{_STYLE_UL}">')
    text_parts.extend(["", "Verified Sources:"])
    for link in links:
        escaped_url = html_escape(link.url, quote=True)
        escaped_title = html_escape(link.title, quote=True)
        html_parts.append(
            f'<li style="{_STYLE_LI}">'
            f'<a href="{escaped_url}" target="_blank" rel="noopener noreferrer" '
            f'style="{_STYLE_LINK}">{escaped_title}</a>'
            "</li>"
        )
        text_parts.append(f"- {link.title}: {link.url}")
    html_parts.append("</ul></div>")


def _append_footer_block(html_parts: list[str], text_parts: list[str]) -> None:
    commands_line = "Quick commands (reply with one): " + " | ".join(QUICK_COMMANDS)
    html_parts.extend(
        [
            "</div>",
            f'<div style="{_STYLE_FOOTER}">',
            f'<p style="{_STYLE_DISCLAIMER}">{html_escape(NON_ADVICE_DISCLAIMER, quote=True)}</p>',
            f'<p style="{_STYLE_COMMANDS}">{html_escape(commands_line, quote=True)}</p>',
            "</div>",
            "</div>",
            "</div>",
        ]
    )
    text_parts.extend(["", "---", NON_ADVICE_DISCLAIMER, commands_line])


def render_structured_email(
    content: OutboundEmailContent,
    *,
    allowed_urls: set[str] | None = None,
    agent_name: str = DEFAULT_AGENT_NAME,
) -> tuple[str, str]:
    if not isinstance(content, OutboundEmailContent):
        raise TypeError("content must be an OutboundEmailContent instance.")
    resolved_agent = _resolve_agent_name(agent_name)
    _verify_content_links(content.links, allowed_urls)

    html_parts: list[str] = [
        f'<div style="{_STYLE_WRAPPER}">',
        f'<div style="{_STYLE_CARD}">',
        f'<div style="{_STYLE_HEADER}">{html_escape(resolved_agent, quote=True)}</div>',
        f'<div style="{_STYLE_BODY}">',
        f'<h1 style="{_STYLE_H1}">{html_escape(content.title, quote=True)}</h1>',
    ]
    text_parts: list[str] = [resolved_agent, "=" * len(resolved_agent), "", content.title]

    if content.subtitle:
        html_parts.append(
            f'<p style="{_STYLE_SUBTITLE}">{html_escape(content.subtitle, quote=True)}</p>'
        )
        text_parts.append(content.subtitle)
    if content.summary:
        html_parts.append(
            f'<div style="{_STYLE_SUMMARY}">{html_escape(content.summary, quote=True)}</div>'
        )
        text_parts.extend(["", content.summary])
    if content.metrics:
        _append_metrics_block(content.metrics, html_parts, text_parts)
    for section in content.sections:
        _append_section_block(section, html_parts, text_parts)
    if content.links:
        _append_links_block(content.links, html_parts, text_parts)
    _append_footer_block(html_parts, text_parts)

    rendered_html = "".join(html_parts)
    plain_text = "\n".join(text_parts)
    violations = validate_rendered_html(rendered_html, allowed_urls=allowed_urls)
    if violations:
        raise ValueError("Rendered HTML failed safety validation: " + ", ".join(violations))
    return rendered_html, plain_text


__all__ = [
    "OutboundEmailContent",
    "OutboundLink",
    "OutboundMetricRow",
    "OutboundSection",
    "render_structured_email",
]
