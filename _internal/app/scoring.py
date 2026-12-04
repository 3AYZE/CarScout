from __future__ import annotations
from datetime import date
from math import ceil
from .evidence import fresh, new_price_fresh
from .bulk_catalog import current_year_valid
from .vehicle_identity import reference_variant_compatible
from .vehicle_options import selection_reasons
from .models import VehicleListing, SearchFilters, ScoreBreakdown

CURRENT_YEAR = date.today().year

BRAND_BASELINES = {
    # Modest priors only. Exact model/powertrain/history must dominate.
    "lexus": 91, "toyota": 90, "honda": 87, "acura": 85,
    "porsche": 84, "bmw": 80, "mercedes-benz": 78, "mercedes": 78,
    "audi": 77, "volvo": 77, "cadillac": 75, "subaru": 78,
    "mazda": 79, "hyundai": 73, "kia": 73, "nissan": 70,
    "ford": 72, "chevrolet": 72, "volkswagen": 73,
}

WEIGHTS = {
    "value": 0.25,
    "reliability": 0.20,
    "history": 0.20,
    "maintenance": 0.15,
    "ownership_cost": 0.10,
    "condition": 0.10,
}

def clamp(v: float, lo=0.0, hi=100.0) -> float:
    return max(lo, min(hi, v))

def repair_totals(v: VehicleListing) -> tuple[int, int]:
    low = sum(i.parts_low + i.labor_low + i.extras_low for i in v.repair_issues)
    high = sum(i.parts_high + i.labor_high + i.extras_high for i in v.repair_issues)
    return low, high

def hard_filter_reasons(v: VehicleListing, f: SearchFilters) -> list[str]:
    r=[]
    if v.price <= 0 or v.mileage < 0: r.append("Invalid listing price or mileage")
    if f.radius_miles is not None and v.distance_miles is not None and v.distance_miles > f.radius_miles: r.append("Outside search radius")
    if f.min_price is not None and v.price < f.min_price: r.append("Below minimum price")
    if f.max_price is not None and v.price > f.max_price: r.append("Over maximum price")
    if f.min_year is not None and v.year < f.min_year: r.append("Too old")
    if f.max_year is not None and v.year > f.max_year: r.append("Too new")
    if f.max_mileage is not None and v.mileage > f.max_mileage: r.append("Over mileage limit")
    r.extend(selection_reasons(v,f))
    if f.max_owners is not None:
        if v.owners is None:
            if f.verified_history_only: r.append("Owner history unknown")
        elif v.owners > f.max_owners: r.append("Too many owners")
    if f.max_accidents is not None:
        if v.accidents is None:
            if f.verified_history_only: r.append("Accident history unknown")
        elif v.accidents > f.max_accidents: r.append("Too many reported accidents")
    if f.clean_title_only:
        if v.title_status == "unknown":
            if f.verified_history_only: r.append("Title history unknown")
        elif v.title_status != "clean": r.append("Clean title required")
    if f.no_structural_damage:
        if v.structural_damage is None:
            if f.verified_history_only: r.append("Structural-damage history unknown")
        elif v.structural_damage is True: r.append("Structural damage")
    if not f.rental_fleet_allowed:
        if v.rental_or_fleet is None:
            if f.verified_history_only: r.append("Rental/fleet history unknown")
        elif v.rental_or_fleet is True: r.append("Rental/fleet history")
    if f.min_mpg is not None:
        if v.mpg_combined is None: r.append("MPG unknown")
        elif v.mpg_combined < f.min_mpg: r.append("Below MPG requirement")
    brand_prefs={str(k).lower(): val for k,val in f.brand_preferences.items()}
    if brand_prefs.get(v.make.lower()) == "excluded": r.append("Brand excluded")
    if v.title_status in {"flood", "junk"}: r.append(f"High-risk title: {v.title_status}")
    return r

