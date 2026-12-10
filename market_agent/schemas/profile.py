from __future__ import annotations

from typing import Any

from pydantic import Field, field_validator, model_validator

from market_agent.core.constants import (
    MAX_CRYPTO,
    MAX_FEEDBACK_RULES,
    MAX_FEEDS,
    MAX_METALS,
    MAX_SCHEDULES,
    MAX_TICKERS,
    MAX_TOPICS,
    MAX_URL_LENGTH,
)
from market_agent.net_safety import validate_public_https_url
from market_agent.schemas.schedule import ScheduleRecord
from market_agent.schemas.validators import (
    RemovableProfileSection,
    ValidatedSpotMetalCode,
    _StrictModel,
    _validate_crypto_id,
    _validate_non_empty_str_list,
    _validate_optional_crypto_ids,
    _validate_optional_email,
    _validate_optional_iso_datetime,
    _validate_optional_str_list,
    _validate_ticker_symbol,
    _validate_timezone,
)


class AgentSettings(_StrictModel):
    name: str = Field(default="", max_length=80)
    tone: str = Field(default="concise, analytical, scannable", max_length=200)


class UserSettings(_StrictModel):
    email: str = Field(default="", max_length=254)
    timezone: str = Field(default="UTC", max_length=64)

    @field_validator("email")
    @classmethod
    def _check_email(cls, value: str) -> str:
        return _validate_optional_email(value)

    @field_validator("timezone")
    @classmethod
    def _check_timezone(cls, value: str) -> str:
        return _validate_timezone(value)


class OnboardingSettings(_StrictModel):
    completed: bool = False
    intro_sent_at: str | None = None

    @field_validator("intro_sent_at")
    @classmethod
    def _check_intro_sent_at(cls, value: str | None) -> str | None:
        return _validate_optional_iso_datetime(value)


class InboxThread(_StrictModel):
    subject: str = Field(default="", max_length=300)
    root_message_id: str = Field(default="", max_length=300)
    last_message_id: str = Field(default="", max_length=300)
    references: list[str] = Field(default_factory=list, max_length=50)


class InboxSettings(_StrictModel):
    reply_to: str = Field(default="", max_length=254)
    processed_email_ids: list[str] = Field(default_factory=list)
    thread: InboxThread = Field(default_factory=InboxThread)

    @field_validator("reply_to")
    @classmethod
    def _check_reply_to(cls, value: str) -> str:
        return _validate_optional_email(value)


class StrategySettings(_StrictModel):
    styles: list[str] = Field(default_factory=list, max_length=15)
    risk_tolerance: str = Field(default="", max_length=120)
    time_horizon: str = Field(default="", max_length=120)
    allow_agent_suggestions: bool = True
    notes: str = Field(default="", max_length=1000)

    @field_validator("styles")
    @classmethod
    def _check_styles(cls, value: list[str]) -> list[str]:
        return _validate_non_empty_str_list(value, max_item_length=80)


class TickerEntry(_StrictModel):
    symbol: str = Field(min_length=1, max_length=20)
    label: str = Field(default="", max_length=120)
    category: str = Field(default="", max_length=60)

    @model_validator(mode="before")
    @classmethod
    def _coerce_from_str(cls, data: Any) -> Any:
        if isinstance(data, str):
            return {"symbol": data}
        return data

    @field_validator("symbol")
    @classmethod
    def _check_symbol(cls, value: str) -> str:
        return _validate_ticker_symbol(value)


class NewsFeedEntry(_StrictModel):
    name: str = Field(default="", max_length=120)
    url: str = Field(min_length=1, max_length=MAX_URL_LENGTH)

    @model_validator(mode="before")
    @classmethod
    def _coerce_from_str(cls, data: Any) -> Any:
        if isinstance(data, str):
            return {"name": "", "url": data}
        return data

    @field_validator("url", mode="before")
    @classmethod
    def _check_url(cls, value: Any) -> str:
        return validate_public_https_url(
            value,
            allow_http=False,
            max_length=MAX_URL_LENGTH,
            resolve_dns=False,
        )


class TrackingSettings(_StrictModel):
    tickers: list[TickerEntry] = Field(default_factory=list, max_length=MAX_TICKERS)
    crypto_ids: list[str] = Field(default_factory=list, max_length=MAX_CRYPTO)
    spot_metals: list[ValidatedSpotMetalCode] = Field(default_factory=list, max_length=MAX_METALS)
    topics: list[str] = Field(default_factory=list, max_length=MAX_TOPICS)
    news_feeds: list[NewsFeedEntry] = Field(default_factory=list, max_length=MAX_FEEDS)

    @field_validator("crypto_ids")
    @classmethod
    def _check_crypto_ids(cls, value: list[str]) -> list[str]:
        return [_validate_crypto_id(item) for item in value]

    @field_validator("topics")
    @classmethod
    def _check_topics(cls, value: list[str]) -> list[str]:
        return _validate_non_empty_str_list(value, max_item_length=120)


