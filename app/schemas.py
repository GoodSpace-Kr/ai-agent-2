from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator


Text = Annotated[str, Field(min_length=1, max_length=200)]
Symbol = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9.\-]{0,15}$")]


class StrictModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", str_strip_whitespace=True, allow_inf_nan=False
    )


class Observation(StrictModel):
    batch_id: str
    event_id: str
    ticker: Symbol
    factor_id: str
    available_at: AwareDatetime
    factor_value: float | None
    state: str
    evidence: str
    classification: str | None = None
    delta_score: float | None = None
    state_score: float | None = None


class FactorDelta(StrictModel):
    eventId: str
    ticker: Symbol
    factorId: str
    classification: Literal[
        "NEW", "REPEAT", "UPDATE", "REVERSAL", "STALE", "UNRESOLVED"
    ]
    previousEventId: str | None
    previousState: float | None
    stateScore: float | None
    deltaScore: float | None = Field(
        ge=-2, le=2, description="실제 누적할 변경분. 보류 시 null"
    )


class ReturnPrediction(StrictModel):
    ticker: Symbol
    expectedReturn: float | None = Field(
        description="첫 시가 대비 15분 누적 예상 수익률. 0.012는 +1.2%, 계산 불가 시 null"
    )
    imputedFactors: list[str] | None = None
    priceDate: str | None = None
    reason: str | None = None


class ReturnForecast(StrictModel):
    scorePolicy: str | None = None
    target: Literal["BOATS_15M"]
    provisional: Literal[True]
    asOf: AwareDatetime
    tradeDate: str | None = None
    openAt: AwareDatetime | None = None
    cutoffAt: AwareDatetime | None = None
    runId: str | None = None
    weightsDate: str | None = None
    reason: str | None = None
    predictions: list[ReturnPrediction]


class NewsResponse(BaseModel):
    model_config = ConfigDict(extra="allow")
    batchId: str
    timeline: Literal["live", "backfill"]
    persisted: bool
    events: list[dict]
    factorDeltas: list[FactorDelta] | None = None
    returnForecast: ReturnForecast | None = Field(
        None, description="Live 기사 분석 시점의 잠정 예측. Backfill은 제외"
    )


class Revision(StrictModel):
    """Both observations refer to the same scope, unit and fiscal period."""

    period: Text
    unit: Text
    previous: float = Field(ge=0, strict=True)
    current: float = Field(ge=0, strict=True)


class Event(StrictModel):
    event_id: Text
    published_at: AwareDatetime
    available_at: AwareDatetime
    as_of: AwareDatetime
    event_type: Text
    companies: list[Symbol] = Field(max_length=64)
    topic: Text
    summary: str = Field(min_length=1, max_length=8000)
    source_ids: list[Text] = Field(min_length=1, max_length=64)
    metric: Revision | None = None

    @model_validator(mode="after")
    def check_times(self):
        if not self.published_at <= self.available_at <= self.as_of:
            raise ValueError("published_at <= available_at <= as_of 조건을 확인하세요.")
        return self


class Candidate(StrictModel):
    ticker: Symbol
    factor_id: Text
    evidence_ids: list[Text] = Field(min_length=1)
    reason: str = Field(min_length=1, max_length=600)


class Proposal(Candidate):
    value: Annotated[float, Field(strict=True, ge=-1, le=1)] | None


class Proposals(StrictModel):
    mappings: list[Proposal] = Field(max_length=80)


class Mapping(Candidate):
    value: float | None = None
    unit: Literal["ratio", "score"] | None = None
    status: Literal["REVIEW", "CALCULATED", "SCORED"] = "REVIEW"

    @model_validator(mode="after")
    def check_value(self):
        if self.status == "SCORED":
            valid = (
                self.unit == "score"
                and self.value is not None
                and -1 <= self.value <= 1
            )
        elif self.status == "CALCULATED":
            valid = self.unit == "ratio" and self.value is not None
        else:
            valid = self.unit is None and self.value is None
        if not valid:
            raise ValueError("팩터 상태와 값 또는 단위가 일치하지 않습니다.")
        return self


class Result(StrictModel):
    event_id: str
    as_of: AwareDatetime
    mode: Literal["rules", "rag"]
    status: Literal["MAPPED", "PENDING_EVIDENCE", "UNMAPPED"]
    mappings: list[Mapping]