def history_verification_reasons(v: VehicleListing, f: SearchFilters) -> list[str]:
    """Active history requirements whose source data is still unknown.

    Unknown is not treated as clean/zero. By default the candidate remains visible so
    the user can inspect it, but it is clearly marked VERIFY HISTORY. Enabling
    verified_history_only promotes these unknowns to hard-filter exclusions.
    """
    missing=[]
    if f.max_owners is not None and v.owners is None: missing.append("owner count")
    if f.max_accidents is not None and v.accidents is None: missing.append("accident history")
    if f.clean_title_only and v.title_status == "unknown": missing.append("title status")
    if f.no_structural_damage and v.structural_damage is None: missing.append("structural-damage history")
    if not f.rental_fleet_allowed and v.rental_or_fleet is None: missing.append("rental/fleet history")
    return missing

def required_used_discount(v: VehicleListing) -> float:
    miles=max(0,v.mileage)
    anchors=((0,.05),(5000,.10),(15000,.15),(30000,.20),(50000,.30),(75000,.40),(120000,.48))
    discount=anchors[-1][1]
    for (lo,a),(hi,b) in zip(anchors,anchors[1:]):
        if miles<=hi:
            discount=a+(b-a)*(miles-lo)/(hi-lo)
            break
    distance_floor = min(.50, discount + min(max(0, CURRENT_YEAR - v.year) * .015, .06))
    return max(.15, distance_floor) if is_recent_model(v) else distance_floor

def is_recent_model(v: VehicleListing) -> bool:
    return CURRENT_YEAR - 1 <= v.year <= CURRENT_YEAR + 1

def required_used_savings(v: VehicleListing, new_reference: int) -> int:
    # A low-odometer used car still needs to clear both the dollar and percentage
    # floors. Keep the existing age/mileage curve for older and more driven cars.
    return max(3_000 if is_recent_model(v) else 0, ceil(new_reference * required_used_discount(v)))

def comparable_reference(v):
    if (v.latest_model_match not in {"exact","close"} or not current_year_valid(v.latest_model_year,v.year)
        or not reference_variant_compatible(v.make,v.model,v.trim,v.latest_model_trim)):
        return None,"unknown"
    if v.comparable_new_price and v.comparable_new_price>0 and v.comparable_new_confidence=="verified" and new_price_fresh(v):
        return v.comparable_new_price,"verified"
    if v.latest_new_price and v.latest_new_price>0 and v.latest_new_price_confidence in {"verified","close"}:
        return v.latest_new_price,v.latest_new_price_confidence
    return None,"unknown"

def deal_value_label(v,b):
    if b.excluded or b.recommendation in {"HISTORY CONFLICT","POOR VALUE","BUY NEW INSTEAD"}: return "Poor"
    reference,conf=comparable_reference(v)
    market=v.local_market_value if v.market_sample_count>=3 else None
    effective=v.price+b.repair_high
    if not reference and not market:
        # Original trim MSRP is weaker evidence than a current comparable.
        # Never rate an unidentified trim, base-only price or unsupported value.
        original=v.original_msrp
        if original and original>0 and v.original_msrp_confidence in {"verified","close"}:
            margin=(original-effective-required_used_savings(v, original))/original
            return "Est. Good" if margin>=.10 else "Est. Fair" if margin>=0 else "Est. Poor"
        return "Unverified"
    if reference and conf=="verified":
        margin=(reference-effective-required_used_savings(v, reference))/reference
        if margin>=.12 and (not market or effective<=market*.95): return "Excellent"
        if margin>=.04: return "Good"
    if market and effective<=market*.90: return "Good"
    if reference and conf=="close" and (reference-effective-required_used_savings(v, reference))/reference>=.08:
        return "Good"
    return "Fair"

