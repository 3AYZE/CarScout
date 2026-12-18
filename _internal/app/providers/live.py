from __future__ import annotations

import base64
import queue
import hashlib
import re
import threading
from datetime import date, datetime, timezone
from urllib.parse import parse_qs, unquote, urlencode, urljoin, urlparse

from bs4 import BeautifulSoup

from .base import ListingProvider
from .browser_fetch import HybridFetcher
from .web_import import parse_listing_html, _history_from_text
from ..evidence import merge, disclosed_issues
from ..models import SearchFilters, VehicleListing
from ..vehicle_identity import split_vehicle_title, normalize_model_trim
from ..vehicle_options import selection_reasons, discovery_keyword, SPORT_TARGETS, reported_attributes

UA = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
}


def _rotating_pages(refresh_cycle: int, page_limit: int) -> list[int]:
    """Always recheck page 1, then rotate through a bounded deeper page window."""
    limit = max(1, int(page_limit))
    if limit == 1:
        return [1]
    width = limit - 1
    start = 2 + max(0, int(refresh_cycle)) * width
    return [1] + list(range(start, start + width))


def _slug_location(location: str, *, underscore: bool = False) -> str:
    text = (location or "").strip().lower()
    text = re.sub(r"[^a-z0-9,\s-]", "", text)
    parts = [p.strip() for p in text.split(",") if p.strip()]
    sep = "_" if underscore else "-"
    city = re.sub(r"[\s_-]+", sep, parts[0]) if parts else ""
    state = re.sub(r"[^a-z0-9]", "", parts[1]) if len(parts) > 1 else ""
    return f"{city}-{state}" if state else city


def _mileage_value(text: str) -> int | None:
    if not text: return None
    clean=re.sub(r"\b[\d,.]+\s*(?:mi\.?|miles)\s+(?:away|from)\b", " ", text, flags=re.I)
    clean=re.sub(r"\b(?:distance|range)\s*[: ]\s*[\d,.]+\s*(?:mi\.?|miles)\b", " ", clean, flags=re.I)
    matches=list(re.finditer(r"(?<![\d.,])([0-9][0-9,]*(?:\.[0-9]+)?)\s*([kK]?)\s*(?:miles|mi)\b",clean,re.I))
    vals={int(float(m.group(1).replace(',',''))*(1000 if m.group(2) else 1)) for m in matches if m.group(2) or '.' not in m.group(1)}
    return vals.pop() if len(vals)==1 else None


def _price_value(text: str, *, year: int | None = None, mileage: int | None = None) -> int | None:
    if not text: return None
    vals=[]; labeled=[]
    for m in re.finditer(r"\$\s*([0-9][0-9,]*)(?:\.\d{2})?",text):
        before=text[max(0,m.start()-45):m.start()]; after=text[m.end():m.end()+35]
        if re.search(r"(?:monthly payment|payment|per month|down payment|down|msrp|sticker price|savings|discount|fees?|tax|rebate|trade.in|delivery)\s*[:=-]?\s*$",before,re.I) or re.match(r"\s*(?:/\s*mo\b|per month|monthly|/month|down\b|MSRP\b|savings\b|off\b)",after,re.I): continue
        value=int(m.group(1).replace(',',''))
        if not 1000<=value<=1000000: continue
        vals.append(value)
        if re.search(r"(?:vehicle price|asking price|advertised price|list price|sale price|selling price|our price|price)\s*[:=-]?\s*$",before,re.I): labeled.append(value)
    unique=set(labeled or vals)
    return unique.pop() if len(unique)==1 else None


def _msrp_value(text: str) -> int | None:
    if not text:
        return None
    patterns = [
        r"(?:Original\s+MSRP|MSRP|Sticker\s+Price)\s*[:\-]?\s*\$\s*([0-9][0-9,]*)",
        r"\$\s*([0-9][0-9,]*)\s*(?:MSRP)",
    ]
    for pattern in patterns:
        m = re.search(pattern, text, re.I)
        if m:
            try:
                value = int(m.group(1).replace(",", ""))
            except ValueError:
                continue
            if 5000 <= value <= 500000:
                return value
    return None

def _vehicle_title_parts(title: str) -> tuple[int | None, str, str, str]:
    return split_vehicle_title(title)


def _drive(text):
    values=set(re.findall(r"\b(AWD|FWD|RWD|4WD|4x4)\b",text,re.I))
    values={x.upper() for x in values}
    return next(iter(values)) if len(values)==1 else ""


def _mpg(text: str) -> float | None:
    m = re.search(r"\b(\d{1,3})\s*/\s*(\d{1,3})\s*MPG\b", text, re.I)
    if m:
        return None  # city/highway pair is not measured combined MPG
    m = re.search(r"\b(\d{1,3})\s*Combined\s+MPG\b", text, re.I)
    return float(m.group(1)) if m else None


def _best_image_url(node, base_url: str) -> str:
    """Return one likely vehicle photo URL from a listing card without fetching it.

    Marketplaces lazy-load images under several attribute names. CarScout only records
    the URL during search; the desktop UI downloads a single selected-car image later,
    so thousands of results do not become thousands of image requests.
    """
    if node is None:
        return ""
    candidates: list[str] = []
    try:
        media = list(node.find_all(["img", "source"]))
    except Exception:
        media = []
    for tag in media:
        for attr in ("data-src", "data-lazy-src", "data-original", "src"):
            raw = (tag.get(attr) or "").strip()
            if raw:
                candidates.append(raw)
        for attr in ("srcset", "data-srcset"):
            raw = (tag.get(attr) or "").strip()
            if raw:
                parts = [x.strip().split()[0] for x in raw.split(",") if x.strip()]
                candidates.extend(reversed(parts))
    for raw in candidates:
        if not raw or raw.startswith(("data:", "blob:", "javascript:")):
            continue
        low = raw.lower()
        if any(token in low for token in ("logo", "icon", "spinner", "placeholder", "transparent", "avatar")):
            continue
        return urljoin(base_url, raw)
    return ""


