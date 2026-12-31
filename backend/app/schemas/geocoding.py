from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator


class GeocodeConsent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    consent: StrictBool

    @model_validator(mode="after")
    def require_consent(self) -> Self:
        if not self.consent:
            raise ValueError("Wymagana jest wyraźna zgoda.")
        return self


class GeocodeConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    city: str
    address: str
    latitude: Annotated[float, Field(strict=True, ge=-90, le=90, allow_inf_nan=False)]
    longitude: Annotated[float, Field(strict=True, ge=-180, le=180, allow_inf_nan=False)]
