from __future__ import annotations

import json
import re
import time
import io
from dataclasses import dataclass, asdict
from datetime import date
from typing import Iterable
from urllib.parse import quote_plus, urlparse, parse_qs, unquote
from xml.etree import ElementTree as ET

from bs4 import BeautifulSoup
from pypdf import PdfReader

from .models import VehicleListing
from .bundled_prices import lookup as bundled_lookup
from . import bulk_catalog
from .vehicle_identity import normalize_model_trim, is_known_discontinued
from .providers.browser_fetch import HybridFetcher
from . import store

CURRENT_YEAR = date.today().year
UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "Chrome/124 Safari/537.36"
}

# Free, public source priority. No paid API or cloud AI is required.
OFFICIAL_DOMAINS = {
    "toyota": ["toyota.com", "pressroom.toyota.com"],
    "lexus": ["lexus.com", "pressroom.lexus.com"],
    "honda": ["automobiles.honda.com", "hondanews.com"],
    "acura": ["acura.com", "acuranews.com"],
    "bmw": ["bmwusa.com"],
    "mercedes benz": ["mbusa.com", "media.mbusa.com"],
    "audi": ["audiusa.com", "media.audiusa.com"],
    "volkswagen": ["vw.com", "media.vw.com"],
    "ford": ["ford.com", "media.ford.com"],
    "chevrolet": ["chevrolet.com", "media.chevrolet.com"],
    "cadillac": ["cadillac.com", "media.cadillac.com"],
    "gmc": ["gmc.com", "media.gmc.com"],
    "buick": ["buick.com", "media.buick.com"],
    "kia": ["kia.com", "kiamedia.com"],
    "hyundai": ["hyundaiusa.com", "hyundainews.com"],
    "genesis": ["genesis.com", "genesisnewsusa.com"],
    "mazda": ["mazdausa.com", "news.mazdausa.com"],
    "subaru": ["subaru.com", "media.subaru.com"],
    "nissan": ["nissanusa.com", "usa.nissannews.com"],
    "infiniti": ["infinitiusa.com", "usa.infinitinews.com"],
    "volvo": ["volvocars.com", "media.volvocars.com"],
    "jeep": ["jeep.com", "stellantisnorthamerica.com"],
    "ram": ["ramtrucks.com", "stellantisnorthamerica.com"],
    "dodge": ["dodge.com", "stellantisnorthamerica.com"],
    "chrysler": ["chrysler.com", "stellantisnorthamerica.com"],
    "land rover": ["landroverusa.com", "media.landrover.com"],
    "jaguar": ["jaguarusa.com", "media.jaguar.com"],
    "mini": ["miniusa.com", "minipub-prod.bmwgroup.com"],
    "porsche": ["porsche.com", "newsroom.porsche.com"],
    "tesla": ["tesla.com"],
}

TRUSTED_DOMAINS = {
    "edmunds.com": 85,
    "kbb.com": 85,
    "caranddriver.com": 80,
    "motortrend.com": 78,
    "cars.com": 72,
    "carsdirect.com": 70,
}


def _norm(value: str) -> str:
    value = (value or "").lower()
    value = value.replace("4matic", "awd").replace("xdrive", "awd").replace("quattro", "awd")
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return " ".join(value.split())


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", _norm(value)).strip("_")


def legacy_catalog_key(v: VehicleListing) -> str:
    """v0.18 key retained only so verified older catalog rows remain readable."""
    make, model, trim = normalize_model_trim(v.make, v.model, v.trim)
    return "|".join([
        str(int(v.year)), _norm(make), _norm(model), _norm(trim),
        _norm(v.engine), _norm(v.drivetrain),
    ])


def catalog_key(v: VehicleListing) -> str:
    """Stable unique configuration key for research and long-lived price data.

    Vehicle names are canonicalized here so every caller—UI logs, retry state, queue,
    catalog, and research workers—refers to the same configuration. Engine text from
    marketplace cards is excluded because it is often missing or worded differently.
    Recognized fuel type and drivetrain remain because configuration prices differ.
    """
    make, model, trim = normalize_model_trim(v.make, v.model, v.trim)
    parts=[str(int(v.year)), _norm(make), _norm(model), _norm(trim), _norm(v.drivetrain)]
    fuel=bulk_catalog.configuration_fuel(model,trim,v.engine)
    if fuel: parts.append("fuel="+fuel)
    return "|".join(parts)


def trim_key(v: VehicleListing) -> str:
    """Year/make/model/trim fallback when drivetrain is missing from a listing."""
    make, model, trim = normalize_model_trim(v.make, v.model, v.trim)
    parts=[str(int(v.year)), _norm(make), _norm(model), _norm(trim), ""]
    fuel=bulk_catalog.configuration_fuel(model,trim,v.engine)
    if fuel: parts.append("fuel="+fuel)
    return "|".join(parts)


def model_base_key(v: VehicleListing) -> str:
    make, model, _trim = normalize_model_trim(v.make, v.model, v.trim)
    return "|".join([str(int(v.year)), _norm(make), _norm(model), "", ""])


def market_key(v: VehicleListing) -> str:
    return "|".join([
        _norm(v.make), _norm(v.model), _norm(v.trim), _norm(v.drivetrain),
        _norm(v.search_location), str(v.search_radius_miles or ""),
        bulk_catalog.configuration_fuel(v.model,v.trim,v.engine),
    ])


def _money_values(text: str) -> list[int]:
    out=[]
    for m in re.finditer(r"\$\s*([0-9]{2,3}(?:,[0-9]{3})+)", text or ""):
        try:
            val=int(m.group(1).replace(",", ""))
        except Exception:
            continue
        if 9000 <= val <= 350000:
            out.append(val)
    return out


def _tokens(value: str) -> set[str]:
    stop={"the","a","an","new","used","msrp","price","starting","base","model","trim","awd","fwd","rwd"}
    return {x for x in _norm(value).split() if len(x) > 1 and x not in stop}