def _history(text: str) -> tuple[int | None, int | None, str, bool | None]:
    compact = re.sub(r"\s+", " ", text or "")
    owners = 1 if re.search(r"\bOne owner\b|\b1[- ]owner\b", compact, re.I) else None
    m = re.search(r"\b(\d+)\s+(?:previous\s+)?owners?\b", compact, re.I)
    if m:
        owners = int(m.group(1))

    accidents = None
    if re.search(r"\bNo accidents?(?: or damage)?\b|\b0 accidents? reported\b", compact, re.I):
        accidents = 0
    else:
        m = re.search(r"\b(\d+)\s+(?:reported\s+)?accidents?\b", compact, re.I)
        if m:
            accidents = int(m.group(1))

    title = "clean" if re.search(r"\bClean title\b", compact, re.I) else "unknown"
    for status in ("salvage", "rebuilt", "flood", "lemon", "junk"):
        if re.search(rf"\b{status}\s+title\b", compact, re.I):
            title = status
            break

    structural = None
    if re.search(r"\bno structural damage\b", compact, re.I):
        structural = False
    elif re.search(r"\bstructural damage\b", compact, re.I):
        structural = True
    return owners, accidents, title, structural


def _cheap_matches(v: VehicleListing, f: SearchFilters) -> bool:
    if f.min_price is not None and v.price < f.min_price:
        return False
    if f.max_price is not None and v.price > f.max_price:
        return False
    if f.min_year is not None and v.year < f.min_year:
        return False
    if f.max_year is not None and v.year > f.max_year:
        return False
    if f.max_mileage is not None and v.mileage > f.max_mileage:
        return False
    if f.radius_miles is not None and v.distance_miles is not None and v.distance_miles > f.radius_miles:
        return False
    if selection_reasons(v,f):
        return False
    q = (f.query or "").strip().lower()
    if q and q not in f"{v.year} {v.make} {v.model} {v.trim} {v.engine}".lower():
        return False
    return True


def _completeness(x: VehicleListing) -> int:
    vals = [
        x.vin,
        x.owners is not None,
        x.accidents is not None,
        x.title_status != "unknown",
        x.structural_damage is not None,
        x.dealer,
        x.source_url,
        x.engine,
        x.transmission,
        x.mpg_combined is not None,
    ]
    return sum(bool(z) for z in vals)


