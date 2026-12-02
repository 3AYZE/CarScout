from __future__ import annotations

import re
import time
import requests
from dataclasses import dataclass, asdict
from datetime import date, datetime, timezone
from typing import Iterable
from xml.etree import ElementTree as ET

from bs4 import BeautifulSoup

from .browser_fetch import HybridFetcher
from ..models import VehicleListing
from .. import store
from ..research_catalog import VehicleCatalog, PublicVehicleResearchAgent, catalog_key, market_key
from ..vehicle_identity import normalize_model_trim, is_known_discontinued, split_vehicle_title

UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "Chrome/124 Safari/537.36"
}
CURRENT_YEAR = date.today().year


def _trace_event(trace: list[dict] | None, stage: str, source: str, status: str, detail: str = "", url: str = "", **extra):
    if trace is None:
        return
    item = {
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "stage": stage,
        "source": source,
        "status": status,
        "detail": str(detail or "")[:1600],
        "url": str(url or "")[:1200],
    }
    for key, value in extra.items():
        if value is not None:
            item[key] = value
    trace.append(item)


class PersistentResearchTrace(list):
    """Latest-run diagnostic trace persisted after every step.

    If a network source hangs until its timeout, the UI can still show which source was
    being attempted instead of waiting for the entire research job to finish.
    """
    def __init__(self, key: str, vehicle: VehicleListing, allow_browser: bool):
        super().__init__()
        self.key=key
        self.vehicle=vehicle
        self.allow_browser=bool(allow_browser)
        self.started=time.monotonic()

    def append(self, item):
        super().append(item)
        try:
            store.set_research_log(self.key,{
                "vehicle": {
                    "year":self.vehicle.year,"make":self.vehicle.make,"model":self.vehicle.model,
                    "trim":self.vehicle.trim,"vin":self.vehicle.vin or "","engine":self.vehicle.engine,
                    "drivetrain":self.vehicle.drivetrain,"listing_price":self.vehicle.price,
                    "mileage":self.vehicle.mileage,
                },
                "status":"resolving",
                "browser_fallback":self.allow_browser,
                "events":list(self),
                "summary":"Research is still running. The last step below is the current/most recent stage.",
                "duration_seconds":round(time.monotonic()-self.started,3),
            })
        except Exception:
            pass


@dataclass
class PriceReferenceResult:
    original_msrp: int | None = None
    original_msrp_source: str = ""
    original_msrp_source_url: str = ""
    original_msrp_confidence: str = "unknown"
    latest_new_price: int | None = None
    latest_model_year: int | None = None
    latest_model_trim: str = ""
    latest_new_price_source: str = ""
    latest_new_price_source_url: str = ""
    latest_new_price_confidence: str = "unknown"
    latest_model_match: str = "unknown"
    comparable_new_price: int | None = None
    comparable_new_checked: str = ""
    comparable_new_source: str = ""
    comparable_new_url: str = ""
    comparable_new_dealer: str = ""
    comparable_new_confidence: str = "unknown"
    status: str = "unavailable"  # resolved | partial | unavailable | cached

    def payload(self) -> dict:
        return asdict(self)


_STOP = {
    "sedan", "coupe", "cabriolet", "convertible", "hatchback", "wagon", "suv",
    "awd", "fwd", "rwd", "4wd", "4x4", "quattro", "xdrive", "4matic", "automatic",
    "transmission", "north", "america", "natl", "cvt", "at", "mt",
    "door", "doors", "style", "styles", "package",
}


def _slug(value: str) -> str:
    value = (value or "").lower().replace("&", " and ")
    value = re.sub(r"[^a-z0-9]+", "_", value)
    return re.sub(r"_+", "_", value).strip("_")


def _dash_slug(value: str) -> str:
    """URL slug used by Edmunds-style make/model paths."""
    value = (value or "").lower().replace("&", " and ")
    value = re.sub(r"[^a-z0-9]+", "-", value)
    return re.sub(r"-+", "-", value).strip("-")


def _norm(value: str) -> str:
    value = (value or "").lower()
    value = value.replace("4matic", "awd").replace("xdrive", "awd").replace("quattro", "awd")
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return " ".join(value.split())


def _tokens(value: str) -> set[str]:
    return {x for x in _norm(value).split() if len(x) > 1 and x not in _STOP}


def _money_values(text: str) -> list[int]:
    out = []
    for m in re.finditer(r"\$\s*([0-9]{2,3}(?:,[0-9]{3})+)", text or ""):
        try:
            v = int(m.group(1).replace(",", ""))
        except ValueError:
            continue
        if 9000 <= v <= 350000:
            out.append(v)
    return out


def _model_candidates(v: VehicleListing) -> list[str]:
    """Cars.com Research uses model-family slugs that are usually predictable.

    A few manufacturers split a marketing family into engine-level research pages. The
    candidate list keeps those aliases contained in this adapter instead of leaking
    source-specific naming into the rest of CarScout.
    """
    model = _slug(v.model)
    out = [model] if model else []
    make = _norm(v.make)
    trim = _norm(v.trim)

    if make == "bmw":
        # Cars.com uses 330 / M340 / 540 etc. rather than the broad "3 Series" /
        # "5 Series" family for many research pages. Exact trim wins; when a
        # marketplace only says "3 Series", use the generation's base numeric model
        # as a clearly labeled model-base MSRP rather than returning nothing.
        matched = False
        for source in (trim, _norm(v.model)):
            m = re.search(r"\b(m?\d{3})[a-z]*\b", source)
            if m:
                out.insert(0, m.group(1))
                matched = True
                break
        if not matched:
            family = re.search(r"\b([234578])\s*series\b", _norm(v.model))
            base_alias = {"2": "230", "3": "330", "4": "430", "5": "530", "7": "740", "8": "840"}
            if family and family.group(1) in base_alias:
                out.insert(0, base_alias[family.group(1)])
    if make == "mazda" and "mx 30" in _norm(v.model):
        out = ["mx_30_ev", "mx_30"] + out

    # Preserve order and avoid needless 404s.
    seen = set(); result = []
    for item in out:
        if item and item not in seen:
            seen.add(item); result.append(item)
    return result


def reference_key(v: VehicleListing) -> str:
    """Stable configuration key for MSRP/latest-model enrichment.

    Location is intentionally excluded: stable vehicle research is shared across every
    listing and every city. Nearby-new inventory keeps its own market_key separately.
    """
    return catalog_key(v)


def _location_slug(value: str) -> str:
    value = (value or "").strip().lower()
    if not value:
        return ""
    parts = [x.strip() for x in value.split(",") if x.strip()]
    city = re.sub(r"[^a-z0-9]+", "_", parts[0]).strip("_") if parts else ""
    state = re.sub(r"[^a-z0-9]+", "", parts[1]).strip() if len(parts) > 1 else ""
    return f"{city}-{state}" if city and state else city


class NhtsaVinPriceProvider:
    """Free VIN-level base-price fallback from NHTSA vPIC.

    vPIC does not guarantee that every manufacturer populates BasePrice and it is not a
    factory window sticker, so CarScout labels it as a base-price reference rather than
    pretending it is the exact configured MSRP. It is still valuable because it is an
    independent government source and does not depend on marketplace scraping.
    """

    name = "NHTSA vPIC"
    base = "https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValuesExtended"

    def __init__(self, timeout: int = 5):
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(UA)
        self._vin_cache: dict[str, tuple[dict, str]] = {}

    def decode(self, v: VehicleListing) -> tuple[dict, str]:
        vin=(v.vin or "").strip().upper()
        if len(vin) != 17:
            return {}, "VIN unavailable"
        if vin in self._vin_cache:
            return self._vin_cache[vin]
        url=f"{self.base}/{vin}?format=json"
        try:
            r=self.session.get(url,timeout=self.timeout)
            r.raise_for_status()
            payload=r.json(); rows=payload.get("Results") or []; row=rows[0] if rows else {}
            result=(dict(row),url)
        except Exception as exc:
            result=({},str(exc))
        self._vin_cache[vin]=result
        return result

    def resolve_identity(self, v: VehicleListing) -> tuple[dict, str]:
        row,source=self.decode(v)
        if not row:
            return {},source
        out={
            "make": row.get("Make") or "",
            "model": row.get("Model") or "",
            "trim": row.get("Trim") or row.get("Series") or "",
            "drivetrain": row.get("DriveType") or "",
            "engine": row.get("EngineModel") or row.get("EngineConfiguration") or "",
        }
        return {k:str(vv).strip() for k,vv in out.items() if str(vv or "").strip()},source

    @staticmethod
    def _to_price(value) -> int | None:
        if value in (None, ""):
            return None
        text = str(value).replace("$", "").replace(",", "").strip()
        try:
            price = int(float(text))
        except Exception:
            return None
        return price if 9000 <= price <= 350000 else None

    def resolve_year(self, v: VehicleListing, year: int) -> tuple[int | None, str, str, str]:
        vin = (v.vin or "").strip().upper()
        if int(year) != int(v.year) or len(vin) != 17:
            return None, "", "unknown", ""
        row,source=self.decode(v)
        if not row:
            return None,"","unknown",source
        # BasePrice is the documented vPIC field seen for manufacturers that
        # contribute it. Keep a couple of defensive aliases for API revisions.
        for key in ("BasePrice", "Base Price ($)", "Base Price"):
            price=self._to_price(row.get(key))
            if price:
                return price,"VIN base price","model_base",source
        return None,"","unknown",source

    def resolve_latest(self, v: VehicleListing):
        return None, None, "", "unknown", "unknown", ""


