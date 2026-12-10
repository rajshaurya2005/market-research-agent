from __future__ import annotations

import math
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from market_agent.core.constants import (
    MAX_CRYPTO,
    MAX_DAILY_TIMES,
    MAX_INTERVAL_HOURS,
    MAX_INTERVAL_MINUTES,
    MAX_METALS,
    MAX_TICKERS,
    MAX_TOPICS,
    MIN_INTERVAL_MINUTES,
)
from market_agent.schemas.research import AlertThresholds
from market_agent.schemas.validators import (
    StrictFloatNoBool,
    StrictIntNoBool,
    ValidatedSpotMetalCode,
    _normalize_schedule_days,
    _StrictModel,
    _validate_crypto_id,
    _validate_daily_times,
    _validate_non_empty_str_list,
    _validate_optional_hhmm,
    _validate_optional_iso_datetime,
    _validate_slug,
    _validate_ticker_symbol,
    _validate_timezone,
)


def _validate_window_pair(window_start: str | None, window_end: str | None) -> None:
    if (window_start is None) != (window_end is None):
        raise ValueError("window_start and window_end must be provided together.")


def _validate_every_hours(every_hours: float | None) -> None:
    if every_hours is None:
        return
    if not math.isfinite(every_hours) or every_hours <= 0:
        raise ValueError("every_hours must be a finite positive number.")
    if every_hours > MAX_INTERVAL_HOURS:
        raise ValueError(f"every_hours must not exceed {MAX_INTERVAL_HOURS}.")


def _validate_daily_kind_times(times: list[str] | None) -> None:
    if not times:
        raise ValueError("Daily schedules require at least one HH:MM entry in times.")
    if len(times) > MAX_DAILY_TIMES:
        raise ValueError(f"Daily schedules allow at most {MAX_DAILY_TIMES} times.")


def _validate_record_kind(record: ScheduleRecord) -> None:
    if record.kind == "interval":
        if record.every_minutes is None or record.every_minutes < MIN_INTERVAL_MINUTES:
            raise ValueError(
                f"Interval schedules require every_minutes >= {MIN_INTERVAL_MINUTES}."
            )
        return
    if record.kind == "daily":
        _validate_daily_kind_times(record.times)
        return
    if record.kind == "once" and not record.run_at:
        raise ValueError("One-shot schedules require run_at.")


def _validate_upsert_interval(minutes: int | None) -> None:
    if minutes is None or minutes < MIN_INTERVAL_MINUTES:
        raise ValueError(
            f"Interval schedules require an interval >= {MIN_INTERVAL_MINUTES} minutes."
        )
    if minutes > MAX_INTERVAL_MINUTES:
        raise ValueError(f"Interval schedules must not exceed {MAX_INTERVAL_MINUTES} minutes.")


def _validate_upsert_kind(item: ScheduleUpsertInput) -> None:
    if item.kind == "interval":
        _validate_upsert_interval(item.resolved_interval_minutes())
        return
    if item.kind == "daily":
        _validate_daily_kind_times(item.times)
        return
    if item.kind == "once" and not item.run_at:
        raise ValueError("One-shot schedules require an ISO 8601 timestamp in run_at.")


class ScheduleScope(_StrictModel):
    tickers: list[str] = Field(default_factory=list, max_length=MAX_TICKERS)
    crypto_ids: list[str] = Field(default_factory=list, max_length=MAX_CRYPTO)
    spot_metals: list[ValidatedSpotMetalCode] = Field(default_factory=list, max_length=MAX_METALS)
    topics: list[str] = Field(default_factory=list, max_length=MAX_TOPICS)
    instructions: str = Field(default="", max_length=500)

    @field_validator("tickers")
    @classmethod
    def _check_tickers(cls, value: list[str]) -> list[str]:
        return [_validate_ticker_symbol(item) for item in value]

    @field_validator("crypto_ids")
    @classmethod
    def _check_crypto_ids(cls, value: list[str]) -> list[str]:
        return [_validate_crypto_id(item) for item in value]

    @field_validator("topics")
    @classmethod
    def _check_topics(cls, value: list[str]) -> list[str]:
        return _validate_non_empty_str_list(value, max_item_length=120)