class TrueCarProvider(ListingProvider):
    """Primary free marketplace source.

    TrueCar's public search cards contain VIN, price, mileage, MPG, dealer and often
    AutoCheck-derived clean-title/accident/one-owner badges. SEO filter segments keep
    the search much smaller before CarScout applies its own hard filters.
    """

    name = "TrueCar"
    base = "https://www.truecar.com"

    def __init__(self, timeout: int = 6, *, refresh_cycle: int = 0, page_limit: int = 5):
        self.fetcher = HybridFetcher(UA, timeout=timeout, profile_name="truecar")
        self.last_fetch_modes: set[str] = set()
        self.refresh_cycle = max(0, int(refresh_cycle))
        self.page_limit = max(1, int(page_limit))

    def search_url(self, f: SearchFilters, page: int = 1) -> str:
        seg = [self.base, "used-cars-for-sale", "listings"]
        def slug(x): return re.sub(r"[^a-z0-9]+","-",x.lower()).strip("-")
        if len(f.makes)==1:
            seg.append(slug(f.makes[0]))
            if len(f.models)==1:
                model=f.models[0]
                # TrueCar uses the parent marketing family for some performance trims.
                model={"Ranger Raptor":"Ranger","Bronco Raptor":"Bronco","F-150 Raptor":"F-150","Civic Type R":"Civic","Civic Si":"Civic","GR Supra":"Supra"}.get(model,model)
                seg.append(slug(model))
        elif f.body_style in {"Coupe","Convertible","Sedan","Hatchback","Wagon","Truck","Minivan","Van","SUV / Crossover"}:
            seg.append("body-"+{"SUV / Crossover":"suv"}.get(f.body_style,slug(f.body_style)))
        if f.max_price is not None:
            seg.append(f"price-below-{int(f.max_price)}")
        location = _slug_location(f.location)
        if location:
            seg.append(f"location-{location}")
        if f.min_year is not None or f.max_year is not None:
            lo = int(f.min_year or 1980)
            hi = int(f.max_year or date.today().year)
            seg.append(f"year-{lo}-max-{hi}")
        if f.max_mileage is not None:
            seg.append(f"mileage-{int(f.max_mileage)}")
        url = "/".join(x.strip("/") for x in seg) + "/"
        params: dict[str, object] = {}
        if f.radius_miles is not None:
            params["searchRadius"] = int(f.radius_miles)
        if f.min_price is not None:
            params["priceLow"] = int(f.min_price)
        if page > 1:
            params["page"] = page
        return url + ("?" + urlencode(params) if params else "")

    @staticmethod
    def _card_from_link(a):
        node = a
        best = a
        for _ in range(12):
            if node is None:
                break
            text = node.get_text(" ", strip=True)
            if re.search(r"\bVIN:\s*[A-HJ-NPR-Z0-9]{17}\b", text, re.I) and _mileage_value(text) is not None and _price_value(text) is not None:
                best = node
                # Keep climbing a little only until a second VIN appears; that marks a list container.
                if len(re.findall(r"\bVIN:\s*[A-HJ-NPR-Z0-9]{17}\b", text, re.I)) == 1:
                    parent = node.parent
                    if parent is not None:
                        ptext = parent.get_text(" ", strip=True)
                        if len(re.findall(r"\bVIN:\s*[A-HJ-NPR-Z0-9]{17}\b", ptext, re.I)) == 1:
                            node = parent
                            best = node
                            continue
                break
            node = node.parent
        return best

    def _parse_search_page(self, html: str, search_url: str) -> tuple[list[VehicleListing], int | None]:
        soup = BeautifulSoup(html, "html.parser")
        anchors = soup.select('a[href*="/used-cars-for-sale/listing/"]')
        out: list[VehicleListing] = []
        seen_vins: set[str] = set()

        for a in anchors:
            href = a.get("href") or ""
            if not href:
                continue
            card = self._card_from_link(a)
            text = re.sub(r"\s+", " ", card.get_text(" ", strip=True))
            vm = re.search(r"\bVIN:\s*([A-HJ-NPR-Z0-9]{17})\b", text, re.I)
            if not vm:
                continue
            vin = vm.group(1).upper()
            if vin in seen_vins:
                continue

            title = ""
            for h in card.find_all(["h2", "h3", "h4"]):
                ht = re.sub(r"\s+", " ", h.get_text(" ", strip=True))
                if re.search(r"\b(?:19|20)\d{2}\b", ht):
                    title = ht
                    break
            if not title:
                aria = a.get("aria-label", "")
                link_text = a.get_text(" ", strip=True)
                title = aria or link_text
                title = re.sub(r"^View details for\s+", "", title, flags=re.I)
            year, make, model, trim = _vehicle_title_parts(title)
            # TrueCar headings frequently omit trim; the matching detail link
            # includes it. Do not use the whole card's feature text as a trim.
            for link in card.select('a[href*="/used-cars-for-sale/listing/"]'):
                if link.get("href","").split("?")[0]!=href.split("?")[0]: continue
                label=link.get("aria-label") or link.get_text(" ",strip=True)
                if not re.search(r"^View details for\s+",label,re.I): continue
                detail=re.sub(r"^View details for\s+","",label,flags=re.I).replace(","," ")
                dy,dm,dn,dt=_vehicle_title_parts(detail)
                if dy==year and dm==make and (dn==model or dn.startswith(model+" ")) and (dt or dn!=model):
                    model,trim=dn,dt
                    break
            if year is None or make == "Unknown" or model == "Unknown":
                continue

            mileage = _mileage_value(text)
            price = _price_value(text, year=year, mileage=mileage)
            if mileage is None or price is None:
                continue

            owners, accidents, title_status, structural = _history(text)
            distance = None
            dm = re.search(r"(\d+(?:\.\d+)?)\s*mi\s+away", text, re.I)
            if dm:
                distance = float(dm.group(1))

            dealer = ""
            city = ""
            state = ""
            # TrueCar cards generally place "Dealer - City, ST" immediately before VIN.
            prefix = text[: vm.start()].strip()
            matches = list(re.finditer(r"([A-Za-z0-9&'.()\- ]{2,85})\s+-\s+([A-Za-z .'-]{2,50}),\s*([A-Z]{2})\s*$", prefix))
            if matches:
                m = matches[-1]
                dealer = re.sub(r"\s+", " ", m.group(1)).strip(" -")
                city = m.group(2).strip()
                state = m.group(3).upper()
            # Avoid treating navigation/feature text as a dealer name when marketplace
            # markup changes and the card container grows too far upward.
            bad_dealer_tokens = ("navigation", "premium seat", "premium wheels", "remote engine", "bluetooth", "camera", "climate control", "liftgate", "sunroof", "moonroof", "heated seat", "blind spot", "cruise control", "keyless", "parking sensor", "leather seat", "apple carplay", "android auto")
            if len(dealer) > 70 or any(token in dealer.lower() for token in bad_dealer_tokens):
                dealer = ""

            url = urljoin(self.base, href)
            mpg = _mpg(text)
            seen_vins.add(vin)
            original_msrp = _msrp_value(text)
            v = VehicleListing(
                id=f"truecar-{vin}", vin=vin, year=year, make=make, model=model, trim=trim,
                price=price, mileage=mileage, city=city, state=state, distance_miles=distance,
                dealer=dealer, source="TrueCar", source_url=url, source_search_url=search_url,
                source_links={"TrueCar": url}, image_url=_best_image_url(card, self.base),
                availability_status="Listed on TrueCar", last_checked=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                owners=owners, accidents=accidents, title_status=title_status, structural_damage=structural,
                drivetrain=_drive(text), **reported_attributes(text), airbag_deployment=_history_from_text(text).get("airbag_deployment"), repair_issues=disclosed_issues(text), mpg_combined=mpg, original_msrp=original_msrp,
                original_msrp_source=("TrueCar listing" if original_msrp else ""),
                original_msrp_confidence=("close" if original_msrp else "unknown"),
                latest_new_price=(original_msrp if original_msrp and year >= date.today().year else None),
                latest_model_year=(year if original_msrp and year >= date.today().year else None),
                latest_new_price_source=("TrueCar listing MSRP" if original_msrp and year >= date.today().year else ""),
                latest_new_price_confidence=("close" if original_msrp and year >= date.today().year else "unknown"),
                latest_model_match=("close" if original_msrp and year >= date.today().year else "unknown"),
                data_sources={
                    "listing": "reported",
                    "title_status": "reported" if title_status != "unknown" else "unknown",
                    "accidents": "reported" if accidents is not None else "unknown",
                    "owners": "reported" if owners is not None else "unknown",
                },
            )
            out.append(v)

        page_count = None
        body = soup.get_text(" ", strip=True)
        m = re.search(r"Page\s+\d+\s+of\s+(\d+)", body, re.I)
        if m:
            page_count = int(m.group(1))
        return out, page_count

    def search(self, filters: SearchFilters, on_batch=None, cancel_event=None) -> list[VehicleListing]:
        out: list[VehicleListing] = []
        seen: set[str] = set()
        signatures: set[tuple[str, ...]] = set()
        total_pages: int | None = None
        self.last_fetch_modes = set()

        pages=_rotating_pages(self.refresh_cycle,self.page_limit)
        # A broad sports search otherwise samples only everyday inventory.
        targeted=filters.vehicle_category=="Sports / Performance" and not filters.models and filters.body_style=="Any" and not filters.query
        targets=[x for x in SPORT_TARGETS if not filters.makes or x[0] in filters.makes] if targeted else []
        for i,page in enumerate(pages):
            if cancel_event is not None and cancel_event.is_set():
                break
            if targets:
                make,model=targets[(self.refresh_cycle*self.page_limit+i)%len(targets)]
                url=self.search_url(filters.model_copy(update={"makes":[make],"models":[model]}),1 if len(targets)>1 else page)
            else:
                if total_pages is not None and page > total_pages:
                    continue
                url = self.search_url(filters, page)
            result = self.fetcher.fetch(url, expected_markers=("VIN:", "/used-cars-for-sale/listing/"))
            self.last_fetch_modes.add(result.mode)
            items, reported_pages = self._parse_search_page(result.html, url)
            if reported_pages is not None:
                total_pages = reported_pages
            signature = tuple(sorted(v.vin or v.source_url for v in items))
            if not items or signature in signatures:
                continue
            signatures.add(signature)
            batch: list[VehicleListing] = []
            for v in items:
                key = v.vin or v.source_url.split("?")[0]
                if key in seen:
                    continue
                seen.add(key)
                if _cheap_matches(v, filters):
                    out.append(v)
                    batch.append(v)
            if batch and on_batch:
                on_batch(batch)
        return out



