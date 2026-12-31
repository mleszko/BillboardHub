from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

NonnegativeNumber = Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)]
BoundedText = Annotated[str, Field(strict=True, min_length=1, max_length=500)]


class LocationAssessmentConsent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    consent: StrictBool
    replace_incomplete: StrictBool = False

    @model_validator(mode="after")
    def require_consent(self) -> Self:
        if self.consent is not True:
            raise ValueError("Explicit consent:true is required.")
        return self


class LocationEstimate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    daily_impressions_low: NonnegativeNumber | None
    daily_impressions_high: NonnegativeNumber | None
    location_score: Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)] | None
    reasoning: Annotated[str, Field(min_length=1, max_length=4000)] | None
    assumptions: Annotated[list[BoundedText], Field(max_length=20)]
    missing_data: Annotated[list[BoundedText], Field(max_length=20)]

    @model_validator(mode="after")
    def validate_bounds(self) -> Self:
        low, high = self.daily_impressions_low, self.daily_impressions_high
        if (low is None) != (high is None):
            raise ValueError("Both impression bounds must be null together.")
        if low is not None and high is not None and low > high:
            raise ValueError("Impression bounds are reversed.")
        return self


class LocationAssessmentResponse(LocationEstimate):
    status: Literal["not_generated", "pending", "ready", "failed"]
    stale: bool
    generated_at: str | None
    model: str | None
    method_version: str | None
    error_message: str | None
    currency: str
    monthly_rent_net: float | None
    rent_per_thousand_low: float | None
    rent_per_thousand_high: float | None


class LocationAssessmentSummary(BaseModel):
    status: Literal["not_generated", "pending", "ready", "failed"]
    stale: bool
    daily_impressions_low: NonnegativeNumber | None
    daily_impressions_high: NonnegativeNumber | None
    location_score: Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)] | None