class SearchSnippetPriceProvider:
    """Last-resort free MSRP resolver using public search-result snippets.

    Some pricing sites render correctly in a normal browser but block direct Python
    requests. Search indexes often still expose the model year, trim and MSRP in the
    result snippet. CarScout uses this only after direct reference providers fail and
    labels the result as a close/model-base match. Browser fallback is reserved for a
    selected/compared vehicle so bulk searches stay responsive.
    """

    name = "Public web reference"
    base = "https://www.bing.com/search"

    def __init__(self, timeout: int = 5):
        self.fetcher = HybridFetcher(UA, timeout=timeout, profile_name="price-search")

    def _fetch_query(self, query: str, *, allow_browser: bool = False) -> tuple[str, str]:
        from urllib.parse import quote_plus
        # RSS is deliberately preferred because Bing's HTML result containers change
        # often. RSS remains a free public endpoint and needs no API key/quota.
        rss = f"{self.base}?q={quote_plus(query)}&format=rss&count=10&setlang=en-us"
        try:
            result=self.fetcher.fetch(rss,expected_markers=(),allow_browser=False,memory_cache_seconds=3600)
            if self._blocks(result.html):
                return result.html, result.final_url or rss
        except Exception:
            pass
        url = f"{self.base}?q={quote_plus(query)}&count=10&setlang=en-us"
        result = self.fetcher.fetch(url, expected_markers=(), allow_browser=allow_browser, memory_cache_seconds=3600)
        return result.html, result.final_url or url

    @staticmethod
    def _blocks(html: str) -> list[tuple[str, str]]:
        raw=html or ""
        out=[]; seen=set()
        # Bing RSS results: parse as XML so <link> is not treated as an HTML void tag.
        if "<rss" in raw.lower() or "<channel" in raw.lower():
            try:
                root=ET.fromstring(raw)
                for item in root.findall(".//item")[:20]:
                    title=(item.findtext("title") or "").strip()
                    desc=(item.findtext("description") or "").strip()
                    href=(item.findtext("link") or "").strip()
                    text=re.sub(r"\s+"," ",BeautifulSoup(title+" "+desc,"html.parser").get_text(" ",strip=True))
                    if text:
                        key=(text[:220],href)
                        if key not in seen:
                            seen.add(key); out.append((text,href))
            except Exception:
                pass
            if out:
                return out[:20]
        soup = BeautifulSoup(raw, "html.parser")
        nodes = soup.select("li.b_algo") or soup.select(".b_algo") or soup.select("#b_results > li")
        if not nodes:
            nodes = soup.find_all(["li", "article"], limit=40)
        for node in nodes[:30]:
            text = re.sub(r"\s+", " ", node.get_text(" ", strip=True))
            a = node.find("a", href=True)
            href = str(a.get("href") or "") if a else ""
            if text:
                key=(text[:220],href)
                if key not in seen:
                    seen.add(key); out.append((text, href))
        # Last-resort parser for changed Bing layouts.
        if len(out) < 3:
            for a in soup.find_all("a",href=True):
                href=str(a.get("href") or "")
                if not href.startswith("http"):
                    continue
                node=a.parent or a
                text=re.sub(r"\s+"," ",node.get_text(" ",strip=True))
                if 30 <= len(text) <= 1400:
                    key=(text[:220],href)
                    if key not in seen:
                        seen.add(key); out.append((text,href))
                if len(out)>=30:
                    break
        return out

    @staticmethod
    def _pick(blocks: list[tuple[str, str]], v: VehicleListing, year: int) -> tuple[int | None, str, str]:
        make_model = _tokens(f"{v.make} {v.model}")
        trim_tokens = _tokens(" ".join(x for x in [v.trim, v.engine, v.drivetrain] if x))
        best = None
        for text, href in blocks:
            low = _norm(text)
            if str(year) not in text or "msrp" not in low:
                continue
            tokens = _tokens(text + " " + href.replace("/", " ").replace("-", " "))
            base_overlap = len(make_model & tokens) / max(1, len(make_model))
            if base_overlap < 0.60:
                continue
            authority = 0.0
            h = href.lower()
            if "edmunds.com" in h:
                authority += 0.25
            elif any(x in h for x in ("toyota.com", "lexus.com", "bmwusa.com", "mbusa.com", "audiusa.com", "honda.com", "ford.com", "chevrolet.com")):
                authority += 0.30
            elif any(x in h for x in ("kbb.com", "carsdirect.com")):
                authority += 0.15
            trim_overlap = len(trim_tokens & tokens) / max(1, len(trim_tokens)) if trim_tokens else 0.0
            values = _money_values(text)
            if not values:
                continue
            # Search snippets frequently list every trim in ascending MSRP order. If
            # we cannot associate a specific trim confidently, the lowest value is a
            # safe model-base comparison rather than a fabricated exact sticker price.
            value = min(values)
            score = base_overlap + authority + (0.45 * trim_overlap)
            if trim_tokens and trim_overlap >= 0.55:
                # Prefer the price immediately following the exact trim phrase. This
                # avoids a snippet such as "LE $24k ... SE $26k ... XSE $30k" from
                # assigning the LE base price to an SE listing merely because all trim
                # names appear in the same search-result snippet.
                money_matches=list(re.finditer(r"\$\s*([0-9]{2,3}(?:,[0-9]{3})+)", text))
                contextual=[]
                trim_raw=(v.trim or "").strip()
                trim_hits=[]
                if trim_raw:
                    # Word boundaries prevent SE from matching inside XSE. Flexible
                    # whitespace handles multi-word trims such as Premium Plus.
                    parts=[re.escape(x) for x in re.split(r"\s+",trim_raw) if x]
                    if parts:
                        pat=r"(?<![A-Za-z0-9])" + r"\s+".join(parts) + r"(?![A-Za-z0-9])"
                        trim_hits=[m for m in re.finditer(pat,text,re.I)]
                for m in money_matches:
                    ctx=_tokens(text[max(0,m.start()-80):min(len(text),m.end()+80)])
                    ov=len(trim_tokens & ctx)/max(1,len(trim_tokens))
                    distance=9999
                    for tm in trim_hits:
                        d=m.start()-tm.end()
                        if 0 <= d <= 120:
                            distance=min(distance,d)
                    try: val=int(m.group(1).replace(",",""))
                    except Exception: continue
                    if 9000 <= val <= 350000:
                        exact_bonus=1.0 if distance < 9999 else 0.0
                        contextual.append((exact_bonus, -distance, ov, val))
                if contextual:
                    contextual.sort(reverse=True)
                    exact_bonus,_neg_dist,ov,best_value=contextual[0]
                    if exact_bonus or ov >= 0.55:
                        value=best_value
                        score += 0.25 if exact_bonus else 0.12
            candidate=(score,value,text,href,trim_overlap)
            if best is None or candidate[0] > best[0]:
                best=candidate
        if best is None:
            return None,"","unknown"
        score,value,text,href,trim_overlap=best
        conf="close" if trim_tokens and trim_overlap >= 0.45 else "model_base"
        return value, href or text[:180], conf

    def resolve_year(self, v: VehicleListing, year: int, *, allow_browser: bool = False) -> tuple[int | None, str, str, str]:
        make,model,trim_value=normalize_model_trim(v.make,v.model,v.trim)
        trim = f" {trim_value}" if trim_value else ""
        queries = [
            f'site:edmunds.com "{int(year)} {make} {model}{trim}" MSRP',
            f'"{int(year)} {make} {model}{trim}" "Starting MSRP"',
            f'"{int(year)} {make} {model}" MSRP',
        ]
        last=""
        for idx,q in enumerate(queries):
            try:
                html,url=self._fetch_query(q,allow_browser=(allow_browser and idx==0))
                price,source,conf=self._pick(self._blocks(html),v,int(year))
                if price:
                    return price, f"Search reference: {source or url}", conf, source or url
            except Exception as exc:
                last=str(exc)
        return None,"","unknown",last

    def resolve_latest(self, v: VehicleListing, *, allow_browser: bool = False):
        discontinued,end_year=is_known_discontinued(v.make,v.model,CURRENT_YEAR)
        if discontinued:
            return None,end_year,f"Discontinued after {end_year}","unknown","discontinued",""
        # Current model year first. A next-year model is accepted only if a real price
        # result exists; never walk backwards and call an old model the latest.
        for year in (CURRENT_YEAR, CURRENT_YEAR + 1):
            price,label,conf,source=self.resolve_year(v,year,allow_browser=allow_browser)
            if price:
                match="close" if conf=="close" else "approximate"
                return price,year,label,conf,match,source
        return None,None,"","unknown","unknown",""