class CarsComProvider(ListingProvider):
    name = "Cars.com"
    base = "https://www.cars.com"

    def __init__(self, timeout: int = 6, detail_workers: int | None = None, *, refresh_cycle: int = 0, page_limit: int = 5):
        self.fetcher = HybridFetcher(UA, timeout=timeout, profile_name="carscom")
        self.last_fetch_modes: set[str] = set()
        self.refresh_cycle = max(0, int(refresh_cycle))
        self.page_limit = max(1, int(page_limit))

    def _fetch(self, url: str) -> str:
        result = self.fetcher.fetch(url, expected_markers=("vehicle-card", "/vehicledetail/", "/vehicle/"))
        self.last_fetch_modes.add(result.mode)
        return result.html

    def search_url(self, f: SearchFilters, page: int = 1) -> str:
        location = _slug_location(f.location, underscore=True)
        if f.max_price is not None:
            path = f"/shopping/{location}/price-under-{int(f.max_price)}/" if location else f"/shopping/price-under-{int(f.max_price)}/"
        else:
            path = f"/shopping/{location}/" if location else "/shopping/"
        params: dict[str, object] = {"page": page}
        if f.min_price is not None:
            params["list_price_min"] = f.min_price
        if f.min_year is not None:
            params["year_min"] = f.min_year
        if f.max_year is not None:
            params["year_max"] = f.max_year
        if f.max_mileage is not None:
            params["mileage_max"] = f.max_mileage
        if f.radius_miles is not None:
            params["maximum_distance"] = f.radius_miles
        keyword=discovery_keyword(f)
        if keyword:
            params["keyword"] = keyword
        return f"{self.base}{path}?{urlencode(params)}"

    def _parse_search_page(self, html: str, search_url: str) -> list[VehicleListing]:
        soup = BeautifulSoup(html, "html.parser")
        anchors = soup.select('a[href*="/vehicledetail/"], a[href*="/vehicle/"]')
        out: list[VehicleListing] = []
        seen: set[str] = set()
        for a in anchors:
            href = a.get("href") or ""
            url = urljoin(self.base, href)
            identity = url.split("?")[0]
            if not href or identity in seen:
                continue
            node = a
            for _ in range(10):
                text = node.get_text(" ", strip=True)
                if _mileage_value(text) is not None and _price_value(text) is not None and re.search(r"\b(?:19|20)\d{2}\b", text):
                    break
                if node.parent is None:
                    break
                node = node.parent
            text = re.sub(r"\s+", " ", node.get_text(" ", strip=True))
            title = ""
            for h in node.find_all(["h2", "h3"]):
                ht = h.get_text(" ", strip=True)
                if re.search(r"\b(?:19|20)\d{2}\b", ht):
                    title = ht
                    break
            title = title or a.get_text(" ", strip=True)
            year, make, model, trim = _vehicle_title_parts(title)
            mileage = _mileage_value(text)
            price = _price_value(text, year=year, mileage=mileage)
            if year is None or mileage is None or price is None:
                continue
            owners, accidents, title_status, structural = _history(text)
            dm = re.search(r"(\d+(?:\.\d+)?)\s*mi\.?\s*away", text, re.I)
            distance = float(dm.group(1)) if dm else None
            vinm = re.search(r"\b([A-HJ-NPR-Z0-9]{17})\b", text, re.I)
            vin = vinm.group(1).upper() if vinm else None
            dealer_el = node.select_one(".dealer-name") if hasattr(node, "select_one") else None
            dealer = dealer_el.get_text(" ", strip=True) if dealer_el else ""
            seen.add(identity)
            vid = vin or hashlib.sha1(identity.encode()).hexdigest()[:20]
            v = VehicleListing(
                id=f"cars-{vid}", vin=vin, year=year, make=make, model=model, trim=trim,
                price=price, mileage=mileage, dealer=dealer, distance_miles=distance,
                source="Cars.com", source_url=url, source_search_url=search_url,
                source_links={"Cars.com": url}, image_url=_best_image_url(node, self.base),
                owners=owners, accidents=accidents, title_status=title_status, structural_damage=structural,
                drivetrain=_drive(text), **reported_attributes(text), airbag_deployment=_history_from_text(text).get("airbag_deployment"), repair_issues=disclosed_issues(text), mpg_combined=_mpg(text), availability_status="Listed on Cars.com",
                last_checked=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                data_sources={"listing": "reported", "title_status": "reported" if title_status != "unknown" else "unknown",
                              "accidents": "reported" if accidents is not None else "unknown", "owners": "reported" if owners is not None else "unknown"},
            )
            out.append(v)
        return out

    def search(self, filters: SearchFilters, on_batch=None, cancel_event=None) -> list[VehicleListing]:
        out: list[VehicleListing] = []
        seen: set[str] = set()
        signatures: set[tuple[str, ...]] = set()
        self.last_fetch_modes = set()
        for page in _rotating_pages(self.refresh_cycle, self.page_limit):
            if cancel_event is not None and cancel_event.is_set():
                break
            url = self.search_url(filters, page)
            html = self._fetch(url)
            items = self._parse_search_page(html, url)
            signature = tuple(sorted((v.vin or v.source_url.split("?")[0]) for v in items))
            if not items or signature in signatures:
                continue
            signatures.add(signature)
            batch: list[VehicleListing] = []
            for v in items:
                key = v.vin or v.source_url.split("?")[0]
                if key in seen:
                    continue
                seen.add(key)
                if _cheap_matches(v, filters):
                    out.append(v)
                    batch.append(v)
            if batch and on_batch:
                on_batch(batch)
        return out



