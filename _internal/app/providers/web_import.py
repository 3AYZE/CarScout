from __future__ import annotations
import hashlib
import json
import re
from datetime import datetime, timezone
from urllib.parse import urlparse, urljoin

from bs4 import BeautifulSoup

from .browser_fetch import HybridFetcher
from ..models import VehicleListing
from ..evidence import disclosed_issues
from ..vehicle_identity import split_vehicle_title

UA={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}


def _money(value):
    if value is None: return None
    m=str(value).strip().replace(",", "").removeprefix("$").strip()
    if not re.fullmatch(r"\d+(?:\.\d+)?",m): return None
    try: return int(float(m))
    except: return None


def _num(value):
    if value is None: return None
    m=str(value).strip().replace(",", "").removeprefix("$").strip()
    if not re.fullmatch(r"\d+(?:\.\d+)?",m): return None
    try: return int(float(m))
    except: return None


def _walk(obj):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values(): yield from _walk(v)
    elif isinstance(obj, list):
        for x in obj: yield from _walk(x)




def _image_value(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        for item in value:
            found = _image_value(item)
            if found:
                return found
    if isinstance(value, dict):
        for key in ("url", "contentUrl", "thumbnailUrl"):
            found = value.get(key)
            if isinstance(found, str) and found:
                return found
    return ""

def _history_from_text(text: str) -> dict:
    compact = re.sub(r"\s+", " ", text or " ")
    out = {}

    # Cars.com / AutoCheck presentation patterns.
    m = re.search(r"\bOwner\s+(\d+)\b", compact, re.I) or re.search(r"\b(\d+)\s+owners?\b", compact, re.I)
    if m: out["owners"] = int(m.group(1))
    m = re.search(r"\bAccidents?\s+(\d+)\b", compact, re.I)
    if m: out["accidents"] = int(m.group(1))
    if re.search(r"\bNo accidents?(?: or damage)?(?: reported)?\b", compact, re.I): out.setdefault("accidents", 0)

    m = re.search(r"\bTitle\s+(Clean|Salvage|Rebuilt|Flood|Lemon|Junk)\b", compact, re.I)
    if m: out["title_status"] = m.group(1).lower()
    if re.search(r"\bclean title\b", compact, re.I): out.setdefault("title_status", "clean")

    if re.search(r"\bstructural damage(?: reported)?\b", compact, re.I) and not re.search(r"\bno structural damage\b", compact, re.I):
        out["structural_damage"] = True
    elif re.search(r"\bno structural damage\b", compact, re.I):
        out["structural_damage"] = False

    no_airbag = re.search(r"\bno (?:structural damage (?:or|and) )?airbag deployment\b", compact, re.I)
    if re.search(r"\bairbag deployment\b", compact, re.I) and not no_airbag:
        out["airbag_deployment"] = True
    elif no_airbag:
        out["airbag_deployment"] = False

    return out


def parse_listing_html(url: str, html: str, source_name: str | None = None) -> VehicleListing:
    soup=BeautifulSoup(html,"html.parser")
    candidates=[]
    for tag in soup.find_all("script", attrs={"type":"application/ld+json"}):
        try:
            data=json.loads(tag.string or tag.get_text())
            candidates.extend(list(_walk(data)))
        except Exception:
            continue
    vehicle=None
    for c in candidates:
        typ=c.get("@type") if isinstance(c, dict) else None
        typs=typ if isinstance(typ,list) else [typ]
        if any(t in {"Vehicle","Car","Product"} for t in typs if t):
            if c.get("vehicleIdentificationNumber") or c.get("sku") or c.get("offers"):
                vehicle=c; break

    body_text = soup.get_text(" ", strip=True)
    if not vehicle:
        # Generic fallback for marketplace/dealer detail pages whose Schema markup is absent.
        h = soup.find(["h1", "h2"])
        name = h.get_text(" ", strip=True) if h else ""
        year_match = re.search(r"\b(19\d{2}|20\d{2})\b", name)
        from .live import _price_value, _mileage_value
        price_match = _price_value(body_text)
        mileage_match = _mileage_value(body_text)
        if not (year_match and price_match and mileage_match is not None and name):
            raise ValueError("No structured vehicle listing found on this page. The site may block automated access or omit usable listing data.")
        year = int(year_match.group(1))
        rest = name[year_match.end():].strip()
        toks = rest.split()
        if len(toks) < 2:
            raise ValueError("Listing title did not contain enough make/model information.")
        year,brand,model,trim=split_vehicle_title(name)
        vehicle={
            "name": name, "brand": brand, "model": model, "vehicleConfiguration": trim,
            "vehicleModelDate": year, "mileageFromOdometer": mileage_match,
            "offers": {"price": price_match},
        }

    offers=vehicle.get("offers") or {}
    if isinstance(offers,list): offers=offers[0] if offers else {}
    brand=vehicle.get("brand") or ""
    if isinstance(brand,dict): brand=brand.get("name","")
    name=vehicle.get("name","")
    model=vehicle.get("model","")
    if isinstance(model, dict): model=model.get("name", "")
    trim=vehicle.get("vehicleConfiguration","") or vehicle.get("trim","")
    year=_num(vehicle.get("vehicleModelDate") or vehicle.get("productionDate"))
    mileage=vehicle.get("mileageFromOdometer")
    if isinstance(mileage,dict):
        unit=str(mileage.get("unitCode") or mileage.get("unitText") or "").upper()
        if unit in {"KMT","KM","KILOMETERS","KILOMETRES"}:
            raw=_num(mileage.get("value")); mileage=round(raw/1.609344) if raw is not None else None
        elif unit and unit not in {"SMI","MI","MILES","MILE"}: mileage=None
        else: mileage=mileage.get("value")
    mileage=_num(mileage)
    price=_money(offers.get("price") if isinstance(offers,dict) else None)
    if not year:
        m=re.search(r"\b(20\d{2}|19\d{2})\b", name); year=int(m.group(1)) if m else None
    if not model:
        model=name.replace(str(year or ""),"").replace(str(brand),"").strip()
    if isinstance(offers,dict) and offers.get("priceCurrency", "USD") != "USD": raise ValueError("Non-US listing currency")
    if not all([year, brand, model, price, mileage is not None]) or price<=0 or mileage<0:
        raise ValueError("Listing was found but year/make/model/price/mileage were incomplete.")

    seller = offers.get("seller",{}) if isinstance(offers,dict) else {}
    if not isinstance(seller, dict): seller = {}
    dealer = seller.get("name", "")
    address = seller.get("address", {}) if isinstance(seller.get("address",{}), dict) else {}
    city = address.get("addressLocality", "")
    state = address.get("addressRegion", "")

    history = _history_from_text(body_text)
    mpg = None
    m = re.search(r"\b(\d{1,2})\s*-\s*(\d{1,2})\s*mpg\b", body_text, re.I)
    if m:
        mpg = None
    else:
        m = re.search(r"\b(\d{1,2})\s+Combined MPG\b", body_text, re.I)
        if m: mpg = float(m.group(1))

    engine = ""
    m = re.search(r"\bEngine\s+(.{3,100}?)(?:\s+Stock\s*#|\s+VIN\b|\s+Features|\s+Transmission)", body_text, re.I)
    if m: engine = m.group(1).strip()
    transmission = ""
    m = re.search(r"\bTransmission\s+(.{3,60}?)(?:\s+Engine\b|\s+Stock\s*#|\s+VIN\b|\s+Features)", body_text, re.I)
    if m: transmission = m.group(1).strip()
    drivetrain = ""
    m = re.search(r"\bDrivetrain\s+(.{3,50}?)(?:\s+MPG\b|\s+Fuel type\b|\s+Transmission\b)", body_text, re.I)
    if m: drivetrain = m.group(1).strip()

    # Prefer explicit structured specification fields when supplied.
    def specification(value):
        if isinstance(value,dict): value=value.get("name") or value.get("value")
        return value.strip() if isinstance(value,str) else ""
    engine=specification(vehicle.get("vehicleEngine",{}).get("name")) if isinstance(vehicle.get("vehicleEngine"),dict) and specification(vehicle.get("vehicleEngine",{}).get("name")) else engine
    transmission=specification(vehicle.get("vehicleTransmission")) or transmission
    drivetrain=specification(vehicle.get("driveWheelConfiguration")).split("/")[-1] or drivetrain
    body_style=specification(vehicle.get("bodyType"))
    fuel_type=specification(vehicle.get("fuelType"))

    vin = vehicle.get("vehicleIdentificationNumber")
    if not vin:
        m = re.search(r"\bVIN[:\s]+([A-HJ-NPR-Z0-9]{17})\b", body_text, re.I)
        vin = m.group(1).upper() if m else None

    identity=(vin or url).encode("utf-8")
    ds={"listing":"reported","title_status":"unknown","accidents":"unknown","owners":"unknown"}
    if "title_status" in history: ds["title_status"]="reported"
    if "accidents" in history: ds["accidents"]="reported"
    if "owners" in history: ds["owners"]="reported"

    return VehicleListing(
        id=f"live-{hashlib.sha1(identity).hexdigest()[:20]}", vin=vin, year=year, make=str(brand), model=str(model), trim=str(trim),
        price=price, mileage=mileage, dealer=dealer, city=city, state=state,
        source=source_name or urlparse(url).netloc, source_url=url,
        source_links={(source_name or urlparse(url).netloc): url},
        image_url=urljoin(url, _image_value(vehicle.get("image", ""))) if _image_value(vehicle.get("image", "")) else "",
        owners=history.get("owners"), accidents=history.get("accidents"), title_status=history.get("title_status","unknown"),
        structural_damage=history.get("structural_damage"), airbag_deployment=history.get("airbag_deployment"),
        mpg_combined=mpg, engine=engine, transmission=transmission, drivetrain=drivetrain, body_style=body_style, fuel_type=fuel_type,
        availability_status="Listed", last_checked=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        data_sources=ds, repair_issues=disclosed_issues(str(vehicle.get("description") or "")),
    )


def import_listing(url: str) -> VehicleListing:
    from ..marketplace_links import route
    if route(url) is not None:
        raise ValueError("Facebook Marketplace: use the built-in Marketplace importer. Category pages cannot be imported as vehicles.")
    fetcher = HybridFetcher(UA, timeout=8, profile_name="import")
    result = fetcher.fetch(url, allow_browser=True)
    return parse_listing_html(url, result.html)
