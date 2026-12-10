from __future__ import annotations

import unittest

from pydantic import ValidationError

from market_agent.email_renderer import (
    DEFAULT_AGENT_NAME,
    MAX_SUBJECT_LENGTH,
    NON_ADVICE_DISCLAIMER,
    QUICK_COMMANDS,
    OutboundEmailContent,
    OutboundLink,
    OutboundMetricRow,
    OutboundSection,
    render_command_reply,
    render_cooldown_email,
    render_onboarding_email,
    render_structured_email,
    sanitize_subject,
    validate_rendered_html,
)


class TestOutboundModels(unittest.TestCase):
    def test_valid_content_model(self) -> None:
        content = OutboundEmailContent(
            title="Morning Gold & Macro Brief",
            subtitle="As of 2026-12-07 09:00 UTC",
            summary="Gold advanced modestly on softer Treasury yields.",
            metrics=[
                OutboundMetricRow(label="XAU/USD", value="$2,650.10", change="+0.85%"),
                OutboundMetricRow(label="DXY", value="104.20", change="-0.30%"),
            ],
            sections=[
                OutboundSection(
                    heading="Key Drivers",
                    bullets=["10Y yield slipped 4 bps.", "ETF inflows remained positive."],
                    note="Data sourced from live snapshot.",
                )
            ],
            links=[
                OutboundLink(
                    title="Reuters Gold Update",
                    url="https://www.reuters.com/markets/commodities/gold?ref=a&lang=en",
                )
            ],
        )
        self.assertEqual(content.title, "Morning Gold & Macro Brief")
        self.assertEqual(len(content.metrics), 2)
        self.assertEqual(len(content.sections), 1)
        self.assertEqual(len(content.links), 1)

    def test_extra_fields_forbidden(self) -> None:
        with self.assertRaises(ValidationError):
            OutboundMetricRow(label="BTC", value="90000", extra_field="nope")
        with self.assertRaises(ValidationError):
            OutboundSection(heading="News", bullets=["One"], extra_field="nope")
        with self.assertRaises(ValidationError):
            OutboundLink(title="Example", url="https://example.com", extra_field="nope")
        with self.assertRaises(ValidationError):
            OutboundEmailContent(title="Hello", extra_field="nope")

    def test_outbound_link_url_validation(self) -> None:
        bad_urls = [
            "",
            "   ",
            "javascript:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "ftp://example.com/file",
            "https:///missing-host",
            "https://user:pass@example.com/secret",
            "https://example.com/a b",
            "https://example.com/a\r\nb",
            "https://example.com:99999/badport",
            "https://example.com/" + ("a" * 500),
        ]
        for bad in bad_urls:
            with self.subTest(url=bad):
                with self.assertRaises(ValidationError):
                    OutboundLink(title="Bad", url=bad)

    def test_section_bullet_validation(self) -> None:
        with self.assertRaises(ValidationError):
            OutboundSection(heading="H", bullets=["   "])
        with self.assertRaises(ValidationError):
            OutboundSection(heading="H", bullets=["x" * 601])


class TestSanitizeSubject(unittest.TestCase):
    def test_strips_crlf_control_and_unicode_separators(self) -> None:
        raw = "Market\r\nBcc: attacker@evil.com\x00\x07\x1f\x7f\u0085Next\u2028Line\u2029End"
        cleaned = sanitize_subject(raw)
        self.assertNotIn("\r", cleaned)
        self.assertNotIn("\n", cleaned)
        self.assertNotIn("\x00", cleaned)
        self.assertNotIn("\u2028", cleaned)
        self.assertNotIn("\u2029", cleaned)
        self.assertNotIn("\u0085", cleaned)
        self.assertEqual(cleaned, "Market Bcc: attacker@evil.com Next Line End")

    def test_collapses_whitespace_and_caps_length(self) -> None:
        raw = "   Hello     World   "
        self.assertEqual(sanitize_subject(raw), "Hello World")

        long_subj = "A" * 250
        capped = sanitize_subject(long_subj)
        self.assertEqual(len(capped), MAX_SUBJECT_LENGTH)

    def test_handles_empty_and_none(self) -> None:
        self.assertEqual(sanitize_subject(""), "")
        self.assertEqual(sanitize_subject("   \r\n  "), "")
        self.assertEqual(sanitize_subject(None), "")


