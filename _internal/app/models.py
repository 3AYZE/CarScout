from __future__ import annotations
from pydantic import BaseModel, Field
from typing import Literal, Optional

DataState = Literal["confirmed", "reported", "inferred", "estimated", "unknown"]
BrandPreference = Literal["preferred", "neutral", "lower", "excluded"]

class RepairIssue(BaseModel):
    name: str
    status: Literal["confirmed", "suspected"] = "suspected"
    parts_low: int = 0
    parts_high: int = 0
    labor_low: int = 0
    labor_high: int = 0
    extras_low: int = 0
    extras_high: int = 0
    difficulty: Literal["Easy", "Moderate", "Difficult", "Very Difficult", "Specialist"] = "Moderate"
    urgency: Literal["Low", "Medium", "High", "Critical"] = "Medium"
    safety_critical: bool = False
    notes: str = ""

class VehicleListing(BaseModel):
    id: str
    vin: Optional[str] = None
    year: int
    make: str
    model: str
    trim: str = ""
    price: int
    mileage: int
    city: str = ""
    state: str = ""
    distance_miles: Optional[float] = None
    dealer: str = ""
    source: str = ""
    source_url: str = ""
    source_search_url: str = ""
    source_links: dict[str, str] = Field(default_factory=dict)
    image_url: str = ""
    availability_status: str = "Unknown"
    last_checked: str = ""
    search_location: str = ""
    search_radius_miles: Optional[int] = None
    owners: Optional[int] = None
    accidents: Optional[int] = None
    accident_severity: Literal["none", "minor", "moderate", "severe", "unknown"] = "unknown"
    title_status: Literal["clean", "salvage", "rebuilt", "flood", "lemon", "junk", "other", "unknown"] = "unknown"
    structural_damage: Optional[bool] = None
    airbag_deployment: Optional[bool] = None
    rental_or_fleet: Optional[bool] = None
    service_records: Optional[int] = None
    maintenance_gap: Optional[bool] = None
    mpg_combined: Optional[float] = None
    fuel_grade: str = "Regular"
    engine: str = ""
    transmission: str = ""
    drivetrain: str = ""
    body_style: str = ""
    fuel_type: str = ""
    reliability: Optional[float] = None
    maintenance_cost_index: Optional[float] = None
    local_market_value: Optional[int] = None
    original_msrp: Optional[int] = None
    original_msrp_source: str = ""
    original_msrp_source_url: str = ""
    original_msrp_confidence: Literal["verified", "close", "model_base", "unknown"] = "unknown"
    latest_new_price: Optional[int] = None
    latest_model_year: Optional[int] = None
    latest_model_trim: str = ""
    latest_new_price_source: str = ""
    latest_new_price_source_url: str = ""
    latest_new_price_confidence: Literal["verified", "close", "model_base", "unknown"] = "unknown"
    latest_model_match: Literal["exact", "close", "approximate", "discontinued", "unverified", "current_unpriced", "unknown"] = "unknown"
    comparable_new_price: Optional[int] = None
    comparable_new_checked: str = ""
    comparable_new_source: str = ""
    comparable_new_url: str = ""
    comparable_new_dealer: str = ""
    comparable_new_confidence: Literal["verified", "close", "model_base", "unknown"] = "unknown"
    listed_days: Optional[int] = None
    price_drop: Optional[int] = None
    market_sample_count: int = 0
    history_conflicts: list[str] = Field(default_factory=list)
    condition_notes: str = ""
    repair_issues: list[RepairIssue] = Field(default_factory=list)
    data_sources: dict[str, DataState] = Field(default_factory=dict)

class SearchFilters(BaseModel):
    query: str = ""
    location: str = ""
    radius_miles: Optional[int] = 50
    min_price: Optional[int] = None
    max_price: Optional[int] = None
    min_year: Optional[int] = None
    max_year: Optional[int] = None
    max_mileage: Optional[int] = None
    makes: list[str] = Field(default_factory=list)
    models: list[str] = Field(default_factory=list)
    body_style: str = "Any"
    vehicle_category: str = "Any"
    fuel_type: str = "Any"
    drivetrain: str = "Any"
    transmission: str = "Any"
    max_owners: Optional[int] = None
    max_accidents: Optional[int] = None
    clean_title_only: bool = False
    no_structural_damage: bool = False
    rental_fleet_allowed: bool = True
    verified_history_only: bool = False
    min_mpg: Optional[float] = None
    rank_by: Literal["best_for_you", "best_overall", "best_value", "most_reliable", "lowest_cost", "best_mpg"] = "best_for_you"
    brand_preferences: dict[str, BrandPreference] = Field(default_factory=dict)

class ScoreBreakdown(BaseModel):
    purchase_score: float
    confidence_score: float
    personal_match_score: float
    recommendation: str
    excluded: bool = False
    exclusion_reasons: list[str] = Field(default_factory=list)
    verification_reasons: list[str] = Field(default_factory=list)
    categories: dict[str, float] = Field(default_factory=dict)
    positives: list[str] = Field(default_factory=list)
    cautions: list[str] = Field(default_factory=list)
    reason_codes: list[str] = Field(default_factory=list)
    repair_low: int = 0
    repair_high: int = 0
    effective_cost_low: int = 0
    effective_cost_high: int = 0