def poor_deal_reason(v: VehicleListing) -> str | None:
    """Search exclusion, not a claim of a verified new-car dealer offer.

    A configuration-matched new asking price or MSRP must provide a meaningful discount. A model
    starting price alone is deliberately more conservative: only hide a near-new
    asking price for an unidentified trim with substantial mileage, not a known
    premium trim. Missing or stale evidence never becomes a zero-dollar price.
    """
    if v.price <= 0 or v.mileage < 0:
        return None
    effective = v.price + repair_totals(v)[1]
    age = max(0, CURRENT_YEAR - v.year)
    if v.latest_model_match != "discontinued":
        current = current_year_valid(v.latest_model_year,v.year) and reference_variant_compatible(v.make,v.model,v.trim,v.latest_model_trim)
        new,_ = comparable_reference(v)
        if new and new > 0:
            required = required_used_savings(v, new)
            if new - effective < required:
                return f"Used price saves less than ${required:,} versus the comparable new price/MSRP"
        elif (is_recent_model(v) and v.trim.strip() and v.original_msrp is not None
              and v.original_msrp > 0 and v.original_msrp_confidence == "verified"
              and v.original_msrp - effective < required_used_savings(v, v.original_msrp)):
            return "Recent used price is too close to verified original trim MSRP"
        elif (current and v.latest_model_match in {"approximate", "close"}
              and v.latest_new_price_confidence == "model_base" and v.latest_new_price
              and v.latest_new_price > 0 and not v.trim.strip() and v.mileage >= 20000):
            # Unidentified trim: suppress only obvious near-new asking prices.
            # When original model-base MSRP also supports the signal, allow a
            # slightly wider margin; this is a screening heuristic, not appraisal.
            original_support = (v.original_msrp and v.original_msrp > 0
                                and v.original_msrp_confidence in {"verified", "close", "model_base"}
                                and effective >= .95 * v.original_msrp)
            threshold = .10 if original_support else .05
            if (v.latest_new_price - effective) / v.latest_new_price <= threshold:
                return "High-mileage used price too close to new model starting MSRP"
        # Historical MSRP alone can reject extreme prices on recent used cars
        # only when trim-specific, not when the available figure is a base price.
        if (not new and v.original_msrp and v.original_msrp > 0
                and v.original_msrp_confidence == "verified" and v.trim.strip()
                and age <= 5 and v.mileage >= 15000):
            floor=min(.30,max(.08,required_used_discount(v)-.06))
            if (v.original_msrp-effective)/v.original_msrp < floor:
                return "Insufficient depreciation versus verified original MSRP"
    if (v.local_market_value and v.local_market_value > 0 and v.market_sample_count >= 3
            and effective > v.local_market_value * 1.10):
        return "Above comparable used asking prices"
    return None