class TestValidateRenderedHtml(unittest.TestCase):
    def test_clean_html_passes(self) -> None:
        html_doc = (
            '<div style="color:rgb(15,23,42);">'
            '<h1>Update</h1>'
            '<p>Safe text &amp; numbers.</p>'
            '<a href="https://example.com/report?a=1&amp;b=2">Report</a>'
            "</div>"
        )
        self.assertEqual(
            validate_rendered_html(
                html_doc,
                allowed_urls={"https://example.com/report?a=1&b=2"},
            ),
            [],
        )

    def test_banned_tags_detected(self) -> None:
        banned_tags = [
            "script",
            "iframe",
            "object",
            "embed",
            "form",
            "input",
            "button",
            "style",
            "link",
            "meta",
            "base",
            "svg",
            "applet",
            "math",
            "template",
            "noscript",
        ]
        for tag in banned_tags:
            with self.subTest(tag=tag):
                violations = validate_rendered_html(f"<div><{tag.upper()}>x</{tag}></div>")
                self.assertIn(f"banned_tag:{tag}", violations)

    def test_banned_event_and_dangerous_attributes(self) -> None:
        doc = (
            '<div onclick="alert(1)" ONMOUSEOVER="x()" background="https://evil.com/bg" '
            'srcdoc="<script>1</script>" dynsrc="x" lowsrc="y" formaction="https://evil.com">'
            "Hi</div>"
        )
        violations = validate_rendered_html(doc)
        self.assertIn("banned_event_attr:onclick", violations)
        self.assertIn("banned_event_attr:onmouseover", violations)
        self.assertIn("banned_attr:background", violations)
        self.assertIn("banned_attr:srcdoc", violations)
        self.assertIn("banned_attr:dynsrc", violations)
        self.assertIn("banned_attr:lowsrc", violations)
        self.assertIn("banned_attr:formaction", violations)

    def test_banned_uri_schemes_and_obfuscation(self) -> None:
        cases = [
            ('<a href="javascript:alert(1)">x</a>', "banned_uri_scheme:javascript"),
            ('<a href="  JaVa\tScRiPt:alert(1)">x</a>', "banned_uri_scheme:javascript"),
            ('<a href="&#106;avascript:alert(1)">x</a>', "banned_uri_scheme:javascript"),
            ('<img src="data:image/svg+xml;base64,PHN2Zz4=">', "banned_uri_scheme:data"),
            ('<a href="vbscript:msgbox(1)">x</a>', "banned_uri_scheme:vbscript"),
            ('<a href="file:///etc/passwd">x</a>', "banned_uri_scheme:file"),
        ]
        for snippet, expected in cases:
            with self.subTest(snippet=snippet):
                violations = validate_rendered_html(snippet)
                self.assertIn(expected, violations)

    def test_banned_style_constructs(self) -> None:
        cases = [
            ('<div style="background:url(https://evil.com/t.png)">x</div>', "banned_style_token:url("),
            ('<div style="background:u/*c*/rl(https://evil.com/t.png)">x</div>', "banned_style_token:url("),
            ('<div style="background:\\75 rl(https://evil.com/t.png)">x</div>', "banned_style_token:url("),
            ('<div style="width:expr/*x*/ession(alert(1))">x</div>', "banned_style_token:expression("),
            ('<div style="@import url(evil.css)">x</div>', "banned_style_token:@import"),
            ('<div style="behavior:url(x.htc)">x</div>', "banned_style_token:behavior:"),
            ('<div style="-moz-binding:url(x.xml)">x</div>', "banned_style_token:-moz-binding"),
        ]
        for snippet, expected in cases:
            with self.subTest(snippet=snippet):
                violations = validate_rendered_html(snippet)
                self.assertIn(expected, violations)

    def test_allowed_urls_enforcement_and_empty_set(self) -> None:
        link_html = '<a href="https://example.com/news">News</a>'
        self.assertEqual(
            validate_rendered_html(link_html, allowed_urls=set()),
            ["unverified_url:https://example.com/news"],
        )
        self.assertEqual(
            validate_rendered_html(link_html, allowed_urls={"https://other.com/news"}),
            ["unverified_url:https://example.com/news"],
        )
        self.assertEqual(
            validate_rendered_html(
                '<a href="HTTPS://EXAMPLE.COM:443/news">News</a>',
                allowed_urls={"https://example.com/news"},
            ),
            [],
        )

    def test_allowed_urls_enforced_on_area_href_and_img_src(self) -> None:
        allowed = {"https://example.com/ok"}
        self.assertEqual(
            validate_rendered_html(
                '<map><area href="https://evil.com/click"></map>',
                allowed_urls=allowed,
            ),
            ["unverified_url:https://evil.com/click"],
        )
        self.assertEqual(
            validate_rendered_html(
                '<img src="https://evil.com/pixel.png">',
                allowed_urls=allowed,
            ),
            ["unverified_url:https://evil.com/pixel.png"],
        )
        self.assertEqual(
            validate_rendered_html(
                '<img src="//evil.com/pixel.png">',
                allowed_urls=allowed,
            ),
            ["disallowed_src_scheme://evil.com/pixel.png"],
        )
        self.assertEqual(
            validate_rendered_html(
                '<img src="https://example.com/ok">',
                allowed_urls=allowed,
            ),
            [],
        )

    def test_disallowed_hrefs_when_allowed_urls_set(self) -> None:
        allowed = {"https://example.com/ok"}
        for href in [
            "//evil.com/steal",
            "mailto:user@example.com",
            "/relative/path",
            "https://user:pass@example.com/ok",
            "https://example.com:99999/ok",
        ]:
            with self.subTest(href=href):
                violations = validate_rendered_html(
                    f'<a href="{href}">Link</a>',
                    allowed_urls=allowed,
                )
                self.assertTrue(
                    any(v.startswith("disallowed_href_scheme:") for v in violations),
                    f"Expected disallowed_href_scheme for {href}, got {violations}",
                )