def _host(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower().removeprefix("www.")
    except Exception:
        return ""


def _unwrap_search_url(url: str) -> str:
    """Best-effort conversion of search-engine tracking links to their destination.

    Bing sometimes emits /ck/a links rather than the publisher URL.  Candidate
    authority/relevance must be scored against the publisher host, not bing.com.
    """
    raw=(url or "").strip()
    if not raw:
        return ""
    try:
        parsed=urlparse(raw)
        host=(parsed.hostname or "").lower()
        if host.endswith("bing.com"):
            qs=parse_qs(parsed.query)
            for key in ("u","url","r","target"):
                vals=qs.get(key) or []
                for val in vals:
                    v=unquote(val)
                    # Bing's u parameter is commonly prefixed with a1 + base64url.
                    if v.startswith("a1") and len(v)>10:
                        import base64
                        enc=v[2:]
                        try:
                            enc += "=" * ((4-len(enc)%4)%4)
                            dec=base64.urlsafe_b64decode(enc.encode()).decode("utf-8","ignore")
                            if dec.startswith("http"):
                                return dec
                        except Exception:
                            pass
                    if v.startswith("http"):
                        return v
        return raw
    except Exception:
        return raw


def _domain_matches(host: str, domains: Iterable[str]) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


@dataclass
class Evidence:
    value: int
    source_name: str
    source_url: str
    authority: int
    trim_match: float
    context: str = ""


# Small verified seed so common Toyota results work instantly on first launch. The
# research engine expands this catalog automatically as other configurations appear.
SEED_RECORDS = [
    # 2025 Corolla sedan -> 2026 equivalent
    dict(year=2025, make="Toyota", model="Corolla", trim="", original_msrp=22325,
         original_source="Toyota 2025 Corolla", original_url="https://prd.jsds.tms.aws.toyota.com/home/vehicles/corolla/2025/index.page",
         original_confidence="model_base", latest_model_year=2026, latest_model_trim="Corolla LE",
         latest_new_price=23125, latest_source="Toyota 2026 Corolla", latest_url="https://www.toyota.com/corolla/2026/",
         latest_confidence="model_base", latest_model_match="close"),
    dict(year=2025, make="Toyota", model="Corolla", trim="LE", original_msrp=22325,
         original_source="Toyota 2025 Corolla LE", original_url="https://prd.jsds.tms.aws.toyota.com/home/vehicles/corolla/2025/index.page",
         original_confidence="verified", latest_model_year=2026, latest_model_trim="Corolla LE",
         latest_new_price=23125, latest_source="Toyota 2026 Corolla LE", latest_url="https://www.toyota.com/corolla/2026/",
         latest_confidence="verified", latest_model_match="exact"),
    dict(year=2025, make="Toyota", model="Corolla", trim="SE", original_msrp=24765,
         original_source="Toyota 2025 Corolla SE", original_url="https://prd.jsds.tms.aws.toyota.com/home/vehicles/corolla/2025/index.page",
         original_confidence="verified", latest_model_year=2026, latest_model_trim="Corolla SE",
         latest_new_price=25565, latest_source="Toyota 2026 Corolla SE", latest_url="https://www.toyota.com/corolla/2026/",
         latest_confidence="verified", latest_model_match="exact"),
    dict(year=2025, make="Toyota", model="Corolla", trim="XSE", original_msrp=28040,
         original_source="Toyota 2025 Corolla XSE", original_url="https://prd.jsds.tms.aws.toyota.com/home/vehicles/corolla/2025/index.page",
         original_confidence="verified", latest_model_year=2026, latest_model_trim="Corolla XSE",
         latest_new_price=28840, latest_source="Toyota 2026 Corolla XSE", latest_url="https://www.toyota.com/corolla/2026/",
         latest_confidence="verified", latest_model_match="exact"),
    # 2026 Corolla
    dict(year=2026, make="Toyota", model="Corolla", trim="", original_msrp=23125,
         original_source="Toyota 2026 Corolla", original_url="https://www.toyota.com/corolla/2026/",
         original_confidence="model_base", latest_model_year=2026, latest_model_trim="Corolla LE",
         latest_new_price=23125, latest_source="Toyota 2026 Corolla", latest_url="https://www.toyota.com/corolla/2026/",
         latest_confidence="model_base", latest_model_match="close"),
    dict(year=2026, make="Toyota", model="Corolla", trim="LE", original_msrp=23125,
         original_source="Toyota 2026 Corolla LE", original_url="https://www.toyota.com/corolla/2026/",
         original_confidence="verified", latest_model_year=2026, latest_model_trim="Corolla LE",
         latest_new_price=23125, latest_source="Toyota 2026 Corolla LE", latest_url="https://www.toyota.com/corolla/2026/",
         latest_confidence="verified", latest_model_match="exact"),
    dict(year=2026, make="Toyota", model="Corolla", trim="SE", original_msrp=25565,
         original_source="Toyota 2026 Corolla SE", original_url="https://www.toyota.com/corolla/2026/",
         original_confidence="verified", latest_model_year=2026, latest_model_trim="Corolla SE",
         latest_new_price=25565, latest_source="Toyota 2026 Corolla SE", latest_url="https://www.toyota.com/corolla/2026/",
         latest_confidence="verified", latest_model_match="exact"),
    dict(year=2026, make="Toyota", model="Corolla", trim="XSE", original_msrp=28840,
         original_source="Toyota 2026 Corolla XSE", original_url="https://www.toyota.com/corolla/2026/",
         original_confidence="verified", latest_model_year=2026, latest_model_trim="Corolla XSE",
         latest_new_price=28840, latest_source="Toyota 2026 Corolla XSE", latest_url="https://www.toyota.com/corolla/2026/",
         latest_confidence="verified", latest_model_match="exact"),
    # 2025 Corolla Hatchback -> 2026 equivalent
    dict(year=2025, make="Toyota", model="Corolla Hatchback", trim="", original_msrp=23780,
         original_source="Toyota 2025 Corolla Hatchback", original_url="https://prd.jsds.tms.aws.toyota.com/home/vehicles/corollahatchback/2025/index.page",
         original_confidence="model_base", latest_model_year=2026, latest_model_trim="Corolla Hatchback SE",
         latest_new_price=24580, latest_source="Toyota 2026 Corolla Hatchback", latest_url="https://prd.jsds.tms.aws.toyota.com/home/vehicles/corollahatchback/2026/index.page",
         latest_confidence="model_base", latest_model_match="close"),
    dict(year=2025, make="Toyota", model="Corolla Hatchback", trim="SE", original_msrp=23780,
         original_source="Toyota 2025 Corolla Hatchback SE", original_url="https://prd.jsds.tms.aws.toyota.com/home/vehicles/corollahatchback/2025/index.page",
         original_confidence="verified", latest_model_year=2026, latest_model_trim="Corolla Hatchback SE",
         latest_new_price=24580, latest_source="Toyota 2026 Corolla Hatchback SE", latest_url="https://prd.jsds.tms.aws.toyota.com/home/vehicles/corollahatchback/2026/index.page",
         latest_confidence="verified", latest_model_match="exact"),
    dict(year=2025, make="Toyota", model="Corolla Hatchback", trim="XSE", original_msrp=27080,
         original_source="Toyota 2025 Corolla Hatchback XSE", original_url="https://prd.jsds.tms.aws.toyota.com/home/vehicles/corollahatchback/2025/index.page",
         original_confidence="verified", latest_model_year=2026, latest_model_trim="Corolla Hatchback XSE",
         latest_new_price=27575, latest_source="Toyota 2026 Corolla Hatchback XSE", latest_url="https://prd.jsds.tms.aws.toyota.com/home/vehicles/corollahatchback/2026/index.page",
         latest_confidence="verified", latest_model_match="exact"),
    dict(year=2026, make="Toyota", model="Corolla Hatchback", trim="", original_msrp=24580,
         original_source="Toyota 2026 Corolla Hatchback", original_url="https://prd.jsds.tms.aws.toyota.com/home/vehicles/corollahatchback/2026/index.page",
         original_confidence="model_base", latest_model_year=2026, latest_model_trim="Corolla Hatchback SE",
         latest_new_price=24580, latest_source="Toyota 2026 Corolla Hatchback", latest_url="https://prd.jsds.tms.aws.toyota.com/home/vehicles/corollahatchback/2026/index.page",
         latest_confidence="model_base", latest_model_match="close"),
    dict(year=2026, make="Toyota", model="Corolla Hatchback", trim="SE", original_msrp=24580,
         original_source="Toyota 2026 Corolla Hatchback SE", original_url="https://prd.jsds.tms.aws.toyota.com/home/vehicles/corollahatchback/2026/index.page",
         original_confidence="verified", latest_model_year=2026, latest_model_trim="Corolla Hatchback SE",
         latest_new_price=24580, latest_source="Toyota 2026 Corolla Hatchback SE", latest_url="https://prd.jsds.tms.aws.toyota.com/home/vehicles/corollahatchback/2026/index.page",
         latest_confidence="verified", latest_model_match="exact"),
    dict(year=2026, make="Toyota", model="Corolla Hatchback", trim="XSE", original_msrp=27575,
         original_source="Toyota 2026 Corolla Hatchback XSE", original_url="https://prd.jsds.tms.aws.toyota.com/home/vehicles/corollahatchback/2026/index.page",
         original_confidence="verified", latest_model_year=2026, latest_model_trim="Corolla Hatchback XSE",
         latest_new_price=27575, latest_source="Toyota 2026 Corolla Hatchback XSE", latest_url="https://prd.jsds.tms.aws.toyota.com/home/vehicles/corollahatchback/2026/index.page",
         latest_confidence="verified", latest_model_match="exact"),
    # Corolla Cross model-base references. Exact trim is still researched when the
    # listing/VIN exposes one; these verified manufacturer base prices prevent a common
    # Toyota result from remaining blank when trim metadata is absent.
    dict(year=2022, make="Toyota", model="Corolla Cross", trim="", original_msrp=22195,
         original_source="Toyota USA Newsroom · 2022 Corolla Cross", original_url="https://pressroom.toyota.com/toyota-corolla-cross-all-new-body-style-adds-utility-fun/",
         original_confidence="model_base", latest_model_year=2026, latest_model_trim="Corolla Cross L",
         latest_new_price=25335, latest_source="Toyota 2026 Corolla Cross", latest_url="https://www.toyota.com/corollacross/",
         latest_confidence="model_base", latest_model_match="close"),
    dict(year=2026, make="Toyota", model="Corolla Cross", trim="", original_msrp=25335,
         original_source="Toyota 2026 Corolla Cross", original_url="https://www.toyota.com/corollacross/",
         original_confidence="model_base", latest_model_year=2026, latest_model_trim="Corolla Cross L",
         latest_new_price=25335, latest_source="Toyota 2026 Corolla Cross", latest_url="https://www.toyota.com/corollacross/",
         latest_confidence="model_base", latest_model_match="close"),
]


class VehicleCatalog:
    def __init__(self):
        self.ensure_seeded()

    def ensure_seeded(self):
        if store.get_setting("vehicle_catalog_seed_version", 0) >= 3:
            return
        for rec in SEED_RECORDS:
            v = VehicleListing(
                id="seed", year=rec["year"], make=rec["make"], model=rec["model"], trim=rec.get("trim", ""),
                price=0, mileage=0,
            )
            payload = {
                "year": rec["year"], "make": rec["make"], "model": rec["model"], "trim": rec.get("trim", ""),
                "original_msrp": rec.get("original_msrp"),
                "original_msrp_source": rec.get("original_source", ""),
                "original_msrp_source_url": rec.get("original_url", ""),
                "original_msrp_confidence": rec.get("original_confidence", "unknown"),
                "latest_model_year": rec.get("latest_model_year"),
                "latest_model_trim": rec.get("latest_model_trim", ""),
                "latest_new_price": rec.get("latest_new_price"),
                "latest_new_price_source": rec.get("latest_source", ""),
                "latest_new_price_source_url": rec.get("latest_url", ""),
                "latest_new_price_confidence": rec.get("latest_confidence", "unknown"),
                "latest_model_match": rec.get("latest_model_match", "unknown"),
                "status": "verified_seed",
                "evidence": [],
            }
            store.set_vehicle_reference(catalog_key(v), payload)
        store.set_setting("vehicle_catalog_seed_version", 3)

    def get(self, v: VehicleListing) -> dict | None:
        payload=bulk_catalog.merge(self._legacy_get(v), bulk_catalog.lookup(v))
        make,model,_=normalize_model_trim(v.make,v.model,v.trim)
        discontinued,end=is_known_discontinued(make,model,date.today().year)
        if discontinued:
            payload=dict(payload or {})
            for field in ("latest_new_price","latest_new_price_source","latest_new_price_source_url","latest_model_trim"):
                payload.pop(field,None)
            payload.update(latest_model_year=end,latest_model_match="discontinued",latest_new_price_confidence="unknown")
        return payload

    def _legacy_get(self, v: VehicleListing) -> dict | None:
        bundled = bundled_lookup(v)
        if bundled:
            # A previously verified exact trim can refine a starting-price reference,
            # but cannot replace a newer bundled model year with an older one.
            stored = store.get_vehicle_reference(catalog_key(v)) or {}
            for prefix, value in (("original_msrp", "original_msrp"), ("latest_new_price", "latest_new_price")):
                if stored.get(value) and (not bundled.get(value) or (
                    bundled.get(prefix+"_confidence") == "model_base" and stored.get(prefix+"_confidence") == "verified"
                    and (prefix == "original_msrp" or (stored.get("latest_model_year") or 0) >= (bundled.get("latest_model_year") or 0)))):
                    for k in (value, prefix+"_source", prefix+"_source_url", prefix+"_confidence"):
                        if k in stored: bundled[k] = stored[k]
                    if prefix == "latest_new_price":
                        for k in ("latest_model_year", "latest_model_trim", "latest_model_match"):
                            if k in stored: bundled[k] = stored[k]
            return bundled
        exact = store.get_vehicle_reference(catalog_key(v))
        if exact and (exact.get("original_msrp") or exact.get("latest_new_price")):
            payload=dict(exact); payload["catalog_match"]="configuration_key"; return payload
        legacy = store.get_vehicle_reference(legacy_catalog_key(v))
        if legacy and (legacy.get("original_msrp") or legacy.get("latest_new_price")):
            payload=dict(legacy); payload["catalog_match"]="legacy_v018_key"; return payload
        trim_match = store.get_vehicle_reference(trim_key(v))
        if trim_match and (trim_match.get("original_msrp") or trim_match.get("latest_new_price")):
            payload=dict(trim_match); payload["catalog_match"]="trim_key"
            if v.drivetrain:
                if payload.get("original_msrp"): payload["original_msrp_confidence"] = "model_base"
                if payload.get("latest_new_price"): payload["latest_new_price_confidence"] = "model_base"; payload["latest_model_match"] = "approximate"
            return payload
        # A fuel-unspecified model-base row is not an identified hybrid/EV reference.
        if bulk_catalog.configuration_fuel(v.model,v.trim,v.engine): return None
        base = store.get_vehicle_reference(model_base_key(v))
        if base and (base.get("original_msrp") or base.get("latest_new_price")):
            payload = dict(base)
            # Do not overstate a model-base fallback as exact trim data.
            if payload.get("original_msrp"):
                payload["original_msrp_confidence"] = "model_base"
            if payload.get("latest_new_price"):
                payload["latest_new_price_confidence"] = "model_base"
                payload["latest_model_match"] = "approximate"
            payload["catalog_fallback"] = "model_base"
            payload["catalog_match"] = "model_base"
            return payload
        return None

    def save(self, v: VehicleListing, payload: dict):
        stable = {
            "year": v.year, "make": v.make, "model": v.model, "trim": v.trim,
            "original_msrp": payload.get("original_msrp"),
            "original_msrp_source": payload.get("original_msrp_source", ""),
            "original_msrp_source_url": payload.get("original_msrp_source_url", ""),
            "original_msrp_confidence": payload.get("original_msrp_confidence", "unknown"),
            "latest_model_year": payload.get("latest_model_year"),
            "latest_model_trim": payload.get("latest_model_trim", ""),
            "latest_new_price": payload.get("latest_new_price"),
            "latest_new_price_source": payload.get("latest_new_price_source", ""),
            "latest_new_price_source_url": payload.get("latest_new_price_source_url", ""),
            "latest_new_price_confidence": payload.get("latest_new_price_confidence", "unknown"),
            "latest_model_match": payload.get("latest_model_match", "unknown"),
            "status": payload.get("status", "partial"),
            "evidence": payload.get("evidence", []),
            "research_note": payload.get("research_note", ""),
        }
        if stable["original_msrp"] or stable["latest_new_price"]:
            store.set_vehicle_reference(catalog_key(v), stable)
            # Also save the normalized trim-level key so listings that express the same
            # trim with different engine/drivetrain text reuse the same reference.
            if (v.trim or "").strip() and not v.drivetrain:
                store.set_vehicle_reference(trim_key(v), stable)
            # If the lookup only achieved model-base confidence, also publish a model
            # base key so sibling trims can use it as a clearly labeled fallback.
            if not v.trim and not bulk_catalog.configuration_fuel(v.model,v.trim,v.engine):
                store.set_vehicle_reference(model_base_key(v), stable)



@dataclass
class SearchCandidate:
    text: str
    url: str
    authority: int
    relevance: float
    trim_match: float
    query: str = ""


class PublicVehicleResearchAgent:
    """Bounded free research for stable MSRP/model-year reference data.

    v0.20 strengthens *discovery* before *price extraction* and stores the resulting evidence by unique vehicle configuration. Search results are
    useful even when the snippet does not contain a dollar value: CarScout follows a
    small number of trusted result URLs, extracts MSRP evidence from the actual page,
    caches the parsed page locally, and reuses it across every matching listing.
    """

    def __init__(self, timeout: int = 6):
        self.fetcher = HybridFetcher(UA, timeout=timeout, profile_name="vehicle-research")
        self.search_base = "https://www.bing.com/search"
        self._blocked_hosts: dict[str, str] = {}

    def _brand_domains(self, make: str) -> list[str]:
        return OFFICIAL_DOMAINS.get(_norm(make), [])

    def _authority(self, url: str, make: str) -> int:
        host = _host(url)
        official = self._brand_domains(make)
        if _domain_matches(host, official):
            return 100
        for dom, score in TRUSTED_DOMAINS.items():
            if host == dom or host.endswith("." + dom):
                return score
        if host.endswith(".gov"):
            return 95
        return 35

    @staticmethod
    def _rss_items(xml_text: str) -> list[tuple[str, str]]:
        out=[]
        try:
            root=ET.fromstring(xml_text or "")
        except Exception:
            return out
        for item in root.findall(".//item")[:20]:
            title=(item.findtext("title") or "").strip()
            desc=(item.findtext("description") or "").strip()
            link=(item.findtext("link") or "").strip()
            text=re.sub(r"\s+", " ", BeautifulSoup(title+" "+desc, "html.parser").get_text(" ", strip=True))
            if text:
                out.append((text,link))
        return out

    @staticmethod
    def _html_items(html: str) -> list[tuple[str, str]]:
        soup=BeautifulSoup(html or "", "html.parser")
        out=[]; seen=set()
        nodes=(soup.select("li.b_algo") or soup.select(".b_algo") or soup.select("#b_results > li") or soup.find_all(["article","li"], limit=40))
        for node in nodes[:30]:
            text=re.sub(r"\s+", " ", node.get_text(" ", strip=True))
            a=node.find("a", href=True)
            href=str(a.get("href") or "") if a else ""
            key=(text[:220],href)
            if text and key not in seen:
                seen.add(key); out.append((text,href))
        if len(out) < 3:
            for a in soup.find_all("a", href=True):
                href=str(a.get("href") or "")
                if not href.startswith("http"):
                    continue
                node=a.parent or a
                text=re.sub(r"\s+", " ", node.get_text(" ", strip=True))
                if not (30 <= len(text) <= 1400):
                    continue
                key=(text[:220],href)
                if key not in seen:
                    seen.add(key); out.append((text,href))
                if len(out) >= 30:
                    break
        return out

    def _search_html(self, query: str, *, allow_browser: bool, diagnostics: list[dict] | None = None, force_browser: bool=False) -> list[tuple[str,str]]:
        url=f"{self.search_base}?q={quote_plus(query)}&count=10&setlang=en-us"
        started=time.monotonic()
        try:
            result=self.fetcher.fetch(url,allow_browser=allow_browser,force_browser=force_browser,memory_cache_seconds=1800)
            out=[(text,_unwrap_search_url(href)) for text,href in self._html_items(result.html or "")]
        except Exception as exc:
            if diagnostics is not None:
                diagnostics.append({
                    "stage":"web_search","source":"Bing Browser" if force_browser else "Bing HTML","status":"error","detail":str(exc)[:600],
                    "url":url,"query":query,"elapsed":round(time.monotonic()-started,3),
                    "browser_allowed":bool(allow_browser),
                })
            return []
        if diagnostics is not None:
            diagnostics.append({
                "stage":"web_search","source":"Bing Browser" if result.mode=="browser" else "Bing HTML","status":"ok" if out else "no_candidates",
                "detail":f"fetch={result.mode}; bytes={len(result.html or ''):,}; items={len(out)}",
                "url":result.final_url or url,"query":query,"elapsed":round(time.monotonic()-started,3),
                "browser_allowed":bool(allow_browser),
            })
        return out

    def _search_duckduckgo(self, query: str, *, diagnostics: list[dict] | None = None) -> list[tuple[str,str]]:
        url=f"https://html.duckduckgo.com/html/?q={quote_plus(query)}"
        started=time.monotonic()
        try:
            result=self.fetcher.fetch(url,allow_browser=False,memory_cache_seconds=1800)
            soup=BeautifulSoup(result.html or "", "html.parser")
            out=[]
            for node in soup.select(".result")[:15]:
                a=node.select_one("a.result__a") or node.find("a",href=True)
                if not a:
                    continue
                href=str(a.get("href") or "")
                # DuckDuckGo redirect links carry uddg=<destination>.
                try:
                    p=urlparse(href)
                    uddg=(parse_qs(p.query).get("uddg") or [""])[0]
                    if uddg:
                        href=unquote(uddg)
                except Exception:
                    pass
                text=re.sub(r"\s+"," ",node.get_text(" ",strip=True))
                if text and href:
                    out.append((text,_unwrap_search_url(href)))
            if diagnostics is not None:
                diagnostics.append({"stage":"web_search","source":"DuckDuckGo HTML","status":"ok" if out else "no_candidates",
                                    "detail":f"fetch={result.mode}; bytes={len(result.html or ''):,}; items={len(out)}",
                                    "url":result.final_url or url,"query":query,"elapsed":round(time.monotonic()-started,3),"browser_allowed":False})
            return out
        except Exception as exc:
            if diagnostics is not None:
                diagnostics.append({"stage":"web_search","source":"DuckDuckGo HTML","status":"error","detail":str(exc)[:600],
                                    "url":url,"query":query,"elapsed":round(time.monotonic()-started,3),"browser_allowed":False})
            return []

    def _search(self, query: str, *, allow_browser: bool, diagnostics: list[dict] | None = None) -> list[tuple[str, str]]:
        rss_url=f"{self.search_base}?q={quote_plus(query)}&format=rss&count=10&setlang=en-us"
        started=time.monotonic()
        out=[]
        try:
            result=self.fetcher.fetch(rss_url,allow_browser=False,memory_cache_seconds=1800)
            out=[(text,_unwrap_search_url(href)) for text,href in self._rss_items(result.html or "")]
            if diagnostics is not None:
                diagnostics.append({
                    "stage":"web_search","source":"Bing RSS","status":"ok" if out else "no_candidates",
                    "detail":f"fetch={result.mode}; bytes={len(result.html or ''):,}; items={len(out)}",
                    "url":result.final_url or rss_url,"query":query,
                    "elapsed":round(time.monotonic()-started,3),"browser_allowed":False,
                })
                if out:
                    diagnostics.append({"stage":"search_preview","source":"Bing RSS","status":"info",
                                        "detail":" | ".join(f"{_host(href) or '?'} :: {text[:160]}" for text,href in out[:5]),
                                        "url":"","query":query})
        except Exception as exc:
            if diagnostics is not None:
                diagnostics.append({
                    "stage":"web_search","source":"Bing RSS","status":"error","detail":str(exc)[:600],
                    "url":rss_url,"query":query,"elapsed":round(time.monotonic()-started,3),"browser_allowed":False,
                })
        return out

    def _queries(self, v: VehicleListing, year: int) -> list[str]:
        """Generate bounded research queries similar to a human vehicle-price search.

        Official manufacturer pages and pricing PDFs are deliberately searched first.
        Search results are only discovery hints; CarScout opens candidate pages and
        validates evidence before writing a price to the local catalog.
        """
        make,model,trim=normalize_model_trim(v.make,v.model,v.trim)
        official=self._brand_domains(make)
        phrase=f"{int(year)} {make} {model}" + (f" {trim}" if trim else "")
        queries=[]
        if official:
            primary=official[0]
            if trim:
                queries.append(f'site:{primary} "{int(year)} {make} {model}" "{trim}" MSRP')
            queries.append(f'site:{primary} "{int(year)} {make} {model}" pricing MSRP')
            queries.append(f'site:{primary} "{int(year)} {make} {model}" filetype:pdf pricing')
            if len(official) > 1:
                queries.append(f'site:{official[1]} "{int(year)} {make} {model}" pricing')
        if trim:
            queries.append(f'"{phrase}" MSRP')
        queries.extend([
            f'"{int(year)} {make} {model}" MSRP pricing',
            f'"{int(year)} {make} {model}" pricing guide PDF',
        ])
        out=[]
        for q in queries:
            if q not in out:
                out.append(q)
        return out[:7]

    def _discover_candidates(self, v: VehicleListing, year: int, *, allow_browser: bool,
                             diagnostics: list[dict] | None = None) -> list[SearchCandidate]:
        make,model,trim=normalize_model_trim(v.make,v.model,v.trim)
        target=_tokens(f"{make} {model}")
        trim_tokens=_tokens(trim)
        official=self._brand_domains(make)
        found: dict[str, SearchCandidate] = {}

        def consider(rows, query: str):
            for text,href0 in rows:
                href=_unwrap_search_url(href0)
                if not href.startswith("http"):
                    continue
                host=_host(href)
                combined=text+" "+href.replace("/"," ").replace("-"," ")
                toks=_tokens(combined)
                base_overlap=len(target & toks)/max(1,len(target))
                authority=self._authority(href,make)
                official_hit=_domain_matches(host,official) if official else False
                trusted_hit=authority>=70
                year_match=(str(int(year)) in combined)
                # Search snippets frequently omit the year.  If a result comes from an
                # official/trusted automotive source and identifies the model, open it
                # and validate the year from the actual page instead of discarding it.
                min_overlap=0.38 if (official_hit or trusted_hit) else 0.60
                if base_overlap < min_overlap:
                    continue
                if not year_match and not (official_hit or trusted_hit):
                    continue
                trim_overlap=len(trim_tokens & toks)/max(1,len(trim_tokens)) if trim_tokens else 0.0
                relevance=base_overlap + (0.35*trim_overlap) + min(0.40,authority/280)
                if year_match:
                    relevance += 0.16
                if official_hit:
                    relevance += 0.22
                if any(x in _norm(text) for x in ("msrp","pricing","price","trim","brochure","specifications")):
                    relevance += 0.12
                candidate=SearchCandidate(text=text[:1200],url=href,authority=authority,
                                          relevance=relevance,trim_match=trim_overlap,query=query)
                prev=found.get(href)
                if prev is None or candidate.relevance > prev.relevance:
                    found[href]=candidate

        queries=self._queries(v,year)
        for query in queries:
            consider(self._search(query,allow_browser=False,diagnostics=diagnostics),query)

        # RSS often returns generic results even when the direct HTML search has the
        # actual pricing page.  If nothing survived validation, explicitly try HTML
        # rather than treating "10 RSS items" as a successful discovery.
        if not found and queries:
            fallback_queries=[]
            if trim:
                fallback_queries.append(f'"{int(year)} {make} {model} {trim}" MSRP')
            fallback_queries.append(f'"{int(year)} {make} {model}" MSRP')
            fallback_queries.append(f'{int(year)} {make} {model} pricing')
            for query in fallback_queries[:3]:
                consider(self._search_html(query,allow_browser=False,diagnostics=diagnostics),query)
                if found:
                    break

        # A second free search engine gives us independence from Bing layout/indexing.
        if not found:
            q=(f'"{int(year)} {make} {model}" "{trim}" MSRP' if trim else f'"{int(year)} {make} {model}" MSRP')
            consider(self._search_duckduckgo(q,diagnostics=diagnostics),q)

        # Strong/manual research must actually use the installed browser when the cheap
        # search paths returned irrelevant results.  v0.19 never reached this because
        # _search stopped as soon as RSS returned any items.
        if not found and allow_browser:
            q=(f'"{int(year)} {make} {model}" "{trim}" MSRP pricing' if trim else f'"{int(year)} {make} {model}" MSRP pricing')
            consider(self._search_html(q,allow_browser=True,force_browser=True,diagnostics=diagnostics),q)

        ordered=sorted(found.values(),key=lambda c:(c.relevance,c.authority,c.trim_match),reverse=True)
        if diagnostics is not None:
            diagnostics.append({
                "stage":"candidate_discovery","source":"CarScout","status":"found" if ordered else "not_found",
                "detail":f"year={year}; trusted/relevant page candidates={len(ordered)}; top=" +
                         ", ".join(f"{_host(c.url)}:{c.authority}:{c.relevance:.2f}" for c in ordered[:5]),
            })
        return ordered[:10]

    @staticmethod
    def _json_price_candidates(obj, path: str = "") -> list[dict]:
        out=[]
        if isinstance(obj, dict):
            for key,value in obj.items():
                kp=f"{path}.{key}" if path else str(key)
                nk=_norm(str(key)).replace(" ","")
                if nk in {"msrp","basemsrp","baseprice","startingmsrp","startingprice","suggestedretailprice","manufacturersuggestedretailprice"}:
                    vals=[]
                    if isinstance(value,(int,float)):
                        vals=[int(value)]
                    elif isinstance(value,str):
                        vals=_money_values(value)
                        if not vals:
                            try:
                                n=int(float(value.replace(",","").replace("$","")))
                                if 9000 <= n <= 350000: vals=[n]
                            except Exception:
                                pass
                    for val in vals:
                        if 9000 <= int(val) <= 350000:
                            out.append({"value":int(val),"context":kp,"kind":"structured_msrp"})
                out.extend(PublicVehicleResearchAgent._json_price_candidates(value,kp))
        elif isinstance(obj,list):
            for idx,value in enumerate(obj[:300]):
                out.extend(PublicVehicleResearchAgent._json_price_candidates(value,f"{path}[{idx}]"))
        return out

    @staticmethod
    def _extract_page_snapshot(html: str, final_url: str) -> dict:
        soup=BeautifulSoup(html or "", "html.parser")
        title=re.sub(r"\s+"," ",(soup.title.get_text(" ",strip=True) if soup.title else ""))[:500]
        text=re.sub(r"\s+"," ",soup.get_text(" ",strip=True))
        candidates=[]

        # Explicit structured MSRP keys in JSON/JSON-LD are high-value evidence.
        for script in soup.find_all("script"):
            raw=(script.string or script.get_text() or "").strip()
            if not raw or len(raw) > 5_000_000:
                continue
            typ=(script.get("type") or "").lower()
            if "json" not in typ and not raw.startswith(("{","[")):
                continue
            try:
                obj=json.loads(raw)
            except Exception:
                continue
            candidates.extend(PublicVehicleResearchAgent._json_price_candidates(obj))

        # Meta tags occasionally expose MSRP-specific values.
        for meta in soup.find_all("meta"):
            name=_norm(str(meta.get("name") or meta.get("property") or meta.get("itemprop") or ""))
            if "msrp" not in name and "suggested retail" not in name and "base price" not in name:
                continue
            content=str(meta.get("content") or "")
            vals=_money_values(content)
            if not vals:
                try:
                    n=int(float(content.replace(",","").replace("$","")))
                    vals=[n] if 9000 <= n <= 350000 else []
                except Exception:
                    vals=[]
            for val in vals:
                candidates.append({"value":val,"context":f"meta:{name}","kind":"meta_msrp"})

        # Structured rows/cards where the label and amount live together.
        for node in soup.find_all(["tr","li","article","section","div"]):
            try:
                nt=re.sub(r"\s+"," ",node.get_text(" ",strip=True))
            except Exception:
                continue
            if not (8 <= len(nt) <= 800) or "$" not in nt:
                continue
            low=_norm(nt)
            if not any(marker in low for marker in ("msrp","base msrp","starting msrp","starting at","suggested retail")):
                continue
            for val in _money_values(nt)[:8]:
                candidates.append({"value":val,"context":nt[:700],"kind":"visible_msrp"})

        # Pricing tables may put MSRP only in a column header, leaving individual rows
        # with just trim + price. Capture those rows and let the later evidence verifier
        # decide whether the trim/model match is strong enough.
        for row in soup.find_all("tr")[:800]:
            try:
                row_text=re.sub(r"\s+"," ",row.get_text(" ",strip=True))
            except Exception:
                continue
            vals=_money_values(row_text)
            if vals and 8 <= len(row_text) <= 1200:
                for val in vals[:6]:
                    candidates.append({"value":val,"context":row_text[:1000],"kind":"pricing_table_row"})

        # Manufacturer sites frequently embed pricing in JavaScript objects that are not
        # valid standalone JSON. Only explicit MSRP/base/starting-price keys are read.
        raw_html=(html or "")[:8_000_000]
        embedded_patterns=(
            r'(?i)["\']?(?:msrp|base[_ -]?msrp|base[_ -]?price|starting[_ -]?msrp|starting[_ -]?price)["\']?\s*[:=]\s*["\']?\$?\s*([0-9]{2,3}(?:,[0-9]{3})+)',
            r'(?i)(?:MSRP|Base MSRP|Starting MSRP)\s*(?:from|of|:|-)?\s*\$\s*([0-9]{2,3}(?:,[0-9]{3})+)',
        )
        for pat in embedded_patterns:
            for m in re.finditer(pat,raw_html):
                try:
                    val=int(m.group(1).replace(",",""))
                except Exception:
                    continue
                if 9000 <= val <= 350000:
                    ctx=BeautifulSoup(raw_html[max(0,m.start()-260):m.end()+420],"html.parser").get_text(" ",strip=True)
                    candidates.append({"value":val,"context":re.sub(r"\s+"," ",ctx)[:1000],"kind":"embedded_msrp"})
                if len(candidates) >= 260:
                    break
            if len(candidates) >= 260:
                break

        # Page-wide windows handle sites whose semantic layout is flattened.
        for pat in (r"Base MSRP",r"Starting MSRP",r"MSRP",r"Manufacturer.?s Suggested Retail Price",r"starting at"):
            for m in re.finditer(pat,text,re.I):
                win=text[max(0,m.start()-220):min(len(text),m.end()+360)]
                for val in _money_values(win)[:6]:
                    candidates.append({"value":val,"context":win[:700],"kind":"text_msrp"})
                if len(candidates) > 160:
                    break
            if len(candidates) > 160:
                break

        # Deduplicate without losing useful different contexts for one price.
        dedup=[]; seen=set()
        for item in candidates:
            try: value=int(item.get("value"))
            except Exception: continue
            if not (9000 <= value <= 350000): continue
            key=(value,_norm(item.get("context",""))[:240],item.get("kind",""))
            if key in seen: continue
            seen.add(key); dedup.append({"value":value,"context":str(item.get("context") or "")[:900],"kind":item.get("kind","")})
            if len(dedup)>=260: break

        years=sorted({int(y) for y in re.findall(r"\b(20\d{2}|19\d{2})\b",(title+" "+text[:200000])) if 1980 <= int(y) <= CURRENT_YEAR+2})
        return {"final_url":final_url,"title":title,"years":years,"candidates":dedup,"text_prefix":text[:5000]}

    @staticmethod
    def _extract_plain_snapshot(text: str, final_url: str, title: str = "") -> dict:
        text=re.sub(r"\s+"," ",text or " ")
        candidates=[]
        for pat in (r"Base MSRP",r"Starting MSRP",r"MSRP",r"Manufacturer.?s Suggested Retail Price",r"starting at"):
            for m in re.finditer(pat,text,re.I):
                win=text[max(0,m.start()-260):min(len(text),m.end()+440)]
                for val in _money_values(win)[:8]:
                    candidates.append({"value":val,"context":win[:900],"kind":"document_msrp"})
                if len(candidates)>180: break
            if len(candidates)>180: break
        dedup=[]; seen=set()
        for item in candidates:
            key=(item["value"],_norm(item["context"])[:260])
            if key in seen: continue
            seen.add(key); dedup.append(item)
        years=sorted({int(y) for y in re.findall(r"\b(20\d{2}|19\d{2})\b",(title+" "+text[:300000])) if 1980 <= int(y) <= CURRENT_YEAR+2})
        return {"final_url":final_url,"title":title[:500],"years":years,"candidates":dedup[:260],"text_prefix":text[:5000],"document":"pdf"}

    def _page_snapshot(self, url: str, *, allow_browser: bool, diagnostics: list[dict] | None = None) -> dict | None:
        host=_host(url)
        if host in self._blocked_hosts:
            if diagnostics is not None:
                diagnostics.append({"stage":"candidate_page","source":host or "web page","status":"session_disabled",
                                    "detail":f"Skipped after an earlier access block this session: {self._blocked_hosts[host]}","url":url})
            return None
        cached=store.get_research_page_cache(url,max_age_days=30)
        if cached and (cached.get("candidates") or []):
            if diagnostics is not None:
                diagnostics.append({"stage":"candidate_page","source":_host(url) or "web page","status":"cache_hit",
                                    "detail":f"cached price candidates={len(cached.get('candidates') or [])}","url":url})
            return cached
        started=time.monotonic()
        if urlparse(url).path.lower().endswith(".pdf"):
            try:
                r=self.fetcher.session.get(url,timeout=self.fetcher.timeout,allow_redirects=True)
                if r.status_code in {401,403,429,503}:
                    raise RuntimeError(f"HTTP {r.status_code}")
                r.raise_for_status()
                reader=PdfReader(io.BytesIO(r.content))
                pages=[]
                for page in reader.pages[:60]:
                    try:
                        pages.append(page.extract_text() or "")
                    except Exception:
                        continue
                    if sum(len(x) for x in pages) > 500000:
                        break
                snap=self._extract_plain_snapshot(" ".join(pages),r.url or url,title=(reader.metadata.title if reader.metadata else "") or "Pricing PDF")
                if snap.get("candidates"):
                    store.set_research_page_cache(url,snap)
                if diagnostics is not None:
                    diagnostics.append({"stage":"candidate_page","source":_host(r.url or url) or "PDF","status":"parsed_pdf",
                                        "detail":f"pages={min(len(reader.pages),60)}; price candidates={len(snap.get('candidates') or [])}",
                                        "url":r.url or url,"elapsed":round(time.monotonic()-started,3),"browser_allowed":False})
                return snap
            except Exception as exc:
                detail=str(exc)[:600]; low=detail.lower()
                if any(x in low for x in ("http 403","http 429","access/challenge","captcha","unusual traffic")) and host:
                    self._blocked_hosts[host]=detail[:240]
                if diagnostics is not None:
                    diagnostics.append({"stage":"candidate_page","source":host or "PDF","status":"error",
                                        "detail":detail,"url":url,"elapsed":round(time.monotonic()-started,3),"browser_allowed":False})
                return None
        try:
            result=self.fetcher.fetch(url,allow_browser=allow_browser,memory_cache_seconds=86400)
        except Exception as exc:
            if diagnostics is not None:
                diagnostics.append({"stage":"candidate_page","source":_host(url) or "web page","status":"error",
                                    "detail":str(exc)[:600],"url":url,"elapsed":round(time.monotonic()-started,3),
                                    "browser_allowed":bool(allow_browser)})
            detail=str(exc)[:600]
            low=detail.lower()
            if any(x in low for x in ("http 403","http 429","access/challenge","captcha","unusual traffic")) and host:
                self._blocked_hosts[host]=detail[:240]
            # Transient/access failures are intentionally NOT persisted in the page
            # cache. A future session/source change must be able to retry them.
            return None
        snap=self._extract_page_snapshot(result.html or "",result.final_url or url)
        if snap.get("candidates"):
            store.set_research_page_cache(url,snap)
        if diagnostics is not None:
            diagnostics.append({"stage":"candidate_page","source":_host(result.final_url or url) or "web page","status":"parsed",
                                "detail":f"fetch={result.mode}; html={len(result.html or ''):,} bytes; price candidates={len(snap.get('candidates') or [])}",
                                "url":result.final_url or url,"elapsed":round(time.monotonic()-started,3),
                                "browser_allowed":bool(allow_browser)})
        return snap

    def _snippet_evidence(self, v: VehicleListing, year: int, candidates: list[SearchCandidate]) -> list[Evidence]:
        target=_tokens(f"{v.make} {v.model}")
        trim_tokens=_tokens(v.trim)
        evidence=[]
        for c in candidates:
            low=_norm(c.text)
            if not any(x in low for x in ("msrp","starting","base price","suggested retail")):
                continue
            vals=_money_values(c.text)
            if not vals:
                continue
            toks=_tokens(c.text+" "+c.url.replace("/"," ").replace("-"," "))
            base_overlap=len(target & toks)/max(1,len(target))
            trim_overlap=len(trim_tokens & toks)/max(1,len(trim_tokens)) if trim_tokens else 0.0
            chosen=min(vals)
            evidence.append(Evidence(value=chosen,source_name=_host(c.url) or "search result",source_url=c.url,
                                     authority=c.authority,trim_match=trim_overlap,context=c.text[:500]))
        return evidence

    def _page_evidence(self, v: VehicleListing, year: int, candidates: list[SearchCandidate], *,
                       allow_browser: bool, diagnostics: list[dict] | None = None) -> list[Evidence]:
        out=[]
        target=_tokens(f"{v.make} {v.model}")
        trim_tokens=_tokens(v.trim)
        # Pages are fetched even when the search snippet contains no dollar value. This
        # is the core v0.18 reliability fix. Limit to three high-quality pages.
        usable=[c for c in candidates if c.authority >= 65 or c.relevance >= 1.25][:4]
        for idx,c in enumerate(usable):
            snap=self._page_snapshot(c.url,allow_browser=(allow_browser and idx==0),diagnostics=diagnostics)
            if not snap:
                continue
            final_url=snap.get("final_url") or c.url
            page_label=(snap.get("title") or "")+" "+(snap.get("text_prefix") or "")+" "+final_url.replace("/"," ").replace("-"," ")
            page_tokens=_tokens(page_label)
            base_overlap=len(target & page_tokens)/max(1,len(target))
            if base_overlap < 0.45 and c.authority < 95:
                continue
            years=set(snap.get("years") or [])
            if years and int(year) not in years and str(int(year)) not in c.text:
                continue
            for item in snap.get("candidates") or []:
                ctx=str(item.get("context") or "")
                combined=ctx+" "+snap.get("title","")+" "+c.text
                toks=_tokens(combined)
                trim_overlap=len(trim_tokens & toks)/max(1,len(trim_tokens)) if trim_tokens else 0.0
                # Official pages may use a table where model tokens sit in the page title
                # and trim tokens sit in the row, so combine page + row evidence.
                value=int(item.get("value"))
                out.append(Evidence(value=value,source_name=_host(final_url) or "web page",source_url=final_url,
                                    authority=self._authority(final_url,v.make),trim_match=trim_overlap,
                                    context=combined[:700]))
        return out

    @staticmethod
    def _choose(evidence: list[Evidence], *, has_trim: bool) -> tuple[int|None,str,str,str,list[dict]]:
        """Choose a price only when the evidence quality justifies it.

        Official manufacturer/government evidence may stand alone when the requested
        trim is present. Secondary sources must agree across different hosts. When the
        exact trim cannot be proved, CarScout may return a clearly labeled model-base
        price, but it never promotes that fallback to verified trim pricing.
        """
        if not evidence:
            return None,"","unknown","",[]
        ordered=sorted(evidence,key=lambda e:(e.authority,e.trim_match,-e.value),reverse=True)

        # Exact/strong official evidence can stand on its own.
        for ev in ordered:
            if ev.authority>=95 and (not has_trim or ev.trim_match>=0.42):
                conf="verified" if has_trim and ev.trim_match>=0.42 else "model_base"
                return ev.value,ev.source_name,conf,ev.source_url,[asdict(x) for x in ordered[:10]]

        reputable=[e for e in ordered if e.authority>=70]
        for i,a in enumerate(reputable):
            host_a=_host(a.source_url)
            agreeing=[]
            for b in reputable[i+1:]:
                if _host(b.source_url)==host_a:
                    continue
                if abs(a.value-b.value) <= max(150,int(a.value*0.015)):
                    agreeing.append(b)
            if agreeing:
                best_trim=max([a.trim_match]+[x.trim_match for x in agreeing])
                conf="close" if has_trim and best_trim>=0.30 else "model_base"
                return a.value,a.source_name,conf,a.source_url,[asdict(x) for x in ordered[:10]]

        # One reputable page may still provide useful model-base context. For a page
        # with several trim prices, use the lowest plausible MSRP as the conservative
        # base rather than whichever row happened to be parsed first.
        if reputable:
            top_auth=max(e.authority for e in reputable)
            same_tier=[e for e in reputable if e.authority==top_auth]
            if has_trim:
                best=max(same_tier,key=lambda e:e.trim_match)
                if best.trim_match>=0.30:
                    return best.value,best.source_name,"close",best.source_url,[asdict(x) for x in ordered[:10]]
            base=min(same_tier,key=lambda e:e.value)
            return base.value,base.source_name,"model_base",base.source_url,[asdict(x) for x in ordered[:10]]

        return None,"","unknown","",[asdict(x) for x in ordered[:10]]

    def research_year(self, v: VehicleListing, year: int, *, allow_browser: bool=False,
                      diagnostics: list[dict] | None = None):
        candidates=self._discover_candidates(v,year,allow_browser=allow_browser,diagnostics=diagnostics)
        snippets=self._snippet_evidence(v,year,candidates)
        pages=self._page_evidence(v,year,candidates,allow_browser=allow_browser,diagnostics=diagnostics)
        chosen=self._choose(pages+snippets,has_trim=bool((v.trim or "").strip()))
        if diagnostics is not None:
            value,source,confidence,url,evidence=chosen
            diagnostics.append({
                "stage":"year_result","source":source or "public web","status":"found" if value else "not_found",
                "detail":f"year={year}; price={value or 'none'}; confidence={confidence}; evidence={len(evidence)}; candidate_pages={len(candidates)}",
                "url":url or "",
            })
            if value and evidence:
                for ev in evidence[:4]:
                    diagnostics.append({
                        "stage":"accepted_evidence","source":ev.get("source_name") or "web page","status":"candidate",
                        "detail":f"value={ev.get('value')}; authority={ev.get('authority')}; trim_match={ev.get('trim_match')}; context={str(ev.get('context') or '')[:420]}",
                        "url":ev.get("source_url") or "",
                    })
        return chosen

    def _model_year_exists(self, v: VehicleListing, year: int, *, allow_browser: bool,
                           diagnostics: list[dict] | None = None) -> tuple[bool,list[SearchCandidate]]:
        candidates=self._discover_candidates(v,year,allow_browser=allow_browser,diagnostics=diagnostics)
        strong=[c for c in candidates if c.authority>=80 and c.relevance>=1.0]
        if not strong:
            return False,candidates
        # Verify at least one strong page rather than trusting a search title alone.
        for idx,c in enumerate(strong[:2]):
            snap=self._page_snapshot(c.url,allow_browser=(allow_browser and idx==0),diagnostics=diagnostics)
            if not snap:
                continue
            label=(snap.get("title") or "")+" "+(snap.get("text_prefix") or "")+" "+c.text
            toks=_tokens(label)
            target=_tokens(f"{v.make} {v.model}")
            overlap=len(target & toks)/max(1,len(target))
            years=set(snap.get("years") or [])
            if overlap>=0.60 and (not years or int(year) in years or str(int(year)) in c.text):
                if diagnostics is not None:
                    diagnostics.append({"stage":"latest_model_probe","source":_host(c.url),"status":"model_year_exists",
                                        "detail":f"Verified {year} model-year page; overlap={overlap:.2f}","url":c.url})
                return True,candidates
        return False,candidates

    def _search_discontinued(self, v: VehicleListing, *, allow_browser: bool,
                             diagnostics: list[dict] | None = None) -> int | None:
        queries=[f'"{v.make} {v.model}" discontinued',f'"{v.make} {v.model}" "final model year"']
        best=None
        for qi,q in enumerate(queries):
            for text,href in self._search(q,allow_browser=(allow_browser and qi==0),diagnostics=diagnostics):
                authority=self._authority(href,v.make)
                if authority < 70:
                    continue
                low=_norm(text)
                if not any(x in low for x in ("discontinued","final model year","ended production","production ended","last model year")):
                    continue
                toks=_tokens(text+" "+href)
                target=_tokens(f"{v.make} {v.model}")
                if len(target & toks)/max(1,len(target)) < 0.65:
                    continue
                years=[int(x) for x in re.findall(r"\b(20\d{2})\b",text) if int(x) <= CURRENT_YEAR]
                if years:
                    cand=max(years)
                    if best is None or authority > best[0]:
                        best=(authority,cand,href,text[:400])
        if best:
            if diagnostics is not None:
                diagnostics.append({"stage":"latest_model","source":_host(best[2]) or "public web","status":"discontinued",
                                    "detail":f"Public evidence indicates final/discontinued model year {best[1]}: {best[3]}","url":best[2]})
            return best[1]
        return None

    def research(self, v: VehicleListing, *, allow_browser: bool=False,
                 need_original: bool=True, need_latest: bool=True) -> dict:
        started=time.monotonic()
        diagnostics=[]
        original=None; osrc=""; oconf="unknown"; ourl=""; oev=[]
        if need_original:
            original,osrc,oconf,ourl,oev=self.research_year(v,v.year,allow_browser=allow_browser,diagnostics=diagnostics)

        latest=None; latest_year=None; lsrc=""; lconf="unknown"; lurl=""; lev=[]; latest_match="unknown"
        if need_latest:
            discontinued,end_year=is_known_discontinued(v.make,v.model,CURRENT_YEAR)
            if discontinued:
                latest_year=end_year; latest_match="discontinued"
                diagnostics.append({"stage":"latest_model","source":"CarScout model lifecycle","status":"discontinued",
                                    "detail":f"{v.make} {v.model} is known to have ended after model year {end_year}."})
            else:
                # Prefer the newest actually evidenced model year. Do not invent a 2027/
                # 2026 equivalent simply because the calendar advanced.
                for year in (CURRENT_YEAR+1,CURRENT_YEAR):
                    p,s,c,u,e=self.research_year(v,year,allow_browser=allow_browser,diagnostics=diagnostics)
                    if p:
                        latest=p; latest_year=year; lsrc=s; lconf=c; lurl=u; lev=e
                        latest_match="exact" if c=="verified" else "close"
                        break
                    exists,_cands=self._model_year_exists(v,year,allow_browser=allow_browser,diagnostics=diagnostics)
                    if exists:
                        latest_year=year; latest_match="current_unpriced"
                        diagnostics.append({"stage":"latest_model","source":"CarScout","status":"model_exists_price_missing",
                                            "detail":f"{year} {v.make} {v.model} is evidenced as current, but no trustworthy MSRP was extracted."})
                        break
                if latest_year is None:
                    end=self._search_discontinued(v,allow_browser=allow_browser,diagnostics=diagnostics)
                    if end:
                        latest_year=end; latest_match="discontinued"
                    else:
                        latest_match="unverified"
                        diagnostics.append({"stage":"latest_model","source":"CarScout","status":"unverified",
                                            "detail":"No current-model-year page or reliable discontinuation evidence was found; CarScout will not guess a latest year."})

        status="resolved" if (not need_original or original) and (not need_latest or latest or latest_match=="discontinued") else \
               "partial" if (original or latest or latest_match in {"discontinued","current_unpriced"}) else "unavailable"
        return {
            "original_msrp": original,
            "original_msrp_source": f"Research · {osrc}" if osrc else "",
            "original_msrp_source_url": ourl,
            "original_msrp_confidence": oconf,
            "latest_new_price": latest,
            "latest_model_year": latest_year,
            "latest_model_trim": (v.trim or v.model)[:120] if latest_year else "",
            "latest_new_price_source": f"Research · {lsrc}" if lsrc else ("CarScout model lifecycle" if latest_match=="discontinued" else ""),
            "latest_new_price_source_url": lurl,
            "latest_new_price_confidence": lconf,
            "latest_model_match": latest_match,
            "status": status,
            "evidence": (oev+lev)[:12],
            "research_note": f"Free public-web research completed in {time.monotonic()-started:.1f}s",
            "diagnostics": diagnostics,
        }