class ScheduleRecord(_StrictModel):
    id: str = Field(min_length=1, max_length=64)
    label: str = Field(min_length=1, max_length=120)
    enabled: bool = True
    kind: Literal["interval", "daily", "once"]
    timezone: str = Field(default="UTC", max_length=64)
    days: list[str] = Field(default_factory=lambda: ["all"])
    window_start: str | None = None
    window_end: str | None = None
    every_minutes: StrictIntNoBool | None = None
    times: list[str] | None = Field(default=None, max_length=MAX_DAILY_TIMES)
    run_at: str | None = None
    scope: ScheduleScope | None = None
    alert_only: bool = False
    alert_thresholds: AlertThresholds | None = None
    last_run_at: str | None = None
    next_run_at: str | None = None

    @field_validator("id")
    @classmethod
    def _check_id(cls, value: str) -> str:
        return _validate_slug(value)

    @field_validator("timezone")
    @classmethod
    def _check_timezone(cls, value: str) -> str:
        return _validate_timezone(value)

    @field_validator("days", mode="before")
    @classmethod
    def _check_days(cls, value: Any) -> list[str]:
        return _normalize_schedule_days(value)

    @field_validator("window_start", "window_end")
    @classmethod
    def _check_window_time(cls, value: str | None) -> str | None:
        return _validate_optional_hhmm(value)

    @field_validator("times")
    @classmethod
    def _check_times(cls, value: list[str] | None) -> list[str] | None:
        return _validate_daily_times(value)

    @field_validator("run_at", "last_run_at", "next_run_at")
    @classmethod
    def _check_timestamps(cls, value: str | None) -> str | None:
        return _validate_optional_iso_datetime(value)

    @model_validator(mode="after")
    def _check_kind_constraints(self) -> ScheduleRecord:
        _validate_window_pair(self.window_start, self.window_end)
        if self.every_minutes is not None and self.every_minutes > MAX_INTERVAL_MINUTES:
            raise ValueError(f"every_minutes must not exceed {MAX_INTERVAL_MINUTES}.")
        _validate_record_kind(self)
        return self


class ScheduleUpsertInput(_StrictModel):
    schedule_id: str = Field(min_length=1, max_length=64)
    label: str = Field(min_length=1, max_length=120)
    kind: Literal["interval", "daily", "once"]
    every_hours: StrictFloatNoBool | None = None
    every_minutes: StrictIntNoBool | None = None
    times: list[str] | None = Field(default=None, max_length=MAX_DAILY_TIMES)
    run_at: str | None = None
    days: list[str] | str | None = None
    window_start: str | None = None
    window_end: str | None = None
    timezone: str | None = Field(default=None, max_length=64)
    tickers: list[str] | None = Field(default=None, max_length=MAX_TICKERS)
    crypto_ids: list[str] | None = Field(default=None, max_length=MAX_CRYPTO)
    spot_metals: list[ValidatedSpotMetalCode] | None = Field(default=None, max_length=MAX_METALS)
    topics: list[str] | None = Field(default=None, max_length=MAX_TOPICS)
    instructions: str = Field(default="", max_length=500)
    enabled: bool = True
    start_immediately: bool = False
    alert_only: bool = False
    alert_thresholds: AlertThresholds | None = None

    @field_validator("schedule_id")
    @classmethod
    def _check_schedule_id(cls, value: str) -> str:
        return _validate_slug(value)

    @field_validator("timezone")
    @classmethod
    def _check_timezone(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return None
        return _validate_timezone(value)

    @field_validator("days", mode="before")
    @classmethod
    def _check_days(cls, value: Any) -> list[str]:
        return _normalize_schedule_days(value)

    @field_validator("window_start", "window_end")
    @classmethod
    def _check_window_time(cls, value: str | None) -> str | None:
        return _validate_optional_hhmm(value)

    @field_validator("times")
    @classmethod
    def _check_times(cls, value: list[str] | None) -> list[str] | None:
        return _validate_daily_times(value)

    @field_validator("run_at")
    @classmethod
    def _check_run_at(cls, value: str | None) -> str | None:
        return _validate_optional_iso_datetime(value)

    @field_validator("tickers")
    @classmethod
    def _check_tickers(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return [_validate_ticker_symbol(item) for item in value]

    @field_validator("crypto_ids")
    @classmethod
    def _check_crypto_ids(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return [_validate_crypto_id(item) for item in value]

    @field_validator("topics")
    @classmethod
    def _check_topics(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return _validate_non_empty_str_list(value, max_item_length=120)

    def resolved_interval_minutes(self) -> int | None:
        if self.kind != "interval":
            return None
        if self.every_minutes is not None:
            return int(self.every_minutes)
        if self.every_hours is not None:
            return round(float(self.every_hours) * 60)
        return None

    @model_validator(mode="after")
    def _check_kind_constraints(self) -> ScheduleUpsertInput:
        _validate_window_pair(self.window_start, self.window_end)
        _validate_every_hours(self.every_hours)
        if self.every_minutes is not None and self.every_minutes > MAX_INTERVAL_MINUTES:
            raise ValueError(f"every_minutes must not exceed {MAX_INTERVAL_MINUTES}.")
        _validate_upsert_kind(self)
        return self


__all__ = [
    "ScheduleRecord",
    "ScheduleScope",
    "ScheduleUpsertInput",
]