class EdmundsPriceProvider:
    """Primary MSRP resolver using Edmunds' public year/trim pricing pages.

    CarScout previously depended on Cars.com Research for MSRP enrichment. That is a
    poor dependency when Cars.com inventory access is blocked on the same network. The
    Edmunds adapter is deliberately independent and only performs short, cached direct
    requests. If Edmunds is unavailable, Cars.com Research remains a fallback.
    """

    name = "Edmunds"
    base = "https://www.edmunds.com"

    def __init__(self, timeout: int = 5):
        self.fetcher = HybridFetcher(UA, timeout=timeout, profile_name="edmunds-price")

    @staticmethod
    def _make_slug(make: str) -> str:
        aliases = {
            "mercedes benz": "mercedes-benz",
            "land rover": "land-rover",
            "alfa romeo": "alfa-romeo",
            "aston martin": "aston-martin",
        }
        n = _norm(make)
        return aliases.get(n, _dash_slug(make))

    @staticmethod
    def _model_slugs(v: VehicleListing) -> list[str]:
        raw = _dash_slug(v.model)
        out = [raw] if raw else []
        # Common marketplace family aliases.
        aliases = {
            ("bmw", "3 series"): "3-series",
            ("bmw", "5 series"): "5-series",
            ("bmw", "7 series"): "7-series",
            ("bmw", "4 series"): "4-series",
            ("mercedes benz", "c class"): "c-class",
            ("mercedes benz", "e class"): "e-class",
            ("mercedes benz", "s class"): "s-class",
            ("toyota", "corolla cross"): "corolla-cross",
            ("toyota", "grand highlander"): "grand-highlander",
            ("land rover", "range rover"): "range-rover",
            ("land rover", "range rover sport"): "range-rover-sport",
            ("land rover", "range rover evoque"): "range-rover-evoque",
        }
        alias = aliases.get((_norm(v.make), _norm(v.model)))
        if alias:
            out.insert(0, alias)
        seen=[]
        for x in out:
            if x and x not in seen:
                seen.append(x)
        return seen

    def _urls(self, v: VehicleListing, year: int) -> list[str]:
        make = self._make_slug(v.make)
        urls=[]
        for model in self._model_slugs(v):
            root=f"{self.base}/{make}/{model}/{int(year)}"
            urls.extend([f"{root}/msrp/", f"{root}/trims/", f"{root}/"])
        return urls

    def _fetch(self, url: str) -> str:
        # Do not launch hidden browser automation during normal search/enrichment.
        result = self.fetcher.fetch(
            url,
            expected_markers=("MSRP", "Starting MSRP", "starts at", "Pricing"),
            allow_browser=False,
            memory_cache_seconds=3600,
        )
        return result.html

    @staticmethod
    def _candidate_blocks(html: str) -> list[tuple[str, int]]:
        soup = BeautifulSoup(html or "", "html.parser")
        found: list[tuple[str, int]] = []

        # Structured rows/cards first. Edmunds usually exposes trim + MSRP together.
        for node in soup.find_all(["tr", "li", "article", "section", "div"]):
            try:
                text = re.sub(r"\s+", " ", node.get_text(" ", strip=True))
            except Exception:
                continue
            if not text or len(text) > 900 or "$" not in text:
                continue
            low=text.lower()
            if "msrp" not in low and "starts at" not in low and "starting" not in low:
                continue
            values=_money_values(text)
            # Avoid broad containers that mention several trims/prices; they make an
            # exact trim token (e.g. SE) appear next to the wrong MSRP. Table rows and
            # list items are allowed to carry more than one number, but generic DIVs
            # must describe one price only.
            if len(values) > 1 and getattr(node, "name", "") not in {"tr", "li", "article"}:
                continue
            for value in values[:4]:
                found.append((text, value))

        # Text fallbacks support pages whose table semantics are flattened. Only use
        # them when structured row/card extraction found nothing; otherwise a page-wide
        # sentence can mention every trim and incorrectly associate the base MSRP with
        # an exact trim token.
        if not found:
            text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
            patterns = [
                r"([A-Za-z0-9+\- ]{1,80})\s+-\s*\$\s*([0-9]{2,3}(?:,[0-9]{3})+)\s+MSRP",
                r"([A-Za-z0-9+\- ]{1,90}).{0,80}?Starting MSRP\s*:?\s*\$\s*([0-9]{2,3}(?:,[0-9]{3})+)",
                r"([A-Za-z0-9+\- ]{1,90}).{0,100}?starts at\s*\$\s*([0-9]{2,3}(?:,[0-9]{3})+)",
            ]
            for pat in patterns:
                for m in re.finditer(pat, text, re.I):
                    try:
                        value=int(m.group(2).replace(",", ""))
                    except Exception:
                        continue
                    if 9000 <= value <= 350000:
                        found.append((m.group(0), value))

            # Some model overview pages expose only "least-expensive ... MSRP of about $X".
            if not found:
                for m in re.finditer(r"(?:MSRP|Suggested Retail Price).{0,100}?\$\s*([0-9]{2,3}(?:,[0-9]{3})+)", text, re.I):
                    try:
                        value=int(m.group(1).replace(",", ""))
                    except Exception:
                        continue
                    if 9000 <= value <= 350000:
                        st=max(0,m.start()-140); en=min(len(text),m.end()+100)
                        found.append((text[st:en], value))

        dedup=[]; seen=set()
        for label,value in found:
            key=(_norm(label)[:240],value)
            if key not in seen:
                seen.add(key); dedup.append((label,value))
        return dedup

    @staticmethod
    def _pick(blocks: list[tuple[str, int]], v: VehicleListing) -> tuple[int | None, str, str]:
        if not blocks:
            return None, "", "unknown"
        target=" ".join(x for x in [v.trim, v.engine, v.drivetrain] if x)
        tokens=_tokens(target)
        if not tokens:
            price=min(value for _label,value in blocks)
            label=next((label for label,value in blocks if value==price),"")
            return price,label,"model_base"

        scored=[]
        trim_norm=_norm(v.trim)
        for label,value in blocks:
            ln=_norm(label); lt=_tokens(label)
            overlap=len(tokens & lt)/max(1,len(tokens))
            literal=0.0
            if trim_norm and trim_norm in ln:
                literal += 0.55
            # Drive/powertrain terms help separate AWD / hybrid / performance variants.
            for token in ("awd","hybrid","plug","m340","330","45","55"):
                if token in _norm(target) and token in ln:
                    literal += 0.10
            scored.append((overlap+literal,value,label))
        scored.sort(reverse=True,key=lambda x:(x[0],-x[1]))
        best,label_price,label = scored[0][0], scored[0][1], scored[0][2]
        if best >= 0.85:
            conf="verified"
        elif best >= 0.42:
            conf="close"
        else:
            label_price=min(value for _label,value in blocks)
            label=next((lbl for lbl,value in blocks if value==label_price),label)
            conf="model_base"
        return label_price,label,conf

    def resolve_year(self, v: VehicleListing, year: int) -> tuple[int | None, str, str, str]:
        last=""
        for url in self._urls(v,year):
            try:
                html=self._fetch(url)
                price,label,confidence=self._pick(self._candidate_blocks(html),v)
                if price:
                    return price,label,confidence,url
            except Exception as exc:
                last=str(exc)
        return None,"","unknown",last

    def latest_year(self, v: VehicleListing) -> tuple[int | None, str | None]:
        discontinued,end_year=is_known_discontinued(v.make,v.model,CURRENT_YEAR)
        if discontinued:
            return None,None
        for year in (CURRENT_YEAR, CURRENT_YEAR + 1):
            price,_label,_confidence,_source=self.resolve_year(v,year)
            if price:
                return year, self._model_slugs(v)[0] if self._model_slugs(v) else None
        return None,None

    def resolve_latest(self, v: VehicleListing) -> tuple[int | None, int | None, str, str, str, str]:
        year,_slugv=self.latest_year(v)
        if year is None:
            return None,None,"","unknown","unknown",""
        price,label,confidence,source=self.resolve_year(v,year)
        if not price:
            return None,year,"","unknown","unknown",source
        match="exact" if confidence=="verified" else "close" if confidence=="close" else "approximate"
        return price,year,label,confidence,match,source


