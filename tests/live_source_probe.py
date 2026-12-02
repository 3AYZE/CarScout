"""Bounded, read-only public source diagnostic. No browser fallback or retries."""
import json
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"_internal"))
from app import bulk_catalog as bc
from app.bundled_prices import lookup as bundled_lookup
from app.models import SearchFilters
from app.providers.live import TrueCarProvider, CarsComProvider, AutoTraderProvider, _cheap_matches

def probe(cls,filters=None,label=None):
    provider=cls(timeout=8,page_limit=1)
    filters=filters or SearchFilters(location="Las Vegas, NV",radius_miles=50,max_price=25000,min_year=2020)
    url=provider.search_url(filters)
    try:
        response=provider.fetcher.requests_fetch(url)
        parsed=provider._parse_search_page(response.html,url)
        listings=parsed[0] if isinstance(parsed,tuple) else parsed
        matching=[v for v in listings if _cheap_matches(v,filters)]
        references=[(v,bc.merge(bundled_lookup(v),bc.lookup(v)) or {}) for v in matching]
        missing=Counter(f"{v.year} {v.make} {v.model}" for v,r in references if not (v.original_msrp or r.get("original_msrp")))
        return dict(source=label or provider.name,status="PARSED" if listings else "NO_PARSED_LISTINGS",parsed=len(listings),matching=len(matching),with_original_msrp=sum(bool(v.original_msrp or r.get("original_msrp")) for v,r in references),with_latest_msrp=sum(bool(v.latest_new_price or r.get("latest_new_price")) for v,r in references),missing_original_models=dict(missing.most_common()),url=url)
    except Exception as e:
        return dict(source=label or provider.name,status="UNAVAILABLE",detail=str(e)[:200],url=url)

def catalog_probe():
    try:
        rows,counts=bc.csv_import_report(bc.download(bc.CSV_URL))
        years=Counter(r[0] for r in rows)
        return dict(source="Trimslate",status="PARSED" if rows else "NO_USABLE_MSRP",coverage=counts,years=dict(sorted(years.items())))
    except Exception as e:
        return dict(source="Trimslate",status="UNAVAILABLE",detail=str(e)[:200])

if __name__=="__main__":
    with ThreadPoolExecutor(max_workers=4) as pool:
        tasks=[pool.submit(probe,c) for c in (TrueCarProvider,CarsComProvider,AutoTraderProvider)]
        tasks.append(pool.submit(catalog_probe))
        tasks.append(pool.submit(probe,TrueCarProvider,SearchFilters(location="Las Vegas, NV",radius_miles=50,makes=["Ford"],models=["Mustang"],vehicle_category="Sports / Performance"),"TrueCar targeted Mustang"))
        tasks.append(pool.submit(probe,TrueCarProvider,SearchFilters(location="Las Vegas, NV",radius_miles=50,body_style="Coupe"),"TrueCar targeted coupe"))
        results=[t.result() for t in tasks]
    print(json.dumps(results,indent=2))