class AutoTraderProvider(ListingProvider):
    name = "Autotrader"
    base = "https://www.autotrader.com"

    def __init__(self, timeout: int = 6, *, refresh_cycle: int = 0, page_limit: int = 5):
        self.fetcher = HybridFetcher(UA, timeout=timeout, profile_name="autotrader")
        self.last_fetch_modes: set[str] = set()
        self.refresh_cycle = max(0, int(refresh_cycle))
        self.page_limit = max(1, int(page_limit))

    def _fetch(self, url: str) -> str:
        # Require real inventory links so an HTTP 200 "page unavailable" shell is
        # reported as unavailable instead of a reachable source with zero results.
        result = self.fetcher.fetch(url, expected_markers=("/cars-for-sale/inventory/",))
        self.last_fetch_modes.add(result.mode)
        return result.html

    def search_url(self, f: SearchFilters, offset: int = 0) -> str:
        location = _slug_location(f.location)
        path = f"/cars-for-sale/cars-under-{int(f.max_price)}/{location}" if f.max_price is not None else f"/cars-for-sale/all-cars/{location}"
        params: dict[str, object] = {"firstRecord": offset}
        if f.radius_miles is not None:
            params["searchRadius"] = f.radius_miles
        if f.min_year is not None:
            params["startYear"] = f.min_year
        if f.max_year is not None:
            params["endYear"] = f.max_year
        if f.max_mileage is not None:
            params["mileage"] = f.max_mileage
        if f.min_price is not None:
            params["minPrice"] = f.min_price
        keyword=discovery_keyword(f)
        if keyword:
            params["keywordPhrases"] = keyword
        return f"{self.base}{path}?{urlencode(params)}"

    def _parse_search_page(self, html: str, search_url: str) -> list[VehicleListing]:
        soup = BeautifulSoup(html, "html.parser")
        anchors = soup.select('a[href*="/cars-for-sale/inventory/"]')
        out: list[VehicleListing] = []
        seen: set[str] = set()
        for a in anchors:
            href = a.get("href") or ""
            if not href:
                continue
            url = urljoin(self.base, href)
            identity = url.split("?")[0]
            if identity in seen:
                continue
            node = a
            for _ in range(10):
                text = node.get_text(" ", strip=True)
                if _mileage_value(text) is not None and _price_value(text) is not None:
                    break
                if node.parent is None:
                    break
                node = node.parent
            text = re.sub(r"\s+", " ", node.get_text(" ", strip=True))
            title = ""
            for h in node.find_all(["h2", "h3"]):
                ht = h.get_text(" ", strip=True)
                if re.search(r"\b(?:19|20)\d{2}\b", ht):
                    title = ht
                    break
            title = title or a.get_text(" ", strip=True)
            year, make, model, trim = _vehicle_title_parts(title)
            mileage = _mileage_value(text)
            price = _price_value(text, year=year, mileage=mileage)
            if year is None or mileage is None or price is None:
                continue
            owners, accidents, title_status, structural = _history(text)
            dm = re.search(r"(\d+(?:\.\d+)?)\s*mi\.?\s*away", text, re.I)
            distance = float(dm.group(1)) if dm else None
            vinm = re.search(r"\b([A-HJ-NPR-Z0-9]{17})\b", text, re.I)
            vin = vinm.group(1).upper() if vinm else None
            dealer = ""
            m = re.search(r"(?:Sponsored by\s+)?([A-Za-z0-9&'.\- ]{3,80}?)\s+(?:\d+(?:\.\d+)?\s*mi\.?\s*away|Request Info|Call)\b", text, re.I)
            if m:
                dealer = re.sub(r"\s+", " ", m.group(1)).strip(" -•")
            seen.add(identity)
            inv_match = re.search(r"/inventory/(\d+)", identity)
            vid = vin or (inv_match.group(1) if inv_match else hashlib.sha1(identity.encode()).hexdigest()[:20])
            v = VehicleListing(
                id=f"autotrader-{vid}", vin=vin, year=year, make=make, model=model, trim=trim,
                price=price, mileage=mileage, dealer=dealer, distance_miles=distance,
                source="Autotrader", source_url=url, source_search_url=search_url,
                source_links={"Autotrader": url}, image_url=_best_image_url(node, self.base),
                owners=owners, accidents=accidents, title_status=title_status, structural_damage=structural,
                drivetrain=_drive(text), **reported_attributes(text), airbag_deployment=_history_from_text(text).get("airbag_deployment"), repair_issues=disclosed_issues(text), mpg_combined=_mpg(text), availability_status="Listed on Autotrader",
                last_checked=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                data_sources={"listing": "reported", "title_status": "reported" if title_status != "unknown" else "unknown",
                              "accidents": "reported" if accidents is not None else "unknown", "owners": "reported" if owners is not None else "unknown"},
            )
            out.append(v)
        return out

    def search(self, filters: SearchFilters, on_batch=None, cancel_event=None) -> list[VehicleListing]:
        out: list[VehicleListing] = []
        seen: set[str] = set()
        signatures: set[tuple[str, ...]] = set()
        self.last_fetch_modes = set()
        for page in _rotating_pages(self.refresh_cycle, self.page_limit):
            if cancel_event is not None and cancel_event.is_set():
                break
            offset = (page - 1) * 25
            url = self.search_url(filters, offset)
            html = self._fetch(url)
            items = self._parse_search_page(html, url)
            signature = tuple(sorted(v.vin or v.source_url.split("?")[0] for v in items))
            if not items or signature in signatures:
                continue
            signatures.add(signature)
            batch: list[VehicleListing] = []
            for v in items:
                key = v.vin or v.source_url.split("?")[0]
                if key in seen:
                    continue
                seen.add(key)
                if _cheap_matches(v, filters):
                    out.append(v)
                    batch.append(v)
            if batch and on_batch:
                on_batch(batch)
        return out



