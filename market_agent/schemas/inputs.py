from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import AliasChoices, BaseModel, BeforeValidator, ConfigDict, Field, field_validator

from market_agent.core.constants import (
    MAX_CRYPTO,
    MAX_ITEMS_PER_SOURCE,
    MAX_METALS,
    MAX_SEARCH_DOMAINS,
    MAX_TICKERS,
    MAX_TOPICS,
    MAX_URL_LENGTH,
)
from market_agent.net_safety import validate_public_https_url
from market_agent.schemas.validators import (
    StrictIntNoBool,
    ValidatedSpotMetalCode,
    _coerce_optional_str,
    _normalize_address_list,
    _StrictModel,
    _validate_crypto_id,
    _validate_domain,
    _validate_non_empty_str_list,
    _validate_ticker_symbol,
)


class WebSearchInput(_StrictModel):
    query: str = Field(min_length=1, max_length=400)
    max_results: StrictIntNoBool = Field(default=5, ge=1, le=10)
    topic: Literal["finance", "news", "general"] = "finance"
    time_range: Literal["day", "week", "month", "year"] | None = "week"
    search_depth: Literal["basic", "advanced"] = "basic"
    include_domains: list[str] | None = Field(default=None, max_length=MAX_SEARCH_DOMAINS)
    exclude_domains: list[str] | None = Field(default=None, max_length=MAX_SEARCH_DOMAINS)

    @field_validator("time_range", mode="before")
    @classmethod
    def _normalize_time_range(cls, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, str):
            cleaned = value.strip().lower()
            return cleaned if cleaned else None
        return value

    @field_validator("include_domains", "exclude_domains")
    @classmethod
    def _check_domains(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return [_validate_domain(item) for item in value]


class MarketSnapshotInput(_StrictModel):
    tickers: list[str] | None = Field(default=None, max_length=MAX_TICKERS)
    spot_metals: list[ValidatedSpotMetalCode] | None = Field(default=None, max_length=MAX_METALS)
    period: Literal["1d", "5d", "1mo", "3mo", "6mo", "1y", "ytd"] = "5d"

    @field_validator("tickers")
    @classmethod
    def _check_tickers(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return [_validate_ticker_symbol(item) for item in value]


class TopicNewsInput(_StrictModel):
    topics: list[str] | None = Field(default=None, max_length=MAX_TOPICS)
    include_profile_feeds: bool = True
    window: Literal["1h", "6h", "12h", "24h", "7d", "30d"] = "24h"
    max_per_source: StrictIntNoBool = Field(default=5, ge=1, le=MAX_ITEMS_PER_SOURCE)

    @field_validator("topics")
    @classmethod
    def _check_topics(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return _validate_non_empty_str_list(value, max_item_length=120)


class TickerNewsInput(_StrictModel):
    ticker: str = Field(min_length=1, max_length=20)
    max_items: StrictIntNoBool = Field(
        default=5,
        ge=1,
        le=MAX_ITEMS_PER_SOURCE,
        validation_alias=AliasChoices("max_items", "max_per_source"),
    )

    @field_validator("ticker")
    @classmethod
    def _check_ticker(cls, value: str) -> str:
        return _validate_ticker_symbol(value)

    @property
    def max_per_source(self) -> int:
        return self.max_items


class CryptoPulseInput(_StrictModel):
    coins: list[str] | None = Field(default=None, max_length=MAX_CRYPTO)
    include_trending: bool = True
    limit: StrictIntNoBool = Field(default=5, ge=1, le=MAX_CRYPTO)

    @field_validator("coins")
    @classmethod
    def _check_coins(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return [_validate_crypto_id(item) for item in value]


class ResendWebhookData(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True, str_strip_whitespace=True)

    email_id: Annotated[str, BeforeValidator(_coerce_optional_str)] = ""
    from_: Annotated[str, BeforeValidator(_coerce_optional_str)] = Field(
        default="",
        validation_alias=AliasChoices("from", "from_", "from_address"),
        serialization_alias="from",
    )
    to: Annotated[list[str], BeforeValidator(_normalize_address_list)] = Field(default_factory=list)
    received_for: Annotated[list[str], BeforeValidator(_normalize_address_list)] = Field(
        default_factory=list
    )
    subject: Annotated[str, BeforeValidator(_coerce_optional_str)] = ""
    message_id: Annotated[str, BeforeValidator(_coerce_optional_str)] = ""
    created_at: str | None = None
    headers: dict[str, Any] | list[dict[str, Any]] | None = None

    @property
    def from_address(self) -> str:
        return self.from_

    def all_to_addresses(self) -> list[str]:
        return [*self.to, *self.received_for]


class ResendWebhookEvent(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True, str_strip_whitespace=True)

    type: str = Field(min_length=1, max_length=120)
    created_at: str | None = None
    data: ResendWebhookData = Field(default_factory=ResendWebhookData)

    @field_validator("data", mode="before")
    @classmethod
    def _coerce_null_data(cls, value: Any) -> Any:
        if value is None:
            return {}
        return value

    @property
    def all_recipients(self) -> list[str]:
        return self.data.all_to_addresses()

    def all_to_addresses(self) -> list[str]:
        return self.data.all_to_addresses()


class OutboundMetricRow(_StrictModel):
    label: str = Field(min_length=1, max_length=120)
    value: str = Field(min_length=1, max_length=80)
    change: str = Field(default="", max_length=80)


class OutboundSection(_StrictModel):
    heading: str = Field(min_length=1, max_length=160)
    bullets: list[str] = Field(default_factory=list, max_length=20)
    note: str = Field(default="", max_length=1000)

    @field_validator("bullets")
    @classmethod
    def _check_bullets(cls, value: list[str]) -> list[str]:
        return _validate_non_empty_str_list(value, max_item_length=600)


class OutboundLink(_StrictModel):
    title: str = Field(min_length=1, max_length=200)
    url: str = Field(min_length=1, max_length=MAX_URL_LENGTH)

    @field_validator("url", mode="before")
    @classmethod
    def _check_url(cls, value: Any) -> str:
        return validate_public_https_url(
            value,
            allow_http=True,
            max_length=MAX_URL_LENGTH,
            resolve_dns=False,
        )


class OutboundEmailContent(_StrictModel):
    title: str = Field(min_length=1, max_length=160)
    subtitle: str = Field(default="", max_length=200)
    summary: str = Field(default="", max_length=1500)
    metrics: list[OutboundMetricRow] = Field(default_factory=list, max_length=30)
    sections: list[OutboundSection] = Field(default_factory=list, max_length=12)
    links: list[OutboundLink] = Field(default_factory=list, max_length=20)


__all__ = [
    "CryptoPulseInput",
    "MarketSnapshotInput",
    "OutboundEmailContent",
    "OutboundLink",
    "OutboundMetricRow",
    "OutboundSection",
    "ResendWebhookData",
    "ResendWebhookEvent",
    "TickerNewsInput",
    "TopicNewsInput",
    "WebSearchInput",
]