class TestRenderStructuredEmail(unittest.TestCase):
    def test_renders_full_layout_and_plain_text(self) -> None:
        url = "https://finance.example.com/story?id=42&src=feed"
        content = OutboundEmailContent(
            title="Daily Market Pulse",
            subtitle="New York Open",
            summary="Equities opened higher while gold held steady.",
            metrics=[
                OutboundMetricRow(label="S&P 500", value="5,980.25", change="+0.62%"),
                OutboundMetricRow(label="Gold (XAU)", value="$2,640.00", change="-0.15%"),
                OutboundMetricRow(label="USD/JPY", value="152.10"),
            ],
            sections=[
                OutboundSection(
                    heading="Macro Catalysts",
                    bullets=["CPI came in line with consensus.", "Fed speakers stay data-dependent."],
                    note="All values reflect tool snapshots.",
                )
            ],
            links=[OutboundLink(title="Market Story", url=url)],
        )
        html_body, plain_text = render_structured_email(
            content,
            allowed_urls={url},
            agent_name="Atlas Research",
        )

        self.assertEqual(validate_rendered_html(html_body, allowed_urls={url}), [])
        self.assertIn("Atlas Research", html_body)
        self.assertIn("Daily Market Pulse", html_body)
        self.assertIn("New York Open", html_body)
        self.assertIn("S&amp;P 500", html_body)
        self.assertIn("5,980.25", html_body)
        self.assertIn("+0.62%", html_body)
        self.assertIn("-0.15%", html_body)
        self.assertIn("Macro Catalysts", html_body)
        self.assertIn("Verified Sources", html_body)
        self.assertIn("https://finance.example.com/story?id=42&amp;src=feed", html_body)
        self.assertIn(NON_ADVICE_DISCLAIMER, html_body)
        for cmd in QUICK_COMMANDS:
            self.assertIn(cmd, html_body)
            self.assertIn(cmd, plain_text)

        self.assertIn("Atlas Research", plain_text)
        self.assertIn("S&P 500: 5,980.25 (+0.62%)", plain_text)
        self.assertIn("USD/JPY: 152.10", plain_text)
        self.assertIn(f"- Market Story: {url}", plain_text)
        self.assertIn(NON_ADVICE_DISCLAIMER, plain_text)

    def test_xss_payloads_are_fully_escaped(self) -> None:
        xss = '<script>alert("xss")</script><img src=x onerror=alert(1)>'
        content = OutboundEmailContent(
            title=xss,
            subtitle=f'"><iframe src="javascript:alert(1)">{xss}',
            summary=xss,
            metrics=[OutboundMetricRow(label=xss, value=xss, change=xss)],
            sections=[OutboundSection(heading=xss, bullets=[xss], note=xss)],
            links=[OutboundLink(title=xss, url="https://example.com/safe")],
        )
        html_body, _ = render_structured_email(
            content,
            allowed_urls={"https://example.com/safe"},
            agent_name=xss,
        )
        self.assertEqual(
            validate_rendered_html(html_body, allowed_urls={"https://example.com/safe"}),
            [],
        )
        self.assertNotIn("<script>", html_body)
        self.assertNotIn("<iframe", html_body)
        self.assertNotIn("<img", html_body)
        self.assertIn("&lt;script&gt;", html_body)

    def test_unverified_links_raise_value_error(self) -> None:
        content = OutboundEmailContent(
            title="Briefing",
            links=[
                OutboundLink(title="Allowed", url="https://allowed.example.com/a"),
                OutboundLink(title="Fabricated", url="https://fabricated.example.com/fake"),
            ],
        )
        with self.assertRaises(ValueError) as ctx:
            render_structured_email(
                content,
                allowed_urls={"https://allowed.example.com/a"},
            )
        self.assertIn("https://fabricated.example.com/fake", str(ctx.exception))

        with self.assertRaises(ValueError):
            render_structured_email(content, allowed_urls=set())

    def test_blank_agent_name_falls_back_to_default(self) -> None:
        content = OutboundEmailContent(title="Status Check")
        html_body, plain_text = render_structured_email(content, agent_name="   \r\n  ")
        self.assertIn(DEFAULT_AGENT_NAME, html_body)
        self.assertIn(DEFAULT_AGENT_NAME, plain_text)

    def test_rejects_non_model_content(self) -> None:
        with self.assertRaises(TypeError):
            render_structured_email({"title": "raw dict"})