def score(v: VehicleListing, f: SearchFilters) -> ScoreBreakdown:
    exclusions = hard_filter_reasons(v, f)
    verification = history_verification_reasons(v, f)
    positives=[]; cautions=[]; reason=[]
    poor_deal = poor_deal_reason(v)
    if poor_deal:
        exclusions.append(poor_deal)
        cautions.append(poor_deal)
        reason.append("POOR_DEAL_FILTERED")
    if verification and not f.verified_history_only:
        cautions.append("Verify required history: " + ", ".join(verification))
        reason.append("HISTORY_VERIFICATION_NEEDED")

    # VALUE
    value=50.0
    if v.local_market_value and v.local_market_value > 0:
        delta=(v.local_market_value-v.price-repair_totals(v)[1])/v.local_market_value
        value=clamp(70 + delta*180)
        if delta >= .05:
            positives.append(f"${v.local_market_value-v.price-repair_totals(v)[1]:,} below comparable asking prices after priced repairs")
            reason.append("PRICE_BELOW_MARKET")
        elif delta <= -.05:
            cautions.append(f"${v.price+repair_totals(v)[1]-v.local_market_value:,} above comparable asking prices after priced repairs")
            reason.append("PRICE_ABOVE_MARKET")

    # USED VS NEW VALUE GATE. A used vehicle should earn a meaningful discount for
    # age, mileage, consumed warranty, and condition uncertainty. This does not guess a
    # latest-model price: it only activates when a verified latest_new_price exists, or
    # for current-model-year vehicles where original MSRP is a valid new-price reference.
    # Only a recent model year can be treated as a realistic new-car alternative. A
    # discontinued vehicle can still show its latest historical MSRP in the UI, but it
    # must not trigger BUY NEW INSTEAD in 2026 when no new equivalent is actually current.
    new_reference,new_reference_confidence=comparable_reference(v)
    used_too_close_to_new = False
    buy_new_instead = False
    value_unverified = not bool(v.local_market_value)
    if value_unverified: reason.append("USED_MARKET_REFERENCE_MISSING")
    if new_reference and new_reference > 0:
        savings_ratio = (new_reference - v.price - repair_totals(v)[1]) / new_reference
        age = max(0, CURRENT_YEAR - v.year)
        required_discount = required_used_savings(v, new_reference) / new_reference
        ref_conf = new_reference_confidence
        # A model-base price is conservative evidence. It may prove that a used car is
        # absurdly close to new, but it should not award a strong-value bonus because the
        # exact used trim might originally have cost more.
        base_only = ref_conf != "verified"
        if base_only:
            value_unverified = True
            cautions.append("New-car price is an approximate catalog reference, not a verified offer")
        if savings_ratio < required_discount:
            shortfall = required_discount - savings_ratio
            value = clamp(value - min(34, 10 + shortfall * 120))
            used_too_close_to_new = True
            cautions.append(
                f"Used price is too close to the new-car reference for {v.mileage:,} miles of prior use"
            )
            reason.append("USED_TOO_CLOSE_TO_NEW")
            if not base_only and ((v.mileage >= 20000 and savings_ratio <= 0.10) or (v.mileage >= 10000 and savings_ratio <= 0.06)):
                buy_new_instead = True
                reason.append("BUY_NEW_ALTERNATIVE_STRONG")
        else:
            value = clamp(max(value, 55 + (savings_ratio-required_discount)*65)) if not v.local_market_value and not base_only else value
        if not used_too_close_to_new and not base_only and savings_ratio >= required_discount + 0.08:
            positives.append("Meaningful savings versus the verified new-car reference")
            reason.append("USED_DISCOUNT_STRONG")
    else:
        # For recent used vehicles, a value recommendation is not trustworthy until we
        # know at least the original MSRP and preferably the current new equivalent. A
        # reliable Toyota with an attractive-looking sticker price must not receive an
        # 80+ BUY merely because the reference site failed.
        recent_used = v.year >= CURRENT_YEAR - 5
        if recent_used and v.latest_model_match != "discontinued":
            value_unverified = True
            value = min(value, 54.0)
            cautions.append("Used-vs-new price value has not been verified yet")
            reason.append("VALUE_REFERENCE_MISSING")

    # Original MSRP alone is useful depreciation context. If it is present but the
    # latest/current equivalent is missing, keep the recent car below a confident BUY
    # until that comparison resolves.
    if not new_reference and v.original_msrp and v.original_msrp_confidence == "verified" and v.year >= CURRENT_YEAR - 5 and v.latest_model_match != "discontinued":
        value_unverified = True
        age=max(0,CURRENT_YEAR-v.year)
        depreciation=(v.original_msrp-v.price)/max(v.original_msrp,1)
        expected_floor=min(0.10 + age*0.055 + min(v.mileage/100000*0.20,0.12),0.38)
        if depreciation < expected_floor:
            value = min(value, 50.0)
            cautions.append("Used price has not depreciated enough for its age/mileage")
            reason.append("ORIGINAL_MSRP_DISCOUNT_WEAK")
        else:
            value = min(value, 62.0)

    # RELIABILITY — exact model rating wins; brand prior only fills missing evidence.
    brand=50 + (BRAND_BASELINES.get(v.make.lower(), 75)-75)*0.20
    reliability = clamp((v.reliability*10 if v.reliability is not None else brand))
    if v.reliability is not None and v.reliability >= 8.5:
        positives.append("Strong model/powertrain reliability profile")
        reason.append("RELIABILITY_STRONG")
    elif v.reliability is not None and v.reliability < 6.5:
        cautions.append("Below-average reliability profile")
        reason.append("RELIABILITY_WEAK")

    # HISTORY
    history=55.0
    if v.title_status == "clean": history += 10; positives.append("Clean title reported"); reason.append("TITLE_CLEAN")
    elif v.title_status != "unknown": history -= 28; cautions.append(f"{v.title_status.title()} title"); reason.append("TITLE_BRANDED")
    if v.accidents == 0: history += 10; positives.append("No reported accidents found"); reason.append("ACCIDENTS_ZERO_REPORTED")
    elif v.accidents is not None:
        penalty=min(v.accidents*8,24)
        if v.accident_severity == "severe": penalty += 18
        elif v.accident_severity == "moderate": penalty += 8
        history -= penalty; cautions.append(f"{v.accidents} reported accident(s)"); reason.append("ACCIDENT_HISTORY")
    if v.structural_damage is True: history -= 28; cautions.append("Structural damage reported"); reason.append("STRUCTURAL_DAMAGE")
    if v.airbag_deployment is True: history -= 12; cautions.append("Airbag deployment reported"); reason.append("AIRBAG_DEPLOYMENT")
    if v.rental_or_fleet is True: history -= 7; cautions.append("Rental/fleet use reported"); reason.append("RENTAL_FLEET")
    if v.owners == 1: history += 5; positives.append("One-owner history"); reason.append("ONE_OWNER")
    elif v.owners is not None and v.owners >= 3: history -= min((v.owners-2)*5,15); cautions.append(f"{v.owners} owners"); reason.append("MULTIPLE_OWNERS")
    history=clamp(history)

    # MAINTENANCE
    maintenance=50.0
    if v.service_records is not None:
        if v.service_records >= 10: maintenance += 10; positives.append("Substantial service-history evidence"); reason.append("SERVICE_HISTORY_STRONG")
        elif v.service_records <= 2: maintenance -= 7
    if v.maintenance_gap is True: maintenance -= 12; cautions.append("Gap in available maintenance records"); reason.append("SERVICE_GAP")
    if v.maintenance_cost_index is not None: maintenance -= max(0, (v.maintenance_cost_index-1)*18)
    maintenance=clamp(maintenance)

    # COST
    cost=50.0
    if v.mpg_combined is not None:
        cost += clamp((v.mpg_combined-20)*1.4, -12, 16)
        if v.mpg_combined >= 30: positives.append("Good fuel economy")
        elif v.mpg_combined < 20: cautions.append("High fuel consumption")
    if v.fuel_grade.lower() == "premium": cost -= 5
    cost=clamp(cost)

    # CONDITION / REPAIR
    repair_low, repair_high = repair_totals(v)
    condition=50.0
    for issue in v.repair_issues:
        p = {"Easy":3,"Moderate":6,"Difficult":12,"Very Difficult":18,"Specialist":20}[issue.difficulty]
        if issue.safety_critical: p += 8
        if issue.urgency == "Critical": p += 12
        elif issue.urgency == "High": p += 6
        condition -= p
    if repair_high:
        ratio=repair_high/max(v.price,1)
        condition -= min(ratio*120,25)
        cautions.append(f"Known/suspected repairs estimated at ${repair_low:,}–${repair_high:,}")
        reason.append("REPAIR_EXPOSURE")
    condition=clamp(condition)

    categories={
        "Value":round(value,1), "Reliability":round(reliability,1), "History":round(history,1),
        "Maintenance":round(maintenance,1), "Ownership cost":round(cost,1), "Condition":round(condition,1)
    }
    purchase=(
        value*WEIGHTS["value"] + reliability*WEIGHTS["reliability"] + history*WEIGHTS["history"] +
        maintenance*WEIGHTS["maintenance"] + cost*WEIGHTS["ownership_cost"] + condition*WEIGHTS["condition"]
    )

    # Confidence is data completeness, not vehicle quality.
    evidence=[v.vin, v.local_market_value, v.owners is not None, v.accidents is not None,
              v.title_status != "unknown", v.structural_damage is not None, v.service_records is not None,
              v.mpg_combined is not None, v.reliability is not None,
              v.original_msrp is not None, (v.latest_new_price is not None or v.comparable_new_price is not None)]
    confidence=100*(sum(bool(x) for x in evidence)/len(evidence))

    # Personal brand preference only affects Personal Match, not objective Purchase Score.
    brand_prefs={str(k).lower(): val for k,val in f.brand_preferences.items()}
    pref=brand_prefs.get(v.make.lower(), "neutral")
    pref_delta={"preferred":4,"neutral":0,"lower":-4,"excluded":-100}.get(pref,0)
    personal=clamp(purchase + pref_delta)

    if v.history_conflicts:
        cautions.insert(0,"Conflicting history: " + "; ".join(v.history_conflicts))
        reason.append("HISTORY_CONFLICT")
        purchase=min(purchase,49)
    critical = any(i.safety_critical or i.urgency=="Critical" for i in v.repair_issues)
    if critical:
        purchase=min(purchase,39)
        cautions.insert(0,"Safety-critical defect: do not drive before professional inspection/repair")
    missing_history = v.title_status=="unknown" or v.accidents is None or v.owners is None or v.structural_damage is None
    if missing_history or value_unverified: purchase=min(purchase,69)
    if used_too_close_to_new: purchase=min(purchase,69)
    if poor_deal: purchase=min(purchase,49)
    if v.structural_damage or v.airbag_deployment or v.title_status not in {"clean", "unknown"}: purchase=min(purchase,59)
    personal=clamp(purchase+pref_delta)
    if exclusions:
        recommendation="POOR VALUE" if poor_deal and len(exclusions)==1 else "EXCLUDED"
    elif critical:
        recommendation="AVOID"
    elif v.history_conflicts:
        recommendation="HISTORY CONFLICT"
    elif v.structural_damage is True or v.airbag_deployment is True or v.title_status in {"salvage", "rebuilt", "lemon", "other"}:
        recommendation="INSPECT FIRST"
    elif buy_new_instead:
        recommendation="BUY NEW INSTEAD" if new_reference == v.comparable_new_price and v.comparable_new_url and v.comparable_new_confidence == "verified" and new_price_fresh(v) else "NEGOTIATE"
    elif missing_history or (verification and not f.verified_history_only):
        recommendation="VERIFY HISTORY"
    elif v.local_market_value and v.price+repair_high > v.local_market_value*1.10:
        recommendation="POOR VALUE"
    elif not fresh(v) or "cached" in v.availability_status.lower():
        recommendation="VERIFY LISTING"
    elif f.radius_miles is not None and v.distance_miles is None:
        recommendation="VERIFY LOCATION"
    elif used_too_close_to_new:
        recommendation="NEGOTIATE"
    elif value_unverified:
        recommendation="VALUE CHECK"
    elif confidence < 50:
        recommendation="INSUFFICIENT DATA"
    elif v.repair_issues or v.reliability is None or v.service_records is None:
        recommendation="INSPECT FIRST"
    elif purchase >= 90: recommendation="STRONG BUY"
    elif purchase >= 82: recommendation="BUY"
    elif purchase >= 74: recommendation="NEGOTIATE"
    elif purchase >= 66: recommendation="INSPECT FIRST"
    elif purchase >= 58: recommendation="CONSIDER WITH CAUTION"
    else: recommendation="AVOID"

    return ScoreBreakdown(
        purchase_score=round(purchase,1), confidence_score=round(confidence,1), personal_match_score=round(personal,1),
        recommendation=recommendation, excluded=bool(exclusions), exclusion_reasons=exclusions,
        verification_reasons=verification, categories=categories, positives=positives[:6], cautions=cautions[:6], reason_codes=reason,
        repair_low=repair_low, repair_high=repair_high,
        effective_cost_low=v.price+repair_low, effective_cost_high=v.price+repair_high,
    )
