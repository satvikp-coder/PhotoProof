"""Configuration schema for fusion.assessment.

Coverage rules for determining sufficient evidence.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Config(BaseModel):
    """Assessment configuration."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    minimum_families_for_sufficient_coverage: int = Field(
        default=2,
        ge=1,
        le=5,
        description="Minimum number of independent detector families with "
        "non-low confidence required for sufficient coverage.",
    )
    manipulation_confidence_threshold: float = Field(
        default=0.5,
        ge=0.0,
        le=1.0,
        description="Minimum fused suspicion score to indicate manipulation "
        "(uncalibrated unless calibration_threshold is set).",
    )
    calibration_threshold: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Calibrated manipulation threshold, set by the calibration "
        "integration. When set, takes precedence over manipulation_confidence_threshold.",
    )
    calibration_method: str | None = Field(
        default=None,
        description="Calibration method used: 'isotonic', 'platt', or None.",
    )
    calibration_points: int | None = Field(
        default=None,
        ge=0,
        description="Number of calibration points used.",
    )
    calibration_source: str | None = Field(
        default=None,
        description="Source of calibration data (e.g. 'synthetic', dataset name).",
    )

    @field_validator("manipulation_confidence_threshold")
    @classmethod
    def _in_unit_interval(cls, v: float) -> float:
        if not 0.0 <= v <= 1.0:
            raise ValueError(f"value {v} must be in [0, 1]")
        return v

    @field_validator("calibration_threshold")
    @classmethod
    def _cal_in_unit_interval(cls, v: float | None) -> float | None:
        if v is not None and not 0.0 <= v <= 1.0:
            raise ValueError(f"value {v} must be in [0, 1]")
        return v