class WebDiscoveryProvider(ListingProvider):
    """Fallback that discovers public dealer/marketplace detail pages through search engines."""

    name = "Local dealers"
    ddg_endpoint = "https://html.duckduckgo.com/html/"
    bing_endpoint = "https://www.bing.com/search"
    # A fallback pass, not a crawler: every extra candidate is another live page fetch
    # that delays search completion. Keep the window small and bounded.
    MAX_CANDIDATES = 8
    MAX_LINKS_PER_ENGINE = 24

    def __init__(self, timeout: int = 6, detail_workers: int = 4):
        self.timeout = timeout
        self.detail_workers = detail_workers
        self.fetcher = HybridFetcher(UA, timeout=timeout, profile_name="discovery")
        self.last_fetch_modes: set[str] = set()
        self._last_discovery_error = ""

    @staticmethod
    def _unwrap(href: str) -> str:
        if not href:
            return ""
        if href.startswith("//"):
            href = "https:" + href
        p = urlparse(href)
        if "duckduckgo.com" in p.netloc and p.path.startswith("/l/"):
            q = parse_qs(p.query)
            if q.get("uddg"):
                return unquote(q["uddg"][0])
        if "bing.com" in p.netloc and p.path.startswith("/ck/"):
            # Bing wraps result links in bing.com/ck/a?...&u=a1<base64url target>.
            target = (parse_qs(p.query).get("u") or [""])[0]
            if target.startswith("a1"):
                encoded = target[2:]
                try:
                    decoded = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode("utf-8")
                except (ValueError, UnicodeError):
                    decoded = ""
                if decoded.startswith(("http://", "https://")):
                    return decoded
        return href

    @staticmethod
    def _candidate(url: str) -> bool:
        try:
            p = urlparse(url)
        except Exception:
            return False
        if p.scheme not in {"http", "https"}:
            return False
        domain = p.netloc.lower()
        if any(x in domain for x in ("youtube.", "facebook.", "instagram.", "reddit.", "wikipedia.", "tiktok.")):
            return False
        # This provider exists for source diversity. Marketplace adapters already handle
        # these domains, so public-web discovery should favor actual dealer inventory.
        if any(x in domain for x in ("truecar.", "cars.com", "autotrader.", "cargurus.", "edmunds.", "carvana.")):
            return False
        text = (domain + p.path).lower()
        return any(h in text for h in ("vehicle", "vehicledetail", "inventory", "used-", "cars-for-sale", "listing", "details"))

    def _query(self, f: SearchFilters) -> str:
        bits = ["local dealer used car inventory", f.location, discovery_keyword(f)]
        if f.min_year is not None:
            bits.append(f"{f.min_year} or newer")
        if f.max_price is not None:
            bits.append(f"under ${f.max_price}")
        if f.max_mileage is not None:
            bits.append(f"under {f.max_mileage} miles")
        bits.extend(["VIN", "dealer"])
        return " ".join(str(x) for x in bits if x)

    def search_url(self, f: SearchFilters) -> str:
        return f"https://www.bing.com/search?{urlencode({'q': self._query(f)})}"

    def _discover(self, f: SearchFilters) -> list[str]:
        q = self._query(f)
        urls: list[str] = []
        seen: set[str] = set()
        reachable = False
        self._last_discovery_error = ""
        # One result page per engine is intentionally enough here; this is a fallback,
        # not the primary inventory crawler. Marketplace adapters do the full pagination.
        for endpoint, params, selector in (
            (self.ddg_endpoint, {"q": q}, "a.result__a"),
            (self.bing_endpoint, {"q": q}, "li.b_algo h2 a, h2 a"),
        ):
            try:
                url = endpoint + "?" + urlencode(params)
                res = self.fetcher.fetch(url)
                self.last_fetch_modes.add(res.mode)
                reachable = True
                soup = BeautifulSoup(res.html, "html.parser")
                for a in soup.select(selector)[:self.MAX_LINKS_PER_ENGINE]:
                    u = self._unwrap(a.get("href", ""))
                    clean = u.split("#")[0]
                    if self._candidate(clean) and clean not in seen:
                        seen.add(clean)
                        urls.append(clean)
                        if len(urls) >= self.MAX_CANDIDATES:
                            break
                if urls:
                    break
            except Exception as exc:
                self._last_discovery_error = str(exc)
                continue
        if not reachable and not urls:
            # Report an unreachable fallback instead of posing as a reachable source
            # with zero results; this keeps the all-sources-failed message accurate.
            raise RuntimeError("search engines unavailable: " + (self._last_discovery_error or "no response"))
        return urls[:self.MAX_CANDIDATES]

    def search(self, filters: SearchFilters, on_batch=None, cancel_event=None) -> list[VehicleListing]:
        self.last_fetch_modes = set()
        if cancel_event is not None and cancel_event.is_set():
            return []
        urls = self._discover(filters)
        if not urls or (cancel_event is not None and cancel_event.is_set()):
            return []

        out: list[VehicleListing] = []
        result_q: queue.Queue = queue.Queue()
        sem = threading.Semaphore(max(1, self.detail_workers))

        def worker(u: str):
            if cancel_event is not None and cancel_event.is_set():
                result_q.put(None)
                return
            with sem:
                if cancel_event is not None and cancel_event.is_set():
                    result_q.put(None)
                    return
                try:
                    res = self.fetcher.fetch(u)
                    self.last_fetch_modes.add(res.mode)
                    v = parse_listing_html(u, res.html, source_name="Local dealer")
                    v.source_links = {"Local dealer": u}
                    v.availability_status = "Dealer listing page found"
                    v.last_checked = datetime.now(timezone.utc).isoformat(timespec="seconds")
                    result_q.put(v if _cheap_matches(v, filters) else None)
                except Exception:
                    result_q.put(None)

        threads = [threading.Thread(target=worker, args=(u,), daemon=True, name="CarScoutDealerLookup") for u in urls[:self.MAX_CANDIDATES]]
        for t in threads:
            t.start()
        remaining = len(threads)
        while remaining:
            if cancel_event is not None and cancel_event.is_set():
                break
            try:
                v = result_q.get(timeout=0.1)
            except queue.Empty:
                continue
            remaining -= 1
            if v is not None:
                out.append(v)
                if on_batch:
                    on_batch([v])
        return out