class CarsResearchPriceProvider:
    name = "Cars.com Research"
    base = "https://www.cars.com/research"
    shopping_base = "https://www.cars.com/shopping"

    def __init__(self, timeout: int = 5):
        self.fetcher = HybridFetcher(UA, timeout=timeout, profile_name="price-research")

    @staticmethod
    def _make_slug(make: str) -> str:
        return _slug(make)

    def _url(self, make_slug: str, model_slug: str, year: int | None = None, *, trims: bool = False) -> str:
        if year is None:
            return f"{self.base}/{make_slug}-{model_slug}/"
        suffix = "trims/" if trims else ""
        return f"{self.base}/{make_slug}-{model_slug}-{int(year)}/{suffix}"

    def _fetch(self, url: str) -> str:
        # Price enrichment never invokes hidden browser automation. If a reference site
        # blocks direct access, the app simply reports Not found and tries again later.
        result = self.fetcher.fetch(
            url,
            expected_markers=("MSRP", "Starting MSRP", "Starts at"),
            allow_browser=False,
            memory_cache_seconds=3600,
        )
        return result.html

    @staticmethod
    def _candidate_blocks(html: str) -> list[tuple[str, int]]:
        soup = BeautifulSoup(html or "", "html.parser")
        found: list[tuple[str, int]] = []

        # Associate every plausible MSRP with the smallest useful surrounding element and
        # the nearest preceding heading. This works across table/card markup revisions and
        # does not depend on source CSS classes.
        money_re = re.compile(r"\$\s*[0-9]{2,3}(?:,[0-9]{3})+")
        for node in soup.find_all(string=money_re):
            raw = str(node)
            values = _money_values(raw)
            if not values:
                continue

            best_context = ""
            parent = node.parent
            current = parent
            while current is not None:
                text = re.sub(r"\s+", " ", current.get_text(" ", strip=True))
                # Use the *smallest* ancestor that contains some descriptive text in
                # addition to the price. Climbing to the whole page makes every trim look
                # like every other trim and breaks exact matching.
                if 8 <= len(text) <= 320 and re.search(r"[A-Za-z]", text) and len(text) >= len(raw.strip()) + 3:
                    best_context = text
                    break
                if len(text) > 900:
                    break
                current = current.parent
            if not best_context and parent is not None:
                best_context = re.sub(r"\s+", " ", parent.get_text(" ", strip=True))[:320]

            heading = parent.find_previous(["h2", "h3", "h4"]) if parent is not None else None
            heading_text = re.sub(r"\s+", " ", heading.get_text(" ", strip=True)) if heading else ""
            label = (heading_text + " " + best_context).strip()
            for value in values:
                found.append((label, value))

        # Fallback for very flattened markup.
        if not found:
            text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
            for value in _money_values(text):
                found.append((text[:450], value))

        dedup = []
        seen = set()
        for label, value in found:
            key = (_norm(label)[:220], value)
            if key not in seen:
                seen.add(key); dedup.append((label, value))
        return dedup

    @staticmethod
    def _pick(blocks: list[tuple[str, int]], v: VehicleListing) -> tuple[int | None, str, str]:
        """Return (price, matched label, confidence)."""
        if not blocks:
            return None, "", "unknown"
        target = " ".join(x for x in [v.trim, v.engine, v.drivetrain] if x)
        target_tokens = _tokens(target)

        # If no trim/configuration exists in the marketplace card, return the lowest model
        # MSRP and label it model_base. It is useful context but must not masquerade as an
        # exact sticker price.
        if not target_tokens:
            price = min(value for _label, value in blocks)
            label = next((label for label, value in blocks if value == price), "")
            return price, label, "model_base"

        scored: list[tuple[float, int, str]] = []
        target_norm = _norm(target)
        for label, value in blocks:
            ln = _norm(label)
            lt = _tokens(label)
            overlap = len(target_tokens & lt) / max(1, len(target_tokens))
            # Strong bonus for literal trim sequences such as "Premium Plus" or "330i".
            literal = 0.0
            trim_norm = _norm(v.trim)
            if trim_norm and trim_norm in ln:
                literal += 0.42
            if target_norm and target_norm in ln:
                literal += 0.18
            # Avoid package-price false positives when Cars.com changes page markup.
            if "package" in ln and "starting msrp" not in ln:
                literal -= 0.35
            scored.append((overlap + literal, value, label))

        scored.sort(reverse=True, key=lambda x: (x[0], -x[1]))
        best_score, price, label = scored[0]
        if best_score >= 0.90:
            confidence = "verified"
        elif best_score >= 0.48:
            confidence = "close"
        else:
            # Weak trim match: model base is safer than pretending the price is exact.
            price = min(value for _label, value in blocks)
            label = next((lbl for lbl, value in blocks if value == price), label)
            confidence = "model_base"
        return price, label, confidence

    def resolve_year(self, v: VehicleListing, year: int) -> tuple[int | None, str, str, str]:
        make_slug = self._make_slug(v.make)
        last_error = ""
        for model_slug in _model_candidates(v):
            url = self._url(make_slug, model_slug, year, trims=True)
            try:
                html = self._fetch(url)
                blocks = self._candidate_blocks(html)
                price, label, confidence = self._pick(blocks, v)
                if price:
                    return price, label, confidence, url
            except Exception as exc:
                last_error = str(exc)
                continue
        return None, "", "unknown", last_error

    def latest_year(self, v: VehicleListing) -> tuple[int | None, str | None]:
        make_slug = self._make_slug(v.make)
        for model_slug in _model_candidates(v):
            url = self._url(make_slug, model_slug)
            try:
                html = self._fetch(url)
                soup = BeautifulSoup(html, "html.parser")
                years = []
                pattern = re.compile(rf"/research/{re.escape(make_slug)}-{re.escape(model_slug)}-(20\d{{2}})/", re.I)
                for a in soup.find_all("a", href=True):
                    m = pattern.search(str(a.get("href") or ""))
                    if m:
                        years.append(int(m.group(1)))
                # Some revisions render year cards without anchors in the first response.
                # Only then fall back to text, and keep the candidate range tightly bounded.
                if not years:
                    text = soup.get_text(" ", strip=True)
                    years = [int(x) for x in re.findall(r"\b(20\d{2})\b", text)]
                years = [y for y in years if max(v.year, CURRENT_YEAR - 5) <= y <= CURRENT_YEAR + 1]
                if years:
                    return max(years), model_slug
            except Exception:
                continue

        # Fallback if the model-overview page is unavailable: probe the current market
        # years, newest first. This is still bounded and cached.
        for y in (CURRENT_YEAR, CURRENT_YEAR + 1):
            for model_slug in _model_candidates(v):
                url = self._url(make_slug, model_slug, y, trims=True)
                try:
                    html = self._fetch(url)
                    if self._candidate_blocks(html):
                        return y, model_slug
                except Exception:
                    continue
        return None, None

    def resolve_latest(self, v: VehicleListing) -> tuple[int | None, int | None, str, str, str, str]:
        discontinued,end_year=is_known_discontinued(v.make,v.model,CURRENT_YEAR)
        if discontinued:
            return None,end_year,f"Discontinued after {end_year}","unknown","discontinued",""
        year, model_slug = self.latest_year(v)
        if year is None:
            return None, None, "", "unknown", "unknown", ""
        # Keep the used vehicle's trim/engine as the matching target for its newest sibling.
        price, label, confidence, source = self.resolve_year(v, year)
        if not price:
            return None, year, "", "unknown", "unknown", source
        match = "exact" if confidence == "verified" else "close" if confidence == "close" else "approximate"
        return price, year, label, confidence, match, source


    def resolve_local_new(self, v: VehicleListing, latest_year: int | None) -> tuple[int | None, str, str, str, str]:
        """Return a nearby NEW asking-price reference when Cars.com exposes one.

        Output: price, url, dealer, confidence, source-search URL. This is deliberately
        best-effort and never blocks core search. MSRP remains available when local new
        inventory cannot be parsed.
        """
        if latest_year is None or latest_year < CURRENT_YEAR - 1:
            return None, "", "", "unknown", ""
        location = _location_slug(v.search_location or ", ".join(x for x in [v.city, v.state] if x))
        if not location:
            return None, "", "", "unknown", ""

        make_slug = self._make_slug(v.make)
        target_tokens = _tokens(" ".join(x for x in [v.trim, v.engine, v.drivetrain] if x))
        best: tuple[float, int, str, str, str] | None = None
        last_search = ""

        for model_slug in _model_candidates(v):
            url = f"{self.shopping_base}/{make_slug}-{model_slug}-{int(latest_year)}/{location}/"
            last_search = url
            try:
                result = self.fetcher.fetch(
                    url,
                    expected_markers=("New ", "/vehicledetail/", "vehicle-card"),
                    allow_browser=False,
                    memory_cache_seconds=1800,
                )
            except Exception:
                continue
            soup = BeautifulSoup(result.html or "", "html.parser")
            headings = soup.find_all(["h2", "h3"], string=re.compile(r"\bNew\s+20\d{2}\b", re.I))
            for h in headings:
                title = re.sub(r"\s+", " ", h.get_text(" ", strip=True))
                if not re.search(rf"\bNew\s+{int(latest_year)}\b", title, re.I):
                    continue
                # Walk up to a compact card containing title + asking price.
                card = h
                for _ in range(8):
                    parent = getattr(card, "parent", None)
                    if parent is None:
                        break
                    ptext = re.sub(r"\s+", " ", parent.get_text(" ", strip=True))
                    if "$" in ptext and len(ptext) <= 2600:
                        card = parent
                    if len(ptext) > 2600:
                        break
                    else:
                        card = parent
                text = re.sub(r"\s+", " ", card.get_text(" ", strip=True))
                from .live import _price_value, _drive
                asking = _price_value(text)
                if asking is None or asking < 9000: continue
                # Compare only independently identified matching configurations.
                yy, mm, model, trim = split_vehicle_title(re.sub(r"^New\s+", "", title, flags=re.I))
                expected=normalize_model_trim(v.make,v.model,v.trim)
                observed=normalize_model_trim(mm,model,trim)
                if yy!=latest_year or tuple(map(_norm,expected))!=tuple(map(_norm,observed)) or not v.trim: continue
                drive=_drive(text)
                if not v.drivetrain or _norm(drive)!=_norm(v.drivetrain): continue
                distance=re.search(r"(\d+(?:\.\d+)?)\s*mi\.?\s*away",text,re.I)
                if v.search_radius_miles is not None and (not distance or float(distance.group(1))>v.search_radius_miles): continue
                link = ""
                a = h.find_parent("a") or card.find("a", href=re.compile(r"/vehicledetail/"))
                if a and a.get("href"):
                    href = a.get("href")
                    link = href if str(href).startswith("http") else "https://www.cars.com" + str(href)
                if "/vehicledetail/" not in link: continue
                dealer = ""
                dealer_node = card.select_one(".dealer-name") if hasattr(card, "select_one") else None
                if dealer_node:
                    dealer = re.sub(r"\s+", " ", dealer_node.get_text(" ", strip=True))

                label_tokens = _tokens(title + " " + text[:500])
                if target_tokens:
                    overlap = len(target_tokens & label_tokens) / max(1, len(target_tokens))
                    trim_norm = _norm(v.trim)
                    if trim_norm and trim_norm in _norm(title + " " + text[:500]):
                        overlap += 0.45
                else:
                    overlap = 0.20
                # Lower asking price wins among similarly matched new cars.
                score = 1.0
                candidate = (score, asking, link, dealer, title)
                if best is None or score > best[0] + 0.05 or (abs(score - best[0]) <= 0.05 and asking < best[1]):
                    best = candidate

            if best is not None and (best[0] >= 0.45 or not target_tokens):
                break

        if best is None:
            return None, "", "", "unknown", last_search
        score, asking, link, dealer, title = best
        confidence = "verified" if score >= 0.90 else "close" if score >= 0.45 else "model_base"
        return asking, link, dealer, confidence, last_search


