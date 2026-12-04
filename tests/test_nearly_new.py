from types import SimpleNamespace

import pytest

from app.evidence import new_price_fresh
from app.models import SearchFilters, VehicleListing
from app.scoring import CURRENT_YEAR, poor_deal_reason, required_used_savings, score, deal_value_label


def listing(**changes):
    values = dict(id="kicks", year=CURRENT_YEAR, make="Nissan", model="Kicks",
                  trim="SV FWD", drivetrain="FWD", mileage=4058, price=21598,
                  original_msrp=24470, original_msrp_confidence="verified",
                  latest_model_year=CURRENT_YEAR, latest_model_trim="SV FWD",
                  latest_model_match="close", latest_new_price=24490,
                  latest_new_price_confidence="close")
    return VehicleListing(**(values | changes))


@pytest.mark.parametrize(("price", "mileage", "trim", "msrp"), [
    (21598, 4058, "SV FWD", 24490),
    (21598, 41, "SV FWD", 24490),
    (21398, 4862, "SV FWD", 24490),
    (23398, 5230, "SR FWD", 26990),
])
def test_recent_used_screenshot_margins_are_hidden(price, mileage, trim, msrp):
    car = listing(price=price, mileage=mileage, trim=trim,
                  latest_model_trim=trim, latest_new_price=msrp)
    result = score(car, SearchFilters())
    assert result.excluded and "POOR_DEAL_FILTERED" in result.reason_codes


def test_threshold_requires_dollars_and_percentage_but_keeps_real_savings():
    car = listing(price=16999, latest_new_price=19900, mileage=41)
    assert required_used_savings(car, 19900) == 3000
    assert poor_deal_reason(car)
    assert poor_deal_reason(car.model_copy(update={"price": 16900})) is None
    car = listing(price=20817)
    assert required_used_savings(car, 24490) == 3674
    assert poor_deal_reason(car)
    assert poor_deal_reason(car.model_copy(update={"price": 20816})) is None


def test_fresh_matching_new_offer_takes_priority_and_unknown_evidence_does_not_exclude():
    from datetime import datetime, timezone
    car = listing(price=20500, comparable_new_price=22800,
                  comparable_new_confidence="verified", comparable_new_url="https://dealer.example/new", comparable_new_checked=datetime.now(timezone.utc).isoformat())
    assert new_price_fresh(car) and poor_deal_reason(car)
    assert poor_deal_reason(car.model_copy(update={"comparable_new_checked": "2020-01-01"})) is None
    unknown = listing(latest_model_match="unknown", original_msrp_confidence="unknown", original_msrp=None)
    assert poor_deal_reason(unknown) is None
    base = listing(latest_model_match="approximate", latest_new_price_confidence="model_base",
                   original_msrp_confidence="model_base")
    assert poor_deal_reason(base) is None


def test_recent_used_price_can_failsafe_against_verified_original_trim_msrp():
    car = listing(latest_model_match="unknown", latest_new_price=None)
    assert "verified original trim MSRP" in poor_deal_reason(car)
    assert poor_deal_reason(car.model_copy(update={"latest_model_match":"discontinued"})) is None


def test_default_find_results_only_show_the_sufficient_discount():
    from desktop_app import CarScoutApp
    app = SimpleNamespace(price_engine=SimpleNamespace(catalog=SimpleNamespace(get=lambda _vehicle: None)))
    shallow = listing(id="little-discount")
    meaningful = listing(id="real-savings", price=19000)
    results = CarScoutApp._score_and_sort(app, [shallow, meaningful], SearchFilters())
    assert [v.id for v, _ in results] == ["real-savings"]

def test_estimated_label_respects_recent_used_dollar_floor():
    # Isolate label math from exclusion so the threshold is tested independently.
    car = listing(price=17000, original_msrp=19900, latest_new_price=None,
                  latest_model_match="unknown", local_market_value=None)
    b = SimpleNamespace(excluded=False, recommendation="VALUE CHECK", repair_high=0)
    assert deal_value_label(car, b) == "Est. Poor"
    assert deal_value_label(car.model_copy(update={"price":16900}), b) == "Est. Fair"
    assert deal_value_label(car.model_copy(update={"price":16900}),
                            SimpleNamespace(excluded=False, recommendation="VALUE CHECK", repair_high=1)) == "Est. Poor"


def test_close_reference_label_does_not_ignore_dollar_floor():
    car = listing(price=15200, latest_new_price=19900, local_market_value=None)
    b = SimpleNamespace(excluded=False, recommendation="VALUE CHECK", repair_high=0)
    assert deal_value_label(car, b) == "Good"
    car = car.model_copy(update={"latest_new_price":15000, "price":11300})
    assert deal_value_label(car, b) == "Fair"