class TestZeroLlmTemplates(unittest.TestCase):
    def test_render_onboarding_email(self) -> None:
        subject, html_body, plain_text = render_onboarding_email(
            "Atlas\r\n<script>x</script>",
            "America/New_York",
        )
        self.assertNotIn("\r", subject)
        self.assertNotIn("\n", subject)
        self.assertIn("Atlas", subject)
        self.assertEqual(validate_rendered_html(html_body, allowed_urls=set()), [])
        self.assertNotIn("<script>", html_body)
        self.assertIn("America/New_York", html_body)
        self.assertIn("America/New_York", plain_text)
        self.assertIn(NON_ADVICE_DISCLAIMER, html_body)
        for cmd in QUICK_COMMANDS:
            self.assertIn(cmd, html_body)

    def test_render_command_reply_all_commands_and_no_internal_leaks(self) -> None:
        profile = {
            "agent": {"name": "Atlas"},
            "user": {"email": "u@example.com", "timezone": "Asia/Kolkata"},
            "onboarding": {"completed": True},
            "inbox": {
                "reply_to": "secret-reply@inbound.example.com",
                "processed_email_ids": ["email_internal_999"],
                "thread": {
                    "root_message_id": "<secret-root-msg-id@resend.dev>",
                    "last_message_id": "<secret-last-msg-id@resend.dev>",
                },
            },
            "strategy": {
                "styles": ["swing trading"],
                "risk_tolerance": "moderate",
                "time_horizon": "medium-term",
            },
            "tracking": {
                "tickers": [{"symbol": "GC=F", "label": "Gold"}],
                "crypto_ids": ["bitcoin"],
                "spot_metals": ["XAU"],
                "topics": ["Federal Reserve"],
            },
        }
        schedules = [
            {
                "id": "gold-2h",
                "label": "Gold 2h Pulse",
                "enabled": True,
                "kind": "interval",
                "every_minutes": 120,
                "timezone": "Asia/Kolkata",
                "next_run_at": "2026-12-08T04:00:00Z",
            },
            {
                "id": "open-bell",
                "label": "Market Open",
                "enabled": False,
                "kind": "daily",
                "times": ["09:30"],
                "timezone": "America/New_York",
            },
        ]

        commands = [
            ("PAUSE", "Paused"),
            ("STOP", "Paused"),
            ("UNSUBSCRIBE", "Paused"),
            ("RESUME", "Resumed"),
            ("START", "Resumed"),
            ("  status  ", "Account Status"),
            ("SCHEDULES", "Configured Schedules"),
            ("HELP", "Available Quick Commands"),
            ("UNKNOWN_CMD", "Available Quick Commands"),
        ]
        for raw_cmd, expected_snippet in commands:
            with self.subTest(command=raw_cmd):
                subject, html_body, plain_text = render_command_reply(
                    raw_cmd,
                    profile,
                    schedules,
                )
                self.assertTrue(subject)
                self.assertEqual(validate_rendered_html(html_body, allowed_urls=set()), [])
                self.assertIn(expected_snippet, html_body)
                self.assertIn(expected_snippet, plain_text)
                self.assertNotIn("email_internal_999", html_body)
                self.assertNotIn("secret-root-msg-id", html_body)
                self.assertNotIn("secret-reply@inbound.example.com", html_body)
                self.assertNotIn("email_internal_999", plain_text)

    def test_render_command_reply_handles_empty_and_many_schedules(self) -> None:
        subject, html_body, plain_text = render_command_reply("STATUS", {}, [])
        self.assertIn(DEFAULT_AGENT_NAME, subject)
        self.assertEqual(validate_rendered_html(html_body, allowed_urls=set()), [])
        self.assertIn("No watchlist items configured yet.", plain_text)

        many_schedules = [
            {
                "id": f"sched-{i}",
                "label": f"Timer {i}",
                "enabled": True,
                "kind": "interval",
                "every_minutes": 30,
                "timezone": "UTC",
            }
            for i in range(22)
        ]
        _, html_many, text_many = render_command_reply("SCHEDULES", {}, many_schedules)
        self.assertEqual(validate_rendered_html(html_many, allowed_urls=set()), [])
        self.assertIn("+7 additional schedule(s) not shown.", text_many)

    def test_render_command_reply_control_chars_and_all_disabled_status(self) -> None:
        profile = {
            "agent": {"name": "\x00\x07"},
            "user": {"timezone": "\x00"},
            "tracking": {
                "tickers": [{"symbol": "\x00"}, "\x07\x1f", "AAPL"],
                "crypto_ids": ["\x00", "\x07"],
                "spot_metals": ["\x00"],
                "topics": ["\x00\x1f"],
            },
            "strategy": {
                "styles": ["\x00"],
                "risk_tolerance": "\x07",
                "time_horizon": "\x1f",
            },
        }
        disabled_schedules = [
            {
                "id": "s1",
                "label": "\x00\x07",
                "enabled": False,
                "kind": "daily",
                "times": ["\x00"],
                "timezone": "\x07",
            }
        ]
        _, html_status, text_status = render_command_reply("STATUS", profile, disabled_schedules)
        self.assertEqual(validate_rendered_html(html_status, allowed_urls=set()), [])
        self.assertIn("Delivery Status: Paused", text_status)
        self.assertIn("Tickers: AAPL", text_status)
        self.assertNotIn("Tickers: ,", text_status)
        self.assertNotIn("Crypto:", text_status)
        self.assertNotIn("Spot metals:", text_status)
        self.assertNotIn("Topics:", text_status)

        _, html_sched, text_sched = render_command_reply("SCHEDULES", profile, disabled_schedules)
        self.assertEqual(validate_rendered_html(html_sched, allowed_urls=set()), [])
        self.assertIn("s1 [Paused]", text_sched)

    def test_render_cooldown_email(self) -> None:
        subject_1, html_1, text_1 = render_cooldown_email("Atlas", 0)
        self.assertIn("Cooldown", subject_1)
        self.assertEqual(validate_rendered_html(html_1, allowed_urls=set()), [])
        self.assertIn("1 minute", html_1)
        self.assertIn("1 minute", text_1)

        _, html_5, text_5 = render_cooldown_email("<script>bad</script>", 5)
        self.assertEqual(validate_rendered_html(html_5, allowed_urls=set()), [])
        self.assertNotIn("<script>", html_5)
        self.assertIn("5 minutes", html_5)
        self.assertIn("5 minutes", text_5)

        _, html_huge, text_huge = render_cooldown_email("Atlas", 10**100)
        self.assertEqual(validate_rendered_html(html_huge, allowed_urls=set()), [])
        self.assertIn("1000000 minutes", text_huge)

        _, html_bool, text_bool = render_cooldown_email("Atlas", True)
        self.assertEqual(validate_rendered_html(html_bool, allowed_urls=set()), [])
        self.assertIn("1 minute", text_bool)


if __name__ == "__main__":
    unittest.main()