class PriceReferenceEngine:
    """Local-catalog-first, free vehicle-reference enrichment.

    Stable data (original MSRP and latest-model MSRP) lives in CarScout's own local
    catalog and is shared across every matching listing. Live local-new inventory is
    kept separate because it changes with location and time. Missing stable data is
    researched once per normalized year/make/model/trim/drivetrain configuration using public/free sources, then
    stored locally for future searches. No paid API or cloud AI is required.
    """

    def __init__(self):
        self.catalog = VehicleCatalog()
        self.research_agent = PublicVehicleResearchAgent(timeout=4)
        # Existing direct providers remain useful as fast, free structured fallbacks.
        self.providers = [NhtsaVinPriceProvider(timeout=3), EdmundsPriceProvider(timeout=3), CarsResearchPriceProvider(timeout=3)]
        self.search_provider = SearchSnippetPriceProvider(timeout=4)
        self.local_new_provider = next(p for p in self.providers if isinstance(p, CarsResearchPriceProvider))
        self._disabled_sources: dict[str, str] = {}

    @staticmethod
    def key(v: VehicleListing) -> str:
        return reference_key(v)

    def can_schedule(self, v: VehicleListing, *, strong: bool = False) -> bool:
        """Return whether stable price research has work that is due.

        Broad result enrichment respects component retry cooldowns. Selecting/comparing
        a car may do one stronger retry even during the cooldown.
        """
        probe=v.model_copy(deep=True)
        probe.make,probe.model,probe.trim=normalize_model_trim(probe.make,probe.model,probe.trim)
        payload=self.catalog.get(probe) or {}
        need_original=not bool(payload.get("original_msrp"))
        need_latest=not bool(payload.get("latest_new_price")) and payload.get("latest_model_match") != "discontinued"
        if not (need_original or need_latest):
            return False
        if strong:
            return True
        ckey=catalog_key(probe)
        return ((need_original and store.research_component_retry_allowed(ckey,"original")) or
                (need_latest and store.research_component_retry_allowed(ckey,"latest")))

    @staticmethod
    def _blocking_error(detail: str) -> bool:
        low=(detail or "").lower()
        return any(x in low for x in ("http 403","http 429","access denied","challenge/access","captcha","unusual traffic"))

    def _provider_available(self, name: str, trace: list[dict] | None) -> bool:
        reason=self._disabled_sources.get(name)
        if reason:
            _trace_event(trace,"source_health",name,"session_disabled",f"Skipped for the rest of this app session: {reason}")
            return False
        return True

    def _disable_if_blocked(self, name: str, detail: str, trace: list[dict] | None):
        if self._blocking_error(detail):
            self._disabled_sources[name]=detail[:240]
            _trace_event(trace,"source_health",name,"session_disabled",
                         "Provider returned an access/rate-limit block and will not be retried for every vehicle this session.")

    def _first_year(self, providers, v: VehicleListing, year: int, trace: list[dict] | None = None):
        errors=[]
        for provider in providers:
            name=getattr(provider,"name",provider.__class__.__name__)
            if not self._provider_available(name,trace):
                continue
            started=time.monotonic()
            _trace_event(trace,"original_msrp",name,"starting",f"Checking {year} MSRP reference…")
            try:
                price,label,confidence,source=provider.resolve_year(v,year)
                elapsed=round(time.monotonic()-started,3)
                if price:
                    _trace_event(trace,"original_msrp",name,"found",
                                 f"{year} price={price}; confidence={confidence}; label={label or 'n/a'}",
                                 source if str(source).startswith("http") else "", elapsed=elapsed)
                    return price,label,confidence,source or name
                detail=f"No usable MSRP returned for {year}."
                if source and not str(source).startswith("http"):
                    detail += f" Provider detail: {source}"
                self._disable_if_blocked(name,detail,trace)
                _trace_event(trace,"original_msrp",name,"not_found",detail,
                             source if str(source).startswith("http") else "", elapsed=elapsed)
            except Exception as exc:
                elapsed=round(time.monotonic()-started,3)
                detail=str(exc)
                errors.append(f"{name}: {detail}")
                self._disable_if_blocked(name,detail,trace)
                _trace_event(trace,"original_msrp",name,"error",detail,elapsed=elapsed)
        return None,"","unknown","; ".join(errors)

    def _first_latest(self, providers, v: VehicleListing, trace: list[dict] | None = None):
        discontinued,end_year=is_known_discontinued(v.make,v.model,CURRENT_YEAR)
        if discontinued:
            _trace_event(trace,"latest_model","CarScout model lifecycle","discontinued",
                         f"{v.make} {v.model} ended after model year {end_year}; current MSRP comparison is not applicable.")
            return None,end_year,f"Discontinued after {end_year}","unknown","discontinued",""
        errors=[]
        for provider in providers:
            name=getattr(provider,"name",provider.__class__.__name__)
            if not self._provider_available(name,trace):
                continue
            started=time.monotonic()
            _trace_event(trace,"latest_model",name,"starting","Checking current/latest equivalent pricing…")
            try:
                price,year,label,confidence,match,source=provider.resolve_latest(v)
                elapsed=round(time.monotonic()-started,3)
                if match=="discontinued":
                    return None,year,label,confidence,match,source
                if price:
                    _trace_event(trace,"latest_model",name,"found",
                                 f"year={year}; price={price}; confidence={confidence}; match={match}; label={label or 'n/a'}",
                                 source if str(source).startswith("http") else "", elapsed=elapsed)
                    return price,year,label,confidence,match,source or name
                detail="No current/latest equivalent price returned."
                if source and not str(source).startswith("http"):
                    detail += f" Provider detail: {source}"
                self._disable_if_blocked(name,detail,trace)
                _trace_event(trace,"latest_model",name,"not_found",detail,
                             source if str(source).startswith("http") else "", elapsed=elapsed)
            except Exception as exc:
                elapsed=round(time.monotonic()-started,3)
                detail=str(exc)
                errors.append(f"{name}: {detail}")
                self._disable_if_blocked(name,detail,trace)
                _trace_event(trace,"latest_model",name,"error",detail,elapsed=elapsed)
        return None,None,"","unknown","unknown","; ".join(errors)

    def _normalize_identity(self, v: VehicleListing, trace: list[dict] | None = None, *, use_vin: bool = False) -> VehicleListing:
        vehicle=v.model_copy(deep=True)
        old=(vehicle.make,vehicle.model,vehicle.trim)
        make,model,trim=normalize_model_trim(vehicle.make,vehicle.model,vehicle.trim)
        vehicle.make,vehicle.model,vehicle.trim=make,model,trim
        if old != (make,model,trim):
            _trace_event(trace,"identity","CarScout normalizer","corrected",
                         f"{old[0]} | {old[1]} | {old[2] or '(none)'} -> {make} | {model} | {trim or '(none)'}")

        nhtsa=next((p for p in self.providers if isinstance(p,NhtsaVinPriceProvider)),None)
        if use_vin and nhtsa is not None and vehicle.vin:
            info,source=nhtsa.resolve_identity(vehicle)
            if info:
                candidate_make,candidate_model,candidate_trim=normalize_model_trim(
                    info.get("make") or vehicle.make, info.get("model") or vehicle.model, info.get("trim") or "")
                # Only let VIN data refine a compatible identity. Never replace a model
                # with an unrelated string just because a manufacturer coded Series oddly.
                current=_norm(vehicle.model); cand=_norm(candidate_model)
                compatible=(not current or current=="unknown" or current in cand or cand in current)
                if compatible and candidate_model:
                    before=(vehicle.make,vehicle.model,vehicle.trim)
                    vehicle.make=candidate_make or vehicle.make
                    vehicle.model=candidate_model or vehicle.model
                    # VIN data is supporting evidence, not permission to silently change
                    # a listing's configuration key. Missing trim/drivetrain stay missing
                    # until the listing itself or verified catalog evidence identifies them.
                    # This keeps logs/retry state stable and avoids assigning an MSRP from
                    # a VIN Series label that may not map 1:1 to a retail trim.
                    if not vehicle.engine and info.get("engine"):
                        vehicle.engine=info["engine"]
                    after=(vehicle.make,vehicle.model,vehicle.trim)
                    if before != after:
                        _trace_event(trace,"identity","NHTSA vPIC","refined",
                                     f"VIN identity refined to {after[0]} | {after[1]} | {after[2] or '(trim unknown)'}",
                                     source if str(source).startswith("http") else "")
                else:
                    _trace_event(trace,"identity","NHTSA vPIC","kept_listing_identity",
                                 f"VIN model '{candidate_model}' was not compatible enough with listing model '{vehicle.model}'.",
                                 source if str(source).startswith("http") else "")
            elif source:
                _trace_event(trace,"identity","NHTSA vPIC","unavailable",str(source)[:500],
                             source if str(source).startswith("http") else "")
        return vehicle

    @staticmethod
    def _apply_stable(result: PriceReferenceResult, payload: dict | None):
        if not payload:
            return
        for field in (
            "original_msrp","original_msrp_source","original_msrp_source_url","original_msrp_confidence",
            "latest_new_price","latest_model_year","latest_model_trim",
            "latest_new_price_source","latest_new_price_source_url","latest_new_price_confidence","latest_model_match",
        ):
            value=payload.get(field)
            if value not in (None,""):
                setattr(result,field,value)

    def _research_stable(self, v: VehicleListing, *, allow_browser: bool, trace: list[dict] | None = None,
                         need_original: bool = True, need_latest: bool = True, force: bool = False) -> dict:
        """Research missing stable components independently and persist successful data."""
        ckey=catalog_key(v)
        store.set_research_attempt(ckey,"researching","")
        candidate={}
        errors=[]
        retry_hours=6 if allow_browser else 24

        original_due = bool(need_original and (force or store.research_component_retry_allowed(ckey,"original")))
        latest_due = bool(need_latest and (force or store.research_component_retry_allowed(ckey,"latest")))
        if need_original and not original_due:
            state=store.get_research_component(ckey,"original") or {}
            _trace_event(trace,"original_msrp","CarScout retry policy","cooldown",
                         f"Original MSRP retry deferred until {state.get('next_retry_at') or 'later'}; attempts={state.get('attempts',0)}.")
        if need_latest and not latest_due:
            state=store.get_research_component(ckey,"latest") or {}
            _trace_event(trace,"latest_model","CarScout retry policy","cooldown",
                         f"Latest-model retry deferred until {state.get('next_retry_at') or 'later'}; attempts={state.get('attempts',0)}.")

        if original_due:
            store.set_research_component(ckey,"original","researching",increment=True)
        if latest_due:
            store.set_research_component(ckey,"latest","researching",increment=True)

        _trace_event(trace,"research","CarScout","start",
                     f"Researching {v.year} {v.make} {v.model} {v.trim or '(trim unknown)'}; "
                     f"original={'yes' if original_due else 'skip'}; latest={'yes' if latest_due else 'skip'}; "
                     f"browser fallback={'enabled' if allow_browser else 'disabled'}")

        # Fast structured/free sources first, but only for the missing component that is due.
        if original_due:
            price,label,confidence,source=self._first_year(self.providers,v,v.year,trace)
            if price:
                candidate.update(original_msrp=price, original_msrp_source=source,
                                 original_msrp_confidence=confidence)

        if latest_due:
            latest,latest_year,latest_label,latest_conf,latest_match,latest_source=self._first_latest(self.providers,v,trace)
            if latest:
                candidate.update(latest_new_price=latest, latest_model_year=latest_year,
                                 latest_model_trim=(latest_label or v.trim or v.model)[:120],
                                 latest_new_price_source=latest_source, latest_new_price_confidence=latest_conf,
                                 latest_model_match=latest_match)
            elif latest_match == "discontinued":
                candidate.update(latest_model_year=latest_year,
                                 latest_model_trim=(latest_label or f"Discontinued after {latest_year}")[:120],
                                 latest_new_price_confidence="unknown", latest_model_match="discontinued",
                                 latest_new_price_source="CarScout model lifecycle")

        # Search snippets remain a fast fallback. v0.19 then follows trusted URLs through
        # PublicVehicleResearchAgent even when snippets contain no dollar amount.
        if original_due and not candidate.get("original_msrp"):
            started=time.monotonic()
            _trace_event(trace,"original_msrp","Public indexed search","starting","Searching indexed public pricing references…")
            try:
                p,label,conf,src=self.search_provider.resolve_year(v,v.year,allow_browser=allow_browser)
                if p:
                    candidate.update(original_msrp=p, original_msrp_source=label or "Public web reference",
                                     original_msrp_confidence=conf)
                    _trace_event(trace,"original_msrp","Public indexed search","found",
                                 f"price={p}; confidence={conf}",src if str(src).startswith("http") else "",
                                 elapsed=round(time.monotonic()-started,3))
                else:
                    _trace_event(trace,"original_msrp","Public indexed search","not_found",
                                 src or "No matching MSRP amount was present in the search snippets. Trusted result pages will be opened next.",
                                 elapsed=round(time.monotonic()-started,3))
            except Exception as exc:
                errors.append(f"Public indexed search: {exc}")
                _trace_event(trace,"original_msrp","Public indexed search","error",str(exc),
                             elapsed=round(time.monotonic()-started,3))

        if latest_due and not candidate.get("latest_new_price") and candidate.get("latest_model_match") != "discontinued":
            started=time.monotonic()
            _trace_event(trace,"latest_model","Public indexed search","starting","Searching indexed current-model pricing references…")
            try:
                p,year,label,conf,match,src=self.search_provider.resolve_latest(v,allow_browser=allow_browser)
                if p:
                    candidate.update(latest_new_price=p,latest_model_year=year,
                                     latest_model_trim=(label or v.trim or v.model)[:120],
                                     latest_new_price_source=src or "Public web reference",
                                     latest_new_price_confidence=conf,latest_model_match=match)
                    _trace_event(trace,"latest_model","Public indexed search","found",
                                 f"year={year}; price={p}; confidence={conf}; match={match}",
                                 src if str(src).startswith("http") else "",elapsed=round(time.monotonic()-started,3))
                else:
                    _trace_event(trace,"latest_model","Public indexed search","not_found",
                                 src or "No current-model MSRP amount was present in the search snippets. Current-model pages will be verified next.",
                                 elapsed=round(time.monotonic()-started,3))
            except Exception as exc:
                errors.append(f"Public indexed search latest: {exc}")
                _trace_event(trace,"latest_model","Public indexed search","error",str(exc),
                             elapsed=round(time.monotonic()-started,3))

        remaining_original=original_due and not candidate.get("original_msrp")
        remaining_latest=latest_due and not candidate.get("latest_new_price") and candidate.get("latest_model_match") != "discontinued"
        if remaining_original or remaining_latest:
            _trace_event(trace,"public_web","Public research agent","starting",
                         "Following trusted search-result pages and extracting MSRP evidence from the actual pages.")
            try:
                researched=self.research_agent.research(v,allow_browser=allow_browser,
                                                        need_original=remaining_original,need_latest=remaining_latest)
                for diag in researched.get("diagnostics", []) or []:
                    _trace_event(trace,diag.get("stage","public_web"),diag.get("source","Public web"),
                                 diag.get("status","info"),diag.get("detail",""),diag.get("url",""),
                                 query=diag.get("query"),elapsed=diag.get("elapsed"),
                                 browser_allowed=diag.get("browser_allowed"))
                for field in (
                    "original_msrp","original_msrp_source","original_msrp_source_url","original_msrp_confidence",
                    "latest_new_price","latest_model_year","latest_model_trim","latest_new_price_source",
                    "latest_new_price_source_url","latest_new_price_confidence","latest_model_match",
                    "evidence","research_note",
                ):
                    if candidate.get(field) in (None,"") and researched.get(field) not in (None,""):
                        candidate[field]=researched[field]
            except Exception as exc:
                errors.append(str(exc))
                _trace_event(trace,"public_web","Public research agent","error",str(exc))

        if original_due and not candidate.get("original_msrp") and v.original_msrp:
            _trace_event(trace,"original_msrp","Vehicle listing","found",
                         f"Listing supplied MSRP={int(v.original_msrp)}; confidence={v.original_msrp_confidence}")
            candidate.update(original_msrp=int(v.original_msrp),
                             original_msrp_source=v.original_msrp_source or "Listing MSRP",
                             original_msrp_confidence=v.original_msrp_confidence if v.original_msrp_confidence!="unknown" else "close")

        # Persist component outcomes independently. A successfully found original MSRP is
        # never re-queued just because latest-model research is still missing.
        if original_due:
            if candidate.get("original_msrp"):
                store.set_research_component(ckey,"original","resolved")
            else:
                msg="Original MSRP not found from the currently reachable free sources."
                store.set_research_component(ckey,"original","not_found",msg,retry_hours=retry_hours)
        if latest_due:
            if candidate.get("latest_new_price"):
                store.set_research_component(ckey,"latest","resolved")
            elif candidate.get("latest_model_match") == "discontinued":
                store.set_research_component(ckey,"latest","discontinued")
            elif candidate.get("latest_model_match") == "current_unpriced":
                msg="Current/latest model is evidenced, but a trustworthy MSRP was not extracted."
                store.set_research_component(ckey,"latest","partial",msg,retry_hours=retry_hours)
            else:
                msg="Latest model/price not verified from the currently reachable free sources."
                store.set_research_component(ckey,"latest","not_found",msg,retry_hours=retry_hours)

        if candidate.get("original_msrp") and candidate.get("latest_new_price"):
            candidate["status"]="resolved"
        elif candidate.get("original_msrp") or candidate.get("latest_new_price") or candidate.get("latest_model_match") in {"discontinued","current_unpriced"}:
            candidate["status"]="partial"
        else:
            candidate["status"]="unavailable"

        if candidate["status"] != "unavailable":
            self.catalog.save(v,candidate)
            store.set_research_attempt(ckey,candidate["status"],"")
            _trace_event(trace,"research","CarScout",candidate["status"],
                         f"Stable research completed. original={candidate.get('original_msrp') or 'missing'}; "
                         f"latest={candidate.get('latest_new_price') or 'missing'}; latest_state={candidate.get('latest_model_match') or 'unknown'}")
        else:
            reason="; ".join(errors) or "All free reference sources completed without a usable MSRP/latest-model match."
            store.set_research_attempt(ckey,"not_found",reason)
            _trace_event(trace,"research","CarScout","not_found",reason)
        return candidate

    def resolve(self, v: VehicleListing, *, allow_browser: bool = False, force: bool = False) -> dict:
        result=PriceReferenceResult()
        run_started=time.monotonic()
        # Repair known make/model/trim splits before the catalog key is chosen. This is
        # critical for names such as Corolla Hatchback, Corolla Cross, Grand Cherokee,
        # Range Rover Evoque, etc.
        pre=v.model_copy(deep=True)
        pre.make,pre.model,pre.trim=normalize_model_trim(pre.make,pre.model,pre.trim)
        trace_key=catalog_key(pre)
        trace: list[dict] = PersistentResearchTrace(trace_key,pre,allow_browser)
        research_v=self._normalize_identity(pre,trace,use_vin=bool(allow_browser))
        ckey=catalog_key(research_v)
        _trace_event(trace,"identity","CarScout","info",
                     f"catalog_key={ckey}; VIN={research_v.vin or 'missing'}; trim={research_v.trim or 'missing'}; engine={research_v.engine or 'missing'}; drivetrain={research_v.drivetrain or 'missing'}")

        # 1) Stable local catalog: instant, location-independent, reusable forever.
        catalog_payload=self.catalog.get(research_v)
        if catalog_payload:
            self._apply_stable(result,catalog_payload)
            _trace_event(trace,"catalog","Local vehicle catalog","hit",
                         f"match={catalog_payload.get('catalog_match') or catalog_payload.get('catalog_fallback') or 'stored record'}; "
                         f"original={catalog_payload.get('original_msrp') or 'missing'}; latest={catalog_payload.get('latest_new_price') or 'missing'}")
        else:
            _trace_event(trace,"catalog","Local vehicle catalog","miss",
                         "No exact, trim-level, or model-base pricing record was found locally.")

        # 2) If the local catalog is incomplete, research this UNIQUE configuration once.
        if result.original_msrp is None or (result.latest_new_price is None and result.latest_model_match != "discontinued"):
            researched=self._research_stable(
                research_v,allow_browser=allow_browser,trace=trace,
                need_original=(result.original_msrp is None),
                need_latest=(result.latest_new_price is None and result.latest_model_match != "discontinued"),
                force=force,
            )
            self._apply_stable(result,researched)
        else:
            _trace_event(trace,"research","CarScout","skipped","Stable original/latest pricing already available from local catalog.")

        # 3) Live nearby-new price is a separate short-lived market lookup/cache. Bulk
        # enrichment does NOT hit another live marketplace for every row; the selected /
        # compared car (allow_browser=True) gets this stronger market comparison.
        mkey="market|"+market_key(research_v)+"|"+str(result.latest_model_year or "")
        market_cached=store.get_price_reference(mkey,max_age_days=2)
        if market_cached and market_cached.get("comparable_new_checked"):
            result.comparable_new_checked=market_cached["comparable_new_checked"]
            result.comparable_new_price=market_cached.get("comparable_new_price")
            result.comparable_new_source=market_cached.get("comparable_new_source","")
            result.comparable_new_url=market_cached.get("comparable_new_url","")
            result.comparable_new_dealer=market_cached.get("comparable_new_dealer","")
            result.comparable_new_confidence=market_cached.get("comparable_new_confidence","unknown")
            _trace_event(trace,"nearby_new","Local market cache","hit",
                         f"price={result.comparable_new_price or 'missing'}; dealer={result.comparable_new_dealer or 'unknown'}",
                         result.comparable_new_url)
        elif result.latest_model_year and result.latest_model_match != "discontinued" and not allow_browser:
            _trace_event(trace,"nearby_new","CarScout","deferred",
                         "Nearby-new live inventory is deferred for background rows; select/compare this car to run the stronger lookup.")
        elif result.latest_model_year and result.latest_model_match != "discontinued":
            provider_name=getattr(self.local_new_provider,"name","Cars.com Research")
            if not self._provider_available(provider_name,trace):
                _trace_event(trace,"nearby_new",provider_name,"session_disabled","Nearby-new lookup skipped because this provider is blocked for the session.")
            else:
                started=time.monotonic()
                try:
                    local_new,local_url,local_dealer,local_conf,local_search=self.local_new_provider.resolve_local_new(research_v,result.latest_model_year)
                    if local_new:
                        result.comparable_new_checked=datetime.now(timezone.utc).isoformat()
                        result.comparable_new_price=local_new
                        result.comparable_new_source="Live new inventory"
                        result.comparable_new_url=local_url or local_search
                        result.comparable_new_dealer=local_dealer
                        result.comparable_new_confidence=local_conf
                        store.set_price_reference(mkey,{
                            "comparable_new_price":local_new,
                            "comparable_new_checked":result.comparable_new_checked,
                            "comparable_new_source":"Live new inventory",
                            "comparable_new_url":local_url or local_search,
                            "comparable_new_dealer":local_dealer,
                            "comparable_new_confidence":local_conf,
                            "status":"market",
                        })
                        _trace_event(trace,"nearby_new","Cars.com new inventory","found",f"price={local_new}; confidence={local_conf}; dealer={local_dealer or 'unknown'}",local_url or local_search,elapsed=round(time.monotonic()-started,3))
                    else:
                        _trace_event(trace,"nearby_new","Cars.com new inventory","not_found","No parseable nearby-new listing was returned.",local_search,elapsed=round(time.monotonic()-started,3))
                except Exception as exc:
                    detail=str(exc)
                    self._disable_if_blocked(provider_name,detail,trace)
                    _trace_event(trace,"nearby_new","Cars.com new inventory","error",detail,elapsed=round(time.monotonic()-started,3))
        else:
            _trace_event(trace,"nearby_new","CarScout","skipped","Latest model year is unknown, so nearby-new inventory cannot be matched safely.")

        if result.original_msrp and (result.latest_new_price or result.comparable_new_price):
            result.status="resolved"
        elif result.original_msrp or result.latest_new_price or result.comparable_new_price:
            result.status="partial"
        else:
            result.status="unavailable"

        final_detail=(f"original={result.original_msrp or 'missing'}; latest={result.latest_new_price or 'missing'}; "
                      f"nearby_new={result.comparable_new_price or 'missing'}; browser_fallback={'enabled' if allow_browser else 'disabled'}")
        _trace_event(trace,"final","CarScout",result.status,final_detail,elapsed=round(time.monotonic()-run_started,3))
        payload=result.payload()
        payload["catalog_key"]=ckey
        payload["catalog_status"]=(catalog_payload or {}).get("status","")
        payload["research_log"]={
            "vehicle": {
                "year":research_v.year,"make":research_v.make,"model":research_v.model,"trim":research_v.trim,"vin":research_v.vin or "",
                "engine":research_v.engine,"drivetrain":research_v.drivetrain,"listing_price":research_v.price,"mileage":research_v.mileage,
            },
            "status":result.status,
            "browser_fallback":bool(allow_browser),
            "events":trace,
            "summary":final_detail,
            "duration_seconds":round(time.monotonic()-run_started,3),
        }
        store.set_research_log(ckey,payload["research_log"])
        return payload