class BriefingSettings(_StrictModel):
    format_preferences: list[str] = Field(default_factory=list, max_length=15)
    include_sections: list[str] = Field(default_factory=list, max_length=15)

    @field_validator("format_preferences")
    @classmethod
    def _check_format_preferences(cls, value: list[str]) -> list[str]:
        return _validate_non_empty_str_list(value, max_item_length=200)

    @field_validator("include_sections")
    @classmethod
    def _check_include_sections(cls, value: list[str]) -> list[str]:
        return _validate_non_empty_str_list(value, max_item_length=100)


class UserProfile(_StrictModel):
    agent: AgentSettings = Field(default_factory=AgentSettings)
    user: UserSettings = Field(default_factory=UserSettings)
    onboarding: OnboardingSettings = Field(default_factory=OnboardingSettings)
    inbox: InboxSettings = Field(default_factory=InboxSettings)
    strategy: StrategySettings = Field(default_factory=StrategySettings)
    tracking: TrackingSettings = Field(default_factory=TrackingSettings)
    briefing: BriefingSettings = Field(default_factory=BriefingSettings)
    schedules: list[ScheduleRecord] = Field(default_factory=list, max_length=MAX_SCHEDULES)
    feedback_rules: list[str] = Field(default_factory=list, max_length=MAX_FEEDBACK_RULES)

    @field_validator("feedback_rules")
    @classmethod
    def _check_feedback_rules(cls, value: list[str]) -> list[str]:
        return _validate_non_empty_str_list(value, max_item_length=300)


class AgentPatch(_StrictModel):
    name: str | None = Field(default=None, max_length=80)
    tone: str | None = Field(default=None, max_length=200)


class UserPatch(_StrictModel):
    timezone: str | None = Field(default=None, max_length=64)

    @field_validator("timezone")
    @classmethod
    def _check_timezone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_timezone(value)


class OnboardingPatch(_StrictModel):
    completed: bool | None = None
    intro_sent_at: str | None = None

    @field_validator("intro_sent_at")
    @classmethod
    def _check_intro_sent_at(cls, value: str | None) -> str | None:
        return _validate_optional_iso_datetime(value)


class StrategyPatch(_StrictModel):
    styles: list[str] | None = Field(default=None, max_length=15)
    risk_tolerance: str | None = Field(default=None, max_length=120)
    time_horizon: str | None = Field(default=None, max_length=120)
    allow_agent_suggestions: bool | None = None
    notes: str | None = Field(default=None, max_length=1000)

    @field_validator("styles")
    @classmethod
    def _check_styles(cls, value: list[str] | None) -> list[str] | None:
        return _validate_optional_str_list(value, max_item_length=80)


class TrackingPatch(_StrictModel):
    tickers: list[TickerEntry] | None = Field(default=None, max_length=MAX_TICKERS)
    crypto_ids: list[str] | None = Field(default=None, max_length=MAX_CRYPTO)
    spot_metals: list[ValidatedSpotMetalCode] | None = Field(default=None, max_length=MAX_METALS)
    topics: list[str] | None = Field(default=None, max_length=MAX_TOPICS)
    news_feeds: list[NewsFeedEntry] | None = Field(default=None, max_length=MAX_FEEDS)

    @field_validator("crypto_ids")
    @classmethod
    def _check_crypto_ids(cls, value: list[str] | None) -> list[str] | None:
        return _validate_optional_crypto_ids(value)

    @field_validator("topics")
    @classmethod
    def _check_topics(cls, value: list[str] | None) -> list[str] | None:
        return _validate_optional_str_list(value, max_item_length=120)


class BriefingPatch(_StrictModel):
    format_preferences: list[str] | None = Field(default=None, max_length=15)
    include_sections: list[str] | None = Field(default=None, max_length=15)

    @field_validator("format_preferences")
    @classmethod
    def _check_format_preferences(cls, value: list[str] | None) -> list[str] | None:
        return _validate_optional_str_list(value, max_item_length=200)

    @field_validator("include_sections")
    @classmethod
    def _check_include_sections(cls, value: list[str] | None) -> list[str] | None:
        return _validate_optional_str_list(value, max_item_length=100)


class ProfileUpdatePatch(_StrictModel):
    agent: AgentPatch | None = None
    user: UserPatch | None = None
    onboarding: OnboardingPatch | None = None
    strategy: StrategyPatch | None = None
    tracking: TrackingPatch | None = None
    briefing: BriefingPatch | None = None
    feedback_rules: list[str] | None = Field(default=None, max_length=MAX_FEEDBACK_RULES)

    @field_validator("feedback_rules")
    @classmethod
    def _check_feedback_rules(cls, value: list[str] | None) -> list[str] | None:
        return _validate_optional_str_list(value, max_item_length=300)


class RemoveProfileItemInput(_StrictModel):
    field_path: RemovableProfileSection
    value: str = Field(min_length=1, max_length=300)


__all__ = [
    "AgentPatch",
    "AgentSettings",
    "BriefingPatch",
    "BriefingSettings",
    "InboxSettings",
    "InboxThread",
    "NewsFeedEntry",
    "OnboardingPatch",
    "OnboardingSettings",
    "ProfileUpdatePatch",
    "RemoveProfileItemInput",
    "StrategyPatch",
    "StrategySettings",
    "TickerEntry",
    "TrackingPatch",
    "TrackingSettings",
    "UserPatch",
    "UserProfile",
    "UserSettings",
]
