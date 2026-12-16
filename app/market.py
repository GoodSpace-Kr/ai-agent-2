"""Shared, versioned market data ingestion. These routes never call a model."""

import datetime as dt
import re
from typing import Annotated, Generic, TypeVar
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException
from pydantic import (
    AwareDatetime,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictFloat,
    model_validator,
    field_validator,
)
from pydantic.alias_generators import to_camel

from app import database
from app.schemas import StrictModel, Symbol


def iso_time(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d{1,6})?)?(?:Z|[+-]\d\d:\d\d)", value
    ):
        raise ValueError("Use ISO 8601 with Z or an explicit UTC offset")
    return value


Instant = Annotated[AwareDatetime, BeforeValidator(iso_time)]
Price = Annotated[StrictFloat, Field(gt=0)]
MAX_ROWS = 10000


class MarketRow(StrictModel):
    model_config = ConfigDict(alias_generator=to_camel)
    ticker: Symbol


class Bar(MarketRow):
    open: Price
    high: Price
    low: Price
    close: Price
    volume: Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)]

    @model_validator(mode="after")
    def price_range(self):
        if (
            not self.low
            <= min(self.open, self.close)
            <= max(self.open, self.close)
            <= self.high
        ):
            raise ValueError("low <= open, close <= high")
        return self


class DailyPrice(Bar):
    date: dt.date = Field(description="미국 거래일 YYYY-MM-DD")
    available_at: Instant = Field(description="확정된 일봉을 사용할 수 있게 된 시각")

    @field_validator("date", mode="before")
    @classmethod
    def date_format(cls, value):
        if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d\d-\d\d", value):
            raise ValueError("date must be YYYY-MM-DD")
        return value

    @model_validator(mode="after")
    def timing(self):
        if (
            self.available_at.astimezone(ZoneInfo("America/New_York")).date()
            < self.date
        ):
            raise ValueError("availableAt precedes the market date")
        return self


class MinutePrice(Bar):
    timestamp: Instant = Field(description="분봉 시작 시각. 초와 소수 초는 0")
    available_at: Instant | None = Field(None, description="생략 시 분봉 시작 1분 후")

    @model_validator(mode="after")
    def timing(self):
        if self.timestamp.second or self.timestamp.microsecond:
            raise ValueError("timestamp must be minute aligned")
        end = self.timestamp + dt.timedelta(minutes=1)
        if self.available_at is None:
            self.available_at = end
        if self.available_at < end:
            raise ValueError("availableAt precedes the minute close")
        return self


class Financials(MarketRow):
    fiscal_year: int = Field(strict=True, ge=1900, le=9999)
    fiscal_quarter: int = Field(strict=True, ge=1, le=4)
    published_at: Instant
    available_at: Instant
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    revenue: StrictFloat | None = None
    revenue_yoy_base: StrictFloat | None = None
    operating_profit: StrictFloat | None = None
    profit_yoy_base: StrictFloat | None = None
    net_income: StrictFloat | None = None
    total_assets: StrictFloat | None = None
    total_liabilities: StrictFloat | None = None
    equity: StrictFloat | None = Field(None, alias="totalEquity")
    debt: StrictFloat | None = None
    eps: StrictFloat | None = None
    income_ttm: StrictFloat | None = None
    avg_equity: StrictFloat | None = None
    eps_ttm: StrictFloat | None = None
    book_value_per_share: StrictFloat | None = None
    revenue_ttm: StrictFloat | None = None
    dividend_ttm: StrictFloat | None = None
    sector_per: StrictFloat | None = None
    earnings_actual: StrictFloat | None = None
    earnings_consensus: StrictFloat | None = None

    @model_validator(mode="after")
    def check_snapshot(self):
        if self.available_at < self.published_at:
            raise ValueError("availableAt precedes publishedAt")
        if not any(isinstance(v, float) for v in vars(self).values()):
            raise ValueError("Provide at least one financial metric")
        self.published_at = self.published_at.astimezone(dt.timezone.utc)
        return self


Row = TypeVar("Row", bound=MarketRow)


class Batch(StrictModel, Generic[Row]):
    data: list[Row] = Field(min_length=1, max_length=MAX_ROWS)


class Receipt(StrictModel):
    received: int
    inserted: int
    duplicates: int


def receive(payload):
    if isinstance(payload, Batch):
        rows = payload.data
    elif isinstance(payload, list):
        rows = payload
    else:
        rows = [payload]
    if isinstance(rows[0], DailyPrice):
        table, period = "daily_prices", "date"
    elif isinstance(rows[0], MinutePrice):
        table, period = "minute_prices", "timestamp"
    else:
        table, period = "financials", None
    versions = {}
    for row in rows:
        values = row.model_dump(mode="json", exclude_none=True)
        record = {key: values.pop(key) for key in ("ticker", "available_at")}
        key = (row.ticker, row.available_at)
        if period:
            record[period] = values.pop(period)
            key += (getattr(row, period),)
        record["body"] = values
        if key in versions and versions[key]["body"] != values:
            raise HTTPException(
                409, "한 요청에 같은 키와 시각을 가진 서로 다른 값이 있습니다."
            )
        versions[key] = record
    try:
        inserted = database.insert_versions(table, list(versions.values()))
    except database.EventConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc
    return Receipt(
        received=len(rows), inserted=inserted, duplicates=len(rows) - inserted
    )


router = APIRouter(
    prefix="/v1",
    tags=["주가·재무제표"],
    responses={
        409: {
            "description": "동일한 키와 사용 가능 시각에 다른 값이 있음. 요청 전체 취소"
        },
        503: {"description": "데이터베이스 연결 또는 저장 실패"},
    },
)


@router.post("/prices/daily", summary="일봉 저장")
def daily(
    payload: DailyPrice
    | Batch[DailyPrice]
    | Annotated[list[DailyPrice], Field(min_length=1, max_length=MAX_ROWS)],
) -> Receipt:
    """같은 ticker, date, availableAt의 재전송은 한 번만 저장합니다. 정정 시 새 availableAt과 전체 일봉을 보냅니다."""
    return receive(payload)


@router.post("/prices/minute", summary="1분봉 저장")
def minute(
    payload: MinutePrice
    | Batch[MinutePrice]
    | Annotated[list[MinutePrice], Field(min_length=1, max_length=MAX_ROWS)],
) -> Receipt:
    """timestamp는 분봉 시작 시각입니다. availableAt을 생략하면 1분 뒤에 확정된 것으로 처리합니다."""
    return receive(payload)


@router.post("/financials", summary="분기 재무 스냅샷 저장")
def financials(
    payload: Financials
    | Batch[Financials]
    | Annotated[list[Financials], Field(min_length=1, max_length=MAX_ROWS)],
) -> Receipt:
    """수치 항목을 하나 이상 포함한 전체 스냅샷입니다. availableAt은 publishedAt과 같거나 늦어야 합니다."""
    return receive(payload)