def apply_reference(v: VehicleListing, payload: dict) -> VehicleListing:
    from .. import bulk_catalog as bc
    old = bc.clean_reference(v.model_dump(),v)
    incoming = bc.clean_reference(payload,v)
    merged = bc.merge(old,incoming) or {}
    for prefix, fields in bc.PRICE_FIELDS.items():
        for field in fields:
            if field in merged:
                setattr(v,field,merged[field])
            elif field in v.__class__.model_fields:
                setattr(v,field,v.__class__.model_fields[field].get_default())
    if incoming.get("latest_model_match") == "discontinued":
        for field in bc.PRICE_FIELDS["latest_new_price"]:
            setattr(v,field,v.__class__.model_fields[field].get_default())
        v.latest_model_match="discontinued"
        v.latest_model_year=incoming.get("latest_model_year")
        v.comparable_new_price=None
    if not bc.current_year_valid(v.latest_model_year,v.year) or v.latest_model_match=="discontinued" or old.get("latest_model_year")!=v.latest_model_year:
        for field in v.__class__.model_fields:
            if field.startswith("comparable_new_"):
                setattr(v,field,v.__class__.model_fields[field].get_default())
    if v.latest_model_match != "discontinued" and incoming.get("comparable_new_price") and incoming.get("latest_model_year")==v.latest_model_year:
        from ..evidence import timestamp
        if (not v.comparable_new_price or
            (bc.PRICE_RANK.get(incoming.get("comparable_new_confidence","unknown"),0)>=bc.PRICE_RANK.get(v.comparable_new_confidence,0)
             and timestamp(incoming.get("comparable_new_checked"))>=timestamp(v.comparable_new_checked))):
            for field in v.__class__.model_fields:
                if field.startswith("comparable_new_") and field in incoming: setattr(v,field,incoming[field])
    return v