class LiveInventoryProvider(ListingProvider):
    """Composite live inventory source optimized for responsive desktop searching.

    Three marketplace sources run concurrently with direct HTTP only. Results are
    streamed page-by-page through ``on_batch`` so the UI can show useful inventory
    before a full scan is finished. Slow browser automation is never used here.

    A bounded local-dealer discovery pass also runs concurrently so a large TrueCar
    result set does not hide every other source. Duplicate VINs retain all source links.
    """

    name = "live"
    def __init__(self, *, refresh_cycle: int = 0, page_limit: int = 5):
        self.refresh_cycle = max(0, int(refresh_cycle))
        self.page_limit = max(1, int(page_limit))
        self.discovery_provider = WebDiscoveryProvider(timeout=4, detail_workers=3)
        self.primary_providers: list[ListingProvider] = [
            TrueCarProvider(timeout=6, refresh_cycle=self.refresh_cycle, page_limit=self.page_limit),
            CarsComProvider(timeout=6, refresh_cycle=self.refresh_cycle, page_limit=self.page_limit),
            AutoTraderProvider(timeout=6, refresh_cycle=self.refresh_cycle, page_limit=self.page_limit),
            self.discovery_provider,
        ]
        # Keep a public providers list for source-link UI/tests.
        self.providers: list[ListingProvider] = list(self.primary_providers)
        self.last_errors: list[str] = []
        self.last_statuses: list[dict] = []

    def source_search_urls(self, filters: SearchFilters) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for p in self.providers:
            fn = getattr(p, "search_url", None)
            if not callable(fn):
                continue
            try:
                url = fn(filters)
            except TypeError:
                try:
                    url = fn(filters, 1)
                except Exception:
                    continue
            except Exception:
                continue
            if url:
                out.append((getattr(p, "name", p.__class__.__name__), url))
        seen = set()
        clean = []
        for name, url in out:
            key = (name, url)
            if key not in seen:
                seen.add(key)
                clean.append((name, url))
        return clean

    @staticmethod
    def _key(v: VehicleListing) -> str:
        return (v.vin or "").strip().upper() or (v.source_url or "").split("#")[0] or v.id

    def search(self, filters: SearchFilters, on_batch=None, cancel_event=None) -> list[VehicleListing]:
        self.last_errors = []
        self.last_statuses = []
        by_key: dict[str, VehicleListing] = {}
        lock = threading.Lock()
        cancel_event = cancel_event or threading.Event()

        def accept_batch(provider, items: list[VehicleListing]):
            if cancel_event.is_set():
                return
            fresh: list[VehicleListing] = []
            with lock:
                for v in items:
                    if v.source and v.source_url and not v.source_links:
                        v.source_links = {v.source: v.source_url}
                    key = self._key(v)
                    old = by_key.get(key)
                    if old is None:
                        by_key[key] = v
                        fresh.append(v)
                        continue

                    merged_links = dict(old.source_links or {})
                    if old.source and old.source_url:
                        merged_links.setdefault(old.source, old.source_url)
                    merged_links.update(v.source_links or {})
                    if v.source and v.source_url:
                        merged_links.setdefault(v.source, v.source_url)

                    by_key[key] = merge(old, v)
                    fresh.append(by_key[key])
            if fresh and on_batch and not cancel_event.is_set():
                on_batch(fresh, getattr(provider, "name", provider.__class__.__name__))

        def run_provider(provider):
            started = datetime.now(timezone.utc)
            try:
                try:
                    items = provider.search(
                        filters,
                        on_batch=lambda batch: accept_batch(provider, batch),
                        cancel_event=cancel_event,
                    )
                except TypeError:
                    try:
                        items = provider.search(filters, on_batch=lambda batch: accept_batch(provider, batch))
                    except TypeError:
                        items = provider.search(filters)
                    accept_batch(provider, items)
                elapsed = (datetime.now(timezone.utc) - started).total_seconds()
                return provider, items, None, elapsed
            except Exception as exc:
                elapsed = (datetime.now(timezone.utc) - started).total_seconds()
                return provider, [], exc, elapsed

        def record_status(provider, items, exc, elapsed):
            name = getattr(provider, "name", provider.__class__.__name__)
            accept_batch(provider, items)
            modes = sorted(getattr(provider, "last_fetch_modes", set()))
            status = {
                "name": name,
                "count": len(items),
                "ok": exc is None,
                "error": str(exc) if exc is not None else "",
                "seconds": round(elapsed, 1),
                "mode": "+".join(modes) if modes else "",
            }
            fn = getattr(provider, "search_url", None)
            if callable(fn):
                try:
                    status["search_url"] = fn(filters)
                except TypeError:
                    try:
                        status["search_url"] = fn(filters, 1)
                    except Exception:
                        status["search_url"] = ""
                except Exception:
                    status["search_url"] = ""
            self.last_statuses.append(status)
            if exc is not None:
                self.last_errors.append(f"{name}: {exc}")

        primaries = list(self.providers)

        # Use daemon workers instead of ThreadPoolExecutor. Slow sources never block app exit.
        result_q: queue.Queue = queue.Queue()

        def source_worker(provider):
            result_q.put(run_provider(provider))

        threads = [
            threading.Thread(
                target=source_worker,
                args=(provider,),
                daemon=True,
                name=f"CarScoutSource-{getattr(provider, 'name', provider.__class__.__name__)}",
            )
            for provider in primaries
        ]
        for t in threads:
            t.start()

        pending = len(threads)
        completed_names: set[str] = set()
        while pending:
            if cancel_event.is_set():
                break
            try:
                provider, items, exc, elapsed = result_q.get(timeout=0.1)
            except queue.Empty:
                continue
            pending -= 1
            completed_names.add(getattr(provider, "name", provider.__class__.__name__))
            record_status(provider, items, exc, elapsed)

        if cancel_event.is_set():
            for provider in primaries:
                name = getattr(provider, "name", provider.__class__.__name__)
                if name not in completed_names:
                    status = {"name": name, "count": 0, "ok": True, "error": "Search stopped by user.", "seconds": 0.0, "mode": "cancelled"}
                    fn = getattr(provider, "search_url", None)
                    if callable(fn):
                        try:
                            status["search_url"] = fn(filters)
                        except TypeError:
                            try:
                                status["search_url"] = fn(filters, 1)
                            except Exception:
                                status["search_url"] = ""
                        except Exception:
                            status["search_url"] = ""
                    self.last_statuses.append(status)

        return list(by_key.values())
