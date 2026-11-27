"""Bounded, read-only public source diagnostic. No browser fallback or retries."""
import json
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"_internal"))
from app import bulk_catalog as bc
from app.models import SearchFilters
from app.providers.live import TrueCarProvider, CarsComProvider, AutoTraderProvider, _cheap_matches

def probe(cls):
    provider=cls(timeout=8,page_limit=1)
    filters=SearchFilters(location="Las Vegas, NV",radius_miles=50,max_price=25000,min_year=2020)
    url=provider.search_url(filters)
    try:
        response=provider.fetcher.requests_fetch(url)
        parsed=provider._parse_search_page(response.html,url)
        listings=parsed[0] if isinstance(parsed,tuple) else parsed
        matching=[v for v in listings if _cheap_matches(v,filters)]
        return dict(source=provider.name,status="PARSED" if listings else "NO_PARSED_LISTINGS",parsed=len(listings),matching=len(matching),with_original_msrp=sum(bool(v.original_msrp or bc.lookup(v).get("original_msrp")) for v in matching),url=url)
    except Exception as e:
        return dict(source=provider.name,status="UNAVAILABLE",detail=str(e)[:200],url=url)

def catalog_probe():
    try:
        rows=bc.parse_csv(bc.download(bc.CSV_URL))
        years=Counter(r[0] for r in rows)
        return dict(source="Trimslate",status="PARSED",usable_msrp_rows=len(rows),years=dict(sorted(years.items())))
    except Exception as e:
        return dict(source="Trimslate",status="UNAVAILABLE",detail=str(e)[:200])

if __name__=="__main__":
    with ThreadPoolExecutor(max_workers=4) as pool:
        tasks=[pool.submit(probe,c) for c in (TrueCarProvider,CarsComProvider,AutoTraderProvider)]
        tasks.append(pool.submit(catalog_probe))
        results=[t.result() for t in tasks]
    print(json.dumps(results,indent=2))
